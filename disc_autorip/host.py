"""Linux versions of the few things that differ from macOS: the drive, secrets, notifications, disc images, and the
background job. The macOS code stays where it was; callers branch on host.LINUX.

DISC_AUTORIP_PLATFORM=linux|darwin overrides the detection (the tests run both sets of code on one machine)."""
import fcntl, os, re, shutil, subprocess, sys, time
from . import config

PLATFORM = (os.environ.get("DISC_AUTORIP_PLATFORM") or ("darwin" if sys.platform == "darwin" else "linux")).lower()
LINUX = PLATFORM == "linux"
MAC = not LINUX

def _read(p):
    with open(p) as f: return f.read()

def name():
    return "Linux" if LINUX else "macOS"

# ---------------- the drive ----------------
# Linux ioctls from <linux/cdrom.h>
CDROM_DRIVE_STATUS = 0x5326
CDS_NO_INFO, CDS_NO_DISC, CDS_TRAY_OPEN, CDS_DRIVE_NOT_READY, CDS_DISC_OK = 0, 1, 2, 3, 4
SYS_BLOCK = "/sys/block"

def device():
    """The optical drive: [linux] device in config.ini, else the first /dev/srN."""
    d = config.c("linux", "device")
    if d: return d
    try:
        for n in sorted(os.listdir(SYS_BLOCK)):
            if re.match(r"^sr\d+$", n): return "/dev/" + n
    except OSError:
        pass
    return "/dev/sr0"

def _drive_ioctl(dev):
    """CDROM_DRIVE_STATUS without spinning the disc up. None if the drive can't be opened."""
    try:
        fd = os.open(dev, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        return fcntl.ioctl(fd, CDROM_DRIVE_STATUS, 0)
    except OSError:
        return None
    finally:
        os.close(fd)

def drive_status():
    """'empty', 'disc' or 'unknown', like drive.drive_status() on a Mac."""
    dev = device()
    if not os.path.exists(dev): return "unknown"
    st = _drive_ioctl(dev)
    if st == CDS_DISC_OK: return "disc"
    if st in (CDS_NO_DISC, CDS_TRAY_OPEN): return "empty"
    if st == CDS_DRIVE_NOT_READY: return "unknown"      # still spinning up: look again on the next poll
    # No ioctl (permissions, odd driver): the kernel reports size 0 for an empty drive.
    try:
        return "disc" if int(_read(f"{SYS_BLOCK}/{os.path.basename(dev)}/size").strip() or 0) > 0 else "empty"
    except (OSError, ValueError):
        return "unknown"

def disc_size_bytes(dev=None):
    """Size of the disc in the drive (/sys/block/srN/size counts 512-byte sectors)."""
    try:
        return int(_read(f"{SYS_BLOCK}/{os.path.basename(dev or device())}/size").strip()) * 512
    except (OSError, ValueError):
        return 0

def mounts_of(dev):
    """Mount points of dev, read from /proc/mounts (no stat, so a stuck mount can't hang us)."""
    out = []
    try:
        for line in _read("/proc/mounts").splitlines():
            p = line.split()
            if len(p) >= 2 and p[0] == dev: out.append(p[1].replace("\\040", " "))
    except OSError:
        pass
    return out

def is_bluray(dev=None):
    """True for a Blu-ray. udev's cdrom_id sets ID_CDROM_MEDIA_BD for one."""
    try:
        out = subprocess.run(["udevadm", "info", "--query=property", "--name", dev or device()],
                             capture_output=True, text=True, timeout=10).stdout
        return "ID_CDROM_MEDIA_BD=1" in out
    except (OSError, subprocess.TimeoutExpired):
        return False

def eject(dev=None):
    """Unmount the disc (if the desktop mounted it) and open the tray. True when the drive is empty afterwards."""
    dev = dev or device()
    for mp in mounts_of(dev):
        r = subprocess.run(["udisksctl", "unmount", "-b", dev, "--no-user-interaction"], capture_output=True, text=True) \
            if shutil.which("udisksctl") else None
        if r is None or r.returncode != 0:
            subprocess.run(["umount", mp], capture_output=True, text=True)
    r = subprocess.run(["eject", dev], capture_output=True, text=True) if shutil.which("eject") else None
    if r is None or r.returncode != 0:
        config.log(f"eject {dev} failed: {((r.stderr or r.stdout) if r else 'eject is not installed').strip()[:200]}")
    time.sleep(1)
    return drive_status() != "disc"

def raw_access_fix(dev):
    """What to tell someone whose user can't read the drive directly (needed only for recovery tier 3)."""
    try:
        import grp
        group = grp.getgrgid(os.stat(dev).st_gid).gr_name
    except (OSError, KeyError, ImportError):
        group = "cdrom"
    return (f"Your user can't read {dev}. Add yourself to its group once, then log out and back in: "
            f"sudo usermod -aG {group} $USER")

# ---------------- disc images (tier 3) ----------------
def mount_image(iso, mnt):
    """Mount an ISO read-only. Returns (mount_point, handle) for unmount_image."""
    if shutil.which("udisksctl"):
        r = subprocess.run(["udisksctl", "loop-setup", "-r", "-f", iso, "--no-user-interaction"],
                           capture_output=True, text=True, timeout=60)
        m = re.search(r"as (/dev/loop\d+)", r.stdout)
        if r.returncode == 0 and m:
            loop = m.group(1)
            r2 = subprocess.run(["udisksctl", "mount", "-b", loop, "-o", "ro", "--no-user-interaction"],
                                capture_output=True, text=True, timeout=60)
            m2 = re.search(r"at (.+?)\.?\s*$", r2.stdout.strip())
            if r2.returncode == 0 and m2: return m2.group(1), ("udisks", loop)
            subprocess.run(["udisksctl", "loop-delete", "-b", loop, "--no-user-interaction"], capture_output=True)
    if shutil.which("fuseiso"):
        os.makedirs(mnt, exist_ok=True)
        r = subprocess.run(["fuseiso", iso, mnt], capture_output=True, text=True, timeout=60)
        if r.returncode == 0: return mnt, ("fuse", mnt)
    raise RuntimeError("could not mount the disc image: install udisks2 (udisksctl) or fuseiso")

def unmount_image(handle):
    kind, what = handle
    if kind == "udisks":
        subprocess.run(["udisksctl", "unmount", "-b", what, "--no-user-interaction"], capture_output=True)
        subprocess.run(["udisksctl", "loop-delete", "-b", what, "--no-user-interaction"], capture_output=True)
    else:
        subprocess.run(["fusermount", "-u", what], capture_output=True)

# ---------------- secrets: the desktop keyring through secret-tool (libsecret) ----------------
def _attrs(service, account=None, server=None):
    a = ["service", server and f"smb:{server}" or service]
    if account: a += ["account", account]
    return a

def secret_get(service, account=None, server=None):
    if not shutil.which("secret-tool"): return ""
    try:
        r = subprocess.run(["secret-tool", "lookup"] + _attrs(service, account, server),
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.rstrip("\n") if r.returncode == 0 else ""

def secret_set(service, value, account=None, server=None, label=None):
    """Save a secret in the keyring. The value goes in on stdin, never on the command line. Returns (ok, message)."""
    if not shutil.which("secret-tool"):
        return False, "secret-tool is not installed (sudo apt install libsecret-tools)"
    try:
        r = subprocess.run(["secret-tool", "store", "--label", label or f"disc-autorip {service}"] + _attrs(service, account, server),
                           input=value, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"secret-tool failed: {e}"
    if r.returncode != 0: return False, (r.stderr or "secret-tool store failed").strip()[:200]
    if secret_get(service, account, server) != value:
        return False, "the keyring didn't keep the value (is the keyring unlocked?)"
    return True, "saved"

def secret_delete(service, account=None, server=None):
    if shutil.which("secret-tool"):
        subprocess.run(["secret-tool", "clear"] + _attrs(service, account, server), capture_output=True, timeout=30)

# ---------------- notifications and sound ----------------
def desktop_notification(title, message):
    if not shutil.which("notify-send"): return False
    try:
        subprocess.run(["notify-send", "--app-name=disc-autorip", title, message], capture_output=True, timeout=15)
        return True
    except (OSError, subprocess.TimeoutExpired):
        return False

DEFAULT_SOUND = "/usr/share/sounds/freedesktop/stereo/complete.oga"

def play_sound(path=None):
    path = path or DEFAULT_SOUND
    for player in ("paplay", "pw-play", "aplay"):
        if shutil.which(player):
            subprocess.run([player, path], capture_output=True); return True
    return False

# ---------------- SMB share through GVfs (the same thing the file manager uses) ----------------
def gvfs_volume(server, share):
    """Where GVfs mounted smb://server/share, or ''."""
    root = f"/run/user/{os.getuid()}/gvfs"
    try:
        for n in os.listdir(root):
            if n.startswith("smb-share:"):
                kv = dict(x.split("=", 1) for x in n[len("smb-share:"):].split(",") if "=" in x)
                if kv.get("server", "").lower() == server.lower() and kv.get("share", "").lower() == share.lower():
                    return os.path.join(root, n)
    except OSError:
        pass
    return ""

def gvfs_mount(server, share, user, password):
    """Mount with `gio mount`, answering its questions on stdin (user, domain, password)."""
    if not shutil.which("gio"): return False, "gio is not installed (install gvfs, or mount the share yourself and use folder mode)"
    try:
        r = subprocess.run(["gio", "mount", f"smb://{server}/{share}"], input=f"{user}\n\n{password}\n",
                           capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return False, "gio mount timed out"
    return r.returncode == 0 or bool(gvfs_volume(server, share)), (r.stderr or r.stdout).strip()[:200]

# ---------------- the background job: a systemd user timer ----------------
def unit_dir():
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "systemd", "user")

def unit_names(label):
    base = re.sub(r"[^A-Za-z0-9_.-]", "-", label)
    return base + ".service", base + ".timer"

def _quote(a):
    a = a.replace("%", "%%")   # systemd expands %-specifiers in ExecStart
    return '"' + a.replace("\\", "\\\\").replace('"', '\\"') + '"' if re.search(r"[\s\"'\\]", a) else a

def systemctl(*args, timeout=30):
    try:
        return subprocess.run(["systemctl", "--user"] + list(args), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(args, 1, "", str(e))

def job_status(label):
    svc, tmr = unit_names(label)
    p = os.path.join(unit_dir(), tmr)
    loaded = systemctl("is-active", "--quiet", tmr).returncode == 0
    return {"label": label, "plist": p, "installed": os.path.exists(p), "loaded": loaded}

def install_job(label, command, interval, logs):
    """Write a oneshot service plus a timer that starts it every `interval` seconds, then enable the timer."""
    svc, tmr = unit_names(label)
    d = unit_dir(); os.makedirs(d, exist_ok=True)
    out = os.path.join(logs, "systemd.log")
    service = ("[Unit]\nDescription=disc-autorip: rip a disc when one is in the drive\n\n"
               "[Service]\nType=oneshot\n"
               f"ExecStart={' '.join(_quote(a) for a in command)}\n"
               f"StandardOutput=append:{out}\nStandardError=append:{out}\n")
    timer = (f"[Unit]\nDescription=disc-autorip: look for a disc every {interval} seconds\n\n"
             f"[Timer]\nOnBootSec=60\nOnUnitInactiveSec={interval}\nAccuracySec=5\nUnit={svc}\n\n"
             "[Install]\nWantedBy=timers.target\n")
    for n, body in ((svc, service), (tmr, timer)):
        tmp = os.path.join(d, n + ".tmp")
        with open(tmp, "w") as f: f.write(body)
        os.replace(tmp, os.path.join(d, n))
    systemctl("daemon-reload")
    r = systemctl("enable", "--now", tmr)
    if r.returncode != 0:
        return False, f"systemctl --user enable failed: {(r.stderr or r.stdout).strip()[:200]}"
    return True, f"installed and started {os.path.join(d, tmr)}"

def uninstall_job(label):
    svc, tmr = unit_names(label)
    systemctl("disable", "--now", tmr)
    for n in (svc, tmr):
        try: os.remove(os.path.join(unit_dir(), n))
        except OSError: pass
    systemctl("daemon-reload")
    return True, f"removed {os.path.join(unit_dir(), tmr)}"

def kick_job(label):
    systemctl("start", "--no-block", unit_names(label)[0], timeout=10)

# ---------------- paths ----------------
def makemkv_settings_file():
    return os.path.expanduser("~/.MakeMKV/settings.conf")

def default_makemkvcon():
    return shutil.which("makemkvcon") or "/usr/bin/makemkvcon"

def default_sound():
    return DEFAULT_SOUND
