// bmeet-record movie DIR OUT: the movie of a video meeting, made once it is over. DIR (on the Mac's
// disk, bmeet-meeting makes it) has the parts of the meeting: part-N.mov, the chosen window, which
// BMeet.app wrote, and part-N-mic.wav and part-N-remote.wav, the tracks its transcript is made of.
// A part's files start at the same instant, so the parts follow each other without the pauses. The
// picture is taken as it is; the two tracks are mixed into one.
//
// OUT is never written over: with a file there, the movie is NAME-2.mp4, NAME-3.mp4, ... Its path is
// printed once the finished file has been read back. Nothing half-made is left when it fails.
// Exit status: 0; 1 failed; 3 no picture was recorded; 4 the movie is made of all that can be read, but
// that is not all that was recorded: the last line of stderr says what it lacks. (Only 0 and 3 mean
// that nobody needs the parts any more.)

import AVFoundation
import Darwin
import Foundation

struct MovieFailure: LocalizedError {
    let why: String
    var status: Int32 = 1
    var errorDescription: String? { why }
}

/// One track of a part, as Sink writes it. A track in which nothing was heard is there too, so one
/// that is missing or is something else is damage, not silence.
private final class PartSound {
    private let file: FileHandle
    private let name: String
    private var left: Int64
    let samples: Int64
    let isCut: Bool               // it says that it is longer than it is
    let isOpen: Bool              // the recorder was killed: it does not say how long it is

    init(_ url: URL) throws {
        name = url.lastPathComponent
        guard let file = try? FileHandle(forReadingFrom: url), let end = try? file.seekToEnd(),
              (try? file.seek(toOffset: 0)) != nil, let header = try? file.read(upToCount: 44), header.count == 44 else {
            throw MovieFailure(why: "\(name) is missing or cannot be read")
        }
        let said = header.withUnsafeBytes { UInt32(littleEndian: $0.loadUnaligned(fromByteOffset: 40, as: UInt32.self)) }
        let have = Int64(end) - 44
        isOpen = said == Sink.open
        guard header == Sink.header(dataBytes: said), isOpen || Int64(said) >= have else {
            throw MovieFailure(why: "\(name) is not a track of a recording")
        }
        self.file = file
        isCut = !isOpen && Int64(said) > have
        samples = have / 2
        left = samples
    }

    /// The next `count` samples added to `sum` (after the track's end there is silence).
    func add(to sum: inout [Float], count: Int) throws {
        let count = Int(min(Int64(count), left))
        guard count > 0 else { return }
        guard let data = try file.read(upToCount: count * 2), data.count == count * 2 else {
            throw MovieFailure(why: "\(name) cannot be read to its end")
        }
        left -= Int64(count)
        data.withUnsafeBytes { raw in
            for i in 0..<count {
                sum[i] += Float(Int16(littleEndian: raw.loadUnaligned(fromByteOffset: i * 2, as: Int16.self))) / 32768
            }
        }
    }
}

private struct MoviePart {
    let asset: AVURLAsset?
    let picture: AVAssetTrack?
    let sounds: [PartSound]
    let start: Int64              // in samples at `rate`, as the length: no drift between the tracks
    let length: Int64
}

final class Movie: @unchecked Sendable {
    private let dir: URL
    private let out: URL
    private let half: URL         // the movie until it is finished: next to it, so publishing is a rename
    private static let block = 4096
    /// So many samples (a quarter of a second) can a track be shorter than its part when the recorder
    /// was killed at the part's end: the devices give their sound some 50 ms at a time, and BMeet.app
    /// ends the picture a moment later.
    private static let unwritten = Int64(rate / 4)

    init(dir: String, out: String) {
        self.dir = URL(fileURLWithPath: dir, isDirectory: true)
        self.out = URL(fileURLWithPath: out)
        half = self.out.deletingLastPathComponent().appendingPathComponent(".\(UUID().uuidString).mp4")
    }

    func run() -> Never {
        onStop { [self] in unlink(half.path); exit(1) }
        Task.detached { [self] in
            do {
                try waitForPicture()
                try FileManager.default.createDirectory(at: out.deletingLastPathComponent(), withIntermediateDirectories: true)
                let (parts, lacks) = try await self.parts()
                let sent = try await write(parts)
                try await check(seconds: Double(parts.last!.start + parts.last!.length) / rate, sent)
                print(try publish())
                if !lacks.isEmpty { log("the movie: \(lacks.joined(separator: ", "))") }
                exit(lacks.isEmpty ? 0 : 4)
            } catch {
                unlink(half.path)
                log("the movie: \(error.localizedDescription)")
                exit((error as? MovieFailure)?.status ?? 1)
            }
        }
        dispatchMain()
    }

    /// BMeet.app holds a lock on DIR/video.open while it writes the picture; a crash gives it back.
    private func waitForPicture() throws {
        var fd = open(dir.appendingPathComponent("video.open").path, O_RDONLY)
        for _ in 0..<20 where fd < 0 && !hasPicture() {     // (a stop right after the start)
            usleep(100_000)
            fd = open(dir.appendingPathComponent("video.open").path, O_RDONLY)
        }
        guard fd >= 0 else { return }
        defer { close(fd) }
        for _ in 0..<1200 {
            if flock(fd, LOCK_EX | LOCK_NB) == 0 { return }
            usleep(100_000)
        }
        throw MovieFailure(why: "BMeet.app did not finish writing the picture")
    }

    private func names() -> [String] { (try? FileManager.default.contentsOfDirectory(atPath: dir.path)) ?? [] }
    private func hasPicture() -> Bool { names().contains { $0.hasSuffix(".mov") } }

    /// The parts, and what of the recording they lack.
    private func parts() async throws -> ([MoviePart], lacks: [String]) {
        let names = Set(self.names())
        let numbers = names.compactMap { name -> Int? in
            let pieces = name.split(whereSeparator: { $0 == "-" || $0 == "." })
            return pieces.count > 2 && ["part", "writing"].contains(pieces[0]) ? Int(pieces[1]) : nil
        }
        var parts: [MoviePart] = [], start: Int64 = 0, lacks: [String] = [], broken: MovieFailure?
        for n in 1..<(max(numbers.max() ?? 0, 0) + 1) {      // (the recorder counts them from 1)
            var asset: AVURLAsset?, picture: AVAssetTrack?, seconds = 0.0, unread = false
            // (writing-N.mov: BMeet.app ended while it wrote it; it can be read up to its last fragment)
            for name in ["part-\(n).mov", "writing-\(n).mov"] where picture == nil && names.contains(name) {
                do {
                    let a = AVURLAsset(url: dir.appendingPathComponent(name))
                    guard let track = try await a.loadTracks(withMediaType: .video).first else {
                        throw MovieFailure(why: "it has no picture")
                    }
                    seconds = try await a.load(.duration).seconds
                    (asset, picture) = (a, track)
                    if name.hasPrefix("writing-") { lacks.append("the picture of part \(n) was cut short") }
                } catch {
                    let failure = MovieFailure(why: "\(name) cannot be read: \(error.localizedDescription)")
                    if name.hasPrefix("part-") { throw failure }
                    log(failure.why)
                    (broken, unread) = (failure, true)
                }
            }
            let sounds = try ["mic", "remote"].map { try PartSound(dir.appendingPathComponent("part-\(n)-\($0).wav")) }
            for (sound, track) in zip(sounds, ["mic", "remote"]) where sound.isCut {
                lacks.append("part-\(n)-\(track).wav was cut short")
            }
            let length = max(sounds.map(\.samples).max() ?? 0, Int64((seconds * rate).rounded()))
            // (a finished track is as long as its part, or says that nothing was heard; one that was not
            // finished may lack what came after it, on both sides at once too: the picture went on)
            for (sound, track) in zip(sounds, ["mic", "remote"]) where sound.isOpen && length - sound.samples > Movie.unwritten {
                let missing = String(format: "%.1f", Double(length - sound.samples) / rate)
                lacks.append("part-\(n)-\(track).wav ends \(missing) s before its part")
            }
            if picture == nil && (length > 0 || unread) { lacks.append("part \(n) has no picture") }
            guard length > 0 else { continue }
            parts.append(MoviePart(asset: asset, picture: picture, sounds: sounds, start: start, length: length))
            start += length
        }
        guard parts.contains(where: { $0.picture != nil }) else {
            throw broken ?? MovieFailure(why: "no picture was recorded", status: 3)
        }
        return (parts, lacks)
    }

    /// What was put in the movie of the picture: how many samples, and when the last one starts.
    private struct Sent { var count = 0, last = 0.0 }

    private func write(_ parts: [MoviePart]) async throws -> Sent {
        let writer = try AVAssetWriter(outputURL: half, fileType: .mp4)
        let format = try await parts.first { $0.picture != nil }!.picture!.load(.formatDescriptions).first
        let picture = AVAssetWriterInput(mediaType: .video, outputSettings: nil, sourceFormatHint: format)
        let sound = AVAssetWriterInput(mediaType: .audio, outputSettings: [
            AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: 48_000, AVNumberOfChannelsKey: 1,
            AVEncoderBitRateKey: 96_000,
        ])
        for input in [picture, sound] {
            input.expectsMediaDataInRealTime = false
            guard writer.canAdd(input) else { throw MovieFailure(why: "the parts cannot be put in a movie") }
            writer.add(input)
        }
        guard writer.startWriting() else { throw writer.error ?? MovieFailure(why: "the movie cannot be written") }
        writer.startSession(atSourceTime: .zero)
        let pictures = Pictures(parts), sounds = try Sounds(parts)
        if let error = feed(writer, [(picture, pictures.next), (sound, sounds.next)]) {
            writer.cancelWriting()
            throw error
        }
        let end = parts.last!.start + parts.last!.length
        writer.endSession(atSourceTime: CMTime(value: end, timescale: CMTimeScale(rate)))
        await writer.finishWriting()
        guard writer.status == .completed else { throw writer.error ?? MovieFailure(why: "the movie was not finished") }
        return pictures.sent
    }

    /// Everything the inputs' sources have, each at the writer's pace; what went wrong, if it did.
    private func feed(_ writer: AVAssetWriter, _ inputs: [(AVAssetWriterInput, () throws -> CMSampleBuffer?)]) -> Error? {
        let group = DispatchGroup(), failure = Failure()
        for (input, next) in inputs {
            group.enter()
            nonisolated(unsafe) let input = input, next = next, writer = writer
            nonisolated(unsafe) var ended = false
            input.requestMediaDataWhenReady(on: DispatchQueue(label: "bmeet-record.movie")) { [self] in
                while !ended && input.isReadyForMoreMediaData {
                    do {
                        if let buffer = try next() {
                            if taken(buffer, by: input) { continue }
                            throw writer.error ?? MovieFailure(why: "the movie does not take all of the parts")
                        }
                    } catch { failure.set(error) }
                    ended = true
                    input.markAsFinished()
                    group.leave()
                }
            }
        }
        // (a writer that failed, on a full disk say, may never ask for more)
        while group.wait(timeout: .now() + 0.5) == .timedOut && writer.status == .writing && failure.error == nil {}
        return failure.error ?? (writer.status == .writing ? nil : writer.error)
    }

    /// Whether `input` took the buffer. BMEET_RECORD_MOVIE_REFUSES=picture:N or sound:N (tests): that
    /// input takes N of them and refuses the next, as a writer does that does not say why.
    private func taken(_ buffer: CMSampleBuffer, by input: AVAssetWriterInput) -> Bool {
        if let (kind, most) = refuses, kind == input.mediaType {
            if refused.add() > most { return false }
        }
        return input.append(buffer)
    }

    private let refused = Counter()
    private let refuses: (AVMediaType, Int)? = {
        let said = (ProcessInfo.processInfo.environment["BMEET_RECORD_MOVIE_REFUSES"] ?? "").split(separator: ":")
        guard said.count == 2, let most = Int(said[1]) else { return nil }
        return (said[0] == "picture" ? .video : .audio, most)
    }()

    /// Read the finished movie back: one picture track with every picture that was `sent`, one sound
    /// track to the end, and both decode.
    private func check(seconds: Double, _ sent: Sent) async throws {
        let asset = AVURLAsset(url: half)
        let pictures = try await asset.loadTracks(withMediaType: .video)
        let sounds = try await asset.loadTracks(withMediaType: .audio)
        let length = try await asset.load(.duration).seconds
        guard pictures.count == 1, sounds.count == 1, abs(length - seconds) < 1 else {
            throw MovieFailure(why: "the finished movie is not whole (\(pictures.count) pictures, \(sounds.count) sounds, "
                               + "\(length) s of \(seconds) s)")
        }
        let seen = try extent(of: pictures[0], in: asset), heard = try extent(of: sounds[0], in: asset)
        guard seen.count == sent.count, abs(seen.last - sent.last) < 0.05, heard.end > seconds - 0.1 else {
            throw MovieFailure(why: "the finished movie is not whole (\(seen.count) of \(sent.count) pictures, "
                               + "the last at \(seen.last) s; sound to \(heard.end) s of \(seconds) s)")
        }
        for (track, settings) in [
            (pictures[0], [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange]),
            (sounds[0], [AVFormatIDKey: kAudioFormatLinearPCM]),
        ] as [(AVAssetTrack, [String: Any])] {
            let reader = try AVAssetReader(asset: asset)
            let output = AVAssetReaderTrackOutput(track: track, outputSettings: settings)
            reader.add(output)
            guard reader.startReading(), output.copyNextSampleBuffer() != nil else {
                throw reader.error ?? MovieFailure(why: "the finished movie cannot be played")
            }
            reader.cancelReading()
        }
    }

    /// A whole track of the movie, read as it is stored: how many samples it has, when the last one
    /// starts, and its end.
    private func extent(of track: AVAssetTrack, in asset: AVAsset) throws -> (count: Int, last: Double, end: Double) {
        let reader = try AVAssetReader(asset: asset)
        let output = AVAssetReaderTrackOutput(track: track, outputSettings: nil)
        output.alwaysCopiesSampleData = false
        reader.add(output)
        guard reader.startReading() else { throw reader.error ?? MovieFailure(why: "the finished movie cannot be read") }
        var count = 0, last = 0.0, end = 0.0
        while try autoreleasepool(invoking: {
            guard let buffer = output.copyNextSampleBuffer() else { return false }
            guard CMSampleBufferGetNumSamples(buffer) > 0 else { return true }
            count += CMSampleBufferGetNumSamples(buffer)
            last = max(last, try buffer.sampleTimingInfos().last?.presentationTimeStamp.seconds ?? 0)
            end = max(end, (CMSampleBufferGetPresentationTimeStamp(buffer) + CMSampleBufferGetDuration(buffer)).seconds)
            return true
        }) {}
        guard reader.status == .completed else { throw reader.error ?? MovieFailure(why: "the finished movie cannot be read") }
        return (count, last, end)
    }

    /// The finished movie under its name, or the next free one; a file that is there stays.
    private func publish() throws -> String {
        let base = out.deletingPathExtension().path
        for n in 1...999 {
            let path = n == 1 ? out.path : "\(base)-\(n).mp4"
            if renamex_np(half.path, path, UInt32(RENAME_EXCL)) == 0 { return path }
            if errno == ENOTSUP || errno == EINVAL {          // (a volume without it)
                if link(half.path, path) == 0 { unlink(half.path); return path }
            }
            guard errno == EEXIST else { throw MovieFailure(why: "\(path): \(String(cString: strerror(errno)))") }
        }
        throw MovieFailure(why: "no free name for \(out.path)")
    }

    private final class Failure: @unchecked Sendable {
        private let lock = NSLock()
        private var first: Error?
        var error: Error? { lock.lock(); defer { lock.unlock() }; return first }
        func set(_ error: Error) { lock.lock(); if first == nil { first = error }; lock.unlock() }
    }

    private final class Counter: @unchecked Sendable {
        private let lock = NSLock()
        private var n = 0
        func add() -> Int { lock.lock(); defer { lock.unlock() }; n += 1; return n }
    }

    /// The parts' pictures one after the other, as they were encoded, at their time in the movie.
    private final class Pictures {
        private var parts: ArraySlice<MoviePart>
        private var reader: AVAssetReader?
        private var output: AVAssetReaderTrackOutput?
        private var offset = CMTime.zero
        private(set) var sent = Sent()

        init(_ parts: [MoviePart]) { self.parts = parts.filter { $0.picture != nil }[...] }

        func next() throws -> CMSampleBuffer? {
            while true {
                if output == nil {
                    guard let part = parts.popFirst() else { return nil }
                    let r = try AVAssetReader(asset: part.asset!)
                    let o = AVAssetReaderTrackOutput(track: part.picture!, outputSettings: nil)
                    o.alwaysCopiesSampleData = false
                    r.add(o)
                    guard r.startReading() else { throw r.error ?? MovieFailure(why: "a part cannot be read") }
                    offset = CMTime(value: part.start, timescale: CMTimeScale(rate))
                    (reader, output) = (r, o)
                }
                guard let buffer = output!.copyNextSampleBuffer() else {
                    if reader!.status != .completed { throw reader!.error ?? MovieFailure(why: "a part cannot be read") }
                    (reader, output) = (nil, nil)
                    continue
                }
                if CMSampleBufferGetNumSamples(buffer) == 0 { continue }
                return try moved(buffer)
            }
        }

        private func moved(_ buffer: CMSampleBuffer) throws -> CMSampleBuffer {
            var timing = try buffer.sampleTimingInfos()
            for i in timing.indices {
                timing[i].presentationTimeStamp = timing[i].presentationTimeStamp + offset
                if timing[i].decodeTimeStamp.isValid { timing[i].decodeTimeStamp = timing[i].decodeTimeStamp + offset }
            }
            sent = Sent(count: sent.count + CMSampleBufferGetNumSamples(buffer),
                        last: max(sent.last, timing.last?.presentationTimeStamp.seconds ?? 0))
            return try CMSampleBuffer(copying: buffer, withNewTiming: timing)
        }
    }

    /// Both tracks of the parts, mixed, a block at a time.
    private final class Sounds {
        private var parts: ArraySlice<MoviePart>
        private var done: Int64 = 0         // of the first of `parts`
        private let format: CMAudioFormatDescription

        init(_ parts: [MoviePart]) throws {
            self.parts = parts[...]
            var asbd = AudioStreamBasicDescription(
                mSampleRate: rate, mFormatID: kAudioFormatLinearPCM,
                mFormatFlags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked, mBytesPerPacket: 2,
                mFramesPerPacket: 1, mBytesPerFrame: 2, mChannelsPerFrame: 1, mBitsPerChannel: 16, mReserved: 0)
            var made: CMAudioFormatDescription?
            CMAudioFormatDescriptionCreate(allocator: nil, asbd: &asbd, layoutSize: 0, layout: nil, magicCookieSize: 0,
                                           magicCookie: nil, extensions: nil, formatDescriptionOut: &made)
            guard let made else { throw MovieFailure(why: "no sound format") }
            format = made
        }

        func next() throws -> CMSampleBuffer? {
            while let part = parts.first, done >= part.length { parts.removeFirst(); done = 0 }
            guard let part = parts.first else { return nil }
            let count = Int(min(Int64(Movie.block), part.length - done))
            var sum = [Float](repeating: 0, count: count)
            for sound in part.sounds { try sound.add(to: &sum, count: count) }
            let mixed = sum.map { Int16((Sounds.limited($0) * 32767).rounded()).littleEndian }
            let at = CMTime(value: part.start + done, timescale: CMTimeScale(rate))
            done += Int64(count)
            var block: CMBlockBuffer?
            CMBlockBufferCreateWithMemoryBlock(allocator: nil, memoryBlock: nil, blockLength: count * 2, blockAllocator: nil,
                                               customBlockSource: nil, offsetToData: 0, dataLength: count * 2,
                                               flags: kCMBlockBufferAssureMemoryNowFlag, blockBufferOut: &block)
            guard let block, mixed.withUnsafeBytes({
                CMBlockBufferReplaceDataBytes(with: $0.baseAddress!, blockBuffer: block, offsetIntoDestination: 0,
                                              dataLength: count * 2)
            }) == noErr else { throw MovieFailure(why: "no memory for the sound") }
            var buffer: CMSampleBuffer?
            CMAudioSampleBufferCreateReadyWithPacketDescriptions(
                allocator: nil, dataBuffer: block, formatDescription: format, sampleCount: count,
                presentationTimeStamp: at, packetDescriptions: nil, sampleBufferOut: &buffer)
            guard let buffer else { throw MovieFailure(why: "no memory for the sound") }
            return buffer
        }

        /// Two people at once can be louder than a sample holds: rounded off above 0.9, not cut.
        private static func limited(_ x: Float) -> Float {
            abs(x) <= 0.9 ? x : (x < 0 ? -1 : 1) * (0.9 + 0.1 * tanh((abs(x) - 0.9) / 0.1))
        }
    }
}
