"""Dale's report of 2027-01-01: a copy moved mid-transfer crashed the pass and the disc was ripped again (Bug 4);
Next step said "Nothing needed from you" through a 5-hour recovery, and tier 2 hung for 85 minutes (Bug 5);
Toy Story's three versions of the film made autorip ask which is the movie, and a 20-minute piece was filed under
the film's name (Bug 7)."""
import os, shutil, sys, tempfile, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import load, read, read_json, write   # noqa: E402
from test_classify import title, tl                 # noqa: E402
import test_upgrade                                 # noqa: E402


class MovedCopy(unittest.TestCase):
    def setUp(self):
        T = self.T = tempfile.mkdtemp(); os.makedirs(f"{T}/lib/Movies/Action & Adventure")
        self.addCleanup(shutil.rmtree, T, True)
        self.A, _ = load(f"[general]\ndry_run = false\nlog_file = {T}/a.log\nstaging_dir = {T}/st\n[nas]\ntype = folder\n"
                         f"library_folder = {T}/lib\nmovies_subdir = Movies\n[notify]\nenabled = false\n", T)
        self.A.library.nas_ready = lambda *a, **k: True
        self.src = f"{T}/src.mkv"; write(self.src, os.urandom(1 << 20), "wb")
        self.dest = f"{T}/lib/Movies/Fellowship (2001)/Fellowship (2001).mkv"
        self.moved = f"{T}/lib/Movies/Action & Adventure/Fellowship (2001)"

    def copy_then_move(self, full=True):
        real = self.A.library._copy_bytes
        def cb(src, part):
            real(src, part)
            if not full:
                with open(part, "r+b") as f: f.truncate(1000)
            shutil.move(os.path.dirname(part), self.moved)     # someone moved the folder during the copy
        return mock.patch.object(self.A.library, "_copy_bytes", cb)

    def test_a_copy_moved_into_a_genre_folder_is_finished_there(self):
        with self.copy_then_move():
            self.assertEqual(self.A.library.copy_to_nas(self.src, self.dest), "ok")
        final = f"{self.moved}/Fellowship (2001).mkv"
        self.assertEqual(self.A.library.MOVED.get(self.dest), final)
        self.assertEqual(read(final, "rb"), read(self.src, "rb"))
        self.assertFalse(os.path.exists(final + ".partial"))

    def test_an_incomplete_moved_copy_is_a_mismatch_not_a_crash(self):
        with self.copy_then_move(full=False):
            self.assertEqual(self.A.library.copy_to_nas(self.src, self.dest), "mismatch")
        self.assertTrue(os.path.exists(self.src))

    def test_a_copy_that_vanished_is_a_failed_copy(self):
        real = self.A.library._copy_bytes
        def cb(src, part): real(src, part); os.remove(part)
        with mock.patch.object(self.A.library, "_copy_bytes", cb):
            self.assertEqual(self.A.library.copy_to_nas(self.src, self.dest), "failed")
        self.assertIn("disappeared during the copy", read(f"{self.T}/a.log"))


class Crash(unittest.TestCase):
    """A pass stopped by an error records "crashed", so the disc isn't ripped again on the next poll."""
    FP = test_upgrade.Flow.FP
    tearDown = test_upgrade.Flow.tearDown

    def setUp(self):
        test_upgrade.Flow.setUp(self)
        os.remove(self.old)                                    # nothing in the library: a plain rip
        self.boom = [True]
        copy = self.A.copy_to_nas
        def bad(src, dest):
            if self.boom[0]: raise RuntimeError("something broke")
            return copy(src, dest)
        self.A.copy_to_nas = bad

    def run_once(self):
        try: self.A.run_trigger()
        except RuntimeError: return "crashed"
        return "ran"

    def reinsert(self):
        self.present[0] = False; self.A.run_trigger(); self.present[0] = True

    def test_a_crash_is_recorded_and_not_ripped_again_until_put_back(self):
        self.assertEqual(self.run_once(), "crashed")
        e = read_json(self.i.state)[self.FP]
        self.assertEqual((e["result"], e["crashes"]), ("crashed", 1))
        self.assertIn("something broke", e["error"])
        self.run_once()
        self.assertEqual(len(self.rips), 1)                   # still in the drive: not ripped again
        self.reinsert(); self.boom[0] = False
        self.run_once()
        self.assertEqual((len(self.rips), read_json(self.i.state)[self.FP]["result"]), (2, "ripped"))

    def test_after_two_crashes_only_rip_again_tries_it(self):
        self.run_once(); self.reinsert(); self.run_once()
        self.assertEqual(read_json(self.i.state)[self.FP]["crashes"], 2)
        self.reinsert(); self.run_once()
        self.assertEqual(len(self.rips), 2)
        self.assertIn("use Rip again", read(self.A.pkg.config.LOG))


class NextStepWhileRipping(unittest.TestCase):
    def setUp(self):
        self.i = test_upgrade.Install(); self.addCleanup(self.i.cleanup)
        import autorip_settings as S
        self.S = S

    def test_a_recovery_tier_says_recovering(self):
        pr = {"stage": "Imaging the disc", "tier": 3, "disc_name": "Strange New Worlds S1 D2", "pct": 11.0,
              "eta_sec": 3000, "detail": "12 MB unreadable so far"}
        with mock.patch.object(self.S, "read_progress", lambda: dict(pr)), \
             mock.patch.object(self.S, "waiting_disc", lambda d=None: None), \
             mock.patch.object(self.S, "upgrade_lists", lambda: ([], [])):
            ns = self.S.next_step("disc")
        self.assertEqual(ns["state"], "recovering")
        self.assertEqual(ns["text"], "Nothing needed from you. Recovering a damaged disc (tier 3 of 4). Imaging the "
                                     "disc: Strange New Worlds S1 D2, 11%, about 50 min left (12 MB unreadable so far).")

    def test_progress_writes_the_next_step_file(self):
        P = self.i.A.pkg.progress
        calls = []
        with mock.patch.object(P, "write_next_step", lambda force=False: calls.append(force)):
            P.progress(stage="Imaging the disc", tier=3)
            P.progress(pct=50.0, force=True)
        self.assertTrue(calls and calls[0] is True)           # a stage change writes it at once
        P.progress_clear()


class StallWatch(unittest.TestCase):
    def setUp(self):
        self.i = test_upgrade.Install("[recovery]\nstall_minutes = 0.01\n"); self.addCleanup(self.i.cleanup)
        self.R = self.i.A.pkg.recovery

    class Proc:
        def __init__(self): self.killed = False
        def poll(self): return 0 if self.killed else None
        def kill(self): self.killed = True

    def test_an_attempt_without_progress_is_stopped(self):
        p, notes = self.Proc(), []
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True)
        with mock.patch.object(self.R, "STALL_CHECK_SEC", 0.05), \
             mock.patch.object(self.R.notify, "notify", lambda t, m, **k: notes.append(t)):
            hit = self.R.stall_watch(p, d, "Ripping at a slower drive speed", 0, [time.monotonic()])
            for _ in range(100):
                if p.killed: break
                time.sleep(0.05)
        self.assertTrue(p.killed); self.assertTrue(hit); self.assertEqual(notes, ["Drive stuck"])

    def test_progress_keeps_it_going(self):
        p = self.Proc(); moved = [time.monotonic()]
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True)
        with mock.patch.object(self.R, "STALL_CHECK_SEC", 0.05), mock.patch.object(self.R.notify, "notify", lambda *a, **k: None):
            self.R.stall_watch(p, d, "Ripping", 0, moved)
            for _ in range(20):
                moved[0] = time.monotonic(); time.sleep(0.05)
        self.assertFalse(p.killed); p.killed = True

    def test_zero_turns_it_off(self):
        self.i.A.pkg.config.CFG.set("recovery", "stall_minutes", "0")
        self.assertEqual(self.R.stall_watch(self.Proc(), "/nonexistent", "Ripping", 0, [0]), [])


def toy_story(title_fn=title):
    return tl(title_fn(19, 4864 / 60, [66, 405, 401, 406, 402, 407, 403, 408, 404, 409, 410], gb=30),
              title_fn(27, 4887 / 60, [66, 504, 401, 506, 402, 508, 403, 510, 404, 512, 538, 540], gb=30),
              title_fn(28, 4887 / 60, [66, 505, 401, 507, 402, 509, 403, 511, 404, 513, 539, 541], gb=30),
              title_fn(6, 995 / 60, [700]), title_fn(7, 1220 / 60, [701]),
              title_fn(20, 1141 / 60, list(range(600, 610))), title_fn(37, 1178 / 60, [403]))


class ToyStory(unittest.TestCase):
    def setUp(self):
        self.i = test_upgrade.Install(); self.addCleanup(self.i.cleanup); self.d = self.i.A.pkg.detect

    def test_the_three_versions_are_one_film_and_it_doesnt_ask(self):
        T = toy_story()
        kind, main = self.d.classify(T, False)
        self.assertEqual((kind, main["id"]), ("movie", 27))
        pick, cands, sure = self.d.pick_main(T, main)
        self.assertEqual((pick["id"], sorted(c["id"] for c in cands), sure), (27, [19, 27, 28], True))

    def test_decoys_that_jump_around_the_same_amount_still_ask(self):
        film = list(range(1, 13))
        T = tl(title(1, 120, [1, 2, 3, 7, 4, 5, 6, 8, 9, 10, 11, 12]), title(2, 120, [1, 4, 2, 3, 5, 6, 7, 8, 9, 10, 11, 12]),
               title(3, 120, [1, 2, 5, 3, 4, 6, 7, 8, 9, 10, 11, 12]), title(4, 20, film[:2]))
        kind, main = self.d.classify(T, False)
        self.assertEqual(self.d.pick_main(T, main)[2], False)

    def test_a_short_piece_is_never_filed_under_the_films_name(self):
        run = self.i.A.pkg.run
        T = toy_story()
        self.assertEqual(run.fragment_of_longer(T, [t for t in T if t["id"] == 37][0])["id"], 27)
        self.assertIsNone(run.fragment_of_longer(T, [t for t in T if t["id"] == 19][0]))


if __name__ == "__main__":
    unittest.main()
