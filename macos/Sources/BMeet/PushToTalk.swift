// Push to talk: the dictation shortcuts, two ways on one key. A press starts a dictation. Let go
// quickly (a tap) and it runs until the next press, as it always did; hold the key for HOLD
// seconds or longer and letting go stops it and pastes the text. ~/.config/bmeet/push-to-talk
// ("on" by default, "off") turns the hold off: a release then does nothing.
//
// HoldToTalk is the whole decision as a small piece of its own: it is told the presses and
// releases of the keys, what the dictation is doing and what time it is, and answers with what
// to do. No key, no clock and no dictation in it, so --talk-check works it through scripts
// (macos/tests/test_settings.py). ModifierWait is the other half: the paste after a hold waits
// until ⌃, ⌥ and ⇧ are up.

import AppKit
import Foundation

extension Dictation {
    /// What a press of the shortcut finds. `starting`: BMeet asked for the microphone and has
    /// not heard back, so nothing records yet.
    enum Phase { case idle, starting, recording, transcribing }

    var phase: Phase {
        switch state {
        case .idle: return starting ? .starting : .idle
        case .recording: return .recording
        case .transcribing: return .transcribing
        }
    }
}

final class HoldToTalk {
    /// How long a key must be held to count as a hold. Shorter than a tap is long, so that a
    /// press meant to start and stop later is never cut short (a slow tap takes about 0.2 s),
    /// and short enough that nobody starts talking before it counts.
    static let hold: TimeInterval = 0.35

    enum Command: Equatable { case none, start(clipboard: Bool), stop }

    private struct Down {
        let since: Date
        /// This press started the dictation, so its release may end it (a press that stopped
        /// one, or found it busy, has nothing to end).
        let started: Bool
    }
    private var down: [String: Down] = [:]

    /// Is this shortcut's key down now? Asked when a press finds the key already down: a repeat
    /// of a held key, or a release that never came (BMeet let go of the shortcut while it was
    /// held, macOS gave no release). Without an answer a key counts as down.
    var isDown: (String) -> Bool = { _ in true }

    /// The time of a press or release (a check sets it).
    var clock: () -> Date = { Date() }

    /// A press of `action` (a dictation shortcut).
    func press(_ action: String, phase: Dictation.Phase, now: Date) -> Command {
        if let held = down[action] {
            // A repeat of the key that is held, or a release that never arrived: only the second
            // is a new press, and only once the key is up and the hold time has passed.
            guard now.timeIntervalSince(held.since) >= HoldToTalk.hold, !isDown(action) else { return .none }
        }
        switch phase {
        case .idle:
            down[action] = Down(since: now, started: true)
            return .start(clipboard: action == "dictate-clipboard")
        case .starting, .recording:
            down[action] = Down(since: now, started: false)
            return .stop
        case .transcribing:
            down[action] = Down(since: now, started: false)
            return .none
        }
    }

    /// The release of `action`'s key. `enabled`: the switch, read now.
    func release(_ action: String, phase: Dictation.Phase, enabled: Bool, now: Date) -> Command {
        guard let held = down.removeValue(forKey: action), held.started, enabled,
              now.timeIntervalSince(held.since) >= HoldToTalk.hold else { return .none }
        // (a dictation that ended some other way meanwhile has nothing left to stop)
        return phase == .starting || phase == .recording ? .stop : .none
    }

    func reset() { down = [:] }
}

/// Waits for the modifier keys before ⌘V: when a hold ends, ⌃ and ⌥ may still be down.
///
/// The ⌘V BMeet posts carries its own flags (⌘ alone), which is what most apps read. But some
/// read the keyboard's state itself (a menu's key equivalent, a text field that asks NSEvent for
/// the modifiers now), and there ⌃⌥V is not a paste. Waiting costs nothing when the keys are up
/// and at most `limit` when they are not, so it always waits; after the limit it pastes anyway.
enum ModifierWait {
    /// ⌘ is the one modifier a paste needs; ⌃, ⌥ and ⇧ must be up (⇧ makes ⌘V Paste and Match
    /// Style in some apps). Fn and Caps Lock do not change what ⌘V does.
    static let watched: CGEventFlags = [.maskControl, .maskAlternate, .maskShift]
    static let limit: TimeInterval = 1
    static let poll: TimeInterval = 0.02

    static func up(_ flags: CGEventFlags) -> Bool { flags.intersection(watched).isEmpty }

    /// Calls `done(waited, timedOut)` once the keys are up (at once when they are) or after
    /// `limit`. `waited` adds up the polls, so a check that runs the schedule instantly gets
    /// the same numbers the clock would.
    static func run(flags: @escaping () -> CGEventFlags, limit: TimeInterval = ModifierWait.limit,
                    poll: TimeInterval = ModifierWait.poll,
                    schedule: @escaping (TimeInterval, @escaping () -> Void) -> Void = { delay, work in
                        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
                    },
                    done: @escaping (_ waited: TimeInterval, _ timedOut: Bool) -> Void) {
        func look(_ waited: TimeInterval) {
            if up(flags()) { done(waited, false) }
            else if waited >= limit { done(waited, true) }
            else { schedule(poll) { look(waited + poll) } }
        }
        look(0)
    }
}
