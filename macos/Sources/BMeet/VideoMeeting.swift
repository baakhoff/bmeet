// Start Meeting with Video…: an online meeting that also records one window. BMeet says what it will
// record and asks, then macOS's picker lets you choose the window, each time anew. Only then does the
// window's stream start, and once there is a picture, bmeet-meeting starts the meeting, whose
// recorder connects to BMeet.app (WindowRecording.swift). From then on it is a meeting as any other:
// every way to pause and stop one works, and the recorder says so here. When the window goes, the
// meeting ends: nothing takes its place. bmeet-meeting makes the movie and says in the runtime
// folder's meeting-video how it is doing; the menu shows it.

import AppKit
import AVFoundation

final class VideoMeeting {
    enum Phase: String { case idle, choosing, starting, recording }

    private(set) var phase = Phase.idle { didSet { if phase != oldValue { app.videoChanged() } } }
    /// Why the last one did not start or ended by itself, and what it could not record: in the menu
    /// until the next start, whether you get notifications or not.
    private(set) var troubles: [String] = []
    /// The seconds of the parts of the last recording.
    var lengths: [Double] { pictures.map { p in p.queue.sync { p.lengths } } ?? [] }
    /// The pictures the window gave while it recorded, and those written.
    var counts: [Int] { pictures.map { p in p.queue.sync { [p.given, p.written] } } ?? [0, 0] }
    /// When the part that records now started.
    var origin: CMTime? { pictures.flatMap { p in p.queue.sync { p.origin } } }

    private unowned let app: AppDelegate
    private var asking = false
    private var attempt = 0          // a late answer to an attempt that is over changes nothing
    private var source: WindowSource?
    private(set) var host: WindowHost?
    private(set) var pictures: PictureRecorder?
    private var watch: Timer?
    private var watchUntil = Date.distantPast
    private var seen: [String: String] = [:]
    private static let pictureWait = 10.0       // seconds a window may take to give its first picture

    /// A check's own window and answer to the question (VideoCheck.swift).
    static var sourceForCheck: (() -> WindowSource)?
    static var askForCheck: ((String) -> Bool)?

    init(app: AppDelegate) { self.app = app }

    // MARK: starting

    /// What the question before each meeting says is recorded.
    static func says(_ sound: VideoSound) -> String {
        (sound == .app
            ? L("BMeet records the one window you choose next, what its application plays (in its other windows and tabs too) and your microphone.")
            : L("BMeet records the one window you choose next, everything this Mac plays (every application) and your microphone."))
            + "\n\n" + L("Tell the others that you record them. Which sound is recorded is set in Settings → Features.")
    }

    private func ask(_ sound: VideoSound) -> Bool {
        let text = VideoMeeting.says(sound)
        if Checks.active { return VideoMeeting.askForCheck?(text) ?? false }
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = L("Start a meeting with video?")
        alert.informativeText = text
        alert.addButton(withTitle: L("Choose a Window…"))
        alert.addButton(withTitle: L("Cancel"))
        return alert.runModal() == .alertFirstButtonReturn
    }

    static var meetingState: String { Paths.read(Paths.runtime.appendingPathComponent("meeting_state"), default: "idle") }

    func start() {
        guard phase == .idle, !asking, VideoMeeting.meetingState == "idle" else { return }
        let sound = Settings.videoSound          // (what the question says is what is recorded, whatever the setting says later)
        asking = true                            // (the menu still answers while the question is open)
        let yes = ask(sound)
        asking = false
        guard yes else { return }
        guard let source = Checks.active ? VideoMeeting.sourceForCheck?() : MacWindow() else { return }
        troubles = []
        attempt += 1
        let this = attempt
        self.source = source
        phase = .choosing
        source.choose { [weak self] choice in
            guard let self, self.attempt == this, self.phase == .choosing else { return }
            switch choice {
            case .window: self.record(sound, this)
            case .cancelled: self.over()
            case .notAWindow:
                self.didNotStart(L("Meeting not started: choose one window"), L("BMeet records a single window, never a whole screen or application."))
            case .failed(let why):
                NSLogLine("the window picker: \(why)")
                self.didNotStart(L("Meeting not started: macOS did not show the windows"), why)
            }
        }
    }

    /// The menu's Cancel Choosing a Window.
    func cancelChoosing() {
        if phase == .choosing { over() }
    }

    /// A stop while the meeting starts (true): it does not. bmeet-meeting may have begun to start it, or
    /// not yet: without BMeet.app's end of the connection its recorder records nothing.
    func stopStarting() -> Bool {
        guard phase == .starting else { return false }
        over()
        return true
    }

    private func record(_ sound: VideoSound, _ this: Int) {
        guard VideoMeeting.meetingState == "idle" else {     // (one started while you chose)
            return didNotStart(L("The meeting with video did not start"), L("Another meeting is being recorded."))
        }
        phase = .starting
        let pictures = PictureRecorder()
        self.pictures = pictures
        // (a name of its own: the recorder of an attempt that is over, which comes late, finds nobody, and
        // never the window chosen after it)
        let socket = Paths.runtime.appendingPathComponent(String(format: "window-%08x.sock", UInt32.random(in: 0 ... .max))).path
        // (main thread, and only while this attempt lasts)
        let now = { [weak self] (work: @escaping (VideoMeeting) -> Void) in
            DispatchQueue.main.async { if let self, self.attempt == this { work(self) } }
        }
        guard let host = WindowHost(path: socket, heard: { host, message in
            VideoMeeting.heard(message, from: host, pictures, sound) { now { $0.broke() } }
        }, ended: { now { $0.recorderEnded() } }, unreadable: { now { $0.soundUnreadable() } }) else {
            NSLogLine("cannot listen on \(socket)")
            return didNotStart()
        }
        self.host = host
        var asked = false             // the runner was started
        pictures.first = { now { me in
            asked = true
            me.app.runMeeting(["start", "--video", socket, "--sound", sound.rawValue]) { status in
                now { $0.started(status) }
            }
        } }
        pictures.failed = { now { $0.broke(L("The meeting ended: BMeet could not write its video")) } }
        let feed = WindowFeed(pictures: pictures.queue, sounds: host.sounds,
                              picture: { pictures.picture($0, at: $1) }, sound: { [weak host] in host?.send($0) },
                              lost: { now { $0.lost() } })
        source?.start(sound: sound == .app, to: feed) { failure in
            guard let failure else { return }
            now { $0.refused(failure) }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + VideoMeeting.pictureWait) {
            now { if !asked && $0.phase == .starting { $0.refused(.failed("no picture")) } }
        }
    }

    /// Does what the recorder said (on the connection's queue); `wrong` when it is not what was agreed.
    /// The sound first, at once: the encoder takes a while to start, and to finish what it has.
    private static func heard(_ message: [String: Any], from host: WindowHost, _ pictures: PictureRecorder,
                              _ sound: VideoSound, wrong: @escaping () -> Void) {
        switch message["op"] as? String {
        case "hello":
            guard message["sound"] as? String == sound.rawValue, let folder = message["video"] as? String else { return wrong() }
            pictures.queue.async {
                if pictures.open(URL(fileURLWithPath: folder, isDirectory: true)) { host.agree() } else { wrong() }
            }
        case "part":
            guard let number = message["part"] as? Int, let ticks = (message["origin"] as? NSNumber)?.uint64Value else { return wrong() }
            let origin = CMClockMakeHostTimeFromSystemUnits(ticks)
            if sound == .app { host.begin(at: origin) }
            pictures.queue.async { pictures.begin(number, origin: origin) }
        case "end":
            guard let seconds = message["seconds"] as? Double else { return wrong() }
            if sound == .app { host.end(after: seconds) }
            pictures.queue.async { pictures.end(after: seconds) }
        default: break
        }
    }

    /// bmeet-meeting's answer: 0 only when this meeting records.
    private func started(_ status: Int32) {
        guard phase == .starting else { return }
        if status == 0 {
            phase = .recording
            look()
        } else if status == 3 {
            didNotStart(L("The meeting with video did not start"), L("Another meeting is being recorded."))
        } else {
            didNotStart(notify: status != 1)      // (1: bmeet-meeting said why)
        }
    }

    /// The window gives no picture: nothing was started.
    private func refused(_ failure: WindowFailure) {
        guard phase == .starting else { return }
        switch failure {
        case .denied:
            didNotStart(L("Meeting not started: macOS did not let BMeet record the window"),
                        L("Allow BMeet in System Settings → Privacy & Security → Screen & System Audio Recording."))
        case .failed(let why):
            NSLogLine("the window's stream: \(why)")
            didNotStart(L("Meeting not started: BMeet gets no picture of the window"), L("A window in the Dock has none: open it first."))
        }
    }

    private func didNotStart(_ why: String = L("The meeting with video did not start"), _ text: String = "", notify: Bool = true) {
        troubles.append(why)
        over()
        if notify { app.post(why, text) }
    }

    /// The application's sound comes in a form that BMeet cannot read. (One that plays nothing is silent,
    /// and no trouble.) Nothing takes its place: not the sound of the whole Mac.
    private func soundUnreadable() {
        let why = L("BMeet cannot record the sound of the window's application")
        troubles.append(why)
        app.post(why, L("Only the window and your microphone are recorded."))
        app.videoChanged()
    }

    // MARK: ending

    /// The window is gone while it was recorded: so is the meeting. The recorder ends with the
    /// connection, and bmeet-meeting saves what there is.
    private func lost(_ why: String = L("The meeting ended: BMeet can no longer record the window")) {
        guard phase == .recording else { return refused(.failed("the window is gone")) }
        troubles.append(why)
        over()
        app.post(why, L("The transcript and the video up to that point are being saved."))
    }

    /// It cannot go on, or not start, for another reason than the window.
    private func broke(_ why: String = L("The meeting ended: BMeet can no longer record the window")) {
        if phase == .starting { didNotStart() } else { lost(why) }
    }

    /// The recorder said it is done, or it is gone (bmeet-meeting says so then).
    private func recorderEnded() {
        if phase == .starting { didNotStart(notify: false) } else { over() }
    }

    private func over() {
        attempt += 1
        let recorded = phase == .starting || phase == .recording
        host?.close()                 // (first: it ends the recording)
        source?.stop()
        pictures?.close()
        (host, source) = (nil, nil)
        phase = .idle
        if recorded { follow() }
    }

    /// BMeet quits: the picture is finished first (a few seconds at most).
    func quit() {
        if phase != .idle { over() }
        pictures?.waitUntilClosed(8)       // (also that of a meeting stopped a moment ago)
    }

    // MARK: how the movie is doing

    struct Report {
        let name: String, state: String, sound: String, file: String, folder: String
        init?(_ said: [String: Any]?) {
            guard let said, let name = said["name"] as? String, let state = said["state"] as? String else { return nil }
            func text(_ key: String) -> String { said[key] as? String ?? "" }
            (self.name, self.state, sound, file, folder) = (name, state, text("sound"), text("file"), text("folder"))
        }
        var isFinal: Bool { state != "recording" && state != "saving" }
    }

    /// meeting-video as bmeet-meeting wrote it last (its set_video), nil when there is none.
    static var said: [String: Any]? {
        guard let data = try? Data(contentsOf: Paths.runtime.appendingPathComponent("meeting-video")) else { return nil }
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    }

    /// The last meetings with video, the newest first.
    static var reports: [Report] {
        let said = said
        return ([said] + (said?["earlier"] as? [[String: Any]] ?? [])).compactMap { Report($0) }
    }

    /// The video of the meeting that is on now; nil when it has none.
    static var running: Report? {
        let name = Paths.read(Paths.runtime.appendingPathComponent("meeting-toggle.started"))
        return reports.first { $0.state == "recording" && !name.isEmpty && $0.name == name }
    }

    static var isSaving: Bool { reports.contains { $0.state == "saving" } }

    /// Looks every second how the movie is doing, until there is nothing to wait for.
    func follow() {
        look()
        watchUntil = Date().addingTimeInterval(30)       // (the stop has not come to it yet)
        guard watch == nil else { return }
        watch = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            guard let self else { return }
            self.look()
            let waits = VideoMeeting.reports.contains { !$0.isFinal }
            guard !waits || (!VideoMeeting.isSaving && VideoMeeting.meetingState == "idle" && Date() > self.watchUntil) else { return }
            self.watch?.invalidate()
            self.watch = nil
        }
    }

    var isFollowing: Bool { watch != nil }

    /// Says how a movie ended, once; one that ended before BMeet started is only in the menu.
    func look() {
        let reports = VideoMeeting.reports
        let now = Dictionary(reports.map { ($0.name, $0.state) }, uniquingKeysWith: { a, _ in a })
        guard now != seen else { return }
        let was = seen
        seen = now
        for r in reports where r.isFinal && ["recording", "saving"].contains(was[r.name] ?? "") {
            switch r.state {
            case "saved": app.post(L("Meeting video saved"), (r.file as NSString).abbreviatingWithTildeInPath)
            case "empty": app.post(L("The last meeting's video has no picture"), L("The transcript is made as usual."))
            case "partial": app.post(L("The meeting's video is not complete"), L("Its parts are kept: Show Its Parts in BMeet's menu."))
            default: app.post(L("The meeting's video was not saved"), L("Its parts are kept: Show Its Parts in BMeet's menu."))
            }
        }
        app.videoChanged()
    }

    // MARK: the menu

    struct Line {
        let title: String, symbol: String
        var path: String?            // shown in Finder by a click; nil: only a text
    }

    /// What the menu says about the video; `meeting`: the state of the meeting it shows.
    func lines(meeting: String) -> [Line] {
        var lines: [Line] = []
        if phase == .starting { lines.append(Line(title: L("Starting the meeting with video…"), symbol: "video")) }
        if meeting != "idle", let video = VideoMeeting.running {
            lines.append(meeting == "paused" ? Line(title: L("The video is paused"), symbol: "video.slash")
                : Line(title: video.sound == VideoSound.system.rawValue ? L("Recording a window and everything this Mac plays")
                    : L("Recording a window and its application's sound"), symbol: "video"))
        }
        lines += troubles.map { Line(title: $0, symbol: "exclamationmark.triangle") }
        if VideoMeeting.isSaving { lines.append(Line(title: L("Saving the meeting's video…"), symbol: "film")) }
        let done = VideoMeeting.reports.filter(\.isFinal)
        for (n, last) in done.enumerated() where n == 0 || ["failed", "partial"].contains(last.state) {   // (a newer movie hides no failure)
            switch last.state {
            case "saved", "partial":
                if n == 0, FileManager.default.fileExists(atPath: last.file) {
                    lines.append(Line(title: L("Show the Last Video in Finder"), symbol: "film", path: last.file))
                }
                if last.state == "partial", FileManager.default.fileExists(atPath: last.folder) {
                    lines.append(Line(title: n == 0 ? L("The last video is not complete: Show Its Parts") : L("A video is not complete: Show Its Parts"),
                                      symbol: "exclamationmark.triangle", path: last.folder))
                }
            case "empty": lines.append(Line(title: L("The last meeting's video has no picture"), symbol: "film"))
            default:
                if FileManager.default.fileExists(atPath: last.folder) {
                    lines.append(Line(title: L("The video was not saved: Show Its Parts"), symbol: "exclamationmark.triangle", path: last.folder))
                }
            }
        }
        return lines
    }
}
