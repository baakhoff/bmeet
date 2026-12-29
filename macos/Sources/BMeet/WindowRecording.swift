// What BMeet.app does with the window of a meeting with video while the meeting records:
// - WindowHost: its end of the recorder's connection (macos/Sources/bmeet-record/Window.swift has
//   what is said on it). The recorder says when a part starts and ends; BMeet.app sends it the sound
//   of the window's application. When either end closes, the recording is over.
// - PictureRecorder: the picture of each part, H.264, into the meeting's video folder on the disk.
//   One picture is kept in memory, the newest; the rest is the encoder's.

import AVFoundation
import Darwin

final class WindowHost {
    private let path: String
    let queue = DispatchQueue(label: "bmeet.video.recorder")     // (its own: an encoder that starts holds up no message)
    private let heard: (WindowHost, [String: Any]) -> Void
    private let ended: () -> Void
    private let lock = NSLock()              // the properties below it
    private var closed = false
    private var listener: DispatchSourceRead?
    private var connection: (fd: Int32, source: DispatchSourceRead)?
    private let writing = NSLock()           // held for a write: the connection is not closed under it
    private var line = Data()                // (on `queue`)

    /// The application's sound comes on it, and what is below runs on it.
    let sounds = DispatchQueue(label: "bmeet.video.sound")
    private var part: (start: CMTime, end: CMTime?)?          // the part whose sound goes to the recorder
    private var recent: [(until: CMTime, packet: Data)] = []  // the last second of sound that is in no part
    private var unreadable: (() -> Void)?
    private static let lastSound = 1.0       // seconds the last sound of a part may take to come (the recorder waits for 2)

    /// Listens on `path` for one recorder. `heard` gets each of its messages and `ended`, once, the
    /// end of the connection, on a queue of its own; `unreadable`, once, that the application's sound
    /// comes in a form BMeet cannot read. nil when it cannot listen there.
    init?(path: String, heard: @escaping (WindowHost, [String: Any]) -> Void, ended: @escaping () -> Void,
          unreadable: @escaping () -> Void) {
        (self.path, self.heard, self.ended, self.unreadable) = (path, heard, ended, unreadable)
        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(path.utf8)
        guard bytes.count < MemoryLayout.size(ofValue: address.sun_path) else { return nil }
        withUnsafeMutableBytes(of: &address.sun_path) { $0.copyBytes(from: bytes) }
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return nil }
        _ = fcntl(fd, F_SETFD, FD_CLOEXEC)
        unlink(path)
        let old = umask(0o077)
        let ok = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
        } == 0 && listen(fd, 1) == 0
        umask(old)
        guard ok else { Darwin.close(fd); return nil }
        let source = DispatchSource.makeReadSource(fileDescriptor: fd, queue: queue)
        source.setCancelHandler { Darwin.close(fd) }
        source.setEventHandler { [weak self] in self?.take(accept(fd, nil, nil)) }
        listener = source
        source.resume()
    }

    /// The recorder connected: nobody else can from now on.
    private func take(_ fd: Int32) {
        guard fd >= 0 else { return }
        var uid = uid_t(), gid = gid_t()
        lock.lock()
        defer { lock.unlock() }
        guard !closed, connection == nil, getpeereid(fd, &uid, &gid) == 0, uid == getuid() else { Darwin.close(fd); return }
        listener?.cancel()
        listener = nil
        unlink(path)
        _ = fcntl(fd, F_SETFD, FD_CLOEXEC)
        var on: Int32 = 1, room: Int32 = 1 << 19, wait = timeval(tv_sec: 2, tv_usec: 0)
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, socklen_t(MemoryLayout<Int32>.size))
        setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &room, socklen_t(MemoryLayout<Int32>.size))
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &wait, socklen_t(MemoryLayout<timeval>.size))
        let source = DispatchSource.makeReadSource(fileDescriptor: fd, queue: queue)
        source.setCancelHandler { [writing] in
            writing.lock()
            Darwin.close(fd)
            writing.unlock()
        }
        source.setEventHandler { [weak self] in self?.read(fd) }
        connection = (fd, source)
        source.resume()
    }

    private func read(_ fd: Int32) {
        var bytes = [UInt8](repeating: 0, count: 1 << 14)
        let n = Darwin.read(fd, &bytes, bytes.count)
        if n < 0 && (errno == EINTR || errno == EAGAIN) { return }
        guard n > 0 else { return finish() }
        line.append(contentsOf: bytes[..<n])
        while let end = line.firstIndex(of: 0x0A) {
            let message = (try? JSONSerialization.jsonObject(with: line[line.startIndex..<end])) as? [String: Any]
            line.removeSubrange(line.startIndex...end)
            guard let message else { return finish() }
            if message["op"] as? String == "done" { return finish() }
            heard(self, message)
        }
        if line.count > 1 << 16 { finish() }
    }

    /// The recorder's end closed, or it does not take the sound any more (on `queue`).
    private func finish() {
        guard close() else { return }
        ended()
    }

    /// Ends the connection, which ends the recording. False when it had ended.
    @discardableResult
    func close() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        guard !closed else { return false }
        closed = true
        if let connection {
            shutdown(connection.fd, SHUT_RDWR)       // (a write that waits ends now)
            connection.source.cancel()
        }
        if let listener {
            listener.cancel()
            unlink(path)
        }
        (connection, listener) = (nil, nil)
        return true
    }

    /// Tells the recorder that this recording is meant: it opens no device before.
    func agree() { write(WindowHost.packet([], 48_000, at: 0)) }

    /// A part started at `start`: what the application plays from then on goes to the recorder, also
    /// what came before BMeet heard of the part. (The recorder cuts a stretch that began earlier.)
    func begin(at start: CMTime) {
        sounds.async { [self] in
            part = (start, nil)
            for one in recent where one.until > start { write(one.packet) }
            recent = []
        }
    }

    /// It ended, `seconds` after its start. macOS gives a sound a moment after it was heard: what is
    /// from before the end still goes, then the recorder is told that this was all.
    func end(after seconds: Double) {
        sounds.async { [self] in
            guard let start = part?.start else { return }
            let end = start + CMTime(seconds: seconds, preferredTimescale: 1_000_000_000)
            part?.end = end
            sounds.asyncAfter(deadline: .now() + WindowHost.lastSound) { [self] in settle(end) }
        }
    }

    private func settle(_ end: CMTime) {
        guard let part, part.end == end else { return }
        self.part = nil
        write(WindowHost.packet([], 48_000, at: CMClockConvertHostTimeToSystemUnits(end)))
    }

    /// A stretch of the application's sound, as macOS gives it (on `sounds`).
    func send(_ buffer: CMSampleBuffer) {
        guard CMSampleBufferGetNumSamples(buffer) > 0 else { return }
        let start = CMSampleBufferGetPresentationTimeStamp(buffer)
        guard start.isNumeric, let (samples, rate) = WindowHost.mono(buffer), (8_000...192_000).contains(rate) else {
            unreadable?()
            unreadable = nil
            return
        }
        let until = start + CMTime(seconds: Double(samples.count) / rate, preferredTimescale: 1_000_000_000)
        let packet = WindowHost.packet(samples, rate, at: CMClockConvertHostTimeToSystemUnits(start))
        if let part, until > part.start, start < part.end ?? .positiveInfinity { write(packet) }
        if part == nil || part?.end != nil {       // (a part that starts now can have begun a moment ago)
            recent.append((until, packet))
            recent.removeAll { $0.until < until - CMTime(value: 1, timescale: 1) }
        }
        if let end = part?.end, until >= end { settle(end) }
    }

    /// What Window.swift reads: the samples, their rate and the host time of the first.
    private static func packet(_ samples: [Float], _ rate: Double, at host: UInt64) -> Data {
        var packet = Data(capacity: 16 + samples.count * 4)
        withUnsafeBytes(of: UInt32(samples.count).littleEndian) { packet.append(contentsOf: $0) }
        withUnsafeBytes(of: UInt32(rate).littleEndian) { packet.append(contentsOf: $0) }
        withUnsafeBytes(of: host.littleEndian) { packet.append(contentsOf: $0) }
        samples.withUnsafeBytes { packet.append(contentsOf: $0) }
        return packet
    }

    private func write(_ packet: Data) {
        writing.lock()
        defer { writing.unlock() }
        lock.lock()
        let fd = closed ? -1 : connection?.fd ?? -1
        lock.unlock()
        guard fd >= 0 else { return }
        let sent = packet.withUnsafeBytes { raw -> Bool in
            var off = 0
            while off < raw.count {
                let n = Darwin.write(fd, raw.baseAddress!.advanced(by: off), raw.count - off)
                if n < 0 && errno == EINTR { continue }
                if n <= 0 { return false }
                off += n
            }
            return true
        }
        if !sent { queue.async { [weak self] in self?.finish() } }
    }

    /// The samples of all channels, averaged (Float32, as ScreenCaptureKit gives them).
    static func mono(_ buffer: CMSampleBuffer) -> ([Float], Double)? {
        guard let format = CMSampleBufferGetFormatDescription(buffer),
              let sort = CMAudioFormatDescriptionGetStreamBasicDescription(format)?.pointee, sort.mFormatID == kAudioFormatLinearPCM,
              sort.mFormatFlags & kAudioFormatFlagIsFloat != 0, sort.mBitsPerChannel == 32 else { return nil }
        let count = CMSampleBufferGetNumSamples(buffer)
        var sum = [Float](repeating: 0, count: count)
        let channels = try? buffer.withAudioBufferList { list, _ -> Int in
            var channels = 0
            for part in list {
                guard let data = part.mData?.assumingMemoryBound(to: Float.self) else { continue }
                let step = Int(max(part.mNumberChannels, 1)), have = min(count, Int(part.mDataByteSize) / 4 / step)
                for c in 0..<step { for i in 0..<have { sum[i] += data[i * step + c] } }
                channels += step
            }
            return channels
        }
        guard let channels, channels > 0 else { return nil }
        return (sum.map { $0 / Float(channels) }, sort.mSampleRate)
    }
}

final class PictureRecorder {
    /// Everything here runs on it, and the stream's pictures come on it.
    let queue = DispatchQueue(label: "bmeet.video.pictures")
    /// The first picture came; and the picture cannot be written (a full disk). Both on `queue`.
    var first: (() -> Void)?
    var failed: (() -> Void)?
    /// The seconds of each part that ended.
    private(set) var lengths: [Double] = []
    /// How many pictures the window gave while parts recorded, and how many of them were written.
    private(set) var given = 0, written = 0

    private struct Part {
        let origin: CMTime
        let writer: AVAssetWriter
        let input: AVAssetWriterInput
        let adaptor: AVAssetWriterInputPixelBufferAdaptor
        let writingTo: URL, file: URL
        var last = CMTime.invalid            // the time of the newest picture written
    }
    private var part: Part?
    private var latest: CVPixelBuffer?
    private var shown = CMTime.zero          // since when the window looks like `latest`
    private var unwritten = false            // `latest` is not in the part yet
    private var folder: URL?
    private var held: Int32 = -1
    private var beat: DispatchSourceTimer?
    private let finishing = DispatchGroup(), closing = DispatchGroup()
    private static let closest = CMTime(value: 1, timescale: 120)
    /// The seconds a check's encoder takes to start (VideoCheck.swift).
    static var slowness = 0.0

    static var now: CMTime { CMClockGetTime(CMClockGetHostTimeClock()) }

    /// When the part that records now started; nil between parts.
    var origin: CMTime? { part?.origin }

    /// The meeting's video folder. A lock on its video.open says that BMeet.app writes there; macOS
    /// lets go of it should BMeet.app crash. (`bmeet-record movie` waits for it.)
    func open(_ folder: URL) -> Bool {
        guard self.folder == nil else { return false }
        let fd = Darwin.open(folder.appendingPathComponent("video.open").path, O_CREAT | O_RDWR | O_CLOEXEC, 0o600)
        guard fd >= 0 else { return false }
        guard flock(fd, LOCK_EX | LOCK_NB) == 0 else { Darwin.close(fd); return false }
        (self.folder, held) = (folder, fd)
        return true
    }

    /// A picture of the window. macOS sends one when the window changes, so the newest one is what
    /// the window looks like until the next: between parts it is kept too, for the next part's start.
    /// It is written when the next one comes, or the beat, or the end of the part: BMeet.app hears of
    /// that end a moment later, and what the window showed after it is not in the part.
    func picture(_ picture: CVPixelBuffer, at time: CMTime) {
        write()
        (latest, shown) = (picture, min(time, PictureRecorder.now))      // (macOS may say that it is shown in a moment)
        unwritten = true
        if part != nil { given += 1 }
        if let first { self.first = nil; first() }
    }

    /// Writes the newest picture, if it is not written yet, unless it is from `end` or later (or so
    /// close to it that it would be shown after it: a movie's clock is coarser than the Mac's).
    private func write(before end: CMTime = .positiveInfinity) {
        guard var p = part, unwritten, let latest else { return }
        guard p.writer.status == .writing else { return fail(p) }
        // (a part starts with what the window looks like then)
        let at = p.last.isValid ? max(shown - p.origin, p.last + PictureRecorder.closest) : .zero
        guard at + PictureRecorder.closest <= end, p.input.isReadyForMoreMediaData else { return }
        guard p.adaptor.append(latest, withPresentationTime: at) else { return fail(p) }
        p.last = at
        part = p
        unwritten = false
        written += 1
    }

    private func fail(_ p: Part) {
        NSLogLine("the video cannot be written: \(p.writer.error?.localizedDescription ?? "unknown")")
        part = nil
        failed?()
        failed = nil
    }

    /// Part `number` of the recording started at `origin`.
    func begin(_ number: Int, origin: CMTime) {
        if part != nil { end(after: nil) }
        if Checks.active { Thread.sleep(forTimeInterval: PictureRecorder.slowness) }
        guard let folder, let latest else { return }
        let (w, h) = (CVPixelBufferGetWidth(latest), CVPixelBufferGetHeight(latest))
        let writingTo = folder.appendingPathComponent("writing-\(number).mov")
        do {
            let writer = try AVAssetWriter(outputURL: writingTo, fileType: .mov)
            writer.movieFragmentInterval = CMTime(value: 2, timescale: 1)    // (readable after a crash, but for the last seconds)
            let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
                AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: w, AVVideoHeightKey: h,
                AVVideoCompressionPropertiesKey: [
                    AVVideoAverageBitRateKey: min(max(w * h * 3 / 2, 1_000_000), 6_000_000),
                    AVVideoExpectedSourceFrameRateKey: 30, AVVideoMaxKeyFrameIntervalDurationKey: 2,
                    AVVideoAllowFrameReorderingKey: false, AVVideoProfileLevelKey: AVVideoProfileLevelH264HighAutoLevel,
                ] as [String: Any],
            ])
            input.expectsMediaDataInRealTime = true
            let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: nil)
            guard writer.canAdd(input) else { throw CocoaError(.fileWriteUnknown) }
            writer.add(input)
            guard writer.startWriting() else { throw writer.error ?? CocoaError(.fileWriteUnknown) }
            writer.startSession(atSourceTime: .zero)
            part = Part(origin: origin, writer: writer, input: input, adaptor: adaptor, writingTo: writingTo,
                        file: folder.appendingPathComponent("part-\(number).mov"))
        } catch {
            NSLogLine("the video cannot be written: \(error.localizedDescription)")
            failed?()
            failed = nil
            return
        }
        unwritten = true         // (also when the part before it has this picture)
        write()
        guard beat == nil else { return }
        // A window that stands still sends nothing: its last change is written at the next beat, and
        // its picture again every second.
        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(deadline: .now() + 0.25, repeating: 0.25)
        timer.setEventHandler { [weak self] in
            guard let self, let p = self.part else { return }
            let now = PictureRecorder.now
            if self.unwritten {
                if (now - self.shown).seconds >= 0.1 { self.write() }
            } else if (now - p.origin - p.last).seconds >= 1 {
                (self.shown, self.unwritten) = (now, true)
            }
        }
        beat = timer
        timer.resume()
    }

    /// The part that records ended, `seconds` after its start (nil: now).
    func end(after seconds: Double?) {
        guard let origin else { return }
        let length = seconds ?? (PictureRecorder.now - origin).seconds
        write(before: CMTime(seconds: length, preferredTimescale: 48_000))
        guard let p = part else { return }       // (that failed)
        part = nil
        lengths.append(length)
        guard p.last.isValid else {
            p.writer.cancelWriting()
            unlink(p.writingTo.path)
            return
        }
        // (BMeet.app may hear of the end after pictures of the pause were written: the part ends all the same)
        let end = max(CMTime(seconds: length, preferredTimescale: 48_000), PictureRecorder.closest)
        let late = p.last + PictureRecorder.closest > end
        p.input.markAsFinished()
        p.writer.endSession(atSourceTime: end)
        finishing.enter()
        p.writer.finishWriting { [finishing] in
            guard p.writer.status == .completed else {   // (what it wrote until then stays readable)
                NSLogLine("the video of a part was not finished: \(p.writer.error?.localizedDescription ?? "unknown")")
                return finishing.leave()
            }
            rename(p.writingTo.path, p.file.path)
            guard late else { return finishing.leave() }
            PictureRecorder.cut(p.file, at: end) { finishing.leave() }
        }
    }

    /// Takes the pictures from `end` on out of a finished part. The part says already that they are not
    /// shown, so it is as good as before if this fails; but they are in the file, and some players show them.
    private static func cut(_ file: URL, at end: CMTime, done: @escaping () -> Void) {
        let name = file.deletingPathExtension().lastPathComponent.replacingOccurrences(of: "part-", with: "writing-")
        let less = file.deletingLastPathComponent().appendingPathComponent("\(name)-cut.mov")     // (no part's name)
        guard let export = AVAssetExportSession(asset: AVURLAsset(url: file), presetName: AVAssetExportPresetPassthrough) else {
            NSLogLine("the video of a part has pictures of the pause after it: it cannot be cut")
            return done()
        }
        (export.outputURL, export.outputFileType) = (less, .mov)
        export.timeRange = CMTimeRange(start: .zero, end: end)
        export.exportAsynchronously {
            if export.status != .completed || rename(less.path, file.path) != 0 {
                NSLogLine("the video of a part has pictures of the pause after it: \(export.error?.localizedDescription ?? "not cut")")
                unlink(less.path)
            }
            done()
        }
    }

    /// The recording is over: the last part is finished, then the folder is given back.
    func close() {
        closing.enter()
        queue.async { [self] in
            end(after: nil)
            beat?.cancel()
            (beat, latest, first, failed) = (nil, nil, nil, nil)
            finishing.notify(queue: queue) { [self] in
                if held >= 0 { Darwin.close(held) }
                held = -1
                closing.leave()
            }
        }
    }

    /// Waits for close() to be done, for so many seconds at most.
    func waitUntilClosed(_ seconds: Double) { _ = closing.wait(timeout: .now() + seconds) }
}
