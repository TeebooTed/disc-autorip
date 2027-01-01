"""2026-12-27: a double feature put back in with one film already ripped had its second film ripped, then stayed in
the drive. Once every film on a disc is ripped or in the library, the disc is ejected, however the last film ended,
and the log says so. A disc waiting for its films' names that was taken out and put back between two polls was left
alone as "handled already"; it's now continued."""
import os, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import write                       # noqa: E402
from test_movies import robot                    # noqa: E402
from test_multiple_films import Flow             # noqa: E402

GIB = 2**30
DOUBLE = robot("DOUBLE_FEATURE_D1", "Double Feature", [("1:35:00", 25 * GIB, "10,11,12"), ("1:28:00", 23 * GIB, "20,21,22"),
                                                        ("0:02:00", GIB, "90")])
TRIPLE = robot("TRIPLE_FEATURE_D1", "Triple Feature", [("1:35:00", 25 * GIB, "10,11"), ("1:28:00", 23 * GIB, "20,21"),
                                                        ("1:41:00", 27 * GIB, "30,31")])
BOTH = "FILMS: 0=Film A (2001) | 1=Film B (2002)"


class Eject(unittest.TestCase):
    setUp = Flow.setUp
    run_disc = Flow.run_disc

    def lib(self, *names):
        for n in names:
            os.makedirs(f"{self.T}/lib/Movies/{n}"); write(f"{self.T}/lib/Movies/{n}/{n}.mkv", "x")

    def rule(self, label, text):
        write(self.ov, f"{label}\t{text}\n")

    def passes(self, disc, n):
        for _ in range(n): st = self.run_disc(disc)
        return list(st.values())[0]

    def log(self):
        with open(f"{self.T}/a.log") as f: return f.read()

    def test_first_film_in_the_library_second_ripped(self):
        self.lib("Film A (2001)"); self.rule("DOUBLE_FEATURE_D1", BOTH)
        e = self.passes(DOUBLE, 2)
        self.assertEqual((self.ripped, self.ejects, e["titles_ripped"], e["titles_left"]), ([1], 1, [0, 1], []))
        self.assertIn("all 2 films done (title(s) 0, 1 ripped or in the library); ejecting", self.log())

    def test_first_ripped_second_in_the_library(self):
        self.lib("Film B (2002)"); self.rule("DOUBLE_FEATURE_D1", BOTH)
        e = self.passes(DOUBLE, 2)
        self.assertEqual((self.ripped, self.ejects, e["result"]), ([0], 1, "present"))

    def test_both_in_the_library(self):
        self.lib("Film A (2001)", "Film B (2002)"); self.rule("DOUBLE_FEATURE_D1", BOTH)
        e = self.passes(DOUBLE, 2)
        self.assertEqual((self.ripped, self.ejects, e["titles_ripped"]), ([], 1, [0, 1]))
        self.passes(DOUBLE, 2)                                  # still in the drive: not ejected again
        self.assertEqual(self.ejects, 1)

    def test_three_films_the_middle_one_in_the_library(self):
        self.lib("Film B (2002)"); self.rule("TRIPLE_FEATURE_D1", BOTH + " | 2=Film C (2003)")
        e = self.passes(TRIPLE, 3)
        self.assertEqual((self.ripped, self.ejects, e["titles_ripped"]), ([0, 2], 1, [0, 1, 2]))

    def test_the_last_films_copy_already_there(self):
        """The copy finds a file at the destination ("exists"): the film counts as done, and the disc comes out."""
        self.rule("DOUBLE_FEATURE_D1", BOTH)
        copy = self.A.library.copy_to_nas
        self.A.library.copy_to_nas = lambda s, d: "exists" if "Film B" in d else copy(s, d)
        e = self.passes(DOUBLE, 2)
        self.assertEqual((self.ripped, e["titles_left"], self.ejects), ([0, 1], [], 1))

    def test_put_back_quickly_while_waiting_for_a_name(self):
        self.rule("DOUBLE_FEATURE_D1", "FILMS: 0=Film A (2001)")
        e = self.passes(DOUBLE, 2)
        self.assertEqual((e["result"], self.ripped), ("needs-films", [0]))
        self.rule("DOUBLE_FEATURE_D1", BOTH)                    # named in the file, not on the settings screen
        self.A.drive.tray_emptied()                             # out and back in before a poll saw the drive empty
        e = self.passes(DOUBLE, 1)
        self.assertEqual((self.ripped, self.ejects, e["result"]), ([0, 1], 1, "ripped"))

    def test_after_one_is_left_out_the_question_counts_whats_left(self):
        """2026-12-31 (Transformers, The Matrix): still "2 different films on this disc" with one film left."""
        st = self.run_disc(DOUBLE); fp = list(st)[0]
        S = Flow.settings(self)
        self.assertTrue(S.answer_disc(fp, title_number=1, skip=True)[0])
        e = self.passes(DOUBLE, 1)
        self.assertEqual((e["result"], e["reason"], [c["id"] for c in e["candidates"]]),
                         ("needs-films", "1 film left to name", [0]))
        title_, text = self.notes[-1]
        self.assertEqual(title_, "Name this film")
        self.assertIn("title(s) 1 left out. 1 film left to name", text)

    def test_left_out_film_then_eject(self):
        """A film you chose not to rip counts as done for ejecting."""
        st = self.run_disc(DOUBLE); fp = list(st)[0]
        S = Flow.settings(self)
        self.assertTrue(S.answer_disc(fp, title_number=0, name="Film A (2001)")[0])
        self.assertTrue(S.answer_disc(fp, title_number=1, skip=True)[0])
        e = self.passes(DOUBLE, 1)
        self.assertEqual((self.ripped, self.ejects, e["titles_skipped"]), ([0], 1, [1]))
        self.assertIn("1 not to rip); ejecting", self.log())


if __name__ == "__main__":
    unittest.main()
