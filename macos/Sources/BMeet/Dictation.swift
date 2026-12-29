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
// typing. When you stop, the text is pasted there (the clipboard, then ⌘V; your clipboard is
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
    private var final = ""
    private var draft = ""
    /// This dictation's own language: what Settings said when it started, and for "auto" ("AUTO"
    /// shows) the one the engine picked as soon as it said so. The panel shows it.
    private(set) var language = Settings.language
    /// The language of your last dictation that was sure (a language you chose, or one the engine was
    /// sure of), for the engine to take when it is not sure (kept while BMeet.app runs).
    private static var lastLanguage: String?

    init() { writeState() }

    /// How often the panel was shown (or would have been, in a check).
    var panelShown: Int { panel.shown }

    /// The panel's first line, e.g. "LISTENING…  ·  AUTO" (a check).
    var panelStatus: String { panel.statusText }

    /// The engine runs (a check).
    var hasEngine: Bool { engine?.isRunning == true }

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
        panel.show(final: "", draft: "", listening: true, live: Settings.liveText, language: language)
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
        panel.show(final: final, draft: draft, listening: false, live: Settings.liveText, language: language)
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
            let detail: String
            switch ev["reason"] as? String {
            case "whisper-timeout":
                detail = L("Whisper did not answer in time. Try dictating again.")
            case "recorder-timeout":
                detail = L("The microphone recorder did not stop in time. The dictation was discarded.")
            default:
                detail = error
            }
            notify(L("Dictation failed"), detail)
            finish()
        } else if ev["done"] != nil {
            guard state == .transcribing else { return }   // (nobody waits for this text any more)
            let text = (ev["text"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            finish()
            if !text.isEmpty { deliver(text) }
        } else if let picked = ev["language"] as? String, ev["detected"] != nil {
            language = picked
            if ev["sure"] as? Bool == true { Dictation.lastLanguage = picked }
            if state != .idle {
                panel.show(final: final, draft: draft, listening: state == .recording, live: Settings.liveText, language: language)
            }
        } else if ev["cancelled"] != nil {
            finish()
        } else if let f = ev["final"] as? String {
            final = f
            draft = ev["draft"] as? String ?? ""
            if state != .idle {
                panel.show(final: final, draft: draft, listening: state == .recording, live: Settings.liveText, language: language)
            }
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

    /// BMeet.app, whose Info.plist says what for, and not a bare executable. (A check sets it.)
    static var inApp = Bundle.main.object(forInfoDictionaryKey: "NSMicrophoneUsageDescription") != nil
    /// macOS's word on it. (A check counts these looks.)
    static var look: () -> AVAuthorizationStatus = { AVCaptureDevice.authorizationStatus(for: .audio) }

    /// Can macOS ask? Only for BMeet.app, and never in a check: that records nothing real.
    private static var askable: Bool { inApp && !Checks.active }

    /// You said no, or a profile forbids it. (Never asked is not denied: macOS asks then.)
    static var denied: Bool {
        guard askable else { return false }
        let status = look()
        return status == .denied || status == .restricted
    }

    /// A check answers the question itself, when it likes (never a question to the person).
    static var askForCheck: ((@escaping (Bool) -> Void) -> Void)?

    /// done(allowed) on the main thread, asking you first if you were never asked.
    static func ask(_ done: @escaping (Bool) -> Void) {
        if let askForCheck { return askForCheck(done) }
        guard askable, look() == .notDetermined else {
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

/// The panel at the bottom of the screen: the words as you say them. It floats over every app
/// and desktop (full-screen ones too), ignores the mouse and never becomes the key window.
///
/// Its size is set here, never by the words: it is as wide as the screen allows (680 points at
/// most) and as tall as its first line, with two lines of words under it once there are words. A
/// long dictation shows its newest words, the earlier ones giving way to "…" (once, the words'
/// label made the panel as wide as the whole dictation on one line, past the screen's right edge).
final class DictationPanel {
    private var window: NSPanel?
    private let label = NSTextField(labelWithString: "")
    private let status = NSTextField(labelWithString: "")
    private let dot = NSView()
    /// The layout with the words under the first line, and the one with the first line alone.
    private var withWords: [NSLayoutConstraint] = []
    private var statusOnly: [NSLayoutConstraint] = []

    private static let font = NSFont.systemFont(ofSize: 15)
    /// The lines of words the panel shows; earlier words make way for the newest.
    static let lines = 2
    private static let widest: CGFloat = 680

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
        label.font = DictationPanel.font
        // The words wrap at the panel's width (place() sets it as the label's preferred width), and
        // the label never asks for more: without a preferred width a label asks for its whole text
        // on one line, more strongly than a window keeps its size, and the window grew to the right.
        label.cell?.wraps = true
        label.lineBreakMode = .byWordWrapping
        label.maximumNumberOfLines = DictationPanel.lines
        label.cell?.truncatesLastVisibleLine = true
        label.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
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
        ])
        // (the label keeps the height of all its lines, so the panel does not jump as words come)
        withWords = [label.heightAnchor.constraint(equalToConstant: DictationPanel.height(of: DictationPanel.lines)),
                     label.bottomAnchor.constraint(equalTo: effect.bottomAnchor, constant: -10)]
        statusOnly = [dot.centerYAnchor.constraint(equalTo: effect.bottomAnchor, constant: -18)]
        NSLayoutConstraint.activate(statusOnly)
        return panel
    }

    /// A check never shows it: it only counts how often it would have been shown.
    static var offScreen = false
    private(set) var shown = 0
    /// The panel's first line as it was last set (a check reads it; in a check the panel is never made).
    private(set) var statusText = ""

    func show(final: String, draft: String, listening: Bool, live: Bool, language: String) {
        shown += 1
        let text = listening ? L("Listening…") : L("Transcribing…")
        statusText = text.uppercased(with: Interface.locale) + "  ·  " + Interface.shortLanguage(language)
        if DictationPanel.offScreen { return }
        let panel = window ?? make()
        window = panel
        status.stringValue = statusText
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
        place(panel, words: words(final: final, draft: draft, live: live), in: NSScreen.main?.visibleFrame)
        panel.orderFrontRegardless()
    }

    /// The words as the panel shows them: the final ones, then the draft, underlined, that may
    /// still change (none without live text).
    private func words(final: String, draft: String, live: Bool) -> NSAttributedString {
        let shown = NSMutableAttributedString()
        if live {
            shown.append(NSAttributedString(string: final, attributes: [.font: DictationPanel.font, .foregroundColor: NSColor.labelColor]))
            if !draft.isEmpty {
                shown.append(NSAttributedString(string: (final.isEmpty ? "" : " ") + draft, attributes: [
                    .font: DictationPanel.font,
                    .foregroundColor: NSColor.secondaryLabelColor,
                    .underlineStyle: NSUnderlineStyle.single.rawValue,
                ]))
            }
        }
        return shown
    }

    /// The newest words in the panel, and the panel's size and place at the bottom of `visible`
    /// (the screen's visible frame; without a screen it keeps its frame). Returns the frame set.
    @discardableResult
    private func place(_ panel: NSPanel, words: NSAttributedString, in visible: NSRect?) -> NSRect {
        let width = visible.map { min(DictationPanel.widest, $0.width - 80) } ?? panel.frame.width
        let room = width - 32   // (the label's insets, as in make())
        let shown = DictationPanel.newest(words, width: room, lines: DictationPanel.lines)
        label.preferredMaxLayoutWidth = room
        label.attributedStringValue = shown
        label.isHidden = shown.length == 0
        NSLayoutConstraint.deactivate(shown.length == 0 ? withWords : statusOnly)
        NSLayoutConstraint.activate(shown.length == 0 ? statusOnly : withWords)
        guard let visible else { return panel.frame }
        let height = ceil(panel.contentView?.fittingSize.height ?? 36)
        let frame = NSRect(x: visible.midX - width / 2, y: visible.minY + 48, width: width, height: height)
        panel.setFrame(frame, display: true)
        return frame
    }

    /// The end of `words` that fits in `lines` lines `width` wide. When it all does not fit,
    /// whole words go from the start and "…" takes their place, so the newest words always show;
    /// a single word too long for the lines keeps its last characters.
    static func newest(_ words: NSAttributedString, width: CGFloat, lines: Int) -> NSAttributedString {
        let limit = height(of: lines) + 0.5
        guard words.length > 0, measure(words, width: width) > limit else { return words }
        let text = words.string as NSString
        func from(_ start: Int) -> NSAttributedString {
            var look = words.attributes(at: start, effectiveRange: nil)
            look[.underlineStyle] = nil   // (the "…" stands for words gone, not for a draft)
            let cut = NSMutableAttributedString(string: "…", attributes: look)
            cut.append(words.attributedSubstring(from: NSRange(location: start, length: text.length - start)))
            return cut
        }
        func fits(_ start: Int) -> Bool { measure(from(start), width: width) <= limit }
        // The earliest word start that fits: a later one leaves fewer words, never more lines. Only
        // the last 600 characters are tried, far more than the panel's lines hold.
        let spaces = CharacterSet.whitespacesAndNewlines
        func space(_ at: Int) -> Bool { UnicodeScalar(text.character(at: at)).map(spaces.contains) ?? false }
        // (a mark or a joiner right after a space belongs to the space's character: no word starts
        // there, or "…" would take the mark and the character would be cut in two)
        let starts = (max(1, text.length - 600)..<text.length).filter {
            space($0 - 1) && !space($0) && text.rangeOfComposedCharacterSequence(at: $0).location == $0
        }
        var low = 0, high = starts.count - 1, best: Int?
        while low <= high {
            let mid = (low + high) / 2
            if fits(starts[mid]) { best = starts[mid]; high = mid - 1 } else { low = mid + 1 }
        }
        if let best { return from(best) }
        // No word start fits: one long word, cut between characters (never inside one).
        var lo = max(0, text.length - 600), hi = text.length - 1
        var at = text.rangeOfComposedCharacterSequence(at: hi).location
        while lo <= hi {
            let one = text.rangeOfComposedCharacterSequence(at: (lo + hi) / 2)
            if fits(one.location) { at = one.location; hi = one.location - 1 } else { lo = one.location + one.length }
        }
        return from(at)
    }

    /// The cell the panel's text is measured with: the kind of cell its label lays text out with.
    private static let measuring: NSTextFieldCell = {
        let cell = NSTextFieldCell(textCell: "")
        cell.font = font
        cell.wraps = true
        cell.lineBreakMode = .byWordWrapping
        return cell
    }()

    /// How tall `text` is, wrapped at `width`, as the panel's label lays it out.
    private static func measure(_ text: NSAttributedString, width: CGFloat) -> CGFloat {
        measuring.attributedStringValue = text
        return measuring.cellSize(forBounds: NSRect(x: 0, y: 0, width: width, height: 100_000)).height
    }

    /// How tall `lines` lines of the panel's words are.
    static func height(of lines: Int) -> CGFloat {
        let sample = Array(repeating: "Ag", count: max(lines, 1)).joined(separator: "\n")
        return ceil(measure(NSAttributedString(string: sample, attributes: [.font: font]), width: 10_000))
    }

    /// The panel as `show` lays it out for these words on a screen whose visible frame is
    /// `visible`, never put on the screen (a check): the frame `show` sets and the frame the
    /// window has once laid out (they differ when the layout resized the window), the words it
    /// shows and in how many lines, and the texts cut short.
    func layOut(final: String, draft: String, live: Bool, in visible: NSRect)
        -> (asked: NSRect, frame: NSRect, shown: String, lines: Int, cut: [String]) {
        let panel = window ?? make()
        window = panel
        status.stringValue = statusText
        let asked = place(panel, words: words(final: final, draft: draft, live: live), in: visible)
        panel.layoutIfNeeded()   // (what the window does before it draws: here it once grew)
        panel.contentView?.layoutSubtreeIfNeeded()
        let shown = label.isHidden ? NSAttributedString() : label.attributedStringValue
        var lines = 0
        var cut = panel.contentView.map(Checks.cutOffTexts) ?? []
        if shown.length > 0, let cell = label.cell {
            func count(_ tall: CGFloat) -> Int { (1...50).first { tall <= DictationPanel.height(of: $0) + 0.5 } ?? 51 }
            // the lines the label draws (its own cell, as it is set up), and the lines the words need
            let bounds = NSRect(x: 0, y: 0, width: label.frame.width, height: 100_000)
            lines = count(min(cell.cellSize(forBounds: bounds).height, label.frame.height + 0.5))
            if count(DictationPanel.measure(shown, width: label.frame.width)) > lines, !cut.contains(shown.string) {
                cut.append(shown.string)   // (the label cuts them short: a line truncated, or lines left out)
            }
        }
        return (asked, panel.frame, shown.string, lines, cut)
    }

    /// The window a check laid out (to draw a picture of it).
    var windowForCheck: NSWindow? { window }

    func hide() { window?.orderOut(nil) }
}
