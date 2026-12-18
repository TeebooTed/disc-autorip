"""Update check: version comparison, daily cache, and off switch."""
import io, json, tempfile, unittest
from unittest import mock
from _support import load

class Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False

class Updates(unittest.TestCase):
    def test_newer_release_and_cache(self):
        T = tempfile.mkdtemp()
        A, _ = load(f"[general]\nlog_file = {T}/a.log\n[updates]\ncheck = true\nrepo = someone/disc-autorip\n", T)
        calls = []
        def fake(req, timeout=None):
            calls.append(req.full_url)
            return Resp(json.dumps({"tag_name": "v1.2.0", "html_url": "https://github.com/someone/disc-autorip/releases/v1.2.0"}).encode())
        with mock.patch.object(A.updates.urllib.request, "urlopen", fake):
            u = A.updates.latest(); A.updates.latest()
        self.assertEqual(calls, ["https://api.github.com/repos/someone/disc-autorip/releases/latest"])   # second call cached
        self.assertTrue(u["newer"]); self.assertEqual(u["latest"], "1.2.0")
        v = A.updates.version_tuple
        self.assertGreater(v("v1.10.0"), v("1.9.9")); self.assertEqual(v("1.0.0"), v("v1.0.0"))

    def test_no_release_yet_is_quiet(self):
        # A repository with no published release answers 404: nothing in the log, and not asked again today.
        import urllib.error
        T = tempfile.mkdtemp()
        A, _ = load(f"[general]\nlog_file = {T}/a.log\n[updates]\ncheck = true\nrepo = someone/disc-autorip\n", T)
        calls = []
        def fake(req, timeout=None):
            calls.append(1)
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b"{}"))
        with mock.patch.object(A.updates.urllib.request, "urlopen", fake):
            self.assertIsNone(A.updates.latest()); self.assertIsNone(A.updates.latest())
        self.assertEqual(calls, [1])
        try:
            with open(f"{T}/a.log") as f: log = f.read()
        except FileNotFoundError: log = ""
        self.assertNotIn("update check", log)

    def test_other_errors_are_still_logged(self):
        import urllib.error
        T = tempfile.mkdtemp()
        A, _ = load(f"[general]\nlog_file = {T}/a.log\n[updates]\ncheck = true\nrepo = someone/disc-autorip\n", T)
        def fake(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 500, "Server Error", {}, io.BytesIO(b"{}"))
        with mock.patch.object(A.updates.urllib.request, "urlopen", fake):
            self.assertIsNone(A.updates.latest())
        with open(f"{T}/a.log") as f: self.assertIn("update check skipped", f.read())

    def test_off(self):
        T = tempfile.mkdtemp()
        A, _ = load(f"[general]\nlog_file = {T}/a.log\n[updates]\ncheck = false\n", T)
        self.assertIsNone(A.updates.latest())

if __name__ == "__main__":
    unittest.main()
