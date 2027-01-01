"""A better disc of a film already in the library: ask before upgrading, keep the old file; and sequel numbers in
disc names ("HARRYPOTTER3" is not "Harry Potter 2"). Run: python3 -m unittest discover tests"""
import os, stat, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_safety import Install, read_json, write   # noqa: E402
from _support import read   # noqa: E402

DVD = {"w": 720, "h": 480, "codec": "mpeg2video", "size": 6_300_000_000, "rank": 1}
BD = {"w": 1920, "h": 1080, "codec": "h264", "size": 30_000_000_000, "rank": 2}


class Matching(unittest.TestCase):
    """check_library against a real folder tree (no Jellyfin)."""
    def setUp(self):
        self.i = Install(); self.A = self.i.A
        self.lib = os.path.join(self.i.T, "Movies")

    def tearDown(self): self.i.cleanup()

    def film(self, rel):
        p = os.path.join(self.lib, rel); os.makedirs(os.path.dirname(p), exist_ok=True); write(p, "v"); return p

    def check(self, name):
        return self.A.check_library(self.A.clean_name(name), self.lib)

    def test_a_different_sequel_number_is_a_different_film(self):
        self.film("Harry Potter 2/Harry Potter 2.mkv")
        self.assertEqual(self.check("HARRYPOTTER3"), ("absent", None))

    def test_the_same_sequel_number_is_the_same_film(self):
        self.film("Harry Potter 2/Harry Potter 2.mkv")
        self.assertEqual(self.check("Harry Potter 2")[0], "present")
        self.assertEqual(self.check("HARRYPOTTER2")[0], "present")   # digits glued to the word

    def test_a_sequel_and_the_first_film_stay_distinct(self):
        self.film("Gremlins (1984)/Gremlins (1984).mkv")
        self.assertEqual(self.check("Gremlins_2"), ("absent", None))
        os.rename(os.path.join(self.lib, "Gremlins (1984)"), os.path.join(self.i.T, "gone"))
        self.film("Gremlins 2/Gremlins_2.mkv")
        self.assertEqual(self.check("GREMLINS"), ("absent", None))

    def test_roman_and_arabic_sequel_numbers_match(self):
        self.film("Rocky II (1979)/Rocky II (1979).mkv")
        self.assertEqual(self.check("ROCKY_2")[0], "present")

    def test_a_number_that_may_be_part_of_the_title_is_asked_about(self):
        self.film("Blade Runner (1982)/Blade Runner (1982).mkv")
        status, hits = self.check("Blade Runner 2049")
        self.assertEqual(status, "ambiguous"); self.assertIn("Blade Runner (1982)", hits)

    def test_part_and_episode_numbers_are_sequel_numbers(self):
        # Review of the Dec 16 build, item 2: these were near matches, so a better disc of the sequel was offered as an
        # upgrade of the first film.
        self.film("The Godfather (1972)/The Godfather (1972).mkv")
        self.film("Star Wars (1977)/Star Wars (1977).mkv")
        for name in ("The Godfather Part II", "THE_GODFATHER_PART_2", "The Godfather Part 3"):
            self.assertEqual(self.check(name), ("absent", None), name)

    def test_an_episode_number_against_the_bare_series_name_is_asked_about(self):
        # Review of the Dec 16, 9:29 build: "Star Wars Episode IV" is the first film, so it can't be called a
        # different film from "Star Wars (1977)". Nor can Episode V be called the same one. Ask.
        self.film("Star Wars (1977)/Star Wars (1977).mkv")
        for name in ("Star Wars Episode IV", "STAR_WARS_EPISODE_4", "Star Wars Episode V", "Star Wars Episode 1",
                     "Star Wars Episode IV A New Hope", "Star Wars Episode V The Empire Strikes Back"):
            status, hits = self.check(name)
            self.assertEqual(status, "ambiguous", name); self.assertIn("Star Wars (1977)", hits)
        self.film("Star Wars Episode 5/Star Wars Episode 5.mkv")
        self.assertEqual(self.check("Star Wars Episode IV")[0], "ambiguous")      # still unsure about "Star Wars"
        self.assertEqual(self.check("Star Wars Episode V")[0], "present")

    def test_part_ii_and_part_2_of_the_same_film_match(self):
        self.film("The Godfather Part II (1974)/The Godfather Part II (1974).mkv")
        self.film("Star Wars Episode 5/Star Wars Episode 5.mkv")
        self.assertEqual(self.check("The Godfather Part 2")[0], "present")
        self.assertEqual(self.check("Star Wars Episode V")[0], "present")
        self.assertEqual(self.check("The Godfather Part III"), ("absent", None))

    def test_a_numbered_label_for_a_series_named_by_title_needs_a_name(self):
        # Item 3: HARRYPOTTER3 doesn't say which film it is when the library names the films by title.
        self.film("Family/HARRY POTTER PRISONER OF AZKABAN/HARRY POTTER PRISONER OF AZKABAN (2004).mkv")
        self.film("Harry Potter 2/Harry Potter 2.mkv")
        self.assertEqual(self.check("HARRYPOTTER3"), ("absent", None))
        self.assertEqual(self.A.series_entries("Harrypotter3", self.lib),
                         ["HARRY POTTER PRISONER OF AZKABAN", "HARRY POTTER PRISONER OF AZKABAN (2004)", "Harry Potter 2"])
        self.assertEqual(self.A.series_entries("Harrypotter2", self.lib), [])      # that one is in the library

    def test_a_numbered_series_is_ripped_as_usual(self):
        self.film("Toy Story/Toy Story.mkv"); self.film("Toy Story 2/Toy Story 2.mkv")
        self.assertEqual(self.check("TOY_STORY_3"), ("absent", None))
        self.assertEqual(self.A.series_entries("Toy Story 3", self.lib), [])

    def test_words_in_front_make_a_different_film(self):
        # Reported Dec 18: "The LEGO Batman Movie" was taken as a copy of "BATMAN (1964)".
        self.film("BATMAN (1964)/BATMAN (1964).mkv")
        for name in ("The LEGO Batman Movie", "LEGO_BATMAN_MOVIE", "The Lego Batman Movie (2017)"):
            self.assertEqual(self.check(name), ("absent", None), name)
        self.assertEqual(self.A.check_library("The Lego Batman Movie", self.lib, 2017), ("absent", None))
        # A label of just "LEGO BATMAN" ends with the library name, like "Disney's Frozen": asked about, never
        # skipped. With the year from Jellyfin or TMDB it is told apart.
        self.assertEqual(self.check("LEGOBATMAN")[0], "ambiguous")
        self.assertEqual(self.A.check_library("Legobatman", self.lib, 2017), ("absent", None))

    def test_edition_words_are_still_asked_about(self):
        self.film("Avatar (2009)/Avatar (2009).mkv"); self.film("Frozen/Frozen.mkv")
        for name in ("Avatar Extended Collectors Edition", "AVATAR_EXTENDED", "Frozen The Movie"):
            self.assertEqual(self.check(name)[0], "ambiguous", name)

    def test_a_series_or_studio_name_in_front_is_asked_about(self):
        # Dale, Dec 18: these were "absent" after the LEGO Batman fix, so a second copy would have been ripped.
        pairs = [("Christmas Vacation", "National Lampoon's Christmas Vacation"),
                 ("Raiders of the Lost Ark", "Indiana Jones and the Raiders of the Lost Ark"),
                 ("Frozen", "Disney's Frozen"),
                 ("The Fellowship of the Ring", "The Lord of the Rings The Fellowship of the Ring"),
                 ("Goldfinger", "James Bond Goldfinger")]
        for lib, disc in pairs:
            self.film(f"{lib}/{lib}.mkv")
            self.assertEqual(self.check(disc)[0], "ambiguous", disc)
        for lib, disc in pairs:                      # and the other way round
            self.film(f"{disc}/{disc}.mkv")
        self.film("BATMAN (1964)/BATMAN (1964).mkv")
        self.assertEqual(self.check("The LEGO Batman Movie"), ("absent", None))     # still: a name in the middle

    def test_a_film_with_another_year_is_a_different_film(self):
        self.film("BATMAN (1964)/BATMAN (1964).mkv")
        self.assertEqual(self.A.check_library("Batman", self.lib, 1989), ("absent", None))       # a remake
        self.assertEqual(self.A.check_library("Batman", self.lib, 1965)[0], "present")          # a year out: same film
        self.assertEqual(self.A.check_library("Batman", self.lib)[0], "present")                # no year known
        self.film("Blade Runner (1982)/Blade Runner (1982).mkv")
        self.assertEqual(self.A.check_library("Blade Runner 2049", self.lib, 2017), ("absent", None))
        self.film("Dune/Dune.mkv")                                                               # no year on the folder
        self.assertEqual(self.A.check_library("Dune", self.lib, 2021)[0], "present")

    def test_a_folder_without_a_year_takes_the_year_of_its_film(self):
        # Dale, Dec 18: "Family/BATMAN/Batman the Movie (1966).mkv" made Batman (1989) "Already in library".
        self.film("Family/BATMAN/Batman the Movie (1966).mkv")
        self.assertEqual(self.A.check_library("Batman", self.lib, 1989), ("absent", None))
        self.assertEqual(self.A.check_library("Batman", self.lib, 2022), ("absent", None))
        self.assertEqual(self.A.check_library("Batman", self.lib, 1966)[0], "present")
        self.film("Family/BATMAN/Batman.mkv")                     # a film in it without a year: can't tell
        self.assertEqual(self.A.check_library("Batman", self.lib, 1989)[0], "present")

    def test_set_and_disc_numbers_still_count(self):
        self.film("Inuyasha Set 2/Inuyasha Set 2.mkv")
        self.assertEqual(self.check("INUYASHA SET 3"), ("absent", None))

    def test_a_near_match_lists_the_library_entries(self):
        self.film("Family/HARRY POTTER PRISONER OF AZKABAN/HARRY POTTER PRISONER OF AZKABAN (2004).mkv")
        status, hits = self.A.check_library("Harry Potter and the Prisoner of Azkaban", self.lib)
        self.assertEqual(status, "ambiguous")
        self.assertEqual(hits, ["HARRY POTTER PRISONER OF AZKABAN", "HARRY POTTER PRISONER OF AZKABAN (2004)"])

    def test_the_review_folder_and_its_replaced_copies_are_not_in_the_library(self):
        self.film("_autorip-review/replaced/Old Film/Old Film (1999).mkv")
        self.film("New Film/New Film.mkv")
        self.assertEqual(self.A.library_titles(self.lib), ["New Film", "New Film"])
        self.assertEqual(self.check("Old Film")[0], "absent")


class Quality(unittest.TestCase):
    def setUp(self):
        self.i = Install(); self.A = self.i.A; self.U = self.A.pkg.upgrade

    def tearDown(self): self.i.cleanup()

    def test_disc_quality_from_the_main_title_then_the_disc_type(self):
        dq = self.U.disc_quality({1: "Blu-ray disc"}, {"video": {"w": 1920, "h": 1080, "codec": "VC-1"}})
        self.assertEqual((dq["rank"], dq["format"]), (2, "Blu-ray"))
        self.assertEqual(self.U.disc_quality({1: "Blu-ray disc"}, {"video": {"w": 3840, "h": 2160}})["format"], "4K UHD Blu-ray")
        self.assertEqual(self.U.disc_quality({1: "DVD disc"}, {})["format"], "DVD")
        with mock.patch.object(self.U, "_drutil_type", lambda: ""):
            self.assertEqual(self.U.disc_quality({}, {})["rank"], 0)

    def test_makemkv_video_size_is_read(self):
        info = ('TINFO:0,9,0,"2:21:42"\nSINFO:0,0,1,6201,"Video"\nSINFO:0,0,7,0,"VC-1"\n'
                'SINFO:0,0,19,0,"1920x1080"\nSINFO:0,1,1,6202,"Audio"\n')
        _, _, titles = self.A.parse_robot(info)
        self.assertEqual(self.A.summarize_titles(titles)[0]["video"], {"w": 1920, "h": 1080, "codec": "VC-1"})

    def test_library_copy_is_probed_with_ffprobe(self):
        ff = os.path.join(self.i.T, "ffprobe")
        write(ff, "#!/bin/sh\necho '{\"streams\": [{\"codec_name\": \"mpeg2video\", \"width\": 720, \"height\": 480}], "
                  "\"format\": {\"duration\": \"10680.5\", \"tags\": {\"title\": \"The Fellowship of the Ring\"}}}'\n")
        os.chmod(ff, os.stat(ff).st_mode | stat.S_IEXEC)
        f = os.path.join(self.i.T, "film.mkv"); write(f, "x" * 10)
        with mock.patch.object(self.A.pkg.config, "find_tool", lambda n: ff):
            self.assertEqual(self.U.probe(f), {"w": 720, "h": 480, "codec": "mpeg2video", "size": 10, "rank": 1,
                                               "secs": 10680.5, "title_tag": "The Fellowship of the Ring"})


class Flow(unittest.TestCase):
    """run_trigger with a fake drive and a real library folder."""
    FP = "PRISONER|Prisoner of Azkaban|1|8502|30000000000"

    def setUp(self):
        self.i = Install("[movies]\nask_to_upgrade = true\n")
        A = self.A = self.i.A
        T = self.i.T
        A.DRY = False
        A.CFG.set("general", "min_length_sec", "2700"); A.CFG.set("general", "staging_dir", f"{T}/staging")
        self.locks, self.ejected, self.notes = [], [], []
        real_lock = A.try_rip_lock
        def lock():
            f = real_lock(); self.locks.append(f); return f
        A.try_rip_lock = lock
        self.present = [True]
        A.start_hold = lambda *a: None; A.restore_stale_settings = lambda: None
        A.disc_present_quick = lambda: self.present[0]; A.mkv_info = lambda *a: ""
        self.disc = {1: "Blu-ray disc", 2: "Prisoner of Azkaban"}
        self.main = {"id": 0, "secs": 8502, "bytes": 30000000000, "video": {"w": 1920, "h": 1080, "codec": "VC-1"}}
        A.parse_robot = lambda s: ([{"state": 2, "drive": "BD", "disc": "PRISONER", "index": 0, "device": "/dev/disk9"}],
                                   self.disc, [])
        A.drive_preflight = lambda *a: None
        A.summarize_titles = lambda t: [self.main]
        A.classify = lambda tl, tv, **k: ("movie", self.main)
        A.load_overrides = lambda: {}
        A.eject = lambda: self.ejected.append(1)
        A.notify = lambda t, m, **k: self.notes.append((t, m))
        self.lib = f"{T}/Movies"
        A.mount_nas = lambda: True; A.nas_ready = lambda *a, **k: True
        A.lib_root = lambda: T; A.nas_movies_dir = lambda: self.lib
        A.nas_review_dir = lambda: f"{self.lib}/_autorip-review"
        A.jellyfin_lookup_year = lambda n: (None, None); A.tmdb_movie = lambda n: (None, None)
        A.free_bytes = lambda p: 10**15
        A.recovery_cleanup = lambda *a: None; A.recovery_alert = lambda *a: None
        A.refresh_media_servers = lambda: None; A.set_default_tracks = lambda s: None
        self.old = f"{self.lib}/Family/Prisoner of Azkaban/Prisoner of Azkaban (2004).mkv"
        os.makedirs(os.path.dirname(self.old)); write(self.old, "dvd")
        self.lib_quality = dict(DVD)
        self.p_probe = mock.patch.object(A.pkg.upgrade, "probe", lambda p: dict(self.lib_quality))
        self.p_probe.start()
        self.rips = []
        def rwr(d, t, rd, ml, lab, ctx):
            self.rips.append(t["id"])
            f = f"{T}/staging/t{t['id']}.mkv"; os.makedirs(os.path.dirname(f), exist_ok=True); write(f, "bluray")
            return dict(status="clean", file=f, tier=1, recovered=False, why="")
        A.rip_with_recovery = rwr
        self.copy_result = "ok"
        def copy(src, dest):
            if self.copy_result != "ok": return self.copy_result
            if os.path.exists(dest): return "exists"
            os.makedirs(os.path.dirname(dest), exist_ok=True); write(dest, read(src)); return "ok"
        A.copy_to_nas = copy; A.drop_staging = lambda s: None

    def tearDown(self):
        self.p_probe.stop()
        for f in self.locks:
            if f: f.close()
        self.i.cleanup()

    def entry(self): return read_json(self.i.state)[self.FP]
    def titles(self): return [t for t, _ in self.notes]

    def answer(self, choice):
        import autorip_settings as S
        with mock.patch.object(S, "state_file", lambda: self.i.state), mock.patch("subprocess.run"):
            return S.answer_upgrade(self.FP, choice)

    def test_dvd_in_library_and_bluray_inserted_asks_and_keeps_the_disc(self):
        self.A.run_trigger()
        e = self.entry()
        self.assertEqual(e["result"], "upgrade-question")
        self.assertEqual(e["library_file"], self.old)
        self.assertEqual(self.ejected, []); self.assertEqual(self.rips, [])
        self.assertEqual(self.titles(), ["Upgrade this film?"])
        self.assertEqual(self.notes[0][1], "Prisoner of Azkaban is in the library as a DVD (720x480, 6.3 GB). "
                                           "This disc is a Blu-ray (1080p). Upgrade?")
        self.A.run_trigger()                       # no answer: still waiting, not asked again, not ejected
        self.assertEqual(self.titles(), ["Upgrade this film?"]); self.assertEqual(self.ejected, [])
        self.assertEqual(self.entry()["result"], "upgrade-question")

    def test_no_answer_is_asked_again_when_the_disc_goes_back_in(self):
        self.A.run_trigger()
        self.present[0] = False; self.A.run_trigger()
        self.present[0] = True; self.A.run_trigger()
        self.assertEqual(self.titles(), ["Upgrade this film?", "Upgrade this film?"])
        self.assertEqual(self.entry()["result"], "upgrade-question"); self.assertEqual(self.rips, [])

    def test_dvd_in_library_and_dvd_inserted_is_already_in_library(self):
        self.disc[1] = "DVD disc"; self.main["video"] = {"w": 720, "h": 480, "codec": "Mpeg2"}
        self.A.run_trigger()
        self.assertEqual(self.entry()["result"], "present"); self.assertEqual(self.ejected, [1])
        self.assertEqual(self.titles(), ["Already in library"])

    def test_bluray_in_library_and_bluray_inserted_is_already_in_library(self):
        self.lib_quality = dict(BD)
        self.A.run_trigger()
        self.assertEqual(self.entry()["result"], "present"); self.assertEqual(self.ejected, [1])

    def test_bluray_in_library_and_4k_inserted_asks(self):
        self.lib_quality = dict(BD)
        self.main["video"] = {"w": 3840, "h": 2160, "codec": "HEVC"}
        self.A.run_trigger()
        e = self.entry()
        self.assertEqual(e["result"], "upgrade-question"); self.assertEqual(self.ejected, [])
        self.assertIn("in the library as a Blu-ray", e["text"]); self.assertIn("This disc is a 4K UHD Blu-ray.", e["text"])

    def test_the_setting_off_keeps_the_old_behaviour(self):
        self.A.CFG.set("movies", "ask_to_upgrade", "false")
        self.A.run_trigger()
        self.assertEqual(self.entry()["result"], "present")

    def test_upgrade_replaces_the_file_and_keeps_the_old_one(self):
        self.A.run_trigger()
        self.assertTrue(self.answer("upgrade")[0])
        self.A.run_trigger()
        e = self.entry()
        self.assertEqual(e["result"], "upgraded"); self.assertEqual(self.rips, [0]); self.assertEqual(self.ejected, [1])
        self.assertEqual(read(self.old), "bluray")       # same folder, same name
        kept = e["replaced"]["kept_at"]
        self.assertEqual(kept, f"{self.lib}/_autorip-review/replaced/Prisoner of Azkaban/Prisoner of Azkaban (2004).mkv")
        self.assertEqual(read(kept), "dvd")              # the DVD rip is kept, not deleted
        self.assertNotIn("upgrade", e)
        self.assertEqual(sorted(set(self.A.library_titles(self.lib))), ["Prisoner of Azkaban", "Prisoner of Azkaban (2004)"])
        self.assertEqual(self.notes[-1][0], "Upgraded")
        # Deleted only when asked to, from the settings screen
        import autorip_settings as S
        with mock.patch.object(S, "state_file", lambda: self.i.state):
            q, k = S.upgrade_lists()
            self.assertEqual(([x["fp"] for x in k], q), ([self.FP], []))
            ok, _ = self.A.pkg.upgrade.delete_kept(self.FP, self.i.state)
        self.assertTrue(ok); self.assertFalse(os.path.exists(kept)); self.assertTrue(os.path.exists(self.old))

    def test_the_old_copy_is_not_deleted_while_the_new_one_is_missing(self):
        self.A.run_trigger(); self.answer("upgrade"); self.A.run_trigger()
        kept = self.entry()["replaced"]["kept_at"]
        os.remove(self.old)
        ok, msg = self.A.pkg.upgrade.delete_kept(self.FP, self.i.state)
        self.assertFalse(ok); self.assertIn("isn't in the library", msg); self.assertTrue(os.path.exists(kept))

    def test_a_failed_copy_puts_the_old_file_back(self):
        self.A.run_trigger(); self.answer("upgrade")
        self.copy_result = "mismatch"
        self.A.run_trigger()
        e = self.entry()
        self.assertEqual(e["result"], "copy-mismatch")
        self.assertEqual(read(self.old), "dvd")
        self.assertFalse(os.path.exists(f"{self.lib}/_autorip-review/replaced/Prisoner of Azkaban/Prisoner of Azkaban (2004).mkv"))

    def test_keep_ejects_and_is_not_asked_again(self):
        self.A.run_trigger()
        self.assertTrue(self.answer("keep")[0])
        self.A.run_trigger()
        self.assertEqual(self.entry()["result"], "kept-library-copy"); self.assertEqual(self.ejected, [1])
        self.assertEqual(self.rips, [])
        self.A.run_trigger()
        self.assertEqual(self.ejected, [1]); self.assertEqual(self.titles(), ["Upgrade this film?", "Kept the library copy"])
        self.assertEqual(read(self.old), "dvd")

    def test_an_answer_needs_an_open_question(self):
        self.assertFalse(self.answer("upgrade")[0])
        self.A.run_trigger()
        self.assertFalse(self.answer("maybe")[0])
        self.assertTrue(self.answer("keep")[0])

    def test_a_near_match_to_the_same_film_asks_too(self):
        self.disc[2] = "Harry Potter and the Prisoner of Azkaban"
        os.rename(os.path.dirname(self.old), f"{self.lib}/Family/HARRY POTTER PRISONER OF AZKABAN")
        self.old = f"{self.lib}/Family/HARRY POTTER PRISONER OF AZKABAN/HARRY POTTER PRISONER OF AZKABAN (2004).mkv"
        os.rename(f"{self.lib}/Family/HARRY POTTER PRISONER OF AZKABAN/Prisoner of Azkaban (2004).mkv", self.old)
        fp = "PRISONER|Harry Potter and the Prisoner of Azkaban|1|8502|30000000000"
        self.A.run_trigger()
        e = read_json(self.i.state)[fp]
        self.assertEqual((e["result"], e["library_file"], e["exact"]), ("upgrade-question", self.old, False))
        self.assertIn("It matched “HARRY POTTER PRISONER OF AZKABAN (2004)”", e["text"])

    def test_an_upgrade_deferred_to_the_night_still_replaces_the_old_copy(self):
        # Review of the Dec 16 build, item 1: the deferred-recovery entry lost the answer, so the night run saved a
        # second copy next to the DVD.
        A = self.A
        A.CFG.add_section("recovery"); A.CFG.set("recovery", "slow_tiers_overnight", "true")
        night = [False]
        A.overnight_now = lambda: night[0]
        real = A.rip_with_recovery
        def rwr(d, t, rd, ml, lab, ctx):
            if not night[0]: return dict(status="deferred", file=None, tier=2, recovered=False, why="night")
            self.assertIn(t["id"], ctx["skip_tier2"])
            return real(d, t, rd, ml, lab, ctx)
        A.rip_with_recovery = rwr
        A.run_trigger(); self.answer("upgrade")
        A.run_trigger()
        e = self.entry()
        self.assertEqual(e["result"], "deferred-recovery"); self.assertEqual(e["upgrade"]["library_file"], self.old)
        self.assertEqual(read(self.old), "dvd")
        night[0] = True
        A.run_trigger()
        e = self.entry()
        self.assertEqual(e["result"], "upgraded"); self.assertEqual(read(self.old), "bluray")
        self.assertEqual(read(e["replaced"]["kept_at"]), "dvd")
        self.assertFalse(os.path.exists(f"{self.lib}/Prisoner of Azkaban"))          # no second copy
        self.assertEqual(self.titles().count("Upgrade this film?"), 1)

    def test_rip_again_after_a_failed_upgrade_copy_doesnt_ask_again(self):
        import autorip_settings as S
        self.A.run_trigger(); self.answer("upgrade")
        self.copy_result = "failed"
        self.A.run_trigger()
        self.assertEqual(self.entry()["result"], "copy-failed")
        with mock.patch.object(S, "state_file", lambda: self.i.state), mock.patch("subprocess.run"):
            self.assertTrue(S.requeue(self.FP))
        e = self.entry()
        self.assertEqual((e["result"], e["decision"]), ("upgrade-question", "upgrade"))
        self.copy_result = "ok"
        self.A.run_trigger()
        self.assertEqual(self.entry()["result"], "upgraded"); self.assertEqual(read(self.old), "bluray")
        self.assertEqual(self.titles().count("Upgrade this film?"), 1)

    def test_a_better_disc_of_the_sequel_is_not_an_upgrade_of_the_first_film(self):
        self.disc[2] = "The Godfather Part II"
        os.makedirs(f"{self.lib}/The Godfather (1972)"); write(f"{self.lib}/The Godfather (1972)/The Godfather (1972).mkv", "dvd")
        self.A.run_trigger()
        e = read_json(self.i.state)["PRISONER|The Godfather Part II|1|8502|30000000000"]
        self.assertEqual(e["result"], "ripped")
        self.assertEqual(read(f"{self.lib}/The Godfather (1972)/The Godfather (1972).mkv"), "dvd")
        self.assertNotIn("Upgrade this film?", self.titles())

    def test_episode_iv_of_a_film_in_the_library_by_series_name_needs_a_decision(self):
        self.disc[2] = "Star Wars Episode IV"
        os.makedirs(f"{self.lib}/Star Wars (1977)"); write(f"{self.lib}/Star Wars (1977)/Star Wars (1977).mkv", "dvd")
        for label in ("Star Wars Episode IV", "STAR_WARS_EPISODE_4", "Star Wars Episode V",
                      "Star Wars Episode V The Empire Strikes Back"):
            self.disc[2] = label; self.notes.clear()
            self.A.run_trigger()
            e = read_json(self.i.state)[f"PRISONER|{label}|1|8502|30000000000"]
            self.assertEqual(e["result"], "ambiguous", label)        # asked: neither ripped as a second copy nor upgraded
            self.assertEqual(self.titles(), ["Disc needs a decision"]); self.assertIn("Star Wars (1977)", self.notes[0][1])
            self.assertIn("Use the film's own title", self.notes[0][1])
            self.A.tray_emptied()
        self.assertEqual(self.rips, []); self.assertEqual(self.ejected, [])
        self.assertFalse(os.path.exists(f"{self.lib}/Star Wars Episode IV"))
        self.assertEqual(read(f"{self.lib}/Star Wars (1977)/Star Wars (1977).mkv"), "dvd")

    def test_a_numbered_label_waits_for_a_name(self):
        os.rename(os.path.dirname(self.old), f"{self.lib}/Family/HARRY POTTER PRISONER OF AZKABAN")
        self.disc[2] = "HARRYPOTTER3"
        self.A.run_trigger()
        e = read_json(self.i.state)["PRISONER|HARRYPOTTER3|1|8502|30000000000"]
        self.assertEqual(e["result"], "needs-name"); self.assertEqual(self.rips, []); self.assertEqual(self.ejected, [])
        self.assertIn("HARRY POTTER PRISONER OF AZKABAN", self.notes[-1][1])

    def test_sequel_disc_is_not_a_question_about_the_other_film(self):
        os.makedirs(f"{self.lib}/Harry Potter 2"); write(f"{self.lib}/Harry Potter 2/Harry Potter 2.mkv", "bd")
        self.disc[2] = "HARRYPOTTER3"
        self.A.run_trigger()
        fp = "PRISONER|HARRYPOTTER3|1|8502|30000000000"
        self.assertEqual(read_json(self.i.state)[fp]["result"], "ripped")
        self.assertTrue(os.path.exists(f"{self.lib}/Harrypotter3/Harrypotter3.mkv"))


if __name__ == "__main__":
    unittest.main()
