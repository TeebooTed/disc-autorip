"""Disc reports: saved for each disc read, shared from the settings screen, and replayed as tests (tests/discs)."""
import glob, json, os, tempfile, unittest
from unittest import mock
from _support import load
from test_classify import title, tl

DISCS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "discs")


class SavedDiscs(unittest.TestCase):
    """Every report in tests/discs picks what its `expected` says."""
    def setUp(self):
        self.A, _ = load("[general]\n", platform="linux")

    def test_every_saved_disc(self):
        files = sorted(glob.glob(os.path.join(DISCS, "*.json")))
        self.assertTrue(files)
        for p in files:
            with self.subTest(disc=os.path.basename(p)):
                with open(p, encoding="utf-8") as f: r = json.load(f)
                exp = r.get("expected") or {}
                if not exp.get("kind"): self.skipTest(f"{os.path.basename(p)}: expected not filled in")
                kind, ids = self.A.discreport.replay(r)
                self.assertEqual(kind, exp["kind"])
                if exp["kind"] == "movie": self.assertIn(ids[0], exp["titles"])
                else: self.assertEqual(ids, exp["titles"])


class Reports(unittest.TestCase):
    def setUp(self):
        self.T = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.T, "data"))
        self.A, self.D = load(f"[general]\nlog_file = {self.T}/a.log\n", os.path.join(self.T, "data"), platform="linux")

    def save(self, fp, label, tlist, label_tv=False):
        R, det = self.A.discreport, self.A.detect
        kind, main = det.classify(tlist, label_tv)
        R.save(fp, label, label.title(), "DVD disc", tlist, label_tv, False, kind, main)
        return kind, main

    def test_saved_when_read_and_replayed_the_same(self):
        R = self.A.discreport
        eps = [title(i, 44 + i * 0.3, [i]) for i in range(1, 5)] + [title(9, 178, [1, 2, 3, 4])]
        self.save("THE_WIRE_S1_D1|The Wire|5|10680|1", "THE_WIRE_S1_D1", tl(*eps), True)
        r = R.report("THE_WIRE_S1_D1|The Wire|5|10680|1")
        self.assertEqual(r["picked"], {"kind": "tv", "titles": [1, 2, 3, 4]})
        self.assertEqual(R.replay(r), ("tv", [1, 2, 3, 4]))
        self.assertIsNone(r["expected"]["kind"])
        self.assertEqual(R.filename(r), "disc-report-THE_WIRE_S1_D1.json")
        text = json.dumps(r)
        self.assertNotIn(self.T, text)                                     # no paths
        self.assertEqual(R.report()["label"], "THE_WIRE_S1_D1")            # the last disc read

    def test_keeps_makemkvs_title_fields_and_the_audio_order(self):
        """For shorts collections: a short's English, French and Spanish playlists can differ only in their title
        cards and the order of their audio tracks, which the report kept as a sorted set before."""
        R, det = self.A.discreport, self.A.detect
        text = "\n".join([
            'CINFO:2,0,"Shorts Collection"',
            'TINFO:0,2,0,"Shorts Collection"', 'TINFO:0,9,0,"0:06:12"', 'TINFO:0,11,0,"1200000000"',
            'TINFO:0,26,0,"40,7,41"', 'TINFO:0,28,0,"fra"', 'TINFO:0,29,0,"French"',
            'SINFO:0,0,1,6201,"Video"', 'SINFO:0,0,19,0,"1920x1080"',
            'SINFO:0,1,1,6202,"Audio"', 'SINFO:0,1,3,0,"fra"', 'SINFO:0,1,14,0,"6"', 'SINFO:0,1,22,0,"1"',
            'SINFO:0,2,1,6202,"Audio"', 'SINFO:0,2,3,0,"eng"', 'SINFO:0,2,14,0,"8"', 'SINFO:0,2,30,0,"DTS-HD MA Surround 7.1 English"',
            'SINFO:0,2,999,0,"not kept"'])
        _, _, titles = det.parse_robot(text)
        tlist = det.summarize_titles(titles)
        self.save("SHORTS|Shorts Collection|1|372|1", "SHORTS", tlist)
        t = R.report("SHORTS|Shorts Collection|1|372|1")["titles"][0]
        self.assertEqual((t["tinfo"]["28"], t["tinfo"]["26"]), ("fra", "40,7,41"))
        self.assertEqual([s.get("3") for s in t["stream_info"]], [None, "fra", "eng"])          # in disc order
        self.assertEqual(t["stream_info"][1]["22"], "1")
        self.assertEqual(t["stream_info"][2], {"1": "Audio", "3": "eng", "14": "8", "30": "DTS-HD MA Surround 7.1 English"})
        self.assertEqual(t["audio_langs"], ["eng", "fra"])

    def test_replay_uses_the_reports_settings(self):
        R = self.A.discreport
        self.save("SHORT|Short|2|2400|1", "SHORT", tl(title(1, 40), title(2, 30)))
        r = R.report("SHORT|Short|2|2400|1")
        self.assertEqual(r["picked"]["kind"], "none")                      # 40 min: shorter than a feature, and
        self.assertEqual(r["settings"]["general.short_feature_min_sec"], "900")  # not clearly the main program
        r["settings"]["general.min_length_sec"] = "1800"
        self.assertEqual(R.replay(r), ("movie", [1]))
        self.assertEqual(self.A.config.c("general", "min_length_sec", "2700"), "2700")   # put back afterwards

    def test_keeps_the_newest(self):
        R = self.A.discreport
        with mock.patch.object(R, "KEEP", 3):
            for n in range(5): self.save(f"D{n}|x|1|3000|{n}", f"D{n}", tl(title(1, 100)))
        self.assertEqual(len(os.listdir(R.DIR)), 3)

    def test_never_stops_a_rip(self):
        R = self.A.discreport
        with mock.patch.object(R.config, "save_json_atomic", side_effect=OSError("disk full")), \
             mock.patch.object(R.config, "log") as log:
            R.save("X|x|1|1|1", "X", "x", "DVD disc", [], False, False, "none", None)
        self.assertIn("disc report not saved", log.call_args[0][0])

    def test_settings_screen_hands_it_over(self):
        import autorip_settings as S
        self.save("BIG_HERO_6|Big Hero 6|1|6120|1", "BIG_HERO_6", tl(title(2, 102)))
        sent = {}
        h = type("H", (), {"_send": lambda self, code, obj: sent.update(code=code, obj=obj)})()
        S.Handler._route(h, "/api/disc-report", {"fp": "BIG_HERO_6|Big Hero 6|1|6120|1"})
        self.assertEqual(sent["code"], 200); self.assertEqual(sent["obj"]["name"], "disc-report-BIG_HERO_6.json")
        self.assertEqual(sent["obj"]["report"]["picked"], {"kind": "movie", "titles": [2]})
        S.Handler._route(h, "/api/disc-report", {"fp": "NEVER|seen|0|0|0"})
        self.assertEqual(sent["code"], 404)

    def test_command_line(self):
        cli = self.A.cli
        self.save("BIG_HERO_6|Big Hero 6|1|6120|1", "BIG_HERO_6", tl(title(2, 102)))
        with mock.patch("sys.argv", ["autorip", "--disc-report"]), mock.patch("builtins.print"), \
             self.assertRaises(SystemExit) as e:
            cli.main()
        self.assertEqual(e.exception.code, 0)
        self.assertTrue(os.path.exists(os.path.join(self.D, "disc-report-BIG_HERO_6.json")))


if __name__ == "__main__":
    unittest.main()
