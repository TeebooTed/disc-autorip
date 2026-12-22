"""Movies: decoy titles, editions, TMDB names, default tracks, media-server refresh, and the whole movie flow."""
import io, os, tempfile, time, unittest
from unittest import mock
from _support import load, read_json, write

def robot(label, name, titles):
    lines = [f'DRV:0,2,999,1,"BD-RE DRIVE","{label}","/dev/rdisk4"', f'CINFO:2,0,"{name}"']
    for i, (dur, size, segs) in enumerate(titles):
        lines += [f'TINFO:{i},9,0,"{dur}"', f'TINFO:{i},11,0,"{size}"', f'TINFO:{i},8,0,"20"', f'TINFO:{i},26,0,"{segs}"']
    return "\n".join(lines)

EDITIONS = robot("THE_MATRIX", "The Matrix", [("2:16:00", 30_000_000_000, "1,2,3,4"), ("2:30:00", 33_000_000_000, "1,2,5,3,4"),
                                               ("0:05:00", 1_000_000_000, "9")])
DECOYS = robot("JOHN_WICK", "John Wick", [("1:41:00", 30_000_000_000, "50,30,10,20,40"), ("1:41:00", 30_000_000_000, "10,20,30,40,50"),
                                          ("1:41:10", 30_000_000_000, "20,10,30,50,40"), ("1:41:00", 30_000_000_000, "40,30,20,10,50")])

class Movies(unittest.TestCase):
    def setUp(self):
        T = self.T = tempfile.mkdtemp(); os.makedirs(f"{T}/lib/Movies")
        self.ov = f"{T}/overrides.tsv"; write(self.ov, "")
        self.A, _ = load(f"[general]\nenabled = true\ndry_run = false\nlog_file = {T}/a.log\noverrides_file = {self.ov}\n"
                         f"staging_dir = {T}/st\nstate_file = {T}/processed.json\nlock_file = {T}/lock\n"
                         f"[nas]\ntype = folder\nlibrary_folder = {T}/lib\nmovies_subdir = Movies\ntv_subdir = TV Shows\n"
                         "[notify]\nenabled = false\n[hold]\nenabled = false\n[movies]\neditions = both\n", T)
        A = self.A; self.ripped, self.copied, self.notes = [], [], []
        A.drive.disc_present_quick = lambda: True; A.drive.drive_preflight = lambda *a: None; A.drive.eject = lambda *a, **k: True
        A.recovery.restore_stale_settings = lambda: None
        A.library.nas_ready = lambda *a, **k: True; A.library.free_bytes = lambda p: 10**15
        A.library.drop_staging = lambda s: None; A.notify.notify = lambda t, m, **k: self.notes.append(t)
        A.library.copy_to_nas = lambda s, d: (self.copied.append(os.path.relpath(d, f"{T}/lib/Movies")), "ok")[1]
        A.recovery.rip_with_recovery = lambda d, t, *a, **k: (self.ripped.append(t["id"]), {"tid": t["id"], "status": "clean",
                                       "file": f"/tmp/t{t['id']}.mkv", "tier": 1, "errors": [], "recovered": False})[1]

    def run_disc(self, text):
        self.A.drive.mkv_info = lambda target="disc:9999", timeout=600: text
        self.A.run.run_trigger()
        return read_json(f"{self.T}/processed.json")

    def test_editions_ripped_and_named(self):
        st = self.run_disc(EDITIONS)
        self.assertEqual(sorted(self.ripped), [0, 1])
        self.assertEqual(self.copied, ["The Matrix/The Matrix {edition-Theatrical}.mkv", "The Matrix/The Matrix {edition-Extended}.mkv"])
        self.assertEqual(list(st.values())[0]["result"], "ripped")

    def test_editions_off_rips_the_longest_only(self):
        self.A.config.CFG.set("movies", "editions", "longest")
        self.run_disc(EDITIONS)
        self.assertEqual((self.ripped, self.copied), ([1], ["The Matrix/The Matrix.mkv"]))

    def test_decoys_pick_the_in_order_title(self):
        self.run_disc(DECOYS)
        self.assertEqual((self.ripped, self.copied), ([1], ["John Wick/John Wick.mkv"]))

    def test_decoy_tie_asks_and_saved_title_number_is_used(self):
        tie = DECOYS.replace('"10,20,30,40,50"', '"10,20,30,50,40"').replace('"20,10,30,50,40"', '"10,20,40,30,50"')  # two titles step back once
        st = self.run_disc(tie)
        entry = list(st.values())[0]
        self.assertEqual((entry["result"], self.ripped), ("needs-title", []))
        self.assertEqual(len(entry["candidates"]), 4); self.assertIn("Which title is the movie?", self.notes)
        os.remove(f"{self.T}/processed.json")
        write(self.ov, "JOHN_WICK\tJohn Wick (2014) | title=2\n")
        self.run_disc(tie)
        self.assertEqual((self.ripped, self.copied), ([2], ["John Wick (2014)/John Wick (2014).mkv"]))

    def test_a_disc_that_waits_isnt_read_again(self):
        # Dale, rc2: CARS asked which title is the movie at 11:30 PM and was then read with MakeMKV every 2.5 minutes
        # all night. While the same disc sits in the drive waiting, nothing reads it.
        A = self.A
        tie = DECOYS.replace('"10,20,30,40,50"', '"10,20,30,50,40"').replace('"20,10,30,50,40"', '"10,20,40,30,50"')
        reads, sig = [], ["BD 1"]
        A.drive.mkv_info = lambda target="disc:9999", timeout=600: (reads.append(target), tie)[1]
        A.drive.tray_signature = lambda: sig[0]
        A.run.run_trigger()
        self.assertEqual((len(reads), self.notes), (2, ["Which title is the movie?"]))
        e = list(read_json(f"{self.T}/processed.json").values())[0]
        self.assertEqual((e["result"], e["name"], e["reason"]), ("needs-title", "John Wick", "4 titles look like the movie"))
        self.assertEqual(e["candidates"][0]["length"], "1h 41m")
        for _ in range(3): A.run.run_trigger()
        self.assertEqual((len(reads), len(self.notes)), (2, 1))            # not read, not asked again
        sig[0] = "BD 2"; A.run.run_trigger()                                # another disc (same titles here)
        self.assertEqual(len(reads), 4)
        A.run.run_trigger(); self.assertEqual(len(reads), 4)
        os.remove(f"{self.T}/processed.json")                               # answered: queued to be read again
        write(self.ov, "JOHN_WICK\tJohn Wick (2014) | title=2\n")
        A.run.run_trigger()
        self.assertEqual((len(reads), self.ripped), (6, [2]))
        A.drive.disc_present_quick = lambda: False; A.run.run_trigger()     # taken out
        self.assertFalse(os.path.exists(A.drive.SEEN))

    def test_without_a_signature_a_waiting_disc_is_read_again_now_and_then(self):
        A = self.A
        tie = DECOYS.replace('"10,20,30,40,50"', '"10,20,30,50,40"').replace('"20,10,30,50,40"', '"10,20,40,30,50"')
        reads = []
        A.drive.mkv_info = lambda target="disc:9999", timeout=600: (reads.append(target), tie)[1]
        A.drive.tray_signature = lambda: None
        A.run.run_trigger(); A.run.run_trigger()
        self.assertEqual(len(reads), 2)
        with mock.patch.object(A.drive.time, "time", return_value=time.time() + A.drive.RESCAN_UNSURE + 1):
            A.run.run_trigger()
        self.assertEqual(len(reads), 4)

    def test_work_to_do_is_not_skipped(self):
        w = self.A.run.waiting_on_user
        self.assertTrue(w({"result": "needs-title"})); self.assertTrue(w({"result": "ripped"}))
        self.assertTrue(w({"result": "upgrade-question"}))
        self.assertFalse(w({"result": "upgrade-question", "decision": "upgrade"}))
        self.assertFalse(w({"result": "needs-recovery"}))
        with mock.patch.object(self.A.config, "overnight_now", lambda: True):
            self.assertFalse(w({"result": "deferred-recovery"}))
        with mock.patch.object(self.A.config, "overnight_now", lambda: False):
            self.assertTrue(w({"result": "deferred-recovery"}))

    def test_candidate_lines(self):
        d = self.A.detect
        t = {"id": 11, "secs": 6980, "bytes": 31_200_000_000, "chapters": 24, "file": "00800.mpls",
             "seg_order": [1, 2, 3], "audio_langs": frozenset({"eng", "fra", "xyz"})}
        c = d.candidate_info(t)
        self.assertEqual((c["length"], c["gb"], c["audio"]), ("1h 56m", 31.2, ["English", "French", "xyz"]))
        self.assertEqual(d.candidate_label(c), "Title 11: 1h 56m, 00800.mpls, English, French, xyz, plays in order")
        self.assertEqual(d.candidate_label({"id": 3, "minutes": 50}), "Title 3: 50 min")

    def test_override_options_and_jellyfin_naming(self):
        A = self.A
        self.assertEqual(A.detect.parse_override("John Wick (2014) | title=7 | editions=both"),
                         {"kind": "movie", "name": "John Wick (2014)", "title": 7, "editions": "both"})
        A.config.CFG.set("movies", "edition_naming", "jellyfin")
        self.assertEqual(A.detect.edition_file("X (1999)", "Extended"), "X (1999) - Extended")

    def test_tmdb_movie_exact_single_match(self):
        A = self.A; A.config.CFG.add_section("tmdb"); A.config.CFG.set("tmdb", "enabled", "true")
        res = {"results": [{"title": "The Thing", "release_date": "1982-06-25"}, {"title": "The Thing", "release_date": "2011-10-14"},
                           {"title": "Spirited Away", "release_date": "2001-07-20"}]}
        with mock.patch.object(A.tmdb, "tmdb_get", return_value=res):
            self.assertEqual(A.tmdb.tmdb_movie("Spirited Away"), ("Spirited Away", 2001))
            self.assertEqual(A.tmdb.tmdb_movie("The Thing"), (None, None))   # two films, no guessing

    def test_default_track_edits(self):
        A = self.A
        info = {"tracks": [{"type": "video", "properties": {"number": 1}},
                           {"type": "audio", "properties": {"number": 2, "language": "jpn"}},
                           {"type": "audio", "properties": {"number": 3, "language": "eng"}},
                           {"type": "subtitles", "properties": {"number": 4, "language": "eng"}},
                           {"type": "subtitles", "properties": {"number": 5, "language": "eng", "track_name": "Forced"}}]}
        args = A.tracks.default_track_edits(info, ["eng", "jpn"], "forced")
        self.assertEqual(args, ["--edit", "track:@2", "--set", "flag-default=0", "--edit", "track:@3", "--set", "flag-default=1",
                                "--edit", "track:@4", "--set", "flag-default=0",
                                "--edit", "track:@5", "--set", "flag-default=1", "--set", "flag-forced=1"])
        self.assertEqual(A.tracks.default_track_edits(info, [], "keep"), [])

    def test_english_main_track_becomes_the_default(self):
        """The Emperor's New Groove / Kronk's New Groove: French AC-3 flagged as the default, ahead of English DTS-HD MA
        and an English commentary. With no audio languages set, English (default_audio) plays first."""
        A = self.A
        info = {"tracks": [{"type": "video", "properties": {"number": 1}},
                           {"type": "audio", "properties": {"number": 2, "language": "fre", "audio_channels": 6, "default_track": True}},
                           {"type": "audio", "properties": {"number": 3, "language": "eng", "audio_channels": 2,
                                                            "track_name": "Commentary"}},
                           {"type": "audio", "properties": {"number": 4, "language": "eng", "audio_channels": 8}},
                           {"type": "audio", "properties": {"number": 5, "language": "eng", "audio_channels": 6}}]}
        self.assertEqual(A.tracks.default_audio_langs(), ["eng"])
        args = A.tracks.default_track_edits(info, A.tracks.default_audio_langs(), "keep")
        self.assertEqual(args, ["--edit", "track:@2", "--set", "flag-default=0", "--edit", "track:@3", "--set", "flag-default=0",
                                "--edit", "track:@4", "--set", "flag-default=1", "--edit", "track:@5", "--set", "flag-default=0"])
        A.config.CFG.add_section("tracks")
        A.config.CFG.set("tracks", "audio_languages", "jpn, eng")          # the kept languages come first
        self.assertEqual(A.tracks.default_audio_langs(), ["jpn", "eng"])
        A.config.CFG.set("tracks", "audio_languages", ""); A.config.CFG.set("tracks", "default_audio", "")
        self.assertEqual(A.tracks.default_audio_langs(), [])                 # off: the disc's own default stays
        with mock.patch.object(A.tracks.subprocess, "run") as run:
            self.assertFalse(A.tracks.set_default_tracks("/tmp/x.mkv")); run.assert_not_called()

    def test_plex_and_emby_refresh(self):
        A = self.A; seen = []
        class R(io.BytesIO):
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
        def fake(req, timeout=None): seen.append((req.get_method(), req.full_url, dict(req.header_items()))); return R()
        for sec, k, v in (("plex", "enabled", "true"), ("plex", "url", "http://plex.local:32400/"),
                          ("emby", "enabled", "true"), ("emby", "url", "http://emby.local:8096")):
            if not A.config.CFG.has_section(sec): A.config.CFG.add_section(sec)
            A.config.CFG.set(sec, k, v)
        with mock.patch.object(A.config, "keychain", return_value="TOK"), mock.patch.object(A.mediaservers.urllib.request, "urlopen", fake):
            A.mediaservers.refresh_others()
        self.assertEqual(seen[0][:2], ("GET", "http://plex.local:32400/library/sections/all/refresh"))
        self.assertEqual(seen[0][2].get("X-plex-token"), "TOK")              # a header, never in the URL
        self.assertEqual((seen[1][0], seen[1][1], seen[1][2].get("X-emby-token")), ("POST", "http://emby.local:8096/emby/Library/Refresh", "TOK"))

if __name__ == "__main__":
    unittest.main()
