"""Disc names: an exact-disc entry wins, then the label, and a generic label never matches on its own."""
import os, shutil, sys, tempfile, unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
from _support import load, write# noqa: E402
sys.path.insert(0, ROOT)

def load_autorip(tmp):
    return load("[general]\nlog_file = autorip.log\n", tmp)[0]

TL = [{"secs": 1500, "bytes": 7000}, {"secs": 1490, "bytes": 310}]

class FindOverride(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(); cls.A = load_autorip(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def test_fingerprint_matches_processed_json_format(self):
        self.assertEqual(self.A.detect.disc_fingerprint("DVD_VIDEO", "Bebop 2", TL), "DVD_VIDEO|Bebop 2|2|1500|7310")

    def test_exact_disc_wins_over_label(self):
        A = self.A; fp = A.detect.disc_fingerprint("SHOW_D2", "Show", TL)
        ov = {"show_d2": "TV: Show | S01", "fp:" + fp.lower(): "TV: Show | S01 | E05"}
        self.assertEqual(A.detect.find_override(ov, fp, "SHOW_D2", "Show"), "TV: Show | S01 | E05")
        self.assertEqual(A.detect.find_override(ov, A.detect.disc_fingerprint("SHOW_D2", "Show", TL[:1]), "SHOW_D2", "Show"), "TV: Show | S01")

    def test_generic_label_only_matches_by_fingerprint(self):
        A = self.A
        ov = {"dvd_video": "Some Movie (1999)"}
        self.assertIsNone(A.detect.find_override(ov, A.detect.disc_fingerprint("DVD_VIDEO", "", TL), "DVD_VIDEO", ""))
        fp = A.detect.disc_fingerprint("DVD_VIDEO", "Bebop 2", TL)
        ov["fp:" + fp.lower()] = "TV: Cowboy Bebop | S01 | E06"
        self.assertEqual(A.detect.find_override(ov, fp, "DVD_VIDEO", "Bebop 2"), "TV: Cowboy Bebop | S01 | E06")
        self.assertIsNone(A.detect.find_override(ov, A.detect.disc_fingerprint("DVD_VIDEO", "Other", TL), "DVD_VIDEO", "Other"))

    def test_disc_name_is_a_fallback(self):
        A = self.A
        self.assertEqual(A.detect.find_override({"cowboy bebop vol 2": "x"}, "", "DVD_VIDEO", "Cowboy Bebop Vol 2"), "x")

    def test_settings_writes_keys_autorip_reads(self):
        import autorip_settings as S
        tmp = tempfile.mkdtemp(); old = S.CONFIG
        try:
            S.CONFIG = os.path.join(tmp, "config.ini")
            write(S.CONFIG, f"[general]\noverrides_file = {tmp}/overrides.tsv\n")
            fp = self.A.detect.disc_fingerprint("DVD_VIDEO", "Bebop 2", TL)
            S.save_override("fp:" + fp, "TV: Cowboy Bebop | S01 | E06")
            S.save_override("SHOW_D1", "TV: Show | S01")
            got = {o["key"]: o for o in S.read_overrides()}
            self.assertTrue(got["fp:" + fp]["exact"]); self.assertEqual(got["fp:" + fp]["label"], "DVD_VIDEO")
            self.A.config.CFG.set("general", "overrides_file", f"{tmp}/overrides.tsv")
            self.assertEqual(self.A.detect.find_override(self.A.detect.load_overrides(), fp, "DVD_VIDEO", "Bebop 2"), "TV: Cowboy Bebop | S01 | E06")
            S.save_override("fp:" + fp, None)
            self.assertNotIn("fp:" + fp, {o["key"] for o in S.read_overrides()})
        finally:
            S.CONFIG = old; shutil.rmtree(tmp)

if __name__ == "__main__":
    unittest.main()
