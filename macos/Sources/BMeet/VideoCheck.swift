// BMeet --video-check: Start Meeting with Video… without a screen, for macos/tests/test_macos.py.
// Everything but the window is what BMeet.app runs: the menu item, the question's text, the
// recorder's connection, the encoder, bmeet-meeting. The window is painted here, 640x360 and red, and
// its application plays 660 Hz; macOS is asked for no window, no picture and no permission.
//
// Acts, one JSON line each:
//   switch:S      the window turns blue S seconds after the recording started
//   still         the window sends a picture only when it changes, as a real one does
//   start[:no|twice]   the menu item, and the answer to the question (twice: clicked again before it)
//   pick:window|cancel|display|failed|denied    what the picker answers (denied: the stream then)
//   picked:window                               the same, without waiting until the meeting started or did not
//   late:window                                 the picker's answer to the attempt before this one
//   slow:S        the encoder takes S seconds to start a part
//   blank:S       the window gives its first picture S seconds after its stream started
//   busy:S        what handles the pictures is busy for S seconds, from the next act on
//   deaf, hears   what the recorder says from now on reaches BMeet only at `hears`
//   tone:F        the application plays F Hz from now on
//   behind:S      its sound comes S seconds after it was heard
//   ahead:S       its pictures say that they are shown S seconds from now
//   mute, broken  it plays nothing; its sound comes in a form that BMeet cannot read
//   press:stop|toggle                           what the menu, the shortcut and the control socket do
//   terminate     what BMeet does when you quit it during a meeting and agree to stop it
//   forget        Cancel Choosing a Window
//   until:S       waits until S seconds of the first part are recorded
//   wait:S        waits
//   paint:red|blue, close                       the window changes, and is closed
//   pause, resume, stop, meeting                bmeet-meeting's (meeting: one without a video)
//   sound:app|system                            the setting
//   saved         waits until the movie is done
//   quit          what BMeet does when it quits
//   microphone    how often BMeet.app would have asked macOS about the microphone permission here
//   stream:W,H,SCALE,SOUND                      what macOS would be asked for, for such a window

import AppKit
import AVFoundation
import ScreenCaptureKit

final class VideoCheck {
    /// A meeting without one of these could use the real microphone, sound or folders.
    static let standIns = ["BMEET_PYTHON", "BMEET_SRC", "BMEET_RECORD_MIC_FILE", "BMEET_RECORD_SYSTEM_FILE", "BMEET_RECORD",
                           "BMEET_TRANSCRIBE", "BMEET_WHISPER", "BMEET_MEETING_DB", "BMEET_NOTIFY_LOG", "BMEET_NO_RAMDISK",
                           "BMEET_LOGS", "VOXTYPE_MEETING_DIR", "XDG_DATA_HOME"]

    private let app = AppDelegate(checking: true)
    private let window = PaintedWindow()
    private var asked: [String] = []
    private var answer = true
    private var again = false                // the item is clicked again while the question is open
    private var extra: [String: Any] = [:]
    private let hears = DispatchSemaphore(value: 0)

    func run(_ acts: [String]) -> Int32 {
        app.hotKeys.register()
        window.pictures = { [app] in app.video.pictures }
        VideoMeeting.sourceForCheck = { [window] in window }
        VideoMeeting.askForCheck = { [unowned self] text in
            asked.append(text)
            if again {
                again = false
                app.video.start()
            }
            return answer
        }
        for act in acts {
            let (name, arg) = act.firstIndex(of: ":").map { (String(act[..<$0]), String(act[act.index(after: $0)...])) } ?? (act, "")
            extra = [:]
            guard perform(name, arg) else {
                Checks.complain("the act \(act) did not work: \(app.video.phase.rawValue), \(VideoMeeting.meetingState), \(Checks.posts)")
                app.video.quit()
                return 1
            }
            report(act)
        }
        return 0
    }

    private func perform(_ name: String, _ arg: String) -> Bool {
        let video = app.video
        switch name {
        case "switch": window.switchAfter = Double(arg)
        case "still": window.still = true
        case "start":
            (answer, again) = (arg != "no", arg == "twice")
            let title = L("Start Meeting with Video…")
            if let item = menu().items.first(where: { $0.title == title }), let action = item.action {
                NSApp.sendAction(action, to: item.target, from: item)
            } else {
                video.start()        // (not offered now: it must do nothing by itself too)
            }
        case "pick":
            window.pick(arg)
            return wait(60) { video.phase != .starting }
        case "picked": window.pick(arg)
        case "late": window.pickLate()
        case "slow": PictureRecorder.slowness = Double(arg) ?? 0
        case "blank": window.blank = Double(arg) ?? 0
        case "busy":
            guard let queue = video.pictures?.queue, let seconds = Double(arg) else { return false }
            queue.asyncAfter(deadline: .now() + 0.2) { Thread.sleep(forTimeInterval: seconds) }      // (report() waits for the queue)
        case "deaf":
            guard let queue = video.host?.queue else { return false }
            queue.async { [hears] in hears.wait() }
        case "hears": hears.signal()
        case "tone": window.play(Double(arg) ?? 0)
        case "behind": window.behind = Double(arg) ?? 0
        case "ahead": window.ahead = Double(arg) ?? 0
        case "mute": window.mute = true
        case "broken": window.broken = true
        case "press": app.press(meeting: arg)
        case "terminate":
            if VideoMeeting.meetingState != "idle" {
                var stopped = false
                app.stopMeeting { stopped = true }
                guard wait(90, until: { stopped }) else { return false }
            }
            video.quit()
        case "forget": video.cancelChoosing()
        case "until":
            guard let seconds = Double(arg) else { return false }
            return wait(60) { video.origin.map { (PictureRecorder.now - $0).seconds >= seconds } ?? false }
        case "wait": _ = wait(Double(arg) ?? 0) { false }
        case "paint": window.paint(blue: arg == "blue")
        case "close": window.close()
        case "pause", "resume": return meeting(name)
        case "stop": return meeting(name) && wait(20) { video.phase == .idle }
        case "meeting": return meeting("start")
        case "sound": Settings.set("video-audio", arg)
        case "saved": return wait(90) { video.phase == .idle && !video.isFollowing && VideoMeeting.reports.first?.isFinal == true }
        case "quit": video.quit()
        case "microphone":
            var looks = 0, allowed = false
            (Microphone.inApp, Microphone.look) = (true, { looks += 1; return .denied })
            let denied = Microphone.denied
            Microphone.ask { allowed = $0 }
            extra["microphone"] = ["looks": looks, "denied": denied, "allowed": allowed] as [String: Any]
        case "stream":
            let parts = arg.split(separator: ",").map(String.init)
            guard parts.count == 4, let w = Double(parts[0]), let h = Double(parts[1]), let scale = Double(parts[2]),
                  let sound = VideoSound(rawValue: parts[3]) else { return false }
            let c = MacWindow.configuration(points: CGSize(width: w, height: h), scale: scale, sound: sound == .app)
            var children = true
            if #available(macOS 14.2, *) { children = c.includeChildWindows }
            extra["stream"] = ["width": c.width, "height": c.height, "sound": c.capturesAudio, "child_windows": children,
                               "own_sound_left_out": c.excludesCurrentProcessAudio] as [String: Any]
            let modes: [(SCContentSharingPickerMode, String)] = [
                (.singleWindow, "window"), (.multipleWindows, "windows"), (.singleApplication, "application"),
                (.multipleApplications, "applications"), (.singleDisplay, "display")]
            extra["picker"] = modes.filter { MacWindow.pickerConfiguration.allowedPickerModes.contains($0.0) }.map(\.1)
            extra["answers"] = [MacWindow.isAnswer(about: nil), MacWindow.isAnswer(about: NSObject())]   // (no stream, some stream)
        default: return false
        }
        return true
    }

    /// Runs BMeet's main thread for so long, or until `done`; false when it never was.
    private func wait(_ seconds: Double, until done: () -> Bool) -> Bool {
        let end = Date().addingTimeInterval(seconds)
        while !done() {
            guard Date() < end else { return false }
            RunLoop.main.run(until: Date().addingTimeInterval(0.02))
        }
        return true
    }

    private func meeting(_ command: String) -> Bool {
        var status: Int32?
        app.runMeeting([command]) { status = $0 }
        return wait(90) { status != nil } && status == 0
    }

    private func menu() -> NSMenu {
        app.status = ["meeting": VideoMeeting.meetingState]      // (bmeet-ctl status, which BMeet asks every 2 s)
        let menu = NSMenu()
        app.build(menu)
        return menu
    }

    private func report(_ act: String) {
        let titles = menu().items.filter { !$0.isSeparatorItem }.map(\.title)
        var line: [String: Any] = ["act": act, "asked": asked, "phase": app.video.phase.rawValue, "captures": window.captures,
                                   "capturing": window.capturing, "window_sound": window.sound, "posts": Checks.posts, "texts": Checks.texts,
                                   "meeting": VideoMeeting.meetingState, "video": VideoMeeting.said ?? NSNull(), "menu": titles,
                                   "icon": app.icon().name, "parts": app.video.lengths, "pictures": app.video.counts]
        line.merge(extra) { _, new in new }
        Checks.out(line)
    }
}

/// The painted window, and the picker and the stream that give it.
final class PaintedWindow: WindowSource {
    var switchAfter: Double?
    var still = false, mute = false, broken = false
    var blank = 0.0, behind = 0.0, ahead = 0.0
    var pictures: () -> PictureRecorder? = { nil }
    private(set) var captures = 0, capturing = false, sound = false
    private var answered: ((WindowChoice) -> Void)?      // (kept: macOS's picker may answer again, or late)
    private var before: ((WindowChoice) -> Void)?        // (the attempt's before this one)
    private var denied = false
    private var feed: WindowFeed?
    private var painter: DispatchSourceTimer?, player: DispatchSourceTimer?
    private let lock = NSLock()
    private var blue = false, tone = 660.0                // (under `lock`)
    private var isBlue: Bool { lock.lock(); defer { lock.unlock() }; return blue }

    func choose(_ done: @escaping (WindowChoice) -> Void) { (before, answered) = (answered, done) }

    func pickLate() { before?(.window) }

    func pick(_ what: String) {
        denied = what == "denied"
        switch what {
        case "cancel": answered?(.cancelled)
        case "display": answered?(.notAWindow)
        case "failed": answered?(.failed("a check"))
        default: answered?(.window)
        }
    }

    func start(sound: Bool, to feed: WindowFeed, started: @escaping (WindowFailure?) -> Void) {
        captures += 1
        guard !denied else { return started(.denied) }
        (self.feed, self.sound, capturing) = (feed, sound, true)
        let recorder = pictures(), still = still, switchAfter = switchAfter, ahead = CMTime(seconds: ahead, preferredTimescale: 48_000)
        var painted: Bool?, began: CMTime?
        // (as macOS does it: at its own pace, whatever BMeet's queue is busy with, and with the time on each)
        let painter = DispatchSource.makeTimerSource(flags: .strict, queue: DispatchQueue(label: "bmeet.check.painter", qos: .userInteractive))
        painter.schedule(deadline: .now() + blank, repeating: 1.0 / 30, leeway: .nanoseconds(0))
        painter.setEventHandler { [unowned self] in
            let now = PictureRecorder.now
            if switchAfter != nil, began == nil { began = recorder?.queue.sync { recorder?.origin } }
            let switched = switchAfter.map { after in began.map { (now - $0).seconds >= after } ?? false } ?? false
            let colour = isBlue || switched
            if still && painted == colour { return }
            painted = colour
            guard let picture = PaintedWindow.picture(blue: colour) else { return }
            feed.pictures.async { feed.picture(picture, now + ahead) }
        }
        self.painter = painter
        painter.resume()
        if sound { play(to: feed) }
        started(nil)
    }

    func paint(blue: Bool) {
        lock.lock()
        self.blue = blue
        lock.unlock()
    }
    func play(_ tone: Double) {
        lock.lock()
        self.tone = tone
        lock.unlock()
    }

    func close() { feed?.lost() }

    func stop() {
        painter?.cancel()
        player?.cancel()
        (painter, player, feed, capturing) = (nil, nil, nil, false)
    }

    private static func picture(blue: Bool) -> CVPixelBuffer? {
        var made: CVPixelBuffer?
        CVPixelBufferCreate(nil, 640, 360, kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
                            [kCVPixelBufferIOSurfacePropertiesKey: [:] as [String: Any]] as CFDictionary, &made)
        guard let picture = made else { return nil }
        for (key, value) in [(kCVImageBufferYCbCrMatrixKey, kCVImageBufferYCbCrMatrix_ITU_R_709_2),
                             (kCVImageBufferColorPrimariesKey, kCVImageBufferColorPrimaries_ITU_R_709_2),
                             (kCVImageBufferTransferFunctionKey, kCVImageBufferTransferFunction_ITU_R_709_2)] {
            CVBufferSetAttachment(picture, key, value, .shouldPropagate)
        }
        let (y, cb, cr): (UInt8, UInt8, UInt8) = blue ? (32, 240, 118) : (63, 102, 240)     // (BT.709)
        CVPixelBufferLockBaseAddress(picture, [])
        defer { CVPixelBufferUnlockBaseAddress(picture, []) }
        for plane in 0..<2 {
            guard let base = CVPixelBufferGetBaseAddressOfPlane(picture, plane)?.assumingMemoryBound(to: UInt8.self) else { return nil }
            let count = CVPixelBufferGetBytesPerRowOfPlane(picture, plane) * CVPixelBufferGetHeightOfPlane(picture, plane)
            for i in 0..<count { base[i] = plane == 0 ? y : i % 2 == 0 ? cb : cr }
        }
        return picture
    }

    /// Its tone on two channels, in stretches of 20 ms, as ScreenCaptureKit gives an application's sound.
    private func play(to feed: WindowFeed) {
        let kind: AVAudioCommonFormat = broken ? .pcmFormatInt16 : .pcmFormatFloat32
        guard !mute, let format = AVAudioFormat(commonFormat: kind, sampleRate: 48_000, channels: 2, interleaved: false) else { return }
        let start = PictureRecorder.now, behind = CMTime(seconds: behind, preferredTimescale: 48_000)
        var sent = 0, tones: [Double] = []               // (what it played in each of the stretches)
        let player = DispatchSource.makeTimerSource(queue: feed.sounds)
        player.schedule(deadline: .now(), repeating: 0.02)
        player.setEventHandler { [unowned self] in
            let now = PictureRecorder.now
            lock.lock()
            while (start + CMTime(value: CMTimeValue(tones.count * 960), timescale: 48_000)) < now { tones.append(tone) }
            lock.unlock()
            while sent < tones.count {
                let at = start + CMTime(value: CMTimeValue(sent * 960), timescale: 48_000)
                guard at + behind < now, let sound = PaintedWindow.stretch(format, tones[sent], from: sent * 960, at: at) else { return }
                feed.sound(sound)
                sent += 1
            }
        }
        self.player = player
        player.resume()
    }

    private static func stretch(_ format: AVAudioFormat, _ tone: Double, from first: Int, at time: CMTime) -> CMSampleBuffer? {
        guard let pcm = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 960) else { return nil }
        pcm.frameLength = 960
        for i in 0..<960 {
            let v = 0.2 * sin(2 * Double.pi * tone * Double(first + i) / 48_000)
            for c in 0..<2 {
                pcm.floatChannelData?[c][i] = Float(v)
                pcm.int16ChannelData?[c][i] = Int16(v * 32767)
            }
        }
        var timing = CMSampleTimingInfo(duration: CMTime(value: 1, timescale: 48_000), presentationTimeStamp: time, decodeTimeStamp: .invalid)
        var made: CMSampleBuffer?
        CMSampleBufferCreate(allocator: nil, dataBuffer: nil, dataReady: false, makeDataReadyCallback: nil, refcon: nil,
                             formatDescription: format.formatDescription, sampleCount: 960, sampleTimingEntryCount: 1,
                             sampleTimingArray: &timing, sampleSizeEntryCount: 0, sampleSizeArray: nil, sampleBufferOut: &made)
        guard let made, CMSampleBufferSetDataBufferFromAudioBufferList(made, blockBufferAllocator: nil, blockBufferMemoryAllocator: nil,
                                                                       flags: 0, bufferList: pcm.audioBufferList) == noErr else { return nil }
        return made
    }
}
