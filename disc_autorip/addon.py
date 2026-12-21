"""The Home Assistant add-on (packaging/home-assistant/addon): the Docker image run by the Supervisor, with
DISC_AUTORIP_ADDON=1. At every start, `autorip --serve` calls apply(), which:

  * takes the add-on's options (/data/options.json, set on the add-on's Configuration tab): the library folder,
    where rips are staged, the MakeMKV key, and a password for the settings screen's own port;
  * connects to Home Assistant's MQTT broker without any typing: the Supervisor tells add-ons where the
    Mosquitto add-on is and gives them a login (services: mqtt:want). A broker you entered yourself is kept.

The settings screen is opened from Home Assistant's sidebar (ingress). Home Assistant has already signed you in, so
requests from its ingress proxy (DISC_AUTORIP_TRUSTED_PROXY, 172.30.32.2) need no second password."""
import json, os, time, urllib.request
from . import config, host

ADDON = host.CONTAINER and os.environ.get("DISC_AUTORIP_ADDON", "") == "1"
OPTIONS = os.environ.get("DISC_AUTORIP_ADDON_OPTIONS") or "/data/options.json"
SUPERVISOR = (os.environ.get("DISC_AUTORIP_SUPERVISOR_URL") or "http://supervisor").rstrip("/")
MQTT_MARK = os.path.join(config.STATE_DIR, "addon_mqtt.json")      # the broker we set up, so we know it's ours
DATA = os.environ.get("DISC_AUTORIP_ADDON_DATA") or "/data"        # the add-on's own folder: Home Assistant's disk
STORAGE_FIX = ("Add your NAS in Home Assistant under Settings > System > Storage > Add network storage (usage: "
               "Media), then set library_folder to /media/<its name> on the add-on's Configuration tab.")

def _dev(path):
    p = os.path.realpath(path)
    while not os.path.exists(p) and p != "/": p = os.path.dirname(p)     # a folder not made yet: where it would go
    return os.stat(p).st_dev

def on_home_assistant_storage(path):
    """path is on the same disk as the add-on's /data: Home Assistant's own storage (32 GB in all on a Green), not
    network storage mounted under /media."""
    try: return _dev(path) == _dev(DATA)
    except OSError: return False

BIG_DISK = 500 * 10**9     # Home Assistant's data moved to a disk this size or bigger: rips may live there

def storage_warning(lib, staging):
    """None, or what's wrong when rips would be kept on Home Assistant's own storage (a Green's 32 GB, an SD
    card, a small SSD). Fine on a big disk Home Assistant's data was moved to."""
    where = [w for w, p in (("the library", lib), ("staging", staging)) if p and on_home_assistant_storage(p)]
    if not where: return None
    import shutil
    try: du = shutil.disk_usage(DATA)
    except OSError: return None
    if du.total >= BIG_DISK: return None
    return (f"{' and '.join(where).capitalize()} {'is' if len(where) == 1 else 'are'} on Home Assistant's own "
            f"storage ({du.total / 10**9:.0f} GB disk, {du.free / 10**9:.0f} GB free). One Blu-ray is 20-50 GB.")

def options():
    try:
        with open(OPTIONS, encoding="utf-8") as f: o = json.load(f)
    except (OSError, ValueError):
        return {}
    return o if isinstance(o, dict) else {}

def supervisor(path):
    """GET a Supervisor API path; its "data", or None."""
    token = os.environ.get("SUPERVISOR_TOKEN", "")
    if not token: return None
    req = urllib.request.Request(SUPERVISOR + path, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10) as r:
            d = json.load(r)
    except (OSError, ValueError) as e:
        config.log(f"add-on: Supervisor {path}: {str(e)[:160]}")
        return None
    return d.get("data") if isinstance(d, dict) and d.get("result") == "ok" else None

RESTART_MARK = os.path.join(config.STATE_DIR, "addon_restart.json")

def supervisor_post(path):
    """POST to a Supervisor API path; True if it answered 2xx."""
    token = os.environ.get("SUPERVISOR_TOKEN", "")
    if not token: return False
    req = urllib.request.Request(SUPERVISOR + path, data=b"", method="POST",
                                 headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=30) as r:
            return 200 <= r.status < 300
    except Exception as e:
        config.log(f"add-on: Supervisor {path}: {str(e)[:160]}")
        return False

def restart_for_drives(missing):
    """A drive was plugged in after the start and its /dev file couldn't be made here (no CAP_MKNOD on newer
    installs). Restart the add-on through the Supervisor, which hands it every drive on the devices: list at start.
    Called between discs only. Once per set of drives: if a restart didn't help (a drive past sr3 or sg15, say),
    it isn't restarted again for the same drives. Once no drive is missing, that is forgotten, so unplugging a drive
    and plugging it in again later restarts again. True when the restart was asked for: start nothing more."""
    if not ADDON: return False
    if not missing:                                   # every drive has its file: the next plug-in may restart again
        try: os.remove(RESTART_MARK)
        except FileNotFoundError: pass
        return False
    try:
        with open(RESTART_MARK, encoding="utf-8") as f: last = json.load(f)
    except (OSError, ValueError): last = {}
    if sorted(missing) == last.get("drives"):
        if not last.get("said"):
            config.log("add-on: restarting didn't give the add-on " + ", ".join(missing) + ". Only /dev/sr0-sr3 and "
                       "/dev/sg0-sg15 can be given to it; unplug other USB storage devices, or report it on GitHub.")
            last["said"] = True; config.save_json_atomic(RESTART_MARK, last)
        return False
    os.makedirs(config.STATE_DIR, exist_ok=True)
    config.save_json_atomic(RESTART_MARK, {"drives": sorted(missing), "t": time.time()})
    config.log("add-on: a drive was plugged in (" + ", ".join(missing) + "); restarting the add-on to use it")
    return supervisor_post("/addons/self/restart")

def _mark():
    try:
        with open(MQTT_MARK, encoding="utf-8") as f: return json.load(f)
    except (OSError, ValueError):
        return {}

def mqtt_settings():
    """Settings to apply (section.key=value) for Home Assistant's own broker, and its password. ([], None) when the
    broker isn't there, or you set up another broker yourself (in the settings screen)."""
    from . import homeassistant
    s = homeassistant.settings()
    mark = _mark()
    if s["host"] and s["host"] != mark.get("host"): return [], None           # your own broker: left alone
    svc = supervisor("/services/mqtt")
    if not svc or not svc.get("host"): return [], None
    sets = [f"mqtt.host={svc['host']}", f"mqtt.port={int(svc.get('port') or 1883)}",
            f"mqtt.username={svc.get('username') or ''}", f"mqtt.tls={'true' if svc.get('ssl') else 'false'}"]
    if not mark: sets.append("mqtt.enabled=true")     # first time only: switching it off later sticks
    return sets, svc.get("password") or ""

def apply():
    """Called by `autorip --serve` at every start of the add-on. Returns the settings it changed."""
    from . import app, homeassistant, serve
    o = options()
    sets = []
    lib = str(o.get("library_folder") or "").strip().rstrip("/")
    if lib: sets += ["nas.type=folder", f"nas.library_folder={lib}"]
    staging = str(o.get("staging_folder") or "").strip().rstrip("/") or (
        os.path.join(lib, ".disc-autorip-staging") if lib else "")
    if staging: sets.append(f"general.staging_dir={staging}")
    msets, mpw = mqtt_settings()
    sets += msets
    if sets and app.set_setting(sets) != 0:
        config.log("add-on: couldn't apply the add-on's options: " + ", ".join(sets))
    if msets:
        if mpw is not None:
            host.secret_set(homeassistant.settings()["password_keychain_service"], mpw)
        os.makedirs(config.STATE_DIR, exist_ok=True)
        config.save_json_atomic(MQTT_MARK, {"host": dict(x.split("=", 1) for x in msets)["mqtt.host"]})
        config.log("add-on: MQTT broker from Home Assistant: " + dict(x.split("=", 1) for x in msets)["mqtt.host"])
    key = str(o.get("makemkv_key") or "").strip()
    if key: serve.makemkv_key(key)
    pw = str(o.get("ui_password") or "")
    if pw: os.environ["DISC_AUTORIP_UI_PASSWORD"] = pw          # for the settings screen started after this
    warn = storage_warning(lib, staging)
    if warn: config.log(f"add-on: WARNING: {warn} {STORAGE_FIX}")
    return sets
