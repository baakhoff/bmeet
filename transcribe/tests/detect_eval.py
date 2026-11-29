#!/usr/bin/env python3
"""Measures how well BMeet's automatic dictation language (npu-transcribe --dictate, "auto") tells
English from Russian by length of speech, on the Neural Engine, with the installed Whisper model
(macOS only). The numbers it prints are what DICTATE_DETECT and DICTATE_SURE are set from.

It starts a bmeet-whisper of its own, in a runtime folder and config folder of its own (never the
running BMeet's server, which it cannot reach), reads the installed models, and ends it when done.
Speech is made with `say -o FILE` (it writes a file and plays nothing) and ffmpeg; nothing is
recorded and nothing is downloaded. Mac voices are not yours: their accent and clarity are not
yours either, so read the table as a guide to the lengths, and run your own recordings through
`--wav` to see your own voice.

Run: python3 -I transcribe/tests/detect_eval.py [--bmeet-whisper PATH] [--models DIR] [--wav FILE:LANG ...]
     (python3 needs numpy; BMeet's venv has it: ~/.local/share/bmeet/venv/bin/python -I ...)
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

RATE = 16_000
HERE = Path(__file__).resolve().parent
LENGTHS = (0.5, 1.0, 1.5, 2.0, 3.0)    # seconds of speech
LEAD = 0.3                              # audio kept before the first sound (as the engine does: LIVE_PAD)
CANDIDATES = ["en", "ru"]

SENTENCES = {
    "en": [
        "I think we should move the meeting to Thursday afternoon.",
        "Could you send me the latest version of the report before lunch?",
        "The weather is really nice today, so let's go for a walk in the park.",
        "Remind me to call the dentist and book a table for Friday evening.",
        "Please open the settings and turn on the dark mode for the whole system.",
        "We need to review the budget numbers and update the slides tonight.",
    ],
    "ru": [
        "Я думаю, нам нужно перенести встречу на четверг после обеда.",
        "Можешь прислать мне последнюю версию отчёта до обеда?",
        "Сегодня очень хорошая погода, давай пойдём погуляем в парке.",
        "Напомни мне позвонить врачу и заказать столик на пятничный вечер.",
        "Пожалуйста, открой настройки и включи тёмную тему для всей системы.",
        "Нам нужно проверить бюджет и обновить презентацию сегодня вечером.",
    ],
}
VOICES = {"en": ["Samantha", "Daniel", "Karen", "Rishi"], "ru": ["Milena"]}
RATES = (150, 200)                      # words per minute: a calm voice and a quick one


def speech(text: str, voice: str, rate: int, work: Path) -> np.ndarray:
    """`text` said by `voice` as 16 kHz mono samples, without the silence around it (a file is
    written, nothing is played)."""
    aiff, raw = work / "say.aiff", work / "say.f32"
    subprocess.run(["say", "-v", voice, "-r", str(rate), "-o", str(aiff), text], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(aiff), "-ar", str(RATE), "-ac", "1", "-f", "f32le", str(raw)],
                   check=True)
    return trim(np.fromfile(raw, "<f4"))


def trim(x: np.ndarray, floor: float = 0.01) -> np.ndarray:
    """x from its first to its last sound (an amplitude above `floor` of its peak)."""
    loud = np.flatnonzero(np.abs(x) > floor * max(float(np.abs(x).max()), 1e-6))
    return x[loud[0]:loud[-1] + 1] if loud.size else x


class Server:
    """A bmeet-whisper of this run's own, in its own runtime and config folders."""

    def __init__(self, exe: Path, models: Path, tmp: Path) -> None:
        self.root = tmp / "run"
        self.sock = self.root / "bmeet/whisper.sock"
        env = dict(os.environ, BMEET_RUNTIME_ROOT=str(self.root), XDG_CONFIG_HOME=str(tmp / "config"))
        for k in ("BMEET_WHISPER_TEST", "BMEET_UNLOAD_AFTER_SECONDS"):
            env.pop(k, None)
        (tmp / "config/bmeet").mkdir(parents=True)
        (tmp / "config/bmeet/unload-after").write_text("5\n")
        self.log = open(tmp / "server.log", "wb")
        self.proc = subprocess.Popen([str(exe), "serve", "--models", str(models)], env=env,
                                     stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log)
        end = time.monotonic() + 30
        while not self.sock.exists():
            if self.proc.poll() is not None or time.monotonic() > end:
                raise SystemExit(f"bmeet-whisper did not start (see {tmp / 'server.log'})")
            time.sleep(0.1)

    def ask(self, request: dict, samples: np.ndarray | None = None) -> dict:
        data = b"" if samples is None else np.ascontiguousarray(samples, "<f4").tobytes()
        if samples is not None:
            request = dict(request, samples=samples.size)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.connect(str(self.sock))
            s.sendall(json.dumps(request).encode() + b"\n" + data)
            answer = json.loads(s.makefile("rb").readline())
        if not answer.get("ok"):
            raise SystemExit(f"bmeet-whisper: {answer.get('error')}")
        return answer

    def close(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.log.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--bmeet-whisper", type=Path, default=None, help="the server (default: the one built in this checkout)")
    ap.add_argument("--models", type=Path, default=Path.home() / ".local/share/npu-models/whisperkit")
    ap.add_argument("--wav", action="append", default=[], metavar="FILE:LANG",
                    help="your own recording (16-bit mono or anything ffmpeg reads) and its language, e.g. me.wav:ru")
    ap.add_argument("--json", action="store_true", help="the raw results as JSON")
    args = ap.parse_args()
    if sys.platform != "darwin":
        raise SystemExit("detect_eval.py measures the Neural Engine: macOS only")
    exe = args.bmeet_whisper or HERE.parents[1] / "macos/.build/release/bmeet-whisper"
    if not os.access(exe, os.X_OK):
        raise SystemExit(f"{exe} is not built: swift build -c release --package-path macos")
    for tool in ("say", "ffmpeg"):
        if not shutil.which(tool):
            raise SystemExit(f"{tool} not found")
    tmp = Path(tempfile.mkdtemp(prefix="bm-"))   # (short: socket paths are limited to 104 bytes)
    server = None
    results: list[dict] = []
    try:
        clips: list[tuple[str, str, np.ndarray]] = []   # (language, who, speech)
        for lang, texts in SENTENCES.items():
            for voice in VOICES[lang]:
                for rate in RATES:
                    for text in texts:
                        clips.append((lang, f"{voice}@{rate}", speech(text, voice, rate, tmp)))
        for spec in args.wav:
            path, _, lang = spec.rpartition(":")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", path, "-ar", str(RATE), "-ac", "1", "-f", "f32le",
                            str(tmp / "mine.f32")], check=True)
            clips.append((lang, f"file {Path(path).name}", trim(np.fromfile(tmp / "mine.f32", "<f4"))))
        server = Server(exe, args.models, tmp)
        print(f"loading the model on the Neural Engine ({len(clips)} clips, candidates {' '.join(CANDIDATES)}) ...",
              file=sys.stderr, flush=True)
        server.ask({"op": "load", "model": "turbo", "compute": "ane", "priority": 2})
        for lang, who, x in clips:
            for seconds in LENGTHS:
                if x.size < seconds * RATE:
                    continue
                cut = np.concatenate([np.zeros(int(LEAD * RATE), np.float32), x[:int(seconds * RATE)]])
                t0 = time.monotonic()
                r = server.ask({"op": "detect", "model": "turbo", "compute": "ane", "priority": 2,
                                "languages": CANDIDATES}, cut)
                results.append({"language": lang, "who": who, "seconds": seconds, "answer": r["language"],
                                "p_right": r["probabilities"][lang], "wall": time.monotonic() - t0,
                                "server": r.get("seconds"), "device": r.get("device")})
    finally:
        if server:
            server.close()
        shutil.rmtree(tmp, ignore_errors=True)
    if args.json:
        print(json.dumps(results, indent=1))
        return 0
    print(f"device {results[0]['device']}; {len(results)} detections\n")
    print("speech  clips  right   p(right) min / mean   wrong at p>=0.6   detection (server) mean / max")
    for seconds in LENGTHS:
        for lang in ("en", "ru", "both"):
            rows = [r for r in results if r["seconds"] == seconds and lang in (r["language"], "both")]
            if not rows:
                continue
            right = sum(r["answer"] == r["language"] for r in rows)
            p = [r["p_right"] for r in rows]
            wrong_sure = sum(r["answer"] != r["language"] and 1 - r["p_right"] >= 0.6 for r in rows)
            t = [r["server"] if r["server"] is not None else r["wall"] for r in rows]
            print(f"{seconds:4.1f} s {lang:>5} {len(rows):4d}  {right / len(rows):6.1%}   {min(p):.2f} / {statistics.mean(p):.2f}"
                  f"          {wrong_sure:3d}              {statistics.mean(t) * 1000:5.0f} / {max(t) * 1000:.0f} ms")
    print("\nthresholds: what DICTATE_SURE would do (right and sure / wrong and sure / not sure -> the fallback)")
    for sure in (0.5, 0.6, 0.7, 0.8, 0.9):
        line = []
        for seconds in LENGTHS:
            rows = [r for r in results if r["seconds"] == seconds]
            ok = sum(r["p_right"] >= sure for r in rows)
            bad = sum(1 - r["p_right"] >= sure for r in rows)
            line.append(f"{seconds:g}s {ok}/{bad}/{len(rows) - ok - bad}")
        print(f"  {sure:.1f}:  " + "   ".join(line))
    return 0


if __name__ == "__main__":
    sys.exit(main())
