"""Dale, 2026-12-19: while a disc is in the drive, the waiting target (Disc name box) never falls back to an
older disc that isn't in the drive."""
import json, os, sys
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import write                         # noqa: E402
from test_homeassistant import Base                 # noqa: E402

CIND = "Cinderella|Cinderella|8|6322|41334779904"
ZOO = "ZOOTOPIA|ZOOTOPIA|6|6482|23591460864"


class DiscNameTarget(Base):
    def overrides(self):
        return {o["key"]: o["value"] for o in self.S.read_overrides()}

    def setup_state(self, cind_waiting):
        st = {ZOO: {"result": "needs-title", "when": "2026-12-17T15:18:01", "name": "Zootopia",
                    "candidates": [{"id": 0, "minutes": 107.8, "order_score": 0}]}}
        if cind_waiting:
            st[CIND] = {"result": "ambiguous", "when": "2026-12-19T21:54:04", "name": "Cinderella"}
        self.state(st)
        os.makedirs(self.A.pkg.config.STATE_DIR, exist_ok=True)
        write(os.path.join(self.A.pkg.config.STATE_DIR, "in-tray-seen.json"), json.dumps({"fp": CIND, "sig": "x", "t": 1}))

    def test_in_drive_waiting_disc_is_the_target(self):
        self.setup_state(True)
        with mock.patch.object(self.S, "drive_status", lambda: "disc"):
            self.assertEqual(self.S.waiting_disc("disc")["fp"], CIND)

    def test_rescanning_disc_in_drive_does_not_fall_back_to_older_disc(self):
        self.setup_state(False)                      # Cinderella was named and its record cleared for the re-read
        with mock.patch.object(self.S, "drive_status", lambda: "disc"):
            self.assertIsNone(self.S.waiting_disc("disc"))
            b, c = self.bridge(); b.drive = "disc"; b.publish_state(force=True)
            self.assertEqual(c.last("disc_autorip/test_node/state")["name_guess"], "")
            b.on_message("disc_autorip/test_node/set/name", b"Cinderella (2015)")
        self.assertNotIn("fp:" + ZOO, self.overrides())
        self.assertNotIn(ZOO, {k for k in self.overrides()})

    def test_empty_drive_still_offers_the_latest_waiting_disc(self):
        self.setup_state(False)
        with mock.patch.object(self.S, "drive_status", lambda: "empty"):
            self.assertEqual(self.S.waiting_disc("empty")["fp"], ZOO)
