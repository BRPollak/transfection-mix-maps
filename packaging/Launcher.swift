import AppKit
import Foundation
import UniformTypeIdentifiers

/// A small native host for the bundled local Streamlit server.
/// Build with Swift 5 language mode for macOS 14 on Apple Silicon.
final class LauncherDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private var window: NSWindow!
    private var statusLabel: NSTextField!
    private var detailLabel: NSTextField!
    private var openButton: NSButton!
    private var logButton: NSButton!
    private var openMenuItem: NSMenuItem!
    private var helpWindow: NSWindow?
    private var child: Process?
    private var outputPipe: Pipe?
    private var logHandle: FileHandle?
    private var serverURL: URL?
    private var pendingOutput = Data()
    private let outputQueue = DispatchQueue(label: "local.mixmaps.launcher.output")
    private var quitting = false

    private let isPreview = Bundle.main.object(forInfoDictionaryKey: "MixMapsPreview") as? Bool ?? false
    private var productName: String { isPreview ? "Transfection Mix Maps Preview" : "Transfection Mix Maps" }
    private lazy var supportURL: URL = FileManager.default
        .urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        .appendingPathComponent(productName, isDirectory: true)

    private var logURL: URL { supportURL.appendingPathComponent("launcher.log") }

    func applicationDidFinishLaunching(_ notification: Notification) {
        makeMenu()
        makeWindow()
        NSApp.activate(ignoringOtherApps: true)
        do {
            try prepareLog()
            try launchServer()
        } catch {
            showFailure("The app could not start.", detail: error.localizedDescription)
        }
    }

    private func makeMenu() {
        let menuBar = NSMenu()
        let rootItem = NSMenuItem()
        menuBar.addItem(rootItem)
        let appMenu = NSMenu(title: productName)
        appMenu.autoenablesItems = false
        openMenuItem = NSMenuItem(title: "Open in Browser", action: #selector(openBrowser), keyEquivalent: "o")
        openMenuItem.target = self
        openMenuItem.isEnabled = false
        appMenu.addItem(openMenuItem)
        appMenu.addItem(NSMenuItem.separator())
        let quitItem = NSMenuItem(title: "Quit \(productName)", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        quitItem.target = NSApp
        appMenu.addItem(quitItem)
        rootItem.submenu = appMenu
        let fileMenu = NSMenu(title: "File")
        fileMenu.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        fileMenu.addItem(withTitle: "Close Window", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        menuBar.addItem(withTitle: "File", action: nil, keyEquivalent: "").submenu = fileMenu
        let editMenu = NSMenu(title: "Edit")
        editMenu.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        let find = editMenu.addItem(withTitle: "Find…", action: #selector(NSTextView.performFindPanelAction(_:)), keyEquivalent: "f")
        find.tag = NSTextFinder.Action.showFindInterface.rawValue
        menuBar.addItem(withTitle: "Edit", action: nil, keyEquivalent: "").submenu = editMenu
        let help = NSMenu(title: "Help")
        help.addItem(withTitle: "Mix Maps Help", action: #selector(showHelp), keyEquivalent: "?").target = self
        help.addItem(.separator())
        for (title, file) in [("Save Plate CSV Template…", "48-well-plate-layout.csv"),
                              ("Save Google Sheets Template…", "google-sheets-stocks-template.xlsx")] {
            let item = help.addItem(withTitle: title, action: #selector(saveTemplate(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = file
        }
        help.addItem(.separator())
        help.addItem(withTitle: "Show Launcher Log in Finder", action: #selector(showLog), keyEquivalent: "").target = self
        menuBar.addItem(withTitle: "Help", action: nil, keyEquivalent: "").submenu = help
        NSApp.mainMenu = menuBar
        NSApp.helpMenu = help
    }

    private func makeWindow() {
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 540, height: 286),
                          styleMask: [.titled, .closable, .miniaturizable],
                          backing: .buffered, defer: false)
        window.title = productName
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.center()

        let version = Bundle.main.object(forInfoDictionaryKey: "MixMapsDisplayVersion") as? String ?? "1.1.0"
        let versionLabel = NSTextField(labelWithString: "\(productName) · Version \(version)")
        versionLabel.font = .systemFont(ofSize: 14, weight: .semibold)
        let appIcon = NSImageView()
        appIcon.setAccessibilityElement(false)
        appIcon.image = NSApp.applicationIconImage
        appIcon.imageScaling = .scaleProportionallyUpOrDown
        appIcon.widthAnchor.constraint(equalToConstant: 36).isActive = true
        appIcon.heightAnchor.constraint(equalToConstant: 36).isActive = true
        let identity = NSStackView(views: [appIcon, versionLabel])
        identity.orientation = .horizontal
        identity.alignment = .centerY
        identity.spacing = 10

        statusLabel = NSTextField(wrappingLabelWithString: "Starting your local app…")
        statusLabel.font = .systemFont(ofSize: 22, weight: .semibold)
        detailLabel = NSTextField(wrappingLabelWithString: "Your browser will open as soon as the app is ready.")
        detailLabel.font = .systemFont(ofSize: 14)
        detailLabel.isSelectable = true

        openButton = NSButton(title: "Open in browser", target: self, action: #selector(openBrowser))
        openButton.bezelStyle = .rounded
        openButton.isEnabled = false
        let helpButton = NSButton(title: "Help", target: self, action: #selector(showHelp))
        logButton = NSButton(title: "Show log in Finder", target: self, action: #selector(showLog))
        logButton.isHidden = true
        let quitButton = NSButton(title: "Quit", target: NSApp, action: #selector(NSApplication.terminate(_:)))
        quitButton.bezelStyle = .rounded
        let buttons = NSStackView(views: [openButton, helpButton, logButton, quitButton])
        buttons.orientation = .horizontal
        buttons.spacing = 10

        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .vertical)
        let stack = NSStackView(views: [identity, statusLabel, detailLabel, spacer, buttons])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 14
        stack.translatesAutoresizingMaskIntoConstraints = false
        let content = window.contentView!
        content.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 24),
            stack.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -24),
            stack.topAnchor.constraint(equalTo: content.topAnchor, constant: 24),
            stack.bottomAnchor.constraint(equalTo: content.bottomAnchor, constant: -24),
            statusLabel.widthAnchor.constraint(equalTo: stack.widthAnchor),
            detailLabel.widthAnchor.constraint(equalTo: stack.widthAnchor),
        ])
        window.makeKeyAndOrderFront(nil)
    }

    @objc private func showHelp() {
        if let helpWindow {
            helpWindow.makeKeyAndOrderFront(nil)
            return
        }
        guard let resources = Bundle.main.resourceURL,
              let text = try? String(contentsOf: resources.appendingPathComponent("app/HELP.md"), encoding: .utf8) else {
            NSApp.presentError(launchError("Could not read the bundled help. Reopen a complete copy of \(productName)."))
            return
        }
        let panel = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 660, height: 490),
                             styleMask: [.titled, .closable, .resizable], backing: .buffered, defer: false)
        panel.isReleasedWhenClosed = false
        panel.title = "\(productName) Help"
        panel.contentMinSize = NSSize(width: 320, height: 200)
        let scroll = NSTextView.scrollableTextView()
        let view = scroll.documentView as! NSTextView
        view.isEditable = false
        view.isSelectable = true
        view.usesFindBar = true
        view.setAccessibilityLabel("Mix Maps Help")
        view.textContainerInset = NSSize(width: 16, height: 16)
        // HELP.md uses two heading levels and soft-wrapped paragraphs.
        // Let the native view wrap to the width chosen by the reader.
        let guide = NSMutableAttributedString()
        for block in text.components(separatedBy: "\n\n") where !block.isEmpty {
            let style = NSMutableParagraphStyle()
            style.paragraphSpacing = 12
            style.lineSpacing = 3
            style.headerLevel = block.hasPrefix("# ") ? 1 : (block.hasPrefix("## ") ? 2 : 0)
            let size: CGFloat = style.headerLevel == 1 ? 24 : (style.headerLevel == 2 ? 19 : 16)
            let font = NSFont.systemFont(ofSize: size, weight: style.headerLevel > 0 ? .semibold : .regular)
            let content = block.dropFirst(style.headerLevel > 0 ? style.headerLevel + 1 : 0)
                .split(separator: "\n").joined(separator: " ")
            guide.append(NSAttributedString(string: content + "\n", attributes: [
                .font: font, .foregroundColor: NSColor.textColor, .paragraphStyle: style,
            ]))
        }
        view.textStorage?.setAttributedString(guide)
        panel.contentView = scroll
        panel.initialFirstResponder = view
        panel.center()
        helpWindow = panel
        panel.makeKeyAndOrderFront(nil)
    }

    @objc private func saveTemplate(_ sender: NSMenuItem) {
        guard let file = sender.representedObject as? String, let resources = Bundle.main.resourceURL else { return }
        let source = resources.appendingPathComponent("app/examples").appendingPathComponent(file)
        let panel = NSSavePanel()
        panel.message = "Save a copy of the template"
        panel.nameFieldStringValue = file
        if let type = UTType(filenameExtension: source.pathExtension) {
            panel.allowedContentTypes = [type]
        }
        guard panel.runModal() == .OK, let destination = panel.url else { return }
        do {
            try Data(contentsOf: source).write(to: destination, options: .atomic)
            NSWorkspace.shared.activateFileViewerSelecting([destination])
        } catch {
            NSApp.presentError(error)
        }
    }

    @objc private func showLog() {
        guard FileManager.default.fileExists(atPath: logURL.path) else {
            NSApp.presentError(launchError("The launcher log is unavailable at \(logURL.path)."))
            return
        }
        NSWorkspace.shared.activateFileViewerSelecting([logURL])
    }

    private func announce(_ message: String) {
        NSAccessibility.post(element: window!, notification: .announcementRequested, userInfo: [
            .announcement: message, .priority: NSAccessibilityPriorityLevel.medium.rawValue,
        ])
    }

    private func prepareLog() throws {
        let manager = FileManager.default
        try manager.createDirectory(at: supportURL, withIntermediateDirectories: true,
                                    attributes: [.posixPermissions: 0o700])
        try manager.setAttributes([.posixPermissions: 0o700], ofItemAtPath: supportURL.path)
        if !manager.fileExists(atPath: logURL.path) {
            guard manager.createFile(atPath: logURL.path, contents: nil,
                                     attributes: [.posixPermissions: 0o600]) else {
                throw launchError("Could not create the local launcher log at \(logURL.path).")
            }
        }
        try manager.setAttributes([.posixPermissions: 0o600], ofItemAtPath: logURL.path)
        let handle = try FileHandle(forWritingTo: logURL)
        try handle.seekToEnd()
        try handle.write(contentsOf: Data("\n--- Launch \(ISO8601DateFormatter().string(from: Date())) ---\n".utf8))
        logHandle = handle
    }

    private func launchServer() throws {
        guard let resources = Bundle.main.resourceURL else {
            throw launchError("The app bundle is incomplete. Reopen a complete copy of \(productName).")
        }
        let runtime = resources.appendingPathComponent("runtime", isDirectory: true)
        let python = runtime.appendingPathComponent("bin/python3")
        let appDirectory = resources.appendingPathComponent("app", isDirectory: true)
        let script = appDirectory.appendingPathComponent("launch.py")
        let manager = FileManager.default
        guard manager.isExecutableFile(atPath: python.path), manager.fileExists(atPath: script.path) else {
            throw launchError("A bundled app file is missing. Reopen a complete copy of \(productName).")
        }

        var environment = ProcessInfo.processInfo.environment
        // Use only bundled Python packages, regardless of the user's shell setup.
        environment.removeValue(forKey: "PYTHONPATH")
        environment.removeValue(forKey: "VIRTUAL_ENV")
        environment["PYTHONHOME"] = runtime.path
        environment["PYTHONNOUSERSITE"] = "1"
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        environment["PYTHONUNBUFFERED"] = "1"
        environment["MIXMAP_STATE_DIR"] = supportURL.appendingPathComponent("local_state", isDirectory: true).path
        environment["MIXMAP_PREVIEW"] = isPreview ? "1" : "0"
        environment["STREAMLIT_SERVER_FILE_WATCHER_TYPE"] = "none"
        environment["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] = "false"
        environment["STREAMLIT_SERVER_RUN_ON_SAVE"] = "false"
        environment["STREAMLIT_SERVER_HEADLESS"] = "true"

        let process = Process()
        process.executableURL = python
        process.arguments = [script.path, "--no-browser"]
        process.currentDirectoryURL = appDirectory
        process.environment = environment
        process.standardInput = FileHandle.nullDevice
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = pipe
        outputPipe = pipe
        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty else {
                handle.readabilityHandler = nil
                return
            }
            self?.outputQueue.async { [weak self] in self?.receiveOutput(data) }
        }
        process.terminationHandler = { [weak self] completed in
            DispatchQueue.main.async { [weak self] in
                self?.serverExited(status: completed.terminationStatus)
            }
        }
        child = process
        try process.run()
    }

    /// Runs only on outputQueue; complete lines can span multiple pipe reads.
    private func receiveOutput(_ data: Data) {
        try? logHandle?.write(contentsOf: data)
        pendingOutput.append(data)
        while let newline = pendingOutput.firstIndex(of: 10) {
            let line = String(decoding: pendingOutput[..<newline], as: UTF8.self)
            pendingOutput.removeSubrange(...newline)
            guard let marker = line.range(of: "ready: http://127.0.0.1:") else { continue }
            let candidate = String(line[marker.lowerBound...].dropFirst("ready: ".count))
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard let url = URL(string: candidate), url.scheme == "http",
                  url.host == "127.0.0.1", let port = url.port, (1...65535).contains(port) else { continue }
            DispatchQueue.main.async { [weak self] in self?.serverReady(at: url) }
        }
        // Keep a malformed/no-newline log message from growing memory indefinitely.
        if pendingOutput.count > 65536 { pendingOutput.removeAll(keepingCapacity: true) }
    }

    private func serverReady(at url: URL) {
        guard !quitting, child?.isRunning == true, serverURL == nil else { return }
        serverURL = url
        statusLabel.stringValue = "Your app is ready."
        detailLabel.stringValue = "Work in your browser. You can minimize this window. Quit ends your session." +
            (isPreview ? "\nThis preview keeps its own sign-in and settings." : "")
        openButton.isEnabled = true
        openMenuItem.isEnabled = true
        announce("\(productName) is ready. Opening your browser.")
        openBrowser()
    }

    @objc private func openBrowser() {
        guard let url = serverURL, !quitting else { return }
        if !NSWorkspace.shared.open(url) {
            detailLabel.stringValue = "Open this address in your browser:\n\(url.absoluteString)"
            announce(detailLabel.stringValue)
        }
    }

    private func serverExited(status: Int32) {
        serverURL = nil
        openButton.isEnabled = false
        openMenuItem.isEnabled = false
        if quitting {
            NSApp.reply(toApplicationShouldTerminate: true)
        } else {
            showFailure("The local app has stopped.",
                        detail: status == 0 ? "Quit and reopen the app to start it again."
                            : "Quit and reopen the app to try again. The local server exited with code \(status).")
        }
    }

    private func showFailure(_ title: String, detail: String) {
        statusLabel.stringValue = title
        let hasLog = FileManager.default.fileExists(atPath: logURL.path)
        logButton.isHidden = !hasLog
        detailLabel.stringValue = detail + (hasLog ? "\n\nLauncher log\n\(logURL.path)" : "")
        outputQueue.async { [weak self] in
            try? self?.logHandle?.write(contentsOf: Data("Launcher: \(title) \(detail)\n".utf8))
        }
        window.setContentSize(NSSize(width: 540, height: 360))
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        announce("\(title) \(detail)")
    }

    private func launchError(_ message: String) -> NSError {
        NSError(domain: "TransfectionMixMaps.Launcher", code: 1,
                userInfo: [NSLocalizedDescriptionKey: message])
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let process = child, process.isRunning else { return .terminateNow }
        if !quitting {
            quitting = true
            statusLabel.stringValue = "Stopping the local app…"
            detailLabel.stringValue = "The app will close after its local server has stopped."
            openButton.isEnabled = false
            openMenuItem.isEnabled = false
            // launch.py handles SIGTERM and waits for its Streamlit child to exit.
            process.terminate()
        }
        return .terminateLater
    }

    func applicationWillTerminate(_ notification: Notification) {
        outputPipe?.fileHandleForReading.readabilityHandler = nil
        outputQueue.sync {
            try? logHandle?.synchronize()
            try? logHandle?.close()
        }
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        guard child?.isRunning == true, !quitting else {
            if !quitting { NSApp.terminate(nil) }
            return false
        }
        let alert = NSAlert()
        alert.messageText = "Keep \(productName) running?"
        alert.informativeText = "Keep Running minimizes this window so you can keep working in your browser. Quitting ends the session and discards unsaved previews."
        alert.addButton(withTitle: "Keep Running")
        alert.addButton(withTitle: "Quit").hasDestructiveAction = true
        alert.addButton(withTitle: "Cancel")
        alert.beginSheetModal(for: sender) { response in
            if response == .alertSecondButtonReturn {
                NSApp.terminate(nil)
            } else if response == .alertFirstButtonReturn, self.child?.isRunning == true {
                sender.miniaturize(nil)
            }
        }
        return false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if window.isMiniaturized { window.deminiaturize(nil) }
        window.makeKeyAndOrderFront(nil)
        return true
    }
}

let application = NSApplication.shared
let delegate = LauncherDelegate()
application.delegate = delegate
application.setActivationPolicy(.regular)
application.run()
