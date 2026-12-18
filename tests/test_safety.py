"""Safety rules: nothing interrupts a running rip, the disc history is never overwritten or lost, the administrator
prompt only ever unlocks the optical drive, and older keychain setups keep working.
Run: python3 -m unittest discover tests"""
import fcntl, json, os, shutil, stat, subprocess, sys, tempfile, threading, time, unittest
import urllib.request
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import Facade, load  # noqa: E402


def write(p, text):
    with open(p, "w") as f: f.write(text)

def read_json(p):
    with open(p) as f: return json.load(f)


class Install:
    """A throwaway data folder (DISC_AUTORIP_HOME) with its own config.ini and a freshly loaded disc_autorip package,
    seen through one namespace (A) the way the single-file autorip.py was."""
    def __init__(self, extra=""):
        self.T = tempfile.mkdtemp()
        os.makedirs(f"{self.T}/state")
        self.state = f"{self.T}/state/processed.json"
        self.lock = f"{self.T}/state/autorip.lock"
        text = (f"[general]\nenabled = true\ndry_run = true\nstate_file = {self.state}\n"
                f"lock_file = {self.lock}\nlog_file = {self.T}/autorip.log\n" + extra)
        pkg, _ = load(text, self.T)
        self.env = dict(os.environ, DISC_AUTORIP_HOME=self.T, AUTORIP_HOME=self.T)
        self.A = Facade(pkg)
        self.A.notify = lambda *a, **k: None

    def hold_rip_lock(self):
        f = open(self.lock, "a"); fcntl.flock(f, fcntl.LOCK_EX); return f  # noqa: SIM115 (caller closes it)

    def cleanup(self): shutil.rmtree(self.T, ignore_errors=True)


class StateFile(unittest.TestCase):
    def setUp(self):
        self.i = Install(); self.A = self.i.A
        import autorip_settings as S
        self.S = S; self._sf = S.state_file; S.state_file = lambda: self.i.state

    def tearDown(self):
        self.S.state_file = self._sf; self.i.cleanup()

    def test_result_saved_after_a_requeue_keeps_the_requeue(self):
        write(self.i.state, json.dumps({"discA": {"result": "tv-review"}, "discB": {"result": "ripped"}}))
        # a rip of discC is running; meanwhile the settings screen re-queues discA
        with mock.patch("subprocess.run"):
            self.assertTrue(self.S.requeue("discA"))
        self.A.record_result("discC", {"result": "ripped"})   # the rip finishes
        st = read_json(self.i.state)
        self.assertNotIn("discA", st)
        self.assertEqual(set(st), {"discB", "discC"})

    def test_requeue_waits_for_the_ripper_lock(self):
        write(self.i.state, json.dumps({"discA": {}}))
        t0 = time.time(); done = []
        with self.A.state_lock(self.i.state):
            th = threading.Thread(target=lambda: done.append(self.S.requeue("discA")))
            with mock.patch("subprocess.run"):
                th.start(); time.sleep(0.3)
                self.assertEqual(done, [])          # still waiting
            # (lock released here)
        th.join(5)
        self.assertEqual(done, [True]); self.assertGreaterEqual(time.time() - t0, 0.3)

    def test_corrupt_history_is_kept_and_blocks_ripping(self):
        write(self.i.state, '{"discA": {"result": "ripped"}, ')   # truncated
        with self.assertRaises(self.A.StateCorrupt) as cm:
            self.A.load_state()
        self.assertTrue(cm.exception.new_backup)
        backups = [f for f in os.listdir(f"{self.i.T}/state") if ".corrupt-" in f]
        self.assertEqual(len(backups), 1)
        with self.assertRaises(self.A.StateCorrupt) as cm:    # the next poll: no second copy, no second alert
            self.A.load_state()
        self.assertFalse(cm.exception.new_backup)
        self.assertEqual(len([f for f in os.listdir(f"{self.i.T}/state") if ".corrupt-" in f]), 1)
        with self.assertRaises(self.A.StateCorrupt):
            self.A.record_result("discB", {"result": "ripped"})
        with open(self.i.state) as f: self.assertEqual(f.read(), '{"discA": {"result": "ripped"}, ')
        self.A.disc_present_quick = lambda: self.fail("must not look for a disc with a corrupt history")
        self.A.start_hold = lambda *a: None
        self.assertEqual(self.A.run_trigger(), 1)
        self.assertFalse(self.S.requeue("discA"))
        self.assertEqual(self.S.recent_discs(), [])


class RawAccess(unittest.TestCase):
    def setUp(self):
        self.i = Install(); self.A = self.i.A
        self.calls = []

    def tearDown(self): self.i.cleanup()

    def fake_run(self, plist):
        def run(cmd, *a, **k):
            self.calls.append(cmd)
            out = self.A.plistlib.dumps(plist) if cmd[:2] == ["diskutil", "info"] else b""
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr=b"")
        return run

    def devices(self):
        real = os.stat
        def fake(p, *a, **k):
            if str(p).startswith("/dev/"): return os.stat_result((stat.S_IFBLK | 0o640,) + (0,) * 9)
            return real(p, *a, **k)
        return mock.patch.object(self.A.os, "stat", fake)

    def test_refuses_a_device_that_is_not_the_optical_drive(self):
        self.A.optical_disk = lambda: "/dev/disk4"
        with mock.patch.object(self.A.subprocess, "run", self.fake_run({})), self.devices():
            self.assertFalse(self.A.request_raw_access("/dev/disk2"))
            self.assertFalse(self.A.request_raw_access("/dev/rdisk0"))
        self.assertFalse(any(c[0] == "osascript" for c in self.calls))

    def test_refuses_when_diskutil_does_not_report_optical_media(self):
        self.A.optical_disk = lambda: "/dev/disk4"
        hd = {"DeviceIdentifier": "disk4", "WholeDisk": True, "MediaName": "APPLE SSD", "Content": "GUID_partition_scheme"}
        with mock.patch.object(self.A.subprocess, "run", self.fake_run(hd)), self.devices():
            self.assertFalse(self.A.request_raw_access("/dev/rdisk4"))
        self.assertFalse(any(c[0] == "osascript" for c in self.calls))

    def test_asks_for_the_optical_disc(self):
        self.A.optical_disk = lambda: "/dev/disk4"
        bd = {"DeviceIdentifier": "disk4", "WholeDisk": True, "OpticalMediaType": "BD-ROM", "MediaName": "BD-RE"}
        with mock.patch.object(self.A.subprocess, "run", self.fake_run(bd)), self.devices(), \
                mock.patch.dict(os.environ, {"USER": "someone"}):
            ok, why = self.A.is_optical_device("/dev/rdisk4")
            self.assertTrue(ok, why)
            self.A.request_raw_access("/dev/rdisk4")
        self.assertTrue(any(c[0] == "osascript" for c in self.calls))


class Keychain(unittest.TestCase):
    def test_ha_token_falls_back_to_the_old_account_entry(self):
        i = Install("[notify]\nha_token_keychain_service = ha-token\n")
        try:
            def run(cmd, *a, **k):
                found = "-a" in cmd and cmd[cmd.index("-a") + 1] == "ha" and "-s" not in cmd
                return subprocess.CompletedProcess(cmd, 0 if found else 44, stdout="old-token\n" if found else "")
            with mock.patch.object(i.A.subprocess, "run", run):
                self.assertEqual(i.A.ha_token(), "old-token")
        finally:
            i.cleanup()


class FakeKeychain:
    """Enough of /usr/bin/security for the share password: internet passwords keyed by (server, account, protocol)."""
    def __init__(self, items, fail_add=False):
        self.items = dict(items); self.fail_add = fail_add

    @staticmethod
    def opts(args, flags=("-w", "-U")):
        o, i = {}, 0
        while i < len(args):
            if args[i].startswith("-") and args[i] not in flags and i + 1 < len(args):
                o.setdefault(args[i], []).append(args[i + 1]); i += 2
            else:
                o[args[i]] = [True]; i += 1
        return o

    def matches(self, o):
        return [k for k in self.items if k[0] == o["-s"][0] and ("-a" not in o or k[1] == o["-a"][0])
                and ("-r" not in o or k[2] == o["-r"][0])]

    def run(self, cmd, *a, **k):
        import shlex
        if cmd[:2] == ["security", "-i"]:
            line = k["input"].splitlines()[0]
            args = shlex.split(line); o = self.opts(args[1:], flags=("-U",))
            if not self.fail_add:
                self.items[(o["-s"][0], o["-a"][0], o["-r"][0])] = o["-w"][0]
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        o = self.opts(cmd[2:]); hits = self.matches(o)
        if cmd[1] == "find-internet-password":
            out = (self.items[hits[0]] + "\n") if hits and "-w" in o else ""
            return subprocess.CompletedProcess(cmd, 0 if hits else 44, stdout=out, stderr="")
        if cmd[1] == "delete-internet-password":
            if hits: del self.items[hits[0]]
            return subprocess.CompletedProcess(cmd, 0 if hits else 44, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")


class ShareKeychain(unittest.TestCase):
    SAFARI = ("10.0.0.2", "media", "htps")     # the NAS's web admin login, saved by Safari
    FINDER = ("10.0.0.2", "media", "smb ")

    def setUp(self):
        import autorip_settings as S
        self.S = S; self.T = tempfile.mkdtemp(); self.old = S.CONFIG; S.CONFIG = f"{self.T}/config.ini"
        write(S.CONFIG, "[nas]\ntype = smb\nserver = 10.0.0.2\nshare = m\nuser = media\n")

    def tearDown(self):
        self.S.CONFIG = self.old; shutil.rmtree(self.T)

    def save(self, kc, existing=""):
        with mock.patch.object(self.S.subprocess, "run", kc.run), mock.patch.object(self.S, "busy", lambda: True):
            return self.S.keychain_save("nas_password", "new-pw", existing=existing)

    def test_replace_never_touches_the_safari_login(self):
        kc = FakeKeychain({self.SAFARI: "web-pw", self.FINDER: "old-pw"})
        ok, msg = self.save(kc)
        self.assertIsNone(ok)                     # asks first
        ok, msg = self.save(kc, "replace")
        self.assertTrue(ok, msg)
        self.assertEqual(kc.items, {self.SAFARI: "web-pw", self.FINDER: "new-pw"})

    def test_only_a_safari_login_is_not_an_existing_share_password(self):
        kc = FakeKeychain({self.SAFARI: "web-pw"})
        ok, msg = self.save(kc)                   # no question: there is no SMB entry
        self.assertTrue(ok, msg)
        self.assertEqual(kc.items, {self.SAFARI: "web-pw", self.FINDER: "new-pw"})
        i = Install("[nas]\ntype = smb\nserver = 10.0.0.2\nshare = m\nuser = media\n")
        try:
            with mock.patch.object(i.A.subprocess, "run", FakeKeychain({self.SAFARI: "web-pw"}).run):
                self.assertFalse(i.A.smb_password_saved())
            with mock.patch.object(i.A.subprocess, "run", FakeKeychain({self.FINDER: "x"}).run):
                self.assertTrue(i.A.smb_password_saved())
        finally:
            i.cleanup()

    def test_failed_save_after_replace_says_the_old_entry_is_gone(self):
        kc = FakeKeychain({self.FINDER: "old-pw"}, fail_add=True)
        ok, msg = self.save(kc, "replace")
        self.assertFalse(ok); self.assertIn("old entry was already removed", msg)


class NeverDuringARip(unittest.TestCase):
    def setUp(self): self.i = Install()
    def tearDown(self): self.i.cleanup()

    def test_cli_refuses_while_the_rip_lock_is_held(self):
        held = self.i.hold_rip_lock()
        try:
            for flag in ("--install-agent", "--uninstall-agent", "--setup-recovery", "--check-permissions",
                         "--test-library"):
                r = subprocess.run([sys.executable, os.path.join(ROOT, "autorip.py"), flag], capture_output=True,
                                   text=True, env=self.i.env, timeout=60)
                self.assertEqual(r.returncode, 75, flag + r.stdout + r.stderr)
                self.assertIn("rip is running", r.stdout)
        finally:
            held.close()

    def server(self):
        """Start the settings server on this install. Returns (S, post, stop)."""
        import autorip_settings as S
        old = S.CONFIG; S.CONFIG = f"{self.i.T}/config.ini"
        write(S.CONFIG, f"[general]\nlock_file = {self.i.lock}\n[nas]\ntype = folder\nlibrary_folder = {self.i.T}\n"
                        "[agent]\nlabel = local.test\npoll_interval_sec = 60\n")
        srv = S.Server(("127.0.0.1", 0), S.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        def post(path, body):
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(),
                                         headers={"X-Token": S.TOKEN, "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=60) as r: return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                with e: return e.code, json.loads(e.read())   # closed, so Python 3.15 doesn't warn
        def stop():
            srv.shutdown(); srv.server_close(); S.CONFIG = old
        return S, post, stop

    def test_settings_screen_refuses_while_busy(self):
        S, post, stop = self.server()
        held = self.i.hold_rip_lock()
        try:
            self.assertTrue(S.busy())
            for name in ("install_agent", "uninstall_agent", "permissions", "test_library"):
                code, body = post("/api/action", {"name": name})
                self.assertEqual(code, 409, body); self.assertIn("rip is running", body["error"])
            for change in ({"agent.poll_interval_sec": "120"}, {"recovery.retry_count": "5"}):
                code, body = post("/api/config", {"values": change})
                self.assertEqual(code, 409, body)
            with open(S.CONFIG) as f: self.assertIn("poll_interval_sec = 60", f.read())
        finally:
            held.close(); stop()

    def test_rip_starting_mid_save_rolls_the_change_back(self):
        """busy() was false, but a rip took the lock before autorip.py could: nothing is stopped, the settings
        server itself never calls launchctl, config.ini goes back, and the answer is 409, not 200."""
        S, post, stop = self.server()
        home = tempfile.mkdtemp(); os.makedirs(f"{home}/Library/LaunchAgents")
        write(f"{home}/Library/LaunchAgents/local.test.plist", "<plist/>")
        with open(S.CONFIG) as f: before = f.read()
        calls = []
        try:
            with mock.patch.dict(os.environ, {"HOME": home}), \
                    mock.patch.object(S, "run_autorip", lambda *a, **k: (calls.append(a), (75, S.BUSY_MSG))[1]), \
                    mock.patch.object(S.subprocess, "run", lambda cmd, *a, **k: self.fail(f"settings ran {cmd}")):
                code, body = post("/api/config", {"values": {"agent.label": "local.renamed"}})
            self.assertEqual(code, 409, body)
            self.assertEqual(calls, [("--install-agent", "--replace-label", "local.test")])
            with open(S.CONFIG) as f: self.assertEqual(f.read(), before)
            self.assertTrue(os.path.exists(f"{home}/Library/LaunchAgents/local.test.plist"))
            with mock.patch.dict(os.environ, {"HOME": home}), \
                    mock.patch.object(S, "run_autorip", lambda *a, **k: (1, "launchctl bootstrap failed: x")):
                code, body = post("/api/config", {"values": {"agent.poll_interval_sec": "90"}})
            self.assertEqual(code, 500, body)
            with open(S.CONFIG) as f: self.assertEqual(f.read(), before)
        finally:
            stop(); shutil.rmtree(home)


class AgentInstall(unittest.TestCase):
    def setUp(self):
        self.i = Install(); self.A = self.i.A
        self.home = tempfile.mkdtemp(); os.makedirs(f"{self.home}/Library/LaunchAgents")
        self.env = mock.patch.dict(os.environ, {"HOME": self.home}); self.env.start()
        self.calls = []

    def tearDown(self):
        self.env.stop(); self.i.cleanup(); shutil.rmtree(self.home)

    def launchctl(self, fail_bootstrap_of=None):
        def run(cmd, *a, **k):
            self.calls.append(cmd)
            bad = cmd[:2] == ["launchctl", "bootstrap"] and cmd[-1] == fail_bootstrap_of
            return subprocess.CompletedProcess(cmd, 1 if bad else 0, stdout="", stderr="boom" if bad else "")
        return mock.patch.object(self.A.subprocess, "run", run)

    def test_refuses_an_app_running_from_a_disk_image_or_translocated(self):
        for exe in ("/Volumes/disc-autorip/disc-autorip.app/Contents/MacOS/disc-autorip",
                    "/private/var/folders/xy/T/AppTranslocation/1234/d/disc-autorip.app/Contents/MacOS/disc-autorip"):
            self.A.APP_EXEC = exe
            with self.launchctl():
                ok, msg = self.A.install_agent()
            self.assertFalse(ok); self.assertIn("Applications", msg); self.assertEqual(self.calls, [])
        self.A.APP_EXEC = "/Applications/disc-autorip.app/Contents/MacOS/disc-autorip"
        self.assertEqual(self.A.app_location_problem(), "")

    def test_renamed_job_replaces_the_old_one_only_once_the_new_one_loads(self):
        old = f"{self.home}/Library/LaunchAgents/local.old.plist"; write(old, "<plist/>")
        new = self.A.agent_plist()
        with self.launchctl(fail_bootstrap_of=new):
            ok, msg = self.A.install_agent("local.old")
        self.assertFalse(ok); self.assertTrue(os.path.exists(old)); self.assertFalse(os.path.exists(new))
        self.assertIn(["launchctl", "bootstrap", f"gui/{os.getuid()}", old], self.calls)   # old job put back
        self.calls.clear()
        with self.launchctl():
            ok, msg = self.A.install_agent("local.old")
        self.assertTrue(ok, msg); self.assertFalse(os.path.exists(old)); self.assertTrue(os.path.exists(new))


class Helpers(unittest.TestCase):
    def setUp(self): self.i = Install(); self.A = self.i.A
    def tearDown(self): self.i.cleanup()

    def test_episode_count_override(self):
        A = self.A
        eps = [{"id": 0, "secs": 1400, "bytes": 1, "segments": frozenset({1})},
               {"id": 1, "secs": 2800, "bytes": 1, "segments": frozenset({2, 3})}]
        A.apply_episode_count(eps, 4)
        self.assertEqual([A.episode_units(e) for e in eps], [1, 3])
        A.apply_episode_count(eps, 1)        # fewer than the titles on the disc: ignored
        self.assertEqual([A.episode_units(e) for e in eps], [1, 3])
        A.apply_episode_count(eps, 2)        # every title is a single episode
        self.assertEqual([A.episode_units(e) for e in eps], [1, 1])

    def test_finds_mkvmerge_in_the_mkvtoolnix_app(self):
        home = tempfile.mkdtemp()
        try:
            for v in ("MKVToolNix-87.0.app", "MKVToolNix-92.0.app"):
                d = f"{home}/Applications/{v}/Contents/MacOS"; os.makedirs(d)
                write(f"{d}/mkvmerge", "#!/bin/sh\n"); os.chmod(f"{d}/mkvmerge", 0o755)
            with mock.patch.dict(os.environ, {"HOME": home, "PATH": "/nonexistent"}), \
                    mock.patch.object(self.A, "BREW_BINS", ("/nonexistent",)):
                self.assertEqual(self.A.find_tool("mkvmerge"), f"{home}/Applications/MKVToolNix-92.0.app/Contents/MacOS/mkvmerge")
        finally:
            shutil.rmtree(home)

    def test_salvage_is_skipped_without_ffmpeg(self):
        self.A.FFMPEG = "/nonexistent/ffmpeg"
        out, cov, note = self.A.ffmpeg_salvage("/x.mkv", f"{self.i.T}/out", 100, "x")
        self.assertIsNone(out); self.assertIn("FFmpeg", note)

    def test_unreadable_history_alerts_once_per_problem(self):
        A, sent = self.A, []
        A.notify = lambda title, msg, *a, **k: sent.append(title)
        write(self.i.state, "{}")
        real_open = open
        def blocked(p, *a, **k):
            if p == self.i.state: raise PermissionError(1, "Operation not permitted", p)
            return real_open(p, *a, **k)
        A.open = blocked
        try:
            for _ in range(3):
                with self.assertRaises(A.StateCorrupt) as cm: A.load_state()
                self.assertTrue(cm.exception.blocked)
                self.assertIn("macOS blocked access", str(cm.exception))
                A.state_corrupt_alert(cm.exception)
            self.assertEqual(sent, ["Disc history blocked"])
            def broken(p, *a, **k):   # unreadable for another reason, and no backup can be made
                if p == self.i.state: raise OSError(5, "Input/output error", p)
                return real_open(p, *a, **k)
            A.open = broken
            for _ in range(2):
                with self.assertRaises(A.StateCorrupt) as cm: A.load_state()
                A.state_corrupt_alert(cm.exception)
            self.assertEqual(sent, ["Disc history blocked", "Disc history unreadable"])
        finally:
            del A.open

    def test_stable_python_prefers_the_unversioned_link(self):
        A = self.A
        cellar = "/opt/homebrew/Cellar/python@3.12/3.12.7_1/Frameworks/Python.framework/Versions/3.12/bin/python3.12"
        links = {"/opt/homebrew/bin/python3": cellar}
        with mock.patch.object(A.os.path, "realpath", lambda p: links.get(p, p)), \
                mock.patch.object(A.os, "access", lambda p, m: p in links or p == cellar):
            self.assertEqual(A.stable_python(cellar), "/opt/homebrew/bin/python3")
            self.assertEqual(A.stable_python("/usr/bin/python3"), "/usr/bin/python3")



class ExistingJob(unittest.TestCase):
    """Review round 9, item 15: a config.ini without [agent] label must find a job that was set up by hand under its
    own label, instead of installing a second one beside it."""
    def setUp(self):
        self.home = tempfile.mkdtemp(); self.agents = os.path.join(self.home, "Library", "LaunchAgents")
        os.makedirs(self.agents)
        self.addCleanup(shutil.rmtree, self.home, True)

    def plist(self, label, args):
        import plistlib
        with open(os.path.join(self.agents, label + ".plist"), "wb") as f:
            plistlib.dump({"Label": label, "ProgramArguments": args}, f)

    def label(self, extra=""):
        i = Install(extra); self.addCleanup(i.cleanup)
        with mock.patch.dict(os.environ, {"HOME": self.home}):
            return i.A.pkg.setup.agent_label()

    def test_a_hand_made_job_is_found(self):
        self.plist("com.example.backup", ["/usr/bin/rsync", "-a", "/x", "/y"])            # not ours
        self.plist("com.example.disc-autorip", ["/opt/homebrew/bin/python3", "/Users/x/disc-autorip/autorip.py", "--trigger"])
        self.assertEqual(self.label(), "com.example.disc-autorip")

    def test_the_app_and_homebrew_count_too(self):
        self.plist("com.example.ripper", ["/Applications/disc-autorip.app/Contents/MacOS/disc-autorip", "--trigger"])
        self.assertEqual(self.label(), "com.example.ripper")

    def test_a_saved_label_wins(self):
        self.plist("com.example.disc-autorip", ["/usr/bin/python3", "/x/autorip.py", "--trigger"])
        self.assertEqual(self.label("[agent]\nlabel = my.own.label\n"), "my.own.label")

    def test_nothing_installed_gives_the_default(self):
        self.plist("com.example.other", ["/x/autorip.py", "--check"])                    # not the background job
        self.assertEqual(self.label(), "local.disc-autorip")

if __name__ == "__main__":
    unittest.main()
