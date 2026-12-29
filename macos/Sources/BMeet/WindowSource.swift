// The window of a meeting with video: macOS's own picker, in which you choose it, and the stream of
// that window (ScreenCaptureKit). BMeet never looks through the open windows itself, never takes a
// screen or a whole application, and keeps no title or number of what you chose. A check has a
// painted window instead (VideoCheck.swift).

import AVFoundation
import ScreenCaptureKit

/// What the other side of a meeting with video is: what the window's application plays, or
/// everything this Mac plays. Never both, and never one in place of the other.
enum VideoSound: String, CaseIterable { case app, system }

enum WindowChoice {
    case window, cancelled
    case notAWindow            // a screen or an application: never recorded
    case failed(String)
}

enum WindowFailure: Error {
    case denied
    case failed(String)
}

/// Where a stream's pictures and sound go.
struct WindowFeed {
    let pictures: DispatchQueue
    let sounds: DispatchQueue
    let picture: (CVPixelBuffer, CMTime) -> Void     // on `pictures`; the time on the host's clock
    let sound: (CMSampleBuffer) -> Void              // on `sounds`
    let lost: () -> Void                             // on any thread: the window or its stream is gone
}

protocol WindowSource: AnyObject {
    /// Lets you choose one window. `done` comes on the main thread.
    func choose(_ done: @escaping (WindowChoice) -> Void)
    /// Records the window chosen, and with `sound` what its application plays. started(nil), on the
    /// main thread, once it runs.
    func start(sound: Bool, to feed: WindowFeed, started: @escaping (WindowFailure?) -> Void)
    /// Ends the picker and the stream, and forgets the window.
    func stop()
}

final class MacWindow: NSObject, WindowSource, SCContentSharingPickerObserver, SCStreamDelegate, SCStreamOutput {
    private var done: ((WindowChoice) -> Void)?
    private var filter: SCContentFilter?
    private var stream: SCStream?
    private var feed: WindowFeed?

    override init() {
        precondition(!Checks.active, "a check never asks macOS for a window")
        super.init()
    }

    // MARK: what macOS is asked for

    /// One window, and no other one later.
    static var pickerConfiguration: SCContentSharingPickerConfiguration {
        var c = SCContentSharingPickerConfiguration()
        c.allowedPickerModes = .singleWindow
        c.allowsChangingSelectedContent = false
        return c
    }

    /// The longest side of the picture, in pixels: every H.264 decoder plays it.
    static let longest = 2560.0

    /// The picture keeps the shape the window has at the start; a window that changes its shape
    /// later is fitted into it, whole.
    static func configuration(points: CGSize, scale: Double, sound: Bool) -> SCStreamConfiguration {
        let (w, h) = (max(points.width * scale, 2), max(points.height * scale, 2))
        let fit = min(1, longest / max(w, h))
        let even = { (side: Double) in max(2, Int((side * fit / 2).rounded()) * 2) }   // (H.264 has no odd sides)
        let c = SCStreamConfiguration()
        (c.width, c.height) = (even(w), even(h))
        c.scalesToFit = true
        c.preservesAspectRatio = true
        c.captureResolution = .best
        c.pixelFormat = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
        c.colorSpaceName = CGColorSpace.sRGB
        c.colorMatrix = CGDisplayStream.yCbCrMatrix_ITU_R_709_2
        c.minimumFrameInterval = CMTime(value: 1, timescale: 30)
        c.queueDepth = 6
        c.showsCursor = true
        c.ignoreShadowsSingleWindow = true
        c.ignoreGlobalClipSingleWindow = true        // (a window partly off the screen is recorded whole)
        if #available(macOS 14.2, *) { c.includeChildWindows = false }
        c.capturesAudio = sound
        c.excludesCurrentProcessAudio = true
        c.sampleRate = 48_000
        c.channelCount = 2
        return c
    }

    // MARK: the picker

    func choose(_ done: @escaping (WindowChoice) -> Void) {
        self.done = done
        let picker = SCContentSharingPicker.shared
        picker.defaultConfiguration = MacWindow.pickerConfiguration
        picker.maximumStreamCount = 1
        picker.add(self)
        picker.isActive = true
        picker.present(using: .window)
    }

    /// The picker's first answer. macOS may send more (its menu stays in the menu bar while a window
    /// is recorded): they change nothing.
    private func answer(_ make: @escaping () -> WindowChoice) {
        DispatchQueue.main.async { [self] in
            guard let done else { return }
            self.done = nil
            done(make())
        }
    }

    /// Whether an answer of the picker is to choose(), which has no stream yet: one that names a
    /// stream is about a window that is recorded already, here or elsewhere.
    static func isAnswer(about stream: AnyObject?) -> Bool { stream == nil }

    func contentSharingPicker(_ picker: SCContentSharingPicker, didUpdateWith filter: SCContentFilter, for stream: SCStream?) {
        guard MacWindow.isAnswer(about: stream) else { return }
        answer { [self] in
            guard filter.style == .window, filter.contentRect.width >= 1, filter.contentRect.height >= 1 else { return .notAWindow }
            self.filter = filter
            return .window
        }
    }

    func contentSharingPicker(_ picker: SCContentSharingPicker, didCancelFor stream: SCStream?) {
        guard MacWindow.isAnswer(about: stream) else { return }
        answer { .cancelled }
    }

    func contentSharingPickerStartDidFailWithError(_ error: any Error) {
        let why = error.localizedDescription
        answer { .failed(why) }
    }

    // MARK: the stream

    func start(sound: Bool, to feed: WindowFeed, started: @escaping (WindowFailure?) -> Void) {
        guard let filter else { return started(.failed("no window")) }
        self.feed = feed
        let configuration = MacWindow.configuration(points: filter.contentRect.size, scale: Double(filter.pointPixelScale),
                                                    sound: sound)
        let stream = SCStream(filter: filter, configuration: configuration, delegate: self)
        self.stream = stream
        do {
            try stream.addStreamOutput(self, type: .screen, sampleHandlerQueue: feed.pictures)
            if sound { try stream.addStreamOutput(self, type: .audio, sampleHandlerQueue: feed.sounds) }
        } catch {
            return started(MacWindow.failure(error))
        }
        SCContentSharingPicker.shared.setConfiguration(MacWindow.pickerConfiguration, for: stream)
        stream.startCapture { error in
            DispatchQueue.main.async { started(error.map(MacWindow.failure)) }
        }
    }

    private static func failure(_ error: any Error) -> WindowFailure {
        let e = error as NSError
        return e.domain == SCStreamErrorDomain && e.code == SCStreamError.userDeclined.rawValue ? .denied : .failed(e.localizedDescription)
    }

    func stop() {
        done = nil
        filter = nil
        let picker = SCContentSharingPicker.shared
        picker.remove(self)
        picker.isActive = false
        guard let stream else { return }
        self.stream = nil
        stream.stopCapture { _ in }      // (an error: it had stopped by itself)
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer buffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard let feed, buffer.isValid else { return }
        if type == .audio { return feed.sound(buffer) }
        guard type == .screen,
              let info = (CMSampleBufferGetSampleAttachmentsArray(buffer, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]])?.first,
              let status = (info[.status] as? Int).flatMap(SCFrameStatus.init(rawValue:)) else { return }
        switch status {
        case .complete, .started:
            if let picture = CMSampleBufferGetImageBuffer(buffer) { feed.picture(picture, CMSampleBufferGetPresentationTimeStamp(buffer)) }
        case .stopped: feed.lost()
        default: break               // (idle: nothing changed; blank, suspended: no picture now, a minimised window)
        }
    }

    func stream(_ stream: SCStream, didStopWithError error: any Error) {
        NSLogLine("the window's stream ended: \((error as NSError).domain) \((error as NSError).code)")
        feed?.lost()
    }

    /// The window was closed (macOS 15.2; an older one ends the stream or sends no more pictures).
    @available(macOS 15.2, *)
    func streamDidBecomeInactive(_ stream: SCStream) { feed?.lost() }
}
