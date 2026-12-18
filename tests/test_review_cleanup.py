"""Old review copies are deleted only after a re-queued disc lands in the library, and only inside the review folder."""
import json, os, shutil, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
from _support import load, read_json, write# noqa: E402
sys.path.insert(0, ROOT)

class ReviewCleanup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.lib = os.path.join(self.tmp, "lib")
        os.makedirs(os.path.join(self.tmp, "prog"))
        self.A, _ = load(
            f"[general]\nlog_file = logs/autorip.log\n[nas]\ntype = folder\nlibrary_folder = {self.lib}\n"
            "movies_subdir = Movies\ntv_subdir = TV Shows\nreview_subdir = _autorip-review\n", os.path.join(self.tmp, "prog"))
        self.review = os.path.join(self.lib, "Movies", "_autorip-review", "Show D1")
        os.makedirs(self.review)
        self.old = [os.path.join(self.review, f"Show D1 - 0{i}.mkv") for i in (1, 2)]
        for f in self.old: write(f, "x")
        self.outside = os.path.join(self.lib, "Movies", "Keep Me (2001).mkv"); write(self.outside, "x")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def pend(self, files):
        os.makedirs(self.A.config.STATE_DIR, exist_ok=True)
        write(self.A.library.PENDING_CLEANUP, json.dumps({"FP1": files}))

    def test_deletes_review_copies_and_empty_folder_only(self):
        self.pend(self.old + [self.outside])
        self.assertEqual(self.A.library.cleanup_old_review_copies("FP1"), 2)
        self.assertFalse(os.path.exists(self.review))            # emptied folder removed
        self.assertTrue(os.path.exists(os.path.join(self.lib, "Movies", "_autorip-review")))
        self.assertTrue(os.path.exists(self.outside))            # outside the review folder: never touched
        self.assertEqual(read_json(self.A.library.PENDING_CLEANUP), {})

    def test_other_discs_untouched_and_fresh_copies_kept(self):
        self.pend(self.old)
        self.assertEqual(self.A.library.cleanup_old_review_copies("OTHER"), 0)
        self.assertTrue(all(os.path.exists(f) for f in self.old))
        self.A.library.REVIEW_WRITTEN.append(self.old[0])                 # this run just wrote that same path
        self.assertEqual(self.A.library.cleanup_old_review_copies("FP1"), 1)
        self.assertTrue(os.path.exists(self.old[0]))

    def test_copy_records_review_files(self):
        src = os.path.join(self.tmp, "src.mkv"); write(src, os.urandom(1 << 16), "wb")
        dest = os.path.join(self.review, "Show D1 - 03.mkv")
        with mock.patch.object(self.A.library, "nas_ready", return_value=True):
            self.assertEqual(self.A.library.copy_to_nas(src, dest), "ok")
            self.assertEqual(self.A.library.copy_to_nas(src, os.path.join(self.lib, "TV Shows", "x.mkv")), "ok")
        self.assertEqual(self.A.library.REVIEW_WRITTEN, [dest])

    def test_settings_requeue_queues_cleanup(self):
        import autorip_settings as S
        state = os.path.join(self.tmp, "processed.json")
        write(state, json.dumps({"FP1": {"result": "tv-review", "review_files": self.old}}))
        with mock.patch.object(S, "state_file", return_value=state), mock.patch.object(S.subprocess, "run"):
            self.assertTrue(S.requeue("FP1", cleanup=True))
        self.assertEqual(read_json(os.path.join(self.tmp, "pending_cleanup.json"))["FP1"], sorted(self.old))
        self.assertNotIn("FP1", read_json(state))
        self.assertTrue(all(os.path.exists(f) for f in self.old))  # nothing deleted at re-queue time

if __name__ == "__main__":
    unittest.main()
