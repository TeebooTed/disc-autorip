"""The menu-bar app build (--build-app) and --set."""
import os, plistlib, shutil, subprocess
from . import config, host, setup

# ---------------- the menu-bar app ----------------
APP_SRC = os.path.join(config.HERE, "app", "main.swift")
APP_NAME = "Disc Autorip.app"

def app_path(app_dir=None):
    return os.path.join(app_dir or os.path.expanduser("~/Applications"), APP_NAME)

def swift_command(swiftc, sdk, out, arch=None):
    """The swiftc command for the app, with the SDK given explicitly."""
    arch = arch or os.uname().machine
    return [swiftc, "-O", "-sdk", sdk, "-target", f"{arch}-apple-macos13.0", "-o", out, APP_SRC]

def build_app(app_dir=None, launch=True):
    """Compile app/main.swift into ~/Applications/Disc Autorip.app (ad-hoc signed, for this Mac only).
    The app learns how to run autorip and where the data folder is from its Info.plist. Returns (ok, message)."""
    if host.LINUX:
        return False, "The menu-bar app is for macOS. On Linux, notifications go through notify-send."
    if config.APP_EXEC:
        return False, "You're using disc-autorip.app, which is already the menu-bar app. Nothing to build."
    swiftc = subprocess.run(["xcrun", "--find", "swiftc"], capture_output=True, text=True)
    if swiftc.returncode != 0:
        return False, "Apple's Swift compiler isn't installed. Run: xcode-select --install"
    sdk = config.macos_sdk()
    if not sdk: return False, config.SDK_MISSING
    dest = app_path(app_dir)
    tmp = dest + ".building"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(os.path.join(tmp, "Contents", "MacOS")); os.makedirs(os.path.join(tmp, "Contents", "Resources"))
    r = subprocess.run(swift_command(swiftc.stdout.strip(), sdk, os.path.join(tmp, "Contents", "MacOS", "DiscAutorip")),
                       capture_output=True, text=True, env=dict(os.environ, SDKROOT=sdk))
    if r.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        return False, "Swift build failed:\n" + (r.stderr or r.stdout).strip()[-1500:]
    info = {"CFBundleIdentifier": f"{setup.agent_label()}.menubar", "CFBundleName": "Disc Autorip",
            "CFBundleDisplayName": "Disc Autorip", "CFBundleExecutable": "DiscAutorip", "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": config.__version__, "CFBundleVersion": config.__version__,
            "LSMinimumSystemVersion": "13.0", "LSUIElement": True,
            "NSLocalNetworkUsageDescription": "Disc Autorip sends your rip notifications to Home Assistant on your network.",
            "DiscAutoripCommand": setup.launcher(), "DiscAutoripData": config.DATA, "DiscAutoripRepo": (config.c("updates", "repo") or "TeebooTed/disc-autorip")
            if config.cb("updates", "check", True) else ""}
    with open(os.path.join(tmp, "Contents", "Info.plist"), "wb") as f: plistlib.dump(info, f)
    sg = subprocess.run(["codesign", "--force", "--sign", "-", "--timestamp=none", tmp], capture_output=True, text=True)
    if sg.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        return False, "codesign failed: " + (sg.stderr or sg.stdout).strip()[:400]
    if os.path.exists(dest):
        subprocess.run(["osascript", "-e", 'tell application id "%s" to quit' % info["CFBundleIdentifier"]],
                       capture_output=True, timeout=15)
        shutil.rmtree(dest, ignore_errors=True)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    os.replace(tmp, dest)
    if launch: subprocess.run(["open", dest], capture_output=True)
    return True, f"built {dest}" + (" and opened it (look for the disc icon in the menu bar)" if launch else "")

def set_setting(assignments):
    """--set section.key=value ...: change settings from the command line (used by the menu-bar app), with the
    same checks and comment-preserving writer as the settings screen."""
    import autorip_settings as S
    vals = {}
    for a in assignments:
        if "=" not in a: print(f"expected section.key=value, got {a!r}"); return 2
        k, v = a.split("=", 1); vals[k.strip()] = v.strip()
    clean, errs = S.validate(vals)
    if errs:
        for k, m in errs.items(): print(f"{k}: {m}")
        return 1
    S.write_config(clean)
    print("saved " + ", ".join(f"{k}={v}" for k, v in clean.items()))
    return 0

def requeue_cli(fp, cleanup=False, forget=False):
    """--requeue FINGERPRINT: forget a disc so it is ripped again (the notification's Rip again button uses this).
    The disc's earlier review copies are deleted after the new rip lands only when --cleanup is given."""
    import autorip_settings as S
    if S.requeue(fp, cleanup=cleanup, forget=forget):
        print("Queued: the disc will be ripped again within a minute (if it's in the drive)."); return 0
    print("That disc isn't in the list of handled discs."); return 1

def answer_cli(fp, choice):
    """--answer FINGERPRINT upgrade|keep: answer an upgrade question, then nudge the background job."""
    import autorip_settings as S
    ok, msg = S.answer_upgrade(fp, choice)
    print(msg); return 0 if ok else 1
