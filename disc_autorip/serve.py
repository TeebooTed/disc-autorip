"""`autorip --serve`: everything the Docker image runs, in place of launchd or systemd.

  * the background job: `autorip --trigger` every poll_interval_sec (60 s), one at a time, exactly as the
    LaunchAgent or systemd timer would run it. A trigger that finds a disc rips it before returning. The settings
    screen can ask for a run now (state/kick, written by setup.kick_agent()).
  * the settings screen, on 0.0.0.0:8765 (DISC_AUTORIP_UI_PORT) with a password, restarted if it stops.
  * the Home Assistant bridge: started by the trigger as usual (homeassistant.start_bridge()) when MQTT is on.

It also puts the MakeMKV key from MAKEMKV_KEY into MakeMKV's settings, and writes state/serve.pid so the setup
check can tell the background job is running. SIGTERM (docker stop) stops a running rip the way unloading the
LaunchAgent would, and the next start resumes from the state file."""
import os, re, signal, subprocess, sys, time
from . import config, host

PID_FILE = os.path.join(config.STATE_DIR, "serve.pid")
KICK_FILE = os.path.join(config.STATE_DIR, "kick")
UI_PORT = int(os.environ.get("DISC_AUTORIP_UI_PORT") or 8765)
STOP = [False]

def launcher():
    from . import setup
    return setup.launcher()

def running():
    """True while an `autorip --serve` process owns state/serve.pid."""
    try:
        with open(PID_FILE) as f: pid = int(f.read().strip())
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False

def kick():
    """Ask the loop to run the background job now."""
    os.makedirs(config.STATE_DIR, exist_ok=True)
    with open(KICK_FILE, "w") as f: f.write(str(time.time()))

def makemkv_key(key=None):
    """Put MAKEMKV_KEY (a purchased key, or the current beta key from the MakeMKV forum) in MakeMKV's settings,
    replacing any app_Key line. Returns True if the file changed."""
    key = (key if key is not None else os.environ.get("MAKEMKV_KEY", "")).strip()
    if not key: return False
    if not re.fullmatch(r"[A-Za-z0-9_\-@]{20,100}", key):
        config.log("MAKEMKV_KEY doesn't look like a MakeMKV key; not used"); return False
    if not makemkv_setting("app_Key", key): return False
    config.log("MakeMKV key set from MAKEMKV_KEY")
    return True

def makemkv_setting(name, value):
    """Set one line of MakeMKV's settings file (kept private: it holds the key). Returns True if it changed."""
    p = host.makemkv_settings_file(); os.makedirs(os.path.dirname(p), exist_ok=True)
    try:
        with open(p, encoding="utf-8") as f: lines = f.read().splitlines()
    except OSError:
        lines = []
    want = f'{name} = "{value}"'
    if want in lines: return False
    lines = [ln for ln in lines if not re.match(rf"\s*{re.escape(name)}\s*=", ln)] + [want]
    tmp = p + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f: f.write("\n".join(lines) + "\n")
    os.replace(tmp, p)
    return True

LIBRARY = os.environ.get("DISC_AUTORIP_LIBRARY") or "/library"

def first_start():
    """No config.ini yet: start from config.example.ini with what fits a container (the library is the folder
    mounted at /library; no Mac notifications, chime or admin prompt). Returns True if it wrote one."""
    cfg = os.path.join(config.DATA, "config.ini")
    if os.path.exists(cfg): return False
    with open(os.path.join(config.HERE, "config.example.ini"), encoding="utf-8") as f: text = f.read()
    os.makedirs(config.DATA, exist_ok=True)
    with open(cfg, "w", encoding="utf-8") as f: f.write(text)
    from . import app
    app.set_setting([f"general.makemkvcon={host.default_makemkvcon()}", "nas.type=folder",
                     f"nas.library_folder={LIBRARY}", "notify.macos_notification=false",
                     "notify.local_chime=false", "recovery.admin_prompt=false"])
    config.log(f"first start: wrote {cfg} (library: {LIBRARY})")
    return True

def _signal_group(pgid, sig):
    try: os.killpg(pgid, sig)
    except OSError: pass

RESTART_WAIT = 120     # seconds to wait for the Supervisor to restart the add-on

def stop_grace():
    """Seconds a stopped rip gets to close its files before it's killed. 5 fits inside `docker stop`'s 10; the
    add-on sets more (DISC_AUTORIP_STOP_GRACE), with a longer timeout in its config.yaml, for writes to a NAS."""
    try: return max(1, min(int(os.environ.get("DISC_AUTORIP_STOP_GRACE", "5")), 280))
    except ValueError: return 5

def _reap_group(pgid, grace=None):
    """After a stop: give what's left of the job (MakeMKV closing its files) a few seconds, then kill it."""
    end = time.monotonic() + (stop_grace() if grace is None else grace)
    while time.monotonic() < end:
        try: os.killpg(pgid, 0)
        except OSError: return
        time.sleep(0.2)
    _signal_group(pgid, signal.SIGKILL)

def _start_ui():
    return subprocess.Popen(launcher() + ["--settings", "--no-browser", "--listen", f"0.0.0.0:{UI_PORT}"])

def _wait(seconds):
    """Sleep up to seconds; True early if a run was asked for or we're stopping."""
    end = time.monotonic() + seconds
    while time.monotonic() < end and not STOP[0]:
        if os.path.exists(KICK_FILE):
            try: os.remove(KICK_FILE)
            except OSError: pass
            return True
        time.sleep(1)
    return True

def run(max_runs=None, ui=True):
    """The loop. max_runs (tests): stop after that many triggers."""
    os.makedirs(config.STATE_DIR, exist_ok=True); os.makedirs(config.LOGS_DIR, exist_ok=True)
    if running(): print("disc-autorip is already being served from this data folder."); return 1
    with open(PID_FILE, "w") as f: f.write(str(os.getpid()))
    child = [None]
    def stop(signum, frame):
        STOP[0] = True
        if child[0] and child[0].poll() is None: _signal_group(child[0].pid, signal.SIGTERM)
    old = {s: signal.signal(s, stop) for s in (signal.SIGTERM, signal.SIGINT)}
    first_start(); makemkv_key()
    from . import addon
    if addon.ADDON: addon.apply()
    makemkv_setting("app_UpdateEnable", "0")      # a new MakeMKV comes with a new image, not from inside it
    ui_proc = _start_ui() if ui else None
    print(f"disc-autorip: serving; settings screen on port {UI_PORT}", flush=True)
    runs = 0
    try:
        while not STOP[0] and (max_runs is None or runs < max_runs):
            if ui and ui_proc.poll() is not None:
                config.log(f"settings screen stopped (exit {ui_proc.returncode}); starting it again")
                time.sleep(2); ui_proc = _start_ui()
            restarting = False
            try:
                host.make_drive_nodes()                 # a drive plugged in since the last look
                if addon.ADDON:                         # couldn't make its /dev file: restart, between discs
                    restarting = addon.restart_for_drives(host.drives_without_a_device_file())
            except Exception as e: config.log(f"checking for new drives: {e!r}")
            if restarting:
                # The Supervisor stops this container in a moment: start no rip it would cut off.
                for _ in range(RESTART_WAIT):
                    if STOP[0]: break
                    time.sleep(1)
                if STOP[0]: break
                config.log("add-on: the Supervisor didn't restart the add-on; carrying on with the drives it has")
            # Its own process group, like a launchd or systemd job: a stop reaches MakeMKV and FFmpeg too.
            child[0] = subprocess.Popen(launcher() + ["--trigger"], start_new_session=True)
            pid = child[0].pid
            child[0].wait(); child[0] = None
            if STOP[0]: _reap_group(pid)
            runs += 1
            if STOP[0] or (max_runs is not None and runs >= max_runs): break
            _wait(int(config.c("agent", "poll_interval_sec") or 60))
    finally:
        if ui_proc and ui_proc.poll() is None:
            ui_proc.terminate()
            try: ui_proc.wait(10)
            except subprocess.TimeoutExpired: ui_proc.kill()
        for s, h in old.items(): signal.signal(s, h)
        try: os.remove(PID_FILE)
        except OSError: pass
        STOP[0] = False
    return 0

def main():
    if not host.LINUX:
        print("--serve is for the Docker image (Linux). On a Mac the background job runs it.", file=sys.stderr)
        return 2
    return run()
