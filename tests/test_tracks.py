"""Audio/subtitle language selection: the rule MakeMKV gets, and the safety nets around it."""
import contextlib, os, shutil, tempfile, unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
from _support import load  # noqa: E402

INFO = '''TINFO:0,9,0,"1:40:00"
TINFO:0,11,0,"30000000000"
SINFO:0,0,1,6201,"Video"
SINFO:0,1,1,6202,"Audio"
SINFO:0,1,3,0,"jpn"
SINFO:0,2,1,6202,"Audio"
SINFO:0,2,3,0,"eng"
SINFO:0,3,1,6203,"Subtitles"
SINFO:0,3,3,0,"eng"
TINFO:1,9,0,"0:24:00"
SINFO:1,1,1,6202,"Audio"
SINFO:1,1,3,0,"fre"
'''

class Tracks(unittest.TestCase):
    def load(self, tracks=""):
        tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, tmp)
        return load(f"[general]\nlog_file = autorip.log\n[tracks]\n{tracks}", tmp)[0]

    def titles(self, A):
        _, _, t = A.detect.parse_robot(INFO); return {x["id"]: x for x in A.detect.summarize_titles(t)}

    def test_parses_audio_languages(self):
        A = self.load(); t = self.titles(A)
        self.assertEqual(t[0]["audio_langs"], frozenset({"jpn", "eng"})); self.assertEqual(t[1]["audio_langs"], frozenset({"fre"}))
        self.assertEqual(t[0]["secs"], 6000)      # SINFO lines don't disturb the title summary

    def test_no_settings_leaves_makemkv_alone(self):
        A = self.load(); self.assertIsNone(A.tracks.track_selection(self.titles(A)[0]))

    def test_rule(self):
        A = self.load("audio_languages = eng, jpn\nsubtitle_mode = languages\nsubtitle_languages = eng\n")
        self.assertEqual(A.tracks.track_selection(self.titles(A)[0]),
                         "-sel:all,+sel:nolang,+sel:(audio&(eng|jpn)),+sel:(subtitle&(eng)),-sel:mvcvideo")
        A = self.load("audio_languages =\nsubtitle_mode = none\n")
        self.assertEqual(A.tracks.track_selection(self.titles(A)[0]), "-sel:all,+sel:nolang,+sel:audio,-sel:mvcvideo")

    def test_title_without_wanted_audio_keeps_all_audio(self):
        A = self.load("audio_languages = eng\n")
        self.assertIn("+sel:audio,", A.tracks.track_selection(self.titles(A)[1]))   # French-only title

    def test_bad_codes_are_ignored(self):
        A = self.load("audio_languages = English\n")
        self.assertIsNone(A.tracks.track_selection(self.titles(A)[0]))

    def test_one_settings_change_and_rerip_without_filter(self):
        A = self.load("audio_languages = eng\n"); t = self.titles(A)[0]
        seen = []
        @contextlib.contextmanager
        def fake_settings(o): seen.append(dict(o)); yield
        calls = []
        def fake_rip(source, tid, rip_dir, ml, tag):
            calls.append(tag); return {"file": f"/x/{tag}.mkv", "clean": True, "errors": [], "partial": None, "failed": 0, "rc": 0}
        with mock.patch.object(A.recovery, "makemkv_settings", fake_settings), mock.patch.object(A.recovery, "_rip_once", fake_rip), \
             mock.patch.object(A.tracks, "has_video_and_audio", side_effect=[False, True]), mock.patch.object(os, "remove"):
            r = A.recovery.rip_once("disc:0", 0, "/x", 900, "tier2", {"speed_X": "0=8"}, t)
        self.assertEqual(calls, ["tier2", "tier2-alltracks"])
        self.assertEqual(seen[0], {"speed_X": "0=8", "app_DefaultSelectionString": A.tracks.track_selection(t)})
        self.assertEqual(seen[1], {"speed_X": "0=8"})              # retry keeps the speed cap, drops the filter
        self.assertEqual(r["file"], "/x/tier2-alltracks.mkv")

if __name__ == "__main__":
    unittest.main()
