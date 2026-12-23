"""2026-12-22: questions and half-done discs that outlived their disc.
1. Two discs ejected days before kept "result": "upgrade-question". Home Assistant still showed an upgrade
   question for them, and Keep library copy failed six times with "no open upgrade question": a keep answer only
   took effect when the disc was read again, which an ejected disc never is.
2. A name typed in Home Assistant's Disc name for a disc just ripped (a TV disc filed in the review folder) was
   saved for a double feature from the night before that still waited for a film's name, because with the drive
   empty the Disc name box fell back to the latest disc that waited, however old.
"""
import json, os, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import read_json, write                 # noqa: E402
from test_homeassistant import Base                    # noqa: E402
from test_multiple_films import Flow, GROOVE           # noqa: E402

DC1 = "2_22_2026|DarkCrystal_AOR_D1|6|3598|22342754304"
DC2 = "2_21_2026|DarkCrystal_AOR_D2|5|4969|20599977984"
FAMILY = "FAMILY_CLASSICS|Family Classics|9|4100|30000000000"
CARTOON = "150_CARTOON_CLASSICS_DISC_4|150 Cartoon Classics Disc 4|12|3000|9000000000"
DOCS = "DOCUMENTARY_SET_2|Documentary Set 2|5|2600|8000000000"


def question(name, when, decision=None):
    e = {"result": "upgrade-question", "when": when, "name": name, "library_file": f"/lib/Movies/{name}/{name}.mkv",
         "text": f"{name}: the drive has a Blu-ray; the library has a DVD copy. Upgrade?"}
    if decision: e.update(decision=decision, answered=when)
    return e


class UpgradeQuestions(Base):
    """Keep library copy, the Upgrade question sensor, and discs that left the drive."""
    def in_drive(self, fp):
        os.makedirs(self.A.pkg.config.STATE_DIR, exist_ok=True)
        write(self.A.pkg.drive.IN_TRAY, fp)

    def shown(self, b, c):
        b.publish_state(force=True)
        return c.last("disc_autorip/test_node/state")["question"], c.last("disc_autorip/test_node/attributes/questions")

    def test_keep_on_an_ejected_disc_settles_it(self):
        """(a) The disc isn't in the drive: Keep library copy closes the question now, instead of an answer that
        waits for the disc to be read again."""
        self.state({DC1: question("The Dark Crystal (1982)", "2026-12-20T20:15:49")})
        b, c = self.bridge()
        self.assertNotEqual(self.shown(b, c)[0], "none")
        b.on_message("disc_autorip/test_node/set/keep", b"PRESS")
        e = read_json(self.i.state)[DC1]
        self.assertEqual((e["result"], e["decision"]), ("kept-library-copy", "keep"))
        self.assertEqual(self.shown(b, c)[0], "none")
        self.assertEqual(self.S.upgrade_lists()[0], [])                      # the settings screen's list too

    def test_keep_with_the_disc_in_the_drive_still_ejects_it(self):
        """In the drive: the answer is left for the next pass, which ejects the disc and records the result."""
        self.state({DC1: question("The Dark Crystal (1982)", "2026-12-22T20:15:49")})
        self.in_drive(DC1)
        ok, msg = self.S.answer_upgrade(DC1, "keep")
        self.assertTrue(ok); self.assertIn("ejected", msg)
        e = read_json(self.i.state)[DC1]
        self.assertEqual((e["result"], e["decision"]), ("upgrade-question", "keep"))

    def test_an_answered_keep_left_from_before_is_settled_too(self):
        """The 2026-12-22 state: a keep answered from the phone after the disc was out, never carried out."""
        self.state({DC1: question("The Dark Crystal (1982)", "2026-12-20T20:15:49", decision="keep")})
        ok, _ = self.S.answer_upgrade(DC1, "keep")
        self.assertTrue(ok)
        self.assertEqual(read_json(self.i.state)[DC1]["result"], "kept-library-copy")

    def test_upgrade_for_an_ejected_disc_waits_for_the_disc(self):
        self.state({DC1: question("The Dark Crystal (1982)", "2026-12-20T20:15:49")})
        ok, msg = self.S.answer_upgrade(DC1, "upgrade")
        self.assertTrue(ok); self.assertIn("back in the drive", msg)
        e = read_json(self.i.state)[DC1]
        self.assertEqual((e["result"], e["decision"]), ("upgrade-question", "upgrade"))

    def test_an_expired_question_can_be_kept_but_not_upgraded(self):
        self.state({DC1: dict(question("The Dark Crystal (1982)", "2026-12-20T20:15:49"), result="question-expired")})
        ok, msg = self.S.answer_upgrade(DC1, "upgrade")
        self.assertFalse(ok); self.assertIn("Put it back in", msg)
        self.assertTrue(self.S.answer_upgrade(DC1, "keep")[0])
        self.assertEqual(read_json(self.i.state)[DC1]["result"], "kept-library-copy")

    def test_the_sensor_and_the_buttons_agree(self):
        """(b) Whatever the state, the sensor shows a question exactly when Keep library copy has one to answer,
        and the button answers the question the sensor shows."""
        states = [
            {},
            {DC1: question("The Dark Crystal (1982)", "2026-12-20T20:15:49", decision="keep")},
            {DC1: question("The Dark Crystal (1982)", "2026-12-20T20:15:49", decision="upgrade")},
            {DC1: dict(question("The Dark Crystal (1982)", "2026-12-20T20:15:49"), result="question-expired")},
            {DC1: question("The Dark Crystal (1982)", "2026-12-20T20:15:49")},
            {DC1: question("The Dark Crystal (1982)", "2026-12-20T20:15:49"),
             DC2: question("Labyrinth (1986)", "2026-12-21T21:04:06")},
            {DC1: question("The Dark Crystal (1982)", "2026-12-20T20:15:49", decision="keep"),
             DC2: question("Labyrinth (1986)", "2026-12-21T21:04:06")},
        ]
        for st in states:
            with self.subTest(state=sorted((k.split("|")[0], v.get("result"), v.get("decision")) for k, v in st.items())):
                self.state(st)
                b, c = self.bridge()
                shown, attrs = self.shown(b, c)
                try:
                    b.command("keep", "PRESS"); pressed = True
                except ValueError as err:
                    pressed = False; self.assertIn("no open upgrade question", str(err))
                self.assertEqual(shown != "none", pressed)
                self.assertEqual(len(attrs["questions"]) > 0, pressed)
                if pressed:
                    answered = [fp for fp, e in read_json(self.i.state).items()
                                if e.get("decision") == "keep" and fp in st and not st[fp].get("decision")]
                    self.assertEqual(len(answered), 1)
                    self.assertEqual(st[answered[0]]["text"], shown)


class Disc_name(Base):
    """(c) The Disc name box answers the disc you're looking at, not one from the night before."""
    def setUp(self):
        super().setUp()
        cands = [{"id": 6, "minutes": 58.0, "length": "58m", "playlist": "00806.mpls", "chapters": 9, "gb": 4.1,
                  "segments": 1, "order_score": 0, "audio": ["English"]}]
        self.state({
            FAMILY: {"result": "needs-films", "when": "2026-12-21T22:10:00", "name": "Family Classics", "candidates": cands,
                    "reason": "2 different films on this disc", "titles_ripped": [2], "titles_left": [6]},
            CARTOON: {"result": "films-next", "when": "2026-12-21T19:00:00", "name": "150 Cartoon Classics",
                      "titles_ripped": [0], "titles_left": [3]},
            DOCS: {"result": "tv-review", "when": "2026-12-22T14:30:00", "name": "Documentary Set 2", "kind": "tv",
                  "review_files": ["Documentary Set 2 - t00.mkv"]}})

    def overrides(self):
        return {o["key"]: o["value"] for o in self.S.read_overrides()}

    def test_a_name_typed_after_a_later_disc_isnt_saved_for_an_older_one(self):
        with mock.patch.object(self.S, "drive_status", lambda: "empty"):
            self.assertIsNone(self.S.waiting_disc("empty"))
            b, c = self.bridge(); b.drive = "empty"; b.publish_state(force=True)
            s = c.last("disc_autorip/test_node/state")
            self.assertEqual((s["waiting"], s["name_guess"]), ("none", ""))
            with self.assertRaises(ValueError):
                b.command("name", "Documentary Set")
        self.assertEqual(self.overrides(), {})
        st = read_json(self.i.state)
        self.assertEqual(st[FAMILY]["result"], "needs-films")
        self.assertEqual(st[FAMILY].get("titles_skipped"), None)

    def test_the_latest_disc_is_still_named_from_home_assistant(self):
        """With the drive empty, the last disc read is still the target when it's the one waiting."""
        st = read_json(self.i.state); st.pop(DOCS); self.state(st)
        with mock.patch.object(self.S, "drive_status", lambda: "empty"):
            self.assertEqual(self.S.waiting_disc("empty")["fp"], FAMILY)
            b, c = self.bridge(); b.drive = "empty"
            b.command("name", "An Example Film (2005)")
        self.assertEqual(self.overrides(), {"fp:" + FAMILY: "FILMS: 6=An Example Film (2005)"})
        note = c.last("disc_autorip/test_node/event/notification")
        self.assertEqual(note["title"], "Film named"); self.assertIn("FAMILY_CLASSICS", note["message"])


class LeavingTheDrive(unittest.TestCase):
    """The ripper closes what only makes sense while a disc is in the drive, once it isn't."""
    setUp = Flow.setUp
    run_disc = Flow.run_disc
    settings = Flow.settings

    def poll_empty(self):
        self.A.drive.disc_present_quick = lambda: False
        self.A.run.run_trigger()
        self.A.drive.disc_present_quick = lambda: True
        return read_json(f"{self.T}/processed.json")

    def test_questions_close_when_the_drive_is_empty(self):
        write(f"{self.T}/processed.json", json.dumps({
            DC1: question("The Dark Crystal (1982)", "2026-12-20T20:15:49", decision="keep"),
            DC2: question("Labyrinth (1986)", "2026-12-21T21:04:06"),
            "UP|Up|3|5000|1": question("Up (2009)", "2026-12-21T10:00:00", decision="upgrade")}))
        st = self.poll_empty()
        self.assertEqual(st[DC1]["result"], "kept-library-copy")
        self.assertEqual(st[DC2]["result"], "question-expired")
        self.assertEqual(st["UP|Up|3|5000|1"]["result"], "upgrade-question")   # done when the disc is back
        S = self.settings()
        self.assertEqual([q["fp"] for q in S.upgrade_lists()[0] if not q.get("decision")], [])
        mtime = os.path.getmtime(f"{self.T}/processed.json")
        self.poll_empty()                                     # nothing left to close: the file isn't written
        self.assertEqual(os.path.getmtime(f"{self.T}/processed.json"), mtime)

    def test_a_double_feature_taken_out_between_films_is_offered_again(self):
        st = self.run_disc(GROOVE); fp = list(st)[0]
        S = self.settings()
        self.assertTrue(S.answer_disc(fp, title_number=0, name="The Emperor's New Groove (2000)")[0])
        self.assertEqual(read_json(f"{self.T}/processed.json")[fp]["result"], "films-next")
        st = self.poll_empty()                                # taken out before the next pass
        self.assertEqual(st[fp]["result"], "films-left"); self.assertEqual(self.ripped, [])
        self.A.drive.tray_emptied()
        st = self.run_disc(GROOVE)                            # put back: the named film is ripped
        self.assertEqual(self.ripped, [0])
        self.assertEqual(st[fp]["result"], "films-next")
        st = self.run_disc(GROOVE)
        self.assertEqual(st[fp]["result"], "needs-films")
        self.assertEqual([c["id"] for c in st[fp]["candidates"]], [1])

    def test_another_disc_closes_the_last_ones(self):
        write(f"{self.T}/processed.json", json.dumps({
            CARTOON: {"result": "films-next", "when": "2026-12-21T19:00:00", "titles_ripped": [0], "titles_left": [3]},
            DC2: question("Labyrinth (1986)", "2026-12-21T21:04:06")}))
        st = self.run_disc(GROOVE)
        self.assertEqual(st[CARTOON]["result"], "films-left")
        self.assertEqual(st[DC2]["result"], "question-expired")


if __name__ == "__main__":
    unittest.main()
