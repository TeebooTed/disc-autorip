"""Box-set mode: one name covers every disc of a set, and numbering continues disc to disc."""
import os, tempfile, unittest
from _support import load, write

class BoxSet(unittest.TestCase):
    def setUp(self):
        self.T = tempfile.mkdtemp(); T = self.T
        os.makedirs(f"{T}/lib/TV Shows"); os.makedirs(f"{T}/lib/Movies")
        write(f"{T}/overrides.tsv", "set:SHOW_S1_D#\tTV: Show | S01\nfp:OTHER\tTV: Other | S02\n")
        self.A, _ = load(f"""[general]
dry_run = false
log_file = {T}/autorip.log
overrides_file = {T}/overrides.tsv
staging_dir = {T}/staging
[nas]
type = folder
library_folder = {T}/lib
movies_subdir = Movies
tv_subdir = TV Shows
review_subdir = _autorip-review
[notify]
enabled = false
""", T)
        A = self.A; self.copied = []; self.notes = []
        A.library.mount_nas = lambda: True; A.library.nas_ready = lambda *a, **k: True; A.library.free_bytes = lambda p: 10**15
        A.notify.notify = lambda t, m, **k: self.notes.append(t); A.drive.eject = lambda *a, **k: None
        A.library.copy_to_nas = lambda s, d: (self.copied.append(os.path.basename(d)), "ok")[1]
        A.library.drop_staging = lambda s: None
        A.recovery.rip_with_recovery = lambda d, e, *a, **k: {"tid": e["id"], "status": "clean", "file": f"/tmp/t{e['id']}.mkv",
                                                               "tier": 1, "errors": [], "recovered": False}
        A.recovery.recovery_alert = lambda *a: None

    def rip(self, label, n_eps):
        A = self.A; self.copied.clear(); self.notes.clear()
        eps = [{"id": i, "secs": 1400, "bytes": 10, "segments": frozenset([100 * n_eps + i]), "chapters": 6} for i in range(n_eps)]
        fp = f"{label}||{n_eps}|1400|{10 * n_eps}"
        A.tv.handle_tv({"disc": label, "index": 0}, {2: ""}, fp, eps, lambda r, eject_it=False: r, label, eps)
        return list(self.copied)

    def test_set_pattern(self):
        d = self.A.detect.disc_set
        self.assertEqual(d("INUYASHA_S1_D3"), ("INUYASHA_S1_D#", 3))
        self.assertEqual(d("FRIENDS SEASON 2 DISC 4"), ("FRIENDS SEASON 2 DISC #", 4))
        self.assertEqual(d("BEBOP_VOL_2"), ("BEBOP_VOL_#", 2))
        for no in ("DVD_VIDEO", "DISC1", "MOVIE", "THE_MATRIX", "BD_ROM"): self.assertIsNone(d(no), no)

    def test_numbering_continues_across_discs(self):
        self.assertEqual(self.rip("SHOW_S1_D1", 4), [f"Show - S01E0{i}.mkv" for i in (1, 2, 3, 4)])
        self.assertEqual(self.rip("SHOW_S1_D2", 3), ["Show - S01E05.mkv", "Show - S01E06.mkv", "Show - S01E07.mkv"])
        self.assertNotIn("Check the episode numbers", self.notes)

    def test_out_of_order_disc_warns(self):
        self.rip("SHOW_S1_D1", 4)
        self.assertEqual(self.rip("SHOW_S1_D3", 2), ["Show - S01E05.mkv", "Show - S01E06.mkv"])
        self.assertIn("Check the episode numbers", self.notes)
        self.assertEqual(self.rip("SHOW_S1_D2", 3), ["Show - S01E05.mkv", "Show - S01E06.mkv", "Show - S01E07.mkv"])

    def test_exact_name_beats_set(self):
        ov = self.A.detect.load_overrides()
        self.assertEqual(self.A.detect.find_override(ov, "OTHER", "SHOW_S1_D9", ""), "TV: Other | S02")
        self.assertEqual(self.A.detect.find_override(ov, "x", "SHOW_S1_D9", ""), "TV: Show | S01")

if __name__ == "__main__":
    unittest.main()
