"""Discs with more than one main title (2026-12-21 reports): a double feature (The Emperor's New Groove / Kronk's
New Groove) had its second film silently dropped; another (Cinderella II and III) stopped as "ambiguous"; a TV disc
of 45-60 minute episodes (The Dark Crystal: Age of Resistance) was taken for a film. Films are told apart from
versions of one film by their segment maps."""
import json, os, tempfile, unittest
from _support import load, read_json, write
from test_classify import title, tl
from test_movies import robot

GROOVE = robot("EMPERORS AND KRONKS NEW GROOVE", "The Emperor's New Groove / Kronk's New Groove", [
    ("1:18:23", 22_870_000_000, "3"), ("1:14:54", 22_010_000_000, "43"), ("0:03:10", 600_000_000, "60"),
    ("0:02:05", 400_000_000, "61")])
CINDERELLA = robot("CINDERELLA_2_AND_3 DOUBLE", "Cinderella II and III Double Feature", [
    ("1:13:40", 19_000_000_000, "10,11,12"), ("1:14:10", 19_500_000_000, "20,21,22"), ("0:04:00", 700_000_000, "30")])


class Detect(unittest.TestCase):
    def setUp(self):
        self.A, _ = load("[general]\n", platform="linux")
        self.d = self.A.detect

    def test_disjoint_feature_titles_are_different_films(self):
        films = self.d.distinct_features(tl(title(0, 78.4, [3], gb=21.3), title(1, 74.9, [43], gb=20.5), title(2, 3, [50])))
        self.assertEqual([t["id"] for t in films], [0, 1])

    def test_versions_of_one_film_are_not(self):
        d = self.d
        # language title cards: one segment each differs, the rest are shared
        self.assertEqual(d.distinct_features(tl(title(0, 102, [1, 10, 11, 12, 13]), title(1, 102, [2, 10, 11, 12, 13]))), [])
        # theatrical and extended cut
        self.assertEqual(d.distinct_features(tl(title(0, 136, [1, 2, 3, 4]), title(1, 150, [1, 2, 5, 3, 4]))), [])
        # decoy playlists: the same segments in another order
        self.assertEqual(d.distinct_features(tl(title(0, 101, [5, 3, 1, 2, 4]), title(1, 101, [1, 2, 3, 4, 5]))), [])
        # a long documentary next to the film is an extra, not a second film
        self.assertEqual(d.distinct_features(tl(title(0, 120, [1, 2, 3]), title(1, 50, [9]))), [])
        # no segment maps: can't be told
        self.assertEqual(d.distinct_features(tl(title(0, 78), title(1, 75))), [])

    def test_a_play_both_title_isnt_a_third_film(self):
        films = self.d.distinct_features(tl(title(0, 78, [3], gb=21), title(1, 75, [43], gb=20), title(2, 153, [3, 43], gb=41)))
        self.assertEqual([t["id"] for t in films], [0, 1])

    def test_a_shared_logo_clip_doesnt_join_them(self):
        films = self.d.distinct_features(tl(title(0, 74, [1, 10, 11, 12, 13, 14]), title(1, 74, [1, 20, 21, 22, 23, 24])))
        self.assertEqual([t["id"] for t in films], [0, 1])

    def test_episodes_of_varied_length_are_tv(self):
        """The Dark Crystal: Age of Resistance: 5-6 distinct 45-60 minute titles, no TV words in the label."""
        dark = tl(*(title(i, m, [100 + i], gb=m / 5) for i, m in enumerate([58, 52, 49, 55, 47, 60])))
        kind, eps = self.d.classify(dark, "")
        self.assertEqual((kind, [t["id"] for t in eps]), ("tv", [0, 1, 2, 3, 4, 5]))
        kind, eps = self.d.classify(dark, "weak")          # "Disc 1": all six, not the five of similar length
        self.assertEqual([t["id"] for t in eps], [0, 1, 2, 3, 4, 5])

    def test_a_film_with_featurettes_is_still_a_film(self):
        d = self.d
        kind, main = d.classify(tl(title(0, 70, [1, 2, 3], gb=20), title(1, 25, [8]), title(2, 22, [9]), title(3, 20, [7])))
        self.assertEqual((kind, main["id"]), ("movie", 0))
        kind, main = d.classify(tl(title(0, 110, [1, 2, 3], gb=25), title(1, 30, [8]), title(2, 28, [9]), title(3, 26, [7])))
        self.assertEqual((kind, main["id"]), ("movie", 0))

    def test_episodes_besides_one_longer_title_are_tv(self):
        """Dark Crystal: Age of Resistance disc 2: four 45-50 minute episodes and an 83-minute making-of."""
        disc2 = tl(title(0, 45.7, [0], gb=3.7), title(1, 48.9, [1], gb=3.9), title(2, 45.4, [2], gb=3.6),
                   title(3, 49.5, [3], gb=3.9), title(4, 82.8, [4], gb=5.4))
        kind, eps = self.d.classify(disc2, "")
        self.assertEqual((kind, [t["id"] for t in eps]), ("tv", [0, 1, 2, 3]))

    def test_a_film_with_long_documentaries_is_still_a_film(self):
        d = self.d
        # three 40-minute documentaries beside a 100-minute film: each is under half the film
        kind, main = d.classify(tl(title(0, 100, [1, 2], gb=25), title(1, 40, [8], gb=4), title(2, 41, [9], gb=4),
                                   title(3, 39, [7], gb=4)))
        self.assertEqual((kind, main["id"]), ("movie", 0))
        # only two long extras: not enough to be episodes
        kind, main = d.classify(tl(title(0, 90, [1, 2], gb=25), title(1, 50, [8], gb=4), title(2, 50, [9], gb=4)))
        self.assertEqual((kind, main["id"]), ("movie", 0))

    def test_films_name(self):
        po = self.d.parse_override("FILMS: 0=The Emperor's New Groove (2000) | 1=Kronk's New Groove (2005)")
        self.assertEqual(po["kind"], "films")
        self.assertEqual(po["films"], {0: "The Emperor's New Groove (2000)", 1: "Kronk's New Groove (2005)"})


class Flow(unittest.TestCase):
    def setUp(self):
        T = self.T = tempfile.mkdtemp(); os.makedirs(f"{T}/lib/Movies")
        self.ov = f"{T}/overrides.tsv"; write(self.ov, "")
        self.A, _ = load(f"[general]\nenabled = true\ndry_run = false\nlog_file = {T}/a.log\noverrides_file = {self.ov}\n"
                         f"staging_dir = {T}/st\nstate_file = {T}/processed.json\nlock_file = {T}/lock\n"
                         f"[nas]\ntype = folder\nlibrary_folder = {T}/lib\nmovies_subdir = Movies\ntv_subdir = TV Shows\n"
                         "[notify]\nenabled = false\n[hold]\nenabled = false\n[movies]\neditions = longest\n", T)
        A = self.A; self.ripped, self.copied, self.notes, self.ejects = [], [], [], 0
        A.drive.disc_present_quick = lambda: True; A.drive.drive_preflight = lambda *a: None
        def eject(*a, **k): self.ejects += 1; return True
        A.drive.eject = eject; A.recovery.restore_stale_settings = lambda: None
        A.library.nas_ready = lambda *a, **k: True; A.library.free_bytes = lambda p: 10**15
        A.library.drop_staging = lambda s: None; A.notify.notify = lambda t, m, **k: self.notes.append((t, m))
        def copy(s, d):
            self.copied.append(os.path.relpath(d, f"{T}/lib/Movies")); os.makedirs(os.path.dirname(d), exist_ok=True)
            with open(d, "wb") as f: f.write(b"x")
            return "ok"
        A.library.copy_to_nas = copy
        A.recovery.rip_with_recovery = lambda d, t, *a, **k: (self.ripped.append(t["id"]), {"tid": t["id"], "status": "clean",
                                       "file": f"/tmp/t{t['id']}.mkv", "tier": 1, "errors": [], "recovered": False})[1]

    def run_disc(self, text):
        self.A.drive.mkv_info = lambda target="disc:9999", timeout=600: text
        self.A.run.run_trigger()
        return read_json(f"{self.T}/processed.json")

    def settings(self):
        """The settings screen's functions, on this install's files."""
        import autorip_settings as S
        saved = (S.CONFIG, S.HOME)
        S.CONFIG, S.HOME = f"{self.T}/config.ini", self.T
        S.kick_job = lambda: None
        self.addCleanup(lambda: (setattr(S, "CONFIG", saved[0]), setattr(S, "HOME", saved[1])))
        return S

    def test_double_feature_asks_then_rips_each_film_on_its_own(self):
        st = self.run_disc(GROOVE)
        fp, e = list(st.items())[0]
        self.assertEqual(e["result"], "needs-films")
        self.assertEqual([c["id"] for c in e["candidates"]], [0, 1])
        self.assertEqual(e["candidates"][0]["chapters"], 20)
        self.assertEqual(e["titles_left"], [0, 1]); self.assertEqual(self.ripped, []); self.assertEqual(self.ejects, 0)
        title_, text = self.notes[-1]
        self.assertEqual(title_, "Which films are on this disc?")
        self.assertIn("2 different films", text); self.assertIn("title 1: 1h 15m", text)
        self.assertTrue(self.A.run.waiting_on_user(e))
        S = self.settings()
        ok, msg = S.answer_disc(fp, title_number=0, name="The Emperor's New Groove (2000)")
        self.assertTrue(ok, msg)
        self.assertFalse(self.A.run.waiting_on_user(read_json(f"{self.T}/processed.json")[fp]))
        st = self.run_disc(GROOVE)
        self.assertEqual(self.ripped, [0])
        self.assertEqual(self.copied, ["The Emperor's New Groove (2000)/The Emperor's New Groove (2000).mkv"])
        self.assertEqual(st[fp]["result"], "films-next"); self.assertEqual(self.ejects, 0)
        self.assertEqual((st[fp]["titles_ripped"], st[fp]["titles_left"]), ([0], [1]))
        st = self.run_disc(GROOVE)                          # the next pass asks about the film still to name
        self.assertEqual(st[fp]["result"], "needs-films")
        self.assertEqual([t["id"] for t in st[fp]["candidates"]], [1])
        self.assertIn("title(s) 0 ripped", self.notes[-1][1])
        ok, msg = S.answer_disc(fp, title_number=1, name="Kronk's New Groove (2005)")
        self.assertTrue(ok, msg)
        with open(self.ov) as f: self.assertIn("FILMS: 0=The Emperor's New Groove (2000) | 1=Kronk's New Groove (2005)", f.read())
        st = self.run_disc(GROOVE)
        self.assertEqual(self.ripped, [0, 1])
        self.assertEqual(self.copied[1], "Kronk's New Groove (2005)/Kronk's New Groove (2005).mkv")
        self.assertEqual(st[fp]["result"], "ripped"); self.assertEqual(self.ejects, 1)
        self.assertEqual((st[fp]["titles_ripped"], st[fp]["titles_left"]), ([0, 1], []))
        with open(f"{self.A.config.STATE_DIR}/history.jsonl") as f:
            self.assertEqual([json.loads(x)["result"] for x in f], ["needs-films", "ripped", "needs-films", "ripped"])

    def test_both_named_up_front_rip_in_one_go(self):
        st = self.run_disc(GROOVE)
        fp = list(st)[0]
        with open(self.ov, "a") as f:
            f.write(f"fp:{fp}\tFILMS: 0=The Emperor's New Groove (2000) | 1=Kronk's New Groove (2005)\n")
        st.pop(fp); write(f"{self.T}/processed.json", json.dumps(st))
        self.run_disc(GROOVE); st = self.run_disc(GROOVE)
        self.assertEqual(self.ripped, [0, 1]); self.assertEqual(st[fp]["result"], "ripped"); self.assertEqual(self.ejects, 1)

    def test_leave_one_out_then_put_back_for_it(self):
        st = self.run_disc(GROOVE); fp = list(st)[0]
        S = self.settings()
        self.assertTrue(S.answer_disc(fp, title_number=1, skip=True)[0])
        self.assertTrue(S.answer_disc(fp, title_number=0, name="The Emperor's New Groove (2000)")[0])
        st = self.run_disc(GROOVE)
        self.assertEqual(self.ripped, [0]); self.assertEqual(st[fp]["result"], "ripped"); self.assertEqual(self.ejects, 1)
        self.assertEqual((st[fp]["titles_ripped"], st[fp]["titles_left"], st[fp]["titles_skipped"]), ([0], [1], [1]))
        n = len(self.notes)
        st = self.run_disc(GROOVE)                          # still in the drive: left alone
        self.assertEqual((len(self.notes), self.ripped, st[fp]["result"]), (n, [0], "ripped"))
        self.A.drive.tray_emptied()                         # put back later: the film left out is offered again
        st = self.run_disc(GROOVE)
        self.assertEqual(st[fp]["result"], "needs-films")
        self.assertEqual([c["id"] for c in st[fp]["candidates"]], [1]); self.assertEqual(self.ripped, [0])

    def test_cinderella_double_feature_isnt_a_dead_end(self):
        """Its name nearly matches Cinderella (1950) in the library: before, it stopped as "ambiguous" with nothing
to answer. Now each film gets its own name, and a film named for this disc isn't stopped by the near match."""
        os.makedirs(f"{self.T}/lib/Movies/Cinderella (1950)")
        write(f"{self.T}/lib/Movies/Cinderella (1950)/Cinderella (1950).mkv", "x")
        st = self.run_disc(CINDERELLA); fp = list(st)[0]
        self.assertEqual(st[fp]["result"], "needs-films")
        S = self.settings()
        self.assertTrue(S.answer_disc(fp, title_number=0, name="Cinderella II: Dreams Come True (2002)")[0])
        self.assertTrue(S.answer_disc(fp, title_number=1, name="Cinderella III: A Twist in Time (2007)")[0])
        self.run_disc(CINDERELLA); st = self.run_disc(CINDERELLA)
        self.assertEqual(self.ripped, [0, 1]); self.assertEqual(st[fp]["result"], "ripped")

    def test_answer_checks(self):
        st = self.run_disc(GROOVE); fp = list(st)[0]
        S = self.settings()
        self.assertFalse(S.answer_disc(fp, name="Something")[0])                  # which title?
        self.assertFalse(S.answer_disc(fp, title_number=3, name="Something")[0])  # not one of the films
        self.assertFalse(S.answer_disc(fp, title_number=0, name="")[0])

    def test_longest_setting_keeps_the_old_way_but_says_what_was_left(self):
        self.A.config.CFG.set("movies", "multiple_films", "longest")
        st = self.run_disc(GROOVE); fp = list(st)[0]
        self.assertEqual(self.ripped, [0]); self.assertEqual(st[fp]["result"], "ripped")
        self.assertEqual((st[fp]["titles_ripped"], st[fp]["titles_left"]), ([0], [1]))


if __name__ == "__main__":
    unittest.main()
