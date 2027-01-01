"""Home Assistant over MQTT: disc-autorip as an HA device, with status, controls, events and phone answers.

`autorip.py --mqtt` is a small long-running bridge, and the only part of disc-autorip that talks to the broker.
The background job starts it (start_bridge(), on every trigger) and starts it again if it stops, so the ripper
never waits on the network: it only writes files the bridge reads.

  * Discovery: retained configs under <discovery prefix>/<component>/<node>/<object>/config make one device,
    "Disc Autorip", with sensors (status, disc, stage, progress, time left, recovery tier, last result, upgrade
    question, needs recovery, needs attention), binary sensors (ripping, disc in drive), switches (rip discs
    automatically, practice mode), a select (recovery mode), buttons (eject, upgrade, keep library copy) and two
    event entities (disc finished, notification).
  * State: one retained JSON message on <prefix>/<node>/state, published when something changes; lists go
    to attribute topics. Availability: <prefix>/<node>/availability, "offline" sent by the broker (last will) if
    the bridge or the Mac goes away.
  * Commands: <prefix>/<node>/set/<what>, and phone notification actions on <prefix>/action
    (DAR_UPGRADE_<id>, DAR_KEEP_<id>, DAR_RIPAGAIN_<id>), which the blueprint in packaging/home-assistant
    forwards from the HA companion app.
  * Events: each finished disc (from state/history.jsonl) and each notification (state/ha_outbox/, written by
    notify.notify) become events that automations can trigger on.
"""
import configparser, fcntl, hashlib, json, os, re, socket, subprocess, sys, threading, time
from . import config, detect, host, mkvkey, mqtt

LOCK = os.path.join(config.STATE_DIR, "mqtt.lock")
OUTBOX = os.path.join(config.STATE_DIR, "ha_outbox")
STATUS_FILE = os.path.join(config.STATE_DIR, "mqtt_status.json")
NODE_FILE = os.path.join(config.STATE_DIR, "mqtt_node_id")      # the node id made when node_id is blank
HISTORY = os.path.join(config.STATE_DIR, "history.jsonl")   # history.HISTORY_FILE

DEFAULTS = {"enabled": "false", "host": "", "port": "1883", "username": "", "password_keychain_service": "mqtt-password",
            "tls": "false", "tls_insecure": "false", "discovery_prefix": "homeassistant", "topic_prefix": "disc_autorip",
            "node_id": "", "notifications": "true"}

# What a finished disc's result means, for the "disc finished" event.
FINISHED = {
    "ripped": ("ripped", "tv-ripped", "upgraded"),
    "partial": ("tv-review", "tv-partial", "upgrade-review"),
    "needs_attention": ("needs-name", "no-name", "ambiguous", "needs-title", "upgrade-question", "unknown"),
    "needs_recovery": ("needs-recovery", "needs-retry"),
    "deferred": ("deferred-recovery",),
    "skipped": ("present", "kept-library-copy", "skip-override", "no-feature", "dry-run"),
}
FINISHED_TYPES = list(FINISHED) + ["failed"]
ATTENTION = {"needs-name", "no-name", "ambiguous", "needs-title", "unknown"}
NOTIFY_TYPES = ["info", "attention", "question"]
PHONE_ACTIONS = {"upgrade": ("UPGRADE", "Upgrade"), "keep": ("KEEP", "Keep library copy"), "rip_again": ("RIPAGAIN", "Rip again")}
NO_DISC = "none"
SKIP_FILM = "Don't rip title {}"   # a Movie title option for a disc with several films            # the title select and waiting sensor when no disc waits
TITLE_BUTTONS = 2           # phone buttons for the likeliest look-alike titles (phones show up to 3 buttons)

def finished_type(result):
    for k, v in FINISHED.items():
        if result in v: return k
    return "failed"

def qid(fp):
    """A short id for a disc, used in phone notification actions (a fingerprint can hold any character)."""
    return hashlib.sha1(fp.encode("utf-8")).hexdigest()[:12]

# ---------------- settings (read fresh from config.ini: the bridge runs for days) ----------------
def settings():
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(config.CONFIG_FILE)
    s = {k: (cp.get("mqtt", k, fallback=v) or "").strip() or v for k, v in DEFAULTS.items()}
    for k in ("enabled", "tls", "tls_insecure", "notifications"): s[k] = s[k].lower() in ("1", "true", "yes", "on")
    s["node_id"] = node_id(s["node_id"])
    s["topic_prefix"] = s["topic_prefix"].strip("/") or "disc_autorip"
    s["discovery_prefix"] = s["discovery_prefix"].strip("/") or "homeassistant"
    return s

def clean_node_id(raw):
    return re.sub(r"[^a-z0-9_]+", "_", (raw or "").lower()).strip("_")

_kept_node = None

def node_id(configured=""):
    """The MQTT node id: Home Assistant's device for this install, in every entity's id and topic. A new one makes
    a new device, and every entity of the old one shows Unavailable.
    Set in config.ini: that. Left blank: made once and kept in state/mqtt_node_id, so a host name that changes (a
    router's DNS turning OfficeMini into Office-Mac-mini.local, 2026-12-22) never makes a new device.
    The first time, it is the id the bridge last connected with (state/mqtt_status.json), so an install whose host
    name already changed keeps its device; else disc_autorip_<host name>. A container's host name changes each
    time it's recreated, so there it is plain disc_autorip. Once made, it isn't made again while running, also when
    the file can't be written or is removed."""
    global _kept_node
    if clean_node_id(configured): return clean_node_id(configured)
    if _kept_node: return _kept_node
    try:
        with open(NODE_FILE) as f: kept = clean_node_id(f.read())
    except OSError: kept = ""
    if not kept:
        made = "disc_autorip" if host.CONTAINER else "disc_autorip_" + (socket.gethostname().split(".")[0] or "mac")
        kept = clean_node_id(read_status().get("node")) or clean_node_id(made) or "disc_autorip"
        try:
            os.makedirs(config.STATE_DIR, exist_ok=True)
            tmp = NODE_FILE + ".tmp"
            with open(tmp, "w") as f: f.write(kept + "\n")
            os.replace(tmp, NODE_FILE)
        except OSError: pass
    _kept_node = kept
    return kept

def enabled():
    return settings()["enabled"]

def password(s):
    return config.keychain(s["password_keychain_service"]) if s["username"] else None

def write_status(**kw):
    try: config.save_json_atomic(STATUS_FILE, dict(kw, updated=time.time()))
    except OSError: pass

def read_status():
    try: return config.read_json(STATUS_FILE)
    except Exception: return {}

# ---------------- for the ripper: hand notifications over, start the bridge ----------------
def queue_notification(title, message, actions=None, fp="", quiet=False, kind=None):
    """Called by notify.notify(): leave the notification for the bridge (it becomes an HA event). Never raises."""
    try:
        s = settings()
        if not s["enabled"] or not s["notifications"]: return
        os.makedirs(OUTBOX, exist_ok=True)
        config.save_json_atomic(os.path.join(OUTBOX, f"{time.time():.6f}-{os.getpid()}.json"),
                                {"title": title, "message": message, "actions": list(actions or []), "fp": fp or "",
                                 "quiet": bool(quiet), "time": time.time(), "kind": kind or ""})
    except Exception as e:
        config.log(f"Home Assistant: notification not queued: {e}")

def bridge_running():
    try:
        with open(LOCK, "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB); fcntl.flock(f, fcntl.LOCK_UN)
        return False
    except OSError:
        return True

def start_bridge():
    """Called on every trigger of the background job: start the bridge if MQTT is on and it isn't running.
    On a Mac with the network helper, the bridge has its own LaunchAgent (mqtt-relay.sh), which launchd keeps
    running: this only makes sure it is loaded. Never raises, so a problem here can't stop a rip."""
    try:
        if not config.cb("mqtt", "enabled", False) or bridge_running(): return False
        from . import setup
        if setup.network_helper():
            if setup.relay_loaded(): return False          # loaded, between connections
            ok, msg = setup.install_relay(); config.log(f"Home Assistant bridge: {msg}")
            return ok
        os.makedirs(config.LOGS_DIR, exist_ok=True)
        with open(os.path.join(config.LOGS_DIR, "homeassistant.log"), "a") as out:
            subprocess.Popen(setup.launcher() + ["--mqtt"], stdout=out, stderr=out, stdin=subprocess.DEVNULL,
                             start_new_session=True)
        return True
    except Exception as e:
        config.log(f"Home Assistant bridge not started: {e}")
        return False

def endpoint():
    """--mqtt-endpoint, for mqtt-relay.sh: "host port tls insecure" (1/0), or None when MQTT is off."""
    s = settings()
    if not s["enabled"] or not s["host"] or not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]+", s["host"]): return None
    port = int(s["port"]) if str(s["port"]).isdigit() and 0 < int(s["port"]) < 65536 else 1883
    return f"{s['host'].strip('[]')} {port} {int(s['tls'])} {int(s['tls_insecure'])}"

def test_connection():
    """--mqtt-test: connect with the saved settings and say how it went. Returns (ok, message)."""
    s = settings()
    if not s["host"]: return False, "Enter the MQTT broker's address first."
    if s["username"] and not password(s): return False, "Save the MQTT password first."
    try:
        c = client_for(s, client_id=s["node_id"] + "_test", will=False).connect()
        c.disconnect()
        return True, f"Connected to {s['host']}:{s['port']}."
    except (OSError, mqtt.MQTTError) as e:
        return False, f"Couldn't connect to {s['host']}:{s['port']}: {e}"

def client_for(s, client_id=None, will=True, relay=None):
    """relay: (down, up) named pipes from mqtt-relay.sh, which holds the connection itself."""
    t = Topics(s)
    stream = (lambda: mqtt.PipeStream(*relay)) if relay else None
    return mqtt.Client(s["host"], int(s["port"]), client_id or s["node_id"], username=s["username"] or None,
                       password=password(s), keepalive=60, will=(t.availability, "offline", True) if will else None,
                       tls=s["tls"], tls_insecure=s["tls_insecure"], stream=stream)

# ---------------- topics and discovery ----------------
class Topics:
    def __init__(self, s):
        self.node, self.disc = s["node_id"], s["discovery_prefix"]
        self.base = f"{s['topic_prefix']}/{self.node}"
        self.availability = f"{self.base}/availability"
        self.state = f"{self.base}/state"
        self.action = f"{s['topic_prefix']}/action"          # phone actions, from the blueprint
    def set(self, what): return f"{self.base}/set/{what}"
    def attr(self, what): return f"{self.base}/attributes/{what}"
    def event(self, what): return f"{self.base}/event/{what}"
    def config(self, component, obj): return f"{self.disc}/{component}/{self.node}/{obj}/config"

def _addon():
    from . import addon
    return addon.ADDON           # Home Assistant lists the add-on's updates itself

def update_payload():
    from . import updates
    u = updates.cached() or {}
    cur = config.__version__
    return {"installed_version": cur, "latest_version": u.get("latest") or cur,
            "release_url": u.get("url") or "https://github.com/TeebooTed/disc-autorip/releases",
            "release_summary": updates.how_to_update(), "title": "Disc Autorip"}

def entities(t, options=None):
    """(component, object id, config) for every entity. Names are shown after the device name ("Disc Autorip")."""
    st = t.state
    def v(key): return "{{ value_json.%s }}" % key
    return [
        ("sensor", "status", {"name": "Status", "state_topic": st, "value_template": v("status"), "icon": "mdi:disc-player",
                              "device_class": "enum", "options": ["off", "practice", "idle", "waiting", "ripping"]}),
        ("sensor", "next_step", {"name": "Next step", "state_topic": st, "value_template": v("next_step"),
                                 "json_attributes_topic": t.attr("next_step"), "icon": "mdi:hand-pointing-right"}),
        ("sensor", "disc", {"name": "Disc", "state_topic": st, "value_template": v("disc"), "icon": "mdi:disc"}),
        ("sensor", "stage", {"name": "Stage", "state_topic": st, "value_template": v("stage"), "icon": "mdi:progress-wrench"}),
        ("sensor", "progress", {"name": "Progress", "state_topic": st, "value_template": v("pct"),
                                "unit_of_measurement": "%", "state_class": "measurement", "icon": "mdi:progress-clock"}),
        ("sensor", "time_left", {"name": "Time left", "state_topic": st, "value_template": v("eta"),
                                 "device_class": "duration", "unit_of_measurement": "s"}),
        ("sensor", "recovery_tier", {"name": "Recovery tier", "state_topic": st, "value_template": v("tier"),
                                     "icon": "mdi:medical-bag"}),
        ("sensor", "last_result", {"name": "Last result", "state_topic": st, "value_template": v("last_result"),
                                   "json_attributes_topic": t.attr("last"), "icon": "mdi:history"}),
        ("sensor", "upgrade_question", {"name": "Upgrade question", "state_topic": st, "value_template": v("question"),
                                        "json_attributes_topic": t.attr("questions"), "icon": "mdi:arrow-up-bold-circle-outline"}),
        ("sensor", "needs_recovery", {"name": "Needs recovery", "state_topic": st, "value_template": v("needs_recovery"),
                                      "json_attributes_topic": t.attr("needs_recovery"), "unit_of_measurement": "discs",
                                      "icon": "mdi:disc-alert"}),
        ("sensor", "needs_attention", {"name": "Needs attention", "state_topic": st, "value_template": v("attention"),
                                       "json_attributes_topic": t.attr("attention"), "unit_of_measurement": "discs",
                                       "icon": "mdi:alert-circle-outline"}),
        ("sensor", "waiting", {"name": "Waiting for you", "state_topic": st, "value_template": v("waiting"),
                               "json_attributes_topic": t.attr("waiting"), "icon": "mdi:account-question-outline"}),
        ("select", "movie_title", {"name": "Movie title", "state_topic": st, "value_template": v("title_pick"),
                                   "command_topic": t.set("title"), "options": options or [NO_DISC],
                                   "icon": "mdi:filmstrip-box-multiple"}),
        ("text", "disc_name", {"name": "Disc name", "state_topic": st, "value_template": v("name_guess"),
                               "command_topic": t.set("name"), "min": 0, "max": 200, "icon": "mdi:form-textbox"}),
        ("sensor", "makemkv_key", {"name": "MakeMKV key", "state_topic": st, "value_template": v("key"),
                                   "json_attributes_topic": t.attr("key"), "device_class": "enum",
                                   "options": mkvkey.STATUSES, "entity_category": "diagnostic", "icon": "mdi:key-variant"}),
        *([] if _addon() else [
        ("update", "update", {"name": None, "state_topic": t.attr("update"), "title": "Disc Autorip",
                              "icon": "mdi:disc-player"})]),
        ("binary_sensor", "ripping", {"name": "Ripping", "state_topic": st, "value_template": v("ripping"),
                                      "payload_on": "ON", "payload_off": "OFF", "device_class": "running"}),
        ("binary_sensor", "disc_in_drive", {"name": "Disc in drive", "state_topic": st, "value_template": v("drive"),
                                            "payload_on": "ON", "payload_off": "OFF", "icon": "mdi:disc"}),
        ("switch", "enabled", {"name": "Rip discs automatically", "state_topic": st, "value_template": v("enabled"),
                               "command_topic": t.set("enabled"), "payload_on": "ON", "payload_off": "OFF",
                               "icon": "mdi:autorenew"}),
        ("switch", "practice_mode", {"name": "Practice mode", "state_topic": st, "value_template": v("practice"),
                                     "command_topic": t.set("practice"), "payload_on": "ON", "payload_off": "OFF",
                                     "entity_category": "config", "icon": "mdi:school-outline"}),
        ("select", "recovery_mode", {"name": "Recovery mode", "state_topic": st, "value_template": v("mode"),
                                     "command_topic": t.set("mode"), "options": ["quick", "full"], "icon": "mdi:lifebuoy"}),
        ("button", "eject", {"name": "Eject", "command_topic": t.set("eject"), "payload_press": "PRESS", "icon": "mdi:eject"}),
        ("button", "clear_staged_copies", {"name": "Clear staged copies", "command_topic": t.set("clear_staged_copies"),
                                           "payload_press": "PRESS", "icon": "mdi:folder-remove-outline",
                                           "entity_category": "config"}),
        ("button", "upgrade", {"name": "Upgrade", "command_topic": t.set("upgrade"), "payload_press": "PRESS",
                               "icon": "mdi:arrow-up-bold"}),
        ("button", "keep", {"name": "Keep library copy", "command_topic": t.set("keep"), "payload_press": "PRESS",
                            "icon": "mdi:content-save-check-outline"}),
        ("event", "disc_finished", {"name": "Disc finished", "state_topic": t.event("finished"),
                                    "event_types": FINISHED_TYPES, "icon": "mdi:disc"}),
        ("event", "notification", {"name": "Notification", "state_topic": t.event("notification"),
                                   "event_types": NOTIFY_TYPES, "icon": "mdi:bell-outline"}),
    ]

def title_options(waiting):
    """The Movie title select's options, from the waiting attributes: "none", then a line per look-alike title of
    the disc that waits."""
    r = (waiting or {}).get("result")
    if r not in ("needs-title", "needs-films"): return [NO_DISC]
    cands = [c for c in waiting.get("candidates") or [] if c.get("text")]
    if r != "needs-films": return [NO_DISC] + [c["text"] for c in cands]
    # A disc with several films: an option says what picking it does. With one film left, picking it rips it under
    # the disc's own name; with more, it says which film the next Disc name is for. Or leave one out.
    if len(cands) == 1:
        name = detect.plain_title(waiting.get("guess") or waiting.get("name") or waiting.get("label") or "")
        texts = [f"Rip title {cands[0]['id']} as {name}"[:250]]
    else:
        texts = [f"Name {c['text'][0].lower()}{c['text'][1:]}"[:250] for c in cands]
    return [NO_DISC] + texts + [SKIP_FILM.format(c["id"]) for c in cands if "id" in c]

def picked_title(text, cands):
    """The candidate a Movie title option means, by its title number: also an option from before the list changed
    (a title left out a moment ago, an option text from an older version). None if it's no candidate's."""
    m = re.search(r"\btitle (\d+)\b", text, re.I)
    return next((c for c in cands if m and c.get("id") == int(m.group(1))), None)

def discovery(t, options=None):
    """{config topic: payload} for every entity."""
    device = {"identifiers": [t.node], "name": "Disc Autorip", "manufacturer": "disc-autorip", "model": "disc-autorip",
              "sw_version": config.__version__}
    origin = {"name": "disc-autorip", "sw_version": config.__version__}
    out = {}
    for comp, obj, cfg in entities(t, options):
        out[t.config(comp, obj)] = dict(cfg, unique_id=f"{t.node}_{obj}", availability_topic=t.availability,
                                        device=device, origin=origin)
    return out

# ---------------- reading disc-autorip's state ----------------
def _settings_module():
    import autorip_settings as S
    S.CONFIG, S.HOME = config.CONFIG_FILE, config.DATA
    return S

def last_history():
    try:
        with open(HISTORY, "rb") as f:
            f.seek(0, 2); size = f.tell(); f.seek(max(0, size - 65536))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return {}
    for line in reversed(lines):
        try: return json.loads(line)
        except ValueError: continue
    return {}

def open_questions(S):
    """The upgrade questions still to answer, newest first: what the Upgrade question sensor shows (the first) and
    what the Upgrade and Keep library copy buttons answer (the same first one). One list for both, so the sensor
    never shows a question the buttons say isn't there. A disc's question closes when it leaves the drive
    (run.settle_left_drive), so this is the disc in the drive, or one just taken out."""
    return [q for q in S.upgrade_lists()[0] if not q.get("decision")]

def snapshot(drive=None):
    """(state, {attribute topic suffix: payload}) from disc-autorip's files."""
    S = _settings_module()
    cfg = S.read_cfg()
    busy = S.busy()
    pr = (S.read_progress() or {}) if busy else {}
    on = cfg.get("general.enabled") == "true"; practice = cfg.get("general.dry_run") == "true"
    open_q = open_questions(S)
    needs = S.needs_recovery_discs()
    attention = [d for d in S.recent_discs(limit=50) if d.get("result") in ATTENTION]
    last = last_history()
    key = mkvkey.read()
    w = S.waiting_disc(drive)
    ns = S.next_step(drive)
    pct = pr.get("pct")
    state = {
        "status": "ripping" if busy else "off" if not on else "waiting" if ns["state"] == "waiting" else
                  "practice" if practice else "idle",
        "next_step": ns["text"][:250],
        "ripping": "ON" if busy else "OFF",
        "enabled": "ON" if on else "OFF", "practice": "ON" if practice else "OFF",
        "mode": cfg.get("recovery.mode") or "full",
        "disc": (pr.get("disc_name") or pr.get("disc") or "")[:250] if busy else "",
        "stage": (pr.get("stage") or "")[:250] if busy else "",
        "pct": pct if busy and pct is not None else (None if busy else 0),
        "eta": pr.get("eta_sec") if busy else 0,
        "tier": (pr.get("tier") or 1) if busy else 0,
        "drive": "ON" if drive == "disc" else "OFF",
        "last_result": last.get("result") or "none",
        "question": (open_q[0]["text"] or open_q[0]["name"])[:250] if open_q else "none",
        "needs_recovery": len(needs), "attention": len(attention),
        "key": key.get("status") or "unknown",
        "waiting": S.step_text(w)[:250] if w else NO_DISC,
        "title_pick": NO_DISC,
        "name_guess": ((w.get("guess") or w.get("name") or w.get("label")) if w else "")[:200],
    }
    attrs = {
        "last": {k: last.get(k) for k in ("when", "label", "name", "kind", "result", "files", "minutes")} if last else {},
        "questions": {"questions": [{"id": qid(q["fp"]), "name": q["name"], "text": q["text"], "library_file": q["library_file"],
                                     "when": q["when"]} for q in open_q]},
        "needs_recovery": {"discs": [{"id": qid(d["fp"]), "name": d["name"], "label": d["label"], "when": d["when"]} for d in needs]},
        "key": {"expires": key.get("expires") or "", "checked": key.get("checked") or 0},
        **({} if _addon() else {"update": update_payload()}),
        "attention": {"discs": [{"id": qid(d["fp"]), "label": d["label"], "name": d.get("guess") or d["name"],
                                 "result": d["result"], "reason": d.get("reason") or S.question_for(d),
                                 "when": d["when"]} for d in attention]},
        "waiting": waiting_attrs(S, w),
        "next_step": {"state": ns["state"], "text": ns["text"], "id": qid(ns["fp"]) if ns.get("fp") else ""},
    }
    return state, attrs

def waiting_attrs(S, w):
    if not w: return {"id": "", "in_drive": False, "candidates": [], "matches": [], "how": ""}
    how = S.step_text(w)                          # the next step, changing with each answer
    return {"id": qid(w["fp"]), "label": w["label"], "name": w.get("guess") or w["name"], "result": w["result"],
            "kind": w.get("kind", "movie"), "question": S.question_for(w), "reason": w.get("reason", ""),
            "in_drive": w["in_tray"], "when": w["when"],
            "candidates": [{k: c.get(k) for k in ("id", "text", "length", "playlist", "audio", "chapters", "gb",
                                                  "order_score")} for c in w.get("candidates", [])],
            "matches": w.get("matches", []), "how": how, "film_pick": w.get("film_pick"),
            "titles_skipped": w.get("titles_skipped", []), "titles_ripped": w.get("titles_ripped", [])}

# ---------------- the bridge ----------------
class Bridge:
    def __init__(self, s, client):
        self.s, self.c, self.t = s, client, Topics(s)
        self.last_state = self.last_attrs = None
        self.last_full = 0.0
        self.drive, self.drive_at = None, 0.0
        try: self.hist_pos = os.path.getsize(HISTORY)       # events only for discs finished from now on
        except OSError: self.hist_pos = 0
        self.dirty = True
        self.options = [NO_DISC]
        self.url = None
        self.clearing, self.cleared = None, None      # Clear staged copies: worker thread, (rc, output) when done

    def start(self):
        c, t = self.c, self.t
        c.on_message = self.on_message
        try: self.options = title_options(snapshot(None)[1].get("waiting"))
        except Exception as e: config.log(f"Home Assistant: no title list: {e!r}")
        for topic, cfg in discovery(t, self.options).items():
            c.publish(topic, json.dumps(cfg), retain=True)
        c.publish(t.availability, "online", retain=True)
        c.subscribe(f"{t.base}/set/+", t.action, f"{t.disc}/status")
        config.log(f"Home Assistant: connected to {self.s['host']}:{self.s['port']} as {t.node}")
        write_status(connected=True, error="", node=t.node, host=self.s["host"])

    def on_message(self, topic, payload):
        text = payload.decode("utf-8", "replace").strip()
        try:
            if topic == f"{self.t.disc}/status":
                if text == "online":          # Home Assistant restarted: send the device again
                    for tp, cfg in discovery(self.t, self.options).items(): self.c.publish(tp, json.dumps(cfg), retain=True)
                    self.c.publish(self.t.availability, "online", retain=True); self.last_state = None
                return
            if topic == self.t.action:
                self.phone_action(text)
            elif topic.startswith(f"{self.t.base}/set/"):
                self.command(topic.rsplit("/", 1)[1], text)
        except Exception as e:
            config.log(f"Home Assistant: command {topic} {text[:60]!r} failed: {e}")
        self.dirty = True

    # ---- commands
    def command(self, what, text):
        S = _settings_module()
        if what in ("enabled", "practice"):
            key = "general.enabled" if what == "enabled" else "general.dry_run"
            val = "true" if text.upper() in ("ON", "TRUE", "1") else "false"
            clean, errs = S.validate({key: val})
            if errs: raise ValueError(errs)
            S.write_config(clean); config.log(f"Home Assistant: {key} = {val}")
            if what == "enabled" and val == "true": S.kick_job()
        elif what == "mode":
            if text not in ("quick", "full"): raise ValueError("mode is quick or full")
            S.write_config({"recovery.mode": text}); config.log(f"Home Assistant: recovery mode = {text}")
        elif what == "eject":
            from . import setup
            r = subprocess.run(setup.launcher() + ["--eject"], capture_output=True, text=True, timeout=120)
            msg = (r.stdout or r.stderr).strip().splitlines()[-1:] or [""]
            config.log(f"Home Assistant: eject: {msg[0]}")
            if r.returncode != 0: self.notification_event("Disc not ejected", msg[0] or "Eject didn't work.", [], "", False)
        elif what == "clear_staged_copies":
            # Hashing large files can take minutes: run it beside the MQTT loop, which has to keep answering the
            # broker's keepalive. tick() sends the result.
            if self.clearing and self.clearing.is_alive(): raise ValueError("staged copies are already being cleared")
            from . import setup
            args = setup.launcher() + ["--clear-staged-copies"]
            if text.upper() in ("DRY", "DRY-RUN", "PREVIEW"): args.append("--dry-run")
            def work():
                try:
                    r = subprocess.run(args, capture_output=True, text=True, timeout=3600)
                    self.cleared = (r.returncode, (r.stdout or r.stderr).strip())
                except (OSError, subprocess.SubprocessError) as e:
                    self.cleared = (1, f"Clear staged copies didn't finish: {e}")
            self.clearing = threading.Thread(target=work, daemon=True); self.clearing.start()
        elif what in ("upgrade", "keep"):
            q = self.open_questions()
            if not q: raise ValueError("no open upgrade question")
            self.answer(q[0]["fp"], what)
        elif what == "answer":
            j = json.loads(text); self.answer(self.fp_for(j.get("fp") or "", j.get("id") or ""), str(j.get("choice") or ""))
        elif what == "title":
            if text == NO_DISC: return
            w = S.waiting_disc(self.drive)
            c = picked_title(text, (w or {}).get("candidates", []))
            if w and w["result"] == "needs-films":
                if c is None:
                    self.notification_event("Title not picked", f"{w['label']}: that title isn't one of the films still "
                                            "to name. Pick one from the list again.", [], w["fp"], False, "info")
                    raise ValueError("that title isn't on the waiting disc")
                if text.lower().startswith("don't rip"):
                    ok, msg = S.answer_disc(w["fp"], title_number=c["id"], skip=True)
                    config.log(f"Home Assistant: leave out title {c['id']} of {w['label']}: {msg}")
                    if not ok: raise ValueError(msg)
                    return
                ok, msg, ripping = S.pick_film(w["fp"], c["id"])
                config.log(f"Home Assistant: film title {c['id']} picked for {w['label']}: {msg}")
                if not ok: raise ValueError(msg)
                self.notification_event("Film ripped now" if ripping else "Name this film", f"{w['label']}: {msg}",
                                        [], w["fp"], True, "info")
                return
            if not w or w["result"] != "needs-title" or c is None: raise ValueError("that title isn't on the waiting disc")
            ok, msg = S.answer_disc(w["fp"], title_number=c["id"])
            config.log(f"Home Assistant: movie title {c['id']} for {w['label']}: {msg}")
            if not ok: raise ValueError(msg)
        elif what == "name":
            w = S.waiting_disc(self.drive)
            if not w: raise ValueError("no disc waits for a name")
            if w.get("kind") == "tv":
                msg = "That's a TV disc: name the show, season and first episode on the settings screen."
                self.notification_event("Disc not named", msg, [], w["fp"], False, "info"); raise ValueError(msg)
            if not text: return
            if w["result"] == "needs-films":
                # The name is for the film picked in Movie title (kept with the disc), or the only one left. The
                # disc's own name, as Disc name shows it, is a name too: with one film left it's often the right one.
                ok, msg = S.answer_disc(w["fp"], name=text)
                config.log(f"Home Assistant: film name for {w['label']}: {msg}")
                if not ok:
                    self.notification_event("Film not named", f"{w['label']}: {msg}", [], w["fp"], False, "info")
                    raise ValueError(msg)
                self.notification_event("Film named", f"{w['label']}: {msg}", [], w["fp"], True, "info")
                return
            if text == (w.get("guess") or w.get("name") or w.get("label")):
                msg = (f"{w['label']}: that's the name it already has. Type the film's name (and year), or on the "
                       "settings screen, save this one for the disc.")
                config.log(f"Home Assistant: name for {w['label']} unchanged; nothing saved")
                self.notification_event("Disc not named", msg, [], w["fp"], False, "info")
                return
            ok, msg = S.answer_disc(w["fp"], name=text)
            config.log(f"Home Assistant: name for {w['label']}: {msg}")
            if not ok:
                self.notification_event("Disc not named", msg, [], w["fp"], False, "info"); raise ValueError(msg)
            self.notification_event("Disc named", f"{w['label']}: {msg}", [], w["fp"], True, "info")
        elif what == "requeue":
            j = json.loads(text) if text.startswith("{") else {"id": text}
            fp = self.fp_for(j.get("fp") or "", j.get("id") or "")
            if not S.requeue(fp): raise ValueError("that disc isn't in the history")
            config.log(f"Home Assistant: disc queued to rip again: {fp}")
        else:
            raise ValueError("unknown command")

    def phone_action(self, text):
        m = re.match(r"^DAR_(UPGRADE|KEEP|RIPAGAIN|TITLE)_([0-9a-f]{12})(?:_(\d{1,4}))?$", text)
        if not m or (m.group(1) == "TITLE") != bool(m.group(3)): return     # another automation's action
        fp = self.fp_for("", m.group(2), quiet=True)
        if not fp: return                       # another disc-autorip install's disc
        if m.group(1) == "TITLE":
            ok, msg = _settings_module().answer_disc(fp, title_number=int(m.group(3)))
            config.log(f"Home Assistant: movie title {m.group(3)} picked on the phone: {msg}")
            if not ok: self.notification_event("Title not picked", msg, [], fp, False, "info")
        elif m.group(1) == "RIPAGAIN":
            _settings_module().requeue(fp); config.log(f"Home Assistant: disc queued to rip again from the phone: {fp}")
        else:
            self.answer(fp, "upgrade" if m.group(1) == "UPGRADE" else "keep")

    def answer(self, fp, choice):
        ok, msg = _settings_module().answer_upgrade(fp, choice)
        config.log(f"Home Assistant: upgrade answer {choice}: {msg}")
        if not ok: raise ValueError(msg)

    def open_questions(self):
        return open_questions(_settings_module())

    def fp_for(self, fp, id_, quiet=False):
        S = _settings_module()
        st = S.A.read_state_file(S.state_file())
        if fp and fp in st: return fp
        for k in st:
            if id_ and qid(k) == id_: return k
        if quiet: return ""
        raise ValueError("unknown disc")

    # ---- publishing
    def publish_state(self, force=False):
        now = time.time()
        if self.drive is None or now - self.drive_at >= 10:
            self.drive, self.drive_at = _settings_module().drive_status(), now
        state, attrs = snapshot(self.drive)
        opts = title_options(attrs.get("waiting"))
        if opts != self.options:          # a select's options are in its discovery config: send it again
            self.options = opts
            for tp, cfg in discovery(self.t, opts).items():
                if "/select/" in tp and tp.endswith("/movie_title/config"):
                    self.c.publish(tp, json.dumps(cfg), retain=True)
            force = True
        force = force or now - self.last_full >= 300
        if force or state != self.last_state:
            self.c.publish(self.t.state, json.dumps(state), retain=True); self.last_state = state
        if force or attrs != self.last_attrs:
            for k, v in attrs.items(): self.c.publish(self.t.attr(k), json.dumps(v), retain=True)
            self.last_attrs = attrs
        if force: self.last_full = now

    def notification_event(self, title, message, actions, fp, quiet, kind=None):
        if kind not in NOTIFY_TYPES:
            kind = "question" if "upgrade" in actions else "attention" if set(actions) & {"name", "rip_again"} else "info"
        ph = [{"action": f"DAR_{PHONE_ACTIONS[a][0]}_{qid(fp)}", "title": PHONE_ACTIONS[a][1]}
              for a in actions if a in PHONE_ACTIONS and fp]
        ph = self.title_buttons(fp) + ph
        self.c.publish(self.t.event("notification"), json.dumps(
            {"event_type": kind, "title": title, "message": message, "actions": ph, "disc_id": qid(fp) if fp else "",
             "tag": f"disc-autorip-{qid(fp)}" if fp else "disc-autorip", "quiet": bool(quiet),
             "url": self.page_url()}))

    def title_buttons(self, fp):
        """A disc that asks which title is the movie: a button for each of the likeliest titles (those that play in
        order first), so it can be answered from the notification."""
        if not fp: return []
        try: e = _settings_module().A.read_state_file(_settings_module().state_file()).get(fp) or {}
        except Exception: return []
        if e.get("result") != "needs-title": return []
        from . import detect
        cs = [c for c in e.get("candidates") or [] if isinstance(c, dict) and "id" in c][:TITLE_BUTTONS]
        return [{"action": f"DAR_TITLE_{qid(fp)}_{int(c['id'])}",
                 "title": f"Rip title {c['id']} ({c.get('length') or detect.length_text((c.get('minutes') or 0) * 60)})"}
                for c in cs]

    def page_url(self):
        """Where tapping a notification goes: the add-on's page in Home Assistant ("" outside the add-on)."""
        if self.url is None:
            self.url = ""
            if _addon():
                try:
                    from . import addon
                    info = addon.supervisor("/addons/self/info") or {}
                    if info.get("slug") and info.get("ingress"): self.url = f"/hassio/ingress/{info['slug']}"
                except Exception as e:
                    config.log(f"Home Assistant: add-on page address unknown: {e!r}")
        return self.url

    def send_outbox(self):
        try: names = sorted(os.listdir(OUTBOX))
        except OSError: return
        for n in names:
            p = os.path.join(OUTBOX, n)
            try: m = config.read_json(p)
            except Exception: m = None
            if m and time.time() - m.get("time", 0) < 86400:     # a day-old notification isn't news any more
                self.notification_event(m.get("title", ""), m.get("message", ""), m.get("actions") or [], m.get("fp", ""),
                                        m.get("quiet", False), m.get("kind"))
            try: os.remove(p)
            except OSError: pass

    def send_finished(self):
        try: size = os.path.getsize(HISTORY)
        except OSError: return
        if size < self.hist_pos: self.hist_pos = 0                  # the history was replaced
        if size == self.hist_pos: return
        with open(HISTORY, "rb") as f:
            f.seek(self.hist_pos); data = f.read()
        end = data.rfind(b"\n") + 1                                  # whole lines only
        self.hist_pos += end
        for line in data[:end].decode("utf-8", "replace").splitlines():
            try: e = json.loads(line)
            except ValueError: continue
            self.c.publish(self.t.event("finished"), json.dumps(
                {"event_type": finished_type(e.get("result", "")), "result": e.get("result", ""), "label": e.get("label", ""),
                 "name": e.get("name", ""), "kind": e.get("kind", ""), "files": e.get("files", [])[:20],
                 "minutes": e.get("minutes"), "disc_id": qid(e.get("fp", "")) if e.get("fp") else ""}))
            self.dirty = True

    def send_cleared(self):
        """The result of a Clear staged copies press, once its worker thread is done."""
        done, self.cleared = self.cleared, None
        if not done: return
        rc, out = done
        msg = out.splitlines()[0] if out else ("Cleared staged copies." if rc == 0 else "Clear staged copies didn't work.")
        config.log(f"Home Assistant: clear staged copies: {msg}")
        self.notification_event("Clear staged copies" if rc == 0 else "Staged copies not cleared",
                                (out or msg)[:2000], [], "", False)

    def tick(self):
        self.send_outbox(); self.send_finished(); self.send_cleared()
        self.publish_state(force=False)
        self.dirty = False
        now = time.time()
        if now - getattr(self, "seen_at", 0) >= 300:
            # A heartbeat: connected is the last thing written, and seen says the bridge is still up, so a file
            # untouched for days (while connected the whole time) isn't taken for a dead bridge.
            self.seen_at = now
            st = read_status()
            if st.get("connected"): write_status(**dict({k: v for k, v in st.items() if k not in ("updated", "seen")},
                                                        since=st.get("since") or st.get("updated"), seen=now))

def same_connection(a, b):
    keys = ("host", "port", "username", "password_keychain_service", "tls", "tls_insecure", "discovery_prefix",
            "topic_prefix", "node_id")
    return all(a[k] == b[k] for k in keys)

def run(max_seconds=None, relay=None):
    """--mqtt: the bridge. Returns when MQTT is turned off or its settings change (the background job starts it
    again), or after max_seconds (tests). relay: (down, up) pipes from mqtt-relay.sh: one connection only, and
    the script (and launchd) take care of reconnecting; returns 1 when the connection fails or ends."""
    os.makedirs(config.STATE_DIR, exist_ok=True)
    lockf = open(LOCK, "a")   # noqa: SIM115 (held open for the life of the bridge)
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lockf.close(); print("The Home Assistant bridge is already running."); return 0
    started, backoff, last_err = time.monotonic(), 5, ""
    try:
        while max_seconds is None or time.monotonic() - started < max_seconds:
            s = settings()
            if not s["enabled"]:
                write_status(connected=False, error="off"); return 0
            if not s["host"]:
                write_status(connected=False, error="no broker address"); return 0
            c = client_for(s, relay=relay)
            try:
                c.connect()
                b = Bridge(s, c); b.start(); b.publish_state(force=True)
                backoff, last_err, checked = 5, "", time.monotonic()
                while max_seconds is None or time.monotonic() - started < max_seconds:
                    c.loop(0.5 if b.dirty else 2.0)
                    b.tick()
                    if time.monotonic() - checked >= 10:
                        checked = time.monotonic(); s2 = settings()
                        if not s2["enabled"] or not same_connection(s, s2):
                            config.log("Home Assistant: settings changed; reconnecting" if s2["enabled"] else
                                       "Home Assistant: turned off")
                            c.publish(b.t.availability, "offline", retain=True); c.disconnect()
                            if not s2["enabled"]: write_status(connected=False, error="off"); return 0
                            if relay: return 0
                            break
                else:
                    c.publish(b.t.availability, "offline", retain=True); c.disconnect(); return 0
            except (OSError, mqtt.MQTTError) as e:
                c.close()
                err = str(e) or e.__class__.__name__
                if err != last_err: config.log(f"Home Assistant: MQTT connection problem: {err}"); last_err = err
                write_status(connected=False, error=err, host=s["host"])
                if relay: return 1
                time.sleep(backoff if max_seconds is None else 0.2); backoff = min(backoff * 2, 60)
        return 0
    finally:
        lockf.close()

def main(relay=None):
    try: return run(relay=relay)
    except KeyboardInterrupt: return 0

if __name__ == "__main__":
    sys.exit(main())
