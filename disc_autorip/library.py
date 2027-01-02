"""The library (SMB share or folder): mounting, hang protection, verified copies, review cleanup."""
import datetime, errno, hashlib, os, re, shutil, subprocess, sys, threading, time
import urllib.parse, urllib.request
from . import config, detect, history, host, maintenance, mediaservers, notify, progress

# ---------------- NAS ----------------
def lib_mode():
    """'smb' = mount an SMB share (needs server/share/user); 'folder' = library_folder is any local or external folder."""
    m = config.c("nas", "type").lower()
    if m in ("smb", "folder"): return m
    return "smb" if config.c("nas", "server") else "folder"

def lib_word():
    return "NAS" if lib_mode() == "smb" else "library folder"

def lib_root():
    """Top folder of the library: the chosen folder in 'folder' mode, the link to the mounted share in 'smb' mode."""
    if lib_mode() == "folder":
        return config.path("nas", "library_folder") or config.path("nas", "mount_point")
    return config.path("nas", "mount_point") or os.path.join(config.DATA, "nas")

def lib_configured():
    if lib_mode() == "folder": return bool(lib_root())
    return bool(config.c("nas", "share") and config.c("nas", "server"))

def nas_movies_dir():
    sub = config.c("nas", "movies_subdir")
    return os.path.join(lib_root(), sub) if lib_configured() and sub else ""

def nas_tv_dir():
    sub = config.c("nas", "tv_subdir")
    return os.path.join(lib_root(), sub) if lib_configured() and sub else ""

def nas_review_dir():
    """Review/recovered rips go to <library>/<movies_subdir>/_autorip-review.
    The library scanner skips _autorip-review, so a review rip is never mistaken for a library title."""
    base = nas_movies_dir() or lib_root()
    return os.path.join(base, config.c("nas", "review_subdir", "_autorip-review"))

def nas_volume():
    """Real mountpoint of //user@server/share, read from 'mount' (no stat of the share, so a wedged mount cannot
    hang us). macOS names it /Volumes/<share>-1 when an old, stuck /Volumes/<share> is still around."""
    share, server = config.c("nas", "share"), config.c("nas", "server")
    if host.LINUX: return host.gvfs_volume(server, share)
    try:
        out = subprocess.run(["mount"], capture_output=True, text=True, timeout=15).stdout
    except Exception:
        return ""
    pat = re.compile(r"^//(?:[^@/ ]+@)?" + re.escape(server) + "/" + re.escape(share) + r" on (.+?) \(smbfs", re.I | re.M)
    found = pat.findall(out)
    return found[-1] if found else ""

def _link_nas(mp, vol):
    if os.path.islink(mp):
        if os.readlink(mp) == vol: return True
        os.remove(mp)   # a link, not data
    elif os.path.lexists(mp):
        config.log("mount_point exists as a real folder, not the NAS mount; refusing to write there"); return False
    os.symlink(vol, mp)
    return True

def mount_nas():
    mp, share, user, server = config.path("nas", "mount_point") or os.path.join(config.DATA, "nas"), config.c("nas", "share"), config.c("nas", "user"), config.c("nas", "server")
    if lib_mode() == "folder":
        # A local or external folder: nothing to mount, it only has to be there (an unplugged drive is "down").
        root = lib_root()
        if root and os.path.isdir(root) and host.CONTAINER and not host.on_a_mount(root):
            config.log(f"library folder {root} isn't mounted into the container; keeping rips in staging"); return False
        if root and os.path.isdir(root): return True
        config.log(f"library folder not available: {root or '(not set)'}"); return False
    if not share or not user:
        config.log("NAS share/user not configured"); return False
    # 1) Use a Finder/NetAuth mount if one already exists (any /Volumes/<share>[-N])
    vol = nas_volume()
    if vol: return _link_nas(mp, vol)
    if host.LINUX:   # GVfs, as the file manager does it; the password comes from the keyring
        pw = config.keychain("", user, internet=True, server=server)
        ok, msg = host.gvfs_mount(server, share, user, pw)
        vol = nas_volume()
        if ok and vol: return _link_nas(mp, vol)
        config.log(f"NAS mount failed: {msg}"); return False
    # 2) Ask macOS's NetAuth agent to mount, the same path Finder uses, so it picks up the SMB
    #    password saved in the login keychain (by Finder's "Remember this password" or the settings
    #    screen). No password on the command line.
    env = dict(os.environ, TMPDIR="/Volumes")
    try:
        r = subprocess.run(["osascript", "-e",
             f'mount volume "smb://{urllib.parse.quote(user)}@{server}/{urllib.parse.quote(share)}"'],
             capture_output=True, text=True, timeout=60, env=env)
    except subprocess.TimeoutExpired:
        config.log("NAS mount via NetAuth timed out (keychain prompt?)"); return False
    vol = nas_volume()
    if r.returncode == 0 and vol: return _link_nas(mp, vol)
    config.log(f"NAS mount failed: {r.stderr.strip()[:200]}")
    return False

# ---- SMB hang protection (added 2026-12-11 after a wedged /Volumes/personal_folder blocked a Disc 4 copy) ----
# A hung macOS SMB call sits in the kernel and Python cannot interrupt it. So: (1) every NAS operation is
# preceded by a probe run in a SUBPROCESS with a timeout; (2) a failed probe gets one forced unmount + remount;
# (3) a copy that makes no progress for NAS_STALL_SECS is abandoned by a watchdog thread that alerts via HA,
# records the disc as 'nas-stalled' (so the LaunchAgent does not re-rip it), keeps staging, and does NOT eject.
NAS_PROBE_TIMEOUT = 15
NAS_STALL_SECS = 180
CURRENT_FP = None
_NAS_ALERTED = False
_PROGRESS = {"t": time.time(), "on": False, "what": ""}
_PROBE_CODE = "import os,sys; p=sys.argv[1]; os.makedirs(p, exist_ok=True); os.listdir(p); print('probe-ok')"

def _run_abandon(args, timeout):
    """Run a command; on timeout kill it and walk away (never wait on a child stuck in the SMB kernel)."""
    try:
        p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except Exception as e:
        return False, repr(e)
    try:
        out, err = p.communicate(timeout=timeout)
        return p.returncode == 0, (out or "") + (err or "")
    except subprocess.TimeoutExpired:
        try: p.kill()
        except Exception: pass
        return False, "timeout"

def nas_probe(parent, timeout=None):
    """True if listing and creating the folder 'parent' on the NAS both return within the timeout."""
    ok, out = _run_abandon([sys.executable, "-c", _PROBE_CODE, parent], timeout or NAS_PROBE_TIMEOUT)
    if not ok: config.log(f"NAS probe failed for {parent}: {out.strip()[:160]}")
    return ok and "probe-ok" in out

def nas_ready(parent, alert=True):
    """Probe the NAS; on failure do one forced unmount + remount and probe again; on a second failure alert via HA."""
    global _NAS_ALERTED
    if nas_probe(parent): return True
    vol = nas_volume() if lib_mode() == "smb" else ""
    config.log(f"NAS probe failed; forcing unmount of {vol or '(not listed)'} and remounting once")
    if vol:
        _run_abandon(["gio", "mount", "-u", vol] if host.LINUX else ["diskutil", "unmount", "force", vol], 30)
    try: mounted = mount_nas()
    except Exception as e:
        config.log(f"remount raised {e!r}"); mounted = False
    if mounted and nas_probe(parent): 
        config.log("NAS probe OK after remount"); return True
    config.log("NAS still not responding after remount")
    if alert and not _NAS_ALERTED:
        _NAS_ALERTED = True
        notify.notify(f"{lib_word()} stalled", f"The {lib_word()} is not responding (list/create timed out, remount failed). "
               "Ripped files are kept in the staging folder; the disc was NOT ejected.")
    return False

def nas_progress():
    _PROGRESS["t"] = time.time()

def _nas_watchdog_loop():
    while _PROGRESS["on"]:
        time.sleep(5)
        if _PROGRESS["on"] and time.time() - _PROGRESS["t"] > NAS_STALL_SECS:
            what = _PROGRESS["what"]
            config.log(f"WATCHDOG: no NAS copy progress for {NAS_STALL_SECS}s on {what}; staging kept, disc not ejected, exiting")
            try:
                if CURRENT_FP:   # read again under the lock, so a re-queue made meanwhile isn't lost
                    config.record_result(CURRENT_FP, {"when": datetime.datetime.now().isoformat(timespec="seconds"),
                                                      "result": "nas-stalled"})
            except Exception as e:
                config.log(f"watchdog could not record state: {e!r}")
            try:
                notify.notify(f"{lib_word()} stalled", f"Copying {what} to the {lib_word()} made no progress for {NAS_STALL_SECS // 60} min. "
                       "Staging files are kept and the disc was NOT ejected. Needs a look.")
            except Exception as e:
                config.log(f"watchdog notify failed: {e!r}")
            os._exit(75)

class nas_watchdog:
    def __init__(self, what): self.what = what
    def __enter__(self):
        _PROGRESS.update(t=time.time(), on=True, what=self.what)
        threading.Thread(target=_nas_watchdog_loop, daemon=True).start()
    def __exit__(self, *a):
        _PROGRESS["on"] = False

def free_bytes(p):
    return shutil.disk_usage(p).free

def title_folder(lib, folder, depth=3):
    """An existing folder named folder (any case) under lib, up to depth levels down, such as a film's folder under
    a genre folder ("Movies/Action & Adventure/The Lord of the Rings - The Fellowship of the Ring (2001)"): a new rip
    of that film goes there, not into a new top-level folder of the same name. None when there's none, or more
    than one (then it can't be told which)."""
    want, hits = folder.lower(), []
    base = lib.rstrip(os.sep).count(os.sep)
    try:
        for root, dirs, _ in os.walk(lib):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in detect.IGNORE_DIRS]
            hits += [os.path.join(root, d) for d in dirs if d.lower() == want]
            if root.count(os.sep) - base >= depth - 1: dirs[:] = []
    except OSError:
        return None
    return hits[0] if len(hits) == 1 else None

def free_bytes_quick(p, timeout=15):
    """free_bytes() in a separate process that is abandoned after timeout seconds, for checks made while idle (a
    library share that dropped can hang a plain stat). None when it can't be told."""
    ok, out = _run_abandon([sys.executable, "-c", "import shutil, sys; print(shutil.disk_usage(sys.argv[1]).free)", p],
                           timeout)
    try: return int(out.strip().splitlines()[-1]) if ok else None
    except (ValueError, IndexError): return None

# ---------------- main flow ----------------
COPY_RETRIES = 6
COPY_RETRY_SLEEP = 20
# macOS smbfs reports EBADF (and sometimes EINVAL/ENOTSUP) from close()/fsync() on a file whose data was
# written completely. Seen on every file of a 7-episode TV disc: each .partial reached full size, then
# the close at the end of shutil.copyfile raised [Errno 9] and the copy was reported as failed.
# These errors are ignored ONLY on close/fsync; the size check and the content spot-check below decide.
_SMB_IGNORABLE = {errno.EBADF, errno.EINVAL, errno.ENOTSUP, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP)}

def _smb_close(fd):
    try:
        os.close(fd)
    except OSError as e:
        if e.errno not in _SMB_IGNORABLE: raise

def _smb_sync(fd):
    try:
        os.fsync(fd)
    except OSError as e:
        if e.errno not in _SMB_IGNORABLE: raise

def _read_blocks(path_, offsets, n):
    fd = os.open(path_, os.O_RDONLY)
    try:
        out = []
        for off in offsets:
            os.lseek(fd, off, os.SEEK_SET)
            buf = b""
            while len(buf) < n:
                chunk = os.read(fd, n - len(buf))
                if not chunk: break
                buf += chunk
            out.append(buf)
        return out
    finally:
        _smb_close(fd)

COPY_DIGESTS = {}   # "<dest>.partial" -> sha256 of what was written, for the integrity records

def _copy_bytes(src, part):
    """Copy src to part, RESUMING from whatever is already in part (an SMB hiccup mid-copy no longer restarts
    a 6 GB file). Plain read/write loop (no fcopyfile). Raises OSError on real I/O trouble."""
    total = os.path.getsize(src)
    have = os.path.getsize(part) if os.path.exists(part) else 0
    if have > total:
        os.remove(part); have = 0
    if have == total:
        return                      # already fully written (e.g. only the final close failed last time)
    fi = os.open(src, os.O_RDONLY)
    try:
        fo = os.open(part, os.O_WRONLY | os.O_CREAT | (0 if have else os.O_TRUNC), 0o644)
        try:
            os.lseek(fi, have, os.SEEK_SET)
            if have: os.lseek(fo, have, os.SEEK_SET)
            done_ = have
            h = hashlib.sha256() if not have else None    # a resumed copy is hashed later by the maintenance job
            while True:
                buf = os.read(fi, 8 << 20)
                if not buf: break
                if h: h.update(buf)
                view = memoryview(buf)
                while view:
                    w = os.write(fo, view); view = view[w:]; done_ += w
                    nas_progress()
                progress.progress(pct=100.0 * done_ / total if total else None)
            _smb_sync(fo)
            if h: COPY_DIGESTS[part] = h.hexdigest()
        finally:
            _smb_close(fo)
    finally:
        _smb_close(fi)

def _tail_matches(src, part, n=4 << 20):
    """Content spot-check on top of the size check: first and last n bytes and one middle block."""
    size = os.path.getsize(src)
    offs = (0, max(0, size // 2 - n // 2), max(0, size - n))
    return _read_blocks(src, offs, n) == _read_blocks(part, offs, n)

def _copy_to_nas_inner(src, dest):
    """Copy src -> dest via dest.partial (resuming after SMB errors, up to COPY_RETRIES times), verify size and a
    content spot-check, rename. Returns 'ok'|'exists'|'failed'|'mismatch'.
    Never deletes src. Never overwrites an existing dest."""
    if os.path.exists(dest):
        config.log(f"destination already exists, not overwriting: {dest}"); return "exists"
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    last = None
    for attempt in range(1, COPY_RETRIES + 1):
        try:
            _copy_bytes(src, dest + ".partial"); last = None; break
        except Exception as e:
            last = e
            config.log(f"copy attempt {attempt}/{COPY_RETRIES} hit {e!r} on {os.path.basename(dest)}; resuming from the NAS partial")
            nas_progress()
            if attempt < COPY_RETRIES:
                time.sleep(COPY_RETRY_SLEEP)
                try: mount_nas()
                except Exception: pass
    if last is not None:
        # the data may still be complete even though the call errored: let the checks below decide
        try: complete = os.path.getsize(dest + ".partial") == os.path.getsize(src)
        except OSError: complete = False
        ignorable = isinstance(last, OSError) and last.errno in _SMB_IGNORABLE
        if not complete or not ignorable:
            config.log(f"copy failed {src} -> {dest}: {last}"); return "failed"
        config.log(f"copy reported {last!r} but the NAS partial is complete; verifying it")
    if not os.path.exists(dest + ".partial"):
        return _check_moved(src, dest)
    if os.path.getsize(dest + ".partial") != os.path.getsize(src):
        config.log(f"size mismatch after copy: {src} ({os.path.getsize(src)}) vs NAS partial ({os.path.getsize(dest + '.partial')})")
        return "mismatch"
    try:
        same = _tail_matches(src, dest + ".partial")
    except OSError as e:
        config.log(f"content spot-check could not read the files: {e!r}; treating as mismatch, staging kept"); return "mismatch"
    if not same:
        config.log(f"content spot-check failed after copy: {dest}.partial differs from {src}"); return "mismatch"
    os.rename(dest + ".partial", dest)
    if dest + ".partial" in COPY_DIGESTS: COPY_DIGESTS[dest] = COPY_DIGESTS.pop(dest + ".partial")
    config.log(f"copied OK {os.path.getsize(dest)} bytes -> {dest}")
    return "ok"

MOVED = {}   # dest -> where its copy was found after someone moved it during the copy (copy_to_nas)

def find_moved(dest, depth=3):
    """dest's copy (or its .partial), moved while it was copied: the same file name elsewhere under the library
    folder dest is in, up to depth levels down (2027-01-01: the top-level folder was moved under "Action &
    Adventure" mid-copy). Returns (path, is_partial), or (None, False) when it isn't found or more than one is."""
    top = nas_movies_dir() or ""
    if not top or not os.path.realpath(dest).startswith(os.path.realpath(top) + os.sep):
        top = os.path.dirname(os.path.dirname(dest))
    names = {os.path.basename(dest): False, os.path.basename(dest) + ".partial": True}
    hits, base = [], top.rstrip(os.sep).count(os.sep)
    try:
        for root, dirs, files in os.walk(top):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            hits += [(os.path.join(root, f), names[f]) for f in files if f in names]
            if root.count(os.sep) - base >= depth: dirs[:] = []
    except OSError:
        return None, False
    return hits[0] if len(hits) == 1 else (None, False)

def _check_moved(src, dest):
    """The NAS partial went missing at the final check: someone moved it. Finish the copy where it is now if it's
    complete and matches; otherwise 'failed' with a clear log line (never an unhandled crash)."""
    found, partial = find_moved(dest)
    if not found:
        config.log(f"{dest}.partial disappeared during the copy and wasn't found elsewhere in the library; "
                   "staging copy kept")
        return "failed"
    try:
        complete = os.path.getsize(found) == os.path.getsize(src) and _tail_matches(src, found)
    except OSError as e:
        config.log(f"copy moved to {found} but it can't be read ({e!r}); staging copy kept"); return "failed"
    if not complete:
        config.log(f"copy moved to {found} mid-copy and isn't complete there; staging copy kept"); return "mismatch"
    final = found[:-len(".partial")] if partial else found
    if partial:
        if os.path.exists(final):
            config.log(f"copy moved to {found}, but {final} exists already; staging copy kept"); return "exists"
        os.rename(found, final)
    config.log(f"the copy was moved during the copy; it's complete and checked at {final}")
    MOVED[dest] = final
    return "ok"

REVIEW_WRITTEN = []   # review-folder files this run created (kept in processed.json for later cleanup)

def in_review_dir(p):
    rd = nas_review_dir()
    if not rd: return False
    rd = os.path.realpath(rd); p = os.path.realpath(p)
    return p.startswith(rd + os.sep)

def copy_to_nas(src, dest):
    """Pre-flight probe (subprocess + timeout, one remount retry) and a no-progress watchdog around the copy.
    Returns 'ok'|'exists'|'failed'|'mismatch'|'nas-stalled'."""
    progress.progress(stage=f"Copying to the {lib_word()}", tier=None, title=os.path.basename(dest))
    if not nas_ready(os.path.dirname(dest)): return "nas-stalled"
    with nas_watchdog(os.path.basename(dest)):
        try:
            res = _copy_to_nas_inner(src, dest)
        except OSError as e:    # a file moved or removed under us: a failed copy (staging kept), not a crash
            config.log(f"copy to {dest} stopped: {e!r}; staging copy kept"); res = "failed"
    dest = MOVED.get(dest, dest)
    if res == "ok" and in_review_dir(dest): REVIEW_WRITTEN.append(dest)
    if res == "ok": history.file(dest)
    return res

PENDING_CLEANUP = os.path.join(config.STATE_DIR, "pending_cleanup.json")

def cleanup_old_review_copies(fp):
    """After a re-queued disc lands in the library, delete the review copies its earlier run left behind (the
    settings screen queues them when you name the disc). Only files inside the review folder are touched, and
    empty folders they leave are removed. Returns how many files were deleted."""
    try: pend = config.read_json(PENDING_CLEANUP)
    except Exception: return 0
    files = pend.pop(fp, None)
    if not files: return 0
    n = 0; rd = os.path.realpath(nas_review_dir() or "/nonexistent")
    fresh = {os.path.realpath(x) for x in REVIEW_WRITTEN}
    for f in files:
        if not in_review_dir(f) or not os.path.isfile(f) or os.path.realpath(f) in fresh: continue
        try:
            os.remove(f); n += 1; config.log(f"removed old review copy: {f}")
            parent = os.path.dirname(os.path.realpath(f))
            while parent.startswith(rd + os.sep) and not os.listdir(parent):
                os.rmdir(parent); parent = os.path.dirname(parent)
        except OSError as e:
            config.log(f"could not remove old review copy {f}: {e}")
    config.save_json_atomic(PENDING_CLEANUP, pend)
    return n

def drop_staging(src):
    """Delete a staging file only after its NAS copy passed the size check."""
    if config.cb("general", "cleanup_staging", True):
        try: os.remove(src); config.log(f"staging copy removed: {src}")
        except OSError as e: config.log(f"could not remove staging copy {src}: {e}")

def refresh_jellyfin():
    if detect.jellyfin_enabled() and config.cb("jellyfin", "refresh_library_after_rip"):
        try: detect.jf("POST", "/Library/Refresh")
        except Exception as e: config.log(f"jellyfin refresh failed: {e}")

def after_copy(dest):
    """Called after every verified copy into the library (checksums for integrity checks, compression queue)."""
    maintenance.after_copy(dest)

def refresh_media_servers():
    """Ask Jellyfin, Plex, Emby and Kodi (whichever are set up) to look for the new files."""
    refresh_jellyfin()
    mediaservers.refresh_others()
