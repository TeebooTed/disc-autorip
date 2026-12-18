"""Progress reporting: percent, ETA, stage resets, and only the writer clears the file."""
import json, os, shutil, tempfile, time, unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
from _support import load, read_json, write# noqa: E402

def load_autorip(tmp):
    return load("[general]\nlog_file = autorip.log\n", tmp)[0]

class Progress(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.A = load_autorip(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def read(self):
        return read_json(self.A.progress.PROGRESS_FILE)

    def test_eta_from_stage_pace(self):
        A = self.A
        with mock.patch.object(time, "time", return_value=1000.0):
            A.progress.progress(stage="Ripping", tier=1, title="Title 1 of 3")
        with mock.patch.object(time, "time", return_value=1060.0):   # 25% after 60 s -> 180 s left
            A.progress.progress(pct=25.0, force=True)
        p = self.read()
        self.assertEqual((p["pct"], p["eta_sec"], p["stage"], p["tier"]), (25.0, 180, "Ripping", 1))

    def test_new_stage_resets_percent_and_eta(self):
        A = self.A
        A.progress.progress(stage="Ripping", tier=1); A.progress.progress(pct=90.0, force=True)
        A.progress.progress(stage="Imaging the disc", tier=3)
        p = self.read()
        self.assertIsNone(p["pct"]); self.assertIsNone(p["eta_sec"]); self.assertEqual(p["tier"], 3)

    def test_no_eta_too_early(self):
        A = self.A
        with mock.patch.object(time, "time", return_value=1000.0): A.progress.progress(stage="Ripping")
        with mock.patch.object(time, "time", return_value=1005.0): A.progress.progress(pct=50.0, force=True)
        self.assertIsNone(self.read()["eta_sec"])

    def test_only_the_writer_clears(self):
        A = self.A
        os.makedirs(os.path.dirname(A.progress.PROGRESS_FILE), exist_ok=True)
        write(A.progress.PROGRESS_FILE, json.dumps({"stage": "someone else's rip"}))
        A.progress.progress_clear()                       # this process never reported: leave it alone
        self.assertTrue(os.path.exists(A.progress.PROGRESS_FILE))
        A.progress.progress(stage="Ripping"); A.progress.progress_clear()
        self.assertFalse(os.path.exists(A.progress.PROGRESS_FILE))

if __name__ == "__main__":
    unittest.main()
