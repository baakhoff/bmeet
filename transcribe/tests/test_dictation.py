#!/usr/bin/env python3
"""Offline tests of npu-transcribe's dictation (--dictate, --dictate-file): the text while you
speak, when words become final, long dictations, the engine's commands and events, and when it
lets go of its model (unload-after, memory pressure); also the file queue (--queue). No models,
no NPU, no microphone: a fake model hears each word as a burst of noise of its own loudness.

Run: python3 -I transcribe/tests/test_dictation.py -v      (needs numpy; the server test, ffmpeg)
"""
from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent / "npu-transcribe"
_loader = importlib.machinery.SourceFileLoader("npu_transcribe", str(TOOL))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
nt = importlib.util.module_from_spec(_spec)
sys.modules[_loader.name] = nt
_loader.exec_module(nt)
RATE = nt.SAMPLE_RATE
WORD, GAP = 0.3, 0.1          # a word: this long, this much quiet after it


class Speech:
    """Made-up speech: each word is a tone of its own pitch (VOCAB), so the fake model knows it;
    WORD + GAP per word, the pause after a sentence as given. level: the tones' amplitude;
    background: the RMS of the noise under everything."""

    def __init__(self, level: float = 0.05, background: float = 0.0005) -> None:
        self.level, self.background = level, background
        self.x = quiet(0.5, 0, background)
        self.words: list[tuple[str, float, float]] = []

    def say(self, sentence: str, pause: float = 1.2) -> "Speech":
        t = np.arange(int(WORD * RATE)) / RATE
        for w in sentence.split():
            start = self.x.size / RATE
            tone = (self.level * np.sin(2 * np.pi * VOCAB.pitch(w) * t)).astype(np.float32)
            self.x = np.concatenate([self.x, tone + quiet(WORD, len(self.words), self.background),
                                     quiet(GAP, len(self.words), self.background)])
            self.words.append((w, start, start + WORD))
        self.x = np.concatenate([self.x, quiet(pause, len(self.words), self.background)])
        return self


def quiet(seconds: float, seed: int, level: float = 0.0005) -> np.ndarray:
    return np.random.default_rng(seed).normal(0, level, int(seconds * RATE)).astype(np.float32)


class Vocab:
    def __init__(self) -> None:
        self.words: list[str] = []

    def pitch(self, word: str) -> float:
        if word not in self.words:
            self.words.append(word)
        return 150.0 + 30.0 * self.words.index(word)

    def nearest(self, pitch: float) -> str:
        return self.words[min(len(self.words) - 1, max(0, round((pitch - 150.0) / 30.0)))]


VOCAB = Vocab()


class FakeGigaAM(nt.GigaAM):
    """GigaAM's words(): the tones in the block, each the word of its pitch."""
    LOUD = 0.008   # a word is louder than this (RMS per 20 ms)

    def __init__(self) -> None:  # (no model)
        self.device, self.calls = "NPU", 0

    def words(self, block: np.ndarray) -> list:
        self.calls += 1
        hop = RATE // 50
        loud = nt.frame_rms(block, hop) > self.LOUD
        out, i = [], 0
        while i < loud.size:
            if not loud[i]:
                i += 1
                continue
            j = i
            while j < loud.size and loud[j]:
                j += 1
            if (j - i) * hop >= 0.15 * RATE:     # (a word cut in half by the block's end is still heard)
                part = block[i * hop:j * hop]
                pitch = float(np.argmax(np.abs(np.fft.rfft(part)))) * RATE / part.size
                out.append(nt.Word(i * hop / RATE, j * hop / RATE, " " + VOCAB.nearest(pitch)))
            i = j
        return out


class FakeWhisper:
    """Whisper's generate() (without timestamps, as dictation asks for it), from the same tones, and
    its detect_among(): `answer` (a dict, as bmeet-whisper's detect op gives it, or None for a
    detection that failed) is what it says whatever it hears; each call is kept in `detections`."""

    def __init__(self, answer="ru") -> None:
        self.giga, self.device, self.model_dir, self.word_timestamps = FakeGigaAM(), "NPU", Path("fake-whisper"), False
        self.answer, self.detections = answer, []

    def detect_among(self, samples, languages):
        self.detections.append((samples.size / RATE, list(languages)))
        if isinstance(self.answer, str):   # (a language it is sure of)
            return {"language": self.answer, "probabilities": {self.answer: 0.97}}
        return self.answer

    def generate(self, block, **kwargs):
        from types import SimpleNamespace as NS
        ws = self.giga.words(block)
        return NS(texts=["".join(w.text for w in ws)], language="<|en|>")


def dictate(speech: Speech, engine, partial: float | None = None, stop_at: float | None = None):
    """speech said into a Dictation as the server does it (DICTATE_TICK, simulated clock).
    Returns the text events (time, final, draft) and the Dictation."""
    clock = nt.Clock(simulated=True)
    d = nt.Dictation(engine, {} if isinstance(engine, nt.GigaAM) else {"language": "<|en|>"}, partial)
    x = speech.x if stop_at is None else speech.x[:int(stop_at * RATE)]
    events, pos = [], 0
    while True:
        upto = min(x.size, int(clock.now() * RATE))
        d.append(x[pos:upto])
        pos = max(pos, upto)
        over = pos >= x.size
        if d.step(over):
            ev = nt.text_event(d, clock)
            events.append((ev["at"], ev["final"], ev["draft"]))
        if over:
            return events, d
        clock.sleep(nt.DICTATE_TICK - clock.now() % nt.DICTATE_TICK)


def write_wav(path: Path, x: np.ndarray) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
    return path


def first_shown(events, word: str) -> float:
    return next(t for t, final, draft in events if word in [x.strip(".,") for x in f"{final} {draft}".split()])


class Drafts(unittest.TestCase):
    def test_words_show_while_you_speak(self):
        s = Speech().say("Alpha bravo charlie delta echo foxtrot golf hotel.")
        events, d = dictate(s, FakeGigaAM())
        self.assertEqual(d.text(), "Alpha bravo charlie delta echo foxtrot golf hotel.")
        for w, _, end in s.words:   # each word within a redraft (+ a tick) after it was said
            self.assertLess(first_shown(events, w.rstrip(".")) - end, nt.DICTATE_PARTIAL + 2 * nt.DICTATE_TICK + 0.2, w)
        self.assertTrue(any(draft and not final for _, final, draft in events))   # a draft before anything is final

    def test_sentence_final_after_a_pause_and_not_redone(self):
        s = Speech().say("Alpha bravo charlie.", pause=1.2).say("Delta echo foxtrot golf.")
        engine = FakeGigaAM()
        events, d = dictate(s, engine)
        first_end = s.words[2][2]
        final_at = next(t for t, final, _ in events if final == "Alpha bravo charlie.")
        self.assertLess(final_at - first_end, nt.DICTATE_PAUSE + 0.6)
        self.assertLess(final_at, s.words[3][1] + 0.5)    # final before the next sentence is under way
        self.assertEqual(d.final, ["Alpha bravo charlie.", "Delta echo foxtrot golf."])
        # after it is final, only the new sentence is transcribed again: its drafts lack the first one
        later = [draft for t, final, draft in events if t > final_at and draft]
        self.assertTrue(later and all("Alpha" not in draft for draft in later))

    def test_clean_speech_is_sound_without_a_noise_floor(self):
        """3 s of clean speech (-13..-19 dBFS) with one short breath: the quietest tenth is speech, so
        it cannot be the noise. Speech above LIVE_SPEECH_DBFS is sound anyway; it was taken for a pause
        in the middle of a sentence, which made the words in it final too early and lost them."""
        tone = lambda amp: (amp * np.sin(2 * np.pi * 200 * np.arange(nt.LIVE_FRAME) / RATE)).astype(np.float32)
        frames = [tone(0.3 if i % 2 else 0.15) for i in range(30)]
        x = np.concatenate(frames[:12] + [quiet(0.2, 1)] + frames[12:])
        d = nt.Dictation(FakeGigaAM(), {})
        d.append(x)
        d.listen()
        self.assertGreaterEqual(d.sound, x.size - nt.LIVE_FRAME)

    def test_sentence_final_after_a_pause_in_a_loud_room(self):
        """A steady background at -30 dBFS (a loud café, a fan next to the microphone) under speech
        at -15 dBFS: the background is no sound, so the pause after a sentence is still heard and
        the sentence is final there. (With LIVE_SPEECH_DBFS as a cap on the threshold, the
        background was sound, and nothing became final before the end.)"""
        class Loud(FakeGigaAM):
            LOUD = 0.08   # (it hears the words, not the room)
        s = Speech(level=0.25, background=10 ** (-30 / 20)).say("Alpha bravo charlie.", pause=1.5) \
            .say("Delta echo foxtrot golf.")
        events, d = dictate(s, Loud())
        final_at = next(t for t, final, _ in events if final == "Alpha bravo charlie.")
        self.assertLess(final_at - s.words[2][2], nt.DICTATE_PAUSE + 0.6)
        self.assertLess(final_at, s.words[3][1] + 0.5)
        self.assertEqual(d.final, ["Alpha bravo charlie.", "Delta echo foxtrot golf."])
        # each phrase's sound ends with its last word, not in the room's noise after it
        d = nt.Dictation(Loud(), {})
        d.append(s.x[:int(s.words[3][1] * RATE)])
        d.listen()
        self.assertAlmostEqual(d.sound / RATE, s.words[2][2], delta=0.11)

    def test_no_sentence_end_no_freeze(self):
        s = Speech().say("Alpha bravo charlie", pause=1.2).say("delta echo.")
        events, d = dictate(s, FakeGigaAM())
        self.assertFalse(any(final for t, final, _ in events if t < s.words[-1][2]))
        self.assertEqual(d.text(), "Alpha bravo charlie delta echo.")

    def test_long_dictation_is_cut_and_nothing_is_lost(self):
        words = [f"w{i}" for i in range(80)]    # 32 s without a sentence end or a pause
        s = Speech().say(" ".join(words) + ".", pause=0.5)
        engine = FakeGigaAM()
        events, d = dictate(s, engine)
        self.assertGreaterEqual(len(d.final), 2)                     # cut at least once (DICTATE_LONGEST)
        self.assertEqual(d.text().rstrip(".").split(), words)          # every word once, in order
        cut_at = next(t for t, final, _ in events if final)
        self.assertLess(cut_at, nt.DICTATE_LONGEST + 2)   # (so GigaAM's 30 s input always holds the rest)
        self.assertNotIn("W", d.text()[1:])                 # the part after a cut lost its capital

    def test_stop_mid_sentence_gives_everything_said(self):
        s = Speech().say("Alpha bravo charlie delta echo foxtrot.")
        stop = s.words[3][2] + 0.05     # right after "delta"
        events, d = dictate(s, FakeGigaAM(), stop_at=stop)
        self.assertEqual(d.text(), "Alpha bravo charlie delta")

    def test_stop_after_a_long_gigaam_load_does_not_truncate_the_tail(self):
        class FirstThirtySeconds(FakeGigaAM):
            def words(self, block):
                return super().words(block[:30 * RATE])

        speech = Speech().say("First words are here.", pause=31).say("And the last words.")
        d = nt.Dictation(FirstThirtySeconds(), {})
        d.append(speech.x)
        d.step(over=True)
        self.assertEqual(d.text(), "First words are here. And the last words.")

    def test_silence_costs_nothing(self):
        s = Speech()
        s.x = np.concatenate([s.x, quiet(10, 3)])
        engine = FakeGigaAM()
        events, d = dictate(s, engine)
        self.assertEqual((events, d.text(), engine.calls), ([], "", 0))

    def test_passes_per_minute(self):
        s = Speech()
        for i in range(6):
            s.say(" ".join(f"s{i}w{j}" for j in range(12)) + ".", pause=1.0)
        engine = FakeGigaAM()
        events, d = dictate(s, engine)
        seconds = s.x.size / RATE
        # one per DICTATE_PARTIAL of speech, plus one as each sentence ends and one at the end
        self.assertLessEqual(engine.calls, seconds / nt.DICTATE_PARTIAL + 2 * 6 + 2)
        self.assertEqual(len(d.final), 6)

    def test_whisper_redrafts_less_often(self):
        s = Speech().say(" ".join(f"x{j}" for j in range(25)) + ".")
        giga, whisper = FakeGigaAM(), FakeWhisper()
        _, d1 = dictate(s, giga)
        _, d2 = dictate(s, whisper)
        self.assertEqual(d1.text(), d2.text())
        self.assertLess(whisper.giga.calls, giga.calls * 0.75)


class Joining(unittest.TestCase):
    def test_capital_after_a_cut_mid_sentence(self):
        self.assertEqual(nt.join_text(["Мы сравниваем сигналы так, чтобы оно", "Соответствовало уху."]),
                         "Мы сравниваем сигналы так, чтобы оно соответствовало уху.")
        self.assertEqual(nt.join_text(["Первая задача.", "Вторая задача."]), "Первая задача. Вторая задача.")
        self.assertEqual(nt.join_text(["Мы запустили", "GPU-шки вчера."]), "Мы запустили GPU-шки вчера.")
        self.assertEqual(nt.join_text(["Вот что", "Я думаю."]), "Вот что Я думаю.")   # (one letter: left alone)
        self.assertEqual(nt.join_text(["", "Hello", ""]), "Hello")

    def test_text_event_draft_is_joined_too(self):
        d = nt.Dictation(FakeGigaAM(), {})
        d.final, d.draft = ["Мы сравниваем сигналы так, чтобы оно"], "Соответствовало"
        ev = nt.text_event(d, nt.Clock(simulated=True))
        self.assertEqual((ev["final"], ev["draft"]), ("Мы сравниваем сигналы так, чтобы оно", "соответствовало"))


class Microphone(unittest.TestCase):
    """MicSource reads pw-record's pipe without blocking and loses nothing when it is stopped (a
    stand-in for pw-record writes numbered samples; no microphone is opened)."""
    STAND_IN = r"""
import os, signal, struct, sys, time
written = 0
def stop(*_):
    open(sys.argv[1], "w").write(str(written)); sys.exit(0)
signal.signal(signal.SIGTERM, stop)
while True:
    os.write(1, struct.pack("<160h", *[(written // 2 + i) % 30000 for i in range(160)]))
    written += 320
    time.sleep(0.002)
"""

    def test_reads_as_it_comes_and_keeps_the_rest_at_the_stop(self):
        tmp = HERE / ".work-mic"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        old = nt.MicSource.COMMAND
        try:
            nt.MicSource.COMMAND = [sys.executable, "-I", "-c", self.STAND_IN, str(tmp / "written")]
            mic = nt.MicSource()
            got, t0 = [], time.monotonic()
            while time.monotonic() - t0 < 0.6:
                got.append(mic.read())               # (never blocks: often nothing new)
                time.sleep(0.05)
            got.append(mic.close())
            x = np.concatenate(got)
            written = int((tmp / "written").read_text()) // 2
            self.assertGreater(x.size, 0)
            self.assertEqual(x.size, written)        # nothing lost at the stop
            expect = (np.arange(x.size) % 30000).astype(np.float32) / 32768.0
            self.assertTrue(np.array_equal(x, expect))   # in order, none twice
            self.assertFalse(mic.ended())
        finally:
            nt.MicSource.COMMAND = old
            shutil.rmtree(tmp, ignore_errors=True)

    def test_pipe_closed_just_after_the_stop_limit_keeps_the_audio(self):
        # The recorder keeps sending until just before the limit and closes its pipe shortly
        # after it. Use a clock and a stand-in for select so the order does not depend on load.
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, "rb", buffering=0) as stdout, os.fdopen(write_fd, "wb", buffering=0) as writer:
            proc = mock.Mock(stdout=stdout)
            proc.poll.side_effect = lambda: 0 if writer.closed else None
            now = 0.0
            events = [(0.5, b"\x01\x00"), (1.25, b"\x02\x00"), (1.75, b"\x03\x00"), (2.25, None)]

            def ready(readers, _writers, _errors, timeout):
                nonlocal now
                at, data = events[0]
                if now + timeout < at:
                    now += timeout
                    return [], [], []
                events.pop(0)
                now = at
                if data is None:
                    writer.close()
                else:
                    writer.write(data)
                return readers, [], []

            with mock.patch.object(nt.subprocess, "Popen", return_value=proc), \
                 mock.patch.object(nt.time, "monotonic", side_effect=lambda: now), \
                 mock.patch.object(nt.select, "select", side_effect=ready):
                mic = nt.MicSource()
                mic.STOP_LIMIT, mic.STOP_STALL = 2.0, 1.0
                self.assertEqual(mic.close().tolist(), [1 / 32768, 2 / 32768, 3 / 32768])
                self.assertFalse(events)
                proc.kill.assert_not_called()


# A stand-in for the microphone's recorder (bmeet-record raw, pw-record): it "hears" the speech in
# the folder it is given (said-N.wav for the Nth recording, else said.wav) at the speed in
# said.json, and writes it out as s16 as it is heard, keeping what the pipe cannot take yet. Its
# files there: mic-N (its pid), mic-N.mark (it has heard said.json's "mark" samples) and, when it
# is stopped (SIGTERM), mic-N.handed (all it heard is written out, as bmeet-record does) and then
# mic-N.stopped (how many samples it heard: it is going). A kill leaves no .stopped. It goes by
# itself after a minute. Files in the folder make it misbehave, before the stop is sent:
#   hang-on-stop   at the stop it is stuck: it sends nothing more and does not exit
#   record-on      it does not stop: it goes on recording and sending
#   backlog        it holds everything it hears in its own memory and sends it only at the stop
#   tail-pace      "[bytes, seconds]": at the stop it hands over `bytes` at a time, `seconds` apart
#   slow-exit      "seconds": it exits that long after its last byte (its pipe stays open until then)
RECORDER = r"""
import json, os, signal, sys, time, wave
folder = sys.argv[1]
n = 1
while True:
    try:
        os.close(os.open(os.path.join(folder, f"mic-{n}.taken"), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        break
    except FileExistsError:
        n += 1
name = os.path.join(folder, f"mic-{n}")
said = json.load(open(os.path.join(folder, "said.json")))
wav = os.path.join(folder, f"said-{n}.wav")
with wave.open(wav if os.path.exists(wav) else os.path.join(folder, "said.wav")) as w:
    audio = w.readframes(w.getnframes())
t0, stopped, sent, marked = time.monotonic(), None, 0, False
heard = lambda: min(len(audio) // 2, int((time.monotonic() - t0) * said["speed"] * 16000))
has = lambda what: os.path.exists(os.path.join(folder, what))
def stop(*_):
    global stopped
    if has("record-on"):
        return
    if has("hang-on-stop"):
        open(name + ".stopping", "w").close()
        signal.alarm(15)  # (also exit if a failing test cannot stop the recorder)
        signal.pause()   # (does not release the microphone or finish flushing)
    stopped = heard()
signal.signal(signal.SIGTERM, stop)
open(name + ".tmp", "w").write(str(os.getpid()))
os.replace(name + ".tmp", name)
os.set_blocking(1, False)
try:
    while stopped is None and time.monotonic() - t0 < 60:
        upto = heard()
        if upto >= said["mark"] and not marked:
            open(name + ".mark", "w").close()
            marked = True
        try:
            if not has("backlog"):
                sent += os.write(1, audio[sent:2 * upto])
        except BlockingIOError:
            pass
        time.sleep(0.005)
    if stopped is not None:
        os.set_blocking(1, True)
        chunk, gap = json.load(open(os.path.join(folder, "tail-pace"))) if has("tail-pace") else (1 << 30, 0)
        while sent < 2 * stopped:
            sent += os.write(1, audio[sent:min(2 * stopped, sent + chunk)])
            time.sleep(gap)
        open(name + ".handed", "w").write(str(sent // 2))
        if has("slow-exit"):
            time.sleep(float(open(os.path.join(folder, "slow-exit")).read()))
        open(name + ".tmp", "w").write(str(stopped))
        os.replace(name + ".tmp", name + ".stopped")
except BrokenPipeError:   # (the engine has gone)
    pass
"""


class WhisperServer:
    """A stand-in for bmeet-whisper on its socket (macos/Sources/bmeet-whisper's protocol: one
    request per connection, a JSON line and its samples, a JSON line back). It answers the ops in
    `answer` (a load; any other with the text "Hello there.") and holds the rest unanswered, as a
    server stuck in a load or a request does, until it is closed. `asked`: the ops it was asked."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(path))
        self.sock.listen()
        self.answer, self.asked, self.held = {"load", "transcribe"}, [], []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:   # (closed)
                return
            threading.Thread(target=self.one, args=(conn,), daemon=True).start()

    def one(self, conn: socket.socket) -> None:
        f = conn.makefile("rb")
        request = json.loads(f.readline())
        f.read(4 * int(request.get("samples") or 0))
        self.asked.append(request["op"])
        if request["op"] not in self.answer:
            self.held.append(conn)
            return
        reply = {"ok": True, "device": "ane"}
        if request["op"] != "load":
            reply.update(text="Hello there.", language="en", segments=[])
        conn.sendall(json.dumps(reply).encode() + b"\n")
        conn.close()

    def close(self) -> None:
        self.sock.close()
        for conn in self.held:
            conn.close()


class WhisperDeadlines(unittest.TestCase):
    def test_partial_replies_do_not_extend_the_deadline(self):
        loader = importlib.machinery.SourceFileLoader("bmeetmac_test", str(HERE.parents[1] / "macos/bmeetmac.py"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        mac = importlib.util.module_from_spec(spec)
        loader.exec_module(mac)
        reply = b'{"ok":true}\n'
        sock = mock.MagicMock()
        sock.__enter__.return_value = sock
        sock.makefile.return_value = io.BytesIO(reply)
        sock.recv.side_effect = [reply[:1], reply[1:]]
        with mock.patch.object(mac, "whisper_socket", return_value=HERE / "unused.sock"), \
             mock.patch.object(mac, "_connect", return_value=sock), \
             mock.patch.object(mac.time, "monotonic", side_effect=[0.0, 0.0, 0.5, 1.1]):
            with self.assertRaises(TimeoutError):
                mac.whisper({"op": "load"}, timeout=1.0)
        self.assertEqual(sock.recv.call_count, 1)

    def test_only_pipe_dictation_has_a_deadline_and_long_audio_gets_more_time(self):
        # Compare budgets through the real engine factory; the model call itself is a stand-in.
        client = mock.Mock()
        client.whisper.return_value = {"device": "ane", "text": "Hello", "segments": []}
        short, long = np.zeros(5 * RATE, np.float32), np.zeros(300 * RATE, np.float32)
        with mock.patch.object(nt, "MAC", True), mock.patch.object(nt, "bmeetmac", client, create=True), \
             mock.patch.object(nt, "speaker_models_missing", return_value=[]):
            for flags in (["--dictate"], ["--dictate-file", "input.wav"], ["input.wav"],
                          ["--meeting", "rec", "--output", "result.md"], ["--live", "rec"]):
                with self.subTest(flags=flags):
                    client.whisper.reset_mock()
                    args = nt.parse_args(flags)
                    whisper = nt.Engines(args, nt.MODELS["small"], ["NPU"]).whisper()
                    whisper.generate(short)
                    whisper.generate(long)
                    load, draft, final = [c.kwargs["timeout"] for c in client.whisper.call_args_list]
                    if args.dictate:
                        self.assertEqual((load, draft, final), (600.0, 60.0, 168.0))
                    else:
                        self.assertEqual((load, draft, final), (None, None, None))


class Server(unittest.TestCase):
    """--dictate: commands on stdin, events on stdout (the fake model, a file instead of the microphone).
    The harness says on stderr when the engine loads a model ("harness: load ru") and lets go of
    them ("harness: release"); macOS's memory pressure is "warning" while HARNESS_PRESSURE names a
    file that exists, and the engine looks every HARNESS_TICK seconds while it waits. With
    HARNESS_HOLD (a named pipe) each load waits until the test lets it go (release()); with
    HARNESS_MIC (a folder: recorder()) the microphone is RECORDER, else none can be opened, and
    HARNESS_STOP and HARNESS_LIMIT are MicSource's STOP_STALL and STOP_LIMIT; with
    HARNESS_SERVER the Whisper is the real client of bmeet-whisper (WhisperANE), the server the
    test's WhisperServer (none is ever started), and a dictation waits HARNESS_ANSWER s for an
    answer and HARNESS_LOAD s for a load."""
    HARNESS = r"""
import importlib.machinery, importlib.util, os, sys
sys.path.insert(0, sys.argv[1])
import json
import test_dictation as t
nt = t.nt
t.VOCAB.words = json.loads(sys.argv[2])
mic = os.environ.get("HARNESS_MIC")
nt.MicSource.COMMAND = [sys.executable, "-I", "-c", t.RECORDER, mic] if mic else \
    [sys.executable, "-I", "-c", "raise SystemExit(1)"]   # (never the real microphone)
if os.environ.get("HARNESS_STOP"):
    nt.MicSource.STOP_STALL = float(os.environ["HARNESS_STOP"])
if os.environ.get("HARNESS_LIMIT"):
    nt.MicSource.STOP_LIMIT = float(os.environ["HARNESS_LIMIT"])
if os.environ.get("HARNESS_SERVER"):
    if not hasattr(nt, "bmeetmac"):   # (Linux: the client is the Mac's, the server the test's)
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(sys.argv[1])), "macos"))
        import bmeetmac
        nt.bmeetmac = bmeetmac
    def start_whisper():
        raise RuntimeError("harness: no bmeet-whisper is started")
    nt.bmeetmac.start_whisper = start_whisper
    nt.DICTATE_WHISPER_ANSWER = float(os.environ.get("HARNESS_ANSWER", "60"))
    nt.DICTATE_WHISPER_LOAD = float(os.environ.get("HARNESS_LOAD", "600"))
def loading(name):
    print(f"harness: load {name}", file=sys.stderr, flush=True)
    if os.environ.get("HARNESS_HOLD"):   # (until the test lets it go)
        open(os.environ["HARNESS_HOLD"]).read()
        print(f"harness: loaded {name}", file=sys.stderr, flush=True)
class Engines:
    _whisper = _gigaam = None
    def whisper(self, words=False):
        if self._whisper is None:
            print("harness: load whisper", file=sys.stderr, flush=True)
            if os.environ.get("HARNESS_SERVER"):
                self._whisper = nt.WhisperANE(nt.MODELS["small"], ["NPU"], words, 2, dictation=True)
                return self._whisper
            self._whisper = t.FakeWhisper(json.loads(os.environ.get("HARNESS_DETECT", '"ru"')))
            self._whisper.detect_among_ = self._whisper.detect_among
            def detect(samples, languages, w=self._whisper):
                print(f"harness: detect {' '.join(languages)}", file=sys.stderr, flush=True)
                return w.detect_among_(samples, languages)
            self._whisper.detect_among = detect
        return self._whisper
    def for_language(self, language, words=False):
        loading(language)
        if language == "ru":
            self._gigaam = self._gigaam or t.FakeGigaAM()
            return self._gigaam, language
        return self.whisper(), language
    def release(self):
        held = [n for n, m in (("whisper", self._whisper), ("gigaam", self._gigaam)) if m is not None]
        self._whisper = self._gigaam = None
        print("harness: release " + "+".join(held), file=sys.stderr, flush=True)
nt.memory_pressure = lambda: "warning" if os.path.exists(os.environ.get("HARNESS_PRESSURE", "/nonexistent")) else ""
nt.IDLE_TICK = float(os.environ.get("HARNESS_TICK", nt.IDLE_TICK))
if os.environ.get("HARNESS_WAIT"):
    init = nt.DictationCommands.__init__
    def init_commands(self):
        init(self)
        get = self.queue.get
        def held_get(*args, timeout=None):
            if timeout is not None and 0 < timeout <= nt.DICTATE_TICK and not held_get.waited:
                held_get.waited = True
                print("harness: waiting for commands", file=sys.stderr, flush=True)
                open(os.environ["HARNESS_WAIT"]).read()
            return get(*args, timeout=timeout)
        held_get.waited = False
        self.queue.get = held_get
    nt.DictationCommands.__init__ = init_commands
args = nt.parse_args(["--dictate"] + (["--language", "ru"] if os.environ.get("HARNESS_FIXED", "1") == "1" else []))
sys.exit(nt.dictate_serve(args, Engines()))
"""

    def setUp(self):
        self.tmp = HERE / ".work-dictation"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir()
        # (the setting from a folder of this test's own, never your ~/.config/bmeet; on a Mac a
        # runtime folder of its own too, never the running BMeet's)
        self.env = dict(os.environ, XDG_CONFIG_HOME=str(self.tmp / "config"), BMEET_RUNTIME_ROOT=str(self.tmp / "run"))
        self.pending = {}
        for k in ("BMEET_UNLOAD_AFTER_SECONDS", "HARNESS_PRESSURE", "HARNESS_TICK"):
            self.env.pop(k, None)
        (self.tmp / "config/bmeet").mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def engine(self, **env) -> subprocess.Popen:
        """The engine in the harness, its stderr in self.tmp/stderr (self.said())."""
        self.err = open(self.tmp / "stderr", "w")
        self.addCleanup(self.err.close)
        proc = subprocess.Popen([sys.executable, "-I", "-c", self.HARNESS, str(HERE), json.dumps(VOCAB.words)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err, text=True,
                                env=dict(self.env, **env))

        def end() -> None:
            proc.kill()
            proc.wait()
            for f in (proc.stdin, proc.stdout):
                if not f.closed:
                    f.close()
        self.addCleanup(end)
        return proc

    def said(self) -> list[str]:
        """The harness's lines and the engine's own about letting go, so far."""
        return [line.strip() for line in (self.tmp / "stderr").read_text().splitlines()
                if line.startswith("harness:") or "released" in line]

    def released(self) -> list[str]:
        """What the engine let go of, once per release ("gigaam", "whisper+gigaam", ...)."""
        return [x.split(" ", 2)[2] for x in self.said() if x.startswith("harness: release")]

    def wait_said(self, line: str, count: int, timeout: float = 5.0) -> None:
        end = time.monotonic() + timeout
        while sum(line in x for x in self.said()) < count:
            if time.monotonic() > end:
                self.fail(f"not {count} x {line!r}: {self.said()}")
            time.sleep(0.05)

    def dictation(self, proc, wav: Path, language: str = "ru") -> dict:
        """One dictation of `wav` (at 4x), to its "done" event."""
        send = lambda cmd: (proc.stdin.write(json.dumps(cmd) + "\n"), proc.stdin.flush())
        send({"start": {"language": language, "file": str(wav), "speed": 4}})
        self.read_until(proc, "started")
        time.sleep(1.0)
        send({"stop": {}})
        return self.read_until(proc, "done")[-1]

    def wav(self, speech: Speech) -> Path:
        return write_wav(self.tmp / "said.wav", speech.x)

    def read_until(self, proc, key: str, timeout: float = 15.0) -> list[dict]:
        # select sees the pipe, not bytes a buffered readline has already taken from it.
        stdout = proc.stdout
        pending = self.pending.pop(stdout, b"")
        out, end = [], time.monotonic() + timeout
        while time.monotonic() < end:
            line, newline, rest = pending.partition(b"\n")
            if newline:
                pending = rest
                out.append(json.loads(line))
                if key in out[-1]:
                    self.pending[stdout] = pending
                    return out
                continue
            if not select.select([stdout], [], [], max(0.0, end - time.monotonic()))[0]:
                break
            data = os.read(stdout.fileno(), 1 << 16)
            if not data:
                break
            pending += data
        self.fail(f"no {key!r} event: {out}")

    def test_read_until_does_not_wait_for_more_output_with_events_pending(self):
        # A draft and done can reach the pipe before the test reads either. The engine is still
        # alive but idle now, so keep the write end open without sending any more bytes.
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd) as stdout, os.fdopen(write_fd, "wb", buffering=0) as writer:
            writer.write(b'{"draft":"Alpha"}\n{"done":true}\n{"ready":true}\n')
            proc = mock.Mock(stdout=stdout)
            self.assertEqual(self.read_until(proc, "done", timeout=1.0), [{"draft": "Alpha"}, {"done": True}])
            self.assertEqual(self.read_until(proc, "ready", timeout=1.0), [{"ready": True}])

    # (a stop, a cancel and the end of stdin while the engine is busy: issue #46)

    def send(self, proc, cmd: dict) -> None:
        proc.stdin.write(json.dumps(cmd) + "\n")
        proc.stdin.flush()

    def recorder(self, *speeches: Speech, speed: float = 2.0, mark: float = 0.0) -> Path:
        """The folder of RECORDER: the Nth recording hears speeches[N-1] (the last one after
        that) at `speed`, and says when it has heard `mark` s of it."""
        folder = self.tmp / "mic"
        folder.mkdir()
        for i, speech in enumerate(speeches, 1):
            write_wav(folder / f"said-{i}.wav", speech.x)
        write_wav(folder / "said.wav", speeches[-1].x)
        (folder / "said.json").write_text(json.dumps({"speed": speed, "mark": int(mark * RATE)}))
        return folder

    def hold(self) -> Path:
        """A named pipe for HARNESS_HOLD: each load waits on it until release()."""
        fifo = self.tmp / "hold"
        os.mkfifo(fifo)
        return fifo

    def release(self, fifo: Path, timeout: float = 5.0) -> None:
        """Let the load that waits on `fifo` go on (it reads the pipe to its end)."""
        end = time.monotonic() + timeout
        while True:
            try:
                os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
                return
            except OSError:   # (ENXIO: nobody waits on it yet)
                if time.monotonic() > end:
                    self.fail("no load waits to be let go")
                time.sleep(0.05)

    def wait_file(self, path: Path, why: str, timeout: float = 5.0) -> str:
        end = time.monotonic() + timeout
        while not path.exists():
            if time.monotonic() > end:
                self.fail(why)
            time.sleep(0.02)
        return path.read_text()

    def recording(self, mic: Path, n: int) -> int:
        """The pid of the Nth recording, once it has started."""
        return int(self.wait_file(mic / f"mic-{n}", f"recording {n} never started"))

    def wait_gone(self, pid: int, why: str, timeout: float = 5.0) -> None:
        end = time.monotonic() + timeout
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            if time.monotonic() > end:
                self.fail(why)
            time.sleep(0.02)

    def test_stop_while_the_model_loads_ends_the_recording_there(self):
        # the model is loaded when you start (after unload-after, or the first time): you stop
        # after one sentence and say another; the recording ends at the stop, not when the model
        # is there, and the text is all that was said before the stop and nothing after it
        s = Speech().say("Alpha bravo charlie.", pause=3.0).say("Delta echo.", pause=0.5)
        mic = self.recorder(s, mark=s.words[2][2] + 0.2)
        hold = self.hold()
        proc = self.engine(HARNESS_FIXED="0", HARNESS_MIC=str(mic), HARNESS_HOLD=str(hold))
        self.read_until(proc, "ready")
        self.send(proc, {"start": {"language": "ru"}})
        self.wait_said("harness: load ru", 1)
        self.wait_file(mic / "mic-1.mark", "the first sentence was never heard", timeout=10.0)
        self.send(proc, {"stop": {}})
        heard = int(self.wait_file(mic / "mic-1.stopped", "the microphone still records while the model loads"))
        self.assertNotIn("harness: loaded ru", self.said())   # (it really was still loading)
        self.assertLess(heard, s.words[3][1] * RATE)            # (stopped before the second sentence)
        self.release(hold)
        events = self.read_until(proc, "done")
        self.assertEqual(events[-1]["text"], "Alpha bravo charlie.")
        self.assertEqual(events[-1]["audio"], round(heard / RATE, 3))   # everything up to the stop, kept
        self.assertEqual([k for e in events for k in e if k in ("started", "done")], ["started", "done"])

    def stop_during_a_load(self, s: Speech, files: dict, **env):
        """Start, let the model load (held) while the recorder hears `s` (with the `files` in its
        folder), stop, and let the load go: (proc, the recorder's folder, its pid, the engine's events
        up to its end)."""
        mic = self.recorder(s, speed=4.0, mark=s.words[-1][2] + 0.2)
        for name, content in files.items():
            (mic / name).write_text(content)
        hold = self.hold()
        proc = self.engine(HARNESS_FIXED="0", HARNESS_MIC=str(mic), HARNESS_HOLD=str(hold), **env)
        self.read_until(proc, "ready")
        self.send(proc, {"start": {"language": "ru"}})
        self.wait_said("harness: load ru", 1)
        pid = self.recording(mic, 1)
        self.wait_file(mic / "mic-1.mark", "the speech was never heard", timeout=10.0)
        self.send(proc, {"stop": {}})
        return proc, mic, pid, hold

    def test_a_slow_recorder_that_is_handing_over_loses_nothing_at_stop(self):
        # it holds all the speech in its own memory during the load (nobody reads its pipe) and
        # hands it over at the stop slowly but steadily: a second of sound every 0.3 s. STOP_STALL
        # is 1 s here and STOP_LIMIT 2 s, the hand-over takes longer than either: only silence is
        # bounded, and the limit grows with the backlog (what was recorded and not yet sent)
        s = Speech()
        for _ in range(6):
            s.say("Alpha bravo charlie.", pause=0.7)
        proc, mic, pid, hold = self.stop_during_a_load(
            s, {"backlog": "", "tail-pace": json.dumps([32000, 0.3])}, HARNESS_STOP="1", HARNESS_LIMIT="2")
        handed = int(self.wait_file(mic / "mic-1.handed", "the recorder never finished its hand-over", timeout=10.0))
        self.assertGreater(handed / RATE * 0.3, 2.5)   # (the hand-over took longer than the limit: 0.3 s a second)
        self.release(hold)
        done = self.read_until(proc, "done")[-1]
        self.assertEqual(done["audio"], round(handed / RATE, 3))   # all of it, none thrown away
        self.assertEqual(done["text"], " ".join(["Alpha bravo charlie."] * 6))

    def test_a_recorder_that_exits_late_after_its_last_byte_costs_no_words(self):
        # its last byte is out at once, its exit is 3 s later (its pipe stays open): it is killed
        # after STOP_STALL (1 s), and what it sent, which is everything, is typed
        s = Speech().say("Alpha bravo charlie.")
        proc, mic, pid, hold = self.stop_during_a_load(s, {"slow-exit": "3"}, HARNESS_STOP="1")
        handed = int(self.wait_file(mic / "mic-1.handed", "the recorder never handed its audio over"))
        self.wait_gone(pid, "the recorder that did not exit was not killed")
        self.assertFalse((mic / "mic-1.stopped").exists())   # (it was killed, it did not exit by itself)
        self.release(hold)
        done = self.read_until(proc, "done")[-1]
        self.assertEqual(done["audio"], round(handed / RATE, 3))
        self.assertEqual(done["text"], "Alpha bravo charlie.")

    def test_a_recorder_that_exits_soon_after_its_last_byte_is_waited_for(self):
        s = Speech().say("Alpha bravo charlie.")
        proc, mic, pid, hold = self.stop_during_a_load(s, {"slow-exit": "0.5"}, HARNESS_STOP="1.5")
        self.wait_file(mic / "mic-1.stopped", "the recorder did not exit by itself")
        self.release(hold)
        self.assertEqual(self.read_until(proc, "done")[-1]["text"], "Alpha bravo charlie.")

    def test_a_recorder_that_is_stuck_at_stop_is_killed_and_what_it_sent_is_kept(self):
        s = Speech().say("Alpha bravo charlie.")
        proc, mic, pid, hold = self.stop_during_a_load(s, {"hang-on-stop": ""}, HARNESS_STOP="1")
        self.wait_file(mic / "mic-1.stopping", "the recorder never got Stop")
        self.wait_gone(pid, "the recorder survived its deadline")
        self.assertNotIn("harness: loaded ru", self.said())   # (while the model still loads)
        self.release(hold)
        self.assertEqual(self.read_until(proc, "done")[-1]["text"], "Alpha bravo charlie.")
        (mic / "hang-on-stop").unlink()
        self.send(proc, {"start": {"language": "ru"}})   # (and the next dictation is recorded)
        self.recording(mic, 2)
        self.send(proc, {"cancel": {}})
        self.assertEqual(self.read_until(proc, "cancelled")[-1], {"cancelled": True})

    def test_a_recorder_that_does_not_stop_is_killed_and_the_dictation_fails(self):
        # it ignores the stop and records on (and sends): words after the stop are not wanted,
        # and nothing tells where the stop was in what it sent: no text, an error with a reason
        s = Speech().say("Alpha bravo charlie.", pause=20.0)
        proc, mic, pid, hold = self.stop_during_a_load(s, {"record-on": ""}, HARNESS_STOP="1", HARNESS_LIMIT="2")
        events = self.read_until(proc, "error", timeout=8.0)
        self.assertIn("recorder did not stop", events[-1]["error"])
        self.assertEqual(events[-1]["reason"], "recorder-timeout")
        self.wait_gone(pid, "the recorder that does not stop survived its deadline")
        self.assertNotIn("harness: loaded ru", self.said())
        (mic / "record-on").unlink()
        self.send(proc, {"start": {"language": "ru"}})
        self.recording(mic, 2)
        self.release(hold)
        events = self.read_until(proc, "started")
        self.assertEqual(events, [events[-1]])
        self.send(proc, {"cancel": {}})
        self.assertEqual(self.read_until(proc, "cancelled"), [{"cancelled": True}])

    def test_cancel_while_the_model_loads(self):
        # cancelled at once, while the model still loads: the microphone goes then, nothing of
        # that dictation comes when the load is over, and the next one is heard
        first, then = Speech().say("Alpha bravo charlie.", pause=0.5), Speech().say("Delta echo.", pause=0.8)
        mic = self.recorder(first, then, mark=then.words[-1][2] + 0.2)
        hold = self.hold()
        proc = self.engine(HARNESS_FIXED="0", HARNESS_MIC=str(mic), HARNESS_HOLD=str(hold))
        self.read_until(proc, "ready")
        self.send(proc, {"start": {"language": "ru"}})
        self.wait_said("harness: load ru", 1)
        pid = self.recording(mic, 1)
        self.send(proc, {"cancel": {}})
        self.assertEqual(self.read_until(proc, "cancelled", timeout=5.0), [{"cancelled": True}])
        self.wait_gone(pid, "the microphone still records after the cancel")
        self.assertFalse((mic / "mic-1.stopped").exists())   # (killed: nothing of it is kept)
        self.assertNotIn("harness: loaded ru", self.said())
        self.release(hold)
        self.wait_said("harness: loaded ru", 1)
        self.send(proc, {"start": {"language": "ru"}})
        events = self.read_until(proc, "started")
        self.assertEqual(events, [events[-1]])   # (nothing of the cancelled one, not even its start)
        self.wait_file(mic / "mic-2.mark", "the next dictation was never heard", timeout=10.0)
        self.send(proc, {"stop": {}})
        self.assertEqual(self.read_until(proc, "done")[-1]["text"], "Delta echo.")

    def test_start_cancel_start_while_the_first_load_is_held(self):
        # all three come while the first load is held: the first recording goes at the cancel,
        # before the second starts (never two at once), the second is kept from its start, and the
        # one load serves it
        first, then = Speech().say("Alpha bravo charlie.", pause=0.5), Speech().say("Delta echo.", pause=0.8)
        mic = self.recorder(first, then, mark=then.words[-1][2] + 0.2)
        hold = self.hold()
        proc = self.engine(HARNESS_FIXED="0", HARNESS_MIC=str(mic), HARNESS_HOLD=str(hold))
        self.read_until(proc, "ready")
        self.send(proc, {"start": {"language": "ru"}})
        self.wait_said("harness: load ru", 1)
        pid = self.recording(mic, 1)
        self.send(proc, {"cancel": {}})
        self.send(proc, {"start": {"language": "ru"}})
        self.assertEqual(self.read_until(proc, "cancelled", timeout=5.0), [{"cancelled": True}])
        self.recording(mic, 2)
        self.wait_gone(pid, "two recordings at once", timeout=0.1)
        self.wait_file(mic / "mic-2.mark", "the second dictation was never heard", timeout=10.0)
        self.assertNotIn("harness: loaded ru", self.said())
        self.release(hold)
        self.read_until(proc, "started")
        self.send(proc, {"stop": {}})
        events = self.read_until(proc, "done")
        self.assertEqual(events[-1]["text"], "Delta echo.")
        self.assertEqual(sum(x == "harness: load ru" for x in self.said()), 1)

    def test_a_new_fixed_language_does_not_use_the_cancelled_auto_fallback(self):
        mic = self.recorder(Speech().say("Alpha bravo charlie."))
        hold = self.hold()
        proc = self.engine(HARNESS_FIXED="0", HARNESS_MIC=str(mic), HARNESS_WAIT=str(hold))
        self.read_until(proc, "ready")
        self.send(proc, {"start": {"language": "auto", "languages": ["en", "ru"]}})
        self.read_until(proc, "started")
        self.wait_said("harness: waiting for commands", 1)
        self.recording(mic, 1)
        self.send(proc, {"cancel": {}})
        self.assertEqual(self.read_until(proc, "cancelled"), [{"cancelled": True}])
        self.send(proc, {"start": {"language": "ru"}})
        self.recording(mic, 2)
        self.send(proc, {"stop": {}})
        self.wait_file(mic / "mic-2.stopped", "the second dictation did not stop")
        self.release(hold)
        events = self.read_until(proc, "done")
        self.assertEqual([e["language"] for e in events if "started" in e or "done" in e], ["ru", "ru"])

    def test_a_whisper_server_that_never_answers_ends_the_dictation(self):
        # bmeet-whisper takes the request and never answers (a load, then a transcription): each
        # time the dictation ends with an error after its deadline (shortened here), the
        # microphone goes, and the engine goes on serving; when the server answers, it is heard
        s = Speech().say("Alpha bravo charlie.", pause=1.0)
        mic = self.recorder(s, mark=s.words[-1][2] + 0.2)
        root = Path(tempfile.mkdtemp(prefix="bm-"))   # (short: a socket's path is at most 104 bytes)
        self.addCleanup(shutil.rmtree, root, True)
        server = WhisperServer(root / "bmeet/whisper.sock")
        self.addCleanup(server.close)
        proc = self.engine(HARNESS_FIXED="0", HARNESS_MIC=str(mic), HARNESS_SERVER="1", BMEET_RUNTIME_ROOT=str(root),
                           HARNESS_LOAD="1", HARNESS_ANSWER="1")
        self.read_until(proc, "ready")
        server.answer = set()   # a load that never comes back
        self.send(proc, {"start": {"language": "en"}})
        pid = self.recording(mic, 1)
        event = self.read_until(proc, "error", timeout=10.0)[-1]
        self.assertIn("bmeet-whisper did not answer in 1 s", event["error"])
        self.assertEqual(event["reason"], "whisper-timeout")
        self.wait_gone(pid, "the microphone still records after the error")
        server.answer = {"load"}   # then a transcription that never comes back
        self.send(proc, {"start": {"language": "en"}})
        pid = self.recording(mic, 2)
        events = self.read_until(proc, "error", timeout=10.0)
        self.assertEqual([k for e in events for k in e if k in ("started", "error")], ["started", "error"])
        self.assertIn("bmeet-whisper did not answer in 1 s", events[-1]["error"])
        self.assertEqual(events[-1]["reason"], "whisper-timeout")
        self.wait_gone(pid, "the microphone still records after the error")
        self.assertEqual(server.asked, ["load", "load", "transcribe"])   # (one try each: no retry of a late one)
        server.answer = {"load", "transcribe"}
        self.send(proc, {"start": {"language": "en"}})
        self.recording(mic, 3)
        self.read_until(proc, "started")
        self.wait_file(mic / "mic-3.mark", "the dictation was never heard", timeout=10.0)
        self.send(proc, {"stop": {}})
        self.assertEqual(self.read_until(proc, "done", timeout=10.0)[-1]["text"], "Hello there.")

    def test_end_of_stdin_while_the_model_loads_ends_the_engine(self):
        # the service quits (BMeet.app ends its engine by closing its stdin) while a model loads:
        # the engine and its recording end now, not when the load is over
        mic = self.recorder(Speech().say("Alpha bravo charlie.", pause=0.5))
        hold = self.hold()
        proc = self.engine(HARNESS_FIXED="0", HARNESS_MIC=str(mic), HARNESS_HOLD=str(hold))
        self.read_until(proc, "ready")
        self.send(proc, {"start": {"language": "ru"}})
        self.wait_said("harness: load ru", 1)
        pid = self.recording(mic, 1)
        proc.stdin.close()
        try:
            self.assertEqual(proc.wait(5), 0)
        except subprocess.TimeoutExpired:
            self.fail("the engine goes on while the model loads, after its stdin has ended")
        self.wait_gone(pid, "the microphone still records after the engine has ended")

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_start_stop_cancel(self):
        s = Speech().say("Alpha bravo charlie.", pause=0.8).say("Delta echo.", pause=0.5)
        wav = self.wav(s)
        proc = subprocess.Popen([sys.executable, "-I", "-c", self.HARNESS, str(HERE),
                                 json.dumps(VOCAB.words)], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=self.env)
        try:
            ready = self.read_until(proc, "ready")[-1]
            self.assertEqual((ready["language"], ready["model"]), ("ru", "gigaam-v3-ctc"))
            send = lambda cmd: (proc.stdin.write(json.dumps(cmd) + "\n"), proc.stdin.flush())
            send({"start": {"language": "ru", "file": str(wav), "speed": 4}})
            events = self.read_until(proc, "started")
            time.sleep(s.x.size / RATE / 4 + 0.5)
            send({"stop": {}})
            events = self.read_until(proc, "done")
            self.assertEqual(events[-1]["text"], "Alpha bravo charlie. Delta echo.")
            self.assertTrue(any(e.get("draft") for e in events), events)
            self.assertGreater(events[-1]["passes"], 0)
            # cancel: nothing comes of it; then English (Whisper) in the same engine
            send({"start": {"language": "en", "file": str(wav), "speed": 4}})
            self.assertEqual(self.read_until(proc, "started")[-1]["model"], "fake-whisper")
            send({"cancel": {}})
            self.read_until(proc, "cancelled")
            send({"stop": {}})       # (no dictation: ignored)
            send({"start": {"language": "ru", "file": str(self.tmp / "missing.wav")}})
            self.assertIn("error", self.read_until(proc, "error")[-1])
            proc.stdin.close()
            self.assertEqual(proc.wait(10), 0)
        finally:
            proc.kill()
            for f in (proc.stdin, proc.stdout):
                if not f.closed:
                    f.close()

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_idle_model_goes_and_comes_back(self):
        # unload-after (here 0.5 s, the tests' own override): the model loaded at the start goes
        # when nothing is dictated, the next dictation loads it again and hears everything, and it
        # goes again afterwards
        s = Speech().say("Alpha bravo charlie.", pause=0.8)
        wav = self.wav(s)
        proc = self.engine(BMEET_UNLOAD_AFTER_SECONDS="0.5")
        self.read_until(proc, "ready")
        self.wait_said("harness: release", 1)
        self.assertEqual(self.said()[0], "harness: load ru")
        self.assertTrue(any("dictation: released gigaam-v3-ctc (unused for" in x for x in self.said()), self.said())
        self.assertEqual(self.dictation(proc, wav)["text"], "Alpha bravo charlie.")
        self.wait_said("harness: release", 2)
        harness = [x for x in self.said() if x.startswith("harness:")]
        self.assertEqual(harness, ["harness: load ru", "harness: release gigaam", "harness: load ru",
                                   "harness: release gigaam"])

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_the_setting_is_read_when_it_is_needed(self):
        # ~/.config/bmeet/unload-after changed while the engine waits, without a restart: with 60
        # minutes it keeps the model after a dictation; set to 0, the model goes at its next look,
        # and after the next dictation (which loads it again) right away
        s = Speech().say("Delta echo.", pause=0.8)
        wav = self.wav(s)
        setting = self.tmp / "config/bmeet/unload-after"
        setting.write_text("60\n")
        proc = self.engine(HARNESS_TICK="0.1")
        self.read_until(proc, "ready")
        self.assertEqual(self.dictation(proc, wav)["text"], "Delta echo.")
        time.sleep(1.0)
        self.assertEqual(self.released(), [])
        setting.write_text("0\n")
        self.wait_said("harness: release", 1, timeout=2.0)
        self.assertEqual(self.dictation(proc, wav)["text"], "Delta echo.")
        self.wait_said("harness: release", 2, timeout=2.0)
        self.assertEqual(sum("(unload-after is 0)" in x for x in self.said()), 2, self.said())
        self.assertEqual(sum(x == "harness: load ru" for x in self.said()), 2)

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_auto_events_candidates_and_the_fallback(self):
        # {"start": {"language": "auto", "languages": [...], "fallback": ...}}: started (auto) ->
        # detected -> text -> done, each with its language; the candidates are the ones given; a
        # second auto dictation detects again, and a fixed one never does
        s = Speech().say("Alpha bravo charlie delta echo foxtrot golf hotel india.", pause=0.8)
        wav = self.wav(s)
        proc = self.engine(HARNESS_FIXED="0", HARNESS_DETECT=json.dumps(
            {"language": "ru", "probabilities": {"en": 0.1, "ru": 0.9}}))
        send = lambda cmd: (proc.stdin.write(json.dumps(cmd) + "\n"), proc.stdin.flush())
        ready = self.read_until(proc, "ready")[-1]
        self.assertEqual((ready["language"], ready["model"]), (None, None))   # (nothing is loaded for auto)
        for _ in range(2):
            send({"start": {"language": "auto", "languages": ["ru", "en"], "fallback": "en", "file": str(wav), "speed": 4}})
            started = self.read_until(proc, "started")[-1]
            self.assertEqual((started["language"], started["model"]), ("auto", None))
            events = self.read_until(proc, "detected")
            detected = events[-1]
            self.assertEqual((detected["language"], detected["sure"], detected["model"]), ("ru", True, "gigaam-v3-ctc"))
            time.sleep(s.x.size / RATE / 4 + 0.5)
            send({"stop": {}})
            done = self.read_until(proc, "done")[-1]
            self.assertEqual((done["language"], done["text"]), ("ru", "Alpha bravo charlie delta echo foxtrot golf hotel india."))
        self.assertEqual([x for x in self.said() if x.startswith("harness: detect")], ["harness: detect ru en"] * 2)
        send({"start": {"language": "en", "file": str(wav), "speed": 4}})
        self.assertEqual(self.read_until(proc, "started")[-1]["language"], "en")
        send({"stop": {}})
        self.read_until(proc, "done")
        self.assertEqual(len([x for x in self.said() if x.startswith("harness: detect")]), 2)   # (no third)

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_auto_without_sound_ends_empty_with_the_fallback(self):
        s = Speech()
        s.x = np.concatenate([s.x, quiet(3, 4)])
        wav = self.wav(s)
        proc = self.engine(HARNESS_FIXED="0")
        send = lambda cmd: (proc.stdin.write(json.dumps(cmd) + "\n"), proc.stdin.flush())
        self.read_until(proc, "ready")
        send({"start": {"language": "auto", "languages": ["en", "ru"], "fallback": "ru", "file": str(wav), "speed": 4}})
        self.read_until(proc, "started")
        time.sleep(1.0)
        send({"stop": {}})
        done = self.read_until(proc, "done")[-1]
        self.assertEqual((done["text"], done["language"], done["model"]), ("", "ru", None))
        self.assertEqual([x for x in self.said() if x.startswith("harness: detect")], [])

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_auto_without_candidates_is_an_error(self):
        wav = self.wav(Speech().say("Alpha."))
        proc = self.engine(HARNESS_FIXED="0")
        send = lambda cmd: (proc.stdin.write(json.dumps(cmd) + "\n"), proc.stdin.flush())
        self.read_until(proc, "ready")
        send({"start": {"language": "auto", "file": str(wav)}})    # (no languages file either)
        self.assertIn("no languages", self.read_until(proc, "error")[-1]["error"])

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_auto_keeps_both_models_and_unload_after_releases_both(self):
        # Whisper detects, GigaAM hears Russian: both are held after the dictation, and the idle
        # release lets go of both; a fixed Russian dictation after that holds only GigaAM
        s = Speech().say("Alpha bravo charlie delta echo foxtrot golf hotel india.", pause=0.8)
        wav = self.wav(s)
        proc = self.engine(HARNESS_FIXED="0", BMEET_UNLOAD_AFTER_SECONDS="0.5", HARNESS_TICK="0.1")
        send = lambda cmd: (proc.stdin.write(json.dumps(cmd) + "\n"), proc.stdin.flush())
        self.read_until(proc, "ready")
        send({"start": {"language": "auto", "languages": ["en", "ru"], "file": str(wav), "speed": 4}})
        self.read_until(proc, "detected")
        send({"stop": {}})
        self.read_until(proc, "done")
        self.wait_said("harness: release", 1, timeout=5.0)
        self.assertEqual(self.released(), ["whisper+gigaam"])
        send({"start": {"language": "ru", "file": str(wav), "speed": 4}})
        self.read_until(proc, "started")
        send({"stop": {}})
        self.read_until(proc, "done")
        self.wait_said("harness: release", 2, timeout=5.0)
        self.assertEqual(self.released(), ["whisper+gigaam", "gigaam"])

    def test_memory_pressure_lets_go_of_the_model(self):
        # macOS says memory is short while the engine waits with a model: it goes at the next look,
        # though unload-after (60 minutes) would keep it
        (self.tmp / "config/bmeet/unload-after").write_text("60\n")
        pressure = self.tmp / "pressure"
        proc = self.engine(HARNESS_PRESSURE=str(pressure), HARNESS_TICK="0.1")
        self.read_until(proc, "ready")
        time.sleep(0.5)
        self.assertEqual(self.released(), [])
        pressure.touch()
        self.wait_said("harness: release", 1, timeout=2.0)
        self.assertTrue(any("(memory pressure: warning)" in x for x in self.said()), self.said())


class FakeEngines:
    """Engines for --dictate-file: the fake models, both kept as loaded (dictation_model drops
    what it does not keep)."""

    def __init__(self, answer="ru") -> None:
        self.whisper_model, self.giga = FakeWhisper(answer), FakeGigaAM()
        self._whisper = self._gigaam = None

    def whisper(self, words=False):
        self._whisper = self.whisper_model
        return self._whisper

    def for_language(self, language, words=False):
        if language == "ru":
            self._gigaam = self.giga
            return self.giga, "ru"
        return self.whisper(), language


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class AutoLanguage(unittest.TestCase):
    """--language auto: the language is chosen once per dictation among your languages, from the
    first seconds of sound; the model for it hears the dictation from its first word. A fake detector
    (FakeWhisper.detect_among) says what it says and keeps what it was asked."""
    SENTENCE = "Alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima."

    def setUp(self):
        self.tmp = HERE / ".work-auto"
        shutil.rmtree(self.tmp, ignore_errors=True)
        (self.tmp / "bmeet").mkdir(parents=True)
        (self.tmp / "bmeet/languages").write_text("en ru\n")
        self.old = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = str(self.tmp)   # (a folder of this test's own, never ~/.config/bmeet)

    def tearDown(self):
        if self.old is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self.old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_file(self, x: np.ndarray, engines: FakeEngines | None = None, *flags: str):
        engines = engines or FakeEngines()
        wav = write_wav(self.tmp / "said.wav", x)
        args = nt.parse_args(["--dictate-file", str(wav), "--language", "auto", "--simulate", *flags])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(nt.dictate_file(args, engines), 0)
        return [json.loads(line) for line in out.getvalue().splitlines()], engines

    def test_one_detection_when_the_sound_is_there_and_never_again(self):
        events, engines = self.run_file(Speech().say(self.SENTENCE).x)
        detections = engines.whisper_model.detections
        self.assertEqual(len(detections), 1)                  # once in the whole dictation
        seconds, languages = detections[0]
        self.assertEqual(languages, ["en", "ru"])             # the candidates are passed
        # (sound is 3 of every 4 tenths of a second here, the first half second is quiet)
        self.assertGreaterEqual(seconds, nt.DICTATE_DETECT)   # not before the sound is there ...
        self.assertLess(seconds, nt.DICTATE_DETECT / 0.75 + 0.5 + 3 * nt.DICTATE_TICK)   # ... but when it is
        kinds = ["detected" if "detected" in e else "done" if "done" in e else "text" for e in events]
        self.assertEqual(kinds.count("detected"), 1)
        self.assertLess(kinds.index("detected"), kinds.index("text"))   # nothing is shown before it

    def test_stopped_before_it_is_there_detects_at_the_stop(self):
        s = Speech().say("Alpha bravo charlie")        # 0.9 s of sound: DICTATE_DETECT never comes
        events, engines = self.run_file(s.x)
        self.assertEqual(len(engines.whisper_model.detections), 1)
        self.assertLess(nt.DICTATE_DETECT, 3)
        self.assertEqual(events[-1]["text"], "Alpha bravo charlie")      # (and it is heard from its first word)
        self.assertEqual([k for e in events for k in e if k in ("detected", "done")], ["detected", "done"])

    def test_silence_never_detects_and_ends_empty_with_the_fallback(self):
        s = Speech()
        s.x = np.concatenate([s.x, quiet(12, 3)])
        events, engines = self.run_file(s.x)
        self.assertEqual(engines.whisper_model.detections, [])
        self.assertEqual(len(events), 1)
        done = events[0]
        self.assertEqual((done["text"], done["language"], done["passes"]), ("", "en", 0))   # en: the first candidate
        self.assertIsNone(done["model"])

    def test_the_detected_model_hears_everything_from_the_first_word(self):
        # a long wait before the first word (it is not kept, nor does it make the audio too long to
        # hear), and a language chosen seconds into the dictation: not a word is lost
        s = Speech()
        s.x = np.concatenate([quiet(25, 9), s.x])
        s.say(self.SENTENCE, pause=1.0)
        for answer, model in (("en", "fake-whisper"), ("ru", "gigaam-v3-ctc")):
            events, engines = self.run_file(s.x, FakeEngines(answer))
            self.assertLess(engines.whisper_model.detections[0][0], 6)   # (the 25 s of quiet were not part of it)
            done = events[-1]
            self.assertEqual(done["text"], self.SENTENCE, answer)
            self.assertEqual((done["language"], done["model"]), (answer, model))
            detected = next(e for e in events if "detected" in e)
            self.assertEqual((detected["language"], detected["sure"], detected["model"]), (answer, True, model))

    def test_a_language_that_is_not_a_candidate_is_never_used(self):
        events, engines = self.run_file(Speech().say(self.SENTENCE).x,
                                        FakeEngines({"language": "de", "probabilities": None}))
        detected = next(e for e in events if "detected" in e)
        self.assertEqual((detected["language"], detected["sure"]), ("en", False))   # the fallback, not sure
        self.assertEqual(events[-1]["language"], "en")

    def test_below_the_threshold_the_fallback_is_used(self):
        x = Speech().say(self.SENTENCE).x
        low = {"language": "ru", "probabilities": {"en": 1 - nt.DICTATE_SURE + 0.01, "ru": nt.DICTATE_SURE - 0.01}}
        high = {"language": "ru", "probabilities": {"en": 1 - nt.DICTATE_SURE - 0.01, "ru": nt.DICTATE_SURE + 0.01}}
        detected = next(e for e in self.run_file(x, FakeEngines(low))[0] if "detected" in e)
        self.assertEqual((detected["language"], detected["sure"]), ("en", False))
        detected = next(e for e in self.run_file(x, FakeEngines(high))[0] if "detected" in e)
        self.assertEqual((detected["language"], detected["sure"]), ("ru", True))

    def test_a_detection_that_fails_uses_the_fallback_and_the_dictation_goes_on(self):
        events, engines = self.run_file(Speech().say(self.SENTENCE).x, FakeEngines(None))
        detected = next(e for e in events if "detected" in e)
        self.assertEqual((detected["language"], detected["sure"]), ("en", False))
        self.assertEqual(events[-1]["text"], self.SENTENCE)

    def test_the_candidates_are_your_languages_in_their_order(self):
        (self.tmp / "bmeet/languages").write_text("ru en de\n")
        events, engines = self.run_file(Speech().say("Alpha bravo.").x, FakeEngines(None))
        self.assertEqual(engines.whisper_model.detections[0][1], ["ru", "en", "de"])
        self.assertEqual(next(e for e in events if "detected" in e)["language"], "ru")   # the first: the fallback

    def test_auto_keeps_both_models_and_a_fixed_language_one(self):
        engines = FakeEngines("ru")
        nt.dictation_model(engines, "ru", keep_both=True)
        engines._whisper = engines.whisper_model
        self.assertEqual(nt.dictation_model(engines, "ru", keep_both=True)[2], "ru")
        self.assertIsNotNone(engines._whisper)       # (Whisper detected: it stays)
        self.assertIsNotNone(engines._gigaam)
        nt.dictation_model(engines, "ru")
        self.assertIsNone(engines._whisper)          # a fixed language keeps its one
        engines._whisper = engines.whisper_model
        nt.dictation_model(engines, "en")
        self.assertIsNone(engines._gigaam)

    def test_a_fixed_language_never_detects(self):
        engines = FakeEngines("en")
        wav = write_wav(self.tmp / "said.wav", Speech().say("Alpha bravo.").x)
        args = nt.parse_args(["--dictate-file", str(wav), "--language", "ru", "--simulate"])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            nt.dictate_file(args, engines)
        self.assertEqual(engines.whisper_model.detections, [])
        self.assertNotIn("detected", out.getvalue())

    def test_without_languages_there_is_nothing_to_choose_from(self):
        (self.tmp / "bmeet/languages").unlink()
        wav = write_wav(self.tmp / "said.wav", Speech().say("Alpha.").x)
        args = nt.parse_args(["--dictate-file", str(wav), "--language", "auto", "--simulate"])
        with self.assertRaises(SystemExit):
            nt.dictate_file(args, FakeEngines())

    def test_candidates_and_fallback_of_the_engine_itself(self):
        (self.tmp / "bmeet/languages").write_text("en ru en xx1 \n")
        self.assertEqual(nt.user_language_list(), ["en", "ru"])
        a = nt.AutoLanguage(FakeEngines(), ["en", "ru"], "ru")
        self.assertEqual(a.fallback, "ru")
        self.assertEqual(nt.AutoLanguage(FakeEngines(), ["en", "ru"], "de").fallback, "en")   # (not a candidate)
        self.assertEqual(nt.AutoLanguage(FakeEngines(), ["en", "ru"], None).fallback, "en")


class FileQueue(unittest.TestCase):
    """--queue: runs take BMeet's file queue one at a time; one that crashes lets go of it."""
    HOLD = r"""
import importlib.machinery, importlib.util, sys
loader = importlib.machinery.SourceFileLoader("npu_transcribe", sys.argv[1])
spec = importlib.util.spec_from_loader(loader.name, loader)
nt = importlib.util.module_from_spec(spec)
sys.modules[loader.name] = nt
loader.exec_module(nt)
turn = nt.wait_for_turn()
print("my turn", flush=True)
sys.stdin.readline()
"""

    def setUp(self):
        self.tmp = HERE / ".work-queue"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir()
        # (its runtime folder: on a Mac BMEET_RUNTIME_ROOT, never the running BMeet's)
        self.env = dict(os.environ, BMEET_RUNTIME_ROOT=str(self.tmp), XDG_RUNTIME_DIR=str(self.tmp))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_holding(self) -> subprocess.Popen:
        p = subprocess.Popen([sys.executable, "-I", "-c", self.HOLD, str(TOOL)], env=self.env, text=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdin.close(), p.stdout.close(), p.stderr.close()))
        return p

    def has_turn(self, p: subprocess.Popen, within: float) -> bool:
        return bool(select.select([p.stdout], [], [], within)[0]) and p.stdout.readline().strip() == "my turn"

    def test_one_at_a_time_and_a_crash_lets_go(self):
        first = self.run_holding()
        self.assertTrue(self.has_turn(first, 15))
        self.assertTrue((self.tmp / "bmeet/file-queue.lock").exists())
        second = self.run_holding()
        self.assertFalse(self.has_turn(second, 1.5))      # (waits while the first holds it)
        first.kill()                                       # (as a crash ends it)
        self.assertTrue(self.has_turn(second, 15))
        second.stdin.close()
        self.assertEqual(second.wait(10), 0)
        self.assertIn("waiting for the file transcription started before this one", second.stderr.read())

    def test_only_for_files(self):
        with self.assertRaises(SystemExit):
            nt.parse_args(["--queue", "--live", "/tmp/x"])
        self.assertTrue(nt.parse_args(["--queue", "a.wav"]).queue)


if __name__ == "__main__":
    unittest.main()
