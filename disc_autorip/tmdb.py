"""Optional episode lookup from The Movie Database."""
import json, os, re, time
import urllib.parse, urllib.request
from . import config, detect

# ---- optional episode lookup (The Movie Database, themoviedb.org) ----
TMDB_API = os.environ.get("DISC_AUTORIP_TMDB_API", "https://api.themoviedb.org/3")   # override for tests
TMDB_CACHE = os.path.join(config.STATE_DIR, "tmdb_cache.json")
TMDB_CACHE_DAYS = 7

def tmdb_enabled():
    return config.cb("tmdb", "enabled", False)

def tmdb_get(path_, **params):
    """GET a TMDB v3 endpoint. The credential (a v4 read access token, or an older v3 API key) comes from the
    keychain. Answers are cached for a week in state/tmdb_cache.json. Raises on network or HTTP errors."""
    cred = config.keychain(config.c("tmdb", "token_keychain_service") or "tmdb-token")
    if not cred: raise RuntimeError("no TMDB key in the keychain")
    params = {k: v for k, v in params.items() if v not in (None, "")}
    params.setdefault("language", config.c("tmdb", "language") or "en-US")
    key = path_ + "?" + urllib.parse.urlencode(sorted(params.items()))
    try: cache = config.read_json(TMDB_CACHE)
    except Exception: cache = {}
    hit = cache.get(key)
    if hit and time.time() - hit.get("t", 0) < TMDB_CACHE_DAYS * 86400: return hit["v"]
    headers = {"Accept": "application/json"}
    if cred.startswith("eyJ"): headers["Authorization"] = f"Bearer {cred}"   # v4 read access token
    else: params["api_key"] = cred                                          # v3 API key
    req = urllib.request.Request(f"{TMDB_API}{path_}?{urllib.parse.urlencode(params)}", headers=headers)
    with urllib.request.urlopen(req, timeout=15) as r:
        v = json.loads(r.read().decode("utf-8"))
    cache[key] = {"t": time.time(), "v": v}
    try: config.save_json_atomic(TMDB_CACHE, cache)
    except OSError: pass
    return v

def tmdb_search_tv(query):
    """[{id, name, year, overview}] for a show name, best matches first."""
    out = []
    for r in (tmdb_get("/search/tv", query=query).get("results") or [])[:8]:
        out.append({"id": r.get("id"), "name": r.get("name") or r.get("original_name") or "",
                    "year": (r.get("first_air_date") or "")[:4], "overview": (r.get("overview") or "")[:200]})
    return out

def tmdb_season(show_id, season):
    """{episode_number: title} for one season."""
    eps = tmdb_get(f"/tv/{int(show_id)}/season/{int(season)}").get("episodes") or []
    return {int(e["episode_number"]): (e.get("name") or "").strip() for e in eps if e.get("episode_number") is not None}

def tmdb_show_id(show, given=None):
    """The TMDB id saved with the disc's name, else an exact (case-insensitive) name match from a search.
    Never guesses between similar names."""
    if given: return given
    m = re.match(r"^(.*?)\s*\((\d{4})\)\s*$", show)
    name, year = (m.group(1), m.group(2)) if m else (show, "")
    hits = [h for h in tmdb_search_tv(name) if h["name"].lower() == name.lower() and (not year or h["year"] == year)]
    return hits[0]["id"] if len(hits) == 1 else None

def episode_titles_for(show, season, tmdb_id=None):
    """{episode_number: title} from TMDB, or {} when lookup is off or fails (the rip never waits on it)."""
    if not tmdb_enabled() or season is None: return {}
    try:
        sid = tmdb_show_id(show, tmdb_id)
        if not sid: config.log(f"TMDB: no single exact match for {show!r}; pick it in the settings screen to link it"); return {}
        titles = tmdb_season(sid, season)
        config.log(f"TMDB: {show} season {season} has {len(titles)} episodes")
        return titles
    except Exception as e:
        config.log(f"TMDB lookup skipped: {e}")
        return {}

def tmdb_movie(name):
    """('Title', year) when exactly one movie has this exact (normalised) title, else (None, None)."""
    if not tmdb_enabled(): return None, None
    try:
        res = tmdb_get("/search/movie", query=name).get("results") or []
    except Exception as e:
        config.log(f"TMDB movie lookup skipped: {e}"); return None, None
    want = detect.norm(name)
    hits = [r for r in res if detect.norm(r.get("title") or "") == want and (r.get("release_date") or "")[:4].isdigit()]
    if len(hits) != 1: return None, None
    return hits[0]["title"], int(hits[0]["release_date"][:4])
