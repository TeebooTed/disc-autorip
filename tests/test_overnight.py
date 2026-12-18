"""Quiet hours and overnight recovery."""
import datetime, os, tempfile, unittest
from unittest import mock
from _support import load, write

def at(h, m=0): return datetime.datetime(2026, 12, 15, h, m)

class Windows(unittest.TestCase):
    def test_in_window(self):
        A, _ = load("[general]\nlog_file = /tmp/x.log\n")
        w = A.config.in_window
        self.assertTrue(w("22:00", "07:00", at(23))); self.assertTrue(w("22:00", "07:00", at(6, 59)))
        self.assertFalse(w("22:00", "07:00", at(7))); self.assertFalse(w("22:00", "07:00", at(12)))
        self.assertTrue(w("01:00", "05:00", at(3))); self.assertFalse(w("01:00", "05:00", at(5, 30)))
        self.assertFalse(w("nonsense", "07:00", at(3)))

class Deferral(unittest.TestCase):
    def setUp(self):
        T = self.T = tempfile.mkdtemp(); os.makedirs(f"{T}/lib/TV Shows/Show/Season 01")
        write(f"{T}/lib/TV Shows/Show/Season 01/Show - S01E01.mkv", "")     # already ripped earlier
        write(f"{T}/overrides.tsv", "SHOW_D1\tTV: Show | S01 | E01\n")
        self.A, _ = load(f"[general]\ndry_run = false\nlog_file = {T}/a.log\noverrides_file = {T}/overrides.tsv\nstaging_dir = {T}/st\n"
                         f"[nas]\ntype = folder\nlibrary_folder = {T}/lib\nmovies_subdir = Movies\ntv_subdir = TV Shows\n"
                         "[notify]\nenabled = false\n[recovery]\nslow_tiers_overnight = true\n", T)
        A = self.A
        A.library.mount_nas = lambda: True; A.library.nas_ready = lambda *a, **k: True; A.library.free_bytes = lambda p: 10**15
        A.drive.eject = lambda *a, **k: None; A.library.drop_staging = lambda s: None
        self.copied = []; A.library.copy_to_nas = lambda s, d: (self.copied.append(os.path.basename(d)), "ok")[1]

    def test_damaged_title_waits_and_others_are_kept(self):
        A = self.A; ripped = []
        def ladder(d, e, *a, **k):
            ripped.append(e["id"])
            if e["id"] == 2: return {"tid": 2, "status": "deferred", "file": None, "tier": 2, "errors": [], "recovered": False, "why": "night"}
            return {"tid": e["id"], "status": "clean", "file": f"/tmp/t{e['id']}.mkv", "tier": 1, "errors": [], "recovered": False}
        A.recovery.rip_with_recovery = ladder
        eps = [{"id": i, "secs": 1400, "bytes": 10, "segments": frozenset([i]), "chapters": 6} for i in range(3)]
        result = A.tv.handle_tv({"disc": "SHOW_D1", "index": 0}, {2: ""}, "fpN", eps,
                                lambda r, eject_it=False, extra=None: (r, eject_it, extra), "SHOW_D1", eps)
        self.assertEqual(result[:2], ("deferred-recovery", False))    # disc stays in the drive
        self.assertEqual((result[2]["titles"], result[2]["slow_only"]), ([2], [2]))   # what the night run finishes
        self.assertEqual(ripped, [1, 2])                               # title 0 (E01) was already in the library
        self.assertEqual(self.copied, ["Show - S01E02.mkv"])

    def test_a_deferred_title_and_a_failed_copy_are_both_kept_for_the_night(self):
        # Review round 9, item 9: a failed copy used to win, so the disc was recorded as tv-partial and the
        # deferred title was never finished overnight.
        A = self.A
        def ladder(d, e, *a, **k):
            if e["id"] == 2: return {"tid": 2, "status": "deferred", "file": None, "tier": 2, "errors": [], "recovered": False, "why": "night"}
            return {"tid": e["id"], "status": "clean", "file": f"/tmp/t{e['id']}.mkv", "tier": 1, "errors": [], "recovered": False}
        A.recovery.rip_with_recovery = ladder
        A.library.copy_to_nas = lambda s, d: "size-mismatch" if "E02" in d else "ok"
        eps = [{"id": i, "secs": 1400, "bytes": 10, "segments": frozenset([i]), "chapters": 6} for i in range(4)]
        r, eject_it, extra = A.tv.handle_tv({"disc": "SHOW_D1", "index": 0}, {2: ""}, "fpN", eps,
                                            lambda r, eject_it=False, extra=None: (r, eject_it, extra), "SHOW_D1", eps)
        self.assertEqual((r, eject_it), ("deferred-recovery", False))
        self.assertEqual(extra["titles"], [1, 2])          # title 1's copy failed, title 2 was deferred
        self.assertEqual(extra["slow_only"], [2])          # only title 2 skips tiers 1-2 tonight
        self.assertEqual(len(extra["failed"]), 1); self.assertIn("E02", extra["failed"][0])

    def test_all_titles_deferred_still_reserves_the_episode_numbers(self):
        A = self.A
        A.recovery.rip_with_recovery = lambda d, e, *a, **k: {"tid": e["id"], "status": "deferred", "file": None,
                                                               "tier": 2, "errors": [], "recovered": False, "why": "night"}
        eps = [{"id": i, "secs": 1400, "bytes": 10, "segments": frozenset([i]), "chapters": 6} for i in (1, 2)]
        write(f"{self.T}/overrides.tsv", "SHOW_D2\tTV: Show | S02\n")
        r = A.tv.handle_tv({"disc": "SHOW_D2", "index": 0}, {2: ""}, "fpM", eps,
                           lambda r, eject_it=False, extra=None: r, "SHOW_D2", eps)
        self.assertEqual(r, "deferred-recovery")
        import json
        with open(f"{self.T}/state/tv_counters.json") as f: cnt = json.load(f)
        self.assertEqual(cnt["show|S02"], 3)               # E01-E02 held for this disc
        self.assertEqual(cnt["_discs"]["fpM"], 1)

    def test_ladder_skips_tiers_1_and_2_for_a_deferred_title(self):
        A = self.A; calls = []
        def rip_once(*a, **k):
            calls.append(a[4] if len(a) > 4 else k.get("tag")); return {"file": None, "rc": 1, "errors": [], "partial": None, "failed": 1, "clean": False}
        with mock.patch.object(A.recovery, "rip_once", rip_once), mock.patch.object(A.config, "overnight_now", return_value=True), \
                mock.patch.object(A.recovery, "rcb", lambda k, d=False: False if k in ("tier3", "tier4") else d):
            r = A.recovery._ladder({"index": 0, "drive": "X"}, {"id": 4, "secs": 60}, f"{self.T}/rip", 60, "L",
                                   {"skip_tier1": {4}, "skip_tier2": {4}})
        self.assertEqual(calls, [])                         # neither tier 1 nor tier 2 ran again
        self.assertEqual(r["tier"], 2)

    def test_ladder_defers_outside_the_night(self):
        A = self.A
        fail = {"file": None, "rc": 1, "errors": [], "partial": None, "failed": 1, "clean": False}
        with mock.patch.object(A.recovery, "rip_once", return_value=fail), mock.patch.object(A.config, "overnight_now", return_value=False):
            r = A.recovery._ladder({"index": 0, "drive": "X"}, {"id": 4, "secs": 60}, f"{self.T}/rip", 60, "L", {})
        self.assertEqual(r["status"], "deferred")

if __name__ == "__main__":
    unittest.main()
