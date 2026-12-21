"""The status dashboard (ui/dashboard.html): served with the token, its CSS served offline, behind the password in
remote mode, and it only calls routes the settings server has. Run: python3 -m unittest discover tests"""
import http.client, os, re, sys, threading, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import ROOT

UI = os.path.join(ROOT, "ui")


def read(name):
    with open(os.path.join(UI, name), encoding="utf-8") as f: return f.read()


class Served(unittest.TestCase):
    def start(self, remote=False):
        import autorip_settings as S
        self.S = S
        saved = dict(S.REMOTE)
        S.REMOTE.update(on=remote, password="pw for the test", sessions={}, fails={})
        srv = S.Server(("127.0.0.1", 0), S.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.port = srv.server_address[1]
        def stop():
            srv.shutdown(); srv.server_close()
            S.REMOTE.clear(); S.REMOTE.update(saved)
        self.addCleanup(stop)

    def get(self, path, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request("GET", path, headers={"Host": host or f"127.0.0.1:{self.port}"})
        r = c.getresponse(); body = r.read(); c.close()
        return r.status, (r.getheader("Content-Type") or ""), body

    def test_dashboard_page_has_the_token(self):
        self.start()
        code, ctype, body = self.get("/dashboard")
        self.assertEqual(code, 200); self.assertIn("text/html", ctype)
        page = body.decode()
        self.assertIn(self.S.TOKEN, page); self.assertNotIn("__TOKEN__", page)
        self.assertIn('href="dashboard.css"', page)

    def test_css_is_served_and_the_settings_screen_links_here(self):
        self.start()
        code, ctype, body = self.get("/dashboard.css")
        self.assertEqual(code, 200); self.assertIn("text/css", ctype)
        with open(os.path.join(UI, "dashboard.css"), "rb") as f: self.assertEqual(body, f.read())
        _, _, page = self.get("/")
        self.assertIn('href="dashboard"', page.decode())

    def test_other_sites_are_refused(self):
        self.start()
        code, _, _ = self.get("/dashboard", host="evil.example:80")
        self.assertEqual(code, 403)

    def test_remote_mode_asks_for_the_password_first(self):
        self.start(remote=True)
        code, _, body = self.get("/dashboard", host="homeassistant.local:8765")
        self.assertEqual(code, 200)
        page = body.decode()
        self.assertIn("Sign in", page); self.assertNotIn(self.S.TOKEN, page)
        code, ctype, _ = self.get("/dashboard.css", host="homeassistant.local:8765")
        self.assertEqual(code, 200); self.assertIn("text/css", ctype)    # styles only: no secrets in them


class Offline(unittest.TestCase):
    """The page must work with no internet (and under the screen's CSP, default-src 'self')."""

    def test_no_outside_urls(self):
        html = read("dashboard.html")
        self.assertIsNone(re.search(r"(?:src|href)\s*=\s*[\"']?(?:https?:)?//", html))
        self.assertNotIn("http://", html); self.assertNotIn("https://", html)
        css = re.sub(r"/\*.*?\*/", "", read("dashboard.css"), flags=re.S)   # the licence comment names its site
        self.assertNotIn("//", css)
        self.assertNotIn("@import", css)

    def test_no_inline_handlers_or_eval(self):
        html = read("dashboard.html")
        self.assertIsNone(re.search(r"\son[a-z]+\s*=", html))
        self.assertNotIn("innerHTML", html); self.assertNotIn("eval(", html)

    def test_css_is_built_from_this_page(self):
        css = read("dashboard.css")
        self.assertTrue(css.startswith("/* Built from dashboard.src.css"), "rebuild: tools/build-dashboard-css.sh")
        # classes the page needs at runtime must have made it into the build
        for cls in ("grid-cols-1", "min-w-0", "sm\\:inline", "lg\\:grid-cols-3"):
            self.assertIn("." + cls, css, cls)


class Routes(unittest.TestCase):
    def test_every_call_goes_to_a_route_the_server_has(self):
        html = read("dashboard.html")
        with open(os.path.join(ROOT, "autorip_settings.py"), encoding="utf-8") as f: server = f.read()
        paths = set(re.findall(r'api\("(/api/[a-z/-]+)"', html))
        self.assertTrue({"/api/status", "/api/state", "/api/config", "/api/answer-disc"} <= paths, paths)
        for p in paths: self.assertIn(f'"{p}"', server, p)
        for name in set(re.findall(r'"/api/action", \{ name: "([a-z_]+)"', html)):
            self.assertIn(f'"{name}"', server, name)


if __name__ == "__main__":
    unittest.main()
