import AppKit
import WebKit

private let homeURL = URL(string: "http://127.0.0.1:8765/")!
private let releases = URL(string: "https://github.com/knobby888/PiVault/actions/workflows/mac-beta.yml")!

final class PiVaultApp: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate {
    private var window: NSWindow!
    private var web: WKWebView!
    private var status: NSTextField!
    private var retry: NSButton!
    private var busy = false
    private var loginEnabled = false
    private var loginItem: NSMenuItem!
    private var backendReady = false
    private var resources: URL { Bundle.main.resourceURL! }
    private var engine: URL { resources.appendingPathComponent("Engine") }
    private var python: URL { resources.appendingPathComponent("python/bin/python3") }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        makeMenus()
        makeWindow()
        showWindow()
        start()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showWindow()
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    @objc private func showWindow() {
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
        loginItem = menu.addItem(withTitle: "Start backups at login", action: #selector(toggleLogin), keyEquivalent: "")
        loginItem.target = self
        let updates = menu.addItem(withTitle: "Check for Updates…", action: #selector(checkUpdates), keyEquivalent: "")
        updates.target = self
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
        window.title = "Pi Vault — Beta"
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
    @objc private func checkUpdates() { NSWorkspace.shared.open(releases) }
    @objc private func connectPi() {
        guard backendReady, !busy else { return }
        run("connect") { ok, text in if !ok { self.alert("Unable to open Pi setup", text) } }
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
