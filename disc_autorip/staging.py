"""Clear leftover staging copies after a verified transfer to the library.

`autorip.py --clear-staged-copies` (and the settings screen / Home Assistant button) remove a staged
rip only when its permanent destination exists on the library and matches by exact byte size and
SHA-256. Recovery images, in-progress rips, and anything outside the staging folder are never touched.
"""
import json, os
from . import config, history, library, maintenance

PROTECTED_TOP = ("recovery",)          # staging/recovery/ holds ISOs and backups; never enter it
SKIP_TOP = ("compress", "archive")     # overnight compression and full-disc backups, not leftover rips
TEMP_PREFIXES = ("_try-", "_stitch-")  # MakeMKV / salvage scratch folders for a title still being ripped

def staging_root():
    return config.path("general", "staging_dir")

def _realpath(p):
    try: return os.path.realpath(p)
    except OSError: return os.path.abspath(p)

def _inside(path, root):
    """True if path resolves inside root (root itself counts)."""
    root = _realpath(root)
    path = _realpath(path)
    return path == root or path.startswith(root + os.sep)

def _library_ready():
    """True if the library folder or share is mounted and answering."""
    try:
        if not library.lib_configured(): return False
        if not library.mount_nas(): return False
        root = library.lib_root()
        if not root or not os.path.isdir(root): return False
        return library.nas_ready(root, alert=False)
    except Exception as e:
        config.log(f"clear staged copies: library check failed: {e}")
        return False

def _load_integrity():
    try: return config.read_json(maintenance.INTEGRITY)
    except Exception: return {}

def _history_dests():
    out = []
    try:
        lines = config.read_file(history.HISTORY_FILE).splitlines()
    except OSError:
        return out
    for line in lines:
        try: e = json.loads(line)
        except ValueError: continue
        for f in e.get("files") or []:
            if isinstance(f, str) and f: out.append(f)
    return out

def _state_dests():
    out = []
    try:
        st = config.load_state()
    except Exception:
        return out
    for entry in (st or {}).values():
        if not isinstance(entry, dict): continue
        for key in ("library_file", "kept_at"):
            v = entry.get(key)
            if isinstance(v, str) and v: out.append(v)
        for key in ("review_files", "files", "failed"):
            for f in entry.get(key) or []:
                if isinstance(f, str) and f: out.append(f)
        up = entry.get("upgrade") or {}
        if isinstance(up, dict):
            for key in ("library_file", "kept_at", "new"):
                v = up.get(key)
                if isinstance(v, str) and v: out.append(v)
        replaced = entry.get("replaced") or {}
        if isinstance(replaced, dict):
            for key in ("old", "kept_at", "new"):
                v = replaced.get(key)
                if isinstance(v, str) and v: out.append(v)
    return out

def _walk_files(root, skip_names=()):
    """Regular files under root. skip_names are directory names not entered at the top of root."""
    files = []
    if not root or not os.path.isdir(root): return files
    root_real = _realpath(root)
    try:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            rel = os.path.relpath(dirpath, root)
            top = rel.split(os.sep, 1)[0] if rel != "." else ""
            if top in skip_names:
                dirnames[:] = []
                continue
            dirnames[:] = [d for d in dirnames if d not in skip_names or rel != "."]
            # Stay inside the configured folder even if a symlink points out.
            if not _inside(dirpath, root_real):
                dirnames[:] = []
                continue
            for name in filenames:
                p = os.path.join(dirpath, name)
                if not os.path.isfile(p) or os.path.islink(p): continue
                if not _inside(p, root_real): continue
                files.append(p)
    except OSError as e:
        config.log(f"clear staged copies: could not list {root}: {e}")
    return files

def _known_destinations():
    """Destination paths Disc Autorip already recorded, plus every library file of a recorded size."""
    rec = _load_integrity()
    known = {}
    for p, r in rec.items():
        if isinstance(p, str) and p:
            known[p] = {"sha256": (r or {}).get("sha256"), "size": (r or {}).get("size"), "recorded": True}
    for p in _history_dests() + _state_dests():
        known.setdefault(p, {"sha256": None, "size": None, "recorded": True})
    return known, rec

def _index_library(root):
    """{size: [paths]} for regular files in the library."""
    by_size = {}
    for p in _walk_files(root):
        if p.endswith(".partial"): continue
        try: size = os.path.getsize(p)
        except OSError: continue
        by_size.setdefault(size, []).append(p)
    return by_size

def _hash_file(p, cache):
    if p in cache: return cache[p]
    try:
        digest = maintenance.sha256_file(p)
    except OSError:
        digest = None
    cache[p] = digest
    return digest

def _fmt_bytes(n):
    n = int(n or 0)
    if n < 1024: return f"{n} B"
    for unit, div in (("KB", 1024), ("MB", 1024 ** 2), ("GB", 1024 ** 3), ("TB", 1024 ** 4)):
        if n < div * 1024 or unit == "TB":
            return f"{n / div:.1f} {unit}"
    return f"{n} B"

def _rel_staging(path, root):
    try: return os.path.relpath(path, root)
    except ValueError: return path

def _protected_reason(path, staging):
    """Why this staged path must not be deleted, or None if it is a candidate leftover rip."""
    staging_real = _realpath(staging)
    real = _realpath(path)
    if not _inside(real, staging_real) or real == staging_real:
        return "outside the staging folder"
    rel = os.path.relpath(real, staging_real)
    parts = rel.split(os.sep)
    if parts[0] in PROTECTED_TOP:
        return "recovery folder"
    if parts[0] in SKIP_TOP:
        return f"{parts[0]} folder"
    if any(part.startswith(TEMP_PREFIXES) for part in parts):
        return "rip in progress"
    if os.path.basename(path).endswith(".partial"):
        return "partial copy"
    return None

def _match_destination(staged, size, known, rec, lib_by_size, lib_root, hash_cache):
    """Find the unique verified library copy of this staged file.

    Returns (dest, None) on a verified match, or (None, reason) when the file must be kept.
    """
    staged_hash = _hash_file(staged, hash_cache)
    if not staged_hash:
        return None, "staged file unreadable"

    candidates = []
    seen = set()

    def consider(dest, recorded=None):
        dest_real = _realpath(dest) if os.path.exists(dest) else dest
        if dest_real in seen: return
        seen.add(dest_real)
        if lib_root and os.path.exists(dest) and not _inside(dest, lib_root):
            return
        candidates.append((dest, recorded or known.get(dest) or {}))

    for dest, info in known.items():
        rec_size = info.get("size")
        exists = os.path.exists(dest)
        if not exists:
            if rec_size == size:
                consider(dest, info)
            continue
        try:
            dsize = os.path.getsize(dest)
        except OSError:
            consider(dest, info)
            continue
        if dsize == size or rec_size == size:
            consider(dest, info)

    for dest in lib_by_size.get(size, []):
        consider(dest, known.get(dest) or rec.get(dest) or {})

    verified = []
    missing = []
    unreadable = []
    size_mismatch = []
    hash_mismatch = []

    for dest, info in candidates:
        if not os.path.exists(dest):
            missing.append(dest)
            continue
        try:
            dsize = os.path.getsize(dest)
        except OSError:
            unreadable.append(dest)
            continue
        if dsize != size:
            size_mismatch.append(dest)
            continue
        dest_hash = _hash_file(dest, hash_cache)
        if not dest_hash:
            unreadable.append(dest)
            continue
        recorded_hash = info.get("sha256") or (rec.get(dest) or {}).get("sha256")
        if recorded_hash and dest_hash != recorded_hash:
            hash_mismatch.append(dest)
            continue
        if dest_hash != staged_hash:
            hash_mismatch.append(dest)
            continue
        if recorded_hash and staged_hash != recorded_hash:
            hash_mismatch.append(dest)
            continue
        verified.append(dest)

    unique = []
    seen_v = set()
    for d in verified:
        r = _realpath(d)
        if r not in seen_v:
            seen_v.add(r); unique.append(d)

    if len(unique) == 1:
        dest = unique[0]
        if lib_root and not _inside(dest, lib_root):
            return None, "destination is not in the library"
        return dest, None
    if len(unique) > 1:
        return None, "could not be unambiguously matched to a verified permanent copy"
    if unreadable:
        return None, "destination unreadable"
    if hash_mismatch:
        return None, "hash mismatch"
    if size_mismatch:
        return None, "size mismatch"
    if missing:
        return None, "destination missing"
    return None, "no matching destination"

def _empty_dirs(staging, dry_run):
    """Remove empty staging subdirectories, never staging/ itself, staging/recovery/, or the compress/ and archive/
    folders (overnight maintenance runs in its own process, without the rip lock, and may be about to use them)."""
    removed = []
    staging_real = _realpath(staging)
    if not os.path.isdir(staging): return removed
    for dirpath, dirnames, filenames in os.walk(staging, topdown=False, followlinks=False):
        real = _realpath(dirpath)
        if real == staging_real: continue
        if not _inside(real, staging_real): continue
        if os.path.relpath(real, staging_real).split(os.sep)[0] in PROTECTED_TOP + SKIP_TOP: continue
        try:
            leftover = os.listdir(dirpath)
        except OSError:
            continue
        if leftover: continue
        if dry_run:
            removed.append(dirpath); continue
        try:
            os.rmdir(dirpath)
            removed.append(dirpath)
            config.log(f"clear staged copies: removed empty folder {dirpath}")
        except OSError as e:
            config.log(f"clear staged copies: could not remove empty folder {dirpath}: {e}")
    return removed

def _summary(result):
    dry = result.get("dry_run")
    removed = result.get("removed") or []
    kept = result.get("kept") or []
    freed = result.get("bytes_freed") or 0
    lines = []
    if result.get("error"):
        lines.append(result["error"])
        return "\n".join(lines)
    verb = "Would remove" if dry else "Removed"
    lines.append(f"{'Clear staged copies (dry-run)' if dry else 'Clear staged copies'}")
    lines.append(f"{verb} {len(removed)} file(s), {_fmt_bytes(freed)}.")
    for item in removed:
        dest = item.get("dest") or ""
        lines.append(f"  {_rel_staging(item['path'], result['staging'])}  ->  {dest}  ({_fmt_bytes(item.get('bytes'))})")
    lines.append(f"Kept {len(kept)} file(s).")
    for item in kept:
        lines.append(f"  {_rel_staging(item['path'], result['staging'])}  ({item.get('reason')})")
    empty = result.get("empty_dirs") or []
    if empty:
        lines.append(f"{'Would remove' if dry else 'Removed'} {len(empty)} empty folder(s).")
    return "\n".join(lines)

def clear_staged_copies(dry_run=False):
    """Remove staged rip files whose library copies are verified. Returns a result dict.

    Never deletes when a rip is running or the library is unreachable. Never touches
    staging/recovery/, _try-* / _stitch-* folders, or anything outside staging/.
    """
    staging = staging_root()
    result = {"ok": False, "dry_run": bool(dry_run), "staging": staging, "removed": [], "kept": [],
              "empty_dirs": [], "bytes_freed": 0, "error": ""}

    lockf = config.try_rip_lock()
    if lockf is None:
        result["error"] = "A rip is running. Staged copies were left in place."
        result["summary"] = result["error"]
        config.log("clear staged copies: refused (rip in progress)")
        return result

    try:
        if not staging or not os.path.isdir(staging):
            result["ok"] = True
            result["error"] = ""
            result["summary"] = "No staging folder to clear."
            return result

        if not _library_ready():
            word = library.lib_word()
            result["error"] = f"The {word} is not reachable. Staged copies were left in place."
            result["summary"] = result["error"]
            config.log(f"clear staged copies: refused ({word} unavailable)")
            return result

        lib_root = library.lib_root()
        known, rec = _known_destinations()
        lib_by_size = _index_library(lib_root)
        hash_cache = {}

        # Recovery files are listed as kept so the report names the protection.
        staged_files = _walk_files(staging, skip_names=())
        for path in staged_files:
            reason = _protected_reason(path, staging)
            try: size = os.path.getsize(path)
            except OSError: size = 0
            if reason:
                result["kept"].append({"path": path, "reason": reason, "bytes": size})
                continue
            dest, why = _match_destination(path, size, known, rec, lib_by_size, lib_root, hash_cache)
            if not dest:
                result["kept"].append({"path": path, "reason": why, "bytes": size})
                continue
            item = {"path": path, "dest": dest, "bytes": size}
            if dry_run:
                result["removed"].append(item)
                result["bytes_freed"] += size
                continue
            # Re-check immediately before deleting: dest still there, still the same size and hash.
            try:
                if not os.path.isfile(dest) or os.path.getsize(dest) != size:
                    result["kept"].append({"path": path, "reason": "destination missing" if not os.path.exists(dest)
                                           else "size mismatch", "bytes": size})
                    continue
                if _hash_file(path, hash_cache) != _hash_file(dest, {}):
                    result["kept"].append({"path": path, "reason": "hash mismatch", "bytes": size})
                    continue
                if not _inside(path, staging) or _protected_reason(path, staging):
                    result["kept"].append({"path": path, "reason": "outside the staging folder", "bytes": size})
                    continue
                os.remove(path)
                result["removed"].append(item)
                result["bytes_freed"] += size
                config.log(f"clear staged copies: removed {path} (verified copy at {dest})")
            except OSError as e:
                result["kept"].append({"path": path, "reason": f"could not remove ({e})", "bytes": size})
                config.log(f"clear staged copies: could not remove {path}: {e}")

        result["empty_dirs"] = _empty_dirs(staging, dry_run)
        result["ok"] = True
        result["summary"] = _summary(result)
        config.log(f"clear staged copies: {'dry-run, ' if dry_run else ''}"
                   f"{len(result['removed'])} removed, {len(result['kept'])} kept, "
                   f"{result['bytes_freed']} bytes")
        return result
    finally:
        lockf.close()

def run(dry_run=False, as_json=False):
    """CLI entry: print the summary (or JSON) and return an exit code."""
    result = clear_staged_copies(dry_run=dry_run)
    if as_json:
        print(json.dumps(result, indent=1))
    else:
        print(result.get("summary") or result.get("error") or "")
    return 0 if result.get("ok") else 1
