"""The Docker image: file secrets, the MakeMKV key, `autorip --serve`, the settings screen's remote (password) mode,
and what the setup check says in a container. Run: python3 -m unittest discover tests"""
import http.client, json, os, signal, stat, subprocess, sys, tempfile, threading, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import ROOT, load


def write(p, text, mode=None):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f: f.write(text)
    if mode: os.chmod(p, mode)

def alive(pid):
    """Running (not gone, and not a zombie waiting for init to reap it)."""
    if os.path.isdir("/proc/self"):
        try:
            with open(f"/proc/{pid}/stat") as f: return f.read().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return False
    r = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)   # macOS: no /proc
    return r.returncode == 0 and bool(r.stdout.strip()) and not r.stdout.strip().startswith("Z")

def read(p):
    with open(p) as f: return f.read()


class Base(unittest.TestCase):
    def setUp(self):
        self.T = tempfile.mkdtemp()
        self.env = {k: os.environ.get(k) for k in ("HOME", "DISC_AUTORIP_SECRETS", "DISC_AUTORIP_LAUNCHER",
                                                   "DISC_AUTORIP_UI_PASSWORD", "MAKEMKV_KEY")}
        for k in self.env: os.environ.pop(k, None)
        os.environ["HOME"] = os.path.join(self.T, "home")
        os.makedirs(os.path.join(self.T, "data"))
        self.A, self.D = load(f"[general]\nlog_file = {self.T}/a.log\n[agent]\npoll_interval_sec = 60\n",
                              os.path.join(self.T, "data"), platform="linux", container=True)

    def tearDown(self):
        for k, v in self.env.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v
        os.environ["DISC_AUTORIP_CONTAINER"] = "0"


class Secrets(Base):
    def test_round_trip_in_private_files(self):
        host = self.A.host
        self.assertTrue(host.CONTAINER)
        ok, _ = host.secret_set("disc-autorip-ha", "tok-1", account="ha")
        self.assertTrue(ok)
        self.assertEqual(host.secret_get("disc-autorip-ha", account="ha"), "tok-1")
        d = host.secrets_dir()
        self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700)
        for n in os.listdir(d): self.assertEqual(stat.S_IMODE(os.stat(os.path.join(d, n)).st_mode), 0o600)
        host.secret_set("disc-autorip-ha", "tok-2", account="ha")             # replaced, not appended
        self.assertEqual(host.secret_get("disc-autorip-ha", account="ha"), "tok-2")

    def test_smb_password_is_per_server_and_user(self):
        host = self.A.host
        host.secret_set("", "pw-a", account="matt", server="nas.local")
        self.assertEqual(host.secret_get("", account="matt", server="nas.local"), "pw-a")
        self.assertEqual(host.secret_get("", account="dale", server="nas.local"), "")

    def test_names_cannot_leave_the_folder(self):
        name = self.A.host._secret_name("../../etc/passwd")
        self.assertNotIn("/", name); self.assertFalse(name.startswith("."))

    def test_secret_from_the_environment(self):
        host = self.A.host
        name = host._secret_name("disc-autorip-tmdb").upper().replace("-", "_").replace(".", "_")
        with mock.patch.dict(os.environ, {f"DISC_AUTORIP_SECRET_{name}": "from-env"}):
            self.assertEqual(host.secret_get("disc-autorip-tmdb"), "from-env")


class MakeMKVKey(Base):
    KEY = "T-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8s9T0u1V2w3X4y5Z6"

    def test_written_replaced_and_private(self):
        serve, host = self.A.serve, self.A.host
        p = host.makemkv_settings_file()
        write(p, 'app_DefaultOutputFileName = "{t}"\napp_Key = "T-old"\n')
        self.assertTrue(serve.makemkv_key(self.KEY))
        lines = read(p).splitlines()
        self.assertIn(f'app_Key = "{self.KEY}"', lines)
        self.assertNotIn('app_Key = "T-old"', lines)
        self.assertIn('app_DefaultOutputFileName = "{t}"', lines)
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        self.assertFalse(serve.makemkv_key(self.KEY))                      # already there: untouched
        self.assertTrue(serve.makemkv_setting("app_UpdateEnable", "0"))
        self.assertIn('app_UpdateEnable = "0"', read(p).splitlines())
        self.assertIn(f'app_Key = "{self.KEY}"', read(p).splitlines())

    def test_from_the_environment_and_bad_values_ignored(self):
        serve, host = self.A.serve, self.A.host
        with mock.patch.dict(os.environ, {"MAKEMKV_KEY": self.KEY}): self.assertTrue(serve.makemkv_key())
        self.assertFalse(serve.makemkv_key('x"; rm -rf / #' + "a" * 20))
        self.assertFalse(serve.makemkv_key("   "))
        self.assertIn(self.KEY, read(host.makemkv_settings_file()))


FAKE_TRIGGER = """#!/bin/sh
# Stands in for `autorip --trigger`: notes the run, whether --serve's pid file was there, then asks for another run.
echo "run $1 pid=$(test -f "$PIDFILE" && echo yes || echo no)" >> "$RUNLOG"
case "$1" in --settings) exec sleep 60 ;; esac
if [ -n "$SLOW" ]; then
  # "MakeMKV": a child that ignores SIGTERM, like a stuck drive read
  sh -c 'trap "" TERM; echo $$ > "$RUNLOG.child"; sleep 30' >/dev/null 2>&1 &
  trap 'echo term >> "$RUNLOG"; exit 143' TERM
  sleep 30 >/dev/null 2>&1 & wait $!
fi
touch "$KICKFILE"
"""

class Serve(Base):
    def fake(self, **env):
        p = os.path.join(self.T, "fake-autorip"); write(p, FAKE_TRIGGER, 0o755)
        self.runlog = os.path.join(self.T, "runs.log")
        os.environ.update(DISC_AUTORIP_LAUNCHER=p, RUNLOG=self.runlog, PIDFILE=self.A.serve.PID_FILE,
                          KICKFILE=self.A.serve.KICK_FILE, **env)
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in ("RUNLOG", "PIDFILE", "KICKFILE", "SLOW")])

    def test_runs_the_trigger_again_when_kicked(self):
        self.fake()
        serve = self.A.serve
        t0 = time.monotonic()
        self.assertEqual(serve.run(max_runs=3, ui=False), 0)
        self.assertLess(time.monotonic() - t0, 20)                  # kicked: didn't wait poll_interval_sec (60 s)
        self.assertEqual(read(self.runlog).splitlines(), ["run --trigger pid=yes"] * 3)
        self.assertFalse(os.path.exists(serve.PID_FILE)); self.assertFalse(serve.running())

    def test_no_rip_starts_while_the_add_on_is_being_restarted(self):
        self.fake()
        serve, addon = self.A.serve, self.A.addon
        def asked(missing):                          # the Supervisor stops the container while serve waits
            serve.STOP[0] = True; return True
        with mock.patch.object(addon, "ADDON", True), mock.patch.object(serve, "RESTART_WAIT", 3), \
             mock.patch.object(addon, "restart_for_drives", side_effect=asked), \
             mock.patch.object(self.A.host, "drives_without_a_device_file", return_value=["sr1 11:1"]):
            serve.run(max_runs=1, ui=False)
        self.assertFalse(os.path.exists(self.runlog))                # the trigger never ran
        serve.STOP[0] = False
        with mock.patch.object(addon, "ADDON", True), mock.patch.object(serve, "RESTART_WAIT", 1), \
             mock.patch.object(addon, "restart_for_drives", return_value=True), \
             mock.patch.object(self.A.host, "drives_without_a_device_file", return_value=["sr1 11:1"]), \
             mock.patch.object(self.A.config, "log") as log:
            serve.run(max_runs=1, ui=False)                          # no restart came: carries on after the wait
        self.assertEqual(read(self.runlog).splitlines(), ["run --trigger pid=yes"])
        self.assertTrue(any("didn't restart" in c.args[0] for c in log.call_args_list))

    def test_one_at_a_time(self):
        serve = self.A.serve
        write(serve.PID_FILE, str(os.getpid()))
        self.assertTrue(serve.running())
        self.assertEqual(serve.run(max_runs=1, ui=False), 1)
        os.remove(serve.PID_FILE)
        write(serve.PID_FILE, "999999999")                          # left over from a killed container
        self.assertFalse(serve.running())

    def test_docker_stop_stops_the_rip_and_exits(self):
        self.fake(SLOW="1")
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from disc_autorip import serve; "
                "sys.exit(serve.run(ui=False))")
        p = subprocess.Popen([sys.executable, "-c", code, ROOT], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True)
        try:
            for _ in range(100):
                if os.path.exists(self.runlog): break
                time.sleep(0.1)
            time.sleep(0.5)
            p.send_signal(signal.SIGTERM)
            out, _ = p.communicate(timeout=20)
        finally:
            if p.poll() is None: p.kill()
        self.assertEqual(p.returncode, 0, out)
        self.assertEqual(read(self.runlog).splitlines(), ["run --trigger pid=yes", "term"])
        self.assertFalse(os.path.exists(self.A.serve.PID_FILE))
        child = int(read(self.runlog + ".child"))
        self.assertFalse(alive(child))                                    # the whole job was stopped

    def test_settings_screen_restarted_and_stopped(self):
        self.fake()
        serve = self.A.serve
        started = []
        real = serve._start_ui
        def start():
            started.append(1)
            proc = real()
            if len(started) == 1: proc.kill(); proc.wait()          # the first one dies at once
            return proc
        with mock.patch.object(serve, "_start_ui", start), mock.patch.object(serve.time, "sleep", lambda s: None):
            serve.run(max_runs=2, ui=True)
        self.assertEqual(len(started), 2)
        ui = [ln for ln in read(self.runlog).splitlines() if ln.startswith("run --settings")]
        self.assertGreaterEqual(len(ui), 1)

    def test_first_start_writes_a_container_config(self):
        import autorip_settings as S
        cfg = os.path.join(self.D, "config.ini"); os.remove(cfg)
        with mock.patch.object(S, "CONFIG", cfg), mock.patch("builtins.print"):
            self.assertTrue(self.A.serve.first_start())
            self.assertFalse(self.A.serve.first_start())              # never overwrites the user's settings
        lines = read(cfg).splitlines()
        for want in ("type = folder", "library_folder = /library", "macos_notification = false",
                     "local_chime = false", "admin_prompt = false"):
            self.assertIn(want, lines)
        self.assertIn("[mqtt]", lines)                                 # the rest of the example is there

    def test_refused_outside_linux(self):
        A, _ = load("[general]\n", platform="darwin")
        self.assertEqual(A.serve.main(), 2)


class SetupInContainer(Base):
    def test_background_job_is_the_container(self):
        setup, serve = self.A.setup, self.A.serve
        self.assertFalse(setup.agent_status()["loaded"])
        write(serve.PID_FILE, str(os.getpid()))
        self.assertTrue(setup.agent_status()["loaded"])
        items = {i["id"]: i for i in setup.check_items()}
        self.assertEqual(items["agent"]["status"], "ok")
        self.assertNotIn("secret_tool", items); self.assertNotIn("notify_send", items)
        ok, msg = setup.install_agent(); self.assertFalse(ok); self.assertIn("container", msg)
        ok, msg = setup.uninstall_agent(); self.assertFalse(ok)
        setup.kick_agent()
        self.assertTrue(os.path.exists(serve.KICK_FILE))
        os.remove(serve.PID_FILE)
        items = {i["id"]: i for i in setup.check_items()}
        self.assertEqual(items["agent"]["status"], "missing")
        self.assertIn("--serve", items["agent"]["fix"])

    def test_library_must_be_mounted_in(self):
        A = self.A
        lib = os.path.join(self.T, "library"); os.makedirs(lib)
        A.config.CFG.set("nas", "type", "folder") if A.config.CFG.has_section("nas") else A.config.CFG.read_dict(
            {"nas": {"type": "folder"}})
        A.config.CFG.set("nas", "library_folder", lib)
        with mock.patch.object(A.host, "on_a_mount", return_value=False):
            item = {i["id"]: i for i in A.setup.check_items()}["library"]
            self.assertEqual(item["status"], "missing"); self.assertIn("-v /path/to/library:", item["fix"])
            self.assertFalse(A.library.mount_nas())                 # rips wait in staging, not in the container layer
        with mock.patch.object(A.host, "on_a_mount", return_value=True):
            self.assertEqual({i["id"]: i for i in A.setup.check_items()}["library"]["status"], "ok")
            self.assertTrue(A.library.mount_nas())
        lib_parent = os.path.dirname(lib)                            # a mount anywhere above the folder counts
        with mock.patch.object(A.host.os.path, "ismount", side_effect=lambda p: p == os.path.realpath(lib_parent)):
            self.assertTrue(A.host.on_a_mount(os.path.join(lib, "Movies")))
        with mock.patch.object(A.host.os.path, "ismount", return_value=False):
            self.assertFalse(A.host.on_a_mount(lib))                 # only the container's own layer

    def fake_sys(self):
        """/sys/block with a drive (sr0, its sg1) and a USB disk (sdb, sg0) that must be left alone."""
        sysb = os.path.join(self.T, "sys", "block")
        write(os.path.join(sysb, "sr0", "dev"), "11:0\n")
        write(os.path.join(sysb, "sr0", "device", "scsi_generic", "sg1", "dev"), "21:1\n")
        write(os.path.join(sysb, "sdb", "dev"), "8:16\n")
        write(os.path.join(sysb, "sdb", "device", "scsi_generic", "sg0", "dev"), "21:0\n")
        dev = os.path.join(self.T, "dev"); os.makedirs(dev)
        return sysb, dev

    def test_drive_plugged_in_after_the_start(self):
        host = self.A.host
        sysb, dev = self.fake_sys()
        made = []
        with mock.patch.object(host, "SYS_BLOCK", sysb), mock.patch.object(host, "DEV_DIR", dev), \
             mock.patch.object(host.os, "geteuid", return_value=0), \
             mock.patch.object(host, "_make_node", lambda p, k, n, log: made.append((p, k, n)) or True), \
             mock.patch.object(host.config, "log") as log:
            self.assertEqual(host.make_drive_nodes(), ["sr0", "sg1"])
        self.assertEqual(made, [(os.path.join(dev, "sr0"), stat.S_IFBLK, (11, 0)),
                                (os.path.join(dev, "sg1"), stat.S_IFCHR, (21, 1))])     # not the USB disk's sg0
        self.assertIn("/dev/sr0, /dev/sg1", log.call_args[0][0])
        with mock.patch.object(host.os, "geteuid", return_value=1000):
            self.assertEqual(host.make_drive_nodes(), [])                   # PUID set: not root, nothing to do

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0 and sys.platform.startswith("linux"),
                         "creating device files needs root on Linux")
    def test_device_files_are_made_once_and_remade_when_the_numbers_change(self):
        host = self.A.host
        sysb, dev = self.fake_sys()
        log = mock.Mock()
        p = os.path.join(dev, "sr0")
        try:
            self.assertTrue(host._make_node(p, stat.S_IFBLK, (11, 0), log))
        except AssertionError:
            if log.called and "Operation not permitted" in log.call_args[0][0]: self.skipTest("no CAP_MKNOD here")
            raise
        st = os.stat(p)
        self.assertTrue(stat.S_ISBLK(st.st_mode)); self.assertEqual((os.major(st.st_rdev), os.minor(st.st_rdev)), (11, 0))
        self.assertFalse(host._make_node(p, stat.S_IFBLK, (11, 0), log))      # already right
        self.assertTrue(host._make_node(p, stat.S_IFBLK, (11, 1), log))       # another drive took the name
        self.assertEqual(os.minor(os.stat(p).st_rdev), 1)

    def test_which_drives_have_no_device_file(self):
        host = self.A.host
        sysb, dev = self.fake_sys()
        with mock.patch.object(host, "SYS_BLOCK", sysb), mock.patch.object(host, "DEV_DIR", dev):
            self.assertEqual(host.drives_without_a_device_file(), ["sr0 11:0", "sg1 21:1"])
            with mock.patch.object(host, "_node_ok", lambda p, k, n: p.endswith("sr0")):
                self.assertEqual(host.drives_without_a_device_file(), ["sg1 21:1"])
        # mknod refused (no CAP_MKNOD): said once, not every minute
        log = mock.Mock()
        with mock.patch.object(host.os, "mknod", side_effect=PermissionError(1, "Operation not permitted")):
            for _ in range(3): self.assertFalse(host._make_node(os.path.join(dev, "sr0"), stat.S_IFBLK, (11, 0), log))
        self.assertEqual(log.call_count, 1); self.assertIn("Operation not permitted", log.call_args[0][0])

    def test_stop_grace(self):
        serve = self.A.serve
        for env, want in ((None, 5), ("40", 40), ("0", 1), ("9999", 280), ("soon", 5)):
            with mock.patch.dict(os.environ, {} if env is None else {"DISC_AUTORIP_STOP_GRACE": env}):
                if env is None: os.environ.pop("DISC_AUTORIP_STOP_GRACE", None)
                self.assertEqual(serve.stop_grace(), want)

    def test_makemkv_key_advice(self):
        A = self.A
        with mock.patch.object(A.config, "MKV", sys.executable), mock.patch.object(A.run, "_makemkv_key_set",
                                                                                   return_value=False):
            item = {i["id"]: i for i in A.setup.check_items()}["makemkv_key"]
        self.assertIn("MAKEMKV_KEY", item["fix"])

    def test_home_assistant_device_id_survives_recreating_the_container(self):
        ha = self.A.homeassistant
        with mock.patch.object(ha.socket, "gethostname", return_value="c1d32fd0394a"):
            self.assertEqual(ha.node_id(), "disc_autorip")
            self.assertEqual(ha.node_id("drive_2"), "drive_2")

    def test_bluray_by_size_when_udev_knows_nothing(self):
        host = self.A.host
        empty = subprocess.CompletedProcess([], 0, stdout="DEVNAME=/dev/sr0\n", stderr="")
        with mock.patch.object(host.subprocess, "run", return_value=empty), \
             mock.patch.object(host, "disc_size_bytes", return_value=25_000_000_000):
            self.assertTrue(host.is_bluray("/dev/sr0"))
        with mock.patch.object(host.subprocess, "run", return_value=empty), \
             mock.patch.object(host, "disc_size_bytes", return_value=7_900_000_000):
            self.assertFalse(host.is_bluray("/dev/sr0"))
        udev = subprocess.CompletedProcess([], 0, stdout="ID_CDROM_MEDIA=1\nID_CDROM_MEDIA_DVD=1\n", stderr="")
        with mock.patch.object(host.subprocess, "run", return_value=udev), \
             mock.patch.object(host, "disc_size_bytes", return_value=25_000_000_000):
            self.assertFalse(host.is_bluray("/dev/sr0"))             # udev knows: trust it


class RemoteSettings(unittest.TestCase):
    """The settings screen as the Docker image runs it: --listen, behind a password."""
    PW = "correct horse battery"

    def setUp(self):
        import autorip_settings as S
        self.S = S
        self.saved = dict(S.REMOTE)
        S.REMOTE.update(on=True, password=self.PW, sessions={}, fails={})
        self.srv = S.Server(("127.0.0.1", 0), S.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_address[1]

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        self.S.REMOTE.clear(); self.S.REMOTE.update(self.saved)

    def req(self, method, path, body=None, headers=None, form=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {"Host": "homeassistant.local:8765"}                      # any name: it's reached over the network
        h.update(headers or {})
        data = None
        if form is not None:
            data = form.encode(); h["Content-Type"] = "application/x-www-form-urlencoded"
        elif body is not None:
            data = json.dumps(body).encode(); h["Content-Type"] = "application/json"
        c.request(method, path, body=data, headers=h)
        r = c.getresponse(); out = r.read().decode(); c.close()
        return r.status, dict((k.lower(), v) for k, v in r.getheaders()), out

    def login(self, pw):
        from urllib.parse import quote
        return self.req("POST", "/login", form="password=" + quote(pw))

    def test_sign_in_then_use_the_api(self):
        S = self.S
        code, _, page = self.req("GET", "/")
        self.assertEqual(code, 200); self.assertIn("Sign in", page); self.assertNotIn(S.TOKEN, page)
        code, _, _ = self.req("POST", "/api/action", {"name": "check"}, {"X-Token": S.TOKEN})
        self.assertEqual(code, 403)                                   # the token alone isn't enough
        code, _, page = self.login("wrong")
        self.assertEqual(code, 403); self.assertIn("Wrong password", page)
        code, h, _ = self.login(self.PW)
        self.assertEqual(code, 303)
        cookie = h["set-cookie"]
        for part in ("HttpOnly", "SameSite=Strict", "Path=/"): self.assertIn(part, cookie)
        jar = {"Cookie": cookie.split(";")[0]}
        code, _, page = self.req("GET", "/", headers=jar)
        self.assertEqual(code, 200); self.assertIn(S.TOKEN, page)
        code, _, out = self.req("POST", "/api/action", {"name": "update_check"}, dict(jar, **{"X-Token": "nope"}))
        self.assertEqual(code, 403)                                   # the cookie alone isn't enough either
        code, _, out = self.req("GET", "/api/job/abc", headers=dict(jar, **{"X-Token": S.TOKEN}))
        self.assertEqual(code, 404)                                   # signed in: past the check, to the handler
        code, _, _ = self.req("POST", "/api/action", {"name": "quit"}, dict(jar, **{"X-Token": S.TOKEN}))
        self.assertEqual(code, 200)
        code, _, _ = self.req("GET", "/", headers=jar)
        self.assertEqual(code, 200)                                   # quit doesn't stop it in remote mode

    def test_forged_and_expired_sessions(self):
        S = self.S
        code, _, page = self.req("GET", "/", headers={"Cookie": f"{S.COOKIE}=made-up"})
        self.assertIn("Sign in", page)
        _, h, _ = self.login(self.PW)
        sid = h["set-cookie"].split(";")[0].split("=", 1)[1]
        S.REMOTE["sessions"][sid] = time.time() - 1
        code, _, page = self.req("GET", "/", headers={"Cookie": f"{S.COOKIE}={sid}"})
        self.assertIn("Sign in", page)

    def test_too_many_wrong_passwords(self):
        for _ in range(5): self.assertEqual(self.login("nope")[0], 403)
        code, _, page = self.login(self.PW)
        self.assertEqual(code, 429); self.assertIn("Try again", page)
        self.S.REMOTE["fails"].clear()
        self.assertEqual(self.login(self.PW)[0], 303)

    def test_password_from_env_or_made_up_once(self):
        S = self.S
        store = {}
        with mock.patch.object(S.host, "secret_get", lambda name: store.get(name, "")), \
             mock.patch.object(S.host, "secret_set", lambda name, v: (store.__setitem__(name, v), (True, ""))[1]), \
             mock.patch("builtins.print") as out:
            with mock.patch.dict(os.environ, {"DISC_AUTORIP_UI_PASSWORD": "mine"}):
                self.assertEqual(S.ui_password(), "mine")
            os.environ.pop("DISC_AUTORIP_UI_PASSWORD", None)
            first = S.ui_password()
            self.assertGreaterEqual(len(first), 12)
            self.assertEqual(S.ui_password(), first)                  # saved, not made up again
            self.assertEqual(out.call_count, 1)                        # and printed only when made


if __name__ == "__main__":
    unittest.main()
