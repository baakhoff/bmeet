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
- a meeting with video (with ffmpeg): bmeet-record with a stand-in for BMeet.app's window, the movie
  made of the parts, the runner around both, and BMeet.app's own code from the menu item to the
  movie (BMeet --video-check), with a painted window and sound files.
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


def tones_wav(path: Path, seconds: float, *freqs: float, rate: int = 16000) -> None:
    """Steady sines, all at the same level (0.2), in one mono WAV."""
    import numpy as np
    t = np.arange(int(seconds * rate)) / rate
    data = (sum(0.2 * np.sin(2 * np.pi * f * t) for f in freqs) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data.tobytes())


def wav_samples(path: Path):
    """A mono 16-bit WAV as floats, also one whose sizes are still open."""
    import numpy as np
    data = path.read_bytes()
    body = data[data.index(b"data") + 8:]
    return np.frombuffer(body[:len(body) // 2 * 2], "<i2") / 32768


def level(samples, freq: float, rate: int = 16000) -> float:
    """How loud the sine `freq` is in `samples` (its amplitude: 0.2 for a tones_wav one)."""
    import numpy as np
    t = np.arange(len(samples)) / rate
    window = np.hanning(len(samples))
    return float(2 * abs(np.sum(samples * window * np.exp(-2j * np.pi * freq * t))) / np.sum(window))


class HostClock:
    """mach_absolute_time, the clock of the audio's and the frames' times."""

    def __init__(self) -> None:
        import ctypes
        self.lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        self.lib.mach_absolute_time.restype = ctypes.c_uint64
        base = (ctypes.c_uint32 * 2)()
        self.lib.mach_timebase_info(base)
        self.per_second = 1e9 * base[1] / base[0]

    def now(self) -> int:
        return self.lib.mach_absolute_time()


class WindowPeer(threading.Thread):
    """BMeet.app's end of a video meeting, for bmeet-record --window: it listens on a socket, keeps
    what the recorder says (JSON lines) and, while connected, sends a steady tone as the window's
    application's sound (one packet: samples, rate, host time, then the samples as Float32)."""

    def __init__(self, path: Path, freq: float, grants: bool = True) -> None:
        super().__init__(daemon=True)
        self.freq, self.said, self.conn, self.grants = freq, [], None, grants
        self.clock, self.ended, self.sending = HostClock(), threading.Event(), threading.Lock()
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(path))
        self.sock.listen(1)

    def run(self) -> None:
        try:
            self.conn, _ = self.sock.accept()
        except OSError:
            return
        threading.Thread(target=self.play, daemon=True).start()
        with contextlib.suppress(OSError):
            for line in self.conn.makefile("rb"):
                self.said.append(json.loads(line))
                self.heard(self.said[-1])
                if self.grants:
                    self.answer(self.said[-1])
        self.ended.set()

    def heard(self, message: dict) -> None:
        """(for a stand-in that does more than listen)"""

    def answer(self, message: dict) -> None:
        if message["op"] == "hello":
            self.packet(0)
        elif message["op"] == "end":
            self.packet(self.time(message["part"], message["seconds"]))

    def time(self, part: int, at: float) -> int:
        origin = next(m["origin"] for m in self.said if (m["op"], m.get("part")) == ("part", part))
        return origin + int(at * self.clock.per_second)

    def packet(self, host: int, samples: bytes = b"") -> None:
        """Samples (Float32) heard from `host` on; without any it says something: at 0 that BMeet.app
        means this recording, else that all the sound from before `host` was sent."""
        with self.sending:
            self.conn.sendall(struct.pack("<IIQ", len(samples) // 4, 48000, host) + samples)

    def play(self) -> None:
        import numpy as np
        rate, n, sent = 48000, 2400, 0
        first = self.clock.now()
        while not self.ended.is_set():
            t = (np.arange(n) + sent) / rate
            data = (0.2 * np.sin(2 * np.pi * self.freq * t)).astype("<f4").tobytes()
            host = first + int(sent / rate * self.clock.per_second)
            try:
                self.packet(host, data)
            except OSError:
                return
            sent += n
            time.sleep(max(0.0, sent / rate - (self.clock.now() - first) / self.clock.per_second))

    def ops(self) -> list[tuple]:
        return [(m["op"], m.get("part")) for m in list(self.said)]

    def close(self) -> None:
        self.ended.set()
        for s in (self.conn, self.sock):
            if s is not None:
                with contextlib.suppress(OSError):
                    s.shutdown(socket.SHUT_RDWR)
                s.close()


class PacketPeer(WindowPeer):
    """One that sends only what the test says: samples whose first was heard at a time of a part,
    whenever they come. It answers the end of a part when the test says so too (ended_part)."""

    def play(self) -> None:
        """(nothing by itself)"""

    def answer(self, message: dict) -> None:
        if message["op"] == "hello":
            self.packet(0)

    def send(self, part: int, at: float, samples) -> None:
        self.packet(self.time(part, at), samples.astype("<f4").tobytes())

    def ended_part(self, part: int) -> None:
        wait_until(lambda: ("end", part) in self.ops())
        end = next(m["seconds"] for m in self.said if (m["op"], m.get("part")) == ("end", part))
        with contextlib.suppress(OSError):      # (a recorder that did not wait for it is gone)
            self.packet(self.time(part, end))


@unittest.skipUnless(sys.platform == "darwin" and recorder(), "macOS with bmeet-record built")
class WindowSound(unittest.TestCase):
    """bmeet-record meeting --window SOCKET --sound app|system --video DIR: a meeting whose video
    BMeet.app records. The other side is the window's application (app) or all the Mac plays
    (system), never both; without the app at the other end nothing is recorded."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bm-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        tones_wav(self.tmp / "mic.wav", 20, 440)
        tones_wav(self.tmp / "system.wav", 20, 660, 880)
        self.state, self.folder, self.video = self.tmp / "state", self.tmp / "rec", self.tmp / "video"
        self.state.write_text("recording\n")
        self.folder.mkdir()
        self.video.mkdir()

    def record(self, *args: str) -> subprocess.Popen:
        env = dict(os.environ, BMEET_RECORD_MIC_FILE=str(self.tmp / "mic.wav"),
                   BMEET_RECORD_SYSTEM_FILE=str(self.tmp / "system.wav"))
        p = subprocess.Popen([str(recorder()), "meeting", str(self.folder), "--state", str(self.state),
                              "--pointer", str(self.tmp / "recording"), *args], env=env,
                             stderr=subprocess.PIPE, text=True)
        self.addCleanup(p.stderr.close)
        self.addCleanup(end_process, p)
        return p

    def window(self, sound: str, freq: float, kind: type[WindowPeer] = WindowPeer) -> tuple[WindowPeer, subprocess.Popen]:
        peer = kind(self.tmp / "w.sock", freq)
        self.addCleanup(peer.close)
        peer.start()
        return peer, self.record("--window", str(self.tmp / "w.sock"), "--sound", sound, "--video", str(self.video))

    def tone(self, part: int, track: str) -> dict[int, float]:
        samples = wav_samples(self.folder / f"part-{part}-{track}.wav")[4800:]   # (after its first moments)
        return {f: round(level(samples, f), 3) for f in (440, 660, 880, 1000)}

    def growing(self, part: int, seconds: float = 1.5) -> None:
        self.assertTrue(wait_until(lambda: wav_info(self.folder / f"part-{part}-mic.wav")[2] > seconds * 32000),
                        f"part {part} is not recorded")

    def test_app_sound_is_the_windows_application_only(self) -> None:
        peer, p = self.window("app", 660)
        self.growing(1)
        set_state(self.state, "idle")
        self.assertEqual(p.wait(timeout=10), 0, p.stderr.read())
        self.assertEqual((self.folder / "part-1.tracks").read_text().splitlines(), ["mic started", "remote started"])
        mic, remote = self.tone(1, "mic"), self.tone(1, "remote")
        self.assertGreater(mic[440], 0.15, mic)
        self.assertGreater(remote[660], 0.15, remote)
        self.assertLess(remote[880], 0.005, remote)       # (only in what the whole Mac plays)
        self.assertLess(remote[440], 0.005, remote)
        self.assertTrue(peer.ended.wait(5))
        self.assertEqual(peer.ops(), [("hello", None), ("part", 1), ("end", 1), ("done", None)])
        self.assertEqual((peer.said[0]["video"], peer.said[0]["sound"]), (str(self.video), "app"))

    def test_system_sound_is_all_the_mac_plays_and_nothing_twice(self) -> None:
        peer, p = self.window("system", 1000)             # (what the app sends has no place here)
        self.growing(1)
        set_state(self.state, "idle")
        self.assertEqual(p.wait(timeout=10), 0, p.stderr.read())
        remote = self.tone(1, "remote")
        for freq in (660, 880):
            self.assertTrue(0.15 < remote[freq] < 0.25, remote)
        self.assertLess(remote[1000], 0.005, remote)
        self.assertEqual(peer.said[0]["sound"], "system")

    def test_a_pause_ends_the_part_and_the_window_hears_it(self) -> None:
        peer, p = self.window("app", 660)
        self.growing(1, 1.0)
        set_state(self.state, "paused")
        self.assertTrue(wait_until(lambda: ("end", 1) in peer.ops()), peer.ops())
        self.assertTrue(wait_until(lambda: wav_ended(self.folder / "part-1-remote.wav")))
        size = wav_info(self.folder / "part-1-remote.wav")
        time.sleep(1.0)                                   # (the app's sound goes on; the recording does not)
        self.assertEqual(wav_info(self.folder / "part-1-remote.wav"), size)
        self.assertFalse((self.folder / "part-2-remote.wav").exists())
        set_state(self.state, "recording")
        self.growing(2, 1.0)
        set_state(self.state, "idle")
        self.assertEqual(p.wait(timeout=10), 0, p.stderr.read())
        self.assertTrue(peer.ended.wait(5))
        self.assertEqual(peer.ops(), [("hello", None), ("part", 1), ("end", 1), ("part", 2), ("end", 2), ("done", None)])
        parts = [m for m in peer.said if m["op"] == "part"]
        gap = (parts[1]["origin"] - parts[0]["origin"]) / peer.clock.per_second
        ends = [m["seconds"] for m in peer.said if m["op"] == "end"]
        self.assertGreater(gap, ends[0] + 0.9)            # (part 2 starts anew, the pause is in no part)
        for part, seconds in ((1, ends[0]), (2, ends[1])):
            mic, remote = (wav_info(self.folder / f"part-{part}-{t}.wav")[2] / 32000 for t in ("mic", "remote"))
            self.assertLess(abs(mic - remote), 0.3)
            self.assertLess(abs(mic - seconds), 0.3)
            self.assertGreater(self.tone(part, "remote")[660], 0.15)

    def test_a_window_that_is_gone_ends_the_recording(self) -> None:
        for sound in ("app", "system"):
            with self.subTest(sound=sound):
                for f in self.folder.iterdir():
                    f.unlink()
                (self.tmp / "w.sock").unlink(missing_ok=True)
                peer, p = self.window(sound, 660)
                self.growing(1, 1.0)
                peer.close()
                self.assertEqual(p.wait(timeout=10), 1)   # (bmeet-meeting stops the meeting then, and saves it)
                self.assertIn("window", p.stderr.read())
                for track in ("mic", "remote"):
                    self.assertTrue(wav_ended(self.folder / f"part-1-{track}.wav"))
                self.assertFalse((self.tmp / "recording").exists())

    def test_without_the_app_nothing_is_recorded(self) -> None:
        p = self.record("--window", str(self.tmp / "nobody.sock"), "--sound", "app", "--video", str(self.video))
        self.assertEqual(p.wait(timeout=20), 1)
        self.assertIn("window", p.stderr.read())
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertFalse((self.tmp / "recording").exists())

    def by_hand(self) -> tuple["PacketPeer", subprocess.Popen]:
        peer = PacketPeer(self.tmp / "w.sock", 660)
        self.addCleanup(peer.close)
        peer.start()
        p = self.record("--window", str(self.tmp / "w.sock"), "--sound", "app", "--video", str(self.video))
        self.assertTrue(wait_until(lambda: ("part", 1) in peer.ops()), peer.ops())
        return peer, p

    def test_no_device_is_opened_before_the_app_agrees(self) -> None:
        # The recorder may be late: of an attempt that is over, while the next window is chosen. Until
        # BMeet.app says that it means this recording there is none, whatever else it sends.
        for sound in ("app", "system"):
            with self.subTest(sound=sound):
                (self.tmp / "w.sock").unlink(missing_ok=True)
                peer = WindowPeer(self.tmp / "w.sock", 660, grants=False)
                self.addCleanup(peer.close)
                peer.start()
                p = self.record("--window", str(self.tmp / "w.sock"), "--sound", sound, "--video", str(self.video))
                self.assertTrue(wait_until(lambda: ("hello", None) in peer.ops()))
                time.sleep(1.2)
                self.assertEqual([f.name for f in self.folder.iterdir()], [])
                peer.close()
                self.assertEqual(p.wait(timeout=10), 1)
                self.assertEqual([f.name for f in self.folder.iterdir()], [])
                self.assertEqual(peer.ops(), [("hello", None)])

    def test_an_app_that_never_answers_records_nothing(self) -> None:
        peer = WindowPeer(self.tmp / "w.sock", 660, grants=False)
        self.addCleanup(peer.close)
        peer.start()
        p = self.record("--window", str(self.tmp / "w.sock"), "--sound", "app", "--video", str(self.video))
        self.assertTrue(wait_until(lambda: p.poll() is not None, timeout=15), "it still waits, or records")
        self.assertEqual((p.returncode, list(self.folder.iterdir())), (1, []))

    def test_sound_from_before_the_part_is_not_in_it(self) -> None:
        import numpy as np
        peer, p = self.by_hand()
        peer.send(1, -0.6, np.full(24000, 0.5))                                    # (all of it is too early)
        peer.send(1, -0.015, np.full(720, 0.5))                                    # (and this by a little)
        peer.send(1, 0.0, np.full(4800, 0.1))
        self.growing(1, 0.6)
        set_state(self.state, "idle")
        peer.ended_part(1)
        self.assertEqual(p.wait(timeout=10), 0, p.stderr.read())
        got = np.asarray(wav_samples(self.folder / "part-1-remote.wav"))
        self.assertLess(np.abs(got).max(), 0.2)
        self.assertGreater(got[160:1400].min(), 0.08)

    def test_a_packet_that_spans_the_start_is_cut_there(self) -> None:
        import numpy as np
        peer, p = self.by_hand()
        peer.send(1, -0.1, np.r_[np.full(4800, 0.5), np.full(9600, 0.1)])
        self.growing(1, 0.6)
        set_state(self.state, "idle")
        peer.ended_part(1)
        self.assertEqual(p.wait(timeout=10), 0, p.stderr.read())
        got = np.asarray(wav_samples(self.folder / "part-1-remote.wav"))
        self.assertLess(np.abs(got).max(), 0.2)
        self.assertGreater(got[160:3000].min(), 0.08)

    def test_sound_after_a_long_silence_is_at_its_time(self) -> None:
        # (an application that says nothing for longer than the 5 s a gap was filled with at most)
        import numpy as np
        peer, p = self.by_hand()
        peer.send(1, 0.0, np.full(4800, 0.1))
        self.growing(1, 6.6)
        peer.send(1, 6.3, np.full(4800, 0.1))
        time.sleep(0.3)
        set_state(self.state, "idle")
        peer.ended_part(1)
        self.assertEqual(p.wait(timeout=10), 0, p.stderr.read())
        got = np.abs(np.asarray(wav_samples(self.folder / "part-1-remote.wav")))
        first = 16000 + int(np.argmax(got[16000:] > 0.05))
        self.assertAlmostEqual(first / 16000, 6.3, delta=0.01)
        self.assertLess(got[1700:first - 100].max(), 0.01)

    def test_a_pause_cuts_both_tracks_at_one_time(self) -> None:
        # What was heard until the pause counts, also when it comes late; what was heard in it does not.
        import numpy as np
        peer, p = self.by_hand()
        self.growing(1, 1.0)
        set_state(self.state, "paused")
        self.assertTrue(wait_until(lambda: ("end", 1) in peer.ops()))
        end = next(m["seconds"] for m in peer.said if m["op"] == "end")
        peer.send(1, end - 0.1, np.r_[np.full(4800, 0.1), np.full(9600, 0.5)])     # (0.1 s of the part, 0.2 s of the pause)
        peer.ended_part(1)
        self.assertTrue(wait_until(lambda: all(wav_ended(self.folder / f"part-1-{t}.wav") for t in ("mic", "remote"))))
        time.sleep(0.5)
        set_state(self.state, "recording")
        self.assertTrue(wait_until(lambda: ("part", 2) in peer.ops()))
        peer.send(1, end + 0.05, np.full(14400, 0.5))                             # (of the pause, and late)
        peer.send(2, 0.0, np.full(4800, 0.1))
        self.growing(2, 0.6)
        set_state(self.state, "idle")
        peer.ended_part(2)
        self.assertEqual(p.wait(timeout=10), 0, p.stderr.read())
        for track in ("mic", "remote"):
            with self.subTest(track=track):
                self.assertAlmostEqual(wav_info(self.folder / f"part-1-{track}.wav")[2] / 32000, end, delta=0.002)
        one, two = (np.asarray(wav_samples(self.folder / f"part-{n}-remote.wav")) for n in (1, 2))
        self.assertLess(np.abs(one).max(initial=0), 0.2)
        self.assertGreater(one[int((end - 0.09) * 16000):int((end - 0.01) * 16000)].min(initial=1), 0.08)
        self.assertLess(np.abs(two).max(), 0.2)
        self.assertGreater(two[160:1400].min(), 0.08)

    def marked(self, name: str, *freqs: float):
        """The file NAME with these tones and a little noise, 20 s: no two moments of it are the same, so a
        sample that is missing, there twice or at another place shows. Its samples."""
        import numpy as np
        t = np.arange(20 * 16000) / 16000
        data = sum(0.2 * np.sin(2 * np.pi * f * t) for f in freqs) * 32767
        data = (data + np.random.default_rng(len(freqs)).integers(-60, 61, len(t))).astype("<i2")
        data[0] = 100                                     # (where it begins in a track: at the first sound)
        with wave.open(str(self.tmp / name), "wb") as w:
            w.setparams((1, 2, 16000, 0, "NONE", ""))
            w.writeframes(data.tobytes())
        return data.astype(int)

    def test_a_file_is_heard_until_its_part_ends(self) -> None:
        # The stand-in of a device gives its file in pieces. A part that ends between two of them has what
        # was due until then, each sample once, and nothing from after its end: also when the next piece
        # is late. (BMEET_TEST_MOVIES=FOLDER keeps the tracks there.)
        from unittest import mock

        import numpy as np
        files = {"mic": self.marked("mic.wav", 440), "remote": self.marked("system.wav", 660, 880)}
        for sound, every in (("app", 5), ("system", 5), ("app", 1500), ("system", 1500)):     # (5 ms: in time)
            with self.subTest(sound=sound, every=every), mock.patch.dict(os.environ, BMEET_RECORD_FILE_EVERY=str(every)):
                (self.tmp / "w.sock").unlink(missing_ok=True)
                self.folder = self.tmp / f"{sound}-{every}"
                self.folder.mkdir()
                set_state(self.state, "recording")
                peer, p = self.window(sound, 660, PacketPeer)
                had, ends = {}, {}                        # (seconds: of the file in the track right before the end; the end)
                for part, then in ((1, "paused"), (2, "idle")):
                    if part == 2:
                        set_state(self.state, "recording")
                        self.assertTrue(wait_until(lambda: ("part", 2) in peer.ops()))
                    self.growing(part, 1.0)

                    def behind() -> float:
                        had[part] = wav_info(self.folder / f"part-{part}-mic.wav")[2] / 32000
                        return (peer.clock.now() - peer.time(part, had[part])) / peer.clock.per_second

                    self.assertTrue(wait_until(lambda: behind() > (0.2 if every > 1000 else 0)))
                    set_state(self.state, then)
                    self.assertTrue(wait_until(lambda: ("end", part) in peer.ops()))
                    ends[part] = next(m["seconds"] for m in peer.said if (m["op"], m.get("part")) == ("end", part))
                    if sound == "app":                    # (the application's sound is no file's: all of it comes now)
                        t = np.arange(int(ends[part] * 48000)) / 48000
                        for at in range(0, len(t), 48000):
                            peer.send(part, at / 48000, 0.2 * np.sin(2 * np.pi * 660 * t[at:at + 48000]))
                        peer.ended_part(part)
                    self.assertTrue(wait_until(lambda: wav_ended(self.folder / f"part-{part}-remote.wav")))
                self.assertEqual(p.wait(timeout=10), 0, p.stderr.read())
                if os.environ.get("BMEET_TEST_MOVIES"):
                    kept = Path(os.environ["BMEET_TEST_MOVIES"]) / self.folder.name
                    shutil.copytree(self.folder, kept)
                    (kept / "said.json").write_text(json.dumps({"had": had, "said": peer.said}))
                for part, end in ends.items():
                    if every > 1000:
                        self.assertGreater(end - had[part], 0.15)     # (it was late, or this shows nothing)
                    for track in ("mic", "remote"):
                        with self.subTest(part=part, track=track):
                            got = (wav_samples(self.folder / f"part-{part}-{track}.wav") * 32768).astype(int)
                            self.assertAlmostEqual(len(got), end * 16000, delta=1)
                            tones = {f for f in (440, 660, 880) if level(got[-4000:] / 32768, f) > 0.18}
                            if (sound, track) == ("app", "remote"):   # (BMeet.app sends it: no file)
                                self.assertEqual(tones, {660})
                                continue
                            first = int(np.argmax(got != 0))
                            heard = np.trim_zeros(got[first:], "b")
                            self.assertLessEqual(np.abs(heard - files[track][:len(heard)]).max(), 1)
                            # (a sound that begins in the first 20 ms of its track is not moved: Sink.append)
                            missing = len(got) - first - len(heard) - (320 if first == 0 else 0)
                            self.assertLessEqual(missing, 160 if every == 5 else 2, "samples before the end")
                            self.assertEqual(tones, {440} if track == "mic" else {660, 880})

    def test_no_sound_is_guessed(self) -> None:
        # What cannot be meant is refused: another sound than the two, none, in person
        for args in (["--sound", "all"], [], ["--sound", "app", "--mic-only"]):
            with self.subTest(args=args):
                p = self.record("--window", str(self.tmp / "w.sock"), "--video", str(self.video), *args)
                self.assertEqual(p.wait(timeout=20), 2)
                self.assertEqual(list(self.folder.iterdir()), [])


FFMPEG = shutil.which("ffmpeg")


def ffmpeg(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([str(FFMPEG), "-hide_banner", "-nostdin", *args], capture_output=True, timeout=120)


def movie_streams(path: Path) -> tuple[float, list[str]]:
    """(seconds, a line per stream) of a movie, as ffmpeg reads it."""
    text = ffmpeg("-i", str(path)).stderr.decode(errors="replace")
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", text)
    seconds = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0.0
    return seconds, re.findall(r"Stream #\S+ (.+)", text)


def movie_pictures(path: Path) -> list[float]:
    """When each picture of the movie comes, in seconds."""
    out = ffmpeg("-i", str(path), "-map", "0:v", "-c", "copy", "-f", "framecrc", "-").stdout.decode()
    num, den = map(int, re.search(r"^#tb 0: (\d+)/(\d+)", out, re.M).groups())
    return [int(line.split(",")[2]) * num / den for line in out.splitlines() if line and not line.startswith("#")]


def movie_colour(path: Path, at: float) -> str:
    """What a viewer sees `at` seconds: red, blue, or the picture's mean RGB. (A window that stands
    still has about one picture a second: the one on the screen is the last one before that time.)"""
    raw = ffmpeg("-i", str(path), "-map", "0:v", "-vf", "scale=1:1:flags=area", "-fps_mode", "cfr", "-r", "30",
                 "-f", "rawvideo", "-pix_fmt", "rgb24", "-").stdout
    frame = raw[int(at * 30) * 3:][:3]
    return colour_of(frame) if len(frame) == 3 else "no picture"


def colour_of(rgb: bytes) -> str:
    r, g, b = rgb
    return "red" if r > 150 and max(g, b) < 90 else "blue" if b > 150 and max(r, g) < 90 else f"{r},{g},{b}"


def stored_colours(path: Path) -> set[str]:
    """The colours of all pictures that are in the file, also of one that a player is told to leave out."""
    raw = ffmpeg("-ignore_editlist", "1", "-i", str(path), "-map", "0:v", "-vf", "scale=1:1:flags=area", "-fps_mode",
                 "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24", "-").stdout
    return {colour_of(raw[i:i + 3]) for i in range(0, len(raw), 3)}


def movie_sound(path: Path):
    """A movie's decoded sound, 16 kHz mono floats."""
    import numpy as np
    raw = ffmpeg("-i", str(path), "-map", "0:a", "-ac", "1", "-ar", "16000", "-f", "s16le", "-").stdout
    return np.frombuffer(raw, "<i2") / 32768


def tones_in(samples, start: float, end: float) -> set[int]:
    """Which of the tests' tones are heard between two times."""
    piece = samples[int(start * 16000):int(end * 16000)]
    return {f for f in (440, 660, 880) if len(piece) and level(piece, f) > 0.08}


@unittest.skipUnless(sys.platform == "darwin" and recorder() and FFMPEG, "macOS with bmeet-record built, and ffmpeg")
class Movie(unittest.TestCase):
    """bmeet-record movie DIR OUT: a video meeting's parts (part-N.mov, part-N-mic.wav,
    part-N-remote.wav) become one MP4 with one mixed audio track."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bm-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.dir, self.out = self.tmp / "video", self.tmp / "Meetings/2026-01-02_0304-meeting.mp4"
        self.dir.mkdir()
        self.out.parent.mkdir()

    def part(self, n: int, colour: str, seconds: float, remote: int, sound: float | None = None) -> None:
        r = ffmpeg("-f", "lavfi", "-i", f"color=c={colour}:s=640x360:r=30:d={seconds}", "-c:v", "h264_videotoolbox",
                   "-allow_sw", "1", "-b:v", "500k", "-an", str(self.dir / f"part-{n}.mov"))
        self.assertEqual(r.returncode, 0, r.stderr[-600:])
        tones_wav(self.dir / f"part-{n}-mic.wav", sound or seconds, 440)
        tones_wav(self.dir / f"part-{n}-remote.wav", sound or seconds, remote)

    def movie(self) -> subprocess.CompletedProcess:
        return subprocess.run([str(recorder()), "movie", str(self.dir), str(self.out)], capture_output=True, text=True,
                              timeout=60)

    def test_the_parts_become_one_movie_with_both_sides(self) -> None:
        self.part(1, "red", 2, 660)
        self.part(2, "blue", 2, 880)
        r = self.movie()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), str(self.out))
        seconds, streams = movie_streams(self.out)
        self.assertAlmostEqual(seconds, 4, delta=0.15)
        self.assertEqual(sorted(s.split(":")[0] for s in streams), ["Audio", "Video"], streams)
        video = next(s for s in streams if s.startswith("Video:"))
        self.assertIn("h264", video)
        self.assertIn("640x360", video)
        self.assertIn("aac", next(s for s in streams if s.startswith("Audio:")))
        self.assertEqual([movie_colour(self.out, t) for t in (0.0, 1.9, 2.1, 3.9)], ["red", "red", "blue", "blue"])
        sound = movie_sound(self.out)
        self.assertEqual((tones_in(sound, 0.2, 1.9), tones_in(sound, 2.1, 3.8)), ({440, 660}, {440, 880}))
        self.assertEqual([p.name for p in self.out.parent.iterdir()], [self.out.name])   # (nothing half-made)

    def test_a_movie_that_is_there_is_never_written_over(self) -> None:
        self.part(1, "red", 1, 660)
        self.out.write_bytes(b"another meeting's")
        r = self.movie()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.out.read_bytes(), b"another meeting's")
        second = Path(r.stdout.strip())
        self.assertEqual(second, self.out.with_name("2026-01-02_0304-meeting-2.mp4"))
        self.assertEqual(movie_colour(second, 0.5), "red")

    def test_a_picture_that_does_not_change_lasts_as_long_as_the_sound(self) -> None:
        self.part(1, "red", 1, 660, sound=3)
        r = self.movie()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertAlmostEqual(movie_streams(self.out)[0], 3, delta=0.15)
        self.assertEqual(tones_in(movie_sound(self.out), 2.0, 2.9), {440, 660})

    def test_it_waits_until_the_app_has_finished_the_picture(self) -> None:
        import fcntl
        self.part(1, "red", 1, 660)
        ready, late = self.dir / "part-1.mov", self.dir / "writing-1.mov"
        ready.rename(late)
        with open(self.dir / "video.open", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            p = subprocess.Popen([str(recorder()), "movie", str(self.dir), str(self.out)], stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
            self.addCleanup(end_process, p)
            time.sleep(1.5)
            self.assertIsNone(p.poll())
            self.assertFalse(self.out.exists())
            late.rename(ready)
        out, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0, err)
        self.assertEqual(movie_colour(self.out, 0.5), "red")

    def test_no_picture_or_a_broken_one_is_no_movie(self) -> None:
        tones_wav(self.dir / "part-1-mic.wav", 1, 440)
        tones_wav(self.dir / "part-1-remote.wav", 1, 660)
        for what, status in ((None, 3), (b"not a movie", 1)):
            with self.subTest(what=what):
                if what:
                    (self.dir / "part-1.mov").write_bytes(what)
                r = self.movie()
                self.assertEqual((r.returncode, r.stdout), (status, ""), r.stderr)
                self.assertEqual(list(self.out.parent.iterdir()), [])
                self.assertTrue((self.dir / "part-1-mic.wav").exists())   # (what there is stays)

    def cut(self, name: str, to: str, *flags: str) -> None:
        """The part's picture NAME as TO, without its end: its last fragment, or for a file that has
        none the last 40 % of its bytes."""
        whole = self.tmp / "whole.mov"
        r = ffmpeg("-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=4", "-c:v", "h264_videotoolbox", "-allow_sw", "1",
                   "-b:v", "500k", "-g", "30", "-an", *flags, str(whole))
        self.assertEqual(r.returncode, 0, r.stderr[-600:])
        data = whole.read_bytes()
        (self.dir / name).unlink(missing_ok=True)
        (self.dir / to).write_bytes(data[:data.rindex(b"moof") - 4 if b"moof" in data else len(data) * 6 // 10])

    def ends(self, status: int, why: str = "") -> Path | None:
        """The movie is made with this exit status, or none is (1); the parts stay as they are."""
        before = {p.name: p.read_bytes() for p in self.dir.iterdir()}
        r = self.movie()
        self.assertEqual(r.returncode, status, r.stderr)
        self.assertIn(why, r.stderr)
        self.assertEqual({p.name: p.read_bytes() for p in self.dir.iterdir()}, before)
        made = [str(p) for p in self.out.parent.iterdir()]
        self.assertEqual(made, r.stdout.split())
        self.assertEqual(len(made), 0 if status == 1 else 1)
        return Path(made[0]) if made else None

    def test_a_picture_that_was_cut_short_is_said_to_be(self) -> None:
        # (BMeet.app crashed: writing-1.mov can be read up to its last fragment)
        self.part(1, "red", 4, 660)
        self.cut("part-1.mov", "writing-1.mov", "-movflags", "frag_keyframe+empty_moov")
        movie = self.ends(4, "part 1")
        self.assertAlmostEqual(movie_streams(movie)[0], 4, delta=0.15)
        self.assertGreater(len(movie_pictures(movie)), 30)
        self.assertEqual(tones_in(movie_sound(movie), 0.2, 3.8), {440, 660})

    def test_an_interrupted_picture_that_cannot_be_read_is_not_none(self) -> None:
        self.part(1, "red", 1, 660)
        for what in (b"", b"not a movie"):
            with self.subTest(what=what):
                (self.dir / "part-1.mov").unlink(missing_ok=True)
                (self.dir / "writing-1.mov").write_bytes(what)
                self.ends(1, "writing-1.mov")

    def test_one_part_without_its_picture_is_said_to_be(self) -> None:
        self.part(1, "red", 1, 660)
        self.part(2, "blue", 1, 880)
        (self.dir / "part-2.mov").unlink()
        for what in (None, b"not a movie"):
            with self.subTest(what=what):
                if what:
                    (self.dir / "writing-2.mov").write_bytes(what)
                movie = self.ends(4, "part 2")
                self.assertAlmostEqual(movie_streams(movie)[0], 2, delta=0.15)
                self.assertEqual(tones_in(movie_sound(movie), 1.1, 1.9), {440, 880})
                movie.unlink()

    def test_a_second_part_that_is_damaged_is_no_movie(self) -> None:
        self.part(1, "red", 1, 660)
        self.part(2, "blue", 4, 880)
        self.cut("part-2.mov", "part-2.mov", "-movflags", "+faststart")
        self.ends(1)

    def test_a_damaged_track_is_not_silence(self) -> None:
        self.part(1, "red", 1, 660)
        self.part(2, "blue", 1, 880)
        track = self.dir / "part-2-remote.wav"
        whole = track.read_bytes()
        for what, data, status in (("missing", None, 1), ("empty", b"", 1), ("not a sound", b"\0" * len(whole), 1),
                                   ("cut short", whole[:len(whole) // 2], 4)):
            with self.subTest(what=what):
                track.unlink(missing_ok=True)
                if data is not None:
                    track.write_bytes(data)
                movie = self.ends(status, "part-2-remote.wav")
                if movie:
                    self.assertEqual(tones_in(movie_sound(movie), 1.05, 1.45), {440, 880})
                    movie.unlink()

    TONES = {"mic": 440, "remote": 660}

    def track(self, side: str, seconds: float, said: float | None = None) -> None:
        """Part 1's track of `side` with `seconds` of its sound, and a header that says `said` seconds;
        None: no length yet, as a recorder leaves it that was killed (Sink.open)."""
        path = self.dir / f"part-1-{side}.wav"
        tones_wav(path, seconds, self.TONES[side])
        size = 0xFFFFFFFF - 36 if said is None else int(said * 16000) * 2
        data = path.read_bytes()
        path.write_bytes(data[:4] + struct.pack("<I", size + 36) + data[8:40] + struct.pack("<I", size) + data[44:])

    def test_a_track_that_ends_before_its_part_is_no_whole_one(self) -> None:
        # (the recorder was killed; the picture, and maybe the other side, went on)
        self.part(1, "red", 4, 660)
        for short in (("mic",), ("remote",), ("mic", "remote")):
            for seconds in (2, 3.5, 0):
                with self.subTest(short=short, seconds=seconds):
                    for side in self.TONES:
                        self.track(side, seconds if side in short else 4, None if side in short else 4)
                    r = self.movie()
                    self.assertEqual(r.returncode, 4, r.stderr)
                    why = r.stderr.splitlines()[-1]          # (what the menu's report says)
                    self.assertEqual([side for side in self.TONES if f"part-1-{side}.wav" in why], list(short), why)
                    self.out.unlink()
                    movie = self.ends(4)                     # (and the parts stay as they are)
                    self.assertAlmostEqual(movie_streams(movie)[0], 4, delta=0.15)
                    self.assertEqual(movie_colour(movie, 3.8), "red")
                    sound = movie_sound(movie)
                    if seconds:
                        self.assertEqual(tones_in(sound, 0.2, seconds - 0.2), {440, 660})
                    if seconds < 3:
                        self.assertEqual(tones_in(sound, seconds + 0.2, 3.8),
                                         {tone for side, tone in self.TONES.items() if side not in short})
                    movie.unlink()

    def test_a_track_of_a_killed_recorder_can_be_whole(self) -> None:
        self.part(1, "red", 4, 660)
        for sides in (("mic",), ("remote",), ("mic", "remote")):
            for seconds in (4, 3.9):         # (what it had not written yet: a device's last buffer or two)
                with self.subTest(sides=sides, seconds=seconds):
                    for side in self.TONES:
                        self.track(side, seconds if side in sides else 4, None if side in sides else 4)
                    movie = self.ends(0)
                    self.assertEqual(tones_in(movie_sound(movie), 0.2, 3.7), {440, 660})
                    movie.unlink()

    def test_a_finished_track_that_has_less_than_it_says_is_cut_short(self) -> None:
        self.part(1, "red", 4, 660)
        for short in (("mic",), ("remote",), ("mic", "remote")):
            with self.subTest(short=short):
                for side in self.TONES:
                    self.track(side, 2 if side in short else 4, 4)
                for side in short:
                    self.ends(4, f"part-1-{side}.wav was cut short").unlink()

    def test_a_side_that_is_silent_is_no_damage(self) -> None:
        self.part(1, "red", 1, 660)
        track = self.dir / "part-1-remote.wav"
        whole = track.read_bytes()
        nothing = whole[:4] + struct.pack("<I", 36) + whole[8:40] + struct.pack("<I", 0)
        silence = whole[:44] + bytes(len(whole) - 44)
        # (the recorder was killed: its header has no length yet)
        killed = whole[:4] + struct.pack("<I", 0xFFFFFFFF) + whole[8:40] + struct.pack("<I", 0xFFFFFFFF - 36) + whole[44:]
        for what, data, tones in (("nothing", nothing, {440}), ("silence", silence, {440}), ("killed", killed, {440, 660})):
            with self.subTest(what=what):
                track.write_bytes(data)
                movie = self.ends(0)
                self.assertEqual(tones_in(movie_sound(movie), 0.1, 0.9), tones)
                movie.unlink()

    def test_a_movie_that_does_not_take_everything_is_no_movie(self) -> None:
        from unittest import mock
        self.part(1, "red", 3, 660)
        for what in ("picture:20", "sound:3"):
            with self.subTest(what=what), mock.patch.dict(os.environ, {"BMEET_RECORD_MOVIE_REFUSES": what}):
                self.ends(1)


FAKE_TRANSCRIBE = r'''
import json, os, signal, sys, time
from pathlib import Path
args = sys.argv[1:]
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
        (folder / "live.done").touch()
        sys.exit(0)
    (folder / "live.md").write_text("# Live\n\n## Meeting Info\n\n- **Speakers:** You\n"
                                    "- **Transcribed:** as people talked (live), fake\n\n"
                                    "## Transcript\n\n### You\n\nhello\n")
    while hold and not Path(hold).exists():
        time.sleep(0.05)
    if os.environ.get("FAKE_LIVE_FAIL"):   # (an error: no live.done)
        sys.exit(1)
    (folder / "live.done").touch()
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
    body = "*(no speech detected)*\n" if os.environ.get("FAKE_PASS_SILENT") else "### Person 1\n\n*[00:00]* hi\n"
    out.write_text("# Speakers\n\n## Transcript\n\n" + body)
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

    def test_a_start_whose_window_is_gone_ends_at_once(self) -> None:
        # (no other meeting can start as long as this one does; bmeet-record itself, which ends sooner
        # than a stand-in: BMeet.app no longer listens there)
        for n in range(3):
            began = time.monotonic()
            r = self.run_cmd("start", "--video", str(self.tmp / "gone.sock"), "--sound", "app")
            took = time.monotonic() - began
            self.assertEqual((r.returncode, (self.tmp / "run/bmeet/meeting_state").read_text().strip()), (1, "idle"), r.stderr)
            self.assertLess(took, 3, r.stderr + (self.tmp / "run/bmeet/units/bmeet-meeting-audio.log").read_text())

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


class VideoApp(WindowPeer):
    """BMeet.app in a video meeting: it also writes the picture (a clip per part, made before) and
    holds video.open until it has, for `slow` seconds after the recording."""

    def __init__(self, path: Path, clips: dict[int, Path], freq: float = 660, slow: float = 0) -> None:
        super().__init__(path, freq)
        self.clips, self.slow, self.held, self.folder = clips, slow, None, None

    def heard(self, message: dict) -> None:
        import fcntl
        if message["op"] == "hello":
            self.folder = Path(message["video"])
            self.held = open(self.folder / "video.open", "w")
            fcntl.flock(self.held, fcntl.LOCK_EX)
        elif message["op"] == "end" and message["part"] in self.clips:
            shutil.copy(self.clips[message["part"]], self.folder / f"part-{message['part']}.mov")

    def run(self) -> None:
        super().run()
        if self.held:
            time.sleep(self.slow)
            self.held.close()


@unittest.skipUnless(sys.platform == "darwin" and recorder() and FFMPEG, "macOS with bmeet-record built, and ffmpeg")
class VideoMeeting(unittest.TestCase):
    """bmeet-meeting start --video SOCKET --sound app|system: a meeting as any other, whose window
    BMeet.app records; its movie is made after the stop, next to the transcript."""
    cmd, run_cmd = MeetingRunner.cmd, MeetingRunner.run_cmd

    def setUp(self) -> None:
        MeetingRunner.setUp(self)
        self.run_dir, self.meetings = self.tmp / "run/bmeet", self.tmp / "Meetings"
        tones_wav(self.tmp / "mic.wav", 30, 440)
        tones_wav(self.tmp / "system.wav", 30, 660, 880)
        self.env["BMEET_RECORD_SYSTEM_FILE"] = str(self.tmp / "system.wav")
        self.clips = {}
        for n, colour in ((1, "red"), (2, "blue")):
            self.clips[n] = self.tmp / f"{colour}.mov"
            r = ffmpeg("-f", "lavfi", "-i", f"color=c={colour}:s=640x360:r=30:d=1", "-c:v", "h264_videotoolbox",
                       "-allow_sw", "1", "-b:v", "500k", "-an", str(self.clips[n]))
            self.assertEqual(r.returncode, 0, r.stderr[-600:])

    def app(self, **more) -> VideoApp:
        app = VideoApp(self.tmp / "w.sock", self.clips, **more)
        self.addCleanup(app.close)
        app.start()
        return app

    def start(self, sound: str = "app") -> subprocess.CompletedProcess:
        return self.run_cmd("start", "--video", str(self.tmp / "w.sock"), "--sound", sound)

    def state(self) -> str:
        return (self.run_dir / "meeting_state").read_text().strip()

    def video(self) -> dict:
        return json.loads((self.run_dir / "meeting-video").read_text())

    def recorded(self, part: int, seconds: float = 1.5) -> None:
        name = (self.run_dir / "meeting-toggle.started").read_text().strip()
        wav = self.run_dir / "meeting-audio" / name / f"part-{part}-mic.wav"
        self.assertTrue(wait_until(lambda: wav_info(wav)[2] > seconds * 32000), f"part {part} is not recorded")

    def saved(self) -> Path:
        self.assertTrue(wait_until(lambda: self.video()["state"] not in ("recording", "saving"), timeout=40), self.video())
        self.assertEqual(self.video()["state"], "saved", self.video())
        return Path(self.video()["file"])

    def test_the_movie_is_saved_next_to_the_transcript(self) -> None:
        app = self.app()
        r = self.start()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.state(), self.video()["state"]), ("recording", "recording"))
        self.assertTrue(wait_until(lambda: app.folder is not None))
        self.assertEqual(app.said[0]["sound"], "app")
        self.assertNotIn(self.run_dir, app.folder.parents)      # (the picture is never on the RAM disk)
        self.assertEqual(app.folder.stat().st_mode & 0o777, 0o700)
        self.recorded(1)
        self.assertEqual(self.run_cmd("pause").returncode, 0)
        self.assertTrue(wait_until(lambda: ("end", 1) in app.ops()))
        time.sleep(1.5)
        self.assertEqual(self.run_cmd("resume").returncode, 0)
        self.assertTrue(wait_until(lambda: ("part", 2) in app.ops()))
        self.recorded(2)
        r = self.run_cmd("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        md = Path(r.stdout.strip())
        movie = self.saved()
        self.assertEqual(movie, md.with_suffix(".mp4"))
        ends = [m["seconds"] for m in app.said if m["op"] == "end"]
        self.assertAlmostEqual(movie_streams(movie)[0], sum(ends), delta=0.5)      # (without the pause)
        self.assertEqual([movie_colour(movie, t) for t in (0.5, ends[0] + 0.5)], ["red", "blue"])
        sound = movie_sound(movie)
        self.assertEqual(tones_in(sound, 0.3, ends[0] - 0.3), {440, 660})
        self.assertEqual(tones_in(sound, ends[0] + 0.3, sum(ends) - 0.4), {440, 660})
        self.assertFalse(app.folder.exists())
        # the transcript goes its usual way, and what tidies up after it leaves the movie
        folder = self.run_dir / "meeting-audio" / self.video()["name"]
        self.assertTrue(wait_until(lambda: not folder.exists() and "Person 1" in md.read_text(), timeout=20))
        self.assertEqual(self.run_cmd("cleanup").returncode, 0)
        self.assertTrue(movie.exists())
        self.assertNotIn(False, [ok for _, ok in notes_in(self.tmp / "notes.jsonl")])

    def test_all_the_macs_sound_only_when_asked(self) -> None:
        self.app(freq=1000)
        self.assertEqual(self.start("system").returncode, 0)
        self.recorded(1)
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.assertEqual(tones_in(movie_sound(self.saved()), 0.3, 1.3), {440, 660, 880})

    def test_a_meeting_that_is_on_stays_as_it_is(self) -> None:
        self.assertEqual(self.run_cmd("start").returncode, 0)
        name = (self.run_dir / "meeting-toggle.started").read_text()
        app = self.app()
        r = self.start()
        self.assertEqual(r.returncode, 3, r.stderr)             # (not 0: BMeet.app must not think it started)
        self.assertEqual((self.state(), (self.run_dir / "meeting-toggle.started").read_text()), ("recording", name))
        self.assertEqual(app.said, [])
        self.assertFalse((self.run_dir / "meeting-video").exists())
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.assertEqual(list(self.meetings.glob("*.mp4")), [])

    def test_a_start_or_stop_that_runs_is_no_start(self) -> None:
        import fcntl
        self.app()
        self.run_dir.mkdir(parents=True)
        with open(self.run_dir / "meeting.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.start().returncode, 3)
            self.assertEqual(self.run_cmd("start").returncode, 0)     # (as before, without a video)

    def test_without_the_app_nothing_starts(self) -> None:
        r = self.start()
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(self.state(), "idle")
        self.assertFalse((self.run_dir / "meeting-toggle.started").exists())
        self.assertEqual(json.loads(self.run_cmd("list").stdout), [])
        self.assertEqual(list((self.run_dir / "meeting-audio").iterdir()), [])
        self.assertEqual(list(self.tmp.glob("*-video")), [])
        self.assertFalse((self.run_dir / "meeting-video").exists())
        self.assertEqual(notes_in(self.tmp / "notes.jsonl"), [("Meeting NOT started", False)])

    def test_what_is_not_clear_is_refused(self) -> None:
        sock = str(self.tmp / "w.sock")
        for args in (["start", "--video", sock], ["start", "--video", sock, "--sound", "all"], ["start", "--sound", "app"],
                     ["start", "--video", sock, "--sound", "app", "--in-person"], ["start", "--video"],
                     ["toggle", "--video", sock, "--sound", "app"]):
            with self.subTest(args=args):
                self.assertEqual(self.run_cmd(*args).returncode, 2)
                self.assertFalse((self.run_dir / "meeting_state").exists())

    def test_a_window_that_is_gone_ends_the_meeting_and_keeps_what_there_is(self) -> None:
        app = self.app()
        self.assertEqual(self.start().returncode, 0)
        self.recorded(1)
        folder = app.folder
        shutil.copy(self.clips[1], folder / "part-1.mov")        # (the app finishes its picture and closes)
        app.close()
        self.assertTrue(wait_until(lambda: self.state() == "idle", timeout=20))
        movie = self.saved()
        self.assertEqual(movie_colour(movie, 0.5), "red")
        self.assertEqual(tones_in(movie_sound(movie), 0.3, 1.3), {440, 660})
        self.assertTrue(wait_until(lambda: json.loads(self.run_cmd("list").stdout)[0]["status"] == "completed", timeout=20))
        self.assertIn(("Meeting recording stopped unexpectedly", False), notes_in(self.tmp / "notes.jsonl"))

    def test_a_long_save_holds_nothing_up(self) -> None:
        self.app(slow=6)
        self.assertEqual(self.start().returncode, 0)
        self.recorded(1)
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.assertEqual(self.video()["state"], "saving")
        self.assertEqual(self.run_cmd("start").returncode, 0)     # (the next meeting starts meanwhile)
        self.assertEqual((self.state(), self.video()["state"]), ("recording", "saving"))
        movie = self.saved()
        self.assertEqual(self.state(), "recording")
        self.assertEqual(movie_colour(movie, 0.5), "red")
        self.assertEqual(self.run_cmd("stop").returncode, 0)

    def test_no_picture_leaves_no_sound_on_the_disk(self) -> None:
        self.clips.clear()
        app = self.app()
        self.assertEqual(self.start().returncode, 0)
        self.recorded(1)
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.assertTrue(wait_until(lambda: self.video()["state"] == "empty", timeout=30), self.video())
        self.assertFalse(app.folder.exists())
        self.assertEqual(list(self.meetings.glob("*.mp4")), [])

    def test_a_movie_that_cannot_be_made_keeps_its_parts_and_says_so(self) -> None:
        self.clips[1].write_bytes(b"not a movie")
        app = self.app()
        self.assertEqual(self.start().returncode, 0)
        self.recorded(1)
        self.assertEqual(self.run_cmd("stop").returncode, 0)
        self.assertTrue(wait_until(lambda: self.video()["state"] == "failed", timeout=30), self.video())
        self.assertEqual(self.video()["folder"], str(app.folder))
        self.assertTrue(self.video()["why"])
        self.assertEqual({p.name for p in app.folder.iterdir()} & {"part-1.mov", "part-1-mic.wav", "part-1-remote.wav"},
                         {"part-1.mov", "part-1-mic.wav", "part-1-remote.wav"})
        self.assertEqual(self.run_cmd("cleanup").returncode, 0)
        self.assertTrue((app.folder / "part-1.mov").exists())

    def test_a_save_that_was_cut_short_is_finished_later(self) -> None:
        # (the Mac was restarted while the movie was made: its folder is on the disk, nothing runs)
        folder = self.tmp / "2026-01-02_0304-video"
        folder.mkdir()
        shutil.copy(self.clips[1], folder / "part-1.mov")
        tones_wav(folder / "part-1-mic.wav", 1, 440)
        tones_wav(folder / "part-1-remote.wav", 1, 660)
        (folder / "movie").write_text("2026-01-02_0304-meeting\n")
        self.assertEqual(self.run_cmd("cleanup").returncode, 0)
        movie = self.saved()
        self.assertEqual(movie, self.meetings / "2026-01-02_0304-meeting.mp4")
        self.assertEqual(movie_colour(movie, 0.5), "red")

    def test_a_movie_that_lacks_something_is_shown_with_its_parts(self) -> None:
        folder = self.tmp / "2026-01-02_0304-video"
        folder.mkdir()
        shutil.copy(self.clips[1], folder / "part-1.mov")
        for n in (1, 2):
            tones_wav(folder / f"part-{n}-mic.wav", 1, 440)
            tones_wav(folder / f"part-{n}-remote.wav", 1, 660)
        (folder / "writing-2.mov").write_bytes(b"not a movie")
        (folder / "movie").write_text(f"{self.meetings}/2026-01-02_0304-meeting\n")
        parts = {p.name for p in folder.iterdir()}
        for _ in range(2):                    # (it is made once: a cleanup later makes no second one)
            self.assertEqual(self.run_cmd("cleanup").returncode, 0)
            self.assertTrue(wait_until(lambda: self.video()["state"] not in ("recording", "saving"), timeout=40), self.video())
            said = self.video()
            self.assertEqual((said["state"], said.get("folder")), ("partial", str(folder)), said)
            self.assertIn("part 2", said["why"])
            self.assertEqual([str(p) for p in self.meetings.glob("*.mp4")], [said["file"]])
            self.assertLessEqual(parts, {p.name for p in folder.iterdir()})
        self.assertEqual(movie_colour(Path(said["file"]), 0.5), "red")

    def test_the_movie_goes_where_the_transcript_goes(self) -> None:
        # (no access to the Meetings folder: both are saved next to the index)
        self.meetings.write_text("a file is in the way\n")
        self.app()
        self.assertEqual(self.start().returncode, 0)
        self.recorded(1)
        r = self.run_cmd("stop")
        self.assertEqual(self.saved(), Path(r.stdout.strip()).with_suffix(".mp4"))
        self.assertEqual(self.saved().parent, self.tmp)


@unittest.skipUnless(sys.platform == "darwin", "macOS")
class MovieSound(unittest.TestCase):
    """A video meeting's sound on its way from the recording to the movie's parts. bmeet-meeting runs
    in this process; its units are only written down, and no disk is mounted or detached. Whatever
    fails, each track is whole somewhere, and a movie is only started with all of them."""
    NAME = "2026-10-20_1147"
    WORDS = "# Live\n\n## Meeting Info\n\n- **Speakers:** You\n\n## Transcript\n\n### You\n\nhello there\n"

    def setUp(self) -> None:
        from unittest import mock
        MeetingRunner.setUp(self)
        (self.tmp / "config/bmeet/speakers").write_text("off\n")
        env = mock.patch.dict(os.environ, self.env)
        env.start()
        self.addCleanup(env.stop)
        self.bm = bm = load(MACOS / "bmeet-meeting", "bmeet_meeting_movie_sound_test")
        self.units, self.notes, self.detached = [], [], []
        run = subprocess.run

        def no_disks(args, *more, **kwargs):
            if args[0] in ("diskutil", "hdiutil", "newfs_hfs"):
                self.detached.append(args[0])
                return subprocess.CompletedProcess(args, 0, "", "")
            return run(args, *more, **kwargs)
        for what, to in (("unit_start", lambda name, *a, **k: self.units.append(name) or True),
                         ("unit_active", lambda name: False), ("unit_stop", lambda name, **k: None),
                         ("whisper_up", lambda: None), ("ram_device", lambda: "/dev/disk999"),
                         ("notify", lambda title, body="", ok=True: self.notes.append((title, ok)))):
            patch = mock.patch.object(bm, what, to)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(subprocess, "run", no_disks)
        patch.start()
        self.addCleanup(patch.stop)

    def meeting(self, name: str = NAME) -> None:
        """A video meeting that records: two tracks, the live transcript, a picture."""
        bm = self.bm
        folder, video = bm.AUDIO_ROOT / name, bm.video_folder(name)
        folder.mkdir(parents=True)
        video.mkdir()
        self.sound = {}
        for track, freq in (("mic", 440), ("remote", 660)):
            wav = folder / f"part-1-{track}.wav"
            tones_wav(wav, 1, freq)
            self.sound[wav.name] = wav.read_bytes()
        (folder / "live.md").write_text(MovieSound.WORDS)
        (folder / "live.done").touch()
        (video / "part-1.mov").write_bytes(b"the picture")
        with bm.db() as con:
            con.execute("INSERT INTO meetings (id, title, started_at, status, storage_path, model, recording) VALUES "
                        "(?, ?, ?, 'recording', ?, '', ?)", (name, name, int(time.time()), str(folder), name))
        bm.STAMP_FILE.write_text(name + "\n")
        bm.set_state("recording")
        bm.set_video(name, "recording", sound="app")

    @contextlib.contextmanager
    def broken(self, *how: str):
        """The disk with the movie's parts refuses: the copy of a track, its rename, any small file
        there, or (disk) moving the recording there; `content`: it writes something else."""
        from errno import ENOSPC
        from unittest import mock
        video, spare = self.bm.video_folder(self.NAME), self.bm.SPARE_DIR
        copyfile, replace, write_text, rename = shutil.copyfile, Path.replace, Path.write_text, Path.rename

        def bad_copyfile(src, dst, **kwargs):
            if Path(dst).parent == video and "remote" in Path(dst).name:
                if "copy" in how:
                    Path(dst).write_bytes(b"RIFF")
                    raise OSError(ENOSPC, "No space left on device")
                if "content" in how:
                    Path(dst).write_bytes(bytes(Path(src).stat().st_size))
                    return dst
            return copyfile(src, dst, **kwargs)

        def bad_replace(path, target):
            if "rename" in how and Path(target).parent == video:
                raise OSError(ENOSPC, "No space left on device")
            return replace(path, target)

        def bad_write_text(path, *args, **kwargs):
            if "marker" in how and path.parent == video:
                raise OSError(ENOSPC, "No space left on device")
            return write_text(path, *args, **kwargs)

        def bad_rename(path, target):
            if "disk" in how and Path(target).parent == spare:
                raise OSError(ENOSPC, "No space left on device")
            return rename(path, target)
        with mock.patch.object(shutil, "copyfile", bad_copyfile), mock.patch.object(Path, "replace", bad_replace), \
                mock.patch.object(Path, "write_text", bad_write_text), mock.patch.object(Path, "rename", bad_rename):
            yield

    def whole(self, folder: Path) -> set[str]:
        return {n for n, data in self.sound.items() if (folder / n).is_file() and (folder / n).read_bytes() == data}

    def holds(self) -> bool:
        """The rule; whether the movie was started."""
        bm, all_of_it = self.bm, set(self.sound)
        video = self.whole(bm.video_folder(self.NAME))
        kept = [self.whole(f) for f in (bm.AUDIO_ROOT / self.NAME, *bm.SPARE_DIR.glob(f"{self.NAME}-recording*"))]
        self.assertEqual(set().union(video, *kept), all_of_it, "a track is gone")
        started = f"bmeet-movie-{self.NAME}" in self.units
        if started:
            self.assertEqual(video, all_of_it, "a movie without all of its sound")
        else:
            report = json.loads(bm.VIDEO_FILE.read_text())
            self.assertEqual((report["name"], report["state"]), (self.NAME, "failed"))
            self.assertTrue(report["why"])
            self.assertTrue(Path(report["folder"]).is_dir())
        return started

    def transcript_is_saved(self) -> None:
        with self.bm.db() as con:
            status, md = con.execute("SELECT status, md_path FROM meetings").fetchone()
        self.assertEqual(status, "completed")
        self.assertIn("hello there", Path(md).read_text())
        self.assertNotIn(("Meeting transcript NOT saved", False), self.notes)

    FAULTS = (("copy",), ("rename",), ("marker",), ("content",), ("copy", "marker"), ("copy", "disk"),
              ("rename", "marker", "disk"))

    def again(self) -> None:
        self.doCleanups()
        self.setUp()

    def test_a_copy_that_fails_loses_no_sound(self) -> None:
        for how in self.FAULTS:
            with self.subTest(how=how):
                self.meeting()
                with self.broken(*how):
                    self.assertEqual(self.bm.stop(), 0)
                    self.holds()
                    self.transcript_is_saved()
                    self.assertIn(("Meeting transcript saved", True), self.notes)
                    for _ in range(2):                      # (and nothing that tidies up later loses it)
                        self.assertEqual(self.bm.cleanup(), 0)
                        self.holds()
                self.assertEqual(self.bm.cleanup(), 0)      # (there is room again: now the movie is made)
                self.assertTrue(self.holds())
                self.transcript_is_saved()
            self.again()

    def test_nor_does_the_speaker_pass(self) -> None:
        for how in self.FAULTS:
            with self.subTest(how=how):
                (self.tmp / "config/bmeet/speakers").write_text("on\n")
                self.meeting()
                with self.broken(*how):
                    self.assertEqual(self.bm.stop(), 0)
                    self.holds()
                    with self.bm.db() as con:
                        file = Path(con.execute("SELECT md_path FROM meetings").fetchone()[0])
                    self.assertEqual(self.bm.speakers_ended(self.NAME, file, 1), 0)   # (the live words stay)
                    self.holds()
                    self.transcript_is_saved()
                    self.assertEqual(self.bm.wait_and_cleanup(self.NAME), 0)
                    self.holds()
                self.assertEqual(self.bm.cleanup(), 0)
                self.assertTrue(self.holds())
            self.again()

    def test_sound_that_is_there_already_is_compared(self) -> None:
        # (left by a stop that was cut short: as long as the track, and not the track)
        self.meeting()
        for name, data in self.sound.items():
            (self.bm.video_folder(self.NAME) / name).write_bytes(bytes(len(data)))
        self.assertEqual(self.bm.stop(), 0)
        self.assertTrue(self.holds())

    def test_when_all_goes_well_the_recording_is_deleted_as_always(self) -> None:
        self.meeting()
        self.assertEqual(self.bm.stop(), 0)
        self.assertTrue(self.holds())
        self.assertFalse((self.bm.AUDIO_ROOT / self.NAME).exists())
        self.assertEqual(list(self.bm.SPARE_DIR.glob("*-recording*")), [])
        self.assertEqual(self.detached, ["diskutil", "hdiutil"])
        self.transcript_is_saved()

    def test_a_movie_whose_sound_went_with_the_mac_is_not_made(self) -> None:
        # (the Mac was switched off while the meeting recorded: the RAM disk is gone, the picture is
        # not; the parts without a word of their sound are no movie of the meeting)
        video = self.bm.video_folder(self.NAME)
        video.mkdir()
        self.bm.AUDIO_ROOT.mkdir(parents=True)
        (video / "writing-1.mov").write_bytes(b"the picture")
        for _ in range(2):
            self.assertEqual(self.bm.cleanup(), 0)
            self.assertEqual(self.units, [])
            self.assertEqual(json.loads(self.bm.VIDEO_FILE.read_text())["state"], "failed")
            self.assertTrue((video / "writing-1.mov").exists())


@unittest.skipUnless(sys.platform == "darwin", "macOS")
class MovieReports(unittest.TestCase):
    """meeting-video: how each movie that is being made is doing, whatever order they end in."""
    setUp = MovieSound.setUp
    A, B, C = "2026-10-20_1147", "2026-10-20_1202", "2026-10-20_1230"

    def reports(self) -> dict[str, dict]:
        top = json.loads(self.bm.VIDEO_FILE.read_text())
        earlier = top.pop("earlier", [])
        return {r["name"]: r for r in [top, *(earlier if isinstance(earlier, list) else [earlier])]}

    def states(self) -> dict[str, str]:
        return {name: r["state"] for name, r in self.reports().items()}

    def test_three_movies_at_once_in_any_order(self) -> None:
        from itertools import permutations
        ends = {self.A: ("saved", {"file": "/a.mp4"}), self.B: ("failed", {"folder": "/b", "why": "full"}),
                self.C: ("saved", {"file": "/c.mp4"})}
        for order in permutations(ends):
            with self.subTest(order=order):
                self.bm.VIDEO_FILE.unlink(missing_ok=True)
                expected = {}
                for name in ends:                     # (each is still saved when the next one starts)
                    self.bm.set_video(name, "recording", sound="app")
                    self.assertEqual(self.states(), {**expected, name: "recording"})
                    self.bm.set_video(name, "saving")
                    expected[name] = "saving"
                    self.assertEqual(self.states(), expected)
                for name in order:
                    state, more = ends[name]
                    self.bm.set_video(name, state, **more)
                    expected[name] = state
                    self.assertEqual(self.states(), expected)
                    self.assertLessEqual(more.items(), self.reports()[name].items())
                self.assertEqual(json.loads(self.bm.VIDEO_FILE.read_text())["name"], self.C)   # (the newest first)

    def test_an_old_movie_that_ends_late_is_no_news_of_the_meeting_that_is_on(self) -> None:
        self.bm.set_video(self.A, "saving")
        self.bm.set_video(self.B, "recording", sound="system")
        self.bm.set_video(self.A, "saved", file="/a.mp4")
        now = json.loads(self.bm.VIDEO_FILE.read_text())
        self.assertEqual((now["name"], now["state"], now["sound"]), (self.B, "recording", "system"))
        self.assertEqual(self.states(), {self.A: "saved", self.B: "recording"})

    def test_what_is_over_is_forgotten_in_time_and_what_is_not_stays(self) -> None:
        self.bm.set_video(self.A, "saving")
        for n in range(30):
            self.bm.set_video(f"2026-11-01_{n:04}", "saved", file=f"/{n}.mp4")
            self.assertEqual(self.states().get(self.A), "saving", n)
        self.assertLessEqual(len(self.reports()), 8)
        self.assertIn("2026-11-01_0029", self.states())

    def test_a_movie_that_cannot_be_started_says_so_and_is_tried_again(self) -> None:
        from unittest import mock

        def raises(*_args, **_kwargs):
            raise OSError(28, "No space left on device")
        for refuses in (raises, lambda *_a, **_k: False):
            with self.subTest(refuses=refuses.__name__):
                MovieSound.meeting(self, self.A)
                with mock.patch.object(self.bm, "unit_start", refuses):
                    self.assertEqual(self.bm.stop(), 0)
                    self.assertEqual(self.states(), {self.A: "failed"})
                    self.assertTrue(self.reports()[self.A]["why"])
                    self.assertIn(("Meeting transcript saved", True), self.notes)
                video = self.bm.video_folder(self.A)
                self.assertEqual(Path(self.reports()[self.A]["folder"]), video)
                self.assertLessEqual({"part-1.mov", *self.sound}, {p.name for p in video.iterdir()})
                self.assertEqual(self.bm.cleanup(), 0)
                self.assertEqual((self.units, self.states()), ([f"bmeet-movie-{self.A}"], {self.A: "saving"}))
            MovieSound.again(self)

    def test_the_end_of_what_makes_it_is_the_end_of_saving(self) -> None:
        # (its unit runs this however it ended; one that was killed has said nothing itself)
        from unittest import mock
        for said, state in ((None, "failed"), (("saved", {"file": "/a.mp4"}), "saved"), (("empty", {}), "empty")):
            with self.subTest(said=said):
                MovieSound.meeting(self, self.A)
                after = []

                def started(name, _cmd, after_it=None, asked=after, **more):
                    asked[:] = (after_it or more.get("after") or []) if "movie" in name else asked
                    return True
                with mock.patch.object(self.bm, "unit_start", started):
                    self.assertEqual(self.bm.stop(), 0)
                self.assertEqual(self.states(), {self.A: "saving"})
                self.assertTrue(after, "nobody says so when it is killed")
                if said:
                    self.bm.set_video(self.A, said[0], **said[1])
                self.assertEqual(self.bm.main(after[after.index("-I") + 2:]), 0)
                self.assertEqual(self.states(), {self.A: state})
            MovieSound.again(self)


@unittest.skipUnless(sys.platform == "darwin" and recorder(), "macOS with bmeet-record built")
class OldMovies(unittest.TestCase):
    """The movie of an earlier meeting is still to be made when something else happens."""
    cmd, run_cmd = MeetingRunner.cmd, MeetingRunner.run_cmd
    OLD = "2026-01-02_0304"

    def setUp(self) -> None:
        MeetingRunner.setUp(self)
        self.run_dir, self.folder = self.tmp / "run/bmeet", self.tmp / f"{self.OLD}-video"
        self.folder.mkdir()
        (self.folder / "part-1.mov").write_bytes(b"the picture")
        for track in ("mic", "remote"):
            tones_wav(self.folder / f"part-1-{track}.wav", 1, 440)
        (self.folder / "movie").write_text(f"{self.tmp / self.OLD}-meeting\n")
        self.parts = {p.name: p.read_bytes() for p in self.folder.iterdir()}
        (self.run_dir / "units").mkdir(parents=True)

    def report(self) -> dict:
        try:
            return json.loads((self.run_dir / "meeting-video").read_text())
        except OSError:
            return {}

    def parts_stay(self) -> None:
        self.assertEqual({n: (self.folder / n).read_bytes() for n in self.parts}, self.parts)

    def test_one_that_cannot_be_started_keeps_no_meeting_from_starting(self) -> None:
        # (its unit's log cannot be opened: an error; or its pid file cannot be written: it ends at once)
        for what in ("log", "pid"):
            block = self.run_dir / f"units/bmeet-movie-{self.OLD}.{what}"
            block.mkdir()
            with self.subTest(what=what):
                r = self.run_cmd("start")
                self.assertEqual(r.returncode, 0, r.stderr[-600:])
                self.assertEqual((self.run_dir / "meeting_state").read_text().strip(), "recording")
                self.assertTrue(wait_until(lambda: self.report().get("state") == "failed", timeout=20), self.report())
                self.assertEqual(self.report()["name"], self.OLD)
                self.assertEqual(self.run_cmd("stop").returncode, 0)
                self.parts_stay()
            block.rmdir()
            (self.run_dir / "meeting-video").unlink(missing_ok=True)

    def test_one_whose_program_is_gone_is_not_called_saving(self) -> None:
        # (its unit runs, and cannot run make-movie: the Python that is to do it is not there)
        from unittest import mock
        with mock.patch.dict(os.environ, self.env):
            bm = load(MACOS / "bmeet-meeting", "bmeet_meeting_gone_program_test")
            real = bm.unit_start

            def started(name, cmd, **more):
                return real(name, [str(self.tmp / "no-python"), *cmd[1:]] if name.startswith("bmeet-movie-") else cmd, **more)
            with mock.patch.object(bm, "unit_start", started):
                self.assertEqual(bm.start(False), 0)
            self.assertEqual(bm.meeting_state(), "recording")
            log = self.run_dir / f"units/bmeet-movie-{self.OLD}.log"
            self.assertTrue(wait_until(lambda: "no-python" in log.read_text()), "its unit did not run")
            self.assertTrue(wait_until(lambda: not bm.unit_active(f"bmeet-movie-{self.OLD}")))
            said = self.report()
            self.assertEqual((said["name"], said["state"], said.get("folder")), (self.OLD, "failed", str(self.folder)))
            self.assertTrue(said["why"])
            self.parts_stay()
            self.assertFalse((self.folder / "failed").exists())       # (that would be for good)
            self.assertEqual(bm.stop(), 0)
            self.assertEqual(bm.cleanup(), 0)                         # (tried again: bmeet-record looks at the parts)
            self.assertTrue(wait_until((self.folder / "failed").exists, timeout=20))
            self.parts_stay()

    def test_a_report_that_cannot_be_written_stops_nothing(self) -> None:
        (self.run_dir / "meeting-video").mkdir()
        r = self.run_cmd("start")
        self.assertEqual(r.returncode, 0, r.stderr[-600:])
        self.assertEqual((self.run_dir / "meeting_state").read_text().strip(), "recording")
        r = self.run_cmd("stop")
        self.assertEqual(r.returncode, 0, r.stderr[-600:])

    def test_a_meeting_does_not_wait_for_old_movies(self) -> None:
        # (what makes them starts after the recorder, however many there are)
        from unittest import mock
        with mock.patch.dict(os.environ, self.env):
            bm = load(MACOS / "bmeet-meeting", "bmeet_meeting_old_movies_test")
            units = []

            def started(name, *_args, **_kwargs):
                units.append(name)
                if name == "bmeet-meeting-audio":
                    (bm.AUDIO_ROOT / bm.read_first_line(bm.STAMP_FILE) / "part-1.tracks").write_text(
                        "mic started\nremote started\n")
                return True
            with mock.patch.object(bm, "unit_start", started), mock.patch.object(bm, "unit_active", lambda name: name in units), \
                    mock.patch.object(bm, "whisper_up", lambda: None):
                self.assertEqual(bm.start(False), 0)
        self.assertEqual(units[0], "bmeet-meeting-audio", units)

    def test_one_whose_maker_dies_is_not_saved_for_ever(self) -> None:
        # (what it says cannot be read: make-movie itself ends with an error)
        (self.tmp / "record").write_text("#!/bin/sh\nprintf '\\377\\376' >&2\nexit 1\n")
        (self.tmp / "record").chmod(0o755)
        self.env["BMEET_RECORD"] = str(self.tmp / "record")
        self.assertEqual(self.run_cmd("cleanup").returncode, 0)
        self.assertTrue(wait_until(lambda: self.report().get("state") == "failed", timeout=15), self.report())
        self.assertTrue(self.report()["why"])
        self.parts_stay()


def bmeet_app() -> Path | None:
    app = MACOS / ".build/release/BMeet"
    return app if app.exists() else None


@unittest.skipUnless(sys.platform == "darwin" and recorder() and bmeet_app() and FFMPEG,
                     "macOS with BMeet and bmeet-record built, and ffmpeg")
class VideoWindow(unittest.TestCase):
    """Start Meeting with Video… from the click to the movie: BMeet.app's own code (BMeet
    --video-check), bmeet-meeting and bmeet-record, with a painted window in place of macOS's picker
    and stream (red, blue after `switch` seconds; its application plays 660 Hz) and sound files in
    place of the devices (the microphone 440 Hz; the Mac 660 and 880 Hz).

    BMEET_TEST_MOVIES=FOLDER keeps the movies of the two sounds there, as app.mp4 and system.mp4, and
    those of an encoder that is slow to start as app-slow.mp4 and system-slow.mp4."""

    def setUp(self) -> None:
        MeetingRunner.setUp(self)
        self.run_dir, self.meetings = self.tmp / "run/bmeet", self.tmp / "Meetings"
        tones_wav(self.tmp / "mic.wav", 40, 440)
        tones_wav(self.tmp / "system.wav", 40, 660, 880)
        self.env.update(BMEET_RECORD_SYSTEM_FILE=str(self.tmp / "system.wav"), BMEET_PYTHON=PY,
                        BMEET_SRC=str(MACOS.parent), BMEET_LOGS=str(self.tmp / "logs"),
                        CFFIXED_USER_HOME=str(self.tmp / "home"))

    def check(self, *acts: str, stems: Path | None = None) -> dict[str, dict]:
        """What BMeet said after each act (the last one of a name). `stems`: a folder for the tracks and the
        pictures of the parts as they were recorded, which are gone once the movie is made."""
        over = threading.Event()

        def keep() -> None:
            stems.mkdir()
            while not over.wait(0.05):
                for track in (*self.run_dir.glob("meeting-audio/*/part-*.wav"), *self.tmp.glob("*-video/part-*.mov")):
                    try:
                        shutil.copy(track, stems / track.name)
                    except OSError:       # (gone just now)
                        pass

        keeper = threading.Thread(target=keep) if stems else None
        if keeper:
            keeper.start()
        try:
            r = subprocess.run([str(bmeet_app()), "--video-check", *acts], env=self.env, cwd=self.tmp, capture_output=True,
                               text=True, timeout=120)
        finally:
            over.set()
            if keeper:
                keeper.join()
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-3000:])
        lines = [json.loads(line) for line in r.stdout.splitlines()]
        self.assertEqual([line["act"] for line in lines], list(acts))
        return {line["act"]: line for line in lines}

    def movie(self, said: dict, keep: str = "") -> Path:
        self.assertEqual((said["video"] or {}).get("state"), "saved", said)
        movie = Path(said["video"]["file"])
        self.assertEqual(movie.parent, self.meetings)
        if keep and os.environ.get("BMEET_TEST_MOVIES"):
            shutil.copy(movie, Path(os.environ["BMEET_TEST_MOVIES"]) / keep)
        return movie

    def assertNothingStarted(self, said: dict) -> None:
        self.assertEqual((said["phase"], said["meeting"], said["capturing"], said["video"]), ("idle", "idle", False, None), said)
        self.assertFalse((self.run_dir / "meeting-toggle.started").exists())
        self.assertEqual(list(self.meetings.glob("*")) + list(self.tmp.glob("*-video")), [])
        self.assertEqual([p for p in self.run_dir.glob("*") if p.is_socket()], [])

    def test_the_window_and_its_applications_sound(self) -> None:
        for name, acts in (("app.mp4", []), ("app-slow.mp4", ["slow:0.5"])):     # (slow: the encoder's start)
            with self.subTest(name):
                self.window_and_its_sound(name, *acts)

    def window_and_its_sound(self, name: str, *acts: str) -> None:
        said = self.check(*acts, "switch:2", "start", "pick:window", "until:4", "stop", "saved")
        self.assertEqual(len(said["start"]["asked"]), 1)
        self.assertIn("other windows and tabs", said["start"]["asked"][0])
        self.assertEqual((said["start"]["phase"], said["start"]["captures"]), ("choosing", 0))   # (nothing before the choice)
        on = said["until:4"]
        self.assertEqual((on["phase"], on["meeting"], on["capturing"]), ("recording", "recording", True))
        self.assertEqual((on["video"]["sound"], on["icon"]), ("app", "video.fill"))
        self.assertEqual((said["saved"]["phase"], said["saved"]["capturing"]), ("idle", False))
        self.assertIn("Meeting video saved", said["saved"]["posts"])
        self.assertIn("Show the Last Video in Finder", said["saved"]["menu"])
        movie = self.movie(said["saved"], name)
        seconds, streams = movie_streams(movie)
        self.assertEqual(sorted(s.split(":")[0] for s in streams), ["Audio", "Video"])
        self.assertAlmostEqual(seconds, 4.4, delta=0.6)
        self.assertEqual([movie_colour(movie, t) for t in (0.1, 1.8, 2.2, 3.8)], ["red", "red", "blue", "blue"])
        self.assertEqual(tones_in(movie_sound(movie), 0.3, 3.8), {440, 660})       # (never the Mac's 880)
        # a window that moves looks smooth: (almost) every picture macOS gives while it records is in the movie
        given, written = said["saved"]["pictures"]
        self.assertGreater(given, 4 * 24, said["saved"]["pictures"])
        self.assertGreaterEqual(written, given * 0.95, said["saved"]["pictures"])
        self.assertAlmostEqual(len(movie_pictures(movie)), written, delta=1)
        self.assertEqual([p for p in self.run_dir.glob("*") if p.is_socket() and p.name != "agent.sock"], [])

    def test_everything_the_mac_plays_when_the_setting_says_so(self) -> None:
        (self.tmp / "config/bmeet/video-audio").write_text("system\n")
        for name, acts in (("system.mp4", []), ("system-slow.mp4", ["slow:0.5"])):
            with self.subTest(name):
                said = self.check(*acts, "switch:2", "start", "pick:window", "until:4", "stop", "saved")
                self.assertIn("every application", said["start"]["asked"][0])
                self.assertEqual((said["until:4"]["video"]["sound"], said["until:4"]["window_sound"]), ("system", False))
                movie = self.movie(said["saved"], name)
                self.assertEqual([movie_colour(movie, t) for t in (0.1, 1.8, 2.2, 3.8)], ["red", "red", "blue", "blue"])
                self.assertEqual(tones_in(movie_sound(movie), 0.3, 3.8), {440, 660, 880})

    def test_no_window_no_meeting(self) -> None:
        for acts in (["start:no"], ["start", "pick:cancel"], ["start", "pick:display"], ["start", "pick:failed"],
                     ["start", "pick:denied"], ["start", "forget"], ["start", "forget", "pick:window"], ["pick:window"]):
            with self.subTest(acts=acts):
                said = self.check(*acts)[acts[-1]]
                self.assertNothingStarted(said)
                self.assertEqual(bool(said["posts"]), acts[-1] in ("pick:display", "pick:failed", "pick:denied"), said)

    def test_one_question_at_a_time(self) -> None:
        # (the menu bar still answers while the question is open: the item is clicked again)
        said = self.check("start:twice", "pick:cancel")
        self.assertEqual((len(said["start:twice"]["asked"]), said["start:twice"]["phase"]), (1, "choosing"))
        self.assertNothingStarted(said["pick:cancel"])

    def test_pauses_leave_no_trace_of_a_window_that_stands_still(self) -> None:
        # (macOS sends a picture only when the window changes: here once, before the recording, and in the pause)
        said = self.check("still", "start", "pick:window", "until:1.5", "pause", "paint:blue", "wait:1", "resume", "wait:1.5",
                          "stop", "saved")
        self.assertEqual((said["pause"]["meeting"], said["pause"]["icon"]), ("paused", "pause.circle"))
        movie = self.movie(said["saved"])
        seconds, _ = movie_streams(movie)
        self.assertLess(seconds, 4.6)
        first = said["saved"]["parts"][0]
        self.assertAlmostEqual(seconds, sum(said["saved"]["parts"]), delta=0.3)
        self.assertEqual([movie_colour(movie, t) for t in (0.1, first - 0.3, first + 0.2, seconds - 0.2)],
                         ["red", "red", "blue", "blue"])

    def test_a_closed_window_ends_the_meeting(self) -> None:
        said = self.check("start", "pick:window", "until:2", "close", "saved")
        end = said["saved"]
        self.assertEqual((end["phase"], end["meeting"], end["capturing"]), ("idle", "idle", False))
        why = "The meeting ended: BMeet can no longer record the window"
        self.assertIn(why, end["posts"])
        self.assertIn(why, end["menu"])
        movie = self.movie(end)
        self.assertEqual(movie_colour(movie, 1), "red")
        self.assertEqual(tones_in(movie_sound(movie), 0.3, 1.7), {440, 660})

    def test_what_was_said_is_what_is_recorded(self) -> None:
        # the setting changes after the question, then another window is chosen in macOS's own menu
        said = self.check("start", "sound:system", "pick:window", "until:1", "pick:window", "pick:cancel", "until:2",
                          "stop", "saved")
        self.assertEqual((said["until:2"]["captures"], said["until:2"]["phase"]), (1, "recording"))
        self.assertEqual(tones_in(movie_sound(self.movie(said["saved"])), 0.3, 1.7), {440, 660})

    def test_another_meeting_is_left_alone(self) -> None:
        said = self.check("start", "meeting", "pick:window", "wait:1", "start", "stop")
        on = said["wait:1"]
        self.assertEqual((on["phase"], on["meeting"], on["capturing"], on["captures"]), ("idle", "recording", False, 0))
        self.assertIsNone(said["stop"]["video"])
        self.assertEqual(list(self.meetings.glob("*.mp4")), [])

    def test_quitting_ends_it_and_keeps_what_there_is(self) -> None:
        self.check("start", "pick:window", "until:2", "quit")
        state = lambda: json.loads((self.run_dir / "meeting-video").read_text())
        self.assertTrue(wait_until(lambda: state()["state"] not in ("recording", "saving"), timeout=40), state())
        movie = self.movie({"video": state()})
        self.assertEqual(movie_colour(movie, 1.5), "red")

    def busy_mac(self, seconds: float) -> None:
        """The next `bmeet-meeting start` of BMeet.app begins so much later."""
        python = self.tmp / "busy-python"
        python.write_text(f'#!/bin/sh\ncase " $* " in *" start "*) mkdir "$0.once" 2>/dev/null && sleep {seconds} ;; esac\n'
                          f'exec "{PY}" "$@"\n')
        python.chmod(0o755)
        self.env["BMEET_PYTHON"] = str(python)

    def ended_movie(self) -> Path:
        """The movie of the meeting that ended, once bmeet-meeting has made it."""
        state = lambda: json.loads((self.run_dir / "meeting-video").read_text())
        self.assertTrue(wait_until(lambda: state()["state"] not in ("recording", "saving"), timeout=40), state())
        return self.movie({"video": state()})

    def test_a_late_start_does_not_get_the_next_window(self) -> None:
        # a window is chosen, and closed before the meeting has started; then another one is chosen. The
        # first start, which was held up, comes while BMeet waits for the second window's picture.
        for first, second, tones in (("app", "app", {440, 660}), ("system", "app", {440, 660}), ("app", "system", {440, 660, 880})):
            with self.subTest(first=first, second=second):
                self.setUp()
                self.busy_mac(1.5)
                said = self.check(f"sound:{first}", "start", "picked:window", "wait:0.5", "close", "wait:0.2", f"sound:{second}",
                                  "blank:3", "start", "picked:window", "wait:7", "stop")
                self.assertEqual(said["wait:0.2"]["phase"], "idle")
                on = said["wait:7"]
                logs = [f"{p.name}:\n{p.read_text()}" for p in (*self.tmp.glob("logs/*.log"), *self.run_dir.glob("units/*.log"))]
                self.assertEqual((on["phase"], on["meeting"], on["capturing"]), ("recording", "recording", True),
                                 "\n".join([str(on["posts"]), str(on["menu"]), *logs]))
                self.assertEqual((on["video"]["sound"], on["window_sound"]), (second, second == "app"))
                self.assertEqual(tones_in(movie_sound(self.ended_movie()), 0.3, 1.7), tones)
                titles = [m["title"] for m in json.loads(subprocess.run(
                    [PY, "-I", str(MACOS / "bmeet-meeting"), "list"], env=self.env, capture_output=True, text=True).stdout)]
                self.assertEqual(len(titles), 1, titles)            # (the first start left no meeting)
                self.assertNotIn("The meeting ended: BMeet can no longer record the window", on["posts"])

    def test_a_late_answer_of_the_picker_chooses_nothing(self) -> None:
        said = self.check("start", "forget", "start", "late:window", "wait:1", "forget")
        self.assertEqual((said["wait:1"]["phase"], said["wait:1"]["captures"]), ("choosing", 0))
        self.assertNothingStarted(said["forget"])

    def test_a_stop_ends_a_start(self) -> None:
        # (the window is recorded already, but bmeet-meeting has not begun to start the meeting)
        for press in ("press:stop", "press:toggle", "terminate"):
            with self.subTest(press=press):
                self.setUp()          # (a meeting that goes on is not the next one's)
                self.busy_mac(1.5)
                said = self.check("start", "picked:window", "wait:0.5", press, "wait:5")
                self.assertEqual((said["wait:0.5"]["phase"], said["wait:0.5"]["capturing"]), ("starting", True))
                self.assertNothingStarted(said["wait:5"])

    def test_the_shortcut_and_quitting_end_the_meeting(self) -> None:
        for press in ("press:stop", "press:toggle", "terminate"):
            with self.subTest(press=press):
                said = self.check("start", "pick:window", "until:2", press, "wait:3")
                self.assertEqual((said["wait:3"]["phase"], said["wait:3"]["meeting"], said["wait:3"]["capturing"]),
                                 ("idle", "idle", False))
                self.assertEqual(tones_in(movie_sound(self.ended_movie()), 0.3, 1.7), {440, 660})

    def test_the_sound_of_each_part_is_whole(self) -> None:
        # The window's application plays 660 Hz; paused, 880 and then 550, which it goes on with. Each
        # part has it from its first moment to its last, however long the encoder takes to start and
        # however late macOS gives the sound, and nothing of the pause.
        for acts in ([], ["slow:0.5"], ["behind:0.3"]):
            with self.subTest(acts=acts):
                stems = self.tmp / f"stems{len(list(self.tmp.glob('stems*')))}"
                said = self.check(*acts, "start", "pick:window", "until:2", "pause", "tone:880", "wait:1", "tone:550", "wait:0.6",
                                  "resume", "wait:2", "stop", "saved", stems=stems)
                sound = movie_sound(self.movie(said["saved"]))
                first, second = said["saved"]["parts"]
                tracks = [wav_samples(stems / f"part-{n}-remote.wav") for n in (1, 2)]
                for what, heard, start, seconds, tone in (("movie", sound, 0.0, first, 660), ("movie", sound, first, second, 550),
                                                          ("track", tracks[0], 0.0, first, 660), ("track", tracks[1], 0.0, second, 550)):
                    with self.subTest(acts=acts, what=what, tone=tone):
                        at = lambda a, b: heard[int((start + a) * 16000):int((start + b) * 16000)]
                        loud = [round(level(at(t, t + 0.05), tone), 2) for t in (0.01, 0.05, 0.1, 0.2)]
                        self.assertGreater(min(loud), 0.15, loud)
                        last = [round(level(at(seconds - t, seconds - t + 0.05), tone), 2) for t in (0.4, 0.2, 0.1, 0.06)]
                        self.assertGreater(min(last), 0.15, last)
                        self.assertLess(max(level(at(t / 20, t / 20 + 0.1), 880) for t in range(int(seconds * 20) - 2)), 0.02)

    def test_a_part_ends_with_the_pause_also_when_bmeet_is_busy(self) -> None:
        # (the window turns blue after the part has ended, before BMeet.app comes to hear of that)
        said = self.check("switch:3", "start", "pick:window", "until:2", "busy:1.6", "pause", "wait:2.5", "stop", "saved")
        first = said["saved"]["parts"][0]
        self.assertLess(first, 2.95)
        movie = self.movie(said["saved"])
        self.assertAlmostEqual(movie_streams(movie)[0], first, delta=0.1)
        self.assertEqual({movie_colour(movie, t / 10) for t in range(int(first * 10) - 1)}, {"red"})
        self.assertLess(max(movie_pictures(movie)), first)

    def test_a_part_ends_with_the_pause_also_when_bmeet_hears_of_it_late(self) -> None:
        # (what the window shows in the pause comes before the word that the part has ended: twice a new
        # picture, or 30 a second. Without that delay, the control, nothing of it is in the movie either)
        for what, first_acts, late in (("control", ["still", "sound:system"], []), ("two pictures", ["still", "sound:system"], ["deaf"]),
                                       ("many", ["sound:app"], ["deaf"])):
            with self.subTest(what):
                said = self.check(*first_acts, "start", "pick:window", "until:1.5", *late, "pause", "paint:blue", "wait:0.4",
                                  "paint:red", "wait:0.4", *(["hears"] if late else []), "wait:0.4", "resume", "wait:1.5",
                                  "stop", "saved", stems=self.tmp / f"parts of {what}")
                first, second = said["saved"]["parts"]
                part = self.tmp / f"parts of {what}/part-1.mov"        # (kept when a movie is not complete)
                self.assertAlmostEqual(movie_streams(part)[0], first, delta=0.02)
                self.assertLess(max(movie_pictures(part)), first)
                self.assertEqual(stored_colours(part), {"red"})
                movie = self.movie(said["saved"])
                self.assertEqual(stored_colours(movie), {"red"})
                self.assertAlmostEqual(movie_streams(movie)[0], first + second, delta=0.05)
                shown = movie_pictures(movie)
                self.assertLess(max(shown), first + second)
                self.assertEqual(shown, sorted(set(shown)))
                self.assertLess(min(abs(t - first) for t in shown), 0.02)       # (the second part starts with its own)
                sound = movie_sound(movie)
                for start, end in ((0.2, first - 0.1), (first + 0.1, first + second - 0.2)):
                    self.assertLessEqual({440, 660}, tones_in(sound, start, end))
                movie.unlink()

    def test_no_picture_is_later_than_its_part(self) -> None:
        # (macOS says when a picture is shown, which can be a moment from now)
        said = self.check("ahead:0.4", "start", "pick:window", "until:1.5", "pause", "resume", "wait:1.5", "stop", "saved")
        first, second = said["saved"]["parts"]
        movie = self.movie(said["saved"])
        self.assertAlmostEqual(movie_streams(movie)[0], first + second, delta=0.05)
        shown = movie_pictures(movie)
        self.assertLess(max(shown), first + second)
        self.assertLess(min(abs(t - first) for t in shown), 0.02)       # (the second part starts with its own)

    def test_a_failure_stays_in_the_menu(self) -> None:
        # (notifications may be off, or gone when you look)
        for acts, why in ((["pick:display"], "Meeting not started: choose one window"),
                          (["pick:failed"], "Meeting not started: macOS did not show the windows"),
                          (["pick:denied"], "Meeting not started: macOS did not let BMeet record the window"),
                          (["picked:window", "close"], "Meeting not started: BMeet gets no picture of the window")):
            with self.subTest(acts=acts):
                said = self.check("start", *acts, "wait:3", "start", "forget")
                self.assertIn(why, said["wait:3"]["posts"])
                self.assertIn(why, said["wait:3"]["menu"])
                self.assertNotIn(why, said["forget"]["menu"])        # (the next start is another one)
        with self.subTest("the recorder does not start"):
            self.env["BMEET_RECORD"] = "/usr/bin/false"
            self.assertIn("The meeting with video did not start", self.check("start", "pick:window")["pick:window"]["menu"])

    def test_nothing_is_called_saved_before_it_is(self) -> None:
        said = self.check("start", "pick:window", "until:1", "close", "saved")["saved"]
        ended = said["posts"].index("The meeting ended: BMeet can no longer record the window")
        self.assertNotRegex(said["texts"][ended], r"\b(is|are) saved\b")
        self.assertIn("Meeting video saved", said["posts"][ended + 1:])

    def test_sound_that_cannot_be_read_is_not_silence(self) -> None:
        why = "BMeet cannot record the sound of the window's application"
        for act, broken in (("broken", True), ("mute", False)):
            with self.subTest(act=act):
                said = self.check(act, "start", "pick:window", "until:2", "stop", "saved")
                self.assertEqual((said["until:2"]["phase"], why in said["until:2"]["posts"], why in said["until:2"]["menu"]),
                                 ("recording", broken, broken))
                self.assertEqual(why in said["saved"]["menu"], broken)
                self.assertLessEqual(said["saved"]["posts"].count(why), 1)
                self.assertEqual(tones_in(movie_sound(self.movie(said["saved"])), 0.3, 1.7), {440})   # (never the Mac's)

    def test_a_check_never_gets_near_a_real_ram_disk(self) -> None:
        # bmeet-meeting makes one unless BMEET_NO_RAMDISK is exactly 1, so BMeet refuses anything else
        # before it runs a thing. (In place of Python a script that only leaves a note: no runner here.)
        python, note = self.tmp / "python", self.tmp / "python.ran"
        python.write_text('#!/bin/sh\n: > "$0.ran"\n')
        python.chmod(0o755)
        for value, status in (("0", 2), ("", 2), ("true", 2), ("11", 2), (" 1", 2), ("1", 0)):
            with self.subTest(value=value):
                note.unlink(missing_ok=True)
                r = subprocess.run([str(bmeet_app()), "--video-check", "meeting"], cwd=self.tmp, capture_output=True, text=True,
                                   timeout=60, env=dict(self.env, BMEET_PYTHON=str(python), BMEET_NO_RAMDISK=value))
                self.assertEqual((r.returncode, note.exists()), (status, status == 0), r.stderr)
                self.assertEqual("BMEET_NO_RAMDISK" in r.stderr, status == 2, r.stderr)

    def test_a_check_does_not_ask_macos_about_the_microphone(self) -> None:
        said = self.check("microphone")["microphone"]["microphone"]
        self.assertEqual(said, {"looks": 0, "denied": False, "allowed": True})

    def test_the_stream_macos_gets(self) -> None:
        # (what BMeet asks of ScreenCaptureKit, without asking it: one window, never larger than the movie may be)
        said = self.check("stream:1512,945,2,app", "stream:300,1500,2,system", "stream:640,360,1,app")
        app, tall, small = said.values()
        self.assertEqual(app["picker"], ["window"])
        self.assertEqual(app["answers"], [True, False])   # (an answer about some stream chooses no window)
        self.assertEqual((app["stream"]["sound"], tall["stream"]["sound"]), (True, False))
        self.assertEqual((small["stream"]["width"], small["stream"]["height"]), (640, 360))
        for line, shape in ((app, 1512 / 945), (tall, 300 / 1500)):
            w, h = line["stream"]["width"], line["stream"]["height"]
            self.assertAlmostEqual(w / h, shape, delta=0.01)
            self.assertLessEqual(max(w, h), 2560)
            self.assertEqual((w % 2, h % 2), (0, 0))
            self.assertFalse(line["stream"]["child_windows"])
            self.assertTrue(line["stream"]["own_sound_left_out"])


FAKE_RECORD = r'''
# bmeet-record meeting DIR [--mic-only] [--state FILE] [--pointer FILE] without devices: a part per
# stretch of "recording". FAKE_RECORD_DIE_AFTER=SECONDS: it dies then (and leaves its pointer).
import os, signal, sys, time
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
# FAKE_SLOW_START=SECONDS: it takes so long to start its devices; FAKE_LOOKS_EVERY=SECONDS: how often it
# looks at the state; FAKE_NO_END: it does not say that a part of a meeting with video ended;
# FAKE_PART_HOLD=FILE: the devices of a part after the first start only once FILE exists
time.sleep(float(os.environ.get("FAKE_SLOW_START") or 0))
hold = os.environ.get("FAKE_PART_HOLD")
while not stop and first(state) in ("recording", "paused"):
    if first(state) == "recording" and not recording:
        part += 1
        (folder / f"part-{part}-mic.wav").write_bytes(bytes(44 + 32000))
        while hold and part > 1 and not stop and not Path(hold).exists():
            time.sleep(0.05)
        recording = True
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
        if "--window" in args and not os.environ.get("FAKE_NO_END"):
            (folder / f"part-{part}.end").write_text("1.000000\n")
    recording = first(state) == "recording"
    if die and time.monotonic() - t0 > die:
        os._exit(1)
    time.sleep(float(os.environ.get("FAKE_LOOKS_EVERY") or 0.1))
if first(pointer) == str(folder):
    pointer.unlink()
'''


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
                  "FAKE_NO_TRACKS", "BMEET_TRACKS_WAIT", "FAKE_SLOW_START", "FAKE_LOOKS_EVERY", "FAKE_NO_END",
                  "FAKE_PART_HOLD"):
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
        self.assertFalse(folder.exists())
        self.assertEqual(self.rows(), [("completed", str(md))])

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
            (folder / "part-1-mic.wav").write_bytes(bytes(44) + b"sound")
            words = "### You\n\n*[00:00]* Hello, everyone.\n"
            (folder / "live.md").write_text("# Meeting\n\n## Transcript\n\n" + words)
            md = self.tmp / "meeting.md"
            md.write_text("# Meeting\n\n## Summary\n\n" + words + "\n## Transcript\n\n*(no speech detected)*\n")
            self.assertFalse(bm.words_saved(folder, md))

    def test_names_and_wrapping_do_not_hide_saved_words(self) -> None:
        from unittest.mock import patch
        with patch.dict(os.environ, self.env):
            bm = load(MACOS / "bmeet-meeting", "bmeet_meeting_saved_words_test")
            folder = bm.AUDIO_ROOT / "meeting"
            folder.mkdir(parents=True)
            (folder / "part-1-mic.wav").write_bytes(bytes(44) + b"sound")
            (folder / "live.md").write_text("# Meeting\n\n## Transcript\n\n### You\n\n*[00:00]* Hello, everyone.\n")
            md = self.tmp / "meeting.md"
            md.write_bytes(b"# Meeting\r\n\r\n## Summary\r\n\r\nNotes.\r\n\r\n"
                           b"## Transcript\r\n\r\n### Alex\r\n\r\n*[00:01]* Hello,\r\n everyone.\r\n")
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

            def unit_start(name, cmd, after=None, nice=0, ran=ran):
                if ran and name.startswith("bmeet-speakers-"):   # (it ran and ended at once, after and all)
                    md.write_text("# Speakers\n\n## Transcript\n\n### Alex\n\n*[00:00]* Good morning.\n")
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

    def runner(self, name: str):
        """bmeet-meeting in this process, with this test's folders."""
        from unittest import mock
        env = mock.patch.dict(os.environ, self.env)
        env.start()
        self.addCleanup(env.stop)
        return load(MACOS / "bmeet-meeting", name)

    def test_a_recorder_that_cannot_be_run_is_no_meeting(self) -> None:
        # (its unit runs, and finds no program there, or one it may not run)
        good, locked = self.env["BMEET_RECORD"], self.tmp / "not-a-program"
        locked.write_text("")
        units = self.run_dir / "units"
        for recorder_ in (self.tmp / "no-recorder", locked):
            for args in (("start",), ("toggle",), ("start", "--in-person"), VideoStart.START):
                with self.subTest(recorder=recorder_.name, args=args):
                    self.env["BMEET_RECORD"] = str(recorder_)
                    r = self.run_cmd(*args)
                    said = (r.returncode, self.state(), (units / "bmeet-live.log").exists())
                    self.wait_for(lambda: recorder_.name in (units / "bmeet-meeting-audio.log").read_text(), 10)  # (it ran)
                    notes = self.notes()
                    left = [self.rows(), *(sorted(p.name for p in d.glob(what)) for d, what in (
                        (self.run_dir / "meeting-audio", "*"), (self.tmp, "*-video"), (units, "*.pid")))]
                    self.run_cmd("stop")        # (for the next one, should this one be taken for a meeting)
                    for file in (self.tmp / "notes.jsonl", self.tmp / "index.db", *units.iterdir()):
                        file.unlink(missing_ok=True)
                    self.assertEqual(said, (1, "idle", False), r.stderr)       # (nor is anything transcribed)
                    self.assertEqual(notes, [("Meeting NOT started", False)])
                    self.assertEqual(left, [[], [], [], []])
        self.env["BMEET_RECORD"] = good
        self.started()
        self.assertEqual((self.state(), self.run_cmd("stop").returncode), ("recording", 0))

    def test_a_unit_has_started_once_its_command_runs(self) -> None:
        bm = self.runner("bmeet_meeting_unit_start_test")
        bm.UNITS.mkdir(parents=True)
        pid_file, told = bm.UNITS / "bmeet-test.pid", self.tmp / "told"
        after = ["/bin/sh", "-c", f'echo "$BMEET_UNIT_STATUS" >> "{told}"']
        before = sorted(os.listdir("/dev/fd"))
        for n in range(3):
            pid_file.write_text(f"{os.getpid()}\n")      # (left behind, its number another process's now)
            self.assertFalse(bm.unit_start("bmeet-test", [str(self.tmp / "nothing-here")], after=after))
            self.assertFalse(pid_file.exists())
            self.assertFalse(told.exists(), "what started it says so, not `after`")
            for command, status in ((["/usr/bin/true"], "0"), (["/bin/sh", "-c", "exit 7"], "7")):   # (over at once)
                self.assertTrue(bm.unit_start("bmeet-test", command, after=after, nice=n))
                self.wait_for(lambda: not pid_file.exists(), 10)
                self.assertEqual(told.read_text().split(), [status])
                told.unlink()
        self.assertEqual(sorted(os.listdir("/dev/fd")), before)
        # what says so is no business of the command's: it has its three files, and those of ls itself
        self.assertTrue(bm.unit_start("bmeet-fds", ["/bin/sh", "-c", f'ls /dev/fd > "{told}"']))
        self.wait_for(lambda: not (bm.UNITS / "bmeet-fds.pid").exists(), 10)
        plain = subprocess.run(["/bin/sh", "-c", "ls /dev/fd"], capture_output=True, text=True).stdout
        self.assertEqual(told.read_text().split(), plain.split())

    def test_a_unit_stopped_as_soon_as_it_has_started_leaves_nothing(self) -> None:
        bm = self.runner("bmeet_meeting_unit_stop_test")
        for _ in range(5):
            self.assertTrue(bm.unit_start("bmeet-test", ["/bin/sleep", "60"]))
            group = bm.unit_pid("bmeet-test")
            bm.unit_stop("bmeet-test", timeout=5)
            self.assertFalse((bm.UNITS / "bmeet-test.pid").exists())
            self.assertEqual(subprocess.run(["pgrep", "-g", str(group)], capture_output=True, text=True).stdout, "")

    def test_a_unit_that_hangs_before_its_command_never_runs_it_later(self) -> None:
        from unittest import mock
        bm = self.runner("bmeet_meeting_unit_hangs_test")
        go, late, who = (self.tmp / n for n in ("go", "late", "who"))
        hangs = self.tmp / "hangs"
        hangs.write_text(f'#!/bin/sh\necho $$ >> "{who}"\nwhile [ ! -e "{go}" ]; do sleep 0.05; done\ntouch "{late}"\n')
        hangs.chmod(0o755)
        with mock.patch.object(bm, "PYTHON", str(hangs)), mock.patch.object(bm, "UNIT_WAIT", 1, create=True):
            self.assertFalse(bm.unit_start("bmeet-test", ["/usr/bin/true"]), "nothing says that it runs")
            self.assertEqual(bm.start(False), 1)            # (a meeting nobody records)
        self.assertEqual(self.state(), "idle")
        self.assertFalse((bm.UNITS / "bmeet-live.log").exists())
        self.assertEqual(self.notes(), [("Meeting NOT started", False)])
        pids = [int(p) for p in who.read_text().split()]
        self.assertEqual([alive(p) for p in pids], [False, False])
        go.touch()
        self.assertFalse(wait_until(late.exists, timeout=1))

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
        # (its unit was killed, so no `after` ran: the marker and the audio are all that is left)
        audio = self.run_dir / "meeting-audio"
        live = "# M\n\n## Meeting Info\n\n- **Speakers:** You\n\n## Transcript\n\n### You\n\nhello\n"
        for name, md_text in (("2026-01-01_1000", None), ("2026-01-01_1100", live)):
            folder = audio / name
            folder.mkdir(parents=True)
            (folder / "part-1-mic.wav").write_bytes(bytes(44 + 32000))
            (folder / "live.md").write_text(live)
            md = self.tmp / f"{name}-meeting.md"
            if md_text:
                md.write_text(md_text)
            (folder / "speaker-pass").write_text(f"{md}\n")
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


class VideoStart(unittest.TestCase):
    """What bmeet-meeting answers for a meeting with video, with a stand-in recorder: 0 for a start only
    when a recorder records, for a stop only when the meeting is over, for a pause when its part is."""
    remove_fixture, cmd, run_cmd = MeetingStandIns.remove_fixture, MeetingStandIns.cmd, MeetingStandIns.run_cmd
    state, folder, rows = MeetingStandIns.state, MeetingStandIns.folder, MeetingStandIns.rows
    wait_for, settled, runner = MeetingStandIns.wait_for, MeetingStandIns.settled, MeetingStandIns.runner
    START = ("start", "--video", "/nobody/w.sock", "--sound", "app")

    def setUp(self) -> None:
        MeetingStandIns.setUp(self)
        self.recorder = self.run_dir / "units/bmeet-meeting-audio.pid"

    def starting(self) -> subprocess.Popen:
        """A start that waits for its recorder's first part, and holds meeting.lock."""
        p = subprocess.Popen(self.cmd(*self.START), env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(end_process, p)
        self.wait_for(self.recorder.exists)
        self.assertIsNone(p.poll())
        self.assertEqual(self.state(), "recording")
        return p

    def test_a_start_needs_a_recorder_that_records(self) -> None:
        for what, env in (("stalled", {"FAKE_NO_TRACKS": "1", "BMEET_TRACKS_WAIT": "1"}),
                          ("dead", {"FAKE_RECORD_DIE_AFTER": "0.00001"})):
            with self.subTest(recorder=what):
                (self.tmp / "notes.jsonl").unlink(missing_ok=True)
                with contextlib.suppress(FileNotFoundError):
                    (self.tmp / "index.db").unlink()
                old = set(self.tmp.glob("*-recording*"))
                before, self.env = self.env, dict(self.env, **env)
                r = self.run_cmd(*self.START)
                self.env = before
                self.assertEqual((r.returncode, self.state()), (1, "idle"), r.stderr)
                self.assertFalse((self.run_dir / "meeting-toggle.started").exists())
                self.assertFalse((self.run_dir / "meeting-video").exists())
                self.assertFalse((self.run_dir / "units/bmeet-live.log").exists())       # (no transcript of nothing)
                self.settled()
                self.assertEqual(notes_in(self.tmp / "notes.jsonl"), [("Meeting NOT started", False)])
                self.assertEqual(list((self.run_dir / "meeting-audio").iterdir()) + list(self.tmp.glob("*-video")), [])
                # what it heard before that is thrown away no more than that of any other meeting
                kept = [str(p) for p in set(self.tmp.glob("*-recording*")) - old]
                self.assertEqual(len(kept), 1)
                con = sqlite3.connect(self.tmp / "index.db")
                self.assertEqual(con.execute("SELECT status, storage_path FROM meetings").fetchall(), [("failed", p) for p in kept])
                con.close()
                self.assertEqual(all(p in (self.tmp / "notes.jsonl").read_text() for p in kept), True)
        self.assertEqual(self.run_cmd(*self.START).returncode, 0)
        self.assertEqual((self.state(), json.loads((self.run_dir / "meeting-video").read_text())["state"]), ("recording", "recording"))

    def test_a_stop_while_it_starts_stops_it(self) -> None:
        # (toggle: the shortcut and the menu. What is on the screen then is a meeting that starts)
        for command in ("stop", "toggle"):
            with self.subTest(command=command):
                (self.tmp / "notes.jsonl").unlink(missing_ok=True)
                self.env["FAKE_SLOW_START"] = "2"
                p = self.starting()
                r = self.run_cmd(command)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIsNotNone(p.poll())
                self.assertEqual(self.state(), "idle")
                self.assertFalse(self.recorder.exists())
                self.assertFalse((self.run_dir / "meeting-toggle.started").exists())
                self.assertNotIn("Meeting start or stop already running", [n for n, _ in notes_in(self.tmp / "notes.jsonl")])
                self.settled()

    def test_a_toggle_never_starts_what_it_was_to_stop(self) -> None:
        self.env.update(FAKE_NO_TRACKS="1", BMEET_TRACKS_WAIT="2")
        p = self.starting()
        self.assertEqual(self.run_cmd("toggle").returncode, 0)
        self.assertEqual((p.wait(timeout=20), self.state()), (1, "idle"))
        self.assertFalse(self.recorder.exists())

    def test_two_presses_still_start_one_meeting_without_a_video(self) -> None:
        self.env["FAKE_SLOW_START"] = "2"
        p = subprocess.Popen(self.cmd("toggle"), env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(end_process, p)
        self.wait_for(self.recorder.exists)
        self.assertEqual(self.run_cmd("toggle").returncode, 0)
        self.assertEqual((p.wait(timeout=20), self.state()), (0, "recording"))
        self.assertIn(("Meeting start or stop already running", True), notes_in(self.tmp / "notes.jsonl"))

    def pressed(self, bm, *args: str, holder: str | None, then: str | None = None, let_go: bool = False,
                state: str = "idle") -> tuple[int, list[str]]:
        """What bmeet-meeting ARGS answers, and what it did (start, stop, pause, resume), while this test
        holds meeting.lock and meeting.holder says `holder` (None: there is no such file). Once ARGS
        waits it says `then`; after that the lock is let go, if it is. The time that passes is made up."""
        import fcntl
        from unittest import mock
        did: list[str] = []
        self.run_dir.mkdir(parents=True, exist_ok=True)
        set_state(self.run_dir / "meeting_state", state)
        file = self.run_dir / "meeting.holder"
        file.unlink(missing_ok=True)
        if holder is not None:
            file.write_text(f"{holder}\n")
        steps = ([lambda: file.write_text(f"{then}\n")] if then is not None else []) \
            + ([lambda: (file.unlink(missing_ok=True), lock.close())] if let_go else [])

        class Clock:
            now = 0.0

            def __getattr__(self, name: str):
                return getattr(time, name)

            def monotonic(self) -> float:
                return self.now

            def sleep(self, seconds: float) -> None:
                self.now += seconds
                if steps:
                    steps.pop(0)()

        def does(what: str):
            return lambda *_, **more: did.append("resume" if more.get("resume") else what) or 0

        with open(self.run_dir / "meeting.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with mock.patch.multiple(bm, time=Clock(), start=does("start"), stop=does("stop"), pause=does("pause")):
                return bm.main(list(args)), did

    def test_a_press_while_nobody_says_who_holds_the_lock(self) -> None:
        # (a start with video has the lock a moment before meeting.holder says so, and its window is on
        # the screen's menu already; or it could not write it; or a killed one left its line there)
        bm, me = self.runner("meeting_holder"), os.getpid()
        dead = subprocess.Popen(["/usr/bin/true"])
        dead.wait()
        starts = f"{me} {bm.VIDEO_START}"
        for holder in (None, "", f"{dead.pid} start"):
            for state in ("idle", "recording"):
                with self.subTest(holder=holder, state=state):
                    def press(*args: str, **more) -> tuple[int, list[str]]:
                        return self.pressed(bm, *args, holder=holder, state=state, **more)
                    self.assertEqual(press("stop", let_go=True), (0, ["stop"]))
                    self.assertEqual(press("stop", then=starts, let_go=True), (0, ["stop"]))
                    self.assertEqual(press("stop"), (1, []))                   # (never let go: said, not a success)
                    self.assertEqual(press("toggle", then=starts, let_go=True), (0, ["stop"]))
                    self.assertEqual(press("toggle", let_go=True), (1, []))    # (it may have been either)
                    self.assertEqual(press("toggle"), (1, []))
                    self.assertEqual(press("toggle", then=f"{me} toggle", let_go=True), (0, []))    # (two presses)
                    self.assertEqual(press("pause", let_go=True), (0, ["pause"]))
                    self.assertEqual(press("resume", let_go=True), (0, ["resume"]))
                    self.assertEqual((press("pause"), press("resume")), ((1, []), (1, [])))

    def test_a_stop_is_one_whatever_else_runs(self) -> None:
        bm, me = self.runner("meeting_busy"), os.getpid()
        for what in ("start", "toggle", "pause", "resume", "cleanup", "reserve", bm.VIDEO_START):
            with self.subTest(holder=what):
                self.assertEqual(self.pressed(bm, "stop", holder=f"{me} {what}", let_go=True), (0, ["stop"]))
                self.assertEqual(self.pressed(bm, "stop", holder=f"{me} {what}"), (1, []))
        # As before: a stop that another one does already, and a second press of anything else
        for command, what in (("stop", "stop"), ("toggle", "toggle"), ("toggle", "start"), ("toggle", "stop"),
                              ("pause", "pause"), ("start", "start"), ("start", bm.VIDEO_START)):
            with self.subTest(command=command, holder=what):
                (self.tmp / "notes.jsonl").unlink(missing_ok=True)
                self.assertEqual(self.pressed(bm, command, holder=f"{me} {what}", let_go=True), (0, []))
                self.assertEqual(notes_in(self.tmp / "notes.jsonl"), [("Meeting start or stop already running", True)])
        self.assertEqual(self.pressed(bm, "start", holder=None, let_go=True), (0, []))
        self.assertEqual(self.pressed(bm, *self.START, holder=None, let_go=True), (3, []))

    def test_a_stop_before_the_holder_is_known_stops_the_recorder(self) -> None:
        import fcntl
        self.assertEqual(self.run_cmd(*self.START).returncode, 0)
        with open(self.run_dir / "meeting.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertFalse((self.run_dir / "meeting.holder").exists())
            p = subprocess.Popen(self.cmd("stop"), env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.addCleanup(end_process, p)
            with self.assertRaises(subprocess.TimeoutExpired):
                self.assertEqual((p.wait(timeout=3), self.state()), (0, "idle"))
            self.assertTrue(self.recorder.exists())
        self.assertEqual((p.wait(timeout=60), self.state()), (0, "idle"))
        self.assertFalse(self.recorder.exists())
        self.settled()

    def paused(self, name: str, state: str, *files: str, video: bool = True):
        """bmeet-meeting in this process, with a meeting whose recorder wrote `files`, and does no more
        by itself. And its folder."""
        from unittest import mock
        bm = self.runner(name)
        folder = self.run_dir / "meeting-audio/2026-01-02_0304"
        for d in (folder, *([bm.video_folder(folder.name)] if video else [])):
            d.mkdir(parents=True)
        for file in files:
            (folder / file).write_text("mic started\nremote started\n")
        (self.run_dir / "meeting-toggle.started").write_text(f"{folder.name}\n")
        set_state(self.run_dir / "meeting_state", state)
        stand_ins = mock.patch.multiple(bm, TRACKS_WAIT=0.2, unit_active=lambda _: True, unit_start=lambda *_, **__: True)
        stand_ins.start()
        self.addCleanup(stand_ins.stop)
        return bm, folder

    def test_a_resume_is_one_when_its_own_part_has_started(self) -> None:
        bm, folder = self.paused("meeting_resume", "paused", "part-1-mic.wav", "part-1.tracks", "part-1.end")
        self.assertEqual([bm.pause(resume=True) for _ in range(3)], [1, 1, 1])
        (folder / "part-2-mic.wav").touch()                      # (it has begun, and its devices start)
        self.assertEqual(bm.pause(resume=True), 1)
        (folder / "part-2.tracks").write_text("mic started\n")   # (late)
        self.assertEqual([bm.pause(resume=True) for _ in range(2)], [0, 0])
        self.assertEqual(bm.pause(resume=False), 1)
        (folder / "part-2.end").touch()
        self.assertEqual((bm.pause(resume=False), self.state()), (0, "paused"))
        self.assertEqual([bm.pause(resume=True) for _ in range(2)], [1, 1])     # (part 2 was another resume's)
        (folder / "part-3.tracks").write_text("mic started\n")
        self.assertEqual((bm.pause(resume=True), self.state()), (0, "recording"))

    def test_a_resume_waits_for_the_pause_before_it(self) -> None:
        bm, folder = self.paused("meeting_unpaused", "recording", "part-1-mic.wav", "part-1.tracks")
        self.assertEqual(bm.pause(resume=True), 0)               # (it goes on)
        self.assertEqual(bm.pause(resume=False), 1)
        self.assertEqual([bm.pause(resume=True) for _ in range(3)], [1, 1, 1])
        self.assertEqual(self.state(), "paused")                 # (the recorder is to end the part yet)
        (folder / "part-1.end").touch()
        self.assertEqual((bm.pause(resume=True), self.state()), (1, "recording"))
        (folder / "part-2.tracks").write_text("mic started\n")
        self.assertEqual(bm.pause(resume=True), 0)

    def test_a_pause_waits_for_a_part_that_begins_with_it(self) -> None:
        from unittest import mock
        bm, folder = self.paused("meeting_begins", "recording", "part-1-mic.wav", "part-1.tracks", "part-1.end")
        real = bm.set_state

        def says(state: str) -> None:        # (the recorder saw the resume just before the pause)
            real(state)
            (folder / "part-2-mic.wav").touch()
        with mock.patch.object(bm, "set_state", says):
            self.assertEqual(bm.pause(resume=False), 1)
            (folder / "part-2.end").touch()
            self.assertEqual(bm.pause(resume=False), 0)

    def test_a_meeting_without_a_video_pauses_and_resumes_as_before(self) -> None:
        bm, _ = self.paused("meeting_plain", "recording", "part-1-mic.wav", "part-1.tracks", video=False)
        self.assertEqual([(bm.pause(resume=r), self.state()) for r in (True, False, False, True, True)],
                         [(0, "recording"), (0, "paused"), (0, "paused"), (0, "recording"), (0, "recording")])

    def test_a_recorder_that_starts_late_ends_as_it_was_told(self) -> None:
        hold = self.tmp / "devices"
        self.env.update(FAKE_PART_HOLD=str(hold), BMEET_TRACKS_WAIT="2")
        self.assertEqual(self.run_cmd(*self.START).returncode, 0)
        folder = self.folder()
        self.assertEqual(self.run_cmd("pause").returncode, 0)
        for _ in range(2):
            r = self.run_cmd("resume")
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("not resumed", r.stderr)
        self.assertEqual(self.run_cmd("pause").returncode, 1)    # (its devices start: they may hear something yet)
        self.assertFalse((folder / "part-2.tracks").exists())
        hold.touch()
        self.assertEqual(self.run_cmd("pause").returncode, 0)
        self.assertTrue((folder / "part-2.end").exists())
        self.assertEqual(self.run_cmd("resume").returncode, 0)
        self.assertTrue((folder / "part-3.tracks").exists())
        self.assertEqual(self.run_cmd("resume").returncode, 0)
        self.assertEqual((self.run_cmd("stop").returncode, self.state()), (0, "idle"))

    def test_a_pause_is_one_when_the_part_has_ended(self) -> None:
        # (a recorder that seldom looks: a pause and a resume at once would be nothing to it)
        self.env["FAKE_LOOKS_EVERY"] = "1.5"
        self.assertEqual(self.run_cmd(*self.START).returncode, 0)
        folder = self.folder()
        for part in (1, 2):
            r = self.run_cmd("pause")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue((folder / f"part-{part}.end").exists(), sorted(p.name for p in folder.iterdir()))
            r = self.run_cmd("resume")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue((folder / f"part-{part + 1}.tracks").exists(), sorted(p.name for p in folder.iterdir()))

    def test_a_pause_that_did_not_happen_is_not_called_one(self) -> None:
        self.env.update(FAKE_NO_END="1", BMEET_TRACKS_WAIT="1")
        self.assertEqual(self.run_cmd(*self.START).returncode, 0)
        r = self.run_cmd("pause")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("not paused", r.stderr)
        self.assertEqual(self.run_cmd("stop").returncode, 0)            # (it can still be stopped)
        self.assertEqual(self.state(), "idle")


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
