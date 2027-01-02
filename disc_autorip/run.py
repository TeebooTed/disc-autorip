"""What happens when a disc is inserted: the movie flow and the dispatcher."""
import datetime, json, os, re, time
from . import archive, config, detect, discreport, homeassistant, drive, history, library, maintenance, mkvkey, notify, progress, recovery, tmdb, tracks, tv, updates, upgrade

def run_trigger_and_clear():
    try: return run_trigger() or 0
    finally:
        progress.progress_clear()
        try: homeassistant._settings_module().write_next_step()   # what's needed from you now, for the menu bar
        except Exception as e: config.log(f"next step not written: {e!r}")

def run_trigger():
    homeassistant.start_bridge()   # MQTT on: keep the Home Assistant bridge running (also while ripping is off)
    if os.environ.get("AUTORIP_HA_SPOOL"):        # run by the network helper: keep its scripts current after an upgrade
        try:
            from . import setup; setup.write_helpers()
        except Exception as e:
            config.log(f"network helper scripts not refreshed: {e}")
    if not config.cb("general", "enabled") and not config.LIVE_ONCE:
        config.log("trigger ignored: enabled = false"); return 0
    lockf = config.try_rip_lock()
    if lockf is None:
        return 0  # another rip running
    library.CURRENT_FP = None
    RECORDED.clear()
    try:
        return _run_locked()
    except Exception as e:
        crashed(library.CURRENT_FP, e)
        raise
    finally:
        lockf.close()   # released on every way out, not only when the process exits

def fragment_of_longer(tlist, main):
    """The disc's longest feature-length title, when main is under 60% of it (a part of the film or an extra, not
    the film); else None. Only for a title picked by hand (or a saved title number): classify picks the feature."""
    minlen = int(config.c("general", "min_length_sec", "2700"))
    longest = max((t for t in tlist if t["secs"] >= minlen), key=lambda t: t["secs"], default=None)
    return longest if longest and longest["id"] != main["id"] and main["secs"] < 0.6 * longest["secs"] else None

MAX_CRASHES = 2
RECORDED = set()     # discs this pass recorded a result for

def crashed(fp, e):
    """An error stopped the pass mid-disc. Record it for the disc (when this pass hasn't recorded anything yet), so
    the next poll doesn't start ripping it all over again (2027-01-01: a crash at the final copy check recorded
    nothing, and the same disc was ripped again a minute later). Put back in, it's tried again, MAX_CRASHES times
    in all; after that only Rip again does."""
    import traceback
    config.log(f"stopped by an error: {e!r}\n{traceback.format_exc()}")
    if not fp: return
    try:
        if fp in RECORDED: return                           # this pass recorded its result before the error
        prev = config.load_state().get(fp) or {}
        n = int(prev.get("crashes") or 0) + 1 if prev.get("result") == "crashed" else 1
        config.record_result(fp, {"when": datetime.datetime.now().isoformat(timespec="seconds"), "result": "crashed",
                                  "crashes": n, "error": repr(e)[:300], "name": prev.get("name", "")})
        again = ("Take it out and put it back to try again." if n < MAX_CRASHES else
                 f"It stopped {n} times, so it isn't tried again by itself; use Rip again on the settings screen.")
        notify.notify("Rip stopped by an error", f"{fp.split('|')[0]}: {e!r}. Nothing more is done with this disc "
                      f"while it's in. {again} The log has the details.")
    except Exception as e2:
        config.log(f"could not record the error for {fp}: {e2!r}")

def _run_locked():
    try:
        config.load_state()
    except config.StateCorrupt as e:
        if e.new_backup: state_corrupt_alert(e)   # once per bad file, not on every 60-second poll
        return 1
    recovery.restore_stale_settings()   # undo a speed/ignore-errors override if an earlier run died mid-recovery
    if not config.DRY:
        drive.start_hold(os.getpid() if config.LIVE_ONCE else 0)   # keep the disc seated even if the console is screen-locked
    if not drive.disc_present_quick():
        drive.tray_emptied()
        settle_left_drive(None)
        idle_chores()
        return 0
    # The disc read last time is still in the drive and waits for you (which title, which name...): don't read it
    # again with MakeMKV every poll. Answering in the settings screen or Home Assistant queues it to be read again.
    seen = drive.seen_disc()
    if seen:
        try: prev = config.load_state().get(seen)
        except config.StateCorrupt: prev = None
        if prev is not None and waiting_on_user(prev):
            settle_left_drive(seen)
            idle_chores()
            return 0
    scan = drive.mkv_info()
    drives, _, _ = detect.parse_robot(scan)
    loaded = [d for d in drives if d["state"] == 2 and d["drive"]]
    if not loaded:
        drive.tray_emptied()
        settle_left_drive(None)
        return 0
    d = loaded[0]
    info = drive.mkv_info(f"disc:{d['index']}")
    drives, disc, titles = detect.parse_robot(info)
    drive.drive_preflight(d["index"], d.get("device", ""), scan + "\n" + info)
    tlist = detect.summarize_titles(titles)
    label_text = f'{d["disc"]} {disc.get(2, "")}'.replace("_", " ")
    label_tv = detect.label_tv(label_text)
    fp = detect.disc_fingerprint(d["disc"], disc.get(2, ""), tlist)
    drive.note_seen(fp)
    settle_left_drive(fp)
    o = detect.find_override(detect.load_overrides(), fp, d["disc"], disc.get(2, ""))
    po = detect.parse_override(o) if o else None
    if po and po["kind"] == "tv": label_tv = True
    # a film's name saved for the disc makes it a movie, however its titles look (the escape hatch for odd discs)
    named_film = bool(po and po["kind"] in ("movie", "films"))
    kind, main = detect.classify(tlist, label_tv, force_movie=named_film)
    discreport.save(fp, d["disc"], disc.get(2, ""), disc.get(1, ""), tlist, label_tv, named_film, kind, main)
    try:
        prev = config.load_state().get(fp)
    except config.StateCorrupt as e:
        state_corrupt_alert(e); return 1
    resume = None
    prev_result = (prev or {}).get("result") if prev is not None else None
    if prev_result == "needs-retry":
        # Failed without read errors (MakeMKV's key, the drive...). Tried again once it has been taken out and put
        # back in; a disc that didn't eject is left alone, so it isn't retried every minute.
        if drive.still_in_tray(fp):
            maintenance.maybe_start(); return 0
        resume = dict(prev, skip_tier1=[])
        config.log(f"disc {d['disc']!r} is back after a failed rip; trying title(s) {prev.get('titles')} again")
    elif prev_result == "needs-recovery":
        if recovery.quick_mode():
            needs_recovery_reminder(fp, disc.get(2, "") or d["disc"]); return 0
        resume = dict(prev, skip_tier1=prev.get("tier1_failed", prev.get("titles")) or [],
                      skip_tier2=prev.get("slow_only") or [])
        config.log(f"disc {d['disc']!r} was set aside in quick mode; full recovery of title(s) {prev.get('titles')} now")
    elif prev_result == "deferred-recovery" and config.overnight_now():
        # Only the titles that weren't finished; the deferred ones start at tier 3 (tiers 1-2 already failed).
        slow = prev.get("slow_only") or []
        resume = dict(prev, skip_tier1=slow, skip_tier2=slow)
        config.log(f"overnight window: finishing title(s) {prev.get('titles') or 'all'} of the disc whose slow "
                   "recovery tiers were deferred")
    elif prev_result == upgrade.QUESTION:
        decision = prev.get("decision")
        if decision == "upgrade":
            resume = {"result": upgrade.QUESTION, "upgrade": prev}
            config.log(f"disc {d['disc']!r}: upgrade answered yes; replacing {prev.get('library_file')}")
        elif decision != "keep":
            # No answer yet: the disc stays in the drive and the question stays open. Asked again only when the
            # disc is taken out and put back in.
            if not drive.still_in_tray(fp):
                drive.mark_in_tray(fp)
                notify.notify("Upgrade this film?", prev.get("text") or f"{prev.get('name')}: a better copy is in the drive.",
                              actions=["upgrade", "keep"], context={"fp": fp})
            maintenance.maybe_start(); return 0
    elif prev_result == "no-feature" and not drive.still_in_tray(fp):
        # Taken out and put back: read it again, in case this version finds its main program (short features were
        # skipped before 1.1.0) or a name was saved for it since.
        config.log(f"disc {d['disc']!r} had nothing to rip last time; looking at its titles again")
    elif prev_result == "films-next":
        config.log(f"disc {d['disc']!r}: on to its next film")
    elif prev_result == upgrade.EXPIRED and not drive.still_in_tray(fp):
        config.log(f"disc {d['disc']!r} is back; its upgrade question wasn't answered before it was taken out")
    elif ((prev or {}).get("titles_left") and (prev_result not in WAITING_RESULTS or prev_result == "needs-films")
          and not drive.still_in_tray(fp)):
        # A disc with more than one film, put back in: the films not ripped last time are offered again, or ripped
        # if they've been named since. Also when it was waiting for their names and was put back between two polls
        # (before, it was then left alone as "handled already", neither ripped nor ejected).
        config.log(f"disc {d['disc']!r} is back; title(s) {prev['titles_left']} weren't ripped last time")
    elif (prev_result == "crashed" and int(prev.get("crashes") or 0) < MAX_CRASHES
          and not drive.still_in_tray(fp)):
        config.log(f"disc {d['disc']!r} is back after an error ({prev.get('error', '')}); trying again")
    elif prev_result in RETRY_WHEN_BACK and not drive.still_in_tray(fp):
        # Nothing was ripped (not enough space, the library offline): put back in, it's tried again.
        config.log(f"disc {d['disc']!r} is back after {prev_result} ({prev.get('when', '')}); trying again")
    elif prev_result == "no-space" and enough_space(prev) is not False:
        config.log(f"disc {d['disc']!r}: " + ("there's enough disk space now; ripping it" if enough_space(prev) else
                                             "set aside for disk space before; trying again"))
    elif prev is not None:
        # Already handled while it sits in the drive: say so, once each time it's read (a disc that waits isn't
        # read again every poll), so a disc that's left alone is never a mystery.
        if prev_result == "no-space":
            config.log(f"disc {d['disc']!r}: still not enough disk space ({space_text(prev)}); it's ripped once there "
                       "is, or take it out and put it back")
        elif prev_result == "crashed":
            config.log(f"disc {d['disc']!r}: stopped by an error ({prev.get('error', '')}, {prev.get('when', '')}); "
                       + ("take it out and put it back to try again" if int(prev.get("crashes") or 0) < MAX_CRASHES
                          else "use Rip again on the settings screen to try again"))
        elif prev_result in RETRY_WHEN_BACK:
            config.log(f"disc {d['disc']!r}: not ripped ({prev_result}, {prev.get('when', '')}); take it out and put "
                       "it back to try again")
        else:
            config.log(f"disc {d['disc']!r} was handled already ({prev_result or 'no result'}, {prev.get('when', '')}); "
                       "not ripping it again. To rip it again, use Rip again on the settings screen")
        maintenance.maybe_start()
        return 0  # already handled this disc while it sits in the tray
    drive.mark_in_tray(fp)
    library.CURRENT_FP = fp
    # An answered upgrade question; also kept by a disc whose upgrade was set aside for recovery or retry.
    up = (resume or {}).get("upgrade")
    progress.progress(disc=d["disc"], disc_name=disc.get(2, ""), kind=kind, stage="Reading the disc", force=True)
    history.start()
    def done(result, eject_it=False, extra=None):
        extra = dict(extra or {})
        state_result = extra.pop("_state_result", None)    # a film of several: history says "ripped", the disc goes on
        history.write(fp, d["disc"], disc.get(2, ""), kind, result)
        entry = {"when": datetime.datetime.now().isoformat(timespec="seconds"), "result": state_result or result, **extra}
        if library.REVIEW_WRITTEN: entry["review_files"] = list(library.REVIEW_WRITTEN)
        if result == "needs-recovery": entry["mode"] = "quick"
        elif result == "needs-retry": pass
        elif resume and resume.get("result") in ("needs-retry", upgrade.QUESTION):
            entry.pop("staged", None)   # a retry or upgrade that stopped early is recorded like a new disc
        elif resume and result not in RESUME_FINISHED:
            # Back for recovery but stopped before it was filed (library down, no space, waiting for a name, a
            # failed copy...): keep the set-aside titles, so "Try again" in the settings screen resumes recovery
            # instead of starting over. A rip that worked but didn't copy keeps its staging file for the next try.
            entry.update(set_aside=True, titles=resume.get("titles") or [], name=resume.get("name", ""))
            if resume.get("tier1_failed") is not None: entry["tier1_failed"] = resume["tier1_failed"]
            if resume.get("slow_only"): entry["slow_only"] = resume["slow_only"]
            if "staged" not in entry and resume.get("staged"): entry["staged"] = resume["staged"]
        else:
            entry.pop("staged", None)   # only kept for a disc that will be resumed
        try:
            # Read again under the lock right before saving, so a re-queue or edit made in the settings screen
            # during a long rip is kept.
            config.record_result(fp, entry); RECORDED.add(fp)
        except config.StateCorrupt as e:
            state_corrupt_alert(e)
        if result in ("ripped", "tv-ripped", "tv-review") and not state_result and not config.DRY and archive.enabled(kind):
            ok_, msg = archive.backup_disc(d, d["disc"], kind)
            config.log(f"archive: {msg}")
            if not ok_: notify.notify("Disc backup not saved", f"{d['disc']}: {msg}. The rips themselves are fine.", chime=False)
        if result in ("ripped", "tv-ripped") and not config.DRY:
            n = library.cleanup_old_review_copies(fp)
            if n: notify.notify("Old review copies removed", f"{d['disc']}: {n} earlier file(s) in the review folder were "
                         "replaced by this rip and deleted.", chime=False)
        if eject_it: drive.eject()
    if up:
        record = done
        def done(result, eject_it=False, extra=None):
            # Until the upgrade is settled, the disc's entry keeps the answered question, so recovery, a retry, the
            # night run or "Rip again" still replaces the library copy instead of making a second one.
            if result not in UPGRADE_SETTLED:
                extra = dict(extra or {}, upgrade={k: v for k, v in up.items() if k != "upgrade"})
            return record(result, eject_it, extra)
    config.log(f"disc in drive {d['index']}: label={d['disc']!r} name={disc.get(2,'')!r} titles={len(tlist)} kind={kind}")
    if prev_result == upgrade.QUESTION and (prev or {}).get("decision") == "keep":
        config.log(f"upgrade question for {prev.get('name')}: keep the library copy; ejecting")
        notify.notify("Kept the library copy", f"{prev.get('name')}: the copy in the library stays. Disc ejected.", chime=False)
        return done("kept-library-copy", eject_it=True, extra={"name": prev.get("name", ""),
                                                                "library_file": prev.get("library_file", "")})

    if kind == "tv":
        return tv.handle_tv(d, disc, fp, main, done, label_text, tlist, resume=resume)
    minlen = int(config.c("general", "min_length_sec", "2700"))
    short = detect.short_feature(tlist)[1] if kind == "none" else []
    if kind == "none" and not short:
        mins = int(config.c("general", "short_feature_min_sec", "900")) // 60
        notify.notify("Disc not ripped", f"'{d['disc']}': no title longer than {mins} min and no episodes found. To rip "
                      f"its longest title anyway, name the disc on {where_to_answer()}.")
        return done("no-feature")
    if kind == "movie" and main and main["secs"] < minlen and not (po and po["kind"] == "movie"):
        config.log(f"short feature: title {main['id']} ({detect.length_text(main['secs'])}) is much longer and larger "
                   f"than the disc's other titles; ripping it as the movie")

    if o and detect.parse_override(o)["kind"] == "skip":
        config.log("override SKIP"); return done("skip-override", eject_it=True)
    po = detect.parse_override(o) if o else None
    films = detect.distinct_features(tlist, disc.get(1, "")) if kind == "movie" else []
    if po and po["kind"] == "films" and len(films) >= 2:
        # Titles named in the FILMS: line are ripped even when the layout didn't count them (a short film, or one
        # sharing a clip with another): you said they're films.
        seen = {t["id"] for t in films}
        extra = [t for t in tlist if t["id"] in po["films"] and t["id"] not in seen]
        if extra:
            config.log("FILMS: also ripping title(s) " + ", ".join(str(t["id"]) for t in extra) + ", named for this disc")
            films = sorted(films + extra, key=lambda t: t["id"])
    elif po and po["kind"] == "films":
        # You said which titles are films: take them as they are, also when their segment maps can't tell them
        # apart. Before, such a disc fell through to the one-movie path with no name (2026-12-26: "/Movies/.mkv").
        named = sorted((t for t in tlist if t["id"] in po["films"]), key=lambda t: t["id"])
        if named:
            config.log("FILMS: saved for this disc; ripping titles " + ", ".join(str(t["id"]) for t in named)
                       + (" (the disc's layout didn't show them as different films)" if not films else ""))
            films = named
        else:
            notify.notify("Disc needs a name", f"'{d['disc']}': the films saved for it are titles "
                          f"{', '.join(map(str, sorted(po['films'])))}, which this disc doesn't have. Name it again on "
                          f"{where_to_answer()}. The disc stays in the drive.", actions=["name"])
            return done("no-name", extra={"reason": "the saved films' titles aren't on this disc"})
    if len(films) >= 2 or (films and po and po["kind"] == "films"):
        r = films_step(d, disc, fp, films, po, prev, done)
        if r[0] == "return": return r[1]
        _, main, po, done = r
    names = [po["name"]] if po and po["name"] else detect.candidate_names(disc, d["disc"])
    if not names:
        notify.notify("Disc needs a name", f"Couldn't read a title from '{d['disc']}'. Name it on {where_to_answer()}. "
                      "The disc stays in the drive.", actions=["name"])
        return done("no-name", extra={"reason": f"no title on the disc, only the label {d['disc']}"})

    if kind == "none":
        # No feature-length title, and no title among the shorter ones clearly is the main program: ask which.
        info_c = [detect.candidate_info(t) for t in short]
        first = info_c[0]
        notify.notify("Which title is the movie?",
                      f"{names[0]}: no title is longer than {minlen // 60} min. Is title {first['id']} ({first['length']}) "
                      f"the main feature? Pick one on {where_to_answer()}. The disc stays in the drive and isn't read "
                      "again until you do.", actions=["name"])
        return done("needs-title", extra={"candidates": info_c, "name": names[0],
                                          "reason": f"no title is longer than {minlen // 60} min"})
    # Decoy titles: some Blu-rays hide the film among look-alike playlists. Use the title saved with the disc's
    # name, else the one whose segments play in order; if that can't be told, ask.
    main, cands, sure_main = detect.pick_main(tlist, main, po.get("title") if po else None)
    if cands: config.log("look-alike main titles: " + ", ".join(f"{t['id']} (order score {detect.order_score(t)})" for t in cands))
    if not sure_main:
        info_c = [detect.candidate_info(t) for t in cands]
        ids = ", ".join(str(c["id"]) for c in info_c)
        notify.notify("Which title is the movie?",
                      f"{names[0]}: {len(cands)} titles look like the main feature ({ids}), so autorip didn't guess. "
                      f"Pick one on {where_to_answer()}. The disc stays in the drive and isn't read again until you do.",
                      actions=["name"])
        return done("needs-title", extra={"candidates": info_c, "name": names[0],
                                          "reason": f"{len(cands)} titles look like the movie"})

    nas_ok = library.mount_nas() and library.nas_ready(library.lib_root(), alert=False)
    lib = library.nas_movies_dir() if nas_ok else ""
    name = names[0]
    has_year = bool(re.search(r"\(\d{4}\)$", name))
    jf_name, year = (None, None) if has_year else detect.jellyfin_lookup_year(name)
    if not jf_name and not has_year:
        jf_name, year = tmdb.tmdb_movie(name)          # optional: TMDB knows the proper title and year
    if jf_name: name = jf_name
    m = re.search(r"\((\d{4})\)$", name)
    if m: year, name = int(m.group(1)), name[:m.start()].strip()
    status, info_ = detect.check_library(name, lib, year)
    config.log(f"library check '{name}' ({year}): {status} {info_ or ''}")
    # A name saved for this exact disc (fp:...) is the user saying which film it is, and so is a FILMS: line saved
    # for its label, which names each title by number. A near match to a different library film ("Cinderella (2015)"
    # / "Cinderella Signature Collection", "Trolls (2016)" / "Trolls Holiday (2017)") then doesn't stop it. A plain
    # name saved for a label still does: other discs may share the label. An exact match ("present") always does,
    # and a file already at the destination is never overwritten (the copy reports "exists").
    ov = detect.load_overrides()
    named = (fp and ov.get("fp:" + fp.lower())) or (po and po.get("film_of") and
                                                    detect.find_override(ov, fp, d["disc"], disc.get(2, ""), sets=False))
    if status == "ambiguous" and named:
        config.log(f"'{name}' was named for this disc; treating the near match {info_ or ''} as a different film")
        status, info_ = "absent", None
    if up:
        status = "upgrade"           # answered: replace the library copy
    elif status in ("present", "ambiguous") and not resume and nas_ok:
        q = upgrade.question(name, status, info_, lib, disc, main)
        if q:
            # The disc is better than the library copy: ask, and keep the disc in the drive until answered.
            notify.notify("Upgrade this film?", q["text"], actions=["upgrade", "keep"])
            return done(upgrade.QUESTION, extra=q)
    if status == "absent" and not up and not po and not jf_name and lib:
        series = detect.series_entries(name, lib)
        if series:
            config.log(f"'{name}' looks like a numbered film of a series the library names by title: {series}")
            notify.notify("Disc needs a name", f"{name}: the label looks like film {detect.title_key(name)[1]} of a series "
                          f"you have ({', '.join(series[:4])}), but doesn't say which film. Name it on "
                          f"{where_to_answer()}. The disc stays in the drive.", actions=["name"])
            return done("needs-name", extra={"kind": "movie", "series": series, "name": name,
                                             "reason": "doesn't say which film of the series it is"})
    if status == "present" and not resume:   # a resumed disc may already have its other edition filed
        notify.notify("Already in library", f"{name} is already in the Movies library ({info_})." +
                      ("" if (po or {}).get("film_of") else " Ejected."))
        return done("present", eject_it=True)
    if status in ("ambiguous", "unknown"):
        hint = ""
        if status == "ambiguous" and any(detect.episode_unsure(name, t) for t in info_ or []):
            # A name that still starts with "<series> Episode N" would be unsure again.
            hint = (" Use the film's own title, without the series name and episode number (for example "
                    "\"The Empire Strikes Back\" rather than \"Star Wars Episode V The Empire Strikes Back\"), or the "
                    "library entry's name if it's that film.")
        if status == "ambiguous":
            matches = list(info_ or [])[:8]
            reason = "may already be in the library as " + ", ".join(matches[:3])
            text = (f"{name} may already be in your library ({', '.join(matches[:3])}). Not ripped. If it's a "
                    f"different film, give it its full name on {where_to_answer()}.")
        else:
            matches, reason = [], f"library unreadable ({info_})"
            text = f"{name}: couldn't check the library ({info_}). Not ripped. Name it on {where_to_answer()}."
        notify.notify("Disc needs a decision", text + hint, actions=["name"])
        return done(status, extra={"name": name, "matches": matches, "reason": reason})
    if not nas_ok:
        notify.notify("Disc not ripped", f"{library.lib_word()} not reachable."); return done("nas-down")

    folder = detect.safe_fs(f"{name} ({year})" if year else name)
    dest_dir = os.path.join(lib, folder)
    found = library.title_folder(lib, folder) if lib and not up else None
    if found and os.path.normpath(found) != os.path.normpath(dest_dir):
        config.log(f"'{folder}' has a folder in the library already: {found}; filing the rip there")
        dest_dir = found
    if up:
        # The new copy goes where the old one is, under its name, so the library entry and artwork keep working.
        old = up.get("library_file") or ""
        folder = os.path.splitext(os.path.basename(old))[0] or folder
        dest_dir = os.path.dirname(old) or dest_dir
    # Editions: rip each version of the film when asked to (setting, or "editions=both" saved with the disc's name)
    want_editions = (po.get("editions") if po else None) or (config.c("movies", "editions") or "longest")
    extra = detect.editions(tlist, main) if want_editions == "both" and not up else []
    if up:
        jobs = [(main, upgrade.dest_for(up["library_file"]))]
    elif extra:
        names_by_id = detect.edition_names([main] + extra)
        jobs = [(t, os.path.join(dest_dir, detect.edition_file(folder, names_by_id[t["id"]]) + ".mkv"))
                for t in sorted([main] + extra, key=lambda x: x["secs"])]
        config.log("editions: " + ", ".join(f"title {t['id']} = {names_by_id[t['id']]} ({t['secs']//60} min)" for t, _ in jobs))
    else:
        jobs = [(main, os.path.join(dest_dir, folder + ".mkv"))]
    short = fragment_of_longer(tlist, main)
    if short and not up:
        # Never file a piece of the film, or an extra, under the film's name (2026-12-21: Toy Story's 20-minute
        # segment became "Toy Story (1995).mkv"). It goes to review, named as what it is.
        dest = os.path.join(library.nas_review_dir(), "too short", folder, f"{folder} - title {main['id']}.mkv")
        config.log(f"title {main['id']} ({main['secs'] // 60} min) is much shorter than title {short['id']} "
                   f"({short['secs'] // 60} min) on this disc: it goes to review, not the library: {dest}")
        jobs = [(main, dest)]

    staging = config.path("general", "staging_dir"); os.makedirs(staging, exist_ok=True)
    total = sum(t["bytes"] for t, _ in jobs)
    need = total + int(config.c("general", "staging_reserve_gb", "15")) * 2**30
    if library.free_bytes(staging) < need or library.free_bytes(library.lib_root()) < total * 1.05:
        return no_space(name, need, total * 1.05, done)
    for t, dest in jobs:
        config.log(f"ripping: title {t['id']} ({t['secs']//60} min, {t['bytes']/2**30:.1f} GiB) -> {dest}")
    if config.DRY:
        config.log("(dry-run: rip/copy skipped)"); return done("dry-run")

    t0 = time.time()
    replaced = None
    saved, deferred, deferred_ids, need_recovery, retry, last_retry = [], [], [], [], [], None
    copy_failed = []   # (title id, label, result, staged): a failed copy doesn't stop the disc's other editions
    # Back for recovery or another try: only the titles listed in the earlier record (the others were saved).
    redo = set((resume or {}).get("titles") or ())
    rctx = {"skip_tier1": set((resume or {}).get("skip_tier1") or ()), "skip_tier2": set((resume or {}).get("skip_tier2") or ())}
    overnight = (resume or {}).get("result") == "deferred-recovery"
    try:
        for t, dest in jobs:
            label = os.path.splitext(os.path.basename(dest))[0]
            if redo and t["id"] not in redo:
                config.log(f"title {t['id']} was saved on the earlier run; skipping"); continue
            progress.progress(title=label, detail="")
            rr = reuse_staged(resume, staging, t["id"])
            if rr:
                config.log(f"title {t['id']}: the rip from the earlier try is still in staging; copying it instead of "
                           f"ripping again: {rr['file']}")
            else:
                rr = recovery.rip_with_recovery(d, t, os.path.join(staging, folder),
                                                int(config.c("general", "min_length_sec", "2700")),
                                                disc.get(2, "") or name, rctx)
            if rr["status"] == "deferred":
                deferred.append(label); deferred_ids.append(t["id"]); continue
            if rr["status"] == "needs-recovery":
                need_recovery.append(t["id"]); continue
            src = rr["file"]
            if not src:
                if rr.get("not_read_error"):   # not a damaged disc: eject, and try again when it's put back in
                    retry.append(t["id"]); last_retry = rr; continue
                recovery.recovery_alert(name, rr); return done("rip-failed")
            if rr["tier"] >= 3 and not rr.get("reused"): recovery.recovery_alert(name, rr)
            # Remembered on a resumed disc, so that "Try again" after a failed copy copies this file instead of
            # ripping it again.
            staged = {"staged": {str(t["id"]): {"file": src, "tier": rr["tier"], "status": rr["status"],
                                                "recovered": rr["recovered"]}}}
            if rr["recovered"]:
                dest = os.path.join(library.nas_review_dir(), "recovered", folder, label + f" (recovered tier {rr['tier']}).mkv")
                config.log(f"recovered rip goes to review: {dest}")
            tracks.set_default_tracks(src)
            if up and not rr["recovered"]:
                res, kept = upgrade.replace_file(src, up["library_file"], dest)
                if res == "ok":
                    replaced = {"old": up["library_file"], "kept_at": kept, "new": dest}
                elif kept:   # the copy failed and the old file couldn't be put back: say where it is
                    notify.notify("Library copy moved aside", f"{label}: the new copy failed ({res}) and the old file "
                                  f"couldn't be moved back. It is safe at {kept}; move it back to {up['library_file']}.")
                    staged["replaced"] = {"old": up["library_file"], "kept_at": kept, "new": ""}
            else:
                res = library.copy_to_nas(src, dest)
                dest = library.MOVED.pop(dest, dest)      # moved during the copy, finished where it went
            if res == "nas-stalled":
                return done("nas-stalled", extra=staged)   # alert already sent; staging kept, no eject
            if res == "exists" and overnight and not up:
                # Finishing a deferred disc whose entry predates the title list: this file is the one this disc
                # saved in the day, not a different film.
                config.log(f"{dest} was saved by this disc's daytime run; keeping it")
                library.drop_staging(src); saved.append(dest); continue
            if res != "ok":
                notify.notify("Copy failed" if res != "exists" else f"Already on {library.lib_word()}",
                              f"{label}: {res}. Staging copy kept." + (" The library copy wasn't changed." if up else ""))
                copy_failed.append((t["id"], label, res, staged)); continue
            library.drop_staging(src)        # only reached after the size check passed
            library.after_copy(dest)
            saved.append(dest)
    finally:
        recovery.recovery_cleanup(rctx, name)
    # Failed copies are tried again with the titles that were set aside or deferred ("exists": a file of that name is
    # already in the library, which trying again won't change, so it isn't).
    again = [c for c in copy_failed if c[2] != "exists"]
    if need_recovery:
        notify.notify("Disc needs recovery", f"{name} has read errors. Quick mode doesn't retry, so it was ejected and "
                      "listed under Needs recovery. Switch to Full recovery and put it back in when you're away.")
        return done("needs-recovery", eject_it=True,
                    extra={"titles": need_recovery + retry + [c[0] for c in again], "tier1_failed": need_recovery,
                           "name": name})
    if retry:
        recovery.recovery_alert(name, last_retry)
        return done("needs-retry", eject_it=True, extra={"titles": retry + [c[0] for c in again], "name": name})
    if deferred:
        # Like a TV disc: the deferred editions and the failed copies are both finished overnight.
        return recovery.defer_disc(done, name, deferred, titles=deferred_ids, failed_titles=[c[0] for c in again],
                                   failed=[c[1] for c in again])
    if copy_failed:
        return done("copy-" + copy_failed[0][2], extra=copy_failed[0][3])
    library.refresh_media_servers()
    mins = int((time.time() - t0) / 60)
    if up:
        return upgrade_done(done, up, replaced, saved, mins)
    what = folder if len(saved) == 1 else f"{folder} ({len(saved)} editions)"
    notify.notify("Rip complete", f"{what} saved to the Movies library in {mins} min. Disc ejected.",
                  actions=["show"], context={"path": saved[0]})
    return done("ripped", eject_it=True)

def upgrade_done(done, up, replaced, saved, mins):
    name = up.get("name", "")
    fmt = (up.get("disc") or {}).get("format") or "better"
    old_fmt = upgrade.NAMES.get((up.get("library") or {}).get("rank"), "old")
    info = {"name": name, "library_file": up.get("library_file", "")}
    if replaced:
        info["replaced"] = replaced
        kept = replaced.get("kept_at")
        config.log(f"upgrade done: {replaced['new']}" + (f"; the old copy is kept at {kept}" if kept else ""))
        notify.notify("Upgraded", f"{name}: the {fmt} copy replaced the {old_fmt} copy in {mins} min. "
                      + (f"The old file was moved to {kept} and is kept until you delete it in the settings screen, "
                         "once the new copy plays. " if kept else "") + "Disc ejected.",
                      actions=["show"], context={"path": replaced["new"]})
        return done("upgraded", eject_it=True, extra=info)
    # Recovered with errors: it went to the review folder and the library copy wasn't touched.
    notify.notify("Not upgraded", f"{name}: the disc had read errors, so the recovered rip went to the review folder "
                  f"({saved[0] if saved else ''}) and the {old_fmt} copy in the library was left as it is. Disc ejected.")
    return done("upgrade-review", eject_it=True, extra=info)

# Results that wait for an answer (the disc stays in the drive and isn't read again until then).
RETRY_WHEN_BACK = {"no-space", "nas-down"}   # stopped before ripping: tried again when the disc goes back in

def no_space(name, staging_need, library_need, done, kind_extra=None):
    """Not enough space to rip the disc: recorded with what it needs, so it's ripped once there's room (checked
    while it sits in the drive) or when it's put back in. 2026-12-25: a disc set aside for space was put back after
    88 GB were freed and was skipped without a word, because no-space counted as handled for good."""
    staging = config.path("general", "staging_dir")
    have_s, have_l = library.free_bytes(staging), library.free_bytes_quick(library.lib_root())
    need = {"need_staging": int(staging_need), "need_library": int(library_need)}
    short = []
    if have_s < staging_need: short.append(f"staging has {have_s / 2**30:.0f} GB free, needs {staging_need / 2**30:.0f} GB")
    if have_l is not None and have_l < library_need:
        short.append(f"{library.lib_word().lower()} has {have_l / 2**30:.0f} GB free, needs {library_need / 2**30:.0f} GB")
    why = "; ".join(short) or "not enough disk space"
    config.log(f"{name}: not enough disk space ({why}); ripped once there is, or when the disc is put back in")
    notify.notify("Disc not ripped", f"{name}: not enough disk space ({why}). The disc stays in the drive and is "
                  "ripped once there's room.")
    return done("no-space", extra=dict(kind_extra or {}, name=name, reason=why, **need))

def enough_space(prev):
    """Whether there's now room for a disc set aside for space: True or False when its record says what it needs,
    None for an older record, which doesn't say."""
    ns, nl = (prev or {}).get("need_staging"), (prev or {}).get("need_library")
    if not isinstance(ns, int) or not isinstance(nl, int): return None
    try:
        staging = config.path("general", "staging_dir"); os.makedirs(staging, exist_ok=True)
        if library.free_bytes(staging) < ns: return False
    except OSError: return False
    have = library.free_bytes_quick(library.lib_root())
    return have is not None and have >= nl

def space_text(prev):
    if not isinstance((prev or {}).get("need_staging"), int): return (prev or {}).get("reason") or "needs more room"
    return (f"needs {prev['need_staging'] / 2**30:.0f} GB free for staging and "
            f"{prev['need_library'] / 2**30:.0f} GB in the {library.lib_word().lower()}")

FILMS_LEFT = "films-left"     # a disc with several films taken out before they were all ripped

def settle_left_drive(in_drive):
    """Records of discs that are no longer in the drive (in_drive: the fingerprint of the disc in it, or None)
    that only make sense while their disc is in it. 2026-12-22: questions and half-done double features from
    days before stayed open, so Home Assistant showed an upgrade question for discs long gone, and a name typed
    for a new disc went to an old one.
    - an upgrade question: see upgrade.settle_left (answered keep: settled; unanswered: asked again when back);
    - films-next (the next film named, to rip on the next pass): films-left; put back in, the films not ripped
      yet are ripped or offered again (titles_left).
    Read first without the lock, so a poll with nothing to settle doesn't write the state file."""
    try: st = config.load_state()
    except config.StateCorrupt: return
    def stale(fp, e):
        return fp != in_drive and isinstance(e, dict) and (
            e.get("result") == "films-next" or (e.get("result") == upgrade.QUESTION and e.get("decision") != "upgrade"))
    if not any(stale(fp, e) for fp, e in st.items()): return
    def change(st):
        out = upgrade.settle_left(st, in_drive)
        now = datetime.datetime.now().isoformat(timespec="seconds")
        for fp, e in st.items():
            if fp != in_drive and isinstance(e, dict) and e.get("result") == "films-next":
                e["result"], e["left_drive"] = FILMS_LEFT, now
                out.append(fp)
        return out
    try: changed = config.update_state(change)
    except config.StateCorrupt: return
    for fp in changed:
        config.log(f"disc {fp.split('|')[0]!r} is no longer in the drive; its open question is closed")

WAITING_RESULTS = {"needs-title", "needs-name", "needs-films", "no-name", "ambiguous", "unknown", upgrade.QUESTION}
# A film of a disc with several counts as done with these; the disc then goes on to its next film.
FILM_DONE = {"ripped", "present", "copy-exists", "upgraded", "upgrade-review", "kept-library-copy", "dry-run"}

def films_step(d, disc, fp, films, po, prev, done):
    """A disc with two or more different films (a double feature). Each film is ripped and filed on its own, under
    the name saved for it (FILMS: 0=Name (Year) | 1=Name (Year)), one per pass: the disc's entry keeps which titles
    are ripped, which are left and which you said not to rip, so the next pass (or the disc put back in later) goes
    on where it stopped. A film with no name yet is asked about; nothing is dropped without a word.
    Returns ("return", exit code) or ("film", main title, movie name for it, done) to rip one film now."""
    ids = [t["id"] for t in films]
    p = prev or {}
    infos = {t["id"]: detect.candidate_info(t) for t in films}
    config.log(f"{len(films)} different films on this disc: " + "; ".join(
        f"title {t['id']} ({detect.length_text(t['secs'])}, {t.get('chapters') or 0} chapters)" for t in films))
    chosen = dict(po["films"]) if po and po["kind"] == "films" else {}
    if po and po["kind"] == "movie" and po.get("title") is not None and po["name"]:
        chosen.setdefault(po["title"], po["name"])        # one film picked and named for this disc
    ripped = {i for i in p.get("titles_ripped") or () if i in ids}
    waiting = p.get("result") in ("needs-films", "films-next")
    skipped = {i for i in p.get("titles_skipped") or () if i in ids} if waiting else set()   # until it's taken out
    mode = (config.c("movies", "multiple_films") or "ask").lower()
    if mode == "longest" and not chosen and not ripped:
        main = max(films, key=lambda t: (t["secs"], t["bytes"]))
        config.log(f"multiple_films = longest: ripping title {main['id']} only")
        record = done
        def done_longest(result, eject_it=False, extra=None):
            got = {main["id"]} if result in FILM_DONE else set()
            return record(result, eject_it, dict(extra or {}, titles_ripped=sorted(got),
                                                 titles_left=[i for i in ids if i not in got]))
        return ("film", main, po, done_longest)
    def state(r):
        return {"titles_ripped": sorted(r), "titles_left": [i for i in ids if i not in r],
                "titles_skipped": sorted(skipped & set(ids))}
    todo = [t for t in films if t["id"] not in ripped | skipped]
    nxt = next((t for t in todo if chosen.get(t["id"])), None)
    disc_name = (detect.candidate_names(disc, d["disc"]) or [d["disc"]])[0]
    if nxt is None:
        if not todo:      # every film ripped or passed over
            return ("return", done("ripped" if ripped else "skip-override", eject_it=True,
                                   extra=dict(state(ripped), name=disc_name)))
        cands = [infos[t["id"]] for t in todo]
        lines = "; ".join(f"title {c['id']}: {c['length']}, {c['chapters']} chapters, {c['gb']} GB" for c in cands)
        if ripped:
            text = (f"{disc_name}: title(s) {', '.join(map(str, sorted(ripped)))} ripped. Still to name: {lines}. Name "
                    f"each film on {where_to_answer()}, or choose not to rip it. The disc stays in the drive.")
        elif skipped:
            text = (f"{disc_name}: title(s) {', '.join(map(str, sorted(skipped)))} left out. "
                    + (f"1 film left to name: {lines}. " if len(todo) == 1 else f"{len(todo)} films left to name: {lines}. ")
                    + f"Name it on {where_to_answer()}, or choose not to rip it. The disc stays in the drive.")
        else:
            text = (f"{disc_name}: {len(films)} different films on this disc ({lines}), so autorip didn't pick one. "
                    f"Name each film on {where_to_answer()}, or choose not to rip it. The disc stays in the drive.")
        notify.notify("Which films are on this disc?" if len(todo) > 1 else "Name this film", text, actions=["name"])
        reason = (f"{len(films)} different films on this disc" if len(todo) == len(films) else
                  "1 film left to name" if len(todo) == 1 else f"{len(todo)} films left to name")
        return ("return", done("needs-films", extra=dict(state(ripped), candidates=cands, name=disc_name, reason=reason)))
    tid = nxt["id"]
    config.log(f"film {ids.index(tid) + 1} of {len(films)}: title {tid} as {chosen[tid]!r}")
    record = done
    def done_film(result, eject_it=False, extra=None):
        r = ripped | ({tid} if result in FILM_DONE else set())
        more = [t for t in films if t["id"] not in r | skipped]
        ex = dict(extra or {}, **state(r))
        if result in FILM_DONE and more:
            # This film is filed: the disc stays in, and the next pass rips the next named film or asks.
            return record(result, False, dict(ex, _state_result="films-next", name=disc_name, film_result=result))
        if result in FILM_DONE and result != "dry-run":
            # The last film is filed: every film on the disc is ripped or was in the library already (or you said
            # not to rip it). Ejected whatever way this last film ended.
            config.log(f"disc {d['disc']!r}: all {len(films)} films done (title(s) {', '.join(map(str, sorted(r)))} "
                       f"ripped or in the library" + (f", {', '.join(map(str, sorted(skipped)))} not to rip" if skipped else "")
                       + "); ejecting")
            eject_it = True
        return record(result, eject_it, ex)
    return ("film", nxt, {"kind": "movie", "name": chosen[tid], "title": tid, "editions": None, "film_of": ids},
            done_film)

# Outcomes that settle an answered upgrade. Any other result keeps the answer in the disc's entry.
UPGRADE_SETTLED = {"upgraded", "upgrade-review"}

# Outcomes that settle a disc that came back for recovery. Any other result keeps its set-aside titles.
RESUME_FINISHED = {"upgraded", "upgrade-review", "ripped", "tv-ripped", "tv-review", "tv-partial", "rip-failed", "copy-exists", "present",
                   "skip-override", "no-feature", "deferred-recovery"}

def reuse_staged(resume, staging, tid):
    """A resumed movie title whose rip failed to copy last time: that file, if it is still in staging."""
    s = (resume or {}).get("staged") or {}
    s = s.get(str(tid)) or {}
    f = s.get("file") or ""
    root = os.path.realpath(staging) + os.sep
    if not f or not os.path.realpath(f).startswith(root) or not os.path.isfile(f) or os.path.getsize(f) == 0:
        return None
    return {"tid": tid, "file": f, "tier": int(s.get("tier") or 1), "status": s.get("status") or "clean",
            "recovered": bool(s.get("recovered")), "errors": [], "notes": [], "why": "", "reused": True}

def where_to_answer():
    """Where to pick a title or name a disc, in a notification."""
    if homeassistant.enabled(): return "the Disc Autorip page in Home Assistant or its settings screen"
    return "the settings screen"

def idle_chores():
    """No disc to work on: the drive is empty, or its disc waits for you."""
    try: mkvkey.check()                # once a day: has MakeMKV's key expired, or will it this week?
    except Exception as e: config.log(f"MakeMKV key check failed: {e!r}")
    if homeassistant.enabled() and not homeassistant._addon():
        try: updates.latest()          # once a day (cached): for Home Assistant's update list
        except Exception as e: config.log(f"update check failed: {e!r}")
    maintenance.maybe_start()          # idle drive: a good moment for checksums and compression

def waiting_on_user(prev):
    """True when reading the disc again would change nothing (the same as _run_locked's "already handled" ways
    out): it waits for an answer, a name, the tray to be opened, or has been dealt with. False when there is work:
    a disc set aside for full recovery (which ejects it in quick mode, or resumes), deferred recovery in the
    overnight window, or an answered upgrade question."""
    r = (prev or {}).get("result")
    if r == "needs-recovery": return False
    if r == "deferred-recovery": return not config.overnight_now()
    if r == upgrade.QUESTION: return not prev.get("decision")
    if r == "films-next": return False        # a disc with several films: the next one is named and ready
    if r == "no-space": return enough_space(prev) is False    # read again once there's room (an older record,
                                                                 # without what it needs: once, to find out)
    return True

def needs_recovery_reminder(fp, name):
    """A disc set aside in quick mode was put back while still in quick mode: eject it and say what to do.
    At most once every 10 minutes per disc, in case the eject doesn't work."""
    marker = os.path.join(config.STATE_DIR, "needs-recovery-reminder.json")
    try:
        with open(marker) as f: seen = json.load(f)
    except Exception:
        seen = {}
    if time.time() - seen.get(fp, 0) < 600: return
    seen[fp] = time.time()
    try: config.save_json_atomic(marker, seen)
    except OSError: pass
    config.log(f"{name}: needs full recovery but quick mode is on; ejecting")
    notify.notify("Switch to Full recovery first", f"{name} is waiting for full recovery. Switch disc-autorip to "
                  "Full recovery (I'm away), then put the disc back in.")
    drive.eject()

def state_corrupt_alert(e):
    name = os.path.basename(config.path("general", "state_file"))
    if e.blocked:
        config.log(f"NOT ripping: {e}. Allow disc-autorip to use that folder (Check permissions in disc-autorip).")
        if e.new_backup:
            notify.notify("Disc history blocked", f"Access to {name} was blocked, so discs won't be ripped. Open "
                          "disc-autorip and choose Check permissions.")
        return
    config.log(f"NOT ripping: {e}. Fix the file or move it away; autorip won't overwrite your disc history.")
    if e.new_backup:
        notify.notify("Disc history unreadable", f"{name} can't be read, so discs won't be ripped until it's fixed or "
                      "removed. " + ("A copy was kept next to it. " if e.backup else "") + "Open disc-autorip for details.")

def _makemkv_key_set():
    try: return "app_Key" in config.read_file(recovery.MM_SETTINGS)
    except OSError: return False
