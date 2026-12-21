"""Quick / full recovery mode: in quick mode a disc with read errors is set aside (ejected, listed as needing
recovery), never marked finished; back in full mode it resumes at tier 2 for just the titles that failed.
Run: python3 -m unittest discover tests"""
import json, os, subprocess, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_safety import ROOT, Install, read_json, write   # noqa: E402

READ_ERR = {"kind": "MEDIUM ERROR", "hard": True, "file": "00800.m2ts", "offset": 1234, "msg": "MEDIUM ERROR"}
FAIL = {"clean": False, "errors": [READ_ERR], "partial": None, "file": None, "rc": 1, "failed": 1}


class Ladder(unittest.TestCase):
    """_ladder with a fake MakeMKV: which tiers run, and with which settings."""
    def setUp(self):
        self.i = None

    def tearDown(self):
        if self.i: self.i.cleanup()

    def load(self, mode, results):
        self.i = Install(f"[recovery]\nmode = {mode}\nquick_retry_count = 2\ntier3 = false\ntier4 = false\n")
        A = self.i.A
        self.calls, self.overrides = [], []
        def rip_once(source, tid, rip_dir, minlength, tag="t1", settings=None, tinfo=None):
            self.calls.append(tag)
            if settings: self.overrides.append(settings)
            return dict(results.pop(0))
        A.rip_once = rip_once
        A._promote = lambda f, d: f
        A.sdftool_names = lambda: []
        return A

    def ladder(self, A, ctx):
        return A._ladder({"index": 0, "device": "/dev/disk9", "drive": ""}, {"id": 3, "secs": 2700},
                         os.path.join(self.i.T, "rip"), 900, "DISC", ctx)

    def test_quick_mode_sets_a_damaged_title_aside_after_tier_1(self):
        A = self.load("quick", [FAIL, FAIL])
        r = self.ladder(A, {})
        self.assertEqual(r["status"], "needs-recovery")
        self.assertEqual(self.calls, ["tier1"])                       # tier 2 never runs
        self.assertEqual(self.overrides, [{"io_ErrorRetryCount": "2"}])  # fewer re-reads, temporarily

    def test_quick_mode_failure_without_read_errors_is_not_set_aside(self):
        # e.g. an expired MakeMKV key: nothing recovery could fix, so it's a plain failure with the real reason
        A = self.load("quick", [dict(FAIL, errors=[], rc=2)])
        r = self.ladder(A, {})
        self.assertEqual((r["status"], r.get("not_read_error")), ("failed", True))
        self.assertEqual(self.calls, ["tier1"])
        notes = []
        A.notify = lambda t, m, **k: notes.append((t, m))
        A.recovery_alert("Disc", r)
        self.assertEqual(notes[0][0], "Rip failed"); self.assertIn("no read errors", notes[0][1])

    def test_quick_mode_keeps_a_clean_title(self):
        A = self.load("quick", [dict(FAIL, clean=True, file="/x.mkv")])
        self.assertEqual(self.ladder(A, {})["status"], "clean")

    def test_full_mode_resume_starts_at_tier_2(self):
        A = self.load("full", [dict(FAIL, clean=True, file="/x.mkv")])
        r = self.ladder(A, {"skip_tier1": {3}})
        self.assertEqual(self.calls, ["tier2"])
        self.assertEqual((r["status"], r["tier"]), ("clean", 2))

    def test_full_mode_other_titles_still_start_at_tier_1(self):
        A = self.load("full", [FAIL, dict(FAIL, clean=True, file="/x.mkv")])
        self.ladder(A, {"skip_tier1": {7}})
        self.assertEqual(self.calls, ["tier1", "tier2"])
        self.assertNotIn({"io_ErrorRetryCount": "2"}, self.overrides)   # full mode keeps the normal retry count


class Trigger(unittest.TestCase):
    """run_trigger with a fake drive holding a one-title movie disc, up to the point of ripping."""
    FP = "DISC|Some Movie|1|5400|30000000000"

    def setUp(self):
        self.i = None

    def tearDown(self):
        for f in getattr(self, "locks", []):
            if f: f.close()
        if self.i: self.i.cleanup()

    def load(self, mode, state=None):
        self.i = Install(f"[recovery]\nmode = {mode}\n")
        if state is not None: write(self.i.state, json.dumps(state))
        A = self.i.A
        A.CFG.set("general", "min_length_sec", "2700"); A.CFG.set("general", "staging_dir", f"{self.i.T}/staging")
        real_lock = A.try_rip_lock
        def lock():
            f = real_lock(); self.locks.append(f); return f
        A.try_rip_lock = lock
        self.ejected, self.notes, self.locks = [], [], []
        main = {"id": 0, "secs": 5400, "bytes": 30000000000}
        A.start_hold = lambda *a: None; A.restore_stale_settings = lambda: None
        A.disc_present_quick = lambda: True; A.mkv_info = lambda *a: ""
        A.parse_robot = lambda s: ([{"state": 2, "drive": "BD", "disc": "DISC", "index": 0, "device": "/dev/disk9"}],
                                   {2: "Some Movie"}, [])
        A.drive_preflight = lambda *a: None
        A.summarize_titles = lambda t: [main]
        A.classify = lambda tl, tv, **k: ("movie", main)
        A.load_overrides = lambda: {}
        self.real_eject = A.eject
        A.eject = lambda: self.ejected.append(1)
        A.notify = lambda t, m, **k: self.notes.append(t)
        return A

    def test_a_set_aside_disc_in_quick_mode_is_ejected_with_a_reminder(self):
        A = self.load("quick", {self.FP: {"result": "needs-recovery", "titles": [0]}})
        A.mount_nas = lambda: self.fail("must not try to rip it again in quick mode")
        self.assertEqual(A.run_trigger(), 0)
        self.assertEqual(self.ejected, [1]); self.assertEqual(self.notes, ["Switch to Full recovery first"])
        self.assertEqual(A.run_trigger(), 0)              # next poll, disc still there: no repeat for 10 minutes
        self.assertEqual(self.ejected, [1])
        self.assertEqual(read_json(self.i.state)[self.FP]["result"], "needs-recovery")

    def test_a_finished_disc_is_still_left_alone(self):
        A = self.load("full", {self.FP: {"result": "ripped"}})
        A.mount_nas = lambda: self.fail("already handled")
        self.assertEqual(A.run_trigger(), 0)

    def test_back_in_full_mode_but_library_down_keeps_the_disc_on_the_list(self):
        A = self.load("full", {self.FP: {"result": "needs-recovery", "titles": [0], "name": "Some Movie"}})
        A.mount_nas = lambda: False
        A.jellyfin_lookup_year = lambda n: (None, None)
        A.check_library = lambda n, lib, year=None: ("absent", None)
        A.run_trigger()
        e = read_json(self.i.state)[self.FP]
        self.assertEqual(e["result"], "nas-down")
        self.assertTrue(e["set_aside"]); self.assertEqual(e["titles"], [0])
        import autorip_settings as S
        with mock.patch.object(S, "state_file", lambda: self.i.state), mock.patch("subprocess.run"):
            self.assertEqual([d["fp"] for d in S.needs_recovery_discs()], [self.FP])
            self.assertTrue(S.requeue(self.FP))            # "Try again": back to needs-recovery, not a fresh rip
            self.assertEqual(read_json(self.i.state)[self.FP]["result"], "needs-recovery")
            self.assertTrue(S.requeue(self.FP, forget=True))
            self.assertNotIn(self.FP, read_json(self.i.state))

    def test_quick_mode_failure_ejects_and_lists_the_disc(self):
        A = self.load("quick")
        A.DRY = False
        A.mount_nas = lambda: True; A.nas_ready = lambda *a, **k: True
        A.lib_root = lambda: self.i.T; A.nas_movies_dir = lambda: self.i.T
        A.jellyfin_lookup_year = lambda n: (None, None)
        A.check_library = lambda n, lib, year=None: ("absent", None)
        A.free_bytes = lambda p: 10**15
        A.recovery_cleanup = lambda *a: None
        A.rip_with_recovery = lambda d, t, rd, ml, lab, ctx: dict(status="needs-recovery", file=None, tier=1,
                                                                  recovered=False, why="read error")
        A.run_trigger()
        e = read_json(self.i.state)[self.FP]
        self.assertEqual((e["result"], e["titles"], e["mode"]), ("needs-recovery", [0], "quick"))
        self.assertEqual(self.ejected, [1]); self.assertIn("Disc needs recovery", self.notes)

    def test_failure_without_read_errors_is_retried_when_the_disc_goes_back_in(self):
        A = self.load("quick")
        alert = A.recovery_alert
        self.movie_ready(A)
        A.recovery_alert = alert
        A.copy_to_nas = lambda src, dest: "ok"; A.drop_staging = lambda s: None
        present = [True]
        A.disc_present_quick = lambda: present[0]
        rips = []
        def rwr(d, t, rd, ml, lab, ctx):
            rips.append(set(ctx["skip_tier1"]))
            if len(rips) == 1:
                return dict(status="failed", file=None, tier=1, recovered=False, why="MakeMKV exit 2",
                            not_read_error=True, tid=0, errors=[])
            return dict(status="clean", file=f"{self.i.T}/staging/x.mkv", tier=1, recovered=False, why="")
        A.rip_with_recovery = rwr
        def poll():
            A.run_trigger()
            for f in self.locks:
                if f: f.close()
            self.locks.clear()
        poll()
        e = read_json(self.i.state)[self.FP]
        self.assertEqual((e["result"], e["titles"]), ("needs-retry", [0]))
        self.assertEqual(self.ejected, [1]); self.assertEqual(self.notes, ["Rip failed"])
        poll()                                   # the eject didn't work: the disc is still there
        self.assertEqual(len(rips), 1)           # not retried every minute
        present[0] = False; poll()               # taken out...
        present[0] = True; poll()                # ...and put back in: tried again, from tier 1
        self.assertEqual(rips, [set(), set()])
        self.assertEqual(read_json(self.i.state)[self.FP]["result"], "ripped")

    def fast_swap(self, drutil_status):
        """Fail in quick mode without read errors, with the real eject() against a faked drutil/diskutil, then put
        the disc straight back in: no poll sees the empty tray in between. Returns the number of rips."""
        A = self.load("quick")
        self.movie_ready(A)
        A.copy_to_nas = lambda src, dest: "ok"; A.drop_staging = lambda s: None
        A.optical_disk = lambda: "/dev/disk4"; A.disk_mounted = lambda d: False
        A.ALLOW_FLAG = f"{self.i.T}/state/allow-eject"
        def run(cmd, *a, **k):
            out = drutil_status if cmd[:2] == ["drutil", "status"] else ""
            return subprocess.CompletedProcess(cmd, 0, out, "")
        rips = []
        def rwr(d, t, rd, ml, lab, ctx):
            rips.append(1)
            if len(rips) == 1:
                return dict(status="failed", file=None, tier=1, recovered=False, why="MakeMKV exit 2",
                            not_read_error=True, tid=0, errors=[])
            return dict(status="clean", file=f"{self.i.T}/staging/x.mkv", tier=1, recovered=False, why="")
        A.rip_with_recovery = rwr
        with mock.patch.object(A.subprocess, "run", run), mock.patch.object(A, "eject", self.real_eject), \
                mock.patch.object(A.time, "sleep", lambda s: None):
            for _ in range(2):
                A.run_trigger()
                for f in self.locks:
                    if f: f.close()
                self.locks.clear()
        return len(rips)

    def test_disc_put_straight_back_after_a_confirmed_eject_is_retried(self):
        self.assertEqual(self.fast_swap(" Vendor   Product\n Type: No Media Inserted\n"), 2)

    def test_disc_still_in_the_drive_after_eject_is_not_retried(self):
        self.assertEqual(self.fast_swap(" Vendor   Product\n Type: BD-ROM\n"), 1)

    def movie_ready(self, A):
        A.DRY = False
        A.mount_nas = lambda: True; A.nas_ready = lambda *a, **k: True
        A.lib_root = lambda: self.i.T; A.nas_movies_dir = lambda: self.i.T
        A.nas_review_dir = lambda: f"{self.i.T}/review"
        A.jellyfin_lookup_year = lambda n: (None, None)
        A.check_library = lambda n, lib, year=None: ("absent", None)
        A.free_bytes = lambda p: 10**15
        A.recovery_cleanup = lambda *a: None; A.recovery_alert = lambda *a: None
        A.refresh_jellyfin = lambda: None

    def test_resumed_movie_that_failed_to_copy_is_copied_not_ripped_again(self):
        A = self.load("full", {self.FP: {"result": "needs-recovery", "titles": [0], "name": "Some Movie"}})
        self.movie_ready(A)
        staged = f"{self.i.T}/staging/Some Movie/Some Movie_t00.mkv"
        os.makedirs(os.path.dirname(staged)); write(staged, "video")
        rips = []
        def rwr(d, t, rd, ml, lab, ctx):
            rips.append(1); return dict(status="recovered", file=staged, tier=3, recovered=True, why="")
        A.rip_with_recovery = rwr
        copies = []
        A.copy_to_nas = lambda src, dest: copies.append((src, dest)) or "copy-failed-size"
        A.run_trigger()
        e = read_json(self.i.state)[self.FP]
        self.assertTrue(e["set_aside"]); self.assertEqual(e["staged"]["0"]["file"], staged)
        import autorip_settings as S
        with mock.patch.object(S, "state_file", lambda: self.i.state), mock.patch("subprocess.run"):
            S.requeue(self.FP)                                        # Try again
        self.assertEqual(read_json(self.i.state)[self.FP]["staged"]["0"]["file"], staged)
        A.copy_to_nas = lambda src, dest: copies.append((src, dest)) or "ok"
        A.drop_staging = lambda s: None
        for f in self.locks: f.close()                               # the first run's process would have exited
        self.locks.clear()
        A.run_trigger()
        self.assertEqual(rips, [1])                                  # ripped once, not again
        self.assertEqual(copies[1][0], staged)
        self.assertIn("recovered tier 3", copies[1][1])              # still goes to review as a recovered rip
        e = read_json(self.i.state)[self.FP]
        self.assertEqual(e["result"], "ripped"); self.assertNotIn("staged", e)

    def editions_disc(self, state=None):
        """A movie disc with two editions, slow tiers saved for the night."""
        A = self.load("full", state)
        self.movie_ready(A)
        ext = {"id": 1, "secs": 7200, "bytes": 30000000000}
        A.editions = lambda tl, m: [ext]
        A.edition_names = lambda ts: {0: "Theatrical", 1: "Extended"}
        for sec, k, v in (("movies", "editions", "both"), ("recovery", "slow_tiers_overnight", "true")):
            if not A.CFG.has_section(sec): A.CFG.add_section(sec)
            A.CFG.set(sec, k, v)
        self.copies = []
        def copy(src, dest):
            if os.path.exists(dest): return "exists"
            os.makedirs(os.path.dirname(dest), exist_ok=True); write(dest, "video"); self.copies.append(os.path.basename(dest))
            return "ok"
        A.copy_to_nas = copy; A.drop_staging = lambda s: None
        return A

    def test_a_failed_edition_copy_and_a_deferred_edition_both_finish_overnight(self):
        # Review of the Dec 16 build, item 5: the failed copy used to end the disc as copy-size-mismatch, and the
        # deferred edition was never queued.
        A = self.editions_disc()
        night = [False]
        A.overnight_now = lambda: night[0]
        def rwr(d, t, rd, ml, lab, ctx):
            if t["id"] == 0 and not night[0]:
                return dict(status="deferred", file=None, tier=2, recovered=False, why="night")
            f = f"{self.i.T}/staging/t{t['id']}.mkv"; os.makedirs(os.path.dirname(f), exist_ok=True); write(f, "v")
            return dict(status="clean", file=f, tier=1, recovered=False, why="")
        A.rip_with_recovery = rwr
        copy = A.copy_to_nas
        fail = [True]
        def flaky(src, dest):
            if "Extended" in dest and fail[0]: return "size-mismatch"
            return copy(src, dest)
        A.copy_to_nas = flaky
        A.run_trigger()
        e = read_json(self.i.state)[self.FP]
        self.assertEqual((e["result"], e["titles"], e["slow_only"]), ("deferred-recovery", [0, 1], [0]))
        self.assertEqual(len(e["failed"]), 1); self.assertIn("Extended", e["failed"][0])
        fail[0] = False; night[0] = True
        A.run_trigger()
        self.assertEqual(read_json(self.i.state)[self.FP]["result"], "ripped")
        self.assertEqual(sorted(self.copies), ["Some Movie {edition-Extended}.mkv", "Some Movie {edition-Theatrical}.mkv"])

    def test_overnight_finishes_only_the_deferred_edition(self):
        # Review round 9, item 10: the night run used to start the disc over, got "exists" for the edition saved in
        # the day, and recorded copy-exists, so the deferred edition was never finished.
        A = self.editions_disc()
        night, ctxs = [False], []
        A.overnight_now = lambda: night[0]
        def rwr(d, t, rd, ml, lab, ctx):
            ctxs.append((t["id"], set(ctx["skip_tier1"]), set(ctx["skip_tier2"])))
            if t["id"] == 1 and not night[0]:
                return dict(status="deferred", file=None, tier=2, recovered=False, why="night")
            f = f"{self.i.T}/staging/t{t['id']}.mkv"; os.makedirs(os.path.dirname(f), exist_ok=True); write(f, "v")
            return dict(status="clean" if t["id"] == 0 else "recovered", file=f, tier=1 if t["id"] == 0 else 3,
                        recovered=False, why="")
        A.rip_with_recovery = rwr
        A.run_trigger(); self.locks[-1].close()
        e = read_json(self.i.state)[self.FP]
        self.assertEqual((e["result"], e["titles"], e["slow_only"]), ("deferred-recovery", [1], [1]))
        self.assertEqual(len(self.copies), 1)                 # the theatrical edition, saved in the day
        A.run_trigger(); self.locks[-1].close()               # later poll in the day: left alone
        self.assertEqual(len(ctxs), 2)
        night[0] = True
        A.run_trigger(); self.locks[-1].close()               # overnight
        self.assertEqual(ctxs[2:], [(1, {1}, {1})])           # only the extended edition, starting at tier 3
        self.assertEqual(len(self.copies), 2)
        self.assertEqual(read_json(self.i.state)[self.FP]["result"], "ripped")

    def test_overnight_with_an_old_entry_keeps_the_edition_saved_in_the_day(self):
        # An entry written before the title list existed: the whole disc runs again, and this disc's own file
        # from the day counts as saved instead of ending the run with copy-exists.
        A = self.editions_disc({self.FP: {"result": "deferred-recovery"}})
        A.overnight_now = lambda: True
        dest = os.path.join(self.i.T, "Some Movie", "Some Movie {edition-Theatrical}.mkv")
        os.makedirs(os.path.dirname(dest)); write(dest, "video")
        def rwr(d, t, rd, ml, lab, ctx):
            f = f"{self.i.T}/staging/t{t['id']}.mkv"; os.makedirs(os.path.dirname(f), exist_ok=True); write(f, "v")
            return dict(status="clean", file=f, tier=1, recovered=False, why="")
        A.rip_with_recovery = rwr
        A.run_trigger()
        self.assertEqual(read_json(self.i.state)[self.FP]["result"], "ripped")
        self.assertEqual(self.copies, ["Some Movie {edition-Extended}.mkv"])

    def test_a_staged_path_outside_staging_is_ignored(self):
        A = self.load("full")
        outside = f"{self.i.T}/elsewhere.mkv"; write(outside, "x")
        self.assertIsNone(A.reuse_staged({"staged": {"0": {"file": outside}}}, f"{self.i.T}/staging", 0))
        self.assertIsNone(A.reuse_staged({"staged": {"0": {"file": f"{self.i.T}/staging/gone.mkv"}}}, f"{self.i.T}/staging", 0))

    def test_full_mode_resume_passes_the_failed_title_to_the_ladder(self):
        A = self.load("full", {self.FP: {"result": "needs-recovery", "titles": [0]}})
        A.DRY = False
        A.mount_nas = lambda: True; A.nas_ready = lambda *a, **k: True
        A.lib_root = lambda: self.i.T; A.nas_movies_dir = lambda: self.i.T
        A.jellyfin_lookup_year = lambda n: (None, None)
        A.check_library = lambda n, lib, year=None: ("absent", None)
        A.free_bytes = lambda p: 10**15
        A.recovery_cleanup = lambda *a: None
        seen = []
        def rwr(d, t, rd, ml, lab, ctx):
            seen.append(set(ctx["skip_tier1"])); return dict(status="failed", file=None, tier=4, recovered=False, why="x")
        A.rip_with_recovery = rwr; A.recovery_alert = lambda *a: None
        A.run_trigger()
        self.assertEqual(seen, [{0}])
        self.assertEqual(read_json(self.i.state)[self.FP]["result"], "rip-failed")   # settled: off the list


class TvDisc(unittest.TestCase):
    """Two episodes, the second unreadable: quick mode saves the first and sets the disc aside for the second;
    full mode then rips only the second, from tier 2, and both keep their episode numbers."""
    def run_tv(self, mode, state_entry, rip):
        i = Install(f"[recovery]\nmode = {mode}\n"); self.addCleanup(i.cleanup)
        A = i.A
        lib = f"{i.T}/lib"; os.makedirs(f"{lib}/TV")
        A.CFG.set("general", "staging_dir", f"{i.T}/staging")
        A.DRY = False
        A.load_overrides = lambda: {"myshow_d1": "TV: Show | S01 | E01"}   # "DISC" would be a generic label
        A.mount_nas = lambda: True; A.nas_ready = lambda *a, **k: True
        A.lib_root = lambda: lib; A.nas_tv_dir = lambda: f"{lib}/TV"
        A.free_bytes = lambda p: 10**15
        A.recovery_cleanup = lambda *a: None; A.refresh_jellyfin = lambda: None
        A.recovery_alert = lambda *a: None
        copied = []
        def copy(src, dest):
            copied.append(os.path.basename(dest)); return "ok"
        A.copy_to_nas = copy; A.drop_staging = lambda s: None
        seen = []
        def rwr(d, e, rd, ml, lab, ctx):
            seen.append((e["id"], set(ctx["skip_tier1"]))); return rip(e["id"])
        A.rip_with_recovery = rwr
        out = {}
        def done(result, eject_it=False, extra=None):
            out.update(extra or {}, result=result, eject=eject_it)
        eps = [{"id": 1, "secs": 1500, "bytes": 10**9}, {"id": 2, "secs": 1500, "bytes": 10**9}]
        A.handle_tv({"disc": "MYSHOW_D1", "index": 0}, {2: "Show"}, "fp1", eps, done, "MYSHOW_D1", resume=state_entry)
        return out, copied, seen

    def test_read_error_and_other_failure_on_one_disc(self):
        good = dict(status="clean", file="/x.mkv", tier=1, recovered=False, why="")
        out, copied, seen = self.run_tv("quick", None, lambda tid: dict(good, status="needs-recovery", file=None)
                                        if tid == 1 else dict(good, status="failed", file=None,
                                                              not_read_error=True, tid=2, errors=[]))
        self.assertEqual((out["result"], out["titles"], out["tier1_failed"]), ("needs-recovery", [1, 2], [1]))

    def test_other_failure_only(self):
        good = dict(status="clean", file="/x.mkv", tier=1, recovered=False, why="")
        out, copied, seen = self.run_tv("quick", None, lambda tid: good if tid == 1 else
                                        dict(good, status="failed", file=None, not_read_error=True, tid=2, errors=[]))
        self.assertEqual((out["result"], out["titles"], out["eject"]), ("needs-retry", [2], True))
        self.assertEqual(copied, ["Show - S01E01.mkv"])

    def test_quick_then_full(self):
        good = dict(status="clean", file="/x.mkv", tier=1, recovered=False, why="")
        out, copied, seen = self.run_tv("quick", None, lambda tid: good if tid == 1 else
                                        dict(good, status="needs-recovery", file=None))
        self.assertEqual((out["result"], out["titles"], out["eject"]), ("needs-recovery", [2], True))
        self.assertEqual(copied, ["Show - S01E01.mkv"])
        out, copied, seen = self.run_tv("full", {"result": "needs-recovery", "titles": [2], "skip_tier1": [2]},
                                        lambda tid: dict(good, tier=2))
        self.assertEqual(seen, [(2, {2})])                       # only title 2, told to skip tier 1
        self.assertEqual(copied, ["Show - S01E02.mkv"])          # keeps its episode number
        self.assertEqual(out["result"], "tv-ripped")


class Switch(unittest.TestCase):
    def setUp(self): self.i = Install("[recovery]\n# keep me\nmode = full\n")
    def tearDown(self): self.i.cleanup()

    def run_cli(self, *args):
        return subprocess.run([sys.executable, os.path.join(ROOT, "autorip.py"), *args], capture_output=True,
                              text=True, env=self.i.env, timeout=60)

    def test_cli_switch_keeps_the_rest_of_the_file(self):
        self.assertEqual(self.run_cli("--get-mode").stdout.strip(), "full")
        self.assertEqual(self.run_cli("--mode", "quick").returncode, 0)
        self.assertEqual(self.run_cli("--get-mode").stdout.strip(), "quick")
        with open(f"{self.i.T}/config.ini") as f: text = f.read()
        self.assertIn("# keep me", text); self.assertIn("dry_run = true", text)

    def test_cli_switch_works_during_a_rip(self):
        held = self.i.hold_rip_lock()   # only affects the next disc, so it's allowed mid-rip
        try:
            self.assertEqual(self.run_cli("--mode", "quick").returncode, 0)
        finally:
            held.close()

    def test_settings_screen_switch_ignores_unrelated_incomplete_settings(self):
        import autorip_settings as S
        with mock.patch.object(S, "CONFIG", f"{self.i.T}/config.ini"):
            write(S.CONFIG, "[nas]\ntype = smb\n[recovery]\nmode = full\n")   # smb with no server: invalid
            clean, errs = S.validate({"recovery.mode": "quick"})
            self.assertEqual((clean, errs), ({"recovery.mode": "quick"}, {}))
            clean, errs = S.validate({"recovery.mode": "fast"})
            self.assertIn("recovery.mode", errs)


if __name__ == "__main__":
    unittest.main()
