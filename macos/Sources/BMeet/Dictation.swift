// Dictation: what voxtype's daemon and bmeet-dictate do on Linux.
//
// The engine is the same as on Linux: `npu-transcribe --dictate` (GigaAM for Russian, Whisper
// for other languages, both on the Neural Engine), which takes commands on stdin and tells the
// text as it changes on stdout. It runs as BMeet.app's child, so its recorder (bmeet-record,
// the microphone) is part of BMeet for macOS's permission. It stays loaded between dictations
// and is ended after ~/.config/bmeet/unload-after minutes without one (Settings → General →
// Free memory after; 0: right after each dictation), and when dictation is turned off.
//
// While you speak, a small panel at the bottom of the screen shows the words (underlined while
// they may still change); it never takes the keyboard focus, so the text goes where you were
// typing. Where the island around the camera shows (Island.swift), it shows them instead, and the
// panel stays hidden. When you stop, the text is pasted there (the clipboard, then ⌘V; your clipboard is
// put back once the app has read it), or only copied with the clipboard shortcut. Pasting needs
// the Accessibility permission for BMeet: without it the text stays on the clipboard.

import AppKit
import ApplicationServices
import AVFoundation
import Foundation

let MAX_DICTATION: TimeInterval = 5 * 60     // as voxtype: a forgotten dictation ends by itself

final class Dictation {
    enum State: String { case idle, recording, transcribing }

    private(set) var state: State = .idle { didSet { onChange(state); writeState() } }
    var onChange: (State) -> Void = { _ in }
    var notify: (String, String) -> Void = { _, _ in }

    /// The island shows the words now, not the panel (AppDelegate: the island shows on this Mac).
    var useIsland: () -> Bool = { false }
    /// The words changed (the island shows them).
    var onWords: () -> Void = {}

    private var engine: Process?
    private var input: FileHandle?
    private var generation = 0      // which engine's output counts (a new engine: not the last one's)
    /// Dictations you cancelled whose end has not come yet: the engine ends each with one "done",
    /// "cancelled" or "error" (a cancel while it transcribes still gets the "done"). Those, and
    /// the text before them, are not for the dictation that runs now.
    private var stale = 0
    private var buffer = Data()
    private(set) var clipboardOnly = false
    private var idleTimer: Timer?
    private var maxTimer: Timer?
    private let panel = DictationPanel()
    /// The words so far: final, and the draft after them that may still change.
    private(set) var final = ""
    private(set) var draft = ""
    /// This dictation's own language: what Settings said when it started, and for "auto" ("AUTO"
    /// shows) the one the engine picked as soon as it said so. The panel and the island read this.
    private(set) var language = Settings.language
    /// The language of your last dictation that was sure (a language you chose, or one the engine was
    /// sure of), for the engine to take when it is not sure (kept while BMeet.app runs).
    private static var lastLanguage: String?

    init() { writeState() }

    /// How often the panel was shown (or would have been, in a check).
    var panelShown: Int { panel.shown }

    /// The engine runs (a check).
    var hasEngine: Bool { engine?.isRunning == true }

    /// The words where they go now: the island, or the panel at the bottom of the screen.
    private func display() {
        if useIsland() {
            panel.hide()
        } else {
            panel.show(final: final, draft: draft, listening: state == .recording, live: Settings.liveText, language: language)
        }
        onWords()
    }

    /// The island came or went (its switch, the screens): the words move to where they go now.
    func redisplay() {
        guard state != .idle else { return }
        display()
    }

    private func writeState() {
        Paths.write(state.rawValue, to: Paths.runtime.appendingPathComponent("state"))
    }

    // MARK: commands

    func toggle(clipboard: Bool) {
        switch state {
        case .idle: if starting { stop() } else { start(clipboard: clipboard) }
        case .recording: stop()
        case .transcribing: break
        }
    }

    /// BMeet asked for the microphone and has not been answered: a stop (a release of the held
    /// shortcut, a second press) ends the start, so no dictation begins that nobody wants.
    private(set) var starting = false
    private var startToken = 0

    func start(clipboard: Bool) {
        guard state == .idle, !starting else { return }
        starting = true
        startToken += 1
        let token = startToken
        Microphone.ask { [weak self] allowed in
            guard let self, self.starting, self.startToken == token else { return }
            self.starting = false
            guard allowed else {
                self.notify(L("Dictation needs the microphone"),
                            L("Allow BMeet in System Settings → Privacy & Security → Microphone."))
                if !Checks.active { NSWorkspace.shared.open(Microphone.settings) }
                return
            }
            self.record(clipboard: clipboard)
        }
    }

    private func record(clipboard: Bool) {
        guard state == .idle else { return }
        clipboardOnly = clipboard
        final = ""
        draft = ""
        language = Settings.language
        if engine?.isRunning != true, !startEngine() { return }
        var start: [String: Any] = ["language": language]   // (the engine switches models when the language changes)
        if language == Settings.automatic {   // (it chooses among your languages; the last one's the way out when it is not sure)
            let on = Settings.languages
            start["languages"] = on
            if let last = Dictation.lastLanguage, on.contains(last) { start["fallback"] = last }
        } else {
            Dictation.lastLanguage = language
        }
        send(["start": start])
        state = .recording
        display()
        idleTimer?.invalidate()
        maxTimer?.invalidate()
        maxTimer = Timer.scheduledTimer(withTimeInterval: MAX_DICTATION, repeats: false) { [weak self] _ in self?.stop() }
    }

    func stop() {
        if starting { starting = false }
        guard state == .recording else { return }
        maxTimer?.invalidate()
        send(["stop": [:]])
        state = .transcribing
        display()
    }

    func cancel() {
        starting = false
        guard state != .idle else { return }
        send(["cancel": [:]])
        if engine != nil { stale += 1 }
        finish()
    }

    private func finish() {
        maxTimer?.invalidate()
        panel.hide()
        state = .idle
        scheduleIdle()
    }

    /// The engine (and its model) goes after unload-after minutes without a dictation; with 0, now.
    func scheduleIdle() {
        idleTimer?.invalidate()
        guard state == .idle, engine != nil else { return }
        let idle = TimeInterval(Settings.unloadAfter * 60)
        if idle == 0 {
            stopEngine()
            return
        }
        idleTimer = Timer.scheduledTimer(withTimeInterval: idle, repeats: false) { [weak self] _ in
            self?.stopEngine()
        }
    }

    /// The language changed (bmeet-ctl lang): the next dictation loads its model (the engine keeps one).
    func languageChanged(_ language: String) {}

    // MARK: the engine

    /// false (and a notification) when npu-transcribe cannot be started.
    private func startEngine() -> Bool {
        stopEngine()
        generation += 1
        let gen = generation
        buffer = Data()
        stale = 0
        let p = Process()
        p.executableURL = Paths.python
        // (no --language: the engine then loads the model at the first "start", after it has started
        // recording, so what you say while it loads is kept)
        p.arguments = ["-I", Paths.transcribe.path, "--dictate"]
        let stdin = Pipe(), stdout = Pipe()
        p.standardInput = stdin
        p.standardOutput = stdout
        try? FileManager.default.createDirectory(at: Paths.logs, withIntermediateDirectories: true)
        let logURL = Paths.logs.appendingPathComponent("dictation.log")
        if !FileManager.default.fileExists(atPath: logURL.path) { FileManager.default.createFile(atPath: logURL.path, contents: nil) }
        if let log = try? FileHandle(forWritingTo: logURL) {
            log.seekToEndOfFile()
            p.standardError = log
        }
        stdout.fileHandleForReading.readabilityHandler = { [weak self] h in
            let data = h.availableData
            if data.isEmpty {   // (the engine has ended: else macOS calls this again and again)
                h.readabilityHandler = nil
                try? h.close()
                return
            }
            DispatchQueue.main.async {
                guard let self, self.generation == gen else { return }
                self.received(data)
            }
        }
        p.terminationHandler = { [weak self] proc in
            DispatchQueue.main.async {
                guard let self, self.engine === proc else { return }
                self.engine = nil
                try? self.input?.close()
                self.input = nil
                if self.state != .idle {
                    self.notify(L("Dictation stopped"), L("The speech engine ended (see ~/Library/Logs/BMeet/dictation.log)."))
                    self.finish()
                }
            }
        }
        do {
            try p.run()
            engine = p
            input = stdin.fileHandleForWriting
            return true
        } catch {
            stdout.fileHandleForReading.readabilityHandler = nil
            input = nil
            notify(L("Dictation failed"), L("Could not start npu-transcribe: %@", error.localizedDescription))
            return false
        }
    }

    func stopEngine() {
        guard let p = engine else { return }
        engine = nil
        try? input?.close()     // (the engine ends when its stdin closes)
        input = nil
        DispatchQueue.global().asyncAfter(deadline: .now() + 3) { if p.isRunning { p.terminate() } }
    }

    private func send(_ cmd: [String: Any]) {
        guard var data = try? JSONSerialization.data(withJSONObject: cmd) else { return }
        data.append(10)
        try? input?.write(contentsOf: data)   // (an engine that has ended: an error, not a crash)
    }

    private func received(_ data: Data) {
        if data.isEmpty { return }
        buffer.append(data)
        while let nl = buffer.firstIndex(of: 10) {
            let line = buffer[buffer.startIndex..<nl]
            buffer.removeSubrange(buffer.startIndex...nl)
            guard let ev = (try? JSONSerialization.jsonObject(with: line)) as? [String: Any] else { continue }
            handle(ev)
        }
    }

    private func handle(_ ev: [String: Any]) {
        if stale > 0 {      // (a dictation you cancelled: its text, then its end)
            if ev["error"] != nil || ev["done"] != nil || ev["cancelled"] != nil { stale -= 1 }
            return
        }
        if let error = ev["error"] as? String {
            notify(L("Dictation failed"), error)
            finish()
        } else if ev["done"] != nil {
            guard state == .transcribing else { return }   // (nobody waits for this text any more)
            let text = (ev["text"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            finish()
            if !text.isEmpty { deliver(text) }
        } else if let picked = ev["language"] as? String, ev["detected"] != nil {
            language = picked
            if ev["sure"] as? Bool == true { Dictation.lastLanguage = picked }
            if state != .idle { display() }
        } else if ev["cancelled"] != nil {
            finish()
        } else if let f = ev["final"] as? String {
            final = f
            draft = ev["draft"] as? String ?? ""
            if state != .idle { display() }
        }
    }

    // MARK: the text into the app you were in

    private func deliver(_ text: String) {
        guard !Checks.active else { return }   // (a check's stand-in engine hears nothing; still, never the clipboard)
        let board = NSPasteboard.general
        if clipboardOnly {
            board.clearContents()
            board.setString(text, forType: .string)
            notify(L("Dictation copied"), String(text.prefix(120)))
            return
        }
        guard AXIsProcessTrusted() else {
            board.clearContents()
            board.setString(text, forType: .string)
            let options = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
            _ = AXIsProcessTrustedWithOptions(options)
            notify(L("Dictation copied: press ⌘V"),
                   L("To paste by itself, allow BMeet in System Settings → Privacy & Security → Accessibility."))
            return
        }
        Paste.paste(text)
    }
}

/// The Microphone permission, BMeet's (the recorders run as its children). Without it macOS gives
/// the recorder silence, not an error, so BMeet looks before it records.
enum Microphone {
    static let settings = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone")!

    /// Can macOS ask? Only for BMeet.app (its Info.plist says what for), not a bare executable.
    private static var askable: Bool {
        Bundle.main.object(forInfoDictionaryKey: "NSMicrophoneUsageDescription") != nil
    }

    /// You said no, or a profile forbids it. (Never asked is not denied: macOS asks then.)
    static var denied: Bool {
        guard askable else { return false }
        let status = AVCaptureDevice.authorizationStatus(for: .audio)
        return status == .denied || status == .restricted
    }

    /// A check answers the question itself, when it likes (never a question to the person).
    static var askForCheck: ((@escaping (Bool) -> Void) -> Void)?

    /// done(allowed) on the main thread, asking you first if you were never asked.
    static func ask(_ done: @escaping (Bool) -> Void) {
        if let askForCheck { return askForCheck(done) }
        guard askable, AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined else {
            done(!denied)
            return
        }
        AVCaptureDevice.requestAccess(for: .audio) { ok in
            DispatchQueue.main.async { done(ok) }
        }
    }
}

enum Paste {
    /// Clipboard managers leave items with these alone (nspasteboard.org): the text only passes through.
    static let markers = [NSPasteboard.PasteboardType("org.nspasteboard.TransientType"),
                          NSPasteboard.PasteboardType("org.nspasteboard.AutoGeneratedType")]
    /// The text of the last paste, until the next one (the pasteboard asks it for the text).
    private static var current: PasteText?

    /// Put `text` on the clipboard, press ⌘V in the front app (once ⌃, ⌥ and ⇧ are up, for 1 s at
    /// most), then give the clipboard back.
    static func paste(_ text: String) {
        let board = NSPasteboard.general
        let saved: [NSPasteboardItem] = (board.pasteboardItems ?? []).map { item in
            let copy = NSPasteboardItem()
            for type in item.types { if let d = item.data(forType: type) { copy.setData(d, forType: type) } }
            return copy
        }
        // The text goes to the app when it reads it (so BMeet knows when that was), on this Mac
        // only (not to your other devices by Universal Clipboard), marked for clipboard managers.
        let provider = PasteText(text)
        Paste.current = provider
        let item = NSPasteboardItem()
        item.setDataProvider(provider, forTypes: [.string])
        for m in markers { item.setData(Data(), forType: m) }
        _ = board.prepareForNewContents(with: .currentHostOnly)
        board.writeObjects([item])
        let ours = board.changeCount
        // After a hold, ⌃ and ⌥ may still be down: ⌘V goes once they are up (PushToTalk.swift).
        ModifierWait.run(flags: { CGEventSource.flagsState(.combinedSessionState) }) { _, _ in
            let source = CGEventSource(stateID: .combinedSessionState)
            let v: CGKeyCode = 0x09
            let down = CGEvent(keyboardEventSource: source, virtualKey: v, keyDown: true)
            let up = CGEvent(keyboardEventSource: source, virtualKey: v, keyDown: false)
            down?.flags = .maskCommand
            up?.flags = .maskCommand
            down?.post(tap: .cghidEventTap)
            up?.post(tap: .cghidEventTap)
            restore(saved, unless: ours, read: provider, since: Date())
        }
    }

    /// The clipboard is yours again 0.5 s after the app has read the text (1 s after ⌘V at the
    /// earliest; a busy app may take longer), or after 5 s if it never does (it took no paste),
    /// unless something else changed it meanwhile.
    private static func restore(_ saved: [NSPasteboardItem], unless ours: Int, read provider: PasteText, since posted: Date) {
        let now = Date()
        let read = provider.read.map { now.timeIntervalSince($0) >= 0.5 } ?? false
        guard now.timeIntervalSince(posted) >= 5 || (read && now.timeIntervalSince(posted) >= 1) else {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                Paste.restore(saved, unless: ours, read: provider, since: posted)
            }
            return
        }
        let board = NSPasteboard.general
        guard board.changeCount == ours, !saved.isEmpty else { return }
        board.clearContents()
        board.writeObjects(saved)
    }
}

/// The dictated text, handed to the pasteboard when an app reads it (and when that was).
final class PasteText: NSObject, NSPasteboardItemDataProvider {
    let text: String
    private(set) var read: Date?

    init(_ text: String) {
        self.text = text
        super.init()
    }

    func pasteboard(_ pasteboard: NSPasteboard?, item: NSPasteboardItem, provideDataForType type: NSPasteboard.PasteboardType) {
        item.setString(text, forType: type)
        if read == nil { read = Date() }
    }
}

/// The panel at the bottom of the screen: the words as you say them, where the island around the
/// camera does not show. It floats over every app and desktop (full-screen ones too), ignores the
/// mouse and never becomes the key window.
final class DictationPanel {
    private var window: NSPanel?
    private let label = NSTextField(labelWithString: "")
    private let status = NSTextField(labelWithString: "")
    private let dot = NSView()

    private func make() -> NSPanel {
        let panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 640, height: 64),
                            styleMask: [.nonactivatingPanel, .borderless], backing: .buffered, defer: true)
        panel.level = .statusBar
        panel.isFloatingPanel = true
        panel.hidesOnDeactivate = false
        panel.ignoresMouseEvents = true
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = true
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        let effect = NSVisualEffectView()
        effect.material = .hudWindow
        effect.state = .active
        effect.blendingMode = .behindWindow
        effect.wantsLayer = true
        effect.layer?.cornerRadius = 16
        effect.layer?.borderWidth = 0.5
        effect.layer?.borderColor = NSColor.separatorColor.cgColor
        effect.layer?.masksToBounds = true
        panel.contentView = effect
        dot.wantsLayer = true
        dot.layer?.backgroundColor = NSColor.systemRed.cgColor
        dot.layer?.cornerRadius = 5
        status.font = .systemFont(ofSize: 10, weight: .semibold)
        status.textColor = .secondaryLabelColor
        label.font = .systemFont(ofSize: 15)
        label.lineBreakMode = .byTruncatingHead
        label.maximumNumberOfLines = 2
        label.cell?.truncatesLastVisibleLine = true
        for v in [dot, status, label] {
            v.translatesAutoresizingMaskIntoConstraints = false
            effect.addSubview(v)
        }
        NSLayoutConstraint.activate([
            dot.widthAnchor.constraint(equalToConstant: 10), dot.heightAnchor.constraint(equalToConstant: 10),
            dot.leadingAnchor.constraint(equalTo: effect.leadingAnchor, constant: 16),
            dot.topAnchor.constraint(equalTo: effect.topAnchor, constant: 13),
            status.leadingAnchor.constraint(equalTo: dot.trailingAnchor, constant: 8),
            status.centerYAnchor.constraint(equalTo: dot.centerYAnchor),
            label.leadingAnchor.constraint(equalTo: effect.leadingAnchor, constant: 16),
            label.trailingAnchor.constraint(equalTo: effect.trailingAnchor, constant: -16),
            label.topAnchor.constraint(equalTo: status.bottomAnchor, constant: 4),
            label.bottomAnchor.constraint(lessThanOrEqualTo: effect.bottomAnchor, constant: -10),
        ])
        return panel
    }

    /// A check never shows it: it only counts how often it would have been shown.
    static var offScreen = false
    private(set) var shown = 0

    func show(final: String, draft: String, listening: Bool, live: Bool, language: String) {
        shown += 1
        if DictationPanel.offScreen { return }
        let panel = window ?? make()
        window = panel
        let text = listening ? L("Listening…") : L("Transcribing…")
        status.stringValue = text.uppercased(with: Interface.locale) + "  ·  " + Interface.shortLanguage(language)
        dot.layer?.backgroundColor = (listening ? NSColor.systemRed : NSColor.systemOrange).cgColor
        // (a slow pulse while it listens, as macOS's own recording indicators do)
        if listening, dot.layer?.animation(forKey: "pulse") == nil {
            let pulse = CABasicAnimation(keyPath: "opacity")
            pulse.fromValue = 1.0
            pulse.toValue = 0.35
            pulse.duration = 0.8
            pulse.autoreverses = true
            pulse.repeatCount = .infinity
            dot.layer?.add(pulse, forKey: "pulse")
        } else if !listening {
            dot.layer?.removeAnimation(forKey: "pulse")
        }
        let shown = NSMutableAttributedString()
        if live {
            shown.append(NSAttributedString(string: final, attributes: [.foregroundColor: NSColor.labelColor]))
            if !draft.isEmpty {
                shown.append(NSAttributedString(string: (final.isEmpty ? "" : " ") + draft, attributes: [
                    .foregroundColor: NSColor.secondaryLabelColor,
                    .underlineStyle: NSUnderlineStyle.single.rawValue,
                ]))
            }
        }
        label.attributedStringValue = shown
        label.isHidden = shown.length == 0
        let height: CGFloat = shown.length == 0 ? 36 : 74
        if let screen = NSScreen.main {
            let width = min(680, screen.visibleFrame.width - 80)
            let frame = NSRect(x: screen.visibleFrame.midX - width / 2, y: screen.visibleFrame.minY + 48,
                               width: width, height: height)
            panel.setFrame(frame, display: true)
        }
        panel.orderFrontRegardless()
    }

    func hide() { window?.orderOut(nil) }
}
