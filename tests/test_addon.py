"""The Home Assistant add-on: its options, Home Assistant's MQTT broker from the Supervisor, the settings screen
behind Home Assistant's ingress, and recovery tier 3 without FUSE. Run: python3 -m unittest discover tests"""
import http.client, http.server, json, os, sys, tempfile, threading, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import load


def read(p):
    with open(p) as f: return f.read()


class FakeSupervisor:
    """The Supervisor's API, as far as the add-on uses it: GET /services/mqtt with the add-on's token."""
    def __init__(self, mqtt):
        self.mqtt, self.calls = mqtt, []
        outer = self
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                outer.calls.append((self.path, self.headers.get("Authorization")))
                ok = self.headers.get("Authorization") == "Bearer sv-token"
                if self.path == "/services/mqtt" and ok and outer.mqtt:
                    body = {"result": "ok", "data": outer.mqtt}
                else:
                    body = {"result": "error", "message": "no"}
                data = json.dumps(body).encode()
                self.send_response(200 if body["result"] == "ok" else 400)
                self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
            def do_POST(self):
                outer.calls.append(("POST " + self.path, self.headers.get("Authorization")))
                ok = self.headers.get("Authorization") == "Bearer sv-token" and self.path == "/addons/self/restart"
                data = json.dumps({"result": "ok" if ok else "error", "data": {}}).encode()
                self.send_response(200 if ok else 403)
                self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self):
        self.srv.shutdown(); self.srv.server_close()


class Options(unittest.TestCase):
    MQTT = {"host": "core-mosquitto", "port": 1883, "ssl": False, "protocol": "3.1.1",
            "username": "addons", "password": "pw-from-ha", "addon": "core_mosquitto"}

    def setUp(self):
        self.T = tempfile.mkdtemp()
        self.sup = FakeSupervisor(dict(self.MQTT))
        self.addCleanup(self.sup.close)
        self.opts = os.path.join(self.T, "options.json")
        self.adata = os.path.join(self.T, "addon-data"); os.makedirs(self.adata)
        env = {"DISC_AUTORIP_ADDON_OPTIONS": self.opts, "DISC_AUTORIP_SUPERVISOR_URL": self.sup.url,
               "SUPERVISOR_TOKEN": "sv-token", "HOME": os.path.join(self.T, "home"),
               "DISC_AUTORIP_ADDON_DATA": self.adata}
        p = mock.patch.dict(os.environ, env); p.start(); self.addCleanup(p.stop)
        self.addCleanup(lambda: os.environ.update(DISC_AUTORIP_CONTAINER="0", DISC_AUTORIP_ADDON="0"))
        os.makedirs(os.path.join(self.T, "data"))
        self.A, self.D = load(f"[general]\nlog_file = {self.T}/a.log\n", os.path.join(self.T, "data"),
                              platform="linux", addon=True)
        import autorip_settings as S
        self.cfg = os.path.join(self.D, "config.ini")
        with open(os.path.join(os.path.dirname(S.__file__), "config.example.ini")) as f: example = f.read()
        with open(self.cfg, "w") as f: f.write(example)
        p = mock.patch.object(S, "CONFIG", self.cfg); p.start(); self.addCleanup(p.stop)
        p = mock.patch("builtins.print"); p.start(); self.addCleanup(p.stop)

    def options(self, **o):
        with open(self.opts, "w") as f: json.dump(o, f)

    def lines(self):
        return read(self.cfg).splitlines()

    def test_options_and_home_assistants_broker(self):
        A = self.A
        self.assertTrue(A.addon.ADDON)
        key = "T-" + "k" * 40
        self.options(library_folder="/media/nas/", makemkv_key=key, ui_password="hunter22")
        A.addon.apply()
        for want in ("type = folder", "library_folder = /media/nas", "staging_dir = /media/nas/.disc-autorip-staging",
                     "host = core-mosquitto", "port = 1883", "username = addons"):
            self.assertIn(want, self.lines())
        mqtt = read(self.cfg).split("[mqtt]")[1].split("\n[")[0]
        self.assertIn("enabled = true", mqtt)
        self.assertEqual(A.config.keychain("mqtt-password"), "pw-from-ha")
        self.assertIn(f'app_Key = "{key}"', read(A.host.makemkv_settings_file()))
        self.assertEqual(os.environ.get("DISC_AUTORIP_UI_PASSWORD"), "hunter22")
        self.assertEqual(self.sup.calls, [("/services/mqtt", "Bearer sv-token")])
        os.environ.pop("DISC_AUTORIP_UI_PASSWORD", None)

    def test_switching_mqtt_off_sticks_and_the_password_follows_home_assistant(self):
        A = self.A
        self.options(library_folder="/media")
        A.addon.apply()
        A.app.set_setting(["mqtt.enabled=false"])
        self.sup.mqtt["password"] = "new-pw"
        A.addon.apply()
        mqtt = read(self.cfg).split("[mqtt]")[1].split("\n[")[0]
        self.assertIn("enabled = false", mqtt)
        self.assertEqual(A.config.keychain("mqtt-password"), "new-pw")

    def test_your_own_broker_is_left_alone(self):
        A = self.A
        self.options(library_folder="/media", staging_folder="/share/staging")
        A.app.set_setting(["mqtt.host=broker.example", "mqtt.username=me"])
        A.addon.apply()
        self.assertIn("host = broker.example", self.lines())
        self.assertIn("staging_dir = /share/staging", self.lines())
        self.assertEqual(A.config.keychain("mqtt-password"), "")

    def test_no_broker_or_no_supervisor(self):
        A = self.A
        self.sup.mqtt = None
        self.options()
        self.assertEqual(A.addon.apply(), [])
        os.environ["DISC_AUTORIP_SUPERVISOR_URL"] = "http://127.0.0.1:9"      # nothing listening
        A.addon.SUPERVISOR = "http://127.0.0.1:9"
        self.assertEqual(A.addon.apply(), [])
        self.assertNotIn("host = core-mosquitto", self.lines())

    def test_warns_when_rips_would_fill_home_assistants_own_storage(self):
        A = self.A
        green = mock.patch("shutil.disk_usage", return_value=mock.Mock(total=32 * 10**9, free=20 * 10**9))
        lib = os.path.join(self.T, "media")                          # same disk as the add-on's /data
        with green, mock.patch.object(A.config, "log") as log:
            self.options(library_folder=lib)
            A.addon.apply()
            self.assertIn("WARNING: The library and staging are on Home Assistant's own storage "
                          "(32 GB disk, 20 GB free)", " ".join(c.args[0] for c in log.call_args_list))
            A.config.CFG.read(A.config.CONFIG_FILE)                    # as the settings screen would
            item = {i["id"]: i for i in A.setup.check_items()}["storage"]
            self.assertEqual(item["status"], "warn"); self.assertIn("Add network storage", item["fix"])
            nas = os.path.join(lib, "nas")                           # network storage: another disk
            with mock.patch.object(A.addon, "_dev", side_effect=lambda p: 2 if p.startswith(nas) else 1):
                self.assertIsNone(A.addon.storage_warning(nas, nas + "/.disc-autorip-staging"))
                self.assertTrue(A.addon.storage_warning(nas, self.T).startswith("Staging is on"))
        moved = mock.patch("shutil.disk_usage", return_value=mock.Mock(total=2 * 10**12, free=10**12))
        with moved:                                                  # Home Assistant's data moved to a big disk
            self.assertIsNone(A.addon.storage_warning(lib, lib))

    def test_a_new_drive_without_mknod_restarts_the_add_on_once(self):
        A = self.A
        restarts = lambda: [c for c in self.sup.calls if c[0] == "POST /addons/self/restart"]
        with mock.patch.object(A.config, "log") as log:
            self.assertTrue(A.addon.restart_for_drives(["sr0 11:0", "sg1 21:1"]))
            self.assertEqual(restarts(), [("POST /addons/self/restart", "Bearer sv-token")])
            self.assertIn("restarting the add-on", log.call_args[0][0])
            # back up and the drive still has no file (sr4, say): not again, and it says why, once
            self.assertFalse(A.addon.restart_for_drives(["sg1 21:1", "sr0 11:0"]))
            self.assertFalse(A.addon.restart_for_drives(["sr0 11:0", "sg1 21:1"]))
            self.assertEqual(len(restarts()), 1)
            self.assertEqual(sum("Only /dev/sr0-sr3" in c.args[0] for c in log.call_args_list), 1)
            self.assertTrue(A.addon.restart_for_drives(["sr1 11:1"]))          # another drive: tried again
            self.assertEqual(len(restarts()), 2)
            # the drive came up; later it is unplugged and plugged in again: restarted again
            self.assertFalse(A.addon.restart_for_drives([]))
            self.assertFalse(os.path.exists(A.addon.RESTART_MARK))
            self.assertTrue(A.addon.restart_for_drives(["sr1 11:1"]))
        self.assertEqual(len(restarts()), 3)

    def test_no_fuse_advice_in_the_add_on(self):
        ids = {i["id"] for i in self.A.setup.check_items()}
        self.assertNotIn("fuse", ids)


class Tier3WithoutFuse(unittest.TestCase):
    def setUp(self):
        self.A, _ = load("[general]\n", platform="linux", container=True)
        self.addCleanup(lambda: os.environ.update(DISC_AUTORIP_CONTAINER="0"))

    def test_reads_the_iso_when_it_cant_be_mounted(self):
        R = self.A.recovery
        def cant(*a): raise RuntimeError("could not mount the disc image: install udisks2 (udisksctl) or fuseiso")
        with mock.patch.object(R.host, "mount_image", cant), \
             mock.patch.object(R.config, "log"):
            with R.image_source("/x/disc.iso", None, tempfile.mkdtemp()) as src:
                self.assertEqual(src, "iso:/x/disc.iso")

    def test_uses_the_mounted_image_when_it_can(self):
        R = self.A.recovery
        mnt = tempfile.mkdtemp(); os.makedirs(os.path.join(mnt, "VIDEO_TS"))
        with mock.patch.object(R.host, "mount_image", lambda iso, m: (mnt, ("fuse", mnt))), \
             mock.patch.object(R.host, "unmount_image") as un:
            with R.image_source("/x/disc.iso", None, tempfile.mkdtemp()) as src:
                self.assertTrue(src.startswith("file:"))
                self.assertTrue(os.path.islink(os.path.join(src[5:], "VIDEO_TS")))
        un.assert_called_once()

    def test_what_to_do_when_a_blu_ray_iso_without_discatt_fails(self):
        R = self.A.recovery
        d = tempfile.mkdtemp(); discatt = os.path.join(d, "discatt.dat")
        with open(discatt, "wb") as f: f.write(b"x")
        self.assertIn("copy discatt.dat next to its BDMV folder", R.iso_help("iso:/x/disc.iso", discatt, d))
        self.assertEqual(R.iso_help("file:" + d, discatt, d), "")          # mounted: discatt.dat was beside it
        self.assertEqual(R.iso_help("iso:/x/disc.iso", None, d), "")        # a DVD

    def test_an_error_while_ripping_isnt_mistaken_for_a_mount_failure(self):
        R = self.A.recovery
        mnt = tempfile.mkdtemp()
        with mock.patch.object(R.host, "mount_image", lambda iso, m: (mnt, ("fuse", mnt))), \
             mock.patch.object(R.host, "unmount_image"):
            with self.assertRaises(ValueError):
                with R.image_source("/x/disc.iso", None, tempfile.mkdtemp()):
                    raise ValueError("rip failed")


class Ingress(unittest.TestCase):
    """Home Assistant's sidebar panel: requests come from its ingress proxy, already signed in."""
    def start(self, trusted):
        import autorip_settings as S
        saved = dict(S.REMOTE)
        S.REMOTE.update(on=True, password="pw", sessions={}, fails={})
        p = mock.patch.object(S, "TRUSTED_PROXY", trusted); p.start()
        srv = S.Server(("127.0.0.1", 0), S.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        def stop():
            srv.shutdown(); srv.server_close(); p.stop(); S.REMOTE.clear(); S.REMOTE.update(saved)
        self.addCleanup(stop)
        return S, srv.server_address[1]

    def get(self, port, path, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        c.request("GET", path, headers=dict({"Host": "homeassistant.local:8123"}, **(headers or {})))
        r = c.getresponse(); body = r.read().decode(); c.close()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, body

    def test_from_the_ingress_proxy(self):
        S, port = self.start("127.0.0.1")
        code, h, page = self.get(port, "/")
        self.assertEqual(code, 200); self.assertIn(S.TOKEN, page)          # no second sign-in
        self.assertEqual(h["x-frame-options"], "SAMEORIGIN")                 # shown inside Home Assistant
        self.assertIn("frame-ancestors 'self'", h["content-security-policy"])
        code, _, _ = self.get(port, "/api/job/abc", {"X-Token": S.TOKEN})
        self.assertEqual(code, 404)                                          # past the checks
        code, _, _ = self.get(port, "/api/job/abc")
        self.assertEqual(code, 403)                                          # the page's token is still needed

    def test_anyone_else_still_signs_in(self):
        S, port = self.start("172.30.32.2")
        code, _, page = self.get(port, "/")
        self.assertIn("Sign in", page); self.assertNotIn(S.TOKEN, page)


if __name__ == "__main__":
    unittest.main()
