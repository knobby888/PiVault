import AppKit
import Foundation
import WebKit

private let homeURL = URL(string: "http://127.0.0.1:8765/")!
private let releases = URL(string: "https://github.com/knobby888/PiVault/actions/workflows/mac-beta.yml")!
private let activityURL = URL(string: "http://127.0.0.1:8765/api/native/activity")!

private struct JobInfo: Decodable {
    let name: String
    let stage: String
    let kind: String
    let percent: Int?
    var description: String {
        return name + " — " + stage + (percent.map { " \($0)%" } ?? "")
    }
}

private struct ActivityInfo: Decodable {
    let active: [JobInfo]
    let overdue: Int
    let failed: Int
    let restore_failed: Bool
    let stopping: Bool
    // Optional for compatibility during an old-service upgrade.
    let backup_failure_ids: [String]?
    let restore_failure_id: String?

    var failureIDs: Set<String> {
        var ids = Set(backup_failure_ids ?? [])
        if let id = restore_failure_id { ids.insert(id) }
        return ids
    }

    func unacknowledgedBackups(_ acknowledged: Set<String>) -> Int {
        guard let ids = backup_failure_ids, ids.count == failed else { return failed }
        return ids.filter { !acknowledged.contains($0) }.count
    }

    func unacknowledgedRestore(_ acknowledged: Set<String>) -> Bool {
        guard restore_failed else { return false }
        guard let id = restore_failure_id else { return true }
        return !acknowledged.contains(id)
    }
}

private struct UpdateInfo: Codable {
    let current: String
    let latest: String
    let available: Bool
    let run_url: String
    let download_url: String
}


final class PiVaultApp: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate {
    private var window: NSWindow!
    private var web: WKWebView!
    private var status: NSTextField!
    private var retry: NSButton!
    private var busy = false
    private var loginEnabled = false
    private var loginItem: NSMenuItem!
    private var minimisedItem: NSMenuItem!
    private var backendReady = false
    private var statusItem: NSStatusItem!
    private var activityHeading: NSMenuItem!
    private var clearWarningItem: NSMenuItem!
    private var activityLines: [NSMenuItem] = []
    private var updateHeading: NSMenuItem!
    private var downloadMenuItem: NSMenuItem!
    private var autoUpdateItems: [NSMenuItem] = []
    private var activityTimer: Timer?
    private var polling = false
    private var latestActivity: ActivityInfo?
    private var updateBusy = false
    private var showUpdateResult = false
    private var availableUpdate: UpdateInfo?
    private let defaults = UserDefaults.standard
    private var installedVersion: String { Bundle.main.object(forInfoDictionaryKey: "PiVaultVersion") as? String ?? "2.0.0-beta.17" }
    private var acknowledgedFailures: Set<String> {
        Set(defaults.stringArray(forKey: "AcknowledgedFailureIDs") ?? [])
    }
    private var autoUpdates: Bool { defaults.bool(forKey: "AutoCheckUpdates") }
    private let statusSession: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 3
        config.timeoutIntervalForResource = 5
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        return URLSession(configuration: config)
    }()
    private var resources: URL { Bundle.main.resourceURL! }
    private var engine: URL { resources.appendingPathComponent("Engine") }
    private var python: URL { resources.appendingPathComponent("python/bin/python3") }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        defaults.register(defaults: ["AutoCheckUpdates": true, "StartMinimisedAtLogin": true])
        if let data = defaults.data(forKey: "PiVaultUpdateInfo"),
           let cached = try? JSONDecoder().decode(UpdateInfo.self, from: data),
           cached.current == installedVersion {
            availableUpdate = cached.available ? cached : nil
        }
        makeMenus()
        makeWindow()
        makeStatusMenu()
        if !CommandLine.arguments.contains("--background") || !defaults.bool(forKey: "StartMinimisedAtLogin") { showWindow() }
        start()
        activityTimer = Timer(timeInterval: 3, repeats: true) { [weak self] _ in
            self?.pollActivity()
            self?.maybeCheckUpdates()
        }
        if let timer = activityTimer { RunLoop.main.add(timer, forMode: .common) }
        maybeCheckUpdates()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showWindow()
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    @objc private func showWindow() {
        if window.isMiniaturized { window.deminiaturize(nil) }
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func makeMenus() {
        let bar = NSMenu()
        let appItem = NSMenuItem()
        bar.addItem(appItem)
        let menu = NSMenu()
        appItem.submenu = menu
        menu.addItem(withTitle: "About Pi Vault", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        menu.addItem(NSMenuItem.separator())
        let open = menu.addItem(withTitle: "Show Pi Vault", action: #selector(showWindow), keyEquivalent: "1")
        open.target = self
        loginItem = menu.addItem(withTitle: "Launch Pi Vault at login", action: #selector(toggleLogin), keyEquivalent: "")
        loginItem.target = self
        minimisedItem = menu.addItem(withTitle: "Start minimised at login", action: #selector(toggleMinimised), keyEquivalent: "")
        minimisedItem.target = self
        minimisedItem.state = defaults.bool(forKey: "StartMinimisedAtLogin") ? .on : .off
        let updates = menu.addItem(withTitle: "Check for Updates…", action: #selector(checkUpdates), keyEquivalent: "")
        updates.target = self
        let auto = menu.addItem(withTitle: "Automatically check for updates", action: #selector(toggleAutoUpdates), keyEquivalent: "")
        auto.target = self
        auto.state = autoUpdates ? .on : .off
        autoUpdateItems.append(auto)
        let stop = menu.addItem(withTitle: "Stop Backup Service and Quit…", action: #selector(stopAndQuit), keyEquivalent: "")
        stop.target = self
        menu.addItem(NSMenuItem.separator())
        menu.addItem(withTitle: "Quit Pi Vault (keep backups running)", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")

        let editItem = NSMenuItem()
        bar.addItem(editItem)
        let edit = NSMenu(title: "Edit")
        editItem.submenu = edit
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")

        let devices = NSMenuItem()
        bar.addItem(devices)
        let dm = NSMenu(title: "Devices")
        devices.submenu = dm
        let connect = dm.addItem(withTitle: "Connect a Raspberry Pi…", action: #selector(connectPi), keyEquivalent: "")
        connect.target = self
        let kodi = dm.addItem(withTitle: "Connect LibreELEC…", action: #selector(connectLibreELEC), keyEquivalent: "")
        kodi.target = self

        let windowItem = NSMenuItem()
        bar.addItem(windowItem)
        let wm = NSMenu(title: "Window")
        windowItem.submenu = wm
        wm.addItem(withTitle: "Close Window", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        wm.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        NSApp.windowsMenu = wm
        NSApp.mainMenu = bar
    }

    private func makeWindow() {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        web = WKWebView(frame: .zero, configuration: config)
        web.navigationDelegate = self
        web.uiDelegate = self
        web.translatesAutoresizingMaskIntoConstraints = false
        web.isHidden = true
        let root = NSView()
        root.addSubview(web)
        status = NSTextField(wrappingLabelWithString: "Starting the local backup service…")
        status.font = .systemFont(ofSize: 16)
        status.alignment = .center
        status.maximumNumberOfLines = 0
        retry = NSButton(title: "Try Again", target: self, action: #selector(start))
        retry.bezelStyle = .rounded
        retry.isHidden = true
        let stack = NSStackView(views: [status, retry])
        stack.orientation = .vertical
        stack.spacing = 18
        stack.alignment = .centerX
        stack.translatesAutoresizingMaskIntoConstraints = false
        root.addSubview(stack)
        NSLayoutConstraint.activate([
            web.topAnchor.constraint(equalTo: root.topAnchor), web.bottomAnchor.constraint(equalTo: root.bottomAnchor),
            web.leadingAnchor.constraint(equalTo: root.leadingAnchor), web.trailingAnchor.constraint(equalTo: root.trailingAnchor),
            stack.centerXAnchor.constraint(equalTo: root.centerXAnchor), stack.centerYAnchor.constraint(equalTo: root.centerYAnchor),
            stack.widthAnchor.constraint(lessThanOrEqualToConstant: 560),
            stack.leadingAnchor.constraint(greaterThanOrEqualTo: root.leadingAnchor, constant: 32),
            stack.trailingAnchor.constraint(lessThanOrEqualTo: root.trailingAnchor, constant: -32)
        ])
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1200, height: 800),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "Pi Vault — " + installedVersion
        window.minSize = NSSize(width: 720, height: 560)
        window.isReleasedWhenClosed = false
        window.contentView = root
        window.delegate = self
        window.center()
        window.setFrameAutosaveName("PiVaultMain")
    }

    private func run(_ command: String, completion: @escaping (Bool, String) -> Void) {
        let py = python
        let base = engine
        DispatchQueue.global(qos: .userInitiated).async {
            let p = Process()
            p.executableURL = py
            p.arguments = [base.appendingPathComponent("native_service.py").path, command]
            p.currentDirectoryURL = base
            var env = ProcessInfo.processInfo.environment
            env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            for k in Array(env.keys) where k.hasPrefix("PYTHON") && k != "PYTHONDONTWRITEBYTECODE" {
                env.removeValue(forKey: k)
            }
            p.environment = env
            let output = Pipe()
            p.standardOutput = output
            p.standardError = output
            do {
                try p.run()
                let data = output.fileHandleForReading.readDataToEndOfFile()
                p.waitUntilExit()
                let message = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                DispatchQueue.main.async { completion(p.terminationStatus == 0, message) }
            } catch {
                DispatchQueue.main.async { completion(false, error.localizedDescription) }
            }
        }
    }

    @objc private func start() {
        guard !busy else { return }
        let path = Bundle.main.bundleURL.path
        if path.hasPrefix("/Volumes/") || path.contains("/AppTranslocation/") {
            status.stringValue = "Drag Pi Vault into Applications, eject the disk image and open the installed application."
            retry.isHidden = false
            return
        }
        busy = true
        retry.isHidden = true
        status.isHidden = false
        status.stringValue = "Starting the local backup service…"
        run("start") { [weak self] ok, detail in
            guard let self = self else { return }
            self.busy = false
            self.backendReady = ok
            self.pollActivity()
            self.status.isHidden = ok
            self.retry.isHidden = ok
            self.web.isHidden = !ok
            if ok {
                self.web.load(URLRequest(url: homeURL, cachePolicy: .reloadIgnoringLocalCacheData))
                self.run("login-status") { good, result in
                    if good { self.loginEnabled = result == "on"; self.loginItem.state = self.loginEnabled ? .on : .off }
                }
            } else {
                self.status.stringValue = detail.isEmpty ? "Unable to start Pi Vault." : detail
            }
        }
    }

    @objc private func toggleMinimised() {
        let next = !defaults.bool(forKey: "StartMinimisedAtLogin")
        defaults.set(next, forKey: "StartMinimisedAtLogin")
        minimisedItem.state = next ? .on : .off
    }

    @objc private func toggleLogin() {
        guard backendReady, !busy else { return }
        busy = true
        let next = !loginEnabled
        run(next ? "login-on" : "login-off") { ok, text in
            self.busy = false
            if ok { self.loginEnabled = next; self.loginItem.state = next ? .on : .off }
            else { self.alert("Could not change startup preference", text) }
        }
    }
    private func makeStatusMenu() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        let menu = NSMenu(title: "Pi Vault")
        menu.autoenablesItems = false
        activityHeading = NSMenuItem(title: "Starting Pi Vault…", action: nil, keyEquivalent: "")
        activityHeading.isEnabled = false
        menu.addItem(activityHeading)
        // Keep these items in place so refreshing does not close an open menu.
        for _ in 0..<6 {
            let line = NSMenuItem(title: "", action: nil, keyEquivalent: "")
            line.isEnabled = false
            line.isHidden = true
            menu.addItem(line)
            activityLines.append(line)
        }
        clearWarningItem = menu.addItem(withTitle: "Clear warning", action: #selector(clearWarning), keyEquivalent: "")
        clearWarningItem.target = self
        clearWarningItem.isHidden = true
        menu.addItem(NSMenuItem.separator())
        let show = menu.addItem(withTitle: "Open Pi Vault", action: #selector(showWindow), keyEquivalent: "")
        show.target = self
        updateHeading = NSMenuItem(title: "Version " + installedVersion, action: nil, keyEquivalent: "")
        updateHeading.isEnabled = false
        menu.addItem(updateHeading)
        let check = menu.addItem(withTitle: "Check for Updates…", action: #selector(checkUpdates), keyEquivalent: "")
        check.target = self
        downloadMenuItem = menu.addItem(withTitle: "Download Update…", action: #selector(downloadUpdate), keyEquivalent: "")
        downloadMenuItem.target = self
        let auto = menu.addItem(withTitle: "Automatically check for updates", action: #selector(toggleAutoUpdates), keyEquivalent: "")
        auto.target = self
        auto.state = autoUpdates ? .on : .off
        autoUpdateItems.append(auto)
        menu.addItem(NSMenuItem.separator())
        let stop = menu.addItem(withTitle: "Stop Backup Service and Quit…", action: #selector(stopAndQuit), keyEquivalent: "")
        stop.target = self
        statusItem.menu = menu
        refreshUpdateMenu()
        refreshActivityMenu()
    }

    private func setMenuIcon(_ symbol: String, _ title: String, _ tooltip: String) {
        guard let b = statusItem?.button else { return }
        let image = NSImage(systemSymbolName: symbol, accessibilityDescription: tooltip)
        image?.isTemplate = true
        b.image = image ?? NSImage(systemSymbolName: "externaldrive", accessibilityDescription: tooltip)
        b.imagePosition = .imageLeading
        b.title = b.image == nil ? "Pi Vault " + title : title
        b.toolTip = tooltip
        b.setAccessibilityLabel(tooltip)
    }

    @objc private func clearWarning() {
        guard let a = latestActivity, !a.stopping, a.active.isEmpty, !a.failureIDs.isEmpty else { return }
        // Acknowledge only the exact failures shown in the last poll, not
        // future jobs. UserDefaults survives app exits and Mac reboots.
        defaults.set(Array(a.failureIDs).sorted(), forKey: "AcknowledgedFailureIDs")
        refreshActivityMenu()
        pollActivity()
    }

    private func refreshActivityMenu() {
        guard statusItem != nil else { return }
        var lines: [String] = []
        clearWarningItem.isHidden = true
        clearWarningItem.isEnabled = false
        if let a = latestActivity {
            let acknowledged = acknowledgedFailures
            let failed = a.unacknowledgedBackups(acknowledged)
            let restoreFailed = a.unacknowledgedRestore(acknowledged)
            if a.stopping {
                activityHeading.title = "Stopping backup service…"
                setMenuIcon("pause.circle", "", "Pi Vault: stopping")
            } else if !a.active.isEmpty {
                let current = a.active.first(where: { $0.stage != "Queued" }) ?? a.active[0]
                let queued = a.active.filter { $0.stage == "Queued" }.count
                activityHeading.title = current.kind == "restore" ? "Restoring SD card" : "Backup activity"
                let text = current.percent.map { "\($0)%" } ?? (current.stage == "Queued" ? "…" : "")
                setMenuIcon("arrow.triangle.2.circlepath", text, "Pi Vault: " + current.description)
                lines = a.active.prefix(4).map { $0.description }
                if queued > 0 { lines.append("\(queued) queued") }
                if a.overdue > 0 { lines.append("\(a.overdue) scheduled backup(s) due") }
            } else if failed > 0 || restoreFailed || a.overdue > 0 {
                activityHeading.title = a.overdue > 0 ? "Scheduled backup due" : "Check backup history"
                if a.overdue > 0 { lines.append("\(a.overdue) scheduled backup(s) waiting to run") }
                if failed > 0 { lines.append("\(failed) Pi(s) last backup failed") }
                if restoreFailed { lines.append("Last SD card restore failed") }
                if !a.failureIDs.subtracting(acknowledged).isEmpty {
                    clearWarningItem.isHidden = false
                    clearWarningItem.isEnabled = true
                }
                setMenuIcon("exclamationmark.triangle", "", "Pi Vault: " + activityHeading.title)
            } else {
                activityHeading.title = "Idle — backups ready"
                if availableUpdate != nil {
                    setMenuIcon("arrow.down.circle", "", "Pi Vault: update available")
                } else {
                    setMenuIcon("externaldrive", "", "Pi Vault: idle")
                }
            }
        } else {
            activityHeading.title = busy ? "Starting / stopping…" : "Backup service unavailable"
            setMenuIcon("exclamationmark.circle", "", "Pi Vault: " + activityHeading.title)
        }
        for (i, item) in activityLines.enumerated() {
            item.isHidden = i >= lines.count
            if i < lines.count { item.title = lines[i] }
        }
    }

    private func pollActivity() {
        guard !polling else { return }
        polling = true
        let request = URLRequest(url: activityURL, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 3)
        statusSession.dataTask(with: request) { [weak self] data, response, _ in
            let result: ActivityInfo?
            if let data = data, data.count < 65536, let http = response as? HTTPURLResponse,
               http.statusCode == 200, http.url == activityURL {
                result = try? JSONDecoder().decode(ActivityInfo.self, from: data)
            } else { result = nil }
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.polling = false
                self.latestActivity = result
                self.refreshActivityMenu()
            }
        }.resume()
    }

    @objc private func toggleAutoUpdates() {
        defaults.set(!autoUpdates, forKey: "AutoCheckUpdates")
        for item in autoUpdateItems { item.state = autoUpdates ? .on : .off }
        if autoUpdates { maybeCheckUpdates() }
    }

    private func maybeCheckUpdates() {
        guard autoUpdates, !updateBusy else { return }
        let now = Date().timeIntervalSince1970
        if defaults.string(forKey: "PiVaultLastCheckVersion") == installedVersion {
            let last = defaults.double(forKey: "PiVaultLastCheckAttempt")
            let succeeded = defaults.bool(forKey: "PiVaultLastCheckSucceeded")
            if last > 0, now >= last, now - last < (succeeded ? 86400 : 3600) { return }
        }
        performUpdateCheck(manual: false)
    }

    @objc private func checkUpdates() { performUpdateCheck(manual: true) }

    private func performUpdateCheck(manual: Bool) {
        if manual { showUpdateResult = true }
        guard !updateBusy else { return }
        updateBusy = true
        defaults.set(Date().timeIntervalSince1970, forKey: "PiVaultLastCheckAttempt")
        defaults.set(installedVersion, forKey: "PiVaultLastCheckVersion")
        defaults.set(false, forKey: "PiVaultLastCheckSucceeded")
        refreshUpdateMenu()
        run("check-updates") { [weak self] ok, text in
            guard let self = self else { return }
            self.updateBusy = false
            let manualResult = self.showUpdateResult
            self.showUpdateResult = false
            if ok, let data = text.data(using: .utf8),
               let info = try? JSONDecoder().decode(UpdateInfo.self, from: data),
               info.current == self.installedVersion {
                self.defaults.set(true, forKey: "PiVaultLastCheckSucceeded")
                self.defaults.set(data, forKey: "PiVaultUpdateInfo")
                self.availableUpdate = info.available ? info : nil
                self.refreshUpdateMenu()
                self.refreshActivityMenu()
                if manualResult {
                    if info.available { self.offerUpdate(info) }
                    else { self.alert("You're up to date", "Installed: " + self.installedVersion + "\nLatest successful installer: " + info.latest) }
                }
            } else {
                self.refreshUpdateMenu()
                if manualResult {
                    let a = NSAlert()
                    a.messageText = "Could not check for updates"
                    a.informativeText = text.isEmpty ? "GitHub is unavailable. Try again later." : String(text.prefix(500))
                    a.addButton(withTitle: "Open Builds Page")
                    a.addButton(withTitle: "Close")
                    if a.runModal() == .alertFirstButtonReturn { NSWorkspace.shared.open(releases) }
                }
            }
        }
    }

    private func refreshUpdateMenu() {
        guard updateHeading != nil else { return }
        updateHeading.title = updateBusy ? "Checking for updates…" :
            (availableUpdate.map { "Update available: " + $0.latest } ?? "Version " + installedVersion)
        downloadMenuItem.isHidden = availableUpdate == nil
        if let update = availableUpdate { downloadMenuItem.title = "Download " + update.latest + "…" }
    }

    private func offerUpdate(_ info: UpdateInfo) {
        let a = NSAlert()
        a.messageText = "Pi Vault update available"
        a.informativeText = "Installed: " + installedVersion + "\nAvailable: " + info.latest +
            "\n\nDownload through GitHub, verify the DMG checksum, finish active jobs, then use Stop Backup Service and Quit before replacing the app. Your settings and images stay in place."
        a.addButton(withTitle: "Download Update")
        a.addButton(withTitle: "Later")
        if a.runModal() == .alertFirstButtonReturn { openUpdate(info) }
    }

    @objc private func downloadUpdate() {
        guard let info = availableUpdate else { checkUpdates(); return }
        offerUpdate(info)
    }

    private func openUpdate(_ info: UpdateInfo) {
        // Only the exact public repository's artifact URL can be opened.
        guard let u = URL(string: info.download_url), u.scheme == "https", u.host == "github.com",
              u.user == nil, u.password == nil, u.port == nil, u.query == nil, u.fragment == nil,
              u.path.range(of: "^/knobby888/PiVault/actions/runs/[0-9]+/artifacts/[0-9]+$", options: .regularExpression) != nil
        else { alert("Invalid download link", "Open the verified Beta builds page manually."); return }
        NSWorkspace.shared.open(u)
    }
    @objc private func connectPi() {
        guard backendReady, !busy else { return }
        run("connect") { ok, text in if !ok { self.alert("Unable to open Pi setup", text) } }
    }
    @objc private func connectLibreELEC() {
        guard backendReady, !busy else { return }
        run("connect-libreelec") { ok, text in if !ok { self.alert("Unable to open LibreELEC setup", text) } }
    }
    @objc private func stopAndQuit() {
        guard !busy else { return }
        let choice = NSAlert()
        choice.messageText = "Stop the backup service?"
        choice.informativeText = "Scheduled backups will stop until you reopen Pi Vault or log in with startup enabled. Active jobs must finish first."
        choice.addButton(withTitle: "Stop and Quit")
        choice.addButton(withTitle: "Cancel")
        if choice.runModal() != .alertFirstButtonReturn { return }
        busy = true
        run("stop") { ok, text in
            self.busy = false
            if ok { NSApp.terminate(nil) }
            else { self.alert("Pi Vault is still running", text) }
        }
    }
    private func alert(_ title: String, _ detail: String) {
        let a = NSAlert()
        a.messageText = title
        a.informativeText = detail
        a.runModal()
    }

    private func local(_ url: URL) -> Bool {
        return url.scheme == "http" && url.host == "127.0.0.1" && url.port == 8765
    }
    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url, local(url) else {
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }
    func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        decisionHandler(navigationResponse.response.url.map(local) == true ? .allow : .cancel)
    }
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        web.isHidden = true
        status.isHidden = false
        status.stringValue = "The local dashboard is unavailable. " + error.localizedDescription
        retry.isHidden = false
    }
    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        guard let url = frame.request.url, local(url) else { completionHandler(); return }
        alert("Pi Vault", message)
        completionHandler()
    }
    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        guard let url = frame.request.url, local(url) else { completionHandler(false); return }
        let a = NSAlert()
        a.messageText = "Pi Vault"
        a.informativeText = message
        a.addButton(withTitle: "OK")
        a.addButton(withTitle: "Cancel")
        completionHandler(a.runModal() == .alertFirstButtonReturn)
    }
}

if CommandLine.arguments.contains("--self-test") {
    let r = Bundle.main.resourceURL!
    let p = Process()
    p.executableURL = r.appendingPathComponent("python/bin/python3")
    p.arguments = ["-I", "-c", "import gzip, ssl, fcntl, http.server, plistlib; print('Bundled Python OK')"]
    try p.run()
    p.waitUntilExit()
    exit(p.terminationStatus)
}
let delegate = PiVaultApp()
let application = NSApplication.shared
application.delegate = delegate
application.run()
