"""--diagnostics: one redacted zip for bug reports."""
import datetime, os, re, subprocess, sys
from . import config, host, recovery, setup, tv

# ---------------- --diagnostics: one redacted file for bug reports ----------------
def _redactor():
    """A function that hides what identifies a home or a person: configured servers, users, shares, URLs and
    service names, the macOS user and home folder, IP and e-mail addresses, access tokens and drive serials."""
    import getpass
    subs = []
    for sec, key in (("nas", "server"), ("nas", "user"), ("nas", "share"), ("nas", "library_folder"),
                     ("notify", "ha_url"), ("notify", "ha_notify_service"), ("notify", "ha_chime_media_player"),
                     ("notify", "ha_chime_media_url"), ("jellyfin", "url"), ("plex", "url"), ("emby", "url"), ("kodi", "url"),
                     ("kodi", "user"), ("mqtt", "host"), ("mqtt", "username"),
                     ("mqtt", "node_id")):
        v = config.c(sec, key)
        if len(v) >= 3: subs.append((v, f"<{sec}.{key}>"))
        if key == "ha_notify_service" and "." in v and len(v.split(".", 1)[1]) >= 3:
            subs.append((v.split(".", 1)[1], "<notify-target>"))   # also appears as notify/<target> in URLs
    home = os.path.expanduser("~")
    if home not in ("/", ""): subs.append((home, "~"))
    try:
        u = getpass.getuser()
        if len(u) >= 3: subs.append((u, "<user>"))
    except Exception:
        pass
    subs.sort(key=lambda x: -len(x[0]))   # longest first, so a URL goes before the host inside it
    pats = [(re.compile(r"eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}"), "<token>"),
            (re.compile(r"(?i)(bearer\s+)\S+"), r"\1<token>"),
            (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "<ip>"),
            (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), "<email>"),
            (re.compile(r"(?i)(\bid=)[0-9A-F]{8,}"), r"\1<drive-id>"),
            (re.compile(r"(?i)(serial(?: number)?[\s:=\"]+)[\w-]{6,}"), r"\1<serial>"),
            (re.compile(r"(speed_\S+?_)[A-Z0-9]{8,}\b"), r"\1<serial>")]
    pats.append((re.compile(r"\b(mobile_app_)\w+"), r"\1<device>"))
    # whole words only, so a share called "media" doesn't turn "multimedia" into "multi<nas.share>"
    subs_rx = [(re.compile(r"(?<![\w])" + re.escape(a) + r"(?![\w])"), b) for a, b in subs]
    def red(text):
        for rx, b in subs_rx: text = rx.sub(lambda _m, b=b: b, text)
        for rx, b in pats: text = rx.sub(b, text)
        return text
    return red

def diagnostics(out_dir=None):
    """Write disc-autorip-diagnostics-<time>.zip and return its path. Read-only apart from writing that file:
    nothing is ripped, mounted or sent anywhere."""
    import io, platform, zipfile
    red = _redactor()
    when = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = out_dir or os.path.dirname(config.LOG) or config.LOGS_DIR; os.makedirs(out_dir, exist_ok=True)
    zpath = os.path.join(out_dir, f"disc-autorip-diagnostics-{when}.zip")
    def cmd_out(args, timeout=30):
        try:
            r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
            return (r.stdout + r.stderr).strip()
        except Exception as e:
            return f"({e.__class__.__name__})"
    def tail(p, n):
        try:
            with open(p, "rb") as f:
                f.seek(0, 2); size = f.tell(); f.seek(max(0, size - (4 << 20)))
                return "\n".join(f.read().decode("utf-8", "replace").splitlines()[-n:])
        except OSError:
            return "(missing)"
    about = [f"disc-autorip diagnostics, {datetime.datetime.now().isoformat(timespec='seconds')}",
             (f"Linux: {platform.platform()} ({platform.machine()})" if host.LINUX else
              f"macOS: {cmd_out(['sw_vers', '-productVersion'])} ({platform.machine()})"),
             f"Python: {sys.version.split()[0]} at {sys.executable}",
             f"Program folder: {config.HERE}",
             f"Data folder: {config.DATA}",
             f"Version: {cmd_out(['git', '-C', config.HERE, 'describe', '--always', '--dirty']) if os.path.isdir(os.path.join(config.HERE, '.git')) else '(not a git checkout)'}",
             f"MakeMKV: {next((l for l in cmd_out([config.MKV, '-r', '--cache=1', 'info', 'disc:9999'], 120).splitlines() if 'started' in l), '(not found)')}",
             f"mkvmerge: {(cmd_out([tv.MKVMERGE, '--version']).splitlines() or [''])[0]}",
             f"ddrescue: {(cmd_out([recovery.DDRESCUE, '--version']).splitlines() or [''])[0]}",
             f"ffmpeg: {(cmd_out([recovery.FFMPEG, '-version']).splitlines() or [''])[0]}",
             (f"Drive: {host.device()} {host.drive_status()}" if host.LINUX else f"Drive: {cmd_out(['drutil', 'status'])}")]
    buf = io.StringIO()
    for it in setup.check_items():
        buf.write(f"{it['status']:8} {it['label']}" + (f"  -> {it['fix']}" if it["fix"] else "") + "\n")
    files = {"about.txt": "\n".join(about), "check.txt": buf.getvalue()}
    try: files["config.ini"] = config.read_file(config.CONFIG_FILE)
    except OSError: files["config.ini"] = "(no config.ini)"
    files["autorip.log"] = tail(config.LOG, 3000)
    for n in ("launchd.err", "launchd.out", "hold_disc.log"):
        p = os.path.join(config.LOGS_DIR, n)
        if os.path.exists(p): files[n] = tail(p, 300)
    logs = sorted((os.path.join(config.LOGS_DIR, n) for n in os.listdir(config.LOGS_DIR)
                   if n.startswith(("makemkv-", "ddrescue-", "drive-", "ffmpeg-")) and n.endswith(".log")),
                  key=os.path.getmtime)[-8:] if os.path.isdir(config.LOGS_DIR) else []
    for p in logs: files["logs/" + os.path.basename(p)] = tail(p, 2000)
    for n in ("processed.json", "tv_counters.json"):
        p = os.path.join(config.STATE_DIR, n)
        if os.path.exists(p): files["state/" + n] = config.read_file(p)
    files["README.txt"] = ("Personal details (addresses, user and share names, phone/service names, tokens, drive serials)\n"
                           "were replaced with placeholders like <ip> and <nas.server>. Disc labels and file names were kept,\n"
                           "because they're usually what the bug is about. Look the files over before you attach this zip.\n")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(f"disc-autorip-diagnostics/{name}", red(text))
    return zpath
