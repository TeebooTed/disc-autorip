"""MakeMKV's key: expired now, expiring this week, and fixed. The stand-ins behave like MakeMKV 2.1.0 with the
January 2027 beta key under libfaketime: from 00:00 UTC on 31 January it prints 5073 and 5021 and deletes the key."""
import datetime, os, stat, sys, tempfile, unittest
from unittest import mock
from _support import load

FAKE_MKV = r'''#!/bin/sh
# makemkvcon stand-in: the key in $HOME/.MakeMKV/settings.conf stops working at FAKE_EXPIRES (default 2027-01-31)
now="${FAKE_NOW:-2026-12-18 12:00:00}"; exp="${FAKE_EXPIRES:-2027-01-31 00:00:00}"
echo "$*" >> "$PROBE_LOG"
echo 'MSG:1005,0,1,"MakeMKV v2.1.0 linux(x64-release) started","%1 started","MakeMKV v2.1.0 linux(x64-release)"'
s="$HOME/.MakeMKV/settings.conf"
if grep -q '^app_Key' "$s" 2>/dev/null && [ "$(printf '%s\n%s\n' "$now" "$exp" | sort | head -1)" = "$exp" ]; then
  echo 'MSG:5073,260,0,"Your temporary key has expired and was removed. Please restart the application.","x"'
  echo 'MSG:5021,131332,1,"This application version is too old.","x","https://www.makemkv.com/"'
  grep -v '^app_Key' "$s" > "$s.new"; mv "$s.new" "$s"
fi
echo 'MSG:5042,0,0,"The program can'"'"'t find any usable optical drives.","x"'
'''
FAKE_FAKETIME = '#!/bin/sh\nFAKE_NOW="$1"; export FAKE_NOW; shift; exec "$@"\n'

def script(path, text):
    with open(path, "w") as f: f.write(text)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
    return path

@unittest.skipIf(sys.platform == "win32", "shell stand-ins")
class KeyExpiry(unittest.TestCase):
    def setUp(self):
        self.T = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.T, "data"))
        self.A, _ = load(f"[general]\nlog_file = {self.T}/a.log\n", os.path.join(self.T, "data"), platform="linux")
        K = self.K = self.A.mkvkey
        self.mkv = script(os.path.join(self.T, "makemkvcon"), FAKE_MKV)
        self.ft = script(os.path.join(self.T, "faketime"), FAKE_FAKETIME)
        self.settings = os.path.join(self.T, "home", ".MakeMKV", "settings.conf")
        os.makedirs(os.path.dirname(self.settings))
        with open(self.settings, "w") as f: f.write('app_Key = "T-not-a-real-key"\nsdf_Stop = ""\n')
        self.log = os.path.join(self.T, "probes.log")
        for p in (mock.patch.object(self.A.config, "MKV", self.mkv), mock.patch.object(self.A.recovery, "MM_SETTINGS", self.settings),
                  mock.patch.object(K, "faketime", lambda: self.ft), mock.patch.dict(os.environ, {"PROBE_LOG": self.log}),
                  mock.patch.object(self.A.config, "log")):
            p.start(); self.addCleanup(p.stop)
        self.sent = []
        p = mock.patch.object(self.A.notify, "notify", lambda title, msg, **kw: self.sent.append((title, msg)))
        p.start(); self.addCleanup(p.stop)

    def at(self, s):
        return datetime.datetime.fromisoformat(s).replace(tzinfo=datetime.timezone.utc)

    def probes(self):
        try:
            with open(self.log) as f: return f.read().splitlines()
        except OSError: return []

    def test_reads_makemkvs_messages(self):
        K = self.K
        self.assertEqual(K.problem('MSG:1005,0,1,"x"\nMSG:5073,260,0,"expired"\nMSG:5021,131332,1,"old"'), "expired")
        self.assertEqual(K.problem('MSG:5020,516,0,"invalid"\nMSG:5021,131332,1,"old"'), "invalid")
        self.assertEqual(K.problem('MSG:5021,131332,1,"old"'), "too_old")
        self.assertIsNone(K.problem('MSG:1005,0,1,"x"\nMSG:5042,0,0,"no drives"\nDRV:0,256,999,0,"","",""'))

    def test_fine_for_weeks(self):
        st = self.K.check(now=self.at("2027-01-10 09:00"))
        self.assertEqual(st["status"], "ok"); self.assertEqual(self.sent, [])
        self.assertEqual(len(self.probes()), 2)                            # today, and a week from now
        for line in self.probes():
            self.assertIn("--noscan", line); self.assertRegex(line, r"info file:\S+empty")   # never a drive

    def test_a_week_ahead_with_the_day(self):
        st = self.K.check(now=self.at("2027-01-26 09:00"))
        self.assertEqual((st["status"], st["expires"]), ("expiring", "31 January 2027"))
        self.assertLessEqual(len(self.probes()), 5)
        with open(self.settings) as f: self.assertIn("app_Key", f.read())  # the real settings keep the key
        self.assertEqual(len(self.sent), 1); self.assertIn("31 January 2027", self.sent[0][1])
        self.assertIn("forum.makemkv.com", self.sent[0][1])
        self.K.check(force=True, now=self.at("2027-01-27 09:00"))          # said once per key
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.K.setup_item()["status"], "warn")

    def test_once_a_day(self):
        self.K.check(now=self.at("2027-01-10 09:00")); n = len(self.probes())
        self.K.check(now=self.at("2027-01-10 10:00"))
        self.assertEqual(len(self.probes()), n)

    def test_expired(self):
        st = self.K.check(now=self.at("2027-02-02 09:00"))
        self.assertEqual(st["status"], "expired")
        self.assertEqual(self.sent[0][0], "MakeMKV key expired")
        item = self.K.setup_item()
        self.assertEqual(item["status"], "missing"); self.assertIn("removed", item["detail"])

    def test_noticed_during_a_scan_and_cleared_by_a_new_key(self):
        K = self.K
        K.note('MSG:1005,0,1,"x"\nMSG:5073,260,0,"expired"\nMSG:5021,131332,1,"old"')
        self.assertEqual(K.read()["status"], "expired"); self.assertEqual(len(self.sent), 1)
        K.note('MSG:1005,0,1,"x"\nMSG:5073,260,0,"expired"')
        self.assertEqual(len(self.sent), 1)                                # not on every scan
        with open(self.settings, "w") as f: f.write('app_Key = "T-the-new-key"\n')
        K.note('MSG:1005,0,1,"x"\nMSG:5042,0,0,"no drives"')
        self.assertEqual(K.read()["status"], "ok"); self.assertIsNone(K.setup_item())
        K.note('MSG:1005,0,1,"x"\nMSG:5073,260,0,"expired"')               # the new key expires too: said again
        self.assertEqual(len(self.sent), 2)

    def test_without_faketime_only_an_expired_key_is_noticed(self):
        with mock.patch.object(self.K, "faketime", lambda: None):
            self.assertEqual(self.K.check(now=self.at("2027-01-26 09:00")), {})
        self.assertEqual(self.probes(), [])

    def test_no_key_and_home_assistant_sensor(self):
        os.remove(self.settings)
        self.assertEqual(self.K.check(now=self.at("2027-01-26 09:00"))["status"], "none")
        names = {obj for _c, obj, _cfg in self.A.homeassistant.entities(self.A.homeassistant.Topics(
            self.A.homeassistant.settings()))}
        self.assertIn("makemkv_key", names)

    def test_where_to_paste(self):
        self.assertIn("Help, Register", self.K.where_to_paste())


if __name__ == "__main__":
    unittest.main()
