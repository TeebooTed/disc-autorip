"""Setup checks (--check) and the background job (LaunchAgent)."""
import glob, json, os, plistlib, shutil, subprocess, sys, time
from . import app, config, detect, drive, host, library, notify, permissions, recovery, run, tmdb, tv

# ---------------- setup checks and the background job (used by --check and the settings screen) ----------------
MAKEMKV_URL = "https://www.makemkv.com/download/"

def smb_password_saved():
    """True if the keychain holds an SMB password for the share. Only SMB entries count: a Safari login for the
    NAS's web page has the same server and user but another protocol."""
    server, user = config.c("nas", "server"), config.c("nas", "user")
    if not server: return False
    if host.LINUX: return bool(config.keychain("", user, internet=True, server=server))
    cmd = ["security", "find-internet-password", "-s", server, "-r", config.SMB_PROTOCOL] + (["-a", user] if user else [])
    try: return subprocess.run(cmd, capture_output=True).returncode == 0
    except OSError: return False

# Linux package names (Debian/Ubuntu) for the tools Homebrew installs on a Mac
APT = {"mkvtoolnix": "mkvtoolnix", "ddrescue": "gddrescue", "ffmpeg": "ffmpeg", "secret-tool": "libsecret-tools",
       "notify-send": "libnotify-bin", "udisksctl": "udisks2", "eject": "eject", "faketime": "faketime"}

def apt_hint(pkgs):
    return "sudo apt install " + " ".join(pkgs)

def brew_path():
    if host.LINUX: return ""
    return config.find_tool("brew") if os.path.exists(config.find_tool("brew")) else ""

def check_items():
    """Everything a new install needs, as a list of dicts: id, label, status (ok|warn|missing|off), detail, fix.
    fix is a short instruction; 'brew' is the Homebrew formula when Homebrew can install it."""
    items = []
    def add(id_, label, ok, detail="", fix="", brew="", needed=True):
        if host.LINUX and brew and not ok:   # no Homebrew button on Linux: say which package to install
            fix = f"{fix} Install: {apt_hint([APT.get(brew, brew)])}".strip(); brew = ""
        items.append({"id": id_, "label": label, "status": "ok" if ok else ("missing" if needed else "off"),
                      "detail": detail, "fix": "" if ok else fix, "brew": "" if ok else brew})
    add("makemkv", "MakeMKV", os.access(config.MKV, os.X_OK), config.MKV,
        ("Install MakeMKV for Linux (makemkv-bin and makemkv-oss) by following the forum post linked from "
         f"{MAKEMKV_URL}, or from your distribution's packages. It has its own license and can't be bundled.")
        if host.LINUX else
        f"Install MakeMKV from {MAKEMKV_URL} into Applications. It has its own license and can't be bundled.")
    if os.access(config.MKV, os.X_OK) and not run._makemkv_key_set():
        items.append({"id": "makemkv_key", "label": "MakeMKV registration", "status": "warn", "brew": "",
                      "detail": "No key in MakeMKV's settings.",
                      "fix": ("Set MAKEMKV_KEY on the container to your key (or the free beta key), then restart it."
                              if host.CONTAINER else
                              "Open MakeMKV and enter a key (Help, then Register). The free beta key works too.")})
    else:
        from . import mkvkey
        k = mkvkey.setup_item()
        if k and os.access(config.MKV, os.X_OK):
            items.append(dict(k, id="makemkv_key", label="MakeMKV registration", brew=""))
    # Optional tools: missing ones are a warning, not a blocker. Each says what is skipped without it.
    def optional(id_, label, ok, exe, what, brew, url, used=True):
        if ok: st, fix = "ok", ""
        elif not used: st, fix = "off", ""
        else: st, fix = "warn", what
        if host.LINUX and brew and st == "warn":
            fix = f"{fix} Install: {apt_hint([APT.get(brew, brew)])}"; brew = url = ""
        items.append({"id": id_, "label": label, "status": st, "detail": exe, "fix": fix,
                      "brew": brew if st == "warn" else "", "url": url if st == "warn" else "", "optional": True})
    optional("mkvtoolnix", "MKVToolNix", os.path.exists(tv.MKVMERGE), tv.MKVMERGE,
             "Without it, a TV title that holds several episodes is kept whole and goes to the review folder. "
             "Install the MKVToolNix app into Applications (or with Homebrew).", "mkvtoolnix", config.MKVTOOLNIX_URL)
    optional("ddrescue", "GNU ddrescue", os.path.exists(recovery.DDRESCUE), recovery.DDRESCUE,
             "Without it, recovery tier 3 (disc image) is skipped.", "ddrescue", "", used=recovery.rcb("tier3", True))
    optional("ffmpeg", "FFmpeg", os.access(recovery.FFMPEG, os.X_OK), recovery.FFMPEG,
             "Without it, recovery tier 4 (salvage) is skipped. Install it with Homebrew, or download the ffmpeg "
             f"program and put it in {os.path.join(config.DATA, 'tools', 'bin')}.", "ffmpeg", config.FFMPEG_URL,
             used=recovery.rcb("tier4", True))
    if host.LINUX and not host.CONTAINER:
        from . import mkvkey
        optional("faketime", "faketime", bool(mkvkey.faketime()), mkvkey.faketime() or "faketime",
                 "Without it, you hear that MakeMKV's key has expired only once it has, not a week before.",
                 "faketime", "", used=os.access(config.MKV, os.X_OK))
    if config.APP_EXEC and app_location_problem():
        items.append({"id": "app_location", "label": "disc-autorip location", "status": "missing", "brew": "",
                      "detail": app_bundle_path(), "fix": app_location_problem()})
    if host.LINUX:
        dev = host.device()
        add("drive", "Optical drive", os.path.exists(dev), dev,
            "No drive found. Plug it in, or set the drive's device in Advanced settings.")
        if os.path.exists(dev):
            add("drive_read", "Direct drive access (tier 3)", os.access(dev, os.R_OK), dev,
                host.raw_access_fix(dev), needed=recovery.rcb("tier3", True))
        if host.CONTAINER:
            from . import addon
            if addon.ADDON:
                warn = addon.storage_warning(library.lib_root() if library.lib_mode() == "folder" else "",
                                             config.path("general", "staging_dir"))
                items.append({"id": "storage", "label": "Where rips are kept", "status": "warn" if warn else "ok",
                              "detail": warn or "not on Home Assistant's small internal storage", "fix": addon.STORAGE_FIX if warn else "",
                              "brew": ""})
            if recovery.rcb("tier3", True) and not addon.ADDON:     # nothing an add-on user could change
                fuse = os.path.exists("/dev/fuse")
                optional("fuse", "Disc-image mounting (/dev/fuse)", fuse, "/dev/fuse",
                         "Without it, recovery tier 3 has MakeMKV read the disc image as an ISO file: fine for "
                         "DVDs, and for Blu-rays whose keys MakeMKV knows. To mount Blu-ray images too, give the "
                         "container /dev/fuse and the SYS_ADMIN capability (see docs/docker.md).", "", "")
        else:
            add("secret_tool", "Keyring tool (secret-tool)", bool(shutil.which("secret-tool")), "",
                "Saves passwords and tokens in your desktop keyring.", "secret-tool",
                needed=library.lib_mode() == "smb" or notify.ha_enabled() or tmdb.tmdb_enabled())
            add("notify_send", "Desktop notifications (notify-send)", bool(shutil.which("notify-send")), "",
                "", "notify-send", needed=config.cb("notify", "macos_notification", False))
    has_clang = bool(shutil.which("clang"))
    built = os.access(drive.HOLD_BIN, os.X_OK) and not drive.hold_needs_build()
    if host.MAC: add("hold_disc", "hold_disc helper", built, drive.HOLD_BIN,
        "Build it: autorip.py --build-hold (or the Build button in the settings screen)." if has_clang else "Install Apple's command-line tools first: xcode-select --install",
        needed=config.cb("hold", "enabled", True) and host.MAC)
    mode = library.lib_mode()
    if mode == "folder":
        mp = library.lib_root()
        if host.CONTAINER and (not mp or not os.path.isdir(mp) or not host.on_a_mount(mp)):
            # Not mounted: rips would land inside the container and be lost when it's replaced.
            items.append({"id": "library", "label": "Library folder", "status": "missing", "brew": "",
                          "detail": mp or "(not set)",
                          "fix": f"Mount your library into the container: -v /path/to/library:{mp or '/library'} "
                                 "(compose: volumes:). Until it is, finished rips wait in the data folder's staging area."})
        else:
            add("library", "Library folder", bool(mp) and os.path.isdir(mp), mp or "(not set)",
                "Pick a folder that exists (an external drive must be plugged in).")
    else:
        add("library", "NAS share", library.lib_configured() and bool(config.c("nas", "user")),
            f"smb://{config.c('nas','user')}@{config.c('nas','server')}/{config.c('nas','share')}", "Fill in server, share and user name.")
        add("nas_password", "NAS password in keychain", smb_password_saved(), "",
            "Save the NAS password in the settings screen." if host.LINUX else
            "Save the NAS password in the settings screen (or connect once in Finder and tick Remember).")
    if notify.ha_enabled():
        add("ha_token", "Home Assistant token in keychain", bool(notify.ha_token()), "",
            "Paste a long-lived access token (HA profile page, Security tab) in the settings screen.")
    if config.cb("mqtt", "enabled", False):
        from . import homeassistant
        hs, st = homeassistant.settings(), homeassistant.read_status()
        if hs["username"]:
            add("mqtt_password", "MQTT password in keychain", bool(homeassistant.password(hs)), "",
                "Save the MQTT user's password in the settings screen (Home Assistant).")
        fresh = time.time() - st.get("updated", 0) < 600
        add("mqtt", "Home Assistant (MQTT)", bool(st.get("connected")) and fresh and homeassistant.bridge_running(),
            st.get("error") or (f"connected to {hs['host']}" if st.get("connected") else "not connected yet"),
            "The bridge starts within a minute of the background job's next run. Check the broker address, user and "
            "password, then use Test connection in the settings screen. See docs/home-assistant.md.")
    if tmdb.tmdb_enabled():
        add("tmdb_key", "TMDB key in keychain", bool(config.keychain(config.c("tmdb", "token_keychain_service") or "tmdb-token")), "",
            "Save a TMDB API key (free at themoviedb.org) in the settings screen, or turn episode lookup off.")
    from . import mediaservers
    for sec, label, svc_key, dflt, what in (("plex", "Plex token", "token_keychain_service", "plex-token", "Plex token"),
                                            ("emby", "Emby API key", "api_key_keychain_service", "emby-api-key", "Emby API key")):
        if config.cb(sec, "enabled", False):
            add(f"{sec}_key", f"{label} in keychain", bool(config.keychain(config.c(sec, svc_key) or dflt)), "",
                f"Save the {what} in the settings screen (Library, Tell Plex, Emby or Kodi about new rips).")
    if config.cb("kodi", "enabled", False) and config.c("kodi", "user"):
        add("kodi_password", "Kodi password in keychain", bool(mediaservers.kodi_password()), "",
            "Save Kodi's web server password in the settings screen (Library, Tell Plex, Emby or Kodi about new rips).")
    if detect.jellyfin_enabled():
        add("jellyfin_key", "Jellyfin API key in keychain", bool(detect.jellyfin_key()), "",
            "Create an API key in Jellyfin (Dashboard, API Keys) and save it in the settings screen.")
    try:
        config.load_state(); state_err = ""
    except config.StateCorrupt as e:
        state_err = str(e)
    add("state", "Disc history (processed.json)", not state_err, state_err or config.path("general", "state_file"),
        "Nothing is ripped until this is fixed. Repair the file, or move it away to start a fresh history "
        "(discs still in the drive would then be ripped again).")
    if host.MAC:
        items.append(permissions.summary())
    if host.MAC and config.APP_EXEC:
        # Running inside disc-autorip.app: the menu bar, notifications and permissions all belong to this app.
        items.append({"id": "app", "label": "Menu-bar app", "brew": "", "status": "ok", "detail": app_bundle_path(),
                      "fix": ""})
    elif host.MAC and (sys.platform == "darwin" or os.path.exists(app.app_path())):
        built = os.path.exists(app.app_path())
        items.append({"id": "app", "label": "Menu-bar app", "brew": "",
                      "status": "ok" if built and notify.app_alive() else ("warn" if built else "off"),
                      "detail": app.app_path(),
                      "fix": "" if built and notify.app_alive() else ("Built but not running: open Disc Autorip from Applications."
                             if built else "Optional. Shows progress in the menu bar and sends notifications as Disc Autorip.")})
    st = agent_status()
    if host.CONTAINER:
        items.append({"id": "agent", "label": "Background job", "brew": "", "detail": "autorip --serve",
                      "status": "ok" if st["loaded"] else "missing",
                      "fix": "" if st["loaded"] else "The container runs the background job: start it with "
                             "`autorip --serve` (the image does this unless you replaced its command)."})
        return items
    want = agent_program()[0]
    prog = st.get("program", "")
    if st["loaded"] and st.get("wrapper") == "run_autorip_launchd.sh":
        items.append({"id": "agent", "label": "Background job", "status": "warn", "brew": "", "detail": st["plist"],
                      "fix": "The job runs a hand-made wrapper (run_autorip_launchd.sh). Reinstall it: the built-in "
                             "one does the same job and keeps working after updates."})
    elif st["loaded"] and network_helper() and st.get("wrapper") != "run-trigger.sh":
        items.append({"id": "agent", "label": "Background job", "status": "warn", "brew": "", "detail": st["plist"],
                      "fix": "Reinstall the job, so Home Assistant traffic goes through the network helper "
                             "(macOS can keep Python off the local network when it runs in the background)."})
    elif st["loaded"] and prog and prog.startswith("/") and not os.access(prog, os.X_OK):
        items.append({"id": "agent", "label": "Background job", "status": "missing", "brew": "", "detail": st["plist"],
                      "fix": f"The job runs {prog}, which no longer exists (moved app or upgraded Python). "
                             "Reinstall it."})
    elif st["loaded"] and prog and prog != want:
        items.append({"id": "agent", "label": "Background job", "status": "warn", "brew": "", "detail": st["plist"],
                      "fix": f"The job runs {prog}. Reinstall it so it runs {want}, which keeps working "
                             "after updates."})
    else:
        add("agent", "Background job", st["loaded"], st["plist"],
            "Install the background job so discs are ripped when inserted." if not st["installed"]
            else "The job is installed but not loaded: reinstall it.")
    return items

def run_check(as_json=False):
    items = check_items()
    if as_json:
        print(json.dumps({"items": items, "enabled": config.cb("general", "enabled"), "dry_run": config.DRY,
                          "brew": brew_path()}, indent=1))
    else:
        for it in items:
            tag = {"ok": "OK     ", "warn": "WARN   ", "missing": "MISSING", "off": "unused "}[it["status"]]
            fix = it["fix"] + (f" Install: brew install {it['brew']}" if it["brew"] else "")
            print(f"{tag}  {it['label']}" + (f"  -> {fix}" if fix else ""))
        if host.MAC and sum(1 for i in items if i["brew"] and i["status"] == "missing") > 1:
            print(f"Tip: install every missing Homebrew tool at once with:  brew bundle --file '{os.path.join(config.HERE, 'Brewfile')}'")
        print(f"enabled={config.cb('general','enabled')} dry_run={config.DRY} notify={config.cb('notify','enabled')}")
    return 0 if all(i["status"] in ("ok", "warn", "off") for i in items) else 1

def stable_python(exe=None):
    """A python3 path that survives upgrades. sys.executable is often versioned (Homebrew:
    /opt/homebrew/Cellar/python@3.12/3.12.7/..., python.org: .../Python.framework/Versions/3.12/...) and disappears
    after `brew upgrade`. Use the bin/python3 symlink of the same installation when there is one."""
    exe = exe or sys.executable
    real = os.path.realpath(exe)
    roots = [r for r in ("/opt/homebrew/", "/usr/local/", "/Library/Frameworks/Python.framework/") if real.startswith(r)]
    if not roots: return exe
    if roots[0] == "/Library/Frameworks/Python.framework/": links = ["/usr/local/bin/python3"]
    else: links = [os.path.join(roots[0], "bin", "python3")]
    for link in links:
        lr = os.path.realpath(link)
        if os.access(link, os.X_OK) and (lr.startswith(roots[0]) or os.path.dirname(lr) == os.path.dirname(real)):
            return link
    return exe

def launcher():
    """The command that runs autorip, for the background job and the menu-bar app, in this order:
    - disc-autorip.app: the app's own signed executable, so macOS privacy grants (Local Network, removable and
      network volumes) belong to one app that keeps its identity across updates;
    - a packaged install sets DISC_AUTORIP_LAUNCHER to a path that stays the same across upgrades (Homebrew's
      bin/disc-autorip);
    - a git clone: an upgrade-proof python3 and this autorip.py."""
    if config.APP_EXEC and os.access(config.APP_EXEC, os.X_OK): return [config.APP_EXEC]
    env = os.environ.get("DISC_AUTORIP_LAUNCHER", "").strip()
    return [env] if env else [stable_python(), os.path.join(config.HERE, "autorip.py")]

def agent_program():
    return launcher() + ["--trigger"]

# ---- the network helper (Mac, not the app): see disc_autorip/launchd/run-trigger.sh
HELPERS = ("run-trigger.sh", "ha-sender.sh", "mqtt-relay.sh")
HELPER_DIR = os.path.join(config.DATA, "bin")
WRAPPERS = ("run-trigger.sh", "run_autorip_launchd.sh")     # ours, and the hand-made one it replaces

def network_helper():
    """Whether the background job runs through /bin/sh helpers, so Home Assistant and MQTT traffic leaves the Mac
    from Apple's own tools. [agent] network_helper = auto (the default: on a Mac when Disc Autorip isn't the app,
    because macOS Local Network privacy can keep a launchd-run Python off the local network), true or false."""
    v = (config.c("agent", "network_helper") or "auto").strip().lower()
    if v in ("true", "yes", "on", "1"): return host.MAC
    if v in ("false", "no", "off", "0"): return False
    return host.MAC and not config.APP_EXEC

def write_helpers():
    """Copy the helper scripts to the data folder's bin/, which stays put across upgrades (a Homebrew upgrade moves
    the package). Rewrites only what changed. Returns the folder."""
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "launchd")
    os.makedirs(HELPER_DIR, exist_ok=True)
    for n in HELPERS:
        with open(os.path.join(src, n), "rb") as f: data = f.read()
        dest = os.path.join(HELPER_DIR, n)
        try:
            with open(dest, "rb") as f: same = f.read() == data
        except OSError:
            same = False
        if not same: recovery._write_atomic(dest, data, 0o755)
    return HELPER_DIR

def agent_arguments():
    """The background job's ProgramArguments."""
    if network_helper():
        return ["/bin/sh", os.path.join(HELPER_DIR, "run-trigger.sh")] + agent_program()
    return agent_program()

def program_of(args):
    """The program a job's ProgramArguments run, past a /bin/sh wrapper: (program, wrapper name or "")."""
    args = [str(a) for a in args or []]
    if len(args) >= 2 and os.path.basename(args[0]) == "sh" and os.path.basename(args[1]) in WRAPPERS:
        w = os.path.basename(args[1])
        return (args[2] if w == "run-trigger.sh" and len(args) > 2 else args[1]), w
    return (args[0] if args else ""), ""

def app_bundle_path():
    """/path/to/disc-autorip.app when run from the app, else ""."""
    if not config.APP_EXEC: return ""
    p = os.path.abspath(config.APP_EXEC)
    for _ in range(3): p = os.path.dirname(p)          # .../X.app/Contents/MacOS/exe -> .../X.app
    return p

def app_location_problem():
    """Why the background job can't point at this copy of the app, or "". Opened straight from the disk image or
    from Downloads without moving it, macOS runs the app from a temporary read-only copy (App Translocation) or
    from /Volumes/..., which disappears when the disk image is ejected."""
    p = app_bundle_path()
    if not p: return ""
    if "/AppTranslocation/" in p or p.startswith("/Volumes/") or p.startswith("/private/var/folders/"):
        return ("Move disc-autorip to your Applications folder first, then open it from there. It's running from "
                "the disk image or a temporary copy, so the background job would stop working.")
    return ""

DEFAULT_LABEL = "local.disc-autorip"

def existing_agent_label():
    """Mac: the label of a LaunchAgent that already runs disc-autorip (autorip.py, Homebrew's disc-autorip or the
    app, with --trigger), such as one set up by hand before the settings screen existed. Lets a config.ini without
    [agent] label find that job instead of installing a second one beside it. One pointing at this copy wins."""
    if not host.MAC: return ""
    found = []
    for p in sorted(glob.glob(os.path.expanduser("~/Library/LaunchAgents/*.plist"))):
        try:
            with open(p, "rb") as f: pl = plistlib.load(f)
            args = [str(a) for a in pl.get("ProgramArguments") or []]
            label = str(pl.get("Label") or "")
        except Exception:
            continue
        runs_us = any(os.path.basename(a) in ("autorip.py", "disc-autorip") + WRAPPERS for a in args)
        if label and runs_us and "--trigger" in args:
            here = os.path.join(config.HERE, "autorip.py") in args or (config.APP_EXEC and config.APP_EXEC in args)
            found.append((not here, label != DEFAULT_LABEL, label))
    return min(found)[2] if found else ""

def agent_label():
    return config.c("agent", "label") or existing_agent_label() or DEFAULT_LABEL

def agent_plist():
    if host.LINUX: return os.path.join(host.unit_dir(), host.unit_names(agent_label())[1])
    return os.path.expanduser(f"~/Library/LaunchAgents/{agent_label()}.plist")

def agent_status():
    if host.CONTAINER:
        from . import serve
        up = serve.running()
        return {"label": agent_label(), "plist": serve.PID_FILE, "installed": True, "loaded": up,
                "program": "autorip --serve", "wrapper": ""}
    if host.LINUX: return host.job_status(agent_label())
    p = agent_plist(); loaded = False
    try:
        loaded = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{agent_label()}"],
                                capture_output=True, timeout=10).returncode == 0
    except Exception:
        pass
    prog = wrapper = ""
    try:
        with open(p, "rb") as f: prog, wrapper = program_of(plistlib.load(f).get("ProgramArguments"))
    except Exception:
        pass
    return {"label": agent_label(), "plist": p, "installed": os.path.exists(p), "loaded": loaded, "program": prog,
            "wrapper": wrapper}

CONTAINER_JOB = ("In the Docker image the container itself runs the background job (autorip --serve): "
                 "stop or start the container instead.")

def install_agent(replace_label=""):
    """Write the background job for THIS install, then (re)load it. Returns (ok, message).
    replace_label: the job's previous label, when it was renamed. The old job is only removed once the new one is
    loaded; if loading fails, the old one is loaded again, so you are never left without a background job.
    The caller must hold the rip lock: unloading the job stops a running rip."""
    if host.CONTAINER: return False, CONTAINER_JOB
    problem = app_location_problem()
    if problem: return False, problem
    logs = config.LOGS_DIR; os.makedirs(logs, exist_ok=True); os.makedirs(config.STATE_DIR, exist_ok=True)
    old_label = replace_label if replace_label and replace_label != agent_label() else ""
    if host.LINUX:
        ok, msg = host.install_job(agent_label(), agent_program(),
                                   int(config.c("agent", "poll_interval_sec") or 60), logs)
        if ok and old_label: host.uninstall_job(old_label)
        return ok, msg + (f" (replaced {old_label})" if ok and old_label else "")
    if network_helper(): write_helpers()
    pl = {"Label": agent_label(),
          "ProgramArguments": agent_arguments(),
          "StartOnMount": True,                                    # most DVDs and Blu-rays mount
          "StartInterval": int(config.c("agent", "poll_interval_sec") or 60),  # backup poll for discs that don't
          "RunAtLoad": False, "ProcessType": "Background",
          "StandardOutPath": os.path.join(logs, "launchd.out"), "StandardErrorPath": os.path.join(logs, "launchd.err")}
    if config.DATA != config.HERE or network_helper(): pl["EnvironmentVariables"] = {"DISC_AUTORIP_HOME": config.DATA}
    if config.APP_BUNDLE_ID: pl["AssociatedBundleIdentifiers"] = [config.APP_BUNDLE_ID]   # named in Login Items
    p = agent_plist(); os.makedirs(os.path.dirname(p), exist_ok=True)
    dom = f"gui/{os.getuid()}"
    old_plist = os.path.expanduser(f"~/Library/LaunchAgents/{old_label}.plist") if old_label else ""
    try:
        with open(p, "rb") as f: previous = f.read()
    except OSError:
        previous = None
    recovery._write_atomic(p, plistlib.dumps(pl), 0o644)
    subprocess.run(["launchctl", "bootout", f"{dom}/{agent_label()}"], capture_output=True)
    if old_label: subprocess.run(["launchctl", "bootout", f"{dom}/{old_label}"], capture_output=True)
    r = subprocess.run(["launchctl", "bootstrap", dom, p], capture_output=True, text=True)
    if r.returncode != 0:
        # Put back whatever was running before.
        if previous is not None: recovery._write_atomic(p, previous, 0o644)
        else:
            try: os.remove(p)
            except OSError: pass
        for back in ([old_plist] if old_plist and os.path.exists(old_plist) else []) + ([p] if previous is not None else []):
            subprocess.run(["launchctl", "bootstrap", dom, back], capture_output=True)
        return False, f"launchctl bootstrap failed: {(r.stderr or r.stdout).strip()[:200]}. The previous job was kept."
    if old_plist and os.path.exists(old_plist):
        os.remove(old_plist)
    if old_label: uninstall_relay(old_label)
    if relay_loaded(): install_relay()          # the bridge's job follows the main job's program and label
    return True, f"installed and loaded {p}" + (f" (replaced {old_label})" if old_label else "")

# ---- the Home Assistant bridge's own job (Mac, network helper): see disc_autorip/launchd/mqtt-relay.sh
def relay_label(base=None):
    return f"{base or agent_label()}.mqtt"

def relay_plist(base=None):
    return os.path.expanduser(f"~/Library/LaunchAgents/{relay_label(base)}.plist")

def relay_loaded():
    try:
        return subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{relay_label()}"],
                              capture_output=True, timeout=10).returncode == 0
    except Exception:
        return False

def install_relay():
    """Write and load the bridge's LaunchAgent: kept running by launchd, restarted 10 s after it ends."""
    write_helpers(); os.makedirs(config.LOGS_DIR, exist_ok=True)
    log = os.path.join(config.LOGS_DIR, "homeassistant.log")
    pl = {"Label": relay_label(), "ProgramArguments": ["/bin/sh", os.path.join(HELPER_DIR, "mqtt-relay.sh")] + launcher(),
          "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 10, "ProcessType": "Background",
          "EnvironmentVariables": {"DISC_AUTORIP_HOME": config.DATA}, "StandardOutPath": log, "StandardErrorPath": log}
    if config.APP_BUNDLE_ID: pl["AssociatedBundleIdentifiers"] = [config.APP_BUNDLE_ID]
    p = relay_plist(); os.makedirs(os.path.dirname(p), exist_ok=True)
    recovery._write_atomic(p, plistlib.dumps(pl), 0o644)
    dom = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{dom}/{relay_label()}"], capture_output=True)
    r = subprocess.run(["launchctl", "bootstrap", dom, p], capture_output=True, text=True)
    if r.returncode != 0:
        return False, f"launchctl bootstrap failed for the Home Assistant bridge: {(r.stderr or r.stdout).strip()[:200]}"
    return True, f"installed and loaded {p}"

def uninstall_relay(base=None):
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{relay_label(base)}"], capture_output=True)
    p = relay_plist(base)
    if os.path.exists(p): os.remove(p)

def kick_agent():
    """Start one run of the background job now (after settings change, or a requeue)."""
    if host.CONTAINER:
        from . import serve
        return serve.kick()
    if host.LINUX: return host.kick_job(agent_label())
    subprocess.run(["launchctl", "kickstart", f"gui/{os.getuid()}/{agent_label()}"], capture_output=True, timeout=10)

def uninstall_agent():
    if host.CONTAINER: return False, CONTAINER_JOB
    if host.LINUX: return host.uninstall_job(agent_label())
    uninstall_relay()
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{agent_label()}"], capture_output=True)
    p = agent_plist()
    if os.path.exists(p): os.remove(p)
    return True, f"removed {p}"
