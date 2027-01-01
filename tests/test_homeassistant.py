"""Home Assistant over MQTT: the MQTT client, discovery, the state the bridge publishes, commands and phone
answers from Home Assistant, and events. The bridge's logic is tested against a fake client; the client and the
whole bridge are also tested against a real Mosquitto broker when one is installed."""
import importlib, json, os, shutil, subprocess, sys, threading, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import write                         # noqa: E402
from test_safety import Install                      # noqa: E402

MQTT_ON = "[mqtt]\nenabled = true\nhost = 127.0.0.1\nport = {port}\nnode_id = test_node\n"
FP = "HARRY_POTTER_AZKABAN|Harry Potter and the Prisoner of Azkaban|1234"
FP2 = "GREMLINS_2|Gremlins 2|99"


def read_json(p):
    with open(p) as f: return json.load(f)


def settings_module():
    """autorip_settings, re-read against the current test install (it keeps module-level paths)."""
    import autorip_settings as S
    return importlib.reload(S)


class FakeClient:
    """Records what the bridge publishes."""
    def __init__(self): self.sent, self.subs, self.on_message = [], [], None
    def publish(self, topic, payload, retain=False): self.sent.append((topic, payload, retain))
    def subscribe(self, *topics): self.subs.extend(topics)
    def last(self, topic):
        for t, p, _ in reversed(self.sent):
            if t == topic: return json.loads(p) if p.startswith(("{", "[")) else p
        return None
    def all(self, topic): return [json.loads(p) for t, p, _ in self.sent if t == topic]


class Base(unittest.TestCase):
    extra = MQTT_ON.format(port=1883)

    def setUp(self):
        self.i = Install(extra=self.extra); self.A = self.i.A
        self.ha = self.A.pkg.homeassistant
        self.S = settings_module()
        self.addCleanup(self.i.cleanup)
        # nothing in these tests may reach a real drive, keychain or launchd
        p = mock.patch.object(self.S, "drive_status", lambda: "empty"); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(self.S, "kick_job", lambda: None); p.start(); self.addCleanup(p.stop)

    def state(self, d):
        write(self.i.state, json.dumps(d))

    def bridge(self):
        s = self.ha.settings(); c = FakeClient()
        b = self.ha.Bridge(s, c); b.start()
        return b, c


class Discovery(Base):
    def test_one_device_with_every_entity(self):
        t = self.ha.Topics(self.ha.settings())
        d = self.ha.discovery(t)
        self.assertIn("homeassistant/sensor/test_node/status/config", d)
        self.assertIn("homeassistant/switch/test_node/enabled/config", d)
        self.assertIn("homeassistant/select/test_node/recovery_mode/config", d)
        self.assertIn("homeassistant/button/test_node/eject/config", d)
        self.assertIn("homeassistant/button/test_node/clear_staged_copies/config", d)
        self.assertIn("homeassistant/event/test_node/notification/config", d)
        ids = [c["unique_id"] for c in d.values()]
        self.assertEqual(len(ids), len(set(ids)))
        for c in d.values():
            self.assertEqual(c["device"]["identifiers"], ["test_node"])
            self.assertEqual(c["availability_topic"], "disc_autorip/test_node/availability")
            self.assertNotIn("object_id", c)
            json.dumps(c)
        sw = d["homeassistant/switch/test_node/enabled/config"]
        self.assertEqual(sw["command_topic"], "disc_autorip/test_node/set/enabled")
        ev = d["homeassistant/event/test_node/disc_finished/config"]
        self.assertIn("ripped", ev["event_types"]); self.assertIn("failed", ev["event_types"])

    def test_start_publishes_retained_discovery_and_online(self):
        b, c = self.bridge()
        retained = {t for t, _, r in c.sent if r}
        self.assertIn("homeassistant/sensor/test_node/progress/config", retained)
        self.assertEqual(c.last("disc_autorip/test_node/availability"), "online")
        self.assertEqual(set(c.subs), {"disc_autorip/test_node/set/+", "disc_autorip/action", "homeassistant/status"})
        self.assertTrue(self.ha.read_status()["connected"])

    def test_home_assistant_restart_resends_discovery(self):
        b, c = self.bridge(); n = len(c.sent)
        b.on_message("homeassistant/status", b"online")
        self.assertGreater(len(c.sent) - n, 15)
        b.on_message("homeassistant/status", b"offline")      # nothing to do when HA goes away

    def restart(self):
        self.ha._kept_node = None                      # a new process: only what's on disk is remembered

    def test_a_blank_node_id_is_made_once_and_kept(self):
        """2026-12-22: a router's DNS change turned the Mac's host name OfficeMini into
        Office-Mac-mini.local; with node_id blank, a new device appeared and all 26 entities of the old one
        showed Unavailable. The id is now made once and kept."""
        self.restart()
        with mock.patch("socket.gethostname", return_value="OfficeMini"):
            self.assertEqual(self.ha.node_id(""), "disc_autorip_officemini")
        with open(self.ha.NODE_FILE) as f: self.assertEqual(f.read().strip(), "disc_autorip_officemini")
        with mock.patch("socket.gethostname", return_value="Office-Mac-mini.local"):
            self.assertEqual(self.ha.node_id(""), "disc_autorip_officemini")        # same run
            self.restart()
            self.assertEqual(self.ha.node_id(""), "disc_autorip_officemini")        # after a restart
            self.assertEqual(self.ha.node_id("drive_2"), "drive_2")                      # set: that, not kept
        with open(self.ha.NODE_FILE) as f: self.assertEqual(f.read().strip(), "disc_autorip_officemini")

    def test_an_install_whose_host_name_already_changed_keeps_its_device(self):
        """Updated after the host name changed: the id the bridge last connected with, not the new host name."""
        self.restart()
        self.ha.write_status(connected=True, error="", node="disc_autorip_officemini", host="ha.local")
        with mock.patch("socket.gethostname", return_value="Office-Mac-mini.local"):
            self.assertEqual(self.ha.node_id(""), "disc_autorip_officemini")

    def test_the_id_holds_while_running_when_its_file_goes(self):
        self.restart()
        with mock.patch("socket.gethostname", return_value="first"):
            self.assertEqual(self.ha.node_id(""), "disc_autorip_first")
        os.remove(self.ha.NODE_FILE)
        with mock.patch("socket.gethostname", return_value="second"):
            self.assertEqual(self.ha.node_id(""), "disc_autorip_first")

    def test_the_bridge_uses_the_kept_id(self):
        self.restart()
        write(self.ha.NODE_FILE, "disc_autorip_officemini\n")
        cfg = self.A.pkg.config.CONFIG_FILE
        with open(cfg) as f: text = f.read()
        write(cfg, text.replace("node_id = test_node\n", "node_id =\n"))
        with mock.patch("socket.gethostname", return_value="Office-Mac-mini.local"):
            s = self.ha.settings()
        self.assertEqual(s["node_id"], "disc_autorip_officemini")
        c = FakeClient(); self.ha.Bridge(s, c).start()
        self.assertTrue(c.last("homeassistant/select/disc_autorip_officemini/movie_title/config"))

    def test_node_id_is_safe_for_topics(self):
        self.restart()
        self.assertEqual(self.ha.node_id("Matt's Mac-mini.local"), "matt_s_mac_mini_local")
        with mock.patch("socket.gethostname", return_value="Mac-Mini.local"):
            self.assertEqual(self.ha.node_id(""), "disc_autorip_mac_mini")


class State(Base):
    def test_idle_state(self):
        self.state({FP: {"result": "ripped", "when": "2026-12-01T10:00:00"}})
        b, c = self.bridge(); b.publish_state(force=True)
        s = c.last("disc_autorip/test_node/state")
        self.assertEqual(s["status"], "practice")           # the test install has dry_run = true
        self.assertEqual(s["enabled"], "ON"); self.assertEqual(s["ripping"], "OFF")
        self.assertEqual(s["mode"], "full"); self.assertEqual(s["drive"], "OFF")
        self.assertEqual(s["question"], "none"); self.assertEqual(s["needs_recovery"], 0)

    def test_ripping_state_has_progress(self):
        lock = self.i.hold_rip_lock(); self.addCleanup(lock.close)
        with mock.patch.object(self.S, "read_progress", lambda: {"disc": "GREMLINS_2", "stage": "Ripping title 1",
                                                                  "pct": 42.5, "eta_sec": 900, "tier": 2}):
            b, c = self.bridge(); b.publish_state(force=True)
        s = c.last("disc_autorip/test_node/state")
        self.assertEqual((s["status"], s["ripping"], s["pct"], s["eta"], s["tier"], s["disc"]),
                         ("ripping", "ON", 42.5, 900, 2, "GREMLINS_2"))

    def test_lists_go_to_attribute_topics(self):
        self.state({FP: {"result": "upgrade-question", "name": "Prisoner of Azkaban", "text": "Upgrade?",
                         "library_file": "/lib/a.mkv", "when": "2026-12-01T10:00:00"},
                    FP2: {"result": "needs-recovery", "when": "2026-12-02T10:00:00"},
                    "X|": {"result": "needs-name", "when": "2026-12-03T10:00:00"}})
        b, c = self.bridge(); b.publish_state(force=True)
        s = c.last("disc_autorip/test_node/state")
        self.assertEqual((s["question"], s["needs_recovery"], s["attention"]), ("Upgrade?", 1, 1))
        q = c.last("disc_autorip/test_node/attributes/questions")["questions"]
        self.assertEqual(q[0]["id"], self.ha.qid(FP)); self.assertEqual(q[0]["library_file"], "/lib/a.mkv")
        self.assertEqual(c.last("disc_autorip/test_node/attributes/needs_recovery")["discs"][0]["label"], "GREMLINS_2")

    def test_unchanged_state_is_not_sent_again(self):
        b, c = self.bridge(); b.publish_state(force=True); n = len(c.sent)
        b.publish_state(); self.assertEqual(len(c.sent), n)
        self.S.write_config({"recovery.mode": "quick"})
        b.publish_state(); self.assertEqual(c.last("disc_autorip/test_node/state")["mode"], "quick")


class Commands(Base):
    def cfg(self, key):
        return self.S.read_cfg()[key]

    def test_switches_and_select_change_the_settings(self):
        b, c = self.bridge()
        b.on_message("disc_autorip/test_node/set/enabled", b"OFF")
        self.assertEqual(self.cfg("general.enabled"), "false")
        b.on_message("disc_autorip/test_node/set/practice", b"OFF")
        self.assertEqual(self.cfg("general.dry_run"), "false")
        b.on_message("disc_autorip/test_node/set/mode", b"quick")
        self.assertEqual(self.cfg("recovery.mode"), "quick")
        b.on_message("disc_autorip/test_node/set/mode", b"turbo")      # not a choice: ignored, logged
        self.assertEqual(self.cfg("recovery.mode"), "quick")
        b.tick(); s = c.last("disc_autorip/test_node/state")
        self.assertEqual((s["enabled"], s["practice"], s["mode"], s["status"]), ("OFF", "OFF", "quick", "off"))

    def test_switch_works_while_other_settings_are_incomplete(self):
        # a library folder isn't set in the test install, which would fail a full validation
        b, _ = self.bridge()
        b.on_message("disc_autorip/test_node/set/enabled", b"OFF")
        self.assertEqual(self.cfg("general.enabled"), "false")

    def test_eject_runs_the_safe_eject(self):
        b, c = self.bridge()
        with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "Ejected.", "")) as run:
            b.on_message("disc_autorip/test_node/set/eject", b"PRESS")
        self.assertEqual(run.call_args[0][0][-1], "--eject")
        with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "A rip is running.")):
            b.on_message("disc_autorip/test_node/set/eject", b"PRESS")
        self.assertEqual(c.last("disc_autorip/test_node/event/notification")["message"], "A rip is running.")

    def test_clear_staged_copies_runs_the_safe_command(self):
        b, c = self.bridge()
        with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "Removed 1 file(s), 12 B.", "")) as run:
            b.on_message("disc_autorip/test_node/set/clear_staged_copies", b"PRESS")
            b.clearing.join(10)
        self.assertEqual(run.call_args[0][0][-1], "--clear-staged-copies")
        b.tick()
        ev = c.last("disc_autorip/test_node/event/notification")
        self.assertEqual((ev["title"], ev["message"]), ("Clear staged copies", "Removed 1 file(s), 12 B."))
        with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1, "The library is not reachable.", "")) as run:
            b.on_message("disc_autorip/test_node/set/clear_staged_copies", b"DRY")
            b.clearing.join(10)
        self.assertEqual(run.call_args[0][0][-2:], ["--clear-staged-copies", "--dry-run"])
        b.tick()
        self.assertEqual(c.last("disc_autorip/test_node/event/notification")["title"], "Staged copies not cleared")

    def test_clear_staged_copies_doesnt_hold_up_the_mqtt_loop(self):
        """Hashing can take minutes; the bridge must keep answering the broker's keepalive meanwhile."""
        b, c = self.bridge()
        gate = threading.Event()
        def slow(*a, **k):
            gate.wait(10); return subprocess.CompletedProcess([], 0, "Removed 0 file(s), 0 B.", "")
        with mock.patch("subprocess.run", side_effect=slow):
            t0 = time.monotonic()
            b.on_message("disc_autorip/test_node/set/clear_staged_copies", b"PRESS")
            self.assertLess(time.monotonic() - t0, 2)                 # returned at once
            self.assertTrue(b.clearing.is_alive())
            b.on_message("disc_autorip/test_node/set/clear_staged_copies", b"PRESS")   # a second press: refused
            gate.set(); b.clearing.join(10)
        b.tick()
        self.assertEqual(c.last("disc_autorip/test_node/event/notification")["title"], "Clear staged copies")

    def question(self):
        self.state({FP: {"result": "upgrade-question", "name": "Prisoner of Azkaban", "text": "Upgrade?",
                         "library_file": "/lib/a.mkv", "when": "2026-12-01T10:00:00"}})

    def test_upgrade_button_answers_the_open_question(self):
        self.question(); b, _ = self.bridge()
        b.on_message("disc_autorip/test_node/set/upgrade", b"PRESS")
        self.assertEqual(read_json(self.i.state)[FP]["decision"], "upgrade")

    def test_keep_button(self):
        self.question(); b, _ = self.bridge()
        b.on_message("disc_autorip/test_node/set/keep", b"PRESS")
        self.assertEqual(read_json(self.i.state)[FP]["decision"], "keep")

    def test_buttons_with_no_question_change_nothing(self):
        self.state({FP: {"result": "ripped"}}); b, _ = self.bridge()
        b.on_message("disc_autorip/test_node/set/upgrade", b"PRESS")
        self.assertEqual(read_json(self.i.state), {FP: {"result": "ripped"}})

    def test_answer_by_id(self):
        self.question(); b, _ = self.bridge()
        b.on_message("disc_autorip/test_node/set/answer", json.dumps({"id": self.ha.qid(FP), "choice": "keep"}).encode())
        self.assertEqual(read_json(self.i.state)[FP]["decision"], "keep")

    def test_requeue(self):
        self.state({FP2: {"result": "needs-recovery"}}); b, _ = self.bridge()
        b.on_message("disc_autorip/test_node/set/requeue", self.ha.qid(FP2).encode())
        self.assertNotIn(FP2, read_json(self.i.state))

    def test_phone_actions(self):
        self.question(); b, _ = self.bridge()
        b.on_message("disc_autorip/action", f"DAR_UPGRADE_{self.ha.qid(FP)}".encode())
        self.assertEqual(read_json(self.i.state)[FP]["decision"], "upgrade")

    def test_phone_rip_again(self):
        self.state({FP2: {"result": "needs-recovery"}}); b, _ = self.bridge()
        b.on_message("disc_autorip/action", f"DAR_RIPAGAIN_{self.ha.qid(FP2)}".encode())
        self.assertNotIn(FP2, read_json(self.i.state))

    def test_other_actions_are_ignored(self):
        self.question(); b, _ = self.bridge(); before = read_json(self.i.state)
        for a in (b"TURN_ON_LIGHTS", b"DAR_UPGRADE_000000000000", b"DAR_DELETE_" + self.ha.qid(FP).encode(),
                  b"DAR_UPGRADE_" + self.ha.qid(FP).encode() + b"; rm -rf /"):
            b.on_message("disc_autorip/action", a)
        self.assertEqual(read_json(self.i.state), before)



CANDS = [{"id": 11, "minutes": 116.3, "length": "1h 56m", "order_score": 0, "playlist": "00800.mpls", "chapters": 24,
          "gb": 31.2, "segments": 40, "audio": ["English", "French"]},
         {"id": 14, "minutes": 116.3, "length": "1h 56m", "order_score": 0, "playlist": "00801.mpls", "chapters": 24,
          "gb": 31.2, "segments": 40, "audio": ["English"]},
         {"id": 12, "minutes": 116.4, "length": "1h 56m", "order_score": 3, "playlist": "00802.mpls", "chapters": 24,
          "gb": 31.3, "segments": 40, "audio": ["English"]}]
CARS = "CARS|Cars|16|6980|187000000000"


class Waiting(Base):
    """A disc that waits for a title or a name: shown in Home Assistant, and answered from it (Dale, rc2: CARS)."""
    def needs_title(self, in_tray=True):
        self.state({CARS: {"result": "needs-title", "when": "2026-12-18T23:30:00", "candidates": CANDS, "name": "Cars",
                           "reason": "3 titles look like the movie"},
                    FP2: {"result": "ripped", "when": "2026-12-01T10:00:00"}})
        if in_tray:
            os.makedirs(self.A.pkg.config.STATE_DIR, exist_ok=True)
            write(os.path.join(self.A.pkg.config.STATE_DIR, "in-tray-seen.json"), json.dumps({"fp": CARS, "sig": "x", "t": 1}))

    def test_waiting_sensor_and_title_choices(self):
        self.needs_title()
        with mock.patch.object(self.S, "drive_status", lambda: "disc"):
            b, c = self.bridge(); b.publish_state(force=True)
        s = c.last("disc_autorip/test_node/state")
        self.assertEqual(s["waiting"], "Which title is the movie? Cars: 3 titles look like the movie. Pick the movie's "
                                       "title in Movie title (the one that plays in order is usually right).")
        self.assertEqual((s["status"], s["next_step"]), ("waiting", s["waiting"]))
        self.assertEqual((s["title_pick"], s["name_guess"]), ("none", "Cars"))
        w = c.last("disc_autorip/test_node/attributes/waiting")
        self.assertTrue(w["in_drive"]); self.assertEqual(w["id"], self.ha.qid(CARS))
        self.assertEqual(w["candidates"][0]["text"], "Title 11: 1h 56m, 00800.mpls, English, French, plays in order")
        self.assertEqual(w["candidates"][2]["text"], "Title 12: 1h 56m, 00802.mpls, English, jumps back 3×")
        sel = c.last("homeassistant/select/test_node/movie_title/config")
        self.assertEqual(sel["options"], ["none"] + [x["text"] for x in w["candidates"]])
        self.assertEqual(sel["command_topic"], "disc_autorip/test_node/set/title")
        txt = c.last("homeassistant/text/test_node/disc_name/config")
        self.assertEqual(txt["command_topic"], "disc_autorip/test_node/set/name")

    def test_title_options_follow_the_waiting_disc(self):
        b, c = self.bridge(); b.publish_state(force=True)
        self.assertEqual(c.last("homeassistant/select/test_node/movie_title/config")["options"], ["none"])
        self.assertEqual(c.last("disc_autorip/test_node/state")["waiting"], "none")
        self.needs_title(); b.publish_state()
        self.assertEqual(len(c.last("homeassistant/select/test_node/movie_title/config")["options"]), 4)
        self.state({}); b.publish_state()
        self.assertEqual(c.last("homeassistant/select/test_node/movie_title/config")["options"], ["none"])

    def overrides(self):
        return {o["key"]: o["value"] for o in self.S.read_overrides()}

    def test_picking_a_title_saves_it_for_this_disc_and_reads_it_again(self):
        self.needs_title(); b, c = self.bridge(); b.publish_state(force=True)
        opt = c.last("homeassistant/select/test_node/movie_title/config")["options"][2]
        b.on_message("disc_autorip/test_node/set/title", opt.encode())
        self.assertEqual(self.overrides(), {"fp:" + CARS: "Cars | title=14"})
        self.assertNotIn(CARS, read_json(self.i.state))                 # read again at the next poll
        b.on_message("disc_autorip/test_node/set/title", b"none")         # HA showing the select's reset: nothing

    def test_naming_a_disc_keeps_the_picked_title(self):
        self.needs_title(); b, _ = self.bridge()
        b.on_message("disc_autorip/test_node/set/title", b"Title 12: 1h 56m, 00802.mpls, English, jumps back 3\xc3\x97")
        self.assertEqual(self.overrides(), {"fp:" + CARS: "Cars | title=12"})
        self.needs_title()                                               # asked again (say the rip failed)
        b.on_message("disc_autorip/test_node/set/name", "Cars (2006)".encode())
        self.assertEqual(self.overrides(), {"fp:" + CARS: "Cars (2006) | title=12"})

    def test_a_name_for_a_disc_without_one(self):
        self.state({"DVD_VIDEO|": {"result": "no-name", "when": "2026-12-18T23:30:00", "reason": "no title on the disc"}})
        b, c = self.bridge(); b.publish_state(force=True)
        self.assertEqual(c.last("disc_autorip/test_node/state")["waiting"], "Needs a name DVD_VIDEO (no title on the disc): type the film's name (and year, like Cars (2006)) in Disc name.")
        self.assertEqual(c.last("homeassistant/select/test_node/movie_title/config")["options"], ["none"])
        b.on_message("disc_autorip/test_node/set/name", b"The Iron Giant (1999)")
        self.assertEqual(self.overrides(), {"fp:DVD_VIDEO|": "The Iron Giant (1999)"})
        b.on_message("disc_autorip/test_node/set/name", b"bad | name")   # refused, nothing saved
        self.assertEqual(self.overrides(), {"fp:DVD_VIDEO|": "The Iron Giant (1999)"})

    GROOVE = "EMPERORS AND KRONKS NEW GROOVE|The Emperor's New Groove / Kronk's New Groove|4|4703|44"
    FILM_CANDS = [{"id": 0, "minutes": 78.4, "length": "1h 18m", "playlist": "00800.mpls", "chapters": 28, "gb": 22.9,
                   "segments": 1, "order_score": 0, "audio": ["English", "French"]},
                  {"id": 1, "minutes": 74.9, "length": "1h 15m", "playlist": "00801.mpls", "chapters": 20, "gb": 22.0,
                   "segments": 1, "order_score": 0, "audio": ["English", "French"]}]

    def needs_films(self, cands=None):
        self.state({self.GROOVE: {"result": "needs-films", "when": "2026-12-21T20:00:00", "candidates": cands or self.FILM_CANDS,
                                  "name": "The Emperor's New Groove / Kronk's New Groove",
                                  "reason": "2 different films on this disc", "titles_left": [0, 1], "titles_ripped": []}})

    def test_a_double_feature_is_named_film_by_film(self):
        """Pick a film in Movie title, type its name in Disc name: saved for that title, and the disc goes on."""
        self.needs_films(); b, c = self.bridge(); b.publish_state(force=True)
        s = c.last("disc_autorip/test_node/state")
        self.assertEqual(s["waiting"], "Which films are on this disc? The Emperor's New Groove / Kronk's New Groove: 2 "
                                       "films to name: title 0 (1h 18m), title 1 (1h 15m). Pick one in Movie title, then "
                                       "type its name (and year) in Disc name. Or pick Don't rip title N.")
        opts = c.last("homeassistant/select/test_node/movie_title/config")["options"]
        self.assertEqual(opts[3:], ["Don't rip title 0", "Don't rip title 1"])
        self.assertTrue(opts[2].startswith("Name title 1: 1h 15m"))
        self.assertIn("Pick one in Movie title", c.last("disc_autorip/test_node/attributes/waiting")["how"])
        b.on_message("disc_autorip/test_node/set/title", opts[2].encode())          # title 1
        self.assertEqual(c.last("disc_autorip/test_node/event/notification")["title"], "Name this film")
        self.assertEqual(read_json(self.i.state)[self.GROOVE]["film_pick"], 1)     # kept with the disc
        b.publish_state(force=True)
        self.assertIn("Title 1 (1h 15m) picked. Now type its name (and year) in Disc name.",
                      c.last("disc_autorip/test_node/state")["waiting"])
        b, c = self.bridge()                                                    # the bridge restarted: still picked
        b.on_message("disc_autorip/test_node/set/name", b"Kronk's New Groove (2005)")
        self.assertEqual(self.overrides(), {"fp:" + self.GROOVE: "FILMS: 1=Kronk's New Groove (2005)"})
        self.assertEqual(read_json(self.i.state)[self.GROOVE]["result"], "films-next")
        self.needs_films(self.FILM_CANDS[:1])                                   # asked again for the other one
        b.on_message("disc_autorip/test_node/set/name", b"The Emperor's New Groove (2000)")   # nothing picked: the first
        self.assertEqual(self.overrides(), {"fp:" + self.GROOVE: "FILMS: 0=The Emperor's New Groove (2000) | "
                                                                 "1=Kronk's New Groove (2005)"})

    def test_a_film_can_be_left_out(self):
        self.needs_films(); b, _ = self.bridge()
        b.on_message("disc_autorip/test_node/set/title", b"Don't rip title 1")
        e = read_json(self.i.state)[self.GROOVE]
        self.assertEqual((e["result"], e["titles_skipped"]), ("films-next", [1]))
        self.assertEqual(self.overrides(), {})

    def test_an_rc2_record_without_a_name_uses_the_discs_own(self):
        # Dale, 0007 review: rc2 kept no "name" in a needs-title record, so every Rip title answer said "Give the
        # disc a name first".
        self.state({CARS: {"result": "needs-title", "when": "2026-12-18T23:30:00",
                           "candidates": [{"id": c["id"], "minutes": c["minutes"], "order_score": c["order_score"]}
                                          for c in CANDS]}})
        b, c = self.bridge(); b.publish_state(force=True)
        self.assertEqual(c.last("disc_autorip/test_node/state")["name_guess"], "Cars")
        b.on_message("disc_autorip/action", f"DAR_TITLE_{self.ha.qid(CARS)}_14".encode())
        self.assertEqual(self.overrides(), {"fp:" + CARS: "Cars | title=14"})
        self.state({"MY_FILM||3|6000|1": {"result": "needs-title", "when": "2026-12-18T23:30:00",
                                          "candidates": [{"id": 1, "minutes": 100, "order_score": 0}]}})
        self.assertEqual(self.S.answer_disc("MY_FILM||3|6000|1", title_number=1)[0], True)   # the label, then
        self.assertEqual(self.overrides()["fp:MY_FILM||3|6000|1"], "My Film | title=1")
        self.state({"DVD_VIDEO||3|6000|1": {"result": "needs-title", "when": "2026-12-18T23:30:00",
                                            "candidates": [{"id": 1, "minutes": 100, "order_score": 0}]}})
        ok, msg = self.S.answer_disc("DVD_VIDEO||3|6000|1", title_number=1)               # nothing to go on: ask
        self.assertFalse(ok); self.assertIn("name", msg)

    def test_a_tv_disc_is_never_named_as_a_movie(self):
        # Dale, 0007 review: with unnamed_tv = ask, a TV disc's needs-name went through the movie naming.
        fp = "INUYASHA_S1_D3|Inuyasha|7|1400|1"
        for rec in ({"result": "needs-name", "when": "2026-12-18T23:30:00", "kind": "tv", "reason": "7 episodes"},
                    {"result": "needs-name", "when": "2026-12-18T23:30:00"}):          # as rc2 recorded it
            self.state({fp: rec})
            b, c = self.bridge(); b.publish_state(force=True)
            self.assertTrue(c.last("disc_autorip/test_node/state")["waiting"].startswith("Which show is it?"))
            w = c.last("disc_autorip/test_node/attributes/waiting")
            self.assertEqual(w["kind"], "tv"); self.assertIn("settings screen", w["how"])
            b.on_message("disc_autorip/test_node/set/name", b"Inuyasha")
            ok, msg = self.S.answer_disc(fp, name="Inuyasha")
            self.assertFalse(ok); self.assertIn("TV disc", msg)
            self.assertEqual(self.overrides(), {}); self.assertIn(fp, read_json(self.i.state))
            self.assertEqual(c.last("disc_autorip/test_node/event/notification")["title"], "Disc not named")
        # a movie needs-name (a numbered film of a series) is still a movie, in rc2's records too
        self.state({"HARRYPOTTER3||1|8000|1": {"result": "needs-name", "when": "2026-12-18T23:30:00",
                                               "series": ["Harry Potter 2"]}})
        self.assertTrue(self.S.answer_disc("HARRYPOTTER3||1|8000|1", name="Harry Potter and the Prisoner of Azkaban (2004)")[0])

    def test_a_title_from_the_phone(self):
        self.needs_title(); b, _ = self.bridge()
        b.on_message("disc_autorip/action", f"DAR_TITLE_{self.ha.qid(CARS)}_11".encode())
        self.assertEqual(self.overrides(), {"fp:" + CARS: "Cars | title=11"})
        self.needs_title()
        for bad in (f"DAR_TITLE_{self.ha.qid(CARS)}_99", f"DAR_TITLE_{self.ha.qid(CARS)}", f"DAR_KEEP_{self.ha.qid(CARS)}_11"):
            b.on_message("disc_autorip/action", bad.encode())
        self.assertEqual(self.overrides(), {"fp:" + CARS: "Cars | title=11"})
        self.assertIn(CARS, read_json(self.i.state))                    # title 99 isn't on the disc

    def test_the_question_has_title_buttons(self):
        self.needs_title(); b, c = self.bridge()
        b.notification_event("Which title is the movie?", "Cars: ...", ["name"], CARS, False)
        e = c.last("disc_autorip/test_node/event/notification")
        q = self.ha.qid(CARS)
        self.assertEqual(e["actions"], [{"action": f"DAR_TITLE_{q}_11", "title": "Rip title 11 (1h 56m)"},
                                        {"action": f"DAR_TITLE_{q}_14", "title": "Rip title 14 (1h 56m)"}])
        self.assertEqual((e["event_type"], e["url"]), ("attention", ""))     # no add-on page outside the add-on

    def test_the_add_on_page_is_opened_on_tap(self):
        b, c = self.bridge()
        with mock.patch.object(self.ha, "_addon", lambda: True), \
             mock.patch.object(self.A.pkg.addon, "supervisor", lambda p: {"slug": "a0d7b954_disc_autorip", "ingress": True}):
            b.notification_event("t", "m", [], "", False)
        self.assertEqual(c.last("disc_autorip/test_node/event/notification")["url"], "/hassio/ingress/a0d7b954_disc_autorip")

class Events(Base):
    extra = MQTT_ON.format(port=1883) + "[notify]\nenabled = true\nlocal_chime = false\n"

    def test_notifications_become_events_with_phone_actions(self):
        del self.A.notify                                          # the real notify(), not the test install's stub
        with mock.patch.object(self.A.pkg.config, "DRY", False), \
             mock.patch.object(self.A.pkg.notify, "app_alive", lambda: False), \
             mock.patch.object(self.A.pkg.notify, "macos_notification", lambda *a: None), \
             mock.patch("subprocess.run"):
            self.A.pkg.notify.notify("Upgrade this film?", "Upgrade?", chime=False, actions=["upgrade", "keep"],
                                     context={"fp": FP})
        b, c = self.bridge(); b.tick()
        e = c.last("disc_autorip/test_node/event/notification")
        q = self.ha.qid(FP)
        self.assertEqual(e["event_type"], "question")
        self.assertEqual(e["actions"], [{"action": f"DAR_UPGRADE_{q}", "title": "Upgrade"},
                                        {"action": f"DAR_KEEP_{q}", "title": "Keep library copy"}])
        self.assertTrue(e["quiet"]); self.assertEqual(e["tag"], f"disc-autorip-{q}")
        self.assertEqual(os.listdir(self.ha.OUTBOX), [])          # sent once
        b.tick(); self.assertEqual(len(c.all("disc_autorip/test_node/event/notification")), 1)

    def test_no_events_when_mqtt_notifications_are_off(self):
        self.S.write_config({"mqtt.notifications": "false"})
        self.ha.queue_notification("t", "m")
        self.assertFalse(os.path.exists(self.ha.OUTBOX) and os.listdir(self.ha.OUTBOX))
        self.S.write_config({"mqtt.notifications": "true"})
        self.ha.queue_notification("t", "m")
        self.assertEqual(len(os.listdir(self.ha.OUTBOX)), 1)
        self.S.write_config({"mqtt.enabled": "false"})
        shutil.rmtree(self.ha.OUTBOX); self.ha.queue_notification("t", "m")
        self.assertFalse(os.path.exists(self.ha.OUTBOX) and os.listdir(self.ha.OUTBOX))

    def test_old_notifications_are_dropped(self):
        os.makedirs(self.ha.OUTBOX)
        write(os.path.join(self.ha.OUTBOX, "1.json"), json.dumps({"title": "t", "message": "m", "time": time.time() - 90000}))
        b, c = self.bridge(); b.tick()
        self.assertIsNone(c.last("disc_autorip/test_node/event/notification"))
        self.assertEqual(os.listdir(self.ha.OUTBOX), [])

    def test_finished_discs_become_events_but_not_old_ones(self):
        h = self.A.pkg.history
        h.start(); h.write("OLD|", "OLD", "Old", "movie", "ripped")
        b, c = self.bridge()
        h.start(); h.file("/lib/Gremlins 2.mkv"); h.write(FP2, "GREMLINS_2", "Gremlins 2", "movie", "ripped")
        h.start(); h.write(FP, "HP3", "Azkaban", "movie", "needs-recovery")
        b.tick()
        ev = c.all("disc_autorip/test_node/event/finished")
        self.assertEqual([(e["event_type"], e["name"]) for e in ev], [("ripped", "Gremlins 2"), ("needs_recovery", "Azkaban")])
        self.assertEqual(ev[0]["files"], ["/lib/Gremlins 2.mkv"])
        b.tick(); self.assertEqual(len(c.all("disc_autorip/test_node/event/finished")), 2)
        self.assertEqual(c.last("disc_autorip/test_node/state")["last_result"], "needs-recovery")

    def test_finished_types(self):
        f = self.ha.finished_type
        self.assertEqual([f(r) for r in ("ripped", "tv-review", "upgrade-question", "deferred-recovery", "present", "error")],
                         ["ripped", "partial", "needs_attention", "deferred", "skipped", "failed"])


class Starting(Base):
    def test_trigger_starts_the_bridge_once(self):
        # Linux, or a Mac app install: started straight from Python (a Mac with the network helper: test_network_helper)
        p = mock.patch.object(self.A.pkg.setup, "network_helper", lambda: False); p.start(); self.addCleanup(p.stop)
        with mock.patch("subprocess.Popen") as po:
            self.assertTrue(self.ha.start_bridge())
        self.assertEqual(po.call_args[0][0][-1], "--mqtt")
        with open(self.ha.LOCK, "a") as f:
            import fcntl; fcntl.flock(f, fcntl.LOCK_EX)
            with mock.patch("subprocess.Popen") as po:
                self.assertFalse(self.ha.start_bridge())
            po.assert_not_called()

    def check(self):
        with mock.patch.object(self.A.pkg.setup, "subprocess", mock.MagicMock()):
            items = self.A.pkg.setup.check_items()
        return next(i for i in items if i["id"] == "mqtt")

    def test_setup_check_reports_the_connection(self):
        self.ha.write_status(connected=False, error="wrong user name or password")
        c = self.check(); self.assertNotEqual(c["status"], "ok"); self.assertIn("password", c["detail"])
        self.ha.write_status(connected=True, error="")
        self.assertNotEqual(self.check()["status"], "ok")          # connected, but the bridge isn't running now
        with open(self.ha.LOCK, "a") as f:
            import fcntl; fcntl.flock(f, fcntl.LOCK_EX)
            self.assertEqual(self.check()["status"], "ok")


class Off(Base):
    extra = ""

    def test_nothing_happens_when_mqtt_is_off(self):
        with mock.patch("subprocess.Popen") as po:
            self.assertFalse(self.ha.start_bridge())
        po.assert_not_called()
        self.ha.queue_notification("t", "m")
        self.assertFalse(os.path.exists(self.ha.OUTBOX))
        self.assertEqual(self.ha.run(max_seconds=1), 0)
        self.assertNotIn("Home Assistant (MQTT)", json.dumps(self.A.pkg.setup.check_items()))

    def test_settings_need_a_broker_address(self):
        clean, errs = self.S.validate({"mqtt.enabled": True, "mqtt.host": ""})
        self.assertIn("mqtt.host", errs)
        clean, errs = self.S.validate({"mqtt.host": "bad host;"})
        self.assertIn("mqtt.host", errs)


class Extras(Base):
    """The update entity (not in the add-on), the MakeMKV key sensor, and a notification's kind."""
    def test_update_entity_from_the_daily_check(self):
        t = self.ha.Topics(self.ha.settings())
        d = self.ha.discovery(t)
        up = d["homeassistant/update/test_node/update/config"]
        self.assertIsNone(up["name"]); self.assertNotIn("command_topic", up)       # shown, installed by hand
        self.assertEqual(up["state_topic"], "disc_autorip/test_node/attributes/update")
        A = self.A.pkg
        self.assertEqual(self.ha.update_payload()["latest_version"], A.config.__version__)   # never checked yet
        A.config.save_json_atomic(A.updates.CACHE, {"t": 0, "repo": "TeebooTed/disc-autorip",
                                                    "release": {"tag": "v9.0.0", "url": "https://example.invalid/r"}})
        b, c = self.bridge(); b.publish_state(force=True)
        u = c.last("disc_autorip/test_node/attributes/update")
        self.assertEqual((u["installed_version"], u["latest_version"], u["release_url"]),
                         (A.config.__version__, "9.0.0", "https://example.invalid/r"))
        self.assertIn("release_summary", u)
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("the bridge never goes online")):
            self.ha.update_payload()
        with mock.patch.object(A.addon, "ADDON", True):                         # Home Assistant lists those itself
            self.assertNotIn("homeassistant/update/test_node/update/config", self.ha.discovery(t))
            self.assertNotIn("update", self.ha.snapshot()[1])

    def test_makemkv_key_sensor(self):
        A = self.A.pkg
        A.config.save_json_atomic(A.mkvkey.STATE, {"status": "expiring", "expires": "31 January 2027", "checked": 5})
        b, c = self.bridge(); b.publish_state(force=True)
        self.assertEqual(c.last("disc_autorip/test_node/state")["key"], "expiring")
        self.assertEqual(c.last("disc_autorip/test_node/attributes/key")["expires"], "31 January 2027")
        cfg = self.ha.discovery(self.ha.Topics(self.ha.settings()))["homeassistant/sensor/test_node/makemkv_key/config"]
        self.assertIn("expiring", cfg["options"]); self.assertEqual(cfg["entity_category"], "diagnostic")

    def test_a_notification_can_say_it_needs_attention(self):
        self.ha.queue_notification("MakeMKV key expires soon", "...", kind="attention")
        self.ha.queue_notification("Disc finished", "...")
        b, c = self.bridge(); b.tick()
        kinds = [e["event_type"] for e in c.all("disc_autorip/test_node/event/notification")]
        self.assertEqual(sorted(kinds), ["attention", "info"])


class DashboardCard(Base):
    """Every entity the sample card names is one the device has, under the id Home Assistant gives it."""
    def test_entities_exist(self):
        try: import yaml
        except ImportError: self.skipTest("PyYAML is not installed")
        import re
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "..", "packaging", "home-assistant", "dashboard_card.yaml")) as f:
            text = f.read()
        yaml.safe_load(text)
        slug = lambda name: re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
        known = {f"{comp}.disc_autorip_{slug(cfg['name'])}" for comp, _o, cfg in self.ha.entities(self.ha.Topics(self.ha.settings()))
                 if cfg.get("name")}
        used = set(re.findall(r"\b(?:sensor|binary_sensor|switch|select|button|event)\.disc_autorip_[a-z0-9_]+", text))
        self.assertTrue(used)
        self.assertEqual(used - known, set())


class Packets(unittest.TestCase):
    def setUp(self):
        from disc_autorip import mqtt
        self.m = mqtt

    def test_remaining_length(self):
        self.assertEqual(self.m._remaining(0), b"\x00")
        self.assertEqual(self.m._remaining(127), b"\x7f")
        self.assertEqual(self.m._remaining(128), b"\x80\x01")
        self.assertEqual(self.m._remaining(16383), b"\xff\x7f")
        self.assertEqual(self.m._remaining(2097152), b"\x80\x80\x80\x01")

    def test_connect_packet(self):
        p = self.m.connect_packet("id", 60, "u", "p", ("a/b", "offline", True))
        self.assertEqual(p[0], 0x10)
        self.assertEqual(p[2:10], b"\x00\x04MQTT\x04\xe6")    # user, password, will retain, will, clean session

    def test_topic_matches(self):
        tm = self.m.topic_matches
        self.assertTrue(tm("a/+/c", "a/b/c")); self.assertTrue(tm("a/#", "a/b/c")); self.assertTrue(tm("a/b", "a/b"))
        self.assertFalse(tm("a/+", "a/b/c")); self.assertFalse(tm("a/b/c", "a/b"))



class KeepaliveWhilePublishing(unittest.TestCase):
    """Dale, rc2: during a rip the bridge publishes QoS 0 progress every few seconds. A QoS 0 publish gets no reply,
    so the client never pinged (it had just sent something) and closed a healthy connection after 1.5 keepalives,
    every 90 seconds. A broker that answers only pings must keep the connection up however much is published."""
    def broker(self):
        import socket
        srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1); self.addCleanup(srv.close)
        self.pings = 0
        def serve():
            conn, _ = srv.accept()
            with conn:
                buf = b""
                def packet():
                    nonlocal buf
                    while True:
                        if len(buf) >= 2:
                            n, mult, i = 0, 1, 1
                            while i < len(buf):
                                b = buf[i]; n += (b & 127) * mult; mult *= 128; i += 1
                                if not b & 128: break
                            else: i = None
                            if i and len(buf) >= i + n:
                                p, buf = buf[:i + n], buf[i + n:]; return p
                        d = conn.recv(4096)
                        if not d: return None
                        buf += d
                first = packet()
                if not first or first[0] >> 4 != 1: return
                conn.sendall(bytes([0x20, 2, 0, 0]))                    # CONNACK
                while True:
                    p = packet()
                    if p is None or p[0] >> 4 == 14: return             # closed, or DISCONNECT
                    if p[0] >> 4 == 12: self.pings += 1; conn.sendall(bytes([0xD0, 0]))   # PINGREQ -> PINGRESP
        threading.Thread(target=serve, daemon=True).start()
        return srv.getsockname()[1]

    def test_steady_qos0_publishing_doesnt_drop_the_connection(self):
        from disc_autorip import mqtt
        c = mqtt.Client("127.0.0.1", self.broker(), "k", keepalive=2, timeout=5).connect()
        end = time.monotonic() + 2 * 1.5 * 2                           # twice the point where it used to drop
        while time.monotonic() < end:
            c.publish("disc_autorip/test_node/state", '{"pct": 42}')
            c.loop(0.2)                                                 # raised "the broker stopped answering"
        c.disconnect()
        self.assertGreaterEqual(self.pings, 2)

class Blueprint(unittest.TestCase):
    """The phone blueprint matches what the bridge sends: the action ids it forwards, the topic, the attributes."""
    def setUp(self):
        try: import yaml
        except ImportError: raise unittest.SkipTest("PyYAML is not installed")
        class Loader(yaml.SafeLoader): pass
        Loader.add_constructor("!input", lambda loader, node: ("input", loader.construct_scalar(node)))
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "..", "packaging", "home-assistant", "disc_autorip_notifications.yaml")) as f:
            self.text = f.read()
        self.bp = yaml.load(self.text, Loader=Loader)

    def test_shape(self):
        bp = self.bp
        self.assertEqual(bp["blueprint"]["domain"], "automation")
        self.assertEqual(set(bp["blueprint"]["input"]), {"notification_entity", "notify_service", "action_topic", "kinds",
                                                         "open_on_tap"})
        opts = [o["value"] for o in bp["blueprint"]["input"]["kinds"]["selector"]["select"]["options"]]
        self.assertEqual(opts, self.m.NOTIFY_TYPES if hasattr(self, "m") else ["info", "attention", "question"])
        self.assertEqual(bp["blueprint"]["input"]["kinds"]["default"], opts)
        self.assertEqual(bp["blueprint"]["input"]["action_topic"]["default"], "disc_autorip/action")
        self.assertEqual(bp["triggers"][0]["entity_id"], ("input", "notification_entity"))
        self.assertEqual(bp["triggers"][1]["event_type"], "mobile_app_notification_action")

    def test_forwards_exactly_the_actions_the_bridge_accepts(self):
        import re
        pat = re.search(r"match\('([^']+)'\)", self.text).group(1)
        for name in ("UPGRADE", "KEEP", "RIPAGAIN"):
            self.assertTrue(re.match(pat, f"DAR_{name}_0123456789ab"))
            self.assertFalse(re.match(pat, f"DAR_{name}_0123456789ab_3"))
        self.assertTrue(re.match(pat, "DAR_TITLE_0123456789ab_14"))
        self.assertFalse(re.match(pat, "DAR_TITLE_0123456789ab"))
        self.assertFalse(re.match(pat, "DAR_DELETE_0123456789ab"))
        self.assertFalse(re.match(pat, "OTHER_ACTION"))
        for key in ("title", "message", "actions", "tag", "quiet"):
            self.assertIn(f"n.{key}", self.text)

    def test_phone_data_template(self):
        """The notification's data, rendered the way Home Assistant does (Jinja, then read back as a Python value)."""
        try: import jinja2
        except ImportError: self.skipTest("Jinja2 is not installed")
        import ast
        tpl = self.bp["actions"][0]["choose"][0]["sequence"][1]["data"]["data"]
        env = jinja2.Environment()
        n = {"tag": "disc-autorip-0123456789ab", "actions": [{"action": "DAR_KEEP_0123456789ab", "title": "Keep"}],
             "quiet": True}
        d = ast.literal_eval(env.from_string(tpl).render(n=n, open_on_tap=""))
        self.assertEqual(d, {"tag": "disc-autorip-0123456789ab", "group": "disc-autorip", "actions": n["actions"],
                             "push": {"interruption-level": "passive"}})
        d = ast.literal_eval(env.from_string(tpl).render(n={}, open_on_tap="/lovelace/discs"))
        self.assertEqual((d["url"], d["clickAction"], d["tag"], d["push"]), ("/lovelace/discs", "/lovelace/discs",
                         "disc-autorip", {"interruption-level": "active"}))
        d = ast.literal_eval(env.from_string(tpl).render(n={"url": "/hassio/ingress/x_disc_autorip"}, open_on_tap=""))
        self.assertEqual(d["clickAction"], "/hassio/ingress/x_disc_autorip")         # the add-on's own page
        d = ast.literal_eval(env.from_string(tpl).render(n={"url": "/hassio/ingress/x"}, open_on_tap="/lovelace/discs"))
        self.assertEqual(d["url"], "/lovelace/discs")                                 # yours wins


from _broker import Broker                             # noqa: E402


class RealBroker(unittest.TestCase):
    """Against a real Mosquitto broker on a free local port, with a user name and password."""
    @classmethod
    def setUpClass(cls):
        cls.broker = Broker(users={"dar": "s3cret"}); cls.port = cls.broker.port

    @classmethod
    def tearDownClass(cls):
        cls.broker.close()

    def client(self, cid, **kw):
        from disc_autorip import mqtt
        kw.setdefault("username", "dar"); kw.setdefault("password", "s3cret")
        return mqtt.Client("127.0.0.1", self.port, cid, keepalive=5, timeout=5, **kw)

    def collect(self, c, seconds, until=None):
        got = []
        c.on_message = lambda t, p: got.append((t, p.decode()))
        end = time.monotonic() + seconds
        while time.monotonic() < end and not (until and until(got)):
            c.loop(0.2)
        return got

    def test_wrong_password_is_refused(self):
        from disc_autorip import mqtt
        with self.assertRaises(mqtt.MQTTError) as cm:
            self.client("bad", password="nope").connect()
        self.assertIn("password", str(cm.exception))

    def test_publish_subscribe_retain_and_last_will(self):
        a = self.client("a", will=("t/avail", "offline", True)).connect()
        a.publish("t/avail", "online", retain=True)
        b = self.client("b").connect(); b.subscribe("t/#")
        got = self.collect(b, 3, lambda g: ("t/avail", "online") in g)
        self.assertIn(("t/avail", "online"), got)
        a.publish("t/x", "é" * 300)                       # a two-byte remaining length, UTF-8
        self.assertIn(("t/x", "é" * 300), self.collect(b, 3, lambda g: any(t == "t/x" for t, _ in g)))
        a.sock.close(); a.sock = None                     # the Mac goes away without saying goodbye
        self.assertIn(("t/avail", "offline"), self.collect(b, 12, lambda g: ("t/avail", "offline") in g))
        b.disconnect()

    def test_keepalive(self):
        a = self.client("k").connect()
        end = time.monotonic() + 8
        while time.monotonic() < end: a.loop(0.5)
        a.publish("k/alive", "yes"); a.disconnect()

    def test_the_bridge_end_to_end(self):
        i = Install(extra=MQTT_ON.format(port=self.port) + "username = dar\n"); self.addCleanup(i.cleanup)
        ha = i.A.pkg.homeassistant
        S = settings_module()
        write(i.state, json.dumps({FP: {"result": "upgrade-question", "name": "Azkaban", "text": "Upgrade?",
                                        "library_file": "/lib/a.mkv", "when": "2026-12-01T10:00:00"}}))
        with mock.patch.object(i.A.pkg.config, "keychain", lambda *a, **k: "s3cret"):
            self.assertEqual(ha.test_connection()[0], True)
        watcher = self.client("watcher").connect(); watcher.subscribe("homeassistant/#", "disc_autorip/#")
        with mock.patch.object(i.A.pkg.config, "keychain", lambda *a, **k: "s3cret"), \
             mock.patch.object(S, "drive_status", lambda: "disc"), mock.patch.object(S, "kick_job", lambda: None):
            th = threading.Thread(target=ha.run, kwargs={"max_seconds": 6}); th.start()
            got = self.collect(watcher, 5, lambda g: any(t == "disc_autorip/test_node/state" for t, _ in g))
            watcher.publish("disc_autorip/action", f"DAR_KEEP_{ha.qid(FP)}")
            watcher.publish("disc_autorip/test_node/set/mode", "quick")
            got += self.collect(watcher, 8, lambda g: any(t == "disc_autorip/test_node/availability" and p == "offline"
                                                           for t, p in g))
            th.join(10)
        topics = {t for t, _ in got}
        self.assertIn("homeassistant/sensor/test_node/status/config", topics)
        state = [json.loads(p) for t, p in got if t == "disc_autorip/test_node/state"]
        self.assertEqual(state[0]["drive"], "ON"); self.assertEqual(state[0]["question"], "Upgrade?")
        self.assertEqual(state[-1]["mode"], "quick")
        self.assertEqual(read_json(i.state)[FP]["decision"], "keep")
        self.assertEqual([p for t, p in got if t == "disc_autorip/test_node/availability"][-1], "offline")
        watcher.disconnect()
        # clean up retained messages on the shared broker
        c = self.client("cleanup").connect()
        for t in topics: c.publish(t, "", retain=True)
        c.disconnect()


if __name__ == "__main__":
    unittest.main()
