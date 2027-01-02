"""Ripping one title and the recovery ladder (tiers 1-4): retries, slow drive, ddrescue image, salvage."""
import contextlib, csv, os, plistlib, re, shutil, stat, subprocess, time
import signal as _signal
from . import config, detect, history, host, library, notify, progress, tracks, tv

MM_SETTINGS = host.makemkv_settings_file() if host.LINUX else os.path.expanduser("~/Library/MakeMKV/settings.conf")
MM_STALE = MM_SETTINGS + ".bak-autorip"          # exists only while a temporary override is active
MM_PRE_RETRY = MM_SETTINGS + ".bak-pre-retry"    # one-time backup from before io_ErrorRetryCount was set
DDRESCUE = config.find_tool("ddrescue")
FFMPEG = config.find_tool("ffmpeg")
SDFTOOL = os.path.join(os.path.dirname(config.MKV), "sdftool") if config.MKV else "sdftool"

def rc_(key, default=""):
    return config.c("recovery", key, default)
def rcb(key, default=True):
    return config.cb("recovery", key, default)

# Recovery mode, one switch in the menu-bar app and the settings screen:
#   full   (I'm away)  every tier that's turned on is used, however long it takes.
#   quick  (I'm here)  tier 1 only, with fewer re-reads. A title with read errors isn't retried: the good titles are
#                      saved, the disc is ejected and listed as "needs recovery". Put it back in full mode and
#                      recovery picks up at tier 2.
# The tier switches themselves are left alone, so switching back to full restores them all.
MODES = ("full", "quick")

def recovery_mode():
    m = rc_("mode", "full").lower()
    return m if m in MODES else "full"

def quick_mode():
    return recovery_mode() == "quick"

# ---- error parsing (Tier 1) ----
# kind -> (regex, hard). Hard errors mean data may be missing or damaged; soft ones are only reported.
ERR_RX = [
    ("MEDIUM ERROR", re.compile(r"MEDIUM ERROR", re.I), True),
    ("UNRECOVERED READ ERROR", re.compile(r"UNRECOVERED READ ERROR", re.I), True),
    ("I/O ERROR", re.compile(r"Posix error - Input/output error|Input/output error", re.I), True),
    ("HARDWARE ERROR", re.compile(r"HARDWARE ERROR", re.I), True),
    ("NO SUCH DEVICE", re.compile(r"No such device", re.I), True),
    ("CORRUPT", re.compile(r"corrupt or invalid", re.I), True),
    ("HASHCHECK", re.compile(r"HashCheck|hash check|hash mismatch", re.I), True),
    ("AV SYNC", re.compile(r"AV synchronization", re.I), False),
]
# Errors that mean the disc itself didn't read: these set a disc aside in quick mode. "No such device" (the drive
# went away) and A/V sync notes don't count.
READ_ERROR_KINDS = {"MEDIUM ERROR", "UNRECOVERED READ ERROR", "I/O ERROR", "HARDWARE ERROR", "CORRUPT", "HASHCHECK"}
_FILE_RX = re.compile(r"'?([\w./\-]*?\d{5}\.(?:m2ts|mpls|clpi)|[\w./\-]*\.(?:vob|VOB|ifo|IFO|m2ts|mpls)|[\w./\-]+\.mkv)'?")
_OFF_RX = re.compile(r"offset\s*'?(0x[0-9a-fA-F]+|\d+)'?", re.I)
_FAILED_RX = re.compile(r"(\d+)\s+(?:titles?\s+)?failed", re.I)

def parse_read_errors(text):
    """Pull read/decode errors out of `makemkvcon -r` output.
    Returns a list of {kind, hard, file, offset, msg}, one per distinct (kind, file, offset)."""
    found, seen = [], set()
    for line in (text or "").splitlines():
        msg = line
        if line.startswith("MSG:"):
            try: msg = next(csv.reader([line[4:]]))[3]
            except Exception: msg = line
        for kind, rx, hard in ERR_RX:
            if rx.search(msg):
                fm = _FILE_RX.search(msg); om = _OFF_RX.search(msg)
                f = os.path.basename(fm.group(1)) if fm else ""
                off = int(om.group(1), 16 if om.group(1).lower().startswith("0x") else 10) if om else None
                key = (kind, f, off)
                if key not in seen:
                    seen.add(key); found.append({"kind": kind, "hard": hard, "file": f, "offset": off, "msg": msg[:300]})
                break
    return found

def failed_title_count(text):
    """Largest 'N failed' count MakeMKV reports in its summary messages (0 if none)."""
    n = 0
    for line in (text or "").splitlines():
        if line.startswith("MSG:"):
            try: msg = next(csv.reader([line[4:]]))[3]
            except Exception: continue
            m = _FAILED_RX.search(msg)
            if m: n = max(n, int(m.group(1)))
    return n

def summarize_errors(errs, limit=2):
    hard = [e for e in errs if e["hard"]] or errs
    if not hard: return "no read errors seen"
    parts = []
    for e in hard[:limit]:
        s = e["kind"]
        if e["file"]: s += f" in {e['file']}"
        if e["offset"] is not None: s += f" at offset {e['offset']}"
        parts.append(s)
    more = len(hard) - limit
    return "; ".join(parts) + (f" (+{more} more)" if more > 0 else "")

# ---- MakeMKV settings.conf: permanent retry count + temporary overrides that are always undone ----
def _set_conf_keys(text, kv):
    out, seen = [], set()
    for l in text.splitlines():
        m = re.match(r"^\s*([A-Za-z0-9_.\-]+)\s*=", l)
        if m and m.group(1) in kv:
            out.append(f'{m.group(1)} = "{kv[m.group(1)]}"'); seen.add(m.group(1))
        else:
            out.append(l)
    for k, v in kv.items():
        if k not in seen: out.append(f'{k} = "{v}"')
    return "\n".join(out) + "\n"

def _write_atomic(p, data, mode=None):
    tmp = p + ".tmp-autorip"
    with open(tmp, "wb") as f: f.write(data)
    os.chmod(tmp, mode if mode is not None else 0o644)
    os.replace(tmp, p)

def restore_stale_settings():
    """If an earlier run died while a temporary override was active, put the original settings.conf back."""
    if os.path.exists(MM_STALE):
        data = config.read_file(MM_STALE, "rb")
        _write_atomic(MM_SETTINGS, data, 0o644); os.remove(MM_STALE)
        config.log("restored settings.conf from an interrupted earlier override")

@contextlib.contextmanager
def makemkv_settings(overrides):
    """Temporarily set MakeMKV settings. The original file is byte-for-byte restored in `finally`."""
    restore_stale_settings()
    existed = os.path.exists(MM_SETTINGS)
    orig = config.read_file(MM_SETTINGS, "rb") if existed else b""
    mode = (os.stat(MM_SETTINGS).st_mode & 0o777) if existed else 0o644
    _write_atomic(MM_STALE, orig, 0o600)            # crash-safety copy, removed on normal exit
    try:
        _write_atomic(MM_SETTINGS, _set_conf_keys(orig.decode("utf-8", "replace"), overrides).encode(), mode)
        yield
    finally:
        if existed: _write_atomic(MM_SETTINGS, orig, mode)
        elif os.path.exists(MM_SETTINGS): os.remove(MM_SETTINGS)
        if os.path.exists(MM_STALE): os.remove(MM_STALE)

def ensure_retry_count(n=None):
    """One-time: back up settings.conf to settings.conf.bak-pre-retry, then set io_ErrorRetryCount."""
    n = str(n or rc_("retry_count", "20"))
    text = config.read_file(MM_SETTINGS) if os.path.exists(MM_SETTINGS) else ""
    if re.search(rf'^\s*io_ErrorRetryCount\s*=\s*"{re.escape(n)}"\s*$', text, re.M):
        return "already set"
    if not os.path.exists(MM_PRE_RETRY) and os.path.exists(MM_SETTINGS):
        shutil.copyfile(MM_SETTINGS, MM_PRE_RETRY); os.chmod(MM_PRE_RETRY, 0o600)
    mode = (os.stat(MM_SETTINGS).st_mode & 0o777) if os.path.exists(MM_SETTINGS) else 0o644
    _write_atomic(MM_SETTINGS, _set_conf_keys(text, {"io_ErrorRetryCount": n}).encode(), mode)
    return f"set io_ErrorRetryCount={n} (backup: {os.path.basename(MM_PRE_RETRY)})"

def speed_keys(drive_string, sdf_names=()):
    """settings.conf keys for the per-drive speed cap, e.g. speed_HL-DT-ST_BD-RE__WH16NS40_1.02_K95F7VB1200.
    MakeMKV builds the key from vendor/product/revision/serial with spaces as underscores; we write both
    the DRV-line form and (when sdftool reports one) its longer form, because 2.1.0 does not create a stub."""
    keys = []
    m = re.match(r"^\S+\s+(.*\S)\s*$", drive_string or "")
    if m: keys.append("speed_" + m.group(1).replace(" ", "_"))
    for n in sdf_names:
        k = "speed_" + n
        if k not in keys: keys.append(k)
    return keys

def sdftool_names():
    try:
        out = subprocess.run([SDFTOOL, "-l"], capture_output=True, text=True, timeout=30).stdout
        return [l.strip() for l in out.splitlines() if re.match(r"^\s+\S+_\S+\s*$", l)]
    except Exception:
        return []

# ---- one MakeMKV attempt ----
RIP_STAGES = {"tier1": ("Ripping", 1), "tier2": ("Ripping at a slower drive speed", 2),
              "tier3": ("Ripping from the disc image", 3), "tier4": ("Ripping with read errors ignored", 4)}

def rip_once(source, tid, rip_dir, minlength, tag="t1", settings=None, tinfo=None, _filter=True):
    """Run makemkvcon once into its own attempt folder. Returns dict(file, rc, errors, partial, failed).
    settings: MakeMKV settings to use for this attempt only (speed cap, ignore errors). The language filter for
    tinfo is added to the same temporary change, and a clean result without video or audio is ripped again
    without the filter."""
    sel = tracks.track_selection(tinfo) if _filter else None
    overrides = dict(settings or {})
    if sel: overrides["app_DefaultSelectionString"] = sel
    if overrides:
        with makemkv_settings(overrides):
            res = _rip_once(source, tid, rip_dir, minlength, tag)
    else:
        res = _rip_once(source, tid, rip_dir, minlength, tag)
    if sel and res["clean"] and tracks.has_video_and_audio(res["file"]) is False:
        config.log(f"title {tid}: the language filter left no video or no audio; ripping it again with every track")
        try: os.remove(res["file"])
        except OSError: pass
        return rip_once(source, tid, rip_dir, minlength, tag + "-alltracks", settings, tinfo, _filter=False)
    return res

STALL_CHECK_SEC = 30

def _dir_bytes(d):
    try: return sum(os.path.getsize(os.path.join(d, x)) for x in os.listdir(d))
    except OSError: return -1

def stall_watch(p, attempt_dir, stage, tid, moved):
    """A thread that stops a MakeMKV attempt that makes no progress for [recovery] stall_minutes (20; 0 = never):
    no progress line moved and no file grew. 2027-01-01: tier 2 sat in a hung drive for 85 minutes with no
    progress and no timeout. Says so on your phone, then kills the attempt, and recovery goes on to its next tier.
    A drive stuck inside the system can keep MakeMKV from exiting until the drive lets go; the kill takes effect
    then. moved: a one-item list the caller sets to time.monotonic() on each progress line."""
    limit = float(rc_("stall_minutes", "20") or 0) * 60
    hit = []
    if limit <= 0: return hit
    import threading
    def run():
        size = _dir_bytes(attempt_dir)
        while p.poll() is None:
            time.sleep(STALL_CHECK_SEC)
            now_size = _dir_bytes(attempt_dir)
            if now_size != size: size, moved[0] = now_size, time.monotonic()
            idle = time.monotonic() - moved[0]
            if idle >= limit and p.poll() is None:
                mins = round(idle / 60)
                config.log(f"{stage}: title {tid} made no progress for {mins} min; stopping this attempt")
                notify.notify("Drive stuck", f"{stage}: title {tid} made no progress for {mins} min, so autorip stopped "
                              "this attempt and goes on to its next recovery step. If that doesn't start soon, the drive "
                              "itself is hung: take the disc out, or restart the drive.")
                hit.append(mins)
                try: p.kill()
                except OSError: pass
                return
    threading.Thread(target=run, daemon=True).start()
    return hit

def _rip_once(source, tid, rip_dir, minlength, tag="t1"):
    attempt_dir = os.path.join(rip_dir, f"_try-t{tid}-{tag}")
    os.makedirs(attempt_dir, exist_ok=True)
    stage, tier = RIP_STAGES.get(tag.split("-")[0], ("Ripping", None))
    progress.progress(stage=stage, tier=tier)
    # --progress=-same adds PRGV:current,total,max lines to the normal output. They feed the progress bar and are
    # left out of `out`, so the log and the error parsing see exactly what they saw before.
    p = subprocess.Popen([config.MKV, "-r", "--noscan", "--progress=-same", "mkv", source, str(tid), attempt_dir],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1)
    kept, moved, last = [], [time.monotonic()], None
    stalled = stall_watch(p, attempt_dir, stage, tid, moved)
    for line in p.stdout:
        if line.startswith("PRGV:"):
            try:
                _cur, total, mx = (int(x) for x in line[5:].strip().split(",")[:3])
                if total != last: last, moved[0] = total, time.monotonic()
                if mx > 0: progress.progress(pct=100.0 * total / mx)
            except ValueError:
                pass
            continue
        if line.startswith(("PRGT:", "PRGC:")): continue
        kept.append(line)
    p.stdout.close()
    rc = p.wait()
    out = "".join(kept)
    os.makedirs(config.LOGS_DIR, exist_ok=True)
    with open(os.path.join(config.LOGS_DIR, f"makemkv-{int(time.time())}-t{tid}-{tag}.log"), "w") as f:
        f.write(out)
    errs = parse_read_errors(out); nfail = failed_title_count(out)
    files = [os.path.join(attempt_dir, x) for x in os.listdir(attempt_dir) if x.endswith(".mkv")]
    best = max(files, key=os.path.getsize) if files else None
    ok = rc == 0 and best is not None and nfail == 0 and not any(e["kind"] in ("HASHCHECK", "CORRUPT") for e in errs)
    if stalled: ok = False
    return {"file": best if ok else None, "rc": rc, "errors": errs,
            "partial": best if (best and not ok) else None, "failed": nfail, "clean": ok,
            "stalled": stalled[0] if stalled else 0}

def _promote(f, rip_dir):
    """Move a good attempt file up into rip_dir under its normal MakeMKV name; return the new path."""
    dest = os.path.join(rip_dir, os.path.basename(f))
    if os.path.exists(dest): os.remove(dest)
    os.replace(f, dest); return dest

# ---- Tier 3: ddrescue image ----
def disc_size_bytes(device):
    if host.LINUX: return host.disc_size_bytes(device)
    disk = re.sub(r"^/dev/r(disk\d+)", r"/dev/\1", device or "")
    try:
        out = subprocess.run(["diskutil", "info", "-plist", disk], capture_output=True, timeout=30).stdout
        pl = plistlib.loads(out)
        sz = pl.get("TotalSize") or pl.get("Size") or 0
        if sz: return int(sz)
    except Exception:
        pass
    try:
        out = subprocess.run(["drutil", "status"], capture_output=True, text=True, timeout=20).stdout
        m = re.search(r"blocks:\s*(\d+)\s*/\s*[\d.]+MB", out.split("Space Used")[-1])
        if m: return int(m.group(1)) * 2048
    except Exception:
        pass
    return 0

def map_summary(mapfile, limit=None):
    """Sizes (bytes) by status from a ddrescue mapfile: '?' non-tried '*' non-trimmed '/' non-scraped '-' bad '+' done.
    limit = disc size: ddrescue -s leaves one huge '?' block after the end of the disc, which must not count."""
    tot = {k: 0 for k in "?*/-+"}
    first = True
    try:
        for line in config.read_file(mapfile).splitlines(True):
            if not line.strip() or line.startswith("#"): continue
            if first: first = False; continue          # current-position line
            p = line.split()
            if len(p) >= 3 and p[2] in tot:
                pos, sz = int(p[0], 0), int(p[1], 0)
                if limit is not None: sz = max(0, min(sz, limit - pos))
                tot[p[2]] += sz
    except OSError:
        pass
    tot["bad_total"] = tot["-"] + tot["*"] + tot["/"] + tot["?"]
    return tot

def run_limited(cmd, log_path, max_sec, tick=None):
    """Run cmd, logging to log_path; stop it politely (SIGINT, so ddrescue saves its map) after max_sec.
    tick() is called about every 5 s while it runs (progress reporting). Returns the exit code, or None if it had
    to be stopped for time."""
    with open(log_path, "ab") as lf:
        p = subprocess.Popen(cmd, stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        end = time.time() + max_sec
        try:
            while True:
                try:
                    return p.wait(timeout=max(0.1, min(5, end - time.time())))
                except subprocess.TimeoutExpired:
                    if time.time() >= end: raise
                    if tick:
                        try: tick()
                        except Exception: pass
        except subprocess.TimeoutExpired:
            p.send_signal(_signal.SIGINT)
            try: p.wait(timeout=60)
            except subprocess.TimeoutExpired: p.kill(); p.wait()
            return None

def grab_discatt(index, dest_dir):
    """Blu-ray: MakeMKV's (non --decrypt) backup writes discatt.dat first. Take it, then stop the backup."""
    tmp = os.path.join(dest_dir, "_discatt-probe"); shutil.rmtree(tmp, ignore_errors=True); os.makedirs(tmp)
    got = None
    p = subprocess.Popen([config.MKV, "-r", "backup", f"disc:{index}", tmp], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        end = time.time() + int(rc_("discatt_wait_sec", "180"))
        f = os.path.join(tmp, "discatt.dat"); last = -1
        while time.time() < end:
            if os.path.exists(f):
                sz = os.path.getsize(f)
                if sz > 0 and sz == last: got = f; break
                last = sz
            elif p.poll() is not None:
                break
            time.sleep(2)
    finally:
        if p.poll() is None:
            p.terminate()
            try: p.wait(timeout=30)
            except subprocess.TimeoutExpired: p.kill(); p.wait()
    keep = None
    if got and os.path.exists(got):
        keep = os.path.join(dest_dir, "discatt.dat"); shutil.copyfile(got, keep)
    shutil.rmtree(tmp, ignore_errors=True)
    return keep

def disc_is_bluray():
    if host.LINUX: return host.is_bluray()
    try:
        out = subprocess.run(["drutil", "status"], capture_output=True, text=True, timeout=20).stdout
        return bool(re.search(r"Type:\s*BD", out))
    except Exception:
        return False

def is_optical_device(device):
    """(True, "") only if device is the disc in the optical drive: drutil must name the same /dev/diskN, both
    device nodes must be devices, and diskutil must describe a whole disk with CD/DVD/BD media."""
    from . import drive
    m = re.match(r"^/dev/r?(disk\d+)$", device or "")
    if not m: return False, f"{device!r} is not a /dev/diskN path"
    disk = "/dev/" + m.group(1)
    od = drive.optical_disk()
    if od != disk: return False, f"the optical drive's disc is {od or 'not found'}, not {disk}"
    for n in (disk, f"/dev/r{m.group(1)}"):
        try: mode = os.stat(n).st_mode
        except OSError as e: return False, f"{n}: {e.strerror}"
        if not (stat.S_ISBLK(mode) or stat.S_ISCHR(mode)): return False, f"{n} is not a device"
    try:
        pl = plistlib.loads(subprocess.run(["diskutil", "info", "-plist", disk], capture_output=True, timeout=30).stdout)
    except Exception as e:
        return False, f"diskutil info {disk} failed ({e.__class__.__name__})"
    if pl.get("DeviceIdentifier") not in (None, m.group(1)): return False, f"diskutil describes {pl.get('DeviceIdentifier')}"
    if pl.get("WholeDisk") is False: return False, f"{disk} is a partition, not the whole disc"
    words = " ".join(str(pl.get(k, "")) for k in ("OpticalMediaType", "OpticalDeviceType", "MediaType", "MediaName",
                                                  "IORegistryEntryName", "Content"))
    if not (pl.get("OpticalMediaType") or pl.get("OpticalDeviceType") or re.search(r"\b(CD|DVD|BD)", words)):
        return False, f"diskutil doesn't report optical (CD/DVD/BD) media on {disk}"
    return True, ""

def request_raw_access(device):
    """Show the standard macOS administrator prompt and, if approved, make THIS disc's device nodes readable by the
    current user. Nothing else changes: macOS recreates the nodes with default owners when the disc is ejected.
    ddrescue then runs as the normal user, so its time limit and cleanup work as usual. Returns True if readable.
    The chown grants read AND write, so it is refused unless the device is verifiably the optical drive's disc."""
    m = re.match(r"^/dev/r?(disk\d+)$", device or "")
    if not m: return False
    ok, why = is_optical_device(device)
    if not ok:
        config.log(f"Tier 3: refusing to change permissions on {device}: {why}"); return False
    nodes = f"/dev/{m.group(1)} /dev/r{m.group(1)}"
    user = os.environ.get("USER") or subprocess.run(["id", "-un"], capture_output=True, text=True).stdout.strip()
    if not re.match(r"^[A-Za-z0-9._-]+$", user or ""): return False
    config.log(f"Tier 3: asking for administrator permission to read {device}")
    script = (f'do shell script "/usr/sbin/chown {user} {nodes}" with administrator privileges '
              'with prompt "disc-autorip needs to read a damaged disc directly to make a recovery image. '
              'This only affects the disc that is in the drive now."')
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True,
                           timeout=int(rc_("admin_prompt_timeout_sec", "120")))
    except subprocess.TimeoutExpired:
        config.log("Tier 3: administrator prompt timed out"); return False
    if r.returncode != 0:
        config.log(f"Tier 3: administrator permission not given ({(r.stderr or '').strip()[:120]})"); return False
    ok = os.access(device, os.R_OK)
    config.log(f"Tier 3: raw device {'now readable' if ok else 'still not readable'}")
    return ok

def rescue_disc(device, index, outdir, label, bluray):
    """ddrescue the disc to outdir/<label>.iso with a .map. Returns dict or None (reason in dict['why'])."""
    os.makedirs(outdir, exist_ok=True)
    res = {"iso": os.path.join(outdir, detect.safe_fs(label) + ".iso"), "map": os.path.join(outdir, detect.safe_fs(label) + ".map"),
           "discatt": None, "bad_bytes": None, "why": "", "ok": False}
    if not os.path.exists(DDRESCUE): res["why"] = "ddrescue not installed"; return res
    if not device: res["why"] = "no device path for the drive"; return res
    prefix = []
    if not os.access(device, os.R_OK) and host.LINUX:
        # Linux: the drive's group (cdrom/optical) can read it; there's no one-disc permission to ask for.
        res["why"] = host.raw_access_fix(device)
        notify.notify("Disc imaging needs permission", f"{label}: recovery tier 3 was skipped. {res['why']}")
        return res
    if not os.access(device, os.R_OK):
        # macOS only lets the logged-in user read the raw disc device while the disc is mounted by that user.
        ok_sudo = subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode == 0
        if ok_sudo: prefix = ["sudo", "-n"]
        elif rcb("admin_prompt", True) and request_raw_access(device):
            pass
        else:
            res["why"] = (f"{device} is not readable without administrator permission, and permission was not given. "
                          "Re-insert the disc while logged in and answer the password prompt, or turn off Tier 3.")
            notify.notify("Disc imaging needs permission",
                   f"{label}: making a disc image (recovery tier 3) needs your Mac's administrator password to read the "
                   "drive directly. The prompt was declined or timed out, so tier 3 was skipped.")
            return res
    size = disc_size_bytes(device)
    if not size: res["why"] = "could not determine disc size"; return res
    if library.free_bytes(outdir) < size * 1.1 + int(config.c("general", "staging_reserve_gb", "15")) * 2**30:
        res["why"] = "not enough free disk space for a disc image"; return res
    lg = os.path.join(config.LOGS_DIR, f"ddrescue-{int(time.time())}.log")
    config.log(f"Tier 3: ddrescue {device} -> {res['iso']} ({size/2**30:.1f} GiB); log {lg}")
    if bluray:
        res["discatt"] = grab_discatt(index, outdir)
        config.log("Tier 3: discatt.dat " + ("saved" if res["discatt"] else "NOT obtained (extraction from the image may fail)"))
    base = [DDRESCUE, "-b", "2048", "-s", str(size)]
    def tick1():   # first pass: share of the disc ddrescue has been over (read or marked bad)
        m = map_summary(res["map"], size)
        progress.progress(pct=100.0 * (size - m["?"]) / size, detail=f"{m['-'] / 2**20:.0f} MB unreadable so far")
    def tick2():   # retry pass: no meaningful percentage, just what's still missing
        m = map_summary(res["map"], size)
        progress.progress(detail=f"{m['bad_total'] / 2**20:.0f} MB still unreadable")
    progress.progress(stage="Imaging the disc", tier=3, detail="")
    rc1 = run_limited(prefix + base[:1] + ["-n"] + base[1:] + [device, res["iso"], res["map"]], lg,
                      int(rc_("ddrescue_pass1_max_min", "150")) * 60, tick=tick1)
    s = map_summary(res["map"], size)
    config.log(f"Tier 3: ddrescue pass 1 exit {rc1}; not-yet-good: {s['bad_total']} bytes")
    if s["bad_total"] > 0 and rc1 is not None:
        progress.progress(stage="Retrying the unreadable parts of the image", tier=3, detail="")
        rc2 = run_limited(prefix + base[:1] + ["-r3"] + base[1:] + [device, res["iso"], res["map"]], lg,
                          int(rc_("ddrescue_pass2_max_min", "90")) * 60, tick=tick2)
        s = map_summary(res["map"], size)
        config.log(f"Tier 3: ddrescue retry pass exit {rc2}; unreadable: {s['bad_total']} bytes")
    res["bad_bytes"] = s["bad_total"]
    if not os.path.exists(res["iso"]) or os.path.getsize(res["iso"]) == 0:
        res["why"] = "ddrescue produced no image"
    else:
        res["ok"] = True
        if rc1 is None and s["bad_total"] > 0:
            res["why"] = "ddrescue pass 1 hit its time limit; image is incomplete"
    return res

@contextlib.contextmanager
def mounted_image(iso, discatt, workdir):
    """Mount the ISO read-only and yield a folder MakeMKV can open (symlinked contents + discatt.dat)."""
    mnt = os.path.join(workdir, "mnt"); view = os.path.join(workdir, "view")
    shutil.rmtree(view, ignore_errors=True); os.makedirs(mnt, exist_ok=True)
    handle = None
    if host.LINUX:
        mnt, handle = host.mount_image(iso, mnt)
        r = subprocess.CompletedProcess([], 0)
    else: r = subprocess.run(["hdiutil", "attach", "-readonly", "-nobrowse", "-noverify", "-mountpoint", mnt, iso],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("hdiutil attach failed: " + (r.stderr or r.stdout).strip()[:200])
    try:
        os.makedirs(view)
        for name in os.listdir(mnt):
            if not name.startswith("."): os.symlink(os.path.join(mnt, name), os.path.join(view, name))
        if discatt and os.path.exists(os.path.join(mnt, "BDMV")):
            shutil.copyfile(discatt, os.path.join(view, "discatt.dat"))
        yield view
    finally:
        if handle: host.unmount_image(handle)
        else: subprocess.run(["hdiutil", "detach", mnt, "-force"], capture_output=True)
        shutil.rmtree(view, ignore_errors=True)

@contextlib.contextmanager
def image_source(iso, discatt, workdir):
    """What MakeMKV opens for the disc image: the mounted image (file:FOLDER, with discatt.dat for a Blu-ray), or,
    where it can't be mounted (a container without FUSE rights, such as the Home Assistant add-on), the ISO file
    itself (iso:FILE). A DVD image reads the same either way. A Blu-ray one can't have discatt.dat beside it
    then (7-Zip can't unpack Blu-ray's UDF 2.50 to make a folder instead), so MakeMKV has to know the disc's keys
    already, as it usually does after reading the disc in the drive; if not, see ISO_HELP."""
    with contextlib.ExitStack() as stack:
        try:
            src = "file:" + stack.enter_context(mounted_image(iso, discatt, workdir))
        except (RuntimeError, OSError) as e:
            config.log(f"Tier 3: couldn't mount the image ({str(e)[:160]}); MakeMKV reads the ISO file directly")
            src = "iso:" + iso
        yield src

def iso_help(source, discatt, outdir):
    """What to do when a Blu-ray image read as an ISO file (without discatt.dat) didn't give the title."""
    if not (source.startswith("iso:") and discatt and os.path.exists(discatt)): return ""
    return (f"The image couldn't be mounted here, so MakeMKV read it without discatt.dat. Both are kept in {outdir}: "
            "on a computer, mount the .iso, copy discatt.dat next to its BDMV folder, and open that folder in MakeMKV.")

def match_title(orig, scanned):
    """Find the same title on a re-scan of the image: same playlist/file name, else same id and ~same length."""
    for t in scanned:
        if orig.get("file") and t["file"] == orig["file"]: return t["id"]
    for t in scanned:
        if t["id"] == orig["id"] and abs(t["secs"] - orig.get("secs", t["secs"])) <= max(30, 0.02 * orig.get("secs", 0)):
            return t["id"]
    return None

def extract_from_image(source, orig, rip_dir, minlength, tag, settings=None):
    """source: from image_source() (file:FOLDER or iso:FILE)."""
    r = subprocess.run([config.MKV, "-r", "--cache=1", "info", source], capture_output=True, text=True)
    _, _, titles = detect.parse_robot(r.stdout)
    tid = match_title(orig, detect.summarize_titles(titles))
    if tid is None:
        return {"file": None, "rc": -1, "errors": [], "partial": None, "failed": 1, "clean": False,
                "why": "title not found when scanning the image"}
    return rip_once(source, tid, rip_dir, minlength, tag, settings, orig)

# ---- Tier 4: error-tolerant remux and stitch ----
def ffmpeg_salvage(src, out_dir, expected_secs, name):
    """Copy-remux src ignoring corrupt packets. If ffmpeg stops early, resume past the damage and stitch the
    pieces with mkvmerge. Returns (path_or_None, coverage_seconds, note)."""
    if not os.access(FFMPEG, os.X_OK):
        return None, 0, "FFmpeg is not installed, so the salvage step was skipped"
    progress.progress(stage="Salvaging what's left", tier=4, detail="")
    os.makedirs(out_dir, exist_ok=True)
    pos, parts, skip, tries_no_progress = 0.0, [], float(rc_("salvage_skip_sec", "2")), 0
    cap = int(rc_("salvage_max_parts", "25"))
    while len(parts) < cap and (expected_secs <= 0 or pos < expected_secs - 3) and tries_no_progress < 3:
        part = os.path.join(out_dir, f"{name}.part{len(parts) + 1:02d}.mkv")
        cmd = [FFMPEG, "-nostdin", "-y", "-v", "error", "-err_detect", "ignore_err", "-fflags", "+discardcorrupt+genpts"]
        if pos > 0: cmd += ["-ss", f"{pos:.3f}"]
        cmd += ["-i", src, "-map", "0", "-c", "copy", "-max_muxing_queue_size", "4096", part]
        subprocess.run(cmd, capture_output=True, text=True)
        d = tv.mkv_duration(part) if os.path.exists(part) else 0
        if d > 1.0:
            parts.append(part); pos += d + skip; tries_no_progress = 0
        else:
            if os.path.exists(part): os.remove(part)
            pos += max(skip, 5.0); tries_no_progress += 1
        if expected_secs <= 0: break
    if not parts: return None, 0.0, "ffmpeg produced nothing"
    final = os.path.join(out_dir, name + ".mkv")
    if len(parts) == 1:
        os.replace(parts[0], final)
        note = "ffmpeg remux (single pass)"
    else:
        args = [tv.MKVMERGE, "-o", final, parts[0]] + [x for p in parts[1:] for x in ("+", p)]
        r = subprocess.run(args, capture_output=True, text=True)
        if r.returncode not in (0, 1) or not os.path.exists(final):
            best = max(parts, key=lambda p: tv.mkv_duration(p)); os.replace(best, final)
            note = f"mkvmerge append failed; kept the longest of {len(parts)} pieces"
        else:
            note = f"stitched {len(parts)} pieces with mkvmerge"
        for p in parts:
            if os.path.exists(p): os.remove(p)
    cov = tv.mkv_duration(final)
    return final, cov, note

# ---- the ladder ----
def _fail_note(a):
    return summarize_errors(a["errors"]) if a.get("errors") else f"MakeMKV exit {a.get('rc')}" + (f", {a['failed']} failed" if a.get("failed") else "")

def rip_with_recovery(d, tinfo, rip_dir, minlength, label, ctx):
    """Ladder wrapper: always removes the per-attempt scratch folders afterwards (the chosen file was moved out)."""
    try:
        r = _ladder(d, tinfo, rip_dir, minlength, label, ctx)
        ctx.setdefault("results", []).append(r)
        history.title(r, summarize_errors(r.get("errors") or []) if r.get("errors") else "")
        return r
    except BaseException:
        ctx["error"] = True   # a title blew up: treat the disc as not clean
        raise
    finally:
        if config.cb("general", "cleanup_staging", True):
            for n in os.listdir(rip_dir) if os.path.isdir(rip_dir) else []:
                if n.startswith((f"_try-t{tinfo['id']}-", f"_stitch-t{tinfo['id']}")):
                    shutil.rmtree(os.path.join(rip_dir, n), ignore_errors=True)

def _ladder(d, tinfo, rip_dir, minlength, label, ctx):
    """Rip one title, climbing the ladder on failure. Returns a result dict:
    file, tier (1-4), status (clean|recovered|salvaged|failed), errors, notes, flag, recovered (-> review/recovered/),
    why (failure reason). ctx is a per-disc dict shared between titles (holds the ddrescue image)."""
    tid = tinfo["id"]; index = d["index"]; device = d.get("device", "")
    os.makedirs(rip_dir, exist_ok=True)
    res = {"tid": tid, "file": None, "tier": 1, "status": "failed", "errors": [], "notes": [], "flag": False,
           "recovered": False, "why": ""}
    partials = []
    def finish(a, tier, status, recovered=False, flag=False, note=""):
        res.update(file=_promote(a if isinstance(a, str) else a["file"], rip_dir), tier=tier, status=status,
                   recovered=recovered, flag=flag)
        if note: res["notes"].append(note)
        return res

    # Tier 1. Skipped when a disc set aside in quick mode comes back in full mode: tier 1 already failed for this
    # title, so recovery picks up at tier 2.
    if tid in ctx.get("skip_tier1", ()) and rcb("enabled", True) and not quick_mode():
        config.log(f"title {tid}: tier 1 already failed on an earlier run; continuing recovery from tier 2")
    else:
        # Quick mode: fewer re-reads per bad spot, so a damaged disc is set aside instead of ground through.
        quick = {"io_ErrorRetryCount": str(int(rc_("quick_retry_count", "3")))} if quick_mode() else None
        a = rip_once(f"disc:{index}", tid, rip_dir, minlength, "tier1", quick, tinfo)
        res["errors"] += a["errors"]
        if a["partial"]: partials.append(a["partial"])
        if a["clean"]:
            soft = [e for e in a["errors"] if e["hard"]]
            if soft: res["notes"].append("retried read errors recovered: " + summarize_errors(a["errors"]))
            return finish(a, 1, "clean")
        config.log(f"Tier 1 failed for title {tid}: {_fail_note(a)}")
        if quick_mode():
            if any(e["kind"] in READ_ERROR_KINDS for e in a["errors"]):
                config.log(f"quick mode: title {tid} has read errors; left for full recovery")
                res["status"] = "needs-recovery"; res["why"] = _fail_note(a); return res
            # No read errors: an expired MakeMKV key, the drive, a setup problem... Recovery won't help that.
            config.log(f"quick mode: title {tid} failed without read errors; not set aside")
            res["why"] = _fail_note(a); res["not_read_error"] = True; return res
        if not rcb("enabled", True):
            res["why"] = _fail_note(a); return res

    # Tier 2: slower drive (skipped for a title deferred to the night: tiers 1 and 2 already failed in the day)
    if tid in ctx.get("skip_tier2", ()) and tid in ctx.get("skip_tier1", ()):
        res["tier"] = 2
        config.log(f"title {tid}: tiers 1-2 already failed earlier; continuing with tier 3")
    elif rcb("tier2", True):
        res["tier"] = 2
        keys = speed_keys(d.get("drive", ""), sdftool_names())
        speed = rc_("tier2_speed", "0=8")
        config.log(f"Tier 2: retrying title {tid} once at capped drive speed ({speed})")
        b = rip_once(f"disc:{index}", tid, rip_dir, minlength, "tier2", {k: speed for k in keys}, tinfo)
        res["errors"] += b["errors"]
        if b["partial"]: partials.append(b["partial"])
        if b["clean"]: return finish(b, 2, "clean", note="needed the slower drive speed")
        config.log(f"Tier 2 failed for title {tid}: {_fail_note(b)}")

    # Slow tiers can wait for the night: stop here and let the disc be tried again in the overnight window.
    if (rcb("tier3", True) or rcb("tier4", True)) and rcb("slow_tiers_overnight", False) and not config.overnight_now():
        res.update(status="deferred", why="the slow recovery tiers wait for the overnight window")
        config.log(f"title {tid}: deferring tiers 3-4 until {rc_('overnight_start', '00:30')}")
        return res

    # Tier 3: disc image with ddrescue
    if rcb("tier3", True):
        res["tier"] = 3
        if "image" not in ctx:
            bluray = disc_is_bluray()
            outdir = os.path.join(config.path("general", "staging_dir"), "recovery", detect.safe_fs(label))
            ctx["image"] = rescue_disc(device, index, outdir, label, bluray)
            ctx["outdir"] = outdir
        img = ctx["image"]
        if not img or not img.get("ok"):
            res["notes"].append("Tier 3 skipped: " + (img or {}).get("why", "no image"))
            config.log(res["notes"][-1])
        else:
            if img.get("why"): res["notes"].append("Tier 3 note: " + img["why"])
            try:
                with image_source(img["iso"], img.get("discatt"), ctx["outdir"]) as source:
                    e = extract_from_image(source, tinfo, rip_dir, minlength, "tier3")
                    res["errors"] += e["errors"]
                    if e["partial"]: partials.append(e["partial"])
                    if e["clean"]:
                        bad = img.get("bad_bytes") or 0
                        return finish(e, 3, "recovered", recovered=True, flag=bad > 0,
                                      note=f"extracted from a ddrescue image ({bad} bytes unreadable)")
                    config.log(f"Tier 3 extraction failed for title {tid}: {e.get('why') or _fail_note(e)}")
                    res["notes"].append("Tier 3 extraction failed: " + (e.get("why") or _fail_note(e)))
                    hint = iso_help(source, img.get("discatt"), ctx["outdir"])
                    if hint: res["notes"].append(hint); config.log(hint)
                    # Tier 4a while the image is still mounted
                    if rcb("tier4", True):
                        res["tier"] = 4
                        g = extract_from_image(source, tinfo, rip_dir, minlength, "tier4", {"io_IgnoreReadErrors": "1"})
                        res["errors"] += g["errors"]
                        for x in (g["file"], g["partial"]):
                            if x: partials.append(x)
            except Exception as ex:
                res["notes"].append(f"Tier 3 error: {ex}"); config.log(res["notes"][-1])

    # Tier 4: ignore errors and stitch
    if rcb("tier4", True):
        res["tier"] = 4
        if not partials or not any(os.path.exists(p) for p in partials):
            config.log(f"Tier 4: MakeMKV with read errors ignored, title {tid}")
            g = rip_once(f"disc:{index}", tid, rip_dir, minlength, "tier4", {"io_IgnoreReadErrors": "1"}, tinfo)
            res["errors"] += g["errors"]
            for x in (g["file"], g["partial"]):
                if x: partials.append(x)
        partials = [p for p in partials if p and os.path.exists(p)]
        if partials:
            best = max(partials, key=os.path.getsize)
            expected = tinfo.get("secs", 0)
            out_dir = os.path.join(rip_dir, f"_stitch-t{tid}")
            fixed, cov, note = ffmpeg_salvage(best, out_dir, expected, f"{detect.safe_fs(label)}_t{int(tid):02d}-salvaged")
            if fixed:
                pct = (100.0 * cov / expected) if expected else 0
                res["notes"].append(f"Tier 4: {note}; {cov/60:.1f} of {expected/60:.1f} min kept ({pct:.0f}%)")
                return finish(fixed, 4, "salvaged", recovered=True, flag=True)
    res["why"] = "; ".join(res["notes"]) or summarize_errors(res["errors"])
    res["status"] = "failed"
    return res

def defer_disc(done, name, what, titles=(), failed_titles=(), failed=()):
    """Some titles need tiers 3-4, which are set to run overnight: keep the disc in and come back then.
    The entry lists the titles to finish: the deferred ones (slow_only: tiers 1-2 already failed, so the overnight
    run starts them at tier 3) and any that failed for another reason, which are tried again from tier 1. Titles
    already saved are not touched again."""
    also = f" {len(failed)} other title(s) failed and will be tried again then too." if failed else " Everything else is done."
    notify.notify("Damaged disc: finishing tonight",
                  f"{name}: {', '.join(what)} need the slow recovery tiers, which are set to run overnight "
                  f"(from {rc_('overnight_start', '00:30')}). Leave the disc in the drive.{also}",
                  chime=False)
    extra = {"titles": sorted(set(titles) | set(failed_titles)), "slow_only": sorted(set(titles)), "name": name}
    if failed: extra["failed"] = list(failed)
    return done("deferred-recovery", extra=extra)

def recovery_alert(disc_name, r):
    """Targeted notification for anything that needed Tier 3/4 or that failed outright."""
    if r["status"] == "failed" and r.get("not_read_error"):
        notify.notify("Rip failed", f"{disc_name}: title {r['tid']} didn't rip ({r.get('why') or 'see the log'}), but "
                      "it doesn't look like a damaged disc: MakeMKV reported no read errors. The disc was ejected. "
                      "Check MakeMKV (its key) and the drive in the log, then put the disc back in to try again.")
    elif r["status"] == "failed":
        notify.notify("Rip failed after all recovery tiers",
               f"{disc_name}: title {r['tid']} could not be read ({summarize_errors(r['errors'])}). "
               f"Tried tiers 1-{r['tier']}. Clean the disc, put it back in, and choose Rip again.", actions=["rip_again"])
    elif r["tier"] >= 3:
        kind = "salvaged with errors ignored" if r["status"] == "salvaged" else "recovered from a disc image"
        notify.notify("Disc needs a spot-check",
               f"{disc_name}: title {r['tid']} {kind} (tier {r['tier']}; {summarize_errors(r['errors'])}). "
               f"Saved under {config.c('nas','review_subdir')}/recovered. Skim it for glitches and audio sync, mostly near the damaged spot.")

def recovery_cleanup(ctx, disc_name):
    """After the disc is done: delete the ddrescue image if it is complete, keep image + map if bad sectors remain."""
    img = ctx.get("image")
    if not img or not os.path.exists(img.get("iso", "")): return
    results = ctx.get("results") or []
    all_clean = bool(results) and not ctx.get("error") and all(
        r.get("status") == "clean" and r.get("tier", 1) <= 2 for r in results)
    if (img.get("bad_bytes") or 0) == 0 and config.cb("general", "cleanup_staging", True) and all_clean:
        for k in ("iso", "map", "discatt"):
            p = img.get(k)
            if p and os.path.exists(p):
                try: os.remove(p)
                except OSError: pass
        config.log("recovery image removed (no unreadable sectors remained and every title ripped cleanly)")
    else:
        why = f"{img.get('bad_bytes')} bytes unreadable"
        if not all_clean:
            why += "; not every title ripped cleanly: " + (", ".join(
                f"title {r.get('tid')} {r.get('status')} (tier {r.get('tier')})" for r in results) or "no result recorded")
            if ctx.get("error"): why += "; error during rip"
        config.log(f"recovery image kept for inspection: {img['iso']} and {img['map']} ({why})")
