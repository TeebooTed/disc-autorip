"""2026-12-25: a disc stopped for disk space was skipped for good. After 88 GB were freed it was taken out and
put back, read again, and left alone without a word: "no-space" counted as handled, like a ripped disc.
A disc that stopped before ripping (no space, the library offline) is now tried again when it's put back in, and
one waiting for space is ripped once there's room, without being taken out. A disc left alone says so in the log."""
import json, os, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import read_json, write            # noqa: E402
from test_movies import robot                    # noqa: E402
from test_multiple_films import Flow             # noqa: E402

GB = 2**30
STRANGE = robot("MARVEL_STUDIOS_DOCTOR_STRANGE2", "Doctor Strange in the Multiverse of Madness",
                [("2:06:00", 40 * GB, "1,2,3"), ("0:05:00", GB, "9")])


class NoSpace(unittest.TestCase):
    setUp = Flow.setUp
    run_disc = Flow.run_disc

    def free(self, gb):
        self.A.library.free_bytes = lambda p: gb * GB
        self.A.library.free_bytes_quick = lambda p, timeout=15: gb * GB

    def reads(self):
        n = [0]; text = STRANGE
        def info(target="disc:9999", timeout=600):
            n[0] += 1; return text
        self.A.drive.mkv_info = info
        return n

    def poll(self):
        self.A.run.run_trigger()
        return read_json(f"{self.T}/processed.json")

    def log(self):
        with open(f"{self.T}/a.log") as f: return f.read()

    def set_aside(self):
        self.free(30)                                     # a 40 GB film, 30 GB free
        st = self.run_disc(STRANGE)
        fp = list(st)[0]
        self.assertEqual(st[fp]["result"], "no-space"); self.assertEqual(self.ripped, [])
        return fp

    def test_recorded_with_what_it_needs(self):
        fp = self.set_aside()
        e = read_json(f"{self.T}/processed.json")[fp]
        self.assertEqual(e["need_staging"], 40 * GB + 15 * GB)              # the title and staging's reserve
        self.assertEqual(e["need_library"], int(40 * GB * 1.05))
        self.assertIn("staging has 30 GB free, needs 55 GB", e["reason"])
        self.assertIn("not enough disk space (staging has 30 GB free", self.notes[-1][1])
        self.assertEqual(self.ejects, 0)

    def test_ripped_once_there_is_room_without_taking_it_out(self):
        fp = self.set_aside()
        n = self.reads()
        self.poll(); self.poll()                         # still no room: not read again, nothing ripped
        self.assertEqual((n[0], self.ripped), (0, []))
        self.free(500)                                   # room now
        st = self.poll()
        self.assertEqual(self.ripped, [0]); self.assertEqual(st[fp]["result"], "ripped")
        self.assertIn("there's enough disk space now; ripping it", self.log())

    def test_put_back_in_after_freeing_space(self):
        """The 2026-12-25 sequence: freed, taken out, put back in."""
        fp = self.set_aside()
        self.free(500)
        self.A.drive.tray_emptied()
        st = self.run_disc(STRANGE)
        self.assertEqual(self.ripped, [0]); self.assertEqual(st[fp]["result"], "ripped")
        self.assertIn("is back after no-space", self.log())

    def test_a_record_from_before_this_fix(self):
        """The record that was actually left: {"result": "no-space"}, with no space needs."""
        fp = self.set_aside()
        write(f"{self.T}/processed.json", json.dumps({fp: {"result": "no-space", "when": "2026-12-25T10:09:00"}}))
        self.free(500)
        st = self.run_disc(STRANGE)                      # still in the drive: read once to find out
        self.assertEqual(self.ripped, [0]); self.assertEqual(st[fp]["result"], "ripped")
        self.assertIn("set aside for disk space before; trying again", self.log())

    def test_an_old_record_without_room_is_read_once_then_waits(self):
        fp = self.set_aside()
        write(f"{self.T}/processed.json", json.dumps({fp: {"result": "no-space", "when": "2026-12-25T10:09:00"}}))
        n = self.reads()
        st = self.poll()
        self.assertEqual((n[0] > 0, self.ripped, st[fp]["result"]), (True, [], "no-space"))
        self.assertIn("need_staging", st[fp])
        n[0] = 0; self.poll()
        self.assertEqual(n[0], 0)                        # now it knows what it needs: not read again

    def test_still_no_room_when_put_back_is_set_aside_again(self):
        fp = self.set_aside()
        self.A.drive.tray_emptied()
        st = self.run_disc(STRANGE)
        self.assertEqual((self.ripped, st[fp]["result"]), ([], "no-space"))

    def test_library_offline_is_tried_again_when_put_back(self):
        fp = self.set_aside()
        write(f"{self.T}/processed.json", json.dumps({fp: {"result": "nas-down", "when": "2026-12-25T09:00:00"}}))
        self.free(500)
        self.A.drive.note_seen("")                       # read again while still in the drive: left alone, said so
        st = self.run_disc(STRANGE)
        self.assertEqual((self.ripped, st[fp]["result"]), ([], "nas-down"))
        self.assertIn("take it out and put it back to try again", self.log())
        self.A.drive.tray_emptied()
        st = self.run_disc(STRANGE)
        self.assertEqual(self.ripped, [0]); self.assertEqual(st[fp]["result"], "ripped")

    def test_a_handled_disc_left_alone_says_so(self):
        self.free(500)
        st = self.run_disc(STRANGE); fp = list(st)[0]
        self.assertEqual(st[fp]["result"], "ripped")
        self.A.drive.tray_emptied()
        self.run_disc(STRANGE)                           # put back in: not ripped twice
        self.assertEqual(self.ripped, [0])
        self.assertIn("was handled already (ripped", self.log())
        self.assertIn("use Rip again on the settings screen", self.log())


class TvNoSpace(unittest.TestCase):
    def test_a_tv_disc_says_what_it_needs_too(self):
        from test_safety import Install
        i = Install(""); self.addCleanup(i.cleanup)
        A = i.A
        lib = f"{i.T}/lib"; os.makedirs(f"{lib}/TV")
        A.CFG.set("general", "staging_dir", f"{i.T}/staging")
        A.DRY = False
        A.load_overrides = lambda: {"myshow_d1": "TV: Show | S01 | E01"}
        A.mount_nas = lambda: True; A.nas_ready = lambda *a, **k: True
        A.lib_root = lambda: lib; A.nas_tv_dir = lambda: f"{lib}/TV"
        A.free_bytes = lambda p: 5 * GB
        A.pkg.library.free_bytes_quick = lambda p, timeout=15: 5 * GB
        A.rip_with_recovery = lambda *a, **k: self.fail("ripped without room")
        out = {}
        def done(result, eject_it=False, extra=None):
            out.update(extra or {}, result=result, eject=eject_it)
        eps = [{"id": 1, "secs": 1500, "bytes": 4 * GB}, {"id": 2, "secs": 1500, "bytes": 4 * GB}]
        A.handle_tv({"disc": "MYSHOW_D1", "index": 0}, {2: "Show"}, "fp1", eps, done, "MYSHOW_D1")
        self.assertEqual((out["result"], out["eject"], out["kind"]), ("no-space", False, "tv"))
        self.assertEqual(out["need_staging"], 8 * GB + 15 * GB)
        self.assertIn("staging has 5 GB free, needs 23 GB", out["reason"])


if __name__ == "__main__":
    unittest.main()
