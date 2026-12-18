"""The Home Assistant add-on (packaging/home-assistant/addon): the Docker image run by the Supervisor, with
DISC_AUTORIP_ADDON=1. At every start, `autorip --serve` calls apply(), which:

  * takes the add-on's options (/data/options.json, set on the add-on's Configuration tab): the library folder,
    where rips are staged, the MakeMKV key, and a password for the settings screen's own port;
  * connects to Home Assistant's MQTT broker without any typing: the Supervisor tells add-ons where the
    Mosquitto add-on is and gives them a login (services: mqtt:want). A broker you entered yourself is kept.

The settings screen is opened from Home Assistant's sidebar (ingress). Home Assistant has already signed you in, so
requests from its ingress proxy (DISC_AUTORIP_TRUSTED_PROXY, 172.30.32.2) need no second password."""
import json, os, urllib.request
from . import config, host

ADDON = host.CONTAINER and os.environ.get("DISC_AUTORIP_ADDON", "") == "1"
OPTIONS = os.environ.get("DISC_AUTORIP_ADDON_OPTIONS") or "/data/options.json"
SUPERVISOR = (os.environ.get("DISC_AUTORIP_SUPERVISOR_URL") or "http://supervisor").rstrip("/")
MQTT_MARK = os.path.join(config.STATE_DIR, "addon_mqtt.json")      # the broker we set up, so we know it's ours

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
    return sets
