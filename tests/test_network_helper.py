"""The Mac network helper (Dale's fix, made part of disc-autorip): the background job runs through /bin/sh, Home
Assistant pushes are queued for ha-sender.sh, and the MQTT bridge's connection is made by nc in mqtt-relay.sh.
The scripts are run for real here, with stand-ins for the keychain and Home Assistant, and a real Mosquitto
broker when one is installed."""
import http.server, json, os, plistlib, shutil, signal, socket, subprocess, sys, tempfile, threading, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import write                                     # noqa: E402
from test_safety import Install                                 # noqa: E402
from test_homeassistant import MOSQUITTO, free_port                    # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
SCRIPTS = os.path.join(ROOT, "disc_autorip", "launchd")
HA_ON = "[notify]\nenabled = true\nlocal_chime = false\nmacos_notification = false\nhome_assistant = true\n" \
        "ha_url = http://127.0.0.1:{port}\nha_notify_service = notify.mobile_app_phone\n"


class FakeHA:
    """A Home Assistant stand-in: records each POST (path, Authorization header, JSON body)."""
    def __init__(self, status=200):
        self.got, outer = [], self
        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.got.append((self.path, self.headers.get("Authorization"), json.loads(body)))
                self.send_response(status); self.end_headers(); self.wfile.write(b"[]")
            def log_message(self, *a): pass
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True); self.th.start()
    def close(self):
        self.srv.shutdown(); self.srv.server_close(); self.th.join(5)


def fake_security(d, token="tok-123"):
    """A `security` stand-in: prints the token for find-generic-password -s ha-token."""
    p = os.path.join(d, "security")
    write(p, f'#!/bin/sh\ncase "$*" in *"-s ha-token"*) echo "{token}"; exit 0;; esac\nexit 44\n')
    os.chmod(p, 0o755)
    return p


class Spool(unittest.TestCase):
    """notify() under the helper: the push is queued, nothing is sent from Python."""
    def setUp(self):
        self.i = Install(extra=HA_ON.format(port=9)); self.A = self.i.A
        self.addCleanup(self.i.cleanup)
        del self.A.notify
        self.spool = os.path.join(self.i.T, "state", "ha_spool")
        p = mock.patch.dict(os.environ, {"AUTORIP_HA_SPOOL": self.spool}); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(self.A.pkg.config, "DRY", False); p.start(); self.addCleanup(p.stop)

    def reqs(self):
        return sorted(n for n in os.listdir(self.spool) if n.endswith(".req"))

    def test_push_is_queued_not_sent(self):
        n = self.A.pkg.notify
        with mock.patch.object(n, "app_alive", lambda: False), mock.patch.object(n, "notify_ha") as direct, \
             mock.patch("urllib.request.urlopen") as url:
            n.notify("Disc done", 'Gremlins 2 "The New Batch"\\ripped', chime=True)
        direct.assert_not_called(); url.assert_not_called()
        [name] = self.reqs()
        with open(os.path.join(self.spool, name)) as f: lines = f.read().splitlines()
        self.assertEqual(lines[:3], ["token_service ha-token", "token_account ha",
                                     "post http://127.0.0.1:9/api/services/notify/mobile_app_phone"])
        body = json.loads(lines[3][5:])
        self.assertEqual(body["message"], 'Gremlins 2 "The New Batch"\\ripped')
        self.assertNotIn("Bearer", "".join(lines))

    def test_banner_still_goes_to_the_app_without_the_push(self):
        n = self.A.pkg.notify
        with mock.patch.object(n, "app_alive", lambda: True), mock.patch.object(n, "hand_to_app") as app:
            n.notify("Upgrade this film?", "Upgrade?", actions=["upgrade", "keep"])
        self.assertEqual(app.call_args.kwargs["ha"], False)
        self.assertEqual(len(self.reqs()), 1)

    def test_newlines_cannot_break_the_queue_file(self):
        n = self.A.pkg.notify
        with mock.patch.object(n, "app_alive", lambda: False):
            n.notify("Line\nbreak", "two\nlines\r\nhere")
        with open(os.path.join(self.spool, self.reqs()[0])) as f: lines = f.read().splitlines()
        self.assertEqual(len(lines), 4)

    def test_without_the_helper_nothing_is_queued(self):
        n = self.A.pkg.notify
        with mock.patch.dict(os.environ, {"AUTORIP_HA_SPOOL": ""}), mock.patch.object(n, "app_alive", lambda: False), \
             mock.patch.object(n, "notify_ha") as direct:
            n.notify("t", "m")
        direct.assert_called_once()
        self.assertFalse(os.path.exists(self.spool))


class Sender(unittest.TestCase):
    """ha-sender.sh, run for real."""
    def setUp(self):
        self.ha = FakeHA(); self.addCleanup(self.ha.close)
        self.i = Install(extra=HA_ON.format(port=self.ha.port)); self.A = self.i.A
        self.addCleanup(self.i.cleanup)
        self.spool = os.path.join(self.i.T, "state", "ha_spool")
        self.env = dict(os.environ, DISC_AUTORIP_HOME=self.i.T, DISC_AUTORIP_SECURITY=fake_security(self.i.T),
                        DISC_AUTORIP_CURL=shutil.which("curl") or "/usr/bin/curl")

    def queue(self, title="Disc done", message="Gremlins 2 ripped", chime=True):
        self.assertTrue(self.A.pkg.notify.spool_for_sender(self.spool, title, message, chime))

    def run_sender(self, pid=None):
        dead = subprocess.Popen(["true"]); dead.wait()
        return subprocess.run(["/bin/sh", os.path.join(SCRIPTS, "ha-sender.sh"), self.spool, str(pid or dead.pid)],
                              env=self.env, timeout=30, capture_output=True, text=True)

    def log(self):
        with open(os.path.join(self.i.T, "logs", "autorip.log")) as f: return f.read()

    def test_delivers_with_the_token_from_the_keychain(self):
        self.queue(message='He said "hi" \\ bye & ünïcode')
        r = self.run_sender()
        self.assertEqual(r.returncode, 0, r.stderr)
        [(path, auth, body)] = self.ha.got
        self.assertEqual(path, "/api/services/notify/mobile_app_phone")
        self.assertEqual(auth, "Bearer tok-123")
        self.assertEqual(body["message"], 'He said "hi" \\ bye & ünïcode')
        self.assertEqual(os.listdir(self.spool), [])
        self.assertIn("HA notify HTTP 200 (sent by the Home Assistant sender)", self.log())

    def test_chime_goes_too(self):
        i2 = Install(extra=HA_ON.format(port=self.ha.port) + "ha_chime_media_player = media_player.kitchen\n"
                     "ha_chime_media_url = media-source://chime.mp3\n")
        self.addCleanup(i2.cleanup)
        self.assertTrue(i2.A.pkg.notify.spool_for_sender(self.spool, "t", "m", True))
        self.assertEqual(self.run_sender().returncode, 0)
        self.assertEqual([p for p, _, _ in self.ha.got],
                         ["/api/services/notify/mobile_app_phone", "/api/services/media_player/play_media"])

    def test_no_token_moves_it_aside(self):
        self.env["DISC_AUTORIP_SECURITY"] = fake_security(self.i.T, token="")
        write(os.path.join(self.i.T, "security"), "#!/bin/sh\nexit 44\n")
        self.queue(); self.run_sender()
        self.assertEqual(self.ha.got, [])
        self.assertEqual(len(os.listdir(os.path.join(self.i.T, "state", "ha_spool_failed"))), 1)
        self.assertIn("no token in the keychain", self.log())

    def test_home_assistant_error_moves_it_aside(self):
        self.ha.close(); self.ha = FakeHA(status=500); self.addCleanup(self.ha.close)
        i2 = Install(extra=HA_ON.format(port=self.ha.port)); self.addCleanup(i2.cleanup)
        self.assertTrue(i2.A.pkg.notify.spool_for_sender(self.spool, "t", "m", False))
        self.run_sender()
        self.assertEqual(len(self.ha.got), 1)
        self.assertEqual(len(os.listdir(os.path.join(self.i.T, "state", "ha_spool_failed"))), 1)
        self.assertIn("HTTP 500", self.log())

    def test_keeps_watching_while_autorip_runs(self):
        busy = subprocess.Popen(["sleep", "3"])
        res = []
        th = threading.Thread(target=lambda: res.append(self.run_sender(busy.pid))); th.start()
        time.sleep(1); self.queue()                      # queued while the sender is already waiting
        busy.wait(); th.join(30)                         # (reaped, as run-trigger.sh's wait does)
        self.assertEqual(len(self.ha.got), 1)
        self.assertEqual(res[0].returncode, 0)

    def test_token_is_not_on_a_command_line(self):
        with open(os.path.join(SCRIPTS, "ha-sender.sh")) as f: text = f.read()
        self.assertIn("-K -", text)
        self.assertNotIn("Bearer $T\"", text.replace("Bearer %s", ""))


class Wrapper(unittest.TestCase):
    """run-trigger.sh starts autorip with AUTORIP_HA_SPOOL, the sender beside it, and returns autorip's result."""
    def test_runs_autorip_and_the_sender(self):
        ha = FakeHA(); self.addCleanup(ha.close)
        i = Install(extra=HA_ON.format(port=ha.port)); self.addCleanup(i.cleanup)
        fake = os.path.join(i.T, "fake-autorip")
        # stands in for autorip: queues a push the way notify.py does, then exits 7
        write(fake, "#!/bin/sh\necho \"$AUTORIP_HA_SPOOL $*\" > \"$DISC_AUTORIP_HOME/ran\"\n"
                    f"printf 'token_service ha-token\\npost http://127.0.0.1:{ha.port}/api/services/notify/x\\n"
                    "body {\"title\": \"t\"}\\n' > \"$AUTORIP_HA_SPOOL/1.req\"\nexit 7\n")
        os.chmod(fake, 0o755)
        env = dict(os.environ, DISC_AUTORIP_HOME=i.T, DISC_AUTORIP_SECURITY=fake_security(i.T),
                   DISC_AUTORIP_CURL=shutil.which("curl") or "/usr/bin/curl")
        r = subprocess.run(["/bin/sh", os.path.join(SCRIPTS, "run-trigger.sh"), fake, "--trigger"], env=env, timeout=30)
        self.assertEqual(r.returncode, 7)
        with open(os.path.join(i.T, "ran")) as f:
            self.assertEqual(f.read().split(), [os.path.join(i.T, "state", "ha_spool"), "--trigger"])
        self.assertEqual([p for p, _, _ in ha.got], ["/api/services/notify/x"])   # delivered before it returned

    def test_scripts_are_plain_sh(self):
        for n in ("run-trigger.sh", "ha-sender.sh", "mqtt-relay.sh"):
            p = os.path.join(SCRIPTS, n)
            self.assertEqual(subprocess.run(["sh", "-n", p]).returncode, 0, n)
            if shutil.which("dash"): self.assertEqual(subprocess.run(["dash", "-n", p]).returncode, 0, n)
            with open(p) as f: text = f.read()
            self.assertNotIn("/Users/", text, n)                 # no one Mac's paths
            self.assertTrue(os.access(p, os.X_OK), n)


class Agent(unittest.TestCase):
    """--install-agent writes the wrapper, so reinstalling no longer undoes the fix."""
    def setUp(self):
        self.i = Install(); self.A = self.i.A; self.addCleanup(self.i.cleanup)
        self.home = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.home)
        p = mock.patch.dict(os.environ, {"HOME": self.home}); p.start(); self.addCleanup(p.stop)
        self.calls = []
        def run(cmd, *a, **k):
            self.calls.append(cmd); return subprocess.CompletedProcess(cmd, 0, "", "")
        p = mock.patch.object(self.A.pkg.setup.subprocess, "run", run); p.start(); self.addCleanup(p.stop)
        self.setup = self.A.pkg.setup

    def plist(self, p):
        with open(p, "rb") as f: return plistlib.load(f)

    def test_mac_install_runs_through_the_wrapper(self):
        self.assertTrue(self.setup.network_helper())
        ok, msg = self.setup.install_agent()
        self.assertTrue(ok, msg)
        pl = self.plist(self.setup.agent_plist())
        args = pl["ProgramArguments"]
        self.assertEqual(args[:2], ["/bin/sh", os.path.join(self.i.T, "bin", "run-trigger.sh")])
        self.assertEqual(args[2:], self.setup.agent_program())
        self.assertEqual(pl["EnvironmentVariables"]["DISC_AUTORIP_HOME"], self.i.T)
        for n in ("run-trigger.sh", "ha-sender.sh", "mqtt-relay.sh"):
            self.assertTrue(os.access(os.path.join(self.i.T, "bin", n), os.X_OK), n)
        st = self.setup.agent_status()
        self.assertEqual((st["program"], st["wrapper"]), (self.setup.agent_program()[0], "run-trigger.sh"))

    def test_can_be_turned_off_and_is_off_in_the_app_and_on_linux(self):
        i = Install(extra="[agent]\nnetwork_helper = false\n"); self.addCleanup(i.cleanup)
        self.assertFalse(i.A.pkg.setup.network_helper())
        self.assertEqual(i.A.pkg.setup.agent_arguments(), i.A.pkg.setup.agent_program())
        with mock.patch.object(self.A.pkg.config, "APP_EXEC", "/Applications/disc-autorip.app/Contents/MacOS/disc-autorip"):
            self.assertFalse(self.setup.network_helper())
        with mock.patch.object(self.A.pkg.host, "MAC", False):
            self.assertFalse(self.setup.network_helper())

    def test_dales_hand_made_wrapper_is_recognized(self):
        args = ["/bin/sh", "/Users/x/disc-autorip/run_autorip_launchd.sh", "--trigger"]
        self.assertEqual(self.setup.program_of(args), ("/Users/x/disc-autorip/run_autorip_launchd.sh", "run_autorip_launchd.sh"))
        p = self.setup.agent_plist(); os.makedirs(os.path.dirname(p))
        with open(p, "wb") as f: plistlib.dump({"Label": self.setup.agent_label(), "ProgramArguments": args}, f)
        item = next(i for i in self.setup.check_items() if i["id"] == "agent")
        self.assertEqual(item["status"], "warn"); self.assertIn("Reinstall", item["fix"])

    def test_bridge_job(self):
        i = Install(extra="[mqtt]\nenabled = true\nhost = 10.0.0.2\n"); self.addCleanup(i.cleanup)
        setup, ha = i.A.pkg.setup, i.A.pkg.homeassistant
        calls = []
        def run(cmd, *a, **k):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 1 if cmd[:2] == ["launchctl", "print"] else 0, "", "")
        with mock.patch.object(setup.subprocess, "run", run), mock.patch("subprocess.Popen") as po:
            self.assertTrue(ha.start_bridge())
        po.assert_not_called()                                    # not started from Python: launchd runs it
        pl = self.plist(setup.relay_plist())
        self.assertEqual(pl["Label"], setup.agent_label() + ".mqtt")
        self.assertEqual(pl["ProgramArguments"][:2], ["/bin/sh", os.path.join(i.T, "bin", "mqtt-relay.sh")])
        self.assertTrue(pl["KeepAlive"])
        self.assertIn(["launchctl", "bootstrap", f"gui/{os.getuid()}", setup.relay_plist()], calls)
        calls.clear()
        with mock.patch.object(setup.subprocess, "run", lambda cmd, *a, **k: calls.append(cmd) or
                               subprocess.CompletedProcess(cmd, 0, "", "")):
            self.assertFalse(ha.start_bridge())                   # already loaded: nothing to do
        self.assertEqual([c[:2] for c in calls], [["launchctl", "print"]])
        with mock.patch.object(setup.subprocess, "run", run):
            setup.uninstall_agent()
        self.assertFalse(os.path.exists(setup.relay_plist()))

    def test_endpoint(self):
        i = Install(extra="[mqtt]\nenabled = true\nhost = homeassistant.local\nport = 1884\ntls = true\n")
        self.addCleanup(i.cleanup)
        self.assertEqual(i.A.pkg.homeassistant.endpoint(), "homeassistant.local 1884 1 0")
        self.assertIsNone(self.A.pkg.homeassistant.endpoint())   # MQTT off


@unittest.skipUnless(MOSQUITTO and shutil.which("nc"), "mosquitto or nc is not installed")
class Relay(unittest.TestCase):
    """mqtt-relay.sh end to end: nc holds the connection, the bridge speaks MQTT through the pipes."""
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(); cls.port = free_port()
        conf = os.path.join(cls.dir, "m.conf")
        write(conf, f"listener {cls.port} 127.0.0.1\nallow_anonymous true\npersistence false\n"
                    + ("user root\n" if os.geteuid() == 0 else ""))
        cls.log = open(os.path.join(cls.dir, "log"), "w")   # noqa: SIM115 (closed in tearDownClass)
        cls.proc = subprocess.Popen([MOSQUITTO, "-c", conf], stdout=cls.log, stderr=cls.log)
        for _ in range(50):
            try: socket.create_connection(("127.0.0.1", cls.port), timeout=0.2).close(); break
            except OSError: time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate(); cls.proc.wait(10); cls.log.close(); shutil.rmtree(cls.dir, ignore_errors=True)

    def watcher(self):
        from disc_autorip import mqtt
        c = mqtt.Client("127.0.0.1", self.port, "watch", keepalive=5, timeout=5).connect()
        got = []; c.on_message = lambda t, p: got.append((t, p.decode())); c.subscribe("disc_autorip/#")
        return c, got

    def pump(self, c, got, until, seconds=15):
        end = time.monotonic() + seconds
        while time.monotonic() < end and not until(got): c.loop(0.2)

    def test_bridge_through_nc(self):
        i = Install(extra=f"[mqtt]\nenabled = true\nhost = 127.0.0.1\nport = {self.port}\nnode_id = relay_node\n")
        self.addCleanup(i.cleanup)
        tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, tmp, True)
        env = dict(os.environ, DISC_AUTORIP_HOME=i.T, DISC_AUTORIP_NC=shutil.which("nc"), PYTHONDONTWRITEBYTECODE="1",
                   TMPDIR=tmp)
        c, got = self.watcher()
        sh = subprocess.Popen(["/bin/sh", os.path.join(SCRIPTS, "mqtt-relay.sh"), sys.executable, "-I",
                               os.path.join(ROOT, "autorip.py")], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True)
        try:
            self.pump(c, got, lambda g: any(t == "disc_autorip/relay_node/state" for t, _ in g))
            self.assertIn(("disc_autorip/relay_node/availability", "online"), got)
            c.publish("disc_autorip/relay_node/set/mode", "quick")
            self.pump(c, got, lambda g: any(t == "disc_autorip/relay_node/state" and '"quick"' in p for t, p in g))
            self.assertTrue(any(t == "disc_autorip/relay_node/state" and '"quick"' in p for t, p in got))
            self.assertIsNone(sh.poll())
        finally:
            sh.send_signal(signal.SIGTERM)
            out = sh.communicate(timeout=20)[0]
        # the connection went with it: the broker announces the bridge offline (its last will)
        self.pump(c, got, lambda g: g[-1] == ("disc_autorip/relay_node/availability", "offline"))
        self.assertEqual(got[-1], ("disc_autorip/relay_node/availability", "offline"), out)
        self.assertEqual(os.listdir(tmp), [])                   # the pipes were cleaned up
        c.disconnect()

    def test_ends_when_the_broker_is_unreachable(self):
        i = Install(extra=f"[mqtt]\nenabled = true\nhost = 127.0.0.1\nport = {free_port()}\n")
        self.addCleanup(i.cleanup)
        env = dict(os.environ, DISC_AUTORIP_HOME=i.T, DISC_AUTORIP_NC=shutil.which("nc"))
        r = subprocess.run(["/bin/sh", os.path.join(SCRIPTS, "mqtt-relay.sh"), sys.executable, "-I",
                            os.path.join(ROOT, "autorip.py")], env=env, timeout=60, capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)        # launchd starts it again
        with open(os.path.join(i.T, "state", "mqtt_status.json")) as f: self.assertFalse(json.load(f)["connected"])

    def test_idles_when_mqtt_is_off(self):
        i = Install(); self.addCleanup(i.cleanup)
        env = dict(os.environ, DISC_AUTORIP_HOME=i.T, DISC_AUTORIP_RELAY_IDLE="0")
        r = subprocess.run(["/bin/sh", os.path.join(SCRIPTS, "mqtt-relay.sh"), sys.executable, "-I",
                            os.path.join(ROOT, "autorip.py")], env=env, timeout=60, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
