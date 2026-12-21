"""Clear Staged Copies: leftover rips are removed only after a verified library match."""
import fcntl, hashlib, json, os, shutil, tempfile, unittest
from unittest import mock

from _support import load, write

class ClearStagedCopies(unittest.TestCase):
    def setUp(self):
        self.T = tempfile.mkdtemp()
        os.makedirs(f"{self.T}/lib/Movies")
        os.makedirs(f"{self.T}/st")
        os.makedirs(f"{self.T}/state")
        self.A, _ = load(
            f"[general]\ndry_run = false\nlog_file = {self.T}/a.log\nstaging_dir = {self.T}/st\n"
            f"lock_file = {self.T}/state/autorip.lock\nstate_file = {self.T}/state/processed.json\n"
            f"[nas]\ntype = folder\nlibrary_folder = {self.T}/lib\nmovies_subdir = Movies\n"
            "[notify]\nenabled = false\n[integrity]\nenabled = true\n", self.T)
        self.A.library.mount_nas = lambda: True
        self.A.library.nas_ready = lambda *a, **k: True

    def tearDown(self):
        shutil.rmtree(self.T, ignore_errors=True)

    def stage(self, rel, data):
        p = os.path.join(self.T, "st", rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        write(p, data, "wb")
        return p

    def dest(self, rel, data):
        p = os.path.join(self.T, "lib", "Movies", rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        write(p, data, "wb")
        return p

    def record(self, dest, data):
        rec = {}
        ip = self.A.maintenance.INTEGRITY
        if os.path.exists(ip):
            with open(ip) as f: rec = json.load(f)
        rec[dest] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "added": 1, "checked": 1}
        os.makedirs(os.path.dirname(ip), exist_ok=True)
        with open(ip, "w") as f: json.dump(rec, f)
        hist = os.path.join(self.A.config.STATE_DIR, "history.jsonl")
        os.makedirs(os.path.dirname(hist), exist_ok=True)
        with open(hist, "a") as f:
            f.write(json.dumps({"files": [dest], "result": "ripped"}) + "\n")

    def test_verified_match_is_removed_and_empty_folder_cleaned(self):
        data = b"verified-rip-bytes" * 100
        staged = self.stage("The Matrix (1999)/title_t00.mkv", data)
        dest = self.dest("The Matrix (1999)/The Matrix (1999).mkv", data)
        self.record(dest, data)
        result = self.A.staging.clear_staged_copies()
        self.assertTrue(result["ok"], result)
        self.assertFalse(os.path.exists(staged))
        self.assertTrue(os.path.exists(dest))
        self.assertFalse(os.path.isdir(os.path.join(self.T, "st", "The Matrix (1999)")))
        self.assertTrue(os.path.isdir(os.path.join(self.T, "st")))
        self.assertEqual(result["bytes_freed"], len(data))
        self.assertEqual(len(result["removed"]), 1)

    def test_missing_destination_is_kept(self):
        data = b"missing-dest" * 50
        staged = self.stage("Film/title_t00.mkv", data)
        dest = self.dest("Film/Film.mkv", data)
        self.record(dest, data)
        os.remove(dest)
        result = self.A.staging.clear_staged_copies()
        self.assertTrue(result["ok"], result)
        self.assertTrue(os.path.exists(staged))
        self.assertEqual(result["removed"], [])
        self.assertTrue(any(k["reason"] == "destination missing" for k in result["kept"]))

    def test_size_mismatch_is_kept(self):
        data = b"original-size-bytes" * 40
        staged = self.stage("Film/title_t00.mkv", data)
        dest = self.dest("Film/Film.mkv", data + b"extra")
        self.record(dest, data)
        result = self.A.staging.clear_staged_copies()
        self.assertTrue(os.path.exists(staged))
        self.assertEqual(result["removed"], [])
        self.assertTrue(any(k["reason"] == "size mismatch" for k in result["kept"]))

    def test_hash_mismatch_is_kept(self):
        data = b"same-size-aaaa" * 40
        other = b"same-size-bbbb" * 40
        self.assertEqual(len(data), len(other))
        staged = self.stage("Film/title_t00.mkv", data)
        dest = self.dest("Film/Film.mkv", other)
        self.record(dest, data)
        result = self.A.staging.clear_staged_copies()
        self.assertTrue(os.path.exists(staged))
        self.assertEqual(result["removed"], [])
        self.assertTrue(any(k["reason"] == "hash mismatch" for k in result["kept"]))

    def test_recovery_folder_is_never_touched(self):
        data = b"library-copy" * 30
        iso = self.stage("recovery/DAMAGED/disc.iso", b"iso-bytes" * 20)
        mkv = self.stage("recovery/DAMAGED/title.mkv", data)
        dest = self.dest("Damaged/Damaged.mkv", data)
        self.record(dest, data)
        leftover = self.stage("Film/title_t00.mkv", data)
        result = self.A.staging.clear_staged_copies()
        self.assertTrue(os.path.exists(iso))
        self.assertTrue(os.path.exists(mkv))
        self.assertTrue(os.path.isdir(os.path.join(self.T, "st", "recovery")))
        self.assertFalse(os.path.exists(leftover))
        self.assertTrue(any(k["reason"] == "recovery folder" for k in result["kept"]))

    def test_active_rip_is_refused(self):
        data = b"in-progress" * 20
        staged = self.stage("Film/title_t00.mkv", data)
        dest = self.dest("Film/Film.mkv", data)
        self.record(dest, data)
        try_file = self.stage("Film/_try-t0-tier1/partial.mkv", b"scratch")
        lock = open(os.path.join(self.T, "state", "autorip.lock"), "a")
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            result = self.A.staging.clear_staged_copies()
        finally:
            lock.close()
        self.assertFalse(result["ok"])
        self.assertIn("rip is running", result["error"])
        self.assertTrue(os.path.exists(staged))
        self.assertTrue(os.path.exists(try_file))
        # After the rip finishes, leftover _try-* files are still skipped.
        result = self.A.staging.clear_staged_copies()
        self.assertTrue(result["ok"], result)
        self.assertFalse(os.path.exists(staged))
        self.assertTrue(os.path.exists(try_file))
        self.assertTrue(any(k["reason"] == "rip in progress" for k in result["kept"]))

    def test_dry_run_deletes_nothing(self):
        data = b"preview-bytes" * 25
        staged = self.stage("Film/title_t00.mkv", data)
        dest = self.dest("Film/Film.mkv", data)
        self.record(dest, data)
        result = self.A.staging.clear_staged_copies(dry_run=True)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["dry_run"])
        self.assertTrue(os.path.exists(staged))
        self.assertTrue(os.path.isdir(os.path.join(self.T, "st", "Film")))
        self.assertEqual(len(result["removed"]), 1)
        self.assertEqual(result["bytes_freed"], len(data))
        self.assertIn("Would remove", result["summary"])

    def test_unmounted_library_is_refused(self):
        data = b"nas-down" * 20
        staged = self.stage("Film/title_t00.mkv", data)
        dest = self.dest("Film/Film.mkv", data)
        self.record(dest, data)
        with mock.patch.object(self.A.library, "mount_nas", return_value=False):
            result = self.A.staging.clear_staged_copies()
        self.assertFalse(result["ok"])
        self.assertIn("not reachable", result["error"])
        self.assertTrue(os.path.exists(staged))
        with mock.patch.object(self.A.library, "nas_ready", return_value=False):
            result = self.A.staging.clear_staged_copies()
        self.assertFalse(result["ok"])
        self.assertTrue(os.path.exists(staged))

    def test_maintenance_folders_are_left_for_maintenance(self):
        """Overnight compression runs in its own process, without the rip lock: its folders stay, even empty."""
        for d in ("compress", "archive", "recovery", "archive/Some Disc"):
            os.makedirs(os.path.join(self.T, "st", d), exist_ok=True)
        os.makedirs(os.path.join(self.T, "st", "Old Rip"))
        result = self.A.staging.clear_staged_copies()
        self.assertTrue(result["ok"], result)
        for d in ("compress", "archive", "recovery", "archive/Some Disc"):
            self.assertTrue(os.path.isdir(os.path.join(self.T, "st", d)), d)
        self.assertFalse(os.path.isdir(os.path.join(self.T, "st", "Old Rip")))

    def test_already_empty_folder_is_removed(self):
        os.makedirs(os.path.join(self.T, "st", "Old Empty"))
        os.makedirs(os.path.join(self.T, "st", "recovery"))
        result = self.A.staging.clear_staged_copies()
        self.assertTrue(result["ok"], result)
        self.assertFalse(os.path.isdir(os.path.join(self.T, "st", "Old Empty")))
        self.assertTrue(os.path.isdir(os.path.join(self.T, "st", "recovery")))
        self.assertTrue(os.path.isdir(os.path.join(self.T, "st")))

    def test_settings_screen_preview_runs_as_a_job(self):
        """The settings screen's buttons start a background job (hashing can take minutes) and show its report."""
        import threading, time, urllib.request
        import autorip_settings as S
        data = b"verified-rip-bytes" * 100
        staged = self.stage("The Matrix (1999)/title_t00.mkv", data)
        self.record(self.dest("The Matrix (1999)/The Matrix (1999).mkv", data), data)
        old = S.CONFIG; S.CONFIG = f"{self.T}/config.ini"
        srv = S.Server(("127.0.0.1", 0), S.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close(), setattr(S, "CONFIG", old)))
        port = srv.server_address[1]
        def call(path, body=None):
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"X-Token": S.TOKEN,
                                         "Content-Type": "application/json"},
                                         data=None if body is None else json.dumps(body).encode())
            with urllib.request.urlopen(req, timeout=30) as r: return json.loads(r.read())
        r = call("/api/action", {"name": "clear_staged_preview"})
        self.assertTrue(r["ok"]); self.assertIn("job", r)
        for _ in range(120):
            j = call(f"/api/job/{r['job']}")
            if j["done"]: break
            time.sleep(0.5)
        self.assertEqual(j["rc"], 0, j["lines"])
        self.assertIn("Would remove 1 file(s)", "\n".join(j["lines"]))
        self.assertTrue(os.path.exists(staged))                       # a preview deletes nothing


if __name__ == "__main__":
    unittest.main()
