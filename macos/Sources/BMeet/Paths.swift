// Where BMeet's parts are, as macos/install.sh puts them, and its settings files.

import Foundation

enum Paths {
    static let env = ProcessInfo.processInfo.environment
    static let home = FileManager.default.homeDirectoryForCurrentUser

    static var data: URL { env["XDG_DATA_HOME"].map { URL(fileURLWithPath: $0) } ?? home.appendingPathComponent(".local/share") }
    static var config: URL {
        (env["XDG_CONFIG_HOME"].map { URL(fileURLWithPath: $0) } ?? home.appendingPathComponent(".config"))
            .appendingPathComponent("bmeet")
    }
    /// bmeet-ctl's last update check (update.json) is in here.
    static var cache: URL {
        (env["XDG_CACHE_HOME"].map { URL(fileURLWithPath: $0) } ?? home.appendingPathComponent(".cache"))
            .appendingPathComponent("bmeet")
    }
    /// The models (macos/install.sh, npu-transcribe's MODELS_DIR).
    static var models: URL { env["NPU_MODELS_DIR"].map { URL(fileURLWithPath: $0) } ?? data.appendingPathComponent("npu-models") }
    /// The remembered voices (the window's VOICES_DIR).
    static var voices: URL { env["BMEET_VOICES_DIR"].map { URL(fileURLWithPath: $0) } ?? data.appendingPathComponent("bmeet/voices") }

    /// BMeet's program files: $BMEET_SRC, else the install (~/.local/share/bmeet/src).
    static var src: URL { env["BMEET_SRC"].map { URL(fileURLWithPath: $0) } ?? data.appendingPathComponent("bmeet/src") }
    /// The venv's Python (numpy, Core ML, PyQt6).
    static var python: URL {
        pythonForCheck ?? env["BMEET_PYTHON"].map { URL(fileURLWithPath: $0) } ?? data.appendingPathComponent("bmeet/venv/bin/python")
    }
    /// A check that is given no stand-in for Python runs none of BMeet's programs: /usr/bin/false.
    static var pythonForCheck: URL?

    static var ctl: URL { src.appendingPathComponent("bmeet/bmeet-ctl") }
    static var meeting: URL { src.appendingPathComponent("macos/bmeet-meeting") }
    static var transcribe: URL { src.appendingPathComponent("transcribe/npu-transcribe") }
    static var summarize: URL { src.appendingPathComponent("bmeet/summarize/bmeet-summarize") }
    static var notes: URL { src.appendingPathComponent("bmeet/notes/bmeet-notes") }
    static var slack: URL { src.appendingPathComponent("bmeet/slack/bmeet-slack") }
    static var windowApp: URL {
        Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/BMeet Window.app")
    }

    /// $XDG_RUNTIME_DIR/bmeet as BMeet's Python programs see it: your temp folder (macos/bmeetmac.py),
    /// or $BMEET_RUNTIME_ROOT/bmeet (tests). Not $XDG_RUNTIME_DIR: a shell may export one, BMeet.app has none.
    static var runtime: URL {
        var root = env["BMEET_RUNTIME_ROOT"] ?? ""
        if root.isEmpty {
            var buf = [CChar](repeating: 0, count: Int(PATH_MAX))
            let n = confstr(_CS_DARWIN_USER_TEMP_DIR, &buf, buf.count)
            root = n > 0 ? String(cString: buf) : NSTemporaryDirectory()
        }
        return URL(fileURLWithPath: root).appendingPathComponent("bmeet")
    }

    /// ~/Library/Logs/BMeet ($BMEET_LOGS: a test's own folder).
    static var logs: URL { env["BMEET_LOGS"].map { URL(fileURLWithPath: $0) } ?? home.appendingPathComponent("Library/Logs/BMeet") }

    static func read(_ url: URL, default value: String = "") -> String {
        guard let text = try? String(contentsOf: url, encoding: .utf8) else { return value }
        let first = text.split(separator: "\n").first.map { $0.trimmingCharacters(in: .whitespaces) } ?? ""
        return first.isEmpty ? value : first
    }

    static func write(_ text: String, to url: URL) {
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? (text + "\n").write(to: url, atomically: true, encoding: .utf8)
    }

    /// Writes a new file whole, and only while nothing is at `url`, not even an empty file or a
    /// dangling link: a file the user may have written is never replaced. False when one was there
    /// or it could not be written.
    static func create(_ text: String, at url: URL) -> Bool {
        let folder = url.deletingLastPathComponent()
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let temporary = folder.appendingPathComponent(".\(url.lastPathComponent).\(UUID().uuidString)")
        guard (try? Data(text.utf8).write(to: temporary)) != nil else { return false }
        defer { unlink(temporary.path) }
        return link(temporary.path, url.path) == 0   // (fails when anything is there already)
    }
}

/// The settings BMeet keeps in ~/.config/bmeet: one value per file, as on Linux, a missing file
/// meaning the default. Each is read when it is needed (the Settings window, the BMeet window and
/// bmeet-ctl write them; docs/macos.md lists them).
enum Settings {
    static func file(_ name: String) -> URL { Paths.config.appendingPathComponent(name) }
    static func word(_ name: String, default value: String) -> String { Paths.read(file(name), default: value) }

    /// What the dictation language file may say besides a language: BMeet picks one of the languages
    /// that are on by itself, for each dictation (offered with two or more on).
    static let automatic = "auto"

    /// The current dictation language: "auto" while the file says so and two or more languages are
    /// on, else one of `languages`: the first of them while the file names none of them (missing,
    /// written by hand, or a `bmeet-ctl lang` to one that is off), as bmeet-ctl reads it too.
    static var language: String {
        let on = languages
        let chosen = word("language", default: on[0]).lowercased()
        if chosen == automatic && on.count >= 2 { return automatic }
        return on.contains(chosen) ? chosen : on[0]
    }
    static var languages: [String] {
        let words = word("languages", default: "en")
            .replacingOccurrences(of: ",", with: " ").split(separator: " ").map { $0.lowercased() }
        var seen = Set<String>()
        let codes = words.filter { $0.range(of: "^[a-z]{2,3}$", options: .regularExpression) != nil && seen.insert($0).inserted }
        return codes.isEmpty ? ["en"] : codes
    }
    /// The language of each meeting's transcript, read by npu-transcribe at each meeting pass:
    /// "auto" (it listens to several parts of the recording and picks one language for the whole
    /// meeting) or any code Whisper knows, on or not. Read as the engine reads it (the first word,
    /// in small letters); "" when the file is missing or cannot be read.
    static var meetingLanguage: String {
        guard let text = try? String(contentsOf: file("meeting-language"), encoding: .utf8) else { return "" }
        return text.replacingOccurrences(of: "\u{FEFF}", with: "").split(whereSeparator: \.isWhitespace).first.map { $0.lowercased() } ?? ""
    }
    /// Text while you speak: "on" (the default on a Mac: a panel shows it) or "off".
    static var liveText: Bool { word("live-dictation", default: "on") != "off" }
    static var speakers: Bool { word("speakers", default: "on") == "on" }
    static var startAtLogin: Bool { word("start-at-login", default: "on") == "on" }
    /// Look for a newer release once a day (bmeet-ctl update --check --auto): "on" (the default) or "off".
    static var updateCheck: Bool { word("update-check", default: "on") != "off" }
    /// Voice fingerprints of the people you named (off unless you turn them on; README, Privacy).
    static var rememberVoices: Bool { word("remember-voices", default: "off") == "on" }
    /// Hold a dictation shortcut to talk, let go to stop (PushToTalk.swift): "on" (the default) or "off".
    static var pushToTalk: Bool { word("push-to-talk", default: "on") != "off" }
    /// "system" (the default), "en" or "ru"; anything else counts as "system".
    static var interfaceLanguage: String {
        let value = word("interface-language", default: "system").lowercased()
        return Interface.languages.contains { $0.code == value } ? value : "system"
    }
    /// How meeting summaries are made (bmeet-summarize): "off" (the default), "claude", "codex", "anthropic"
    /// or "openai"; anything else counts as "off". The API keys are not here: they are in the Keychain.
    static let summaryRoutes = ["off", "claude", "codex", "anthropic", "openai"]
    static var summary: String {
        let value = word("summary", default: "off").lowercased()
        return summaryRoutes.contains(value) ? value : "off"
    }
    /// The model of that route, "" for its own default.
    static var summaryModel: String { word("summary-model", default: "") }
    /// Summarise each meeting once its transcript is final: "on" (the default) or "off".
    static var summaryAuto: Bool { word("summary-auto", default: "on").lowercased() != "off" }
    /// How a summary is written: "brief" (the default), "detailed", or "custom" (the user's own text in
    /// summary-format.md); anything else counts as "brief", as bmeet-summarize reads it.
    static let summaryFormats = ["brief", "detailed", "custom"]
    static var summaryFormat: String {
        let value = word("summary-format", default: "brief").lowercased()
        return summaryFormats.contains(value) ? value : "brief"
    }
    /// The user's own name, which a summary uses instead of "You"; "" for none.
    static var name: String { word("name", default: "") }

    /// Where follow-ups are saved as notes (bmeet-notes): a folder, absolute or starting with ~/;
    /// "" while notes are off. The three switches count as on unless they say otherwise, and only
    /// "on" is on, as bmeet-notes reads them.
    static var notesFolder: String { word("notes-folder", default: "") }
    static func notesOn(_ name: String) -> Bool { word(name, default: "on").lowercased() == "on" }
    /// Sending to Slack (bmeet-slack): off unless the file says "on".
    static var slack: Bool { word("slack", default: "off").lowercased() == "on" }
    static var slackMe: String { word("slack-me", default: "") }
    static var slackAuto: Bool { word("slack-auto", default: "off").lowercased() == "on" }
    /// Minutes a process that waits for work keeps a model after its last use (0: none), 5 by default.
    /// A number outside 0-60 counts as the nearest end, as npu-transcribe and bmeet-whisper read it.
    static var unloadAfter: Int {
        guard let first = word("unload-after", default: "5").split(whereSeparator: \.isWhitespace).first,
              let minutes = Int(first) else { return 5 }
        return min(max(minutes, 0), 60)
    }

    static func set(_ name: String, _ value: String) { Paths.write(value, to: file(name)) }

    /// The dictation languages that are on (never none), and the current one among them: it
    /// stays if it is still on (Automatic: while two or more are), else the first one takes its place.
    static func setLanguages(_ codes: [String]) {
        var seen = Set<String>()
        let on = codes.filter { seen.insert($0).inserted }
        guard !on.isEmpty else { return }
        set("languages", on.joined(separator: " "))
        let current = word("language", default: "").lowercased()
        if !on.contains(current) && !(current == automatic && on.count >= 2) { set("language", on[0]) }
    }

    /// Everything BMeet.app follows, read at once: compared with the last reading, it says what
    /// changed (AppDelegate.settingsChanged).
    struct Snapshot: Equatable {
        var features: [Feature: Bool] = [:]
        var hotkeys = ""
        var interfaceLanguage = ""
        var languages: [String] = []
        var language = ""
        var liveText = true, speakers = true, rememberVoices = false, startAtLogin = true, updateCheck = true
        var pushToTalk = true
        var unloadAfter = 5
        var summary = "off", summaryModel = "", summaryAuto = true
        /// Files only the Settings window shows (the tools read them themselves): it shows them again when they change.
        var shown: [String] = []
        static let shownFiles = ["meeting-language", "summary-format", "name", "notes-folder", "notes-auto", "notes-transcript",
                                 "notes-tasks", "slack", "slack-me", "slack-auto", "slack-people"]

        static func read() -> Snapshot {
            var s = Snapshot()
            for f in Feature.allCases { s.features[f] = f.isOn }
            s.hotkeys = (try? String(contentsOf: file("hotkeys"), encoding: .utf8)) ?? ""
            s.interfaceLanguage = Settings.interfaceLanguage
            s.languages = Settings.languages
            s.language = Settings.language
            s.liveText = Settings.liveText
            s.speakers = Settings.speakers
            s.rememberVoices = Settings.rememberVoices
            s.startAtLogin = Settings.startAtLogin
            s.updateCheck = Settings.updateCheck
            s.pushToTalk = Settings.pushToTalk
            s.unloadAfter = Settings.unloadAfter
            s.summary = Settings.summary
            s.summaryModel = Settings.summaryModel
            s.summaryAuto = Settings.summaryAuto
            s.shown = shownFiles.map { (try? String(contentsOf: file($0), encoding: .utf8)) ?? "" }
            return s
        }
    }
}

/// What can be turned off in Settings → Features. A feature that is off is gone from BMeet.app:
/// its shortcuts, its menu items, its panel and notifications; the control socket refuses it.
enum Feature: String, CaseIterable {
    case dictation
    case meetings
    case inPersonMeetings = "in-person-meetings"
    case fileTranscription = "file-transcription"

    var isOn: Bool { Settings.word(rawValue, default: "on") != "off" }

    func set(_ on: Bool) { Settings.set(rawValue, on ? "on" : "off") }

    /// The shortcuts that belong to it (HotKeys.defaults).
    var hotKeys: [String] {
        switch self {
        case .dictation: return ["dictate", "dictate-clipboard", "language"]
        case .meetings: return ["meeting"]
        case .inPersonMeetings: return ["meeting-in-person"]
        case .fileTranscription: return []
        }
    }

    static func of(hotKey action: String) -> Feature? { allCases.first { $0.hotKeys.contains(action) } }
}
