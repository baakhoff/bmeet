// What Settings → Sharing asks of bmeet-notes (bmeet/notes/bmeet-notes) and bmeet-slack
// (bmeet/slack/bmeet-slack): is the notes folder ready, is sending to Slack ready, a Slack token
// saved or removed, a test. As with summaries, BMeet.app runs the tools with BMeet's Python and shows
// what they say; a token goes to bmeet-slack on its standard input only (a command line is visible
// to every process), which hands it to the Keychain. BMeet.app never reads it back.

import Foundation

/// Runs one of BMeet's Python tools.
enum ToolProcess {
    /// The program and its first arguments: BMeet's Python with `script`, or a stand-in a check names
    /// in `standIn` (honoured only while a check runs: those need folders of their own).
    static func command(_ script: URL, standIn: String) -> (URL, [String]) {
        if Checks.active, let stand = Paths.env[standIn], !stand.isEmpty { return (URL(fileURLWithPath: stand), []) }
        return (Paths.python, ["-I", script.path])
    }

    /// Runs `command` with `args` (and `stdin` on its standard input): exit status, stdout, stderr.
    static func runSync(_ command: (URL, [String]), _ args: [String], stdin: String? = nil) -> (Int32, String, String) {
        let (exe, first) = command
        let p = Process()
        p.executableURL = exe
        p.arguments = first + args
        let out = Pipe(), err = Pipe(), input = Pipe()
        p.standardOutput = out
        p.standardError = err
        p.standardInput = stdin == nil ? FileHandle.nullDevice : input
        do { try p.run() } catch { return (127, "", error.localizedDescription) }
        var outData = Data(), errData = Data()
        let group = DispatchGroup()
        group.enter()
        DispatchQueue.global().async { outData = out.fileHandleForReading.readDataToEndOfFile(); group.leave() }
        group.enter()
        DispatchQueue.global().async { errData = err.fileHandleForReading.readDataToEndOfFile(); group.leave() }
        if let stdin {
            input.fileHandleForWriting.write(Data(stdin.utf8))
            try? input.fileHandleForWriting.close()
        }
        p.waitUntilExit()
        group.wait()
        return (p.terminationStatus, String(decoding: outData, as: UTF8.self), String(decoding: errData, as: UTF8.self))
    }

    /// Runs it off the main thread (in a check: at once, so what a test asks is there when it looks);
    /// `done` is called on the main thread.
    static func run(_ command: (URL, [String]), _ args: [String], stdin: String? = nil,
                    done: @escaping (Int32, String, String) -> Void) {
        if SettingsWindow.offScreen {
            let (code, out, err) = runSync(command, args, stdin: stdin)
            done(code, out, err)
            return
        }
        DispatchQueue.global().async {
            let (code, out, err) = runSync(command, args, stdin: stdin)
            DispatchQueue.main.async { done(code, out, err) }
        }
    }

    /// The first line a tool wrote on stderr, without its name: why something failed.
    static func reason(_ err: String, tool: String) -> String? {
        err.split(separator: "\n").first.map { String($0).replacingOccurrences(of: "\(tool): ", with: "") }
    }
}

/// The answer of `bmeet-notes --check --json` (docs/notes.md has its shape).
struct NotesState: Equatable {
    var ready = false
    var folder: String?
    var detail = ""
    /// The tool could not be run at all (an install that is not whole).
    var failed = false

    init() {}

    init?(json: Data) {
        guard let o = (try? JSONSerialization.jsonObject(with: json)) as? [String: Any], let ready = o["ready"] as? Bool else { return nil }
        self.ready = ready
        folder = o["folder"] as? String
        detail = o["detail"] as? String ?? ""
    }
}

/// The answer of `bmeet-slack --check --json` (docs/slack.md has its shape).
struct SlackState: Equatable {
    var ready = false
    var token = false
    var workspace: String?
    var me: String?
    var detail = ""
    var failed = false

    init() {}

    init?(json: Data) {
        guard let o = (try? JSONSerialization.jsonObject(with: json)) as? [String: Any], let ready = o["ready"] as? Bool else { return nil }
        self.ready = ready
        token = o["token"] as? Bool ?? false
        workspace = o["workspace"] as? String
        me = o["me"] as? String
        detail = o["detail"] as? String ?? ""
    }
}

enum NotesTool {
    static func command() -> (URL, [String]) { ToolProcess.command(Paths.notes, standIn: "BMEET_NOTES") }

    /// Is the notes folder ready? (Nothing is written.)
    static func check(done: @escaping (NotesState) -> Void) {
        ToolProcess.run(command(), ["--check", "--json", "--localized"]) { code, out, _ in
            if code == 0, let state = NotesState(json: Data(out.utf8)) { return done(state) }
            var failed = NotesState()
            failed.failed = true
            failed.detail = L("BMeet could not run its notes tool: run the installer again")
            done(failed)
        }
    }
}

enum SlackTool {
    static func command() -> (URL, [String]) { ToolProcess.command(Paths.slack, standIn: "BMEET_SLACK") }

    /// Is sending ready? (`test`: Slack is asked whose the token is, and one line goes to slack-me.)
    static func check(test: Bool, done: @escaping (SlackState) -> Void) {
        ToolProcess.run(command(), ["--check"] + (test ? ["--test"] : []) + ["--json", "--localized"]) { code, out, _ in
            if code == 0, let state = SlackState(json: Data(out.utf8)) { return done(state) }
            var failed = SlackState()
            failed.failed = true
            failed.detail = L("BMeet could not run its Slack tool: run the installer again")
            done(failed)
        }
    }

    /// Saves the bot token, given on the tool's standard input (`done`: nil, or why not). What was
    /// submitted is taken out of that answer before it is shown (a tool that repeats its input must
    /// not put the token on the page); fewer than 8 characters are left alone (no token is that
    /// short, and taking out a letter would garble the message).
    static func setToken(_ token: String, done: @escaping (String?) -> Void) {
        ToolProcess.run(command(), ["--set-token", "--localized"], stdin: token + "\n") { code, _, err in
            let problem = code == 0 ? nil : ToolProcess.reason(err, tool: "bmeet-slack") ?? L("The token could not be saved")
            done(token.count < 8 ? problem : problem?.replacingOccurrences(of: token, with: "…"))
        }
    }

    static func removeToken(done: @escaping (String?) -> Void) {
        ToolProcess.run(command(), ["--remove-token", "--localized"]) { code, _, err in
            done(code == 0 ? nil : ToolProcess.reason(err, tool: "bmeet-slack") ?? L("The token could not be removed"))
        }
    }
}
