// The recorder's end of a video meeting (bmeet-record meeting --window SOCKET): BMeet.app, which has
// the window the user chose, listens on SOCKET (in BMeet's runtime folder, which only the user can
// open). The recorder connects before it records anything, and the connection is the lease of the
// recording: when it ends (the window is closed, BMeet.app quits or crashes), so does the recording.
//
// The recorder says, one JSON object per line:
//   {"op":"hello","video":DIR,"sound":"app"|"system"}   the folder for the video's parts
//   {"op":"part","part":N,"origin":T}                   part N starts; T: its host time (mach ticks)
//   {"op":"end","part":N,"seconds":S}                   part N ended (a pause, a stop), S after T
//   {"op":"done"}                                       the recording is over
// BMeet.app sends the sound of the window's application, in packets: samples (UInt32), their rate
// (UInt32), the host time of the first (UInt64), then the samples (mono Float32), little-endian.
// A packet without samples says something. With the host time 0: BMeet.app means this recording (the
// answer to hello; no device is opened and no file made before it). With another: all the sound from
// before that time was sent (the answer to end).

import Darwin
import Foundation

/// What the other side of a video meeting is: the application of the chosen window, or all the
/// Mac plays. Never both, and never one in place of the other.
enum WindowSound: String { case app, system }

final class WindowLink: @unchecked Sendable {
    private let fd: Int32
    private let lock = NSCondition()
    private var sink: Sink?                 // the running part's remote track (app sound only)
    private var converter = Converter()
    private var start: UInt64 = 0           // the part's first and last moment (host time)
    private var end: UInt64?
    private var next = 0.0                  // when the sound after the last packet is heard, if there is no gap
    private var sentUntil: UInt64 = 0       // BMeet.app has sent all the sound from before
    private var over = false                // the connection ended
    private static let most = 192_000       // samples in one packet: more is not a packet
    private static let lastSound = 2.0      // seconds to wait for the last sound of a part

    /// Connect to BMeet.app at `path`; nil when it does not listen there (or is not this user's).
    init?(path: String) {
        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(path.utf8)
        guard bytes.count < MemoryLayout.size(ofValue: address.sun_path) else { return nil }
        withUnsafeMutableBytes(of: &address.sun_path) { $0.copyBytes(from: bytes) }
        fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return nil }
        var on: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, socklen_t(MemoryLayout<Int32>.size))
        let connected = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        var uid = uid_t(), gid = gid_t()
        guard connected == 0, getpeereid(fd, &uid, &gid) == 0, uid == getuid() else { close(fd); return nil }
    }

    /// Read what BMeet.app sends until the connection ends. On the main thread: `agreed`, once, when
    /// it says that it means this recording, and `gone` at the end.
    func follow(agreed: @escaping () -> Void, gone: @escaping () -> Void) {
        Thread { [self] in
            var header = [UInt8](repeating: 0, count: 16)
            var granted = false
            while read(&header) {
                let (count, sampleRate, host) = header.withUnsafeBytes {
                    (Int(UInt32(littleEndian: $0.loadUnaligned(fromByteOffset: 0, as: UInt32.self))),
                     Double(UInt32(littleEndian: $0.loadUnaligned(fromByteOffset: 4, as: UInt32.self))),
                     UInt64(littleEndian: $0.loadUnaligned(fromByteOffset: 8, as: UInt64.self)))
                }
                guard count <= WindowLink.most, (8_000...192_000).contains(sampleRate) else {
                    log("the window's sound cannot be read")
                    break
                }
                var body = [UInt8](repeating: 0, count: count * 4)
                guard read(&body) else { break }
                if count > 0 {
                    take(body.withUnsafeBytes { Array($0.bindMemory(to: Float.self)) }, sampleRate: sampleRate, host: host)
                } else if host > 0 {
                    lock.lock()
                    sentUntil = max(sentUntil, host)
                    lock.broadcast()
                    lock.unlock()
                } else if !granted {
                    granted = true
                    DispatchQueue.main.async(execute: agreed)
                }
            }
            lock.lock()
            over = true
            lock.broadcast()
            lock.unlock()
            DispatchQueue.main.async(execute: gone)
        }.start()
    }

    /// Only what was heard in the running part goes on: a packet that spans its start or its end is
    /// cut there, before it is converted (which spreads a sound over its neighbours).
    private func take(_ samples: [Float], sampleRate: Double, host: UInt64) {
        lock.lock()
        defer { lock.unlock() }
        guard let sink, host <= nowHost() + hostTicks(1) else { return }    // (a pause, or the Mac's sound is recorded)
        let first = hostSeconds(host)
        let from = max(0, ((hostSeconds(start) - first) * sampleRate).rounded(.up))
        let to = end.map { min(Double(samples.count), ((hostSeconds($0) - first) * sampleRate).rounded(.down)) } ?? Double(samples.count)
        guard from < to else { return }
        if abs(first + from / sampleRate - next) > 0.005 { sink.append(converter.rest(), host: nil) }     // (a gap)
        next = first + to / sampleRate
        sink.append(converter.convert(Array(samples[Int(from)..<Int(to)]), sampleRate: sampleRate),
                    host: host + hostTicks(from / sampleRate))
    }

    private func read(_ buffer: inout [UInt8]) -> Bool {
        var off = 0
        while off < buffer.count {
            let n = buffer.withUnsafeMutableBytes { Darwin.read(fd, $0.baseAddress!.advanced(by: off), $0.count - off) }
            if n < 0 && errno == EINTR { continue }
            if n <= 0 { return false }
            off += n
        }
        return true
    }

    /// The application's sound goes to `sink`: what is heard from host time `start` on.
    func play(into sink: Sink, from start: UInt64) {
        lock.lock()
        (self.sink, self.start, end, converter) = (sink, start, nil, Converter())
        lock.unlock()
    }

    /// The part ended at host time `end`: wait until BMeet.app has sent all that was heard before
    /// (not for long: one that hangs does not keep the meeting from ending), then the sound goes nowhere.
    func end(at end: UInt64) {
        let latest = Date(timeIntervalSinceNow: WindowLink.lastSound)
        lock.lock()
        self.end = end
        while !over && sentUntil + hostTicks(0.001) < end {      // (S is rounded)
            if !lock.wait(until: latest) {
                log("BMeet.app did not send the last of the window's sound")
                break
            }
        }
        sink?.append(converter.rest(), host: nil)
        sink = nil
        lock.unlock()
    }

    func say(_ message: [String: Any]) {
        guard var data = try? JSONSerialization.data(withJSONObject: message, options: [.sortedKeys]) else { return }
        data.append(0x0A)
        data.withUnsafeBytes { buf in
            var off = 0
            while off < buf.count {
                let n = write(fd, buf.baseAddress!.advanced(by: off), buf.count - off)
                if n < 0 && errno == EINTR { continue }
                if n <= 0 { return }                         // (it is gone: follow() hears it too)
                off += n
            }
        }
    }
}
