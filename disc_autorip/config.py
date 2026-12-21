"""Paths, settings (config.ini), logging, keychain access and the flags every module shares."""
import configparser, contextlib, datetime, fcntl, glob, json, os, re, shutil, subprocess, threading
from . import host

__version__ = "1.1.0"
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))       # the program: autorip.py, ui/, tools/hold_disc.c

def data_dir():
    """Where settings, state and logs live. A git clone keeps everything in its own folder (unchanged from earlier
    versions). A read-only install such as Homebrew's, which is replaced on every upgrade, uses
    ~/Library/Application Support/disc-autorip. DISC_AUTORIP_HOME overrides both (AUTORIP_HOME, its older name,
    too); disc-autorip.app sets it, because nothing may be written inside a signed app."""
    env = (os.environ.get("DISC_AUTORIP_HOME") or os.environ.get("AUTORIP_HOME") or "").strip()
    if env: return os.path.abspath(os.path.expanduser(env))
    if os.path.exists(os.path.join(HERE, "config.ini")): return HERE
    if "/Cellar/" not in os.path.realpath(HERE) and os.access(HERE, os.W_OK): return HERE
    return os.path.expanduser("~/Library/Application Support/disc-autorip")

DATA = data_dir()                                       # config.ini, overrides.tsv, state/, logs/, staging/
CONFIG_FILE = os.path.join(DATA, "config.ini")
CFG = configparser.ConfigParser(interpolation=None)
CFG.read(CONFIG_FILE)

# Defaults for paths that may be left out of config.ini. Relative paths are relative to the install folder.
PATH_DEFAULTS = {
    ("general", "staging_dir"): "staging", ("general", "log_file"): "logs/autorip.log",
    ("general", "state_file"): "state/processed.json", ("general", "lock_file"): "state/autorip.lock",
    ("general", "overrides_file"): "overrides.tsv",
}
STATE_DIR = os.path.join(DATA, "state")
LOGS_DIR = os.path.join(DATA, "logs")
BUSY_MSG = "A rip is running. Try again after it finishes."
APP_EXEC = os.environ.get("AUTORIP_APP_EXEC", "")       # disc-autorip.app's executable, when run from the app
APP_BUNDLE_ID = os.environ.get("AUTORIP_BUNDLE_ID", "")

def c(sec, key, default=""):
    return CFG.get(sec, key, fallback=default).strip()
def cb(sec, key, default=False):
    return CFG.getboolean(sec, key, fallback=default)
def path(sec, key):
    """A path setting: ~ is expanded, and a relative path is taken relative to the data folder."""
    p = c(sec, key) or PATH_DEFAULTS.get((sec, key), "")
    if not p: return ""
    p = os.path.expanduser(p)
    return p if os.path.isabs(p) else os.path.join(DATA, p)

BREW_BINS = ("/opt/homebrew/bin", "/usr/local/bin")   # Apple silicon, Intel

def tool_dirs():
    """Where tools are looked for besides PATH, in order: Homebrew; tools that ship inside disc-autorip.app;
    your own drop-in folder (<data folder>/tools/bin, for a downloaded ffmpeg, say); the official MKVToolNix app
    (newest version first), so mkvmerge works without Homebrew."""
    dirs = list(BREW_BINS) + [os.path.join(HERE, "tools", "bin"), os.path.join(DATA, "tools", "bin")]
    if host.MAC:
        for apps in ("/Applications", os.path.expanduser("~/Applications")):
            found = glob.glob(os.path.join(apps, "MKVToolNix*.app", "Contents", "MacOS"))
            dirs += sorted(found, key=lambda p: [int(x) for x in re.findall(
                r"\d+", os.path.basename(os.path.dirname(os.path.dirname(p))))], reverse=True)
    return dirs

def macos_sdk():
    """The macOS SDK: $SDKROOT if that folder exists, else what `xcrun --show-sdk-path` reports. "" when there is
    none. The Command Line Tools' swiftc, run by its own path, can't find the SDK on its own ("unable to load
    standard library"), so the builds pass it explicitly."""
    p = os.environ.get("SDKROOT", "")
    if p and os.path.isdir(p): return p
    try:
        r = subprocess.run(["xcrun", "--sdk", "macosx", "--show-sdk-path"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    p = r.stdout.strip()
    return p if r.returncode == 0 and p and os.path.isdir(p) else ""

SDK_MISSING = ("The macOS SDK wasn't found (xcrun --show-sdk-path reported none). Install Apple's command-line "
               "tools with  xcode-select --install  or, if they're installed, run  sudo xcode-select --reset  "
               "and try again.")

def find_tool(name):
    """A command-line tool by name. launchd jobs get a bare PATH, so also look in tool_dirs().
    Returns the best guess even if it is missing, so callers can test os.path.exists()."""
    hit = shutil.which(name)
    if hit: return hit
    for d in tool_dirs():
        if os.access(os.path.join(d, name), os.X_OK): return os.path.join(d, name)
    return os.path.join("/usr/bin" if host.LINUX else BREW_BINS[0], name)

MKVTOOLNIX_URL = "https://mkvtoolnix.download/downloads.html#macosx"
FFMPEG_URL = "https://ffmpeg.org/download.html#build-mac"

def read_file(p, mode="r"):
    """The whole file, closed again straight away."""
    with open(p, mode) as f: return f.read()

def read_json(p):
    """A JSON file, closed again straight away (raises like json.load(open(p)))."""
    with open(p) as f: return json.load(f)

LOG = path("general", "log_file")
DRY = cb("general", "dry_run", True)
LIVE_ONCE = False   # set by --live-once: one supervised real run without changing config.ini
MKV = c("general", "makemkvcon") or ""
if host.LINUX and (not MKV or MKV.startswith("/Applications/")):   # a config.ini copied from a Mac, or the example
    MKV = host.default_makemkvcon()
elif not MKV:
    MKV = "/Applications/MakeMKV.app/Contents/MacOS/makemkvcon"

def in_window(start, end, now=None):
    """True if the time of day `now` is inside start-end ("22:00"-"07:00" wraps past midnight). Bad times: False."""
    import datetime as _dt
    try:
        a = _dt.datetime.strptime(start.strip(), "%H:%M").time(); b = _dt.datetime.strptime(end.strip(), "%H:%M").time()
    except (ValueError, AttributeError):
        return False
    t = (now or _dt.datetime.now()).time()
    return a <= t < b if a < b else (t >= a or t < b)

def quiet_now():
    return cb("quiet", "enabled", False) and in_window(c("quiet", "start") or "22:00", c("quiet", "end") or "07:00")

def overnight_now():
    return in_window(c("recovery", "overnight_start") or "00:30", c("recovery", "overnight_end") or "06:30")

def log(msg):
    line = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")

SMB_PROTOCOL = "smb "   # the keychain's 4-character protocol code for SMB (note the space)

def keychain(service, account=None, internet=False, server=None, protocol=SMB_PROTOCOL):
    """Return a secret from the login keychain (on Linux, the desktop keyring), never logged. A generic password
    can be looked up by service, by account, or both. An internet password is always looked up with its protocol,
    so a Safari login for the same server is never returned in place of the share's password."""
    if host.LINUX: return host.secret_get(service, account, server if internet else None)
    if internet:
        cmd = ["security", "find-internet-password", "-s", server, "-r", protocol, "-w"]
        if account: cmd[3:3] = ["-a", account]
    else:
        if not service and not account: return ""
        cmd = (["security", "find-generic-password"] + (["-s", service] if service else [])
               + (["-a", account] if account else []) + ["-w"])
    try: r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired): return ""
    return r.stdout.strip() if r.returncode == 0 else ""

def save_json_atomic(p, obj):
    """Write JSON to a temp file next to p, flush it to disk, then rename over p. A crash mid-write leaves the
    old file intact instead of an empty or truncated one."""
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    tmp = f"{p}.tmp-{os.getpid()}-{threading.get_ident()}"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1); f.flush(); os.fsync(f.fileno())
    os.replace(tmp, p)

class StateCorrupt(Exception):
    """processed.json exists but can't be read (damaged, or macOS blocked access). Its history must not be
    overwritten, so nothing is ripped. new_backup: this is the first time this particular problem was seen, so
    it is worth a notification."""
    def __init__(self, msg, backup="", new_backup=False, blocked=False):
        super().__init__(msg); self.backup = backup; self.new_backup = new_backup; self.blocked = blocked

def _first_time_seen(p, text):
    """True the first time a given error text is seen for state file p. Remembered in the per-user temporary
    folder, which macOS privacy rules don't block, so a blocked data folder can't cause an alert every minute."""
    import hashlib, tempfile
    marker = os.path.join(tempfile.gettempdir(), "disc-autorip-state-" + hashlib.sha1(p.encode()).hexdigest()[:12])
    try:
        with open(marker) as f:
            if f.read() == text: return False
    except OSError:
        pass
    try:
        with open(marker, "w") as f: f.write(text)
    except OSError:
        pass
    return True

def backup_corrupt(p):
    """Keep a copy of an unreadable state file as <file>.corrupt-<time>, once per distinct content.
    Returns (backup path, True if this call made it)."""
    try:
        with open(p, "rb") as f: data = f.read()
    except OSError:
        return "", False
    for old in sorted(glob.glob(glob.escape(p) + ".corrupt-*")):
        try:
            with open(old, "rb") as f:
                if f.read() == data: return old, False
        except OSError:
            pass
    b = f"{p}.corrupt-{datetime.datetime.now():%Y%m%d-%H%M%S}"
    with open(b, "wb") as f: f.write(data)
    return b, True

def read_state_file(p):
    """processed.json as a dict: {} when it doesn't exist yet. Raises StateCorrupt when it can't be read."""
    try:
        with open(p, encoding="utf-8") as f: data = json.load(f)
        if not isinstance(data, dict): raise ValueError("not a JSON object")
        return data
    except FileNotFoundError:
        return {}
    except PermissionError as e:
        msg = f"macOS blocked access to {p}" if host.MAC else f"no permission to read {p}"
        raise StateCorrupt(msg, "", _first_time_seen(p, msg), blocked=True) from e
    except (ValueError, OSError) as e:
        b, new = backup_corrupt(p)
        msg = f"{p} can't be read ({e})" + (f"; a copy is saved as {os.path.basename(b)}" if b else "")
        raise StateCorrupt(msg, b, new or (not b and _first_time_seen(p, f"{e.__class__.__name__}: {e}"))) from e

@contextlib.contextmanager
def state_lock(p):
    """Serialize read-modify-write of the state file p between the ripper and the settings screen."""
    lp = p + ".lock"
    os.makedirs(os.path.dirname(lp) or ".", exist_ok=True)
    with open(lp, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try: yield
        finally: fcntl.flock(f, fcntl.LOCK_UN)

def load_state():
    """The disc history. Raises StateCorrupt instead of returning {} for a file that exists but can't be read,
    so a damaged history is never overwritten."""
    return read_state_file(path("general", "state_file"))

def save_state(s):
    """Replace the whole history (tests and one-off tools). The ripper uses record_result/update_state."""
    p = path("general", "state_file")
    with state_lock(p):
        save_json_atomic(p, s)

def update_state(change):
    """Read the history, apply change(state) and save, all under the lock, so a re-queue or edit made in the
    settings screen during a long rip is never lost. Returns what change() returned."""
    p = path("general", "state_file")
    with state_lock(p):
        st = read_state_file(p)
        out = change(st)
        save_json_atomic(p, st)
        return out

def record_result(fp, entry):
    """Set state[fp] = entry (read again under the lock right before saving)."""
    update_state(lambda st: st.__setitem__(fp, entry))

def try_rip_lock():
    """Take the rip lock without waiting. Returns the open lock file (keep it to hold the lock), or None while a
    rip holds it."""
    p = path("general", "lock_file")
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    f = open(p, "a")    # "a": never truncates  # noqa: SIM115 (returned: holding it open holds the lock)
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close(); return None
