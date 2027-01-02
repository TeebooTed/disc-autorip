#!/usr/bin/env python3
"""Settings screen for disc-autorip: a small local web server (Python standard library only).

    python3 autorip.py --settings          (or: python3 autorip_settings.py)

It listens on 127.0.0.1 only, on a random port, and every API call must carry a per-session token that is only
in the page it serves, so other websites open in your browser can't change your settings.

In the Docker image it runs with --listen 0.0.0.0:8765 instead (remote mode): the page is behind a password
(DISC_AUTORIP_UI_PASSWORD, or one made up on first start and saved in DATA/secrets/ui-password), signing in sets
an HttpOnly, SameSite=Strict session cookie, and every API call needs that cookie as well as the token.

What it edits:
  config.ini        all settings; comments and unknown keys are kept (values are replaced line by line)
  overrides.tsv     disc names ("this disc is Show X, Season Y, starting at episode Z")
  keychain          the Home Assistant token, NAS password and Jellyfin key (with /usr/bin/security, never to disk)
  LaunchAgent       installs or removes the background job (via autorip.py --install-agent / --uninstall-agent)

Anything that would stop or disturb a running rip (reinstalling the background job, changing its settings,
rewriting MakeMKV's retry setting) is refused while a rip is running.
"""
import fcntl, http.server, json, os, re, secrets, shutil, socketserver, subprocess, sys, threading, time
import configparser, webbrowser
from urllib.parse import urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from disc_autorip import config as A        # shared helpers: state file locking, keychain, the rip lock
from disc_autorip import detect, permissions, upgrade
from disc_autorip.config import data_dir    # same rule as the ripper: settings, state and logs live here
from disc_autorip.detect import disc_set    # box sets: INUYASHA_S1_D3 -> ("INUYASHA_S1_D#", 3)
from disc_autorip import host               # Linux: keyring, drive, systemd instead of keychain, drutil, launchd
DATA = data_dir()
HOME = DATA
AUTORIP = os.path.join(HERE, "autorip.py")
CONFIG = os.path.join(DATA, "config.ini")
BUSY_MSG = A.BUSY_MSG
EXAMPLE = os.path.join(HERE, "config.example.ini")
UI = os.path.join(HERE, "ui", "index.html")
DASHBOARD = os.path.join(HERE, "ui", "dashboard.html")      # the Tailwind status page, at /dashboard
DASHBOARD_CSS = os.path.join(HERE, "ui", "dashboard.css")   # prebuilt by tools/build-dashboard-css.sh
TOKEN = secrets.token_urlsafe(24)
PY = sys.executable

# ---------------------------------------------------------------- settings schema
# type: bool | int | float | text | path | select. scale: the UI shows value/scale (e.g. seconds as minutes).
F = lambda sec, key, typ, default, **kw: dict(sec=sec, key=key, type=typ, default=default, **kw)
SCHEMA = [
    # Defaults are what the ripper does when a key is missing from config.ini, so the screen never shows
    # a setting as on while the ripper treats it as off.
    F("general", "enabled", "bool", "false"),
    F("general", "dry_run", "bool", "true"),
    F("general", "makemkvcon", "path", host.default_makemkvcon() if host.LINUX else "/Applications/MakeMKV.app/Contents/MacOS/makemkvcon"),
    F("linux", "device", "text", "", pattern=r"^(/dev/[\w./-]+)?$"),
    F("general", "staging_dir", "path", "staging"),
    F("general", "staging_reserve_gb", "int", "15", min=0, max=4000),
    F("general", "cleanup_staging", "bool", "true"),
    F("general", "eject_when_done", "bool", "true"),
    F("general", "unnamed_tv", "select", "review", options=["review", "ask"]),
    F("general", "min_length_sec", "int", "2700", min=60, max=4 * 3600, scale=60),
    F("general", "short_feature_min_sec", "int", "900", min=60, max=4 * 3600, scale=60),
    F("general", "tv_episode_min_sec", "int", "900", min=60, max=4 * 3600, scale=60),
    F("general", "tv_episode_max_sec", "int", "4500", min=60, max=6 * 3600, scale=60),
    F("general", "tv_episode_min_count", "int", "3", min=2, max=50),
    F("general", "tv_cluster_tolerance", "float", "0.15", min=0.01, max=0.9),
    F("general", "split_duration_tolerance", "float", "0.20", min=0.01, max=0.9),
    F("nas", "type", "select", "folder", options=["smb", "folder"]),
    F("nas", "library_folder", "path", ""),
    F("nas", "server", "text", "", pattern=r"^[A-Za-z0-9.\-:\[\]]*$"),
    F("nas", "share", "text", "", pattern=r"^[^/\\]*$"),
    F("nas", "user", "text", "", pattern=r"^[^@/\s]*$"),
    F("nas", "movies_subdir", "text", "Movies", pattern=r"^[^\\]+$"),
    F("nas", "tv_subdir", "text", "TV Shows", pattern=r"^[^\\]*$"),
    F("nas", "review_subdir", "text", "_autorip-review", pattern=r"^[^/\\]+$"),
    F("mqtt", "enabled", "bool", "false"),
    F("mqtt", "host", "text", "", pattern=r"^[A-Za-z0-9.\-:\[\]]*$"),
    F("mqtt", "port", "int", "1883", min=1, max=65535),
    F("mqtt", "username", "text", "", pattern=r"^[^\s]*$"),
    F("mqtt", "password_keychain_service", "text", "mqtt-password", pattern=r"^[A-Za-z0-9._\-]+$"),
    F("mqtt", "tls", "bool", "false"),
    F("mqtt", "tls_insecure", "bool", "false"),
    F("mqtt", "discovery_prefix", "text", "homeassistant", pattern=r"^[A-Za-z0-9_\-/]+$"),
    F("mqtt", "topic_prefix", "text", "disc_autorip", pattern=r"^[A-Za-z0-9_\-/]+$"),
    F("mqtt", "node_id", "text", "", pattern=r"^[A-Za-z0-9_]*$"),
    F("mqtt", "notifications", "bool", "true"),
    F("notify", "enabled", "bool", "false"),
    F("notify", "macos_notification", "bool", "false"),
    F("notify", "home_assistant", "bool", "false"),
    F("notify", "use_app", "bool", "true"),
    F("notify", "ha_url", "text", "", pattern=r"^(https?://[^\s]+)?$"),
    F("notify", "ha_notify_service", "text", "notify.notify", pattern=r"^([a-z0-9_]+\.[a-z0-9_]+)?$"),
    F("notify", "ha_token_keychain_service", "text", "ha-token", pattern=r"^[A-Za-z0-9._\-]+$"),
    F("notify", "local_chime", "bool", "false"),
    F("notify", "local_chime_file", "path", host.default_sound() if host.LINUX else "/System/Library/Sounds/Glass.aiff"),
    F("recovery", "mode", "select", "full", options=["full", "quick"]),
    F("recovery", "retry_count", "int", "20", min=0, max=200),
    F("recovery", "quick_retry_count", "int", "3", min=0, max=200),
    F("recovery", "stall_minutes", "int", "20", min=0, max=24 * 60),
    F("recovery", "tier2", "bool", "true"),
    F("recovery", "tier2_speed", "text", "0=8", pattern=r"^\d+=\d+$"),
    F("recovery", "tier3", "bool", "true"),
    F("recovery", "ddrescue_pass1_max_min", "int", "150", min=5, max=24 * 60),
    F("recovery", "ddrescue_pass2_max_min", "int", "90", min=0, max=24 * 60),
    F("recovery", "admin_prompt", "bool", "true"),
    F("recovery", "slow_tiers_overnight", "bool", "false"),
    F("recovery", "overnight_start", "text", "00:30", pattern=r"^([01]\d|2[0-3]):[0-5]\d$"),
    F("recovery", "overnight_end", "text", "06:30", pattern=r"^([01]\d|2[0-3]):[0-5]\d$"),
    F("quiet", "enabled", "bool", "false"),
    F("quiet", "start", "text", "22:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$"),
    F("quiet", "end", "text", "07:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$"),
    F("recovery", "tier4", "bool", "true"),
    F("recovery", "salvage_skip_sec", "int", "2", min=1, max=120),
    F("recovery", "salvage_max_parts", "int", "25", min=1, max=500),
    F("tmdb", "enabled", "bool", "false"),
    F("tmdb", "episode_titles", "bool", "true"),
    F("tmdb", "language", "text", "en-US", pattern=r"^[a-z]{2}(-[A-Z]{2})?$"),
    F("tmdb", "token_keychain_service", "text", "tmdb-token", pattern=r"^[A-Za-z0-9._\-]+$"),
    F("tracks", "audio_languages", "text", "", pattern=r"^([a-z]{3}(\s*,\s*[a-z]{3})*)?$"),
    F("tracks", "subtitle_mode", "select", "all", options=["all", "none", "languages"]),
    F("tracks", "subtitle_languages", "text", "", pattern=r"^([a-z]{3}(\s*,\s*[a-z]{3})*)?$"),
    F("tracks", "default_subtitles", "select", "keep", options=["keep", "forced", "first", "none"]),
    F("tracks", "default_audio", "text", "eng", pattern=r"^([a-z]{3})?$"),
    F("movies", "editions", "select", "longest", options=["longest", "both"]),
    F("movies", "multiple_films", "select", "ask", options=["ask", "longest"]),
    F("movies", "edition_naming", "select", "plex", options=["plex", "jellyfin"]),
    F("movies", "ask_to_upgrade", "bool", "true"),
    F("plex", "enabled", "bool", "false"),
    F("plex", "url", "text", "", pattern=r"^(https?://[^\s]+)?$"),
    F("emby", "enabled", "bool", "false"),
    F("emby", "url", "text", "", pattern=r"^(https?://[^\s]+)?$"),
    F("kodi", "enabled", "bool", "false"),
    F("kodi", "url", "text", "", pattern=r"^(https?://[^\s]+)?$"),
    F("kodi", "user", "text", "kodi", pattern=r"^[^\s:]*$"),
    F("maintenance", "start", "text", "01:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$"),
    F("maintenance", "end", "text", "06:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$"),
    F("integrity", "enabled", "bool", "true"),
    F("integrity", "verify_every_days", "int", "30", min=1, max=3650),
    F("compress", "enabled", "bool", "false"),
    F("compress", "quality", "int", "60", min=1, max=100),
    F("compress", "min_size_gb", "float", "8", min=0, max=500),
    F("archive", "enabled", "bool", "false"),
    F("archive", "kinds", "select", "all", options=["all", "movie", "tv"]),
    F("updates", "check", "bool", "true"),
    F("jellyfin", "enabled", "bool", "false"),
    F("jellyfin", "url", "text", "", pattern=r"^(https?://[^\s]+)?$"),
    F("jellyfin", "api_key_keychain_service", "text", "jellyfin-api-key", pattern=r"^[A-Za-z0-9._\-]+$"),
    F("jellyfin", "refresh_library_after_rip", "bool", "false"),
    F("hold", "enabled", "bool", "true"),
    F("agent", "label", "text", "local.disc-autorip", pattern=r"^[A-Za-z0-9._\-]+$"),
    F("agent", "poll_interval_sec", "int", "60", min=10, max=3600),
]
BY_ID = {f"{f['sec']}.{f['key']}": f for f in SCHEMA}

def read_cfg():
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(CONFIG)
    out = {}
    for fid, f in BY_ID.items():
        v = cp.get(f["sec"], f["key"], fallback=None)
        out[fid] = (v.strip() if v is not None else f["default"])
    # Older configs have no nas.type / notify.home_assistant: work out what they mean today.
    if not cp.has_option("nas", "type"):
        out["nas.type"] = "smb" if (cp.get("nas", "server", fallback="").strip()) else "folder"
    if not cp.get("agent", "label", fallback="").strip():
        # No label saved: show the one the ripper will use, which may be an existing job set up by hand.
        from disc_autorip import setup as _setup
        out["agent.label"] = _setup.existing_agent_label() or out["agent.label"]
    if not cp.has_option("notify", "home_assistant"):
        out["notify.home_assistant"] = "true" if cp.get("notify", "ha_url", fallback="").strip() else "false"
    return out

STANDALONE = {"recovery.mode", "general.enabled", "general.dry_run"}   # one-click switches (menu bar, top of the screen)

def validate(values):
    """values: {id: raw string or bool}. Returns (clean {id: str}, errors {id: message})."""
    clean, errs = {}, {}
    for fid, raw in values.items():
        f = BY_ID.get(fid)
        if not f: errs[fid] = "unknown setting"; continue
        t = f["type"]
        if t == "bool":
            if isinstance(raw, bool): clean[fid] = "true" if raw else "false"
            elif str(raw).lower() in ("true", "false"): clean[fid] = str(raw).lower()
            else: errs[fid] = "must be on or off"
            continue
        s = str(raw).strip()
        if fid in ("tracks.audio_languages", "tracks.subtitle_languages"): s = re.sub(r"\s*,\s*", ", ", s.lower())
        if "\n" in s or "\r" in s: errs[fid] = "must be one line"; continue
        if t in ("int", "float"):
            try:
                n = float(s) if t == "float" else int(float(s))
                if t == "int" and float(s) != int(float(s)): raise ValueError
            except ValueError:
                errs[fid] = "must be a whole number" if t == "int" else "must be a number"; continue
            if n < f.get("min", -1e18) or n > f.get("max", 1e18):
                errs[fid] = f"must be between {f.get('min')} and {f.get('max')}"; continue
            clean[fid] = str(n); continue
        if t == "select" and s not in f["options"]:
            errs[fid] = "not one of the choices"; continue
        if f.get("pattern") and not re.match(f["pattern"], s):
            errs[fid] = ("use three-letter language codes separated by commas, like eng, jpn" if fid.startswith("tracks.")
                         else "use 24-hour time, like 22:00" if f.get("pattern", "").startswith("^([01]")
                         else "has characters that aren't allowed here"); continue
        clean[fid] = s
    if set(values) <= STANDALONE:
        return clean, errs   # one-click switches: other settings being incomplete mustn't block them
    merged = dict(read_cfg(), **clean)
    if merged["nas.type"] == "smb":
        for k in ("nas.server", "nas.share", "nas.user"):
            if not merged[k] and k not in errs: errs[k] = "needed for a network share"
    elif not merged["nas.library_folder"]:
        errs["nas.library_folder"] = "choose the folder rips are saved to"
    if merged["mqtt.enabled"] == "true" and not merged["mqtt.host"]:
        errs["mqtt.host"] = "needed to connect to Home Assistant"
    if merged["notify.home_assistant"] == "true" and not merged["notify.ha_url"]:
        errs["notify.ha_url"] = "needed to send Home Assistant notifications"
    if merged["tracks.subtitle_mode"] == "languages" and not merged["tracks.subtitle_languages"]:
        errs["tracks.subtitle_languages"] = "list at least one language, or keep all or no subtitles"
    if merged["jellyfin.enabled"] == "true" and not merged["jellyfin.url"]:
        errs["jellyfin.url"] = "needed to use Jellyfin"
    if int(merged["general.tv_episode_min_sec"]) >= int(merged["general.tv_episode_max_sec"]):
        errs["general.tv_episode_max_sec"] = "must be longer than the shortest episode"
    return clean, errs

def update_ini(text, updates):
    """Replace values in an ini file's text, keeping comments, order and keys this screen doesn't know about.
    updates: {(section, key): value}. Missing keys go at the end of their section; missing sections at the end."""
    lines = text.splitlines()
    pending = dict(updates)
    out, sec = [], None
    def flush(section):
        for (s, k), v in list(pending.items()):
            if s == section:
                out.append(f"{k} = {v}"); del pending[(s, k)]
    for line in lines:
        m = re.match(r"^\s*\[([^\]]+)\]\s*$", line)
        if m:
            if sec is not None:
                # put new keys before the blank lines that end the previous section
                tail = []
                while out and not out[-1].strip(): tail.append(out.pop())
                flush(sec); out.extend(tail)
            sec = m.group(1).strip(); out.append(line); continue
        km = re.match(r"^(\s*)([A-Za-z0-9_.\-]+)(\s*[=:]\s*)(.*)$", line)
        if km and sec is not None and (sec, km.group(2)) in pending:
            v, sep = pending.pop((sec, km.group(2))), km.group(3)
            if v and not km.group(4) and sep[:1].isspace() and not sep[-1:].isspace():
                sep += " "                                    # "host =" (empty) -> "host = x", not "host =x"
            out.append(f"{km.group(1)}{km.group(2)}{sep}{v}")
            continue
        out.append(line)
    if sec is not None:
        tail = []
        while out and not out[-1].strip(): tail.append(out.pop())
        flush(sec); out.extend(tail)
    for s in sorted({s for s, _ in pending}):
        if out and out[-1].strip(): out.append("")
        out.append(f"[{s}]"); flush(s)
    return "\n".join(out) + "\n"

def read_config_text():
    """config.ini as it is now, or None if there isn't one yet."""
    try:
        with open(CONFIG, encoding="utf-8") as f: return f.read()
    except FileNotFoundError:
        return None

def restore_config_text(text):
    """Put config.ini back to a read_config_text() snapshot."""
    if text is None:
        try: os.remove(CONFIG)
        except OSError: pass
        return
    tmp = CONFIG + ".tmp-settings"
    with open(tmp, "w", encoding="utf-8") as f: f.write(text)
    os.replace(tmp, CONFIG)

def write_config(clean):
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    if not os.path.exists(CONFIG):
        os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
        if os.path.exists(EXAMPLE): shutil.copyfile(EXAMPLE, CONFIG)
        else:
            with open(CONFIG, "w"): pass
    with open(CONFIG, encoding="utf-8") as f: text = f.read()
    updates = {tuple(fid.split(".", 1)): v for fid, v in clean.items()}
    if ("recovery", "tier2") in updates or ("recovery", "tier3") in updates or ("recovery", "tier4") in updates:
        cur = dict(read_cfg(), **clean)
        # autorip stops after tier 1 when recovery.enabled is false; keep it in step with the tier switches
        updates[("recovery", "enabled")] = "true" if any(cur[f"recovery.tier{n}"] == "true" for n in (2, 3, 4)) else "false"
    new = update_ini(text, updates)
    tmp = CONFIG + ".tmp-settings"
    with open(tmp, "w", encoding="utf-8") as f: f.write(new)
    os.replace(tmp, CONFIG)

# ---------------------------------------------------------------- autorip helpers (subprocess = always fresh config)
def run_autorip(*args, timeout=120):
    try:
        r = subprocess.run([PY, AUTORIP, *args], capture_output=True, text=True, timeout=timeout, cwd=HOME)
        return r.returncode, (r.stdout + r.stderr).strip()
    except subprocess.TimeoutExpired:
        return 1, "timed out"

def checks():
    rc, out = run_autorip("--check", "--json")
    try: return json.loads(out[out.index("{"):])
    except Exception: return {"items": [], "error": out[-400:]}

def cfg_path(fid):
    v = read_cfg()[fid] or BY_ID[fid]["default"]
    v = os.path.expanduser(v)
    return v if os.path.isabs(v) else os.path.join(DATA, v)

def _cfg_file(key, default):
    """A path setting from config.ini, read fresh: ~ expanded, relative to the data folder."""
    cp = configparser.ConfigParser(interpolation=None); cp.read(CONFIG)
    v = os.path.expanduser(cp.get("general", key, fallback=default).strip() or default)
    return v if os.path.isabs(v) else os.path.join(HOME, v)

def state_file(): return _cfg_file("state_file", "state/processed.json")
def overrides_file(): return _cfg_file("overrides_file", "overrides.tsv")
def log_file(): return _cfg_file("log_file", "logs/autorip.log")

def busy():
    """True while a rip holds the lock file."""
    lf = _cfg_file("lock_file", "state/autorip.lock")
    if not os.path.exists(lf): return False
    try:
        with open(lf) as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB); fcntl.flock(f, fcntl.LOCK_UN)
        return False
    except OSError:
        return True

def read_progress():
    """What the running rip is doing (autorip writes state/progress.json). None when nothing is ripping."""
    if not busy(): return None
    try:
        pr = A.read_json(os.path.join(DATA, "state", "progress.json"))
    except Exception:
        return {"stage": "Working", "pct": None}
    pr["age"] = round(time.time() - pr.get("updated", time.time()))
    pr["elapsed"] = round(time.time() - pr.get("started", time.time()))
    return pr

def drive_status():
    if host.LINUX: return host.drive_status()
    try:
        out = subprocess.run(["drutil", "status"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    if "No Media" in out: return "empty"
    return "disc" if "Type:" in out else "unknown"

def tail_log(n=8):
    try:
        with open(log_file(), "rb") as f:
            f.seek(0, 2); size = f.tell(); f.seek(max(0, size - 16384))
            lines = f.read().decode("utf-8", "replace").splitlines()
        return [l for l in lines if l.strip()][-n:]
    except OSError:
        return []

def needs_recovery_discs():
    """Discs set aside in quick mode, waiting to be put back in full mode. Newest first."""
    try: st = A.read_state_file(state_file())
    except A.StateCorrupt: return []
    out = []
    for fp, v in st.items():
        v = v or {}
        if v.get("result") != "needs-recovery" and not v.get("set_aside"): continue
        parts = fp.split("|")
        out.append({"fp": fp, "label": parts[0], "name": v.get("name") or (parts[1] if len(parts) > 1 else ""),
                    "when": v.get("when", ""), "titles": v.get("titles") or [],
                    "stopped": "" if v.get("result") == "needs-recovery" else v.get("result", "")})
    out.sort(key=lambda x: x["when"], reverse=True)
    return out

# A disc in one of these waits for you: a title to pick or a name to give. It stays in the drive and isn't read again.
WAITING = ("needs-title", "needs-films", "needs-name", "no-name", "ambiguous", "unknown")
REASONS = {"needs-title": "Which title is the movie?", "needs-films": "Which films are on this disc?",
           "needs-name": "Which film is it?", "no-name": "Needs a name",
           "ambiguous": "Already in the library?", "unknown": "Couldn't check the library"}

def name_from_fp(fp):
    """The disc's own name (the fingerprint's second field), else its label, cleaned up; "" for a generic one
    like DVD_VIDEO. For records from before the guessed name was kept (rc2)."""
    for raw in fp.split("|")[1::-1] if "|" in fp else [fp]:
        raw = raw.strip()
        if raw and not GENERIC.match(raw): return detect.clean_name(raw)
    return ""

def disc_kind(e):
    """"tv" for a TV disc that waits for a show name, else "movie". rc2 recorded no kind: its movie needs-name
    records have the series list, its TV ones nothing."""
    if e.get("kind") in ("tv", "movie"): return e["kind"]
    return "tv" if e.get("result") == "needs-name" and "series" not in e else "movie"

def disc_id(fp):
    """The short id Home Assistant uses for a disc (homeassistant.qid)."""
    import hashlib
    return hashlib.sha1(fp.encode("utf-8")).hexdigest()[:12]

def disc_in_tray():
    """The fingerprint of the disc in the drive, as the ripper last read it ("" if none or unknown)."""
    try: j = A.read_json(os.path.join(A.STATE_DIR, "in-tray-seen.json"))
    except Exception: return ""
    return (j.get("fp") or "") if isinstance(j, dict) else ""

def recent_discs(limit=14, drive=None):
    """drive: the drive's status if the caller has it (the Home Assistant bridge asks every 10 seconds)."""
    try: st = A.read_state_file(state_file())
    except A.StateCorrupt: return []
    tray = disc_in_tray() if (drive or drive_status()) == "disc" else ""
    out = []
    for fp, v in st.items():
        parts = fp.split("|")
        v = v or {}
        rf = [f for f in v.get("review_files", []) if isinstance(f, str)]
        ds = disc_set(parts[0])
        cands = [dict(c, text=detect.candidate_label(c)) for c in v.get("candidates", []) if isinstance(c, dict)]
        out.append({"fp": fp, "id": disc_id(fp), "label": parts[0], "name": parts[1] if len(parts) > 1 else "",
                    "set": ds[0] if ds else "", "set_disc": ds[1] if ds else 0,
                    "when": v.get("when", ""), "result": v.get("result", ""),
                    "review_files": rf, "candidates": cands, "in_tray": bool(tray) and fp == tray, "kind": disc_kind(v),
                    "guess": v.get("name") if isinstance(v.get("name"), str) and v.get("name") else
                             (name_from_fp(fp) if v.get("result") in WAITING else ""),
                    "reason": v.get("reason", "") if isinstance(v.get("reason"), str) else "",
                    "matches": [m for m in v.get("matches", []) if isinstance(m, str)][:8],
                    "film_pick": v.get("film_pick") if isinstance(v.get("film_pick"), int) else None,
                    "titles_skipped": [i for i in v.get("titles_skipped") or [] if isinstance(i, int)],
                    "titles_ripped": [i for i in v.get("titles_ripped") or [] if isinstance(i, int)]})
    out.sort(key=lambda x: x["when"], reverse=True)
    return out[:limit]

def question_for(d):
    """The question a waiting disc asks, for Home Assistant and notifications."""
    if d.get("result") == "needs-name" and d.get("kind") == "tv": return "Which show is it?"
    return REASONS.get(d.get("result"), d.get("result") or "")

def waiting_disc(drive=None):
    """The disc Home Assistant's Disc name and Movie title answer: the waiting disc in the drive; with the drive
    empty, the last disc read, if it waits. None otherwise.
    Never an older disc: a disc is in the drive but isn't waiting (it was just named and is being read again, or
    it's handled), or a later disc was read since. 2026-12-22: a name typed for a disc just ripped (a TV disc,
    in the review folder) was saved for a double feature from the night before that still waited for a film's
    name. An older waiting disc is answered on the settings screen, where each disc has its own buttons."""
    ds = recent_discs(limit=50, drive=drive)
    hit = next((d for d in ds if d["in_tray"] and d["result"] in WAITING), None)
    if hit: return hit
    if (drive or drive_status()) == "disc": return None
    return ds[0] if ds and ds[0]["result"] in WAITING else None

def _len_of(c):
    return f"title {c.get('id')} ({c.get('length')})" if c.get("length") else f"title {c.get('id')}"

def step_text(w):
    """What a waiting disc needs from you, and where to give it: the question, the disc, then the next step ("Which
    films are on this disc? Cars: 1 film left, title 1 (1h 25m). Pick it in Movie title..."), for Home Assistant's
    Waiting for you and Next step sensors, the settings screen and the menu bar. It changes with each answer."""
    r, cands = w.get("result"), w.get("candidates") or []
    q = "Name this film:" if r == "needs-films" and len(cands) == 1 else question_for(w)
    return f"{q} {_step(w)}"

def _step(w):
    name = w.get("guess") or w.get("name") or w.get("label") or "The disc"
    r = w.get("result")
    cands = w.get("candidates") or []
    if r == "needs-films":
        done = [f"Title {', '.join(map(str, w['titles_ripped']))} ripped." if w.get("titles_ripped") else "",
                f"Title {', '.join(map(str, w['titles_skipped']))} left out." if w.get("titles_skipped") else ""]
        pre = " ".join(x for x in done if x)
        pre = pre + " " if pre else ""
        pick = next((c for c in cands if c.get("id") == w.get("film_pick")), None)
        if pick:
            return f"{name}: {pre}{_len_of(pick).capitalize()} picked. Now type its name (and year) in Disc name."
        if len(cands) == 1:
            return (f"{name}: {pre}1 film left, {_len_of(cands[0])}. Pick it in Movie title to rip it as "
                    f"“{detect.plain_title(name)}”, or type its name (and year) in Disc name.")
        return (f"{name}: {pre}{len(cands)} films to name: " + ", ".join(_len_of(c) for c in cands)
                + ". Pick one in Movie title, then type its name (and year) in Disc name. Or pick Don't rip title N.")
    if r == "needs-title":
        return (f"{name}: {len(cands)} titles look like the movie. Pick the movie's title in Movie title (the one "
                "that plays in order is usually right).")
    if r == "ambiguous":
        lib = ", ".join(w.get("matches") or []) or "a film"
        return (f"{name}: looks like {lib} in your library. If it's a different film, type its full name (and year) "
                "in Disc name. If it's the same film, eject it.")
    if w.get("kind") == "tv":
        return f"{name}: name the show, season and first episode on the settings screen."
    if r == "unknown":
        return f"{name}: couldn't check the library ({w.get('reason') or 'offline'}). Check the library folder, then put the disc back in."
    why = f" ({w['reason']})" if w.get("reason") else ""
    return f"{name}{why}: type the film's name (and year, like Cars (2006)) in Disc name."

def next_step(drive=None):
    """{"state": waiting | ripping | next | idle | off, "text": ..., "fp": ...}: what autorip needs from you now,
    or that it needs nothing. An upgrade question comes first, then a waiting disc, then a rip under way."""
    cfg = read_cfg()
    q = [x for x in upgrade_lists()[0] if not x.get("decision")]
    if q:
        return {"state": "waiting", "fp": q[0]["fp"], "short": f"Upgrade {q[0]['name']}?",
                "text": f"{q[0]['name']}: a better copy is in the drive. Press Upgrade to replace the library copy, "
                        "or Keep library copy."}
    w = waiting_disc(drive)
    if w:
        # text names Home Assistant's controls; short doesn't, for the menu bar and the settings pages, which
        # have their own.
        q1 = "Name this film:" if w["result"] == "needs-films" and len(w.get("candidates") or []) == 1 else question_for(w)
        return {"state": "waiting", "fp": w["fp"], "text": step_text(w),
                "short": f"{q1} {w.get('guess') or w.get('name') or w.get('label')}"}
    pr = read_progress()
    if pr is not None:
        what = pr.get("disc_name") or pr.get("disc") or "a disc"
        pct = f", {pr['pct']:.0f}%" if isinstance(pr.get("pct"), (int, float)) else ""
        left = f", about {round(pr['eta_sec'] / 60)} min left" if isinstance(pr.get("eta_sec"), (int, float)) and pr["eta_sec"] > 0 else ""
        tier = pr.get("tier") if isinstance(pr.get("tier"), int) else 1
        if tier >= 2:     # a damaged disc, climbing the recovery tiers: can take hours
            rec = f"Recovering a damaged disc (tier {tier} of 4). "
            det = f" ({pr['detail']})" if pr.get("detail") else ""
            return {"state": "recovering", "fp": "", "short": "",
                    "text": f"Nothing needed from you. {rec}{pr.get('stage') or 'Working'}: {what}{pct}{left}{det}."}
        return {"state": "ripping", "fp": "", "text": f"Nothing needed from you. {pr.get('stage') or 'Ripping'}: {what}{pct}{left}.", "short": ""}
    if cfg.get("general.enabled") != "true":
        return {"state": "off", "fp": "", "text": "autorip is turned off. Turn it on to rip discs.", "short": ""}
    tray = disc_in_tray() if (drive or drive_status()) == "disc" else ""
    e = next((d for d in recent_discs(limit=50, drive=drive) if d["fp"] == tray), None) if tray else None
    if e and e["result"] == "films-next":
        return {"state": "next", "fp": e["fp"], "text": f"Nothing needed from you. {e.get('guess') or e['label']}: "
                                                          "its next film is ripped within a minute.", "short": ""}
    return {"state": "idle", "fp": "", "text": "Nothing needed from you.", "short": ""}

def write_next_step(drive=None):
    """state/next-step.json, for the menu-bar app, which reads files instead of asking this program."""
    try:
        ns = dict(next_step(drive), updated=round(time.time()))
        A.save_json_atomic(os.path.join(DATA, "state", "next-step.json"), ns)
        return ns
    except Exception:
        return None

def films_value(films):
    """The saved name of a disc with several films: 'FILMS: 0=Name (Year) | 1=Name (Year)'."""
    return "FILMS: " + " | ".join(f"{k}={v}" for k, v in sorted(films.items()))

def pick_film(fp, title_number):
    """A disc with several films: which film the next name is for (Movie title in Home Assistant). Kept with the
    disc in processed.json, so it lasts until the name comes, whatever restarts in between. With only one film
    left to name, picking it is the answer: it's ripped under the disc's own name (its year looked up as for any
    film). Returns (ok, message, ripping)."""
    try: st = A.read_state_file(state_file())
    except A.StateCorrupt: return False, "The disc history can't be read.", False
    e = st.get(fp)
    if e is None: return False, "That disc isn't in the history.", False
    if e.get("result") != "needs-films": return False, "That disc isn't waiting for its films' names.", False
    cands = [c for c in e.get("candidates") or [] if isinstance(c, dict)]
    ids = [c.get("id") for c in cands]
    tn = int(title_number)
    if tn not in ids: return False, f"Title {tn} isn't one of the films still to name ({', '.join(map(str, ids))}).", False
    if len(ids) == 1:
        name = detect.plain_title(e.get("name") or name_from_fp(fp))
        ok, msg = answer_films(fp, e, tn, name, False)
        return ok, msg, ok
    sp = state_file()
    with A.state_lock(sp):
        st = A.read_state_file(sp)
        if fp in st:
            st[fp]["film_pick"] = tn; A.save_json_atomic(sp, st)
    write_next_step()
    c = cands[ids.index(tn)]
    return True, f"Title {tn} ({c.get('length') or ''}) picked. Now type its name (and year) in Disc name.", False

def answer_films(fp, e, title_number, name, skip):
    """A disc with several films: name one of them (saved with the others' names for this exact disc) or say not
    to rip it; the disc is then read again and that film ripped (or the next one asked about). With no title
    number, the name is for the film picked (pick_film), or the only one left."""
    ids = [c.get("id") for c in e.get("candidates") or [] if isinstance(c, dict)]
    if title_number is None and e.get("film_pick") in ids and not skip: title_number = e["film_pick"]
    if title_number is None:
        if len(ids) != 1: return False, "Pick which title (" + ", ".join(map(str, ids)) + ") the name is for first."
        title_number = ids[0]
    tn = int(title_number)
    if tn not in ids: return False, f"Title {tn} isn't one of the films still to name ({', '.join(map(str, ids))})."
    if not skip:
        cur = re.sub(r"\s+", " ", str(name or "")).strip()
        m = re.match(r"^(.*?)\s*\((\d{4})\)$", cur)
        title, year = (m.group(1), m.group(2)) if m else (cur, "")
        if not title: return False, "Give the film's name (and its year if you know it)."
        try: one = override_value({"kind": "movie", "title": title, "year": year})
        except ValueError as err: return False, str(err)
        old = next((o for o in read_overrides() if o["exact"] and o["fp"].lower() == fp.lower()), None)
        p = (old or {}).get("parsed") or {}
        films = dict(p.get("films") or {}) if p.get("kind") == "films" else {}
        if p.get("kind") == "movie" and p.get("title") is not None and p.get("name"): films[p["title"]] = p["name"]
        films[tn] = one
        save_override("fp:" + fp, films_value(films))
    sp = state_file()
    with A.state_lock(sp):
        try: st = A.read_state_file(sp)
        except A.StateCorrupt: return False, "The disc history can't be read."
        cur_e = st.get(fp)
        if cur_e is None: return False, "That disc isn't in the history."
        cur_e["result"] = "films-next"
        cur_e.pop("film_pick", None)
        if skip: cur_e["titles_skipped"] = sorted(set(cur_e.get("titles_skipped") or []) | {tn})
        A.save_json_atomic(sp, st)
    kick_job()
    return True, (f"Title {tn} won't be ripped." if skip else f"Saved “{one}” for title {tn}; it's ripped now.")

def answer_disc(fp, title_number=None, name=None, skip=False):
    """Pick the movie's title and/or name a waiting disc, from Home Assistant or a phone: saved for this exact disc
    (like "Only this disc" in the settings screen), keeping what was saved before, then queued to be read again.
    Returns (ok, message)."""
    try: st = A.read_state_file(state_file())
    except A.StateCorrupt: return False, "The disc history can't be read."
    e = st.get(fp)
    if e is None: return False, "That disc isn't in the history."
    if e.get("result") in ("needs-films", "films-next"): return answer_films(fp, e, title_number, name, skip)
    if skip: return False, "Only a film of a disc with several films can be left out."
    if disc_kind(e) == "tv":
        return False, "That's a TV disc: name the show, season and first episode on the settings screen."
    old = next((o for o in read_overrides() if o["exact"] and o["fp"].lower() == fp.lower()), None)
    p = (old or {}).get("parsed") or {}
    if p.get("kind") not in (None, "movie"): return False, "That disc is named as a TV show; change it in the settings screen."
    # rc2 records have no guessed name: the disc's own name (fingerprint field 2), else its label
    cur = name if name is not None else (p.get("name") or e.get("name") or name_from_fp(fp))
    cur = re.sub(r"\s+", " ", str(cur)).strip()
    m = re.match(r"^(.*?)\s*\((\d{4})\)$", cur)
    title, year = (m.group(1), m.group(2)) if m else (cur, "")
    if not title: return False, "Give the disc a name first (the film's title, and its year if you know it)."
    if title_number is None: title_number = p.get("title")
    if title_number is not None:
        ids = {c.get("id") for c in e.get("candidates") or [] if isinstance(c, dict)}
        if ids and int(title_number) not in ids:
            return False, f"Title {title_number} isn't one of the look-alike titles ({', '.join(map(str, sorted(ids)))})."
    o = {"kind": "movie", "title": title, "year": year, "title_number": "" if title_number is None else str(title_number)}
    if p.get("editions"): o["editions"] = p["editions"]
    try: value = override_value(o)
    except ValueError as err: return False, str(err)
    save_override("fp:" + fp, value)
    requeue(fp)
    return True, f"Saved “{value}” for this disc; it's read again now."

def norm(s):
    s = re.sub(r"\(\d{4}\)", "", s.lower())
    s = re.sub(r"^(the|a|an)\s+", "", s.strip())
    return re.sub(r"[^a-z0-9]+", "", s.replace("&", "and"))

def counters():
    try:
        with open(os.path.join(HOME, "state", "tv_counters.json")) as f: return json.load(f)
    except Exception: return {}

def read_overrides():
    out = []
    try:
        with open(overrides_file(), encoding="utf-8") as f:
            for line in f:
                if line.startswith("#") or "\t" not in line: continue
                k, v = line.rstrip("\n").split("\t", 1); k = k.strip()
                exact = k.lower().startswith("fp:"); whole_set = k.lower().startswith("set:")
                out.append({"key": k, "label": k[3:].split("|")[0] if exact else k[4:] if whole_set else k, "exact": exact,
                            "set": whole_set, "fp": k[3:] if exact else "", "value": v.strip(),
                            "parsed": detect.parse_override(v.strip())})
    except FileNotFoundError:
        pass
    return out

LABEL_OK = re.compile(r"^[^\t\r\n#][^\t\r\n]{0,399}$")
# Same as autorip.GENERIC: labels that many unrelated discs share, so a name can only be tied to the exact disc.
GENERIC = re.compile(r"^(dvd(_?video)?|bdrom|bd_?rom|blu-?ray|logical_volume_id|volume_?\d*|disc\d*|untitled|no ?name|video_ts|movie|\d+)$", re.I)
TEXT_OK = re.compile(r"^[^\t\r\n|]{1,200}$")

def override_value(o):
    kind = o.get("kind")
    if kind == "skip": return "SKIP"
    if kind == "movie":
        t = str(o.get("title", "")).strip(); y = str(o.get("year", "")).strip()
        if not TEXT_OK.match(t): raise ValueError("Enter the movie title.")
        if y and not re.match(r"^(19|20)\d\d$", y): raise ValueError("Year should look like 1999.")
        v = f"{t} ({y})" if y else t
        tn = str(o.get("title_number") or "").strip()
        if tn:
            if not tn.isdigit(): raise ValueError("The title number is a number, like 7.")
            v += f" | title={int(tn)}"
        if o.get("editions") in ("both", "longest"): v += f" | editions={o['editions']}"
        return v
    if kind == "tv":
        show = str(o.get("show", "")).strip()
        if not TEXT_OK.match(show): raise ValueError("Enter the show name.")
        if not detect.safe_fs(show): raise ValueError("The show name needs some letters or numbers.")
        v = f"TV: {show}"
        tmdb = str(o.get("tmdb") or "").strip()
        if tmdb and not tmdb.isdigit(): raise ValueError("That TMDB link isn't valid; search for the show again.")
        season = str(o.get("season", "")).strip()
        if season:
            if not season.isdigit() or not 0 <= int(season) <= 99: raise ValueError("Season is a number from 0 to 99.")
            v += f" | S{int(season):02d}"
            ep = str(o.get("start", "")).strip()
            if ep:
                if not ep.isdigit() or not 1 <= int(ep) <= 999: raise ValueError("First episode is a number from 1 to 999.")
                v += f" | E{int(ep):02d}"
        folder = str(o.get("folder", "")).strip()
        if folder and folder != show:
            if not TEXT_OK.match(folder) or "/" in folder: raise ValueError("The folder name can't contain / or |.")
            if not detect.safe_fs(folder): raise ValueError("The folder name needs some letters or numbers.")
            v += f" | folder: {folder}"
        n = str(o.get("episodes", "")).strip()
        if n:
            if not n.isdigit() or not 1 <= int(n) <= 99: raise ValueError("Episodes on this disc is a number from 1 to 99.")
            v += f" | episodes: {int(n)}"
        if tmdb: v += f" | tmdb={int(tmdb)}"
        return v
    raise ValueError("Choose movie, TV or skip.")

def save_override(label, value):
    p = overrides_file()
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f: lines = f.read().splitlines()
    else:
        lines = ["# Disc label <TAB> what to do. Written by the settings screen; you can edit it by hand too."]
    key = label.strip().lower()
    lines = [l for l in lines if l.startswith("#") or "\t" not in l or l.split("\t", 1)[0].strip().lower() != key]
    if value is not None: lines.append(f"{label.strip()}\t{value}")
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    tmp = p + ".tmp-settings"
    with open(tmp, "w", encoding="utf-8") as f: f.write("\n".join(lines) + "\n")
    os.replace(tmp, p)

def requeue(fp, cleanup=False, forget=False):
    """Forget a disc in processed.json so the next poll processes it again (backs the file up first).
    cleanup=True: once the new rip is safely in the library, autorip deletes the review copies the earlier run
    made (state/pending_cleanup.json). Nothing is deleted now, so a failed re-rip loses nothing.
    A disc set aside in quick mode whose recovery run stopped early (set_aside) goes back to needs-recovery, so it
    resumes where it was; forget=True drops it completely (it is then ripped from the start). A disc whose answered
    upgrade stopped goes back to that answer, so it isn't asked again.
    Read, change and write happen under the same lock the ripper takes to record a result, so neither side can
    overwrite the other's change."""
    p = state_file()
    with A.state_lock(p):
        try: st = A.read_state_file(p)
        except A.StateCorrupt: return False
        if fp not in st: return False
        shutil.copyfile(p, p + ".pre-requeue.bak")
        e = st[fp] or {}
        old_files = [f for f in e.get("review_files", []) if isinstance(f, str)]
        pc = os.path.join(os.path.dirname(p), "pending_cleanup.json")
        try:
            with open(pc) as f: pend = json.load(f)
        except Exception: pend = {}
        if cleanup and old_files: pend[fp] = sorted(set(pend.get(fp, []) + old_files))
        else: pend.pop(fp, None)
        A.save_json_atomic(pc, pend)
        if e.get("upgrade") and not e.get("set_aside") and not forget:
            # An answered upgrade that stopped (failed copy, library down...): back to the answered question, so
            # the disc is upgraded when it's put back in, without being asked again.
            st[fp] = dict(e["upgrade"], result="upgrade-question", decision="upgrade")
        elif e.get("set_aside") and not forget:
            st[fp] = {"when": e.get("when", ""), "result": "needs-recovery", "mode": "quick",
                      "titles": e.get("titles") or [], "name": e.get("name", "")}
            if e.get("staged"): st[fp]["staged"] = e["staged"]   # a finished rip that only needs copying
            if e.get("tier1_failed") is not None: st[fp]["tier1_failed"] = e["tier1_failed"]
            if e.get("slow_only"): st[fp]["slow_only"] = e["slow_only"]
            if e.get("upgrade"): st[fp]["upgrade"] = e["upgrade"]   # an answered upgrade still replaces the old copy
        else:
            del st[fp]
        A.save_json_atomic(p, st)
    kick_job()
    return True

def kick_job():
    """Nudge the background job now instead of waiting for the next poll. No -k: never kill a running rip."""
    cp = configparser.ConfigParser(interpolation=None); cp.read(CONFIG)
    from disc_autorip import setup as _setup
    label = (cp.get("agent", "label", fallback="").strip() or _setup.existing_agent_label() or _setup.DEFAULT_LABEL)
    try:
        if host.LINUX: host.kick_job(label)
        else: subprocess.run(["launchctl", "kickstart", f"gui/{os.getuid()}/{label}"], capture_output=True, timeout=10)
    except Exception: pass

def upgrade_lists():
    """Open upgrade questions, and old copies kept after an upgrade."""
    try: st = A.read_state_file(state_file())
    except A.StateCorrupt: return [], []
    return upgrade.open_questions(st), upgrade.kept_copies(st)

def answer_upgrade(fp, choice):
    ok, msg = upgrade.answer(fp, choice, state_file())
    if ok: kick_job()
    return ok, msg

# ---------------------------------------------------------------- keychain
def _sec_quote(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'

def configparser_get(sec, key):
    cp = configparser.ConfigParser(interpolation=None); cp.read(CONFIG)
    return cp.get(sec, key, fallback="").strip()

def keychain_save(kind, value, existing=""):
    """Store a secret with /usr/bin/security. The secret goes in on stdin (security -i), never on a command line,
    then it is read back and compared so a quoting problem can't leave a wrong password behind.
    For the share password: `-U` updates an existing item's password but keeps its access list, so an item Finder
    made would still make macOS ask "Always Allow" during an unattended mount. When one exists, return
    (None, question) unless existing is "replace" (delete it and add a new one that NetAuthAgent may use) or
    "keep" (update the password only)."""
    if not value or "\n" in value or "\r" in value or len(value) > 4096:
        return False, "That doesn't look like a valid value."
    cfg = read_cfg()
    if host.LINUX: return keyring_save_linux(kind, value, cfg)
    removed_old = False   # set once a Replace has deleted the old share password
    if kind == "ha_token":
        svc = cfg["notify.ha_token_keychain_service"] or "ha-token"
        cmd = f"add-generic-password -U -a disc-autorip -s {_sec_quote(svc)} -l {_sec_quote('disc-autorip Home Assistant token')} -w {_sec_quote(value)}"
        check = ["security", "find-generic-password", "-a", "disc-autorip", "-s", svc, "-w"]
    elif kind == "tmdb_token":
        svc = cfg["tmdb.token_keychain_service"] or "tmdb-token"
        cmd = f"add-generic-password -U -a disc-autorip -s {_sec_quote(svc)} -l {_sec_quote('disc-autorip TMDB key')} -w {_sec_quote(value)}"
        check = ["security", "find-generic-password", "-a", "disc-autorip", "-s", svc, "-w"]
    elif kind in ("plex_token", "emby_key", "kodi_password"):
        sec, key, dflt = {"plex_token": ("plex", "token_keychain_service", "plex-token"),
                          "emby_key": ("emby", "api_key_keychain_service", "emby-api-key"),
                          "kodi_password": ("kodi", "password_keychain_service", "kodi-password")}[kind]
        svc = configparser_get(sec, key) or dflt
        cmd = f"add-generic-password -U -a disc-autorip -s {_sec_quote(svc)} -w {_sec_quote(value)}"
        check = ["security", "find-generic-password", "-a", "disc-autorip", "-s", svc, "-w"]
    elif kind == "nas_password":
        server, user = cfg["nas.server"], cfg["nas.user"]
        if not server or not user: return False, "Save the NAS server and user name first."
        # Every lookup names the SMB protocol ("smb " is the keychain's 4-character code), so a Safari login for the
        # NAS's web admin page, saved under the same server and user, is never matched, replaced or read back.
        find = ["security", "find-internet-password", "-a", user, "-s", server, "-r", SMB_PROTOCOL]
        try: has = subprocess.run(find, capture_output=True, timeout=30).returncode == 0
        except (OSError, subprocess.TimeoutExpired): has = False
        if has and existing not in ("replace", "keep"):
            return None, (f"A password for {user} on {server} is already in your keychain, perhaps saved by Finder. "
                          "Replace it with this one, set up so macOS can connect the share without asking? "
                          "(Cancel keeps the existing entry and only updates its password; macOS may then ask once "
                          "whether NetAuthAgent may use it.)")
        if has and existing == "replace":
            for _ in range(5):   # Finder can leave more than one SMB entry for the same server and user
                d = subprocess.run(["security", "delete-internet-password", "-a", user, "-s", server, "-r", SMB_PROTOCOL],
                                   capture_output=True, text=True, timeout=30)
                if d.returncode != 0: break
                removed_old = True
            if subprocess.run(find, capture_output=True, timeout=30).returncode == 0:
                return False, ("Couldn't remove the existing keychain entry" + (" (some were removed)" if removed_old else "")
                               + ". Delete it in Keychain Access and try again.")
        # -T: let macOS's network-mount agent read it without asking "Always Allow" later, when nobody is there.
        # /usr/bin/security stays on the list so the read-back below works.
        cmd = (f"add-internet-password -U -a {_sec_quote(user)} -s {_sec_quote(server)} -r {_sec_quote(SMB_PROTOCOL)} "
               f"-T {_sec_quote(NETAUTH_APP)} -T /usr/bin/security -w {_sec_quote(value)}")
        check = ["security", "find-internet-password", "-a", user, "-s", server, "-r", SMB_PROTOCOL, "-w"]
    elif kind == "mqtt_password":
        svc = cfg["mqtt.password_keychain_service"] or "mqtt-password"
        cmd = f"add-generic-password -U -a disc-autorip -s {_sec_quote(svc)} -l {_sec_quote('disc-autorip MQTT password')} -w {_sec_quote(value)}"
        check = ["security", "find-generic-password", "-a", "disc-autorip", "-s", svc, "-w"]
    elif kind == "jellyfin_key":
        svc = cfg["jellyfin.api_key_keychain_service"] or "jellyfin-api-key"
        cmd = f"add-generic-password -U -a disc-autorip -s {_sec_quote(svc)} -l {_sec_quote('disc-autorip Jellyfin API key')} -w {_sec_quote(value)}"
        check = ["security", "find-generic-password", "-a", "disc-autorip", "-s", svc, "-w"]
    else:
        return False, "Unknown secret."
    # A replaced entry can't be swapped in atomically (the keychain allows one SMB entry per server and user), so if
    # saving fails after the old entry was deleted, say so plainly: the share has no saved password until it works.
    gone = " The old entry was already removed, so the share has no saved password now: choose Save to keychain again." \
        if removed_old else ""
    try:
        r = subprocess.run(["security", "-i"], input=cmd + "\nquit\n", capture_output=True, text=True, timeout=30)
        back = subprocess.run(check, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"Couldn't reach the keychain ({e.__class__.__name__}).{gone}"
    if back.returncode != 0 or back.stdout.rstrip("\n") != value:
        return False, "The keychain didn't accept it. " + (r.stderr or r.stdout).strip()[:200] + gone
    if kind == "nas_password":
        # Connect now, so that if macOS still asks whether NetAuthAgent may use the password, it asks while you're
        # here rather than during an unattended rip. Not while a rip may be copying to the share.
        if busy():
            return True, "Saved in your login keychain. A rip is running, so the connection test was skipped; use Test the connection afterwards."
        rc, out = run_autorip("--test-library", timeout=120)
        return True, ("Saved in your login keychain. " + (out.splitlines()[-1] if out else "")
                      + " If macOS asks whether NetAuthAgent may use the password, choose Always Allow.")
    return True, "Saved in your login keychain."

def keyring_save_linux(kind, value, cfg):
    """Linux: the same secrets, in the desktop keyring through secret-tool (same lookup keys the ripper uses)."""
    if kind == "nas_password":
        server, user = cfg["nas.server"], cfg["nas.user"]
        if not server or not user: return False, "Save the NAS server and user name first."
        ok, msg = host.secret_set("", value, account=user, server=server, label=f"disc-autorip NAS password ({server})")
    else:
        where = {"ha_token": ("notify", "ha_token_keychain_service", "ha-token"),
                 "tmdb_token": ("tmdb", "token_keychain_service", "tmdb-token"),
                 "plex_token": ("plex", "token_keychain_service", "plex-token"),
                 "emby_key": ("emby", "api_key_keychain_service", "emby-api-key"),
                 "kodi_password": ("kodi", "password_keychain_service", "kodi-password"),
                 "jellyfin_key": ("jellyfin", "api_key_keychain_service", "jellyfin-api-key"),
                 "mqtt_password": ("mqtt", "password_keychain_service", "mqtt-password")}.get(kind)
        if not where: return False, "Unknown secret."
        svc = configparser_get(where[0], where[1]) or where[2]
        ok, msg = host.secret_set(svc, value)
    return (True, "Saved in your keyring.") if ok else (False, f"The keyring didn't accept it: {msg}")
NETAUTH_APP = "/System/Library/CoreServices/NetAuthAgent.app"
SMB_PROTOCOL = A.SMB_PROTOCOL

# ---------------------------------------------------------------- background jobs (brew installs, disc detection)
JOBS, JOBS_LOCK = {}, threading.Lock()

def start_job(title, argv):
    jid = secrets.token_hex(6)
    job = {"id": jid, "title": title, "lines": [], "done": False, "rc": None}
    with JOBS_LOCK: JOBS[jid] = job
    def run():
        try:
            env = dict(os.environ, HOMEBREW_NO_AUTO_UPDATE="1", NONINTERACTIVE="1")
            with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, cwd=HERE) as p:
                for line in p.stdout:
                    job["lines"].append(line.rstrip()); del job["lines"][:-200]
                job["rc"] = p.wait()
        except Exception as e:
            job["lines"].append(f"could not start: {e}"); job["rc"] = 1
        job["done"] = True
    threading.Thread(target=run, daemon=True).start()
    return jid

def detect_disc():
    """Label of the disc in the drive, from MakeMKV's quick drive list (doesn't scan titles)."""
    mkv = read_cfg()["general.makemkvcon"] or BY_ID["general.makemkvcon"]["default"]
    if not os.access(mkv, os.X_OK): return None, "MakeMKV isn't installed."
    try:
        out = subprocess.run([mkv, "-r", "--cache=1", "info", "disc:9999"], capture_output=True, text=True, timeout=90).stdout
    except subprocess.TimeoutExpired:
        return None, "MakeMKV took too long to answer."
    import csv
    for line in out.splitlines():
        if line.startswith("DRV:"):
            row = next(csv.reader([line[4:]]))
            if len(row) >= 6 and row[1] == "2" and row[5]:
                return row[5], ""
    return None, "No disc found in the drive."

# ---------------------------------------------------------------- HTTP
def state_payload():
    agent_cfg = read_cfg()
    return {"values": agent_cfg, "schema": SCHEMA, "checks": checks(), "busy": busy(), "log": tail_log(),
            "progress": read_progress(), "drive": drive_status(), "needs": needs_recovery_discs(),
            "questions": upgrade_lists()[0], "kept": upgrade_lists()[1], "discs": recent_discs(), "next_step": next_step(), "overrides": read_overrides(), "counters": counters(), "here": HERE, "data": DATA,
            "home": DATA, "config_exists": os.path.exists(CONFIG), "platform": host.PLATFORM,
            "remote": REMOTE["on"], "container": host.CONTAINER}

# ---------------------------------------------------------------- remote mode (Docker): password and sessions
REMOTE = {"on": False, "password": "", "sessions": {}, "fails": {}}
# The Home Assistant add-on: requests from Home Assistant's ingress proxy were signed in by Home Assistant already.
TRUSTED_PROXY = os.environ.get("DISC_AUTORIP_TRUSTED_PROXY", "").strip()
SESSION_DAYS = 30
COOKIE = "dar_session"
LOGIN_PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>disc-autorip</title><style>body{font:16px system-ui,sans-serif;max-width:22em;margin:12vh auto;padding:0 1em}
input,button{font:inherit;padding:.5em;width:100%;box-sizing:border-box;margin:.3em 0}.e{color:#b00}</style></head>
<body><h1>disc-autorip</h1><form method="post" action="login"><label>Password
<input type="password" name="password" autofocus autocomplete="current-password"></label>
<button>Sign in</button></form><p class="e">__ERR__</p>
<p><small>The password is in the container's first log lines, and in secrets/ui-password in its data
folder. Set your own with DISC_AUTORIP_UI_PASSWORD.</small></p></body></html>"""

def ui_password():
    """The remote password: DISC_AUTORIP_UI_PASSWORD, else the saved one, else a new one (saved, and printed once)."""
    pw = os.environ.get("DISC_AUTORIP_UI_PASSWORD", "")
    if pw: return pw
    pw = host.secret_get("ui-password")
    if pw: return pw
    pw = secrets.token_urlsafe(12)
    ok, msg = host.secret_set("ui-password", pw)
    print(f"disc-autorip settings password: {pw}" + ("  (saved in secrets/ui-password in the data folder)" if ok
          else f"  (couldn't save it: {msg}; a new one is made at the next start)"), flush=True)
    return pw

def new_session():
    sid = secrets.token_urlsafe(32)
    now = time.time()
    REMOTE["sessions"] = {k: v for k, v in REMOTE["sessions"].items() if v > now}
    REMOTE["sessions"][sid] = now + SESSION_DAYS * 86400
    return sid

def login_wait(ip):
    """Seconds this address must wait before trying again: 5 free tries, then doubling from 2 s up to 5 minutes."""
    n, last = REMOTE["fails"].get(ip, (0, 0))
    if n < 5: return 0
    return max(0, last + min(300, 2 ** (n - 4)) - time.time())

class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "disc-autorip-settings"

    def log_message(self, *a): pass

    def _session_ok(self):
        if TRUSTED_PROXY and self.client_address[0] == TRUSTED_PROXY: return True
        from http.cookies import SimpleCookie
        try: c = SimpleCookie(self.headers.get("Cookie") or "")
        except Exception: return False
        sid = c[COOKIE].value if COOKIE in c else ""
        exp = REMOTE["sessions"].get(sid) if sid else None
        return bool(exp and exp > time.time())

    def _login(self):
        from urllib.parse import parse_qs
        ip = self.client_address[0]
        wait = login_wait(ip)
        if wait > 0:
            return self._page(429, LOGIN_PAGE.replace("__ERR__", f"Too many wrong passwords. Try again in {int(wait) + 1} s."))
        try:
            n = int(self.headers.get("Content-Length") or 0)
            pw = (parse_qs(self.rfile.read(min(n, 4096)).decode("utf-8", "replace")).get("password") or [""])[0]
        except Exception:
            pw = ""
        if not (pw and secrets.compare_digest(pw.encode(), REMOTE["password"].encode())):
            n, _ = REMOTE["fails"].get(ip, (0, 0)); REMOTE["fails"][ip] = (n + 1, time.time())
            return self._page(403, LOGIN_PAGE.replace("__ERR__", "Wrong password."))
        REMOTE["fails"].pop(ip, None)
        self.send_response(303)
        self.send_header("Location", "./")
        self.send_header("Set-Cookie", f"{COOKIE}={new_session()}; HttpOnly; SameSite=Strict; Path=/; "
                                       f"Max-Age={SESSION_DAYS * 86400}")
        self.send_header("Content-Length", "0"); self.end_headers()

    def _page(self, code, html):
        return self._send(code, html.encode(), "text/html; charset=utf-8")

    def _host_ok(self):
        # Remote mode: any Host name. A page on another site can't read ours or send our cookie (SameSite=Strict
        # keeps it off cross-site requests, and a DNS-rebound name has no cookie), so the session and token do the work.
        if REMOTE["on"]: return True
        host = (self.headers.get("Host") or "").lower()
        port = self.server.server_address[1]
        return host in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        # Remote mode may be shown inside Home Assistant (its ingress panel is a frame on the same site); never
        # inside another site's page.
        frame = "'self'" if REMOTE["on"] else "'none'"
        self.send_header("X-Frame-Options", "SAMEORIGIN" if REMOTE["on"] else "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                         f"connect-src 'self'; img-src 'self' data:; frame-ancestors {frame}")
        self.end_headers(); self.wfile.write(data)

    def _authed(self):
        if REMOTE["on"] and not self._session_ok(): return False
        return self._host_ok() and secrets.compare_digest(self.headers.get("X-Token", ""), TOKEN)

    def do_GET(self):
        if not self._host_ok(): return self._send(403, {"error": "bad host"})
        u = urlparse(self.path)
        if u.path == "/dashboard.css":            # static styles, no secrets: also before signing in
            return self._send(200, A.read_file(DASHBOARD_CSS, "rb"), "text/css; charset=utf-8")
        if REMOTE["on"] and u.path in ("/", "/login", "/dashboard") and not self._session_ok():
            return self._page(200, LOGIN_PAGE.replace("__ERR__", ""))
        if u.path in ("/", "/dashboard"):
            with open(UI if u.path == "/" else DASHBOARD, encoding="utf-8") as f: html = f.read().replace("__TOKEN__", TOKEN)
            return self._send(200, html.encode(), "text/html; charset=utf-8")
        if not self._authed(): return self._send(403, {"error": "forbidden"})
        if u.path == "/api/state": return self._send(200, state_payload())
        if u.path == "/api/status":
            return self._send(200, {"busy": busy(), "log": tail_log(), "discs": recent_discs(),
                                    "progress": read_progress(), "drive": drive_status(),
                                    "needs": needs_recovery_discs(), "mode": read_cfg()["recovery.mode"],
                                    "questions": upgrade_lists()[0], "kept": upgrade_lists()[1],
                                    "next_step": next_step()})
        m = re.match(r"^/api/download/(disc-autorip-diagnostics-\d{8}-\d{6}\.zip)$", u.path)
        if m:
            p = os.path.join(os.path.dirname(log_file()), m.group(1))
            if not os.path.isfile(p): return self._send(404, {"error": "not found"})
            data = A.read_file(p, "rb")
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", f'attachment; filename="{m.group(1)}"')
            self.send_header("Content-Length", str(len(data))); self.send_header("Cache-Control", "no-store")
            self.end_headers(); self.wfile.write(data); return
        m = re.match(r"^/api/job/([0-9a-f]+)$", u.path)
        if m:
            j = JOBS.get(m.group(1))
            return self._send(200, j) if j else self._send(404, {"error": "no such job"})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        if REMOTE["on"] and urlparse(self.path).path == "/login": return self._login()
        if not self._authed(): return self._send(403, {"error": "forbidden"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(n, 1 << 20)) or b"{}")
        except Exception:
            return self._send(400, {"error": "bad request"})
        path = urlparse(self.path).path
        try:
            return self._route(path, body)
        except Exception as e:
            return self._send(500, {"error": f"{e.__class__.__name__}: {e}"})

    def _route(self, path, body):
        if path == "/api/config":
            before = read_cfg()
            clean, errs = validate(body.get("values") or {})
            if errs: return self._send(422, {"errors": errs})
            touched = [k for k in clean if clean[k] != before.get(k)]
            agent_changed = any(k.startswith("agent.") for k in touched)
            retry_changed = "recovery.retry_count" in touched
            if busy() and (agent_changed or retry_changed):
                # Changing these restarts the background job or rewrites MakeMKV's settings: not mid-rip.
                return self._send(409, {"error": BUSY_MSG})
            old_text = read_config_text()
            write_config(clean)
            # Everything that could disturb a rip runs in ONE autorip.py call that holds the rip lock throughout,
            # so a rip that started after the busy() check above is never stopped: the call refuses instead, and
            # config.ini is put back the way it was.
            args = []
            # Tier 1's retry count lives in MakeMKV's own settings file; keep it in step (only once MakeMKV has run).
            mm = host.makemkv_settings_file() if host.LINUX else os.path.expanduser("~/Library/MakeMKV/settings.conf")
            if os.path.exists(mm) and (retry_changed or not os.path.exists(mm + ".bak-pre-retry")):
                args.append("--setup-recovery")
            old_job = (os.path.join(host.unit_dir(), host.unit_names(before["agent.label"])[1]) if host.LINUX
                       else os.path.expanduser(f"~/Library/LaunchAgents/{before['agent.label']}.plist"))
            if agent_changed and os.path.exists(old_job):
                args.append("--install-agent")
                if clean.get("agent.label", before["agent.label"]) != before["agent.label"]:
                    args += ["--replace-label", before["agent.label"]]
            notes = []
            if args:
                rc, out = run_autorip(*args)
                if rc != 0 and (agent_changed or retry_changed):
                    restore_config_text(old_text)
                    if rc == 75: return self._send(409, {"error": BUSY_MSG})
                    return self._send(500, {"error": "Nothing was changed: " + (out.splitlines()[-1] if out else f"exit {rc}")})
                lines = out.splitlines() if out else []
                if any(l.startswith("set ") for l in lines):     # only mention it when something changed
                    notes.append("MakeMKV re-reads per bad spot updated.")
                if "--install-agent" in args: notes += lines[-2:]
            return self._send(200, {"ok": True, "notes": [n for n in notes if n], "state": state_payload()})
        if path == "/api/secret":
            ok, msg = keychain_save(body.get("kind"), str(body.get("value") or ""),
                                    existing=str(body.get("existing") or ""))
            if ok is None:   # a password for this share is already saved: ask what to do with it
                return self._send(200, {"ok": False, "confirm": msg})
            return self._send(200 if ok else 422, {"ok": ok, "message": msg, "checks": checks()})
        if path == "/api/action":
            name = body.get("name")
            if name in ("install_agent", "uninstall_agent", "build_hold"):
                if name != "build_hold" and busy():
                    return self._send(409, {"error": BUSY_MSG})
                flag = {"install_agent": "--install-agent", "uninstall_agent": "--uninstall-agent",
                        "build_hold": "--build-hold"}[name]
                rc, out = run_autorip(flag)
                if rc == 75: return self._send(409, {"error": BUSY_MSG})
                return self._send(200 if rc == 0 else 422, {"ok": rc == 0, "message": out, "error": "" if rc == 0 else out,
                                                            "checks": checks()})
            if name in ("permissions", "test_library") and busy():
                return self._send(409, {"error": BUSY_MSG})
            if name == "permissions":
                rc, out = run_autorip("--check-permissions", "--json", timeout=180)
                if rc == 75: return self._send(409, {"error": BUSY_MSG})
                try: res = json.loads(out[out.index("{"):])
                except ValueError: return self._send(500, {"error": "The permission check failed: " + out[-300:]})
                return self._send(200, {"ok": True, "results": res["results"], "checks": checks()})
            if name == "open_pane":
                url = permissions.PANES.get(str(body.get("pane") or ""))
                if not url: return self._send(422, {"error": "unknown settings pane"})
                subprocess.run(["open", url], capture_output=True, timeout=15)
                return self._send(200, {"ok": True})
            if name == "open_tools_folder":
                d = os.path.join(HOME, "tools", "bin"); os.makedirs(d, exist_ok=True)
                subprocess.run(["open", d], capture_output=True, timeout=15)
                return self._send(200, {"ok": True, "message": f"Put the ffmpeg program in {d}, then choose Check."})
            if name == "media_test":
                from disc_autorip import mediaservers
                res = mediaservers.test()
                if not res: return self._send(200, {"ok": False, "message": "No media server is switched on."})
                return self._send(200, {"ok": all(ok for _n, ok, _m in res),
                                        "message": "; ".join(f"{n}: {m}" for n, ok, m in res)})
            if name == "mqtt_test":
                rc, out = run_autorip("--mqtt-test", timeout=60)
                return self._send(200, {"ok": rc == 0, "message": out.strip().splitlines()[-1] if out.strip() else ""})
            if name == "test_library":
                rc, out = run_autorip("--test-library", timeout=120)
                if rc == 75: return self._send(409, {"error": BUSY_MSG})
                return self._send(200, {"ok": rc == 0, "message": out.splitlines()[-1] if out else "", "checks": checks()})
            if name == "brew_install":
                formulas = [f for f in body.get("formulas") or [] if f in ("mkvtoolnix", "ffmpeg", "ddrescue")]
                brew = next((p for p in (shutil.which("brew"), "/opt/homebrew/bin/brew", "/usr/local/bin/brew")
                             if p and os.access(p, os.X_OK)), None)
                if not brew: return self._send(422, {"error": "Homebrew isn't installed. Get it from brew.sh first."})
                if not formulas: return self._send(422, {"error": "Nothing to install."})
                return self._send(200, {"job": start_job("Installing " + ", ".join(formulas), [brew, "install", *formulas])})
            if name == "eject":
                if busy(): return self._send(409, {"ok": False, "message": "A disc is being ripped. Eject is available when it's done."})
                rc, out = run_autorip("--eject", timeout=90)
                return self._send(200 if rc == 0 else 422, {"ok": rc == 0, "message": out.splitlines()[-1] if out else "",
                                                             "drive": drive_status()})
            if name in ("clear_staged_copies", "clear_staged_preview"):
                # Hashing large files can take minutes: a background job, polled like the self-test.
                if busy(): return self._send(409, {"ok": False, "error": BUSY_MSG, "message": BUSY_MSG})
                preview = name == "clear_staged_preview"
                argv = [PY, AUTORIP, "--clear-staged-copies"] + (["--dry-run"] if preview else [])
                return self._send(200, {"ok": True, "job": start_job("Preview staged copies" if preview
                                                                     else "Clear staged copies", argv)})
            if name == "diagnostics":
                rc, out = run_autorip("--diagnostics", timeout=180)
                m = re.search(r"(disc-autorip-diagnostics-\d{8}-\d{6}\.zip)", out)
                if rc != 0 or not m: return self._send(422, {"error": "Couldn't write the file: " + out[-200:]})
                return self._send(200, {"name": m.group(1)})
            if name == "update_check":
                from disc_autorip import updates as _u
                return self._send(200, {"update": _u.latest()})
            if name == "history":
                import importlib
                from disc_autorip import history as _h
                importlib.reload(_h)
                return self._send(200, {"entries": _h.read(int(body.get("limit") or 100), str(body.get("q") or "")[:100])})
            if name == "coverage":
                rc, out = run_autorip("--coverage", "--json", timeout=180)
                try: return self._send(200, json.loads(out[out.index("{"):]))
                except ValueError: return self._send(422, {"error": "Couldn't check the library: " + out[-200:]})
            if name == "build_app":
                return self._send(200, {"job": start_job("Building the Disc Autorip app", [PY, AUTORIP, "--build-app"])})
            if name == "selftest":
                return self._send(200, {"job": start_job("Self-test", [PY, AUTORIP, "--selftest"])})
            if name == "detect_disc":
                label, why = detect_disc()
                return self._send(200, {"label": label, "message": why})
            if name == "check":
                return self._send(200, {"checks": checks()})
            if name == "quit":
                if REMOTE["on"]: return self._send(200, {"ok": True})      # the container keeps the screen running
                self._send(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start(); return
            return self._send(404, {"error": "unknown action"})
        if path == "/api/override":
            if body.get("remove"):
                key = str(body.get("key") or "").strip()
                if not LABEL_OK.match(key): return self._send(422, {"error": "Nothing to remove."})
                save_override(key, None); return self._send(200, {"ok": True, "overrides": read_overrides()})
            label = str(body.get("label") or "").strip()
            fp = str(body.get("fp") or "").strip()
            if body.get("exact") and fp:
                key = "fp:" + fp                      # this exact disc only
            else:
                key = label
                if not LABEL_OK.match(label): return self._send(422, {"error": "Enter the disc label."})
                if GENERIC.match(label):
                    return self._send(422, {"error": f"Lots of unrelated discs are labeled {label}, so a name for it "
                                                     "would catch all of them. Pick this disc from Recent discs and keep "
                                                     "“Only this disc” on."})
            if not LABEL_OK.match(key): return self._send(422, {"error": "That disc label is too long."})
            try: value = override_value(body)
            except ValueError as e: return self._send(422, {"error": str(e)})
            save_override(key, value)
            ds = disc_set(label) if body.get("whole_set") and body.get("kind") == "tv" else None
            if ds:   # the rest of the set: same show/season (and TMDB link), numbering continues disc to disc
                save_override("set:" + ds[0], re.sub(r"\s*\|\s*E\d+", "", value))
            requeued = bool(body.get("requeue") and body.get("fp") and requeue(str(body["fp"]), bool(body.get("cleanup"))))
            return self._send(200, {"ok": True, "value": value, "requeued": requeued, "set": ds[0] if ds else "",
                                    "overrides": read_overrides(), "discs": recent_discs()})
        if path == "/api/tmdb":
            import importlib
            from disc_autorip import config as _cfg, tmdb as _tmdb
            importlib.reload(_cfg)               # pick up settings saved since the screen opened
            try:
                if body.get("q"):
                    return self._send(200, {"results": _tmdb.tmdb_search_tv(str(body["q"])[:100])})
                if body.get("id") and str(body.get("season", "")).isdigit():
                    t = _tmdb.tmdb_season(int(body["id"]), int(body["season"]))
                    return self._send(200, {"episodes": [{"n": k, "title": v} for k, v in sorted(t.items())]})
                return self._send(422, {"error": "Nothing to look up."})
            except Exception as e:
                msg = str(e)
                if "401" in msg: msg = "TMDB didn't accept the key. Check it and save it again."
                elif "no TMDB key" in msg: msg = "Save a TMDB key first."
                return self._send(422, {"error": f"TMDB lookup failed: {msg[:160]}"})
        if path == "/api/disc-report":
            from disc_autorip import discreport
            r = discreport.report(str(body.get("fp") or "")) if body.get("fp") else None
            if not r: return self._send(404, {"error": "No report for this disc: it was read before reports were "
                                                       "added, or too long ago. Rip it again, then save the report."})
            return self._send(200, {"name": discreport.filename(r), "report": r})
        if path == "/api/upgrade":
            ok, msg = answer_upgrade(str(body.get("fp") or ""), str(body.get("choice") or ""))
            q, k = upgrade_lists()
            return self._send(200 if ok else 422, {"ok": ok, "message": msg, "error": "" if ok else msg,
                                                   "questions": q, "kept": k})
        if path == "/api/kept-copy":
            ok, msg = upgrade.delete_kept(str(body.get("fp") or ""), state_file())
            q, k = upgrade_lists()
            return self._send(200 if ok else 422, {"ok": ok, "message": msg, "error": "" if ok else msg,
                                                   "questions": q, "kept": k})
        if path == "/api/answer-disc":
            tn = body.get("title")
            if tn is not None and not str(tn).isdigit(): return self._send(422, {"error": "The title number is a number."})
            nm = body.get("name")
            ok, msg = answer_disc(str(body.get("fp") or ""), title_number=int(tn) if tn is not None else None,
                                  name=str(nm) if nm is not None else None, skip=bool(body.get("skip")))
            if ok: write_next_step()
            return self._send(200 if ok else 422, {"ok": ok, "message": msg, "error": "" if ok else msg,
                                                   "discs": recent_discs(), "overrides": read_overrides(),
                                                   "next_step": next_step()})
        if path == "/api/requeue":
            ok = requeue(str(body.get("fp") or ""), bool(body.get("cleanup")), forget=bool(body.get("forget")))
            return self._send(200 if ok else 404, {"ok": ok, "discs": recent_discs()})
        return self._send(404, {"error": "not found"})

class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="disc-autorip settings screen")
    ap.add_argument("--port", type=int, default=0, help="port on 127.0.0.1 (default: any free port)")
    ap.add_argument("--no-browser", action="store_true", help="print the address instead of opening a browser")
    ap.add_argument("--exit-with-parent", action="store_true",
                    help="stop when the program that started this one exits (used by disc-autorip.app)")
    ap.add_argument("--listen", metavar="HOST:PORT",
                    help="remote mode (the Docker image): listen here, behind a password, e.g. 0.0.0.0:8765")
    a = ap.parse_args(argv if argv is not None else [x for x in sys.argv[1:] if x != "--settings"])
    if a.listen:
        h, _, p = a.listen.rpartition(":")
        if not p.isdigit(): ap.error("--listen needs HOST:PORT")
        REMOTE.update(on=True, password=ui_password())
        srv = Server((h.strip("[]") or "0.0.0.0", int(p)), Handler)
        print(f"disc-autorip settings: listening on {a.listen} (sign in with the settings password)", flush=True)
        try: srv.serve_forever()
        except KeyboardInterrupt: pass
        srv.server_close()
        return 0
    srv = Server(("127.0.0.1", a.port), Handler)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"disc-autorip settings: {url}  (Ctrl-C or the Close button to stop)", flush=True)
    if not a.no_browser:
        threading.Timer(0.3, lambda: webbrowser.open(url)).start()
    if a.exit_with_parent:
        parent = os.getppid()
        def watch():
            while os.getppid() == parent: time.sleep(2)
            srv.shutdown()
        threading.Thread(target=watch, daemon=True).start()
    try: srv.serve_forever()
    except KeyboardInterrupt: pass
    srv.server_close()
    return 0

if __name__ == "__main__":
    sys.exit(main())
