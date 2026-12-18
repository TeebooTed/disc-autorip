"""Ask Plex and Emby to rescan after a rip (Jellyfin has its own settings in [jellyfin]). Tokens live in the keychain."""
import urllib.parse, urllib.request
from . import config

def _request(url, method="GET", headers=None):
    req = urllib.request.Request(url, method=method, headers=headers or {}, data=b"" if method == "POST" else None)
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status

def refresh_plex():
    """GET <url>/library/sections/all/refresh with the Plex token. Returns the HTTP status, or None if not set up."""
    url = config.c("plex", "url").rstrip("/")
    if not config.cb("plex", "enabled", False) or not url: return None
    token = config.keychain(config.c("plex", "token_keychain_service") or "plex-token")
    if not token: config.log("Plex refresh skipped: no token in the keychain"); return None
    return _request(f"{url}/library/sections/all/refresh?" + urllib.parse.urlencode({"X-Plex-Token": token}))

def refresh_emby():
    """POST <url>/emby/Library/Refresh with the Emby API key. Returns the HTTP status, or None if not set up."""
    url = config.c("emby", "url").rstrip("/")
    if not config.cb("emby", "enabled", False) or not url: return None
    key = config.keychain(config.c("emby", "api_key_keychain_service") or "emby-api-key")
    if not key: config.log("Emby refresh skipped: no API key in the keychain"); return None
    return _request(f"{url}/emby/Library/Refresh", "POST", {"X-Emby-Token": key})

def refresh_others():
    for name, fn in (("Plex", refresh_plex), ("Emby", refresh_emby)):
        try:
            st = fn()
            if st is not None: config.log(f"{name} library refresh: HTTP {st}")
        except Exception as e:
            config.log(f"{name} library refresh failed: {e}")
