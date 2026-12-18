"""--selftest: try every part of the setup for real, no disc needed."""
import json, os, plistlib, shutil, subprocess, sys, tempfile, time
from . import config, detect, drive, host, library, notify, recovery, setup, tmdb, tv

# ---------------- --selftest: exercise the real setup, no disc needed ----------------
_SELFTEST_WRITE = r"""
import os, sys
d, name = sys.argv[1], sys.argv[2]
os.makedirs(d, exist_ok=True)
p = os.path.join(d, name); data = os.urandom(1 << 20)
with open(p, "wb") as f: f.write(data)
with open(p, "rb") as f: same = f.read() == data
os.remove(p)
print("selftest-ok" if same else "selftest-mismatch")
"""

def selftest(send_notification=True, as_json=False):
    """Try each part of the setup for real and report PASS / FAIL / SKIP. Nothing is ripped and nothing permanent
    is left behind (the keychain item and library file it writes are deleted again). Exit 1 if anything failed."""
    results = []
    def rep(name, status, detail=""):
        results.append({"name": name, "status": status, "detail": detail})
        if not as_json:
            print(f"{status:4}  {name}" + (f": {detail}" if detail else ""), flush=True)
    def run(cmd, timeout=60):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            return r.returncode, (r.stdout + r.stderr)
        except FileNotFoundError: return 127, "not installed"
        except subprocess.TimeoutExpired: return 124, f"no answer within {timeout} s"
        except OSError as e: return 126, str(e)

    rep("Settings file", "PASS" if os.path.exists(config.CONFIG_FILE) else "FAIL",
        config.CONFIG_FILE if os.path.exists(config.CONFIG_FILE) else "no config.ini yet: open the settings screen and save once")

    # MakeMKV: list drives (quick, doesn't scan titles)
    if not os.access(config.MKV, os.X_OK):
        rep("MakeMKV lists drives", "FAIL", f"not found at {config.MKV}")
    else:
        rc, out = run([config.MKV, "-r", "--cache=1", "info", "disc:9999"], 120)
        drives, _, _ = detect.parse_robot(out)
        found = [x for x in drives if x.get("drive")]
        if rc not in (0, 1) and not found:
            rep("MakeMKV lists drives", "FAIL", f"exit {rc}: {out.strip()[-160:]}")
        elif not found:
            rep("MakeMKV lists drives", "FAIL", "MakeMKV ran but sees no optical drive. Is it plugged in?")
        else:
            desc = "; ".join(f"{x['drive']} ({'disc ' + repr(x['disc']) if x['state'] == 2 else 'empty'})" for x in found)
            rep("MakeMKV lists drives", "PASS", desc)

    # Helper tools actually start
    for name, tool, args, needed in (("mkvmerge", tv.MKVMERGE, ["--version"], True),
                                     ("ddrescue", recovery.DDRESCUE, ["--version"], recovery.rcb("tier3", True)),
                                     ("ffmpeg", recovery.FFMPEG, ["-version"], recovery.rcb("tier4", True))):
        if not needed: rep(f"{name} runs", "SKIP", "its recovery tier is off"); continue
        rc, out = run([tool] + args, 30)
        first = (out.strip().splitlines() or [""])[0][:80]
        rep(f"{name} runs", "PASS" if rc == 0 else "FAIL", first if rc == 0 else f"{tool}: {first or 'exit ' + str(rc)}")

    # hold_disc: starts, writes its pid file into a scratch state folder, stops on time, cleans up
    if host.LINUX:
        pass   # not needed on Linux
    elif not config.cb("hold", "enabled", True):
        rep("hold_disc starts and stops", "SKIP", "turned off in settings")
    elif not os.access(drive.HOLD_BIN, os.X_OK) or drive.hold_needs_build():
        rep("hold_disc starts and stops", "FAIL", "not built (or older than its source): autorip.py --build-hold")
    else:
        tmp = tempfile.mkdtemp(prefix="autorip-selftest-")
        try:
            pr = subprocess.Popen([drive.HOLD_BIN, "2", "0", tmp], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(1); started = os.path.exists(os.path.join(tmp, "hold_disc.pid"))
            try: pr.wait(timeout=10); stopped = True
            except subprocess.TimeoutExpired: pr.kill(); stopped = False
            cleaned = not os.path.exists(os.path.join(tmp, "hold_disc.pid"))
            ok = started and stopped and cleaned
            rep("hold_disc starts and stops", "PASS" if ok else "FAIL",
                "" if ok else f"started={started} stopped={stopped} cleaned_up={cleaned}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # Keychain: write, read back, delete a throwaway item
    svc, acct, val = "disc-autorip-selftest", "selftest", f"ok-{os.getpid()}-{int(time.time())}"
    if host.LINUX:
        ok, msg = host.secret_set(svc, val, account=acct)
        back = config.keychain(svc, acct)
        host.secret_delete(svc, account=acct)
        rep("Keyring write and read", "PASS" if ok and back == val else "FAIL",
            "" if ok and back == val else f"couldn't store or read a test item in your keyring: {msg}")
    else:
      try:
        subprocess.run(["security", "-i"], input=f'add-generic-password -U -a "{acct}" -s "{svc}" -w "{val}"\nquit\n',
                       capture_output=True, text=True, timeout=30)
        back = config.keychain(svc)
        subprocess.run(["security", "delete-generic-password", "-a", acct, "-s", svc], capture_output=True, timeout=30)
        rep("Keychain write and read", "PASS" if back == val else "FAIL",
            "" if back == val else "couldn't store or read a test item in the login keychain (is it locked?)")
      except (OSError, subprocess.TimeoutExpired) as e:
        rep("Keychain write and read", "FAIL", f"security tool unavailable ({e.__class__.__name__})")

    # Saved secrets present (never printed)
    if library.lib_mode() == "smb":
        rep("NAS password in keychain", "PASS" if setup.smb_password_saved() else "FAIL",
            "" if setup.smb_password_saved() else "save it in the settings screen")
    if notify.ha_enabled():
        has = bool(notify.ha_token())
        rep("Home Assistant token in keychain", "PASS" if has else "FAIL", "" if has else "save it in the settings screen")

    if tmdb.tmdb_enabled():
        try:
            hits = tmdb.tmdb_search_tv("Friends")
            rep("TMDB episode lookup", "PASS" if hits else "FAIL", f"{len(hits)} results for a test search" if hits else "no results")
        except Exception as e:
            rep("TMDB episode lookup", "FAIL", str(e)[:160])

    # Library: reachable, and a 1 MB file can be written, read back and deleted in each library folder
    if not library.lib_configured():
        rep("Library reachable", "FAIL", "no library set up yet")
    elif not library.mount_nas():
        rep("Library reachable", "FAIL", f"couldn't reach {library.lib_root()}")
    else:
        rep("Library reachable", "PASS", library.lib_root())
        for label_, d in (("Movies", library.nas_movies_dir()), ("TV", library.nas_tv_dir()), ("Review", library.nas_review_dir())):
            if not d: rep(f"Write to {label_} folder", "SKIP", "folder not set"); continue
            ok, out = library._run_abandon([sys.executable, "-c", _SELFTEST_WRITE, d, f".autorip-selftest-{os.getpid()}"], 60)
            good = ok and "selftest-ok" in out
            rep(f"Write to {label_} folder", "PASS" if good else "FAIL",
                d if good else f"{d}: {out.strip()[-160:] or 'failed'}")
        free = library.free_bytes(library.lib_root())
        rep("Library free space", "PASS" if free > 50 * 2**30 else "FAIL", f"{free / 2**30:.0f} GB free")

    # Staging
    st = config.path("general", "staging_dir")
    try:
        os.makedirs(st, exist_ok=True)
        free = library.free_bytes(st)
        # a Blu-ray rip is up to ~50 GB; tier 3 adds a disc image of the same size
        want = (110 if recovery.rcb("tier3", True) else 60) * 2**30
        rep("Staging folder", "PASS" if free >= want else "FAIL",
            f"{st}: {free / 2**30:.0f} GB free" + ("" if free >= want else
            f"; {want // 2**30} GB recommended" + (" because a damaged Blu-ray's disc image needs room too" if recovery.rcb("tier3", True) else "")))
    except OSError as e:
        rep("Staging folder", "FAIL", f"{st}: {e}")

    # Notifications
    if not config.cb("notify", "enabled"):
        rep("Notifications", "SKIP", "turned off in settings")
    elif not send_notification:
        rep("Notifications", "SKIP", "--no-notify")
    else:
        title, msg = "Self-test", "If you can read this, disc-autorip notifications work."
        if config.cb("notify", "macos_notification", False) and host.LINUX:
            ok = host.desktop_notification(title, msg)
            rep("Desktop notification sent", "PASS" if ok else "FAIL", "check that it appeared" if ok else "notify-send is missing")
        elif config.cb("notify", "macos_notification", False):
            rc, out = run(["osascript", "-e", "on run argv", "-e",
                           'display notification (item 2 of argv) with title "disc-autorip" subtitle (item 1 of argv)',
                           "-e", "end run", title, msg], 20)
            rep("Mac notification sent", "PASS" if rc == 0 else "FAIL", "check that it appeared" if rc == 0 else out.strip()[:160])
        if notify.ha_enabled():
            try:
                code = notify.notify_ha(title, msg, chime=False)
                ok = code is not None and 200 <= int(code) < 300
                rep("Home Assistant notification sent", "PASS" if ok else "FAIL",
                    "check your phone" if ok else f"HTTP {code}; see the log")
            except Exception as e:
                rep("Home Assistant notification sent", "FAIL", str(e)[:160])

    # Background job: loaded, and pointing at THIS copy of autorip
    stt = setup.agent_status()
    if not stt["installed"]:
        rep("Background job", "FAIL", "not installed: autorip.py --install-agent")
    else:
        try:
            if host.LINUX:
                svc = os.path.join(host.unit_dir(), host.unit_names(setup.agent_label())[0])
                line = next(l for l in config.read_file(svc).splitlines() if l.startswith("ExecStart="))
                import shlex; args = shlex.split(line[len("ExecStart="):])
            else: args = plistlib.loads(config.read_file(stt["plist"], "rb")).get("ProgramArguments", [])
        except Exception: args = []
        want = setup.launcher()
        here = want[-1]
        if here not in args:
            rep("Background job", "FAIL", f"it runs {next((a for a in args[:2] if '/' in a and a != args[0]), args[0] if args else '?')}, not {here}: reinstall it")
        elif args and not os.access(args[0], os.X_OK):
            rep("Background job", "FAIL", f"its Python is gone ({args[0]}): reinstall it")
        else:
            rep("Background job", "PASS" if stt["loaded"] else "FAIL", "" if stt["loaded"] else "installed but not loaded: reinstall it")

    if host.LINUX:
        dev = host.device()
        if recovery.rcb("tier3", True):
            rep("Recovery tier 3 drive access", "PASS" if os.access(dev, os.R_OK) else "FAIL",
                dev if os.access(dev, os.R_OK) else host.raw_access_fix(dev) if os.path.exists(dev) else f"no drive at {dev}")
    else: rep("Recovery tier 3 password prompt", "SKIP", "not tried, so no password prompt appears; it's shown when a damaged disc needs it")
    failed = [r for r in results if r["status"] == "FAIL"]
    if as_json: print(json.dumps({"results": results, "failed": len(failed)}, indent=1))
    else: print(f"\n{len(results) - len(failed)} of {len(results)} passed or skipped." + (" Fix the FAIL lines above." if failed else " All good."))
    return 1 if failed else 0
