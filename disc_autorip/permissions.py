"""macOS privacy permissions (--check-permissions) and the library connection test (--test-library).

An unattended background job can't answer macOS privacy prompts, and a prompt nobody answers is a silent "no" (for
example "No route to host" for Home Assistant). So the setup screen runs these probes while you're at the Mac: each
does what the background job will do, so macOS asks now. Grants belong to the program that asked: inside
disc-autorip.app that is the app, for the settings screen, the menu bar and the background job alike."""
import datetime, errno, json, os, plistlib, socket, subprocess, urllib.parse
from . import config, drive, host, library, notify

PERMS_FILE = os.path.join(config.STATE_DIR, "permissions.json")
PANES = {
    "local_network": "x-apple.systempreferences:com.apple.preference.security?Privacy_LocalNetwork",
    "files": "x-apple.systempreferences:com.apple.preference.security?Privacy_FilesAndFolders",
    "full_disk": "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles",
}

def identity():
    """The program macOS holds the background job's grants against."""
    from . import setup
    return setup.agent_program()[0]

def _url_host_port(url, default_port):
    try:
        u = urllib.parse.urlparse(url)
        return u.hostname, u.port or ({"https": 443, "http": 80}.get(u.scheme, default_port))
    except ValueError:
        return None, None

def _probe_connect(h, port):
    try:
        with socket.create_connection((h, port), timeout=6): return "ok", f"reached {h}:{port}"
    except ConnectionRefusedError:
        return "ok", f"reached {h} (port {port} closed, but the network path works)"
    except socket.gaierror:
        return "warn", f"can't find {h} on the network: check the address"
    except TimeoutError:
        return "warn", f"{h}:{port} didn't answer: is it on?"
    except OSError as e:
        if e.errno in (errno.EHOSTUNREACH, errno.ENETUNREACH):
            return "blocked", (f"{h}: no route to host. If the address is right, macOS is blocking local network "
                               "access: allow disc-autorip under Local Network.")
        return "warn", f"{h}:{port}: {e.strerror or e}"

def probe_folder(p, write=False):
    try:
        os.listdir(p)
        if write:
            t = os.path.join(p, f".disc-autorip-probe-{os.getpid()}")
            with open(t, "w") as f: f.write("ok")
            os.remove(t)
        return "ok", f"can {'write to' if write else 'read'} {p}"
    except PermissionError:
        return "blocked", (f"macOS denied access to {p}: allow disc-autorip under Files and Folders." if host.MAC
                           else f"no permission to use {p}")
    except OSError as e:
        return "warn", f"{p}: {e.strerror or e}"

def _disc_mountpoint():
    disk = drive.optical_disk()
    if not disk: return ""
    try:
        pl = plistlib.loads(subprocess.run(["diskutil", "info", "-plist", disk], capture_output=True, timeout=30).stdout)
        return pl.get("MountPoint") or ""
    except Exception:
        return ""

def probe():
    """Run every probe that applies to this setup. Returns a list of {id, label, status, detail, pane} and saves it
    (with the identity it was run for) to state/permissions.json."""
    out = []
    def add(id_, label, status, detail, pane):
        out.append({"id": id_, "label": label, "status": status, "detail": detail, "pane": pane if status != "ok" else ""})
    hosts = []
    if notify.ha_enabled():
        h, p = _url_host_port(config.c("notify", "ha_url"), 8123)
        if h: hosts.append(("Home Assistant", h, p))
    if library.lib_mode() == "smb" and config.c("nas", "server"):
        hosts.append(("network share", config.c("nas", "server").strip("[]"), 445))
    for what, sec, port in (("Jellyfin", "jellyfin", 8096), ("Plex", "plex", 32400), ("Emby", "emby", 8096), ("Kodi", "kodi", 8080)):
        if config.cb(sec, "enabled", False) and config.c(sec, "url"):
            h, p = _url_host_port(config.c(sec, "url"), port)
            if h: hosts.append((what, h, p))
    for what, h, p in hosts:
        st, why = _probe_connect(h, p)
        add(f"local_network:{h}", f"Local Network ({what})", st, why, PANES["local_network"])
    if library.lib_mode() == "smb":
        if library.mount_nas():
            st, why = probe_folder(library.lib_root(), write=True)
        else:
            st, why = "warn", f"couldn't connect to the {library.lib_word()}; check the share settings and password"
        add("network_volume", "Network volume (library)", st, why, PANES["files"])
    elif library.lib_root():
        root = library.lib_root()
        if root.startswith("/Volumes/") or not os.path.isdir(root):
            st, why = probe_folder(root, write=True) if os.path.isdir(root) else ("warn", f"{root} isn't there; plug the drive in")
            add("library_volume", "Library drive", st, why, PANES["files"])
    stg = config.path("general", "staging_dir")
    if stg.startswith("/Volumes/") and os.path.isdir(stg):
        st, why = probe_folder(stg, write=True)
        add("staging_volume", "Staging drive", st, why, PANES["files"])
    mp = _disc_mountpoint()
    if mp:
        st, why = probe_folder(mp)
        add("removable_volume", "Removable volume (the disc)", st, why, PANES["files"])
    tcc = os.path.expanduser("~/Library/Application Support/com.apple.TCC/TCC.db")
    try:
        with open(tcc, "rb"): pass
        fda = ("ok", "granted")
    except PermissionError:
        fda = ("off", "Optional. Only needed if macOS keeps blocking a folder after you allowed it above.")
    except OSError as e:
        fda = ("off", f"Optional ({e.strerror}).")
    add("full_disk", "Full Disk Access", fda[0], fda[1], PANES["full_disk"])
    rec = {"identity": identity(), "when": datetime.datetime.now().isoformat(timespec="seconds"), "results": out}
    try: config.save_json_atomic(PERMS_FILE, rec)
    except OSError as e: config.log(f"could not save {PERMS_FILE}: {e}")
    return out

def summary():
    """The Permissions step of the setup checklist, from the last probe run."""
    item = {"id": "permissions", "label": "Privacy permissions", "status": "missing", "brew": "", "detail": "",
            "fix": "Check them while you're at this Mac, so macOS asks now instead of silently blocking the "
                   "background job later.", "results": []}
    try:
        with open(PERMS_FILE) as f: rec = json.load(f)
    except Exception:
        return item
    item["results"] = rec.get("results") or []
    item["detail"] = f"checked {rec.get('when', '').replace('T', ' ')}"
    if rec.get("identity") != identity():
        item["fix"] = ("The background job now runs a different program, and macOS keeps permissions per program. "
                       "Check them again.")
        return item
    bad = [r for r in item["results"] if r["status"] in ("blocked", "warn")]
    if not bad:
        item["status"], item["fix"] = "ok", ""
    else:
        item["status"] = "missing" if any(r["status"] == "blocked" for r in bad) else "warn"
        item["fix"] = " ".join(f"{r['label']}: {r['detail']}" for r in bad)
    return item

def test_library():
    """Connect to the library now (mount the share, list and write a test file), so a keychain or privacy prompt
    appears while someone is at the Mac. Returns (ok, message). The caller holds the rip lock."""
    if not library.lib_configured(): return False, "The library isn't set up yet."
    if not library.mount_nas(): return False, f"Couldn't connect to the {library.lib_word()}. See the log for details."
    st, why = probe_folder(library.lib_root(), write=True)
    return st == "ok", (f"Connected to the {library.lib_word()}." if st == "ok" else why)
