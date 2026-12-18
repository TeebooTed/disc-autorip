"""Season coverage: episode numbers from file names, gaps, and TMDB's episode count."""
import os, tempfile, unittest
from unittest import mock
from _support import load, write

class Coverage(unittest.TestCase):
    def setUp(self):
        T = self.T = tempfile.mkdtemp()
        tv = f"{T}/lib/TV Shows"
        for f in ("InuYasha (2000)/Season 01/InuYasha (2000) - S01E01.mkv", "InuYasha (2000)/Season 01/InuYasha (2000) - S01E02 - Title.mkv",
                  "InuYasha (2000)/Season 01/InuYasha (2000) - S01E05-E06.mkv", "InuYasha (2000)/Season 01/x.mkv.partial",
                  "Friends/Season 02/Friends - S02E03.mkv", "_autorip-review/whatever - S01E09.mkv"):
            os.makedirs(os.path.dirname(f"{tv}/{f}"), exist_ok=True); write(f"{tv}/{f}", "")
        write(f"{T}/overrides.tsv", "fp:x\tTV: InuYasha (2000) | S01 | tmdb=4498\n")
        self.A, _ = load(f"[general]\nlog_file = {T}/a.log\noverrides_file = {T}/overrides.tsv\n[nas]\ntype = folder\n"
                         f"library_folder = {T}/lib\nmovies_subdir = Movies\ntv_subdir = TV Shows\n[tmdb]\nenabled = true\n", T)

    def test_scan(self):
        got = self.A.coverage.scan_tv(f"{self.T}/lib/TV Shows")
        self.assertEqual(got, {"InuYasha (2000)": {1: {1, 2, 5, 6}}, "Friends": {2: {3}}})

    def test_gaps_and_tmdb(self):
        A = self.A
        with mock.patch.object(A.library, "nas_ready", return_value=True), \
             mock.patch.object(A.tmdb, "tmdb_season", return_value={n: f"T{n}" for n in range(1, 9)}) as season:
            rows = {r["show"]: r for r in A.coverage.coverage()}
        season.assert_called_once_with(4498, 1)
        self.assertEqual((rows["InuYasha (2000)"]["missing"], rows["InuYasha (2000)"]["expected"]), ([3, 4, 7, 8], 8))
        self.assertEqual((rows["Friends"]["missing"], rows["Friends"]["source"]), ([1, 2], "gaps"))
        self.assertEqual(A.coverage.compact([1, 2, 3, 5, 7, 8]), "1-3, 5, 7-8")

if __name__ == "__main__":
    unittest.main()
