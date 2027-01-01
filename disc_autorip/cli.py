"""Command line: autorip.py and the disc-autorip command."""
import argparse, json, os, re, sys
import signal as _signal
from . import (app, config, coverage, detect, diagnostics, discreport, drive, library, maintenance, permissions, recovery, run,
               selftest, setup, staging, tv)

def set_recovery_mode(mode):
    """Write recovery.mode to config.ini (comments and other settings kept). Takes effect from the next disc."""
    import autorip_settings as S
    S.CONFIG = config.CONFIG_FILE
    S.write_config({"recovery.mode": mode})
    return f"recovery mode: {mode}"

def main():
    ap = argparse.ArgumentParser(prog="disc-autorip", description="Rip DVDs and Blu-rays automatically when inserted.")
    ap.add_argument("--version", action="version", version=f"disc-autorip {config.__version__}")
    ap.add_argument("--trigger", action="store_true"); ap.add_argument("--check", action="store_true")
    ap.add_argument("--dry-run-title"); ap.add_argument("--library"); ap.add_argument("--parse-info")
    ap.add_argument("--overrides")
    ap.add_argument("--json", action="store_true", help="with --check or --clear-staged-copies: machine-readable output")
    ap.add_argument("--install-agent", action="store_true", help="install and load the background job (LaunchAgent)")
    ap.add_argument("--uninstall-agent", action="store_true", help="unload and remove the background job")
    ap.add_argument("--build-hold", action="store_true", help="compile tools/hold_disc")
    ap.add_argument("--eject", action="store_true", help="eject the disc safely (not while a rip is running)")
    ap.add_argument("--clear-staged-copies", action="store_true",
                    help="delete leftover staging copies whose library files are verified (not while a rip is running)")
    ap.add_argument("--dry-run", action="store_true",
                    help="with --clear-staged-copies: preview what would be removed, delete nothing")
    ap.add_argument("--selftest", action="store_true", help="try every part of the setup for real (no disc needed)")
    ap.add_argument("--no-notify", action="store_true", help="with --selftest: don't send a test notification")
    ap.add_argument("--diagnostics", action="store_true", help="write a zip of logs and settings, with personal details removed, for a bug report")
    ap.add_argument("--disc-report", nargs="?", const="last", metavar="FINGERPRINT",
                    help="save how a disc's titles looked and what was picked (the last disc read, or this one), for a bug report")
    ap.add_argument("--build-app", action="store_true", help="build and open the Disc Autorip menu-bar app (~/Applications)")
    ap.add_argument("--app-dir", help="with --build-app: put the app here instead of ~/Applications")
    ap.add_argument("--no-launch", action="store_true", help="with --build-app: don't open it afterwards")
    ap.add_argument("--maintenance", action="store_true", help="checksums, integrity checks and compression (normally started automatically)")
    ap.add_argument("--coverage", action="store_true", help="which episodes of each season are in the library, and which are missing")
    ap.add_argument("--requeue", metavar="FINGERPRINT", help="rip a disc again (its line in state/processed.json)")
    ap.add_argument("--cleanup", action="store_true", help="with --requeue: delete its old review copies once the new rip lands")
    ap.add_argument("--forget", action="store_true",
                    help="with --requeue: a disc set aside in quick mode starts over instead of resuming recovery")
    ap.add_argument("--answer", nargs=2, metavar=("FINGERPRINT", "upgrade|keep"),
                    help="answer a disc's upgrade question (the menu-bar app's Upgrade / Keep buttons use this)")
    ap.add_argument("--mqtt", action="store_true",
                    help="run the Home Assistant (MQTT) bridge; normally started by the background job")
    ap.add_argument("--mqtt-test", action="store_true", help="try connecting to the MQTT broker with the saved settings")
    ap.add_argument("--relay", nargs=2, metavar=("DOWN", "UP"), help=argparse.SUPPRESS)        # used by mqtt-relay.sh
    ap.add_argument("--mqtt-endpoint", action="store_true", help=argparse.SUPPRESS)          # used by mqtt-relay.sh
    ap.add_argument("--check-permissions", action="store_true",
                    help="trigger and check macOS privacy permissions (Local Network, volumes) while you're here")
    ap.add_argument("--test-library", action="store_true", help="connect to the library folder or share now")
    ap.add_argument("--mode", choices=recovery.MODES, help="switch recovery mode: quick (tier 1 only) or full")
    ap.add_argument("--get-mode", action="store_true", help="print the recovery mode")
    ap.add_argument("--replace-label", default="", help="with --install-agent: the job's previous label, to remove")
    ap.add_argument("--set", nargs="+", metavar="SECTION.KEY=VALUE", help="change settings, e.g. --set general.enabled=false")
    ap.add_argument("--settings", action="store_true", help="open the settings screen in your browser")
    ap.add_argument("--serve", action="store_true",
                    help="Docker image: run the background job and the settings screen (port 8765) in the foreground")
    ap.add_argument("--setup-recovery", action="store_true",
                    help="back up MakeMKV settings.conf and set io_ErrorRetryCount (Tier 1)")
    ap.add_argument("--live-once", action="store_true",
                    help="supervised one-off REAL rip of the inserted disc (config.ini stays disabled/dry-run)")
    a, rest = ap.parse_known_args()
    if rest and not a.settings: ap.error("unrecognized arguments: " + " ".join(rest))
    if a.live_once:
        config.LIVE_ONCE = True; config.DRY = False
        config.log("=== supervised --live-once real run (config.ini unchanged) ===")
        import atexit; atexit.register(drive.stop_hold)
        _signal.signal(_signal.SIGTERM, lambda *_: sys.exit(143))
        sys.exit(run.run_trigger_and_clear())
    if a.setup_recovery or a.install_agent or a.uninstall_agent or a.check_permissions or a.test_library:
        # These restart the background job (launchctl bootout / systemctl stop a running rip), rewrite MakeMKV's
        # settings file that a rip in progress may have temporarily changed, or touch the library share mid-copy.
        # Hold the rip lock for all of it; they can be combined in one call so the settings screen does everything
        # in one go.
        _held = config.try_rip_lock()
        if _held is None:
            print(config.BUSY_MSG); sys.exit(75)
        ok = True
        if a.setup_recovery:
            print(recovery.ensure_retry_count())
        if a.install_agent or a.uninstall_agent:
            ok, msg = setup.install_agent(a.replace_label) if a.install_agent else setup.uninstall_agent()
            print(msg)
        if a.check_permissions:
            res = permissions.probe()
            if a.json: print(json.dumps({"results": res, "summary": permissions.summary()}, indent=1))
            else:
                for r in res: print(f"{r['status']:8} {r['label']}: {r['detail']}")
        if a.test_library:
            ok, msg = permissions.test_library(); print(msg)
        sys.exit(0 if ok else 1)
    if a.mode:
        print(set_recovery_mode(a.mode)); sys.exit(0)
    if a.get_mode:
        print(recovery.recovery_mode()); sys.exit(0)
    if a.trigger: sys.exit(run.run_trigger_and_clear())
    if a.serve:
        from . import serve; sys.exit(serve.main())
    if a.check: sys.exit(setup.run_check(a.json))
    if a.eject: sys.exit(drive.manual_eject())
    if a.clear_staged_copies: sys.exit(staging.run(dry_run=a.dry_run, as_json=a.json))
    if a.dry_run: ap.error("--dry-run is only used with --clear-staged-copies")
    if a.selftest: sys.exit(selftest.selftest(send_notification=not a.no_notify, as_json=a.json))
    if a.diagnostics:
        zp = diagnostics.diagnostics()
        print(f"Wrote {zp}\nPersonal details were replaced with placeholders. Look it over, then attach it to your GitHub issue.")
        sys.exit(0)
    if a.disc_report:
        r = discreport.report(None if a.disc_report == "last" else a.disc_report)
        if not r:
            print("No disc report for that disc: it hasn't been read since this version was installed."); sys.exit(1)
        p = os.path.join(config.DATA, discreport.filename(r))
        config.save_json_atomic(p, r)
        print(f"Wrote {p}\nFill in \"expected\" (what should have been ripped), then attach it to your GitHub issue.")
        sys.exit(0)
    if a.set: sys.exit(app.set_setting(a.set))
    if a.requeue: sys.exit(app.requeue_cli(a.requeue, a.cleanup, a.forget))
    if a.answer: sys.exit(app.answer_cli(*a.answer))
    if a.mqtt:
        from . import homeassistant; sys.exit(homeassistant.main(relay=tuple(a.relay) if a.relay else None))
    if a.mqtt_endpoint:
        from . import homeassistant
        ep = homeassistant.endpoint()
        if ep: print(ep)
        sys.exit(0 if ep else 3)
    if a.mqtt_test:
        from . import homeassistant
        ok, msg = homeassistant.test_connection(); print(msg); sys.exit(0 if ok else 1)
    if a.coverage: sys.exit(coverage.run(a.json))
    if a.maintenance: sys.exit(maintenance.run())
    if a.build_app:
        ok, msg = app.build_app(a.app_dir, launch=not a.no_launch); print(msg); sys.exit(0 if ok else 1)
    if a.build_hold:
        ok, msg = drive.build_hold(); print(msg); sys.exit(0 if ok else 1)
    if a.settings:
        import autorip_settings; sys.exit(autorip_settings.main(rest))
    if a.dry_run_title:
        t = a.dry_run_title; y = detect.year_of(t)          # "Name (2017)" checks with that year
        if y: t = re.sub(r"\s*\(\d{4}\)\s*$", "", t)
        print(detect.check_library(t, a.library or library.nas_movies_dir(), y)); sys.exit(0)
    if a.parse_info:
        if a.overrides:
            if not config.CFG.has_section("general"): config.CFG.add_section("general")
            config.CFG.set("general", "overrides_file", a.overrides)
        with open(a.parse_info, encoding="utf-8", errors="replace") as f: text = f.read()
        drv, disc, titles = detect.parse_robot(text); tl = detect.summarize_titles(titles)
        label = drv[0]["disc"] if drv else ""
        label_tv = detect.label_tv(f'{label} {disc.get(2, "")}')
        o = detect.find_override(detect.load_overrides(), detect.disc_fingerprint(label, disc.get(2, ""), tl), label, disc.get(2, ""))
        po = detect.parse_override(o) if o else None
        if po and po["kind"] == "tv": label_tv = True
        kind, main = detect.classify(tl, label_tv, force_movie=bool(po and po["kind"] in ("movie", "films")))
        print("names:", detect.candidate_names(disc, label)); print("label_tv:", label_tv, "override:", po)
        if kind == "tv":
            print("classify: tv, episodes:", [(e["id"], e["secs"] // 60) for e in main])
            pa = detect.segment_playalls(tl)
            print("segment maps:", {t["id"]: sorted(t["segments"]) for t in sorted(tl, key=lambda x: x["id"])})
            print("true play-all titles (dropped):", sorted(pa))
            b = [(e["id"], detect.episode_units(e)) for e in main if detect.episode_units(e) > 1]
            if b: print("bundled multi-episode titles kept (need splitting for individual episodes):", b,
                        "| mkvmerge installed:", os.path.exists(tv.MKVMERGE))
            show = po["show"] if po and po["kind"] == "tv" else po["name"] if po and po["kind"] == "movie" else None
            season = po.get("season") if po and po["kind"] == "tv" else None
            start = (po.get("start") if po and po["kind"] == "tv" else None) or 1
            if po and po["kind"] == "tv" and po.get("episodes"):
                main = [dict(e) for e in main]; print(detect.apply_episode_count(main, po["episodes"]))
            if show and season is not None and library.nas_tv_dir():
                slots, _ = tv.episode_slots(main)
                sdir = detect.safe_fs(po.get("folder") or "") or detect.safe_fs(show)
                for e in sorted(main, key=lambda x: slots[(x["id"], 0)]):
                    rng = tv.ep_range(start, slots[(e["id"], 0)], detect.episode_units(e))
                    print(f"  title {e['id']} -> {library.nas_tv_dir()}/{sdir}/Season {season:02d}/{detect.safe_fs(show)} - S{season:02d}{rng}.mkv")
            else:
                src = tv.review_label_src({"disc": label}, disc)
                lbl = detect.safe_fs(show or ("" if detect.GENERIC.match(src.strip()) else detect.clean_name(src)) or "Unknown show")
                why = [w for w, bad in (("show unknown", not show), ("season unknown", season is None),
                                        ("tv_subdir not configured", not library.nas_tv_dir())) if bad]
                print("  -> review:", ", ".join(why))
                for i, e in enumerate(main):
                    print(f"  title {e['id']} -> {library.nas_review_dir()}/{lbl}/{lbl} - part {i+1:02d} (title {e['id']}).mkv")
        else:
            print("classify:", (kind, main if kind != "movie" else {k: main[k] for k in ("id", "secs", "bytes")}))
            films = detect.distinct_features(tl, disc.get(1, "")) if kind == "movie" else []
            if len(films) >= 2:
                print("different films (each ripped and filed on its own):",
                      [(t["id"], t["secs"] // 60, t["chapters"]) for t in films])
        sys.exit(0)
    ap.print_help()
