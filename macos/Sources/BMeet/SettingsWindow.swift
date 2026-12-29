// BMeet.app's Settings window: General, Features, Languages, Shortcuts and About, behind a
// toolbar, the Mac way. It opens from the menu (Settings… ⌘,, About BMeet) and from the control
// socket's "settings" op (bmeet-ctl settings PAGE). Each control saves at once, into its file in
// ~/.config/bmeet (Paths.swift, Settings), and BMeet.app follows it at once
// (AppDelegate.settingsChanged); the BMeet window and bmeet-ctl read the same files. A check
// builds and draws it without ever showing it (Checks.swift).

import AppKit
import UniformTypeIdentifiers

final class SettingsWindow: NSObject, NSToolbarDelegate, NSWindowDelegate, NSTableViewDataSource, NSTableViewDelegate,
                            NSSearchFieldDelegate {
    enum Page: String, CaseIterable {
        case general, features, languages, shortcuts, summaries, sharing, about

        var title: String {
            switch self {
            case .general: return L("General")
            case .features: return L("Features")
            case .languages: return L("Languages")
            case .shortcuts: return L("Shortcuts")
            case .summaries: return L("Summaries")
            case .sharing: return L("Sharing")
            case .about: return L("About")
            }
        }

        var symbol: String {
            switch self {
            case .general: return "gearshape"
            case .features: return "switch.2"
            case .languages: return "globe"
            case .shortcuts: return "keyboard"
            case .summaries: return "text.alignleft"
            case .sharing: return "square.and.arrow.up"
            case .about: return "info.circle"
            }
        }
    }

    /// The width of every page; and the height none may pass, so the window fits a 13-inch
    /// screen with the menu bar, the Dock and its own toolbar.
    static let width: CGFloat = 520
    static let maxHeight: CGFloat = 600
    static let insets = NSEdgeInsets(top: 20, left: 24, bottom: 22, right: 24)
    /// A check: nothing is ever shown; a question is answered from this list (or "no").
    static var offScreen = false
    static var answers: [Bool] = []

    let window: NSWindow
    private unowned let app: AppDelegate
    private(set) var page: Page = .general
    private(set) var pages: [Page: NSView] = [:]
    private let container = NSView()

    // General
    private(set) var interfacePopup = NSPopUpButton()
    private(set) var loginBox = NSButton()
    private(set) var updateBox = NSButton()
    private(set) var unloadPopup = NSPopUpButton()
    private var pasteStatus = NSTextField()
    private var pasteButton = NSButton()
    private var pasteRows: [NSGridRow] = []
    // Features
    private(set) var featureBoxes: [Feature: NSButton] = [:]
    private(set) var liveBox = NSButton()
    private var liveRow = NSView()
    private(set) var speakersBox = NSButton()
    private(set) var voicesBox = NSButton()
    private(set) var videoSoundPopup = NSPopUpButton()
    // Languages
    private(set) var dictationPopup = NSPopUpButton()
    private(set) var search = NSSearchField()
    private(set) var table = NSTableView()
    private(set) var rows: [String] = []
    private var languageNote = NSTextField()
    private var automaticNote = NSTextField()
    private(set) var meetingPopup = NSPopUpButton()
    private var languagesStack: (stack: NSStackView, dictationNote: NSView)?
    // Shortcuts
    private(set) var recorders: [String: ShortcutRecorder] = [:]
    private var notes: [String: NSTextField] = [:]
    private(set) var shortcutMessage = NSTextField()
    private(set) var restoreButton = NSButton()
    private(set) var holdBox = NSButton()
    /// A check: every shortcut's note shows this text (the longest a row can get).
    var notesForCheck: String?
    // Summaries
    private(set) var summaryPopup = NSPopUpButton()
    private var summaryRouteNote = NSTextField()
    private(set) var summaryStatus = NSTextField()
    private(set) var summarySignIn = NSButton()
    private(set) var summaryGet = NSButton()
    private(set) var summaryKeyField = NSSecureTextField()
    private(set) var summarySave = NSButton()
    private(set) var summaryRemove = NSButton()
    private(set) var summaryModelField = NSTextField()
    private(set) var summaryAutoBox = NSButton()
    private(set) var summaryTest = NSButton()
    private(set) var summaryTestResult = NSTextField()
    private(set) var summaryFormatPopup = NSPopUpButton()
    private(set) var summaryEditFormat = NSButton()
    private(set) var summaryFormatNote = NSTextField()
    private(set) var summaryNameField = NSTextField()
    /// The files Edit Format… and Edit People… would have opened in a check, and whether each was made.
    static var edited: [[String: Any]] = []
    private var summaryRows: [NSGridRow] = []
    /// What the tool last said about the route on show, and the check's own stand-in for it.
    private(set) var summaryState = SummaryState()
    var summaryForCheck: SummaryState?
    private var summaryAsked = 0
    /// A check: the Terminal windows Sign In… would have opened, and the pages Get … would have shown.
    static var signIns: [String] = []
    static var opened: [String] = []
    // Sharing
    private(set) var notesFolderText = NSTextField()
    private(set) var notesStatus = NSTextField()
    private(set) var notesChoose = NSButton()
    private(set) var notesClear = NSButton()
    private(set) var notesAutoBox = NSButton()
    private(set) var notesTranscriptBox = NSButton()
    private(set) var notesTasksBox = NSButton()
    private(set) var slackBox = NSButton()
    private(set) var slackStatus = NSTextField()
    private(set) var slackTokenField = NSSecureTextField()
    private(set) var slackSave = NSButton()
    private(set) var slackRemove = NSButton()
    private(set) var slackMeField = NSTextField()
    private(set) var slackAutoBox = NSButton()
    private(set) var slackPeople = NSButton()
    private(set) var slackTest = NSButton()
    private(set) var slackTestResult = NSTextField()
    private(set) var slackGuide = NSButton()
    /// What the tools last said, and a check's own stand-ins for them (and for the folder chooser).
    private(set) var notesState = NotesState()
    private(set) var slackState = SlackState()
    var notesStateForCheck: NotesState?
    var slackStateForCheck: SlackState?
    var slackTestForCheck: String?
    var folderForCheck: String?
    private var notesAsked = 0
    private var slackAsked = 0
    static let slackGuideURL = "https://github.com/baakhoff/bmeet/blob/main/docs/slack.md"
    // About
    private var updateText = NSTextField()
    private var updateButton = NSButton()
    private var updateSpinner = NSProgressIndicator()
    private var modelsGrid = NSGridView()
    /// A check: the About page shows this instead of what BMeet knows about updates.
    var updateForCheck: UpdateState?

    struct UpdateState {
        var checking = false
        var available: (version: String, url: String)?
        var checked: Date?
        var error: String?
    }

    init(app: AppDelegate) {
        self.app = app
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: SettingsWindow.width + 48, height: 400),
                          styleMask: [.titled, .closable], backing: .buffered, defer: true)
        super.init()
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.contentView = container
        window.toolbarStyle = .preference
        let toolbar = NSToolbar(identifier: "BMeetSettings")
        toolbar.delegate = self
        toolbar.displayMode = .iconAndLabel
        toolbar.allowsUserCustomization = false
        window.toolbar = toolbar
        build()
        select(.general)
    }

    /// Shows the window on `page` (in a check: only selects it).
    func show(_ page: Page) {
        select(page)
        guard !SettingsWindow.offScreen else { return }
        if !window.isVisible { window.center() }
        NSApp.activate(ignoringOtherApps: true)
        window.makeKeyAndOrderFront(nil)
    }

    func select(_ page: Page) {
        for recorder in recorders.values { recorder.stop() }
        self.page = page
        window.toolbar?.selectedItemIdentifier = NSToolbarItem.Identifier(page.rawValue)
        window.title = page.title
        fill(page)
        guard let view = pages[page] else { return }
        container.subviews.forEach { $0.removeFromSuperview() }
        view.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(view)
        let i = SettingsWindow.insets
        NSLayoutConstraint.activate([
            view.topAnchor.constraint(equalTo: container.topAnchor, constant: i.top),
            view.leadingAnchor.constraint(equalTo: container.leadingAnchor, constant: i.left),
        ])
        let size = NSSize(width: SettingsWindow.width + i.left + i.right, height: ceil(view.fittingSize.height) + i.top + i.bottom)
        let top = window.frame.maxY
        window.setContentSize(size)
        if window.isVisible { window.setFrameTopLeftPoint(NSPoint(x: window.frame.minX, y: top)) }
        container.layoutSubtreeIfNeeded()
    }

    /// The interface language changed: every page is built again, in it.
    func rebuild() {
        for recorder in recorders.values { recorder.stop() }
        build()
        for item in window.toolbar?.items ?? [] {
            if let p = Page(rawValue: item.itemIdentifier.rawValue) { item.label = p.title }
        }
        select(page)
    }

    /// The files changed: the controls show them (not while a shortcut is being recorded).
    func fill() {
        guard !recorders.values.contains(where: \.isRecording) else { return }
        fill(page)
    }

    func fillAbout() { if page == .about { fill(.about) } }

    private func fill(_ page: Page) {
        switch page {
        case .general: fillGeneral()
        case .features: fillFeatures()
        case .languages: fillLanguages()
        case .shortcuts: fillShortcuts()
        case .summaries: fillSummaries()
        case .sharing: fillSharing()
        case .about: fillAboutPage()
        }
    }

    func windowWillClose(_ notification: Notification) {
        for recorder in recorders.values { recorder.stop() }
    }

    // MARK: the toolbar

    func toolbarAllowedItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] {
        Page.allCases.map { NSToolbarItem.Identifier($0.rawValue) }
    }

    func toolbarDefaultItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] {
        toolbarAllowedItemIdentifiers(toolbar)
    }

    func toolbarSelectableItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] {
        toolbarAllowedItemIdentifiers(toolbar)
    }

    func toolbar(_ toolbar: NSToolbar, itemForItemIdentifier id: NSToolbarItem.Identifier,
                 willBeInsertedIntoToolbar flag: Bool) -> NSToolbarItem? {
        guard let page = Page(rawValue: id.rawValue) else { return nil }
        let item = NSToolbarItem(itemIdentifier: id)
        item.label = page.title
        item.image = NSImage(systemSymbolName: page.symbol, accessibilityDescription: nil)
        item.target = self
        item.action = #selector(toolbarClicked(_:))
        return item
    }

    @objc private func toolbarClicked(_ sender: NSToolbarItem) {
        if let page = Page(rawValue: sender.itemIdentifier.rawValue) { select(page) }
    }

    // MARK: building

    private func build() {
        pages = [.general: buildGeneral(), .features: buildFeatures(), .languages: buildLanguages(),
                 .shortcuts: buildShortcuts(), .summaries: buildSummaries(), .sharing: buildSharing(), .about: buildAbout()]
    }

    private func stack(_ views: [NSView], spacing: CGFloat = 8) -> NSStackView {
        let s = NSStackView(views: views)
        s.orientation = .vertical
        s.alignment = .leading
        s.spacing = spacing
        s.translatesAutoresizingMaskIntoConstraints = false
        s.widthAnchor.constraint(equalToConstant: SettingsWindow.width).isActive = true
        return s
    }

    private func caption(_ text: String, width: CGFloat) -> NSTextField {
        let label = NSTextField(wrappingLabelWithString: text)
        label.font = .systemFont(ofSize: NSFont.smallSystemFontSize)
        label.textColor = .secondaryLabelColor
        label.preferredMaxLayoutWidth = width
        label.translatesAutoresizingMaskIntoConstraints = false
        label.widthAnchor.constraint(equalToConstant: width).isActive = true
        return label
    }

    private func rowLabel(_ text: String) -> NSTextField {
        let label = NSTextField(labelWithString: text)
        label.alignment = .right
        return label
    }

    private func checkbox(_ title: String, _ action: Selector) -> NSButton {
        NSButton(checkboxWithTitle: title, target: self, action: action)
    }

    private func button(_ title: String, _ action: Selector) -> NSButton {
        let b = NSButton(title: title, target: self, action: action)
        b.bezelStyle = .rounded
        return b
    }

    private func separator() -> NSBox {
        let line = NSBox()
        line.boxType = .separator
        line.translatesAutoresizingMaskIntoConstraints = false
        line.widthAnchor.constraint(equalToConstant: SettingsWindow.width).isActive = true
        return line
    }

    /// `view`, moved right by `by` points (a caption under a checkbox starts where its title does).
    private func indent(_ view: NSView, by: CGFloat = 20) -> NSView {
        let box = NSView()
        box.translatesAutoresizingMaskIntoConstraints = false
        view.translatesAutoresizingMaskIntoConstraints = false
        box.addSubview(view)
        NSLayoutConstraint.activate([
            view.leadingAnchor.constraint(equalTo: box.leadingAnchor, constant: by),
            view.trailingAnchor.constraint(lessThanOrEqualTo: box.trailingAnchor),
            view.topAnchor.constraint(equalTo: box.topAnchor),
            view.bottomAnchor.constraint(equalTo: box.bottomAnchor),
        ])
        return box
    }

    /// A grid of right-aligned labels and their controls, with captions under the controls.
    /// Rows are [label or nil, control]; a nil control makes a separator across both columns.
    private func form(_ rows: [(String?, NSView?)]) -> (grid: NSGridView, rows: [NSGridRow]) {
        let labels = rows.compactMap { $0.0 }.map(rowLabel)
        let first = ceil(labels.map(\.intrinsicContentSize.width).max() ?? 0)
        let grid = NSGridView(numberOfColumns: 2, rows: 0)
        grid.columnSpacing = 10
        grid.rowSpacing = 4
        grid.column(at: 0).xPlacement = .trailing
        grid.column(at: 0).width = first
        grid.rowAlignment = .firstBaseline
        var made: [NSGridRow] = []
        var labelIndex = 0
        for (title, view) in rows {
            let label: NSView
            if title != nil {
                label = labels[labelIndex]
                labelIndex += 1
            } else {
                label = NSGridCell.emptyContentView
            }
            if let view {
                made.append(grid.addRow(with: [label, view]))
            } else {
                let row = grid.addRow(with: [separator(), NSGridCell.emptyContentView])
                grid.mergeCells(inHorizontalRange: NSRange(location: 0, length: 2), verticalRange: NSRange(location: grid.numberOfRows - 1, length: 1))
                row.topPadding = 6
                row.bottomPadding = 6
                made.append(row)
            }
        }
        return (grid, made)
    }

    // MARK: General

    private func buildGeneral() -> NSView {
        let labels = [L("Language:"), L("Free memory after:"), L("Pasting:"), L("Settings files:")]
        let first = ceil(labels.map { rowLabel($0).intrinsicContentSize.width }.max() ?? 0)
        let second = SettingsWindow.width - first - 10

        interfacePopup = NSPopUpButton(frame: .zero, pullsDown: false)
        let system = Interface.languages.first { $0.code == Interface.resolve("system") }?.name ?? "English"
        interfacePopup.addItem(withTitle: L("System (%@)", system))
        interfacePopup.lastItem?.representedObject = "system"
        for language in Interface.languages {
            interfacePopup.addItem(withTitle: language.name)
            interfacePopup.lastItem?.representedObject = language.code
        }
        interfacePopup.target = self
        interfacePopup.action = #selector(interfaceChanged)
        let interfaceNote = caption(L("The language of BMeet's menu, its Settings and its notifications. The BMeet window follows it too."), width: second)

        loginBox = checkbox(L("Start BMeet at login"), #selector(loginChanged))
        updateBox = checkbox(L("Check for updates automatically"), #selector(updateCheckChanged))
        let updateNote = caption(L("Once a day BMeet asks GitHub for its list of releases. Nothing about you or your use of BMeet is sent."), width: second)

        unloadPopup = NSPopUpButton(frame: .zero, pullsDown: false)
        for (minutes, title) in [(0, L("Right after use")), (1, L("1 minute")), (5, L("5 minutes")), (15, L("15 minutes")),
                                 (30, L("30 minutes")), (60, L("60 minutes"))] {
            unloadPopup.addItem(withTitle: title)
            unloadPopup.lastItem?.tag = minutes
        }
        unloadPopup.target = self
        unloadPopup.action = #selector(unloadChanged)
        let unloadNote = caption(L("How long a speech model stays in memory after it was last used. Loading Whisper turbo again takes a few seconds; the first time after an update, while macOS compiles it, a few minutes."), width: second)

        pasteStatus = NSTextField(labelWithString: "")
        pasteButton = button(L("Allow Pasting…"), #selector(allowPasting))
        let pasteRow = NSStackView(views: [pasteStatus, pasteButton])
        pasteRow.spacing = 8
        let pasteNote = caption(L("BMeet pastes what you dictate with ⌘V, which macOS allows in Privacy & Security → Accessibility. Without it the text stays on the clipboard."), width: second)

        let folder = button(L("Open in Finder"), #selector(openSettingsFolder))
        let folderNote = caption(L("~/.config/bmeet, one file for each setting. BMeet follows changes made there too."), width: second)

        let (grid, rows) = form([
            (labels[0], interfacePopup), (nil, interfaceNote),
            (nil, nil),
            (nil, loginBox), (nil, updateBox), (nil, updateNote),
            (nil, nil),
            (labels[1], unloadPopup), (nil, unloadNote),
            (nil, nil),
            (labels[2], pasteRow), (nil, pasteNote),
            (labels[3], folder), (nil, folderNote),
        ])
        rows[4].topPadding = 2      // (the two switches together)
        rows[12].topPadding = 8
        pasteRows = [rows[10], rows[11]]
        return stack([grid])
    }

    private func fillGeneral() {
        let choice = Settings.interfaceLanguage
        if let item = interfacePopup.itemArray.first(where: { $0.representedObject as? String == choice }) {
            interfacePopup.select(item)
        }
        loginBox.state = Settings.startAtLogin ? .on : .off
        updateBox.state = Settings.updateCheck ? .on : .off
        let minutes = Settings.unloadAfter
        if unloadPopup.indexOfItem(withTag: minutes) < 0 {   // (a value written by hand)
            unloadPopup.addItem(withTitle: L("%d min", minutes))
            unloadPopup.lastItem?.tag = minutes
        }
        unloadPopup.selectItem(withTag: minutes)
        let dictationOn = Feature.dictation.isOn
        for row in pasteRows { row.isHidden = !dictationOn }
        let allowed = AXIsProcessTrusted()
        pasteStatus.stringValue = allowed ? "✓ " + L("Allowed") : L("Not allowed yet")
        pasteButton.isHidden = allowed
    }

    @objc private func interfaceChanged() {
        Settings.set("interface-language", interfacePopup.selectedItem?.representedObject as? String ?? "system")
        app.settingsChanged()
    }

    @objc private func loginChanged() {
        Settings.set("start-at-login", loginBox.state == .on ? "on" : "off")
        app.settingsChanged()
    }

    @objc private func updateCheckChanged() {
        Settings.set("update-check", updateBox.state == .on ? "on" : "off")
        app.settingsChanged()
    }

    @objc private func unloadChanged() {
        Settings.set("unload-after", "\(unloadPopup.selectedItem?.tag ?? 5)")
        app.settingsChanged()
    }

    @objc private func allowPasting() {
        guard !SettingsWindow.offScreen else { return }
        let options = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
        _ = AXIsProcessTrustedWithOptions(options)
    }

    @objc private func openSettingsFolder() {
        guard !SettingsWindow.offScreen else { return }
        try? FileManager.default.createDirectory(at: Paths.config, withIntermediateDirectories: true)
        NSWorkspace.shared.open(Paths.config)
    }

    // MARK: Features

    private func buildFeatures() -> NSView {
        let width = SettingsWindow.width - 20
        var views: [NSView] = []
        var gaps: [(NSView, CGFloat)] = []
        func add(_ box: NSButton, _ text: String, last: Bool = false) {
            let note = indent(caption(text, width: width))
            views += [box, note]
            gaps += [(box, 2), (note, last ? 8 : 14)]
        }
        featureBoxes = [:]
        for feature in Feature.allCases {
            let box = checkbox(featureTitle(feature), #selector(featureChanged(_:)))
            box.identifier = NSUserInterfaceItemIdentifier(feature.rawValue)
            featureBoxes[feature] = box
        }
        liveBox = checkbox(L("Show the words while you speak"), #selector(liveChanged))
        liveRow = indent(liveBox)
        speakersBox = checkbox(L("Tell speakers apart"), #selector(speakersChanged))
        voicesBox = checkbox(L("Remember voices"), #selector(voicesChanged))

        add(featureBoxes[.dictation]!, L("Speak, and the text is pasted where you were typing or put on the clipboard. A small panel at the bottom of the screen shows that BMeet listens."))
        views.append(liveRow)
        gaps.append((liveRow, 14))
        add(featureBoxes[.meetings]!, L("Records your microphone and what your Mac plays, and saves a transcript of the call with who said what."))
        gaps[gaps.count - 1].1 = 6
        videoSoundPopup = NSPopUpButton(frame: .zero, pullsDown: false)
        for (sound, title) in [(VideoSound.app, L("The window's application")), (.system, L("Everything this Mac plays"))] {
            videoSoundPopup.addItem(withTitle: title)
            videoSoundPopup.lastItem?.representedObject = sound.rawValue
        }
        videoSoundPopup.target = self
        videoSoundPopup.action = #selector(videoSoundChanged)
        let videoLine = NSStackView(views: [NSTextField(labelWithString: L("Sound of a meeting with video:")), videoSoundPopup])
        videoLine.spacing = 8
        let videoRow = indent(videoLine)
        let videoNote = indent(caption(L("With your microphone: what the window's application plays, in its other windows and tabs too, or what every application on this Mac plays."), width: width))
        views += [videoRow, videoNote]
        gaps += [(videoRow, 4), (videoNote, 14)]
        add(featureBoxes[.inPersonMeetings]!, L("Records only your microphone, for a meeting in the room, and tells the voices on it apart."))
        add(speakersBox, L("Meeting transcripts get Person 1, Person 2, … instead of only You and Remote. The meeting audio stays in memory until that is done."))
        add(voicesBox, L("Later meetings call the people you named by their names. BMeet keeps a voice fingerprint of each: biometric data about other people, so turn it on only where that is fine. Turning it off forgets them all."))
        add(featureBoxes[.fileTranscription]!, L("Turns audio and video files into text: Transcribe a File… in the menu, the BMeet window and Finder's Quick Actions."), last: true)
        let footnote = caption(L("A feature that is off leaves BMeet's menu and shortcuts. The transcripts you have stay in the BMeet window."), width: SettingsWindow.width)
        let line = separator()
        views += [line, footnote]
        gaps.append((line, 10))
        let s = stack(views)
        for (view, gap) in gaps { s.setCustomSpacing(gap, after: view) }
        return s
    }

    func featureTitle(_ feature: Feature) -> String {
        switch feature {
        case .dictation: return L("Dictation")
        case .meetings: return L("Online meetings")
        case .inPersonMeetings: return L("In-person meetings")
        case .fileTranscription: return L("File transcription")
        }
    }

    private func fillFeatures() {
        for (feature, box) in featureBoxes { box.state = feature.isOn ? .on : .off }
        liveBox.state = Settings.liveText ? .on : .off
        liveRow.isHidden = !Feature.dictation.isOn
        speakersBox.state = Settings.speakers ? .on : .off
        voicesBox.state = Settings.rememberVoices ? .on : .off
        let sound = Settings.videoSound.rawValue
        videoSoundPopup.select(videoSoundPopup.itemArray.first { $0.representedObject as? String == sound })
        videoSoundPopup.isEnabled = Feature.meetings.isOn
    }

    /// (a meeting with video that runs keeps the sound it started with)
    @objc private func videoSoundChanged() {
        guard let sound = videoSoundPopup.selectedItem?.representedObject as? String else { return }
        Settings.set("video-audio", sound)
        app.settingsChanged()
    }

    @objc private func featureChanged(_ sender: NSButton) {
        guard let feature = Feature(rawValue: sender.identifier?.rawValue ?? "") else { return }
        feature.set(sender.state == .on)
        app.settingsChanged()
        fillFeatures()
    }

    @objc private func liveChanged() {
        Settings.set("live-dictation", liveBox.state == .on ? "on" : "off")
        app.settingsChanged()
    }

    @objc private func speakersChanged() {
        Settings.set("speakers", speakersBox.state == .on ? "on" : "off")
        app.settingsChanged()
    }

    /// Remembered voices, with the BMeet window's caution: turning them on says what is kept
    /// and asks; turning them off forgets every fingerprint (asked first when there are some).
    @objc private func voicesChanged() {
        let on = voicesBox.state == .on
        voicesBox.state = on ? .off : .on   // (as it was, until the answer)
        let kept = (try? FileManager.default.contentsOfDirectory(atPath: Paths.voices.path))?.isEmpty == false
        let apply = { [weak self] in
            Settings.set("remember-voices", on ? "on" : "off")
            if !on { try? FileManager.default.removeItem(at: Paths.voices) }
            self?.app.settingsChanged()
            self?.fillFeatures()
        }
        if !on && !kept {
            apply()
        } else if on {
            ask(L("Remember voices?"),
                L("BMeet will keep a voice fingerprint of each person in your meetings, 192 numbers from which no audio or words can be recovered, and later meetings call the people you named by their names. Fingerprints are biometric data about other people: turn this on only where that is fine."),
                L("Remember Voices")) { if $0 { apply() } }
        } else {
            ask(L("Forget all remembered voices?"), L("BMeet deletes every voice fingerprint it keeps, your own too. Later meetings number the people again."),
                L("Forget Voices")) { if $0 { apply() } }
        }
    }

    /// A question as a sheet on this window; done(true) for `yes`.
    private func ask(_ question: String, _ text: String, _ yes: String, done: @escaping (Bool) -> Void) {
        if SettingsWindow.offScreen {
            done(SettingsWindow.answers.isEmpty ? false : SettingsWindow.answers.removeFirst())
            return
        }
        let alert = NSAlert()
        alert.messageText = question
        alert.informativeText = text
        alert.addButton(withTitle: yes)
        alert.addButton(withTitle: L("Cancel"))
        alert.beginSheetModal(for: window) { done($0 == .alertFirstButtonReturn) }
    }

    // MARK: Languages

    private func buildLanguages() -> NSView {
        let label = NSTextField(labelWithString: L("Dictation language:"))
        dictationPopup = NSPopUpButton(frame: .zero, pullsDown: false)
        dictationPopup.target = self
        dictationPopup.action = #selector(dictationLanguageChanged)
        let row = NSStackView(views: [label, dictationPopup])
        row.spacing = 8
        let rowNote = caption(L("The language you dictate in now. The language shortcut goes to the next language that is on."), width: SettingsWindow.width)
        automaticNote = caption(L("Automatic: BMeet listens to the first seconds of each dictation and picks one of the languages that are on."), width: SettingsWindow.width)
        let meetingLabel = NSTextField(labelWithString: L("Meeting language:"))
        meetingPopup = NSPopUpButton(frame: .zero, pullsDown: false)
        meetingPopup.target = self
        meetingPopup.action = #selector(meetingLanguageChanged)
        let meetingRow = NSStackView(views: [meetingLabel, meetingPopup])
        meetingRow.spacing = 8
        // (the two pop-ups start at the same place)
        let labelWidth = ceil(max(label.intrinsicContentSize.width, meetingLabel.intrinsicContentSize.width))
        for l in [label, meetingLabel] {
            l.alignment = .right
            l.widthAnchor.constraint(equalToConstant: labelWidth).isActive = true
        }
        let meetingNote = caption(L("Automatic listens to several parts of the recording and picks one language for the whole meeting. Choose a language when BMeet picks the wrong one."), width: SettingsWindow.width)
        search = NSSearchField()
        search.placeholderString = L("Search languages")
        search.delegate = self
        search.translatesAutoresizingMaskIntoConstraints = false
        search.widthAnchor.constraint(equalToConstant: SettingsWindow.width).isActive = true

        table = NSTableView()
        let column = NSTableColumn(identifier: NSUserInterfaceItemIdentifier("language"))
        column.width = SettingsWindow.width - 24
        table.addTableColumn(column)
        table.headerView = nil
        table.rowHeight = 24
        table.selectionHighlightStyle = .none
        table.dataSource = self
        table.delegate = self
        table.usesAlternatingRowBackgroundColors = true
        let scroll = NSScrollView()
        scroll.documentView = table
        scroll.hasVerticalScroller = true
        scroll.borderType = .bezelBorder
        scroll.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            scroll.widthAnchor.constraint(equalToConstant: SettingsWindow.width),
            scroll.heightAnchor.constraint(equalToConstant: 264),
        ])
        let giga = FileManager.default.fileExists(atPath: Paths.models.appendingPathComponent("gigaam-v3-ctc-ru/model.mlmodelc").path)
        languageNote = caption(giga
            ? L("Russian is transcribed with GigaAM v3 (Sber), which makes about 20 % fewer errors than Whisper on Russian speech. Whisper takes the other languages.")
            : L("Russian is transcribed with Whisper here: GigaAM v3 is not installed (the installer's --no-gigaam)."),
            width: SettingsWindow.width)
        let onNote = caption(L("At least one language stays on."), width: SettingsWindow.width)
        let s = stack([row, rowNote, automaticNote, meetingRow, meetingNote, search, scroll, languageNote, onNote])
        s.setCustomSpacing(2, after: row)
        s.setCustomSpacing(4, after: rowNote)
        s.setCustomSpacing(12, after: automaticNote)
        s.setCustomSpacing(2, after: meetingRow)
        s.setCustomSpacing(12, after: meetingNote)
        s.setCustomSpacing(4, after: languageNote)
        languagesStack = (s, rowNote)
        return s
    }

    private func fillLanguages() {
        let on = Settings.languages
        dictationPopup.removeAllItems()
        // (Automatic first, with two or more languages on, as in the shortcut's cycle)
        automaticNote.isHidden = on.count < 2
        for code in (on.count >= 2 ? [Settings.automatic] : []) + on {
            dictationPopup.addItem(withTitle: Interface.languageName(code))
            dictationPopup.lastItem?.representedObject = code
        }
        if let item = dictationPopup.itemArray.first(where: { $0.representedObject as? String == Settings.language }) {
            dictationPopup.select(item)
        }
        if let (s, note) = languagesStack { s.setCustomSpacing(automaticNote.isHidden ? 12 : 4, after: note) }
        fillMeetingLanguage(on)
        sortRows()
    }

    /// Automatic, then the languages that are on. A language the file names that is not on (written
    /// by hand, or turned off since) is one more item, chosen: the engine takes any language Whisper
    /// knows. A word that is no language shows Automatic. Nothing is written until a choice is made.
    private func fillMeetingLanguage(_ on: [String]) {
        let chosen = Settings.meetingLanguage
        var codes = [Settings.automatic] + on
        if whisperLanguages.contains(chosen) && !on.contains(chosen) { codes.append(chosen) }
        meetingPopup.removeAllItems()
        for code in codes {
            meetingPopup.addItem(withTitle: Interface.languageName(code))
            meetingPopup.lastItem?.representedObject = code
        }
        meetingPopup.selectItem(at: codes.firstIndex(of: chosen) ?? 0)
    }

    /// The languages that are on first, in their order (⌃⌥⇧H's), then the others by name; only
    /// the ones the search finds.
    private func sortRows() {
        let on = Settings.languages
        let others = whisperLanguages.filter { !on.contains($0) }.sorted {
            Interface.languageName($0).compare(Interface.languageName($1), locale: Interface.locale) == .orderedAscending
        }
        let words = search.stringValue.trimmingCharacters(in: .whitespaces)
        let english = Locale(identifier: "en")
        rows = (on + others).filter { code in
            words.isEmpty || code.hasPrefix(words.lowercased())
                || Interface.languageName(code).range(of: words, options: [.caseInsensitive, .diacriticInsensitive]) != nil
                || (english.localizedString(forLanguageCode: code) ?? "").range(of: words, options: [.caseInsensitive, .diacriticInsensitive]) != nil
        }
        table.reloadData()
    }

    func controlTextDidChange(_ note: Notification) {
        if note.object as? NSSearchField === search { sortRows() }
    }

    func numberOfRows(in tableView: NSTableView) -> Int { rows.count }

    func tableView(_ tableView: NSTableView, viewFor tableColumn: NSTableColumn?, row: Int) -> NSView? {
        let id = NSUserInterfaceItemIdentifier("languageRow")
        let cell = (tableView.makeView(withIdentifier: id, owner: self) as? LanguageRow) ?? LanguageRow(target: self, action: #selector(languageToggled(_:)))
        cell.identifier = id
        let code = rows[row]
        let on = Settings.languages
        cell.show(code: code, name: Interface.languageName(code), on: on.contains(code), current: code == Settings.language && on.contains(code),
                  last: on == [code])
        return cell
    }

    @objc private func languageToggled(_ sender: NSButton) {
        guard let code = sender.identifier?.rawValue else { return }
        var on = Settings.languages
        if sender.state == .on {
            if !on.contains(code) { on.append(code) }
        } else {
            on.removeAll { $0 == code }
        }
        guard !on.isEmpty else {   // (the last one stays on)
            sender.state = .on
            return
        }
        Settings.setLanguages(on)
        app.settingsChanged()
        let keep = rows
        fillLanguages()
        // (the rows keep their places until the page is shown again: a row does not jump away under the mouse)
        if Set(keep) == Set(rows) { rows = keep; table.reloadData() }
    }

    @objc private func dictationLanguageChanged() {
        guard let code = dictationPopup.selectedItem?.representedObject as? String else { return }
        Settings.set("language", code)
        app.settingsChanged()
        table.reloadData()
    }

    /// The next meeting pass reads it: nothing restarts.
    @objc private func meetingLanguageChanged() {
        guard let code = meetingPopup.selectedItem?.representedObject as? String else { return }
        Settings.set("meeting-language", code)
        app.settingsChanged()
    }

    // MARK: Shortcuts

    private func shortcutName(_ action: String) -> String {
        switch action {
        case "dictate": return L("Dictate")
        case "dictate-clipboard": return L("Dictate to the clipboard")
        case "language": return L("Next dictation language")
        case "meeting": return L("Start or stop a meeting")
        case "meeting-in-person": return L("Start or stop an in-person meeting")
        default: return action
        }
    }

    private func buildShortcuts() -> NSView {
        let intro = caption(L("Click a shortcut and press the new keys. ⌫ turns it off, Esc leaves it as it was. The shortcuts work in every app while BMeet runs."), width: SettingsWindow.width)
        recorders = [:]
        notes = [:]
        let grid = NSGridView(numberOfColumns: 3, rows: 0)
        grid.columnSpacing = 10
        grid.rowSpacing = 10
        grid.rowAlignment = .firstBaseline
        grid.column(at: 0).xPlacement = .trailing
        let width = [L("Press the keys…"), L("Off"), "⌃⌥⇧⌘Space"].map { title -> CGFloat in
            let b = NSButton(title: title, target: nil, action: nil)
            b.bezelStyle = .rounded
            return ceil(b.intrinsicContentSize.width)
        }.max() ?? 120
        let names = HotKeys.defaults.map { shortcutName($0.0) }
        let first = ceil(names.map { rowLabel($0).intrinsicContentSize.width }.max() ?? 0)
        let third = SettingsWindow.width - first - width - 2 * grid.columnSpacing
        for (action, _) in HotKeys.defaults {
            let recorder = ShortcutRecorder(hotKey: action)
            recorder.translatesAutoresizingMaskIntoConstraints = false
            recorder.widthAnchor.constraint(equalToConstant: width).isActive = true
            recorder.onStart = { [weak self] in
                self?.shortcutMessage.stringValue = ""
                self?.app.pauseHotKeys(true)
            }
            recorder.onStop = { [weak self] in self?.app.pauseHotKeys(false) }
            recorder.onKeys = { [weak self] combo in self?.shortcutChosen(action, combo) }
            recorder.onRefused = { [weak self] in
                self?.shortcutMessage.stringValue = L("Use ⌃, ⌥ or ⌘ with a letter, a digit or Space, or an F key.")
            }
            let note = NSTextField(wrappingLabelWithString: "")
            note.font = .systemFont(ofSize: NSFont.smallSystemFontSize)
            note.preferredMaxLayoutWidth = third
            note.translatesAutoresizingMaskIntoConstraints = false
            note.widthAnchor.constraint(equalToConstant: third).isActive = true
            recorders[action] = recorder
            notes[action] = note
            grid.addRow(with: [rowLabel(shortcutName(action)), recorder, note])
        }
        grid.column(at: 0).width = first
        shortcutMessage = NSTextField(wrappingLabelWithString: "")
        shortcutMessage.font = .systemFont(ofSize: NSFont.smallSystemFontSize)
        shortcutMessage.textColor = .systemRed
        shortcutMessage.preferredMaxLayoutWidth = SettingsWindow.width
        shortcutMessage.translatesAutoresizingMaskIntoConstraints = false
        shortcutMessage.widthAnchor.constraint(equalToConstant: SettingsWindow.width).isActive = true
        restoreButton = button(L("Restore Defaults"), #selector(restoreShortcuts))
        holdBox = checkbox(L("Hold the dictation shortcut to talk"), #selector(holdChanged))
        let holdNote = indent(caption(L("Hold it while you speak and let go to stop and paste. A short press still starts a dictation, and the next press stops it."), width: SettingsWindow.width - 20))
        let footnote = caption(L("A feature's shortcuts are off while the feature is off on the Features page. ⌃⌥ with a letter is rarely taken by other apps."), width: SettingsWindow.width)
        let s = stack([intro, grid, shortcutMessage, holdBox, holdNote, restoreButton, footnote])
        s.setCustomSpacing(16, after: intro)
        s.setCustomSpacing(10, after: grid)
        s.setCustomSpacing(2, after: holdBox)
        s.setCustomSpacing(14, after: holdNote)
        s.setCustomSpacing(14, after: restoreButton)
        return s
    }

    private func fillShortcuts() {
        holdBox.state = Settings.pushToTalk ? .on : .off
        holdBox.isEnabled = Feature.dictation.isOn
        let combos = Dictionary(uniqueKeysWithValues: HotKeys.configured())
        for (action, recorder) in recorders {
            recorder.combo = combos[action] ?? "none"
            let featureOn = Feature.of(hotKey: action)?.isOn != false
            recorder.isEnabled = featureOn
            let note = notes[action]
            if let text = notesForCheck {
                note?.stringValue = text
                note?.textColor = .secondaryLabelColor
            } else if !featureOn {
                note?.stringValue = L("Off on the Features page")
                note?.textColor = .secondaryLabelColor
            } else if app.hotKeys.taken[action] != nil {
                note?.stringValue = L("Taken by another app")
                note?.textColor = .systemRed
            } else {
                note?.stringValue = ""
            }
        }
    }

    /// A shortcut recorded (or "none"): saved, unless another action has the same keys.
    private func shortcutChosen(_ action: String, _ combo: String) {
        var combos = Dictionary(uniqueKeysWithValues: HotKeys.configured())
        if combo != "none", let mine = HotKeys.parse(combo) {
            for (other, _) in HotKeys.defaults where other != action {
                if let theirs = HotKeys.parse(combos[other] ?? "none"), theirs.0 == mine.0, theirs.1 == mine.1 {
                    shortcutMessage.stringValue = L("%@ is already the shortcut for “%@”.", mine.2, shortcutName(other))
                    fillShortcuts()
                    return
                }
            }
        }
        combos[action] = combo
        HotKeys.write(combos)
        shortcutMessage.stringValue = ""
        app.settingsChanged()
        fillShortcuts()
    }

    @objc private func holdChanged() {
        Settings.set("push-to-talk", holdBox.state == .on ? "on" : "off")
        app.settingsChanged()
        fillShortcuts()
    }

    @objc private func restoreShortcuts() {
        HotKeys.write([:])
        shortcutMessage.stringValue = ""
        app.settingsChanged()
        fillShortcuts()
    }

    // MARK: Summaries

    private static let installPages = ["claude": "https://code.claude.com/docs/en/setup", "codex": "https://developers.openai.com/codex/cli"]

    private func summaryRouteTitle(_ route: String) -> String {
        switch route {
        case "claude": return L("Claude (your Claude subscription, through Claude Code)")
        case "codex": return L("ChatGPT (your ChatGPT subscription, through Codex)")
        case "anthropic": return L("Anthropic API key")
        case "openai": return L("OpenAI API key")
        default: return L("Off")
        }
    }

    private func summaryRouteText(_ route: String) -> String {
        switch route {
        case "claude": return L("BMeet runs the Claude Code you installed and signed in to, with no tools and none of your own settings or memory. It never reads your login.")
        case "codex": return L("BMeet runs the Codex you installed and signed in to with your ChatGPT account, in its most restricted mode. It never reads your login.")
        case "anthropic": return L("BMeet sends the meeting's text to Anthropic's API with your own key.")
        case "openai": return L("BMeet sends the meeting's text to OpenAI's API with your own key.")
        default: return L("BMeet makes no summaries and sends nothing anywhere.")
        }
    }

    private func buildSummaries() -> NSView {
        let labels = [L("Connect with:"), L("Status:"), L("API key:"), L("Model:"), L("Format:"), L("Your name:")]
        let first = ceil(labels.map { rowLabel($0).intrinsicContentSize.width }.max() ?? 0)
        let second = SettingsWindow.width - first - 10

        summaryPopup = NSPopUpButton(frame: .zero, pullsDown: false)
        for route in Settings.summaryRoutes {
            summaryPopup.addItem(withTitle: summaryRouteTitle(route))
            summaryPopup.lastItem?.representedObject = route
        }
        summaryPopup.target = self
        summaryPopup.action = #selector(summaryRouteChanged)
        summaryRouteNote = caption("", width: second)

        summaryStatus = NSTextField(wrappingLabelWithString: "")
        summaryStatus.preferredMaxLayoutWidth = second
        summaryStatus.translatesAutoresizingMaskIntoConstraints = false
        summaryStatus.widthAnchor.constraint(equalToConstant: second).isActive = true
        summaryStatus.isSelectable = true
        summarySignIn = button(L("Sign In…"), #selector(summarySignInClicked))
        summaryGet = button(L("Get Claude Code…"), #selector(summaryGetClicked))
        let again = button(L("Check Again"), #selector(summaryCheckAgain))
        let statusButtons = NSStackView(views: [summarySignIn, summaryGet, again])
        statusButtons.spacing = 8
        let statusBox = NSStackView(views: [summaryStatus, statusButtons])
        statusBox.orientation = .vertical
        statusBox.alignment = .leading
        statusBox.spacing = 6

        summaryKeyField = NSSecureTextField()
        summaryKeyField.target = self
        summaryKeyField.action = #selector(summarySaveKey)
        summaryKeyField.translatesAutoresizingMaskIntoConstraints = false
        summaryKeyField.widthAnchor.constraint(equalToConstant: 190).isActive = true
        summarySave = button(L("Save"), #selector(summarySaveKey))
        summaryRemove = button(L("Remove"), #selector(summaryRemoveKey))
        let keyRow = NSStackView(views: [summaryKeyField, summarySave, summaryRemove])
        keyRow.spacing = 8
        let keyNote = caption(L("Press Return to save it. It is kept in your Keychain, never in a file of BMeet's, and shown here only as saved."), width: second)

        summaryModelField = NSTextField()
        summaryModelField.target = self
        summaryModelField.action = #selector(summaryModelChanged)
        summaryModelField.translatesAutoresizingMaskIntoConstraints = false
        summaryModelField.widthAnchor.constraint(equalToConstant: 260).isActive = true
        let modelNote = caption(L("Optional: leave it empty for the default. Choosing another way to connect clears it."), width: second)

        summaryFormatPopup = NSPopUpButton(frame: .zero, pullsDown: false)
        for (format, title) in zip(Settings.summaryFormats, [L("Brief"), L("Detailed"), L("Custom")]) {
            summaryFormatPopup.addItem(withTitle: title)
            summaryFormatPopup.lastItem?.representedObject = format
        }
        summaryFormatPopup.target = self
        summaryFormatPopup.action = #selector(summaryFormatChanged)
        summaryEditFormat = button(L("Edit Format…"), #selector(summaryEditFormatClicked))
        let formatRow = NSStackView(views: [summaryFormatPopup, summaryEditFormat])
        formatRow.spacing = 8
        summaryFormatNote = caption("", width: second)

        summaryNameField = NSTextField()
        summaryNameField.target = self
        summaryNameField.action = #selector(summaryNameChanged)
        summaryNameField.translatesAutoresizingMaskIntoConstraints = false
        summaryNameField.widthAnchor.constraint(equalToConstant: 260).isActive = true
        let nameNote = caption(L("A summary then calls you by it instead of “You”."), width: second)

        summaryAutoBox = checkbox(L("Summarise each meeting by itself"), #selector(summaryAutoChanged))
        let autoNote = indent(caption(L("When a meeting's transcript is final, BMeet puts its summary above it. The BMeet window and bmeet-ctl summarize make one whenever you ask."), width: second - 20))

        summaryTest = button(L("Test Connection"), #selector(summaryTestClicked))
        summaryTestResult = NSTextField(wrappingLabelWithString: "")
        summaryTestResult.preferredMaxLayoutWidth = second
        summaryTestResult.translatesAutoresizingMaskIntoConstraints = false
        summaryTestResult.widthAnchor.constraint(equalToConstant: second).isActive = true
        summaryTestResult.isSelectable = true

        let (grid, rows) = form([
            (labels[0], summaryPopup), (nil, summaryRouteNote),
            (labels[1], statusBox),
            (labels[2], keyRow), (nil, keyNote),
            (labels[3], summaryModelField), (nil, modelNote),
            (labels[4], formatRow), (nil, summaryFormatNote),
            (labels[5], summaryNameField), (nil, nameNote),
            (nil, nil),
            (nil, summaryAutoBox), (nil, autoNote),
            (nil, summaryTest), (nil, summaryTestResult),
        ])
        summaryRows = rows
        let line = separator()
        let privacy = caption(L("A summary sends the meeting's text to Anthropic or OpenAI, depending on how you connect. The audio and the voices never leave this Mac, and nothing is sent while this is off."), width: SettingsWindow.width)
        privacy.textColor = .labelColor
        let s = stack([grid, line, privacy], spacing: 10)
        return s
    }

    private func fillSummaries() {
        let route = Settings.summary
        if let item = summaryPopup.itemArray.first(where: { $0.representedObject as? String == route }) { summaryPopup.select(item) }
        summaryRouteNote.stringValue = summaryRouteText(route)
        summaryModelField.stringValue = Settings.summaryModel
        summaryAutoBox.state = Settings.summaryAuto ? .on : .off
        let format = Settings.summaryFormat
        if let item = summaryFormatPopup.itemArray.first(where: { $0.representedObject as? String == format }) { summaryFormatPopup.select(item) }
        summaryEditFormat.isHidden = format != "custom"
        summaryFormatNote.stringValue = summaryFormatText(format)
        summaryNameField.stringValue = Settings.name
        let api = route == "anthropic" || route == "openai"
        let cli = route == "claude" || route == "codex"
        let on = route != "off"
        // rows: 0 route, 1 its note, 2 status, 3 key, 4 key note, 5 model, 6 model note, 7 format, 8 its note,
        // 9 name, 10 its note, 11 rule, 12 auto, 13 its note, 14 test, 15 its result
        for (i, row) in summaryRows.enumerated() {
            switch i {
            case 2: row.isHidden = !on
            case 3, 4: row.isHidden = !api
            case 5...15: row.isHidden = !on
            default: break
            }
        }
        summarySignIn.isHidden = !cli
        summaryGet.isHidden = !cli
        summaryGet.title = route == "codex" ? L("Get Codex…") : L("Get Claude Code…")
        summaryTestResult.stringValue = ""
        refreshSummary()
    }

    /// Asks the tool how the route stands (nothing is sent), and shows it.
    private func refreshSummary() {
        let route = Settings.summary
        summaryAsked += 1
        let asked = summaryAsked
        if let forced = summaryForCheck {
            showSummary(forced)
            return
        }
        guard route != "off" else { return showSummary(SummaryState()) }
        summaryStatus.stringValue = L("Checking…")
        SummaryTool.check(route: route, test: false) { [weak self] state in
            guard let self, asked == self.summaryAsked else { return }
            self.showSummary(state)
        }
    }

    private func showSummary(_ state: SummaryState) {
        summaryState = state
        let route = state.route
        let name = route == "codex" ? "Codex" : "Claude Code"
        var lines: [String] = []
        if state.failed {
            lines = [state.detail]
        } else if route == "claude" || route == "codex" {
            lines.append(state.program.map { L("%@ is installed: %@", name, ($0 as NSString).abbreviatingWithTildeInPath) } ?? L("%@ is not installed", name))
            if state.program != nil {
                lines.append(state.signedIn == true
                             ? "✓ " + (state.account.map { L("Signed in as %@", $0) } ?? L("Signed in"))
                             : L("Not signed in"))
                if state.signedIn == true && !state.ready { lines.append(state.detail) }
            }
        } else if route == "anthropic" || route == "openai" {
            lines.append(state.key == true ? "✓ " + L("A key is saved in your Keychain") : L("No key saved yet"))
            if state.key == true && !state.ready { lines.append(state.detail) }
        }
        if state.ready && !state.failed { lines.append(L("Ready. The default model is %@.", state.model == "default" ? L("the program's own") : state.model)) }
        summaryStatus.stringValue = lines.joined(separator: "\n")
        let api = route == "anthropic" || route == "openai"
        if api {
            summaryKeyField.stringValue = ""
            summaryKeyField.placeholderString = state.key == true ? L("Key saved") : L("Paste your key")
            summaryRemove.isEnabled = state.key == true
            summarySave.isEnabled = true
        }
        summaryModelField.placeholderString = state.model == "default" || state.model.isEmpty ? L("Default") : state.model
        summaryGet.isHidden = !(route == "claude" || route == "codex") || state.program != nil
        summarySignIn.isEnabled = state.program != nil
        summarySignIn.isHidden = !(route == "claude" || route == "codex") || state.program == nil || state.signedIn == true
        summaryTest.isEnabled = state.ready || state.failed == false && (state.program != nil || state.key == true)
    }

    @objc private func summaryRouteChanged() {
        let route = summaryPopup.selectedItem?.representedObject as? String ?? "off"
        guard route != Settings.summary else { return }
        Settings.set("summary", route)
        Settings.set("summary-model", "")   // (a model belongs to its route)
        app.settingsChanged()
        fillSummaries()
    }

    @objc private func summaryModelChanged() {
        Settings.set("summary-model", summaryModelField.stringValue.trimmingCharacters(in: .whitespaces))
        app.settingsChanged()
    }

    @objc private func summaryAutoChanged() {
        Settings.set("summary-auto", summaryAutoBox.state == .on ? "on" : "off")
        app.settingsChanged()
    }

    private func summaryFormatText(_ format: String) -> String {
        switch format {
        case "detailed": return L("By topic, with time ranges, a task list and a short version for a chat.")
        case "custom": return L("Your own format, in summary-format.md. Edit Format… makes it from Detailed when it is missing.")
        default: return L("An overview, decisions, action items and open questions.")
        }
    }

    @objc private func summaryFormatChanged() {
        guard let format = summaryFormatPopup.selectedItem?.representedObject as? String else { return }
        Settings.set("summary-format", format)
        app.settingsChanged()
        summaryEditFormat.isHidden = format != "custom"
        summaryFormatNote.stringValue = summaryFormatText(format)
    }

    @objc private func summaryNameChanged() {
        Settings.set("name", summaryNameField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines))
        app.settingsChanged()
    }

    /// Edit Format…: the user's own format. A missing summary-format.md is made first from the
    /// Detailed format's text, as bmeet-summarize prints it; one that is there, empty or not, is never
    /// written. Then it opens in the Mac's text editor.
    @objc private func summaryEditFormatClicked() {
        let url = Settings.file("summary-format.md")
        if exists(url) { return openInEditor(url, created: false) }
        summaryEditFormat.isEnabled = false
        SummaryTool.run(["--format-text", "detailed"]) { [weak self] code, out, _ in
            guard let self else { return }
            self.summaryEditFormat.isEnabled = true
            guard code == 0, !out.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                self.summaryFormatNote.stringValue = "✗ " + L("BMeet could not run its summary tool: run the installer again")
                return
            }
            let created = Paths.create(out, at: url)
            guard created || self.exists(url) else {
                self.summaryFormatNote.stringValue = "✗ " + L("%@ could not be written", url.lastPathComponent)
                return
            }
            self.openInEditor(url, created: created)
        }
    }

    /// Anything at `url`, a dangling link too.
    private func exists(_ url: URL) -> Bool { (try? FileManager.default.attributesOfItem(atPath: url.path)) != nil }

    /// Opens a file of the user's in the Mac's text editor (in a check: only notes it).
    private func openInEditor(_ url: URL, created: Bool) {
        if SettingsWindow.offScreen {
            SettingsWindow.edited.append(["file": url.lastPathComponent, "created": created])
            return
        }
        let workspace = NSWorkspace.shared
        guard let editor = workspace.urlForApplication(toOpen: .plainText) ?? workspace.urlForApplication(toOpen: url) else {
            workspace.open(url)
            return
        }
        workspace.open([url], withApplicationAt: editor, configuration: NSWorkspace.OpenConfiguration())
    }

    @objc private func summaryCheckAgain() {
        summaryTestResult.stringValue = ""
        refreshSummary()
    }

    @objc private func summarySaveKey() {
        let route = Settings.summary
        let key = summaryKeyField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard route == "anthropic" || route == "openai", !key.isEmpty else { return }
        summaryKeyField.stringValue = ""   // (at once: the key is in the tool's hands, not in this field)
        SummaryTool.setKey(route: route, key: key) { [weak self] problem in
            guard let self else { return }
            self.summaryTestResult.stringValue = problem.map { "✗ " + $0 } ?? ""
            self.refreshSummary()
        }
    }

    @objc private func summaryRemoveKey() {
        let route = Settings.summary
        guard route == "anthropic" || route == "openai" else { return }
        SummaryTool.removeKey(route: route) { [weak self] problem in
            guard let self else { return }
            self.summaryTestResult.stringValue = problem.map { "✗ " + $0 } ?? ""
            self.refreshSummary()
        }
    }

    @objc private func summaryTestClicked() {
        let route = Settings.summary
        guard route != "off" else { return }
        summaryTestResult.stringValue = L("Testing…")
        summaryTest.isEnabled = false
        SummaryTool.check(route: route, test: true) { [weak self] state in
            guard let self else { return }
            self.summaryTestResult.stringValue = (state.ready ? "✓ " : "✗ ") + state.detail
            self.summaryTest.isEnabled = true
        }
    }

    /// Sign In…: Terminal, with the program's own sign-in (the user's own action; a check only notes it).
    @objc private func summarySignInClicked() {
        let route = Settings.summary
        guard route == "claude" || route == "codex", let program = summaryState.program else { return }
        let command = route == "claude" ? "\(shellQuoted(program)) auth login" : "\(shellQuoted(program)) login"
        if SettingsWindow.offScreen {
            SettingsWindow.signIns.append(command)
            return
        }
        let script = Paths.cache.appendingPathComponent("sign-in.command")
        try? FileManager.default.createDirectory(at: Paths.cache, withIntermediateDirectories: true)
        let text = "#!/bin/bash\nclear\n\(command)\necho\nread -r -n 1 -s -p 'Press any key to close this window.'\n"
        guard (try? text.write(to: script, atomically: true, encoding: .utf8)) != nil else { return }
        try? FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: script.path)
        NSWorkspace.shared.open(script)
    }

    @objc private func summaryGetClicked() {
        guard let page = SettingsWindow.installPages[Settings.summary] else { return }
        if SettingsWindow.offScreen {
            SettingsWindow.opened.append(page)
            return
        }
        if let url = URL(string: page) { NSWorkspace.shared.open(url) }
    }

    private func shellQuoted(_ text: String) -> String { "'" + text.replacingOccurrences(of: "'", with: "'\\''") + "'" }

    // MARK: Sharing

    /// What Edit People… starts slack-people with: two examples, both comments, so nobody is mentioned yet.
    static let peopleExample = "# Anna = U0123ANNA01\n# Anna Smith = U0123ANNA01\n"

    private func buildSharing() -> NSView {
        let labels = [L("Notes folder:"), L("Status:"), L("Bot token:"), L("Your member ID:"), L("Mentions:")]
        let first = ceil(labels.map { rowLabel($0).intrinsicContentSize.width }.max() ?? 0)
        let second = SettingsWindow.width - first - 10

        notesFolderText = NSTextField(labelWithString: "")   // (one line however long the path: the tooltip has all of it)
        notesFolderText.lineBreakMode = .byTruncatingMiddle
        notesFolderText.translatesAutoresizingMaskIntoConstraints = false
        notesFolderText.widthAnchor.constraint(equalToConstant: second).isActive = true
        notesFolderText.isSelectable = true
        notesStatus = caption("", width: second)
        notesStatus.isSelectable = true
        notesChoose = button(L("Choose…"), #selector(notesChooseClicked))
        notesClear = button(L("Clear"), #selector(notesClearClicked))
        let folderButtons = NSStackView(views: [notesChoose, notesClear])
        folderButtons.spacing = 8
        let folderBox = NSStackView(views: [notesFolderText, notesStatus, folderButtons])
        folderBox.orientation = .vertical
        folderBox.alignment = .leading
        folderBox.spacing = 4
        folderBox.setCustomSpacing(6, after: notesStatus)
        notesAutoBox = checkbox(L("Save each follow-up there by itself"), #selector(notesSwitchChanged(_:)))
        notesTranscriptBox = checkbox(L("Include the transcript"), #selector(notesSwitchChanged(_:)))
        notesTasksBox = checkbox(L("Keep a tasks note"), #selector(notesSwitchChanged(_:)))
        let tasksNote = indent(caption(L("The tasks of each follow-up are collected in Meeting tasks.md."), width: second - 20))

        slackBox = checkbox(L("Send follow-ups to Slack"), #selector(slackChanged))
        slackStatus = NSTextField(wrappingLabelWithString: "")
        slackStatus.preferredMaxLayoutWidth = second
        slackStatus.translatesAutoresizingMaskIntoConstraints = false
        slackStatus.widthAnchor.constraint(equalToConstant: second).isActive = true
        slackStatus.isSelectable = true
        slackTokenField = NSSecureTextField()
        slackTokenField.target = self
        slackTokenField.action = #selector(slackSaveToken)
        slackTokenField.translatesAutoresizingMaskIntoConstraints = false
        slackTokenField.widthAnchor.constraint(equalToConstant: 190).isActive = true
        slackSave = button(L("Save"), #selector(slackSaveToken))
        slackRemove = button(L("Remove"), #selector(slackRemoveToken))
        let tokenRow = NSStackView(views: [slackTokenField, slackSave, slackRemove])
        tokenRow.spacing = 8
        let tokenNote = caption(L("Press Return to save it. It is kept in your Keychain and never shown again."), width: second)
        slackMeField = NSTextField()
        slackMeField.placeholderString = "U0123ABCDEF"
        slackMeField.target = self
        slackMeField.action = #selector(slackMeChanged)
        slackMeField.translatesAutoresizingMaskIntoConstraints = false
        slackMeField.widthAnchor.constraint(equalToConstant: 160).isActive = true
        slackAutoBox = checkbox(L("Send each follow-up to me by itself"), #selector(slackAutoChanged))
        let autoNote = indent(caption(L("It goes to your own direct message only, never to a channel or anyone else."), width: second - 20))
        slackPeople = button(L("Edit People…"), #selector(slackPeopleClicked))
        let peopleNote = caption(L("Only the people listed there are mentioned, where their names stand in a follow-up."), width: second)
        slackTest = button(L("Test Connection"), #selector(slackTestClicked))
        slackGuide = NSButton(title: "", target: self, action: #selector(slackGuideClicked))
        slackGuide.isBordered = false
        slackGuide.attributedTitle = NSAttributedString(string: L("How to set up Slack"),
                                                        attributes: [.foregroundColor: NSColor.linkColor, .font: NSFont.systemFont(ofSize: NSFont.systemFontSize)])
        let testRow = NSStackView(views: [slackTest, slackGuide])
        testRow.spacing = 12
        slackTestResult = NSTextField(wrappingLabelWithString: "")
        slackTestResult.preferredMaxLayoutWidth = second
        slackTestResult.translatesAutoresizingMaskIntoConstraints = false
        slackTestResult.widthAnchor.constraint(equalToConstant: second).isActive = true
        slackTestResult.isSelectable = true

        let (grid, rows) = form([
            (labels[0], folderBox),
            (nil, notesAutoBox), (nil, notesTranscriptBox), (nil, notesTasksBox), (nil, tasksNote),
            (nil, nil),
            (nil, slackBox),
            (labels[1], slackStatus),
            (labels[2], tokenRow), (nil, tokenNote),
            (labels[3], slackMeField),
            (nil, slackAutoBox), (nil, autoNote),
            (labels[4], slackPeople), (nil, peopleNote),
            (nil, testRow), (nil, slackTestResult),
        ])
        rows[1].topPadding = 6
        rows[7].topPadding = 4
        rows[11].topPadding = 2
        rows[15].topPadding = 4
        return stack([grid])
    }

    private func fillSharing() {
        let folder = Settings.notesFolder
        let hasFolder = !folder.isEmpty
        let shown = hasFolder ? (folder as NSString).abbreviatingWithTildeInPath : L("No folder is chosen: notes are off.")
        notesFolderText.stringValue = shown
        notesFolderText.toolTip = hasFolder ? folder : nil   // (the value as written, not shortened with ~)
        notesFolderText.textColor = hasFolder ? .labelColor : .secondaryLabelColor
        notesClear.isEnabled = hasFolder
        for (box, name) in [(notesAutoBox, "notes-auto"), (notesTranscriptBox, "notes-transcript"), (notesTasksBox, "notes-tasks")] {
            box.state = Settings.notesOn(name) ? .on : .off
            box.isEnabled = hasFolder
        }
        let on = Settings.slack
        slackBox.state = on ? .on : .off
        slackMeField.stringValue = Settings.slackMe
        slackAutoBox.state = Settings.slackAuto ? .on : .off
        for control in [slackTokenField, slackSave, slackRemove, slackMeField, slackAutoBox, slackPeople, slackTest] as [NSControl] {
            control.isEnabled = on
        }
        if !on { slackTokenField.stringValue = "" }
        slackTestResult.stringValue = slackTestForCheck ?? ""
        refreshNotes()
        refreshSlack()
    }

    /// Asks bmeet-notes how the folder stands (nothing is written), and shows it.
    private func refreshNotes() {
        notesAsked += 1
        let asked = notesAsked
        if let forced = notesStateForCheck { return showNotes(forced) }
        guard !Settings.notesFolder.isEmpty else { return showNotes(nil) }
        notesStatus.stringValue = L("Checking…")
        NotesTool.check { [weak self] state in
            guard let self, asked == self.notesAsked else { return }
            self.showNotes(state)
        }
    }

    private func showNotes(_ state: NotesState?) {
        notesState = state ?? NotesState()
        guard let state else {
            notesStatus.stringValue = L("An Obsidian vault or any folder of Markdown notes: BMeet saves each meeting's follow-up there.")
            return
        }
        notesStatus.stringValue = (state.ready ? "✓ " : "✗ ") + state.detail
    }

    /// Asks bmeet-slack how sending stands (no network), and shows it. With Slack off the tool is
    /// not started at all.
    private func refreshSlack() {
        slackAsked += 1
        let asked = slackAsked
        guard Settings.slack else { return showSlack(nil) }
        if let forced = slackStateForCheck { return showSlack(forced) }
        slackStatus.stringValue = L("Checking…")
        SlackTool.check(test: false) { [weak self] state in
            guard let self, asked == self.slackAsked else { return }
            self.showSlack(state)
        }
    }

    private func showSlack(_ state: SlackState?) {
        slackState = state ?? SlackState()
        guard let state else {
            slackStatus.stringValue = L("Off: BMeet sends nothing to Slack.")
            slackTokenField.placeholderString = L("Paste the bot token")
            return
        }
        slackStatus.stringValue = (state.ready ? "✓ " : "✗ ") + state.detail
        slackTokenField.placeholderString = state.token ? L("Token saved") : L("Paste the bot token")
        slackRemove.isEnabled = state.token
        slackTest.isEnabled = state.token
    }

    @objc private func notesChooseClicked() {
        if SettingsWindow.offScreen {   // (a check names the folder: no chooser)
            if let path = folderForCheck { takeNotesFolder(URL(fileURLWithPath: path)) }
            return
        }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.canCreateDirectories = true
        panel.message = L("Choose the folder where BMeet saves meeting notes")
        let folder = Settings.notesFolder
        if !folder.isEmpty { panel.directoryURL = URL(fileURLWithPath: (folder as NSString).expandingTildeInPath) }
        panel.beginSheetModal(for: window) { [weak self] response in
            guard response == .OK, let url = panel.url else { return }
            self?.takeNotesFolder(url)
        }
    }

    private func takeNotesFolder(_ url: URL) {
        Settings.set("notes-folder", url.standardizedFileURL.path)
        app.settingsChanged()
    }

    @objc private func notesClearClicked() {
        Settings.set("notes-folder", "")
        app.settingsChanged()
    }

    @objc private func notesSwitchChanged(_ sender: NSButton) {
        guard !Settings.notesFolder.isEmpty else { return fillSharing() }
        let name = sender === notesAutoBox ? "notes-auto" : sender === notesTranscriptBox ? "notes-transcript" : "notes-tasks"
        Settings.set(name, sender.state == .on ? "on" : "off")
        app.settingsChanged()
    }

    @objc private func slackChanged() {
        Settings.set("slack", slackBox.state == .on ? "on" : "off")
        app.settingsChanged()
    }

    @objc private func slackMeChanged() {
        guard Settings.slack else { return }
        Settings.set("slack-me", slackMeField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines))
        app.settingsChanged()
    }

    @objc private func slackAutoChanged() {
        guard Settings.slack else { return fillSharing() }
        Settings.set("slack-auto", slackAutoBox.state == .on ? "on" : "off")
        app.settingsChanged()
    }

    /// Save: the token goes to bmeet-slack on its standard input, and leaves this field at once.
    @objc private func slackSaveToken() {
        let token = slackTokenField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        slackTokenField.stringValue = ""
        guard Settings.slack, !token.isEmpty else { return }
        SlackTool.setToken(token) { [weak self] problem in
            guard let self else { return }
            self.slackTestResult.stringValue = problem.map { "✗ " + $0 } ?? ""
            self.refreshSlack()
        }
    }

    @objc private func slackRemoveToken() {
        guard Settings.slack else { return }
        SlackTool.removeToken { [weak self] problem in
            guard let self else { return }
            self.slackTestResult.stringValue = problem.map { "✗ " + $0 } ?? ""
            self.refreshSlack()
        }
    }

    /// Edit People…: slack-people in the Mac's text editor. A missing file is made first with two
    /// examples that are comments; one that is there is never written.
    @objc private func slackPeopleClicked() {
        guard Settings.slack else { return }
        let url = Settings.file("slack-people")
        let created = !exists(url) && Paths.create(SettingsWindow.peopleExample, at: url)
        guard created || exists(url) else {
            slackTestResult.stringValue = "✗ " + L("%@ could not be written", url.lastPathComponent)
            return
        }
        openInEditor(url, created: created)
        app.settingsChanged()
    }

    @objc private func slackTestClicked() {
        guard Settings.slack else { return }
        slackTestResult.stringValue = L("Testing…")
        slackTest.isEnabled = false
        SlackTool.check(test: true) { [weak self] state in
            guard let self else { return }
            self.slackTestResult.stringValue = (state.ready ? "✓ " : "✗ ") + state.detail
            self.slackTest.isEnabled = Settings.slack && self.slackState.token
        }
    }

    @objc private func slackGuideClicked() {
        if SettingsWindow.offScreen {
            SettingsWindow.opened.append(SettingsWindow.slackGuideURL)
            return
        }
        if let url = URL(string: SettingsWindow.slackGuideURL) { NSWorkspace.shared.open(url) }
    }

    // MARK: About

    private func buildAbout() -> NSView {
        // (BMeet.app's icon; a build run from the command line has none of its own)
        let own = Bundle.main.object(forInfoDictionaryKey: "CFBundleIconFile") != nil
        let icon = NSImageView(image: (own ? NSApp.applicationIconImage : NSImage(systemSymbolName: "mic.circle.fill", accessibilityDescription: nil))
                                      ?? NSImage())
        icon.imageScaling = .scaleProportionallyUpOrDown
        icon.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([icon.widthAnchor.constraint(equalToConstant: 64), icon.heightAnchor.constraint(equalToConstant: 64)])
        let name = NSTextField(labelWithString: "BMeet for macOS")
        name.font = .systemFont(ofSize: 17, weight: .semibold)
        let version = NSTextField(labelWithString: L("Version %@", app.version))
        version.textColor = .secondaryLabelColor
        version.isSelectable = true
        let textWidth = SettingsWindow.width - 64 - 14
        let what = caption(L("Dictation, meeting transcripts and file transcription on this Mac's Neural Engine. What you say stays on this Mac unless you turn on summaries."), width: textWidth)
        what.textColor = .labelColor
        what.font = .systemFont(ofSize: NSFont.systemFontSize)
        let texts = NSStackView(views: [name, version, what])
        texts.orientation = .vertical
        texts.alignment = .leading
        texts.spacing = 2
        texts.setCustomSpacing(8, after: version)
        let head = NSStackView(views: [icon, texts])
        head.alignment = .top
        head.spacing = 14

        updateSpinner = NSProgressIndicator()
        updateSpinner.style = .spinning
        updateSpinner.controlSize = .small
        updateSpinner.isDisplayedWhenStopped = false
        updateButton = button(L("Check Now"), #selector(updateClicked))
        let buttonWidth = [L("Check Now"), L("Update…")].map { title -> CGFloat in
            updateButton.title = title
            return ceil(updateButton.intrinsicContentSize.width)
        }.max() ?? 100
        updateButton.translatesAutoresizingMaskIntoConstraints = false
        updateButton.widthAnchor.constraint(equalToConstant: buttonWidth).isActive = true
        let news = button(L("What's New"), #selector(whatsNew))
        let newsWidth = ceil(news.intrinsicContentSize.width)
        updateText = caption("", width: SettingsWindow.width - buttonWidth - newsWidth - 16 - 3 * 8)
        updateText.textColor = .labelColor
        updateText.font = .systemFont(ofSize: NSFont.systemFontSize)
        updateText.isSelectable = true
        let updateRow = NSStackView(views: [updateText, updateSpinner, updateButton, news])
        updateRow.alignment = .centerY
        updateRow.spacing = 8

        let modelsTitle = NSTextField(labelWithString: L("Models and licences"))
        modelsTitle.font = .systemFont(ofSize: NSFont.systemFontSize, weight: .semibold)
        modelsGrid = NSGridView(numberOfColumns: 2, rows: 0)
        modelsGrid.columnSpacing = 16
        modelsGrid.rowSpacing = 3
        let m = Paths.models
        let models: [(String, String, URL?)] = [
            (L("Whisper large-v3-turbo (speech recognition)"), "MIT", m.appendingPathComponent("whisperkit/openai_whisper-large-v3-v20240930_626MB")),
            (L("Whisper small (translation into English)"), "MIT", m.appendingPathComponent("whisperkit/openai_whisper-small_216MB")),
            (L("GigaAM v3 by Sber (Russian)"), "MIT", m.appendingPathComponent("gigaam-v3-ctc-ru/model.mlmodelc")),
            (L("Nemotron 3 Diarization by NVIDIA (who speaks when)"), "OpenMDW-1.1",
             m.appendingPathComponent("speaker-diarization/nemotron-3-diarization/encoder.mlmodelc")),
            (L("TitaNet-small by NVIDIA (voice fingerprints)"), "CC-BY-4.0", m.appendingPathComponent("speaker-diarization/titanet.mlmodelc")),
            (L("WhisperKit by Argmax (Whisper on the Neural Engine)"), "MIT", nil),
            ("BMeet", "MIT", nil),
        ]
        for (title, licence, path) in models where path.map({ FileManager.default.fileExists(atPath: $0.path) }) ?? true {
            let t = NSTextField(labelWithString: title)
            t.font = .systemFont(ofSize: NSFont.smallSystemFontSize)
            let l = NSTextField(labelWithString: licence)
            l.font = .systemFont(ofSize: NSFont.smallSystemFontSize)
            l.textColor = .secondaryLabelColor
            modelsGrid.addRow(with: [t, l])
        }

        let home = NSButton(title: "", target: self, action: #selector(openHome))
        home.isBordered = false
        home.attributedTitle = NSAttributedString(string: "github.com/baakhoff/bmeet",
                                                  attributes: [.foregroundColor: NSColor.linkColor, .font: NSFont.systemFont(ofSize: NSFont.systemFontSize)])
        let logs = button(L("Open Log Folder"), #selector(openLogs))
        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)
        let bottom = NSStackView(views: [home, spacer, logs])
        bottom.translatesAutoresizingMaskIntoConstraints = false
        bottom.widthAnchor.constraint(equalToConstant: SettingsWindow.width).isActive = true
        let s = stack([head, separator(), updateRow, separator(), modelsTitle, modelsGrid, separator(), bottom])
        s.spacing = 12
        s.setCustomSpacing(6, after: modelsTitle)
        return s
    }

    /// What BMeet knows about updates now: a look that runs, bmeet-ctl's last answer
    /// (update.json), and the release the status names.
    private var updateState: UpdateState {
        if let updateForCheck { return updateForCheck }
        var state = UpdateState()
        state.checking = app.updateChecking
        if let u = app.status["update"] as? [String: Any], let v = u["version"] as? String {
            state.available = (v, u["url"] as? String ?? "")
        }
        if let data = try? Data(contentsOf: Paths.cache.appendingPathComponent("update.json")),
           let last = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] {
            state.checked = (last["checked"] as? Double).map { Date(timeIntervalSince1970: $0) }
            if last["ok"] as? Bool == false { state.error = last["error"] as? String }
        }
        if let error = app.updateError { state.error = error }
        return state
    }

    private func fillAboutPage() {
        let state = updateState
        updateButton.isEnabled = !state.checking
        if state.checking {
            updateSpinner.startAnimation(nil)
        } else {
            updateSpinner.stopAnimation(nil)
        }
        if state.checking {
            updateText.stringValue = L("Looking for a newer release…")
            updateButton.title = L("Check Now")
        } else if let available = state.available {
            updateText.stringValue = L("BMeet %@ is available.", available.version)
            updateButton.title = L("Update…")
        } else if let error = state.error {
            updateText.stringValue = L("Could not look for updates: %@", error)
            updateButton.title = L("Check Now")
        } else if let checked = state.checked {
            let format = DateFormatter()
            format.locale = Interface.locale
            format.dateStyle = .medium
            format.timeStyle = .short
            format.doesRelativeDateFormatting = true
            updateText.stringValue = L("BMeet is up to date. Last checked: %@.", format.string(from: checked))
            updateButton.title = L("Check Now")
        } else {
            updateText.stringValue = L("BMeet has not looked for a newer release yet.")
            updateButton.title = L("Check Now")
        }
    }

    @objc private func updateClicked() {
        if updateState.available != nil {
            app.startUpdate()
        } else {
            app.checkUpdate(auto: false)
        }
    }

    /// The new release's notes, else what changed in each release so far.
    @objc private func whatsNew() {
        guard !SettingsWindow.offScreen else { return }
        let url = updateState.available.map(\.url).flatMap { $0.isEmpty ? nil : URL(string: $0) }
            ?? URL(string: "https://github.com/baakhoff/bmeet/blob/main/macos/CHANGELOG.md")!
        NSWorkspace.shared.open(url)
    }

    @objc private func openHome() {
        guard !SettingsWindow.offScreen else { return }
        NSWorkspace.shared.open(URL(string: "https://github.com/baakhoff/bmeet")!)
    }

    @objc private func openLogs() {
        guard !SettingsWindow.offScreen else { return }
        try? FileManager.default.createDirectory(at: Paths.logs, withIntermediateDirectories: true)
        NSWorkspace.shared.open(Paths.logs)
    }
}

/// A row of Settings → Languages: the language's switch with its name, its code, and a mark on
/// the dictation language.
final class LanguageRow: NSTableCellView {
    let box: NSButton
    private let code = NSTextField(labelWithString: "")
    private let mark = NSTextField(labelWithString: "")

    init(target: AnyObject, action: Selector) {
        box = NSButton(checkboxWithTitle: "", target: target, action: action)
        super.init(frame: .zero)
        code.textColor = .secondaryLabelColor
        code.font = .monospacedSystemFont(ofSize: NSFont.smallSystemFontSize, weight: .regular)
        mark.font = .systemFont(ofSize: NSFont.smallSystemFontSize, weight: .medium)
        mark.textColor = .controlAccentColor
        for v in [box, code, mark] {
            v.translatesAutoresizingMaskIntoConstraints = false
            addSubview(v)
        }
        NSLayoutConstraint.activate([
            box.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 6),
            box.centerYAnchor.constraint(equalTo: centerYAnchor),
            code.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 290),
            code.centerYAnchor.constraint(equalTo: centerYAnchor),
            mark.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 336),
            mark.centerYAnchor.constraint(equalTo: centerYAnchor),
        ])
    }

    required init?(coder: NSCoder) { fatalError() }

    func show(code language: String, name: String, on: Bool, current: Bool, last: Bool) {
        box.title = name
        box.identifier = NSUserInterfaceItemIdentifier(language)
        box.state = on ? .on : .off
        box.isEnabled = !last   // (at least one stays on)
        code.stringValue = language
        mark.stringValue = current ? L("dictation language") : ""
    }
}

/// A shortcut in Settings → Shortcuts: click it, then press the keys. ⌫ turns it off, Esc
/// leaves it as it was. BMeet's own shortcuts are let go meanwhile (onStart, onStop).
final class ShortcutRecorder: NSButton {
    let hotKey: String
    var combo = "none" { didSet { refresh() } }
    var onStart: () -> Void = {}
    var onStop: () -> Void = {}
    var onKeys: (String) -> Void = { _ in }
    var onRefused: () -> Void = {}
    private(set) var isRecording = false
    private var monitor: Any?

    init(hotKey: String) {
        self.hotKey = hotKey
        super.init(frame: .zero)
        bezelStyle = .rounded
        setButtonType(.momentaryPushIn)
        target = self
        action = #selector(clicked)
        refresh()
    }

    required init?(coder: NSCoder) { fatalError() }

    private func refresh() {
        title = isRecording ? L("Press the keys…") : combo == "none" ? L("Off") : HotKeys.label(combo)
    }

    @objc private func clicked() { isRecording ? stop() : start() }

    private func start() {
        isRecording = true
        onStart()
        monitor = NSEvent.addLocalMonitorForEvents(matching: [.keyDown]) { [weak self] event in
            guard let self, self.isRecording else { return event }
            self.take(event)
            return nil
        }
        refresh()
    }

    func stop() {
        guard isRecording else { return }
        isRecording = false
        if let monitor { NSEvent.removeMonitor(monitor) }
        monitor = nil
        onStop()
        refresh()
    }

    /// A key pressed while recording (also a check's way in).
    func take(_ event: NSEvent) {
        guard isRecording else { return }
        let plain = event.modifierFlags.intersection([.control, .option, .command, .shift]).isEmpty
        if plain && event.keyCode == 0x35 { stop(); return }                            // Esc
        if plain && (event.keyCode == 0x33 || event.keyCode == 0x75) {                   // ⌫, ⌦
            stop()
            onKeys("none")
            return
        }
        guard let pressed = HotKeys.combo(keyCode: event.keyCode, modifiers: event.modifierFlags) else {
            onRefused()   // (a letter alone, or a key BMeet has no name for: still waiting)
            return
        }
        stop()
        onKeys(pressed)
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        if window == nil { stop() }
    }
}
