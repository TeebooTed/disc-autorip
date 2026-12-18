"""Rip history: one line per disc, newest first, searchable."""
import tempfile, unittest
from _support import load

class History(unittest.TestCase):
    def test_write_and_search(self):
        T = tempfile.mkdtemp()
        A, _ = load(f"[general]\nlog_file = {T}/a.log\n", T); h = A.history
        h.start(); h.title({"tid": 0, "tier": 1, "status": "clean", "notes": []}); h.file("/lib/Movies/The Matrix (1999)/The Matrix (1999).mkv")
        h.write("fp1", "THE_MATRIX", "The Matrix", "movie", "ripped")
        h.start(); h.title({"tid": 3, "tier": 4, "status": "salvaged", "notes": ["Tier 4: 40 of 41 min kept"]}, "12 read errors")
        h.write("fp2", "INUYASHA_S1_D3", "", "tv", "tv-review")
        got = h.read()
        self.assertEqual([e["label"] for e in got], ["INUYASHA_S1_D3", "THE_MATRIX"])
        self.assertEqual(got[0]["titles"][0]["errors"], "12 read errors")
        self.assertEqual([e["label"] for e in h.read(query="matrix (1999).mkv")], ["THE_MATRIX"])
        self.assertEqual([e["label"] for e in h.read(query="tv-review")], ["INUYASHA_S1_D3"])

if __name__ == "__main__":
    unittest.main()
