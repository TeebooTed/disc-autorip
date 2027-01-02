"""TV discs: episode detection, lossless splitting, numbering and filing."""
import json, os, subprocess, time
from . import config, detect, library, notify, progress, recovery, tmdb, tracks

# ---------------- lossless episode splitting (mkvmerge) ----------------
MKVMERGE = config.find_tool("mkvmerge")
MKVEXTRACT = config.find_tool("mkvextract")

def mkv_duration(path_):
    try:
        j = json.loads(subprocess.run([MKVMERGE, "-J", path_], capture_output=True, text=True, timeout=120).stdout)
        return j.get("container", {}).get("properties", {}).get("duration", 0) / 1e9
    except Exception as e:
        config.log(f"mkvmerge -J failed on {path_}: {e}"); return 0

def mkv_chapters(path_):
    """Top-level chapter start times (seconds), ordered."""
    import xml.etree.ElementTree as ET
    try:
        x = subprocess.run([MKVEXTRACT, path_, "chapters"], capture_output=True, text=True, timeout=120).stdout
        if not x.strip(): return []
        root = ET.fromstring(x)
        starts = []
        for edition in root.findall("EditionEntry"):
            for atom in edition.findall("ChapterAtom"):
                t = atom.findtext("ChapterTimeStart") or "0"
                h, m, sec = t.split(":"); starts.append(int(h) * 3600 + int(m) * 60 + float(sec))
            break
        return sorted(starts)
    except Exception as e:
        config.log(f"chapter read failed on {path_}: {e}"); return []

def plan_chapter_split(n_chapters, n_parts, chapters, duration):
    """Return (split_before_chapters_1based, part_durations) if the chapters divide cleanly into
    n_parts episodes of similar, episode-like length; else (None, reason)."""
    if n_parts < 2: return None, "not bundled"
    if n_chapters < n_parts or n_chapters % n_parts:
        return None, f"{n_chapters} chapters not divisible by {n_parts} segments"
    per = n_chapters // n_parts
    cuts = [k * per for k in range(1, n_parts)]          # 0-based index of first chapter of each next part
    bounds = [0.0] + [chapters[k] for k in cuts] + [duration]
    durs = [bounds[i + 1] - bounds[i] for i in range(n_parts)]
    lo = int(config.c("general", "tv_episode_min_sec", "900")); hi = int(config.c("general", "tv_episode_max_sec", "4500"))
    tol = float(config.c("general", "split_duration_tolerance", "0.20"))
    if any(d < lo or d > hi for d in durs):
        return None, f"part durations out of episode range: {[round(d/60,1) for d in durs]} min"
    mean = sum(durs) / len(durs)
    if any(abs(d - mean) > tol * mean for d in durs):
        return None, f"part durations not similar: {[round(d/60,1) for d in durs]} min"
    return [k + 1 for k in cuts], durs

def split_bundled(src, n_parts):
    """Losslessly split a bundled TV title into n_parts episode files in staging.
    Returns (list_of_episode_files, note). On any failure returns ([src], reason) with src kept intact."""
    progress.progress(stage="Splitting episodes", tier=None, detail="")
    if not os.path.exists(MKVMERGE):
        return [src], "mkvmerge not installed"
    chapters = mkv_chapters(src); duration = mkv_duration(src)
    cuts, info = plan_chapter_split(len(chapters), n_parts, chapters, duration)
    if not cuts:
        config.log(f"split skipped for {os.path.basename(src)}: {info}; keeping bundled file"); return [src], info
    outdir = src[:-4] + "-episodes"; os.makedirs(outdir, exist_ok=True)
    pattern = os.path.join(outdir, "ep-%02d.mkv")
    r = subprocess.run([MKVMERGE, "-o", pattern, "--split", "chapters:" + ",".join(map(str, cuts)), src],
                       capture_output=True, text=True)
    parts = sorted(os.path.join(outdir, f) for f in os.listdir(outdir) if f.endswith(".mkv"))
    ok = r.returncode in (0, 1) and len(parts) == n_parts
    durs = []
    if ok:
        for pth, want in zip(parts, info):
            d = mkv_duration(pth); durs.append(d)
            if os.path.getsize(pth) == 0 or abs(d - want) > max(30, 0.05 * want): ok = False
    if not ok:
        config.log(f"split verification failed for {os.path.basename(src)} (exit {r.returncode}, {len(parts)} parts, "
            f"durations {[round(x/60,1) for x in durs]}); keeping bundled file")
        return [src], "split failed verification"
    config.log(f"split {os.path.basename(src)} into {n_parts} episodes: {[round(x/60,1) for x in durs]} min")
    os.remove(src)   # only after all parts verified
    return parts, "split ok"

def load_counters():
    try: return config.read_json(os.path.join(config.STATE_DIR, "tv_counters.json"))
    except Exception: return {}

def save_counters(cn):
    config.save_json_atomic(os.path.join(config.STATE_DIR, "tv_counters.json"), cn)

def episode_slots(eps):
    """Fixed episode positions for every episode the disc holds, worked out BEFORE ripping, so a title that fails
    or a bundle that can't be split still uses up its own numbers instead of shifting later episodes down.
    Order: playlist segment id when known, then title id, then position inside a bundled title.
    Returns ({(title_id, part_index): 0-based position}, total_episode_count)."""
    keys = []
    for e in eps:
        segs = sorted(e.get("segments") or ())
        n = detect.episode_units(e)
        for j in range(n):
            keys.append((segs[j] if segs and len(segs) == n else 10**6, e["id"], j))
    keys.sort()
    return {(tid, j): i for i, (_, tid, j) in enumerate(keys)}, len(keys)

def first_episode(counters, key, fp, start, dset=None):
    """First episode number for this disc: the override's E value, else the number this same disc got on an earlier
    run (so re-queuing a disc after a partial rip reuses its numbers), else, for a box set, right after the
    previous disc of the set, else the show/season counter."""
    if start is not None: return start
    again = counters.get("_discs", {}).get(fp)
    if again: return again
    if dset:
        prev = counters.get("_sets", {}).get(dset[0], {}).get(str(dset[1] - 1))
        if prev: return prev[0] + prev[1]
    return counters.get(key, 1)

def set_order_warning(counters, dset):
    """Text for a notification when disc N of a set arrives before disc N-1 (numbers may need fixing), else ''."""
    if not dset or dset[1] <= 1: return ""
    seen = counters.get("_sets", {}).get(dset[0], {})
    if str(dset[1] - 1) in seen or str(dset[1]) in seen: return ""
    return (f"Disc {dset[1]} of this set came before disc {dset[1] - 1}, so its episode numbers continue from the "
            "last disc ripped. If that's wrong, set its first episode in the settings screen and rip it again.")

def episode_file_base(show, season, first, pos, units, titles=None):
    """'Show - S01E05', plus ' - Episode Title' from TMDB for single episodes when that's turned on."""
    base = f"{show} - S{season:02d}{ep_range(first, pos, units)}"
    t = (titles or {}).get(first + pos) if units == 1 and config.cb("tmdb", "episode_titles", True) else ""
    if t: base += f" - {t}"
    return detect.safe_fs(base)[:200].rstrip(" .-")

def ep_range(first, pos, units):
    """'E05' or, for a bundle that holds several episodes, 'E05-E06'."""
    return f"E{first + pos:02d}" + (f"-E{first + pos + units - 1:02d}" if units > 1 else "")

def review_label_src(d, disc):
    """Raw name for the review folder: MakeMKV's disc name (CINFO:2, e.g. 'Inuyasha HD Set 4 Disc 3') unless it is
    generic, else the drive's volume label (often an upper-case, shortened form)."""
    n = (disc.get(2, "") or "").strip()
    if n and not detect.GENERIC.match(n) and not detect.GENERIC.match(detect.clean_name(n)): return n
    return (d.get("disc", "") or "").strip()

def handle_tv(d, disc, fp, eps, done, label_text, tlist_all=None, resume=None):
    """Rip each episode. Numbered SxxEyy only when overrides.tsv gives show + season.
    resume: the disc's earlier record when it comes back for recovery (quick mode set titles aside) or for another
    try (a failure that wasn't a read error). Only its titles are ripped; skip_tier1 lists those that already
    failed tier 1."""
    o = detect.find_override(detect.load_overrides(), fp, d["disc"], disc.get(2, ""))
    po = detect.parse_override(o) if o else None
    if po and po["kind"] == "skip":
        config.log("override SKIP"); return done("skip-override", eject_it=True)
    show = season = start = folder = None
    if po and po["kind"] == "tv":
        show, season, start, folder = po["show"], po["season"], po["start"], po.get("folder")
        if po.get("ignored"): config.log(f"override: ignored unknown part(s) {po['ignored']}")
    elif po and po["kind"] == "movie":
        show = po["name"]
    # The show's folder; file names always use the show name. A folder (or show) that safe_fs empties, like "..",
    # must never put episodes straight into the TV folder.
    show_dir = detect.safe_fs(folder or "") or detect.safe_fs(show or "")
    sure = bool(show and show_dir and season is not None and library.nas_tv_dir())
    why = []
    if not show: why.append("show unknown")
    elif not show_dir: why.append("show name has no usable characters")
    if season is None: why.append("season unknown")
    if show and show_dir and season is not None and not library.nas_tv_dir(): why.append("tv_subdir not configured")
    eps = sorted(eps, key=lambda x: x["id"])
    if po and po["kind"] == "tv" and po.get("episodes"):
        eps = [dict(e) for e in eps]
        config.log("TV disc: " + detect.apply_episode_count(eps, po["episodes"]))
    pa = detect.segment_playalls(tlist_all) if tlist_all else {}
    bundled = [e for e in eps if detect.episode_units(e) > 1]
    if pa: config.log(f"TV disc: dropped true play-all title(s) {sorted(pa)} (segment maps contain other titles)")
    if bundled:
        config.log("TV disc: bundled multi-episode title(s) kept (distinct segments, no single-episode playlists): "
            + ", ".join(f"title {e['id']} = {detect.episode_units(e)} segments" for e in bundled)
            + (". Splitting them into individual episodes with mkvmerge." if os.path.exists(MKVMERGE)
               else ". Splitting into individual episodes needs mkvmerge (MKVToolNix), which is not installed."))
    config.log(f"TV disc: {len(eps)} episode titles {[e['id'] for e in eps]}; show={show!r} season={season} "
        f"-> {'library' if sure else 'review (' + ', '.join(why) + ')'}")

    if not sure and config.c("general", "unnamed_tv", "review").lower() == "ask":
        # Wait for a name instead of ripping into the review folder. The settings screen lists this disc under
        # "Name a TV disc"; saving a name there re-queues it, and the next poll rips it straight into the library.
        notify.notify("TV disc needs a name", f"{review_label_src(d, disc) or d['disc']}: {len(eps)} episodes found. "
               "Open disc-autorip and enter the show, season and first episode. The disc stays in the drive.",
               actions=["name"])
        return done("needs-name", extra={"kind": "tv", "reason": f"{len(eps)} episodes; which show and season?"})
    nas_ok = library.mount_nas() and library.nas_ready(library.lib_root(), alert=False)
    if not nas_ok:
        notify.notify("Disc not ripped", f"{library.lib_word()} not reachable."); return done("nas-down")
    total = sum(e["bytes"] for e in eps)
    staging = config.path("general", "staging_dir"); os.makedirs(staging, exist_ok=True)
    if library.free_bytes(staging) < total + int(config.c("general", "staging_reserve_gb", "15")) * 2**30 \
            or library.free_bytes(library.lib_root()) < total * 1.05:
        from .run import no_space
        return no_space(show or d["disc"], total + int(config.c("general", "staging_reserve_gb", "15")) * 2**30,
                        total * 1.05, done, {"kind": "tv"})

    counters = load_counters(); key = f"{detect.norm(show)}|S{season:02d}" if sure else ""
    dset = detect.disc_set(d["disc"]) if sure else None
    first = first_episode(counters, key, fp, start, dset)
    warn = set_order_warning(counters, dset) if start is None else ""
    if warn: notify.notify("Check the episode numbers", f"{show}: {warn}", chime=False)
    slots, n_slots = episode_slots(eps)
    units_of = {e["id"]: detect.episode_units(e) for e in eps}
    ep_titles = tmdb.episode_titles_for(show, season, (po or {}).get("tmdb")) if sure else {}
    if ep_titles:
        last = first + n_slots - 1
        if any(n not in ep_titles for n in range(first, last + 1)):
            notify.notify("Check the episode numbers",
                   f"{show} season {season}: this disc would be episodes {first} to {last}, but TMDB lists episodes "
                   f"{min(ep_titles)} to {max(ep_titles)}. Ripping anyway; if the numbers are off, fix the disc's "
                   "name in the settings screen and rip it again.")
    plan = []
    for e in eps:
        pos = slots[(e["id"], 0)]
        if sure:
            base = episode_file_base(show, season, first, pos, units_of[e["id"]], ep_titles)
            dest = os.path.join(library.nas_tv_dir(), show_dir, f"Season {season:02d}", base + ".mkv")
        else:
            lab = review_label_src(d, disc)
            label = detect.safe_fs(show or ("" if detect.GENERIC.match(lab) else detect.clean_name(lab)) or "Unknown show")
            base = f"{label} - part {pos + 1:02d} (title {e['id']})"
            dest = os.path.join(library.nas_review_dir(), label, base + ".mkv")
        plan.append((e, dest))
        config.log(f"  plan: title {e['id']} ({e['secs']//60} min, {e['bytes']/2**30:.1f} GiB) -> {dest}")
    if config.DRY:
        config.log("(dry-run: rip/copy skipped)"); return done("dry-run-tv")

    t0 = time.time(); rip_dir = os.path.join(staging, detect.safe_fs(show or d["disc"] or "tv") + "-" + str(int(t0)))
    ok, bad, review_flags, deferred = [], [], [], []
    deferred_ids, bad_ids = [], []   # title ids, for the overnight retry
    # 1) rip each kept title, split bundled ones, remember segment ids for playlist ordering
    produced = []   # (min_segment, title_id, file_index, file, bundled_unsplit, recovery_result)
    # Back from quick mode: only the titles that needed recovery are ripped again; the rest are already saved.
    # Back for another try (put back in after a failure that wasn't a read error): only the titles that failed.
    redo = set((resume or {}).get("titles") or ())
    rctx = {"skip_tier1": set((resume or {}).get("skip_tier1") or ()),
            "skip_tier2": set((resume or {}).get("skip_tier2") or ())}; disc_name = disc.get(2, "") or d["disc"]
    need_recovery, retry, last_retry = [], [], None
    try:
        for k, (e, planned) in enumerate(plan, 1):
            progress.progress(title=f"Title {k} of {len(plan)}", detail="")
            if redo and e["id"] not in redo:
                config.log(f"title {e['id']} was saved on the earlier run; skipping"); continue
            if detect.episode_units(e) == 1 and os.path.exists(planned):
                # already in the library from an earlier run (re-queue, overnight retry): don't rip it again
                config.log(f"title {e['id']}: {planned} already exists; not ripping it again"); continue
            rr = recovery.rip_with_recovery(d, e, rip_dir, int(config.c("general", "tv_episode_min_sec", "900")), disc_name, rctx)
            if rr["status"] == "deferred":
                deferred.append(f"title {e['id']}"); deferred_ids.append(e["id"]); continue
            if rr["status"] == "needs-recovery":
                need_recovery.append(e["id"]); continue
            if rr.get("not_read_error"):   # quick mode, not a damaged disc: retried when the disc goes back in
                config.log(f"rip failed for title {e['id']} without read errors: {rr['why']}")
                retry.append(e["id"]); last_retry = rr; continue
            if rr["status"] == "failed" or not rr["file"]:
                config.log(f"rip failed for title {e['id']} after tier {rr['tier']}: {rr['why']}")
                bad.append(f"title {e['id']}"); bad_ids.append(e["id"])
                recovery.recovery_alert(disc_name, rr); continue   # keep the other episodes
            if rr["tier"] >= 3: recovery.recovery_alert(disc_name, rr)
            src = rr["file"]
            n = detect.episode_units(e)
            files, note = split_bundled(src, n) if n > 1 else ([src], "single")
            if n > 1 and len(files) != n: review_flags.append(f"title {e['id']} kept bundled ({note})")
            if rr["recovered"]: review_flags.append(f"title {e['id']} recovered at tier {rr['tier']} ({rr['status']}); spot-check it")
            segs = sorted(e.get("segments") or ())
            for j, f in enumerate(files):
                produced.append((segs[j] if len(segs) == len(files) and segs else 10**6, e["id"], j, f, len(files) != n and n > 1, rr))
    finally:
        recovery.recovery_cleanup(rctx, disc_name)
    # 2) order episodes by playlist position (segment id), then title id
    produced.sort(key=lambda x: slots[(x[1], x[2])])
    # 3) name and copy. Each file is numbered by its fixed slot on the disc (episode_slots), never by how many
    #    files came out before it, so a failed title or an unsplit bundle can't shift later episode numbers.
    counters = load_counters(); key = f"{detect.norm(show)}|S{season:02d}" if sure else ""
    first = first_episode(counters, key, fp, start, dset)
    lab = (disc.get(2, "") or d["disc"]).strip()      # the disc's own name keeps words like "HD"
    if detect.GENERIC.match(lab): lab = (d["disc"] or "").strip()
    label = detect.safe_fs(show or ("" if detect.GENERIC.match(lab) else detect.clean_name(lab)) or "Unknown show")
    for (_, tid, j, src, unsplit, rr) in produced:
        pos = slots[(tid, j)]
        units = units_of[tid] if unsplit else 1
        num = f"{pos + 1:02d}" + (f"-{pos + units:02d}" if units > 1 else "")
        if sure: num = f"S{season:02d}{ep_range(first, pos, units)}"
        if rr["recovered"]:
            base = detect.safe_fs(f"{label} - {num} (recovered tier {rr['tier']}" + (", bundled" if unsplit else "") + ")")
            dest = os.path.join(library.nas_review_dir(), "recovered", label, base + ".mkv")
        elif sure and not unsplit:
            base = episode_file_base(show, season, first, pos, units, ep_titles)
            dest = os.path.join(library.nas_tv_dir(), show_dir, f"Season {season:02d}", base + ".mkv")
        else:
            base = detect.safe_fs(f"{label} - {num}" + (" (bundled, needs split)" if unsplit else ""))
            dest = os.path.join(library.nas_review_dir(), label, base + ".mkv")
        if os.path.exists(dest):
            config.log(f"already on NAS, skipping: {dest}"); ok.append(dest); continue
        tracks.set_default_tracks(src)
        res = library.copy_to_nas(src, dest)
        dest = library.MOVED.pop(dest, dest)
        if res == "ok":
            library.drop_staging(src); library.after_copy(dest); ok.append(dest)
        elif res == "exists":
            ok.append(dest)
        elif res == "nas-stalled":
            config.log(f"NAS stalled at {dest}; staging kept, not ejecting")
            return done("nas-stalled")   # alert already sent by nas_ready(); no eject
        else:
            bad.append(dest); bad_ids.append(tid)
    if review_flags:
        config.log("review flags: " + "; ".join(review_flags))
    if sure and (ok or start is not None or need_recovery or retry or deferred):
        # (A disc set aside in quick mode keeps its numbers too, so a disc ripped meanwhile can't take them.)
        # Advance past EVERY episode slot on the disc (failed ones included: their numbers stay reserved), and
        # remember this disc's first number so a re-queued disc gets the same numbers again.
        counters[key] = max(counters.get(key, 1), first + n_slots)
        counters.setdefault("_discs", {})[fp] = first
        if dset: counters.setdefault("_sets", {}).setdefault(dset[0], {})[str(dset[1])] = [first, n_slots]
        save_counters(counters)
    if ok: library.refresh_media_servers()
    mins = int((time.time() - t0) / 60)
    names = ", ".join(os.path.splitext(os.path.basename(x))[0] for x in ok)
    if need_recovery:   # checked before `bad`: the disc must come back for these titles either way
        notify.notify("Disc needs recovery", f"{show or d['disc']}: {len(ok)} episode file(s) saved; {len(need_recovery)} "
                      "title(s) had read errors. Quick mode doesn't retry, so the disc was ejected and listed under "
                      "Needs recovery. Switch to Full recovery and put it back in to finish it."
                      + (f" Also {len(bad)} copy failure(s); staging copies kept." if bad else ""))
        # Titles that failed for another reason are tried again too, from tier 1.
        return done("needs-recovery", eject_it=True,
                    extra={"titles": need_recovery + retry, "tier1_failed": need_recovery, "name": show or disc_name,
                           **({"failed": bad} if bad else {})})
    if retry:
        recovery.recovery_alert(disc_name, last_retry)   # one notification for the disc, with the first reason
        return done("needs-retry", eject_it=True,
                    extra={"titles": retry, "name": show or disc_name, **({"failed": bad} if bad else {})})
    if deferred:   # failed titles are listed too, so the overnight run retries them as well
        return recovery.defer_disc(done, show or d["disc"], deferred, titles=deferred_ids,
                                   failed_titles=sorted(set(bad_ids)), failed=bad)
    if bad:
        notify.notify("TV rip incomplete", f"{show or d['disc']}: {len(ok)} saved, {len(bad)} failed or mismatched. Staging copies kept.",
                      actions=["rip_again", "show"], context={"path": ok[0] if ok else ""})
        return done("tv-partial")
    if sure:
        notify.notify("TV rip complete", f"{len(ok)} episodes saved: {names} ({mins} min). Disc ejected.",
                      actions=["show"], context={"path": ok[0] if ok else ""})
    else:
        notify.notify("TV rip complete - needs review", f"{len(ok)} episodes of {show or d['disc']} saved to {config.c('nas','review_subdir')} "
               f"because {', '.join(why)}. Name the disc and rip it again, or rename them yourself. Disc ejected.",
               actions=["name", "show"], context={"path": ok[0] if ok else ""})
    return done("tv-ripped" if sure else "tv-review", eject_it=True)
