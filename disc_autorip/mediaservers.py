"""Ask Plex, Emby and Kodi to rescan after a rip (Jellyfin has its own settings in [jellyfin], and its refresh is in
library.py). Tokens and the Kodi password live in the keychain (on Linux, the keyring or secret files)."""
import base64, json, urllib.error, urllib.request
from . import config

def _request(url, method="GET", headers=None, data=None):
    body = data if data is not None else (b"" if method == "POST" else None)
    req = urllib.request.Request(url, method=method, headers=headers or {}, data=body)
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status, r.read(65536)

def refresh_plex():
    """GET <url>/library/sections/all/refresh with the Plex token. Returns the HTTP status, or None if not set up."""
    url = config.c("plex", "url").rstrip("/")
    if not config.cb("plex", "enabled", False) or not url: return None
    token = config.keychain(config.c("plex", "token_keychain_service") or "plex-token")
    if not token: config.log("Plex refresh skipped: no token in the keychain"); return None
    return _request(f"{url}/library/sections/all/refresh", headers={"X-Plex-Token": token})[0]

def refresh_emby():
    """POST <url>/emby/Library/Refresh with the Emby API key. Returns the HTTP status, or None if not set up."""
    url = config.c("emby", "url").rstrip("/")
    if not config.cb("emby", "enabled", False) or not url: return None
    key = config.keychain(config.c("emby", "api_key_keychain_service") or "emby-api-key")
    if not key: config.log("Emby refresh skipped: no API key in the keychain"); return None
    return _request(f"{url}/emby/Library/Refresh", "POST", {"X-Emby-Token": key})[0]

def kodi_password():
    return config.keychain(config.c("kodi", "password_keychain_service") or "kodi-password")

def refresh_kodi():
    """Kodi's JSON-RPC VideoLibrary.Scan (Settings, Services, Control: allow remote control via HTTP). Kodi scans
    its own video sources, so they must include the library folder. Returns the HTTP status, or None if not set up."""
    url = config.c("kodi", "url").rstrip("/")
    if not config.cb("kodi", "enabled", False) or not url: return None
    headers = {"Content-Type": "application/json"}
    user, pw = config.c("kodi", "user"), kodi_password()
    if user or pw:
        headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{pw or ''}".encode()).decode()
    status, body = _request(f"{url}/jsonrpc", "POST", headers,
                            json.dumps({"jsonrpc": "2.0", "method": "VideoLibrary.Scan", "id": 1}).encode())
    try: reply = json.loads(body or b"{}")
    except ValueError: reply = {}
    if reply.get("error"):
        raise RuntimeError(f"Kodi said: {reply['error'].get('message') or reply['error']}")
    return status

SERVERS = (("Plex", refresh_plex), ("Emby", refresh_emby), ("Kodi", refresh_kodi))

def refresh_others():
    for name, fn in SERVERS:
        try:
            st = fn()
            if st is not None: config.log(f"{name} library refresh: HTTP {st}")
        except Exception as e:
            config.log(f"{name} library refresh failed: {e}")

def test():
    """Ask every media server that's switched on to rescan now: [(name, ok, message)], for the Test button."""
    from . import detect
    out = []
    if detect.jellyfin_enabled():
        if not config.cb("jellyfin", "refresh_library_after_rip"):
            out.append(("Jellyfin", True, "used for movie years; refreshing after a rip is off"))
        else:
            try: detect.jf("POST", "/Library/Refresh"); out.append(("Jellyfin", True, "asked to rescan"))
            except Exception as e: out.append(("Jellyfin", False, str(e)[:200]))
    for name, fn in SERVERS:
        sec = name.lower()
        if not config.cb(sec, "enabled", False): continue
        try:
            st = fn()
            out.append((name, st is not None and 200 <= st < 300,
                        "asked to rescan" if st is not None and 200 <= st < 300 else
                        f"HTTP {st}" if st is not None else "not set up: address or token missing"))
        except urllib.error.HTTPError as e:
            out.append((name, False, f"HTTP {e.code}" + (": check the token" if e.code in (401, 403) else "")))
        except Exception as e:
            out.append((name, False, str(getattr(e, "reason", e))[:200]))
    return out
