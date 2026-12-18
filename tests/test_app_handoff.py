"""Notifications go through the menu-bar app only while it's running, and the hand-off never contains the token."""
import json, os, shutil, sys, tempfile, time, unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
from _support import load, read, read_json, write# noqa: E402
sys.path.insert(0, ROOT)

class Handoff(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.tmp)
        self.A, _ = load(
            "[general]\nlog_file = autorip.log\ndry_run = false\n[notify]\nenabled = true\nmacos_notification = true\n"
            "home_assistant = true\nha_url = http://ha.local:8123\nha_notify_service = notify.mobile_app_x\nlocal_chime = false\n", self.tmp)
        os.makedirs(self.A.config.STATE_DIR, exist_ok=True)

    def outbox(self):
        d = self.A.notify.OUTBOX
        return [read_json(os.path.join(d, f)) for f in sorted(os.listdir(d)) if f.endswith(".json")] if os.path.isdir(d) else []

    def test_running_app_gets_it_without_the_token(self):
        write(self.A.notify.APP_HEARTBEAT, "1")
        with mock.patch.object(self.A.notify, "notify_ha") as ha, mock.patch.object(self.A.notify, "macos_notification") as mac, \
             mock.patch.object(self.A.config, "keychain", return_value="SECRET-TOKEN"):
            self.A.notify.notify("Rip complete", "The Matrix (1999)")
        ha.assert_not_called(); mac.assert_not_called()
        [m] = self.outbox()
        self.assertEqual((m["title"], m["mac"], m["ha"]["service"], m["ha"]["token_service"]),
                         ("Rip complete", True, "notify.mobile_app_x", "ha-token"))
        self.assertNotIn("SECRET-TOKEN", json.dumps(m))

    def test_buttons_and_disc_identity_travel_with_it(self):
        write(self.A.notify.APP_HEARTBEAT, "1")
        self.A.library.CURRENT_FP = "LABEL|Name|5|1400|999"
        with mock.patch.object(self.A.notify, "notify_ha"):
            self.A.notify.notify("TV disc needs a name", "x", actions=["name"])
            self.A.notify.notify("Rip complete", "y", actions=["show"], context={"path": "/lib/Movies/X (1999)/X (1999).mkv"})
        a, b = self.outbox()
        self.assertEqual((a["actions"], a["context"]["fp"]), (["name"], "LABEL|Name|5|1400|999"))
        self.assertEqual(b["context"]["path"], "/lib/Movies/X (1999)/X (1999).mkv")

    def test_stale_heartbeat_means_autorip_sends_itself(self):
        write(self.A.notify.APP_HEARTBEAT, "1")
        old = time.time() - 60; os.utime(self.A.notify.APP_HEARTBEAT, (old, old))
        with mock.patch.object(self.A.notify, "notify_ha", return_value=200) as ha, mock.patch.object(self.A.notify, "macos_notification") as mac:
            self.A.notify.notify("Rip complete", "x")
        ha.assert_called_once(); mac.assert_called_once(); self.assertEqual(self.outbox(), [])

    def test_use_app_off(self):
        write(self.A.notify.APP_HEARTBEAT, "1"); self.A.config.CFG.set("notify", "use_app", "false")
        with mock.patch.object(self.A.notify, "notify_ha", return_value=200) as ha, mock.patch.object(self.A.notify, "macos_notification"):
            self.A.notify.notify("t", "m")
        ha.assert_called_once(); self.assertEqual(self.outbox(), [])

class SetSetting(unittest.TestCase):
    def test_set_validates_and_keeps_comments(self):
        import autorip_settings as S
        A, _ = load("[general]\nlog_file = autorip.log\n")
        tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, tmp)
        shutil.copy(os.path.join(ROOT, "config.example.ini"), os.path.join(tmp, "config.ini"))
        with mock.patch.object(S, "CONFIG", os.path.join(tmp, "config.ini")):
            self.assertEqual(A.app.set_setting(["general.enabled=false"]), 0)
            self.assertEqual(A.app.set_setting(["general.enabled=maybe"]), 1)
            self.assertEqual(A.app.set_setting(["nonsense"]), 2)
            self.assertEqual(S.read_cfg()["general.enabled"], "false")
        self.assertIn("# Master switch", read(os.path.join(tmp, "config.ini")))

if __name__ == "__main__":
    unittest.main()
