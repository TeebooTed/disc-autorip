"""MakeMKV's registration key: say so clearly when it has stopped working, and a week before, where we can.

MakeMKV is free while in beta, with a key posted on its forum that lasts a month or two. It says nothing about when
the key runs out until it has. Then every run prints MSG 5073 ("Your temporary key has expired and was removed") and
MSG 5021 ("This application version is too old"), deletes app_Key from its settings file, and rips nothing. Tested
with MakeMKV 2.1.0 and the beta key posted for January 2027: it stopped at 00:00 UTC on 31 January, a day before the
"end of January" the forum gives.

MakeMKV knows the date itself, so to see it coming, check() runs it on a copy of its settings with the clock moved
forward by libfaketime: the Docker image and the add-on have it, and a Linux install can add the faketime package.
That run never reads a drive (--noscan, an empty folder as the source) and never touches the real settings. Nothing
here fetches a key: the person pastes the new one."""
import datetime, hashlib, json, os, re, shutil, subprocess, tempfile, time
from . import config, host

STATE = os.path.join(config.STATE_DIR, "makemkv_key.json")
WARN_DAYS = 7
CHECK_EVERY = 20 * 3600
PROBLEMS = {"5073": "expired", "5020": "invalid", "5021": "too_old"}       # in this order of precedence
STATUSES = ["ok", "expiring", "expired", "invalid", "too_old", "none", "unknown"]
FORUM = "https://forum.makemkv.com/forum/viewtopic.php?t=1053"

def problem(text):
    """'expired', 'invalid' or 'too_old' from MakeMKV's robot output (-r), or None."""
    codes = set(re.findall(r"^MSG:(\d+),", text or "", re.M))
    return next((v for k, v in PROBLEMS.items() if k in codes), None)

def ran(text):
    return bool(re.search(r"^MSG:1005,", text or "", re.M))              # "MakeMKV v... started"

def _settings():
    from . import recovery
    return recovery.MM_SETTINGS

def key_id():
    """A short hash of the key in MakeMKV's settings (never the key itself), or ''."""
    try: m = re.search(r'^\s*app_Key\s*=\s*"?([^"\n]*)"?', config.read_file(_settings()), re.M)
    except OSError: return ""
    return hashlib.sha256(m.group(1).strip().encode()).hexdigest()[:12] if m and m.group(1).strip() else ""

def read():
    try:
        with open(STATE, encoding="utf-8") as f: st = json.load(f)
    except (OSError, ValueError): return {}
    return st if isinstance(st, dict) else {}

def _save(st):
    os.makedirs(config.STATE_DIR, exist_ok=True)
    config.save_json_atomic(STATE, st)

def faketime():
    return shutil.which("faketime") if host.LINUX else None

def where_to_paste():
    from . import addon
    if addon.ADDON: return "on the add-on's Configuration tab (MakeMKV key), then restart the add-on"
    if host.CONTAINER: return "as MAKEMKV_KEY, then recreate the container"
    return "in MakeMKV (Help, Register)"

def _alert(st):
    """One notification per key and status."""
    from . import notify
    mark = f"{st.get('key', '')}:{st['status']}"
    if st.get("alerted") == mark: return
    if st["status"] == "expiring":
        when = st.get("expires") or f"within {WARN_DAYS} days"
        notify.notify("MakeMKV key expires soon",
                      f"MakeMKV's key stops working on {when}. Discs won't rip after that until you paste the new "
                      f"beta key from {FORUM} {where_to_paste()}.", kind="attention")
    elif st["status"] in ("expired", "invalid", "too_old"):
        what = {"expired": "MakeMKV's key has expired", "invalid": "MakeMKV says its key is invalid",
                "too_old": "MakeMKV won't run: its key has expired, or this version is too old"}[st["status"]]
        title = {"expired": "MakeMKV key expired", "invalid": "MakeMKV key not accepted",
                 "too_old": "MakeMKV won't run"}[st["status"]]
        notify.notify(title, f"{what}, so discs aren't being ripped. Paste the current beta key "
                      f"from {FORUM} {where_to_paste()}, or buy a key that never expires.", kind="attention")
    else:
        return
    st["alerted"] = mark

def _set(status, **kw):
    st = read()
    changed = st.get("status") != status
    st.update(kw, status=status, key=key_id() or st.get("key", ""), updated=time.time())
    if status in ("ok", "none") and changed: st.pop("expires", None)
    if changed: config.log(f"MakeMKV key: {status}" + (f" (stops on {st['expires']})" if st.get("expires") else ""))
    _alert(st)
    _save(st)
    return st

def note(text):
    """After any MakeMKV run: notice an expired key straight away, and that a new one works."""
    try:
        p = problem(text)
        if p: _set(p)
        elif ran(text) and read().get("status") in ("expired", "invalid", "too_old"): _set("ok")
    except Exception as e:
        config.log(f"MakeMKV key status not saved: {e!r}")

def probe(days, now=None):
    """MakeMKV's verdict on its key `days` from now: 'ok', a problem from problem(), or None if it couldn't tell."""
    ft = faketime()
    if not ft or not os.access(config.MKV or "", os.X_OK): return None
    now = now or datetime.datetime.now(datetime.timezone.utc)
    when = (now + datetime.timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    with tempfile.TemporaryDirectory(prefix="mkvkey-") as home:
        mm = os.path.join(home, ".MakeMKV"); os.makedirs(mm)
        try: shutil.copyfile(_settings(), os.path.join(mm, "settings.conf"))   # MakeMKV deletes an expired key
        except OSError: return None
        empty = os.path.join(home, "empty"); os.makedirs(empty)
        env = dict(os.environ, HOME=home, TZ="UTC")
        try:
            r = subprocess.run([ft, when, config.MKV, "-r", "--noscan", "--cache=1", "info", "file:" + empty],
                               capture_output=True, text=True, timeout=120, env=env)
        except (OSError, subprocess.TimeoutExpired):
            return None
    out = r.stdout + r.stderr
    return problem(out) or ("ok" if ran(out) else None)

def check(force=False, now=None):
    """At most once every CHECK_EVERY, when the drive is idle: today's status, and whether the key stops within
    WARN_DAYS. Returns the saved status dict (unchanged when it wasn't time, or nothing could be checked)."""
    st = read()
    if not force and time.time() - st.get("checked", 0) < CHECK_EVERY: return st
    from . import run
    if not run._makemkv_key_set():
        return _set("none", checked=time.time())
    today = probe(0, now)
    if today is None:
        return st                                   # no faketime, no MakeMKV: note() still catches it when it happens
    if today != "ok":
        return _set(today, checked=time.time())
    later = probe(WARN_DAYS, now)
    if later != "expired":
        return _set("ok", checked=time.time())
    lo, hi = 0, WARN_DAYS                           # works on day lo, not on day hi: find the first day it stops
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if probe(mid, now) == "expired": hi = mid
        else: lo = mid
    stops = ((now or datetime.datetime.now(datetime.timezone.utc)) + datetime.timedelta(days=hi)).date()
    return _set("expiring", checked=time.time(), expires=f"{stops.day} {stops:%B %Y}")

def setup_item():
    """For setup.check_items(): None when there's nothing to say."""
    st = read()
    s = st.get("status")
    if s == "expiring":
        return {"status": "warn", "detail": f"Stops working on {st.get('expires') or 'a day this week'}.",
                "fix": f"Paste the new beta key from {FORUM} {where_to_paste()}."}
    if s in ("expired", "invalid", "too_old"):
        return {"status": "missing", "detail": {"expired": "The key has expired; MakeMKV removed it.",
                                                "invalid": "MakeMKV says the key is invalid.",
                                                "too_old": "MakeMKV says this version is too old, or its key expired."}[s],
                "fix": f"Paste the current beta key from {FORUM} {where_to_paste()}."}
    return None
