"""Movies: decoy titles, editions, TMDB names, default tracks, media-server refresh, and the whole movie flow."""
import io, os, tempfile, unittest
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
