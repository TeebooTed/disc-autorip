"""Dale, 2026-12-20: LEGO Star Wars: The Padawan Menace (a 22-minute special with extras) was skipped as having no
title longer than 45 minutes. A short title that clearly is the main program is ripped as the movie; when none
clearly is, autorip asks which; a disc skipped before is looked at again when it's put back in."""
import json, os, tempfile, unittest
from _support import load, read_json, write
from test_classify import title, tl
from test_movies import robot

PADAWAN = robot("LEGO_STAR_WARS", "LEGO Star Wars: The Padawan Menace", [
    ("0:22:04", 6_410_600_448, "882"), ("0:02:15", 325_085_184, "20"), ("0:05:15", 1_597_089_792, "300"),
    ("0:05:46", 1_751_930_880, "301"), ("0:02:15", 656_658_432, "302"), ("0:02:24", 701_884_416, "303"),
    ("0:12:40", 561_211_392, "304")])                     # as in tests/discs/lego-star-wars-padawan-menace.json
TWO_SPECIALS = robot("HOLIDAY_SPECIALS", "Holiday Specials", [
    ("0:24:00", 5_000_000_000, "1,2,3"), ("0:21:00", 4_500_000_000, "4,5,6"), ("0:03:00", 600_000_000, "7")])
ONLY_SHORTS = robot("BONUS_DISC", "Bonus Disc", [
    ("0:08:00", 1_500_000_000, "1"), ("0:06:00", 1_100_000_000, "2"), ("0:05:00", 900_000_000, "3")])


class Classify(unittest.TestCase):
    def setUp(self):
        self.A, _ = load("[general]\n", platform="linux")
        self.d = self.A.detect

    def test_clearly_the_main_program(self):
        kind, main = self.d.classify(tl(title(0, 22, gb=5.9), title(6, 12.7, gb=0.5), title(3, 5.8, gb=1.6)))
        self.assertEqual((kind, main["id"]), ("movie", 0))

    def test_not_clear_when_another_title_comes_close(self):
        for other in (title(1, 16, gb=1), title(1, 10, gb=3)):      # too long, then too large
            with self.subTest(other=other["secs"]):
                tlist = tl(title(0, 22, gb=5), other)
                self.assertEqual(self.d.classify(tlist), ("none", None))
                self.assertEqual([t["id"] for t in self.d.short_feature(tlist)[1]], [0, 1])

    def test_copies_of_it_dont_count_against_it(self):
        kind, main = self.d.classify(tl(title(0, 22, [1, 2], gb=5), title(1, 22.2, [1, 3], gb=5), title(2, 4, [9], gb=1)))
        self.assertEqual(kind, "movie"); self.assertIn(main["id"], (0, 1))

    def test_a_play_all_of_the_extras_is_asked_about(self):
        tlist = tl(title(0, 20, [1, 2, 3, 4], gb=4), *(title(i, 5, [i], gb=1) for i in range(1, 5)))
        self.assertEqual(self.d.classify(tlist), ("none", None))

    def test_too_short_or_setting_raised(self):
        self.assertEqual(self.d.short_feature(tl(title(0, 14), title(1, 3))), (None, []))
        self.A.config.CFG.set("general", "short_feature_min_sec", "1800")
        self.assertEqual(self.d.classify(tl(title(0, 22, gb=5), title(1, 3, gb=1))), ("none", None))


class Flow(unittest.TestCase):
    def setUp(self):
        T = self.T = tempfile.mkdtemp(); os.makedirs(f"{T}/lib/Movies")
        self.ov = f"{T}/overrides.tsv"; write(self.ov, "")
        self.A, _ = load(f"[general]\nenabled = true\ndry_run = false\nlog_file = {T}/a.log\noverrides_file = {self.ov}\n"
                         f"staging_dir = {T}/st\nstate_file = {T}/processed.json\nlock_file = {T}/lock\n"
                         f"[nas]\ntype = folder\nlibrary_folder = {T}/lib\nmovies_subdir = Movies\ntv_subdir = TV Shows\n"
                         "[notify]\nenabled = false\n[hold]\nenabled = false\n[movies]\neditions = longest\n", T)
        A = self.A; self.ripped, self.copied, self.notes = [], [], []
        A.drive.disc_present_quick = lambda: True; A.drive.drive_preflight = lambda *a: None
        A.drive.eject = lambda *a, **k: True; A.recovery.restore_stale_settings = lambda: None
        A.library.nas_ready = lambda *a, **k: True; A.library.free_bytes = lambda p: 10**15
        A.library.drop_staging = lambda s: None; A.notify.notify = lambda t, m, **k: self.notes.append((t, m))
        A.library.copy_to_nas = lambda s, d: (self.copied.append(os.path.relpath(d, f"{T}/lib/Movies")), "ok")[1]
        A.recovery.rip_with_recovery = lambda d, t, *a, **k: (self.ripped.append(t["id"]), {"tid": t["id"], "status": "clean",
                                       "file": f"/tmp/t{t['id']}.mkv", "tier": 1, "errors": [], "recovered": False})[1]

    def run_disc(self, text):
        self.A.drive.mkv_info = lambda target="disc:9999", timeout=600: text
        self.A.run.run_trigger()
        return read_json(f"{self.T}/processed.json")

    def answer(self, fp, value):
        """Like a name saved for this disc in the settings screen: the override, then read again."""
        with open(self.ov, "a") as f: f.write(f"fp:{fp}\t{value}\n")
        st = read_json(f"{self.T}/processed.json"); st.pop(fp, None)
        write(f"{self.T}/processed.json", json.dumps(st))

    def test_padawan_menace_is_ripped(self):
        st = self.run_disc(PADAWAN)
        e = list(st.values())[0]
        self.assertEqual(e["result"], "ripped", e)
        self.assertEqual(self.ripped, [0])
        self.assertEqual(len(self.copied), 1); self.assertIn("Padawan Menace", self.copied[0])
        with open(f"{self.T}/a.log") as f: self.assertIn("short feature: title 0 (22 min)", f.read())

    def test_unclear_asks_which_title_then_rips_the_answer(self):
        st = self.run_disc(TWO_SPECIALS)
        fp, e = list(st.items())[0]
        self.assertEqual(e["result"], "needs-title")
        self.assertEqual([c["id"] for c in e["candidates"]], [0, 1])
        self.assertEqual(e["reason"], "no title is longer than 45 min")
        self.assertEqual(self.ripped, [])
        title_, text = self.notes[-1]
        self.assertEqual(title_, "Which title is the movie?")
        self.assertIn("Is title 0 (24 min) the main feature?", text)
        self.assertTrue(self.A.run.waiting_on_user(e))
        self.answer(fp, "Holiday Specials | title=1")
        st = self.run_disc(TWO_SPECIALS)
        self.assertEqual(st[fp]["result"], "ripped"); self.assertEqual(self.ripped, [1])

    def test_nothing_long_enough_is_not_ripped_but_can_be_named(self):
        st = self.run_disc(ONLY_SHORTS)
        fp, e = list(st.items())[0]
        self.assertEqual(e["result"], "no-feature")
        title_, text = self.notes[-1]
        self.assertEqual(title_, "Disc not ripped")
        self.assertIn("no title longer than 15 min", text); self.assertIn("name the disc", text)
        self.answer(fp, "Bonus Shorts | title=0")             # a name (and title) saved for it: ripped as a movie
        st = self.run_disc(ONLY_SHORTS)
        self.assertEqual(st[fp]["result"], "ripped"); self.assertEqual(self.ripped, [0])

    def test_skipped_before_is_read_again_when_put_back(self):
        A = self.A
        fp = None
        # As 1.1.0 left it: recorded as no-feature.
        A.drive.mkv_info = lambda target="disc:9999", timeout=600: PADAWAN
        drives, disc, titles = A.detect.parse_robot(PADAWAN)
        fp = A.detect.disc_fingerprint(drives[0]["disc"], disc.get(2, ""), A.detect.summarize_titles(titles))
        write(f"{self.T}/processed.json", json.dumps({fp: {"when": "2026-12-20T15:03:47", "result": "no-feature"}}))
        A.drive.mark_in_tray(fp)
        self.run_disc(PADAWAN)                                 # still in the drive since: left alone
        self.assertEqual(self.ripped, [])
        A.drive.tray_emptied()                                 # taken out and put back
        st = self.run_disc(PADAWAN)
        self.assertEqual(st[fp]["result"], "ripped"); self.assertEqual(self.ripped, [0])


if __name__ == "__main__":
    unittest.main()
