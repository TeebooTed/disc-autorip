"""Notifications: Mac banners, Home Assistant, the chime, and the hand-off to the menu-bar app."""
import errno, json, os, subprocess, time
import urllib.parse, urllib.request
from . import config, homeassistant, host, library

# ---------------- notify ----------------
def ha_enabled():
    """Home Assistant is optional: on when home_assistant = true, or (older configs) when ha_url is set."""
    return config.cb("notify", "home_assistant", bool(config.c("notify", "ha_url"))) and bool(config.c("notify", "ha_url"))

def macos_notification(title, message):
    """A Notification Center banner on this Mac (on Linux, a desktop notification through notify-send).
    Text goes in as arguments, so quotes in titles are safe."""
    if host.LINUX:
        if not host.desktop_notification(title, message): config.log("desktop notification failed (notify-send missing?)")
        return
    try:
        subprocess.run(["osascript", "-e", "on run argv", "-e",
                        "display notification (item 2 of argv) with title \"disc-autorip\" subtitle (item 1 of argv)",
                        "-e", "end run", title, message], capture_output=True, timeout=15)
    except Exception as e:
        config.log(f"macOS notification failed: {e!r}")

APP_HEARTBEAT = os.path.join(config.STATE_DIR, "app.heartbeat")
OUTBOX = os.path.join(config.STATE_DIR, "outbox")

def app_alive():
    """True while the Disc Autorip menu-bar app is running (it touches state/app.heartbeat every 2 s)."""
    try: return time.time() - os.path.getmtime(APP_HEARTBEAT) < 15
    except OSError: return False

def ha_requests(title, message, chime=True):
    """The Home Assistant calls for one notification: [(domain, service, body)], the push and maybe the chime."""
    dom, svc = (config.c("notify", "ha_notify_service") or "notify.notify").split(".", 1)
    push = {"interruption-level": "passive"} if config.quiet_now() else {"sound": "default"}
    out = [(dom, svc, {"title": title, "message": message, "data": {"push": push, "group": "disc-autorip"}})]
    if chime and config.c("notify", "ha_chime_media_player") and config.c("notify", "ha_chime_media_url"):
        out.append(("media_player", "play_media", {"entity_id": config.c("notify", "ha_chime_media_player"),
                    "media_content_id": config.c("notify", "ha_chime_media_url"), "media_content_type": "music"}))
    return out

def spool_for_sender(spool, title, message, chime):
    """Queue the Home Assistant push for ha-sender.sh (see disc_autorip/launchd/run-trigger.sh): on a Mac where
    macOS keeps this Python off the local network, a /bin/sh sender started beside it delivers it with curl.
    One "key value" per line; values are single lines (JSON never holds a raw newline). No token is written."""
    base = config.c("notify", "ha_url").rstrip("/")
    lines = [f'token_service {config.c("notify", "ha_token_keychain_service") or "ha-token"}', "token_account ha"]
    for dom, svc, body in ha_requests(title, message, chime):
        lines += [f"post {base}/api/services/{dom}/{svc}", "body " + json.dumps(body)]
    if any("\n" in x or "\r" in x for x in lines):
        config.log("HA notify failed: the Home Assistant address has a line break in it"); return False
    try:
        os.makedirs(spool, exist_ok=True)
        SPOOL_SEQ[0] += 1
        name = f"{time.time():.6f}-{os.getpid()}-{SPOOL_SEQ[0]}"
        tmp = os.path.join(spool, name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f: f.write("\n".join(lines) + "\n")
        os.replace(tmp, os.path.join(spool, name + ".req"))          # the sender only reads *.req
        config.log("HA notify queued for the Home Assistant sender")
        return True
    except OSError as e:
        config.log(f"HA notify failed: could not queue it for the sender: {e!r}")
        return False

SPOOL_SEQ = [0]

def hand_to_app(title, message, chime, actions=None, context=None, ha=True):
    """Give the notification to the menu-bar app (state/outbox/*.json). It posts the Mac banner under its own
    name and sends the Home Assistant push itself, which macOS lets an app do on the local network. The token is
    not written: the app reads it from the keychain."""
    msg = {"title": title, "message": message, "mac": config.cb("notify", "macos_notification", False)}
    if actions:   # buttons on the app's notification: name / rip_again / show
        ctx = dict(context or {})
        ctx.setdefault("fp", library.CURRENT_FP or "")
        msg["actions"] = list(actions); msg["context"] = ctx
    if ha and ha_enabled():
        msg["ha"] = {"url": config.c("notify", "ha_url"), "service": config.c("notify", "ha_notify_service") or "notify.notify",
                     "token_service": config.c("notify", "ha_token_keychain_service") or "ha-token",
                     "token_account": "ha",   # the older setup's entry, used when the service has none
                     "chime": bool(chime),
                     "quiet": config.quiet_now(),
                     "chime_player": config.c("notify", "ha_chime_media_player"), "chime_url": config.c("notify", "ha_chime_media_url")}
    if not msg["mac"] and "ha" not in msg: return True
    os.makedirs(OUTBOX, exist_ok=True)
    config.save_json_atomic(os.path.join(OUTBOX, f"{time.time():.6f}-{os.getpid()}.json"), msg)
    config.log("notification handed to the Disc Autorip app")
    return True

def notify(title, message, chime=True, actions=None, context=None, kind=None):
    """Send a notification. actions (any of "name", "rip_again", "show") become buttons when the menu-bar app
    delivers it; context carries what they act on ({"path": ...}; the disc's fingerprint is added for you).
    During quiet hours it still arrives, but without any sound. kind ("info", "attention" or "question") sets the
    Home Assistant event's type when the buttons don't say (a notification with no buttons is "info")."""
    if config.quiet_now(): chime = False
    config.log(f"NOTIFY: {title} - {message}")
    if not config.cb("notify", "enabled") or config.DRY:
        config.log("(notify disabled or dry-run: not sent)"); return
    status = None
    homeassistant.queue_notification(title, message, actions, (context or {}).get("fp") or library.CURRENT_FP or "",
                                     quiet=not chime, kind=kind)   # an HA event, when MQTT is on
    spool = os.environ.get("AUTORIP_HA_SPOOL", "")
    if spool:
        # Run by run-trigger.sh (Dale's fix, 2026-12-17): macOS may keep this Python and the app off the local
        # network, so the Home Assistant push goes to the /bin/sh sender. The Mac banner stays local: the app's
        # when it's running (it keeps its buttons), else a plain one.
        if host.MAC and config.cb("notify", "use_app", True) and app_alive():
            hand_to_app(title, message, chime, actions, context, ha=False)
        elif config.cb("notify", "macos_notification", False):
            macos_notification(title, message)
        if ha_enabled(): spool_for_sender(spool, title, message, chime)
    elif host.MAC and config.cb("notify", "use_app", True) and app_alive():
        hand_to_app(title, message, chime, actions, context)
    else:
        if config.cb("notify", "macos_notification", False):
            macos_notification(title, message)
        status = notify_ha(title, message, chime) if ha_enabled() else None
    if chime and config.cb("notify", "local_chime"):
        if host.LINUX:
            snd = config.c("notify", "local_chime_file")
            host.play_sound(None if snd.startswith("/System/") else snd)
        else:
            snd = config.c("notify", "local_chime_file") or "/System/Library/Sounds/Glass.aiff"
            subprocess.run(["afplay", snd], capture_output=True)
    return status

def ha_token():
    """The Home Assistant token: the configured keychain service (the settings screen saves it there), else the
    older setup's generic password with account "ha"."""
    service = config.c("notify", "ha_token_keychain_service") or "ha-token"
    return config.keychain(service) or (config.keychain(None, account="ha") if host.MAC else "")

def notify_ha(title, message, chime=True):
    token = ha_token()
    if not token:
        config.log("HA notify skipped: no token in the keychain (save one in the settings screen)"); return None
    def call(d, s, body):
        url = f'{config.c("notify","ha_url")}/api/services/{d}/{s}'
        data = json.dumps(body).encode()
        req = urllib.request.Request(url, method="POST", data=data,
              headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                resp.read(); return resp.status
        except OSError as e:
            # "No route to host" from a LaunchAgent is usually macOS Local Network privacy blocking this Python,
            # not a network fault. Retry once through /usr/bin/curl. The token goes to curl on stdin, never argv.
            reason = getattr(e, "reason", e)
            if getattr(reason, "errno", None) != errno.EHOSTUNREACH or not config.cb("notify", "curl_fallback", True) \
                    or not os.access("/usr/bin/curl", os.X_OK):
                raise
            config.log(f"HA notify: {reason}; retrying with /usr/bin/curl")
            r = subprocess.run(["/usr/bin/curl", "-sS", "-m", "15", "-o", "/dev/null", "-w", "%{http_code}",
                                "-K", "-", "-H", "Content-Type: application/json", "--data-binary", data.decode(), url],
                               input=f'header = "Authorization: Bearer {token}"\n', capture_output=True, text=True)
            code = int(r.stdout.strip() or 0) if r.stdout.strip().isdigit() else 0
            if r.returncode != 0 or not 200 <= code < 300:
                raise OSError(f"curl fallback failed (exit {r.returncode}, HTTP {code}): {r.stderr.strip()[:160]}")
            return code
    status = None
    for i, (d, s, body) in enumerate(ha_requests(title, message, chime)):
        try:
            code = call(d, s, body)
            if i == 0: status = code; config.log(f"HA notify HTTP {status}")
        except Exception as e:
            config.log(f"HA {'notify' if i == 0 else 'chime'} failed: {e}")
    token = None
    return status
