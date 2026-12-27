"""2026-12-26, a 15-disc set of DVDs with two TV movies on each disc (Perry Mason: The Complete Movie Collection):
- both titles on a DVD had the segment map "1-9" (cells are counted again from 1 in each title set), so they were
  taken for versions of one film and only the longer was ripped;
- a FILMS: rule saved for the label then fell through to the one-movie path with no name, and was filed as
  "Movies/.mkv";
- the label PERRY-MASON-MOVIE-V3-D1 was held as a possible copy of Perry-Mason-Movie-V2-D1;
- "The Case of the Glass Coffin (1991)" was held as a possible copy of "The Case of the Fatal Fashion (1991)", and a
  name saved for the label (not the fingerprint) didn't let it through."""
import os, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import load, write                  # noqa: E402
from test_classify import title, tl              # noqa: E402
from test_movies import robot                    # noqa: E402
from test_multiple_films import Flow             # noqa: E402

GIB = 2**30


def dvd(label, name, titles):
    return robot(label, name, titles) + '\nCINFO:1,0,"DVD disc"'


V3D1 = dvd("PERRY-MASON-MOVIE-V3-D1", "PERRY-MASON-MOVIE-V3-D1", [
    ("1:34:12", int(3.2 * GIB), "1-9"), ("1:35:03", int(3.3 * GIB), "1-9"), ("0:00:20", 10**7, "1")])
# Both films within 5 seconds: the layout can't tell them apart, only the FILMS: rule can.
LOOKALIKE = dvd("PERRY-MASON-MOVIE-V3-D3", "PERRY-MASON-MOVIE-V3-D3", [
    ("1:34:40", int(3.2 * GIB), "1-9"), ("1:34:42", int(3.2 * GIB), "1-9")])


class Detect(unittest.TestCase):
    def setUp(self):
        self.A, _ = load("[general]\n", platform="linux"); self.d = self.A.detect

    def test_two_dvd_films_with_the_same_cell_numbers(self):
        two = tl(title(0, 94.2, [1, 9], gb=3.4), title(1, 95.05, [1, 9], gb=3.5))
        self.assertEqual([t["id"] for t in self.d.distinct_features(two, "DVD disc")], [0, 1])
        for t in two: t["video"] = {"w": 720, "h": 480}
        self.assertEqual([t["id"] for t in self.d.distinct_features(two)], [0, 1])     # no disc type: by its size

    def test_blu_ray_decoys_are_still_one_film(self):
        """The same clips in the same order, cut a few seconds differently: a decoy playlist, not a second film."""
        d = self.d
        same_order = tl(title(0, 101, [1, 2, 3, 4, 5], gb=30), title(1, 101.13, [1, 2, 3, 4, 5], gb=30))
        self.assertEqual(d.distinct_features(same_order, "Blu-ray disc"), [])
        self.assertEqual(d.distinct_features(same_order), [])                          # unsure: not a DVD
        for t in same_order: t["video"] = {"w": 1920, "h": 1080}
        self.assertEqual(d.distinct_features(same_order), [])
        shuffled = tl(title(0, 101, [5, 3, 1, 2, 4], gb=30), title(1, 101.17, [1, 2, 3, 4, 5], gb=30),
                      title(2, 101.1, [2, 1, 3, 5, 4], gb=30))
        self.assertEqual(d.distinct_features(shuffled, "Blu-ray disc"), [])
        self.assertEqual(d.distinct_features(shuffled, "DVD disc"), [])                # shared cells: one film anywhere

    def test_the_same_playlist_with_another_audio_track_is_one_film(self):
        self.assertEqual(self.d.distinct_features(tl(title(0, 120, [1, 2, 3], gb=30), title(1, 120, [1, 2, 3], gb=33))), [])

    def test_volume_and_disc_short_forms(self):
        d = self.d
        self.assertEqual(d.qualifiers("PERRY-MASON-MOVIE-V3-D1"), {"vol": {3}, "disc": {1}})
        self.assertFalse(d.qualifiers_match("Perry Mason Movie V3 D1", "Perry-Mason-Movie-V2-D1"))
        self.assertFalse(d.qualifiers_match("Perry Mason Movie V3 D1", "Perry-Mason-Movie-V3-D2"))
        self.assertTrue(d.qualifiers_match("Perry Mason Movie V3 D1", "PERRY_MASON_MOVIE_V3_D1"))
        self.assertEqual(d.qualifiers("Avatar The Way of Water 4K"), {})       # no v/d number: nothing

    def test_library_check(self):
        T = self.T = __import__("tempfile").mkdtemp()
        for n in ("Perry-Mason-Movie-V2-D1", "Perry Mason - The Case of the Fatal Fashion (1991)", "Cinderella"):
            os.makedirs(f"{T}/{n}"); write(f"{T}/{n}/{n}.mkv", "x")
        self.A.detect.jellyfin_search = lambda n: None
        c = self.d.check_library
        self.assertEqual(c("Perry Mason Movie V3 D1", T)[0], "absent")
        self.assertEqual(c("Perry Mason Movie V2 D1", T)[0], "present")
        self.assertEqual(c("Perry Mason - The Case of the Glass Coffin", T, 1991)[0], "absent")
        self.assertEqual(c("Perry Mason - The Case of the Fatal Fashon", T, 1991)[0], "ambiguous")   # a typo still is
        self.assertEqual(c("Cinderela", T)[0], "ambiguous")


class Rip(unittest.TestCase):
    setUp = Flow.setUp
    run_disc = Flow.run_disc

    def rule(self, label, text):
        with open(self.ov, "a") as f: f.write(f"{label}\t{text}\n")

    def test_a_double_feature_dvd_is_asked_about(self):
        st = self.run_disc(V3D1); e = list(st.values())[0]
        self.assertEqual((e["result"], [c["id"] for c in e["candidates"]], self.ripped), ("needs-films", [0, 1], []))

    def test_a_films_rule_for_the_label_rips_both_by_name(self):
        self.rule("PERRY-MASON-MOVIE-V3-D3", "FILMS: 0=Perry Mason - The Case of the Ruthless Reporter (1991) | "
                  "1=Perry Mason - The Case of the Maligned Mobster (1991)")
        self.run_disc(LOOKALIKE); st = self.run_disc(LOOKALIKE)
        self.assertEqual(self.ripped, [0, 1])
        self.assertEqual([os.path.dirname(c) for c in self.copied], ["Perry Mason - The Case of the Ruthless Reporter (1991)",
                                                                       "Perry Mason - The Case of the Maligned Mobster (1991)"])
        self.assertEqual(list(st.values())[0]["result"], "ripped")
        with open(f"{self.T}/a.log") as f: self.assertIn("the disc's layout didn't show them as different films", f.read())

    def test_three_films_on_one_dvd(self):
        disc = dvd("TRIPLE_FEATURE_D1", "TRIPLE_FEATURE_D1", [
            ("1:34:12", int(3.2 * GIB), "1-9"), ("1:28:40", int(3.0 * GIB), "1-9"), ("1:31:05", int(3.1 * GIB), "1-9")])
        st = self.run_disc(disc); fp, e = list(st.items())[0]
        self.assertEqual((e["result"], [c["id"] for c in e["candidates"]]), ("needs-films", [0, 1, 2]))
        self.assertIn("3 different films", self.notes[-1][1])
        S = Flow.settings(self)
        for i, n in enumerate(["Film A (1990)", "Film B (1991)", "Film C (1992)"]):
            self.assertTrue(S.answer_disc(fp, title_number=i, name=n)[0])
        for _ in range(3): st = self.run_disc(disc)
        self.assertEqual(self.ripped, [0, 1, 2]); self.assertEqual(st[fp]["result"], "ripped")
        self.assertEqual([os.path.dirname(c) for c in self.copied], ["Film A (1990)", "Film B (1991)", "Film C (1992)"])
        self.assertEqual(self.ejects, 1)                     # in the drive until the last film is filed

    def test_a_films_rule_for_three_lookalikes(self):
        disc = dvd("TRIPLE_FEATURE_D2", "TRIPLE_FEATURE_D2", [
            ("1:34:40", int(3.2 * GIB), "1-9"), ("1:34:41", int(3.2 * GIB), "1-9"), ("1:34:43", int(3.2 * GIB), "1-9")])
        self.rule("TRIPLE_FEATURE_D2", "FILMS: 0=Film A (1990) | 1=Film B (1991) | 2=Film C (1992)")
        for _ in range(3): st = self.run_disc(disc)
        self.assertEqual(self.ripped, [0, 1, 2]); self.assertEqual(list(st.values())[0]["result"], "ripped")

    def test_a_films_rule_naming_titles_the_disc_doesnt_have(self):
        self.rule("PERRY-MASON-MOVIE-V3-D3", "FILMS: 4=Film A (1990) | 5=Film B (1990)")
        st = self.run_disc(LOOKALIKE)
        self.assertEqual((list(st.values())[0]["result"], self.ripped, self.copied), ("no-name", [], []))

    def test_never_filed_under_an_empty_name(self):
        self.rule("PERRY-MASON-MOVIE-V3-D3", "FILMS: 1=Perry Mason - The Case of the Maligned Mobster (1991)")
        self.run_disc(LOOKALIKE)
        self.assertEqual(self.copied, ["Perry Mason - The Case of the Maligned Mobster (1991)/"
                                       "Perry Mason - The Case of the Maligned Mobster (1991).mkv"])

    def test_a_films_rule_for_the_label_passes_a_near_match(self):
        os.makedirs(f"{self.T}/lib/Movies/Cinderella Signature Collection")
        write(f"{self.T}/lib/Movies/Cinderella Signature Collection/Cinderella Signature Collection.mkv", "x")
        disc = robot("CINDERELLA_DOUBLE", "Cinderella", [("1:45:00", 30 * GIB, "1,2,3"), ("1:40:00", 28 * GIB, "4,5,6")])
        self.rule("CINDERELLA_DOUBLE", "FILMS: 0=Cinderella (2015) | 1=Maleficent (2014)")
        self.run_disc(disc); st = self.run_disc(disc)
        self.assertEqual((list(st.values())[0]["result"], self.ripped), ("ripped", [0, 1]))
        # a plain name saved for a label still waits: other discs may share the label (test_named_disc_fixes)


class BluRayFeatures(unittest.TestCase):
    """Double and triple features on Blu-ray: each film has its own clips. Told apart as before (no shared clips,
    or only a logo), and each film's in-order version is ripped, not one of its decoys."""
    def setUp(self):
        self.A, _ = load("[general]\n", platform="linux"); self.d = self.A.detect

    def films(self, *titles):
        return [t["id"] for t in self.d.distinct_features(tl(*titles), "Blu-ray disc")]

    def test_triple_features(self):
        a, b, c = title(0, 95, [10, 11, 12], gb=25), title(1, 88, [20, 21, 22], gb=23), title(2, 101, [30, 31, 32], gb=27)
        self.assertEqual(self.films(a, b, c), [0, 1, 2])
        self.assertEqual(self.films(a, b, c, title(3, 284, [10, 11, 12, 20, 21, 22, 30, 31, 32], gb=75)), [0, 1, 2])
        self.assertEqual(self.films(title(0, 95, [1, 10, 11, 12]), title(1, 88, [1, 20, 21, 22]),
                                    title(2, 101, [1, 30, 31, 32])), [0, 1, 2])        # a shared logo clip

    def test_each_films_in_order_version_not_a_longer_decoy(self):
        films = self.films(title(0, 95, [10, 11, 12], gb=25), title(4, 95.1, [12, 10, 11], gb=25),
                           title(5, 95.05, [11, 12, 10], gb=25), title(1, 88, [20, 21, 22], gb=23),
                           title(6, 88.1, [22, 20, 21], gb=23))
        self.assertEqual(films, [0, 1])


class BluRayRip(unittest.TestCase):
    setUp = Flow.setUp
    run_disc = Flow.run_disc

    def test_a_triple_feature_blu_ray(self):
        disc = robot("TRIPLE_FEATURE_BD", "Triple Feature", [
            ("1:35:00", 25 * GIB, "10,11,12"), ("1:28:00", 23 * GIB, "20,21,22"), ("1:41:00", 27 * GIB, "30,31,32"),
            ("1:35:06", 25 * GIB, "12,10,11"), ("0:02:00", GIB, "90")])
        st = self.run_disc(disc); fp, e = list(st.items())[0]
        self.assertEqual((e["result"], [c["id"] for c in e["candidates"]]), ("needs-films", [0, 1, 2]))
        S = Flow.settings(self)
        for i, n in enumerate(["Film A (2001)", "Film B (2002)", "Film C (2003)"]):
            self.assertTrue(S.answer_disc(fp, title_number=i, name=n)[0])
        for _ in range(3): st = self.run_disc(disc)
        self.assertEqual((self.ripped, st[fp]["result"], self.ejects), ([0, 1, 2], "ripped", 1))

    def test_a_films_line_naming_a_short_third_film(self):
        """55 minutes next to 95 and 101: not counted as a film by the layout, but named, so ripped."""
        disc = robot("TRIPLE_FEATURE_SHORT", "Triple Feature", [
            ("1:35:00", 25 * GIB, "10,11"), ("0:55:00", 14 * GIB, "20,21"), ("1:41:00", 27 * GIB, "30,31")])
        with open(self.ov, "a") as f:
            f.write("TRIPLE_FEATURE_SHORT\tFILMS: 0=Film A (2001) | 1=Film B (2002) | 2=Film C (2003)\n")
        for _ in range(3): st = self.run_disc(disc)
        self.assertEqual((self.ripped, list(st.values())[0]["result"]), ([0, 1, 2], "ripped"))


if __name__ == "__main__":
    unittest.main()
