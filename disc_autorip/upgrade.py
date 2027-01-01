"""Better copy of a film you already have: ask before replacing it.

When a movie disc matches a film in the library, the library file is probed with ffprobe and compared with the
disc. If the disc is clearly better (a DVD in the library and a Blu-ray or 4K disc in the drive, or a Blu-ray in
the library and a 4K disc in the drive), autorip asks instead of ejecting, and leaves the disc in the drive:

  * the question is recorded in state/processed.json (result "upgrade-question"), so a restart doesn't lose it
    or ask twice;
  * it is sent as a notification (the menu-bar app's has Upgrade / Keep buttons) and shown at the top of the
    settings screen and in the menu-bar menu. Neither needs Home Assistant, the terminal or an AI agent;
  * the answer is written into the same entry ("decision"), by the app, the settings screen or
    `autorip.py --answer FINGERPRINT upgrade|keep`. No answer means the question stays open.

Upgrade rips the main feature and copies it into the film's folder under the library file's name, so the
library entry and its artwork keep working. The old file is moved first to <review folder>/replaced/, which the
library scan skips, and is never deleted by autorip: you delete it from the settings screen once the new copy
plays. If the copy fails, the old file is moved back.
"""
import datetime, json, os, re, subprocess
from . import config, detect, host, library

QUESTION = "upgrade-question"
KEPT = "kept-library-copy"
EXPIRED = "question-expired"   # unanswered, and the disc left the drive: asked again when it is back
CHOICES = ("upgrade", "keep")
NAMES = {1: "DVD", 2: "Blu-ray", 3: "4K UHD Blu-ray"}

def enabled():
    return config.cb("movies", "ask_to_upgrade", True)

def rank(w, h):
    """1 = standard definition (DVD), 2 = HD (720p/1080p, Blu-ray), 3 = 4K. 0 = unknown."""
    w, h = int(w or 0), int(h or 0)
    if not w or not h: return 0
    if w >= 3000 or h >= 1600: return 3
    if w >= 1200 or h >= 700: return 2
    return 1

def res_text(w, h):
    if not w or not h: return ""
    if rank(w, h) == 3: return "4K"
    if rank(w, h) == 2: return f"{h}p" if h in (720, 1080) else f"{w}x{h}"
    return f"{w}x{h}"

def _drutil_type():
    if not host.MAC: return ""
    try:
        out = subprocess.run(["drutil", "status"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    for line in out.splitlines():
        if "Type:" in line: return line.split("Type:", 1)[1].strip()
    return ""

def disc_quality(disc, main):
    """What the inserted disc is: {"rank", "format", "w", "h", "codec", "type"}. The main title's video size
    decides; MakeMKV's disc type (CINFO 1) and then drutil's media type are used when the size is missing."""
    v = main.get("video") or {}
    typ = (disc.get(1) or "").strip()
    r = rank(v.get("w"), v.get("h"))
    if not r:
        t = (typ or _drutil_type()).lower()
        r = 3 if ("uhd" in t or "ultra hd" in t) else 2 if ("blu" in t or "bd" in t) else 1 if "dvd" in t else 0
    return {"rank": r, "format": NAMES.get(r, ""), "w": v.get("w") or 0, "h": v.get("h") or 0,
            "codec": v.get("codec") or "", "type": typ}

def probe(path):
    """The library file's first video stream via ffprobe: {"w", "h", "codec", "size", "rank"}, or None."""
    ffprobe = config.find_tool("ffprobe")
    if not os.path.exists(ffprobe):
        config.log("upgrade check: ffprobe not found (install ffmpeg), so the library copy's quality is unknown")
        return None
    try:
        r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height,codec_name:format=duration:format_tags=title", "-of", "json", path],
                           capture_output=True, text=True, timeout=120)
        j = json.loads(r.stdout or "{}")
        st = (j.get("streams") or [{}])[0]
        fmt = j.get("format") or {}
        try: secs = float(fmt.get("duration") or 0)
        except ValueError: secs = 0.0
        tag = str(((fmt.get("tags") or {}).get("title")) or "").strip()
        w, h = int(st.get("width") or 0), int(st.get("height") or 0)
        size = os.path.getsize(path)
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        config.log(f"upgrade check: couldn't probe {path}: {e}")
        return None
    if not w or not h:
        config.log(f"upgrade check: ffprobe found no video size in {path}"); return None
    return {"w": w, "h": h, "codec": st.get("codec_name") or "", "size": size, "rank": rank(w, h),
            "secs": secs, "title_tag": tag}

def _videos_in(folder):
    """The main video file(s) in a title folder: those at least half the size of the biggest (not extras)."""
    vids = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d.lower() not in detect.IGNORE_DIRS and not d.startswith(".")]
        for f in files:
            if os.path.splitext(f)[1].lower() in detect.VIDEO_EXT and not f.startswith("._"):
                p = os.path.join(root, f)
                try: vids.append((os.path.getsize(p), p))
                except OSError: pass
    if not vids: return []
    big = max(s for s, _ in vids)
    return sorted(p for s, p in vids if s >= big / 2)

def generic_file(stem):
    """A file name that says nothing about the film: "title_t00", "B1_t00", "movie", "VIDEO_TS"."""
    return bool(detect.GENERIC.match(stem) or re.match(r"^([a-z]\d_)?(title_?)?t?\d{1,3}$", stem, re.I)
                or len(detect.lib_norm(stem)) < 3)

def fits(name, folder, stem):
    """A video file in a matched folder is this film's copy: its name is this film's (or nearly), or the folder's,
    or says nothing. Not when it names another film: "Lord of The Rings/The Fellowship of the Ring (2001).mp4"
    isn't The Two Towers (2026-12-31: replaced by it, because the folder's name matched)."""
    if generic_file(stem): return True
    if detect.sequel_conflict(name, stem): return False           # "Toy Story (1995)" isn't Toy Story 2
    n, s = detect.norm(name), detect.lib_norm(stem)
    return (detect.same_title(name, stem) or detect.near_name(n, s)
            or (folder and (detect.same_title(folder, stem) or detect.near_name(detect.lib_norm(folder), s))))

def library_files(name, matched, lib_dir):
    """The library file(s) behind a library check's match: the matched names (a file name or a title folder)
    plus anything that is exactly the same title as name. In a matched folder, only files that fit this film
    (fits): a series folder holding another film of the series gives none."""
    want = set(matched if isinstance(matched, list) else [matched] if matched else [])
    files, other = set(), []
    for disp, rel in detect.library_index(lib_dir) or []:
        if disp not in want and not detect.same_title(name, disp): continue
        p = os.path.join(lib_dir, rel)
        if rel.endswith(os.sep):
            for f in _videos_in(p):
                stem = os.path.splitext(os.path.basename(f))[0]
                if fits(name, disp, stem): files.add(f)
                else: other.append(f)
        elif fits(name, "", disp): files.add(os.path.normpath(p))
        else: other.append(os.path.normpath(p))
    if other: config.log(f"upgrade check: {', '.join(other[:4])} name(s) another film than {name!r}; not its copy")
    return sorted(files)

def mismatch(name, files0, lib, main):
    """Why the library file isn't this disc's film, or "": its title tag names another film, or its length is far
    from the disc's main title (more than 10 minutes and 10%)."""
    tag = lib.get("title_tag") or ""
    stem = os.path.splitext(os.path.basename(files0))[0]
    if tag and not generic_file(tag) and not fits(name, stem, tag):
        return f"its title tag is “{tag}”"
    secs, want = lib.get("secs") or 0, main.get("secs") or 0
    if secs and want and abs(secs - want) > max(600, 0.1 * want):
        return f"it's {round(secs / 60)} min long and the disc's film {round(want / 60)} min"
    return ""

def gb(n):
    return f"{n / 1e9:.1f} GB"

def question(name, status, matched, lib_dir, disc, main):
    """The upgrade question for this disc, or None (no single library file, unknown quality, or the library copy
    is as good). Logged either way, so the log says why a disc was or wasn't asked about."""
    if not enabled() or not lib_dir: return None
    unsure = [m for m in (matched if isinstance(matched, list) else [matched]) if m and detect.episode_unsure(name, m)]
    if unsure:
        config.log(f"upgrade check: '{name}' may or may not be {unsure}; asking for a name, not offering an upgrade")
        return None
    files = library_files(name, matched, lib_dir)
    if len(files) != 1:
        if files: config.log(f"upgrade check: {len(files)} library files match ({', '.join(files[:4])}); not asking")
        return None
    lib = probe(files[0])
    dq = disc_quality(disc, main)
    if not lib or not dq["rank"]:
        config.log("upgrade check: quality unknown " + ("(disc)" if lib else "(library copy)") + "; not asking"); return None
    why = mismatch(name, files[0], lib, main)
    if why:
        config.log(f"upgrade check: {files[0]} doesn't look like {name!r} ({why}); not offering to replace it")
        return None
    config.log(f"upgrade check: library {files[0]} is {lib['w']}x{lib['h']} {lib['codec']} ({gb(lib['size'])}); "
               f"disc is {dq['format'] or '?'} {dq['w']}x{dq['h']} {dq['codec']}")
    if dq["rank"] <= lib["rank"]: return None
    shown = os.path.splitext(os.path.basename(files[0]))[0]
    disc_res = res_text(dq["w"], dq["h"])
    text = (f"{name} is in the library as a {NAMES[lib['rank']]} ({lib['w']}x{lib['h']}, {gb(lib['size'])}). "
            f"This disc is a {dq['format']}" + (f" ({disc_res})" if disc_res and disc_res != "4K" else "") + ". Upgrade?")
    if status != "present":
        text += f" It matched “{shown}”. If that's a different film, name the disc instead."
    return {"name": name, "library_file": files[0], "matched": matched if isinstance(matched, list) else [matched],
            "exact": status == "present", "library": lib, "disc": dq, "title": main["id"], "text": text}

def holding_path(old):
    """Where a replaced file is kept: <review folder>/replaced/<film folder>/<file name>, never over another file."""
    base = os.path.join(library.nas_review_dir(), "replaced", os.path.basename(os.path.dirname(old)))
    p = os.path.join(base, os.path.basename(old))
    stem, ext = os.path.splitext(p); i = 2
    while os.path.exists(p):
        p = f"{stem} ({i}){ext}"; i += 1
    return p

def replace_file(src, old, dest):
    """Move old out of the library, copy src to dest, and move old back if the copy fails.
    Returns (copy result, where the old file is kept or None)."""
    if not os.path.exists(old):
        config.log(f"upgrade: {old} is no longer there; copying the new rip without moving anything")
        return library.copy_to_nas(src, dest), None
    if not library.nas_review_dir():
        config.log("upgrade: no review folder configured, so the old copy has nowhere to go; not replacing it")
        return "move-failed", None
    keep = holding_path(old)
    try:
        os.makedirs(os.path.dirname(keep), exist_ok=True)
        os.rename(old, keep)              # same share: a rename, so nothing is copied or deleted
    except OSError as e:
        config.log(f"upgrade: couldn't move {old} aside ({e}); not replacing it")
        return "move-failed", None
    config.log(f"upgrade: old copy moved from {old} to {keep} (kept until you delete it)")
    res = library.copy_to_nas(src, dest)
    if res != "ok":
        try:
            if not os.path.exists(old): os.rename(keep, old); config.log(f"upgrade: copy {res}; old copy put back at {old}")
        except OSError as e:
            config.log(f"upgrade: copy {res} and the old copy couldn't be put back ({e}); it is at {keep}")
            return res, keep
        return res, None
    return "ok", keep

def dest_for(old):
    """The new file's path: the old file's folder and name, as .mkv."""
    return os.path.splitext(old)[0] + ".mkv"

# ---------------- answers (the menu-bar app, the settings screen, --answer) ----------------
def answer(fp, choice, state_file=None, in_drive=None):
    """Record the answer to an upgrade question. Returns (ok, message).
    keep: with the disc in the drive, the next pass ejects it and records kept-library-copy. With the disc gone
    (ejected, or another disc in), it is settled now: before, the answer waited for a pass that never came, and the
    question stayed open (2026-12-22: two ejected discs' questions, and Keep library copy said there was none).
    upgrade: done when the disc is in the drive (now, or when it's put back in).
    in_drive: whether the disc is in the drive; None = the drive's own record."""
    if choice not in CHOICES: return False, "The answer is upgrade or keep."
    if in_drive is None:
        from . import drive
        in_drive = drive.still_in_tray(fp)
    p = state_file or config.path("general", "state_file")
    with config.state_lock(p):
        try: st = config.read_state_file(p)
        except config.StateCorrupt as e: return False, str(e)
        e = st.get(fp)
        if e and e.get("result") == EXPIRED and choice == "keep": in_drive = False    # already out of the drive
        elif not e or e.get("result") != QUESTION:
            if e and e.get("result") == EXPIRED:
                return False, "That disc was taken out before it was answered. Put it back in to be asked again."
            return False, "That disc has no open upgrade question."
        now = datetime.datetime.now().isoformat(timespec="seconds")
        e["decision"], e["answered"] = choice, now
        if choice == "keep" and not in_drive:
            e["result"], e["when"] = KEPT, now
        config.save_json_atomic(p, st)
    config.log(f"upgrade question for {e.get('name') or fp}: answered {choice}" +
               ("" if in_drive or choice == "upgrade" else " (not in the drive: settled)"))
    if choice == "upgrade":
        return True, ("It will be ripped and the library copy replaced. The old file is kept." if in_drive else
                      "It will be ripped and the library copy replaced when the disc is back in the drive.")
    return True, ("The library copy stays. The disc will be ejected." if in_drive else "The library copy stays.")

def settle_left(st, in_drive):
    """Upgrade questions of discs no longer in the drive (taken out, or another disc in; in_drive: the disc in the
    drive's fingerprint, or None): an answered keep is settled (kept-library-copy); an unanswered one expires, so it
    isn't shown (or answered by Home Assistant's buttons) for a disc that's gone, and is asked again when the disc
    is put back in. An answered upgrade stays: it is done when the disc is back. Changes st; returns the
    fingerprints changed."""
    now = datetime.datetime.now().isoformat(timespec="seconds")
    changed = []
    for fp, e in st.items():
        if fp == in_drive or not isinstance(e, dict) or e.get("result") != QUESTION: continue
        if e.get("decision") == "keep": e["result"] = KEPT
        elif e.get("decision") == "upgrade": continue
        else: e["result"] = EXPIRED
        e["left_drive"] = now
        changed.append(fp)
    return changed

def open_questions(st):
    out = []
    for fp, e in st.items():
        e = e or {}
        if e.get("result") == QUESTION:
            out.append({"fp": fp, "label": fp.split("|")[0], "name": e.get("name", ""), "text": e.get("text", ""),
                        "when": e.get("when", ""), "decision": e.get("decision") or "",
                        "library_file": e.get("library_file", ""), "exact": bool(e.get("exact"))})
    out.sort(key=lambda x: x["when"], reverse=True)
    return out

def kept_copies(st):
    """Old files moved aside by an upgrade and not yet deleted."""
    out = []
    for fp, e in st.items():
        r = (e or {}).get("replaced") or {}
        if r.get("kept_at") and not r.get("deleted") and os.path.exists(r["kept_at"]) and r.get("new"):
            out.append({"fp": fp, "name": (e or {}).get("name", ""), "kept_at": r["kept_at"], "library_file": r.get("new", ""),
                        "when": (e or {}).get("when", "")})
    out.sort(key=lambda x: x["when"], reverse=True)
    return out

def delete_kept(fp, state_file=None):
    """Delete the old copy kept after an upgrade, when you've checked the new one plays. Only the file recorded for
    that disc, and only inside the review folder's replaced/ folder. Returns (ok, message)."""
    p = state_file or config.path("general", "state_file")
    with config.state_lock(p):
        try: st = config.read_state_file(p)
        except config.StateCorrupt as e: return False, str(e)
        r = (st.get(fp) or {}).get("replaced") or {}
        f = r.get("kept_at") or ""
        root = os.path.realpath(os.path.join(library.nas_review_dir() or "/nonexistent", "replaced")) + os.sep
        if not f or r.get("deleted") or not os.path.realpath(f).startswith(root):
            return False, "There's no kept copy for that disc."
        if not r.get("new") or not os.path.isfile(r["new"]):
            return False, "The new copy isn't in the library, so the old one is kept. Move it back by hand."
        try:
            if os.path.exists(f): os.remove(f)
        except OSError as e:
            return False, f"Couldn't delete it: {e}"
        try: os.rmdir(os.path.dirname(f))       # its folder, if now empty
        except OSError: pass
        r["deleted"] = datetime.datetime.now().isoformat(timespec="seconds")
        config.save_json_atomic(p, st)
    config.log(f"upgrade: old copy deleted at your request: {f}")
    return True, "Deleted the old copy."
