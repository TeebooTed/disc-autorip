"""--build-app and the hold_disc build pass the macOS SDK to the compiler. With only the Command Line Tools
(no Xcode), swiftc run by its own path can't find the SDK ("unable to load standard library").
Run: python3 -m unittest discover tests"""
import os, subprocess, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_safety import Install   # noqa: E402


class Build(unittest.TestCase):
    def setUp(self):
        self.i = Install(); self.A = self.i.A
        self.sdk = tempfile.mkdtemp(prefix="MacOSX.sdk-")
        self.calls = []

    def tearDown(self):
        self.i.cleanup()
        os.rmdir(self.sdk)

    def fake_run(self, sdk_path):
        """subprocess.run as the Mac answers it: xcrun finds swiftc and (maybe) the SDK; compilers succeed."""
        def run(cmd, **kw):
            self.calls.append((list(cmd), (kw.get("env") or {}).get("SDKROOT")))
            out = ""
            if cmd[:2] == ["xcrun", "--find"]: out = "/Library/Developer/CommandLineTools/usr/bin/swiftc\n"
            elif "--show-sdk-path" in cmd: out = sdk_path + "\n" if sdk_path else ""
            return subprocess.CompletedProcess(cmd, 0 if out or "--show-sdk-path" not in cmd else 1, out, "")
        return run

    def swiftc_call(self):
        return next(c for c in self.calls if c[0][0].endswith("swiftc"))

    def test_build_app_passes_the_sdk_to_swiftc(self):
        app_dir = os.path.join(self.i.T, "apps")
        with mock.patch.dict(os.environ, {"SDKROOT": ""}), \
             mock.patch("subprocess.run", self.fake_run(self.sdk)):
            ok, msg = self.A.pkg.app.build_app(app_dir, launch=False)
        self.assertTrue(ok, msg)
        cmd, env_sdk = self.swiftc_call()
        self.assertEqual(cmd[cmd.index("-sdk") + 1], self.sdk)
        self.assertEqual(env_sdk, self.sdk)
        self.assertIn(["xcrun", "--sdk", "macosx", "--show-sdk-path"], [c for c, _ in self.calls])

    def test_sdkroot_from_the_environment_is_used(self):
        with mock.patch.dict(os.environ, {"SDKROOT": self.sdk}), \
             mock.patch("subprocess.run", self.fake_run("")):
            ok, msg = self.A.pkg.app.build_app(os.path.join(self.i.T, "apps"), launch=False)
        self.assertTrue(ok, msg)
        cmd, _ = self.swiftc_call()
        self.assertEqual(cmd[cmd.index("-sdk") + 1], self.sdk)

    def test_no_sdk_gives_a_clear_error_and_no_compile(self):
        with mock.patch.dict(os.environ, {"SDKROOT": ""}), \
             mock.patch("subprocess.run", self.fake_run("")):
            ok, msg = self.A.pkg.app.build_app(os.path.join(self.i.T, "apps"), launch=False)
        self.assertFalse(ok)
        self.assertIn("macOS SDK wasn't found", msg); self.assertIn("xcode-select --install", msg)
        self.assertFalse(any(c[0].endswith("swiftc") for c, _ in self.calls))

    def test_hold_disc_build_passes_the_sdk_too(self):
        with mock.patch.dict(os.environ, {"SDKROOT": ""}), \
             mock.patch("subprocess.run", self.fake_run(self.sdk)), \
             mock.patch("shutil.which", lambda n: "/usr/bin/clang"), mock.patch("os.replace"):
            ok, msg = self.A.pkg.drive.build_hold()
        self.assertTrue(ok, msg)
        cmd, env_sdk = next(c for c in self.calls if c[0][0] == "clang")
        self.assertEqual(cmd[cmd.index("-isysroot") + 1], self.sdk); self.assertEqual(env_sdk, self.sdk)

    def test_release_script_gives_swiftc_the_sdk(self):
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "..", "packaging", "macos", "build.sh")) as f: sh = f.read()
        self.assertIn('xcrun swiftc -O -sdk "$SDKROOT"', sh)
        self.assertIn("export SDKROOT", sh)


if __name__ == "__main__":
    unittest.main()
