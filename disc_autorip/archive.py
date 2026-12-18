"""Archive mode: besides the MKV rips, keep a full backup of the disc (its BDMV / VIDEO_TS folders)."""
import datetime, os, shutil, subprocess
from . import config, detect, library, progress, recovery

def enabled(kind):
    return config.cb("archive", "enabled", False) and (config.c("archive", "kinds") or "all") in ("all", kind)

def archive_dir():
    return config.path("archive", "folder") or os.path.join(library.lib_root(), "_disc-archive")

def backup_disc(d, label, kind):
    """Back the disc up with MakeMKV into staging, copy it into the archive folder (each file verified), then
    delete the staging copy. Returns (ok, message). Never touches the MKV rips."""
    if not enabled(kind): return True, "archive off"
    name = detect.safe_fs(label or d.get("disc") or "disc") or "disc"
    dest = os.path.join(archive_dir(), name)
    if os.path.exists(dest): return True, f"already archived: {dest}"
    work = os.path.join(config.path("general", "staging_dir"), "archive", name)
    shutil.rmtree(work, ignore_errors=True); os.makedirs(work)
    size = recovery.disc_size_bytes(d.get("device", "")) or 0
    if size and library.free_bytes(work) < size * 1.05:
        return False, "not enough space in the staging folder for a full disc backup"
    progress.progress(stage="Archiving the whole disc", tier=None, title=name, detail="")
    p = subprocess.Popen([config.MKV, "-r", "--noscan", "--progress=-same", "backup", "--decrypt", f"disc:{d['index']}", work],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    for line in p.stdout:
        if line.startswith("PRGV:"):
            try:
                _c, total, mx = (int(x) for x in line[5:].strip().split(",")[:3])
                if mx: progress.progress(pct=100.0 * total / mx)
            except ValueError: pass
    p.stdout.close()
    if p.wait() != 0:
        shutil.rmtree(work, ignore_errors=True); return False, f"MakeMKV backup failed (exit {p.returncode})"
    progress.progress(stage=f"Copying the disc backup to the {library.lib_word()}", detail="")
    for root, _dirs, files in os.walk(work):
        for f in files:
            src = os.path.join(root, f)
            res = library._copy_to_nas_inner(src, os.path.join(dest + ".partial-archive", os.path.relpath(src, work)))
            if res not in ("ok", "exists"):
                return False, f"copying {f} into the archive: {res} (staging copy kept in {work})"
    os.replace(dest + ".partial-archive", dest)
    shutil.rmtree(work, ignore_errors=True)
    with open(os.path.join(dest, "archived.txt"), "w") as f:
        f.write(f"Backed up by disc-autorip on {datetime.date.today().isoformat()} from disc {d.get('disc')!r}.\n")
    return True, f"archived to {dest}"
