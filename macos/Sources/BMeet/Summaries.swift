// What Settings → Summaries asks of bmeet-summarize (bmeet/summarize/bmeet-summarize): is a route
// ready, a key saved or removed, a test of the connection. BMeet.app never reads a login or a key
// itself: it runs the tool with BMeet's Python and shows what it says. A key goes to the tool on its
// standard input (a command line is visible to every process), which hands it to the Keychain.

import Foundation

/// The answer of `bmeet-summarize --check --json` (docs/summaries.md has its shape).
struct SummaryState: Equatable {
    var route = "off"
    var ready = false
    var program: String?
    var signedIn: Bool?
    var account: String?
    var key: Bool?
    var model = ""
    var detail = ""
    /// The tool could not be run at all (no BMeet Python, no tool: an install that is not whole).
    var failed = false

    init(route: String = "off") { self.route = route }

    init?(json: Data) {
        guard let o = (try? JSONSerialization.jsonObject(with: json)) as? [String: Any], let route = o["route"] as? String else { return nil }
        self.route = route
        ready = o["ready"] as? Bool ?? false
        program = o["program"] as? String
        signedIn = o["signed_in"] as? Bool
        account = o["account"] as? String
        key = o["key"] as? Bool
        model = o["model"] as? String ?? ""
        detail = o["detail"] as? String ?? ""
    }
}

enum SummaryTool {
    /// The program and its first arguments. A check may name a stand-in (BMEET_SUMMARIZE, honoured
    /// only while a check runs: those need folders of their own), which runs instead of BMeet's Python.
    static func command() -> (URL, [String]) {
        if Checks.active, let stand = Paths.env["BMEET_SUMMARIZE"], !stand.isEmpty { return (URL(fileURLWithPath: stand), []) }
        return (Paths.python, ["-I", Paths.summarize.path])
    }

    /// Runs bmeet-summarize with `args` (and `stdin` on its standard input): exit status, stdout, stderr.
    static func runSync(_ args: [String], stdin: String? = nil) -> (Int32, String, String) {
        let (exe, first) = command()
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
    static func run(_ args: [String], stdin: String? = nil, done: @escaping (Int32, String, String) -> Void) {
        if SettingsWindow.offScreen {
            let (code, out, err) = runSync(args, stdin: stdin)
            done(code, out, err)
            return
        }
        DispatchQueue.global().async {
            let (code, out, err) = runSync(args, stdin: stdin)
            DispatchQueue.main.async { done(code, out, err) }
        }
    }

    /// Is `route` ready? (`test`: one tiny made-up prompt is sent, to see an answer come back.)
    static func check(route: String, test: Bool, done: @escaping (SummaryState) -> Void) {
        guard route != "off" else { return done(SummaryState()) }
        run(["--check", "--json", "--localized", "--route", route] + (test ? ["--test"] : [])) { code, out, _ in
            if code == 0, let state = SummaryState(json: Data(out.utf8)) { return done(state) }
            var failed = SummaryState(route: route)
            failed.failed = true
            failed.detail = L("BMeet could not run its summary tool: run the installer again")
            done(failed)
        }
    }

    /// Saves the key of an API route (`done`: nil, or why not, in the interface language: the tool is
    /// asked for it in English, so a plain line of its own is shown for the common cases).
    static func setKey(route: String, key: String, done: @escaping (String?) -> Void) {
        run(["--set-key", route, "--localized"], stdin: key + "\n") { code, _, err in
            done(code == 0 ? nil : (err.split(separator: "\n").first.map(String.init)?.replacingOccurrences(of: "bmeet-summarize: ", with: "")
                                    ?? L("The key could not be saved")))
        }
    }

    static func removeKey(route: String, done: @escaping (String?) -> Void) {
        run(["--remove-key", route, "--localized"]) { code, _, err in
            done(code == 0 ? nil : (err.split(separator: "\n").first.map(String.init)?.replacingOccurrences(of: "bmeet-summarize: ", with: "")
                                    ?? L("The key could not be removed")))
        }
    }
}
