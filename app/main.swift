// Disc Autorip menu-bar app (main.swift: top-level code at the bottom starts the app).
//
// Shows what disc-autorip is doing, gives quick controls (pause, eject, settings, self-test, log), and delivers
// notifications as itself: autorip drops a small JSON file into <data>/state/outbox/ and this app posts the Mac
// notification and the Home Assistant push. Running inside a real app lets macOS ask for Local Network permission
// for the Home Assistant request, and the notification shows "Disc Autorip" instead of "Script Editor".
//
// It also has the one-click Quick / Full recovery switch.
//
// Two ways to build it, one source:
//  - python3 autorip.py --build-app (Homebrew or a clone; needs Apple's command-line tools: xcode-select --install).
//    The build writes the autorip command and data folder into Info.plist (DiscAutoripCommand, DiscAutoripData).
//  - packaging/macos/build.sh: disc-autorip.app, signed and notarized in a .dmg, with its own Python in
//    Contents/Resources/python and disc-autorip in Contents/Resources/app. Run with arguments (the background job
//    runs it with --trigger), that app runs autorip.py with them, with no menu-bar icon, and exits with its status.
//    Python then runs as a child of the signed app, so macOS privacy permissions (Local Network, removable and network
//    volumes) are asked for and remembered for disc-autorip.app, not for a Python binary that changes on updates.

import AppKit
import ServiceManagement
import UserNotifications

let fm = FileManager.default
let selfPath = Bundle.main.executablePath ?? CommandLine.arguments[0]
let bundledPython = Bundle.main.resourceURL?.appendingPathComponent("python/bin/python3")
let bundledApp = Bundle.main.resourceURL?.appendingPathComponent("app", isDirectory: true)
/// True for the .dmg build: it carries its own Python and its own copy of disc-autorip.
let isBundled = bundledPython.map { fm.isExecutableFile(atPath: $0.path) } ?? false

/// Where settings, disc names, state and logs live. Nothing may be written inside the signed app.
func findDataDir() -> URL {
    let env = ProcessInfo.processInfo.environment
    for k in ["DISC_AUTORIP_HOME", "AUTORIP_HOME"] {
        if let h = env[k], !h.isEmpty { return URL(fileURLWithPath: (h as NSString).expandingTildeInPath, isDirectory: true) }
    }
    if !isBundled, let d = Bundle.main.infoDictionary?["DiscAutoripData"] as? String, !d.isEmpty {
        return URL(fileURLWithPath: d, isDirectory: true)
    }
    // An existing source install in ~/disc-autorip is picked up, so moving to the app keeps its config and history.
    let legacy = fm.homeDirectoryForCurrentUser.appendingPathComponent("disc-autorip", isDirectory: true)
    if isBundled && fm.fileExists(atPath: legacy.appendingPathComponent("config.ini").path) { return legacy }
    return URL(fileURLWithPath: NSHomeDirectory() + "/Library/Application Support/disc-autorip", isDirectory: true)
}

let dataHome = findDataDir()

/// The command that runs autorip: the bundled Python and autorip.py, or what --build-app wrote into Info.plist.
func autoripCommand() -> [String] {
    if isBundled, let py = bundledPython, let app = bundledApp {
        return [py.path, "-s", "-B", app.appendingPathComponent("autorip.py").path]
    }
    return (Bundle.main.infoDictionary?["DiscAutoripCommand"] as? [String]) ?? ["/usr/bin/env", "disc-autorip"]
}

func childEnvironment() -> [String: String] {
    var env = ProcessInfo.processInfo.environment
    env["DISC_AUTORIP_HOME"] = dataHome.path
    if isBundled {
        // autorip.py uses these to point the background job at this app, so it runs with the app's permissions.
        env["AUTORIP_APP_EXEC"] = selfPath
        env["AUTORIP_BUNDLE_ID"] = Bundle.main.bundleIdentifier ?? ""
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONNOUSERSITE"] = "1"
        env.removeValue(forKey: "PYTHONPATH")
        env.removeValue(forKey: "PYTHONHOME")
        // launchd gives jobs a bare PATH; Homebrew tools (mkvmerge, ddrescue, ffmpeg) live here.
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    }
    return env
}

func autoripProcess(_ args: [String]) -> Process {
    let cmd = autoripCommand()
    let p = Process()
    p.executableURL = URL(fileURLWithPath: cmd[0])
    p.arguments = Array(cmd.dropFirst()) + args
    p.environment = childEnvironment()
    p.currentDirectoryURL = dataHome
    return p
}

// MARK: - command line (the background job, .dmg build only)

func runCommandLine(_ args: [String]) -> Int32 {
    let p = autoripProcess(args)
    var sources: [DispatchSourceSignal] = []
    for sig in [SIGTERM, SIGINT, SIGHUP] {
        signal(sig, SIG_IGN)
        let s = DispatchSource.makeSignalSource(signal: sig, queue: .main)
        s.setEventHandler { if p.isRunning { kill(p.processIdentifier, sig) } }
        s.resume(); sources.append(s)
    }
    do { try p.run() } catch {
        FileHandle.standardError.write("disc-autorip: could not start Python: \(error)\n".data(using: .utf8)!)
        return 70
    }
    while p.isRunning { _ = RunLoop.main.run(mode: .default, before: Date(timeIntervalSinceNow: 0.5)) }
    _ = sources
    return p.terminationStatus
}

// MARK: - running from the disk image or a translocated copy

/// Opened straight from the .dmg, or from Downloads without moving it, macOS runs the app from /Volumes/... or from a
/// temporary read-only copy (App Translocation). A background job pointing there breaks once the disk image is
/// ejected, so offer to move the app to Applications first. (autorip.py also refuses to install the job from there.)
func runningFromTemporaryLocation() -> Bool {
    let p = Bundle.main.bundlePath
    return p.contains("/AppTranslocation/") || p.hasPrefix("/Volumes/") || p.hasPrefix("/private/var/folders/")
}

func runTool(_ tool: String, _ args: [String]) -> Bool {
    let p = Process(); p.executableURL = URL(fileURLWithPath: tool); p.arguments = args
    do { try p.run() } catch { return false }
    p.waitUntilExit(); return p.terminationStatus == 0
}

/// Copy this app into /Applications (or ~/Applications without admin rights), start that copy, and quit.
/// Returns false if the user chose not to, or the copy failed (then this copy keeps running).
func offerMoveToApplications() -> Bool {
    NSApp.activate(ignoringOtherApps: true)
    let a = NSAlert()
    a.messageText = "Move disc-autorip to your Applications folder?"
    a.informativeText = "disc-autorip is running from the disk image or a temporary location. Its background job " +
        "needs it in Applications, or it stops working when the disk image is ejected."
    a.addButton(withTitle: "Move to Applications")
    a.addButton(withTitle: "Not Now")
    guard a.runModal() == .alertFirstButtonReturn else { return false }
    var folder = URL(fileURLWithPath: "/Applications")
    if !fm.isWritableFile(atPath: folder.path) {
        folder = fm.homeDirectoryForCurrentUser.appendingPathComponent("Applications")
        try? fm.createDirectory(at: folder, withIntermediateDirectories: true)
    }
    let dest = folder.appendingPathComponent(Bundle.main.bundleURL.lastPathComponent)
    if fm.fileExists(atPath: dest.path) {
        let r = NSAlert()
        r.messageText = "Replace the disc-autorip in \(folder.path)?"
        r.informativeText = "The copy there is moved to the Trash."
        r.addButton(withTitle: "Replace"); r.addButton(withTitle: "Cancel")
        guard r.runModal() == .alertFirstButtonReturn else { return false }
        do { try fm.trashItem(at: dest, resultingItemURL: nil) } catch {
            NSAlert(error: error).runModal(); return false
        }
    }
    // ditto keeps the code signature intact. The quarantine flag is removed from the copy because Gatekeeper has
    // already checked this app (it is running); a copy that keeps it would be translocated again.
    guard runTool("/usr/bin/ditto", [Bundle.main.bundlePath, dest.path]) else {
        let e = NSAlert(); e.messageText = "Couldn't copy disc-autorip to \(folder.path)."
        e.informativeText = "Drag it to Applications in the Finder instead."; e.runModal(); return false
    }
    _ = runTool("/usr/bin/xattr", ["-dr", "com.apple.quarantine", dest.path])
    let cfg = NSWorkspace.OpenConfiguration(); cfg.createsNewApplicationInstance = true
    NSWorkspace.shared.openApplication(at: dest, configuration: cfg) { _, _ in
        DispatchQueue.main.async { NSApp.terminate(nil) }
    }
    return true
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate, UNUserNotificationCenterDelegate {
    private var item: NSStatusItem!
    private let menu = NSMenu()
    private let statusLine = NSMenuItem(title: "Starting…", action: nil, keyEquivalent: "")
    private let detailLine = NSMenuItem(title: "", action: nil, keyEquivalent: "")
    private var enabledItem: NSMenuItem!
    private var quickItem: NSMenuItem!
    private var fullItem: NSMenuItem!
    private var modeHint: NSMenuItem!
    private var mode = "full"
    private var switchingMode = false
    private var ejectItem: NSMenuItem!
    private var questionItem: NSMenuItem!
    private var waitingItem: NSMenuItem!
    private var loginItem: NSMenuItem!
    private var timer: Timer?
    private var settingsProcess: Process?
    private var settingsURL: URL?
    private var notificationsAllowed = false
    private var updateItem: NSMenuItem?
    private var updateURL: URL?
    private var lastUpdateCheck = Date.distantPast

    private let command = autoripCommand()
    private let dataDir = dataHome

    private var stateDir: URL { dataDir.appendingPathComponent("state", isDirectory: true) }
    private var logsDir: URL { dataDir.appendingPathComponent("logs", isDirectory: true) }

    // MARK: - Setup

    func applicationDidFinishLaunching(_ notification: Notification) {
        // Started by macOS at login (Open at Login), rather than opened by you?
        let event = NSAppleEventManager.shared().currentAppleEvent
        let atLogin = event?.eventID == kAEOpenApplication
            && event?.paramDescriptor(forKeyword: keyAEPropData)?.enumCodeValue == keyAELaunchedAsLogInItem
        if isBundled && runningFromTemporaryLocation() && offerMoveToApplications() { return }

        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        setIcon(busy: false, percent: nil)

        statusLine.isEnabled = false
        detailLine.isEnabled = false
        detailLine.isHidden = true
        menu.addItem(statusLine)
        menu.addItem(detailLine)
        questionItem = addItem("", #selector(openQuestion))    // an upgrade question waiting for an answer
        questionItem.isHidden = true
        waitingItem = addItem("", #selector(openQuestion))     // a disc waiting for a title or a name
        waitingItem.isHidden = true
        menu.addItem(.separator())
        enabledItem = addItem("Rip Discs Automatically", #selector(toggleEnabled))
        ejectItem = addItem("Eject Disc", #selector(ejectDisc), key: "e")
        menu.addItem(.separator())
        // Recovery mode, one click: applies from the next disc, allowed during a rip.
        quickItem = addItem("Quick (I'm here)", #selector(setQuick))
        fullItem = addItem("Full Recovery (I'm away)", #selector(setFull))
        modeHint = NSMenuItem(title: "", action: nil, keyEquivalent: "")
        modeHint.isEnabled = false
        menu.addItem(modeHint)
        menu.addItem(.separator())
        addItem("Open Settings…", #selector(openSettingsMenu), key: ",")
        addItem("Run Self-Test", #selector(runSelfTest))
        addItem("Show Log", #selector(showLog))
        menu.addItem(.separator())
        updateItem = addItem("", #selector(openUpdate))
        updateItem?.isHidden = true
        loginItem = addItem("Open at Login", #selector(toggleLogin))
        addItem("Quit Disc Autorip", #selector(quit), key: "q")
        menu.delegate = self
        item.menu = menu

        let center = UNUserNotificationCenter.current()
        center.delegate = self
        center.setNotificationCategories(Self.categories())
        center.requestAuthorization(options: [.alert, .sound]) { granted, error in
            DispatchQueue.main.async {
                self.notificationsAllowed = granted
                if let error = error { self.log("notification permission: \(error.localizedDescription)") }
            }
        }

        // First launch: start at login, so notifications keep going through the app after a restart.
        if !UserDefaults.standard.bool(forKey: "loginItemOffered") {
            UserDefaults.standard.set(true, forKey: "loginItemOffered")
            if SMAppService.mainApp.status != .enabled { try? SMAppService.mainApp.register() }
        }

        try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
        try? FileManager.default.createDirectory(at: logsDir, withIntermediateDirectories: true)
        log("started (command: \(command.joined(separator: " ")), data: \(dataDir.path))")
        tick()
        timer = Timer.scheduledTimer(withTimeInterval: 2.0, repeats: true) { [weak self] _ in self?.tick() }
        // Opened by you, or nothing is set up yet: show the settings screen. Started at login: menu bar only.
        if !atLogin || !setUpYet() { openSettings(fp: "") }
    }

    /// Opening the app again while it runs (Finder, Dock, Spotlight) opens the settings screen.
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        openSettings(fp: ""); return false
    }

    /// config.ini exists and the background job is installed. Without [agent] label, any LaunchAgent that runs
    /// disc-autorip with --trigger counts (one set up by hand has its own label), as in setup.existing_agent_label().
    private func setUpYet() -> Bool {
        guard fm.fileExists(atPath: dataDir.appendingPathComponent("config.ini").path) else { return false }
        let agents = NSHomeDirectory() + "/Library/LaunchAgents"
        if let label = configValue("agent", "label"), !label.isEmpty {
            return fm.fileExists(atPath: agents + "/\(label).plist")
        }
        for name in (try? fm.contentsOfDirectory(atPath: agents)) ?? [] where name.hasSuffix(".plist") {
            guard let text = try? String(contentsOfFile: agents + "/" + name, encoding: .utf8) else { continue }
            if text.contains("--trigger") && (text.contains("autorip.py") || text.contains("disc-autorip")) { return true }
        }
        return false
    }

    func applicationWillTerminate(_ notification: Notification) {
        try? FileManager.default.removeItem(at: stateDir.appendingPathComponent("app.heartbeat"))
        if let p = settingsProcess, p.isRunning { p.terminate(); p.waitUntilExit() }   // the settings server too
    }

    @discardableResult
    private func addItem(_ title: String, _ action: Selector, key: String = "") -> NSMenuItem {
        let i = NSMenuItem(title: title, action: action, keyEquivalent: key)
        i.target = self
        menu.addItem(i)
        return i
    }

    func menuWillOpen(_ menu: NSMenu) {
        refreshStatus()
        refreshQuestions()
        refreshMode()
        loginItem.state = SMAppService.mainApp.status == .enabled ? .on : .off
    }

    // Buttons autorip can ask for. A category is the set of buttons on one notification ("name+show").
    private static let actionTitles: [String: String] = [
        "name": "Name This Disc", "rip_again": "Rip Again", "show": "Show in Finder",
        "upgrade": "Upgrade", "keep": "Keep Library Copy"]

    private static func categories() -> Set<UNNotificationCategory> {
        let combos = [["name"], ["show"], ["rip_again"], ["name", "show"], ["rip_again", "show"], ["upgrade", "keep"]]
        return Set(combos.map { ids in
            UNNotificationCategory(identifier: ids.joined(separator: "+"),
                                   actions: ids.map { UNNotificationAction(identifier: $0, title: actionTitles[$0] ?? $0,
                                                                           options: ($0 == "upgrade" || $0 == "keep") ? [] : [.foreground]) },
                                   intentIdentifiers: [], options: [])
        })
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler completionHandler: @escaping () -> Void) {
        let info = response.notification.request.content.userInfo
        let fp = info["fp"] as? String ?? ""
        let path = info["path"] as? String ?? ""
        let actions = (info["actions"] as? [String]) ?? []
        var action = response.actionIdentifier
        if action == UNNotificationDefaultActionIdentifier {          // clicked the notification itself
            action = actions.contains("upgrade") ? "ask" : actions.contains("name") ? "name" : actions.contains("show") ? "show" : ""
        }
        DispatchQueue.main.async {
            switch action {
            case "name": self.openSettings(fp: fp)
            case "ask": self.openSettings(fp: "")       // the question is at the top of the settings screen
            case "upgrade", "keep":
                self.runAutorip(["--answer", fp, action]) { code, out in
                    let last = out.split(separator: "\n").last.map(String.init) ?? ""
                    self.postLocal(action == "upgrade" ? "Upgrade" : "Keep library copy",
                                   code == 0 ? last : (last.isEmpty ? "Couldn't save the answer. Answer it in Settings." : last))
                }
            case "rip_again":
                self.runAutorip(["--requeue", fp]) { code, out in
                    self.postLocal("Rip again", code == 0 ? "The disc will be ripped again in a moment."
                                   : (out.split(separator: "\n").last.map(String.init) ?? "Couldn't queue the disc."))
                }
            case "show" where !path.isEmpty:
                NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
            default: break
            }
        }
        completionHandler()
    }

    // Show banners even though this app is "active" in the menu bar.
    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .list])
    }

    // MARK: - Every 2 seconds

    private func tick() {
        // Tells autorip the app is running, so it hands notifications over (see autorip.app_alive()).
        let hb = stateDir.appendingPathComponent("app.heartbeat")
        try? Data(String(Int(Date().timeIntervalSince1970)).utf8).write(to: hb, options: .atomic)
        processOutbox()
        refreshStatus()
        if Date().timeIntervalSince(lastUpdateCheck) > 86400 { lastUpdateCheck = Date(); checkForUpdate() }
    }

    /// Once a day: is there a newer release on GitHub? (Info.plist DiscAutoripRepo; empty = don't check.)
    private func checkForUpdate() {
        if (configValue("updates", "check") ?? "true").lowercased() == "false" { return }
        guard let repo = Bundle.main.infoDictionary?["DiscAutoripRepo"] as? String, !repo.isEmpty,
              let url = URL(string: "https://api.github.com/repos/\(repo)/releases/latest") else { return }
        var req = URLRequest(url: url, timeoutInterval: 10)
        req.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")
        URLSession.shared.dataTask(with: req) { data, _, _ in
            guard let data = data, let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let tag = j["tag_name"] as? String else { return }
            let current = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "0"
            func nums(_ v: String) -> [Int] { v.split(whereSeparator: { !$0.isNumber }).compactMap { Int($0) } }
            let newer = nums(tag).lexicographicallyPrecedes(nums(current)) == false && nums(tag) != nums(current)
            DispatchQueue.main.async {
                self.updateURL = (j["html_url"] as? String).flatMap(URL.init(string:))
                self.updateItem?.title = "Update Available: \(tag.hasPrefix("v") ? String(tag.dropFirst()) : tag)…"
                self.updateItem?.isHidden = !newer
            }
        }.resume()
    }

    @objc private func openUpdate() { if let u = updateURL { NSWorkspace.shared.open(u) } }

    private func refreshStatus() {
        let enabled = (configValue("general", "enabled") ?? "true").lowercased() == "true"
        let practice = (configValue("general", "dry_run") ?? "false").lowercased() == "true"
        let busy = lockHeld()
        enabledItem.state = enabled ? .on : .off
        refreshMode()
        ejectItem.isEnabled = !busy
        ejectItem.toolTip = busy ? "Available when the current rip is done" : nil

        if busy {
            let p = readProgress()
            let title = (p["title"] as? String).map { "Ripping \($0)" } ?? "Ripping a disc"
            var bits: [String] = []
            if let pct = p["pct"] as? Double { bits.append("\(Int(pct))%") }
            if let eta = p["eta_sec"] as? Int { bits.append("about \(duration(eta)) left") }
            statusLine.title = bits.isEmpty ? title : "\(title): \(bits.joined(separator: ", "))"
            var stage = (p["stage"] as? String) ?? "Working"
            if let tier = p["tier"] as? Int, tier > 1 { stage += " (recovery tier \(tier))" }
            detailLine.title = stage
            detailLine.isHidden = false
            setIcon(busy: true, percent: (p["pct"] as? Double).map { Int($0) })
        } else {
            statusLine.title = !enabled ? "Off: inserted discs are ignored"
                : practice ? "Practice mode: discs are planned, not ripped" : "Watching for discs"
            detailLine.isHidden = true
            setIcon(busy: false, percent: nil)
            if mode == "quick" { item.button?.title = " Quick" }   // easy to forget: shown next to the icon
        }
        item.button?.toolTip = "Disc Autorip: " + statusLine.title
    }

    private func setIcon(busy: Bool, percent: Int?) {
        guard let button = item.button else { return }
        if let img = NSImage(systemSymbolName: busy ? "opticaldisc.fill" : "opticaldisc",
                             accessibilityDescription: "Disc Autorip") {
            img.isTemplate = true
            button.image = img
            button.imagePosition = .imageLeading
            button.title = percent.map { " \($0)%" } ?? ""
        } else {
            button.title = busy ? "◉ \(percent.map { "\($0)%" } ?? "")" : "◎"
        }
    }

    private func duration(_ sec: Int) -> String {
        if sec < 90 { return "less than 2 min" }
        let m = Int((Double(sec) / 60).rounded())
        return m < 90 ? "\(m) min" : "\(m / 60) h \(m % 60) min"
    }

    // MARK: - Reading autorip's files

    /// A value from config.ini (keys and sections as autorip writes them; comments skipped).
    private func configValue(_ section: String, _ key: String) -> String? {
        guard let text = try? String(contentsOf: dataDir.appendingPathComponent("config.ini"), encoding: .utf8) else { return nil }
        var current = ""
        for raw in text.components(separatedBy: .newlines) {
            let line = raw.trimmingCharacters(in: .whitespaces)
            if line.isEmpty || line.hasPrefix("#") || line.hasPrefix(";") { continue }
            if line.hasPrefix("[") && line.hasSuffix("]") {
                current = String(line.dropFirst().dropLast()).trimmingCharacters(in: .whitespaces).lowercased()
                continue
            }
            guard current == section.lowercased(), let eq = line.firstIndex(where: { $0 == "=" || $0 == ":" }) else { continue }
            if line[..<eq].trimmingCharacters(in: .whitespaces).lowercased() == key.lowercased() {
                return line[line.index(after: eq)...].trimmingCharacters(in: .whitespaces)
            }
        }
        return nil
    }

    private func dataPath(_ p: String) -> String {
        let expanded = (p as NSString).expandingTildeInPath
        return expanded.hasPrefix("/") ? expanded : dataDir.appendingPathComponent(expanded).path
    }

    /// True while a rip holds autorip's lock file.
    private func lockHeld() -> Bool {
        let path = dataPath(configValue("general", "lock_file").flatMap { $0.isEmpty ? nil : $0 } ?? "state/autorip.lock")
        let fd = open(path, O_RDONLY)
        if fd < 0 { return false }
        defer { close(fd) }
        if flock(fd, LOCK_EX | LOCK_NB) == 0 { flock(fd, LOCK_UN); return false }
        return true
    }

    /// Upgrade questions no one has answered yet (processed.json entries with result "upgrade-question").
    private func openQuestions() -> [(fp: String, name: String)] {
        var url = stateDir.appendingPathComponent("processed.json")
        if let p = configValue("general", "state_file"), !p.isEmpty {
            let path = (p as NSString).expandingTildeInPath
            url = path.hasPrefix("/") ? URL(fileURLWithPath: path) : dataDir.appendingPathComponent(path)
        }
        guard let data = try? Data(contentsOf: url),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return [] }
        var out: [(fp: String, name: String)] = []
        for (fp, v) in obj {
            guard let e = v as? [String: Any], (e["result"] as? String) == "upgrade-question",
                  ((e["decision"] as? String) ?? "").isEmpty else { continue }
            out.append((fp: fp, name: (e["name"] as? String) ?? "A disc"))
        }
        return out
    }

    private func refreshQuestions() {
        let q = openQuestions()
        questionItem.isHidden = q.isEmpty
        questionItem.title = q.count == 1 ? "Upgrade \(q[0].name)? Answer…" : "\(q.count) upgrade questions waiting…"
        // What autorip needs from you (state/next-step.json, written after each pass and each answer).
        let ns = readNextStep()
        let waiting = q.isEmpty && (ns["state"] as? String) == "waiting"
        waitingItem.isHidden = !waiting
        if waiting {
            let short = (ns["short"] as? String) ?? "A disc needs an answer"
            waitingItem.title = "Waiting for you: " + String(short.prefix(70)) + (short.count > 70 ? "…" : "") + " Answer…"
        }
    }

    private func readNextStep() -> [String: Any] {
        guard let data = try? Data(contentsOf: stateDir.appendingPathComponent("next-step.json")),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return [:] }
        return obj
    }

    @objc private func openQuestion() { openSettings(fp: "") }

    private func readProgress() -> [String: Any] {
        guard let data = try? Data(contentsOf: stateDir.appendingPathComponent("progress.json")),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return [:] }
        return obj
    }

    // MARK: - Notifications handed over by autorip

    private func processOutbox() {
        let dir = stateDir.appendingPathComponent("outbox", isDirectory: true)
        guard let files = try? FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil) else { return }
        for f in files.filter({ $0.pathExtension == "json" }).sorted(by: { $0.lastPathComponent < $1.lastPathComponent }) {
            let data = try? Data(contentsOf: f)
            try? FileManager.default.removeItem(at: f)
            guard let data = data, let msg = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { continue }
            deliver(msg)
        }
    }

    private func deliver(_ m: [String: Any]) {
        let title = (m["title"] as? String) ?? "disc-autorip"
        let message = (m["message"] as? String) ?? ""
        if (m["mac"] as? Bool) == true {
            postLocal(title, message, actions: (m["actions"] as? [String]) ?? [],
                      context: (m["context"] as? [String: Any]) ?? [:])
        }
        if let ha = m["ha"] as? [String: Any] { postHomeAssistant(ha, title: title, message: message) }
    }

    private func postLocal(_ title: String, _ body: String, actions: [String] = [], context: [String: Any] = [:]) {
        if notificationsAllowed {
            let content = UNMutableNotificationContent()
            content.title = title
            content.body = body
            let known = actions.filter { Self.actionTitles[$0] != nil }
            if !known.isEmpty {
                content.categoryIdentifier = known.joined(separator: "+")
                var info: [String: Any] = ["actions": known]
                if let fp = context["fp"] as? String { info["fp"] = fp }
                if let path = context["path"] as? String { info["path"] = path }
                content.userInfo = info
            }
            let req = UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
            UNUserNotificationCenter.current().add(req) { error in
                if let error = error { self.log("notification failed: \(error.localizedDescription)") }
            }
        } else {
            // Permission not given (yet): fall back to the same banner autorip uses on its own.
            run(["/usr/bin/osascript", "-e", "on run argv", "-e",
                 "display notification (item 2 of argv) with title \"disc-autorip\" subtitle (item 1 of argv)",
                 "-e", "end run", title, body])
        }
    }

    private func postHomeAssistant(_ ha: [String: Any], title: String, message: String) {
        guard let base = ha["url"] as? String, !base.isEmpty,
              let service = ha["service"] as? String, service.contains(".") else { return }
        // The configured keychain entry, else an older setup's entry saved under the account "ha".
        var token = keychainPassword(["-s", (ha["token_service"] as? String) ?? "ha-token"])
        if token.isEmpty, let acct = ha["token_account"] as? String, !acct.isEmpty {
            token = keychainPassword(["-a", acct])
        }
        if token.isEmpty { log("Home Assistant: no token in the keychain"); return }
        let parts = service.split(separator: ".", maxSplits: 1).map(String.init)
        let push: [String: Any] = (ha["quiet"] as? Bool) == true ? ["interruption-level": "passive"] : ["sound": "default"]
        let body: [String: Any] = ["title": title, "message": message, "data": ["push": push, "group": "disc-autorip"]]
        post("\(base)/api/services/\(parts[0])/\(parts[1])", token: token, body: body, what: "notify")
        if (ha["chime"] as? Bool) == true, let player = ha["chime_player"] as? String, !player.isEmpty,
           let media = ha["chime_url"] as? String, !media.isEmpty {
            post("\(base)/api/services/media_player/play_media", token: token,
                 body: ["entity_id": player, "media_content_id": media, "media_content_type": "music"], what: "chime")
        }
    }

    private func post(_ urlString: String, token: String, body: [String: Any], what: String) {
        guard let url = URL(string: urlString), let data = try? JSONSerialization.data(withJSONObject: body) else { return }
        var req = URLRequest(url: url, timeoutInterval: 15)
        req.httpMethod = "POST"
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = data
        URLSession.shared.dataTask(with: req) { _, response, error in
            if let error = error { self.log("Home Assistant \(what) failed: \(error.localizedDescription)") }
            else { self.log("Home Assistant \(what) HTTP \((response as? HTTPURLResponse)?.statusCode ?? 0)") }
        }.resume()
    }

    private func keychainPassword(_ lookup: [String]) -> String {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/security")
        p.arguments = ["find-generic-password"] + lookup + ["-w"]
        let out = Pipe()
        p.standardOutput = out
        p.standardError = FileHandle.nullDevice
        do { try p.run() } catch { return "" }
        let data = out.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        guard p.terminationStatus == 0 else { return "" }
        return String(decoding: data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
    }

    // MARK: - Menu actions

    @objc private func toggleEnabled() {
        let on = enabledItem.state != .on
        runAutorip(["--set", "general.enabled=\(on ? "true" : "false")"]) { _, _ in self.refreshStatus() }
    }

    // MARK: - Recovery mode

    /// The mode as config.ini has it, read the way Python's configparser reads it. Anything but quick means full.
    private func refreshMode() {
        if !switchingMode { mode = (configValue("recovery", "mode") ?? "full").lowercased() == "quick" ? "quick" : "full" }
        quickItem.state = mode == "quick" ? .on : .off
        fullItem.state = mode == "full" ? .on : .off
        modeHint.title = mode == "quick" ? "Discs with read errors are set aside" : "Every recovery tier that's on"
    }

    @objc private func setQuick() { setMode("quick") }
    @objc private func setFull() { setMode("full") }

    /// The menu shows the new mode at once; autorip writes it (keeping config.ini's comments) in the background.
    private func setMode(_ m: String) {
        mode = m; switchingMode = true; refreshStatus()
        runAutorip(["--mode", m]) { code, out in
            self.switchingMode = false; self.refreshStatus()
            if code != 0 { self.postLocal("Recovery mode not changed", out.split(separator: "\n").last.map(String.init) ?? "") }
        }
    }

    @objc private func ejectDisc() {
        runAutorip(["--eject"]) { code, out in
            if code != 0 { self.postLocal("Eject", out.split(separator: "\n").last.map(String.init) ?? "The disc didn't eject.") }
        }
    }

    @objc private func openSettingsMenu() { openSettings(fp: "") }

    /// Opens the settings screen; with a disc fingerprint, that disc is picked in "Name a disc".
    private func openSettings(fp: String) {
        func withDisc(_ base: URL) -> URL {
            guard !fp.isEmpty, var c = URLComponents(url: base, resolvingAgainstBaseURL: false) else { return base }
            c.queryItems = [URLQueryItem(name: "fp", value: fp)]
            return c.url ?? base
        }
        if let p = settingsProcess, p.isRunning {
            if let url = settingsURL { NSWorkspace.shared.open(withDisc(url)) }   // else it opens once it's started
            return
        }
        // --exit-with-parent: the server stops with this app, even if the app is killed.
        let p = autoripProcess(["--settings", "--no-browser", "--exit-with-parent"])
        let out = Pipe()
        p.standardOutput = out
        p.standardError = out
        out.fileHandleForReading.readabilityHandler = { [weak self] h in
            let text = String(decoding: h.availableData, as: UTF8.self)
            if let r = text.range(of: #"http://127\.0\.0\.1:\d+/"#, options: .regularExpression),
               let url = URL(string: String(text[r])) {
                DispatchQueue.main.async {
                    guard let self = self, self.settingsURL == nil else { return }
                    self.settingsURL = url
                    NSWorkspace.shared.open(withDisc(url))
                }
            }
        }
        p.terminationHandler = { [weak self] _ in
            out.fileHandleForReading.readabilityHandler = nil
            DispatchQueue.main.async { self?.settingsProcess = nil; self?.settingsURL = nil }
        }
        do { try p.run(); settingsProcess = p } catch { log("couldn't open settings: \(error.localizedDescription)") }
    }

    @objc private func runSelfTest() {
        postLocal("Self-test", "Running. This takes up to a minute.")
        runAutorip(["--selftest", "--no-notify"]) { code, out in
            let file = self.logsDir.appendingPathComponent("selftest-latest.txt")
            try? out.write(to: file, atomically: true, encoding: .utf8)
            let summary = out.split(separator: "\n").last.map(String.init) ?? ""
            self.postLocal(code == 0 ? "Self-test passed" : "Self-test found problems", summary)
            if code != 0 { NSWorkspace.shared.open(file) }
        }
    }

    @objc private func showLog() {
        let f = dataPath(configValue("general", "log_file").flatMap { $0.isEmpty ? nil : $0 } ?? "logs/autorip.log")
        NSWorkspace.shared.open([URL(fileURLWithPath: f)],
                                withApplicationAt: URL(fileURLWithPath: "/System/Applications/Utilities/Console.app"),
                                configuration: NSWorkspace.OpenConfiguration(), completionHandler: nil)
    }

    @objc private func toggleLogin() {
        do {
            if SMAppService.mainApp.status == .enabled { try SMAppService.mainApp.unregister() }
            else { try SMAppService.mainApp.register() }
        } catch {
            postLocal("Open at Login", error.localizedDescription)
        }
        loginItem.state = SMAppService.mainApp.status == .enabled ? .on : .off
    }

    @objc private func quit() { NSApp.terminate(nil) }

    // MARK: - Helpers

    private func runAutorip(_ args: [String], done: @escaping (Int32, String) -> Void) {
        let p = autoripProcess(args)
        let out = Pipe()
        p.standardOutput = out
        p.standardError = out
        p.terminationHandler = { proc in
            let text = String(decoding: out.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
            DispatchQueue.main.async { done(proc.terminationStatus, text) }
        }
        do { try p.run() } catch { done(127, error.localizedDescription) }
    }

    private func run(_ args: [String]) {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: args[0])
        p.arguments = Array(args.dropFirst())
        try? p.run()
    }

    private func log(_ s: String) {
        let line = "\(ISO8601DateFormatter().string(from: Date())) \(s)\n"
        let f = logsDir.appendingPathComponent("app.log")
        if let h = try? FileHandle(forWritingTo: f) {
            _ = h.seekToEndOfFile(); h.write(Data(line.utf8)); try? h.close()
        } else {
            try? Data(line.utf8).write(to: f)
        }
    }
}

let cliArgs = CommandLine.arguments.dropFirst().filter { !$0.hasPrefix("-psn_") }
if isBundled && !cliArgs.isEmpty { exit(runCommandLine(Array(cliArgs))) }

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
_ = app.setActivationPolicy(.accessory)
app.run()
