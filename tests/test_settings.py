"""Tests for the settings screen's config handling. Run: python3 -m unittest discover tests"""
import os, shutil, sys, tempfile, unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import autorip_settings as S

SAMPLE = """# top comment
[general]
# keep me
enabled = true
dry_run = false

[recovery]
tier2 = true
tier3 = true
custom_key = 7

[nas]
server = 10.0.0.2
"""

class UpdateIni(unittest.TestCase):
    def test_replaces_values_and_keeps_comments_and_unknown_keys(self):
        out = S.update_ini(SAMPLE, {("general", "dry_run"): "true", ("recovery", "tier3"): "false"})
        self.assertIn("# top comment", out); self.assertIn("# keep me", out)
        self.assertIn("dry_run = true", out); self.assertIn("tier3 = false", out)
        self.assertIn("custom_key = 7", out); self.assertIn("server = 10.0.0.2", out)

    def test_adds_missing_key_inside_its_section(self):
        out = S.update_ini(SAMPLE, {("general", "unnamed_tv"): "ask"})
        lines = out.splitlines()
        self.assertLess(lines.index("unnamed_tv = ask"), lines.index("[recovery]"))

    def test_empty_value_gets_its_space(self):
        out = S.update_ini("[mqtt]\nhost =\nport=1883\n", {("mqtt", "host"): "core-mosquitto", ("mqtt", "port"): "1884"})
        self.assertEqual(out.splitlines()[1:], ["host = core-mosquitto", "port=1884"])   # existing style kept

    def test_adds_missing_section(self):
        out = S.update_ini(SAMPLE, {("agent", "label"): "local.x"})
        self.assertTrue(out.rstrip().endswith("[agent]\nlabel = local.x"))

    def test_round_trip_example_config(self):
        with open(os.path.join(ROOT, "config.example.ini")) as f: text = f.read()
        self.assertEqual(S.update_ini(text, {}), text if text.endswith("\n") else text + "\n")


class Validate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        shutil.copy(os.path.join(ROOT, "config.example.ini"), os.path.join(self.tmp, "config.ini"))
        self._cfg = S.CONFIG; S.CONFIG = os.path.join(self.tmp, "config.ini")

    def tearDown(self):
        S.CONFIG = self._cfg; shutil.rmtree(self.tmp)

    def test_numbers(self):
        clean, errs = S.validate({"recovery.retry_count": "999"})
        self.assertIn("recovery.retry_count", errs)
        clean, errs = S.validate({"recovery.retry_count": "12", "general.tv_cluster_tolerance": "0.2"})
        self.assertEqual(errs, {}); self.assertEqual(clean["recovery.retry_count"], "12")

    def test_no_newlines_or_bad_chars(self):
        _, errs = S.validate({"nas.share": "a\nb"}); self.assertIn("nas.share", errs)
        _, errs = S.validate({"recovery.tier2_speed": "fast"}); self.assertIn("recovery.tier2_speed", errs)
        _, errs = S.validate({"agent.label": "bad label"}); self.assertIn("agent.label", errs)

    def test_cross_field_rules(self):
        _, errs = S.validate({"nas.type": "smb", "nas.server": ""}); self.assertIn("nas.server", errs)
        _, errs = S.validate({"notify.home_assistant": True, "notify.ha_url": ""}); self.assertIn("notify.ha_url", errs)
        _, errs = S.validate({"general.tv_episode_min_sec": "5000"}); self.assertIn("general.tv_episode_max_sec", errs)

    def test_write_keeps_recovery_enabled_in_step(self):
        S.write_config({"recovery.tier2": "false", "recovery.tier3": "false", "recovery.tier4": "false"})
        self.assertEqual(S.read_cfg()["recovery.tier2"], "false")
        with open(S.CONFIG) as f: text = f.read()
        self.assertIn("\nenabled = false\n", text.split("[recovery]")[1].split("[hold]")[0])


class Overrides(unittest.TestCase):
    def test_values(self):
        self.assertEqual(S.override_value({"kind": "tv", "show": "Inuyasha", "season": "1", "start": "9"}), "TV: Inuyasha | S01 | E09")
        self.assertEqual(S.override_value({"kind": "tv", "show": "Show", "season": ""}), "TV: Show")
        self.assertEqual(S.override_value({"kind": "movie", "title": "The Matrix", "year": "1999"}), "The Matrix (1999)")
        self.assertEqual(S.override_value({"kind": "skip"}), "SKIP")
        self.assertEqual(S.override_value({"kind": "tv", "show": "Inuyasha (2000)", "season": "2", "start": "14",
                                           "folder": "Inuyasha", "episodes": "7"}),
                         "TV: Inuyasha (2000) | S02 | E14 | folder: Inuyasha | episodes: 7")
        self.assertEqual(S.override_value({"kind": "tv", "show": "X", "folder": "X"}), "TV: X")   # same as show: left out
        for bad in ({"kind": "tv", "show": "a|b"}, {"kind": "tv", "show": "x", "season": "x"},
                    {"kind": "movie", "title": "x", "year": "99"}, {"kind": "nope"}):
            with self.assertRaises(ValueError): S.override_value(bad)
        for bad in ({"kind": "tv", "show": "x", "folder": "a/b"}, {"kind": "tv", "show": "x", "episodes": "0"},
                    {"kind": "tv", "show": "x", "folder": ".."}, {"kind": "tv", "show": "..."}):
            with self.assertRaises(ValueError): S.override_value(bad)

    def test_written_value_parses_in_autorip(self):
        from disc_autorip import detect
        po = detect.parse_override(S.override_value({"kind": "tv", "show": "Inuyasha (2000)", "season": "1", "start": "147"}))
        self.assertEqual((po["kind"], po["show"], po["season"], po["start"]), ("tv", "Inuyasha (2000)", 1, 147))
        po = detect.parse_override(S.override_value({"kind": "tv", "show": "Inuyasha (2000)", "season": "2",
                                                      "folder": "Inuyasha", "episodes": "6"}))
        self.assertEqual((po["show"], po["season"], po["start"], po["folder"], po["episodes"]),
                         ("Inuyasha (2000)", 2, None, "Inuyasha", 6))

    def test_old_override_lines_still_parse(self):
        from disc_autorip import detect
        self.assertEqual(detect.parse_override("TV: Show | S01 | E05")["start"], 5)
        self.assertEqual(detect.parse_override("TV: Show")["season"], None)
        po = detect.parse_override("The Matrix (1999)")
        self.assertEqual((po["kind"], po["name"]), ("movie", "The Matrix (1999)"))


class Defaults(unittest.TestCase):
    def test_screen_defaults_match_the_ripper(self):
        """With an empty config.ini, the screen must show what autorip.py actually does."""
        import configparser
        from disc_autorip import config as autorip
        tmp = tempfile.mkdtemp(); old_cfg, old_parser = S.CONFIG, autorip.CFG
        try:
            S.CONFIG = os.path.join(tmp, "config.ini")
            with open(S.CONFIG, "w"): pass
            autorip.CFG = configparser.ConfigParser(interpolation=None)
            vals = S.read_cfg()
            for fid, script in (("general.enabled", autorip.cb("general", "enabled")),
                                ("general.dry_run", autorip.cb("general", "dry_run", True)),
                                ("notify.enabled", autorip.cb("notify", "enabled")),
                                ("notify.macos_notification", autorip.cb("notify", "macos_notification", False)),
                                ("notify.local_chime", autorip.cb("notify", "local_chime")),
                                ("jellyfin.enabled", autorip.cb("jellyfin", "enabled", False)),
                                ("general.cleanup_staging", autorip.cb("general", "cleanup_staging", True)),
                                ("hold.enabled", autorip.cb("hold", "enabled", True))):
                self.assertEqual(vals[fid], "true" if script else "false", fid)
        finally:
            S.CONFIG, autorip.CFG = old_cfg, old_parser; shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
