"""Progress reporting for the settings screen and the menu-bar app (state/progress.json)."""
import os, time
from . import config

# ---------------- progress for the settings screen ----------------
PROGRESS_FILE = os.path.join(config.STATE_DIR, "progress.json")
_PROG = {}
_PROG_WRITTEN = [0.0]
_STEP_WRITTEN = [0.0]

def write_next_step(force=False):
    """state/next-step.json while a rip runs (the menu-bar app reads it): on a stage or tier change and every 30 s.
    2027-01-01: it was written only when a pass ended, so a 5-hour recovery showed "Nothing needed from you" from
    the start, with no sign of the rip."""
    now = time.time()
    if not force and now - _STEP_WRITTEN[0] < 30: return
    _STEP_WRITTEN[0] = now
    try:
        from . import homeassistant
        homeassistant._settings_module().write_next_step()
    except Exception:
        pass

def progress(force=False, **kw):
    """Record what the current rip is doing, for the settings screen: disc, kind, title, tier, stage, pct (0-100 or
    None when unknown) and an ETA worked out from this stage's own pace. Written at most every 2 s (or at once when
    the stage, tier or title changes). Never raises: progress is a nicety, not part of the rip."""
    try:
        now = time.time()
        if not _PROG: _PROG.update(started=now, pid=os.getpid())
        if any(k in kw and kw[k] != _PROG.get(k) for k in ("stage", "tier", "title")):
            _PROG.update(stage_started=now, pct=None, eta_sec=None); force = True
        _PROG.update(kw)
        if kw.get("pct") is not None:
            pct = max(0.0, min(100.0, float(kw["pct"]))); _PROG["pct"] = round(pct, 1)
            el = now - _PROG.get("stage_started", now)
            _PROG["eta_sec"] = int(el * (100 - pct) / pct) if pct >= 1 and el >= 15 else None
        _PROG["updated"] = now
        if force or now - _PROG_WRITTEN[0] >= 2:
            _PROG_WRITTEN[0] = now
            config.save_json_atomic(PROGRESS_FILE, _PROG)
            write_next_step(force)
    except Exception:
        pass

def progress_clear():
    """Remove the progress file, but only if THIS process wrote it (a trigger that finds a rip already running
    must not wipe that rip's progress)."""
    if not _PROG: return
    _PROG.clear()
    try: os.remove(PROGRESS_FILE)
    except OSError: pass
