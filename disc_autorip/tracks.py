"""Which audio and subtitle tracks to keep."""
import json, os, re, subprocess
from . import config, tv

# ---- which audio and subtitle tracks to keep ----
LANG_LIST = re.compile(r"^[a-z]{3}(\s*,\s*[a-z]{3})*$")

def _langs(key):
    v = config.c("tracks", key).lower()
    return [x.strip() for x in v.split(",") if x.strip()] if v and LANG_LIST.match(v) else []

def track_selection(tinfo):
    """MakeMKV selection rule (app_DefaultSelectionString) for this title, or None to leave MakeMKV's own.
    Untagged tracks (video, and audio without a language) are always kept. If the title has no audio in any
    wanted language, all its audio is kept, so a title never comes out silent."""
    audio = _langs("audio_languages")
    smode = (config.c("tracks", "subtitle_mode") or "all").lower()
    subs = _langs("subtitle_languages")
    if not audio and smode == "all": return None
    parts = ["-sel:all", "+sel:nolang"]
    have = set((tinfo or {}).get("audio_langs") or ())
    if audio and (not have or have & set(audio)):
        parts.append("+sel:(audio&(" + "|".join(audio) + "))")
    else:
        if audio: config.log(f"title {(tinfo or {}).get('id')}: no audio in {', '.join(audio)} (has {', '.join(sorted(have))}); keeping all audio")
        parts.append("+sel:audio")
    if smode == "all": parts.append("+sel:subtitle")
    elif smode == "languages" and subs: parts.append("+sel:(subtitle&(" + "|".join(subs) + "))")
    parts.append("-sel:mvcvideo")
    return ",".join(parts)

def has_video_and_audio(f):
    """True/False from mkvmerge -J; None if it can't tell (mkvmerge missing or unreadable file)."""
    try:
        r = subprocess.run([tv.MKVMERGE, "-J", f], capture_output=True, text=True, timeout=120)
        kinds = [t.get("type") for t in json.loads(r.stdout).get("tracks", [])]
        return "video" in kinds and "audio" in kinds
    except Exception:
        return None

# ---- which tracks play by default (mkvpropedit edits the file in place; nothing is re-copied) ----
def _mkvpropedit():
    return config.find_tool("mkvpropedit")

EXTRA_AUDIO = re.compile(r"comment|descri|narrat|\bAD\b", re.I)

def default_audio_langs():
    """The languages to look for, in order, for the default audio: the audio languages kept, else default_audio
    (English unless changed; empty leaves the disc's own default)."""
    keep = _langs("audio_languages")
    if keep: return keep
    v = (config.c("tracks", "default_audio", "eng") or "").strip().lower()     # not in an older config.ini: English
    return [v] if LANG_LIST.match(v) else []

def default_track_edits(info, audio_langs, sub_mode):
    """mkvpropedit arguments that make the main audio track in the first preferred language the disc has the
    default (a disc can flag a dubbed track as its default, as Disney double features do with French), and set up
    subtitles: 'forced' -> the forced subtitle (preferring the audio language) shows by default, 'none' -> no
    subtitle shows by default, 'first' -> the first wanted-language subtitle shows. [] = nothing to change."""
    tracks = info.get("tracks", [])
    def lang(t): return (t.get("properties", {}).get("language") or "").lower()
    def num(t): return t.get("properties", {}).get("number")
    args = []
    audio = [t for t in tracks if t.get("type") == "audio"]
    pick = None
    for want in audio_langs:
        same = [t for t in audio if lang(t) == want]
        # the main track in that language: not a commentary or audio description; then the most channels (a
        # 5.1 DTS-HD track over a 2.0 one), the first of those
        main = [t for t in same if not EXTRA_AUDIO.search(t.get("properties", {}).get("track_name") or "")] or same
        if main:
            pick = max(main, key=lambda t: t.get("properties", {}).get("audio_channels") or 0); break
    if pick:
        for t in audio:
            args += ["--edit", f"track:@{num(t)}", "--set", f"flag-default={1 if t is pick else 0}"]
    subs = [t for t in tracks if t.get("type") == "subtitles"]
    if subs and sub_mode in ("forced", "none", "first"):
        chosen = None
        if sub_mode == "forced":
            forced = [t for t in subs if t.get("properties", {}).get("forced_track")
                      or "forced" in (t.get("properties", {}).get("track_name") or "").lower()]
            pref = lang(pick) if pick else (audio_langs[0] if audio_langs else "")
            chosen = next((t for t in forced if lang(t) == pref), forced[0] if forced else None)
        elif sub_mode == "first":
            wanted = _langs("subtitle_languages") or audio_langs
            chosen = next((t for w in wanted for t in subs if lang(t) == w), subs[0])
        for t in subs:
            args += ["--edit", f"track:@{num(t)}", "--set", f"flag-default={1 if t is chosen else 0}"]
            if t is chosen and sub_mode == "forced": args += ["--set", "flag-forced=1"]
    return args

def set_default_tracks(path):
    """Apply the default-track settings to a ripped file before it is copied. Never fails the rip."""
    audio, sub_mode = default_audio_langs(), (config.c("tracks", "default_subtitles") or "keep").lower()
    if not config.cb("tracks", "set_defaults", True) or (not audio and sub_mode == "keep"): return False
    if not os.path.exists(_mkvpropedit()) or not os.path.exists(tv.MKVMERGE): return False
    try:
        info = json.loads(subprocess.run([tv.MKVMERGE, "-J", path], capture_output=True, text=True, timeout=120).stdout)
        args = default_track_edits(info, audio, sub_mode)
        if not args: return False
        r = subprocess.run([_mkvpropedit(), path] + args, capture_output=True, text=True, timeout=300)
        config.log(f"default tracks set on {os.path.basename(path)}" if r.returncode == 0
                   else f"mkvpropedit failed on {path}: {(r.stderr or r.stdout).strip()[:200]}")
        return r.returncode == 0
    except Exception as e:
        config.log(f"default tracks not set on {path}: {e}"); return False
