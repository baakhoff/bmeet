#!/usr/bin/env python3
"""Tests of BMeet.app's Settings window, its feature switches and its interface language, through
the check modes of BMeet's own executable (macos/Sources/BMeet/Checks.swift). macOS only.

Run: python3 -I macos/tests/test_settings.py -v
(BMeet comes from macos/.build/release: swift build -c release --package-path macos; without it
the tests that need it skip.)

Nothing is shown and nothing of yours is touched or started: every run of BMeet gets folders of
its own (XDG_CONFIG_HOME, BMEET_RUNTIME_ROOT, BMEET_LOGS, ...), and the control socket's runs get
a stand-in for BMeet's Python, so no dictation or meeting records and no text is pasted. Only
--hotkey-check registers shortcuts with macOS: ⌃⌥⇧⌘ with F13–F20, which nobody uses, for a
moment. Your BMeet keeps its own.

- The Settings window, off screen: every page in English and Russian fits a small screen and cuts
  no text short; every text has its Russian line.
- The menu: turning each feature off removes exactly its items and shortcuts, and turning it on
  brings them back; a meeting that runs can still be stopped; the menu bar icon.
- The Settings window's controls, worked as a click would: the files they write (languages and the
  dictation language, shortcuts as HotKeys.swift reads them back, the interface language,
  remembered voices with their questions).
- Shortcuts registered with macOS again, at once, when a switch or the hotkeys file changes.
- The control socket: the "settings" op opens the right page; dictate and meeting refuse what is
  off and follow the files while BMeet runs; unload-after ends the speech engine.
- The dictation panel, laid out off screen: a long dictation keeps the panel on the screen at its
  width, in two lines ending with the newest words, never cutting a character in two; a short one
  shows whole; nothing stays from the words the panel showed before.
- The translations in the bundle (macos/app/lproj.sh on a scratch bundle), and the strings
  checker (macos/tools/check-strings.py) failing on a text without its Russian line.
"""
from __future__ import annotations

import json
import os
import plistlib
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
MACOS = HERE.parent
REPO = MACOS.parent
BMEET = MACOS / ".build/release/BMeet"
CHECKER = MACOS / "tools/check-strings.py"
CYRILLIC = re.compile("[а-яА-Я]")
# The menu items and shortcuts of each feature: what turning it off must remove, and only that
FEATURE_ITEMS = {
    "dictation": ({"Dictate", "Dictate to Clipboard", "Dictation Language"}, {"dictate", "dictate-clipboard", "language"}),
    "meetings": ({"Start Meeting", "Start Meeting with Video…"}, {"meeting"}),
    "in-person-meetings": ({"Start In-Person Meeting"}, {"meeting-in-person"}),
    "file-transcription": ({"Transcribe a File…"}, set()),
}
RARE = {"dictate": "ctrl+option+shift+cmd+f13", "dictate-clipboard": "ctrl+option+shift+cmd+f14",
        "language": "ctrl+option+shift+cmd+f15", "meeting": "ctrl+option+shift+cmd+f16",
        "meeting-in-person": "ctrl+option+shift+cmd+f17"}


def strings(path: Path) -> dict[str, str]:
    """A .strings table read by the checker's own parser."""
    sys.path.insert(0, str(CHECKER.parent))
    import importlib.util
    spec = importlib.util.spec_from_file_location("check_strings", CHECKER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.parse_strings(path.read_text(encoding="utf-8"))


def titles(menu: list[dict]) -> set[str]:
    """The titles of a menu's items, without the separators (not those of submenus)."""
    return {i["title"] for i in menu if i["title"] != "-"}


class Folders:
    """A HOME-like set of folders for one test: BMeet's settings, runtime, logs, models, cache."""

    def __init__(self) -> None:
        # (short: the control socket's path has a 104-byte limit)
        self.root = Path(tempfile.mkdtemp(prefix="bm-"))
        self.config = self.root / "cfg/bmeet"
        self.config.mkdir(parents=True)
        self.voices = self.root / "data/bmeet/voices"
        self.env = dict(os.environ, BMEET_RUNTIME_ROOT=str(self.root / "run"), XDG_CONFIG_HOME=str(self.root / "cfg"),
                        BMEET_LOGS=str(self.root / "logs"), NPU_MODELS_DIR=str(self.root / "models"),
                        XDG_CACHE_HOME=str(self.root / "cache"), XDG_DATA_HOME=str(self.root / "data"),
                        BMEET_VOICES_DIR=str(self.voices), BMEET_SRC=str(REPO), BMEET_NO_NOTIFY="1")
        for k in ("BMEET_PYTHON",):
            self.env.pop(k, None)

    def set(self, name: str, value: str) -> None:
        (self.config / name).write_text(value + "\n")

    def get(self, name: str) -> str | None:
        try:
            return (self.config / name).read_text().strip()
        except OSError:
            return None

    def all_models(self) -> None:
        """Every model the About page lists, as empty folders (the page at its tallest)."""
        for p in ("whisperkit/openai_whisper-large-v3-v20240930_626MB", "whisperkit/openai_whisper-small_216MB",
                  "gigaam-v3-ctc-ru/model.mlmodelc", "speaker-diarization/nemotron-3-diarization/encoder.mlmodelc",
                  "speaker-diarization/titanet.mlmodelc"):
            (self.root / "models" / p).mkdir(parents=True, exist_ok=True)

    def run(self, *args: str, check: bool = True, timeout: float = 60) -> subprocess.CompletedProcess:
        p = subprocess.run([str(BMEET), *args], env=self.env, cwd=self.root, capture_output=True, text=True,
                           timeout=timeout)
        if check and p.returncode != 0:
            raise AssertionError(f"BMeet {' '.join(args)}: exit {p.returncode}\n{p.stdout}\n{p.stderr}")
        return p

    def json(self, *args: str) -> dict:
        return json.loads(self.run(*args).stdout)

    def menu(self, *args: str) -> dict:
        return self.json("--menu-check", *args)

    def act(self, *acts: str) -> dict:
        return self.json("--settings-act", *acts)

    def close(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


@unittest.skipUnless(sys.platform == "darwin" and BMEET.exists(), "macOS, with BMeet built (swift build -c release --package-path macos)")
class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.f = Folders()
        self.addCleanup(self.f.close)


class Pages(Base):
    def check(self, lang: str) -> list[dict]:
        self.f.all_models()
        p = self.f.run("--settings-check", "all", "--lang", lang, check=False)
        lines = [json.loads(line) for line in p.stdout.splitlines()]
        for line in lines:
            with self.subTest(page=line["page"], variant=line["variant"], lang=lang):
                self.assertLessEqual(line["height"], 600, "taller than a 13-inch screen allows")
                self.assertEqual(line["cut"], [], "texts cut short")
                self.assertFalse(line["too_wide"])
                self.assertEqual(line["untranslated"], [], "texts without their Russian line")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual({line["page"] for line in lines},
                         {"general", "features", "languages", "shortcuts", "summaries", "sharing", "about"})
        return lines

    def test_every_page_fits_in_english(self) -> None:
        lines = self.check("en")
        general = next(line for line in lines if line["page"] == "general")
        self.assertEqual(general["toolbar"], ["General", "Features", "Languages", "Shortcuts", "Summaries", "Sharing", "About"])
        self.assertIn("Start BMeet at login", general["texts"])
        about = [line for line in lines if line["page"] == "about"]
        self.assertTrue(any("BMeet 10.10.10 is available." in line["texts"] for line in about))
        self.assertTrue(any("Update…" in line["texts"] for line in about))
        self.assertIn("OpenMDW-1.1", about[0]["texts"])   # (the models installed, with their licences)

    def test_every_page_fits_in_russian(self) -> None:
        lines = self.check("ru")
        general = next(line for line in lines if line["page"] == "general")
        self.assertEqual(general["toolbar"], ["Основные", "Функции", "Языки", "Сочетания клавиш", "Резюме", "Выгрузка", "О программе"])
        self.assertEqual(general["title"], "Основные")
        for line in lines:
            # every text but names (BMeet, the models, the licences, keys) is in Russian
            english = [t for t in line["texts"] if re.search("[a-zA-Z]{4,}", t) and not CYRILLIC.search(t)
                       and not re.fullmatch(r"(BMeet( for macOS)?|English|github\.com/baakhoff/bmeet|"
                                            r"OpenMDW-1\.1|CC-BY-4\.0|MIT|\S+ \(\w+\)|[⌃⌥⇧⌘A-Z0-9]+|[a-z]+(-[a-z0-9.]+)+)", t)]
            self.assertEqual(english, [], f"English on the {line['page']} page in Russian")

    def test_without_models_the_about_page_lists_only_the_software(self) -> None:
        texts = json.loads(self.f.run("--settings-check", "about", "--lang", "en").stdout.splitlines()[0])["texts"]
        self.assertNotIn("MIT", [t for t in texts if "GigaAM" in t])
        self.assertFalse(any("GigaAM" in t for t in texts))
        self.assertTrue(any("WhisperKit" in t for t in texts))

    def test_a_page_that_does_not_exist(self) -> None:
        self.assertEqual(self.f.run("--settings-check", "nope", check=False).returncode, 2)


class Menu(Base):
    def test_each_feature_off_removes_exactly_its_items_and_shortcuts(self) -> None:
        base = self.f.menu("--lang", "en")
        everything = titles(base["menu"][2:])   # (after the state line and the line under it)
        self.assertEqual(set(base["shortcuts"]), {"dictate", "dictate-clipboard", "language", "meeting", "meeting-in-person"})
        self.assertEqual(base["icon"], "mic")
        self.assertEqual([i["title"] for i in base["menu"][:2]], ["Ready", "EN · on the Neural Engine"])
        for feature, (items, keys) in FEATURE_ITEMS.items():
            with self.subTest(feature=feature):
                self.f.set(feature, "off")
                try:
                    off = self.f.menu("--lang", "en")
                    self.assertEqual(everything - titles(off["menu"][2:]), items)
                    self.assertLessEqual(titles(off["menu"][2:]), everything)
                    self.assertEqual(set(base["shortcuts"]) - set(off["shortcuts"]), keys)
                    self.assertLessEqual(set(off["shortcuts"]), set(base["shortcuts"]))
                    # (the dictation language goes with dictation)
                    self.assertEqual(off["menu"][1]["title"], "On the Neural Engine" if feature == "dictation"
                                     else "EN · on the Neural Engine")
                finally:
                    self.f.set(feature, "on")
                self.assertEqual(self.f.menu("--lang", "en"), base)

    def test_no_double_separators_whatever_is_off(self) -> None:
        for off in ([], ["dictation"], ["meetings", "in-person-meetings"], ["dictation", "meetings", "in-person-meetings"],
                    list(FEATURE_ITEMS)):
            for feature in FEATURE_ITEMS:
                self.f.set(feature, "off" if feature in off else "on")
            menu = [i["title"] for i in self.f.menu("--lang", "en")["menu"]]
            with self.subTest(off=off):
                self.assertFalse(any(a == b == "-" for a, b in zip(menu, menu[1:])), menu)

    def test_everything_off(self) -> None:
        for feature in FEATURE_ITEMS:
            self.f.set(feature, "off")
        menu = self.f.menu("--lang", "en")
        self.assertEqual(menu["menu"][0]["title"], "Every feature is off")
        self.assertEqual(menu["shortcuts"], {})
        self.assertEqual(menu["icon"], "waveform")
        self.assertIn("Settings…", titles(menu["menu"]))
        self.assertIn("Recent Transcripts", titles(menu["menu"]))   # (the history stays)

    def test_the_icon_with_one_feature_on(self) -> None:
        for on, icon in (("meetings", "mic"), ("in-person-meetings", "mic"), ("dictation", "mic"), ("file-transcription", "waveform")):
            for feature in FEATURE_ITEMS:
                self.f.set(feature, "on" if feature == on else "off")
            with self.subTest(on=on):
                self.assertEqual(self.f.menu("--lang", "en")["icon"], icon)

    def icon_steps(self, status: dict | None = None, **features: str) -> list[dict]:
        """The menu bar icon through idle, a dictation, idle, a transcription, idle (off screen)."""
        for feature, value in features.items():
            self.f.set(feature, value)
        args = ["--lang", "en"]
        if status is not None:
            path = self.f.root / "status.json"
            path.write_text(json.dumps(status))
            args += ["--status", str(path)]
        return self.f.menu(*args)["icons"]

    def assertTemplate(self, step: dict) -> None:
        self.assertIs(step["template"], True, step)
        self.assertNotIn("drawn", step)
        self.assertIs(step["tinted"], False, step)

    def assertDrawn(self, step: dict, color: str) -> None:
        self.assertIs(step["template"], False, step)
        self.assertEqual(step["drawn"], color, step)
        self.assertIs(step["tinted"], False, step)

    def test_the_icon_is_never_tinted_and_goes_back_to_a_template(self) -> None:
        # (a color is the symbol drawn in it; contentTintColor stays nil, also after one: setting it
        # back to nil probably left the template black on a dark menu bar)
        idle, rec, after_rec, transcribing, after_transcribing = self.icon_steps()
        self.assertTemplate(idle)
        self.assertEqual((rec["name"], rec["dictation"]), ("mic.fill", "recording"))
        self.assertDrawn(rec, "red")
        self.assertTemplate(after_rec)
        self.assertEqual(after_rec["name"], "mic")
        self.assertEqual(transcribing["name"], "waveform")
        self.assertDrawn(transcribing, "blue")
        self.assertTemplate(after_transcribing)
        self.assertEqual(after_transcribing["name"], "mic")
        # the same height in every state (symbols differ in width), so that the icon does not jump
        self.assertEqual(len({s["size"][1] for s in (idle, rec, transcribing)}), 1, [idle, rec, transcribing])
        self.assertLessEqual(abs(rec["size"][0] - idle["size"][0]), 1)

    def test_the_icon_while_a_meeting_records_and_after_it(self) -> None:
        started = time.time() - 65
        steps = self.icon_steps({"meeting": "recording", "meeting_started": started})
        idle_dictation, rec, after, *_ = steps
        self.assertDrawn(idle_dictation, "red")
        self.assertEqual(idle_dictation["name"], "record.circle.fill")
        self.assertRegex(idle_dictation["title"], r"^ \d+:\d\d$")
        self.assertEqual(rec["name"], "mic.fill")   # (a dictation during a meeting)
        self.assertDrawn(rec, "red")
        self.assertDrawn(after, "red")
        # the meeting ends: the same button goes back to a template without a title
        ended = self.icon_steps({"meeting": "idle"})
        for step in (ended[0], ended[2], ended[4]):
            self.assertTemplate(step)
            self.assertEqual(step["title"], "")

    def test_the_icon_of_the_other_states_is_a_template(self) -> None:
        for status, name in (({"meeting": "paused", "meeting_started": time.time() - 5}, "pause.circle"),
                             ({"meeting": "idle", "speakers_pending": [{"id": "x"}]}, "person.2.wave.2")):
            with self.subTest(name=name):
                step = self.icon_steps(status)[0]
                self.assertEqual(step["name"], name)
                self.assertTemplate(step)
        paused = self.icon_steps({"meeting": "paused", "meeting_started": time.time() - 65})[0]
        self.assertRegex(paused["title"], r"^ \d+:\d\d$")

    def test_the_icon_with_file_transcription_alone(self) -> None:
        steps = self.icon_steps(None, dictation="off", meetings="off", **{"in-person-meetings": "off"})
        self.assertEqual(steps[0]["name"], "waveform")
        self.assertTemplate(steps[0])
        self.assertTemplate(steps[2])

    def test_a_running_meeting_can_be_stopped_with_meetings_off(self) -> None:
        self.f.set("meetings", "off")
        self.f.set("in-person-meetings", "off")
        status = self.f.root / "status.json"
        status.write_text(json.dumps({"meeting": "recording", "meeting_title": "Weekly", "meeting_started": time.time() - 65}))
        menu = self.f.menu("--lang", "en", "--status", str(status))
        self.assertIn("Stop Meeting", titles(menu["menu"]))
        self.assertIn("Pause Meeting", titles(menu["menu"]))
        self.assertEqual(menu["menu"][0]["title"], "Weekly")
        self.assertEqual(menu["icon"], "record.circle.fill")
        self.assertNotIn("meeting", menu["shortcuts"])

    def test_the_settings_item_and_about(self) -> None:
        menu = self.f.menu("--lang", "en")["menu"]
        settings = next(i for i in menu if i["title"] == "Settings…")
        self.assertEqual(settings["key"], "⌘,")
        self.assertIn("About BMeet", titles(menu))


class InterfaceLanguage(Base):
    def test_the_setting_switches_the_menu(self) -> None:
        self.f.set("interface-language", "ru")
        menu = self.f.menu()
        self.assertEqual(menu["lang"], "ru")
        self.assertTrue({"Диктовать", "Начать встречу", "Настройки…", "О программе BMeet", "Выйти из BMeet"} <= titles(menu["menu"]))
        self.assertEqual(menu["untranslated"], [])
        languages = next(i for i in menu["menu"] if i["title"] == "Язык диктовки")
        self.assertEqual(languages["submenu"][0]["title"], "Английский (en)")   # (language names in Russian too)
        self.f.set("interface-language", "en")
        menu = self.f.menu()
        self.assertEqual(menu["lang"], "en")
        self.assertIn("Settings…", titles(menu["menu"]))

    def test_system_is_one_of_the_two(self) -> None:
        # (which one depends on this Mac's languages: only that it is one BMeet has)
        for value in ("system", "de", ""):
            self.f.set("interface-language", value)
            self.assertIn(self.f.menu()["lang"], ("en", "ru"))

    def test_the_general_page_switches_it_and_the_window_follows(self) -> None:
        out = self.f.act("interface:ru")
        self.assertEqual(self.f.get("interface-language"), "ru")
        self.assertEqual(out["lang"], "ru")
        self.assertEqual(out["title"], "Основные")
        self.assertEqual(out["toolbar"][1], "Функции")
        self.assertIn("Открывать BMeet при входе в систему", out["texts"])
        out = self.f.act("interface:system")
        self.assertEqual(self.f.get("interface-language"), "system")
        out = self.f.act("interface:en")
        self.assertEqual(out["title"], "General")


class Controls(Base):
    def test_feature_switches_write_their_files(self) -> None:
        self.f.act("feature:dictation", "feature:file-transcription")
        self.assertEqual(self.f.get("dictation"), "off")
        self.assertEqual(self.f.get("file-transcription"), "off")
        self.assertIsNone(self.f.get("meetings"))   # (a missing file: on)
        self.f.act("feature:dictation")
        self.assertEqual(self.f.get("dictation"), "on")
        self.f.act("live", "speakers")
        self.assertEqual(self.f.get("live-dictation"), "off")
        self.assertEqual(self.f.get("speakers"), "off")

    def test_the_words_while_you_speak_go_with_dictation(self) -> None:
        texts = self.f.act("page:features")["texts"]
        self.assertIn("Show the words while you speak", texts)
        self.f.set("dictation", "off")
        texts = self.f.act("page:features")["texts"]
        self.assertNotIn("Show the words while you speak", texts)
        self.assertNotIn("Pasting:", self.f.act("page:general")["texts"])

    def test_general_page(self) -> None:
        self.f.act("unload:0", "login", "update-check")
        self.assertEqual(self.f.get("unload-after"), "0")
        self.assertEqual(self.f.get("start-at-login"), "off")
        self.assertEqual(self.f.get("update-check"), "off")
        self.f.act("unload:60")
        self.assertEqual(self.f.get("unload-after"), "60")
        self.f.set("unload-after", "10")   # (by hand: shown as it is)
        self.assertEqual(self.f.act("page:general")["unload"], "10 min")
        self.f.set("unload-after", "90")   # (outside 0-60: the nearest end, as the engines read it)
        self.assertEqual(self.f.act("page:general")["unload"], "60 minutes")
        self.f.set("unload-after", "-3")
        self.assertEqual(self.f.act("page:general")["unload"], "Right after use")

    def test_remembered_voices_ask_and_off_forgets_them(self) -> None:
        self.f.act("answer:no", "voices")
        self.assertIsNone(self.f.get("remember-voices"))   # (not turned on without a yes)
        self.f.act("answer:yes", "voices")
        self.assertEqual(self.f.get("remember-voices"), "on")
        self.f.voices.mkdir(parents=True)
        (self.f.voices / "Viktor.json").write_text("{}")
        self.f.act("answer:no", "voices")
        self.assertEqual(self.f.get("remember-voices"), "on")
        self.assertTrue((self.f.voices / "Viktor.json").exists())
        self.f.act("answer:yes", "voices")
        self.assertEqual(self.f.get("remember-voices"), "off")
        self.assertFalse(self.f.voices.exists())


FAKE_SUMMARIZE = r'''#!{python}
# bmeet-summarize as Settings → Summaries asks it, in a check (BMEET_SUMMARIZE): it answers from mode.json
# and writes down each call (argv, stdin) in calls.jsonl. No key, no login and no network is ever near it.
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
args = sys.argv[1:]
stdin = "" if sys.stdin.isatty() else sys.stdin.read()
open(os.path.join(here, "calls.jsonl"), "a").write(json.dumps({{"argv": args, "stdin": stdin}}) + "\n")
mode = json.load(open(os.path.join(here, "mode.json")))
keys_path = os.path.join(here, "keys.json")
keys = json.load(open(keys_path)) if os.path.exists(keys_path) else []
if "--set-key" in args:
    route = args[args.index("--set-key") + 1]
    if mode.get("keys_fail"):
        print("bmeet-summarize: the key could not be saved in the Keychain", file=sys.stderr)
        sys.exit(1)
    json.dump(sorted(set(keys) | {{route}}), open(keys_path, "w"))
    sys.exit(0)
if "--remove-key" in args:
    json.dump([k for k in keys if k != args[args.index("--remove-key") + 1]], open(keys_path, "w"))
    sys.exit(0)
if "--check" in args:
    route = args[args.index("--route") + 1]
    answer = dict(mode.get(route + ("-test" if "--test" in args else ""), mode[route]))
    answer.setdefault("route", route)
    if route in ("anthropic", "openai"):
        answer["key"] = route in keys
        if not answer["key"]:
            answer.update(ready=False, detail="no key is saved")
    print(json.dumps(answer))
    sys.exit(0)
if "--format-text" in args:
    if mode.get("format_fail"):
        print("bmeet-summarize: something went wrong", file=sys.stderr)
        sys.exit(1)
    if mode.get("format_meanwhile"):   # (the user saves a format file of their own while the tool answers)
        path, text = mode["format_meanwhile"]
        open(path, "w", encoding="utf-8").write(text)
    print(mode.get("format_text", "## Result\n\n## Topics\n"), end="")
    sys.exit(0)
sys.exit(2)
'''

CLAUDE_READY = {"ready": True, "program": "/opt/homebrew/bin/claude", "signed_in": True, "account": "anna@example.com (max)",
                "key": None, "model": "default", "detail": "Ready"}


class Summaries(Base):
    """Settings → Summaries, worked as clicks do: the files it writes, what it says of each route
    (from a stand-in bmeet-summarize), and what it never does in a check: run a summary, open
    Terminal or a web page, keep a key anywhere but in the tool's hands."""

    def setUp(self) -> None:
        super().setUp()
        self.stand = Path(tempfile.mkdtemp(prefix="bm-"))   # (outside the settings folders: what a key could leak into)
        self.addCleanup(shutil.rmtree, self.stand, True)
        tool = self.stand / "fake-summarize"
        tool.write_text(FAKE_SUMMARIZE.format(python=sys.executable))
        tool.chmod(0o755)
        self.f.env["BMEET_SUMMARIZE"] = str(tool)
        self.mode()

    def mode(self, **routes) -> None:
        state = {"claude": CLAUDE_READY,
                 "codex": dict(CLAUDE_READY, program="/opt/homebrew/bin/codex", account="Logged in using ChatGPT"),
                 "anthropic": {"ready": True, "program": None, "signed_in": None, "account": None, "key": True,
                               "model": "claude-opus-5-5", "detail": "Ready"},
                 "openai": {"ready": True, "program": None, "signed_in": None, "account": None, "key": True,
                            "model": "gpt-6.2-astra", "detail": "Ready"}}
        state.update(routes)
        (self.stand / "mode.json").write_text(json.dumps(state))

    def calls(self) -> list[dict]:
        try:
            return [json.loads(x) for x in (self.stand / "calls.jsonl").read_text().splitlines()]
        except OSError:
            return []

    def test_the_route_and_the_model_and_the_switch_write_their_files(self) -> None:
        self.assertEqual(self.f.act("page:summaries")["summary"]["route"], "off")        # (the default: off)
        self.assertIsNone(self.f.get("summary"))
        self.f.act("summary:claude", "summary-model:sonnet", "summary-auto")
        self.assertEqual((self.f.get("summary"), self.f.get("summary-model"), self.f.get("summary-auto")),
                         ("claude", "sonnet", "off"))
        self.f.act("summary-auto")
        self.assertEqual(self.f.get("summary-auto"), "on")
        out = self.f.act("summary:codex")
        self.assertEqual((self.f.get("summary"), self.f.get("summary-model")), ("codex", ""))   # (a model is its route's)
        self.assertEqual(out["summary"]["popup"][0], "Off")
        self.assertEqual(len(out["summary"]["popup"]), 5)
        self.f.act("summary:off")
        self.assertEqual(self.f.get("summary"), "off")
        self.assertEqual(self.f.run("--settings-act", "summary:nope", check=False).returncode, 2)

    def test_the_page_follows_the_file(self) -> None:
        self.f.set("summary", "openai")
        self.f.set("summary-model", "some-model")
        self.f.set("summary-auto", "off")
        out = self.f.act("page:summaries")["summary"]
        self.assertEqual((out["route"], out["model"], out["auto"]), ("openai", "some-model", False))
        self.f.set("summary", "garbage")                                                  # (anything else counts as off)
        self.assertEqual(self.f.act("page:summaries")["summary"]["route"], "off")

    def test_the_status_of_a_program_found_missing_or_not_signed_in(self) -> None:
        out = self.f.act("summary:claude")["summary"]
        self.assertIn("Claude Code is installed: /opt/homebrew/bin/claude", out["status"])
        self.assertIn("✓ Signed in as anna@example.com (max)", out["status"])
        self.assertIn("Ready.", out["status"])
        self.assertEqual((out["sign_in_shown"], out["get_shown"]), (False, False))
        self.mode(claude={"ready": False, "program": "/usr/local/bin/claude", "signed_in": False, "account": None,
                          "key": None, "model": "default", "detail": "Claude Code is not signed in"})
        out = self.f.act("summary:claude")["summary"]
        self.assertIn("Not signed in", out["status"])
        self.assertNotIn("Ready.", out["status"])
        self.assertEqual((out["sign_in_shown"], out["get_shown"]), (True, False))
        self.mode(codex={"ready": False, "program": None, "signed_in": None, "account": None, "key": None,
                         "model": "default", "detail": "Codex is not installed"})
        out = self.f.act("summary:codex")["summary"]
        self.assertEqual(out["status"], "Codex is not installed")
        self.assertEqual((out["sign_in_shown"], out["get_shown"], out["get_title"]), (False, True, "Get Codex…"))
        # (only the question was asked: nothing was sent)
        asked = [c["argv"] for c in self.calls()]
        self.assertTrue(asked and all(a[:3] == ["--check", "--json", "--localized"] and "--test" not in a for a in asked), asked)
        self.assertIn(["--check", "--json", "--localized", "--route", "claude"], asked)

    def test_the_status_in_russian(self) -> None:
        out = self.f.act("summary:claude", "--lang", "ru")["summary"]
        self.assertIn("Claude Code установлен: /opt/homebrew/bin/claude", out["status"])
        self.assertIn("✓ Вход выполнен: anna@example.com (max)", out["status"])
        self.assertIn("Готово к работе. Модель по умолчанию: собственная модель программы.", out["status"])

    def test_sign_in_and_get_open_nothing_in_a_check(self) -> None:
        self.mode(claude={"ready": False, "program": "/Users/x y/it's/claude", "signed_in": False, "account": None,
                          "key": None, "model": "default", "detail": "not signed in"},
                  codex={"ready": False, "program": "/opt/homebrew/bin/codex", "signed_in": False, "account": None,
                         "key": None, "model": "default", "detail": "not signed in"})
        out = self.f.act("summary:claude", "summary-sign-in", "summary:codex", "summary-sign-in")["summary"]
        # (what Terminal would have run: the program's own sign-in, quoted for the shell)
        self.assertEqual(out["sign_in"], ["'/Users/x y/it'\\''s/claude' auth login", "'/opt/homebrew/bin/codex' login"])
        self.mode(claude={"ready": False, "program": None, "signed_in": None, "account": None, "key": None,
                          "model": "default", "detail": "Claude Code is not installed"})
        out = self.f.act("summary:claude", "summary-get")["summary"]
        self.assertEqual(out["opened"], ["https://code.claude.com/docs/en/setup"])
        self.assertEqual(list((self.f.root / "cache").glob("**/*.command")), [])           # (no Terminal script written)
        self.assertEqual([c for c in self.calls() if c["argv"][0] != "--check"], [])        # (and nothing else ran)

    def test_the_key_field_never_writes_a_file(self) -> None:
        key = "sk-test-not-real-0002"
        self.mode(anthropic={"ready": False, "program": None, "signed_in": None, "account": None, "key": False,
                             "model": "claude-opus-5-5", "detail": "no key"})
        out = self.f.act("summary:anthropic")["summary"]
        self.assertEqual((out["key_shown"], out["key_placeholder"]), (True, "Paste your key"))
        self.assertEqual(self.f.act("summary:claude")["summary"]["key_shown"], False)
        out = self.f.act("summary:anthropic", f"summary-key:{key}")["summary"]
        self.assertEqual(out["key_field"], "")                                              # (shown only as saved)
        self.assertEqual(out["key_placeholder"], "Key saved")
        self.assertIn("✓ A key is saved in your Keychain", out["status"])
        (call,) = [c for c in self.calls() if "--set-key" in c["argv"]]
        self.assertEqual(call["argv"][:2], ["--set-key", "anthropic"])
        self.assertNotIn(key, " ".join(call["argv"]))                                       # (a command line is visible to all)
        self.assertEqual(call["stdin"], key + "\n")
        for path in self.f.root.rglob("*"):                                                 # (nowhere on disk but the tool's hands)
            if path.is_file():
                self.assertNotIn(key, path.read_text(errors="replace"), path)
        self.assertEqual(self.f.get("summary"), "anthropic")
        out = self.f.act("summary:anthropic", "summary-remove")["summary"]
        self.assertEqual(out["key_placeholder"], "Paste your key")
        self.assertIn(["--remove-key", "anthropic", "--localized"], [c["argv"] for c in self.calls()])
        # a key the Keychain would not keep is said, in the field's place
        (self.stand / "mode.json").write_text(json.dumps(json.loads((self.stand / "mode.json").read_text()) | {"keys_fail": True}))
        out = self.f.act("summary:anthropic", f"summary-key:{key}")["summary"]
        self.assertIn("✗ the key could not be saved in the Keychain", out["test"])
        self.assertEqual(out["key_field"], "")

    def test_test_connection_says_how_it_went(self) -> None:
        self.mode(**{"claude-test": dict(CLAUDE_READY, detail="The connection works: Claude (Claude Code) answered")})
        out = self.f.act("summary:claude", "summary-test")["summary"]
        self.assertEqual(out["test"], "✓ The connection works: Claude (Claude Code) answered")
        tests = [c["argv"] for c in self.calls() if "--test" in c["argv"]]
        self.assertEqual(tests, [["--check", "--json", "--localized", "--route", "claude", "--test"]])
        self.mode(**{"claude-test": dict(CLAUDE_READY, ready=False, detail="the usage limit of your plan is reached: try again later")})
        out = self.f.act("summary:claude", "summary-test")["summary"]
        self.assertEqual(out["test"], "✗ the usage limit of your plan is reached: try again later")
        # (an off route has nothing to test)
        self.assertEqual(self.f.act("summary:off", "summary-test")["summary"]["test"], "")

    def test_a_tool_that_cannot_run_is_said_plainly(self) -> None:
        self.f.env["BMEET_SUMMARIZE"] = str(self.stand / "missing")
        out = self.f.act("summary:claude")["summary"]
        self.assertEqual(out["status"], "BMeet could not run its summary tool: run the installer again")
        self.assertEqual(self.f.get("summary"), "claude")

    def test_without_a_stand_in_a_check_runs_nothing(self) -> None:
        del self.f.env["BMEET_SUMMARIZE"]
        out = self.f.act("summary:claude", "summary-test", "summary-key:sk-test-not-real-0003")["summary"]
        self.assertIn("could not run its summary tool", out["status"])
        self.assertEqual(self.calls(), [])

    def test_bmeet_app_never_touches_the_keychain_itself(self) -> None:
        # (the tool does, through `security`; a key that BMeet.app saved would be one other programs
        # cannot read without a dialog)
        for path in (MACOS / "Sources/BMeet").glob("*.swift"):
            code = "\n".join(line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("//"))
            self.assertNotRegex(code, r"import Security|SecItem|SecKeychain|kSecClass", path.name)

    # The format and the name (summary-format, summary-format.md, name: bmeet-summarize reads them)

    def format_calls(self) -> list[dict]:
        return [c for c in self.calls() if "--format-text" in c["argv"]]

    def test_the_format_writes_its_file_for_each_choice(self) -> None:
        out = self.f.act("summary:claude")["summary"]
        self.assertEqual((out["format"], out["format_popup"]), ("brief", ["Brief", "Detailed", "Custom"]))
        self.assertIsNone(self.f.get("summary-format"))                       # (shown, never written)
        self.assertFalse(out["edit_format_shown"])
        for choice in ("detailed", "custom", "brief"):
            with self.subTest(choice=choice):
                out = self.f.act(f"summary-format:{choice}")["summary"]
                self.assertEqual(self.f.get("summary-format"), choice)
                self.assertEqual(out["format"], choice)
                self.assertEqual(out["edit_format_shown"], choice == "custom")
        self.assertEqual(self.f.run("--settings-act", "summary-format:verbose", check=False).returncode, 2)
        self.assertEqual(self.format_calls(), [])                              # (a choice asks the tool for nothing)

    def test_the_file_is_read_as_the_tool_reads_it(self) -> None:
        self.f.set("summary", "claude")
        for content, shown in (("Detailed", "detailed"), ("CUSTOM", "custom"), ("verbose", "brief"), ("", "brief")):
            with self.subTest(content=content):
                self.f.set("summary-format", content)
                self.assertEqual(self.f.act("page:summaries")["summary"]["format"], shown)
                self.assertEqual(self.f.get("summary-format"), content)        # (left as it is)

    def test_the_format_and_the_name_are_their_first_line_as_bmeet_summarize_reads_it(self) -> None:
        # (Windows line ends, or an empty first line: the tool reads the first line, whatever ends it)
        self.f.set("summary", "claude")
        for name, content, shown in (("format", b"detailed\r\n", "detailed"), ("format", b"\ndetailed\n", "brief"),
                                     ("format", b"Custom\r", "custom"), ("name", b"Anna Petrova\r\n", "Anna Petrova"),
                                     ("name", b"\nAnna\n", "")):
            with self.subTest(name=name, content=content):
                path = self.f.config / ("summary-format" if name == "format" else "name")
                path.write_bytes(content)
                self.assertEqual(self.f.act("page:summaries")["summary"][name], shown)
                self.assertEqual(path.read_bytes(), content)                   # (left as it is)
                path.unlink()

    def test_edit_format_makes_the_file_once_from_the_detailed_format(self) -> None:
        text = "## Result\n\nOne line.\n\n## Тема\n- [ ] Task\n"
        self.mode(format_text=text)
        out = self.f.act("summary:claude", "summary-format:custom", "summary-edit-format")
        path = self.f.config / "summary-format.md"
        self.assertEqual(path.read_text(encoding="utf-8"), text)
        self.assertEqual(out["edited"], [{"file": "summary-format.md", "created": True}])
        self.assertEqual([c["argv"] for c in self.format_calls()], [["--format-text", "detailed"]])
        self.assertEqual([p.name for p in self.f.config.iterdir() if p.name.startswith(".")], [])   # (no temporary left)
        # once there, it is the user's: opened again, never written, and the tool is not asked again
        path.write_text("my own\n", encoding="utf-8")
        out = self.f.act("summary-edit-format")
        self.assertEqual(path.read_text(encoding="utf-8"), "my own\n")
        self.assertEqual(out["edited"], [{"file": "summary-format.md", "created": False}])
        self.assertEqual(len(self.format_calls()), 1)

    def test_an_existing_format_file_is_never_written_not_even_an_empty_one(self) -> None:
        path = self.f.config / "summary-format.md"
        for name, content in (("empty", b""), ("blank", b"\n\n"), ("own", "Свой формат\n".encode()), ("not UTF-8", b"\xff\xfe")):
            with self.subTest(file=name):
                path.write_bytes(content)
                out = self.f.act("summary:claude", "summary-format:custom", "summary-edit-format")
                self.assertEqual(path.read_bytes(), content)
                self.assertEqual(out["edited"], [{"file": "summary-format.md", "created": False}])
        path.unlink()
        path.symlink_to(self.f.root / "nowhere.md")                              # (a link that leads nowhere is there too)
        self.f.act("summary-edit-format")
        self.assertTrue(path.is_symlink())
        self.assertFalse((self.f.root / "nowhere.md").exists())
        self.assertEqual(self.format_calls(), [])

    def test_a_format_file_saved_while_the_tool_answers_is_kept(self) -> None:
        # (missing when Edit Format… looks, there when the tool's text is to be written: the user's comes first)
        path = self.f.config / "summary-format.md"
        mine = "## Мой формат\n"
        self.mode(format_text="## Result\n\n## Topics\n", format_meanwhile=[str(path), mine])
        out = self.f.act("summary:claude", "summary-format:custom", "summary-edit-format")
        self.assertEqual(len(self.format_calls()), 1)
        self.assertEqual(path.read_bytes(), mine.encode())
        self.assertEqual(out["edited"], [{"file": "summary-format.md", "created": False}])
        self.assertNotIn("✗", out["summary"]["format_note"])                    # (no error either)
        self.assertEqual([p.name for p in self.f.config.iterdir() if p.name.startswith(".")], [])   # (no temporary left)

    def test_when_the_tool_gives_no_format_nothing_is_written_or_opened(self) -> None:
        self.mode(format_fail=True)
        out = self.f.act("summary:claude", "summary-format:custom", "summary-edit-format")
        self.assertFalse((self.f.config / "summary-format.md").exists())
        self.assertEqual(out["edited"], [])
        self.assertEqual(out["summary"]["format_note"], "✗ BMeet could not run its summary tool: run the installer again")
        self.assertEqual([p.name for p in self.f.config.iterdir() if p.name.startswith(".")], [])   # (no temporary left)

    def test_edit_format_is_only_there_with_custom(self) -> None:
        for choice in ("brief", "detailed"):
            with self.subTest(choice=choice):
                out = self.f.act("summary:claude", f"summary-format:{choice}")["summary"]   # (chosen, and read back)
                self.assertEqual((self.f.get("summary-format"), out["format"]), (choice, choice))
                self.assertFalse(out["edit_format_shown"])
                p = self.f.run("--settings-act", "summary-edit-format", check=False)
                self.assertEqual((p.returncode, p.stderr), (2, "BMeet: Edit Format… is not shown\n"))
        self.assertFalse((self.f.config / "summary-format.md").exists())
        out = self.f.act("summary-format:custom", "summary-edit-format")
        self.assertTrue(out["summary"]["edit_format_shown"])
        self.assertEqual(out["edited"], [{"file": "summary-format.md", "created": True}])

    def test_your_name(self) -> None:
        out = self.f.act("summary:claude", "summary-name:  Anna Petrova  ")
        self.assertEqual(self.f.get("name"), "Anna Petrova")
        self.assertEqual(out["summary"]["name"], "Anna Petrova")
        self.assertIn("A summary then calls you by it instead of “You”.", out["texts"])
        self.assertIn("Your name:", out["texts"])
        self.f.set("name", "Иван")
        self.assertEqual(self.f.act("page:summaries")["summary"]["name"], "Иван")
        self.f.act("summary-name:")
        self.assertEqual(self.f.get("name"), "")
        self.assertEqual(self.format_calls(), [])

    def test_the_format_and_the_name_hide_with_summaries_off(self) -> None:
        out = self.f.act("summary:off")
        self.assertFalse(out["summary"]["name_shown"])
        self.assertFalse(out["summary"]["edit_format_shown"])
        for text in ("Format:", "Your name:", "Brief", "An overview, decisions, action items and open questions."):
            self.assertNotIn(text, out["texts"])
        self.f.set("summary-format", "custom")
        out = self.f.act("summary:codex")
        self.assertTrue(out["summary"]["name_shown"])
        self.assertTrue(out["summary"]["edit_format_shown"])
        for text in ("Format:", "Your name:", "Edit Format…",
                     "Your own format, in summary-format.md. Edit Format… makes it from Detailed when it is missing."):
            self.assertIn(text, out["texts"])

    def test_the_page_follows_the_format_and_the_name(self) -> None:
        out = self.f.act("summary:claude", "set:summary-format=detailed", "set:name=Bob")["summary"]
        self.assertEqual((out["format"], out["name"]), ("detailed", "Bob"))
        self.assertEqual(out["format_note"], "By topic, with time ranges, a task list and a short version for a chat.")

    def test_the_format_and_the_name_in_russian(self) -> None:
        self.f.set("summary", "claude")
        self.f.set("summary-format", "custom")
        out = self.f.json("--settings-act", "page:summaries", "--lang", "ru")
        self.assertEqual(out["summary"]["format_popup"], ["Краткий", "Подробный", "Свой"])
        for text in ("Формат:", "Ваше имя:", "Изменить формат…", "Тогда резюме называет вас так, а не «You».",
                     "Ваш собственный формат в файле summary-format.md. Если файла нет, «Изменить формат…» создаст его из подробного."):
            self.assertIn(text, out["texts"])


FAKE_SHARING = r'''#!{python}
# bmeet-notes and bmeet-slack as Settings → Sharing asks them, in a check (BMEET_NOTES, BMEET_SLACK): they
# answer from mode.json and write down each call (tool, argv, stdin) in calls.jsonl. A saved token is only
# a mark that one was given: no Keychain, no Slack and no network is ever near them.
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
tool = os.path.basename(__file__)
args = sys.argv[1:]
stdin = "" if sys.stdin.isatty() else sys.stdin.read()
open(os.path.join(here, "calls.jsonl"), "a").write(json.dumps({{"tool": tool, "argv": args, "stdin": stdin}}) + "\n")
mode = json.load(open(os.path.join(here, "mode.json")))
saved = os.path.join(here, "token-saved")
if "--set-token" in args:
    if mode.get("token_echo"):   # (a tool that repeats what it was given in its error)
        print(f"bmeet-slack: the Keychain refused {{stdin.strip()}} twice, {{stdin.strip()}}", file=sys.stderr)
        sys.exit(1)
    if mode.get("token_fail") or not stdin.strip():
        print("bmeet-slack: the token could not be saved in the Keychain", file=sys.stderr)
        sys.exit(1)
    open(saved, "w").write("yes")
    sys.exit(0)
if "--remove-token" in args:
    if os.path.exists(saved):
        os.remove(saved)
    sys.exit(0)
if "--check" in args:
    answer = dict(mode.get(tool + ("-test" if "--test" in args else ""), mode[tool]))
    if tool == "slack":
        answer["token"] = os.path.exists(saved)
        if not answer["token"]:
            answer.update(ready=False, detail="no Slack token is saved")
    print(json.dumps(answer, ensure_ascii=False))
    sys.exit(0)
sys.exit(2)
'''

NOTES_READY = {"ready": True, "folder": "/x", "detail": "The notes folder is ready."}
SLACK_READY = {"ready": True, "token": True, "workspace": None, "me": "U0123ABCDEF", "detail": "Ready"}


class Sharing(Base):
    """Settings → Sharing, worked as clicks do: the files it writes, what it shows of bmeet-notes and
    bmeet-slack (stand-ins), where a Slack token goes (the tool's standard input, and nowhere else),
    and what it never does: start the Slack tool while sending to Slack is off, write a file of the
    user's that is there."""

    TOKEN = "xoxb-1111-2222-SECRETsecret"

    def setUp(self) -> None:
        super().setUp()
        self.stand = Path(tempfile.mkdtemp(prefix="bm-"))   # (outside the settings folders: what a token could leak into)
        self.addCleanup(shutil.rmtree, self.stand, True)
        for name in ("notes", "slack"):
            tool = self.stand / name
            tool.write_text(FAKE_SHARING.format(python=sys.executable))
            tool.chmod(0o755)
            self.f.env["BMEET_" + name.upper()] = str(tool)
        self.mode()
        self.folder = self.f.root / "Notes"
        self.folder.mkdir()

    def mode(self, **tools) -> None:
        state = {"notes": NOTES_READY, "slack": SLACK_READY,
                 "slack-test": dict(SLACK_READY, workspace="Acme", detail="The connection works: a test message went to U0123ABCDEF")}
        state.update(tools)
        (self.stand / "mode.json").write_text(json.dumps(state))

    def calls(self, tool: str | None = None) -> list[dict]:
        try:
            lines = [json.loads(x) for x in (self.stand / "calls.jsonl").read_text().splitlines()]
        except OSError:
            return []
        return [c for c in lines if tool is None or c["tool"] == tool]

    def sharing(self, *acts: str) -> dict:
        return self.f.act("page:sharing", *acts)["sharing"]

    def test_the_page_sits_between_summaries_and_about(self) -> None:
        out = self.f.act("page:sharing")
        self.assertEqual((out["page"], out["title"]), ("sharing", "Sharing"))
        self.assertEqual(out["toolbar"][-3:], ["Summaries", "Sharing", "About"])
        for text in ("Notes folder:", "Save each follow-up there by itself", "Include the transcript", "Keep a tasks note",
                     "Send follow-ups to Slack", "Bot token:", "Your member ID:", "Send each follow-up to me by itself",
                     "Edit People…", "Test Connection", "How to set up Slack"):
            self.assertIn(text, out["texts"])

    def test_with_no_files_notes_are_off_and_slack_is_off_and_no_tool_runs(self) -> None:
        out = self.sharing()
        self.assertEqual(out["folder"], "No folder is chosen: notes are off.")
        self.assertEqual((out["notes_auto"], out["notes_transcript"], out["notes_tasks"]), (True, True, True))   # (the tools' defaults)
        self.assertFalse(out["notes_switches"])
        self.assertFalse(out["slack"])
        self.assertFalse(out["slack_controls"])
        self.assertEqual(out["slack_status"], "Off: BMeet sends nothing to Slack.")
        self.assertEqual(self.calls(), [])
        self.assertEqual(list(self.f.config.iterdir()), [])   # (opening the page writes nothing)

    def test_choosing_and_clearing_the_folder(self) -> None:
        out = self.sharing(f"notes-folder:{self.folder}")
        self.assertEqual(self.f.get("notes-folder"), str(self.folder))
        self.assertEqual(out["notes_status"], "✓ The notes folder is ready.")
        self.assertTrue(out["notes_switches"])
        self.assertEqual(self.calls("notes")[-1]["argv"], ["--check", "--json", "--localized"])
        self.assertEqual(self.f.get("notes-auto"), None)   # (choosing a folder changes no switch)
        out = self.sharing("notes-clear")
        self.assertEqual(self.f.get("notes-folder"), "")   # (empty: notes are off, as bmeet-notes reads it)
        self.assertEqual(out["folder"], "No folder is chosen: notes are off.")
        self.assertFalse(out["notes_switches"])

    def test_the_three_switches_write_their_files_only_with_a_folder(self) -> None:
        self.sharing("notes-auto", "notes-transcript", "notes-tasks")
        self.assertEqual([self.f.get(n) for n in ("notes-auto", "notes-transcript", "notes-tasks")], [None, None, None])
        self.f.set("notes-folder", str(self.folder))
        out = self.sharing("notes-auto", "notes-transcript", "notes-tasks")
        self.assertEqual([self.f.get(n) for n in ("notes-auto", "notes-transcript", "notes-tasks")], ["off", "off", "off"])
        self.assertEqual((out["notes_auto"], out["notes_transcript"], out["notes_tasks"]), (False, False, False))
        self.sharing("notes-transcript")
        self.assertEqual(self.f.get("notes-transcript"), "on")

    def test_the_switches_show_their_files_as_bmeet_notes_reads_them(self) -> None:
        self.f.set("notes-folder", "~/Notes")
        self.f.set("notes-auto", "OFF")
        self.f.set("notes-transcript", "")     # (empty: the default, on)
        self.f.set("notes-tasks", "maybe")     # (only "on" is on)
        out = self.sharing()
        self.assertEqual(out["folder"], "~/Notes")
        self.assertEqual((out["notes_auto"], out["notes_transcript"], out["notes_tasks"]), (False, True, False))
        self.assertEqual((self.f.get("notes-auto"), self.f.get("notes-tasks")), ("OFF", "maybe"))   # (never rewritten)

    def test_a_long_notes_folder_is_one_line_and_the_page_keeps_its_height(self) -> None:
        # (an Obsidian vault in iCloud Drive: cut in the middle on the page, the whole path in its tooltip)
        long = (self.f.root / "Library" / "Mobile Documents" / "iCloud~md~obsidian" / "Documents"
                / "Рабочие заметки по проектам" / "Встречи и созвоны")
        long.mkdir(parents=True)
        self.assertGreater(len(str(long)), 100)
        short = self.f.act("page:sharing", f"notes-folder:{self.folder}")
        out = self.f.act("page:sharing", f"notes-folder:{long}")
        self.assertEqual(out["page_height"], short["page_height"])
        self.assertEqual((out["sharing"]["folder"], out["sharing"]["folder_tooltip"]), (str(long), str(long)))
        self.assertEqual(self.f.get("notes-folder"), str(long))
        self.assertEqual(short["sharing"]["folder_tooltip"], str(self.folder))
        self.assertEqual(self.sharing("notes-clear")["folder_tooltip"], "")   # (no folder, no tooltip)
        # (under HOME the page shortens the path with ~; the tooltip is the value as written)
        home = self.f.root / "home"
        vault = home / "Library" / "Mobile Documents" / "iCloud~md~obsidian" / "Documents" / "Встречи и созвоны"
        vault.mkdir(parents=True)
        self.f.env.update(HOME=str(home), CFFIXED_USER_HOME=str(home))   # (the second is the one AppKit reads)
        out = self.f.act("page:sharing", f"notes-folder:{vault}")
        self.assertEqual(self.f.get("notes-folder"), str(vault))
        self.assertEqual(out["sharing"]["folder_tooltip"], str(vault))
        self.assertEqual(out["sharing"]["folder"], "~/" + str(vault.relative_to(home)))
        self.assertEqual(out["page_height"], short["page_height"])

    def test_a_notes_folder_with_windows_line_ends_is_read_as_bmeet_notes_reads_it(self) -> None:
        (self.f.config / "notes-folder").write_bytes(f"{self.folder}\r\n".encode())
        (self.f.config / "notes-tasks").write_bytes(b"\noff\n")   # (an empty first line: the default, on)
        out = self.sharing()
        self.assertEqual(out["folder"], str(self.folder))
        self.assertTrue(out["notes_switches"])
        self.assertTrue(out["notes_tasks"])
        self.assertEqual(self.calls("notes")[-1]["argv"], ["--check", "--json", "--localized"])
        self.assertEqual(out["notes_status"], "✓ The notes folder is ready.")
        self.assertEqual((self.f.config / "notes-folder").read_bytes(), f"{self.folder}\r\n".encode())   # (left as it is)

    def test_slack_is_on_exactly_when_bmeet_slack_reads_it_so(self) -> None:
        # (its first line, whatever ends it: "on" with Windows line ends is on, an empty first line is off)
        (self.f.config / "slack-me").write_bytes(b"U0123ABCDEF\r\n")
        for content, on in ((b"on\r\n", True), (b"\non\n", False), (b"ON\r", True)):
            with self.subTest(content=content):
                (self.f.config / "slack").write_bytes(content)
                asked = len(self.calls("slack"))
                out = self.sharing()
                self.assertEqual((out["slack"], out["slack_controls"]), (on, on))
                self.assertEqual(len(self.calls("slack")) > asked, on)   # (the tool is started only while it is on)
                self.assertEqual(out["me"], "U0123ABCDEF")
                self.assertEqual((self.f.config / "slack").read_bytes(), content)

    def test_what_the_notes_tool_says(self) -> None:
        self.f.set("notes-folder", str(self.folder))
        self.mode(notes={"ready": False, "folder": str(self.folder), "detail": "BMeet cannot write to the notes folder"})
        self.assertEqual(self.sharing()["notes_status"], "✗ BMeet cannot write to the notes folder")
        self.f.env["BMEET_NOTES"] = str(self.stand / "missing")
        self.assertEqual(self.sharing()["notes_status"], "✗ BMeet could not run its notes tool: run the installer again")

    def test_with_slack_off_its_controls_do_nothing_and_its_tool_never_starts(self) -> None:
        out = self.sharing(f"slack-token:{self.TOKEN}", f"slack-token-return:{self.TOKEN}", "slack-remove", "slack-me:U0123ABCDEF",
                           "slack-auto", "slack-people", "slack-test")
        self.assertEqual(self.calls("slack"), [])
        self.assertEqual(list(self.f.config.iterdir()), [])
        self.assertTrue(out["token_empty"])
        self.f.set("slack", "maybe")   # (only "on" is on, as bmeet-slack reads it)
        self.assertFalse(self.sharing()["slack"])
        self.assertEqual(self.calls("slack"), [])

    def last_token_act(self, act: str, slack: str) -> dict:
        """The check's output when `act` with the token is its last act: it says whether the field is
        empty, and never what is in it (not in `sharing`, not in the page's texts, not on stderr)."""
        self.f.set("slack", slack)
        p = self.f.run("--settings-act", "page:sharing", f"{act}:{self.TOKEN}")
        self.assertNotIn(self.TOKEN, p.stdout + p.stderr)
        out = json.loads(p.stdout)
        self.assertNotIn("token_field", out["sharing"])
        self.assertNotIn(self.TOKEN, out["texts"])
        return out["sharing"]

    def test_the_check_never_shows_the_token_when_save_is_its_last_act(self) -> None:
        # (with Slack off, Save cannot be clicked: the field keeps what the act put in it, unsaid)
        self.assertFalse(self.last_token_act("slack-token", "off")["token_empty"])
        self.assertEqual(self.calls("slack"), [])
        self.assertTrue(self.last_token_act("slack-token", "on")["token_empty"])

    def test_the_check_never_shows_the_token_when_return_is_its_last_act(self) -> None:
        self.assertTrue(self.last_token_act("slack-token-return", "off")["token_empty"])
        self.assertEqual(self.calls("slack"), [])
        self.assertTrue(self.last_token_act("slack-token-return", "on")["token_empty"])

    def test_the_switch_writes_its_file_and_asks_the_tool(self) -> None:
        out = self.sharing("slack")
        self.assertEqual(self.f.get("slack"), "on")
        self.assertTrue(out["slack_controls"])
        self.assertEqual(self.calls("slack")[-1]["argv"], ["--check", "--json", "--localized"])
        self.assertEqual(out["slack_status"], "✗ no Slack token is saved")
        self.assertEqual(out["token_placeholder"], "Paste the bot token")
        self.assertFalse(self.sharing("slack")["slack"])
        self.assertEqual(self.f.get("slack"), "off")

    def test_the_token_goes_to_the_tool_on_its_standard_input_and_nowhere_else(self) -> None:
        self.f.set("slack", "on")
        for act in ("slack-token", "slack-token-return"):
            with self.subTest(act=act):
                p = self.f.run("--settings-act", "page:sharing", f"{act}:  {self.TOKEN}\n")
                out = json.loads(p.stdout)["sharing"]
                saves = [c for c in self.calls("slack") if "--set-token" in c["argv"]]
                self.assertEqual(saves[-1], {"tool": "slack", "argv": ["--set-token", "--localized"], "stdin": self.TOKEN + "\n"})
                self.assertTrue(out["token_empty"])                   # (the field is emptied at once)
                self.assertEqual(out["token_placeholder"], "Token saved")
                self.assertEqual(out["slack_status"], "✓ Ready")
                self.assertNotIn(self.TOKEN, p.stdout + p.stderr)
        self.assertFalse(any(self.TOKEN in " ".join(c["argv"]) for c in self.calls()))
        for path in [*self.f.root.rglob("*"), *self.stand.rglob("*")]:
            if path.is_file() and path.name != "calls.jsonl":   # (the stand-in's own record of its stdin)
                self.assertNotIn(self.TOKEN.encode(), path.read_bytes(), path)

    def test_a_token_that_cannot_be_saved_says_why(self) -> None:
        self.f.set("slack", "on")
        self.mode(token_fail=True)
        out = self.sharing(f"slack-token:{self.TOKEN}")
        self.assertEqual(out["test"], "✗ the token could not be saved in the Keychain")
        self.assertTrue(out["token_empty"])
        self.assertTrue(self.sharing("slack-token:   ")["token_empty"])   # (an empty one is not sent)
        self.assertEqual(len([c for c in self.calls("slack") if "--set-token" in c["argv"]]), 1)

    def test_a_failed_save_never_shows_what_was_typed(self) -> None:
        # (the tool's error repeats its standard input: what was submitted is taken out, the rest stays)
        self.f.set("slack", "on")
        self.mode(token_echo=True)
        p = self.f.run("--settings-act", "page:sharing", f"slack-token:{self.TOKEN}")
        self.assertNotIn(self.TOKEN, p.stdout + p.stderr)
        self.assertEqual(json.loads(p.stdout)["sharing"]["test"], "✗ the Keychain refused … twice, …")
        short = self.sharing("slack-token:abc1234")   # (fewer than 8 characters: no token, the message stays whole)
        self.assertEqual(short["test"], "✗ the Keychain refused abc1234 twice, abc1234")

    def test_remove_takes_the_token_away(self) -> None:
        self.f.set("slack", "on")
        self.sharing(f"slack-token:{self.TOKEN}")
        out = self.sharing("slack-remove")
        self.assertIn(["--remove-token", "--localized"], [c["argv"] for c in self.calls("slack")])
        self.assertEqual(out["slack_status"], "✗ no Slack token is saved")
        self.assertEqual(out["token_placeholder"], "Paste the bot token")

    def test_the_member_id_and_the_automatic_send_write_their_files(self) -> None:
        out = self.sharing("slack", "slack-me:  U0123ABCDEF ", "slack-auto")
        self.assertEqual((self.f.get("slack-me"), self.f.get("slack-auto")), ("U0123ABCDEF", "on"))
        self.assertEqual((out["me"], out["slack_auto"]), ("U0123ABCDEF", True))
        self.assertIn("It goes to your own direct message only, never to a channel or anyone else.",
                      self.f.act("page:sharing")["texts"])
        self.assertFalse(self.sharing("slack-auto")["slack_auto"])
        self.assertEqual(self.f.get("slack-auto"), "off")

    def test_edit_people_makes_the_file_only_when_it_is_missing(self) -> None:
        self.f.set("slack", "on")
        people = self.f.config / "slack-people"
        out = self.f.act("page:sharing", "slack-people")
        self.assertEqual(out["edited"], [{"file": "slack-people", "created": True}])
        lines = people.read_text().splitlines()
        self.assertEqual(len(lines), 2)
        for line in lines:   # (examples, so nobody is mentioned yet; each one works once its # is taken away)
            self.assertTrue(line.startswith("#"), line)
            m = re.fullmatch(r"([^=]*?)\s*=\s*(\S+)", line[1:].strip())   # (bmeet-slack's `Name = MEMBERID`)
            if m is None:
                self.fail(f"not Name = MEMBERID: {line}")
            self.assertTrue(m[1], line)
            self.assertRegex(m[2], r"^[UW][A-Z0-9]{6,20}$")
        for mine in ("Anna = U0123ANNA01\n", ""):
            people.write_text(mine)
            out = self.f.act("page:sharing", "slack-people")
            self.assertEqual(out["edited"], [{"file": "slack-people", "created": False}])
            self.assertEqual(people.read_text(), mine)
        people.unlink()
        people.symlink_to(self.f.root / "nowhere")   # (a link that leads nowhere is not replaced either)
        self.assertEqual(self.f.act("page:sharing", "slack-people")["edited"], [{"file": "slack-people", "created": False}])
        self.assertTrue(people.is_symlink())
        self.assertFalse((self.f.root / "nowhere").exists())
        self.assertEqual([p.name for p in self.f.config.iterdir() if p.name.startswith(".")], [])

    def test_the_test_button_and_the_guide(self) -> None:
        self.f.set("slack", "on")
        self.sharing(f"slack-token:{self.TOKEN}")
        out = self.f.act("page:sharing", "slack-guide", "slack-test")
        self.assertEqual(self.calls("slack")[-1]["argv"], ["--check", "--test", "--json", "--localized"])
        self.assertEqual(out["sharing"]["test"], "✓ The connection works: a test message went to U0123ABCDEF")
        self.assertEqual(out["summary"]["opened"], ["https://github.com/baakhoff/bmeet/blob/main/docs/slack.md"])
        self.mode(**{"slack-test": dict(SLACK_READY, ready=False, detail="Slack refused the token (invalid_auth)")})
        self.assertEqual(self.sharing("slack-test")["test"], "✗ Slack refused the token (invalid_auth)")

    def test_the_page_follows_the_files_while_it_is_open(self) -> None:
        out = self.sharing(f"set:notes-folder={self.folder}", "set:notes-tasks=off", "set:slack=on", "set:slack-me=U0123ABCDEF")
        self.assertEqual(out["folder"], str(self.folder))
        self.assertTrue(out["notes_switches"])
        self.assertFalse(out["notes_tasks"])
        self.assertTrue(out["slack"])
        self.assertEqual(out["me"], "U0123ABCDEF")
        self.assertTrue(self.calls("slack"))

    def test_russian(self) -> None:
        out = self.f.act("page:sharing", "--lang", "ru")
        self.assertEqual(out["title"], "Выгрузка")
        for text in ("Папка заметок:", "Отправлять резюме в Slack", "Токен бота:"):
            self.assertIn(text, out["texts"])
        self.assertEqual(out["sharing"]["folder"], "Папка не выбрана: заметки выключены.")


class Languages(Base):
    def test_at_least_one_stays_on(self) -> None:
        self.f.set("languages", "en")
        self.f.set("language", "en")
        self.f.act("language:en")
        self.assertEqual(self.f.get("languages"), "en")
        self.assertEqual(self.f.get("language"), "en")

    def test_the_dictation_language_follows_when_it_is_turned_off(self) -> None:
        self.f.set("languages", "ru en")
        self.f.set("language", "ru")
        self.f.act("language:ru")
        self.assertEqual(self.f.get("languages"), "en")
        self.assertEqual(self.f.get("language"), "en")

    def test_the_dictation_language_is_always_one_that_is_on(self) -> None:
        # a language file naming one that is off (by hand, or `bmeet-ctl lang de`): BMeet dictates
        # in the first one that is on, as bmeet-ctl status says, and so with no file at all
        self.f.set("languages", "ru en")
        self.f.set("language", "de")
        self.assertEqual(self.f.act("page:languages")["dictation_language"], "ru")
        (self.f.config / "language").unlink()
        self.assertEqual(self.f.act("page:languages")["dictation_language"], "ru")
        self.f.set("language", "EN")
        self.assertEqual(self.f.act("page:languages")["dictation_language"], "en")

    def test_one_turned_on_goes_last_and_can_be_chosen(self) -> None:
        self.f.set("languages", "en ru")
        self.f.set("language", "ru")
        out = self.f.act("search:germ", "language:de", "dictation-language:de")
        self.assertEqual(out["rows"], ["de"])
        self.assertEqual(self.f.get("languages"), "en ru de")
        self.assertEqual(self.f.get("language"), "de")
        self.assertEqual(self.f.act("page:languages")["rows"][:3], ["en", "ru", "de"])   # (the ones on first)

    NOTE = "Automatic: BMeet listens to the first seconds of each dictation and picks one of the languages that are on."

    def test_automatic_is_offered_first_with_two_languages_and_not_with_one(self) -> None:
        self.f.set("languages", "en ru")
        self.f.set("language", "auto")
        out = self.f.act("page:languages")
        self.assertEqual(out["dictation_language"], "auto")
        self.assertEqual(out["texts"][out["texts"].index("Automatic") + 1:][:2], ["English", "Russian"])   # (first, in the pop-up)
        self.assertIn(self.NOTE, out["texts"])
        ru = self.f.json("--settings-act", "page:languages", "--lang", "ru")
        self.assertIn("Автоматически", ru["texts"])
        self.assertIn("Автоматически: BMeet слушает первые секунды каждой диктовки и выбирает один из включенных языков.", ru["texts"])
        # one language on: no Automatic, no note, and a stored "auto" reads as that language
        self.f.set("languages", "ru")
        out = self.f.act("page:languages")
        self.assertEqual(out["dictation_language"], "ru")
        self.assertNotIn("Automatic", out["dictation_popup"])   # (the meeting language's pop-up has its own)
        self.assertNotIn(self.NOTE, out["texts"])

    def test_choosing_automatic_writes_auto(self) -> None:
        self.f.set("languages", "en ru")
        self.f.set("language", "ru")
        self.f.act("dictation-language:auto")
        self.assertEqual(self.f.get("language"), "auto")
        self.assertEqual(self.f.run("--settings-act", "dictation-language:auto", check=False).returncode, 0)
        self.f.set("languages", "en")
        self.assertEqual(self.f.run("--settings-act", "dictation-language:auto", check=False).returncode, 2)   # (not offered with one)

    def test_automatic_stays_while_two_languages_are_on(self) -> None:
        self.f.set("languages", "en ru de")
        self.f.set("language", "auto")
        self.f.act("language:de")
        self.assertEqual((self.f.get("languages"), self.f.get("language")), ("en ru", "auto"))
        self.f.act("language:ru")
        self.assertEqual((self.f.get("languages"), self.f.get("language")), ("en", "en"))   # (one is left: that one)

    def test_the_list_is_whispers_with_names_in_the_interface_language(self) -> None:
        self.f.set("languages", "en ru")
        out = self.f.act("page:languages")
        self.assertEqual(out["rows"][:2], ["en", "ru"])
        ru = self.f.json("--settings-act", "page:languages", "--lang", "ru")
        self.assertIn("Английский", ru["texts"])
        self.assertIn("язык диктовки", self.f.json("--settings-act", "page:languages", "--lang", "ru")["texts"])
        self.assertIn("Afrikaans", self.f.act("search:afr")["texts"])
        self.assertEqual(self.f.act("search:haw")["rows"], ["haw"])
        # a language that is not Whisper's cannot be found
        self.assertEqual(self.f.run("--settings-act", "language:xx", check=False).returncode, 2)


class MeetingLanguage(Base):
    """Settings → Languages: the language of a meeting's transcript (meeting-language, which
    npu-transcribe reads at each meeting pass), beside the dictation language and apart from it."""

    NOTE = ("Automatic listens to several parts of the recording and picks one language for the whole meeting. "
            "Choose a language when BMeet picks the wrong one.")

    def test_automatic_first_then_the_languages_that_are_on(self) -> None:
        for on, names in (("en", ["Automatic", "English"]), ("ru en", ["Automatic", "Russian", "English"]),
                          ("de en ru", ["Automatic", "German", "English", "Russian"])):
            with self.subTest(on=on):
                self.f.set("languages", on)
                out = self.f.act("page:languages")
                self.assertEqual(out["meeting_language"], {"chosen": "auto", "popup": names})
                self.assertIn(self.NOTE, out["texts"])
                self.assertIn("Meeting language:", out["texts"])
        self.assertNotIn("meeting-language", self.f.act("page:languages")["files"])   # (shown, never written)

    def test_each_choice_writes_its_word_and_nothing_else(self) -> None:
        self.f.set("languages", "en ru")
        self.f.set("language", "ru")
        for choice in ("ru", "en", "auto"):
            with self.subTest(choice=choice):
                out = self.f.act(f"meeting-language:{choice}")
                self.assertEqual(self.f.get("meeting-language"), choice)
                self.assertEqual(out["meeting_language"]["chosen"], choice)
                self.assertEqual((self.f.get("languages"), self.f.get("language")), ("en ru", "ru"))   # (dictation's own)
        self.assertEqual(self.f.run("--settings-act", "meeting-language:de", check=False).returncode, 2)   # (not offered)

    def test_auto_missing_empty_unreadable_and_garbage_show_automatic_and_stay(self) -> None:
        self.f.set("languages", "en ru")
        path = self.f.config / "meeting-language"
        for name, content in (("auto", b"auto\n"), ("empty", b""), ("blank", b"  \n"), ("garbage", b"klingon please\n"),
                              ("not UTF-8", b"\xff\xfe\xfa\n"), ("missing", None)):
            with self.subTest(file=name):
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(content)
                out = self.f.act("page:languages", "language:de", "language:de")   # (and a language on and off again)
                self.assertEqual(out["meeting_language"]["chosen"], "auto")
                if content is None:
                    self.assertFalse(path.exists())
                else:
                    self.assertEqual(path.read_bytes(), content)

    def test_a_code_that_is_off_is_shown_chosen_and_kept(self) -> None:
        self.f.set("languages", "en ru")
        self.f.set("meeting-language", "De")                     # (written by hand; the engine takes it in small letters)
        out = self.f.act("page:languages")
        self.assertEqual(out["meeting_language"], {"chosen": "de", "popup": ["Automatic", "English", "Russian", "German"]})
        self.assertEqual(self.f.get("meeting-language"), "De")
        ru = self.f.json("--settings-act", "page:languages", "--lang", "ru")["meeting_language"]
        self.assertEqual(ru["popup"], ["Автоматически", "Английский", "Русский", "Немецкий"])
        # its language turned on and off again: still the meeting's, and the file is not touched
        out = self.f.act("language:de", "language:de")
        self.assertEqual(self.f.get("languages"), "en ru")
        self.assertEqual(self.f.get("meeting-language"), "De")
        self.assertEqual(out["meeting_language"]["chosen"], "de")

    def test_turning_the_chosen_language_off_keeps_the_file(self) -> None:
        self.f.set("languages", "en ru")
        self.f.act("meeting-language:ru")
        out = self.f.act("language:ru")
        self.assertEqual(self.f.get("languages"), "en")
        self.assertEqual(self.f.get("meeting-language"), "ru")
        self.assertEqual(out["meeting_language"], {"chosen": "ru", "popup": ["Automatic", "English", "Russian"]})

    def test_the_row_follows_the_file_while_the_page_is_open(self) -> None:
        self.f.set("languages", "en ru")
        out = self.f.act("page:languages", "set:meeting-language=ru")
        self.assertEqual(out["meeting_language"]["chosen"], "ru")
        out = self.f.act("page:languages", "set:meeting-language=auto")
        self.assertEqual(out["meeting_language"]["chosen"], "auto")

    def test_in_russian(self) -> None:
        self.f.set("languages", "en ru")
        texts = self.f.json("--settings-act", "page:languages", "--lang", "ru")["texts"]
        self.assertIn("Язык встречи:", texts)
        self.assertIn("«Автоматически»: BMeet слушает несколько частей записи и выбирает один язык для всей встречи. "
                      "Выберите язык, если BMeet ошибается.", texts)


class Shortcuts(Base):
    def test_a_recorded_shortcut_is_read_back_the_same(self) -> None:
        out = self.f.act("shortcut:dictate=ctrl+option+j", "shortcut:meeting=cmd+shift+f5")
        self.assertEqual(out["message"], "")
        text = (self.f.config / "hotkeys").read_text()
        self.assertIn("dictate = ctrl+option+j\n", text)
        self.assertIn("meeting = cmd+shift+f5\n", text)
        self.assertNotIn("dictate-clipboard", text)   # (only what differs from the defaults)
        menu = self.f.menu("--lang", "en")
        self.assertEqual(menu["shortcuts"]["dictate"], "⌃⌥J")
        self.assertEqual(menu["shortcuts"]["meeting"], "⇧⌘F5")
        self.assertEqual(next(i for i in menu["menu"] if i["title"] == "Dictate")["key"], "⌃⌥J")
        self.assertEqual(next(i for i in menu["menu"] if i["title"] == "Start Meeting")["key"], "⇧⌘F5")

    def test_delete_turns_one_off_and_esc_keeps_it(self) -> None:
        self.f.act("shortcut:language=esc")
        self.assertFalse((self.f.config / "hotkeys").exists())
        self.f.act("shortcut:language=delete")
        self.assertIn("language = none", (self.f.config / "hotkeys").read_text())
        menu = self.f.menu("--lang", "en")
        self.assertNotIn("language", menu["shortcuts"])
        languages = next(i for i in menu["menu"] if i["title"] == "Dictation Language")
        self.assertEqual(languages["submenu"][-1]["key"], "")   # (Next Language, without its shortcut)

    def test_the_menu_offers_automatic_first_and_says_so(self) -> None:
        def languages(menu: dict) -> list[dict]:
            return next(i for i in menu["menu"] if i["title"] == "Dictation Language")["submenu"]
        self.f.set("languages", "en ru")
        menu = self.f.menu("--lang", "en")
        self.assertEqual([i["title"] for i in languages(menu)][:3], ["Automatic", "English (en)", "Russian (ru)"])
        self.f.set("language", "auto")
        self.assertEqual(self.f.menu("--lang", "en")["menu"][1]["title"], "AUTO · on the Neural Engine")
        self.assertEqual(self.f.menu("--lang", "ru")["menu"][1]["title"].split(" ")[0], "АВТО")
        self.assertEqual(self.f.menu("--lang", "en")["menu"][1]["title"].split(" ")[0], "AUTO")
        self.f.set("languages", "en")   # (with one language on, no Automatic: "auto" reads as English)
        menu = self.f.menu("--lang", "en")
        self.assertEqual([i["title"] for i in languages(menu)][0], "English (en)")
        self.assertEqual(menu["menu"][1]["title"], "EN · on the Neural Engine")

    def test_keys_that_cannot_be_a_shortcut(self) -> None:
        out = self.f.act("shortcut:dictate=h")
        self.assertTrue(out["recording"])            # (still waiting for keys)
        self.assertIn("⌃, ⌥ or ⌘", out["message"])
        self.assertFalse((self.f.config / "hotkeys").exists())
        out = self.f.act("shortcut:dictate=ctrl+option+m")   # (the meeting's)
        self.assertIn("already the shortcut", out["message"])
        self.assertFalse((self.f.config / "hotkeys").exists())
        self.f.act("shortcut:dictate=f6")            # (an F key alone is fine)
        self.assertIn("dictate = f6", (self.f.config / "hotkeys").read_text())

    def test_a_feature_that_is_off_keeps_its_shortcuts_greyed(self) -> None:
        self.f.set("dictation", "off")
        out = self.f.act("shortcut:dictate=ctrl+option+j")
        self.assertFalse((self.f.config / "hotkeys").exists())
        self.assertEqual(out["texts"].count("Off on the Features page"), 3)

    def test_restore_defaults(self) -> None:
        (self.f.config / "hotkeys").write_text("dictate = ctrl+alt+k\n# a note\nmeeting = none\n")
        menu = self.f.menu("--lang", "en")   # (a file written by hand: alt, comments)
        self.assertEqual(menu["shortcuts"]["dictate"], "⌃⌥K")
        self.assertNotIn("meeting", menu["shortcuts"])
        self.f.act("restore-shortcuts")
        self.assertEqual(self.f.menu("--lang", "en")["shortcuts"]["dictate"], "⌃⌥H")
        self.assertFalse(any("=" in line for line in (self.f.config / "hotkeys").read_text().splitlines()
                             if not line.startswith("#")))


class Registration(Base):
    def test_shortcuts_are_registered_again_at_once(self) -> None:
        (self.f.config / "hotkeys").write_text("".join(f"{a} = {c}\n" for a, c in RARE.items()))
        p = self.f.run("--hotkey-check", check=False)
        steps = {s["step"]: s for s in map(json.loads, p.stdout.splitlines())}
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual({k: v["registered"] for k, v in steps.items()},
                         {"start": 5, "dictation off": 2, "meetings off": 1, "dictation on": 4, "meetings on": 5,
                          "dictate changed": 5, "paused": 0, "resumed": 5, "end": 0})
        self.assertEqual(set(steps["dictation off"]["shortcuts"]), {"meeting", "meeting-in-person"})
        self.assertEqual(steps["dictate changed"]["shortcuts"]["dictate"], "⌃⌥⇧⌘F20")
        self.assertEqual(steps["start"]["shortcuts"]["dictate"], "⌃⌥⇧⌘F13")

    def test_it_never_registers_shortcuts_people_use(self) -> None:
        p = self.f.run("--hotkey-check", check=False)   # (the defaults: ⌃⌥H, the running BMeet's)
        self.assertEqual(p.returncode, 2)
        self.assertEqual(p.stdout, "")


# A speech engine that hears nothing and writes down every command it is sent (a line each): a
# stop ends the dictation with no text (so nothing is pasted), a cancel ends it too.
TALK_ENGINE = """#!{python} -I
import json, sys
log = open({log!r}, "a", buffering=1)
if "--dictate" in sys.argv:
    log.write("engine started\\n")
    try:
        for line in sys.stdin:
            command = next(iter(json.loads(line)))
            log.write(command + "\\n")
            if command in ("stop", "cancel"):
                print(json.dumps({{"done": True, "text": ""}} if command == "stop" else {{"cancelled": True}}), flush=True)
    except BrokenPipeError:   # (the check has ended: its stdout is gone)
        pass
    log.write("engine ended\\n")
"""


class PushToTalk(Base):
    """Holding a dictation shortcut, worked without keys: BMeet --talk-check presses and releases
    the handlers of the shortcuts on a clock the test sets, with the microphone question answered
    by the test. The key press itself (Carbon's release event) and the paste are the owner's to try."""

    # (any tap is shorter than a hold, whatever HOLD is: 0.1 s against 1 s, HOLD being about 0.35)
    TAP, HELD = "0.1", "1"

    def setUp(self) -> None:
        super().setUp()
        self.log = self.f.root / "engine.log"
        python = self.f.root / "python"
        python.write_text(TALK_ENGINE.format(python=sys.executable, log=str(self.log)))
        python.chmod(0o755)
        self.f.env["BMEET_PYTHON"] = str(python)

    def talk(self, *events: str) -> list[dict]:
        p = self.f.run("--talk-check", *events)
        lines = [json.loads(line) for line in p.stdout.splitlines()]
        self.engine_seen = any(line["engine"] for line in lines)
        return lines

    def commands(self) -> list[str]:
        """What the engine was sent, once it has ended (the check ends it: its stdin closes)."""
        deadline = time.monotonic() + (8 if self.engine_seen else 0)
        while True:
            lines = self.log.read_text().splitlines() if self.log.exists() else []
            if lines and lines[-1] == "engine ended" or time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        return [l for l in lines if not l.startswith("engine")]

    engine_seen = False

    def phases(self, *events: str) -> list[str]:
        return [line["phase"] for line in self.talk(*events)]

    def test_a_tap_starts_and_the_next_press_stops(self) -> None:
        lines = self.talk("at:0", "press:dictate", "mic:yes", f"at:{self.TAP}", "release:dictate",
                          "at:5", "press:dictate", "at:5.1", "release:dictate", "settle")
        self.assertEqual([l["phase"] for l in lines], ["starting", "recording", "recording", "transcribing",
                                                       "transcribing", "idle"])
        self.assertEqual(self.commands(), ["start", "stop"])

    def test_a_hold_records_until_it_is_let_go(self) -> None:
        self.assertEqual(self.phases("at:0", "press:dictate", "mic:yes", f"at:{self.HELD}", "release:dictate", "settle"),
                         ["starting", "recording", "transcribing", "idle"])
        self.assertEqual(self.commands(), ["start", "stop"])

    def test_key_repeats_do_nothing(self) -> None:
        # (the key stays down: a press that arrives again is a repeat, however often)
        lines = self.talk("at:0", "press:dictate", "mic:yes", "at:0.5", "press:dictate", "at:0.9", "press:dictate",
                          "at:1.5", "press:dictate", f"at:2", "release:dictate")
        self.assertEqual([l["phase"] for l in lines], ["starting", "recording", "recording", "recording", "recording",
                                                       "transcribing"])
        self.assertEqual(self.commands().count("start"), 1)
        self.assertEqual(self.commands().count("stop"), 1)

    def test_a_repeat_before_the_microphone_answers_does_not_start_again(self) -> None:
        lines = self.talk("at:0", "press:dictate", "at:0.2", "press:dictate", "mic:yes")
        self.assertEqual([l["phase"] for l in lines], ["starting", "starting", "recording"])
        self.assertEqual(lines[-1]["asked"], 1)

    def test_a_hold_let_go_before_the_microphone_answers_starts_nothing(self) -> None:
        lines = self.talk("at:0", "press:dictate", f"at:{self.HELD}", "release:dictate", "mic:yes", "settle")
        self.assertEqual([l["phase"] for l in lines], ["starting", "idle", "idle", "idle"])
        self.assertEqual(self.commands(), [])
        self.assertFalse(lines[-1]["engine"])   # (no engine was even started: nobody holds the key)

    def test_a_tap_before_the_microphone_answers_still_starts(self) -> None:
        lines = self.talk("at:0", "press:dictate", f"at:{self.TAP}", "release:dictate", "mic:yes")
        self.assertEqual([l["phase"] for l in lines], ["starting", "starting", "recording"])

    def test_a_second_press_before_the_microphone_answers_ends_the_start(self) -> None:
        lines = self.talk("at:0", "press:dictate", f"at:{self.TAP}", "release:dictate", "at:3", "press:dictate", "mic:yes")
        self.assertEqual([l["phase"] for l in lines], ["starting", "starting", "idle", "idle"])
        self.assertEqual(self.commands(), [])

    def test_the_microphone_denied_ends_the_hold(self) -> None:
        lines = self.talk("at:0", "press:dictate", "mic:no", f"at:{self.HELD}", "release:dictate")
        self.assertEqual([l["phase"] for l in lines], ["starting", "idle", "idle"])
        self.assertEqual(self.commands(), [])

    def test_with_the_switch_off_a_release_does_nothing(self) -> None:
        lines = self.talk("switch:off", "at:0", "press:dictate", "mic:yes", f"at:{self.HELD}", "release:dictate")
        self.assertEqual(lines[-1]["phase"], "recording")   # (as before: it runs until the next press)
        self.assertEqual(self.commands(), ["start", "cancel"])   # (the check's own end; no stop)

    def test_the_switch_is_read_when_the_key_is_let_go(self) -> None:
        lines = self.talk("at:0", "press:dictate", "mic:yes", "switch:off", f"at:{self.HELD}", "release:dictate")
        self.assertEqual(lines[-1]["phase"], "recording")
        lines = self.talk("switch:off", "at:0", "press:dictate", "mic:yes", "switch:on", f"at:{self.HELD}", "release:dictate")
        self.assertEqual(lines[-1]["phase"], "transcribing")

    def test_the_clipboard_shortcut_holds_the_same_way(self) -> None:
        lines = self.talk("at:0", "press:dictate-clipboard", "mic:yes", f"at:{self.HELD}", "release:dictate-clipboard")
        self.assertEqual([l["phase"] for l in lines], ["starting", "recording", "transcribing"])
        self.assertTrue(lines[1]["clipboard"])
        lines = self.talk("at:0", "press:dictate-clipboard", "mic:yes", f"at:{self.TAP}", "release:dictate-clipboard")
        self.assertEqual(lines[-1]["phase"], "recording")

    def test_a_press_while_it_transcribes_does_nothing(self) -> None:
        lines = self.talk("at:0", "press:dictate", "mic:yes", f"at:{self.HELD}", "release:dictate",
                          "at:1.2", "press:dictate", "at:3", "release:dictate")
        self.assertEqual([l["phase"] for l in lines][-3:], ["transcribing", "transcribing", "transcribing"])
        self.assertEqual(self.commands().count("start"), 1)

    def test_only_the_press_that_started_it_is_ended_by_a_release(self) -> None:
        # a tap starts; the next press stops and is itself held: its release has nothing to stop
        lines = self.talk("at:0", "press:dictate", "mic:yes", f"at:{self.TAP}", "release:dictate",
                          "at:5", "press:dictate", "at:7", "release:dictate")
        self.assertEqual(self.commands().count("stop"), 1)
        self.assertEqual(lines[-1]["phase"], "transcribing")

    def test_a_release_that_never_came_does_not_lock_the_shortcut(self) -> None:
        # the key is up again but BMeet was told nothing (the shortcuts were let go while it was held)
        lines = self.talk("at:0", "press:dictate", "mic:yes", f"at:{self.TAP}", "release:dictate",
                          "at:5", "up:dictate", "press:dictate")
        self.assertEqual(lines[-1]["phase"], "transcribing")   # (a press that is no repeat: it stops)
        lines = self.talk("at:0", "press:dictate", "mic:yes", "at:2", "up:dictate", "at:9", "press:dictate", "at:20", "release:dictate")
        self.assertEqual(lines[-1]["phase"], "transcribing")

    def test_a_hold_ended_by_something_else_is_not_stopped_twice(self) -> None:
        lines = self.talk("at:0", "press:dictate", "mic:yes", "dictation:off", f"at:{self.HELD}", "release:dictate")
        self.assertEqual(lines[-1]["phase"], "idle")
        self.assertEqual(self.commands().count("stop"), 0)

    def test_the_paste_waits_for_the_modifiers(self) -> None:
        def wait(flags: str) -> dict:
            return self.talk(f"modifiers:{flags}")[0]
        up = wait("none")
        self.assertEqual((up["looks"], up["waited"], up["timed_out"]), (1, 0, False))
        self.assertEqual(wait("cmd")["looks"], 1)   # (⌘ is the one modifier the paste needs)
        held = wait("ctrl+option,ctrl+option,option,none")
        self.assertEqual((held["looks"], held["timed_out"]), (4, False))
        self.assertEqual(wait("shift,none")["looks"], 2)
        self.assertEqual(wait("cmd+ctrl,cmd")["looks"], 2)

    def test_the_paste_goes_after_the_limit_if_they_never_come_up(self) -> None:
        never = self.talk("modifiers:ctrl+option")[0]
        self.assertTrue(never["timed_out"])
        self.assertGreaterEqual(never["waited"], 0.9)
        self.assertLessEqual(never["waited"], 1.2)   # (about a second, not forever)

    def test_nothing_is_pasted_or_pressed(self) -> None:
        self.talk("at:0", "press:dictate", "mic:yes", f"at:{self.HELD}", "release:dictate", "settle")
        self.assertEqual(self.commands(), ["start", "stop"])   # (a check pastes and touches the clipboard never: Checks.active)

    def test_a_pending_question_is_needed_for_mic(self) -> None:
        self.assertEqual(self.f.run("--talk-check", "mic:yes", check=False).returncode, 2)
        self.assertEqual(self.f.run("--talk-check", "press:nope", check=False).returncode, 2)

    def test_it_needs_a_stand_in_for_python(self) -> None:
        self.f.env.pop("BMEET_PYTHON")
        self.assertEqual(self.f.run("--talk-check", "at:0", check=False).returncode, 2)


class HoldSwitch(Base):
    def test_the_switch_writes_its_file(self) -> None:
        self.assertTrue(self.f.act("page:shortcuts")["hold"])   # (on without a file)
        self.assertIsNone(self.f.get("push-to-talk"))
        self.assertFalse(self.f.act("hold")["hold"])
        self.assertEqual(self.f.get("push-to-talk"), "off")
        self.assertTrue(self.f.act("hold")["hold"])
        self.assertEqual(self.f.get("push-to-talk"), "on")

    def test_the_page_follows_the_file(self) -> None:
        self.f.set("push-to-talk", "off")
        self.assertFalse(self.f.act("page:shortcuts")["hold"])
        self.f.set("push-to-talk", "on")
        self.assertTrue(self.f.act("page:shortcuts")["hold"])
        self.f.set("push-to-talk", "nonsense")   # (anything but off is on)
        self.assertTrue(self.f.act("page:shortcuts")["hold"])

    def test_the_texts_in_both_languages(self) -> None:
        en = self.f.act("page:shortcuts")["texts"]
        self.assertIn("Hold the dictation shortcut to talk", en)
        self.assertTrue(any(t.startswith("Hold it while you speak") for t in en))
        ru = self.f.act("page:shortcuts", "--lang", "ru")["texts"]
        self.assertIn("Удерживать сочетание диктовки, пока говорите", ru)
        self.assertTrue(any(t.startswith("Удерживайте его") for t in ru))

    def test_it_goes_with_dictation(self) -> None:
        self.f.set("dictation", "off")
        self.assertIn("Hold the dictation shortcut to talk", self.f.act("page:shortcuts")["disabled"])
        self.f.set("dictation", "on")
        self.assertNotIn("Hold the dictation shortcut to talk", self.f.act("page:shortcuts")["disabled"])


class Panel(Base):
    """The dictation panel at the bottom of the screen, laid out off screen by BMeet --panel-check
    as it shows the words while you speak. A long dictation once made it as wide as the whole text
    on one line, past the screen's right edge (1919 points on a 1800-point screen)."""

    LONG = ("Под конкретные приложения, то есть, например, вот сейчас я выберу. Вот он, всё выбирает. "
            "Вот, типа, все ходы. И для мета. Типа, говорю я длинную фразу, и она всё не кончается и "
            "не кончается, пока панель не уедет за край экрана, и ещё, и ещё, и самое новое слово")

    def panel(self, *items: str, code: int = 0) -> dict:
        p = self.f.run("--panel-check", *items, check=False)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def assert_newest(self, line: dict, words: str) -> None:
        """All the words, or "…" and the end of them."""
        shown = line["shown"]
        self.assertTrue(shown == words or (shown.startswith("…") and words.endswith(shown[1:]) and len(shown) < len(words)),
                        shown)

    def test_a_long_dictation_keeps_the_panel_on_the_screen(self) -> None:
        line = self.panel("words:" + self.LONG, "screen:1800,1128")
        self.assertEqual(line["frame"][:3], [560, 48, 680])   # (centred, 48 points up, at its width)
        self.assertGreater(line["frame"][3], 36)
        self.assertFalse(line["resized"])
        self.assertTrue(line["inside"])
        self.assertEqual(line["lines"], 2)
        self.assertEqual(line["cut"], [])
        self.assertTrue(line["shown"].startswith("…"))
        self.assertTrue(line["shown"].endswith("и самое новое слово"))
        self.assert_newest(line, self.LONG)

    def test_its_width_follows_the_screen_not_the_words(self) -> None:
        for screen, width in (("1800,1128", 680), ("1440,875", 680), ("600,800", 520)):
            with self.subTest(screen=screen):
                short = self.panel("words:Привет", "screen:" + screen)
                long = self.panel("words:" + self.LONG * 3, "screen:" + screen)
                self.assertEqual(short["frame"][2], width)
                self.assertEqual(long["frame"], short["frame"])   # (the height too: no jump as words come)
                self.assertTrue(long["inside"])
                self.assert_newest(long, self.LONG * 3)

    def test_a_short_dictation_shows_whole(self) -> None:
        for before in ((), ("before:" + self.LONG * 3,)):   # (also on a panel that showed a long one)
            with self.subTest(before=bool(before)):
                line = self.panel(*before, "words:Привет, как дела?")
                self.assertEqual(line["shown"], "Привет, как дела?")
                self.assertEqual(line["lines"], 1)
                self.assertTrue(line["inside"])

    def test_the_draft_is_the_newest(self) -> None:
        line = self.panel("words:" + self.LONG, "draft:и вот черновик")
        self.assertTrue(line["shown"].endswith("слово и вот черновик"), line["shown"])
        self.assert_newest(line, self.LONG + " и вот черновик")
        self.assertEqual(line["lines"], 2)

    def test_one_word_longer_than_the_lines_keeps_its_end(self) -> None:
        word = "Супер" * 80 + "👍🏽конец"
        line = self.panel("words:" + word)
        self.assertEqual(line["lines"], 2)
        self.assert_newest(line, word)
        self.assertTrue(line["shown"].endswith("👍🏽конец"))

    def test_the_cut_never_splits_a_character(self) -> None:
        # Characters of several code points (a family joined by ZWJ, a flag, a skin tone) as one long
        # word are cut between characters; a mark or a joiner right after a space is part of the
        # space's character, so no word starts there. (The check also ends with 1 when the end it
        # shows is not whole characters of the words.)
        for unit in ("👨\u200d👩\u200d👧\u200d👦", "🇺🇦", "👍🏽"):
            with self.subTest(unit=unit):
                rest = self.panel("words:" + unit * 300)["shown"].removeprefix("…")
                self.assertEqual(rest, unit * (len(rest) // len(unit)))
        for mark in ("\u0301", "\u200d"):   # (a combining acute accent, a zero-width joiner)
            with self.subTest(mark=hex(ord(mark))):
                line = self.panel("words:" + ("ab " + mark + "cd ") * 80 + "end")
                self.assertTrue(line["shown"].startswith("…ab "), line["shown"][:8])

    def test_without_words_only_the_first_line(self) -> None:
        # (also on a panel that showed words before: the layout with them must not stay)
        for items in ((), ("live:off", "words:" + self.LONG), ("transcribing", "live:off", "words:x"),
                      ("before:" + self.LONG,), ("before:" + self.LONG, "live:off", "words:" + self.LONG)):
            with self.subTest(items=items):
                line = self.panel(*items)
                self.assertEqual(line["shown"], "")
                self.assertEqual(line["lines"], 0)
                self.assertEqual(line["frame"][3], 36)
                self.assertFalse(line["resized"])
        self.assertEqual(self.panel("transcribing", "words:x")["status"], "TRANSCRIBING…  ·  EN")

    def test_items_it_does_not_know(self) -> None:
        for items in (["nope"], ["live:maybe"], ["screen:12"], ["screen:100,100"], ["transcribing:yes"]):
            with self.subTest(items=items):
                self.assertEqual(self.f.run("--panel-check", *items, check=False).returncode, 2)


class VideoMeetings(Base):
    """Settings → Features → the sound of a meeting with video, and what the menu says about one."""
    APP, SYSTEM = "The window's application", "Everything this Mac plays"

    def sound(self, *acts: str) -> dict:
        return self.f.act("page:features", *acts)["video_audio"]

    def test_the_applications_sound_unless_the_file_says_system(self) -> None:
        self.assertEqual(self.sound(), {"chosen": "app", "popup": [self.APP, self.SYSTEM], "enabled": True})
        self.assertIsNone(self.f.get("video-audio"))            # (looking at the page writes nothing)
        for word, chosen in (("app", "app"), ("system", "system"), ("SYSTEM", "app"), ("both", "app"), ("", "app"),
                             ("system app", "app")):
            with self.subTest(word=word):
                self.f.set("video-audio", word)
                self.assertEqual(self.sound()["chosen"], chosen)

    def test_each_choice_writes_its_word(self) -> None:
        self.assertEqual(self.sound("video-audio:system")["chosen"], "system")
        self.assertEqual(self.f.get("video-audio"), "system")
        self.assertEqual(self.sound()["chosen"], "system")
        self.assertEqual(self.sound("video-audio:app")["chosen"], "app")
        self.assertEqual(self.f.get("video-audio"), "app")

    def test_the_page_follows_the_file_and_the_switch(self) -> None:
        self.assertEqual(self.sound("set:video-audio=system")["chosen"], "system")
        self.assertFalse(self.sound("feature:meetings")["enabled"])

    def test_the_page_says_what_each_records(self) -> None:
        texts = " ".join(self.f.act("page:features")["texts"])
        for words in ("other windows and tabs", "microphone", "every application"):
            self.assertIn(words, texts)
        self.f.set("interface-language", "ru")
        popup = self.sound()["popup"]
        self.assertEqual(len(popup), 2)
        for title in popup:
            self.assertRegex(title, CYRILLIC)

    def said(self, video: dict, meeting: str = "idle", name: str = "2026-01-02_0304", lang: str = "en") -> dict[str, bool]:
        run = self.f.root / "run/bmeet"
        run.mkdir(parents=True, exist_ok=True)
        (run / "meeting-video").write_text(json.dumps(video))
        (run / "meeting-toggle.started").write_text(name + "\n")
        status = self.f.root / "status.json"
        status.write_text(json.dumps({"meeting": meeting, "meeting_title": "Meeting"}))
        out = self.f.menu("--status", str(status), "--lang", lang)
        self.assertEqual(out["untranslated"], [])
        self.icon = out["icon"]
        return {i["title"]: i["enabled"] for i in out["menu"] if i["title"] != "-"}

    def test_the_menu_says_how_the_video_is_doing(self) -> None:
        name = "2026-01-02_0304"
        on = {"name": name, "state": "recording", "sound": "app"}
        app, mac = "Recording a window and its application's sound", "Recording a window and everything this Mac plays"
        menu = self.said(on, "recording")
        self.assertEqual((menu.get(app), self.icon), (False, "video.fill"))
        self.assertNotIn("Start Meeting with Video…", menu)
        self.assertIn("Stop Meeting", menu)
        self.assertEqual(self.said(dict(on, sound="system"), "recording").get(mac), False)
        self.assertEqual(self.said(on, "paused").get("The video is paused"), False)
        self.assertEqual(self.icon, "pause.circle")
        # a meeting without a video, after a video one that never got to say it ended
        menu = self.said(on, "recording", name="2026-01-02_0405")
        self.assertEqual((app in menu, self.icon), (False, "record.circle.fill"))
        self.assertNotIn(app, self.said(on, "idle"))

        self.assertEqual(self.said({"name": name, "state": "saving"}).get("Saving the meeting's video…"), False)
        self.assertEqual(self.icon, "film")
        movie, show = self.f.root / "2026-01-02_0304-meeting.mp4", "Show the Last Video in Finder"
        self.assertNotIn(show, self.said({"name": name, "state": "saved", "file": str(movie)}))   # (moved away)
        movie.touch()
        self.assertEqual(self.said({"name": name, "state": "saved", "file": str(movie)}).get(show), True)
        self.assertEqual(self.icon, "mic")
        parts = "The video was not saved: Show Its Parts"
        self.assertEqual(self.said({"name": name, "state": "failed", "folder": str(self.f.root), "why": "x"}).get(parts), True)
        self.assertEqual(self.said({"name": name, "state": "empty"}).get("The last meeting's video has no picture"), False)
        # the ones before are still being saved while the next one records, however many
        saving, parts_of = "Saving the meeting's video…", {"state": "failed", "folder": str(self.f.root), "why": "x"}
        menu = self.said(dict(on, earlier=[{"name": "a", "state": "saving"}]), "recording")
        self.assertEqual((menu.get(app), menu.get("Saving the meeting's video…")), (False, False))
        done = {"name": "b", "state": "saved", "file": str(movie)}
        menu = self.said(dict(on, earlier=[done, {"name": "a", "state": "saving"}]), "recording")
        self.assertEqual((menu.get(app), menu.get(saving), menu.get(show)), (False, False, True))
        # one that was not saved is not hidden by a newer one that was
        menu = self.said({"name": name, "state": "saved", "file": str(movie), "earlier": [dict(done, name="b"), dict(parts_of, name="a")]})
        self.assertEqual((menu.get(show), menu.get(parts), saving in menu), (True, True, False))
        # a movie that lacks something says so, and leads to its parts
        partial, lacks = {"name": name, "state": "partial", "file": str(movie), "folder": str(self.f.root), "why": "x"}, \
            "The last video is not complete: Show Its Parts"
        menu = self.said(partial)
        self.assertEqual((menu.get(show), menu.get(lacks), parts in menu), (True, True, False))
        menu = self.said({"name": name, "state": "saved", "file": str(movie), "earlier": [dict(partial, name="a")]})
        self.assertEqual((list(menu).count(show), menu.get("A video is not complete: Show Its Parts")), (1, True))
        self.said(dict(partial, earlier=[dict(partial, name="a")]), lang="ru")
        for state in (on, {"name": name, "state": "saving"}, {"name": name, "state": "saved", "file": str(movie)},
                      {"name": name, "state": "failed", "folder": str(self.f.root)}, {"name": name, "state": "empty"}):
            self.said(state, "recording" if state is on else "idle", lang="ru")

    def test_a_check_never_records(self) -> None:
        # (without every stand-in a meeting would use the real microphone, or the real folders)
        p = self.f.run("--video-check", "start", "pick:window", check=False)
        self.assertEqual((p.returncode, p.stdout), (2, ""))
        self.assertIn("BMEET_RECORD_MIC_FILE", p.stderr)


class Options(Base):
    def test_unknown_options_end_with_2(self) -> None:
        for args in (["--nope"], ["--lang", "ru"], ["--settings-check"], ["--menu-check", "--lang", "de"],
                     ["--menu-check", "--hotkey-check"], ["-x"]):
            with self.subTest(args=args):
                self.assertEqual(self.f.run(*args, check=False).returncode, 2)

    def test_a_check_needs_folders_of_its_own(self) -> None:
        env = {k: v for k, v in self.f.env.items() if k not in ("XDG_CONFIG_HOME", "BMEET_RUNTIME_ROOT")}
        p = subprocess.run([str(BMEET), "--menu-check"], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 2)
        self.assertEqual(p.stdout, "")
        p = self.f.run("--control-check", check=False, timeout=30)   # (without a stand-in for Python)
        self.assertEqual(p.returncode, 2)

    def test_help(self) -> None:
        out = self.f.run("--help").stdout
        self.assertIn("--settings-check", out)
        self.assertIn("--panel-check", out)


# A stand-in for BMeet's Python (BMEET_PYTHON): it writes down what BMeet ran. As
# `npu-transcribe --dictate` it is a speech engine that hears nothing: each stop ends the
# dictation with no text, so nothing is pasted, and it says when its stdin closes (BMeet ended it).
STAND_IN = """#!{python} -I
import json, sys
log = open({log!r}, "a", buffering=1)
log.write(" ".join(sys.argv[1:]) + "\\n")
if "--dictate" in sys.argv:
    for line in sys.stdin:
        if '"start"' in line:   # (what BMeet asked for; with the language "auto" it says it picked Russian, as soon as it can)
            log.write("start " + line.strip() + "\\n")
            if '"auto"' in line:
                print(json.dumps({{"detected": True, "language": "ru", "sure": True}}), flush=True)
        if '"stop"' in line or '"cancel"' in line:
            print(json.dumps({{"done": True, "text": ""}} if '"stop"' in line else {{"cancelled": True}}), flush=True)
    log.write("engine ended\\n")
"""


class ControlSocket(Base):
    def setUp(self) -> None:
        super().setUp()
        self.log = self.f.root / "ran.log"
        self.log.touch()
        python = self.f.root / "python"
        python.write_text(STAND_IN.format(python=sys.executable, log=str(self.log)))
        python.chmod(0o755)
        self.f.env["BMEET_PYTHON"] = str(python)
        self.launch()
        self.addCleanup(self.stop)

    def launch(self, *options: str) -> None:
        self.proc = subprocess.Popen([str(BMEET), "--control-check", *options], env=self.f.env, cwd=self.f.root,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        ready = json.loads(self.proc.stdout.readline() or "{}")
        self.assertTrue(ready.get("ready"), self.proc.stderr.read() if self.proc.poll() is not None else "")
        self.sock = ready["socket"]
        self.assertTrue(self.sock.startswith(str(self.f.root)))   # (never the real one)

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.proc.stdout.close()
        self.proc.stderr.close()

    def send(self, req: dict) -> tuple[dict, dict]:
        """The answer, and the line BMeet printed about it."""
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(10)
            s.connect(self.sock)
            s.sendall(json.dumps(req).encode() + b"\n")
            answer = json.loads(s.makefile().readline())
        return answer, json.loads(self.proc.stdout.readline())

    def ran(self) -> str:
        return self.log.read_text()

    def wait_for(self, check, timeout: float = 8.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if check():
                return True
            time.sleep(0.1)
        return False

    def test_settings_opens_the_page(self) -> None:
        for page, shown in (("languages", "languages"), ("about", "about"), ("nope", "general"), (None, "general"),
                            ("shortcuts", "shortcuts"), ("summaries", "summaries"), ("sharing", "sharing")):
            answer, line = self.send({"op": "settings"} | ({"page": page} if page else {}))
            with self.subTest(page=page):
                self.assertEqual(answer, {"ok": True})
                self.assertEqual(line["page"], shown)
                self.assertFalse(line["shown"])   # (a check shows nothing)

    def test_dictate_refuses_while_dictation_is_off_and_follows_the_file(self) -> None:
        self.f.set("dictation", "off")
        self.assertTrue(self.wait_for(lambda: self.send({"op": "dictate"})[0].get("ok") is False))
        answer, line = self.send({"op": "dictate"})
        self.assertIn("dictation is off", answer["error"])
        self.assertEqual(line["panel_shown"], 0)
        self.assertNotIn("--dictate", self.ran())
        self.f.set("dictation", "on")   # (back on, without a restart)
        answer, line = self.send({"op": "dictate"})
        self.assertEqual(answer, {"ok": True})
        self.assertTrue(self.wait_for(lambda: "--dictate" in self.ran()))
        self.assertEqual(line["dictation"], "recording")
        self.assertEqual(line["panel_shown"], 1)   # (counted, never shown)
        self.send({"op": "cancel"})

    def starts(self) -> list[dict]:
        return [json.loads(line[len("start "):])["start"] for line in self.ran().splitlines() if line.startswith("start ")]

    def test_an_automatic_dictation_asks_for_your_languages_and_shows_the_language_it_picked(self) -> None:
        self.f.set("languages", "en ru")
        self.f.set("language", "auto")
        answer, line = self.send({"op": "dictate"})
        self.assertEqual(answer, {"ok": True})
        self.assertEqual(line["panel_status"], "LISTENING…  ·  AUTO")   # (the panel's first line, before a language is decided)
        self.assertTrue(self.wait_for(lambda: len(self.starts()) == 1))
        self.assertEqual(self.starts()[0], {"language": "auto", "languages": ["en", "ru"]})   # (no last dictation yet)
        # the panel reads the language the engine picked
        self.assertTrue(self.wait_for(lambda: self.send({"op": "status"})[1]["dictation_language"] == "ru"))
        self.assertEqual(self.send({"op": "status"})[1]["panel_status"], "LISTENING…  ·  RU")
        self.send({"op": "dictate"})    # (stop)
        self.assertTrue(self.wait_for(lambda: self.send({"op": "status"})[1]["dictation"] == "idle"))
        # the next one has that language to fall back on, and starts as "auto" again
        self.send({"op": "dictate"})
        self.assertTrue(self.wait_for(lambda: len(self.starts()) == 2))
        self.assertEqual(self.starts()[1], {"language": "auto", "languages": ["en", "ru"], "fallback": "ru"})
        self.send({"op": "cancel"})
        # a fixed language is passed as it was, and never detected
        self.f.set("language", "en")
        self.assertTrue(self.wait_for(lambda: self.send({"op": "status"})[1]["dictation"] == "idle"))
        self.send({"op": "dictate"})
        self.assertTrue(self.wait_for(lambda: len(self.starts()) == 3))
        self.assertEqual(self.starts()[2], {"language": "en"})
        self.assertEqual(self.send({"op": "status"})[1]["dictation_language"], "en")
        self.assertEqual(self.send({"op": "status"})[1]["panel_status"], "LISTENING…  ·  EN")
        self.send({"op": "cancel"})

    def test_the_panel_says_the_language_in_russian_too(self) -> None:
        ru = strings(MACOS / "app/ru.lproj/Localizable.strings")
        listening = ru["Listening…"].upper()
        self.stop()
        self.launch("--lang", "ru")   # (BMeet in Russian from its start)
        self.f.set("languages", "en ru")
        self.f.set("language", "auto")
        answer, line = self.send({"op": "dictate"})
        self.assertEqual(answer, {"ok": True})
        self.assertEqual(line["panel_status"], f"{listening}  ·  АВТО")
        self.assertTrue(self.wait_for(lambda: self.send({"op": "status"})[1]["dictation_language"] == "ru"))
        self.assertEqual(self.send({"op": "status"})[1]["panel_status"], f"{listening}  ·  RU")
        self.send({"op": "cancel"})

    def test_turning_dictation_off_ends_one_that_runs(self) -> None:
        self.assertEqual(self.send({"op": "dictate"})[0], {"ok": True})
        self.assertTrue(self.wait_for(lambda: "--dictate" in self.ran()))
        self.f.set("dictation", "off")
        self.assertTrue(self.wait_for(lambda: "engine ended" in self.ran()), self.ran())
        self.assertEqual(self.send({"op": "status"})[0]["dictation"], "idle")

    def test_unload_after_ends_the_engine(self) -> None:
        self.f.set("unload-after", "5")
        self.send({"op": "dictate"})
        self.assertTrue(self.wait_for(lambda: "--dictate" in self.ran()))
        self.send({"op": "dictate"})   # (stop: the engine hears nothing)
        self.assertTrue(self.wait_for(lambda: self.send({"op": "status"})[0]["dictation"] == "idle"))
        time.sleep(1.5)
        self.assertNotIn("engine ended", self.ran())   # (kept for 5 minutes)
        self.f.set("unload-after", "0")                 # (now: right after use)
        self.assertTrue(self.wait_for(lambda: "engine ended" in self.ran()), self.ran())
        self.send({"op": "dictate"})
        self.assertTrue(self.wait_for(lambda: self.ran().count("--dictate") == 2))
        self.send({"op": "dictate"})
        self.assertTrue(self.wait_for(lambda: self.ran().count("engine ended") == 2), self.ran())

    def test_meetings_that_are_off_are_not_started_but_stopped(self) -> None:
        self.f.set("meetings", "off")
        self.f.set("in-person-meetings", "off")
        self.assertTrue(self.wait_for(lambda: self.send({"op": "meeting", "action": "start"})[0].get("ok") is False))
        for req in ({"op": "meeting", "action": "start"}, {"op": "meeting", "action": "toggle"},
                    {"op": "meeting", "action": "start", "in_person": True}):
            answer, _ = self.send(req)
            with self.subTest(req=req):
                self.assertFalse(answer["ok"])
                self.assertIn("off", answer["error"])
        time.sleep(0.5)
        self.assertNotIn("bmeet-meeting", self.ran())
        run = self.f.root / "run/bmeet"
        (run / "meeting_state").write_text("recording\n")
        self.assertEqual(self.send({"op": "meeting", "action": "stop"})[0], {"ok": True})
        self.assertEqual(self.send({"op": "meeting", "action": "toggle"})[0], {"ok": True})
        self.assertTrue(self.wait_for(lambda: "bmeet-meeting stop" in self.ran() and "bmeet-meeting toggle" in self.ran()))
        (run / "meeting_state").write_text("idle\n")
        self.f.set("meetings", "on")
        self.assertTrue(self.wait_for(lambda: self.send({"op": "meeting", "action": "start"})[0] == {"ok": True}))
        self.assertTrue(self.wait_for(lambda: "bmeet-meeting start" in self.ran()))
        self.assertNotIn("--in-person", self.ran())
        self.assertFalse(self.send({"op": "meeting", "action": "start", "in_person": True})[0]["ok"])

    def test_unknown_op(self) -> None:
        self.assertEqual(self.send({"op": "nope"})[0], {"ok": False, "error": "unknown op"})


@unittest.skipUnless(sys.platform == "darwin", "macOS only (plutil)")
class Translations(unittest.TestCase):
    def test_the_bundle_gets_every_table(self) -> None:
        with tempfile.TemporaryDirectory(prefix="bm-") as tmp:
            resources = Path(tmp) / "BMeet.app/Contents/Resources"
            subprocess.run(["bash", str(MACOS / "app/lproj.sh"), str(resources)], check=True)
            for name in ("Localizable", "ServicesMenu", "InfoPlist"):
                built = plistlib.loads((resources / f"ru.lproj/{name}.strings").read_bytes())   # (binary: plutil read it)
                self.assertEqual(built, strings(MACOS / f"app/ru.lproj/{name}.strings"))
            self.assertEqual(plistlib.loads((resources / "en.lproj/Localizable.strings").read_bytes()), {})
        info = plistlib.loads((MACOS / "app/Info.plist").read_bytes())
        self.assertEqual(info["CFBundleLocalizations"], ["en", "ru"])
        self.assertEqual(info["CFBundleDevelopmentRegion"], "en")

    def test_macos_says_what_a_meeting_with_video_keeps(self) -> None:
        english = plistlib.loads((MACOS / "app/Info.plist").read_bytes())
        russian = strings(MACOS / "app/ru.lproj/InfoPlist.strings")
        for table, window, video in ((english, "window you choose", "video"), (russian, "окно, которое вы", "видео")):
            with self.subTest(video=video):
                self.assertIn(window, table.get("NSScreenCaptureUsageDescription", ""))
                # the sound of such a meeting stays in its movie: "in memory only" is not true of it
                self.assertIn(video, table["NSAudioCaptureUsageDescription"])
                self.assertIn(video, table["NSDocumentsFolderUsageDescription"])

    def test_the_installer_puts_them_in_before_signing(self) -> None:
        text = (MACOS / "install.sh").read_text()
        self.assertLess(text.index('macos/app/lproj.sh" "$stage_app/Contents/Resources"'),
                        text.index('codesign --force --sign "$identity" --identifier io.github.baakhoff.bmeet'))


class Checker(unittest.TestCase):
    def run_checker(self, root: Path) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-I", str(root / "macos/tools/check-strings.py")],
                              capture_output=True, text=True, timeout=60)

    def copy(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="bm-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        for part in ("macos/tools", "macos/app", "macos/Sources/BMeet"):
            shutil.copytree(REPO / part, tmp / part)
        return tmp

    def test_the_tables_match_the_source(self) -> None:
        p = self.run_checker(REPO)
        self.assertEqual(p.returncode, 0, p.stdout)

    def test_a_text_without_its_russian_line_fails(self) -> None:
        tmp = self.copy()
        table = tmp / "macos/app/ru.lproj/Localizable.strings"
        table.write_text(table.read_text().replace('"Dictate" = "Диктовать";\n', ""))
        p = self.run_checker(tmp)
        self.assertEqual(p.returncode, 1)
        self.assertIn("no translation for the text at", p.stdout)
        self.assertIn(": Dictate", p.stdout)

    def test_a_line_without_its_text_fails(self) -> None:
        tmp = self.copy()
        table = tmp / "macos/app/ru.lproj/Localizable.strings"
        table.write_text(table.read_text() + '"Gone" = "Нет";\n"Ёлка" = "ёлка";\n')
        p = self.run_checker(tmp)
        self.assertEqual(p.returncode, 1)
        self.assertIn("not in the source: Gone", p.stdout)
        self.assertIn("«ё»", p.stdout)

    def test_placeholders_and_services(self) -> None:
        tmp = self.copy()
        table = tmp / "macos/app/ru.lproj/Localizable.strings"
        table.write_text(table.read_text().replace('"Version %@" = "Версия %@";', '"Version %@" = "Версия";'))
        services = tmp / "macos/app/ru.lproj/ServicesMenu.strings"
        services.write_text(services.read_text().replace('"Open in BMeet" = "Открыть в BMeet";\n', ""))
        p = self.run_checker(tmp)
        self.assertEqual(p.returncode, 1)
        self.assertIn("other placeholders than its text: Version %@", p.stdout)
        self.assertIn("no title for the service Open in BMeet", p.stdout)


if __name__ == "__main__":
    unittest.main()
