"""Rescans after a rip: Plex, Emby and Kodi (Jellyfin's is tested with its lookups), and the settings screen's Test."""
import base64, http.server, json, os, tempfile, threading, unittest
from unittest import mock
from _support import load


class Server:
    """Records every request; Kodi's /jsonrpc answers like Kodi 21 (or with an error when told to)."""
    def __init__(self, status=200, kodi_error=None):
        self.requests = []
        outer = self
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def handle_one(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                outer.requests.append({"method": self.command, "path": self.path, "headers": dict(self.headers),
                                       "body": body})
                reply = {"id": 1, "jsonrpc": "2.0", "result": "OK"} if not kodi_error else \
                        {"id": 1, "jsonrpc": "2.0", "error": {"code": -32601, "message": kodi_error}}
                data = json.dumps(reply).encode()
                self.send_response(status); self.send_header("Content-Length", str(len(data))); self.end_headers()
                self.wfile.write(data)
            do_GET = do_POST = handle_one
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
    def close(self):
        self.srv.shutdown(); self.srv.server_close()


class MediaServers(unittest.TestCase):
    def setUp(self):
        self.T = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.T, "data"))
        self.srv = Server(); self.addCleanup(self.srv.close)
        self.secrets = {"plex-token": "plex-secret", "emby-api-key": "emby-secret", "kodi-password": "kodi-secret"}
        u = self.srv.url
        self.A, _ = load(f"[general]\nlog_file = {self.T}/a.log\n[plex]\nenabled = true\nurl = {u}/\n"
                         f"[emby]\nenabled = true\nurl = {u}\n[kodi]\nenabled = true\nurl = {u}\nuser = kodi\n",
                         os.path.join(self.T, "data"), platform="linux")
        p = mock.patch.object(self.A.config, "keychain", lambda svc, *a, **k: self.secrets.get(svc)); p.start()
        self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}); p.start(); self.addCleanup(p.stop)

    def test_each_is_asked_to_rescan(self):
        self.A.mediaservers.refresh_others()
        by = {r["path"]: r for r in self.srv.requests}
        plex = by["/library/sections/all/refresh"]
        self.assertEqual(plex["headers"]["X-Plex-Token"], "plex-secret")
        self.assertNotIn("plex-secret", plex["path"])                     # never in the URL (logs, proxies)
        self.assertEqual(by["/emby/Library/Refresh"]["headers"]["X-Emby-Token"], "emby-secret")
        kodi = by["/jsonrpc"]
        self.assertEqual(json.loads(kodi["body"])["method"], "VideoLibrary.Scan")
        self.assertEqual(kodi["headers"]["Authorization"], "Basic " + base64.b64encode(b"kodi:kodi-secret").decode())

    def test_kodi_error_and_a_wrong_token_are_reported(self):
        self.srv.close()
        bad = Server(status=401); self.addCleanup(bad.close)
        ms = self.A.mediaservers
        for sec in ("plex", "emby", "kodi"): self.A.config.CFG.set(sec, "url", bad.url)
        res = {n: (ok, m) for n, ok, m in ms.test()}
        self.assertEqual(res["Plex"], (False, "HTTP 401: check the token"))
        kerr = Server(kodi_error="Method not found."); self.addCleanup(kerr.close)
        self.A.config.CFG.set("kodi", "url", kerr.url)
        with self.assertRaises(RuntimeError): ms.refresh_kodi()

    def test_test_button(self):
        res = self.A.mediaservers.test()
        self.assertEqual([(n, ok) for n, ok, _m in res], [("Plex", True), ("Emby", True), ("Kodi", True)])
        self.A.config.CFG.set("emby", "enabled", "false"); self.secrets.pop("plex-token")
        res = {n: (ok, m) for n, ok, m in self.A.mediaservers.test()}
        self.assertNotIn("Emby", res)
        self.assertEqual(res["Plex"], (False, "not set up: address or token missing"))

    def test_missing_token_shows_in_the_checklist(self):
        self.secrets.pop("plex-token")
        items = {i["id"]: i for i in self.A.setup.check_items()}
        self.assertEqual(items["plex_key"]["status"], "missing")
        self.assertEqual(items["emby_key"]["status"], "ok"); self.assertEqual(items["kodi_password"]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
