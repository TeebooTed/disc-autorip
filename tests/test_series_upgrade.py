"""2026-12-31: The Lord of the Rings: The Two Towers (Blu-ray) matched the library folder "Lord of The Rings", which
held only The Fellowship of the Ring (2001).mp4 (DVD). It was taken for an upgrade: Fellowship was moved aside and
The Two Towers was written as "The Fellowship of the Ring (2001).mkv". A matched folder's files now count only
when they fit the film; the library copy's title tag and length are checked before an upgrade is offered; and a
new rip goes into an existing folder of the same name under a genre folder."""
import os, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import read_json, write            # noqa: E402
import test_upgrade                              # noqa: E402
DVD = test_upgrade.DVD

TOWERS = {1: "Blu-ray disc", 2: "The Lord of the Rings: The Two Towers"}
FELLOWSHIP = {1: "Blu-ray disc", 2: "The Lord of the Rings: The Fellowship of the Ring"}


class SeriesFolder(unittest.TestCase):
    tearDown = test_upgrade.Flow.tearDown

    def setUp(self):
        test_upgrade.Flow.setUp(self)
        os.remove(self.old)                                          # Flow's own library film
        self.series = f"{self.lib}/Action & Adventure/Lord of The Rings"
        self.fellowship = f"{self.series}/The Fellowship of the Ring (2001).mp4"
        os.makedirs(self.series); write(self.fellowship, "dvd")
        self.lib_quality = dict(DVD, secs=178 * 60.0, title_tag="")
        self.use("LOTR_THE_TWO_TOWERS", TOWERS, 179)

    def use(self, label, disc, minutes):
        self.disc = disc
        self.main = {"id": 0, "secs": minutes * 60, "bytes": 30000000000, "video": {"w": 1920, "h": 1080, "codec": "VC-1"}}
        self.A.parse_robot = lambda s: ([{"state": 2, "drive": "BD", "disc": label, "index": 0, "device": "/dev/disk9"}],
                                        self.disc, [])

    def only(self):
        st = read_json(self.i.state); self.assertEqual(len(st), 1)
        return list(st.items())[0]

    def test_the_two_towers_never_replaces_fellowship(self):
        self.A.run_trigger()
        fp, e = self.only()
        self.assertNotEqual(e["result"], "upgrade-question")
        self.assertEqual(e["result"], "ambiguous")                  # asks for a name instead
        self.assertEqual((read_json_text(self.fellowship), self.rips), ("dvd", []))
        # named for the disc: ripped into its own folder, Fellowship untouched
        self.A.load_overrides = lambda: {"fp:" + fp.lower(): "The Lord of the Rings - The Two Towers (2002)"}
        write(self.i.state, "{}")
        self.A.run_trigger()
        self.assertEqual(self.only()[1]["result"], "ripped")
        self.assertEqual(read_json_text(self.fellowship), "dvd")
        new = f"{self.lib}/The Lord of the Rings - The Two Towers (2002)/The Lord of the Rings - The Two Towers (2002).mkv"
        self.assertTrue(os.path.exists(new), os.listdir(self.lib))
        self.assertFalse(os.path.exists(f"{self.lib}/_autorip-review/replaced"))

    def test_the_fellowship_blu_ray_is_offered_the_upgrade(self):
        self.use("LOTR_FELLOWSHIP", FELLOWSHIP, 178)
        self.A.run_trigger()
        e = self.only()[1]
        self.assertEqual((e["result"], e["library_file"]), ("upgrade-question", self.fellowship))

    def test_a_library_copy_of_another_length_is_not_replaced(self):
        self.use("LOTR_FELLOWSHIP", FELLOWSHIP, 228)                # 3h 48m on the disc, 2h 58m in the library
        self.A.run_trigger()
        self.assertNotEqual(self.only()[1]["result"], "upgrade-question")

    def test_a_library_copy_tagged_as_another_film_is_not_replaced(self):
        self.use("LOTR_FELLOWSHIP", FELLOWSHIP, 178)
        self.lib_quality["title_tag"] = "THE LORD OF THE RINGS: THE TWO TOWERS"
        self.A.run_trigger()
        self.assertNotEqual(self.only()[1]["result"], "upgrade-question")
        self.assertEqual(read_json_text(self.fellowship), "dvd")

    def test_a_new_rip_goes_into_the_films_folder_under_a_genre_folder(self):
        folder = f"{self.lib}/Action & Adventure/The Lord of the Rings - The Fellowship of the Ring (2001)"
        os.remove(self.fellowship); os.makedirs(folder)              # Dale's fix: the folder renamed, now empty
        self.use("LOTR_FELLOWSHIP", FELLOWSHIP, 178)
        st = read_json(self.i.state) if os.path.exists(self.i.state) else {}
        self.A.load_overrides = lambda: {"lotr_fellowship": "The Lord of the Rings - The Fellowship of the Ring (2001)"}
        self.A.run_trigger()
        self.assertEqual(self.only()[1]["result"], "ripped", st)
        self.assertTrue(os.path.exists(f"{folder}/The Lord of the Rings - The Fellowship of the Ring (2001).mkv"))
        self.assertFalse(os.path.exists(f"{self.lib}/The Lord of the Rings - The Fellowship of the Ring (2001)"))


def read_json_text(p):
    with open(p) as f: return f.read()


if __name__ == "__main__":
    unittest.main()
