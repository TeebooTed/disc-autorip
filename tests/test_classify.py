"""Movie or TV: film discs whose label says "Disc 1", "Vol. 1" or "Episode IV", and films with an introduction."""
import os, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_safety import Install                      # noqa: E402


def title(tid, minutes, segs=None, gb=None):
    segs = list(segs) if segs else []
    return {"id": tid, "secs": int(minutes * 60), "bytes": int((gb if gb is not None else minutes / 4) * 2**30),
            "chapters": 10, "file": f"{tid:05d}.mpls", "name": "", "segments": frozenset(segs), "seg_order": segs,
            "audio_langs": frozenset(), "video": {}}


def tl(*titles):
    return sorted(titles, key=lambda x: (x["secs"], x["bytes"]), reverse=True)


class Classify(unittest.TestCase):
    def setUp(self):
        self.i = Install(); self.d = self.i.A.pkg.detect
        self.addCleanup(self.i.cleanup)

    def kind(self, titles, label):
        k, main = self.d.classify(titles, self.d.label_tv(label))
        return k, (main["id"] if k == "movie" else sorted(t["id"] for t in main) if k == "tv" else None)

    def test_label_strength(self):
        lt = self.d.label_tv
        for s in ("FRIENDS_S2_D4", "FRIENDS SEASON 2", "INUYASHA_S1D3", "BEBOP SET 2"):
            self.assertEqual(lt(s), "strong", s)
        for s in ("BIG_HERO_6_DISC_1", "LADY TRAMP 2 DISC 1", "KILL_BILL_VOL_1", "STAR_WARS_EPISODE_IV", "BEBOP_VOL_2"):
            self.assertEqual(lt(s), "weak", s)
        for s in ("THE_MATRIX", "GREMLINS_2", "DVD_VIDEO"):
            self.assertEqual(lt(s), "", s)
        self.assertTrue(self.d.label_is_tv("BIG_HERO_6_DISC_1"))

    def test_lady_and_the_tramp_2_is_a_movie(self):
        # two 69-minute versions and a 16-minute extra
        titles = tl(title(1, 69.2, gb=5.1), title(2, 69.0, gb=5.0), title(3, 16))
        self.assertEqual(self.kind(titles, "LADY_TRAMP_2 DISC 1"), ("movie", 1))

    def test_big_hero_6_is_a_movie(self):
        titles = tl(title(1, 51), title(2, 15), title(3, 39))
        self.assertEqual(self.kind(titles, "BIG_HERO_6 Big Hero 6 - Disc 1"), ("movie", 1))

    def test_episode_iv_and_vol_1_are_movies(self):
        titles = tl(title(1, 121), title(2, 20), title(3, 18), title(4, 16))
        self.assertEqual(self.kind(titles, "STAR_WARS_EPISODE_IV"), ("movie", 1))
        self.assertEqual(self.kind(titles, "KILL_BILL_VOL_1"), ("movie", 1))

    def test_weak_label_with_episodes_is_still_tv(self):
        eps = [title(i, 44 + i * 0.3) for i in range(1, 5)]
        self.assertEqual(self.kind(tl(*eps), "THE_WIRE DISC 2"), ("tv", [1, 2, 3, 4]))
        # with a long featurette the label tips it to TV
        self.assertEqual(self.kind(tl(*eps, title(9, 70)), "THE_WIRE DISC 2"), ("tv", [1, 2, 3, 4]))
        # with a play-all title
        a, b, c = title(1, 22, [1]), title(2, 23, [2]), title(3, 45, [1, 2])
        self.assertEqual(self.kind(tl(a, b, c), "SHOW VOL 1"), ("tv", [1, 2]))
        d = title(4, 22.5, [3]); e = title(5, 67, [1, 2, 3])
        self.assertEqual(self.kind(tl(a, b, d, e), "SHOW VOL 1"), ("tv", [1, 2, 4]))

    def test_weak_label_without_a_feature_keeps_everything_as_tv(self):
        # two 40-minute bundles: no title is film length, so the label decides, as before
        titles = tl(title(1, 40), title(2, 38))
        self.assertEqual(self.kind(titles, "SHOW DISC 3"), ("tv", [1, 2]))

    def test_strong_label_unchanged(self):
        titles = tl(title(1, 69.2), title(2, 69.0), title(3, 16))
        self.assertEqual(self.kind(titles, "SHOW_S1_D1"), ("tv", [1, 2, 3]))

    def test_no_label_unchanged(self):
        titles = tl(title(1, 51), title(2, 15), title(3, 39))
        self.assertEqual(self.kind(titles, "BIG_HERO_6"), ("movie", 1))


class SeamlessBranching(unittest.TestCase):
    """Big Hero 6: titles 2-5 are the ~102-minute film (00800-00803.mpls, one per language title card); shorter
    playlists (51, 40, 15 minutes) reuse some of its segments. It was taken for a TV disc with four play-alls."""
    def setUp(self):
        self.i = Install(); self.d = self.i.A.pkg.detect
        self.addCleanup(self.i.cleanup)
        body = list(range(10, 40))                                    # the film's shared segments
        self.film = [title(2 + n, 102 + n * 0.05, [100 + n] + body, gb=30) for n in range(4)]
        for n, t in enumerate(self.film): t["file"] = f"0080{n}.mpls"
        self.parts = [title(6, 51, body[:15]), title(7, 40, body[15:27]), title(8, 15, body[27:])]

    def test_disc_is_a_movie_and_keeps_the_feature(self):
        titles = tl(*self.film, *self.parts)
        for label in ("BIG_HERO_6", "BIG_HERO_6 DISC 1", ""):
            k, main = self.d.classify(titles, self.d.label_tv(label))
            self.assertEqual(k, "movie", label)
            self.assertIn(main["id"], (2, 3, 4, 5)); self.assertGreater(main["secs"], 100 * 60)

    def test_unrelated_lengths_are_not_episodes(self):
        # even if a long title really does contain them, 51/40/15 minutes aren't a season's episodes
        titles = tl(title(1, 106, list(range(10, 40))), *self.parts)
        self.assertEqual(self.d.classify(titles, "")[0], "movie")

    def test_playall_needs_episodes_that_add_up(self):
        a, b, c = title(1, 22, [1]), title(2, 22, [2]), title(3, 22, [3])
        self.assertEqual(self.d.segment_playalls(tl(a, b, c, title(9, 66, [1, 2, 3]))), {9: [1, 2, 3]})
        self.assertEqual(self.d.segment_playalls(tl(a, b, c, title(9, 120, [1, 2, 3, 4]))), {})   # doesn't add up
        short = [title(i, 2, [i]) for i in (1, 2, 3)]                                          # clips, not episodes
        self.assertEqual(self.d.segment_playalls(tl(*short, title(9, 6, [1, 2, 3]))), {})
        # overlapping pieces aren't counted twice
        whole, half, third = title(11, 44, [1, 2]), title(12, 22, [1]), title(13, 22, [3])
        self.assertEqual(self.d.segment_playalls(tl(whole, half, title(9, 66, [1, 2]))), {})
        self.assertEqual(self.d.segment_playalls(tl(whole, half, third, title(9, 66, [1, 2, 3])))[9], [11, 13])

    def test_tv_season_with_a_playall_is_still_tv(self):
        eps = [title(i, 44 + i * 0.2, [i]) for i in range(1, 5)]
        titles = tl(*eps, title(9, 177, [1, 2, 3, 4]))
        self.assertEqual(self.d.classify(titles, "")[0], "tv")
        self.assertEqual(sorted(t["id"] for t in self.d.classify(titles, "")[1]), [1, 2, 3, 4])

    def test_movie_name_saved_for_the_disc_forces_a_movie(self):
        eps = [title(i, 44 + i * 0.2, [i]) for i in range(1, 5)]
        k, main = self.d.classify(tl(*eps), "strong", force_movie=True)
        self.assertEqual((k, main["id"]), ("movie", 4))
        self.assertEqual(self.d.classify([], "", force_movie=True), ("none", None))


class Introductions(unittest.TestCase):
    """A film plus a host's introduction is the same film: the plain one is ripped, and it isn't an edition."""
    def setUp(self):
        self.i = Install(); self.d = self.i.A.pkg.detect
        self.addCleanup(self.i.cleanup)

    def test_plain_version_preferred(self):
        film = title(1, 69, [10, 11, 12, 13])
        intro = title(2, 72, [5, 10, 11, 12, 13])        # introduction, then the film
        extra = title(3, 16, [20])
        k, main = self.d.classify(tl(film, intro, extra), "")
        self.assertEqual((k, main["id"]), ("movie", 1))
        self.assertEqual(self.d.editions(tl(film, intro, extra), main), [])

    def test_outro_too(self):
        film = title(1, 90, [10, 11, 12])
        both = title(2, 96, [5, 10, 11, 12, 6])
        self.assertEqual(self.d.classify(tl(film, both), "")[1]["id"], 1)

    def test_extended_cut_is_still_an_edition(self):
        theatrical = title(1, 120, [10, 11, 12, 13])
        extended = title(2, 135, [10, 11, 30, 12, 13])  # a scene added in the middle
        k, main = self.d.classify(tl(theatrical, extended), "")
        self.assertEqual(main["id"], 2)                  # the longest, as before
        self.assertEqual([t["id"] for t in self.d.editions(tl(theatrical, extended), main)], [1])

    def test_without_segment_maps_the_longest_is_kept(self):
        a, b = title(1, 69.0), title(2, 72.0)
        self.assertEqual(self.d.classify(tl(a, b), "")[1]["id"], 2)

    def test_a_much_longer_title_is_not_an_introduction(self):
        film = title(1, 50, [10, 11]); long = title(2, 120, [5, 10, 11, 6, 7, 8])
        self.assertEqual(self.d.classify(tl(film, long), "")[1]["id"], 2)


if __name__ == "__main__":
    unittest.main()
