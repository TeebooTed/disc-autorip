"""The Linux code paths, run against stand-in commands (secret-tool, systemctl, notify-send, eject, udisksctl)
and a stand-in /sys/block, so they can be tested on any machine without a drive."""
import json, os, stat, subprocess, sys, tempfile, unittest
from _support import load, read, write

FAKES = {
    # secret-tool: a JSON file stands in for the keyring
    "secret-tool": r'''#!/usr/bin/env python3
import json, os, sys
db = os.environ["FAKE_KEYRING"]
try: store = json.load(open(db))
except Exception: store = {}
cmd, args = sys.argv[1], sys.argv[2:]
if cmd == "store":
    i = args.index("--label"); args = args[:i] + args[i + 2:]
key = json.dumps(args)
if cmd == "store": store[key] = sys.stdin.read()
elif cmd == "lookup":
    if key not in store: sys.exit(1)
    sys.stdout.write(store[key])
elif cmd == "clear": store.pop(key, None)
json.dump(store, open(db, "w"))
''',
    # systemctl --user: remembers which timers are enabled
    "systemctl": r'''#!/usr/bin/env python3
import os, sys
log = os.environ["FAKE_LOG"]; open(log, "a").write("systemctl " + " ".join(sys.argv[1:]) + "\n")
on = os.path.join(os.path.dirname(log), "enabled-" )
a = [x for x in sys.argv[1:] if x not in ("--user", "--quiet", "--now", "--no-block")]
if a[0] == "enable": open(on + a[1], "w").close()
elif a[0] == "disable":
    try: os.remove(on + a[1])
    except OSError: pass
elif a[0] == "is-active": sys.exit(0 if os.path.exists(on + a[1]) else 3)
''',
    "notify-send": '#!/bin/sh\necho "notify-send $*" >> "$FAKE_LOG"\n',
    # eject: empties the stand-in drive
    "eject": '#!/bin/sh\necho "eject $*" >> "$FAKE_LOG"\necho 0 > "$FAKE_SYSBLOCK/sr0/size"\n',
    "udisksctl": r'''#!/bin/sh
echo "udisksctl $*" >> "$FAKE_LOG"
case "$1" in
  loop-setup) echo "Mapped file $4 as /dev/loop7." ;;
  mount) mkdir -p "$FAKE_MNT"; echo "Mounted /dev/loop7 at $FAKE_MNT" ;;
esac
''',
}

class Linux(unittest.TestCase):
    def setUp(self):
        self.T = T = tempfile.mkdtemp()
        self.bin = os.path.join(T, "bin"); os.makedirs(self.bin)
        for n, body in FAKES.items():
            p = os.path.join(self.bin, n)
            with open(p, "w") as f: f.write(body)
            os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)
        self.sysblock = os.path.join(T, "sys", "block"); os.makedirs(os.path.join(self.sysblock, "sr0"))
        self.dev = os.path.join(T, "sr0"); write(self.dev, "")
        self.log = os.path.join(T, "calls.log"); write(self.log, "")
        self.env = {k: os.environ.get(k) for k in ("PATH", "FAKE_KEYRING", "FAKE_LOG", "FAKE_SYSBLOCK", "FAKE_MNT", "XDG_CONFIG_HOME")}
        os.environ.update(PATH=self.bin + os.pathsep + os.environ["PATH"], FAKE_KEYRING=os.path.join(T, "keyring.json"),
                          FAKE_LOG=self.log, FAKE_SYSBLOCK=self.sysblock, FAKE_MNT=os.path.join(T, "media", "DISC"),
                          XDG_CONFIG_HOME=os.path.join(T, "xdg"))
        self.disc(True)
        os.makedirs(os.path.join(T, "data"))
        self.A, self.D = load(f"""[general]
log_file = {T}/a.log
staging_dir = {T}/staging
[linux]
device = {self.dev}
[nas]
type = smb
server = nas.local
share = media
user = matt
[notify]
enabled = true
macos_notification = true
local_chime = false
[agent]
label = local.disc-autorip
poll_interval_sec = 45
""", os.path.join(T, "data"), platform="linux")
        self.A.host.SYS_BLOCK = self.sysblock

    def tearDown(self):
        for k, v in self.env.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v

    def disc(self, present):
        with open(os.path.join(self.sysblock, "sr0", "size"), "w") as f: f.write("9000000\n" if present else "0\n")

    def calls(self):
        with open(self.log) as f: return f.read()

    def test_platform_and_paths(self):
        A = self.A
        self.assertTrue(A.host.LINUX)
        self.assertTrue(A.recovery.MM_SETTINGS.endswith("/.MakeMKV/settings.conf"))
        self.assertEqual(A.host.device(), self.dev)

    def test_drive_status_and_eject(self):
        A = self.A
        self.assertEqual(A.drive.drive_status(), "disc")
        self.assertTrue(A.drive.disc_present_quick())
        self.assertEqual(A.drive.optical_disk(), self.dev)
        self.assertEqual(A.recovery.disc_size_bytes(self.dev), 9000000 * 512)
        self.assertTrue(A.drive.eject(manual=True))
        self.assertIn(f"eject {self.dev}", self.calls())
        self.assertEqual(A.drive.drive_status(), "empty")
        self.assertIsNone(A.drive.optical_disk())
        self.assertIsNone(A.drive.start_hold())        # nothing to hold on Linux

    def test_keyring_round_trip(self):
        A = self.A
        ok, msg = A.host.secret_set("ha-token", "abc 'quoted' \"token\"")
        self.assertTrue(ok, msg)
        self.assertEqual(A.config.keychain("ha-token"), "abc 'quoted' \"token\"")
        self.assertNotIn("abc", self.calls())          # never on a command line
        self.assertFalse(A.setup.smb_password_saved())
        ok, _ = A.host.secret_set("", "pw", account="matt", server="nas.local")
        self.assertTrue(ok)
        self.assertTrue(A.setup.smb_password_saved())
        self.assertEqual(A.config.keychain("", "matt", internet=True, server="nas.local"), "pw")

    def test_settings_screen_saves_to_the_keyring(self):
        env = dict(os.environ, DISC_AUTORIP_HOME=self.D, DISC_AUTORIP_PLATFORM="linux")
        code = ("import sys; sys.path.insert(0, %r); import autorip_settings as S; "
                "print(S.keychain_save('nas_password', 'secret-pw')); print(S.keychain_save('tmdb_token', 'tk'))"
                % os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
        self.assertIn("(True, 'Saved in your keyring.')", out.stdout, out.stderr)
        with open(os.environ["FAKE_KEYRING"]) as f: store = json.load(f)
        self.assertIn("secret-pw", store.values()); self.assertIn("tk", store.values())

    def test_background_job_is_a_systemd_timer(self):
        A = self.A
        ok, msg = A.setup.install_agent()
        self.assertTrue(ok, msg)
        d = os.path.join(os.environ["XDG_CONFIG_HOME"], "systemd", "user")
        svc = read(os.path.join(d, "local.disc-autorip.service"))
        tmr = read(os.path.join(d, "local.disc-autorip.timer"))
        self.assertIn("--trigger", svc); self.assertIn("Type=oneshot", svc)
        self.assertIn("OnUnitInactiveSec=45", tmr)
        self.assertIn("systemctl --user enable --now local.disc-autorip.timer", self.calls())
        st = A.setup.agent_status()
        self.assertTrue(st["installed"] and st["loaded"])
        A.setup.kick_agent()
        self.assertIn("start --no-block local.disc-autorip.service", self.calls())
        A.setup.uninstall_agent()
        self.assertFalse(os.path.exists(os.path.join(d, "local.disc-autorip.timer")))
        self.assertFalse(A.setup.agent_status()["loaded"])

    def test_notifications_use_notify_send(self):
        A = self.A
        A.config.DRY = False
        A.notify.notify("Rip complete", "Movie (2001)", chime=False)
        self.assertIn("notify-send --app-name=disc-autorip Rip complete Movie (2001)", self.calls())

    def test_disc_image_mount(self):
        A = self.A
        iso = os.path.join(self.T, "x.iso"); write(iso, "")
        with A.recovery.mounted_image(iso, None, os.path.join(self.T, "work")) as view:
            self.assertTrue(os.path.isdir(view))
        c = self.calls()
        self.assertIn("udisksctl loop-setup -r -f " + iso, c)
        self.assertIn("udisksctl loop-delete -b /dev/loop7", c)

    def test_checklist(self):
        items = {i["id"]: i for i in self.A.setup.check_items()}
        self.assertNotIn("hold_disc", {k for k, v in items.items() if v["status"] == "missing"})
        self.assertNotIn("app", items)
        self.assertEqual(items["drive"]["status"], "ok")
        self.assertTrue(all(not i["brew"] for i in items.values()))
        if items["ddrescue"]["status"] == "missing":
            self.assertIn("sudo apt install gddrescue", items["ddrescue"]["fix"])
        self.assertFalse(self.A.app.build_app(launch=False)[0])

if __name__ == "__main__":
    unittest.main()
