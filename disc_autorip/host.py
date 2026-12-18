"""Linux versions of the few things that differ from macOS: the drive, secrets, notifications, disc images, and the
background job. The macOS code stays where it was; callers branch on host.LINUX.

DISC_AUTORIP_PLATFORM=linux|darwin overrides the detection (the tests run both sets of code on one machine)."""
import fcntl, os, re, shutil, stat, subprocess, sys, time
from . import config

PLATFORM = (os.environ.get("DISC_AUTORIP_PLATFORM") or ("darwin" if sys.platform == "darwin" else "linux")).lower()
LINUX = PLATFORM == "linux"
MAC = not LINUX
# Inside the Docker image (DISC_AUTORIP_CONTAINER=1): no keyring, no systemd, no desktop. `autorip --serve` runs
# the background job, the settings screen and the Home Assistant bridge; secrets live in files.
CONTAINER = LINUX and os.environ.get("DISC_AUTORIP_CONTAINER", "") == "1"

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

DEV_DIR = "/dev"

def _devnum(sysdir):
    """(major, minor) from a sysfs device folder's dev file ("11:0"), or None."""
    try: ma, mi = _read(os.path.join(sysdir, "dev")).split(":")
    except (OSError, ValueError, AttributeError): return None
    return int(ma), int(mi)

_NODE_FAILED = set()

def _node_ok(path, kind, num):
    try: st = os.stat(path)
    except OSError: return False
    return os.major(st.st_rdev) == num[0] and os.minor(st.st_rdev) == num[1] and stat.S_IFMT(st.st_mode) == kind

def _make_node(path, kind, num, log):
    if _node_ok(path, kind, num): return False
    try: os.remove(path)                                # left over from a drive that has gone; numbers changed
    except FileNotFoundError: pass
    except OSError: return False
    try:
        import grp
        gid = grp.getgrnam("cdrom").gr_gid
    except (KeyError, ImportError): gid = 0
    try:
        os.mknod(path, kind | 0o660, os.makedev(*num)); os.chown(path, 0, gid)
    except OSError as e:
        if path not in _NODE_FAILED:                    # said once, not every minute
            _NODE_FAILED.add(path)
            log(f"couldn't create {path} for a drive plugged in after the start ({e.strerror})")
        return False
    _NODE_FAILED.discard(path)
    return True

def make_drive_nodes(log=None):
    """In a container: a drive plugged in after the start shows in /sys (the host's, read-only) but has no file in
    the container's /dev. Create /dev/srN and its /dev/sgM, from the numbers /sys gives. Only optical drives and
    their own SCSI generic devices: the Home Assistant add-on can open only the paths in its devices: list, which
    the Supervisor allows as they appear. Needs root and CAP_MKNOD (the add-on asks for it). Returns what was made."""
    log = log or config.log
    if not CONTAINER or os.geteuid() != 0: return []
    made = []
    for name, kind, num in drive_devices():
        if _make_node(os.path.join(DEV_DIR, name), kind, num, log): made.append(name)
    if made: log("drive plugged in: created " + ", ".join("/dev/" + m for m in made))
    return made

def drive_devices():
    """[(name, S_IFBLK or S_IFCHR, (major, minor))] for every optical drive /sys shows and its own sg device."""
    out = []
    try: names = sorted(n for n in os.listdir(SYS_BLOCK) if re.match(r"^sr\d+$", n))
    except OSError: return []
    for n in names:
        num = _devnum(os.path.join(SYS_BLOCK, n))
        if num: out.append((n, stat.S_IFBLK, num))
        sg_dir = os.path.join(SYS_BLOCK, n, "device", "scsi_generic")
        try: sgs = sorted(g for g in os.listdir(sg_dir) if re.match(r"^sg\d+$", g))
        except OSError: sgs = []
        for g in sgs:
            num = _devnum(os.path.join(sg_dir, g))
            if num: out.append((g, stat.S_IFCHR, num))
    return out

def drives_without_a_device_file():
    """In a container: drives /sys shows whose /dev file is missing or stale, as ["sr0 11:0", "sg1 21:1"]."""
    if not CONTAINER: return []
    return [f"{n} {num[0]}:{num[1]}" for n, kind, num in drive_devices()
            if not _node_ok(os.path.join(DEV_DIR, n), kind, num)]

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

DVD_MAX_BYTES = 8_547_991_552          # a dual-layer DVD; anything bigger is a Blu-ray

def is_bluray(dev=None):
    """True for a Blu-ray. udev's cdrom_id sets ID_CDROM_MEDIA_BD for one. In a container udev has no record of the
    drive, so a disc bigger than a dual-layer DVD counts as a Blu-ray (a nearly empty BD-25 can be missed, which
    only means tier 3 doesn't save its discatt.dat)."""
    dev = dev or device()
    try:
        out = subprocess.run(["udevadm", "info", "--query=property", "--name", dev],
                             capture_output=True, text=True, timeout=10).stdout
        if "ID_CDROM_MEDIA" in out: return "ID_CDROM_MEDIA_BD=1" in out
    except (OSError, subprocess.TimeoutExpired):
        pass
    return disc_size_bytes(dev) > DVD_MAX_BYTES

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

def on_a_mount(path):
    """In a container: path is on something mounted into it (a bind mount or volume), not the container's own
    layer, which is thrown away when the container is replaced."""
    p = os.path.realpath(path)
    while p != "/":
        if os.path.ismount(p): return True
        p = os.path.dirname(p)
    return False

def raw_access_fix(dev):
    """What to tell someone whose user can't read the drive directly (needed only for recovery tier 3)."""
    if CONTAINER:
        return (f"The container can't read {dev}. Give it the drive with --device {dev} (compose: devices:). "
                "With PUID set, the image adds the drive's group to that user by itself.")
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
        for tool in ("fusermount", "fusermount3"):          # FUSE 2 or 3, whichever is installed
            if shutil.which(tool):
                subprocess.run([tool, "-u", what], capture_output=True); break

# ---------------- secrets: the desktop keyring through secret-tool (libsecret) ----------------
def _attrs(service, account=None, server=None):
    a = ["service", server and f"smb:{server}" or service]
    if account: a += ["account", account]
    return a

# In the container there is no keyring: each secret is a file (mode 600) in DISC_AUTORIP_SECRETS (default: secrets/
# in the data folder), named after its service, like secrets/ha-token. A Docker secret (/run/secrets/<name>) or an
# environment variable DISC_AUTORIP_SECRET_<NAME> (HA_TOKEN for ha-token) is used when there's no file.
def secrets_dir():
    return os.environ.get("DISC_AUTORIP_SECRETS") or os.path.join(config.DATA, "secrets")

def _secret_name(service, account=None, server=None):
    raw = f"smb-{server}-{account or ''}" if server else (service or f"account-{account or ''}")
    return re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._") or "secret"

def _file_secret_get(service, account=None, server=None):
    name = _secret_name(service, account, server)
    for p in (os.path.join(secrets_dir(), name), os.path.join("/run/secrets", name)):
        try:
            with open(p, encoding="utf-8") as f: return f.read().rstrip("\r\n")
        except OSError:
            continue
    return os.environ.get("DISC_AUTORIP_SECRET_" + re.sub(r"[^A-Z0-9]+", "_", name.upper()), "")

def _file_secret_set(service, value, account=None, server=None):
    d = secrets_dir(); name = _secret_name(service, account, server)
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        tmp = os.path.join(d, f".{name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f: f.write(value)
        os.replace(tmp, os.path.join(d, name))
    except OSError as e:
        return False, f"couldn't save it in {d}: {e.strerror or e}"
    return True, "saved"

def secret_get(service, account=None, server=None):
    if CONTAINER: return _file_secret_get(service, account, server)
    if not shutil.which("secret-tool"): return ""
    try:
        r = subprocess.run(["secret-tool", "lookup"] + _attrs(service, account, server),
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.rstrip("\n") if r.returncode == 0 else ""

def secret_set(service, value, account=None, server=None, label=None):
    """Save a secret in the keyring. The value goes in on stdin, never on the command line. Returns (ok, message)."""
    if CONTAINER: return _file_secret_set(service, value, account, server)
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
    if CONTAINER:
        try: os.remove(os.path.join(secrets_dir(), _secret_name(service, account, server)))
        except OSError: pass
        return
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
