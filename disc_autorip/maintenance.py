"""Quiet-time maintenance: checksums for every library file, periodic integrity checks, optional compression.

The background job starts `autorip.py --maintenance` in its own process when the drive is idle and the clock is
inside the maintenance window ([maintenance] start-end). It works through, in order:
  1. checksums still missing (files whose copy was resumed, or that were added before this feature),
  2. the compression queue ([compress]),
  3. re-checking older files against their checksums ([integrity]),
and stops when the window ends or a disc is inserted. Files are only ever replaced by a compressed version after
that version has been checked: same length, video and audio present, smaller, and copied back verified.
"""
import fcntl, hashlib, json, os, subprocess, sys, time
from . import config, drive, library, notify

INTEGRITY = os.path.join(config.STATE_DIR, "integrity.json")
QUEUE = os.path.join(config.STATE_DIR, "compress_queue.json")
LOCK = os.path.join(config.STATE_DIR, "maintenance.lock")

def _load(p, default):
    try: return config.read_json(p)
    except Exception: return default

def window_open():
    return config.in_window(config.c("maintenance", "start") or "01:00", config.c("maintenance", "end") or "06:00")

def after_copy(dest):
    """Every verified copy into the library: keep its checksum (computed during the copy) and queue compression."""
    config.log(f"in library: {dest}")
    if config.cb("integrity", "enabled", True):
        rec = _load(INTEGRITY, {})
        digest = library.COPY_DIGESTS.pop(dest, None)
        try: size = os.path.getsize(dest)
        except OSError: size = None
        rec[dest] = {"sha256": digest, "size": size, "added": int(time.time()), "checked": int(time.time()) if digest else 0}
        config.save_json_atomic(INTEGRITY, rec)
    if config.cb("compress", "enabled", False):
        try: big = os.path.getsize(dest) >= float(config.c("compress", "min_size_gb") or 8) * 2**30
        except OSError: big = False
        if big:
            q = _load(QUEUE, [])
            if dest not in q: q.append(dest); config.save_json_atomic(QUEUE, q)

def maybe_start():
    """Called by the background job when the drive is idle: start maintenance in its own process if there is work
    and the window is open. A new session keeps it alive after the trigger exits."""
    if not (config.cb("integrity", "enabled", True) or config.cb("compress", "enabled", False)): return
    if not window_open() or config.DRY: return
    try:
        with open(LOCK, "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB); fcntl.flock(f, fcntl.LOCK_UN)
    except OSError:
        return                                   # already running
    from . import setup
    os.makedirs(config.LOGS_DIR, exist_ok=True)
    with open(os.path.join(config.LOGS_DIR, "maintenance.log"), "a") as out:   # the child keeps its own copy
        subprocess.Popen(setup.launcher() + ["--maintenance"], stdout=out, stderr=out, stdin=subprocess.DEVNULL,
                         start_new_session=True)
    config.log("maintenance started")

def _should_stop():
    return not window_open() or drive.disc_present_quick()

def sha256_file(p, stop=None):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while True:
            b = f.read(8 << 20)
            if not b: break
            h.update(b)
            if stop and stop(): return None
    return h.hexdigest()

def fill_missing_checksums(rec, budget):
    done = 0
    for p, r in list(rec.items()):
        if r.get("sha256") or done >= budget or _should_stop(): continue
        if not os.path.exists(p): rec.pop(p); continue
        d = sha256_file(p, _should_stop)
        if d is None: break
        r.update(sha256=d, size=os.path.getsize(p), checked=int(time.time())); done += r["size"]
        config.save_json_atomic(INTEGRITY, rec)
    return done

def verify(rec, budget):
    """Re-hash the files checked longest ago (older than verify_every_days), up to `budget` bytes this run."""
    every = float(config.c("integrity", "verify_every_days") or 30) * 86400
    due = sorted((r.get("checked", 0), p) for p, r in rec.items() if r.get("sha256") and time.time() - r.get("checked", 0) > every)
    done, bad = 0, []
    for _, p in due:
        if done >= budget or _should_stop(): break
        if not os.path.exists(p):
            config.log(f"integrity: {p} is gone (moved or deleted); forgetting it"); rec.pop(p, None); continue
        d = sha256_file(p, _should_stop)
        if d is None: break
        done += os.path.getsize(p)
        if d != rec[p]["sha256"]:
            bad.append(p); config.log(f"integrity: CHECKSUM MISMATCH {p}")
        else:
            rec[p]["checked"] = int(time.time())
        config.save_json_atomic(INTEGRITY, rec)
    if bad:
        notify.notify("A library file has changed", f"{len(bad)} file(s) no longer match the checksum taken when they were "
                      f"ripped, for example {os.path.basename(bad[0])}. The copy may be damaged; rip the disc again "
                      "if you still have it.", actions=["show"], context={"path": bad[0]})
    return done

def media_info(p):
    """(duration seconds, has video, has audio) from ffprobe."""
    r = subprocess.run([config.find_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration:stream=codec_type",
                        "-of", "json", p], capture_output=True, text=True, timeout=300)
    j = json.loads(r.stdout or "{}")
    kinds = [s.get("codec_type") for s in j.get("streams", [])]
    return float(j.get("format", {}).get("duration") or 0), "video" in kinds, "audio" in kinds

def encoder_args():
    q = config.c("compress", "quality") or "60"
    if sys.platform == "darwin":
        return ["-c:v", "hevc_videotoolbox", "-q:v", q, "-tag:v", "hvc1"]      # Apple's hardware HEVC encoder
    return ["-c:v", "libx265", "-crf", config.c("compress", "crf") or "22", "-preset", "medium", "-tag:v", "hvc1"]

def compress_one(path):
    """Re-encode one library file. Returns 'replaced', 'kept' (new one wasn't better or failed checks) or 'stopped'."""
    if not os.path.exists(path): return "kept"
    work = os.path.join(config.path("general", "staging_dir"), "compress"); os.makedirs(work, exist_ok=True)
    out = os.path.join(work, "compressing-" + os.path.basename(path))
    cmd = [config.find_tool("ffmpeg"), "-nostdin", "-y", "-v", "error", "-i", path, "-map", "0", "-c", "copy"] + encoder_args() + [out]
    config.log(f"compress: {path}")
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    except OSError as e:                     # ffmpeg missing or not runnable: nothing was changed
        config.log(f"compress: kept the original {path}: can't run ffmpeg: {e}")
        return "kept"
    while p.poll() is None:
        time.sleep(10)
        if _should_stop():
            p.terminate(); p.wait(); p.stderr.close()
            if os.path.exists(out): os.remove(out)
            config.log("compress: stopped (window closed or a disc was inserted); will resume later"); return "stopped"
    err = p.stderr.read(); p.stderr.close()
    try:
        if p.returncode != 0: raise RuntimeError(f"ffmpeg exit {p.returncode}: {err.strip()[-200:]}")
        d0, _, _ = media_info(path); d1, v, a = media_info(out)
        if not (v and a): raise RuntimeError("the new file is missing video or audio")
        if abs(d1 - d0) > max(2.0, d0 * 0.002): raise RuntimeError(f"length differs ({d0:.0f}s vs {d1:.0f}s)")
        old, new = os.path.getsize(path), os.path.getsize(out)
        if new >= old * 0.95: raise RuntimeError(f"not meaningfully smaller ({new / 2**30:.1f} vs {old / 2**30:.1f} GB)")
        tmp_dest = path + ".compressed.mkv"
        if os.path.exists(tmp_dest): os.remove(tmp_dest)
        res = library._copy_to_nas_inner(out, tmp_dest)       # verified copy back next to the original
        if res != "ok": raise RuntimeError(f"copy back: {res}")
        os.replace(tmp_dest, path)                            # the original goes only now, after every check passed
        digest = library.COPY_DIGESTS.pop(tmp_dest, None)
        rec = _load(INTEGRITY, {})
        rec[path] = {"sha256": digest, "size": new, "added": rec.get(path, {}).get("added", int(time.time())),
                     "checked": int(time.time()) if digest else 0, "compressed": True}
        config.save_json_atomic(INTEGRITY, rec)
        config.log(f"compress: replaced {path} ({old / 2**30:.1f} -> {new / 2**30:.1f} GB)")
        return "replaced"
    except Exception as e:
        config.log(f"compress: kept the original {path}: {e}")
        return "kept"
    finally:
        if os.path.exists(out): os.remove(out)

def run():
    """--maintenance: one pass, inside the window, never alongside a rip."""
    os.makedirs(config.STATE_DIR, exist_ok=True)
    with open(LOCK, "a") as lockf:               # held for the whole pass
        try: fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError: print("maintenance is already running"); return 0
        return _run_locked()

def _run_locked():
    if not window_open(): print("outside the maintenance window"); return 0
    if not (library.mount_nas() and library.nas_ready(library.lib_root(), alert=False)):
        config.log("maintenance: library not reachable"); return 1
    budget = float(config.c("integrity", "per_run_gb") or 200) * 2**30
    rec = _load(INTEGRITY, {})
    if config.cb("integrity", "enabled", True): budget -= fill_missing_checksums(rec, budget)
    if config.cb("compress", "enabled", False) and os.path.exists(config.find_tool("ffmpeg")):
        while not _should_stop():
            q = _load(QUEUE, [])
            if not q: break
            current = q[0]
            if compress_one(current) == "stopped": break
            config.save_json_atomic(QUEUE, [x for x in _load(QUEUE, []) if x != current])
    if config.cb("integrity", "enabled", True) and budget > 0 and not _should_stop():
        verify(_load(INTEGRITY, {}), budget)
    config.log("maintenance pass finished")
    return 0
