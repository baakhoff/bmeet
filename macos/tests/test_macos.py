#!/usr/bin/env python3
"""Tests of BMeet's macOS parts, without models, permissions or BMeet.app (macOS only, but for
the meeting runner with a stand-in recorder, which runs on Linux too).

Run: ~/.local/share/bmeet/venv/bin/python -I macos/tests/test_macos.py -v
(numpy is needed; bmeet-record is used from macos/.build/release or the install, and its tests
skip without it: swift build -c release --package-path macos)

- npu-transcribe's Whisper on the Neural Engine (WhisperANE): the bmeet-whisper protocol, with a
  stand-in server on a socket of a private runtime folder.
- bmeet-record meeting: two files played instead of the devices (BMEET_RECORD_MIC_FILE /
  BMEET_RECORD_SYSTEM_FILE), following the state file through a pause: parts, start times,
  finished WAV headers, the pointer file; a device clock that runs fast; its runtime folder.
- bmeet-meeting start / pause / resume / stop: with that recorder, a stand-in for npu-transcribe
  and no RAM disk: the units, the state, the index, the Markdown copy, the speaker pass, cleanup.
- bmeet-meeting with a stand-in recorder too: what goes wrong (a recorder that dies, a live
  transcript that fails, no access to the Meetings folder, a speaker pass ending while the next
  meeting stops), and its units.
- bmeetmac's runtime folder.
- bmeet-whisper itself (built, no models): its runtime folder, and it removes only its own socket
  and pid file when it ends.
- bmeet-ctl's commands to BMeet.app, with a stand-in for its control socket; its update check
  (BMeet for macOS's own releases) and the Update button's Terminal window.
- fetch-models (any system): a download that is cut off goes on from its .part, with a stand-in
  for curl.
- prepare-coreml (any system with numpy): a compute plan that macOS cannot make (14.2, 14.3) is
  only reported.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import math
import os
import re
import shutil
import signal
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
MACOS = HERE.parent
REPO = MACOS.parent
PY = sys.executable


def load(path: Path, name: str):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    loader.exec_module(mod)
    return mod


def recorder() -> Path | None:
    for p in (MACOS / ".build/release/bmeet-record", Path.home() / ".local/share/bmeet/bin/bmeet-record"):
        if os.access(p, os.X_OK):
            return p
    return None


def tone_wav(path: Path, seconds: float, freq: float = 440.0, rate: int = 16000) -> None:
    import numpy as np
    t = np.arange(int(seconds * rate)) / rate
    data = (0.3 * np.sin(2 * np.pi * freq * t) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data.tobytes())


def track(sound: bytes = b"", rate: int = 16000) -> bytes:
    """A track's file while bmeet-record writes it: its header (the sizes are not final), and `sound`."""
    return (b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + b"WAVEfmt "
            + struct.pack("<IHHIIHH", 16, 1, 1, rate, 2 * rate, 2, 16) + b"data"
            + struct.pack("<I", 0xFFFFFFFF - 36) + sound)


def wav_info(path: Path) -> tuple[int, int, int]:
    """(RIFF size, data size, real data bytes) of a WAV file."""
    data = path.read_bytes()
    riff = struct.unpack("<I", data[4:8])[0]
    pos = data.index(b"data")
    size = struct.unpack("<I", data[pos + 4:pos + 8])[0]
    return riff, size, len(data) - pos - 8


def set_state(path: Path, state: str) -> None:
    """The meeting state, written as bmeet-meeting writes it: a new file put in place. (Written
    over in place, the recorder can read it empty between the two steps: "idle", it ends.)"""
    tmp = path.with_name(path.name + ".new")
    tmp.write_text(state + "\n")
    tmp.replace(path)


def wait_until(check, timeout: float = 10.0) -> bool:
    """check() turns true within timeout (a file it reads that is not there yet: not yet)."""
    end = time.monotonic() + timeout
    while True:
        try:
            if check():
                return True
        except (OSError, ValueError, struct.error):
            pass
        if time.monotonic() > end:
            return False
        time.sleep(0.05)


def wav_ended(path: Path) -> bool:
    """The recorder finished the WAV's header (while it records, the sizes are open)."""
    riff, size, real = wav_info(path)
    return size == real


class StandIn(threading.Thread):
    """A Unix socket server answering each JSON line with answer(request, payload)."""

    def __init__(self, path: Path, answer) -> None:
        super().__init__(daemon=True)
        self.path, self.answer, self.requests = path, answer, []
        path.parent.mkdir(parents=True, exist_ok=True)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(path))
        self.sock.listen(8)

    def run(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                f = conn.makefile("rb")
                req = json.loads(f.readline())
                payload = f.read(req.get("samples", 0) * 4) if req.get("samples") else b""
                self.requests.append(req)
                conn.sendall(json.dumps(self.answer(req, payload)).encode() + b"\n")

    def close(self) -> None:
        self.sock.close()


@unittest.skipUnless(sys.platform == "darwin", "macOS only")
class WhisperProtocol(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bm-"))   # (short: sockets have a 104-byte path limit)
        os.environ["BMEET_RUNTIME_ROOT"] = str(self.tmp)
        self.nt = load(REPO / "transcribe/npu-transcribe", "npu_transcribe_mac_test")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)
        for k in ("BMEET_RUNTIME_ROOT", "XDG_RUNTIME_DIR"):
            os.environ.pop(k, None)

    def test_generate_shapes_like_whisper_pipeline(self) -> None:
        import numpy as np
        def answer(req, payload):
            if req["op"] == "load":
                return {"ok": True, "device": "ANE"}
            self.assertEqual(len(payload), 16000 * 4)
            return {"ok": True, "language": req.get("language") or "ru", "text": " Привет мир.", "device": "ANE",
                    "segments": [{"start": 0.1, "end": 0.9, "text": " Привет мир.",
                                  "words": [{"word": " Привет", "start": 0.1, "end": 0.5},
                                            {"word": " мир.", "start": 0.5, "end": 0.9}]}]}
        server = StandIn(self.tmp / "bmeet/whisper.sock", answer)
        server.start()
        try:
            w = self.nt.WhisperANE(self.nt.MODELS["turbo"], ["ANE", "CPU"], word_timestamps=True, priority=2)
            self.assertEqual(w.device, "ANE")
            r = w.generate(np.zeros(16000, np.float32), language="<|ru|>", task="transcribe",
                           return_timestamps=True, word_timestamps=True)
            self.assertEqual(r.texts, ["Привет мир."])
            self.assertEqual(r.language, "<|ru|>")
            self.assertEqual([(c.text, c.start_ts, c.end_ts) for c in r.chunks], [(" Привет мир.", 0.1, 0.9)])
            self.assertEqual([w_.word for w_ in r.words], [" Привет", " мир."])
            req = server.requests[-1]
            self.assertEqual((req["op"], req["model"], req["language"], req["words"], req["priority"], req["compute"]),
                             ("transcribe", "turbo", "ru", True, 2, "ane"))
            # the block-level code takes it as it takes OpenVINO's answer
            segs, dropped, heard = self.nt.whisper_block(w, 10.0, (np.ones(16000) * 0.1).astype(np.float32), {})
            self.assertEqual(heard, "ru")
            self.assertEqual(segs[0].words[0].start, 10.1)
        finally:
            server.close()

    def test_failed_block_is_skipped(self) -> None:
        import numpy as np
        server = StandIn(self.tmp / "bmeet/whisper.sock", lambda req, _: {"ok": True, "device": "ANE"} if req["op"] == "load"
                         else {"ok": False, "error": "decoder failed"})
        server.start()
        try:
            w = self.nt.WhisperANE(self.nt.MODELS["turbo"], ["ANE", "CPU"])
            self.assertIsNone(w.generate(np.zeros(1600, np.float32)))
            self.assertEqual(sum(r["op"] == "transcribe" for r in server.requests), 2)   # (one retry)
        finally:
            server.close()

    def test_detect_among_asks_for_the_candidates_and_reads_the_probabilities(self) -> None:
        import numpy as np
        def answer(req, payload):
            if req["op"] == "load":
                return {"ok": True, "device": "ANE"}
            if req.get("languages") == ["en", "xx"]:
                return {"ok": False, "error": "unknown language xx"}
            return {"ok": True, "language": "ru", "probabilities": {"en": 0.1, "ru": 0.9}, "device": "ANE"}
        server = StandIn(self.tmp / "bmeet/whisper.sock", answer)
        server.start()
        try:
            w = self.nt.WhisperANE(self.nt.MODELS["turbo"], ["ANE", "CPU"], priority=2)
            got = w.detect_among(np.zeros(32000, np.float32), ["en", "ru"])
            self.assertEqual(got, {"language": "ru", "probabilities": {"en": 0.1, "ru": 0.9}})
            req = server.requests[-1]
            self.assertEqual((req["op"], req["languages"], req["samples"], req["priority"]), ("detect", ["en", "ru"], 32000, 2))
            self.assertIsNone(w.detect_among(np.zeros(1600, np.float32), ["en", "xx"]))   # (an error: not sure, no exception)
            # (the detection of meetings and files has no candidates, as before)
            w.detect(np.zeros(1600, np.float32))
            self.assertNotIn("languages", server.requests[-1])
        finally:
            server.close()

    def test_devices(self) -> None:
        self.assertEqual(self.nt.pick_devices("NPU"), ["ANE", "CPU"])
        self.assertEqual(self.nt.pick_devices("CPU"), ["CPU"])


@unittest.skipUnless(sys.platform == "darwin" and recorder(), "macOS with bmeet-record built")
class Recorder(unittest.TestCase):
    def test_meeting_parts_follow_the_state(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="bm-"))
        try:
            tone_wav(tmp / "mic.wav", 20, 440)
            tone_wav(tmp / "remote.wav", 20, 660)
            state, pointer, folder = tmp / "state", tmp / "recording", tmp / "rec"
            state.write_text("recording\n")
            folder.mkdir()   # (bmeet-meeting makes it)
            env = dict(os.environ, BMEET_RECORD_MIC_FILE=str(tmp / "mic.wav"),
                       BMEET_RECORD_SYSTEM_FILE=str(tmp / "remote.wav"))
            p = subprocess.Popen([str(recorder()), "meeting", str(folder), "--state", str(state), "--pointer", str(pointer)],
                                 env=env, stderr=subprocess.PIPE, text=True)
            time.sleep(2.0)
            # (CI's Macs can be slow: each step waits for the recorder, not a set time)
            self.assertTrue(wait_until(pointer.exists), "no pointer file")
            self.assertEqual(pointer.read_text().strip(), str(folder))
            # while it records, the WAV is readable (open sizes) and growing
            self.assertTrue(wait_until(lambda: wav_info(folder / "part-1-mic.wav")[2] > 16000), "part 1 not growing")
            self.assertFalse(wav_ended(folder / "part-1-mic.wav"))
            set_state(state, "paused")
            self.assertTrue(wait_until(lambda: wav_ended(folder / "part-1-remote.wav")), "part 1 did not end")
            time.sleep(0.5)
            set_state(state, "recording")
            self.assertTrue(wait_until((folder / "part-2.start").exists), "part 2 did not start")
            time.sleep(1.5)
            set_state(state, "idle")
            self.assertEqual(p.wait(timeout=10), 0, p.stderr.read())
            self.assertFalse(pointer.exists())
            for part, least in ((1, 1.5), (2, 1.0)):
                start = float((folder / f"part-{part}.start").read_text())
                self.assertLess(abs(time.time() - start), 30)
                for track in ("mic", "remote"):
                    riff, size, real = wav_info(folder / f"part-{part}-{track}.wav")
                    self.assertEqual(size, real)                 # the header was finished
                    self.assertEqual(riff, real + 36)
                    self.assertGreater(real / 32000, least, (part, track))
                    with wave.open(str(folder / f"part-{part}-{track}.wav")) as w:
                        self.assertEqual((w.getframerate(), w.getnchannels(), w.getsampwidth()), (16000, 1, 2))
            # both tracks of a part start together
            a, b = (wav_info(folder / f"part-1-{t}.wav")[2] for t in ("mic", "remote"))
            self.assertLess(abs(a - b) / 32000, 0.3)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_a_fast_device_clock_does_not_drift_ahead(self) -> None:
        # The system audio from a device whose clock runs 25% fast (more samples than their host
        # times allow): its track is cut back to its time, so it stays as long as the microphone's.
        tmp = Path(tempfile.mkdtemp(prefix="bm-"))
        try:
            tone_wav(tmp / "mic.wav", 20, 440)
            tone_wav(tmp / "remote.wav", 20, 660)
            state, folder = tmp / "state", tmp / "rec"
            state.write_text("recording\n")
            folder.mkdir()
            env = dict(os.environ, BMEET_RECORD_MIC_FILE=str(tmp / "mic.wav"),
                       BMEET_RECORD_SYSTEM_FILE=str(tmp / "remote.wav"), BMEET_RECORD_SYSTEM_CLOCK="1.25")
            p = subprocess.Popen([str(recorder()), "meeting", str(folder), "--state", str(state),
                                  "--pointer", str(tmp / "recording")], env=env, stderr=subprocess.PIPE, text=True)
            time.sleep(4.0)
            set_state(state, "idle")
            self.assertEqual(p.wait(timeout=10), 0, p.stderr.read())
            mic, remote = (wav_info(folder / f"part-1-{t}.wav")[2] / 32000 for t in ("mic", "remote"))
            self.assertGreater(mic, 3)
            self.assertLess(abs(remote - mic), 0.3, (mic, remote))      # (not cut: 1 s longer)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_the_runtime_folder_of_bmeetmac(self) -> None:
        # Without --state and --pointer: BMeet's runtime folder as bmeetmac sees it
        # ($BMEET_RUNTIME_ROOT/bmeet here), not the XDG_RUNTIME_DIR a shell exports.
        tmp = Path(tempfile.mkdtemp(prefix="bm-"))
        p = None
        try:
            tone_wav(tmp / "mic.wav", 5)
            run = tmp / "run/bmeet"
            run.mkdir(parents=True)
            (run / "meeting_state").write_text("recording\n")
            (tmp / "rec").mkdir()
            env = {k: v for k, v in os.environ.items() if k not in ("BMEET_STATE_FILE", "BMEET_RECORDING_FILE")}
            env.update(BMEET_RUNTIME_ROOT=str(tmp / "run"), XDG_RUNTIME_DIR=str(tmp / "shell"),
                       BMEET_RECORD_MIC_FILE=str(tmp / "mic.wav"))
            p = subprocess.Popen([str(recorder()), "meeting", str(tmp / "rec"), "--mic-only"], env=env,
                                 stderr=subprocess.PIPE, text=True)
            deadline = time.time() + 5
            while not (run / "recording").exists() and time.time() < deadline:
                time.sleep(0.1)
            self.assertEqual((run / "recording").read_text().strip(), str(tmp / "rec"))
            (run / "meeting_state").write_text("idle\n")
            self.assertEqual(p.wait(timeout=10), 0, p.stderr.read())
            self.assertFalse((run / "recording").exists())
            self.assertFalse((tmp / "shell").exists())
        finally:
            if p and p.poll() is None:
                p.kill()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_a_missing_folder_is_not_made(self) -> None:
        # bmeet-meeting makes the folder on its RAM disk: one that is gone (the RAM disk was
        # detached) is not made again, on the Mac's disk
        tmp = Path(tempfile.mkdtemp(prefix="bm-"))
        try:
            tone_wav(tmp / "mic.wav", 5)
            state, pointer, folder = tmp / "state", tmp / "recording", tmp / "ram/rec"
            state.write_text("recording\n")
            env = dict(os.environ, BMEET_RECORD_MIC_FILE=str(tmp / "mic.wav"))
            r = subprocess.run([str(recorder()), "meeting", str(folder), "--mic-only", "--state", str(state),
                                "--pointer", str(pointer)], env=env, capture_output=True, text=True, timeout=20)
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("is missing", r.stderr)
            self.assertFalse((tmp / "ram").exists())
            self.assertFalse(pointer.exists())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_each_track_says_whether_it_started(self) -> None:
        # A microphone that does not start (here a file that cannot be opened: the same catch)
        # still makes a silent track, so the recorder says it in part-N.tracks
        tmp = Path(tempfile.mkdtemp(prefix="bm-"))
        try:
            tone_wav(tmp / "remote.wav", 10, 660)
            for mic, args, want in ((tmp / "missing.wav", [], ["mic failed: ", "remote started"]),
                                    (tmp / "remote.wav", ["--mic-only"], ["mic started"])):
                with self.subTest(mic=mic.name, args=args):
                    state, folder = tmp / "state", tmp / f"rec-{mic.stem}"
                    state.write_text("recording\n")
                    folder.mkdir()
                    env = dict(os.environ, BMEET_RECORD_MIC_FILE=str(mic), BMEET_RECORD_SYSTEM_FILE=str(tmp / "remote.wav"))
                    p = subprocess.Popen([str(recorder()), "meeting", str(folder), *args, "--state", str(state),
                                          "--pointer", str(tmp / "recording")], env=env, stderr=subprocess.PIPE, text=True)
                    try:
                        self.assertTrue(wait_until((folder / "part-1.tracks").exists), "no part-1.tracks")
                    finally:
                        set_state(state, "idle")
                        self.assertEqual(p.wait(timeout=10), 0, p.stderr.read())
                    lines = (folder / "part-1.tracks").read_text().splitlines()
                    self.assertEqual(len(lines), len(want), lines)
                    for line, start in zip(lines, want):
                        self.assertTrue(line.startswith(start), lines)
                    self.assertTrue((folder / "part-1-mic.wav").exists())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_raw_microphone_to_stdout(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="bm-"))
        try:
            tone_wav(tmp / "mic.wav", 5)
            env = dict(os.environ, BMEET_RECORD_MIC_FILE=str(tmp / "mic.wav"), BMEET_RECORD_SPEED="10")
            p = subprocess.Popen([str(recorder()), "raw"], env=env, stdout=subprocess.PIPE)
            time.sleep(1.5)
            p.terminate()
            out = p.stdout.read()
            p.wait(timeout=5)
            self.assertGreater(len(out), 4 * 32000)   # ~5 s of 16 kHz 16-bit at 10x
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


FAKE_TRANSCRIBE = r'''
import hashlib, json, os, signal, sys, time
from pathlib import Path
args = sys.argv[1:]


def say_done(name, text, **what):
    # what npu-transcribe leaves in the recording once the file `text` is written: what it wrote, by its
    # hash, whether that is all of the recording (FAKE_LIVE_PARTIAL, FAKE_PASS_PARTIAL: it is not), and
    # how much sound of each track it was made from
    what["sha256"] = hashlib.sha256(text.read_bytes()).hexdigest()
    what["audio"] = {f.name: max(0, f.stat().st_size - 44) for f in folder.glob("part-*.wav")}
    (folder / name).write_text(json.dumps(what))


if "--live" in args:
    folder = Path(args[args.index("--live") + 1])
    if os.environ.get("FAKE_LIVE_BROKEN"):   # (ffmpeg or the model missing: it ends at once)
        (Path(os.environ["XDG_RUNTIME_DIR"]).parent / f"live-{folder.name}.ready").touch()
        sys.exit("npu-transcribe: ffmpeg not found in PATH")
    pointer = Path(os.environ["XDG_RUNTIME_DIR"]) / "bmeet/recording"
    # FAKE_LIVE_HOLD=FILE: it says in FILE.following that it follows the recording, and ends only
    # once FILE exists
    hold = os.environ.get("FAKE_LIVE_HOLD")
    seen = False
    deadline = time.monotonic() + 10
    while True:
        try:
            ours = Path(pointer.read_text().strip()) == folder
        except OSError:
            ours = False
        if ours and not seen:   # (live-NAME.ready next to the runtime folder: a test may stop it now)
            (Path(os.environ["XDG_RUNTIME_DIR"]).parent / f"live-{folder.name}.ready").touch()
            if hold:
                Path(hold + ".following").touch()
        seen |= ours
        if not ours:
            if seen or pointer.with_name("meeting_state").read_text().strip() == "idle":
                break
            if not folder.is_dir() or time.monotonic() >= deadline:
                sys.exit("the recorder's pointer never named this recording")
        time.sleep(0.05)
    if os.environ.get("FAKE_LIVE_NONE"):   # (nothing was said)
        (folder / "live.done").touch()
        sys.exit(0)
    if os.environ.get("FAKE_LIVE_PLACEHOLDER"):   # (no words heard: its heading and a placeholder)
        (folder / "live.md").write_text("# Live\n\n## Meeting Info\n\n- **Speakers:** You\n\n"
                                        "## Transcript\n\n*(no speech detected)*\n")
        say_done("live.done", folder / "live.md", complete=True)
        sys.exit(0)
    (folder / "live.md").write_text("# Live\n\n## Meeting Info\n\n- **Speakers:** You\n"
                                    "- **Transcribed:** as people talked (live), fake\n\n"
                                    "## Transcript\n\n### You\n\nhello\n")
    while hold and not Path(hold).exists():
        time.sleep(0.05)
    if os.environ.get("FAKE_LIVE_FAIL"):   # (an error: no live.done)
        sys.exit(1)
    say_done("live.done", folder / "live.md", complete=not os.environ.get("FAKE_LIVE_PARTIAL"))
elif "--meeting" in args:
    folder = Path(args[args.index("--meeting") + 1])
    out = Path(args[args.index("--output") + 1])
    assert (folder / "speaker-pass").exists()
    if os.environ.get("FAKE_PASS_KILLED"):   # (ended without a word, as a crash ends it)
        os.kill(os.getpid(), signal.SIGKILL)
    if os.environ.get("FAKE_PASS_NOTHING"):  # (status 0, and no transcript written)
        sys.exit(0)
    if os.environ.get("FAKE_PASS_EARLY"):    # (before its meeting code: no word but this line)
        sys.exit("npu-transcribe: ffmpeg not found in PATH")
    if os.environ.get("FAKE_PASS_FAIL"):     # (an error npu-transcribe reports itself)
        print("npu-transcribe: ERROR: no voices found", file=sys.stderr, flush=True)
        if "--notify" in args:
            with open(os.environ["BMEET_NOTIFY_LOG"], "a") as f:
                f.write(json.dumps({"title": "Meeting speakers failed", "ok": False,
                                    "body": f"The transcript without speakers stays in {out}"}) + "\n")
        sys.exit(1)
    if hold := os.environ.get("FAKE_PASS_HOLD"):
        before = out.stat().st_mtime_ns if out.exists() else None
        Path(hold + ".ready").touch()
        deadline = time.monotonic() + 15
        while not Path(hold).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        if not Path(hold).exists():
            sys.exit("test did not release the speaker pass")
        if out.exists() and out.stat().st_mtime_ns != before:
            out = out.with_name(out.stem + "-speakers.md")
    # As npu-transcribe on a Mac: a result that is not whole replaces nothing, and none goes over a
    # file next to an edited transcript. It stays in the recording then, and no success is notified
    whole = not os.environ.get("FAKE_PASS_PARTIAL")
    aside = not whole or out.name.endswith("-speakers.md") and out.exists()
    if aside:
        out = folder / Path(args[args.index("--output") + 1]).name
    body = "*(no speech detected)*\n" if os.environ.get("FAKE_PASS_SILENT") else "### Person 1\n\n*[00:00]* hi\n"
    out.write_text("# Speakers\n\n## Transcript\n\n" + body)
    if os.environ.get("FAKE_PASS_NO_PROOF"):   # (an npu-transcribe that leaves no speaker-done)
        print(out, flush=True)
        sys.exit(0)
    say_done("speaker-done", out, file=out.name if aside else str(out), complete=whole)
    if "--notify" in args and not aside:
        with open(os.environ["BMEET_NOTIFY_LOG"], "a") as f:
            f.write(json.dumps({"title": "Meeting speakers identified", "ok": True, "body": str(out)}) + "\n")
    if os.environ.get("FAKE_PASS_REPLACED"):   # (another program saves its own file there right after)
        out.with_suffix(".other").write_text("# Speakers\n\n## Transcript\n\n### You\n\nother words\n")
        out.with_suffix(".other").replace(out)
    print(out, flush=True)
'''


def mac_runtime_root() -> str | None:
    """The temp folder whose bmeet/ holds the running BMeet.app's sockets (getconf DARWIN_USER_TEMP_DIR)."""
    try:
        return os.confstr(65537).rstrip("/") or None   # (_CS_DARWIN_USER_TEMP_DIR)
    except (ValueError, OSError):
        return None


def sealed(env: dict, notes: Path) -> dict:
    """`env` for what a meeting test starts, kept off this Mac's BMeet: a runtime folder of the
    test's own (checked: not the real one), and notifications into the file `notes`
    (BMEET_NOTIFY_LOG: bmeetmac.notify then neither asks BMeet.app nor runs osascript, which would
    put them on the screen)."""
    root, real = env.get("BMEET_RUNTIME_ROOT", ""), mac_runtime_root()
    if not root or (real and os.path.realpath(root) == os.path.realpath(real)):
        raise RuntimeError(f"refusing to run: BMEET_RUNTIME_ROOT={root!r} is not a test's own")
    return dict(env, BMEET_NOTIFY_LOG=str(notes))


def notes_in(path: Path) -> list[tuple[str, bool]]:
    """(title, ok) of the notifications a test's processes posted (BMEET_NOTIFY_LOG)."""
    try:
        return [(n["title"], n["ok"]) for n in map(json.loads, path.read_text().splitlines())]
    except OSError:
        return []


def no_apps_opened(test: unittest.TestCase) -> None:
    """For the rest of `test`, nothing in this process can run `open` or `osascript` (bmeet-ctl
    opens BMeet.app when its control socket does not answer): it fails the test instead."""
    from unittest import mock
    real = subprocess.Popen

    def popen(args, *more, **kwargs):
        argv = [args] if isinstance(args, (str, bytes)) else list(args)
        if argv and os.path.basename(str(argv[0])) in ("open", "osascript"):
            raise AssertionError(f"a test would have run {argv}")
        return real(args, *more, **kwargs)
    guard = mock.patch.object(subprocess, "Popen", popen)
    guard.start()
    test.addCleanup(guard.stop)


def end_process(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=5)


def finish_test_meeting(tmp: Path) -> None:
    """End what this fixture started even when an assertion interrupted it before Stop.
    Tests still assert the normal Stop path; teardown only releases or reaps their own helpers."""
    run = tmp / "run/bmeet"
    if not run.is_dir():
        return
    set_state(run / "meeting_state", "idle")
    for ready in tmp.glob("*.following"):
        ready.with_suffix("").touch()
    for ready in tmp.glob("*.ready"):
        ready.with_suffix("").touch()
    units = run / "units"
    if wait_until(lambda: not list(units.glob("*.pid")), timeout=6):
        return
    runner = str(MACOS / "bmeet-meeting")
    for file in units.glob("*.pid"):
        try:
            pid = int(file.read_text())
        except (OSError, ValueError):
            continue
        ps = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=5)
        if f" {runner} run-unit {file.stem} " in ps.stdout:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(pid, signal.SIGKILL)
            if not wait_until(lambda: not alive(pid), timeout=5):
                raise AssertionError(f"unit {file.stem} ({pid}) did not end")


@unittest.skipUnless(sys.platform == "darwin" and recorder(), "macOS with bmeet-record built")
class MeetingRunner(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bm-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(finish_test_meeting, self.tmp)
        tone_wav(self.tmp / "mic.wav", 30)
        (self.tmp / "fake-transcribe").write_text(FAKE_TRANSCRIBE)
        (self.tmp / "config/bmeet").mkdir(parents=True)
        (self.tmp / "config/bmeet/speakers").write_text("on\n")
        (self.tmp / "config/bmeet/interface-language").write_text("en\n")
        self.env = dict(os.environ, BMEET_RUNTIME_ROOT=str(self.tmp / "run"), XDG_RUNTIME_DIR=str(self.tmp / "run"),
                        XDG_CONFIG_HOME=str(self.tmp / "config"),
                        BMEET_MEETING_DB=str(self.tmp / "index.db"), VOXTYPE_MEETING_DIR=str(self.tmp / "Meetings"),
                        BMEET_NO_RAMDISK="1", BMEET_RECORD=str(recorder()), BMEET_WHISPER="/usr/bin/true",
                        BMEET_RECORD_MIC_FILE=str(self.tmp / "mic.wav"), BMEET_RECORD_SYSTEM_FILE=str(self.tmp / "mic.wav"),
                        BMEET_TRANSCRIBE=str(self.tmp / "fake-transcribe"))
        self.env.pop("BMEET_RUN_DIR", None)
        self.env.update(HOME=str(self.tmp / "home"), XDG_DATA_HOME=str(self.tmp / "data"),
                        XDG_CACHE_HOME=str(self.tmp / "cache"))
        self.env = sealed(self.env, self.tmp / "notes.jsonl")

    def cmd(self, *args: str) -> list[str]:
        return [PY, "-I", str(MACOS / "bmeet-meeting"), *args]

    def run_cmd(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(self.cmd(*args), env=self.env, capture_output=True, text=True, timeout=120)

    def test_a_meeting(self) -> None:
        run = self.tmp / "run/bmeet"
        r = self.run_cmd("start")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((run / "meeting_state").read_text().strip(), "recording")
        name = (run / "meeting-toggle.started").read_text().strip()
        folder = run / "meeting-audio" / name
        self.assertTrue((folder / "meeting.json").exists())
        time.sleep(1.5)
        self.assertTrue((folder / "part-1-mic.wav").exists())
        self.assertEqual(self.run_cmd("pause").returncode, 0)
        self.assertEqual((run / "meeting_state").read_text().strip(), "paused")
        time.sleep(0.6)
        self.assertEqual(self.run_cmd("resume").returncode, 0)
        time.sleep(1.2)
        self.assertTrue((folder / "part-2-mic.wav").exists())
        r = self.run_cmd("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        md = Path(r.stdout.strip())
        self.assertTrue(md.name.endswith("-meeting.md"), r.stdout)
        self.assertEqual((run / "meeting_state").read_text().strip(), "idle")
        # the speaker pass replaces the live copy, then the recording is gone
        deadline = time.time() + 20
        while time.time() < deadline and (folder.exists() or "Speakers" not in md.read_text()):
            time.sleep(0.2)
        self.assertIn("Person 1", md.read_text())
        self.assertFalse(folder.exists())
        con = sqlite3.connect(self.tmp / "index.db")
        rows = con.execute("SELECT title, status, ended_at IS NOT NULL, md_path FROM meetings").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1:], ("completed", 1, str(md)))
        # export and delete, as the app calls them
        r = self.run_cmd("list")
        mid = json.loads(r.stdout)[0]["id"]
        r = self.run_cmd("export", "--format", "markdown", "--", mid)
        self.assertIn("Person 1", r.stdout)
        self.assertEqual(self.run_cmd("delete", "--force", "--", mid).returncode, 0)
        self.assertEqual(json.loads(self.run_cmd("list").stdout), [])
        self.assertTrue(md.exists())          # (the Markdown copy stays: the app trashes it if asked)

    def test_titles_stay_apart(self) -> None:
        for _ in range(2):
            self.assertEqual(self.run_cmd("start").returncode, 0)
            time.sleep(0.5)
            self.assertEqual(self.run_cmd("stop").returncode, 0)
        titles = [m["title"] for m in json.loads(self.run_cmd("list").stdout)]
        self.assertEqual(len(set(titles)), 2, titles)

    def test_a_microphone_that_does_not_start(self) -> None:
        # bmeet-record's own word for it (part-1.tracks): a microphone file that cannot be opened
        # takes the same way as a microphone that fails to start
        (self.tmp / "config/bmeet/interface-language").write_text("en\n")
        self.env["BMEET_RECORD_MIC_FILE"] = str(self.tmp / "missing.wav")
        run = self.tmp / "run/bmeet"
        r = self.run_cmd("start", "--in-person")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual((run / "meeting_state").read_text().strip(), "idle")
        self.assertFalse((run / "meeting-toggle.started").exists())
        self.assertEqual(list((run / "meeting-audio").iterdir()), [])
        r = self.run_cmd("start")          # (online: the system audio still records)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((run / "meeting_state").read_text().strip(), "recording")
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        titles = [json.loads(line)["title"] for line in (self.tmp / "notes.jsonl").read_text().splitlines()]
        self.assertEqual(titles[:2], ["Meeting NOT started", "Meeting started: your microphone is not recording"])


FAKE_RECORD = r'''
# bmeet-record meeting DIR [--mic-only] [--state FILE] [--pointer FILE] without devices: a part per
# stretch of "recording". FAKE_RECORD_DIE_AFTER=SECONDS: it dies then (and leaves its pointer).
# FAKE_RECORD_LATE: 75 ms of the last part reach its file only once the live transcript has ended.
import os, signal, struct, sys, time
from pathlib import Path
args = sys.argv[1:]
run = Path(os.environ["XDG_RUNTIME_DIR"]) / "bmeet"
folder = Path(args[1])
state = Path(args[args.index("--state") + 1]) if "--state" in args else run / "meeting_state"
pointer = Path(args[args.index("--pointer") + 1]) if "--pointer" in args else run / "recording"


def first(path):
    try:
        return path.read_text().split("\n")[0].strip()
    except OSError:
        return "idle"


folder.mkdir(parents=True, exist_ok=True)
pointer.write_text(f"{folder}\n")
stop = []
for sig in (signal.SIGINT, signal.SIGTERM):
    signal.signal(sig, lambda *_: stop.append(sig))
t0, part, recording = time.monotonic(), 0, False
die = float(os.environ.get("FAKE_RECORD_DIE_AFTER") or 0)
while not stop and first(state) in ("recording", "paused"):
    if first(state) == "recording" and not recording:
        part += 1
        (folder / f"part-{part}-mic.wav").write_bytes(
            b"RIFF" + bytes(4) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16) + b"data"
            + bytes(4 + 32000))
        # FAKE_MIC_FAIL=WHY: the microphone does not start (it records silence); FAKE_MIC_FAIL_FROM=N:
        # from part N on (after a resume); FAKE_REMOTE_FAIL=WHY: the other side does not start
        gone = os.environ.get("FAKE_MIC_FAIL") or (part >= int(os.environ.get("FAKE_MIC_FAIL_FROM") or 1e9) and "gone")
        mic = f"mic failed: {gone}" if gone else "mic started"
        remote = f"remote failed: {os.environ['FAKE_REMOTE_FAIL']}" if os.environ.get("FAKE_REMOTE_FAIL") \
            else "remote started"
        tracks = mic + ("\n" if "--mic-only" in args else f"\n{remote}\n")
        if not os.environ.get("FAKE_NO_TRACKS"):   # (a bmeet-record older than part-N.tracks says nothing)
            (folder / f".part-{part}.tracks").write_text(tracks)
            (folder / f".part-{part}.tracks").replace(folder / f"part-{part}.tracks")
    if recording and first(state) == "paused":   # (paused-NAME-N next to the runtime folder: part N ended)
        (Path(os.environ["XDG_RUNTIME_DIR"]).parent / f"paused-{folder.name}-{part}").touch()
    recording = first(state) == "recording"
    if die and time.monotonic() - t0 > die:
        os._exit(1)
    time.sleep(0.1)
if first(pointer) == str(folder):
    pointer.unlink()
if os.environ.get("FAKE_RECORD_LATE"):
    deadline = time.monotonic() + 10
    while not (folder / "live.done").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    with open(folder / f"part-{part}-mic.wav", "ab") as f:
        f.write(b"\x00\x10" * 1200)
'''


class Cut(BaseException):
    """The process ends here (a kill, a logout): nothing in bmeet-meeting catches it."""


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def sound_of(folder: Path) -> dict[str, int]:
    """The bytes of samples in each track's file, as npu-transcribe's proof names them."""
    return {f.name: max(0, f.stat().st_size - 44) // 2 * 2 for f in folder.glob("part-*.wav")}


def prove_live(folder: Path, md: Path) -> None:
    """What the recorder, --live and a stop leave in a recording whose whole live transcript was saved
    in `md`."""
    live = (folder / "live.md").read_text()
    (folder / "recorder.done").write_text(json.dumps({"status": 0}))
    (folder / "live.done").write_text(json.dumps({"complete": True, "sha256": sha256(live), "audio": sound_of(folder)}))
    (folder / "live-copy").write_text(json.dumps({"file": str(md), "sha256": sha256(live), "written": True}))


def alive(pid: int) -> bool:
    """Is `pid` running (a zombie is not)?"""
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(stat) and not stat.startswith("Z")


class MeetingStandIns(unittest.TestCase):
    """bmeet-meeting with a stand-in recorder and npu-transcribe, and no RAM disk (on Linux too)."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bm-"))
        self.addCleanup(self.remove_fixture)
        self.addCleanup(finish_test_meeting, self.tmp)
        (self.tmp / "fake-transcribe").write_text(FAKE_TRANSCRIBE)
        rec = self.tmp / "fake-record"
        rec.write_text(f"#!{PY}\n" + FAKE_RECORD)
        rec.chmod(0o755)
        (self.tmp / "config/bmeet").mkdir(parents=True)
        (self.tmp / "config/bmeet/speakers").write_text("on\n")
        self.run_dir = self.tmp / "run/bmeet"
        # (XDG_RUNTIME_DIR too: on Linux bmeet-meeting would otherwise use the real one, BMeet's own)
        self.env = dict(os.environ, BMEET_RUNTIME_ROOT=str(self.tmp / "run"), XDG_RUNTIME_DIR=str(self.tmp / "run"),
                        HOME=str(self.tmp / "home"), XDG_CACHE_HOME=str(self.tmp / "cache"),
                        XDG_CONFIG_HOME=str(self.tmp / "config"), XDG_DATA_HOME=str(self.tmp / "data"),
                        BMEET_MEETING_DB=str(self.tmp / "index.db"), VOXTYPE_MEETING_DIR=str(self.tmp / "Meetings"),
                        BMEET_NO_RAMDISK="1", BMEET_RECORD=str(rec), BMEET_WHISPER="/usr/bin/true",
                        BMEET_TRANSCRIBE=str(self.tmp / "fake-transcribe"))
        for k in ("BMEET_RUN_DIR", "FAKE_LIVE_FAIL", "FAKE_LIVE_NONE", "FAKE_RECORD_DIE_AFTER", "FAKE_PASS_KILLED",
                  "FAKE_PASS_FAIL", "FAKE_LIVE_BROKEN", "FAKE_PASS_EARLY", "FAKE_MIC_FAIL", "FAKE_LIVE_HOLD",
                  "FAKE_LIVE_PLACEHOLDER", "FAKE_PASS_NOTHING", "FAKE_MIC_FAIL_FROM", "FAKE_REMOTE_FAIL",
                  "FAKE_NO_TRACKS", "BMEET_TRACKS_WAIT", "FAKE_LIVE_PARTIAL", "FAKE_PASS_PARTIAL", "FAKE_PASS_NO_PROOF",
                  "FAKE_PASS_REPLACED", "FAKE_RECORD_LATE", "BMEET_UNIT_STATUS"):
            self.env.pop(k, None)
        self.env = sealed(self.env, self.tmp / "notes.jsonl")
        # (the notifications below are checked in English, whatever this Mac's language is)
        (self.tmp / "config/bmeet").mkdir(parents=True, exist_ok=True)
        (self.tmp / "config/bmeet/interface-language").write_text("en\n")

    def remove_fixture(self) -> None:
        for name in ("locked", "spare"):
            if (self.tmp / name).exists():
                (self.tmp / name).chmod(0o700)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cmd(self, *args: str) -> list[str]:
        return [PY, "-I", str(MACOS / "bmeet-meeting"), *args]

    def run_cmd(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(self.cmd(*args), env=self.env, capture_output=True, text=True, timeout=120)

    def state(self) -> str:
        return (self.run_dir / "meeting_state").read_text().strip()

    def folder(self) -> Path:
        return self.run_dir / "meeting-audio" / (self.run_dir / "meeting-toggle.started").read_text().strip()

    def rows(self) -> list[tuple]:
        con = sqlite3.connect(self.tmp / "index.db")
        try:
            return con.execute("SELECT status, md_path FROM meetings ORDER BY started_at").fetchall()
        finally:
            con.close()

    def wait_for(self, check, timeout: float = 60.0) -> None:
        """Until `check()` holds (a condition a stand-in or a unit makes true, not a wait for time to
        pass); the limit only keeps a broken run from hanging."""
        deadline = time.monotonic() + timeout
        while not check():
            if time.monotonic() > deadline:
                self.fail(f"timed out waiting for {getattr(check, '__name__', check)}")
            time.sleep(0.1)

    def started(self, *args: str) -> Path:
        """Start a meeting: its recording folder, once the live transcript (a stand-in) follows it,
        or has ended (a broken one). A stop sent before would find it still looking for the
        recording."""
        r = self.run_cmd("start", *args)
        self.assertEqual(r.returncode, 0, r.stderr)
        folder = self.folder()
        self.wait_for(lambda: (self.tmp / f"live-{folder.name}.ready").exists())
        return folder

    def settled(self) -> None:
        """Until no unit runs any more (the speaker pass, its cleanup): nothing more is notified."""
        self.wait_for(lambda: not list((self.run_dir / "units").glob("*.pid")))

    def test_a_finished_pass_leaves_other_recordings(self) -> None:
        # a meeting being stopped: "idle" already, its own speaker pass not started yet
        folder = self.run_dir / "meeting-audio/2026-10-20_1147-2"
        folder.mkdir(parents=True)
        (folder / "part-1-mic.wav").write_bytes(bytes(44))
        (self.run_dir / "meeting-toggle.started").write_text(f"{folder.name}\n")
        (self.run_dir / "meeting_state").write_text("idle\n")
        # the meeting before it: its speaker pass has just ended
        r = self.run_cmd("wait-and-cleanup", "2026-10-20_1147")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((folder / "part-1-mic.wav").exists())
        self.assertEqual(self.run_cmd("cleanup").returncode, 0)
        self.assertTrue((folder / "part-1-mic.wav").exists())
        (self.run_dir / "meeting-toggle.started").unlink()
        self.assertEqual(self.run_cmd("cleanup").returncode, 0)
        self.assertFalse(folder.exists())          # (nothing owns it now)

    def test_unfinished_live_transcript_is_kept(self) -> None:
        (self.tmp / "config/bmeet/speakers").write_text("off\n")
        self.env["FAKE_LIVE_FAIL"] = "1"
        folder = self.started()
        r = self.run_cmd("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        md = Path(r.stdout.strip())
        text = md.read_text()
        self.assertIn("hello", text)
        self.assertLess(text.index("- **Incomplete:**"), text.index("## Transcript"))
        # (its words are not all of the meeting's: the audio has the rest)
        kept = self.tmp / f"{folder.name}-recording"
        self.assertFalse(folder.exists())
        self.assertTrue((kept / "part-1-mic.wav").exists())
        self.assertEqual(self.index_row(), ("failed", str(md), str(kept)))
        self.assertEqual(self.notes()[-1], ("Meeting recording kept", False))

    @unittest.skipIf(os.geteuid() == 0, "root writes anywhere")
    def test_meetings_folder_not_writable(self) -> None:
        locked = self.tmp / "locked"
        locked.mkdir()
        locked.chmod(0o500)
        self.env["VOXTYPE_MEETING_DIR"] = str(locked / "Meetings")
        folder = self.started()
        r = self.run_cmd("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        md = Path(r.stdout.strip())
        self.assertEqual(md.parent, self.tmp)      # (next to the index)
        self.assertFalse((self.run_dir / "meeting-toggle.started").exists())
        self.wait_for(lambda: not folder.exists() and "Person 1" in md.read_text())
        self.assertEqual(self.rows(), [("completed", str(md))])

    @unittest.skipIf(os.geteuid() == 0, "root writes anywhere")
    def test_no_live_text_and_no_meetings_folder(self) -> None:
        # Only the speaker pass writes the transcript, next to the index: the index names it too,
        # so export finds it (and the window and bmeet-ctl look in that folder on a Mac)
        locked = self.tmp / "locked"
        locked.mkdir()
        locked.chmod(0o500)
        self.env.update(VOXTYPE_MEETING_DIR=str(locked / "Meetings"), FAKE_LIVE_NONE="1")
        folder = self.started()
        r = self.run_cmd("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        md = Path(r.stdout.strip())
        self.assertEqual(md.parent, self.tmp)
        self.assertEqual(self.rows(), [("completed", str(md))])
        self.wait_for(lambda: not folder.exists() and md.exists() and "Person 1" in md.read_text())
        [mid] = [m["id"] for m in json.loads(self.run_cmd("list").stdout)]
        r = self.run_cmd("export", "--", mid)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Person 1", r.stdout)

    def test_recorder_that_dies_stops_the_meeting(self) -> None:
        self.env["FAKE_RECORD_DIE_AFTER"] = "1"
        t0 = time.monotonic()
        self.assertEqual(self.run_cmd("start").returncode, 0)
        folder = self.folder()
        self.wait_for(lambda: self.state() == "idle", 40)
        self.assertLess(time.monotonic() - t0, 40)  # (--live did not wait 60 s for the recording to end)
        self.wait_for(lambda: not folder.exists())
        [(status, md)] = self.rows()
        self.assertEqual(status, "completed")
        self.assertIn("Person 1", Path(md).read_text())

    def notes(self) -> list[tuple[str, bool]]:
        return notes_in(self.tmp / "notes.jsonl")

    def test_a_speaker_pass_that_dies_says_so(self) -> None:
        # Ended without a word of its own, as the Core ML crash of 2026-11-27 ended it (status -11;
        # here SIGKILL, which leaves no crash report): the live copy stays, with a line that says
        # the voices were not told apart, a notification says so, and the audio goes
        self.env["FAKE_PASS_KILLED"] = "1"
        folder = self.started("--in-person")
        r = self.run_cmd("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        md = Path(r.stdout.strip())
        self.wait_for(lambda: not folder.exists())
        text = md.read_text()
        line = "- **Speaker pass:** the voices were not told apart: it was ended (SIGKILL)"
        self.assertIn(line, text)
        self.assertLess(text.index(line), text.index("## Transcript"))
        self.assertIn("hello", text)
        self.assertIn(("Speakers not told apart", False), self.notes())

    def test_a_speaker_pass_that_fails_is_marked_once(self) -> None:
        # npu-transcribe reports its own errors (status 1, its own notification): the transcript
        # gets the line, and no second notification comes from here
        self.env["FAKE_PASS_FAIL"] = "1"
        folder = self.started()
        md = Path(self.run_cmd("stop").stdout.strip())
        self.wait_for(lambda: not folder.exists())
        self.assertIn("- **Speaker pass:** the voices were not told apart: it ended with status 1", md.read_text())
        self.assertNotIn("Speakers not told apart", [title for title, _ in self.notes()])
        self.assertEqual(self.notes().count(("Meeting speakers failed", False)), 1)

    def test_a_pass_that_fails_before_its_meeting_code_says_so(self) -> None:
        # ffmpeg or the Whisper model missing: status 1 with no notification of npu-transcribe's own
        self.env["FAKE_PASS_EARLY"] = "1"
        folder = self.started()
        md = Path(self.run_cmd("stop").stdout.strip())
        self.wait_for(lambda: not folder.exists())     # (the live copy holds the text)
        self.assertIn("it ended with status 1", md.read_text())
        self.wait_for(lambda: ("Speakers not told apart", False) in self.notes())
        self.assertIn(str(md), self.bodies("Speakers not told apart")[0])

    def bodies(self, title: str) -> list[str]:
        try:
            lines = (self.tmp / "notes.jsonl").read_text().splitlines()
        except OSError:
            return []
        return [n["body"] for n in map(json.loads, lines) if n["title"] == title]

    def index_row(self) -> tuple:
        con = sqlite3.connect(self.tmp / "index.db")
        try:
            return con.execute("SELECT status, md_path, storage_path FROM meetings ORDER BY started_at DESC").fetchone()
        finally:
            con.close()

    def keeps_its_recording(self, speakers: str = "on", **fakes: str) -> None:
        """Nothing holds the meeting's words but its audio: it is kept, off the RAM disk next to
        the index; its row says so and names it; one notification names it, and no transcript."""
        (self.tmp / "config/bmeet/speakers").write_text(speakers + "\n")
        self.env.update(fakes)
        folder = self.started()
        r = self.run_cmd("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.settled()
        kept = self.tmp / f"{folder.name}-recording"
        self.assertFalse(folder.exists())
        self.assertTrue((kept / "part-1-mic.wav").exists())
        self.assertFalse((kept / "speaker-pass").exists())
        self.assertEqual(self.index_row(), ("failed", None, str(kept)))
        failed = [title for title, ok in self.notes() if not ok]
        self.assertEqual(len(failed), 1, self.notes())
        self.assertIn(f"The meeting recording is kept in {kept}.", self.bodies(failed[0])[0])
        self.assertNotIn("Speakers not told apart", failed)        # (it names a transcript)
        self.assertNotIn("Meeting speakers failed", failed)        # (so does npu-transcribe's)
        self.assertEqual(list((self.tmp / "Meetings").glob("*.md")), [])

    def test_a_live_heading_does_not_prove_the_meetings_words_are_saved(self) -> None:
        # The destination still looks like live Markdown, but its words were removed while the
        # pass was running. A failed pass must leave the audio and the original live transcript.
        from unittest.mock import patch
        with patch.dict(os.environ, self.env):
            bm = load(MACOS / "bmeet-meeting", "bmeet_meeting_missing_words_test")
            folder = bm.AUDIO_ROOT / "2026-10-20_1147"
            folder.mkdir(parents=True)
            audio, sound = folder / "part-1-mic.wav", bytes(44) + b"meeting audio"
            audio.write_bytes(sound)
            md = self.tmp / "meeting.md"
            heading = "# Meeting\n\n## Meeting Info\n\n- **Transcribed:** as people talked (live)\n\n## Transcript\n\n"
            live = heading + "### You\n\nThe original words.\n"
            (folder / "live.md").write_text(live)
            md.write_text(heading + "### You\n\nDifferent words.\n")
            self.assertEqual(bm.speakers_ended(folder.name, md, 1), 0)
            kept = self.tmp / f"{folder.name}-recording"
            self.assertEqual((kept / audio.name).read_bytes() if kept.is_dir() else None, sound)
            self.assertEqual((kept / "live.md").read_text(), live)
            self.assertEqual(md.read_text(), heading + "### You\n\nDifferent words.\n")

    def test_a_summary_quoting_the_live_text_does_not_prove_it_was_saved(self) -> None:
        from unittest.mock import patch
        with patch.dict(os.environ, self.env):
            bm = load(MACOS / "bmeet-meeting", "bmeet_meeting_summary_quote_test")
            folder = bm.AUDIO_ROOT / "meeting"
            folder.mkdir(parents=True)
            (folder / "part-1-mic.wav").write_bytes(track(b"sounds"))
            words = "### You\n\n*[00:00]* Hello, everyone.\n"
            (folder / "live.md").write_text("# Meeting\n\n## Transcript\n\n" + words)
            md = self.tmp / "meeting.md"
            md.write_text("# Meeting\n\n## Summary\n\n" + words + "\n## Transcript\n\n*(no speech detected)*\n")
            self.assertFalse(bm.words_saved(folder, md))

    def test_names_and_wrapping_do_not_prove_it_is_the_saved_file(self) -> None:
        # (its words are the same: so are those of another file put in its place)
        from unittest.mock import patch
        with patch.dict(os.environ, self.env):
            bm = load(MACOS / "bmeet-meeting", "bmeet_meeting_saved_words_test")
            folder = bm.AUDIO_ROOT / "meeting"
            folder.mkdir(parents=True)
            (folder / "part-1-mic.wav").write_bytes(track(b"sounds"))
            (folder / "live.md").write_text("# Meeting\n\n## Transcript\n\n### You\n\n*[00:00]* Hello, everyone.\n")
            md = self.tmp / "meeting.md"
            md.write_bytes(b"# Meeting\r\n\r\n## Summary\r\n\r\nNotes.\r\n\r\n"
                           b"## Transcript\r\n\r\n### Alex\r\n\r\n*[00:01]* Hello,\r\n everyone.\r\n")
            self.assertFalse(bm.words_saved(folder, md))   # (not known to be this recording's)
            prove_live(folder, md)
            self.assertTrue(bm.same_live_words(folder, md.read_text()))
            self.assertFalse(bm.words_saved(folder, md))
            md.write_bytes((folder / "live.md").read_bytes())   # (as the stop saved it)
            self.assertTrue(bm.words_saved(folder, md))

    def test_a_track_that_came_back_is_not_discarded(self) -> None:
        from unittest.mock import patch
        with patch.dict(os.environ, self.env):
            bm = load(MACOS / "bmeet-meeting", "bmeet_meeting_track_came_back_test")
            folder = bm.AUDIO_ROOT / "meeting"
            folder.mkdir(parents=True)
            wav = folder / "part-1-mic.wav"
            tone_wav(wav, 0.1)
            (folder / "part-1.tracks").write_text("mic failed: not ready yet\n")
            kept = bm.remove_recording(folder)
            self.assertIsNotNone(kept)
            self.assertTrue((kept / wav.name).exists())

    def test_a_speaker_pass_that_returns_zero_without_replacing_a_heading_keeps_the_audio(self) -> None:
        self.env.update(FAKE_LIVE_PLACEHOLDER="1", FAKE_PASS_NOTHING="1")
        folder = self.started()
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.settled()
        self.assertTrue((self.tmp / f"{folder.name}-recording/part-1-mic.wav").exists())
        self.assertEqual(self.index_row()[0], "failed")

    def test_a_bad_copy_leaves_the_original_recording(self) -> None:
        from errno import EXDEV
        from unittest.mock import patch
        with patch.dict(os.environ, self.env):
            bm = load(MACOS / "bmeet-meeting", "bmeet_meeting_bad_copy_test")
            folder = bm.AUDIO_ROOT / "2026-10-20_1147"
            folder.mkdir(parents=True)
            wav = "part-1-mic.wav"
            (folder / wav).write_bytes(b"meeting audio")
            copytree = shutil.copytree
            rename = Path.rename

            def cross_volume(src, dest):
                if src == folder:
                    raise OSError(EXDEV, "across volumes")
                return rename(src, dest)

            def bad_copy(src, dest, *args, **kwargs):
                copied = copytree(src, dest, *args, **kwargs)
                if src == folder:
                    (copied / wav).write_bytes(b"wrong content")   # (same length, wrong bytes)
                return copied

            with patch.object(Path, "rename", cross_volume), patch.object(shutil, "copytree", bad_copy):
                self.assertEqual(bm.keep_recording(folder.name), folder)
            self.assertEqual((folder / wav).read_bytes(), b"meeting audio")
            self.assertTrue((folder / "kept").exists())
            self.assertEqual(list(self.tmp.glob("*-recording*")), [])

    def test_a_failed_move_does_not_remove_an_earlier_kept_recording(self) -> None:
        from errno import ENOSPC, EXDEV
        from unittest.mock import patch
        with patch.dict(os.environ, self.env):
            bm = load(MACOS / "bmeet-meeting", "bmeet_meeting_copy_full_test")
            folder = bm.AUDIO_ROOT / "2026-10-20_1147"
            folder.mkdir(parents=True)
            (folder / "part-1-mic.wav").write_bytes(b"new recording")
            for suffix in ("", "-123"):
                old = self.tmp / f"{folder.name}-recording{suffix}"
                old.mkdir()
                (old / "part-1-mic.wav").write_bytes(b"earlier recording")

            def full_disk(_src, dest):
                dest.mkdir(exist_ok=True)
                if not (dest / "part-1-mic.wav").exists():
                    (dest / "part-1-mic.wav").write_bytes(b"partial")
                raise OSError(ENOSPC, "no space left")

            with patch.object(Path, "rename", side_effect=OSError(EXDEV, "across volumes")), \
                    patch.object(bm.time, "time", return_value=123), patch.object(shutil, "copytree", full_disk):
                self.assertEqual(bm.keep_recording(folder.name), folder)
            self.assertEqual((old / "part-1-mic.wav").read_bytes() if old.is_dir() else None, b"earlier recording")
            self.assertEqual((folder / "part-1-mic.wav").read_bytes(), b"new recording")
            self.assertTrue((folder / "kept").exists())
            self.assertEqual(sorted(p.name for p in self.tmp.glob("*-recording*")),
                             [f"{folder.name}-recording", f"{folder.name}-recording-123"])

    # -- what proves that a recording may go (its own transcript, whole), and a move cut anywhere

    def runner(self, name: str):
        """bmeet-meeting loaded into this process, on the fixture's folders."""
        from unittest.mock import patch
        env = patch.dict(os.environ, self.env)
        env.start()
        self.addCleanup(env.stop)
        return load(MACOS / "bmeet-meeting", f"bmeet_meeting_{name}")

    LIVE = ("# Meeting\n\n## Meeting Info\n\n- **Date:** 2026-10-20 11:47\n- **Speakers:** You\n\n"
            "## Transcript\n\n### You\n\n*[00:00]* The original words.\n")

    def recording(self, bm, name: str = "2026-10-20_1147", live: str = LIVE, whole: bool | None = True,
                  row: bool = True) -> Path:
        """A recording with sound and its live transcript. whole: what live.done says of it (None: there
        is no live.done). row: its index row, as a stop has left it."""
        folder = bm.AUDIO_ROOT / name
        folder.mkdir(parents=True)
        (folder / "part-1-mic.wav").write_bytes(track(b"\x00\x10" * 1600 + name.encode()))
        (folder / "recorder.done").write_text(json.dumps({"status": 0}))
        started = int(time.time()) - 100
        (folder / "meeting.json").write_text(json.dumps({"id": f"id-{name}", "title": "Meeting", "started": started}))
        (folder / "live.md").write_text(live)
        if whole is not None:
            (folder / "live.done").write_text(json.dumps({"complete": whole, "sha256": sha256(live),
                                                          "audio": sound_of(folder)}))
        if row:
            with bm.db() as con:
                con.execute("INSERT INTO meetings (id, title, started_at, ended_at, status, storage_path, recording) "
                            "VALUES (?, 'Meeting', ?, ?, 'completed', ?, ?)",
                            (f"id-{name}", started, started + 60, str(folder), name))
        return folder

    def row_of(self, mid: str) -> tuple:
        con = sqlite3.connect(self.tmp / "index.db")
        try:
            return con.execute("SELECT status, md_path, storage_path FROM meetings WHERE id = ?", (mid,)).fetchone()
        finally:
            con.close()

    def test_a_whole_live_transcript_lets_its_recording_go(self) -> None:
        bm = self.runner("whole_live")
        folder = self.recording(bm)
        md, _ = bm.save_transcript("2026-10-20_1147", bm.live_text(folder), folder)
        self.assertEqual(md.read_text(), self.LIVE)
        self.assertIsNone(bm.remove_recording(folder, md))
        self.assertFalse(folder.exists())
        self.assertEqual(self.row_of(f"id-{folder.name}")[0], "completed")

    def test_only_all_of_the_final_sound_lets_a_recording_go(self) -> None:
        # What a pass says it heard is compared with the tracks' files as they are now, to the sample,
        # and only once the recorder is known to have ended
        bm = self.runner("final_sound")
        mic = "part-1-mic.wav"

        def add(name: str, data: bytes):
            return lambda folder: (folder / name).write_bytes(data)

        def late(folder: Path) -> None:
            with (folder / mic).open("ab") as f:
                f.write(b"\x00\x10" * 1200)   # (75 ms)

        def recorder(text: str | None):
            return lambda folder: (folder / "recorder.done").write_text(text) if text is not None \
                else (folder / "recorder.done").unlink()

        def heard(audio):
            def change(folder: Path) -> None:
                for proof in (folder / "live.done", folder / "speaker-done"):
                    if proof.exists():
                        said = dict(json.loads(proof.read_text()), audio=audio)
                        proof.write_text(json.dumps({k: v for k, v in said.items() if v is not None}))
            return change
        cases = (("all of it", lambda folder: None, True),
                 ("a header only", add("part-2-mic.wav", track()), True),
                 ("an empty file", add("part-2-remote.wav", b""), True),
                 ("the recorder crashed, all it wrote was heard", recorder('{"status": -11}'), True),
                 ("75 ms written late", late, False),
                 ("the next part, without its start", add("part-2-mic.wav", track(b"\x00\x10")), False),
                 ("a part after a gap", add("part-7-remote.wav", track(b"\x00\x10")), False),
                 ("another format", lambda folder: (folder / mic).write_bytes(
                     track((folder / mic).read_bytes()[44:], rate=48000)), False),
                 ("no WAV", lambda folder: (folder / mic).write_bytes(bytes((folder / mic).stat().st_size)), False),
                 ("not readable", lambda folder: (folder / mic).chmod(0), False),
                 ("nobody saw the recorder end", recorder(None), False),
                 ("half a line about its end", recorder('{"stat'), False),
                 ("an end without a status", recorder('{"status": null}'), False),
                 ("a proof that does not say what was heard", heard(None), False),
                 ("a proof with something else there", heard([mic]), False),
                 ("a proof of a track that is gone", heard({mic: 3214, "part-3-mic.wav": 2}), False))
        for n, by in enumerate(("live", "pass")):
            for i, (case, change, gone) in enumerate(cases):
                with self.subTest(case, by=by):
                    folder = self.recording(bm, f"2026-10-2{n}_10{i:02}", whole=True if by == "live" else None)
                    md, _ = bm.save_transcript(folder.name, bm.live_text(folder), folder)
                    if by == "pass":
                        (folder / "speaker-done").write_text(json.dumps(
                            {"file": str(md), "complete": True, "sha256": sha256(md.read_text()),
                             "audio": sound_of(folder)}))
                    before = sound_of(folder)
                    self.assertTrue(bm.words_saved(folder, md))
                    change(folder)
                    after = sound_of(folder)
                    kept = bm.remove_recording(folder, md)
                    self.assertFalse(folder.exists())
                    self.assertEqual(kept is None, gone)
                    if kept is not None:
                        self.assertEqual(sound_of(kept), after)
                        self.assertGreaterEqual(after[mic], before[mic])

    def test_sound_that_cannot_be_told_is_not_none(self) -> None:
        bm = self.runner("unknown_sound")
        for i, (case, name, data, mode, empty) in enumerate((
                ("nothing recorded", None, b"", 0o700, True),
                ("a header only", "part-1-mic.wav", track(), 0o700, True),
                ("an empty file", "part-1-mic.wav", b"", 0o700, True),
                ("sound", "part-1-mic.wav", track(b"\x00\x10"), 0o700, False),
                ("a folder that cannot be listed", "part-1-mic.wav", track(b"\x00\x10"), 0o300, False))):
            with self.subTest(case):
                folder = bm.AUDIO_ROOT / f"2026-10-20_15{i}0"
                folder.mkdir(parents=True)
                if name:
                    (folder / name).write_bytes(data)
                folder.chmod(mode)
                self.addCleanup(lambda folder=folder: folder.exists() and folder.chmod(0o700))
                self.assertEqual(bm.words_saved(folder), empty)

    def test_sound_written_after_the_live_transcript_ended_keeps_the_recording(self) -> None:
        # (the whole way: the recorder's unit, --live, the stop. Without the late sound it goes)
        (self.tmp / "config/bmeet/speakers").write_text("off\n")
        for late in (False, True):
            with self.subTest(late=late):
                self.env.pop("FAKE_RECORD_LATE", None)
                if late:
                    self.env["FAKE_RECORD_LATE"] = "1"
                folder = self.started()
                mid = json.loads((folder / "meeting.json").read_text())["id"]
                self.assertEqual(self.run_cmd("stop").returncode, 0)
                kept = self.tmp / f"{folder.name}-recording"
                self.assertFalse(folder.exists())
                self.assertEqual(kept.is_dir(), late)
                self.assertEqual(self.row_of(mid)[0], "failed" if late else "completed")
                if late:
                    self.assertEqual(sound_of(kept), {"part-1-mic.wav": 32000 + 2400})

    def test_the_recorders_end_is_written_down_only_when_it_was_seen(self) -> None:
        # (`recorder-ended` by hand, or by a unit that could not say how it ended, is no such proof)
        bm = self.runner("recorder_end")
        for i, (status, seen) in enumerate((("0", 0), ("1", 1), ("-9", -9), (None, None), ("", None), ("?", None))):
            with self.subTest(status=status):
                folder = bm.AUDIO_ROOT / f"2026-10-20_16{i}0"
                folder.mkdir(parents=True)
                env = dict(self.env, **({} if status is None else {"BMEET_UNIT_STATUS": status}))
                r = subprocess.run(self.cmd("recorder-ended", folder.name), env=env, capture_output=True, text=True,
                                   timeout=30)
                self.assertEqual(r.returncode, 0, r.stderr)
                done = folder / "recorder.done"
                self.assertEqual(json.loads(done.read_text())["status"] if done.exists() else None, seen)

    def test_another_transcript_with_the_same_words_proves_nothing(self) -> None:
        # Same minute, same words: a sibling's file. This recording's own was planned, never written
        bm = self.runner("same_words")
        folder = self.recording(bm)
        md = bm.OUT_DIR / "2026-10-20_1147-meeting.md"
        md.parent.mkdir(parents=True)
        md.write_text(self.LIVE)
        (folder / "transcript").write_text(f"{md}\n")
        self.assertFalse(bm.words_saved(folder, md))
        kept = bm.remove_recording(folder, md)
        self.assertTrue((kept / "part-1-mic.wav").exists())
        self.assertEqual(md.read_text(), self.LIVE)

    def test_two_recordings_never_choose_the_same_transcript(self) -> None:
        # The first one's pass has not written its file yet: the name is taken all the same
        bm = self.runner("claimed")
        one, two = self.recording(bm), self.recording(bm, "2026-10-20_1147-2")
        first, _ = bm.save_transcript("2026-10-20_1147", "", one)
        second, _ = bm.save_transcript("2026-10-20_1147", self.LIVE, two)
        self.assertFalse(first.exists())
        self.assertNotEqual(first, second)
        self.assertEqual(second.read_text(), self.LIVE)

    def test_a_live_transcript_that_is_not_whole_keeps_the_audio(self) -> None:
        # (None: --live failed or was ended; False: it said itself that sound is missing from it)
        bm = self.runner("not_whole")
        for i, whole in enumerate((None, False)):
            with self.subTest(whole=whole):
                folder = self.recording(bm, f"2026-10-20_12{i}0", whole=whole)
                md, _ = bm.save_transcript(folder.name, bm.live_text(folder), folder)
                self.assertIn("- **Incomplete:**", md.read_text())
                kept = bm.remove_recording(folder, md)
                self.assertTrue((kept / "part-1-mic.wav").exists())
                self.assertEqual(self.row_of(f"id-{folder.name}"), ("failed", str(md), str(kept)))

    def test_proof_that_cannot_be_read_keeps_the_audio(self) -> None:
        # Nothing in live.done (an older npu-transcribe), half a line, another shape, other text
        bm = self.runner("bad_proof")
        for i, proof in enumerate(("", '{"complete": tr', "[true]", '"yes"', '{"complete": "yes", "sha256": 1}',
                                   json.dumps({"complete": 1, "sha256": sha256(self.LIVE)}),
                                   json.dumps({"complete": True, "sha256": sha256("other")}),
                                   json.dumps({"complete": True}))):
            with self.subTest(proof=proof):
                folder = self.recording(bm, f"2026-10-20_130{i}")
                (folder / "live.done").write_text(proof)
                md, _ = bm.save_transcript(folder.name, bm.live_text(folder), folder)
                self.assertFalse(bm.words_saved(folder, md))

    def test_proof_of_a_pass_that_cannot_be_read_keeps_the_audio(self) -> None:
        bm = self.runner("bad_pass_proof")
        folder = self.recording(bm, whole=None)
        md = self.tmp / "m.md"
        md.write_text(self.LIVE)
        good = {"file": str(md), "complete": True, "sha256": sha256(self.LIVE), "audio": sound_of(folder)}
        for bad in ("", "{", "[]", json.dumps(dict(good, complete=False)), json.dumps(dict(good, complete="true")),
                    json.dumps(dict(good, sha256=sha256("x"))), json.dumps(dict(good, file=str(self.tmp / "gone.md"))),
                    json.dumps(dict(good, file=7)), json.dumps(dict(good, file=str(self.tmp))),
                    json.dumps([str(md), None])):
            with self.subTest(proof=bad):
                (folder / "speaker-done").write_text(bad)
                self.assertFalse(bm.words_saved(folder))
        (folder / "speaker-done").write_text(json.dumps(good))
        self.assertTrue(bm.words_saved(folder))

    def test_a_pass_that_missed_sound_keeps_the_audio(self) -> None:
        # Both stay: the live transcript where it was saved, and what the pass did hear, next to the audio
        log = self.summarize_standin()
        (self.tmp / "config/bmeet/summary").write_text("on\n")
        self.env["FAKE_PASS_PARTIAL"] = "1"
        folder = self.started()
        md = Path(self.run_cmd("stop").stdout.strip())
        self.summaries_over(log)
        kept = self.tmp / f"{folder.name}-recording"
        self.assertTrue((kept / "part-1-mic.wav").exists())
        self.assertIn("### You\n\nhello\n", md.read_text())
        self.assertIn("the voices were not told apart: it left out a part of the recording", md.read_text())
        self.assertIn("Person 1", (kept / md.name).read_text())
        self.assertEqual(self.mds(), [md])
        self.assertEqual(self.index_row(), ("failed", str(md), str(kept)))
        self.assertEqual([n for n in self.notes() if not n[1]], [("Meeting recording kept", False)])
        self.assertIn(f"The meeting recording is kept in {kept}.", self.bodies("Meeting recording kept")[0])
        self.assertNotIn(("Meeting speakers identified", True), self.notes())
        self.assertFalse(log.exists())

    def test_a_pass_never_goes_over_an_edited_file_next_to_the_transcript(self) -> None:
        # The stop was cut before its pass; the transcript was edited, and so is the file next to it
        folder = self.started()
        self.cut_stop("speaker_pass")
        [md] = self.mds()
        edited = md.read_text().replace("### You", "### Alex")
        md.write_text(edited)
        beside = md.with_name(f"{md.stem}-speakers.md")
        beside.write_text("mine")
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.settled()
        kept = self.tmp / f"{folder.name}-recording"
        self.assertEqual((md.read_text(), beside.read_text()), (edited, "mine"))
        self.assertTrue((kept / "part-1-mic.wav").exists())
        self.assertIn("Person 1", (kept / beside.name).read_text())
        self.assertEqual(self.index_row(), ("failed", str(md), str(kept)))
        self.assertEqual([n for n in self.notes() if not n[1]], [("Meeting recording kept", False)])

    def test_a_file_in_the_place_of_the_live_copy_proves_nothing(self) -> None:
        # Only the bytes a stop wrote are known to be its copy: the same words and date are not
        # enough. An edited one is not told from another program's file: neither is touched
        from unittest.mock import patch
        bm = self.runner("replaced_copy")
        changes = (("as it was saved", lambda text: text, True),
                   ("another file, with the same words and date", lambda text: text.replace("# Meeting", "# Another", 1),
                    False),
                   ("names, a summary and wrapping", lambda text: text.replace("### You", "### Alex").replace(
                       "## Transcript", "## Summary\n\nNotes.\n\n## Transcript").replace("original ", "original\n"), False))
        for n, by in enumerate(("a stop", "a failed pass")):
            for i, (case, change, gone) in enumerate(changes):
                with self.subTest(case, by=by):
                    (self.tmp / "notes.jsonl").unlink(missing_ok=True)
                    folder = self.recording(bm, f"2026-10-2{n}_170{i}")
                    md, _ = bm.save_transcript(folder.name, bm.live_text(folder), folder)
                    text = change(md.read_text())
                    other = md.with_suffix(".other")
                    other.write_text(text)
                    other.replace(md)
                    self.assertTrue(bm.same_live_words(folder, text))
                    if by == "a stop":
                        self.assertEqual(bm.remove_recording(folder, md) is None, gone)
                    else:
                        with patch.object(bm, "summarize_auto") as summary:
                            self.assertEqual(bm.speakers_ended(folder.name, md, 1), 0)
                        self.assertEqual([call.args for call in summary.call_args_list], [(md,)] if gone else [])
                        self.assertEqual(self.notes(), [("Speakers not told apart" if gone else "Meeting recording kept",
                                                         False)])
                        self.assertEqual("- **Speaker pass:** " in md.read_text(), gone)
                    kept = self.tmp / f"{folder.name}-recording"
                    self.assertFalse(folder.exists())
                    self.assertEqual((kept / "part-1-mic.wav").exists(), not gone)
                    if not gone:
                        self.assertEqual(md.read_text(), text)
                        self.assertEqual(self.row_of(f"id-{folder.name}"), ("failed", str(md), str(kept)))

    def test_a_stop_finished_again_takes_only_the_file_it_wrote(self) -> None:
        # The place it chose holds a file, and its copy (or its pass's result) is another one
        bm = self.runner("exact_choice")
        for i, (proof, whose) in enumerate((("live-copy", "another"), ("speaker-done", "another"), ("live-copy", "its own"),
                                            ("speaker-done", "its own"))):
            with self.subTest(proof=proof, whose=whose):
                folder = self.recording(bm, f"2026-10-20_180{i}")
                chosen, own = bm.OUT_DIR / f"{folder.name}-meeting.md", self.tmp / f"own-{i}.md"
                chosen.parent.mkdir(parents=True, exist_ok=True)
                chosen.write_text("someone's\n" if whose == "another" else self.LIVE)
                own.write_text(self.LIVE)
                (folder / "transcript").write_text(f"{chosen}\n")
                (folder / proof).write_text(json.dumps({
                    "file": str(own if whose == "another" else chosen), "sha256": sha256(self.LIVE), "written": True,
                    "complete": True, "audio": sound_of(folder)}))
                before = chosen.read_text()
                file, _ = bm.save_transcript(folder.name, bm.live_text(folder), folder)
                self.assertEqual(file == chosen, whose == "its own")
                self.assertEqual(chosen.read_text(), before)
                self.assertEqual(file.read_text(), self.LIVE)

    def test_a_recording_without_sound_is_no_saved_transcript(self) -> None:
        # It goes, as nothing is lost with it, but nothing was saved either, and there is nothing to summarise
        log = self.summarize_standin()
        (self.tmp / "config/bmeet/summary").write_text("on\n")
        self.env.update(FAKE_MIC_FAIL="gone", FAKE_LIVE_PLACEHOLDER="1")
        folder = self.started()
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.summaries_over(log)
        self.assertFalse(folder.exists())
        self.assertEqual(list(self.tmp.glob("*-recording*")), [])
        self.assertEqual(self.notes()[1:], [("Meeting stopped", True)])
        self.assertIn("Nothing was transcribed", self.bodies("Meeting stopped")[0])
        self.assertFalse(log.exists())

    def test_a_pass_without_proof_keeps_the_audio(self) -> None:
        self.env["FAKE_PASS_NO_PROOF"] = "1"
        folder = self.started()
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.settled()
        self.assertTrue((self.tmp / f"{folder.name}-recording/part-1-mic.wav").exists())

    def test_a_file_that_replaced_the_pass_result_proves_nothing(self) -> None:
        self.env["FAKE_PASS_REPLACED"] = "1"
        folder = self.started()
        md = Path(self.run_cmd("stop").stdout.strip())
        self.settled()
        self.assertTrue((self.tmp / f"{folder.name}-recording/part-1-mic.wav").exists())
        self.assertIn("other words", md.read_text())

    def test_a_failed_pass_after_an_unfinished_live_transcript_keeps_the_audio(self) -> None:
        self.env.update(FAKE_LIVE_PARTIAL="1", FAKE_PASS_KILLED="1", BMEET_SUMMARIZE=str(self.tmp / "fake-summarize"))
        (self.tmp / "fake-summarize").write_text(f"open({str(self.tmp / 'summarized')!r}, 'w')\n")
        (self.tmp / "config/bmeet/summary").write_text("on\n")
        folder = self.started()
        md = Path(self.run_cmd("stop").stdout.strip())
        self.settled()
        kept = self.tmp / f"{folder.name}-recording"
        self.assertTrue((kept / "part-1-mic.wav").exists())
        self.assertIn("hello", md.read_text())
        self.assertEqual(self.index_row(), ("failed", str(md), str(kept)))
        self.assertEqual([n for n in self.notes() if not n[1]], [("Meeting recording kept", False)])
        self.assertFalse((self.tmp / "summarized").exists())   # (only a proven transcript is summarised)

    def test_an_edit_made_before_a_cut_stop_is_finished_stays(self) -> None:
        # The stop was cut after it wrote the file; the user edited it; the pass of the stop that
        # finishes it writes next to it
        folder = self.started()
        self.cut_stop("speaker_pass")
        [md] = self.mds()
        edited = md.read_text().replace("hello", "hello, world")
        md.write_text(edited)
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.wait_for(lambda: not folder.exists())
        self.assertEqual(md.read_text(), edited)
        self.assertIn("Person 1", md.with_name(f"{md.stem}-speakers.md").read_text())

    def test_a_deletion_cut_short_is_finished_not_kept(self) -> None:
        # rm had taken the proof and not the audio yet: what is left is no recording to keep
        bm = self.runner("cut_deletion")
        folder = self.recording(bm)
        md, _ = bm.save_transcript(folder.name, bm.live_text(folder), folder)
        run = subprocess.run

        def cut(cmd, *args, **kwargs):
            if cmd[:2] == ["rm", "-rf"]:
                for f in Path(cmd[-1]).glob("live*"):
                    f.unlink()
                raise Cut
            return run(cmd, *args, **kwargs)
        from unittest.mock import patch
        with patch.object(bm.subprocess, "run", cut), self.assertRaises(Cut):
            bm.remove_recording(folder, md)
        for _ in range(2):
            self.assertEqual(self.run_cmd("cleanup").returncode, 0)
        self.assertEqual(list(bm.AUDIO_ROOT.iterdir()), [])
        self.assertEqual(list(self.tmp.glob("*-recording*")), [])
        self.assertEqual(self.row_of(f"id-{folder.name}")[0], "completed")
        self.assertEqual(self.notes(), [])

    def cut_move(self, bm, folder: Path, volumes: bool, at: str) -> None:
        """Keep `folder` and cut it: at "published" (its place next to the index is there, the source not
        removed yet: only across volumes) or "moved" (nothing left but its index row). volumes: its
        place is on another volume."""
        from errno import EXDEV
        from unittest.mock import patch
        rename = Path.rename

        def moved(src, dest):
            if volumes and Path(src) == folder and Path(dest).parent == self.tmp:
                raise OSError(EXDEV, "across volumes")
            out = rename(src, dest)
            if at == "published" and Path(dest).parent == self.tmp:
                raise Cut
            return out
        with patch.object(Path, "rename", moved), \
                patch.object(bm, "mark_kept", side_effect=Cut if at == "moved" else None), self.assertRaises(Cut):
            bm.remove_recording(folder)

    def test_a_move_cut_anywhere_is_finished_once(self) -> None:
        for i, (volumes, at) in enumerate(((True, "published"), (True, "moved"), (False, "moved"))):
            with self.subTest(volumes=volumes, at=at):
                bm = self.runner(f"cut_move_{i}")
                (self.tmp / "notes.jsonl").unlink(missing_ok=True)
                folder = self.recording(bm, f"2026-10-20_140{i}", whole=None)
                # (a sibling of the same minute, with a recording name of its own: never this one's row)
                sibling = self.recording(bm, f"{folder.name}-2")
                shutil.rmtree(sibling)
                before = self.row_of(f"id-{sibling.name}")
                sound = (folder / "part-1-mic.wav").read_bytes()
                self.cut_move(bm, folder, volumes, at)
                for _ in range(3):
                    self.assertEqual(self.run_cmd("cleanup").returncode, 0)
                kept = self.tmp / f"{folder.name}-recording"
                self.assertFalse(folder.exists())
                self.assertEqual(list(self.tmp.glob(f"{folder.name}-recording*")), [kept])
                self.assertEqual((kept / "part-1-mic.wav").read_bytes(), sound)
                self.assertEqual(self.row_of(f"id-{folder.name}"), ("failed", None, str(kept)))
                self.assertEqual(self.row_of(f"id-{sibling.name}"), before)
                self.assertEqual(self.notes(), [("Meeting recording kept", False)])

    def across_volumes(self, bm, folder: Path, denied: str = ""):
        """From here on the place next to the index is on another volume than `folder`, and the
        recording cannot be "moved aside" or, once it is, "removed" (denied)."""
        import contextlib
        from errno import EACCES, EXDEV
        from unittest.mock import patch
        rename, run = Path.rename, subprocess.run

        def renamed(src, dest):
            if Path(src) == folder:
                if Path(dest).parent == self.tmp:
                    raise OSError(EXDEV, "across volumes")
                if denied == "moved aside":
                    raise OSError(EACCES, "not allowed")
            return rename(src, dest)

        def ran(cmd, *args, **kwargs):
            if cmd[0] == "rm" and denied == "removed":
                return subprocess.CompletedProcess(cmd, 1)
            return run(cmd, *args, **kwargs)
        both = contextlib.ExitStack()
        both.enter_context(patch.object(Path, "rename", renamed))
        both.enter_context(patch.object(bm.subprocess, "run", ran))
        return both

    def test_a_recording_that_cannot_be_removed_is_kept_once(self) -> None:
        # Its copy is there and whole: tried again, it is the same copy, row and (one) notification
        for i, denied in enumerate(("moved aside", "removed")):
            with self.subTest(denied=denied):
                bm = self.runner(f"stuck_{i}")
                (self.tmp / "notes.jsonl").unlink(missing_ok=True)
                folder = self.recording(bm, f"2026-10-20_190{i}", whole=None)
                sound = (folder / "part-1-mic.wav").read_bytes()
                kept = self.tmp / f"{folder.name}-recording"
                for n in range(3):
                    with self.across_volumes(bm, folder, denied):
                        bm.leftovers()
                    self.assertEqual(list(self.tmp.glob(f"{folder.name}-recording*")), [kept])
                    self.assertEqual((kept / "part-1-mic.wav").read_bytes(), sound)
                    self.assertEqual(self.row_of(f"id-{folder.name}"), ("failed", None, str(kept)))
                    self.assertEqual(self.notes(), [("Meeting recording kept", False)])
                    left = list(bm.AUDIO_ROOT.iterdir())
                    self.assertEqual([(d / "part-1-mic.wav").read_bytes() for d in left], [sound])
                    self.assertEqual(left == [folder], denied == "moved aside")
                with self.across_volumes(bm, folder):   # (it can be removed again)
                    bm.leftovers()
                self.assertEqual(list(bm.AUDIO_ROOT.iterdir()), [])
                self.assertEqual(list(self.tmp.glob(f"{folder.name}-recording*")), [kept])
                self.assertEqual((kept / "part-1-mic.wav").read_bytes(), sound)
                self.assertFalse((kept / "keeping").exists())
                self.assertEqual(self.row_of(f"id-{folder.name}"), ("failed", None, str(kept)))
                self.assertEqual(self.notes(), [("Meeting recording kept", False)])

    def test_a_saved_recording_that_cannot_be_moved_aside_stays_whole(self) -> None:
        bm = self.runner("stuck_saved")
        folder = self.recording(bm)
        md, _ = bm.save_transcript(folder.name, bm.live_text(folder), folder)
        files = {f.name: f.read_bytes() for f in folder.iterdir()}
        with self.across_volumes(bm, folder, "moved aside"):
            for _ in range(2):
                self.assertIsNone(bm.remove_recording(folder, md))
                self.assertTrue(folder.is_dir())
                self.assertEqual({f.name: f.read_bytes() for f in folder.iterdir()}, files)
        self.assertIsNone(bm.remove_recording(folder, md))
        self.assertFalse(folder.exists())
        self.assertEqual(list(self.tmp.glob("*-recording*")), [])

    def test_a_kept_copy_changed_while_its_source_is_stuck_gets_no_twin(self) -> None:
        # Its row names it already: what the user changed in it stays, and so does the source
        bm = self.runner("stuck_changed")
        folder = self.recording(bm, whole=None)
        sound = (folder / "part-1-mic.wav").read_bytes()
        kept = self.tmp / f"{folder.name}-recording"
        with self.across_volumes(bm, folder, "moved aside"):
            bm.leftovers()
        (kept / "live.md").write_text("mine")
        for denied in ("moved aside", ""):
            with self.across_volumes(bm, folder, denied):
                bm.leftovers()
            self.assertEqual(list(self.tmp.glob(f"{folder.name}-recording*")), [kept])
            self.assertEqual((kept / "live.md").read_text(), "mine")
            self.assertTrue((folder / "part-1-mic.wav").exists())
            self.assertEqual((folder / "part-1-mic.wav").read_bytes(), sound)
            self.assertEqual(self.row_of(f"id-{folder.name}"), ("failed", None, str(kept)))
        self.assertEqual(self.notes(), [("Meeting recording kept", False)])

    def test_a_stuck_source_and_a_locked_index_still_give_one_copy(self) -> None:
        # Neither the source nor the row can be changed, twice; then the row can, then the source
        from unittest.mock import patch
        bm = self.runner("stuck_locked")
        folder = self.recording(bm, whole=None)
        sound = (folder / "part-1-mic.wav").read_bytes()
        kept = self.tmp / f"{folder.name}-recording"
        for _ in range(2):
            with self.across_volumes(bm, folder, "moved aside"), \
                    patch.object(bm, "db", side_effect=sqlite3.OperationalError("database is locked")):
                self.assertEqual(bm.remove_recording(folder), kept)
            self.assertEqual(list(self.tmp.glob(f"{folder.name}-recording*")), [kept])
            self.assertTrue((folder / "part-1-mic.wav").exists())
            self.assertEqual(self.row_of(f"id-{folder.name}")[0], "completed")
        for denied in ("moved aside", ""):
            with self.across_volumes(bm, folder, denied):
                bm.leftovers()
            self.assertEqual(self.row_of(f"id-{folder.name}"), ("failed", None, str(kept)))
            self.assertEqual(list(self.tmp.glob(f"{folder.name}-recording*")), [kept])
            self.assertEqual((kept / "part-1-mic.wav").read_bytes(), sound)
            self.assertEqual(folder.exists(), bool(denied))
        self.assertEqual(self.notes(), [("Meeting recording kept", False)])

    def test_a_row_is_written_later_though_its_name_is_used_again(self) -> None:
        # The index was locked when the first recording was kept; the next meeting of that minute
        # has its name by now, and records
        from unittest.mock import patch
        bm = self.runner("name_again")
        first = self.recording(bm, whole=None)
        with self.across_volumes(bm, first), \
                patch.object(bm, "db", side_effect=sqlite3.OperationalError("database is locked")):
            kept = bm.remove_recording(first)
        self.assertFalse(first.exists())
        second = self.recording(bm, first.name, whole=None, row=False)
        (second / "meeting.json").write_text(json.dumps({"id": "second", "started": 1000}))
        self.open_row(bm, "second", second.name)
        (self.run_dir / "meeting-toggle.started").write_text(f"{second.name}\n")
        set_state(self.run_dir / "meeting_state", "recording")
        files = {f.name: f.read_bytes() for f in second.iterdir()}
        for _ in range(2):
            bm.leftovers()
            self.assertEqual(self.row_of(f"id-{first.name}"), ("failed", None, str(kept)))
            self.assertEqual(self.row_of("second"), ("recording", None, None))
            self.assertEqual({f.name: f.read_bytes() for f in second.iterdir()}, files)
            self.assertEqual(self.notes(), [("Meeting recording kept", False)])

    def test_a_copy_changed_after_the_cut_is_not_taken_for_the_recording(self) -> None:
        bm = self.runner("changed_copy")
        folder = self.recording(bm, whole=None)
        sound = (folder / "part-1-mic.wav").read_bytes()
        self.cut_move(bm, folder, True, "published")
        first = self.tmp / f"{folder.name}-recording"
        (first / "part-1-mic.wav").write_bytes(b"cut by hand")
        for _ in range(2):
            self.assertEqual(self.run_cmd("cleanup").returncode, 0)
        self.assertEqual((first / "part-1-mic.wav").read_bytes(), b"cut by hand")   # (the user's now)
        status, _, kept = self.row_of(f"id-{folder.name}")
        self.assertEqual(status, "failed")
        self.assertNotEqual(kept, str(first))
        self.assertEqual((Path(kept) / "part-1-mic.wav").read_bytes(), sound)

    def test_a_cut_copy_leaves_no_second_partial_one(self) -> None:
        # Cut inside the copy: the next try starts it again, and what the first one left goes
        from errno import EXDEV
        from unittest.mock import patch
        bm = self.runner("cut_copy")
        folder = self.recording(bm, whole=None)
        rename = Path.rename

        def across(src, dest):
            if Path(src) == folder and Path(dest).parent == self.tmp:
                raise OSError(EXDEV, "across volumes")
            return rename(src, dest)

        def cut(_src, dest, *_args, **_kwargs):
            Path(dest).mkdir(parents=True, exist_ok=True)
            (Path(dest) / "part-1-mic.wav").write_bytes(b"half")
            os._exit(9)       # (no clean-up of any kind: the process is gone)
        pid = os.fork()
        if pid == 0:
            with patch.object(Path, "rename", across), patch.object(shutil, "copytree", cut):
                bm.remove_recording(folder)
            os._exit(1)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 9)
        with patch.object(Path, "rename", across):
            kept = bm.remove_recording(folder)
        self.assertTrue((kept / "part-1-mic.wav").read_bytes().endswith(folder.name.encode()))
        self.assertEqual([p.name for p in self.tmp.iterdir() if "recording" in p.name], [kept.name])

    def test_a_row_that_could_not_be_written_is_written_later(self) -> None:
        from unittest.mock import patch
        bm = self.runner("locked_index")
        folder = self.recording(bm, whole=None)
        with patch.object(bm, "db", side_effect=sqlite3.OperationalError("database is locked")):
            kept = bm.remove_recording(folder)
        self.assertEqual(self.row_of(f"id-{folder.name}")[0], "completed")
        self.assertEqual(self.run_cmd("cleanup").returncode, 0)
        self.assertEqual(self.row_of(f"id-{folder.name}"), ("failed", None, str(kept)))

    def test_only_the_meeting_itself_is_marked_kept(self) -> None:
        # Two rows with the same recording name (the first one's folder was gone when the second
        # started in that minute): the recording's own ID says which; without one, its start; and
        # with neither, no row is touched
        bm = self.runner("same_name")
        folder = self.recording(bm, whole=None)
        started = json.loads((folder / "meeting.json").read_text())["started"]
        with bm.db() as con:
            con.execute("INSERT INTO meetings (id, title, started_at, ended_at, status, recording) "
                        "VALUES ('later', 'Meeting', ?, ?, 'completed', ?)", (started + 5, started + 9, folder.name))
        for info, marked in ((None, False), ({"started": started}, True), ({"id": f"id-{folder.name}"}, True)):
            with self.subTest(info=info):
                with bm.db() as con:
                    con.execute("UPDATE meetings SET status = 'completed'")
                (folder / "meeting.json").write_text(json.dumps(info or {}))
                bm.mark_kept(folder.name, folder)
                self.assertEqual(self.row_of("later")[0], "completed")
                self.assertEqual(self.row_of(f"id-{folder.name}")[0], "failed" if marked else "completed")

    def test_a_heading_only_copy_is_nobodys_transcript(self) -> None:
        # What a stop wrote without a word in it goes when the recording is kept: left there, it
        # would be free for another meeting of that minute, or shown as the words that were saved
        bm = self.runner("heading_only")
        live = self.LIVE.partition("### You")[0] + "*(no speech detected)*\n"
        folder = self.recording(bm, live=live)
        md, _ = bm.save_transcript(folder.name, bm.live_text(folder), folder)
        self.assertTrue(md.exists())
        kept = bm.remove_recording(folder, md)
        self.assertFalse(md.exists())
        self.assertEqual(self.row_of(f"id-{folder.name}"), ("failed", None, str(kept)))

    def test_a_heading_only_copy_with_an_edit_stays_with_its_meeting(self) -> None:
        bm = self.runner("heading_edited")
        live = self.LIVE.partition("### You")[0] + "*(no speech detected)*\n"
        folder = self.recording(bm, live=live)
        md, _ = bm.save_transcript(folder.name, bm.live_text(folder), folder)
        md.write_text(live.replace("## Transcript", "My notes.\n\n## Transcript"))
        kept = bm.remove_recording(folder, md)
        self.assertIn("My notes.", md.read_text())
        self.assertEqual(self.row_of(f"id-{folder.name}"), ("failed", str(md), str(kept)))

    def test_what_a_partial_pass_heard_is_shown_for_its_own_meeting(self) -> None:
        # The live transcript heard no words, the pass a part of them. As bmeet-ctl reads it, next to
        # another meeting of that minute; also when the live copy, only a heading, cannot be removed
        from unittest.mock import patch
        bm = self.runner("partial_reader")
        ctl = load(REPO / "bmeet/bmeet-ctl", "bmeet_ctl_partial_reader_test")
        unlink = Path.unlink
        live = self.LIVE.partition("### You")[0] + "*(no speech detected)*\n"
        words = "# Speakers\n\n## Transcript\n\n### Person 1\n\n*[00:00]* hi\n"
        for i, case in enumerate(("a heading", "a heading that stays", "a heading with notes")):
            with self.subTest(case):
                minute = f"2026-10-20_160{i}"
                folder, other = self.recording(bm, minute, live=live), self.recording(bm, f"{minute}-2")
                at = int(time.mktime(time.strptime(minute, "%Y-%m-%d_%H%M")))
                with bm.db() as con:
                    con.execute("UPDATE meetings SET started_at = ?, ended_at = ? WHERE recording LIKE ?",
                                (at, int(time.time()), f"{minute}%"))
                md, _ = bm.save_transcript(minute, bm.live_text(folder), folder)
                other_md, _ = bm.save_transcript(minute, bm.live_text(other), other)
                if case == "a heading with notes":
                    md.write_text(live.replace("## Transcript", "My notes.\n\n## Transcript"))
                before = md.read_text()
                (folder / md.name).write_text(words)
                (folder / "speaker-done").write_text(json.dumps(
                    {"file": md.name, "complete": False, "sha256": sha256(words), "audio": {}}))

                def denied(path, *args, **kwargs):
                    if path == md and case == "a heading that stays":
                        raise PermissionError(1, "not allowed")
                    return unlink(path, *args, **kwargs)
                with patch.object(Path, "unlink", denied):
                    self.assertEqual(bm.speakers_ended(folder.name, md, 0), 0)
                kept = self.tmp / f"{minute}-recording"
                shown = md if case == "a heading with notes" else kept / md.name
                self.assertEqual(self.row_of(f"id-{minute}"), ("failed", str(shown), str(kept)))
                self.assertEqual((kept / md.name).read_text(), words)
                con = bm.db()
                con.row_factory = sqlite3.Row
                row = con.execute("SELECT * FROM meetings WHERE id = ?", (f"id-{minute}",)).fetchone()
                con.close()
                self.assertEqual(ctl.kept_meeting_md(row), str(shown))
                self.assertEqual(self.run_cmd("export", f"id-{minute}").stdout, shown.read_text())
                self.assertEqual(md.read_text() if md.exists() else None, None if case == "a heading" else before)
                # (what is there although it is nobody's transcript is named in the kept recording)
                self.assertEqual(json.loads((kept / "live-copy").read_text())["file"], str(md))
                if case != "a heading that stays":
                    pairs = ctl.pair_mds([("other", at, "Meeting", int(time.time()))], claimed=[str(shown)])
                    self.assertEqual(pairs, {"other": str(other_md)})

    # -- a resume's check of its tracks

    def resumed(self, bm) -> tuple[Path, str]:
        """A meeting resumed into part 2, whose microphone failed: its recording, its check's token."""
        from unittest.mock import patch
        folder = self.recording(bm)
        (self.run_dir / "meeting-toggle.started").write_text(f"{folder.name}\n")
        set_state(self.run_dir / "meeting_state", "paused")
        tokens = []
        with patch.object(bm.subprocess, "Popen", lambda argv, **_: tokens.append(argv[-1])):
            bm.pause(resume=True)
        (folder / "part-2.start").write_text("1\n")
        (folder / "part-2.tracks").write_text("mic failed: gone\nremote started\n")
        return folder, tokens[0]

    def test_a_pause_while_a_check_writes_its_log_ends_it(self) -> None:
        from unittest.mock import patch
        for i, paused in enumerate((True, False)):
            with self.subTest(paused=paused):
                bm = self.runner(f"logged_check_{i}")
                if (old := bm.AUDIO_ROOT / "2026-10-20_1147").exists():
                    shutil.rmtree(old)
                    (self.tmp / "index.db").unlink()
                folder, token = self.resumed(bm)
                said, logged = [], []

                def log(message):
                    logged.append(message)
                    if paused and message.startswith("part-2 of "):
                        bm.pause(resume=False)
                with patch.object(bm, "log", log), \
                        patch.object(bm, "notify", lambda title, body="", ok=True: said.append((title, ok))):
                    self.assertEqual(bm.tracks_check(folder.name, 2, token), 0)
                self.assertEqual(len([m for m in logged if m.startswith("part-2 of ")]), 1)
                self.assertEqual(said, [] if paused else [("Meeting resumed: your microphone is not recording", False)])

    def test_a_pause_waits_for_a_warning_that_is_being_sent_but_not_for_long(self) -> None:
        # What was sent was so then; and a BMeet.app that does not answer holds up no command
        import threading
        from unittest.mock import patch
        for i, answers in enumerate((True, False)):
            with self.subTest(answers=answers):
                bm = self.runner(f"sent_check_{i}")
                if (old := bm.AUDIO_ROOT / "2026-10-20_1147").exists():
                    shutil.rmtree(old)
                    (self.tmp / "index.db").unlink()
                folder, token = self.resumed(bm)
                codes, states = [], []
                pause = threading.Thread(target=lambda: codes.append(bm.main(["pause"])))

                def notify(title, body="", ok=True):
                    pause.start()
                    pause.join(0.3 if answers else 30)
                    states.append(bm.meeting_state())
                with patch.object(bm, "notify", notify):
                    self.assertEqual(bm.tracks_check(folder.name, 2, token), 0)
                    pause.join(30)
                self.assertEqual(states, ["recording" if answers else "paused"])
                self.assertEqual((codes, bm.meeting_state()), ([0], "paused"))

    def test_a_resume_does_not_wait_for_an_earlier_check(self) -> None:
        # The first check is stopped dead (it answers no signal): a pause and a resume go on
        self.env.update(FAKE_NO_TRACKS="1", BMEET_TRACKS_WAIT="30")
        bm = self.runner("rapid_resume")
        folder = self.recording(bm)
        (self.run_dir / "meeting-toggle.started").write_text(f"{folder.name}\n")
        set_state(self.run_dir / "meeting_state", "paused")
        from unittest.mock import patch
        started = []
        with patch.object(bm, "unit_active", lambda name: name.startswith("bmeet-tracks")), \
                patch.object(bm, "unit_stop", side_effect=AssertionError("waited for the earlier check")), \
                patch.object(bm.subprocess, "Popen", lambda argv, **_: started.append(argv)):
            for _ in range(2):
                self.assertEqual(bm.pause(resume=True), 0)
                self.assertEqual(bm.pause(resume=False), 0)
        self.assertEqual(len(started), 2)

    def checked(self, bm, folder: Path, part: int, token: str, meanwhile=lambda: None) -> list[tuple[str, bool]]:
        """tracks_check() of `part`, whose microphone failed, with `meanwhile` done while it waits
        for the recorder to say so: what it notified."""
        from unittest.mock import patch
        said = []

        def wait(_seconds):
            meanwhile()
            (folder / f"part-{part}.start").write_text("1\n")
            (folder / f"part-{part}.tracks").write_text("mic failed: gone\nremote started\n")
        with patch.object(bm.time, "sleep", wait), patch.object(bm, "unit_active", lambda name: True), \
                patch.object(bm, "notify", lambda title, body="", ok=True: said.append((title, ok))):
            self.assertEqual(bm.tracks_check(folder.name, part, token), 0)
        return said

    def test_a_check_that_is_out_of_date_says_nothing(self) -> None:
        bm = self.runner("late_check")
        from unittest.mock import patch
        folder = self.recording(bm)
        (self.run_dir / "meeting-toggle.started").write_text(f"{folder.name}\n")
        tokens = []

        def resume() -> str:
            with patch.object(bm.subprocess, "Popen", lambda argv, **_: tokens.append(argv[-1])):
                bm.pause(resume=True)
            return tokens[-1]

        def ends_it() -> None:
            set_state(self.run_dir / "meeting_state", "idle")

        def pauses_and_resumes() -> None:
            bm.pause(resume=False)
            resume()
        warned = [("Meeting resumed: your microphone is not recording", False)]
        for what, meanwhile, said in (("nothing", lambda: None, warned), ("a pause", lambda: bm.pause(resume=False), []),
                                      ("a resume while it records", lambda: bm.pause(resume=True), warned),
                                      ("a stop", ends_it, []), ("another resume", pauses_and_resumes, [])):
            with self.subTest(meanwhile=what):
                for f in folder.glob("part-2*"):
                    f.unlink()
                set_state(self.run_dir / "meeting_state", "paused")
                self.assertEqual(self.checked(bm, folder, 2, resume(), meanwhile), said)

    def test_a_stop_ends_the_check_of_a_resume(self) -> None:
        # (the next meeting of that minute can have the same recording name)
        self.started()
        check = self.run_dir / "tracks-check"
        for action in ("pause", "resume"):
            self.assertEqual(self.run_cmd(action).returncode, 0)
        self.assertTrue(check.exists())
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.assertFalse(check.exists())

    def test_a_pause_the_recorder_did_not_see_hides_no_failure(self) -> None:
        # Pause and resume within one look of the recorder at the state: it goes on with part 2, and
        # part 3 never comes. The check of part 2 was out of date by then; the last one speaks for it
        bm = self.runner("unseen_pause")
        from unittest.mock import patch
        folder = self.recording(bm)
        (self.run_dir / "meeting-toggle.started").write_text(f"{folder.name}\n")
        for n, mic in ((1, "mic started"), (2, "mic failed: gone")):
            (folder / f"part-{n}.start").write_text("1\n")
            (folder / f"part-{n}.tracks").write_text(f"{mic}\nremote started\n")
        set_state(self.run_dir / "meeting_state", "paused")
        tokens, said = [], []
        with patch.object(bm.subprocess, "Popen", lambda argv, **_: tokens.append(argv[-1])):
            bm.pause(resume=True)
        with patch.object(bm, "TRACKS_WAIT", 0.2), patch.object(bm, "unit_active", lambda name: True), \
                patch.object(bm, "notify", lambda title, body="", ok=True: said.append((title, ok))):
            bm.tracks_check(folder.name, 3, tokens[0])
        self.assertEqual(said, [("Meeting resumed: your microphone is not recording", False)])

    # -- a meeting whose end was never written (#39)

    def open_row(self, bm, mid: str, recording: str | None, status: str = "recording") -> None:
        with bm.db() as con:
            con.execute("INSERT INTO meetings (id, title, started_at, status, recording) VALUES (?, 'M', 1000, ?, ?)",
                        (mid, status, recording))

    def ended(self, mid: str) -> tuple:
        con = sqlite3.connect(self.tmp / "index.db")
        try:
            return con.execute("SELECT status, ended_at FROM meetings WHERE id = ?", (mid,)).fetchone()
        finally:
            con.close()

    def test_cleanup_ends_a_meeting_the_mac_quit_in(self) -> None:
        # A restart: the RAM disk went with it, and the runtime folder still says "recording"
        bm = self.runner("abandoned")
        self.open_row(bm, "gone", "2026-10-20_0900")
        self.open_row(bm, "older", None, "paused")
        for state in ("recording", "paused", "idle"):
            with self.subTest(state=state):
                with bm.db() as con:
                    con.execute("UPDATE meetings SET ended_at = NULL, status = 'recording'")
                self.run_dir.mkdir(parents=True, exist_ok=True)
                (self.run_dir / "meeting-toggle.started").write_text("2026-10-20_0900\n")
                set_state(self.run_dir / "meeting_state", state)
                self.assertEqual(self.run_cmd("cleanup").returncode, 0)
                self.assertEqual(self.ended("gone"), ("interrupted", 1000))
                self.assertEqual(self.ended("older"), ("interrupted", 1000))
                self.assertEqual(self.state(), "idle")

    def test_cleanup_leaves_a_meeting_that_goes_on(self) -> None:
        self.started()
        for action in ("cleanup", "pause", "cleanup", "resume", "cleanup"):
            self.assertEqual(self.run_cmd(action).returncode, 0)
        [row] = json.loads(self.run_cmd("list").stdout)
        self.assertEqual((row["status"], row["ended_at"]), ("recording", None))
        self.assertEqual(self.state(), "recording")
        self.assertEqual(self.run_cmd("stop").returncode, 0)

    def test_cleanup_leaves_a_meeting_still_to_be_saved(self) -> None:
        # Its recording is there: a stop cut short, or a recorder killed with everything around it
        bm = self.runner("to_be_saved")
        folder = self.recording(bm, row=False)
        self.open_row(bm, "saving", folder.name)
        (self.run_dir / "meeting-toggle.started").write_text(f"{folder.name}\n")
        for state in ("idle", "recording", "paused"):
            with self.subTest(state=state):
                set_state(self.run_dir / "meeting_state", state)
                self.assertEqual(self.run_cmd("cleanup").returncode, 0)
                self.assertEqual(self.ended("saving"), ("recording", None))
                self.assertTrue((folder / "part-1-mic.wav").exists())

    def test_cleanup_leaves_the_row_of_a_running_pass(self) -> None:
        # (its stop could not write the index)
        self.env["FAKE_PASS_HOLD"] = str(self.tmp / "hold")
        folder = self.started()
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.wait_for(lambda: (self.tmp / "hold.ready").exists())
        with sqlite3.connect(self.tmp / "index.db") as con:
            con.execute("UPDATE meetings SET ended_at = NULL, status = 'recording'")
        con.close()
        self.assertEqual(self.run_cmd("cleanup").returncode, 0)
        [row] = json.loads(self.run_cmd("list").stdout)
        self.assertEqual((row["status"], row["ended_at"]), ("recording", None))
        self.assertTrue(folder.exists())
        (self.tmp / "hold").touch()
        self.settled()

    def test_a_start_leaves_the_row_of_a_running_pass(self) -> None:
        # (its stop could not write the index; and its marker is gone already, as speakers-ended leaves it)
        self.env["FAKE_PASS_HOLD"] = str(self.tmp / "hold")
        folder = self.started()
        mid = json.loads((folder / "meeting.json").read_text())["id"]
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.wait_for(lambda: (self.tmp / "hold.ready").exists())
        with sqlite3.connect(self.tmp / "index.db") as con:
            con.execute("UPDATE meetings SET ended_at = NULL, status = 'recording'")
        con.close()
        (folder / "speaker-pass").unlink()
        self.started()
        row, there = self.ended(mid), (folder / "part-1-mic.wav").exists()
        (self.tmp / "hold").touch()
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.settled()
        self.assertEqual((row, there), (("recording", None), True))

    def test_a_pass_that_is_about_to_run_is_left_alone(self) -> None:
        # Its marker is there, its unit is not seen yet, and its stop could not write the index.
        # An abandoned meeting that had the same recording name is not the one it works on
        bm = self.runner("starting_pass")
        units = self.run_dir / "units"
        units.mkdir(parents=True, exist_ok=True)
        cases = [(command, pid) for command in ("cleanup", "start") for pid in ("none yet", "half written", "an earlier one")]
        for i, (command, pid) in enumerate(cases):
            with self.subTest(command=command, pid=pid):
                folder = self.recording(bm, f"2026-10-20_150{i}", whole=None, row=False)
                mid, marker = f"id-{folder.name}", folder / "speaker-pass"
                self.open_row(bm, mid, folder.name)
                self.open_row(bm, f"abandoned-{i}", folder.name)
                marker.write_text("a.md\n")
                pid_file = units / f"bmeet-speakers-{folder.name}.pid"
                if pid != "none yet":
                    pid_file.write_text("" if pid == "half written" else "999999999\n")
                    os.utime(pid_file, (1, 1) if pid == "an earlier one" else None)
                files = {f.name: f.read_bytes() for f in folder.iterdir()}
                if command == "start":
                    self.started()
                else:
                    self.assertEqual(self.run_cmd(command).returncode, 0)
                left = {f.name: f.read_bytes() for f in folder.iterdir()} if folder.is_dir() else {}
                rows = self.ended(mid), self.ended(f"abandoned-{i}")
                pid_file.unlink(missing_ok=True)
                if command == "start":
                    self.assertEqual(self.run_cmd("stop").returncode, 0)
                    self.settled()
                self.assertEqual(left, files)
                self.assertEqual(rows, (("recording", None), ("interrupted", 1000)))
                os.utime(marker, (2, 2))   # (it never came to run: a crash)
                self.assertEqual(self.run_cmd("cleanup").returncode, 0)
                self.assertEqual(self.ended(mid), ("failed", 1000))
                self.assertTrue((self.tmp / f"{folder.name}-recording/part-1-mic.wav").exists())

    def test_an_abandoned_recording_that_is_kept_can_be_renamed(self) -> None:
        bm = self.runner("abandoned_kept")
        folder = self.recording(bm, whole=None, row=False)
        self.open_row(bm, f"id-{folder.name}", folder.name)
        self.assertEqual(self.run_cmd("cleanup").returncode, 0)
        kept = self.tmp / f"{folder.name}-recording"
        self.assertTrue((kept / "part-1-mic.wav").exists())
        self.assertEqual(self.ended(f"id-{folder.name}"), ("failed", 1000))

    def test_live_and_speaker_pass_broken_keep_the_recording(self) -> None:
        # one broken dependency (ffmpeg, the Whisper model) stops both, the pass before its
        # meeting code: status 1, and no notification of npu-transcribe's own
        self.keeps_its_recording(FAKE_LIVE_BROKEN="1", FAKE_PASS_EARLY="1")

    def test_a_crashed_pass_with_no_live_text_keeps_the_recording(self) -> None:
        self.keeps_its_recording(FAKE_LIVE_NONE="1", FAKE_PASS_KILLED="1")

    def test_a_failed_pass_with_no_live_text_keeps_the_recording(self) -> None:
        self.keeps_its_recording(FAKE_LIVE_NONE="1", FAKE_PASS_FAIL="1")

    def test_a_broken_live_transcript_with_speakers_off_keeps_the_recording(self) -> None:
        self.keeps_its_recording("off", FAKE_LIVE_BROKEN="1")

    @unittest.skipIf(os.geteuid() == 0, "root writes anywhere")
    def test_a_recording_no_folder_takes_stays_and_outlives_cleanups(self) -> None:
        # Neither the meetings folder nor the one next to the index can be written: live.md and
        # the audio stay where they are, marked kept, and nothing that cleans up deletes them
        locked, spare = self.tmp / "locked", self.tmp / "spare"
        locked.mkdir()
        locked.chmod(0o500)
        spare.mkdir()
        self.env.update(VOXTYPE_MEETING_DIR=str(locked / "Meetings"), BMEET_MEETING_DB=str(spare / "index.db"))
        folder = self.started()
        spare.chmod(0o500)
        r = self.run_cmd("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertTrue((folder / "kept").exists())
        self.assertIn("hello", (folder / "live.md").read_text())
        [body] = self.bodies("Meeting transcript NOT saved")
        self.assertIn(f"The meeting recording is kept in {folder}.", body)
        spare.chmod(0o700)
        # the next meeting's start and its speaker pass, and a cleanup, leave it
        other = self.started()
        self.assertNotEqual(other, folder)
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.wait_for(lambda: not other.exists())
        self.assertEqual(self.run_cmd("wait-and-cleanup", other.name).returncode, 0)
        self.assertEqual(self.run_cmd("cleanup").returncode, 0)
        self.assertTrue((folder / "part-1-mic.wav").exists())
        self.assertTrue((folder / "live.md").exists())

    def test_in_person_without_a_microphone_does_not_start(self) -> None:
        # The microphone is all an in-person meeting records: one that did not start is no meeting
        self.env["FAKE_MIC_FAIL"] = "no microphone"
        r = self.run_cmd("start", "--in-person")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(self.state(), "idle")
        self.assertFalse((self.run_dir / "meeting-toggle.started").exists())
        self.assertFalse((self.run_dir / "recording").exists())
        self.assertEqual([p for p in (self.run_dir / "meeting-audio").iterdir() if not p.name.startswith(".")], [])
        self.assertFalse((self.run_dir / "units/bmeet-meeting-audio.pid").exists())
        self.assertFalse((self.run_dir / "units/bmeet-live.pid").exists())
        self.assertEqual(self.notes(), [("Meeting NOT started", False)])
        self.assertIn("System Settings → Sound", self.bodies("Meeting NOT started")[0])
        # no row: none for the window to pair with the transcript of a meeting started again in that
        # minute, and its title stays free for that one
        self.assertEqual(self.rows(), [])
        self.env.pop("FAKE_MIC_FAIL")
        self.started("--in-person")
        [listed] = json.loads(self.run_cmd("list").stdout)
        self.assertFalse(listed["title"].endswith(" (2)"), listed["title"])
        self.assertEqual(self.run_cmd("stop").returncode, 0)

    def test_online_without_a_microphone_says_so(self) -> None:
        # The other side of the call still records: the meeting starts, and says what it lacks
        self.env["FAKE_MIC_FAIL"] = "no microphone"
        r = self.run_cmd("start")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state(), "recording")
        self.assertEqual(self.notes(), [("Meeting started: your microphone is not recording", False)])
        self.assertIn("Only the other side of the call is recorded",
                      self.bodies("Meeting started: your microphone is not recording")[0])
        self.assertEqual(self.run_cmd("stop").returncode, 0)

    def test_online_without_the_other_side_says_so(self) -> None:
        self.env["FAKE_REMOTE_FAIL"] = "not allowed"
        self.assertEqual(self.run_cmd("start").returncode, 0)
        self.assertEqual(self.state(), "recording")
        self.assertEqual(self.notes(), [("Meeting started: the other side is not recording", False)])
        self.assertIn("Only your microphone is recorded", self.bodies("Meeting started: the other side is not recording")[0])
        self.assertEqual(self.run_cmd("stop").returncode, 0)

    def test_online_without_either_track_does_not_start(self) -> None:
        # (not "only the other side is recorded": it is not either)
        self.env.update(FAKE_MIC_FAIL="no microphone", FAKE_REMOTE_FAIL="not allowed")
        r = self.run_cmd("start")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(self.state(), "idle")
        self.assertEqual(self.rows(), [])
        self.assertEqual([p for p in (self.run_dir / "meeting-audio").iterdir() if not p.name.startswith(".")], [])
        self.assertEqual(self.notes(), [("Meeting NOT started", False)])
        self.assertIn("Neither the microphone nor the system audio started", self.bodies("Meeting NOT started")[0])

    def test_a_microphone_that_does_not_come_back_after_a_resume_is_mentioned(self) -> None:
        self.env["FAKE_MIC_FAIL_FROM"] = "2"
        folder = self.started("--in-person")
        self.assertEqual(self.run_cmd("pause").returncode, 0)
        self.wait_for(lambda: (self.tmp / f"paused-{folder.name}-1").exists())
        self.assertEqual(self.run_cmd("resume").returncode, 0)
        title = "Meeting resumed: your microphone is not recording"
        self.wait_for(lambda: (title, False) in self.notes(), timeout=20)
        self.assertIn("what was recorded before stays", self.bodies(title)[0])
        self.assertEqual(self.state(), "recording")          # (the meeting goes on)
        self.assertTrue((folder / "part-1-mic.wav").exists())
        self.assertEqual(self.run_cmd("stop").returncode, 0)

    def test_a_recorder_that_never_says_which_tracks_started_is_trusted(self) -> None:
        # (a bmeet-record older than part-N.tracks: the start waits TRACKS_WAIT for it, then goes on)
        self.env.update(FAKE_NO_TRACKS="1", BMEET_TRACKS_WAIT="1")
        r = self.run_cmd("start", "--in-person")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("bmeet-record did not say which tracks started", r.stderr)
        self.assertEqual(self.notes(), [("In-person meeting started", True)])
        self.assertEqual(self.run_cmd("stop").returncode, 0)

    def test_a_microphone_that_starts_is_not_mentioned(self) -> None:
        for args, title in (((), "Meeting recording started"), (("--in-person",), "In-person meeting started")):
            with self.subTest(args):
                (self.tmp / "notes.jsonl").unlink(missing_ok=True)
                self.assertEqual(self.run_cmd("start", *args).returncode, 0)
                self.assertEqual(self.notes(), [(title, True)])
                self.assertEqual(self.run_cmd("stop").returncode, 0)

    def test_a_speaker_pass_that_works_leaves_no_line(self) -> None:
        folder = self.started()
        md = Path(self.run_cmd("stop").stdout.strip())
        self.wait_for(lambda: not folder.exists())
        self.assertIn("Person 1", md.read_text())
        self.assertNotIn("Speaker pass", md.read_text())
        self.assertNotIn("Speakers not told apart", [title for title, _ in self.notes()])

    def test_a_silent_meeting_with_a_finished_pass_does_not_keep_audio(self) -> None:
        self.env.update(FAKE_LIVE_PLACEHOLDER="1", FAKE_PASS_SILENT="1")
        folder = self.started("--in-person")
        md = Path(self.run_cmd("stop").stdout.strip())
        self.settled()
        self.assertEqual(self.mds(), [md])
        self.assertEqual(self.rows(), [("completed", str(md))])
        self.assertFalse(folder.exists())
        self.assertFalse(any(not ok for _, ok in self.notes()), self.notes())

    def test_a_pass_that_writes_next_to_an_edit_does_not_keep_audio(self) -> None:
        hold = self.tmp / "pass"
        self.env["FAKE_PASS_HOLD"] = str(hold)
        folder = self.started()
        md = Path(self.run_cmd("stop").stdout.strip())
        self.wait_for(hold.with_suffix(".ready").exists)
        edited = md.read_text().replace("### You", "### Alex").replace("hello", "hello, world")
        replacement = md.with_suffix(".edited")
        replacement.write_text(edited)
        replacement.replace(md)
        hold.touch()
        self.settled()
        self.assertEqual(md.read_text(), edited)
        other = md.with_name(f"{md.stem}-speakers.md")
        self.assertIn("Person 1", other.read_text())
        self.assertEqual(self.rows(), [("completed", str(md))])
        self.assertFalse(folder.exists())
        self.assertFalse(any(not ok for _, ok in self.notes()), self.notes())

    def test_a_partial_pass_next_to_an_edit_leaves_the_row_its_own_copy(self) -> None:
        # The row names the meeting's own copy, and what the pass did hear is in the recording: a file
        # beside the copy would be free for another meeting of that minute
        hold = self.tmp / "pass"
        self.env.update(FAKE_PASS_HOLD=str(hold), FAKE_PASS_PARTIAL="1", FAKE_LIVE_PARTIAL="1")
        folder = self.started()
        md = Path(self.run_cmd("stop").stdout.strip())
        self.wait_for(hold.with_suffix(".ready").exists)
        edited = md.read_text().replace("### You", "### Alex")
        replacement = md.with_suffix(".edited")
        replacement.write_text(edited)
        replacement.replace(md)
        hold.touch()
        self.settled()
        self.assertEqual(md.read_text(), edited)
        self.assertEqual(self.mds(), [md])
        kept = self.tmp / f"{folder.name}-recording"
        self.assertIn("Person 1", (kept / md.name).read_text())
        self.assertTrue((kept / "part-1-mic.wav").exists())
        self.assertEqual(self.index_row(), ("failed", str(md), str(kept)))

    def summarize_standin(self) -> Path:
        """A bmeet-summarize that only writes down how it was called (BMEET_SUMMARIZE)."""
        stand_in = self.tmp / "fake-summarize"
        stand_in.write_text("import json, sys\nopen(sys.argv[0] + '.log', 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n")
        self.env["BMEET_SUMMARIZE"] = str(stand_in)
        return Path(str(stand_in) + ".log")

    def calls_of(self, log: Path, expected: int) -> list[list[str]]:
        """What the stand-in was called with, once `expected` calls are there (it runs detached)
        and no other can come (never a second call for one meeting)."""
        self.wait_for(lambda: log.exists() and len(log.read_text().splitlines()) >= expected)
        self.summaries_over(log)
        return [json.loads(x) for x in log.read_text().splitlines()]

    def summaries_over(self, log: Path) -> None:
        """Until no unit is left that could start a summary, and no stand-in started by one still
        runs: its log is complete."""
        self.settled()
        stand_in = str(log)[:-len(".log")]
        self.wait_for(lambda: subprocess.run(["pgrep", "-f", stand_in], capture_output=True).returncode == 1)

    def test_a_summary_is_started_once_after_the_speaker_pass(self) -> None:
        log = self.summarize_standin()
        (self.tmp / "config/bmeet/summary").write_text("claude\n")
        folder = self.started()
        md = Path(self.run_cmd("stop").stdout.strip())
        self.wait_for(lambda: not folder.exists())
        # (the pass has replaced the transcript by the time the summary is started)
        self.assertEqual(self.calls_of(log, 1), [["--auto", str(md)]])
        self.assertIn("Person 1", md.read_text())

    def test_a_summary_is_started_after_a_failed_pass_too(self) -> None:
        log = self.summarize_standin()
        (self.tmp / "config/bmeet/summary").write_text("codex\n")
        self.env["FAKE_PASS_FAIL"] = "1"
        folder = self.started()
        md = Path(self.run_cmd("stop").stdout.strip())
        self.wait_for(lambda: not folder.exists())
        self.assertEqual(self.calls_of(log, 1), [["--auto", str(md)]])
        self.assertIn("it ended with status 1", md.read_text())     # (the live copy, marked)

    def test_a_summary_is_started_at_stop_with_speakers_off(self) -> None:
        log = self.summarize_standin()
        (self.tmp / "config/bmeet/summary").write_text("anthropic\n")
        (self.tmp / "config/bmeet/speakers").write_text("off\n")
        self.started()
        md = Path(self.run_cmd("stop").stdout.strip())
        self.assertEqual(self.calls_of(log, 1), [["--auto", str(md)]])
        self.assertIn("hello", md.read_text())

    def test_nothing_runs_while_summaries_are_off(self) -> None:
        log = self.summarize_standin()
        for speakers in ("on", "off"):
            (self.tmp / "config/bmeet/speakers").write_text(speakers + "\n")
            for setting in (None, "off"):    # (no file: the default is off)
                if setting:
                    (self.tmp / "config/bmeet/summary").write_text(setting + "\n")
                folder = self.started()
                self.assertEqual(self.run_cmd("stop").returncode, 0)
                self.wait_for(lambda: not folder.exists())
        self.summaries_over(log)
        self.assertFalse(log.exists())

    def test_a_pass_that_ends_before_its_pid_is_seen_is_not_a_failure(self) -> None:
        # unit_start says False for a unit that ran and ended before it saw the unit's pid (a fast
        # pass on a busy Mac, as on CI): its `after` has run, so nothing is marked or notified.
        # One that never started is: the transcript gets the line and a notification goes out.
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        os.environ.update(self.env)
        bm = load(MACOS / "bmeet-meeting", "bmeet_meeting_fast_pass_test")
        bm.UNITS.mkdir(parents=True)
        live = ("# M\n\n## Meeting Info\n\n- **Transcribed:** as people talked (live), fake\n\n"
                "## Transcript\n\n### You\n\nhello\n")
        for ran in (True, False):
            folder, md = bm.AUDIO_ROOT / f"rec-{ran}", self.tmp / f"m-{ran}.md"
            folder.mkdir(parents=True)
            (folder / "live.md").write_text(live)
            md.write_text(live)
            prove_live(folder, md)

            def unit_start(name, cmd, after=None, nice=0, ran=ran):
                if ran and name.startswith("bmeet-speakers-"):   # (it ran and ended at once, after and all)
                    text = "# Speakers\n\n## Transcript\n\n### Alex\n\n*[00:00]* Good morning.\n"
                    md.write_text(text)
                    (folder / "speaker-done").write_text(json.dumps({"file": str(md), "sha256": sha256(text),
                                                                     "complete": True, "audio": sound_of(folder)}))
                    (bm.UNITS / f"{name}.log").write_text(f"{md}\n")
                    assert after is not None
                    subprocess.run(after, env=dict(os.environ, BMEET_UNIT_STATUS="0"), check=True, timeout=10)
                return False
            bm.unit_start = unit_start
            bm.speaker_pass(folder.name, folder, md)
            self.assertFalse(folder.exists())
            if ran:
                self.assertNotIn("Speaker pass", md.read_text())
                self.assertEqual(self.notes(), [])
            else:
                self.assertIn("- **Speaker pass:** the voices were not told apart: it could not be started",
                              md.read_text())
                self.assertEqual(self.notes(), [("Speakers not told apart", False)])

    def test_units(self) -> None:
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        os.environ.update(self.env)
        bm = load(MACOS / "bmeet-meeting", "bmeet_meeting_test")
        pid_file = self.tmp / "child.pid"
        code = ("import os, signal, time; signal.signal(signal.SIGINT, signal.SIG_IGN); "
                f"open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(60)")
        self.assertTrue(bm.unit_start("bmeet-test", [PY, "-c", code]))
        self.wait_for(lambda: pid_file.exists() and pid_file.read_text())
        child = int(pid_file.read_text())
        # its command ignores SIGINT: after the timeout, the whole unit is killed
        bm.unit_stop("bmeet-test", timeout=1)
        self.wait_for(lambda: not alive(child), 5)
        self.assertFalse((bm.UNITS / "bmeet-test.pid").exists())
        # a pid file left behind, its number now another process's: not the unit
        (bm.UNITS / "bmeet-test.pid").write_text(f"{os.getpid()}\n")
        self.assertFalse(bm.unit_active("bmeet-test"))

    def busy(self) -> int:
        return self.run_cmd("busy").returncode

    def reserve(self, pid: int, runner: Path = MACOS / "bmeet-meeting") -> int:
        """What an installer is told when it reserves BMeet for the process `pid` (bmeet-meeting reserve)."""
        return subprocess.run([PY, "-I", str(runner), "reserve", str(pid)], env=self.env, capture_output=True,
                              text=True, timeout=120).returncode

    def release(self, pid: int, runner: Path = MACOS / "bmeet-meeting") -> int:
        return subprocess.run([PY, "-I", str(runner), "release", str(pid)], env=self.env, capture_output=True,
                              text=True, timeout=120).returncode

    def cut_stop(self, where: str) -> None:
        """A stop cut short (as a Ctrl+C or a logout cuts it) where it calls `where`, a function of
        bmeet-meeting, next: run in this process, on the meeting the stand-ins record."""
        from unittest.mock import patch
        with patch.dict(os.environ, self.env):
            bm = load(MACOS / "bmeet-meeting", f"bmeet_meeting_cut_at_{where}")

            def cut(*_args, **_kwargs):
                raise KeyboardInterrupt
            with patch.object(bm, where, cut), self.assertRaises(KeyboardInterrupt):
                bm.stop()
        self.assertEqual(self.state(), "idle")

    def pass_over(self, folder: Path) -> bool:
        """Is the speaker pass of `folder` over, and its recording deleted? (A new meeting may have
        its name by then: not the transcript file its stop wrote in it.)"""
        return not (self.run_dir / f"units/bmeet-speakers-{folder.name}.pid").exists() \
            and not (folder / "transcript").exists()

    def mds(self) -> list[Path]:
        return sorted((self.tmp / "Meetings").glob("*.md"))

    def test_a_stop_cut_after_it_wrote_the_transcript_finishes_into_that_file(self) -> None:
        (self.tmp / "config/bmeet/speakers").write_text("off\n")
        folder = self.started()
        self.cut_stop("recorded_seconds")         # (the transcript is written, the index not told)
        [md] = self.mds()
        r = self.run_cmd("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), str(md))
        self.assertEqual(self.mds(), [md])         # (not a second copy under another name)
        self.assertEqual(self.rows(), [("completed", str(md))])
        self.assertFalse(folder.exists())
        self.assertEqual(self.busy(), 1)

    def test_a_stop_cut_at_the_speaker_pass_is_finished_by_the_next_start(self) -> None:
        # the index has its end time and the transcript is written; the pass has not started
        folder = self.started()
        self.cut_stop("speaker_pass")
        [md] = self.mds()
        self.assertEqual(self.busy(), 0)
        self.assertEqual(self.run_cmd("start").returncode, 0)
        self.assertTrue(folder.is_dir() or "Person 1" in md.read_text())   # (the audio was not deleted unsaved)
        self.wait_for(lambda: "Person 1" in md.read_text() and self.pass_over(folder))
        self.assertEqual(self.rows(), [("completed", str(md)), ("recording", None)])
        self.assertEqual(self.mds(), [md])
        self.assertEqual(self.run_cmd("stop").returncode, 0)

    def test_a_stop_cut_at_the_speaker_pass_with_no_live_text_keeps_the_audio(self) -> None:
        # nothing but the audio holds the meeting: the next start must not delete it
        self.env["FAKE_LIVE_NONE"] = "1"
        folder = self.started()
        self.cut_stop("speaker_pass")
        self.assertEqual(self.mds(), [])
        self.assertEqual(self.busy(), 0)
        self.assertEqual(self.run_cmd("start").returncode, 0)
        # (the pass the start finished may be over already: then its transcript is there, made from
        # that audio; until then the audio is)
        self.assertTrue(folder.is_dir() or self.mds())
        self.wait_for(lambda: len(self.mds()) == 1 and "Person 1" in self.mds()[0].read_text() and self.pass_over(folder))
        [md] = self.mds()
        self.assertEqual(self.rows(), [("completed", str(md)), ("recording", None)])
        self.assertEqual(self.run_cmd("stop").returncode, 0)

    def test_cleanup_keeps_a_recording_whose_pass_was_killed_before_it_ended(self) -> None:
        # (its unit was killed, so no `after` ran: the marker, its pid file and the audio are all that
        # is left. A marker without a pid file is, for a minute, a pass about to run)
        audio = self.run_dir / "meeting-audio"
        (self.run_dir / "units").mkdir(parents=True, exist_ok=True)
        live = "# M\n\n## Meeting Info\n\n- **Speakers:** You\n\n## Transcript\n\n### You\n\nhello\n"
        for name, md_text in (("2026-01-01_1000", None), ("2026-01-01_1100", live)):
            folder = audio / name
            folder.mkdir(parents=True)
            (folder / "part-1-mic.wav").write_bytes(track(bytes(32000)))
            (folder / "live.md").write_text(live)
            md = self.tmp / f"{name}-meeting.md"
            if md_text:
                md.write_text(md_text)
                prove_live(folder, md)
            (folder / "speaker-pass").write_text(f"{md}\n")
            (self.run_dir / f"units/bmeet-speakers-{name}.pid").write_text("999999999\n")
            (folder / "transcript").write_text(f"{md}\n")
        self.assertEqual(self.run_cmd("cleanup").returncode, 0)
        kept = self.tmp / "2026-01-01_1000-recording"
        self.assertTrue((kept / "part-1-mic.wav").exists())        # (its words are in no transcript)
        self.assertFalse((audio / "2026-01-01_1100").exists())     # (they are: it may go)
        self.assertEqual(self.notes(), [("Meeting recording kept", False)])
        self.assertIn(f"The meeting recording is kept in {kept}.", self.bodies("Meeting recording kept")[0])

    def test_a_live_transcript_without_words_does_not_count_as_saved(self) -> None:
        (self.tmp / "config/bmeet/speakers").write_text("off\n")
        self.env["FAKE_LIVE_PLACEHOLDER"] = "1"
        folder = self.started()
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        kept = self.tmp / f"{folder.name}-recording"
        self.assertTrue((kept / "part-1-mic.wav").exists())
        self.assertEqual(self.notes()[-1], ("Meeting stopped", False))
        self.assertIn(f"The meeting recording is kept in {kept}.", self.bodies("Meeting stopped")[0])

    def test_a_pass_that_ends_well_without_a_transcript_keeps_the_recording(self) -> None:
        self.keeps_its_recording(FAKE_LIVE_NONE="1", FAKE_PASS_NOTHING="1")
        [body] = self.bodies("Meeting transcript NOT saved")
        self.assertIn("The speaker pass ended without writing the transcript.", body)

    def stop_cut_short(self) -> tuple[Path, list[int]]:
        """A meeting whose stop was killed after it said "idle" and before it saved the meeting (a
        Ctrl+C, a logout): the live transcript, a stand-in, holds the stop there until told. And
        what `busy` said while the stop held meeting.lock, and once it was killed."""
        (self.tmp / "config/bmeet/speakers").write_text("off\n")
        hold = self.tmp / "hold"
        self.env["FAKE_LIVE_HOLD"] = str(hold)
        self.assertEqual(self.run_cmd("start").returncode, 0)
        folder = self.folder()
        self.wait_for(lambda: Path(f"{hold}.following").exists())
        stop = subprocess.Popen(self.cmd("stop"), env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(end_process, stop)
        self.wait_for(lambda: (folder / "live.md").exists())   # (the recorder ended: the stop waits for --live)
        self.assertEqual(self.state(), "idle")
        holder = self.run_dir / "meeting.holder"
        self.holder_seen = (holder.read_text() if holder.exists() else None, f"{stop.pid} stop\n")
        asked = [self.busy()]
        self.reserved_seen = [self.reserve(os.getpid())]   # (what an installer asking now is told)
        # (a second press while it runs: told at once, as before)
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.assertEqual(self.notes()[-1], ("Meeting start or stop already running", True))
        stop.kill()
        stop.wait(timeout=10)
        hold.touch()
        self.wait_for(lambda: (folder / "live.done").exists())
        self.env.pop("FAKE_LIVE_HOLD")
        asked.append(self.busy())
        self.reserved_seen.append(self.reserve(os.getpid()))
        self.assertEqual(list((self.tmp / "Meetings").glob("*.md")), [])
        return folder, asked

    def test_a_stop_cut_short_is_finished_by_the_next_stop(self) -> None:
        folder, _ = self.stop_cut_short()
        r = self.run_cmd("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotEqual(r.stdout.strip(), "", "the stop named no transcript: the one cut short was not finished")
        md = Path(r.stdout.strip())
        self.assertIn("hello", md.read_text())
        self.assertEqual(self.rows(), [("completed", str(md))])
        self.assertFalse(folder.exists())
        self.assertFalse((self.run_dir / "meeting-toggle.started").exists())
        self.assertIn(("Meeting transcript saved", True), self.notes())

    def test_busy_while_a_stop_saves_and_after_one_was_cut_short(self) -> None:
        # (the stop says "idle" long before it has saved: an uninstall must not go on then)
        _, asked = self.stop_cut_short()
        seen, expected = self.holder_seen         # (the stop holding meeting.lock said so)
        self.assertEqual(seen, expected)
        self.assertEqual(asked, [0, 0])
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.assertEqual(self.busy(), 1)

    def test_busy_never_takes_the_lock_a_start_needs(self) -> None:
        # a hotkey press arriving while busy asks: busy must not hold meeting.lock at that moment
        import fcntl
        from unittest.mock import patch
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "meeting.lock").touch()   # (there from the first meeting on)
        with patch.dict(os.environ, self.env):
            bm = load(MACOS / "bmeet-meeting", "bmeet_meeting_busy_probe_test")
            starts, real = [], fcntl.flock

            def flock(f, op):   # (the moment a probe holds the lock: a real start arrives)
                real(f, op)
                if not starts:
                    starts.append(subprocess.run(self.cmd("start"), env=self.env, capture_output=True, text=True))
            with patch.object(bm.fcntl, "flock", flock):
                self.assertEqual(bm.busy(), 1)
        self.assertEqual(starts, [])
        folder = self.started()           # (and a start right after it is not refused either)
        self.assertEqual(self.notes()[-1], ("Meeting recording started", True))
        self.assertEqual(self.busy(), 0)
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.settled()
        self.assertFalse(folder.exists())

    def test_busy_from_the_moment_the_lock_is_taken(self) -> None:
        # a start, stop or cleanup that holds meeting.lock and has not written meeting.holder yet:
        # here this test's own process holds it, as a runner does
        import fcntl
        self.run_dir.mkdir(parents=True, exist_ok=True)
        with open(self.run_dir / "meeting.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertFalse((self.run_dir / "meeting.holder").exists())
            self.assertEqual(self.busy(), 0)
            self.assertEqual(self.reserve(os.getpid()), 3)    # (nor is BMeet reserved in that moment)
        self.assertEqual(self.busy(), 1)
        self.assertEqual(self.reserve(os.getpid()), 0)
        self.assertEqual(self.release(os.getpid()), 0)

    def test_busy_is_not_held_by_a_process_that_only_looks_like_the_runner(self) -> None:
        # the holder line of a runner that was killed, whose process ID another program has now, one
        # whose command line names bmeet-meeting too: a process of this test's own, which ends by
        # itself when its input is closed
        self.run_dir.mkdir(parents=True, exist_ok=True)
        with subprocess.Popen([PY, "-I", "-c", "import sys; sys.stdin.read()", "bmeet-meeting", "stop"],
                              stdin=subprocess.PIPE) as other:
            (self.run_dir / "meeting.holder").write_text(f"{other.pid} stop\n")
            self.assertEqual(self.busy(), 1)
            self.assertEqual(self.reserve(os.getpid()), 0)
            self.assertEqual(self.release(os.getpid()), 0)
            other.stdin.close()
            other.wait(timeout=30)

    def test_a_stop_cut_short_is_finished_by_the_next_start(self) -> None:
        self.stop_cut_short()
        self.assertEqual(self.run_cmd("start").returncode, 0)
        mds = list((self.tmp / "Meetings").glob("*.md"))
        self.assertEqual(len(mds), 1, "no transcript: the start did not finish the stop that was cut short")
        [md] = mds
        self.assertIn("hello", md.read_text())
        self.assertEqual(self.rows(), [("completed", str(md)), ("recording", None)])
        self.assertEqual(self.state(), "recording")
        self.assertEqual(self.run_cmd("stop").returncode, 0)

    def test_busy_asks_what_the_installers_must_not_cut_short(self) -> None:
        self.assertEqual(self.busy(), 1)
        # a start, stop or cleanup holding meeting.lock says so in meeting.holder (a stop:
        # stop_cut_short); a line left by one that was killed, or naming another program, is not one
        self.run_dir.mkdir(parents=True, exist_ok=True)
        dead = subprocess.run([PY, "-I", "-c", "import os; print(os.getpid())"], capture_output=True, text=True)
        for pid in (dead.stdout.strip(), str(os.getpid())):
            (self.run_dir / "meeting.holder").write_text(f"{pid} stop\n")
            self.assertEqual(self.busy(), 1)
        (self.run_dir / "meeting.holder").unlink()
        # a speaker pass: its marker before its unit wrote its pid file, then its running unit
        name = "2026-01-01_1000"
        marker = self.run_dir / "meeting-audio" / name / "speaker-pass"
        marker.parent.mkdir(parents=True)
        marker.write_text("x.md\n")
        self.assertEqual(self.busy(), 0)
        old = time.time() - 120
        os.utime(marker, (old, old))
        self.assertEqual(self.busy(), 1)       # (left behind: no pass works on it)
        (self.run_dir / "units").mkdir(exist_ok=True)
        with subprocess.Popen([PY, "-I", "-c", "import sys; sys.stdin.read()", "run-unit", f"bmeet-speakers-{name}",
                               "--"], stdin=subprocess.PIPE) as unit:
            (self.run_dir / f"units/bmeet-speakers-{name}.pid").write_text(f"{unit.pid}\n")
            self.assertEqual(self.busy(), 0)
        self.assertEqual(self.busy(), 1)
        shutil.rmtree(marker.parent)
        # a meeting being recorded
        (self.tmp / "config/bmeet/speakers").write_text("off\n")
        self.assertEqual(self.run_cmd("start").returncode, 0)
        self.assertEqual(self.busy(), 0)
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.assertEqual(self.busy(), 1)

    # ------------------------------------------------------------ the installers' reservation
    # (the installer and the uninstaller reserve BMeet for their own process: this test's process
    # stands for one, and a reservation is asked for and given back as they do)

    def nothing_started(self) -> None:
        """A start refused while BMeet is reserved: no index row, no recording, no RAM disk."""
        self.assertFalse((self.tmp / "index.db").exists())
        self.assertFalse((self.run_dir / "meeting-audio").exists())       # (ensure_ramdisk makes it)
        self.assertFalse((self.run_dir / "meeting-toggle.started").exists())
        self.assertFalse((self.run_dir / "meeting_state").exists())

    def test_a_reservation_is_granted_only_when_nothing_would_be_lost(self) -> None:
        me = os.getpid()
        (self.tmp / "config/bmeet/speakers").write_text("off\n")
        self.assertEqual(self.reserve(me), 0)                  # (idle)
        self.assertEqual(self.release(me), 0)
        self.assertFalse((self.run_dir / "meeting.reserved").exists())
        folder = self.started("--in-person")
        self.assertEqual(self.reserve(me), 3)                  # (recorded)
        self.assertEqual(self.run_cmd("pause").returncode, 0)
        self.wait_for(lambda: (self.tmp / f"paused-{folder.name}-1").exists())
        self.assertEqual(self.reserve(me), 3)                  # (paused)
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.assertFalse(folder.exists())
        self.assertEqual(self.reserve(me), 0)                  # (saved)
        self.assertEqual(self.release(me), 0)
        # a speaker pass: its marker before its unit wrote its pid file (for PASS_GRACE)
        marker = self.run_dir / "meeting-audio/2026-01-01_1000/speaker-pass"
        marker.parent.mkdir(parents=True)
        marker.write_text("x.md\n")
        self.assertEqual(self.reserve(me), 3)
        old = time.time() - 120
        os.utime(marker, (old, old))
        self.assertEqual(self.reserve(me), 0)                  # (left by a crash: no pass works on it)
        self.assertEqual(self.release(me), 0)
        self.assertEqual(self.reserved_lines(), [])

    def reserved_lines(self) -> list[str]:
        path = self.run_dir / "meeting.reserved"
        return path.read_text().splitlines() if path.exists() else []

    def test_a_reservation_is_refused_while_a_stop_saves_and_after_one_was_cut_short(self) -> None:
        self.stop_cut_short()
        self.assertEqual(self.reserved_seen, [3, 3])           # (the stop holds meeting.lock; then unsaved)
        self.assertEqual(self.reserved_lines(), [])
        self.assertEqual(self.run_cmd("stop").returncode, 0)   # (finishes it)
        self.assertEqual(self.reserve(os.getpid()), 0)
        self.assertEqual(self.release(os.getpid()), 0)

    def test_no_meeting_starts_while_bmeet_is_reserved(self) -> None:
        (self.tmp / "config/bmeet/speakers").write_text("off\n")
        me = os.getpid()
        self.assertEqual(self.reserve(me), 0)
        for args in (("start",), ("toggle",), ("start", "--in-person"), ("toggle", "--in-person")):
            with self.subTest(args=args):
                told = len(self.notes())
                r = self.run_cmd(*args)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertEqual(self.notes()[told:], [("Meeting NOT started", False)])
                self.nothing_started()
        self.assertEqual(set(self.bodies("Meeting NOT started")),
                         {"BMeet is being updated or removed. Try again when that is done."})
        # in the interface language
        (self.tmp / "config/bmeet/interface-language").write_text("ru\n")
        self.assertEqual(self.run_cmd("start").returncode, 1)
        self.assertEqual(self.notes()[-1], ("Встреча НЕ начата", False))
        self.assertEqual(self.bodies("Встреча НЕ начата"),
                         ["BMeet сейчас обновляется или удаляется. Попробуйте снова, когда это закончится."])
        (self.tmp / "config/bmeet/interface-language").write_text("en\n")
        self.nothing_started()
        # given back: a start works
        self.assertEqual(self.release(me), 0)
        self.assertEqual(self.reserved_lines(), [])
        folder = self.started()
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.assertFalse(folder.exists())

    def test_a_reservation_counts_only_while_its_process_runs(self) -> None:
        (self.tmp / "config/bmeet/speakers").write_text("off\n")
        me = os.getpid()
        # an installer that ends without giving it back: a process of this test's own that ends
        # by itself when its input is closed
        with subprocess.Popen([PY, "-I", "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE) as other:
            self.assertEqual(self.reserve(other.pid), 0)
            self.assertEqual(self.reserve(me), 4)              # (a second one is refused)
            self.assertEqual(self.release(me), 0)              # (giving back another's changes nothing)
            self.assertEqual([line.split()[0] for line in self.reserved_lines()], [str(other.pid)])
            self.assertEqual(self.run_cmd("start").returncode, 1)
            self.nothing_started()
            other.stdin.close()
            other.wait(timeout=30)
        self.assertEqual(len(self.reserved_lines()), 1)       # (its line is left: it counts for nothing)
        self.assertEqual(self.reserve(me), 0)                  # (nor does it keep another out)
        [line] = self.reserved_lines()
        pid, start = line.split()
        self.assertEqual(pid, str(me))
        # a process ID that another program has now: this process, with a start time not its own
        (self.run_dir / "meeting.reserved").write_text(f"{me} {int(start) - 3600}\n")
        folder = self.started()
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.assertFalse(folder.exists())

    def test_a_reservation_holds_while_its_process_cannot_be_looked_up(self) -> None:
        # (ps, which says when the process that reserved BMeet started, is a stand-in here that
        # writes down what it is asked: it cannot be run, does not answer in time, exits 1 with a
        # message of its own, prints a start time with a status other than 0, says there is no such
        # process (exit 1, nothing on either output, as ps does), says another start time (exit 0).
        # Only the last two let a start in.)
        (self.tmp / "config/bmeet/speakers").write_text("off\n")
        me = os.getpid()
        self.assertEqual(self.reserve(me), 0)
        normal, asked = self.env, self.tmp / "ps-asked"
        bin_dir, empty = self.tmp / "ps-bin", self.tmp / "no-ps"
        bin_dir.mkdir()
        empty.mkdir()

        def lookup(answer: str) -> dict:
            ps = bin_dir / "ps"
            ps.write_text(f'#!/bin/bash\ncase " $* " in *" lstart= "*) printf "%s\\n" "$*" >> "{asked}"; {answer} ;; esac\n'
                          'exec /bin/ps "$@"\n')
            ps.chmod(0o755)
            asked.unlink(missing_ok=True)
            return dict(normal, PATH=f"{bin_dir}{os.pathsep}{normal['PATH']}")

        refused = (("cannot be run", ""), ("no answer in time", "exec /bin/sleep 30"),
                   ("exit 1 with a message", 'echo "ps: malloc failed" >&2; exit 1'),
                   ("a start time with status 1", 'echo "Sat Jan  1 00:00:00 2000"; exit 1'))
        for name, answer in refused:
            with self.subTest(ps=name):
                env = lookup(answer) if answer else dict(normal, PATH=str(empty))
                told = len(self.notes())
                began = time.monotonic()
                r = subprocess.run(self.cmd("start"), env=env, capture_output=True, text=True, timeout=120)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertLess(time.monotonic() - began, 15)    # (and meeting.lock no longer than that)
                self.assertIn("could not be looked up", r.stderr)
                self.assertEqual(self.notes()[told:], [("Meeting NOT started", False)])
                self.nothing_started()
                if answer:
                    self.assertEqual(asked.read_text().splitlines(), [f"-o lstart= -p {me}"])
        self.assertEqual(self.bodies("Meeting NOT started"),
                         ["BMeet is being updated or removed. Try again when that is done."] * len(refused))
        for name, answer in (("no such process", "exit 1"), ("another start time", 'echo "Sat Jan  1 00:00:00 2000"; exit 0')):
            with self.subTest(ps=name):
                self.env = lookup(answer)
                try:
                    folder = self.started()
                finally:
                    self.env = normal
                self.assertEqual(asked.read_text().splitlines(), [f"-o lstart= -p {me}"])
                self.assertEqual(self.run_cmd("stop").returncode, 0)
                self.assertFalse(folder.exists())
        self.assertEqual(self.release(me), 0)
        self.assertEqual(self.reserved_lines(), [])

    def test_a_reservation_holds_while_the_program_files_are_replaced(self) -> None:
        def program_files(at: Path) -> Path:
            (at / "macos").mkdir(parents=True)
            (at / "bmeet/app").mkdir(parents=True)
            for name in ("bmeet-meeting", "bmeetmac.py"):
                shutil.copy2(MACOS / name, at / "macos" / name)
            shutil.copy2(REPO / "bmeet/app/bmeettext.py", at / "bmeet/app/bmeettext.py")
            return at / "macos/bmeet-meeting"
        src = self.tmp / "src"
        runner = program_files(src)
        self.assertEqual(self.reserve(os.getpid(), runner), 0)
        # as an update replaces them (macos/install.sh): a new copy beside, the old one moved away
        program_files(self.tmp / ".src.new")
        src.rename(self.tmp / "src.old")
        (self.tmp / ".src.new").rename(src)
        shutil.rmtree(self.tmp / "src.old")
        r = subprocess.run([PY, "-I", str(runner), "start"], env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(self.notes(), [("Meeting NOT started", False)])
        self.nothing_started()
        self.assertEqual(self.release(os.getpid(), runner), 0)
        self.assertEqual(self.reserved_lines(), [])


@unittest.skipUnless(sys.platform == "darwin", "macOS only")
class InstallerGuard(unittest.TestCase):
    """macos/meeting-busy.sh, which the installer and the uninstaller source before they take BMeet
    down (they are not run here): what meeting_busy says for every answer of the runner's `busy`,
    and what it looks at when that answer is not a clean yes or no."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bm-"))
        self.run_dir = self.tmp / "run"
        (self.run_dir / "meeting-audio").mkdir(parents=True)
        (self.run_dir / "units").mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sh(self, script: str, python: str = "exit 1") -> subprocess.CompletedProcess:
        """`script` after sourcing meeting-busy.sh, with $PY a stand-in for the venv's Python whose
        body is `python` (it is asked `-I RUNNER busy`), and $RUN the runtime folder."""
        py = self.tmp / "python"
        py.write_text(f"#!/bin/bash\n{python}\n")
        py.chmod(0o755)
        (self.tmp / "runner").touch()
        return subprocess.run(["bash", "-c", f'set -euo pipefail; . "$1"; PY="$2"; RUN="$3"; {script}', "sh",
                               str(MACOS / "meeting-busy.sh"), str(py), str(self.run_dir)],
                              cwd=self.tmp, capture_output=True, text=True, timeout=60)

    def busy(self, python: str) -> str:
        r = self.sh('if meeting_busy "$PY" runner "$RUN"; then echo busy; else echo idle; fi', python)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_the_runners_answer_is_taken_when_it_is_yes_or_no(self) -> None:
        stamped = self.run_dir / "meeting-audio/2026-01-01_1000"
        stamped.mkdir()
        (self.run_dir / "meeting-toggle.started").write_text(f"{stamped.name}\n")
        self.assertEqual(self.busy("exit 0"), "busy")
        self.assertEqual(self.busy("exit 1"), "idle")    # (it knows the stamp better: one left by a crash)

    def test_any_other_answer_looks_at_what_a_runner_leaves(self) -> None:
        # 2: a runner older than `busy` (its usage); 126, 127: no Python to run it; a signal
        for python in ("exit 2", "exit 126", "exit 127", "kill -TERM $$"):
            with self.subTest(python=python):
                self.assertEqual(self.busy(python), "idle")
                (self.run_dir / "meeting_state").write_text("recording\n")
                self.assertEqual(self.busy(python), "busy")
                (self.run_dir / "meeting_state").write_text("idle\n")
                stamped = self.run_dir / "meeting-audio/2026-01-01_1000"
                stamped.mkdir()
                (self.run_dir / "meeting-toggle.started").write_text(f"{stamped.name}\n")
                self.assertEqual(self.busy(python), "busy")       # (a stop saving it, or one cut short)
                (self.run_dir / "meeting-toggle.started").unlink()
                self.assertEqual(self.busy(python), "idle")
                marker = stamped / "speaker-pass"
                marker.write_text("x.md\n")
                self.assertEqual(self.busy(python), "busy")       # (a pass whose unit has no pid file yet)
                pid_file = self.run_dir / f"units/bmeet-speakers-{stamped.name}.pid"
                with subprocess.Popen([PY, "-I", "-c", "import time; time.sleep(60)", "run-unit",
                                       f"bmeet-speakers-{stamped.name}", "x"]) as unit:
                    pid_file.write_text(f"{unit.pid}\n")
                    self.assertEqual(self.busy(python), "busy")   # (its pass runs)
                    unit.kill()
                self.assertEqual(self.busy(python), "idle")       # (its pass is gone: a crash left it)
                shutil.rmtree(stamped)
                pid_file.unlink()

    def test_a_marker_left_by_a_crash_does_not_count_for_ever(self) -> None:
        # (when the runner cannot say: a speaker-pass marker whose unit wrote no pid file counts for
        # as long as the runner's PASS_GRACE, and no longer)
        marker = self.run_dir / "meeting-audio/2026-01-01_1000/speaker-pass"
        marker.parent.mkdir()
        marker.write_text("x.md\n")
        for age, said in ((0, "busy"), (50, "busy"), (61, "idle"), (3600, "idle")):
            then = time.time() - age
            os.utime(marker, (then, then))
            for python in ("exit 2", "exit 127"):
                with self.subTest(age=age, python=python):
                    self.assertEqual(self.busy(python), said)
        (self.run_dir / "units/bmeet-speakers-2026-01-01_1000.pid").write_text("")   # (an empty one: the same)
        self.assertEqual(self.busy("exit 2"), "idle")
        grace = re.search(r"^PASS_GRACE = (\d+)", (MACOS / "bmeet-meeting").read_text(), re.M)
        here = re.search(r"\bpass_grace=(\d+)", (MACOS / "meeting-busy.sh").read_text())
        self.assertEqual((grace and grace[1], here and here[1]), ("60", "60"))

    def test_no_python_at_all_looks_at_what_a_runner_leaves(self) -> None:
        stamped = self.run_dir / "meeting-audio/2026-01-01_1000"
        stamped.mkdir()
        (self.run_dir / "meeting-toggle.started").write_text(f"{stamped.name}\n")
        r = self.sh('PY="$RUN/no-python"; if meeting_busy "$PY" runner "$RUN"; then echo busy; else echo idle; fi')
        self.assertEqual((r.returncode, r.stdout), (0, "busy\n"), r.stderr)

    def test_a_recording_kept_on_the_ram_disk_is_named(self) -> None:
        kept = self.run_dir / "meeting-audio/2026-01-01_1000"
        kept.mkdir()
        (kept / "kept").write_text("no space\n")
        (self.run_dir / "meeting-audio/.Trashes").mkdir()
        r = self.sh('recordings_on_ram "$RUN"')
        self.assertEqual((r.returncode, r.stdout), (0, f"{kept}\n"), r.stderr)
        shutil.rmtree(kept)
        r = self.sh('recordings_on_ram "$RUN"')
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)

    def test_missing_runner_is_not_a_clean_idle_answer(self) -> None:
        (self.run_dir / "meeting_state").write_text("recording\n")
        r = self.sh('if meeting_busy "$PY" "$RUN/missing" "$RUN"; then echo busy; else echo idle; fi')
        self.assertEqual((r.returncode, r.stdout), (0, "busy\n"), r.stderr)

    def test_uninstall_guard_names_an_unclassified_recording(self) -> None:
        audio = self.run_dir / "meeting-audio"
        folder = audio / "2026-01-01_1000"
        folder.mkdir()
        (folder / "part-1-mic.wav").write_bytes(bytes(44) + b"only audio")
        (audio / ".fseventsd").mkdir()
        r = self.sh('recordings_on_ram "$RUN"')
        self.assertEqual((r.returncode, r.stdout), (0, f"{folder}\n"), r.stderr)

    def test_waiting_ends_with_the_runners_no_or_gives_up(self) -> None:
        r = self.sh('wait_while_busy "$PY" runner "$RUN" 300 && echo done', "exit 1")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "done\n", ""))
        r = self.sh('wait_while_busy "$PY" runner "$RUN" 0 || echo "gave up"', "exit 0")
        self.assertEqual((r.returncode, r.stdout), (0, "gave up\n"), r.stderr)
        # (busy for the first answer, then not: a stop that finishes while it waits)
        r = self.sh('wait_while_busy "$PY" runner "$RUN" 300 && echo done',
                    f'[ -e "{self.tmp}/asked" ] && exit 1; touch "{self.tmp}/asked"; exit 0')
        self.assertEqual((r.returncode, r.stdout), (0, "done\n"), r.stderr)
        self.assertIn("waiting for it", r.stderr)

    def test_the_installers_ask_before_they_take_bmeet_down(self) -> None:
        # (read, not run: each asks meeting_busy first, and again, waiting, right before the step
        # that would lose a meeting; the uninstaller also refuses while a recording is kept on the RAM disk)
        uninstall = (MACOS / "uninstall.sh").read_text()
        install = (MACOS / "install.sh").read_text()
        for text in (uninstall, install):
            self.assertIn('. "$src/macos/meeting-busy.sh"', text)
        self.assertLess(uninstall.index("meeting_safe\nif meeting_busy"), uninstall.index('pkill -TERM -f "$app'))
        self.assertLess(uninstall.index('pkill -TERM -f "$app'), uninstall.index("wait_while_busy"))
        self.assertLess(uninstall.index("wait_while_busy"), uninstall.index("diskutil unmount force"))
        self.assertIn('recordings="$(recordings_on_ram "$run_dir")"', uninstall)
        self.assertLess(uninstall.index("wait_while_busy"), uninstall.index('pkill -f "$root/bin/bmeet-whisper"'))
        self.assertLess(install.index("if meeting_busy"), install.index('pkill -TERM -f "$APP'))
        self.assertLess(install.index('pkill -TERM -f "$APP'), install.index("wait_while_busy"))
        self.assertLess(install.index("wait_while_busy"), install.index('pkill -f "$ROOT/bin/bmeet-whisper serve"'))

    # ------------------------------------------------------------ the reservation, shell side

    def test_the_reservation_helpers_take_only_a_clean_answer(self) -> None:
        # (meeting_reserve and meeting_release as the scripts call them; the stand-in Python
        # records what it is asked: the reservation names the script's own process)
        asked = self.tmp / "asked"
        record = f'printf "%s\\n" "$@" >> "{asked}"; '
        for python, status in (("exit 0", 0), ("exit 3", 3), ("exit 4", 4),
                               ("exit 2", 2),     # (a runner older than the reservation: its usage)
                               ("exit 1", 2), ("exit 126", 2), ("kill -TERM $$", 2)):
            with self.subTest(reserve=python):
                asked.unlink(missing_ok=True)
                r = self.sh('s=0; meeting_reserve "$PY" runner || s=$?; echo "$s $$"', record + python)
                self.assertEqual(r.returncode, 0, r.stderr)
                got, shell = r.stdout.split()
                self.assertEqual(int(got), status)
                self.assertEqual(asked.read_text().splitlines(), ["-I", "runner", "reserve", shell])
        # giving it back: whatever the runner answers, the script goes on
        for python in ("exit 0", "exit 1", "exit 2", "kill -TERM $$"):
            with self.subTest(release=python):
                asked.unlink(missing_ok=True)
                r = self.sh('meeting_release "$PY" runner; echo "$$"', record + python)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(asked.read_text().splitlines(), ["-I", "runner", "release", r.stdout.strip()])

    def test_no_reservation_from_a_missing_or_stuck_runner(self) -> None:
        asked = self.tmp / "asked"
        for script in ('meeting_reserve "$PY" "$RUN/missing"', 'meeting_reserve "$RUN/no-python" runner'):
            with self.subTest(script=script):
                r = self.sh(f's=0; {script} || s=$?; echo "$s"', f'touch "{asked}"; exit 0')
                self.assertEqual((r.returncode, r.stdout), (0, "2\n"), r.stderr)
        r = self.sh('meeting_release "$PY" "$RUN/missing"; meeting_release "$RUN/no-python" runner; echo ok',
                    f'touch "{asked}"; exit 0')
        self.assertEqual((r.returncode, r.stdout), (0, "ok\n"), r.stderr)
        self.assertFalse(asked.exists())
        # one that does not answer is given up on after 5 seconds, each time
        began = time.monotonic()
        r = self.sh('s=0; meeting_reserve "$PY" runner || s=$?; echo "$s"; meeting_release "$PY" runner; echo ok',
                    "exec sleep 30")
        self.assertEqual((r.returncode, r.stdout), (0, "2\nok\n"), r.stderr)
        self.assertLess(time.monotonic() - began, 25)

    def test_the_reservation_helpers_with_the_runner_itself(self) -> None:
        rt = self.tmp / "rt"
        env = sealed(dict(os.environ, BMEET_RUNTIME_ROOT=str(rt), XDG_RUNTIME_DIR=str(rt), HOME=str(self.tmp / "home"),
                          XDG_CONFIG_HOME=str(self.tmp / "config"), XDG_DATA_HOME=str(self.tmp / "data"),
                          XDG_CACHE_HOME=str(self.tmp / "cache")), self.tmp / "notes.jsonl")
        reserved = rt / "bmeet/meeting.reserved"
        runner = MACOS / "bmeet-meeting"

        def shell(script: str) -> list[str]:
            r = subprocess.run(["bash", "-c", f'set -euo pipefail; . "$1"; PY="$2"; RUNNER="$3"; {script}', "sh",
                                str(MACOS / "meeting-busy.sh"), PY, str(runner)],
                               env=env, cwd=self.tmp, capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout.split()

        def runner_says(*args: str) -> int:
            return subprocess.run([PY, "-I", str(runner), *args], env=env, capture_output=True, timeout=120).returncode

        got = shell(f's=0; meeting_reserve "$PY" "$RUNNER" || s=$?; echo "$s $$"; cut -d" " -f1 "{reserved}"; '
                    f'meeting_release "$PY" "$RUNNER"; [ -e "{reserved}" ] || echo back')
        self.assertEqual(got, ["0", got[1], got[1], "back"])
        # another one holds it (this test's process): refused, and its release leaves it be
        self.assertEqual(runner_says("reserve", str(os.getpid())), 0)
        got = shell(f's=0; meeting_reserve "$PY" "$RUNNER" || s=$?; echo "$s"; meeting_release "$PY" "$RUNNER"; '
                    f'cut -d" " -f1 "{reserved}"')
        self.assertEqual(got, ["4", str(os.getpid())])
        self.assertEqual(runner_says("release", str(os.getpid())), 0)
        # a meeting is being recorded
        (rt / "bmeet/meeting_state").write_text("recording\n")
        self.assertEqual(shell('s=0; meeting_reserve "$PY" "$RUNNER" || s=$?; echo "$s"'), ["3"])
        self.assertFalse(reserved.exists())

    def test_the_scripts_own_reservation_does_not_make_bmeet_busy(self) -> None:
        # (with the runner itself, while the script holds the reservation: `busy` says idle and the
        # wait for a save returns at once - an installer does not wait for itself; a meeting being
        # recorded beside the reservation is busy all the same)
        rt = self.tmp / "rt"
        env = sealed(dict(os.environ, BMEET_RUNTIME_ROOT=str(rt), XDG_RUNTIME_DIR=str(rt), HOME=str(self.tmp / "home"),
                          XDG_CONFIG_HOME=str(self.tmp / "config"), XDG_DATA_HOME=str(self.tmp / "data"),
                          XDG_CACHE_HOME=str(self.tmp / "cache")), self.tmp / "notes.jsonl")
        script = ('s=0; meeting_reserve "$PY" "$RUNNER" || s=$?; echo "reserve $s"; '
                  's=0; "$PY" -I "$RUNNER" busy || s=$?; echo "busy $s"; '
                  's=0; meeting_busy "$PY" "$RUNNER" "$RUN" || s=$?; echo "meeting_busy $s"; '
                  'began=$SECONDS; s=0; wait_while_busy "$PY" "$RUNNER" "$RUN" 5 || s=$?; echo "wait $s $((SECONDS - began))"; '
                  'echo recording > "$RUN/meeting_state"; '
                  's=0; "$PY" -I "$RUNNER" busy || s=$?; echo "busy $s"; cut -d" " -f1 "$RUN/meeting.reserved"; '
                  'echo idle > "$RUN/meeting_state"; meeting_release "$PY" "$RUNNER"; [ -e "$RUN/meeting.reserved" ] || echo back; '
                  'echo "$$"')
        r = subprocess.run(["bash", "-c", f'set -euo pipefail; . "$1"; PY="$2"; RUNNER="$3"; RUN="$4"; {script}', "sh",
                            str(MACOS / "meeting-busy.sh"), PY, str(MACOS / "bmeet-meeting"), str(rt / "bmeet")],
                           env=env, cwd=self.tmp, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        *said, me = r.stdout.splitlines()
        self.assertEqual(said[:3], ["reserve 0", "busy 1", "meeting_busy 1"])
        self.assertIn(said[3], ("wait 0 0", "wait 0 1"))
        self.assertNotIn("waiting for it", r.stderr)
        self.assertEqual(said[4:], ["busy 0", me, "back"])

    def test_nothing_is_removed_before_the_uninstaller_reserves(self) -> None:
        # (read, not run: each step that removes something carries the marker [removes] and stands
        # after the one marked [reserve]; the runtime folder, which holds the reservation, goes last)
        text = (MACOS / "uninstall.sh").read_text()
        lines = text.splitlines()
        reserve = [n for n, line in enumerate(lines) if line.rstrip().endswith("# [reserve]")]
        removes = [n for n, line in enumerate(lines) if line.rstrip().endswith("[removes]")]
        self.assertEqual(len(reserve), 1)
        self.assertGreater(len(removes), 15)
        self.assertLess(reserve[0], min(removes))
        unmarked = [line for line in lines if not line.lstrip().startswith("#")
                    and re.search(r"(^|[\s;{(])(rm|rmdir|pkill|diskutil|hdiutil)\s", line) and "[removes]" not in line]
        self.assertEqual(unmarked, [])
        self.assertIn('rm -rf "${run_dir:?}"', lines[max(removes)])
        self.assertIn("trap 'meeting_release \"$py\" \"$runner\"' EXIT", text)
        self.assertNotIn("is not covered", text)
        for message in ("A meeting is being recorded - stop it first (⌃⌥M or bmeet-ctl meeting stop)",
                        "BMeet is still saving a meeting or telling its speakers apart - run this again in a few minutes",
                        "it finishes a meeting whose stop was cut short",
                        "A meeting recording is still on BMeet's RAM disk, which uninstalling would delete",
                        "after 5 minutes; the app and Chrome helper may already be removed"):
            self.assertIn(message, text)

    def uninstall_guard(self, reserve: str, installed: bool = True,
                        on_reserve: str = "") -> tuple[subprocess.CompletedProcess, list[str]]:
        """The uninstaller's first checks and its reservation, read from uninstall.sh (from the
        venv's Python to the EXIT trap: nothing in it removes anything) and run here as from a
        checkout (`src`) over an installed BMeet (`root`), each with a bmeet-meeting of its own.
        The installed venv's Python is a stand-in that writes down which runner it is asked what:
        `busy` is answered 1 (idle); `reserve` 0 for the checkout's runner, and `reserve` for the
        installed one, after `on_reserve`. The file `removed` stands for the first step that removes
        something. Returns the run and what was asked, as "RUNNER COMMAND" lines."""
        text = (MACOS / "uninstall.sh").read_text()
        begin = text.index('py="$root/venv/bin/python"')
        end = text.index("' EXIT\n", text.index("trap 'meeting_release")) + len("' EXIT")
        guard = text[begin:end]
        self.assertNotIn("[removes]", guard)
        self.assertNotRegex(guard, r"(^|\s)(rm|rmdir|pkill|diskutil|hdiutil)\s")
        checkout, root = self.tmp / "checkout", self.tmp / "data/bmeet"
        (checkout / "macos").mkdir(parents=True, exist_ok=True)
        (checkout / "macos/bmeet-meeting").touch()
        asked = self.tmp / "asked"
        asked.unlink(missing_ok=True)
        if installed:
            (root / "src/macos").mkdir(parents=True, exist_ok=True)
            (root / "src/macos/bmeet-meeting").touch()
            (root / "venv/bin").mkdir(parents=True, exist_ok=True)
            py = root / "venv/bin/python"
            py.write_text(f'#!/bin/bash\nprintf "%s %s\\n" "$2" "$3" >> "{asked}"\n'
                          f'case "$3" in\n'
                          f'    busy) exit 1 ;;\n'
                          f'    reserve) case "$2" in "{checkout}"/*) exit 0 ;; esac; {on_reserve or ":"}; exit {reserve} ;;\n'
                          f'esac\nexit 0\n')
            py.chmod(0o755)
        removed = self.tmp / "removed"
        removed.unlink(missing_ok=True)
        r = subprocess.run(["bash", "-c", f'set -euo pipefail; . "$1"; src="$2" root="$3" run_dir="$4"\n{guard}\ntouch "$5"',
                            "sh", str(MACOS / "meeting-busy.sh"), str(checkout), str(root), str(self.run_dir),
                            str(removed)],
                           cwd=self.tmp, capture_output=True, text=True, timeout=60)
        return r, asked.read_text().splitlines() if asked.exists() else []

    def test_the_uninstaller_asks_the_installed_runner(self) -> None:
        # (run from a checkout over an installed BMeet: the runner BMeet.app and bmeet-ctl start
        # decides, not the checkout's, which would grant the reservation; 2 is the answer of one
        # older than the reservation, as 0.12.0: the uninstaller goes on with its checks alone)
        installed = self.tmp / "data/bmeet/src/macos/bmeet-meeting"
        for answer in ("2", "0"):
            with self.subTest(reserve=answer):
                r, asked = self.uninstall_guard(answer)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertTrue((self.tmp / "removed").exists())
                self.assertEqual(asked, [f"{installed} busy", f"{installed} reserve", f"{installed} release"])
        # nothing installed: nothing to reserve and no runner asked; the runtime folder decides
        shutil.rmtree(self.tmp / "data")
        r, asked = self.uninstall_guard("0", installed=False)
        self.assertEqual((r.returncode, asked), (0, []), r.stderr)
        self.assertTrue((self.tmp / "removed").exists())
        (self.run_dir / "meeting_state").write_text("recording\n")
        r, asked = self.uninstall_guard("0", installed=False)
        self.assertEqual((r.returncode, asked), (1, []), r.stderr)
        self.assertIn("A meeting is being recorded - stop it first", r.stderr)
        self.assertFalse((self.tmp / "removed").exists())

    def test_the_uninstaller_stops_when_its_reservation_is_refused(self) -> None:
        # (3: a start or stop held meeting.lock at that instant, or a meeting started after the
        # first checks; 4: another run of the installer holds it. Nothing is removed, and there is
        # nothing to give back.)
        state = self.run_dir / "meeting_state"
        for answer, on_reserve, message in (
                ("3", "", "BMeet is still saving a meeting or telling its speakers apart - run this again in a few minutes"),
                ("3", f'echo recording > "{state}"', "A meeting is being recorded - stop it first"),
                ("4", "", "BMeet is being installed, updated or removed by another run of its installer")):
            with self.subTest(reserve=answer, on_reserve=on_reserve):
                state.unlink(missing_ok=True)
                r, asked = self.uninstall_guard(answer, on_reserve=on_reserve)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn(message, r.stderr)
                self.assertFalse((self.tmp / "removed").exists())
                self.assertEqual([line.split()[-1] for line in asked], ["busy", "reserve"])

    def reserving(self, script: str) -> subprocess.CompletedProcess:
        """`script` with a stand-in runner that answers `reserve` with the next of the statuses in
        the file reserve-answers (the last one for ever) and `busy` likewise from busy-answers; each
        question is written to the file asked."""
        python = ('printf "%s\\n" "$3" >> asked; f="$3-answers"; a="$(head -n1 "$f")"; '
                  '[ "$(wc -l < "$f")" -le 1 ] || { tail -n +2 "$f" > "$f.n"; mv "$f.n" "$f"; }; exit "$a"')
        return self.sh(script, python)

    def answers(self, reserve: str, busy: str = "1") -> None:
        (self.tmp / "reserve-answers").write_text(reserve.replace(" ", "\n") + "\n")
        (self.tmp / "busy-answers").write_text(busy.replace(" ", "\n") + "\n")

    def asked(self) -> list[str]:
        path = self.tmp / "asked"
        asked = path.read_text().split() if path.exists() else []
        path.unlink(missing_ok=True)
        return asked

    def test_the_update_reserves_once_a_save_is_done(self) -> None:
        script = 's=0; reserve_when_idle "$PY" runner "$RUN" {} || s=$?; echo "$s"'
        # granted at once; another installer holds it; a runner older than the reservation
        for reserve, status in (("0", "0"), ("4", "4"), ("2", "2"), ("127", "2")):
            with self.subTest(reserve=reserve):
                self.answers(reserve)
                r = self.reserving(script.format(300))
                self.assertEqual((r.returncode, r.stdout), (0, f"{status}\n"), r.stderr)
                self.assertEqual(self.asked(), ["reserve"])      # (nothing waited for)
        # refused while a stop saves: waited for, then granted
        self.answers("3 0", "0 1")
        r = self.reserving(script.format(300))
        self.assertEqual((r.returncode, r.stdout), (0, "0\n"), r.stderr)
        self.assertEqual(self.asked(), ["reserve", "busy", "busy", "reserve"])
        self.assertIn("waiting for it", r.stderr)
        # refused as a meeting is being recorded
        (self.run_dir / "meeting_state").write_text("recording\n")
        self.answers("3")
        r = self.reserving(script.format(300))
        self.assertEqual((r.returncode, r.stdout), (0, "1\n"), r.stderr)
        (self.run_dir / "meeting_state").write_text("idle\n")
        # still saving at the deadline; refused for as long (a start or stop that holds the lock)
        self.answers("3", "0")
        r = self.reserving(script.format(0))
        self.assertEqual((r.returncode, r.stdout), (0, "3\n"), r.stderr)
        self.answers("3", "1")
        began = time.monotonic()
        r = self.reserving(script.format(2))
        self.assertEqual((r.returncode, r.stdout), (0, "3\n"), r.stderr)
        self.assertLess(time.monotonic() - began, 20)

    def test_nothing_is_replaced_before_the_update_reserves(self) -> None:
        # (read, not run: the update reserves, after waiting for a save, before the first step that
        # replaces what a meeting runs on - each marked [replaces] - and gives it back in step 9 and
        # on its way out, also after a failure)
        text = (MACOS / "install.sh").read_text()
        lines = text.splitlines()
        [reserve] = [n for n, line in enumerate(lines) if line.rstrip().endswith("# [reserve]")]
        self.assertIn("reserve_when_idle", lines[reserve])
        replaces = [n for n, line in enumerate(lines) if line.rstrip().endswith("[replaces]")]
        self.assertGreaterEqual(len(replaces), 20)
        self.assertLess(reserve, min(replaces))
        changing = [n for n, line in enumerate(lines) if not line.lstrip().startswith("#")
                    and re.search(r"(^|[\s;{(|&])(rm|rmdir|mv|pkill|install -m|codesign|ln)\s", line)
                    and n > text[:text.index('step "Checking this Mac"')].count("\n")]   # (not the helpers above)
        self.assertLess(reserve, min(changing))
        for step in ('tar -C "$src"', "pip install", '"$py" -m venv', "swift build -c release"):
            self.assertLess(text.index("# [reserve]"), text.index(step), step)
        [release] = [n for n, line in enumerate(lines) if line.rstrip().endswith("# [release]")]
        self.assertLess(max(replaces), release)
        self.assertLess(release, text[:text.index('open "$APP" &&')].count("\n"))
        self.assertIn("meeting_release", lines[release])
        trap = text[text.index("    trap 'bmeet_exit=$?"):text.index(" EXIT\n")]
        self.assertIn('meeting_release "$BMEET_RESERVED/venv/bin/python" "$BMEET_RESERVED/src/macos/bmeet-meeting"', trap)
        for message in ("a meeting is being recorded - stop it first (⌃⌥M)",
                        "a meeting was started while this ran - stop it (⌃⌥M)",
                        "BMeet is still saving a meeting or telling its speakers apart - run this again in a few minutes",
                        "BMeet is still saving a meeting or telling its speakers apart after 5 minutes"):
            self.assertIn(message, text)

    def test_the_update_stops_when_its_reservation_is_refused(self) -> None:
        # (install.sh's own answer to reserve_when_idle in step 3, with its own note and die, read
        # from it and run here; the helper is a stand-in that writes down what it is asked. The file
        # `replaced` stands for the first step that replaces something.)
        text = (MACOS / "install.sh").read_text()
        lines = text.splitlines(keepends=True)
        note = next(line for line in lines if line.startswith("    note() {"))
        begin = next(n for n, line in enumerate(lines) if line.startswith("    die() {"))
        die = "".join(lines[begin:lines.index("    }\n", begin) + 1])
        begin = text.index("    local reserved=0\n")
        dispatch = text[begin:text.index("    esac\n", begin) + len("    esac\n")]
        self.assertNotIn("[replaces]", dispatch)
        root, replaced, asked = self.tmp / "root", self.tmp / "replaced", self.tmp / "asked"
        for answer, status, message in (
                ("0", 0, ""), ("2", 0, ""),
                ("1", 1, "a meeting was started while this ran - stop it (⌃⌥M)"),
                ("3", 1, "BMeet is still saving a meeting or telling its speakers apart after 5 minutes - run this again later"),
                ("4", 1, "BMeet is being installed, updated or removed by another run of its installer")):
            with self.subTest(answer=answer):
                replaced.unlink(missing_ok=True)
                body = (f'set -euo pipefail; . "$1"; BMEET_RESERVED=""\n'
                        f'reserve_when_idle() {{ printf "%s\\n" "$@" > "{asked}"; return {answer}; }}\n'
                        f'update() {{\n    local D="" N="" R="" LOG="$2/install.log" ROOT="$3" run_dir="$4"\n'
                        f'{note}{die}{dispatch}    echo "reserved: $BMEET_RESERVED"\n    touch "$5"\n}}\nupdate "$@"\n')
                r = subprocess.run(["bash", "-c", body, "sh", str(MACOS / "meeting-busy.sh"), str(self.tmp), str(root),
                                    str(self.run_dir), str(replaced)],
                                   cwd=self.tmp, capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, status, r.stderr)
                self.assertEqual(asked.read_text().splitlines(),     # (the installed runner, with its Python)
                                 [f"{root}/venv/bin/python", f"{root}/src/macos/bmeet-meeting", str(self.run_dir), "300"])
                self.assertEqual(replaced.exists(), status == 0)
                if status:
                    self.assertIn(message, r.stderr)
                else:
                    self.assertEqual(r.stdout, f"reserved: {root if answer == '0' else ''}\n")

    def test_the_updates_way_out_gives_the_reservation_back(self) -> None:
        # (install.sh's own EXIT trap, read from it and run here with stand-ins: the installed
        # runner, which records what it is asked, and `open`)
        text = (MACOS / "install.sh").read_text()
        trap = text[text.index("    trap 'bmeet_exit=$?"):text.index(" EXIT\n") + len(" EXIT")]
        root = self.tmp / "root"
        (root / "venv/bin").mkdir(parents=True)
        (root / "src/macos").mkdir(parents=True)
        (root / "src/macos/bmeet-meeting").touch()
        py = root / "venv/bin/python"
        py.write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" >> "{self.tmp}/asked"\n')
        py.chmod(0o755)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "open").write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" >> "{self.tmp}/opened"\n')
        (bin_dir / "open").chmod(0o755)
        for reserved, reopen, end in (("1", "", "exit 1"), ("1", "1", "exit 130"), ("1", "1", "true"), ("", "1", "exit 1")):
            with self.subTest(reserved=reserved, reopen=reopen, end=end):
                (self.tmp / "opened").unlink(missing_ok=True)
                body = (f'set -euo pipefail; . "$1"; PATH="$2:$PATH"; [ "$(command -v open)" = "$2/open" ] || exit 9; '
                        f'BMEET_RESERVED="{root if reserved else ""}"; '
                        f'BMEET_REOPEN="{"/Apps/BMeet.app" if reopen else ""}"; clean=":"; {trap}\necho "$$"; {end}')
                r = subprocess.run(["bash", "-c", body, "sh", str(MACOS / "meeting-busy.sh"), str(bin_dir)],
                                   cwd=self.tmp, capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, int(end.split()[1]) if end != "true" else 0, r.stderr)
                asked = self.asked()
                if reserved:
                    self.assertEqual(asked, ["-I", str(root / "src/macos/bmeet-meeting"), "release", r.stdout.strip()])
                else:
                    self.assertEqual(asked, [])
                opened = (self.tmp / "opened").read_text().split() if (self.tmp / "opened").exists() else []
                self.assertEqual(opened, ["-g", "/Apps/BMeet.app"] if reopen and end != "true" else [])

    # ------------------------------------------------------------ the keys, with --purge

    def keychain(self, script: str, missing: str = "", failing: str = "") -> tuple[subprocess.CompletedProcess, list[str]]:
        """`script` after sourcing meeting-busy.sh, with a stand-in `security` first on PATH that
        writes down each call and has no item for the accounts in `missing` (exit 44, as the real
        one: "could not be found") and cannot delete the ones in `failing` (exit 36, as the real one
        when it may not ask for the Keychain's password). Nothing runs unless `security` is that
        stand-in."""
        bin_dir = self.tmp / "keychain-bin"
        bin_dir.mkdir(exist_ok=True)
        calls = self.tmp / "security-calls"
        calls.unlink(missing_ok=True)
        stand_in = bin_dir / "security"
        stand_in.write_text(f'#!/bin/bash\necho "$*" >> "{calls}"\n'
                            f'case " {missing} " in *" ${{@: -1}} "*) exit 44 ;; esac\n'
                            f'case " {failing} " in *" ${{@: -1}} "*) echo "User interaction is not allowed." >&2; exit 36 ;; esac\n'
                            'exit 0\n')
        stand_in.chmod(0o755)
        r = subprocess.run(["bash", "-c", f'set -euo pipefail; . "$1"; PATH="$2:$PATH"; '
                            f'[ "$(command -v security)" = "$2/security" ] || exit 9; {script}', "sh",
                            str(MACOS / "meeting-busy.sh"), str(bin_dir)],
                           cwd=self.tmp, capture_output=True, text=True, timeout=60)
        return r, calls.read_text().splitlines() if calls.exists() else []

    def test_purge_deletes_the_three_keys(self) -> None:
        r, calls = self.keychain('forget_keys 1; echo done')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(calls, ["delete-generic-password -s com.bmeet.bmeet.summary -a anthropic",
                                 "delete-generic-password -s com.bmeet.bmeet.summary -a openai",
                                 "delete-generic-password -s com.bmeet.bmeet.slack -a bot"])
        self.assertEqual(r.stdout.splitlines(), [
            "  removed com.bmeet.bmeet.summary (anthropic) from the login Keychain",
            "  removed com.bmeet.bmeet.summary (openai) from the login Keychain",
            "  removed com.bmeet.bmeet.slack (bot) from the login Keychain", "done"])
        # a key that was never saved is no error, and the others still go
        for missing in ("openai", "anthropic openai bot"):
            with self.subTest(missing=missing):
                r, calls = self.keychain('forget_keys 1; echo done', missing)
                self.assertEqual((r.returncode, r.stderr), (0, ""))
                self.assertEqual(len(calls), 3)
                self.assertEqual([line for line in r.stdout.splitlines() if "removed" in line],
                                 [f"  removed {s} ({a}) from the login Keychain"
                                  for s, a in (("com.bmeet.bmeet.summary", "anthropic"),
                                               ("com.bmeet.bmeet.summary", "openai"),
                                               ("com.bmeet.bmeet.slack", "bot")) if a not in missing.split()])
                self.assertEqual(r.stdout.splitlines()[-1], "done")

    def test_purge_names_a_key_it_could_not_remove(self) -> None:
        # (missing: no error and not a word; any other failure: one line naming the item, never a
        # value, the others still tried, and the last lines say how to remove it by hand; mixed)
        items = (("com.bmeet.bmeet.summary", "anthropic"), ("com.bmeet.bmeet.summary", "openai"),
                 ("com.bmeet.bmeet.slack", "bot"))
        for missing, failing in (("anthropic openai bot", ""), ("", "openai"), ("anthropic", "bot"),
                                 ("", "anthropic openai bot")):
            with self.subTest(missing=missing, failing=failing):
                r, calls = self.keychain('forget_keys 1; echo done; kept_keys 1', missing, failing)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(calls, [f"delete-generic-password -s {s} -a {a}" for s, a in items])
                self.assertEqual(r.stderr.splitlines(),
                                 [f"  could not remove {s} ({a}) from the login Keychain (security: status 36)"
                                  for s, a in items if a in failing.split()])
                out = r.stdout.splitlines()
                done = out.index("done")
                self.assertEqual(out[:done], [f"  removed {s} ({a}) from the login Keychain"
                                              for s, a in items if a not in f"{missing} {failing}".split()])
                left = [f"    security delete-generic-password -s {s} -a {a}" for s, a in items if a in failing.split()]
                self.assertEqual(out[done + 1:], [
                    "  These could not be removed or confirmed in your login Keychain: delete any that are there",
                    "  in Keychain Access (search for com.bmeet.bmeet), or in Terminal:", *left] if left else [])

    def test_without_purge_the_keys_are_kept_and_security_is_not_asked(self) -> None:
        r, calls = self.keychain('forget_keys ""; kept_keys ""')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(calls, [])
        self.assertIn("Kept in your login Keychain", r.stdout)
        self.assertIn("--purge deletes them", r.stdout)
        self.assertIn("com.bmeet.bmeet.summary", r.stdout)
        self.assertIn("com.bmeet.bmeet.slack", r.stdout)
        r, calls = self.keychain('forget_keys 1; kept_keys 1')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(calls), 3)
        self.assertNotIn("Kept in", r.stdout)

    def test_the_uninstaller_forgets_the_keys_only_with_purge(self) -> None:
        # (read, not run)
        text = (MACOS / "uninstall.sh").read_text()
        lines = text.splitlines()
        self.assertIn('        --purge) purge=1 ;;', lines)
        [forget] = [n for n, line in enumerate(lines) if line.startswith('forget_keys "$purge"')]
        self.assertTrue(lines[forget].endswith("[removes]"))
        self.assertGreater(forget, [n for n, line in enumerate(lines) if line.endswith("# [reserve]")][0])
        self.assertEqual(lines[-1], 'kept_keys "$purge"')
        self.assertNotIn("/usr/bin/security", text)
        self.assertNotRegex(text, r"(^|\s)security\s")
        # --help prints the whole header, which names the keys
        helps = re.search(r"sed -n '2,(\d+)p' \"\$0\"", text)
        assert helps is not None
        last = int(helps[1])
        self.assertEqual(lines[last], "set -euo pipefail")
        self.assertIn("Keychain", "\n".join(lines[1:last]))


class RuntimeFolder(unittest.TestCase):
    def test_the_temp_folder_whatever_the_shell_says(self) -> None:
        mac = load(MACOS / "bmeetmac.py", "bmeetmac_runtime_test")
        saved = dict(os.environ)
        try:
            os.environ.pop("BMEET_RUNTIME_ROOT", None)
            os.environ["XDG_RUNTIME_DIR"] = "/tmp/run-from-a-shell"
            self.assertEqual(mac.runtime(), Path(str(mac.temp_dir()).rstrip("/")) / "bmeet")
            os.environ["BMEET_RUNTIME_ROOT"] = "/tmp/bm-tests"
            self.assertEqual(mac.runtime(), Path("/tmp/bm-tests/bmeet"))
        finally:
            os.environ.clear()
            os.environ.update(saved)

    def test_notifications_of_tests_stay_off_the_screen(self) -> None:
        # BMEET_NOTIFY_LOG: into the file; a test's runtime folder without BMeet.app: nowhere,
        # osascript is not run; with neither seal, the guard of these tests refuses
        mac = load(MACOS / "bmeetmac.py", "bmeetmac_notify_test")
        tmp = Path(tempfile.mkdtemp(prefix="bm-"))
        saved = dict(os.environ)
        no_apps_opened(self)
        try:
            os.environ.update(BMEET_RUNTIME_ROOT=str(tmp), BMEET_NOTIFY_LOG=str(tmp / "notes.jsonl"))
            mac.notify("Title", "body", ok=False)
            self.assertEqual(notes_in(tmp / "notes.jsonl"), [("Title", False)])
            del os.environ["BMEET_NOTIFY_LOG"]
            mac.notify("Not shown")                   # (no agent.sock there, and osascript would fail the test)
            self.assertEqual(len(notes_in(tmp / "notes.jsonl")), 1)
            with self.assertRaises(RuntimeError):
                sealed({}, tmp / "x")
            if mac_runtime_root():
                with self.assertRaises(RuntimeError):
                    sealed({"BMEET_RUNTIME_ROOT": mac_runtime_root()}, tmp / "x")
            with self.assertRaises(AssertionError):   # (harmless even if the guard failed)
                subprocess.run(["open", "--help"], capture_output=True)
        finally:
            os.environ.clear()
            os.environ.update(saved)
            shutil.rmtree(tmp, ignore_errors=True)


def whisper_server() -> Path | None:
    p = MACOS / ".build/release/bmeet-whisper"
    return p if os.access(p, os.X_OK) else None


@unittest.skipUnless(sys.platform == "darwin" and whisper_server(), "macOS with bmeet-whisper built")
class WhisperServer(unittest.TestCase):
    """The real bmeet-whisper, without models (its status needs none)."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bm-"))
        # (the setting from a folder of the test's own: XDG_CONFIG_HOME)
        self.env = dict(os.environ, BMEET_RUNTIME_ROOT=str(self.tmp / "run"), XDG_RUNTIME_DIR=str(self.tmp / "shell"),
                        XDG_CONFIG_HOME=str(self.tmp / "config"))
        for k in ("BMEET_UNLOAD_AFTER_SECONDS", "BMEET_WHISPER_TEST"):
            self.env.pop(k, None)
        (self.tmp / "config/bmeet").mkdir(parents=True)
        self.procs: list[subprocess.Popen] = []
        self.run_dir = self.tmp / "run/bmeet"

    def tearDown(self) -> None:
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def serve(self, *extra: str, **env: str) -> subprocess.Popen:
        """The server (env: more of its environment); what it logs goes to self.tmp/server.log."""
        with open(self.tmp / "server.log", "ab") as log:
            p = subprocess.Popen([str(whisper_server()), "serve", "--models", str(self.tmp / "models"), *extra],
                                 env=dict(self.env, **env), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=log)
        self.procs.append(p)
        return p

    def ask(self, request: dict, samples: int = 0, sock: Path | None = None) -> dict:
        """One request to the server (`samples` of silence after it, for the ops that take audio)."""
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(10)
            s.connect(str(sock or self.run_dir / "whisper.sock"))
            s.sendall(json.dumps(dict(request, samples=samples) if samples else request).encode() + b"\n"
                      + bytes(4 * samples))
            return json.loads(s.makefile("rb").readline())

    def stand_ins(self, extra: tuple[str, ...] = (), **env: str) -> subprocess.Popen:
        """The server with stand-in models (BMEET_WHISPER_TEST: they load at once, without files)."""
        p = self.serve(*extra, BMEET_WHISPER_TEST="1", **env)
        self.wait_for(self.run_dir / "whisper.pid")
        self.assertTrue(wait_until(lambda: self.ask({"op": "status"})["ok"]))
        return p

    def loaded(self) -> dict:
        return self.ask({"op": "status"})["loaded"]

    def logged(self) -> str:
        return (self.tmp / "server.log").read_text()

    def wait_for(self, path: Path) -> None:
        deadline = time.time() + 15
        while not path.exists() and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(path.exists(), path)

    def status(self, sock: Path) -> dict:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(5)
            s.connect(str(sock))
            s.sendall(b'{"op": "status"}\n')
            return json.loads(s.makefile("rb").readline())

    def test_its_runtime_folder_and_only_its_own_files_go_when_it_ends(self) -> None:
        run = self.tmp / "run/bmeet"
        main = self.serve()
        self.wait_for(run / "whisper.pid")
        self.assertEqual(self.status(run / "whisper.sock")["pid"], main.pid)
        self.assertFalse((self.tmp / "shell").exists())    # (not the XDG_RUNTIME_DIR a shell exports)
        # another server on another socket: when it ends, the first one's socket and pid file stay
        other = self.serve("--socket", str(self.tmp / "o/x.sock"))
        self.wait_for(self.tmp / "o/whisper.pid")
        self.assertEqual(self.status(self.tmp / "o/x.sock")["pid"], other.pid)   # (it answers: all set up)
        other.terminate()
        self.assertEqual(other.wait(timeout=10), 0)
        self.assertFalse((self.tmp / "o/x.sock").exists())
        self.assertFalse((self.tmp / "o/whisper.pid").exists())
        self.assertEqual((run / "whisper.pid").read_text().strip(), str(main.pid))
        self.assertEqual(self.status(run / "whisper.sock")["pid"], main.pid)
        main.terminate()
        self.assertEqual(main.wait(timeout=10), 0)
        self.assertFalse((run / "whisper.sock").exists())
        self.assertFalse((run / "whisper.pid").exists())

    def test_a_look_or_a_status_keeps_no_model(self) -> None:
        # Clients that only look whether the server is up (bmeetmac.whisper_up) or ask for its
        # status, every 0.1 s: the model still goes when unload-after (1 s here) is over
        self.stand_ins(BMEET_UNLOAD_AFTER_SECONDS="1")
        t0 = time.time()
        self.assertEqual(self.ask({"op": "load", "model": "turbo"})["device"], "TEST")
        [(key, info)] = self.loaded().items()
        self.assertEqual(key, "turbo/ane")
        self.assertLess(abs(info["since"] - t0), 5)
        end = time.monotonic() + 6
        while self.loaded() and time.monotonic() < end:
            with socket.socket(socket.AF_UNIX) as look:   # (a look, closed at once)
                look.connect(str(self.run_dir / "whisper.sock"))
            time.sleep(0.1)
        self.assertEqual(self.loaded(), {})
        self.assertIn("unloaded turbo/ane (unused for", self.logged())

    def test_unload(self) -> None:
        self.stand_ins()
        self.ask({"op": "load", "model": "turbo"})
        self.ask({"op": "load", "model": "small"})
        self.assertEqual(sorted(self.loaded()), ["small/ane", "turbo/ane"])
        self.assertEqual(self.ask({"op": "unload", "model": "small"})["unloaded"], ["small/ane"])
        self.assertEqual(sorted(self.loaded()), ["turbo/ane"])
        self.assertEqual(self.ask({"op": "unload"})["unloaded"], ["turbo/ane"])
        self.assertEqual(self.loaded(), {})
        self.assertEqual(self.ask({"op": "unload"})["unloaded"], [])

    def test_detect_among_candidates_only(self) -> None:
        # the choice among the candidates is the server's own code (stand-in models: the logits come
        # with the request): a softmax over just those, the winner among them, an unknown code
        # refused; without candidates the answer is the one meetings and files use
        self.stand_ins()
        r = self.ask({"op": "detect", "model": "turbo", "languages": ["en", "ru"], "logits": {"en": 1.0, "ru": 3.0, "de": 9.0}})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["language"], "ru")      # (German is louder, but it is not a candidate)
        self.assertEqual(sorted(r["probabilities"]), ["en", "ru"])
        self.assertAlmostEqual(sum(r["probabilities"].values()), 1.0, places=9)
        self.assertAlmostEqual(r["probabilities"]["ru"], 1 / (1 + math.exp(-2.0)), places=9)
        r = self.ask({"op": "detect", "model": "turbo", "languages": ["en", "ru"], "logits": {"en": 4.0, "ru": 3.0}})
        self.assertEqual(r["language"], "en")
        r = self.ask({"op": "detect", "model": "turbo", "languages": ["RU", "ru"], "logits": {"ru": 1.0}})
        self.assertEqual((r["language"], r["probabilities"]), ("ru", {"ru": 1.0}))   # (a repeat counts once)
        r = self.ask({"op": "detect", "model": "turbo", "languages": ["en", "xx"]})
        self.assertEqual((r["ok"], r["error"]), (False, "unknown language xx"))
        self.assertFalse(self.ask({"op": "detect", "model": "turbo", "languages": []})["ok"])
        self.assertEqual(self.ask({"op": "detect", "model": "turbo"}, samples=1600)["language"], "en")   # (as before)

    def test_the_setting_is_read_when_it_is_needed(self) -> None:
        # ~/.config/bmeet/unload-after: 60 minutes keeps the model after a transcription; changed to
        # 0 between two, it goes right after the second (no restart)
        setting = self.tmp / "config/bmeet/unload-after"
        setting.write_text("60\n")
        self.stand_ins()
        request = {"op": "transcribe", "model": "turbo", "language": "en"}
        self.assertTrue(self.ask(request, samples=1600)["ok"])
        self.assertEqual(self.ask({"op": "status"})["unload_after"], 3600)
        time.sleep(1.0)
        self.assertEqual(sorted(self.loaded()), ["turbo/ane"])
        setting.write_text("0\n")
        self.assertTrue(self.ask(request, samples=1600)["ok"])
        self.assertTrue(wait_until(lambda: self.loaded() == {}, 3), self.loaded())
        self.assertIn("unloaded turbo/ane (unload-after is 0", self.logged())

    def test_memory_pressure_releases_the_models(self) -> None:
        (self.tmp / "config/bmeet/unload-after").write_text("60\n")
        self.stand_ins()
        self.ask({"op": "load", "model": "turbo"})
        self.assertEqual(self.ask({"op": "pressure", "level": "critical"}), {"ok": True})
        self.assertTrue(wait_until(lambda: self.loaded() == {}, 3), self.loaded())
        self.assertIn("unloaded turbo/ane (memory pressure: critical)", self.logged())
        # (the test op exists only with BMEET_WHISPER_TEST: not in the server BMeet starts)
        self.serve("--socket", str(self.tmp / "o/x.sock"))
        self.wait_for(self.tmp / "o/whisper.pid")
        self.assertEqual(self.ask({"op": "pressure"}, sock=self.tmp / "o/x.sock"),
                         {"ok": False, "error": "unknown op pressure"})

    def test_a_one_off_model_does_not_take_the_install_models_time(self) -> None:
        # turbo (the install's model) keeps the whole of unload-after (10 minutes here) after a
        # transcription with small; small, used last, gets at most 3 minutes
        self.stand_ins(BMEET_UNLOAD_AFTER_SECONDS="600")
        for model in ("turbo", "small"):
            self.assertTrue(self.ask({"op": "transcribe", "model": model, "language": "en"}, samples=1600)["ok"])
        loaded = self.loaded()
        self.assertGreater(loaded["turbo/ane"]["unload_in"], 500)
        self.assertLessEqual(loaded["small/ane"]["unload_in"], 180)

    def test_it_exits_when_idle_though_asked_for_its_status(self) -> None:
        # --idle 1: no model loaded or used for a second, and only status requests: it exits
        p = self.stand_ins(extra=("--idle", "1"))
        end = time.monotonic() + 10
        while p.poll() is None and time.monotonic() < end:
            with contextlib.suppress(OSError, ValueError):
                self.ask({"op": "status"})
            time.sleep(0.2)
        self.assertEqual(p.poll(), 0)
        self.assertFalse((self.run_dir / "whisper.sock").exists())
        self.assertIn("no model loaded or used for 1 s: exiting", self.logged())


@unittest.skipUnless(importlib.util.find_spec("coremltools") and importlib.util.find_spec("numpy"),
                     "coremltools and numpy (the Mac venv's)")
class CoreMLPredict(unittest.TestCase):
    """bmeetmac.coreml_predict through coremltools' own predict() code, with a stand-in for Core ML
    that keeps the arrays it was given, as Core ML keeps a prediction's inputs (no model needed)."""

    def test_core_ml_holds_only_inputs_that_are_watched(self) -> None:
        # coremltools replaces a float16 array in the dict by a float32 copy of its own: had that
        # copy reached Core ML, nothing would have watched it, and Core ML's release on its own
        # thread could have been its last reference (the crash of 2026-11-27)
        import types
        import numpy as np
        from coremltools.models._compiled_model import CompiledMLModel
        mac = load(MACOS / "bmeetmac.py", "bmeetmac_coreml_test")

        class CoreML:   # (the proxy coremltools hands the inputs to)
            held: list = []

            def predict(self, data, state=None):
                CoreML.held = list(data.values())
                return {}
        model = types.SimpleNamespace(_proxy=CoreML())
        model.predict = lambda feed: CompiledMLModel.predict(model, feed)
        given = {"x": np.ones((2, 3), np.float16), "n": np.array([3], np.int64),
                 "y": np.arange(8, dtype=np.float32)[::2]}
        mac.coreml_predict(model, given)
        self.assertEqual([a.dtype.name for a in CoreML.held], ["float32", "int32", "float32"])
        self.assertTrue(all(a.flags.c_contiguous for a in CoreML.held))
        self.assertFalse(any(np.shares_memory(a, b) for a in CoreML.held for b in given.values()))   # (copies)
        self.assertEqual(sorted(id(a) for a in CoreML.held), sorted(mac._HELD[-1][1]))
        self.assertEqual(mac.release_coreml_inputs(), 1)   # (Core ML still holds them: kept)
        CoreML.held = []
        self.assertEqual(mac.release_coreml_inputs(), 0)   # (let go of: freed, by Python)


INSTALLED_MODELS = Path(os.environ.get("NPU_MODELS_DIR") or Path.home() / ".local/share/npu-models")


def coreml_models() -> bool:
    """The installed Core ML models (read only here), coremltools, `say` and ffmpeg: a Mac with BMeet."""
    return (sys.platform == "darwin" and importlib.util.find_spec("coremltools") is not None
            and bool(shutil.which("say")) and bool(shutil.which("ffmpeg"))
            and all((INSTALLED_MODELS / p).exists() for p in (
                "gigaam-v3-ctc-ru/model.mlmodelc", "gigaam-v3-ctc-ru/tokens.txt", "speaker-diarization/titanet.mlmodelc",
                "speaker-diarization/nemotron-3-diarization/embedder.mlmodelc",
                "speaker-diarization/nemotron-3-diarization/encoder.mlmodelc")))


# GigaAM, then the speaker models, on the Neural Engine, with a pause after each prediction that
# is longer than Core ML takes to let go of a model's inputs on its own thread (~1.2 s after the
# first prediction, measured on macOS 27): the pass of 2026-11-27 crashed in such a pause (status
# -11). Prints what it heard, how many voices, and how many predictions' inputs bmeetmac still held
# right after each prediction and after each pause (information only: it depends on macOS).
COREML_DRIVER = r'''
import importlib.machinery, importlib.util, json, sys, time
from pathlib import Path
repo, wav, pause = Path(sys.argv[1]), Path(sys.argv[2]), float(sys.argv[3])
loader = importlib.machinery.SourceFileLoader("npu_transcribe", str(repo / "transcribe/npu-transcribe"))
spec = importlib.util.spec_from_loader(loader.name, loader)
nt = importlib.util.module_from_spec(spec)
sys.modules[loader.name] = nt
loader.exec_module(nt)
samples = nt.decode_all(wav)
gigaam = nt.GigaAM(["ANE", "CPU"])
words, held = [], []
for _, block in nt.array_blocks(samples):
    words += [w.text for w in gigaam.words(block)]
    held.append(nt.bmeetmac.release_coreml_inputs())
    time.sleep(pause)
    held.append(nt.bmeetmac.release_coreml_inputs())
turns, _, _ = nt.diarize(nt.SpeakerModels(["ANE", "CPU"]), samples)
time.sleep(pause)
held.append(nt.bmeetmac.release_coreml_inputs())
print(json.dumps({"text": "".join(words), "voices": len({t.speaker for t in turns}), "device": gigaam.device,
                  "held": held}, ensure_ascii=False))
'''

SAID = [   # (two people: the second one's voice made lower with ffmpeg)
    "Добрый день, коллеги. Сегодня мы обсуждаем план работ на следующую неделю.",
    "Спасибо. Я подготовил отчет о продажах за прошлый месяц, цифры хорошие.",
    "Отлично. Тогда давайте начнем с отчета, а потом перейдем к бюджету.",
    "Хорошо. Бюджет на рекламу мы предлагаем увеличить на десять процентов.",
]


@unittest.skipUnless(coreml_models(), "a Mac with BMeet's Core ML models installed (not in CI: no models)")
class CoreMLInputs(unittest.TestCase):
    """The installed GigaAM, Nemotron and TitaNet on the Neural Engine, in processes this test
    starts and ends, on speech made with `say` (nothing is recorded or played). Local only."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bm-"))
        # (a runtime and config folder of its own: no Whisper is asked, and none of yours is touched)
        self.env = sealed(dict(os.environ, BMEET_RUNTIME_ROOT=str(self.tmp / "run"), XDG_RUNTIME_DIR=str(self.tmp / "run"),
                               XDG_CONFIG_HOME=str(self.tmp / "config"),
                               NPU_TRANSCRIBE_HISTORY=str(self.tmp / "history.jsonl")), self.tmp / "notes.jsonl")
        self.wav = self.tmp / "meeting.wav"
        self.speech(self.wav)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def speech(self, out: Path) -> None:
        """SAID, two voices taking turns, 2.5 s of quiet between them, 16 kHz mono WAV."""
        import numpy as np
        rate, pieces = 16000, []
        for i, text in enumerate(SAID):
            aiff, wav = self.tmp / f"{i}.aiff", self.tmp / f"{i}.wav"
            subprocess.run(["say", "-v", "Milena", "-o", str(aiff), text], check=True, timeout=60)
            voice = ["-af", "asetrate=16000*0.8,aresample=16000,atempo=1.25"] if i % 2 else []
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(aiff), "-ar", "16000", "-ac", "1", *voice, str(wav)],
                           check=True, timeout=60)
            with wave.open(str(wav)) as w:
                pieces += [np.frombuffer(w.readframes(w.getnframes()), "<i2"), np.zeros(int(2.5 * rate), "<i2")]
        with wave.open(str(out), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(np.concatenate(pieces).tobytes())

    def test_pauses_after_predictions_do_not_crash(self) -> None:
        r = subprocess.run([PY, "-I", "-c", COREML_DRIVER, str(REPO), str(self.wav), "3"], env=self.env,
                           capture_output=True, text=True, timeout=600)
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        out = json.loads(r.stdout.strip().splitlines()[-1])
        print(f"\n  Core ML inputs still held (after each prediction, after each pause): {out['held']}",
              file=sys.stderr)
        self.assertRegex(out["text"], "[а-яА-Я]{3}")
        self.assertGreaterEqual(out["voices"], 1)

    def test_a_speaker_pass(self) -> None:
        # npu-transcribe --meeting on an in-person recording, Russian given and no English terms:
        # GigaAM and the speaker models only (no Whisper), as the pass of 2026-11-27 ran
        folder = self.tmp / "rec"
        folder.mkdir()
        shutil.copy(self.wav, folder / "part-1-mic.wav")
        (folder / "meeting.json").write_text(json.dumps({"title": "Test", "started": int(time.time()), "in_person": True}))
        out = self.tmp / "out.md"
        r = subprocess.run([PY, "-I", str(REPO / "transcribe/npu-transcribe"), "--meeting", str(folder), "--output", str(out),
                            "--language", "ru", "--no-english-terms"], env=self.env, capture_output=True, text=True,
                           timeout=600)
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        text = out.read_text()
        self.assertIn("## Transcript", text)
        self.assertRegex(text, "[а-яА-Я]{3}")
        self.assertNotIn("bmeet-whisper", r.stderr)


@unittest.skipUnless(sys.platform == "darwin", "macOS only")
class CtlToApp(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bm-"))
        os.environ.update(BMEET_RUNTIME_ROOT=str(self.tmp), XDG_CONFIG_HOME=str(self.tmp / "config"))
        os.environ.pop("BMEET_PLATFORM", None)
        (self.tmp / "config/bmeet").mkdir(parents=True)
        (self.tmp / "config/bmeet/languages").write_text("en ru\n")
        self.server = StandIn(self.tmp / "bmeet/agent.sock", lambda req, _: {"ok": True})
        self.server.start()
        self.ctl = load(REPO / "bmeet/bmeet-ctl", "bmeet_ctl_mac_test")
        # bmeet-ctl opens BMeet.app when its control socket does not answer: here that must never
        # reach the BMeet.app of this Mac, nor a notification the screen
        no_apps_opened(self)
        sealed(dict(os.environ), self.tmp / "notes.jsonl")       # (checks BMEET_RUNTIME_ROOT)
        os.environ["BMEET_NOTIFY_LOG"] = str(self.tmp / "notes.jsonl")

    def tearDown(self) -> None:
        self.server.close()
        shutil.rmtree(self.tmp, ignore_errors=True)
        for k in ("BMEET_RUNTIME_ROOT", "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "BMEET_NOTIFY_LOG"):
            os.environ.pop(k, None)

    def test_commands(self) -> None:
        self.assertEqual(self.ctl.main(["dictate", "--clipboard"]), 0)
        self.assertEqual(self.ctl.main(["meeting", "start", "--in-person"]), 0)
        self.assertEqual(self.ctl.main(["meeting", "pause"]), 0)
        self.assertEqual(self.ctl.main(["meeting", "pause", "--in-person"]), 2)
        self.assertEqual(self.ctl.main(["lang", "toggle"]), 0)
        self.assertEqual((self.tmp / "config/bmeet/language").read_text().strip(), "ru")
        self.assertEqual(self.ctl.main(["lang", "toggle"]), 0)
        self.assertEqual((self.tmp / "config/bmeet/language").read_text().strip(), "auto")   # (the cycle: en, ru, auto)
        ops = [(r["op"], r.get("action"), r.get("clipboard"), r.get("in_person"), r.get("language"))
               for r in self.server.requests]
        self.assertEqual(ops, [("dictate", None, True, None, None), ("meeting", "start", None, True, None),
                               ("meeting", "pause", None, False, None), ("language", None, None, None, "ru"),
                               ("language", None, None, None, "auto")])

    def test_automatic_language_in_the_cycle_and_for_two_languages_only(self) -> None:
        cfg = self.tmp / "config/bmeet"
        self.assertEqual(self.ctl.main(["lang", "auto"]), 0)               # (two languages are on)
        self.assertEqual((cfg / "language").read_text().strip(), "auto")
        self.assertEqual(self.ctl.status()["language"], "auto")
        for expect in ("en", "ru", "auto"):                                # (auto, en, ru, auto)
            self.assertEqual(self.ctl.main(["lang", "toggle"]), 0)
            self.assertEqual((cfg / "language").read_text().strip(), expect)
        self.assertEqual([r["language"] for r in self.server.requests if r["op"] == "language"], ["auto", "en", "ru", "auto"])
        (cfg / "languages").write_text("ru\n")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.ctl.main(["lang", "auto"]), 1)
        self.assertIn("two or more languages", err.getvalue())
        self.assertEqual(sum(r["op"] == "language" for r in self.server.requests), 4)   # (nothing was sent)
        self.assertEqual(self.ctl.main(["lang", "xx1"]), 2)                # (still not a code)

    def test_status_reads_the_app(self) -> None:
        run = self.tmp / "bmeet"
        (run / "pid").write_text(f"{os.getpid()}\n")
        (run / "state").write_text("recording\n")
        (run / "meeting_state").write_text("idle\n")
        st = self.ctl.status()
        self.assertEqual((st["daemon"], st["dictation"], st["meeting"], st["device"]), ("active", "recording", "idle", "ANE"))
        self.assertEqual(st["languages"], ["en", "ru"])

    def test_updates_of_this_system(self) -> None:
        # BMeet for macOS's own release line: its macos-vX.Y.Z releases and macos/VERSION, not Linux's
        from unittest import mock
        mine = (MACOS / "VERSION").read_text().strip()
        major, minor, patch = (int(x) for x in mine.split("."))
        newer = f"{major}.{minor}.{patch + 1}"
        (self.tmp / "releases.json").write_text(json.dumps([
            {"tag_name": "v99.0.0", "draft": False, "prerelease": False, "html_url": "https://x/linux"},
            {"tag_name": f"macos-v{newer}", "draft": False, "prerelease": False, "html_url": "https://x/mac"}]))
        env = {"XDG_CACHE_HOME": str(self.tmp / "cache"), "XDG_DATA_HOME": str(self.tmp / "data"),
               "BMEET_RELEASES_URL": (self.tmp / "releases.json").as_uri()}
        os.environ.update(env)
        os.environ.pop("BMEET_TERMINAL", None)
        try:
            ctl = load(REPO / "bmeet/bmeet-ctl", "bmeet_ctl_mac_update_test")
            state = ctl.check_update()
            self.assertEqual(ctl.update_info(state), {"version": newer, "tag": f"macos-v{newer}",
                                                      "url": "https://x/mac", "installed": mine})
            self.assertEqual(ctl.status()["update"]["tag"], f"macos-v{newer}")
            # the Update button: Terminal runs it, from a .command file
            with mock.patch.object(ctl.subprocess, "call", return_value=0) as call:
                self.assertEqual(ctl.main(["update", "--terminal"]), 0)
            script = self.tmp / "cache/bmeet/update.command"
            call.assert_called_once_with(["open", str(script)])
            self.assertTrue(os.access(script, os.X_OK))
            self.assertIn(f"{REPO / 'bmeet/bmeet-ctl'} update;", script.read_text())
        finally:
            for k in env:
                os.environ.pop(k, None)


# curl for fetch-models: serves SOURCE, and cuts off as many calls as CUTS says (half of what is
# left, then exit 56). Every call is logged with the size its .part had.
FAKE_CURL = '''#!{py} -I
import os, sys
from pathlib import Path
here = Path(__file__).resolve().parent
out = Path(sys.argv[sys.argv.index("-o") + 1])
data = (here / "source").read_bytes()
have = out.stat().st_size if out.exists() else 0
with open(here / "calls", "a") as log:
    log.write(f"{{have}}\\n")
cuts = int((here / "cuts").read_text())
with open(out, "ab") as f:
    if cuts > 0:
        (here / "cuts").write_text(str(cuts - 1))
        f.write(data[have:have + (len(data) - have) // 2])
        sys.exit(56)
    f.write(data[have:])
'''


class ComputePlan(unittest.TestCase):
    def test_a_plan_that_cannot_be_made_is_only_reported(self) -> None:
        # (MLComputePlan: macOS 14.4 and later; whatever coremltools raises, the build goes on)
        prep = load(MACOS / "prepare-coreml", "prepare_coreml_test")
        for exc in (RuntimeError("x"), ValueError("no compute plan"), Exception("no proxy")):
            def plan(_compiled, exc=exc):
                raise exc
            prep.plan = plan
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(prep.report_plan(Path("model.mlmodelc")), 0.0)
            self.assertIn("compute plan: not available on this macOS", out.getvalue())


class FetchModels(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bm-"))
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.data = os.urandom(200_000)
        (self.bin / "source").write_bytes(self.data)
        (self.bin / "curl").write_text(FAKE_CURL.format(py=PY))
        (self.bin / "curl").chmod(0o755)
        self.file = "var1/AudioEncoder.mlmodelc/weights/weight.bin"
        (self.tmp / "m.tsv").write_text(f"revision\tabcdef0123\n{self.file}\t{len(self.data)}\t"
                                        f"{hashlib.sha256(self.data).hexdigest()}\n")
        self.env = dict(os.environ, PATH=f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fetch(self, cuts: int) -> subprocess.CompletedProcess:
        (self.bin / "cuts").write_text(str(cuts))
        return subprocess.run([PY, "-I", str(MACOS / "fetch-models"), str(self.tmp / "m.tsv"), str(self.tmp / "dest"),
                               "var1"], env=self.env, capture_output=True, text=True, timeout=60)

    def calls(self) -> list[int]:
        return [int(v) for v in (self.bin / "calls").read_text().split()]

    def test_a_cut_off_download_goes_on(self) -> None:
        r = self.fetch(cuts=1)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.tmp / "dest" / self.file).read_bytes(), self.data)
        self.assertEqual(self.calls(), [0, len(self.data) // 2])   # (the second attempt resumed)

    def test_the_next_run_goes_on_too(self) -> None:
        r = self.fetch(cuts=2)
        self.assertNotEqual(r.returncode, 0)
        part = self.tmp / "dest" / (self.file + ".part")
        self.assertTrue(part.is_file())
        kept = part.stat().st_size
        self.assertGreater(kept, 0)
        r = self.fetch(cuts=0)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.tmp / "dest" / self.file).read_bytes(), self.data)
        self.assertEqual(self.calls()[-1], kept)
        self.assertFalse(part.exists())


if __name__ == "__main__":
    unittest.main()
