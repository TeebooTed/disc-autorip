"""The optical drive: MakeMKV info, drive checks, hold_disc, eject."""
import csv, datetime, json, os, plistlib, re, shutil, subprocess, time
from . import config, host, progress

# ---------------- drive ----------------
def mkv_info(target="disc:9999", timeout=600):
    r = subprocess.run([config.MKV, "-r", "--cache=1", "info", target], capture_output=True, text=True, timeout=timeout)
    from . import mkvkey
    mkvkey.note(r.stdout)                  # an expired key shows up here first
    return r.stdout

def disc_present_quick():
    """Cheap check so the 60-s poll doesn't spin up MakeMKV when the tray is empty."""
    if host.LINUX: return host.drive_status() == "disc"
    out = subprocess.run(["drutil", "status"], capture_output=True, text=True).stdout
    if "Vendor" not in out: return False           # no optical drive attached
    return "Type:" in out and "No Media" not in out

DRIVE_LINE = re.compile(r"drive|firmware|libredrive|aacs|revision|manufacturer|product|platform|uhd|bus encryption|region", re.I)

def drive_preflight(index, device, info_text):
    """Log the drive model/firmware and MakeMKV's LibreDrive status (read-only; never flashes)."""
    lines = []
    if host.LINUX:
        dev = host.device()
        for f in ("vendor", "model", "rev"):
            try: lines.append(f"{f}: " + config.read_file(f"{host.SYS_BLOCK}/{os.path.basename(dev)}/device/{f}").strip())
            except OSError: pass
    try:
        if host.LINUX: raise RuntimeError("no drutil on Linux")
        out = subprocess.run(["drutil", "status"], capture_output=True, text=True, timeout=20).stdout
        lines += ["drutil: " + l.strip() for l in out.splitlines() if l.strip()]
    except Exception as e:
        lines.append(f"drutil failed: {e}")
    try:
        sp = subprocess.run(["system_profiler", "-json", "SPDiscBurningDataType"], capture_output=True, text=True, timeout=30).stdout
        def walk(o):
            if isinstance(o, dict):
                for k in ("_name", "device_name", "device_revision", "firmware_revision", "product_revision_level", "interconnect"):
                    if k in o: lines.append(f"system_profiler: {k}={o[k]}")
                for v in o.values(): walk(v)
            elif isinstance(o, list):
                for v in o: walk(v)
        walk(json.loads(sp or "{}"))
    except Exception as e:
        lines.append(f"system_profiler failed: {e}")
    msgs = []
    for l in info_text.splitlines():
        if l.startswith("MSG:"):
            try: txt = next(csv.reader([l[4:]]))[3]
            except Exception: continue
            if DRIVE_LINE.search(txt): msgs.append(txt)
        elif l.startswith("DRV:"):
            msgs.append(l)
    lines += ["makemkv: " + m for m in msgs]
    if device:
        try:
            r = subprocess.run([config.MKV, "-r", "f", "-d", device, "--info"], capture_output=True, text=True, timeout=60)
            sdf = (r.stdout + r.stderr)
            keep = [x.strip() for x in sdf.splitlines() if DRIVE_LINE.search(x) or x.strip().startswith(":")]
            lines += ["sdftool: " + x for x in keep[:60]]
            if not keep: lines.append(f"sdftool: no drive info returned (exit {r.returncode})")
        except Exception as e:
            lines.append(f"sdftool failed: {e}")
    libre = [x for x in lines if re.search(r"libredrive", x, re.I)]
    config.log(f"drive preflight (drive {index}, {device or 'no device'}): " + (" | ".join(libre) if libre else "no LibreDrive message seen"))
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    with open(os.path.join(config.LOGS_DIR, f"drive-{stamp}.log"), "w") as f:
        f.write("\n".join(lines) + "\n")
    for x in lines: config.log("  " + x)

def optical_disk():
    """BSD name of the disc in the drive (/dev/diskN; /dev/srN on Linux), or None."""
    if host.LINUX: return host.device() if host.drive_status() == "disc" else None
    try:
        out = subprocess.run(["drutil", "status"], capture_output=True, text=True, timeout=20).stdout
        m = re.search(r"Name:\s*(/dev/disk\d+)", out)
        return m.group(1) if m else None
    except Exception:
        return None

# ---- hold_disc: keep the disc seated while the console is screen-locked ----
# When the console is locked, loginwindow refuses the mount and then ejects the disc (verified 2026-12-11 08:14).
# tools/hold_disc is a Disk Arbitration eject dissenter for optical media; MakeMKV reads the unmounted disc directly.
# A packaged install (disc-autorip.app, Homebrew) ships hold_disc already built next to its source; otherwise it is
# built into the data folder. The source always stays with the program.
HOLD_SRC = os.path.join(config.HERE, "tools", "hold_disc.c")
HOLD_PREBUILT = os.access(os.path.join(config.HERE, "tools", "hold_disc"), os.X_OK)
HOLD_BIN = os.path.join(config.HERE if HOLD_PREBUILT else config.DATA, "tools", "hold_disc")
HOLD_PID = os.path.join(config.STATE_DIR, "hold_disc.pid")
ALLOW_FLAG = os.path.join(config.STATE_DIR, "allow-eject")
_HOLD_STARTED_BY_US = []

def hold_pid():
    """pid of a running hold_disc, or None (stale pid files are ignored)."""
    try:
        pid = int(config.read_file(HOLD_PID).strip())
        os.kill(pid, 0)
        out = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True).stdout
        return pid if "hold_disc" in out else None
    except Exception:
        return None

def hold_needs_build():
    if config.APP_EXEC or not os.path.exists(HOLD_SRC): return False   # the app's copy is prebuilt and signed
    return not os.access(HOLD_BIN, os.X_OK) or os.path.getmtime(HOLD_SRC) > os.path.getmtime(HOLD_BIN)

def build_hold():
    """Compile tools/hold_disc with Apple's clang. Returns (ok, message)."""
    if host.LINUX: return True, "hold_disc isn't needed on Linux"
    if not shutil.which("clang"):
        return False, "clang not found: run  xcode-select --install"
    os.makedirs(os.path.dirname(HOLD_BIN), exist_ok=True)
    tmp = HOLD_BIN + ".new"   # build beside it, then swap in, so a running copy is never overwritten in place
    sdk = config.macos_sdk()
    if not sdk: return False, config.SDK_MISSING
    r = subprocess.run(["clang", "-O2", "-isysroot", sdk, "-o", tmp, HOLD_SRC, "-framework", "DiskArbitration",
                        "-framework", "CoreFoundation"], capture_output=True, text=True, env=dict(os.environ, SDKROOT=sdk))
    if r.returncode != 0: return False, (r.stderr or r.stdout).strip()[:400]
    os.replace(tmp, HOLD_BIN)
    return True, "built " + HOLD_BIN

def start_hold(watch_pid=0):
    """Make sure hold_disc is running. watch_pid>0 = it exits by itself when that process is gone (--live-once);
    0 = daemon mode (stays up; our eject toggles allow-eject). Returns pid or None."""
    if host.LINUX: return None   # a locked Linux desktop doesn't eject discs, so there is nothing to hold
    if not config.cb("hold", "enabled", True) or os.environ.get("AUTORIP_NO_HOLD"): return None
    pid = hold_pid()
    if pid: return pid
    if hold_needs_build(): build_hold()
    if not os.access(HOLD_BIN, os.X_OK):
        config.log("WARNING: tools/hold_disc missing; a locked console will eject the disc"); return None
    os.makedirs(config.STATE_DIR, exist_ok=True)
    try: os.remove(ALLOW_FLAG)
    except OSError: pass
    os.makedirs(config.LOGS_DIR, exist_ok=True)
    with open(os.path.join(config.LOGS_DIR, "hold_disc.log"), "a") as lf:
        pr = subprocess.Popen([HOLD_BIN, "0", str(watch_pid), config.STATE_DIR], stdout=lf, stderr=lf,
                              start_new_session=True)
    for _ in range(30):
        if hold_pid() == pr.pid: break
        time.sleep(0.1)
    if hold_pid() != pr.pid:
        config.log("WARNING: hold_disc did not start"); return None
    if watch_pid: _HOLD_STARTED_BY_US.append(pr)
    config.log(f"hold_disc started (pid {pr.pid}, {'watching pid ' + str(watch_pid) if watch_pid else 'daemon mode'})")
    return pr.pid

def stop_hold():
    """Terminate a hold_disc that THIS run started (live-once). A daemon-mode hold is left alone."""
    for pr in _HOLD_STARTED_BY_US:
        try:
            pr.terminate(); pr.wait(timeout=8)
        except Exception:
            try: pr.kill()
            except Exception: pass
    if _HOLD_STARTED_BY_US:
        config.log("hold_disc stopped")
    _HOLD_STARTED_BY_US.clear()

def disk_mounted(disk):
    """True if any volume of /dev/diskN is mounted (an unmounted, held disc has none)."""
    if host.LINUX: return bool(host.mounts_of(disk))
    try:
        out = subprocess.run(["diskutil", "info", "-plist", disk], capture_output=True, timeout=30).stdout
        pl = plistlib.loads(out)
        if pl.get("MountPoint"): return True
        ls = subprocess.run(["diskutil", "list", "-plist", disk], capture_output=True, timeout=30).stdout
        for part in plistlib.loads(ls).get("AllDisksAndPartitions", []):
            if part.get("MountPoint"): return True
            if any(x.get("MountPoint") for x in part.get("Partitions", [])): return True
    except Exception:
        pass
    return False

def eject(manual=False):
    """Eject the disc. hold_disc denies ejects of optical media unless state/allow-eject exists, so: touch the
    flag, `diskutil eject` (+ `unmountDisk force` first ONLY if some volume is mounted), `drutil tray open`,
    then remove the flag again (always). manual=True (the Eject button / --eject) ignores eject_when_done and
    practice mode. Returns True when the drive is empty afterwards (and then forgets the in-tray note, so a disc
    put straight back in counts as re-inserted even if no poll saw the empty drive in between)."""
    if not manual and (config.DRY or not config.cb("general", "eject_when_done", True)): config.log("(eject skipped)"); return False
    disk = optical_disk()
    progress.progress(stage="Ejecting the disc", tier=None)
    if host.LINUX:
        left = not host.eject()
        config.log("disc ejected" if not left else "WARNING: disc still in the drive after eject")
        if not left: tray_emptied()
        return not left
    try:
        os.makedirs(os.path.dirname(ALLOW_FLAG), exist_ok=True)
        with open(ALLOW_FLAG, "w"): pass
        if disk:
            if disk_mounted(disk):
                subprocess.run(["diskutil", "unmountDisk", "force", disk], capture_output=True, text=True)
            r = subprocess.run(["diskutil", "eject", disk], capture_output=True, text=True)
            if r.returncode != 0:
                config.log(f"diskutil eject {disk} failed: {(r.stderr or r.stdout).strip()[:200]}")
        subprocess.run(["drutil", "tray", "open"], capture_output=True, text=True)
        time.sleep(1)
        try:
            st = subprocess.run(["drutil", "status"], capture_output=True, text=True, timeout=20).stdout
            left = "No Media" not in st and "Type:" in st
            confirmed = not left
        except Exception:
            left = confirmed = False
        config.log("disc ejected" if not left else "WARNING: disc still in the drive after eject")
        # Only a confirmed empty drive clears the note: a disc that stayed in must not be retried every minute.
        if confirmed: tray_emptied()
        return confirmed
    finally:
        try: os.remove(ALLOW_FLAG)
        except OSError: pass

def manual_eject():
    """--eject: eject the disc safely, but never in the middle of a rip (the rip holds the lock file)."""
    lockf = config.try_rip_lock()
    if lockf is None:
        print("A disc is being ripped right now. Wait for it to finish, or stop the background job first."); return 2
    config.log("eject requested by hand")
    with lockf:
        ok = eject(manual=True)
    print("Ejected." if ok else "The disc is still in the drive. See the log for details.")
    return 0 if ok else 1

# ---- which disc is in the tray ----
# A disc that failed for a reason other than read errors (needs-retry) is tried again only once it has been taken
# out and put back. The disc the last poll handled is noted here until a poll finds the drive empty or an eject is
# confirmed.
IN_TRAY = os.path.join(config.STATE_DIR, "in-tray")

def still_in_tray(fp):
    """True if this disc has stayed in the drive since it was last handled (not taken out and put back)."""
    try: return config.read_file(IN_TRAY) == fp
    except OSError: return False

def mark_in_tray(fp):
    if still_in_tray(fp): return
    try:
        os.makedirs(config.STATE_DIR, exist_ok=True)
        tmp = IN_TRAY + ".tmp"
        with open(tmp, "w") as f: f.write(fp)
        os.replace(tmp, IN_TRAY)
    except OSError as e: config.log(f"couldn't note the disc in the tray: {e}")

def tray_emptied():
    for p in (IN_TRAY, SEEN):
        try: os.remove(p)
        except OSError: pass

# The disc in the drive, told apart without MakeMKV: reading a disc's titles takes a minute or two and spins it up,
# so a disc that waits for you (which title, which name) isn't read again every poll while it sits there.
SEEN = os.path.join(config.STATE_DIR, "in-tray-seen.json")
RESCAN_UNSURE = 1800     # seconds: with no signature to compare, read a waiting disc again at most this often

def tray_signature():
    """Something that changes when the disc in the drive changes, read without spinning it up: the drive and the
    disc's size (Linux: from the kernel, refreshed when the drive is opened to ask its status), or drutil's Type and
    Space Used lines (Mac). None when it can't be told."""
    try:
        if host.LINUX:
            dev = host.device(); size = host.disc_size_bytes(dev)
            return f"{dev}:{size}" if size > 0 else None
        out = subprocess.run(["drutil", "status"], capture_output=True, text=True, timeout=10).stdout
        keep = [re.sub(r"\s+", " ", l.strip()) for l in out.splitlines() if re.match(r"\s*(Type|Space Used):", l)]
        return " / ".join(keep) if len(keep) == 2 else None
    except (OSError, subprocess.TimeoutExpired):
        return None

def note_seen(fp):
    """After reading the disc's titles: remember which disc this is, with its signature."""
    try:
        os.makedirs(config.STATE_DIR, exist_ok=True)
        config.save_json_atomic(SEEN, {"fp": fp, "sig": tray_signature(), "t": time.time()})
    except OSError as e: config.log(f"couldn't note the disc in the tray: {e}")

def seen_disc():
    """The fingerprint of the disc in the drive, if it is the one read last time and hasn't been swapped; else None.
    Without a signature (an odd drive), a disc counts as unchanged for RESCAN_UNSURE seconds."""
    try: j = config.read_json(SEEN)
    except Exception: return None
    fp = j.get("fp") if isinstance(j, dict) else None
    if not fp: return None
    sig = tray_signature()
    if sig and j.get("sig"): return fp if sig == j["sig"] else None
    return fp if time.time() - float(j.get("t") or 0) < RESCAN_UNSURE else None

def drive_status():
    """'empty', 'disc' or 'unknown' (no drutil, e.g. not on a Mac). Quick: drutil doesn't spin the disc up."""
    if host.LINUX: return host.drive_status()
    try:
        out = subprocess.run(["drutil", "status"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    if "No Media" in out: return "empty"
    return "disc" if "Type:" in out else "unknown"
