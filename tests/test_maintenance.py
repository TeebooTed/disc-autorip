"""Maintenance: checksums from the copy, integrity checks, compression (real ffmpeg when available), archive."""
import os, shutil, stat, subprocess, tempfile, unittest
from unittest import mock
from _support import load, read, read_json, write

HAVE_FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe") and "libx265" in subprocess.run(
    ["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout

class Maintenance(unittest.TestCase):
    def setUp(self):
        T = self.T = tempfile.mkdtemp(); os.makedirs(f"{T}/lib/Movies")
        self.A, _ = load(f"[general]\ndry_run = false\nlog_file = {T}/a.log\nstaging_dir = {T}/st\n[nas]\ntype = folder\n"
                         f"library_folder = {T}/lib\nmovies_subdir = Movies\n[notify]\nenabled = false\n"
                         "[integrity]\nenabled = true\nverify_every_days = 0\n[compress]\nenabled = true\nmin_size_gb = 0\ncrf = 30\n"
                         "[maintenance]\nstart = 00:00\nend = 23:59\n", T)
        self.A.drive.disc_present_quick = lambda: False
        self.A.library.nas_ready = lambda *a, **k: True

    def copy_in(self, data, name="X (1999).mkv"):
        src = f"{self.T}/src-{name}"; write(src, data, "wb")
        dest = f"{self.T}/lib/Movies/{name}"
        self.assertEqual(self.A.library._copy_to_nas_inner(src, dest), "ok")
        self.A.maintenance.after_copy(dest)
        return dest

    def test_checksum_from_the_copy_and_verify(self):
        A = self.A; data = os.urandom(3 << 20)
        dest = self.copy_in(data)
        rec = read_json(A.maintenance.INTEGRITY)
        import hashlib
        self.assertEqual(rec[dest]["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(read_json(A.maintenance.QUEUE), [dest])           # queued for compression too
        notes = []
        with mock.patch.object(A.notify, "notify", lambda t, m, **k: notes.append(t)):
            A.maintenance.verify(read_json(A.maintenance.INTEGRITY), 10**12)
            self.assertEqual(notes, [])
            with open(dest, "r+b") as f: f.seek(1000); f.write(b"\\x00corrupt")
            os.utime(A.maintenance.INTEGRITY)
            rec = read_json(A.maintenance.INTEGRITY); rec[dest]["checked"] = 0
            A.maintenance.verify(rec, 10**12)
        self.assertEqual(notes, ["A library file has changed"])

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg with libx265 not installed")
    def test_compression_replaces_only_after_checks(self):
        A = self.A
        raw = f"{self.T}/raw.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=24:duration=3", "-f", "lavfi",
                        "-i", "sine=duration=3", "-c:v", "libx264", "-qp", "0", "-c:a", "aac", "-shortest", raw], check=True)
        dest = self.copy_in(read(raw, "rb"))
        before = os.path.getsize(dest)
        with mock.patch.object(A.maintenance, "encoder_args", return_value=["-c:v", "libx265", "-crf", "32", "-preset", "ultrafast", "-tag:v", "hvc1"]):
            self.assertEqual(A.maintenance.compress_one(dest), "replaced")
        self.assertLess(os.path.getsize(dest), before)
        d, v, a = A.maintenance.media_info(dest)
        self.assertTrue(v and a and abs(d - 3) < 0.5)
        self.assertTrue(read_json(A.maintenance.INTEGRITY)[dest]["compressed"])

    def test_compression_keeps_original_when_checks_fail(self):
        A = self.A; dest = self.copy_in(b"not really a video" * 1000)
        self.assertEqual(A.maintenance.compress_one(dest), "kept")
        self.assertEqual(read(dest, "rb"), b"not really a video" * 1000)

    def test_archive_backup(self):
        A = self.A
        fake = f"{self.T}/makemkvcon"
        write(fake, "#!/bin/sh\nd=\"$7\"; mkdir -p \"$d/BDMV/STREAM\"; echo stream > \"$d/BDMV/STREAM/00001.m2ts\"; "
                              "echo index > \"$d/BDMV/index.bdmv\"; echo 'PRGV:0,65536,65536'\n")
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
        A.config.CFG.add_section("archive"); A.config.CFG.set("archive", "enabled", "true")
        with mock.patch.object(A.config, "MKV", fake), mock.patch.object(A.recovery, "disc_size_bytes", return_value=0):
            ok, msg = A.archive.backup_disc({"index": 0, "disc": "THE_MATRIX"}, "THE_MATRIX", "movie")
        self.assertTrue(ok, msg)
        arch = f"{self.T}/lib/_disc-archive/THE_MATRIX"
        self.assertEqual(read(f"{arch}/BDMV/STREAM/00001.m2ts"), "stream\n")
        self.assertTrue(os.path.exists(f"{arch}/archived.txt"))
        self.assertFalse(os.path.exists(f"{self.T}/st/archive/THE_MATRIX"))
        self.assertEqual(A.archive.backup_disc({"index": 0, "disc": "THE_MATRIX"}, "THE_MATRIX", "movie")[0], True)  # already there

if __name__ == "__main__":
    unittest.main()
