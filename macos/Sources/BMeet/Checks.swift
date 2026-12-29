// BMeet's check modes, run from the command line by macos/tests/test_settings.py. None shows
// anything: no menu bar icon, no window on the screen (the Settings window and the dictation
// panel are built and drawn off screen), no notification, no question from macOS. None touches the
// real settings: each needs BMEET_RUNTIME_ROOT and XDG_CONFIG_HOME (a test's own folders), and
// --control-check also BMEET_PYTHON (a stand-in for BMeet's Python, so nothing records). None runs
// a summary, opens Terminal or a web page, or reads or writes the Keychain: Settings → Summaries asks
// bmeet-summarize through BMEET_SUMMARIZE, a stand-in that only answers (without one, nothing runs),
// and Sign In… and Get … only write down what they would have opened. Only
// --hotkey-check registers shortcuts with macOS, and only ones nobody uses (⌃⌥⇧⌘ with F13–F20),
// for a moment: the running BMeet keeps its own.

import AppKit

enum Checks {
    static let usage = """
        usage: BMeet                                   the menu bar app
               BMeet --settings-check PAGE|all [--lang en|ru] [--picture DIR] [--appearance light|dark]
                     each page of the Settings window, off screen: its height, the texts cut short or
                     not translated, every text (JSON lines; exit 1 if a page does not fit)
               BMeet --menu-check [--lang en|ru] [--status FILE]
                     the menu's items and the shortcuts BMeet would register (JSON); FILE: a
                     `bmeet-ctl status` answer to show
               BMeet --settings-act ACT... [--lang en|ru]
                     works the Settings window's controls, then prints the settings files and the
                     shortcuts (JSON). ACT: page:P feature:F live speakers voices answer:yes|no
                     video-audio:app|system
                     language:CODE dictation-language:CODE meeting-language:CODE hold search:TEXT
                     shortcut:ACTION=KEYS|delete|esc
                     restore-shortcuts interface:system|en|ru unload:MINUTES login update-check
                     summary:off|claude|codex|anthropic|openai summary-model:TEXT summary-auto
                     summary-key:TEXT summary-remove summary-test summary-sign-in summary-get
                     summary-format:brief|detailed|custom summary-name:TEXT summary-edit-format
                     notes-folder:PATH (what the chooser answers) notes-clear notes-auto notes-transcript
                     notes-tasks slack slack-token:TEXT slack-token-return:TEXT slack-remove slack-me:TEXT
                     slack-auto slack-people slack-test slack-guide
                     set:FILE=VALUE (a settings file written by another program while the window is open)
               BMeet --talk-check EVENT...
                     push to talk without keys: presses and releases of the dictation shortcuts
                     as BMeet handles them, then one JSON line per event (needs BMEET_PYTHON, a
                     stand-in speech engine). EVENT: at:SECONDS press:ACTION release:ACTION
                     up:ACTION (a release that never comes) mic:yes|no (answers the question)
                     settle switch:on|off dictation:on|off modifiers:FLAGS,FLAGS,... (what the
                     paste sees at each look: ctrl+option, option, none)
               BMeet --panel-check ITEM... [--lang en|ru] [--picture DIR] [--appearance light|dark]
                     the dictation panel at the bottom of the screen, off screen, as it shows the
                     words while you speak: its frame, the words it shows and in how many lines, the
                     texts cut short (JSON; exit 1 if it leaves the screen, takes more than two lines,
                     cuts a text short or loses the newest word). ITEM: words:TEXT draft:TEXT
                     live:on|off transcribing screen:W,H (the screen's visible size in points;
                     1440,875 without it) before:TEXT (words the same panel showed first)
               BMeet --video-check ACT...
                     Start Meeting with Video… without a screen: a painted window in place of macOS's
                     picker and stream (VideoCheck.swift), then one JSON line per act. It really runs
                     bmeet-meeting, so it needs every stand-in and folder of a test's own.
               BMeet --control-check
                     the control socket in $BMEET_RUNTIME_ROOT/bmeet, headless: one JSON line per op
               BMeet --hotkey-check
                     registers the hotkeys file's shortcuts with macOS and follows the switches
                     (only ⌃⌥⇧⌘ with F13–F20 is allowed)
        """

    enum Outcome { case exit(Int32), app(checking: Bool) }

    /// A check runs: BMeet opens nothing (no app, file or System Settings), posts no
    /// notification, and never touches the clipboard or pastes, whatever path it takes.
    private(set) static var active = false
    /// The titles of the notifications a check would have posted.
    static var posts: [String] = []
    static var texts: [String] = []          // (what each of them says below its title)

    /// What main.swift does with these arguments: run the app, run a check, or end (2: an option
    /// BMeet does not know). macOS's own arguments (-psn_…, -NSKey value, -AppleKey value) pass.
    static func start(_ arguments: [String]) -> Outcome {
        var args = arguments[...]
        var mode: String?, page: String?, lang: String?, picture: String?, appearance: String?, status: String?
        var acts: [String] = []
        func value(_ option: String) -> String? {
            guard let v = args.popFirst(), !v.hasPrefix("--") else {
                complain("\(option) needs a value")
                return nil
            }
            return v
        }
        while let arg = args.popFirst() {
            switch arg {
            case "--help", "-h":
                print(usage)
                return .exit(0)
            case "--settings-check", "--menu-check", "--settings-act", "--control-check", "--hotkey-check", "--talk-check",
                 "--panel-check", "--video-check":
                guard mode == nil else { complain("one check at a time"); return .exit(2) }
                mode = arg
                if arg == "--settings-check" { guard let v = value(arg) else { return .exit(2) }; page = v }
                if ["--settings-act", "--talk-check", "--panel-check", "--video-check"].contains(arg) { while let a = args.first, !a.hasPrefix("--") { acts.append(a); args.removeFirst() } }
            case "--lang":
                guard let v = value(arg), Interface.languages.contains(where: { $0.code == v }) else {
                    complain("--lang is en or ru")
                    return .exit(2)
                }
                lang = v
            case "--picture": guard let v = value(arg) else { return .exit(2) }; picture = v
            case "--appearance":
                guard let v = value(arg), ["light", "dark"].contains(v) else { complain("--appearance is light or dark"); return .exit(2) }
                appearance = v
            case "--status": guard let v = value(arg) else { return .exit(2) }; status = v
            default:
                if arg.hasPrefix("-psn_") { continue }
                if arg.hasPrefix("-NS") || arg.hasPrefix("-Apple") { _ = args.popFirst(); continue }
                complain("unknown option \(arg) (BMeet --help)")
                return .exit(2)
            }
        }
        guard let mode else {
            if lang != nil || picture != nil || appearance != nil || status != nil {
                complain("--lang, --picture, --appearance and --status go with a check")
                return .exit(2)
            }
            return .app(checking: false)
        }
        let env = ProcessInfo.processInfo.environment
        guard !(env["BMEET_RUNTIME_ROOT"] ?? "").isEmpty, !(env["XDG_CONFIG_HOME"] ?? "").isEmpty else {
            complain("a check needs BMEET_RUNTIME_ROOT and XDG_CONFIG_HOME: folders of its own, never the real ones")
            return .exit(2)
        }
        if mode == "--control-check" || mode == "--talk-check", (env["BMEET_PYTHON"] ?? "").isEmpty {
            complain("\(mode) needs BMEET_PYTHON: a stand-in, so that no dictation or meeting records")
            return .exit(2)
        }
        if mode == "--video-check" {
            let missing = VideoCheck.standIns.filter { (env[$0] ?? "").isEmpty }
            guard missing.isEmpty else {
                complain("--video-check needs \(missing.joined(separator: ", ")): stand-ins, so that nothing real is recorded or written")
                return .exit(2)
            }
            // (bmeet-meeting takes 1 only: with anything else it would make a real RAM disk)
            guard env["BMEET_NO_RAMDISK"] == "1" else {
                complain("--video-check needs BMEET_NO_RAMDISK=1, exactly: no RAM disk is made for a check")
                return .exit(2)
            }
        }
        active = true
        logToFile = false
        if !["--control-check", "--talk-check", "--video-check"].contains(mode) { Paths.pythonForCheck = URL(fileURLWithPath: "/usr/bin/false") }
        DictationPanel.offScreen = true
        SettingsWindow.offScreen = true
        Interface.forced = lang
        Interface.reload()
        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)
        if let appearance { app.appearance = NSAppearance(named: appearance == "dark" ? .darkAqua : .aqua) }
        switch mode {
        case "--settings-check": return .exit(settingsCheck(page ?? "all", picture: picture))
        case "--menu-check": return .exit(menuCheck(status: status))
        case "--settings-act": return .exit(settingsAct(acts))
        case "--hotkey-check": return .exit(hotkeyCheck())
        case "--talk-check": return .exit(talkCheck(acts))
        case "--panel-check": return .exit(panelCheck(acts, picture: picture))
        case "--video-check": return .exit(VideoCheck().run(acts))
        default: return .app(checking: true)
        }
    }

    static func complain(_ text: String) {
        FileHandle.standardError.write("BMeet: \(text)\n".data(using: .utf8)!)
    }

    /// One JSON line on stdout, at once (a test reads it while BMeet runs).
    static func out(_ object: [String: Any]) {
        guard var data = try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys]) else { return }
        data.append(10)
        FileHandle.standardOutput.write(data)
    }

    // MARK: the Settings window

    private static func settingsCheck(_ which: String, picture: String?) -> Int32 {
        let pages: [SettingsWindow.Page]
        if which == "all" {
            pages = SettingsWindow.Page.allCases
        } else if let p = SettingsWindow.Page(rawValue: which) {
            pages = [p]
        } else {
            complain("no page \(which): general, features, languages, shortcuts, summaries, sharing, about or all")
            return 2
        }
        let app = AppDelegate(checking: true)
        app.hotKeys.register()
        let window = app.settings
        if let picture { try? FileManager.default.createDirectory(atPath: picture, withIntermediateDirectories: true) }
        var fits = true
        for page in pages {
            // The longest each page can get: every state of the About page, every note of a shortcut.
            var variants: [(String, () -> Void)] = [("", {})]
            if page == .about {
                let long = "cannot reach GitHub (curl: (6) Could not resolve host: api.github.com; check the network connection)"
                variants = [
                    ("checking", { window.updateForCheck = .init(checking: true) }),
                    ("available", { window.updateForCheck = .init(available: ("10.10.10", "")) }),
                    ("failed", { window.updateForCheck = .init(error: long) }),
                    ("up to date", { window.updateForCheck = .init(checked: Date()) }),
                    ("never", { window.updateForCheck = .init() }),
                ]
            } else if page == .summaries {
                func state(_ route: String, program: String? = nil, signedIn: Bool? = nil, key: Bool? = nil, ready: Bool = false,
                           account: String? = nil, model: String = "default", detail: String = "") -> () -> Void {
                    {
                        Settings.set("summary", route)
                        for file in ["summary-format", "name"] { try? FileManager.default.removeItem(at: Settings.file(file)) }
                        var s = SummaryState(route: route)
                        (s.program, s.signedIn, s.key, s.ready, s.account, s.model, s.detail) = (program, signedIn, key, ready, account, model, detail)
                        window.summaryForCheck = s
                    }
                }
                let long = "the model claude-opus-5-5 was not found (404): check the name in Settings → Summaries or leave it empty for the default"
                variants = [("off", state("off")),
                            ("claude ready", state("claude", program: "/opt/homebrew/bin/claude", signedIn: true, ready: true,
                                                   account: "anna@example.com (max)")),
                            ("claude not signed in", state("claude", program: "/Users/someone/.local/bin/claude", signedIn: false)),
                            ("claude missing", state("claude")),
                            ("codex ready", state("codex", program: "/opt/homebrew/bin/codex", signedIn: true, ready: true,
                                                  account: "Logged in using ChatGPT")),
                            ("codex failing", state("codex", program: "/usr/local/bin/codex", signedIn: true, detail: long)),
                            ("anthropic key saved", state("anthropic", key: true, ready: true, model: "claude-opus-5-5")),
                            ("openai no key", state("openai", key: false, model: "gpt-6.2-astra")),
                            ("openai failing", state("openai", key: true, model: "gpt-6.2-astra", detail: long)),
                            ("openai failing, custom format", {
                                state("openai", key: true, model: "gpt-6.2-astra", detail: long)()
                                Settings.set("summary-format", "custom")
                                Settings.set("name", "Анна-Мария Константинопольская")
                            })]
            } else if page == .sharing {
                func state(folder: String?, notes: NotesState?, slack: SlackState?, test: String? = nil) -> () -> Void {
                    {
                        Settings.set("notes-folder", folder ?? "")
                        Settings.set("slack", slack == nil ? "off" : "on")
                        Settings.set("slack-me", slack == nil ? "" : "U0123ABCDEF")
                        (window.notesStateForCheck, window.slackStateForCheck, window.slackTestForCheck) = (notes, slack, test)
                    }
                }
                let folder = "/Users/anna-maria.konstantinopolskaya/Library/Mobile Documents/iCloud~md~obsidian/Documents/Рабочие заметки/Встречи"
                let ru = Interface.language == "ru"
                var notesReady = NotesState(), notesFailing = NotesState(), slackReady = SlackState(), slackFailing = SlackState()
                (notesReady.ready, notesReady.folder) = (true, folder)
                notesReady.detail = ru ? "Папка заметок готова." : "The notes folder is ready."
                notesFailing.detail = ru ? "Нет доступа к \(folder): разрешите BMeet доступ в Системных настройках → Конфиденциальность"
                    : "No access to \(folder): allow BMeet in System Settings → Privacy & Security"
                (slackReady.ready, slackReady.token, slackReady.me) = (true, true, "U0123ABCDEF")
                slackReady.detail = ru ? "Связь работает: тестовое сообщение ушло U0123ABCDEF" : "The connection works: a test message went to U0123ABCDEF"
                slackFailing.token = true
                slackFailing.detail = ru ? "Slack не принял токен (invalid_auth): сохраните новый токен бота со страницы OAuth & Permissions"
                    : "Slack refused the token (invalid_auth): save a new bot token, from the Slack app's OAuth & Permissions page"
                let tested = ru ? "✗ Токен работает в Konstantinopolskaya Consulting, но тестовая строка не отправлена: slack-me пуст"
                    : "✗ The token works in Konstantinopolskaya Consulting, but no test line was sent: slack-me is empty"
                variants = [("off", state(folder: nil, notes: nil, slack: nil)),
                            ("notes ready, slack ready", state(folder: folder, notes: notesReady, slack: slackReady)),
                            ("notes failing, slack failing, tested", state(folder: folder, notes: notesFailing, slack: slackFailing, test: tested)),
                            ("no folder, slack without token", state(folder: nil, notes: nil, slack: SlackState()))]
            } else if page == .shortcuts {
                variants = [("", { window.notesForCheck = nil }),
                            ("off", { window.notesForCheck = L("Off on the Features page") }),
                            ("taken", { window.notesForCheck = L("Taken by another app") })]
            }
            for (variant, set) in variants {
                set()
                Interface.clearMissing()
                window.rebuild()   // (every text asked for again, so a missing one is seen)
                window.select(page)
                guard let view = window.pages[page], let content = window.window.contentView else { return 1 }
                content.layoutSubtreeIfNeeded()
                let insets = SettingsWindow.insets
                let height = ceil(view.fittingSize.height) + insets.top + insets.bottom
                let wide = view.fittingSize.width > SettingsWindow.width + 0.5
                let cut = cutOffTexts(in: content)
                let untranslated = Interface.missing.sorted()
                let ok = height <= SettingsWindow.maxHeight && !wide && cut.isEmpty && untranslated.isEmpty
                fits = fits && ok
                out(["page": page.rawValue, "variant": variant, "lang": Interface.language, "height": Int(height),
                     "window_height": Int(window.window.frame.height), "too_wide": wide, "cut": cut,
                     "untranslated": untranslated, "title": window.window.title,
                     "toolbar": (window.window.toolbar?.items ?? []).map(\.label), "texts": texts(in: content), "ok": ok])
                if let picture, variant.isEmpty || variant == "up to date" || variant == "claude not signed in" {
                    draw(window.window, to: "\(picture)/settings-\(page.rawValue)-\(Interface.language).png")
                }
            }
        }
        return fits ? 0 : 1
    }

    /// The whole window, toolbar and all, into a PNG, without it being on the screen.
    private static func draw(_ window: NSWindow, to path: String) {
        guard let frame = window.contentView?.superview else { return }
        frame.layoutSubtreeIfNeeded()
        guard let rep = frame.bitmapImageRepForCachingDisplay(in: frame.bounds) else { return }
        frame.cacheDisplay(in: frame.bounds, to: rep)
        try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path))
    }

    /// The open page's height in the window, as the page check measures it: what its content needs,
    /// with the window's margins.
    static func pageHeight(_ window: SettingsWindow) -> Int {
        guard let view = window.pages[window.page], let content = window.window.contentView else { return 0 }
        content.layoutSubtreeIfNeeded()
        let insets = SettingsWindow.insets
        return Int(ceil(view.fittingSize.height) + insets.top + insets.bottom)
    }

    /// The labels, buttons and menus under `view` whose text does not fit their frame. (Table rows
    /// are left out: a long name may be cut there, and the row says it in full when it is wider.)
    static func cutOffTexts(in view: NSView) -> [String] {
        if view.isHidden || view is NSTableView { return [] }
        if let field = view as? NSSearchField, let hint = field.placeholderString, let font = field.font {
            return (hint as NSString).size(withAttributes: [.font: font]).width > field.frame.width - 30 ? [hint] : []
        }
        var found: [String] = []
        if let label = view as? NSTextField {
            if label.isEditable, let hint = label.placeholderString, let font = label.font {
                if (hint as NSString).size(withAttributes: [.font: font]).width > label.frame.width - 30 { found.append(hint) }
            } else if !label.isEditable, !label.stringValue.isEmpty, let cell = label.cell {
                let wide = label.intrinsicContentSize.width > label.frame.width + 0.5
                let tall = cell.cellSize(forBounds: NSRect(x: 0, y: 0, width: label.frame.width, height: 10_000)).height
                    > label.frame.height + 0.5
                // (a path cut in the middle on purpose, the whole of it in its tooltip, is not cut off)
                let whole = label.lineBreakMode == .byTruncatingMiddle
                    && label.toolTip.map { ($0 as NSString).abbreviatingWithTildeInPath == label.stringValue } == true
                if !whole, cell.wraps ? tall : wide { found.append(label.stringValue) }
            }
        } else if let popup = view as? NSPopUpButton {
            if popup.intrinsicContentSize.width > popup.frame.width + 0.5 { found.append(popup.titleOfSelectedItem ?? "pop-up menu") }
        } else if let button = view as? NSButton, button.intrinsicContentSize.width > button.frame.width + 0.5 {
            found.append(button.title)
        }
        return found + view.subviews.flatMap(cutOffTexts)
    }

    /// Every text the page shows (a test looks for words of the right language in it).
    static func texts(in view: NSView) -> [String] {
        if view.isHidden { return [] }
        var found: [String] = []
        if let field = view as? NSSearchField {   // (not its own buttons inside)
            return [field.stringValue, field.placeholderString ?? ""].filter { !$0.isEmpty }
        }
        if let popup = view as? NSPopUpButton {
            found += popup.itemTitles
        } else if let label = view as? NSTextField {
            // (a secure field's contents are a secret, not a text of the page: only its placeholder)
            if !label.stringValue.isEmpty, !(label is NSSecureTextField) { found.append(label.stringValue) }
            if let hint = label.placeholderString { found.append(hint) }
        } else if let button = view as? NSButton, !button.title.isEmpty {
            found.append(button.title)
        }
        if let table = view as? NSTableView {
            for row in 0..<min(table.numberOfRows, 8) {
                if let cell = table.view(atColumn: 0, row: row, makeIfNecessary: true) { found += texts(in: cell) }
            }
            return found
        }
        return found + view.subviews.flatMap(texts)
    }

    // MARK: the dictation panel

    /// The dictation panel as it would show these words, laid out off screen and never shown.
    private static func panelCheck(_ items: [String], picture: String?) -> Int32 {
        var final = "", draft = "", live = true, listening = true, before: String?
        var visible = NSRect(x: 0, y: 0, width: 1440, height: 875)
        for item in items {
            let parts = item.split(separator: ":", maxSplits: 1).map(String.init)
            let value = parts.count > 1 ? parts[1] : ""
            switch parts.first ?? "" {
            case "words": final = value
            case "draft": draft = value
            case "before": before = value
            case "live" where ["on", "off"].contains(value): live = value == "on"
            case "transcribing" where parts.count == 1: listening = false
            case "screen":
                let size = value.split(separator: ",").compactMap { Double($0) }
                guard size.count == 2, size.allSatisfy({ $0 >= 200 && $0 <= 10_000 }) else {
                    complain("screen:W,H is the screen's visible size in points")
                    return 2
                }
                visible = NSRect(x: 0, y: 0, width: size[0], height: size[1])
            default:
                complain("no panel item \(item): words:TEXT draft:TEXT live:on|off transcribing screen:W,H before:TEXT")
                return 2
            }
        }
        let panel = DictationPanel()
        // (show sets the first line and, in a check, stops there: it never makes the window)
        panel.show(final: final, draft: draft, listening: listening, live: live, language: Settings.language)
        // The panel is made once and kept: what it showed before (earlier in the dictation, or the
        // last one) must leave nothing behind in how it lays out these words.
        if let before { _ = panel.layOut(final: before, draft: "", live: true, in: visible) }
        let laid = panel.layOut(final: final, draft: draft, live: live, in: visible)
        // the words it shows: all of them, or "…" and their end
        let words = live ? final + (draft.isEmpty ? "" : (final.isEmpty ? "" : " ") + draft) : ""
        let keepsNewest = laid.shown == words || (laid.shown.hasPrefix("…") && words.hasSuffix(laid.shown.dropFirst()))
        let inside = visible.contains(laid.frame)
        let resized = laid.frame != laid.asked
        out(["frame": [laid.frame.minX, laid.frame.minY, laid.frame.width, laid.frame.height],
             "asked": [laid.asked.minX, laid.asked.minY, laid.asked.width, laid.asked.height], "resized": resized,
             "visible": [visible.width, visible.height], "inside": inside, "shown": laid.shown,
             "lines": laid.lines, "cut": laid.cut, "status": panel.statusText, "newest_shown": keepsNewest])
        if let picture, let window = panel.windowForCheck {
            try? FileManager.default.createDirectory(atPath: picture, withIntermediateDirectories: true)
            draw(window, to: URL(fileURLWithPath: picture).appendingPathComponent("panel.png").path)
        }
        return inside && !resized && laid.lines <= DictationPanel.lines && laid.cut.isEmpty && keepsNewest ? 0 : 1
    }

    // MARK: the menu

    private static func menuCheck(status file: String?) -> Int32 {
        let app = AppDelegate(checking: true)
        if let file {
            guard let data = FileManager.default.contents(atPath: file),
                  let status = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
                complain("--status \(file): not a JSON object")
                return 2
            }
            app.status = status
        }
        app.hotKeys.register()
        let menu = NSMenu()
        app.build(menu)
        out(["menu": dump(menu), "shortcuts": app.hotKeys.labels, "icon": app.icon().name, "icons": iconSteps(app), "lang": Interface.language,
             "untranslated": Interface.missing.sorted()])
        return 0
    }

    /// The icon on a button that is never shown, through a dictation that records and one that
    /// transcribes, each followed by idle: what the image is (template or not, the color it is
    /// drawn in, read from its pixels), the title, and the button's `contentTintColor`.
    private static func iconSteps(_ app: AppDelegate) -> [[String: Any]] {
        let button = NSButton()
        return [Dictation.State.idle, .recording, .idle, .transcribing, .idle].map { state in
            let (name, tint, title) = app.icon(dictation: state)
            app.paint(button, name: name, tint: tint, title: title)
            let image = button.image
            var entry: [String: Any] = ["dictation": state.rawValue, "name": name, "title": button.title,
                                        "template": image?.isTemplate ?? NSNull(),
                                        "tinted": button.contentTintColor != nil,
                                        "size": [Int((image?.size.width ?? 0).rounded()), Int((image?.size.height ?? 0).rounded())]]
            if let tint { entry["tint"] = tint.description }
            if let image, !image.isTemplate { entry["drawn"] = dominant(image) }
            return entry
        }
    }

    /// The color a symbol is drawn in: "red", "blue", "gray" (neutral) or "none" (nothing drawn).
    private static func dominant(_ image: NSImage) -> String {
        guard let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 64, pixelsHigh: 64, bitsPerSample: 8,
                                         samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                                         bytesPerRow: 0, bitsPerPixel: 0),
              let context = NSGraphicsContext(bitmapImageRep: rep) else { return "none" }
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = context
        image.draw(in: NSRect(x: 0, y: 0, width: 64, height: 64))
        NSGraphicsContext.restoreGraphicsState()
        var r = 0.0, g = 0.0, b = 0.0, a = 0.0
        for y in 0..<64 { for x in 0..<64 {
            guard let c = rep.colorAt(x: x, y: y)?.usingColorSpace(.deviceRGB), c.alphaComponent > 0.5 else { continue }
            r += Double(c.redComponent); g += Double(c.greenComponent); b += Double(c.blueComponent); a += 1
        } }
        guard a > 0 else { return "none" }
        r /= a; g /= a; b /= a
        if r > b + 0.3 && r > g + 0.3 { return "red" }
        if b > r + 0.3 && b > g + 0.1 { return "blue" }
        return "gray"
    }

    private static func dump(_ menu: NSMenu) -> [[String: Any]] {
        menu.items.map { item in
            if item.isSeparatorItem { return ["title": "-"] }
            var entry: [String: Any] = ["title": item.title, "key": keyLabel(item), "enabled": item.isEnabled]
            if let sub = item.submenu { entry["submenu"] = dump(sub) }
            return entry
        }
    }

    /// A menu item's shortcut the way the menu shows it: ⌃⌥H.
    private static func keyLabel(_ item: NSMenuItem) -> String {
        guard !item.keyEquivalent.isEmpty else { return "" }
        let m = item.keyEquivalentModifierMask
        var label = (m.contains(.control) ? "⌃" : "") + (m.contains(.option) ? "⌥" : "") + (m.contains(.shift) ? "⇧" : "")
            + (m.contains(.command) ? "⌘" : "")
        let scalar = item.keyEquivalent.unicodeScalars.first!.value
        if (UInt32(NSF1FunctionKey)...UInt32(NSF35FunctionKey)).contains(scalar) {
            label += "F\(Int(scalar) - NSF1FunctionKey + 1)"
        } else {
            label += item.keyEquivalent == " " ? "Space" : item.keyEquivalent.uppercased()
        }
        return label
    }

    // MARK: working the Settings window

    private static func settingsAct(_ acts: [String]) -> Int32 {
        let app = AppDelegate(checking: true)
        app.hotKeys.register()
        let window = app.settings
        func settle() { RunLoop.main.run(until: Date().addingTimeInterval(0.05)) }   // (a rebuild runs next)
        for act in acts {
            let (name, arg) = act.firstIndex(of: ":").map { (String(act[..<$0]), String(act[act.index(after: $0)...])) } ?? (act, "")
            switch name {
            case "page":
                guard let page = SettingsWindow.Page(rawValue: arg) else { complain("no page \(arg)"); return 2 }
                window.select(page)
            case "feature":
                guard let feature = Feature(rawValue: arg) else { complain("no feature \(arg)"); return 2 }
                window.select(.features)
                window.featureBoxes[feature]?.performClick(nil)
            case "live", "speakers", "voices":
                window.select(.features)
                (name == "live" ? window.liveBox : name == "speakers" ? window.speakersBox : window.voicesBox).performClick(nil)
            case "video-audio":
                window.select(.features)
                guard let item = window.videoSoundPopup.itemArray.first(where: { $0.representedObject as? String == arg }) else {
                    complain("no video sound \(arg)")
                    return 2
                }
                window.videoSoundPopup.select(item)
                window.videoSoundPopup.sendAction(window.videoSoundPopup.action, to: window.videoSoundPopup.target)
            case "hold":
                window.select(.shortcuts)
                window.holdBox.performClick(nil)
            case "summary":
                window.select(.summaries)
                guard let item = window.summaryPopup.itemArray.first(where: { $0.representedObject as? String == arg }) else {
                    complain("no summary route \(arg)")
                    return 2
                }
                window.summaryPopup.select(item)
                window.summaryPopup.sendAction(window.summaryPopup.action, to: window.summaryPopup.target)
            case "summary-model":
                window.select(.summaries)
                window.summaryModelField.stringValue = arg
                window.summaryModelField.sendAction(window.summaryModelField.action, to: window.summaryModelField.target)
            case "summary-auto":
                window.select(.summaries)
                window.summaryAutoBox.performClick(nil)
            case "summary-format":
                window.select(.summaries)
                guard let item = window.summaryFormatPopup.itemArray.first(where: { $0.representedObject as? String == arg }) else {
                    complain("no summary format \(arg)")
                    return 2
                }
                window.summaryFormatPopup.select(item)
                window.summaryFormatPopup.sendAction(window.summaryFormatPopup.action, to: window.summaryFormatPopup.target)
            case "summary-name":
                window.select(.summaries)
                window.summaryNameField.stringValue = arg
                window.summaryNameField.sendAction(window.summaryNameField.action, to: window.summaryNameField.target)
            case "summary-edit-format":
                window.select(.summaries)
                guard !window.summaryEditFormat.isHidden else { complain("Edit Format… is not shown"); return 2 }
                window.summaryEditFormat.performClick(nil)
            case "notes-folder":   // (the folder chooser's answer: a check opens none)
                window.select(.sharing)
                window.folderForCheck = arg
                window.notesChoose.performClick(nil)
            case "notes-clear", "notes-auto", "notes-transcript", "notes-tasks":
                window.select(.sharing)
                (name == "notes-clear" ? window.notesClear : name == "notes-auto" ? window.notesAutoBox
                    : name == "notes-transcript" ? window.notesTranscriptBox : window.notesTasksBox).performClick(nil)
            case "slack", "slack-auto", "slack-remove", "slack-test", "slack-people", "slack-guide":
                window.select(.sharing)
                (name == "slack" ? window.slackBox : name == "slack-auto" ? window.slackAutoBox
                    : name == "slack-remove" ? window.slackRemove : name == "slack-test" ? window.slackTest
                    : name == "slack-people" ? window.slackPeople : window.slackGuide).performClick(nil)
            case "slack-token":
                window.select(.sharing)
                window.slackTokenField.stringValue = arg
                window.slackSave.performClick(nil)
            case "slack-token-return":   // (Return in the token field)
                window.select(.sharing)
                window.slackTokenField.stringValue = arg
                window.slackTokenField.sendAction(window.slackTokenField.action, to: window.slackTokenField.target)
            case "slack-me":
                window.select(.sharing)
                window.slackMeField.stringValue = arg
                window.slackMeField.sendAction(window.slackMeField.action, to: window.slackMeField.target)
            case "summary-key":
                window.select(.summaries)
                window.summaryKeyField.stringValue = arg
                window.summarySave.performClick(nil)
            case "summary-remove", "summary-test", "summary-sign-in", "summary-get":
                window.select(.summaries)
                (name == "summary-remove" ? window.summaryRemove : name == "summary-test" ? window.summaryTest
                    : name == "summary-sign-in" ? window.summarySignIn : window.summaryGet).performClick(nil)
            case "answer":
                SettingsWindow.answers.append(arg == "yes")
            case "login", "update-check":
                window.select(.general)
                (name == "login" ? window.loginBox : window.updateBox).performClick(nil)
            case "interface":
                window.select(.general)
                guard let item = window.interfacePopup.itemArray.first(where: { $0.representedObject as? String == arg }) else {
                    complain("no interface language \(arg)")
                    return 2
                }
                window.interfacePopup.select(item)
                window.interfacePopup.sendAction(window.interfacePopup.action, to: window.interfacePopup.target)
            case "unload":
                window.select(.general)
                guard let minutes = Int(arg), window.unloadPopup.indexOfItem(withTag: minutes) >= 0 else {
                    complain("unload: one of 0, 1, 5, 15, 30, 60")
                    return 2
                }
                window.unloadPopup.selectItem(withTag: minutes)
                window.unloadPopup.sendAction(window.unloadPopup.action, to: window.unloadPopup.target)
            case "search":
                window.select(.languages)
                window.search.stringValue = arg
                window.controlTextDidChange(Notification(name: NSControl.textDidChangeNotification, object: window.search))
            case "language":
                if window.page != .languages { window.select(.languages) }
                guard let row = window.rows.firstIndex(of: arg),
                      let cell = window.table.view(atColumn: 0, row: row, makeIfNecessary: true) as? LanguageRow else {
                    complain("language \(arg) is not in the list")
                    return 2
                }
                cell.box.performClick(nil)
            case "dictation-language":
                window.select(.languages)
                guard let item = window.dictationPopup.itemArray.first(where: { $0.representedObject as? String == arg }) else {
                    complain("\(arg) is not a language that is on")
                    return 2
                }
                window.dictationPopup.select(item)
                window.dictationPopup.sendAction(window.dictationPopup.action, to: window.dictationPopup.target)
            case "meeting-language":
                window.select(.languages)
                guard let item = window.meetingPopup.itemArray.first(where: { $0.representedObject as? String == arg }) else {
                    complain("\(arg) is not in the meeting language's pop-up")
                    return 2
                }
                window.meetingPopup.select(item)
                window.meetingPopup.sendAction(window.meetingPopup.action, to: window.meetingPopup.target)
            case "set":
                // (another program writes a settings file while the window is open; BMeet looks every 2 s)
                let parts = arg.split(separator: "=", maxSplits: 1, omittingEmptySubsequences: false).map(String.init)
                guard parts.count == 2, !parts[0].isEmpty, !parts[0].hasPrefix("."), !parts[0].contains("/") else {
                    complain("set:FILE=VALUE")
                    return 2
                }
                Settings.set(parts[0], parts[1])
                app.settingsChanged()
            case "shortcut":
                let parts = arg.split(separator: "=", maxSplits: 1).map(String.init)
                guard parts.count == 2, let recorder = window.recorders[parts[0]] else { complain("shortcut:ACTION=KEYS"); return 2 }
                if window.page != .shortcuts { window.select(.shortcuts) }
                recorder.performClick(nil)
                guard let event = keyEvent(parts[1]) else { complain("keys \(parts[1])"); return 2 }
                recorder.take(event)
            case "restore-shortcuts":
                window.select(.shortcuts)
                window.restoreButton.performClick(nil)
            default:
                complain("unknown act \(act)")
                return 2
            }
            settle()
        }
        var files: [String: String] = [:]
        for name in (try? FileManager.default.contentsOfDirectory(atPath: Paths.config.path)) ?? [] {
            files[name] = (try? String(contentsOf: Paths.config.appendingPathComponent(name), encoding: .utf8)) ?? ""
        }
        out(["files": files, "shortcuts": app.hotKeys.labels, "page": window.page.rawValue, "page_height": pageHeight(window),
             "title": window.window.title,
             "toolbar": (window.window.toolbar?.items ?? []).map(\.label), "message": window.shortcutMessage.stringValue,
             "rows": Array(window.rows.prefix(6)), "lang": Interface.language, "recording": window.recorders.values.contains(where: \.isRecording),
             "unload": window.unloadPopup.titleOfSelectedItem ?? "", "dictation_language": Settings.language,
             "dictation_popup": window.dictationPopup.itemTitles,
             "meeting_language": ["chosen": window.meetingPopup.selectedItem?.representedObject as? String ?? "",
                                  "popup": window.meetingPopup.itemTitles],
             "hold": window.holdBox.state == .on,
             "video_audio": ["chosen": window.videoSoundPopup.selectedItem?.representedObject as? String ?? "",
                             "popup": window.videoSoundPopup.itemTitles, "enabled": window.videoSoundPopup.isEnabled],
             "summary": ["route": window.summaryPopup.selectedItem?.representedObject as? String ?? "",
                         "status": window.summaryStatus.stringValue, "test": window.summaryTestResult.stringValue,
                         "key_field": window.summaryKeyField.stringValue, "key_placeholder": window.summaryKeyField.placeholderString ?? "",
                         "model": window.summaryModelField.stringValue, "model_placeholder": window.summaryModelField.placeholderString ?? "",
                         "auto": window.summaryAutoBox.state == .on, "sign_in": SettingsWindow.signIns,
                         "opened": SettingsWindow.opened, "popup": window.summaryPopup.itemTitles,
                         "sign_in_shown": !window.summarySignIn.isHidden, "get_shown": !window.summaryGet.isHidden,
                         "get_title": window.summaryGet.title, "key_shown": !window.summaryKeyField.isHiddenOrHasHiddenAncestor,
                         "format": window.summaryFormatPopup.selectedItem?.representedObject as? String ?? "",
                         "format_popup": window.summaryFormatPopup.itemTitles, "format_note": window.summaryFormatNote.stringValue,
                         "edit_format_shown": !window.summaryEditFormat.isHiddenOrHasHiddenAncestor,
                         "name": window.summaryNameField.stringValue,
                         "name_shown": !window.summaryNameField.isHiddenOrHasHiddenAncestor],
             "sharing": ["folder": window.notesFolderText.stringValue, "folder_tooltip": window.notesFolderText.toolTip ?? "",
                         "notes_status": window.notesStatus.stringValue,
                         "notes_auto": window.notesAutoBox.state == .on, "notes_transcript": window.notesTranscriptBox.state == .on,
                         "notes_tasks": window.notesTasksBox.state == .on, "notes_switches": window.notesAutoBox.isEnabled,
                         "slack": window.slackBox.state == .on, "slack_status": window.slackStatus.stringValue,
                         "token_empty": window.slackTokenField.stringValue.isEmpty,   // (never what is in it)
                         "token_placeholder": window.slackTokenField.placeholderString ?? "",
                         "me": window.slackMeField.stringValue, "slack_auto": window.slackAutoBox.state == .on,
                         "slack_controls": window.slackMeField.isEnabled, "test": window.slackTestResult.stringValue],
             "edited": SettingsWindow.edited,
             "texts": texts(in: window.window.contentView ?? NSView()),
             "disabled": disabledButtons(in: window.window.contentView ?? NSView())])
        return 0
    }

    /// The titles of the buttons and switches that cannot be clicked now.
    static func disabledButtons(in view: NSView) -> [String] {
        if view.isHidden { return [] }
        let mine = (view as? NSButton).flatMap { $0.isEnabled || $0.title.isEmpty ? nil : [$0.title] } ?? []
        return mine + view.subviews.flatMap(disabledButtons)
    }

    /// A key press as the recorder gets it: "ctrl+option+j", "delete", "esc", "h".
    private static func keyEvent(_ keys: String) -> NSEvent? {
        var flags: NSEvent.ModifierFlags = []
        var code: UInt16?
        for part in keys.split(separator: "+").map(String.init) {
            switch part {
            case "ctrl": flags.insert(.control)
            case "option": flags.insert(.option)
            case "cmd": flags.insert(.command)
            case "shift": flags.insert(.shift)
            case "delete": code = 0x33
            case "esc": code = 0x35
            default: code = HotKeys.keyCodes[part].map { UInt16($0) }
            }
        }
        guard let code else { return nil }
        return NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: flags, timestamp: 0, windowNumber: 0, context: nil,
                                characters: "", charactersIgnoringModifiers: "", isARepeat: false, keyCode: code)
    }

    // MARK: the control socket

    static func ready() { out(["ready": true, "socket": Paths.runtime.appendingPathComponent("agent.sock").path]) }

    static func handled(_ req: [String: Any], _ answer: [String: Any], by app: AppDelegate) {
        var line: [String: Any] = ["op": req["op"] as? String ?? "", "answer": answer,
                                   "panel_shown": app.dictation.panelShown, "dictation": app.dictation.state.rawValue,
                                   "dictation_language": app.dictation.language, "panel_status": app.dictation.panelStatus]
        if req["op"] as? String == "settings" {
            line["page"] = app.settings.page.rawValue
            line["shown"] = app.settings.window.isVisible
        }
        out(line)
    }

    // MARK: push to talk

    /// Works BMeet's handlers of the dictation shortcuts with scripted presses and releases, on a
    /// clock the script sets, with a stand-in speech engine and the microphone question answered
    /// by the script. No key is pressed or posted and nothing is pasted (a check never pastes).
    private static func talkCheck(_ events: [String]) -> Int32 {
        let app = AppDelegate(checking: true)
        app.drivenByCheck = true
        let base = Date(timeIntervalSince1970: 1_000_000)
        var down = Set<String>()
        var question: ((Bool) -> Void)?
        var asked = 0
        app.talk.clock = { base }
        app.talk.isDown = { down.contains($0) }
        Microphone.askForCheck = { done in question = done; asked += 1 }
        func phase() -> String {
            switch app.dictation.phase { case .idle: "idle"; case .starting: "starting"; case .recording: "recording"
            case .transcribing: "transcribing" }
        }
        func report(_ event: String, _ extra: [String: Any] = [:]) {
            out(["event": event, "phase": phase(), "asked": asked, "state": app.dictation.state.rawValue,
                 "clipboard": app.dictation.clipboardOnly, "engine": app.dictation.hasEngine].merging(extra) { $1 })
        }
        func settle() {   // (the stand-in engine answers a stop with its end)
            let end = Date().addingTimeInterval(5)
            repeat { RunLoop.main.run(until: Date().addingTimeInterval(0.05)) }
                while app.dictation.state == .transcribing && Date() < end
        }
        for event in events {
            let (name, arg) = event.firstIndex(of: ":").map { (String(event[..<$0]), String(event[event.index(after: $0)...])) } ?? (event, "")
            switch name {
            case "at":
                guard let seconds = Double(arg) else { complain("at:SECONDS"); return 2 }
                app.talk.clock = { base.addingTimeInterval(seconds) }
                continue
            case "press":
                guard HotKeys.defaults.contains(where: { $0.0 == arg }) else { complain("no shortcut \(arg)"); return 2 }
                down.insert(arg)
                app.hotKey(arg)
            case "release":
                down.remove(arg)
                app.hotKeyReleased(arg)
            case "up":
                down.remove(arg)
                continue
            case "mic":
                guard let answer = question else { complain("no microphone question is pending"); return 2 }
                question = nil
                answer(arg == "yes")
            case "settle": settle()
            case "switch":
                Settings.set("push-to-talk", arg == "off" ? "off" : "on")
                continue
            case "dictation": Feature.dictation.set(arg != "off"); app.settingsChanged()
            case "modifiers":
                let looks = arg.split(separator: ",").map { part -> CGEventFlags in
                    var flags: CGEventFlags = []
                    for m in part.split(separator: "+") {
                        switch m {
                        case "ctrl": flags.insert(.maskControl)
                        case "option": flags.insert(.maskAlternate)
                        case "shift": flags.insert(.maskShift)
                        case "cmd": flags.insert(.maskCommand)
                        default: break
                        }
                    }
                    return flags
                }
                guard !looks.isEmpty else { complain("modifiers:FLAGS,..."); return 2 }
                var looked = 0
                var result: [String: Any] = [:]
                ModifierWait.run(flags: { defer { looked += 1 }; return looks[min(looked, looks.count - 1)] },
                                 schedule: { _, work in work() }) { waited, timedOut in
                    result = ["waited": waited, "timed_out": timedOut, "looks": looked]
                }
                report(event, result)
                continue
            default:
                complain("unknown event \(event)")
                return 2
            }
            report(event)
        }
        Microphone.askForCheck = nil
        app.dictation.cancel()
        app.dictation.stopEngine()
        return 0
    }

    // MARK: registering shortcuts

    private static func hotkeyCheck() -> Int32 {
        // (never one the running BMeet or another app may hold: all four modifiers and F13–F20)
        let rare = { (combo: String) -> Bool in
            let parts = Set(combo.split(separator: "+").map(String.init))
            return parts.isSuperset(of: ["ctrl", "option", "shift", "cmd"]) && parts.count == 5
                && parts.contains { ["f13", "f14", "f15", "f16", "f17", "f18", "f19", "f20"].contains($0) }
        }
        let combos = HotKeys.configured().map(\.1).filter { $0 != "none" }
        guard !combos.isEmpty, combos.allSatisfy(rare) else {
            complain("--hotkey-check registers shortcuts for real: every shortcut in its hotkeys file must be ctrl+option+shift+cmd with one of f13..f20")
            return 2
        }
        let app = AppDelegate(checking: true)
        let keys = app.hotKeys!
        keys.dryRun = false
        func step(_ name: String) {
            out(["step": name, "registered": keys.registeredCount, "shortcuts": keys.labels, "taken": keys.taken])
        }
        keys.register()
        step("start")
        Feature.dictation.set(false); app.settingsChanged(); step("dictation off")
        Feature.meetings.set(false); app.settingsChanged(); step("meetings off")
        Feature.dictation.set(true); app.settingsChanged(); step("dictation on")
        Feature.meetings.set(true); app.settingsChanged(); step("meetings on")
        var map = Dictionary(uniqueKeysWithValues: HotKeys.configured())
        map["dictate"] = "ctrl+option+shift+cmd+f20"
        HotKeys.write(map); app.settingsChanged(); step("dictate changed")
        app.pauseHotKeys(true); step("paused")
        app.pauseHotKeys(false); step("resumed")
        let taken = !keys.taken.isEmpty
        keys.unregister()
        step("end")
        return taken ? 1 : 0
    }
}
