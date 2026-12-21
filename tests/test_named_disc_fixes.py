"""Dale, 2026-12-19: a name saved for one exact disc isn't stopped by a near match to a different library film,
and the Disc name box doesn't fall back to an older disc while a disc is in the drive."""
import json, os, tempfile, unittest
from _support import load, read_json, write
from test_movies import robot

CINDERELLA = robot("Cinderella", "Cinderella", [("1:45:22", 30_000_000_000, "1,2,3,4"), ("0:11:24", 2_000_000_000, "5")])
TROLLS = robot("TROLLS", "Trolls", [("1:32:26", 27_000_000_000, "1,2,3,4"), ("0:13:33", 2_000_000_000, "5")])


class NamedDiscBypassesNearMatch(unittest.TestCase):
    def setUp(self):
        T = self.T = tempfile.mkdtemp(); os.makedirs(f"{T}/lib/Movies")
        self.ov = f"{T}/overrides.tsv"; write(self.ov, "")
        self.A, _ = load(f"[general]\nenabled = true\ndry_run = false\nlog_file = {T}/a.log\noverrides_file = {self.ov}\n"
                         f"staging_dir = {T}/st\nstate_file = {T}/processed.json\nlock_file = {T}/lock\n"
                         f"[nas]\ntype = folder\nlibrary_folder = {T}/lib\nmovies_subdir = Movies\ntv_subdir = TV Shows\n"
                         "[notify]\nenabled = false\n[hold]\nenabled = false\n[movies]\neditions = longest\n", T)
        A = self.A; self.ripped, self.copied, self.notes = [], [], []
        A.drive.disc_present_quick = lambda: True; A.drive.drive_preflight = lambda *a: None
        A.drive.eject = lambda *a, **k: True; A.recovery.restore_stale_settings = lambda: None
        A.library.nas_ready = lambda *a, **k: True; A.library.free_bytes = lambda p: 10**15
        A.library.drop_staging = lambda s: None; A.notify.notify = lambda t, m, **k: self.notes.append(t)
        A.library.copy_to_nas = lambda s, d: (self.copied.append(os.path.relpath(d, f"{T}/lib/Movies")), "ok")[1]
        A.recovery.rip_with_recovery = lambda d, t, *a, **k: (self.ripped.append(t["id"]), {"tid": t["id"], "status": "clean",
                                       "file": f"/tmp/t{t['id']}.mkv", "tier": 1, "errors": [], "recovered": False})[1]

    def lib(self, rel):
        p = f"{self.T}/lib/Movies/{rel}"; os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f: f.write(b"x")

    def run_disc(self, text):
        self.A.drive.mkv_info = lambda target="disc:9999", timeout=600: text
        self.A.run.run_trigger()
        return read_json(f"{self.T}/processed.json")

    def fp_of(self, st):
        return list(st)[0]

    def name_it(self, fp, value):
        with open(self.ov, "a") as f: f.write(f"fp:{fp}\t{value}\n")
        st = read_json(f"{self.T}/processed.json"); st.pop(fp, None)
        write(f"{self.T}/processed.json", json.dumps(st))

    def check_bypass(self, disc, libfile, value, dest):
        self.lib(libfile)
        st = self.run_disc(disc)
        fp = self.fp_of(st)
        self.assertEqual(st[fp]["result"], "ambiguous", st[fp])          # without a saved name it asks
        self.assertEqual(self.ripped, [])
        self.name_it(fp, value)
        st = self.run_disc(disc)
        self.assertEqual(self.ripped, [0])
        self.assertEqual(self.copied, [dest])
        self.assertEqual(st[fp]["result"], "ripped")

    def test_cinderella_2015_named_is_ripped_as_its_own_film(self):
        self.check_bypass(CINDERELLA, "Cinderella Signature Collection/Cinderella Signature Collection.mkv",
                          "Cinderella (2015)", "Cinderella (2015)/Cinderella (2015).mkv")

    def test_trolls_2016_named_is_ripped_as_its_own_film(self):
        self.check_bypass(TROLLS, "Christmas/TROLLS_HOLIDAY/Trolls Holiday (2017).mkv",
                          "Trolls (2016) | title=0", "Trolls (2016)/Trolls (2016).mkv")

    def test_exact_match_still_stops_a_named_disc(self):
        self.lib("Cinderella (2015)/Cinderella (2015).mkv")
        st = self.run_disc(CINDERELLA); fp = self.fp_of(st)
        self.name_it(fp, "Cinderella (2015)")
        st = self.run_disc(CINDERELLA)
        self.assertEqual(self.ripped, [])
        self.assertEqual(st[fp]["result"], "present")

    def test_label_override_does_not_bypass(self):
        self.lib("Cinderella Signature Collection/Cinderella Signature Collection.mkv")
        write(self.ov, "Cinderella\tCinderella (2015)\n")
        st = self.run_disc(CINDERELLA); fp = self.fp_of(st)
        self.assertEqual(self.ripped, [])
        self.assertEqual(st[fp]["result"], "ambiguous")
