"""Disc reports: what a disc looked like to the title picker, saved for a bug report.

Guessing which titles to rip is where real discs go wrong (Big Hero 6's four language versions looked like a TV
disc's play-alls). Every disc read leaves a small layout file in state/discs: its label and MakeMKV's name for it,
and for each title its length, size, chapters, playlist, segment order, audio languages and video size, plus what
was picked and with which settings. No video, no file paths, no drive serial numbers.

"Save disc report" in the settings screen (or `autorip --disc-report`) hands it over with a blank "expected" for
what should have been picked. Filled in and added to tests/discs, it becomes a test: tests/test_disc_reports.py
replays every report there through detect.classify()."""
import datetime, hashlib, json, os
from . import config, detect

DIR = os.path.join(config.STATE_DIR, "discs")
KEEP = 300
FORMAT = 1
SETTINGS = (("general", "min_length_sec", "2700"), ("general", "short_feature_min_sec", "900"),
            ("general", "tv_episode_min_sec", "900"),
            ("general", "tv_episode_min_count", "3"))

def _path(fp):
    return os.path.join(DIR, hashlib.sha1(fp.encode("utf-8", "replace")).hexdigest()[:16] + ".json")

def _title(t):
    return {"id": t["id"], "secs": t.get("secs", 0), "bytes": t.get("bytes", 0), "chapters": t.get("chapters", 0),
            "file": t.get("file", ""), "name": t.get("name", ""), "seg_order": list(t.get("seg_order") or []),
            "audio_langs": sorted(t.get("audio_langs") or []), "video": t.get("video") or {},
            # MakeMKV's own fields and the streams in order (audio order, default flags, track names), for discs
            # whose titles differ only there, such as a short's English, French and Spanish playlists
            "tinfo": t.get("tinfo") or {}, "stream_info": t.get("stream_info") or []}

def picked_ids(kind, main):
    if kind == "movie" and main: return [main["id"]]
    if kind == "tv" and main: return [t["id"] for t in main]
    return []

def save(fp, label, disc_name, disc_type, tlist, label_tv, force_movie, kind, main):
    """After the disc is classified. Never raises: a report is never worth a failed rip."""
    try:
        os.makedirs(DIR, exist_ok=True)
        config.save_json_atomic(_path(fp), {
            "format": FORMAT, "version": config.__version__,
            "when": datetime.datetime.now().isoformat(timespec="seconds"),
            "fingerprint": fp, "label": label, "disc_name": disc_name, "disc_type": disc_type,
            "label_says_tv": label_tv, "force_movie": bool(force_movie),
            "settings": {f"{s}.{k}": config.c(s, k, d) for s, k, d in SETTINGS},
            "picked": {"kind": kind, "titles": picked_ids(kind, main)},
            "titles": [_title(t) for t in tlist]})
        _prune()
    except Exception as e:
        config.log(f"disc report not saved: {e!r}")

def _prune():
    files = sorted((os.path.join(DIR, f) for f in os.listdir(DIR) if f.endswith(".json")), key=os.path.getmtime)
    for p in files[:-KEEP]:
        try: os.remove(p)
        except OSError: pass

def load(fp):
    try:
        with open(_path(fp), encoding="utf-8") as f: return json.load(f)
    except (OSError, ValueError):
        return None

def latest():
    try: files = [os.path.join(DIR, f) for f in os.listdir(DIR) if f.endswith(".json")]
    except OSError: return None
    for p in sorted(files, key=os.path.getmtime, reverse=True):
        try:
            with open(p, encoding="utf-8") as f: return json.load(f)
        except (OSError, ValueError): continue
    return None

def report(fp=None):
    """The report to share, or None if this disc hasn't been read since reports began."""
    r = load(fp) if fp else latest()
    if not r: return None
    try: r["result"] = (config.load_state().get(r["fingerprint"]) or {}).get("result", "")
    except Exception: r["result"] = ""
    r.setdefault("expected", {"kind": None, "titles": None,
                              "notes": "What should have been ripped: kind movie or tv, and the title numbers."})
    return r

def filename(r):
    safe = detect.safe_fs(r.get("label") or "disc").replace(" ", "_")[:60] or "disc"
    return f"disc-report-{safe}.json"

def tlist_of(r):
    """The title list detect.classify() takes, rebuilt from a report."""
    return [dict(t, segments=frozenset(t.get("seg_order") or []), seg_order=list(t.get("seg_order") or []),
                 audio_langs=frozenset(t.get("audio_langs") or []), video=t.get("video") or {},
                 file=t.get("file", ""), name=t.get("name", ""), chapters=t.get("chapters", 0), bytes=t.get("bytes", 0))
            for t in sorted(r["titles"], key=lambda x: (x["secs"], x.get("bytes", 0)), reverse=True)]

def replay(r):
    """(kind, [title ids]) as this version picks them for the report's disc, with the report's settings."""
    saved = {}
    try:
        for key, val in (r.get("settings") or {}).items():
            s, k = key.split(".", 1)
            if not config.CFG.has_section(s): config.CFG.add_section(s)
            saved[(s, k)] = config.CFG.get(s, k, fallback=None)
            config.CFG.set(s, k, str(val))
        tlist = tlist_of(r)
        kind, main = detect.classify(tlist, r.get("label_says_tv") or False, force_movie=r.get("force_movie", False))
        films = detect.distinct_features(tlist, r.get("disc_type") or "") if kind == "movie" else []
        if len(films) >= 2: return "films", [t["id"] for t in films]      # a double feature: each film on its own
    finally:
        for (s, k), v in saved.items():
            if v is None: config.CFG.remove_option(s, k)
            else: config.CFG.set(s, k, v)
    return kind, picked_ids(kind, main)
