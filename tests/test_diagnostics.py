"""Bug-report redaction: personal details go, the useful parts stay."""
import os, shutil, tempfile, unittest, zipfile
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
from _support import load, write# noqa: E402

CONFIG = """[general]
log_file = logs/autorip.log
[nas]
type = smb
server = 10.1.2.3
share = media
user = jdoe
[notify]
ha_url = http://ha.example.lan:8123
ha_notify_service = notify.mobile_app_janes_iphone
"""

LOG = """copy to smb://jdoe@10.1.2.3/media failed
POST http://ha.example.lan:8123/api/services/notify/mobile_app_janes_iphone
Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop
Using LibreDrive mode (v06.3 id=96929CF53B04)
speed_HL-DT-ST_BD-RE__WH16NS40_1.02_K95F7VB1200 = 0=8
multimedia title INUYASHA_S1_D3 ripped; MakeMKV v1.18.4 started
"""

class Diagnostics(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.tmp, "logs")); write(os.path.join(self.tmp, "logs", "autorip.log"), LOG)
        self.A, _ = load(CONFIG, self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_redaction(self):
        with mock.patch("getpass.getuser", return_value="janedoe"):
            out = self.A.diagnostics._redactor()(LOG + "home is /Users/janedoe\n")
        for secret in ("10.1.2.3", "jdoe@", "ha.example.lan", "janes_iphone", "eyJhbGci", "96929CF53B04", "K95F7VB1200", "janedoe"):
            self.assertNotIn(secret, out, secret)
        for kept in ("multimedia", "INUYASHA_S1_D3", "MakeMKV v1.18.4", "WH16NS40"):
            self.assertIn(kept, out, kept)

    def test_zip_has_the_parts_and_no_secrets(self):
        with mock.patch.object(self.A.setup, "check_items", return_value=[]):
            zp = self.A.diagnostics.diagnostics()
        self.assertTrue(os.path.basename(zp).startswith("disc-autorip-diagnostics-"))
        with zipfile.ZipFile(zp) as z:
            names = {n.split("/", 1)[1] for n in z.namelist()}
            self.assertTrue({"about.txt", "check.txt", "config.ini", "autorip.log", "README.txt"} <= names)
            blob = "".join(z.read(n).decode() for n in z.namelist())
        self.assertNotIn("10.1.2.3", blob); self.assertNotIn("mobile_app_janes_iphone", blob)

if __name__ == "__main__":
    unittest.main()
