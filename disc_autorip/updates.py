"""Is there a newer release on GitHub? Checked at most once a day; off with [updates] check = false."""
import json, os, re, time, urllib.error, urllib.request
from . import config

CACHE = os.path.join(config.STATE_DIR, "update_check.json")

def version_tuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3]) or (0,)

def cached():
    """What latest() last found, without going to GitHub (for the Home Assistant bridge). None if never checked."""
    if not config.cb("updates", "check", True): return None
    try: rel = (config.read_json(CACHE) or {}).get("release") or {}
    except Exception: return None
    if not rel.get("tag"): return None
    return {"current": config.__version__, "latest": rel["tag"].lstrip("v"), "url": rel.get("url", ""),
            "newer": version_tuple(rel["tag"]) > version_tuple(config.__version__)}

def how_to_update():
    from . import addon, host
    if addon.ADDON: return "Update the add-on in Home Assistant."
    if host.CONTAINER: return "Pull the new image (docker compose pull) and recreate the container."
    if host.MAC: return "Download the new app from the release page and replace the old one in Applications."
    return "Update your copy (git pull, or the release's files), then restart the background job."

def latest(force=False):
    """{'current', 'latest', 'url', 'newer'} or None if checking is off or GitHub can't be reached."""
    if not config.cb("updates", "check", True): return None
    repo = config.c("updates", "repo") or "TeebooTed/disc-autorip"
    if not re.match(r"^[\w.-]+/[\w.-]+$", repo): return None
    try: cached = config.read_json(CACHE)
    except Exception: cached = {}
    if not force and cached.get("repo") == repo and time.time() - cached.get("t", 0) < 86400:
        rel = cached.get("release") or {}
    else:
        try:
            req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/latest",
                                         headers={"Accept": "application/vnd.github+json", "User-Agent": "disc-autorip"})
            with urllib.request.urlopen(req, timeout=10) as r:
                j = json.loads(r.read().decode())
            rel = {"tag": j.get("tag_name", ""), "url": j.get("html_url", "")}
        except urllib.error.HTTPError as e:
            with e:
                # 404: no release published yet (or the repository isn't public). Nothing to report, and the
                # empty answer is cached like any other, so it's asked again tomorrow.
                if e.code != 404: config.log(f"update check skipped: {e}")
            rel = {} if e.code == 404 else cached.get("release") or {}
        except Exception as e:
            config.log(f"update check skipped: {e}"); rel = cached.get("release") or {}
        try: config.save_json_atomic(CACHE, {"t": time.time(), "repo": repo, "release": rel})
        except OSError: pass
    if not rel.get("tag"): return None
    return {"current": config.__version__, "latest": rel["tag"].lstrip("v"), "url": rel.get("url", ""),
            "newer": version_tuple(rel["tag"]) > version_tuple(config.__version__)}
