"""Rip history: one JSON line per disc in state/history.jsonl (what happened, tiers, errors, files)."""
import datetime, json, os, time
from . import config

HISTORY_FILE = os.path.join(config.STATE_DIR, "history.jsonl")
CURRENT = {"titles": [], "files": [], "started": None}

def start():
    CURRENT.update(titles=[], files=[], started=time.time())

def title(r, summary=""):
    """Called for each ripped title with the recovery ladder's result."""
    CURRENT["titles"].append({"id": r.get("tid"), "tier": r.get("tier"), "status": r.get("status"),
                              "errors": summary, "notes": list(r.get("notes") or [])[:4]})

def file(dest):
    CURRENT["files"].append(dest)

def write(fp, label, name, kind, result):
    entry = {"when": datetime.datetime.now().isoformat(timespec="seconds"), "fp": fp, "label": label, "name": name,
             "kind": kind, "result": result, "titles": CURRENT["titles"], "files": CURRENT["files"],
             "minutes": round((time.time() - CURRENT["started"]) / 60, 1) if CURRENT["started"] else None}
    try:
        os.makedirs(os.path.dirname(HISTORY_FILE), exist_ok=True)
        with open(HISTORY_FILE, "a") as f: f.write(json.dumps(entry) + "\n")
    except OSError as e:
        config.log(f"history not written: {e}")
    return entry

def read(limit=200, query=""):
    """Newest first. query matches label, name, result or a file name (case-insensitive)."""
    q = (query or "").lower().strip()
    out = []
    try:
        lines = config.read_file(HISTORY_FILE).splitlines()
    except OSError:
        return []
    for line in reversed(lines):
        try: e = json.loads(line)
        except ValueError: continue
        hay = " ".join([e.get("label", ""), e.get("name", ""), e.get("result", "")] + [os.path.basename(f) for f in e.get("files", [])]).lower()
        if q and q not in hay: continue
        out.append(e)
        if len(out) >= limit: break
    return out
