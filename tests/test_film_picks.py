"""2026-12-31: on a disc with several films, picking a title in Movie title only chose which film the next Disc name
was for. Nothing was logged, the pick lived only in the bridge's memory, and after the other film was left out
("Don't rip title 4") the one film left still waited for a name while the question said "2 different films".
Skipping also changed the option list, so a pick with the old option text was refused. Now a pick is kept with the
disc and logged; with one film left, picking it rips it under the disc's own name; the sensors say what's needed
next, and that changes with each answer."""
import json, os, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import read_json, write            # noqa: E402
from test_homeassistant import Base              # noqa: E402

FP = "Transformers_The_Movie_40th|The Transformers: The Movie (40th Anniversary Edition)|14|5100|47376181248"
NAME = "The Transformers: The Movie (40th Anniversary Edition)"
T1 = {"id": 1, "minutes": 85.0, "length": "1h 25m", "chapters": 13, "gb": 28.5, "segments": 1, "order_score": 0}
T4 = {"id": 4, "minutes": 79.8, "length": "1h 20m", "chapters": 6, "gb": 6.4, "segments": 1, "order_score": 0}


class Picks(Base):
    def waiting(self, cands, **extra):
        self.state({FP: dict({"result": "needs-films", "when": "2026-12-31T13:34:18", "candidates": cands, "name": NAME,
                              "reason": "2 different films on this disc", "titles_left": [1, 4], "titles_ripped": []},
                             **extra)})
        os.makedirs(self.A.pkg.config.STATE_DIR, exist_ok=True)
        write(os.path.join(self.A.pkg.config.STATE_DIR, "in-tray-seen.json"), json.dumps({"fp": FP, "sig": "x", "t": 1}))

    def overrides(self):
        return {o["key"]: o["value"] for o in self.S.read_overrides()}

    def go(self):
        p = mock.patch.object(self.S, "drive_status", lambda: "disc"); p.start(); self.addCleanup(p.stop)
        b, c = self.bridge(); b.drive = "disc"; b.publish_state(force=True)
        return b, c

    def state_msg(self, b, c):
        b.publish_state(force=True); return c.last("disc_autorip/test_node/state")

    def log(self):
        with open(self.A.pkg.config.LOG) as f: return f.read()

    def test_the_last_film_left_is_ripped_when_picked(self):
        self.waiting([T1], titles_skipped=[4])
        b, c = self.go()
        s = c.last("disc_autorip/test_node/state")
        self.assertEqual(s["waiting"], f"Name this film: {NAME}: Title 4 left out. 1 film left, title 1 (1h 25m). "
                                       "Pick it in Movie title to rip it as “The Transformers: The Movie”, or type its "
                                       "name (and year) in Disc name.")
        opts = c.last("homeassistant/select/test_node/movie_title/config")["options"]
        self.assertEqual(opts, ["none", "Rip title 1 as The Transformers: The Movie", "Don't rip title 1"])
        b.on_message("disc_autorip/test_node/set/title", opts[1].encode())
        e = read_json(self.i.state)[FP]
        self.assertEqual(e["result"], "films-next")
        self.assertEqual(self.overrides(), {"fp:" + FP: "FILMS: 1=The Transformers: The Movie"})
        self.assertEqual(c.last("disc_autorip/test_node/event/notification")["title"], "Film ripped now")
        self.assertIn("film title 1 picked for Transformers_The_Movie_40th", self.log())
        s = self.state_msg(b, c)
        self.assertEqual(s["waiting"], "none")
        self.assertNotEqual(s["status"], "waiting")
        self.assertEqual(s["next_step"], f"Nothing needed from you. {NAME}: its next film is ripped within a minute.")

    def test_a_pick_with_an_option_from_before_the_list_changed(self):
        """The Matrix, 8:20 PM: title 4 was left out, the options changed, and the old text was refused (HTTP 400)."""
        self.waiting([T1], titles_skipped=[4])
        b, c = self.go()
        b.on_message("disc_autorip/test_node/set/title", "Name title 1: 1h 25m, 13 chapters".encode())
        self.assertEqual(read_json(self.i.state)[FP]["result"], "films-next")

    def test_two_films_a_pick_is_kept_then_named(self):
        self.waiting([T1, T4])
        b, c = self.go()
        opts = c.last("homeassistant/select/test_node/movie_title/config")["options"]
        self.assertEqual([o[:20] for o in opts[1:3]], ["Name title 1: 1h 25m", "Name title 4: 1h 20m"])
        b.on_message("disc_autorip/test_node/set/title", opts[1].encode())
        self.assertEqual(read_json(self.i.state)[FP]["film_pick"], 1)
        self.assertIn("Title 1 (1h 25m) picked. Now type its name (and year) in Disc name.", self.state_msg(b, c)["waiting"])
        self.assertIn("film title 1 picked", self.log())
        b, c = self.go()                                           # the bridge restarts in between
        b.on_message("disc_autorip/test_node/set/name", b"The Transformers: The Movie (1986)")
        self.assertEqual(self.overrides(), {"fp:" + FP: "FILMS: 1=The Transformers: The Movie (1986)"})
        self.assertNotIn("film_pick", read_json(self.i.state)[FP])

    def test_two_films_a_name_without_a_pick_says_so(self):
        self.waiting([T1, T4])
        b, c = self.go()
        b.on_message("disc_autorip/test_node/set/name", b"The Transformers: The Movie (1986)")
        self.assertEqual(self.overrides(), {})
        n = c.last("disc_autorip/test_node/event/notification")
        self.assertEqual(n["title"], "Film not named"); self.assertIn("Pick which title", n["message"])

    def test_the_prefilled_name_names_the_last_film(self):
        self.waiting([T1], titles_skipped=[4])
        b, c = self.go()
        b.on_message("disc_autorip/test_node/set/name", NAME.encode())            # Disc name as it was shown
        self.assertEqual(read_json(self.i.state)[FP]["result"], "films-next")
        self.assertIn("1=The Transformers: The Movie", self.overrides()["fp:" + FP])

    def test_an_unchanged_name_on_another_disc_says_why_nothing_happened(self):
        self.state({"CARS|Cars|16|6980|1": {"result": "ambiguous", "when": "2026-12-31T13:00:00", "name": "Cars",
                                           "matches": ["Cars (2006)"]}})
        b, c = self.bridge()
        b.on_message("disc_autorip/test_node/set/name", b"Cars")
        self.assertEqual(self.overrides(), {})
        self.assertEqual(c.last("disc_autorip/test_node/event/notification")["title"], "Disc not named")

    def test_the_next_step_file_for_the_menu_bar(self):
        self.waiting([T1, T4])
        with mock.patch.object(self.S, "drive_status", lambda: "disc"):
            ns = self.S.write_next_step()
        j = read_json(os.path.join(self.A.pkg.config.STATE_DIR, "next-step.json"))
        self.assertEqual((j["state"], j["text"]), ("waiting", ns["text"]))
        self.assertIn("2 films to name", j["text"])


if __name__ == "__main__":
    unittest.main()
