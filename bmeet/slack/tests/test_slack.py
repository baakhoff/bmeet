#!/usr/bin/env python3
"""Tests of bmeet-slack: the message, mentions, where it goes, the token, --auto and --check.

    python -I bmeet/slack/tests/test_slack.py -v

Nothing leaves this computer and nothing of yours is touched:
- Slack is a real HTTP server on 127.0.0.1 that records each request and answers as Slack's Web API
  does (BMEET_SLACK_API_BASE, which the tool only takes with BMEET_RUNTIME_ROOT and XDG_CONFIG_HOME
  set, as the check modes of BMeet.app, and only for 127.0.0.1). Every run also gets a proxy at a
  closed port, so a request that missed that server would fail here instead of reaching anyone.
- the token is an obvious fake; on Linux it is a file in the test's own data folder
  (BMEET_PLATFORM=linux), the Mac's Keychain is a stand-in `security` program (BMEET_SECURITY), on
  a Mac only.
- every run gets its own HOME, XDG_CONFIG_HOME, XDG_DATA_HOME and BMEET_RUNTIME_ROOT, and
  notifications go to a file (BMEET_NOTIFY_LOG).
"""
from __future__ import annotations

import ast
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import ssl
import stat
import string
import subprocess
import sys
import tempfile
import threading
import unittest
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent / "bmeet-slack"
REPO = HERE.parents[2]
TOKEN = "xoxb-not-a-real-token-only-for-tests"
PERSONAL = "xoxp-not-a-real-token-only-for-tests"
DEAD = "http://127.0.0.1:9"          # (nothing listens there)
PROXIES = {"HTTPS_PROXY": DEAD, "https_proxy": DEAD, "HTTP_PROXY": DEAD, "http_proxy": DEAD}
TRANSCRIPT_WORDS = "Heliotrope quartermaster zebrafinch"
CHANNEL = "C0FAKECHAN1"
ME = "U0FAKEME001"

SUMMARY = """#### Overview

The team agreed to **ship the beta on Friday** and to keep *one* week for fixes.

#### Decisions

- Ship the beta on Friday.
- Keep the old export for one more release.

#### Tasks

- [ ] Write the release notes
  by Thursday
- [x] Book the review room
"""

SECURITY_STANDIN = r'''#!{python}
import json, os, shlex, sys
here = os.path.dirname(os.path.abspath(__file__))
store_path = os.path.join(here, "store.json")
store = json.load(open(store_path)) if os.path.exists(store_path) else {{}}
calls = os.path.join(here, "calls.jsonl")
args = sys.argv[1:]
stdin = "" if sys.stdin.isatty() else sys.stdin.read()
open(calls, "a").write(json.dumps({{"argv": args, "stdin": stdin}}) + "\n")

def opt(a, name):
    return a[a.index(name) + 1] if name in a else None

def run(a):
    cmd = a[0]
    key = opt(a, "-s") + "/" + opt(a, "-a")
    if cmd == "add-generic-password":
        if os.path.exists(os.path.join(here, "add-fails")):
            return 45, ""
        store[key] = opt(a, "-w")
        json.dump(store, open(store_path, "w"))
        return 0, ""
    if cmd == "find-generic-password":
        if key not in store:
            return 44, ""
        return 0, (store[key] + "\n") if "-w" in a else 'keychain: "login.keychain"\nattributes:\n'
    if cmd == "delete-generic-password":
        store.pop(key, None)
        json.dump(store, open(store_path, "w"))
        return 0, ""
    return 1, ""

if args == ["-i"]:
    for line in stdin.splitlines():
        code, out = run(shlex.split(line))
        sys.stdout.write(out)
    sys.exit(0)
code, out = run(args)
sys.stdout.write(out)
sys.exit(code)
'''


def meeting_text(summary: str = SUMMARY, title: str = "Beta planning", date: str = "2026-11-30 10:00") -> str:
    return f"""# {title}

## Meeting Info

- **Date:** {date}
- **Duration:** 30 min
- **Speakers:** Person 1, You

## Summary

*Summarised by Claude (Claude Code) on 2026-11-30 10:40.*

{summary}
## Transcript

### Person 1

*[00:00:04]* {TRANSCRIPT_WORDS} said nothing of note.

### You

*[00:00:09]* Fine by me.
"""


class FakeSlack:
    """Slack's Web API as far as the tool uses it. Records every request; answers from `script`
    (method -> [(status, body, headers), ...]) first, else as Slack answers a good call."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.script: dict[str, list[tuple[int, dict, dict]]] = {}
        self.delay = 0.0                 # (seconds each chat.postMessage takes to answer)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def handle_one(self) -> None:
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                method = self.path.rsplit("/", 1)[-1]
                try:
                    body = json.loads(raw)
                except ValueError:
                    body = None
                outer.requests.append({"path": self.path, "verb": self.command, "method": method,
                                       "headers": {k.lower(): v for k, v in self.headers.items()},
                                       "raw": raw.decode("utf-8", "replace"), "body": body})
                if method == "chat.postMessage":
                    time.sleep(outer.delay)
                status, answer, headers = outer.answer(method, body)
                data = json.dumps(answer).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                for name, value in headers.items():
                    self.send_header(name, value)
                if "Content-Length" not in headers:      # (a longer one given: the answer breaks off)
                    self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_POST = do_GET = handle_one

            def log_message(self, *args) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def answer(self, method: str, body) -> tuple[int, dict, dict]:
        if self.script.get(method):
            return self.script[method].pop(0)
        if method == "chat.postMessage":
            channel = (body or {}).get("channel", "")
            n = sum(1 for r in self.requests if r["method"] == method)
            return 200, {"ok": True, "channel": "D0FAKEDM001" if channel[:1] in "UW" else channel,
                         "ts": f"1700000000.{n:06d}"}, {}
        if method == "auth.test":
            return 200, {"ok": True, "url": "https://example-team.slack.com/", "team": "Example Team",
                         "user": "bmeet", "team_id": "T0FAKETEAM1", "user_id": "U0FAKEBOT01",
                         "bot_id": "B0FAKEBOT01"}, {}
        return 404, {"ok": False, "error": "unknown_method"}, {}

    def posts(self) -> list[dict]:
        return [r["body"] for r in self.requests if r["method"] == "chat.postMessage"]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class Rig:
    """One test's folders, stand-ins, Slack and environment."""

    def __init__(self, platform: str = "linux") -> None:
        self.root = Path(tempfile.mkdtemp(prefix="bm-"))
        self.home = self.root / "home"
        self.config = self.root / "cfg/bmeet"
        self.data = self.root / "data"
        self.bin = self.root / "bin"
        self.meetings = self.root / "Meetings"
        self.log = self.root / "notify.jsonl"
        for d in (self.home, self.config, self.data, self.bin, self.meetings, self.root / "run"):
            d.mkdir(parents=True)
        self.slack = FakeSlack()
        self.env = {"HOME": str(self.home), "XDG_CONFIG_HOME": str(self.root / "cfg"),
                    "XDG_DATA_HOME": str(self.data), "BMEET_RUNTIME_ROOT": str(self.root / "run"),
                    "BMEET_NOTIFY_LOG": str(self.log), "BMEET_SLACK_API_BASE": self.slack.base,
                    "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8", "SLACK_BOT_TOKEN": "xoxb-must-not-be-used-here",
                    **PROXIES}
        if platform == "linux":
            self.env["BMEET_PLATFORM"] = "linux"

    def close(self) -> None:
        self.slack.close()
        shutil.rmtree(self.root, ignore_errors=True)

    def set(self, name: str, value: str) -> None:
        (self.config / name).write_text(value + "\n", encoding="utf-8")

    def ready(self, me: str = "") -> None:
        """Sending on and a token saved, as the user would have it after setting up."""
        self.set("slack", "on")
        if me:
            self.set("slack-me", me)
        p = self.run("--set-token", stdin=TOKEN + "\n")
        assert p.returncode == 0, p.stderr

    def people(self, text: str) -> None:
        (self.config / "slack-people").write_text(text, encoding="utf-8")

    def meeting(self, text: str | None = None, name: str = "2026-11-30_1000-meeting.md") -> Path:
        path = self.meetings / name
        path.write_text(meeting_text() if text is None else text, encoding="utf-8")
        return path

    def run(self, *args: str, stdin: str = "", env: dict | None = None) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-I", str(TOOL), *args], input=stdin, capture_output=True, text=True,
                              env={**self.env, **(env or {})}, timeout=120)

    def check(self, *args: str) -> dict:
        p = self.run("--check", "--json", *args)
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout)

    def notifications(self) -> list[dict]:
        try:
            return [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines()]
        except OSError:
            return []

    def sent_log(self) -> list[dict]:
        return json.loads((self.data / "bmeet/slack.json").read_text(encoding="utf-8"))["sent"]

    def everything_written(self) -> str:
        """Every file the run could have left something in, as one text."""
        out = []
        for folder in (self.config, self.data, self.home, self.root / "run"):
            for path in folder.rglob("*"):
                if path.is_file() and path != self.data / "bmeet/keys/slack":
                    out.append(path.read_text(encoding="utf-8", errors="replace"))
        with contextlib.suppress(OSError):
            out.append(self.log.read_text(encoding="utf-8"))
        return "\n".join(out)


def load_tool():
    loader = importlib.machinery.SourceFileLoader("bmeet_slack_test", str(TOOL))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    mod.MAC = False      # (in this process too, never the real Keychain: a test that wants the Mac's path patches it)
    return mod


class RigCase(unittest.TestCase):
    platform = "linux"

    def setUp(self):
        self.rig = Rig(self.platform)
        self.addCleanup(self.rig.close)

    def assertNoToken(self, *texts: str) -> None:
        for text in (*texts, self.rig.everything_written()):
            self.assertNotIn("not-a-real-token", text)

    def sent_text(self) -> str:
        return "\n".join(post["text"] for post in self.rig.slack.posts())


# ============================================================================ the message

class MessageTests(RigCase):
    def setUp(self):
        super().setUp()
        self.rig.ready()

    def send(self, summary: str, *args: str) -> subprocess.CompletedProcess:
        p = self.rig.run(str(self.rig.meeting(meeting_text(summary))), "--to", CHANNEL, *args)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p

    def test_a_channel_gets_the_title_date_and_summary_with_the_token_only_in_the_header(self):
        p = self.send(SUMMARY)
        self.assertEqual(p.stdout.strip(), f"bmeet-slack: Sent to {CHANNEL} in Slack")
        [req] = self.rig.slack.requests
        self.assertEqual((req["verb"], req["path"]), ("POST", "/api/chat.postMessage"))
        self.assertEqual(req["headers"]["authorization"], f"Bearer {TOKEN}")
        self.assertTrue(req["headers"]["content-type"].startswith("application/json"))
        for name, value in req["headers"].items():
            if name != "authorization":
                self.assertNotIn("not-a-real-token", value)
        self.assertNotIn("not-a-real-token", req["raw"] + req["path"])
        body = req["body"]
        self.assertEqual(body["channel"], CHANNEL)
        self.assertNotIn("thread_ts", body)
        self.assertEqual((body["unfurl_links"], body["unfurl_media"], body.get("link_names", False)),
                         (False, False, False))
        lines = body["text"].split("\n")
        self.assertEqual(lines[:2], ["*Beta planning*", "2026-11-30 10:00"])
        self.assertIn("The team agreed to *ship the beta on Friday* and to keep _one_ week for fixes.", lines)
        self.assertIn("*Decisions*", lines)
        self.assertIn("• Ship the beta on Friday.", lines)
        self.assertIn("☐ Write the release notes", lines)
        self.assertIn("  by Thursday", lines)
        self.assertIn("☑ Book the review room", lines)
        self.assertNotIn("Summarised by", body["text"])
        self.assertNoToken(p.stdout, p.stderr)

    def test_the_transcript_is_never_sent(self):
        self.send(SUMMARY)
        self.rig.people("Heliotrope = U0FAKEPPL01\n")
        self.send(SUMMARY)
        p = self.rig.run("--preview", str(self.rig.meeting()))
        self.assertEqual(len(self.rig.slack.requests), 2)
        for text in (*(r["raw"] for r in self.rig.slack.requests), p.stdout):
            for word in TRANSCRIPT_WORDS.split():
                self.assertNotIn(word, text)
            self.assertNotIn("U0FAKEPPL01", text)      # (the transcript's word as a mention would be its ID)
            self.assertNotIn("Fine by me", text)

    def test_the_short_version_is_sent_when_there_is_one(self):
        self.send(SUMMARY + "\n<!-- bmeet:short -->\n\n#### Short version\n\n- Beta ships on Friday.\n")
        text = self.rig.slack.posts()[0]["text"]
        self.assertIn("• Beta ships on Friday.", text)
        self.assertIn("*Beta planning*", text)
        self.assertNotIn("Keep the old export", text)
        self.assertNotIn("bmeet:short", text)

    def test_the_whole_summary_is_sent_when_there_is_no_short_version(self):
        self.send(SUMMARY)
        text = self.rig.slack.posts()[0]["text"]
        for line in ("• Keep the old export for one more release.", "☐ Write the release notes", "*Overview*"):
            self.assertIn(line, text)

    def test_an_empty_short_version_counts_as_none(self):
        self.send(SUMMARY + "\n<!-- bmeet:short -->\n\n\n")
        text = self.rig.slack.posts()[0]["text"]
        for line in ("• Keep the old export for one more release.", "☐ Write the release notes", "*Overview*"):
            self.assertIn(line, text)
        self.assertNotIn("bmeet:short", text)

    def test_a_table_arrives_as_its_rows(self):
        self.send("| Who | What | When |\n|:---|---|---:|\n| Person 1 | notes | Friday |\n")
        lines = self.rig.slack.posts()[0]["text"].split("\n")
        self.assertIn("Who | What | When", lines)
        self.assertIn("Person 1 | notes | Friday", lines)
        self.assertFalse([x for x in lines if "---" in x])

    def test_no_text_in_a_meeting_can_notify_anyone_or_hide_a_link(self):
        loud = ("Hi @channel, @here and @everyone and @Channel. Specials: <!here> <!channel> <!everyone> "
                "<!subteam^S0FAKEGRP1> <@U0FAKEEVE01> <@W0FAKEEVE02|eve> <#C0FAKEOTHER> "
                "<https://phish.example/login|the plan> <mailto:someone@example.com|mail> "
                "and [docs](https://example.com/a?b=1&c=<2>) & `code <!here>`")
        self.send(f"#### Notes <!here>\n\n{loud}\n\n- [ ] @here check <@U0FAKEEVE01>\n")
        body = self.rig.slack.posts()[0]
        text = body["text"]
        self.assertNotIn("<", text)
        self.assertNotIn(">", text.replace("\n>", "\n"))
        self.assertIsNone(re.search(r"@(channel|here|everyone)\b", text, re.I))
        self.assertIn("&lt;!here&gt;", text)
        self.assertIn("&lt;https://phish.example/login|the plan&gt;", text)    # (the address shows)
        self.assertIn("&amp;", text)
        self.assertFalse(body.get("link_names", False))

    def test_a_web_address_stays_as_written_and_a_link_shows_where_it_goes(self):
        self.send("See https://example.com/notes?a=1 and [docs](https://alt.example/a) and [](https://alt.example/b).\n")
        body = self.rig.slack.posts()[0]
        self.assertIn("See https://example.com/notes?a=1 and docs (https://alt.example/a) and https://alt.example/b.",
                      body["text"])
        # (Slack makes a web address clickable as it does in any message; no preview of it is shown)
        self.assertNotIn("parse", body)
        self.assertEqual((body["unfurl_links"], body["unfurl_media"]), (False, False))

    def test_a_listed_name_becomes_a_mention_only_as_a_whole_word(self):
        self.rig.people("# who to mention\nAnna = U0FAKEANNA1\nBen Carter = U0FAKEBEN01   # the lead\n"
                        "Ben C. = U0FAKEBEN01\n")
        self.send("- [ ] Anna: ask Ben Carter, then Ben C. Annabel, Anna-Maria, JoAnna, anna, Ben and "
                  "Carter stay as they are. Thanks to Anna's team. `Anna` and https://example.com/Anna too.\n")
        text = self.rig.slack.posts()[0]["text"]
        self.assertIn("☐ <@U0FAKEANNA1>: ask <@U0FAKEBEN01>, then <@U0FAKEBEN01> Annabel, Anna-Maria, JoAnna, "
                      "anna, Ben and Carter stay as they are. Thanks to <@U0FAKEANNA1>'s team. `Anna` and "
                      "https://example.com/Anna too.", text)
        self.assertEqual(len(re.findall(r"<@", text)), 4)
        p = self.rig.run("--preview", str(self.rig.meetings / "2026-11-30_1000-meeting.md"))
        self.assertIn("☐ @Anna: ask @Ben Carter, then @Ben C. Annabel", p.stdout)

    def test_a_combining_mark_or_a_joiner_next_to_a_name_makes_another_word(self):
        self.rig.people("Cafe = U0FAKECAFE1\nAnna = U0FAKEANNA1\n")
        self.send("Cafe\u0301 opens, e\u0301Anna and Anna\u0308 too; Anna\u200dBen, Ben\u200dAnna, Anna\u2060x, "
                  "Anna\u200cx, x\u200cCafe. Cafe and Anna stay mentioned.\n")
        text = self.rig.slack.posts()[0]["text"]
        self.assertIn("Cafe\u0301 opens, e\u0301Anna and Anna\u0308 too; Anna\u200dBen, Ben\u200dAnna, Anna\u2060x, "
                      "Anna\u200cx, x\u200cCafe. <@U0FAKECAFE1> and <@U0FAKEANNA1> stay mentioned.", text)
        self.assertEqual(len(re.findall(r"<@", text)), 2)

    def test_no_mentions_sends_none(self):
        self.rig.people("Anna = U0FAKEANNA1\n")
        self.send("Anna writes the notes.\n", "--no-mentions")
        text = self.rig.slack.posts()[0]["text"]
        self.assertIn("Anna writes the notes.", text)
        self.assertNotIn("<@", text)

    def test_a_malformed_people_file_mentions_only_its_good_lines_and_check_names_the_rest(self):
        self.rig.people("Anna U0FAKEANNA1\nBen = C0FAKECHAN1\n= U0FAKE00001\nDana = U0FAKEDANA1\n"
                        "Eve = U0FAKEEVE001\nEve = U0FAKEEVE002\nGus = U0FAKEGUS01 extra\n\n# fine\n")
        self.send("Anna, Ben, Dana, Eve and Gus met.\n")
        text = self.rig.slack.posts()[0]["text"]
        self.assertIn("Anna, Ben, <@U0FAKEDANA1>, Eve and Gus met.", text)
        detail = self.rig.check()["detail"]
        self.assertIn("slack-people: skipped, not Name = MEMBERID: line 1, 2, 3, 7", detail)
        self.assertIn("slack-people: Eve is listed for two members and is not mentioned", detail)
        self.assertEqual(len(self.rig.slack.requests), 1)      # (--check asked nobody)

    def test_a_long_follow_up_continues_in_its_thread_in_order(self):
        lines = [f"- Point {n:03d}: " + " ".join(f"w{n}x{k}" for k in range(28)) for n in range(70)]
        p = self.rig.run(str(self.rig.meeting(meeting_text("\n".join(lines) + "\n"))), "--to", ME)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("continued in its thread", p.stdout)
        posts = self.rig.slack.posts()
        self.assertGreaterEqual(len(posts), 3)
        self.assertEqual(posts[0]["channel"], ME)
        self.assertNotIn("thread_ts", posts[0])
        for post in posts[1:]:       # (replies go to the direct message Slack answered with, under the first)
            self.assertEqual((post["channel"], post["thread_ts"]), ("D0FAKEDM001", "1700000000.000001"))
        for post in posts:
            self.assertLessEqual(len(post["text"]), 4000)
        joined = "\n".join(post["text"] for post in posts).split("\n")
        self.assertEqual([x for x in joined if x.startswith("• Point")], ["• " + x[2:] for x in lines])

    def test_no_part_is_longer_than_the_limit_or_empty_whatever_its_code_blocks(self):
        mod = load_tool()
        limit = mod.PART_CHARS
        for n in range(limit - 24, limit + 2):
            for lines in (["*T*", "", "```", "x" * n, "```", "after"], ["*T*", "y" * (n - 8), "```", "z", "```"],
                          ["*T*", "```", "a" * (n // 2), "b" * (n // 2), "c" * (n // 3), "```", "d"],
                          ["*T*", "```", "e" * n, "", "```"]):
                message = mod.Message({})
                parts = message.parts(lines)
                for part in parts:
                    rows = part.split("\n")
                    self.assertLessEqual(len(message.sent(part)), limit, n)
                    self.assertTrue(any(r.strip() and r != "```" for r in rows), (n, part[:40]))
                    self.assertEqual(rows.count("```") % 2, 0, (n, part[:40]))
                    self.assertNotIn("```\n```", part, n)       # (no empty code block where a part ends)
                said = "".join(r for part in parts for r in part.split("\n") if r != "```")
                self.assertEqual(said, "".join(r for r in lines if r != "```"), n)
        code = "```\n" + "q" * (limit - 4) + "\n```\n"
        self.send(code + "Done.\n")
        posts = self.rig.slack.posts()
        self.assertGreaterEqual(len(posts), 2)
        for post in posts:
            self.assertLessEqual(len(post["text"]), limit)
            self.assertNotRegex(post["text"], r"\A(\s|```)*\Z")
        self.assertIn("q" * (limit - 8), self.sent_text())

    def test_a_line_longer_than_a_message_is_broken_not_cut(self):
        words = [f"word{k}" for k in range(1500)]
        self.send(" ".join(words) + "\n")
        posts = self.rig.slack.posts()
        self.assertGreaterEqual(len(posts), 3)
        self.assertEqual(" ".join(post["text"] for post in posts).split()[4:], words)    # (after the title and date)

    def test_a_token_written_in_the_meeting_is_neither_sent_nor_previewed(self):
        written = (TOKEN, "xapp-1-A0FAKEAPP01-not-a-real-token", "xoxe.xoxp-1-not-a-real-token-either",
                   "xwfp-not-a-real-token-at-all", "xoxa-2-not-a-real-token")
        path = self.rig.meeting(meeting_text(f"- The keys {written[1]} and {written[2]} were pasted by mistake.\n"
                                             f"- So were {written[3]}, {written[4]} and ({TOKEN}).\n",
                                             title=f"Keys {TOKEN} check"))
        preview = self.rig.run("--preview", str(path))
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertEqual(self.rig.slack.requests, [])
        p = self.rig.run(str(path), "--to", CHANNEL)
        self.assertEqual(p.returncode, 0, p.stderr)
        [request] = self.rig.slack.requests
        sent = request["body"]["text"]
        self.assertEqual(self.rig.run("--preview", str(path)).stdout, preview.stdout)
        for text in (preview.stdout, request["raw"]):
            self.assertNotIn("not-a-real-token", text)
        self.assertEqual(preview.stdout.rstrip("\n"), sent)       # (the preview is still what is sent)
        self.assertEqual(sent.count("(token)"), 6)
        self.assertIn("*Keys (token) check*", sent)
        self.assertIn("• So were (token), (token) and ((token)).", sent)

    def test_preview_prints_the_message_with_no_request_and_no_token_read(self):
        self.rig.people("Anna = U0FAKEANNA1\n")
        os.chmod(self.rig.data / "bmeet/keys/slack", 0o644)    # (reading it now would be refused)
        path = self.rig.meeting(meeting_text("Anna & Ben: <!here> **done**\n"))
        p = self.rig.run("--preview", str(path))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout, "*Beta planning*\n2026-11-30 10:00\n\n@Anna & Ben: <!here> *done*\n")
        self.assertEqual(self.rig.slack.requests, [])
        self.assertNoToken(p.stdout, p.stderr)
        mod = load_tool()        # (and where the token is kept, on either system, nothing is even looked at)
        os.chmod(self.rig.data / "bmeet/keys/slack", 0o600)
        looked: list[str] = []

        def key_file():
            looked.append("key file")
            return self.rig.data / "bmeet/keys/slack"
        for mac in (True, False):
            with patch.dict(os.environ, self.rig.env, clear=True), patch.object(mod, "MAC", mac), \
                    patch.object(mod, "_security", side_effect=lambda *a, **k: looked.append("security")), \
                    patch.object(mod, "key_file", key_file), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(mod.main(["--preview", str(path)]), 0)
            self.assertEqual(out.getvalue(), p.stdout)
        self.assertEqual(looked, [])


# ============================================================================ where it goes, and why not

class SendTests(RigCase):
    def setUp(self):
        super().setUp()
        self.rig.ready()
        self.path = str(self.rig.meeting())

    def refused(self, error: str, status: int = 200, dest: str = CHANNEL, **extra) -> str:
        self.rig.slack.script["chat.postMessage"] = [(status, {"ok": False, "error": error, **extra}, {})]
        p = self.rig.run(self.path, "--to", dest)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(p.stdout, "")
        self.assertEqual(len(p.stderr.strip().splitlines()), 1, p.stderr)
        self.assertNoToken(p.stdout, p.stderr)
        return p.stderr

    def test_a_channel_link_or_a_member_id_is_where_it_goes(self):
        for dest, channel in (("https://example-team.slack.com/archives/C0FAKECHAN1", CHANNEL),
                              ("https://app.slack.com/client/T0FAKETEAM1/C0FAKECHAN2", "C0FAKECHAN2"),
                              ("G0FAKEGROUP", "G0FAKEGROUP"), ("W0FAKEPERS1", "W0FAKEPERS1")):
            p = self.rig.run(self.path, "--to", dest)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(self.rig.slack.posts()[-1]["channel"], channel)
            self.assertIn(f"Sent to {channel} in Slack", p.stdout)
        sent = self.rig.sent_log()
        self.assertEqual([(e["file"], e["to"], e["kind"]) for e in sent][:1],
                         [("2026-11-30_1000-meeting.md", CHANNEL, "asked")])

    def test_anything_else_is_refused_before_any_network_use(self):
        for dest in ("#general", "general", "@anna", "C0FAKE", "C0FAKECHAN1 C0FAKECHAN2", "c0fakechan1",
                     "https://phish.example/archives/C0FAKECHAN1", "http://example.slack.com/archives/C0FAKECHAN1",
                     "https://example.slack.com.phish.example/archives/C0FAKECHAN1",
                     "https://example.slack.com/archives/U0FAKEANNA1", "https://example.slack.com/team/U0FAKEANNA1", "",
                     "https://[example.slack.com/archives/C0FAKECHAN1", "https://[::1/archives/C0FAKECHAN1",
                     "https://example.slack.com]/archives/C0FAKECHAN1"):
            p = self.rig.run(self.path, "--to", dest)
            self.assertEqual(p.returncode, 1, dest)
            self.assertEqual(len(p.stderr.strip().splitlines()), 1, p.stderr)
            self.assertIn("is not a Slack channel or member ID, nor a channel's link", p.stderr, dest)
        self.assertEqual(self.rig.slack.requests, [])

    def test_a_link_to_a_message_or_a_thread_is_refused_before_any_network_use(self):
        team = "https://example-team.slack.com/archives/C0FAKECHAN1"
        for dest in (team + "/p1700000000000100", team + "/p1700000000000100?thread_ts=1700000000.000050&cid=C0FAKECHAN1",
                     team + "?thread_ts=1700000000.000050", team + "/anything",
                     "https://app.slack.com/client/T0FAKETEAM1/C0FAKECHAN2/thread/C0FAKECHAN2-1700000000.000050",
                     "https://app.slack.com/client/T0FAKETEAM1/C0FAKECHAN2/details"):
            p = self.rig.run(self.path, "--to", dest)
            self.assertEqual(p.returncode, 1, dest)
            self.assertEqual(len(p.stderr.strip().splitlines()), 1, p.stderr)
            self.assertIn("is a link to a message, not to a channel: copy the channel's link", p.stderr, dest)
        self.assertEqual(self.rig.slack.requests, [])

    def test_a_channel_link_is_taken_only_in_its_two_exact_forms(self):
        team = "https://example-team.slack.com/archives/C0FAKECHAN1"
        client = "https://app.slack.com/client/T0FAKETEAM1/C0FAKECHAN2"
        for dest, channel in ((team + "/", CHANNEL), ("https://EXAMPLE-TEAM.Slack.COM/archives/C0FAKECHAN1", CHANNEL),
                              ("https://slack.com/archives/C0FAKECHAN1", CHANNEL), (client + "/", "C0FAKECHAN2"),
                              ("https://APP.SLACK.COM/client/T0FAKETEAM1/C0FAKECHAN2", "C0FAKECHAN2")):
            p = self.rig.run(self.path, "--to", dest)
            self.assertEqual(p.returncode, 0, (dest, p.stderr))
            self.assertEqual(self.rig.slack.posts()[-1]["channel"], channel)
        self.rig.slack.requests.clear()
        for dest in (team + "?thread_ts=", team + "?", team + "?cid=C0FAKECHAN1", team + "#", team + "#thread",
                     team + "//", client + "?", client + "#x", client + "//",
                     "https://user@example-team.slack.com/archives/C0FAKECHAN1",
                     "https://example-team.slack.com:443/archives/C0FAKECHAN1",
                     "https://example-team.slack.com:8443/archives/C0FAKECHAN1",
                     "https://example-team.slack.com//archives/C0FAKECHAN1",
                     "https://example-team.slack.com/archives//C0FAKECHAN1",
                     "https://example-team.slack.com/arch\tives/C0FAKECHAN1",
                     "https://example-team.slack.com/archives/ C0FAKECHAN1",
                     "https://t\u00e9st.slack.com/archives/C0FAKECHAN1",
                     "https://example-team.slack.com./archives/C0FAKECHAN1",
                     "https://.slack.com/archives/C0FAKECHAN1",
                     "https://example-team.slack.com/client/T0FAKETEAM1/C0FAKECHAN2",
                     "https://app.slack.com/client/t0faketeam1/C0FAKECHAN2",
                     "https://app.slack.com/client/C0FAKECHAN2", "https://app.slack.com/client//C0FAKECHAN2",
                     "https://app.slack.com/client/T0FAKETEAM1//C0FAKECHAN2",
                     "https://example-team.slack.com/archives/C0FAKECHAN1%2Fp1700000000000100",
                     "HTTPS://example-team.slack.com/archives/C0FAKECHAN1"):
            p = self.rig.run(self.path, "--to", dest)
            self.assertEqual(p.returncode, 1, dest)
            self.assertEqual(len(p.stderr.strip().splitlines()), 1, (dest, p.stderr))
            self.assertRegex(p.stderr, r"(is a link to a message, not to a channel|is not a Slack channel or member ID, "
                                       r"nor a channel's link): copy", dest)
        self.assertEqual(self.rig.slack.requests, [])

    def test_slack_answers_become_reasons_a_person_can_act_on(self):
        self.assertIn("the BMeet app is not in C0FAKECHAN1: add it to the channel", self.refused("not_in_channel"))
        self.assertIn("Slack has no C0FAKECHAN1 that the app can see", self.refused("channel_not_found"))
        self.assertIn("C0FAKECHAN1 is archived", self.refused("is_archived"))
        for error in ("invalid_auth", "token_revoked", "account_inactive", "not_authed"):
            self.assertIn("Slack refused the token, or it was revoked: make a new one and save it in the settings "
                          "files (docs/slack.md)", self.refused(error))
        self.assertIn("lacks the chat:write permission: add it under OAuth & Permissions",
                      self.refused("missing_scope", needed="chat:write", provided="users:read"))
        self.assertIn("Messages tab is off", self.refused("messages_tab_disabled", dest=ME))
        self.assertIn("Slack refused the message: posting_to_general_channel_denied",
                      self.refused("posting_to_general_channel_denied"))

    def test_slack_asking_to_slow_down_is_waited_for_once(self):
        slow = (429, {"ok": False, "error": "ratelimited"}, {"Retry-After": "0"})
        self.rig.slack.script["chat.postMessage"] = [slow]
        p = self.rig.run(self.path, "--to", CHANNEL)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(self.rig.slack.posts()), 2)
        self.rig.slack.requests.clear()
        self.rig.slack.script["chat.postMessage"] = [slow, slow, slow]
        p = self.rig.run(self.path, "--to", CHANNEL)
        self.assertEqual(len(self.rig.slack.posts()), 2)
        self.assertIn("Slack asks to slow down: try again in 0 s", p.stderr)
        self.rig.slack.requests.clear()
        self.rig.slack.script["chat.postMessage"] = [(429, {"ok": False, "error": "ratelimited"}, {"Retry-After": "45"})]
        p = self.rig.run(self.path, "--to", CHANNEL)
        self.assertEqual(len(self.rig.slack.posts()), 1)      # (longer than 30 s: not waited for)
        self.assertIn("Slack asks to slow down: try again in 45 s", p.stderr)

    def test_the_wait_is_as_long_as_slack_says_and_at_most_30_seconds(self):
        mod = load_tool()
        ok = {"ok": True, "channel": CHANNEL, "ts": "1700000000.000001"}
        for after, slept in (("7", [7]), ("30", [30]), ("31", []), (None, [1])):
            with patch.object(mod, "call", side_effect=[mod.Refused("ratelimited", {}, after), ok, ok]), \
                    patch.object(mod.time, "sleep") as sleep:
                try:
                    mod.call_once_more("chat.postMessage", TOKEN, {})
                except mod.Refused:
                    pass
            self.assertEqual([c.args[0] for c in sleep.call_args_list], slept, after)

    def test_no_network_and_an_unchecked_certificate_are_said_plainly(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            closed = f"http://127.0.0.1:{s.getsockname()[1]}"
        p = self.rig.run(self.path, "--to", CHANNEL, env={"BMEET_SLACK_API_BASE": closed})
        self.assertEqual(p.returncode, 1)
        self.assertIn("127.0.0.1 cannot be reached: check the network connection", p.stderr)
        mod = load_tool()
        bad = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer certificate")
        bad.verify_message = "unable to get local issuer certificate"
        with patch.dict(os.environ, {"HOME": str(self.rig.home), **PROXIES}, clear=True), \
                patch("urllib.request.OpenerDirector.open", side_effect=urllib.error.URLError(bad)):
            with self.assertRaises(mod.Fail) as caught:
                mod.call("auth.test", TOKEN, {})
        self.assertEqual(caught.exception.english(),
                         "the certificate of slack.com could not be checked: unable to get local issuer certificate")
        bad.verify_message = f"made up\nsecond line {TOKEN}"
        with patch.dict(os.environ, {"HOME": str(self.rig.home), **PROXIES}, clear=True), \
                patch("urllib.request.OpenerDirector.open", side_effect=urllib.error.URLError(bad)):
            with self.assertRaises(mod.Fail) as caught:
                mod.call("auth.test", TOKEN, {})
        self.assertEqual(caught.exception.english(),
                         "the certificate of slack.com could not be checked: made up second line (token)")

    def test_slacks_certificate_and_its_name_are_checked(self):
        mod = load_tool()
        handlers: list = []
        real = urllib.request.build_opener

        def build_opener(*given):
            handlers.extend(given)
            return real(*given)
        with patch.dict(os.environ, self.rig.env, clear=True), \
                patch.object(mod.urllib.request, "build_opener", build_opener):
            self.assertTrue(mod.call("auth.test", TOKEN, {})["ok"])
        [https] = [h for h in handlers if isinstance(h, urllib.request.HTTPSHandler)]
        self.assertEqual(https._context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(https._context.check_hostname)
        self.assertEqual(len(self.rig.slack.requests), 1)

    def test_a_redirect_is_not_followed_with_the_token(self):
        elsewhere = FakeSlack()
        self.addCleanup(elsewhere.close)
        self.rig.slack.script["chat.postMessage"] = [(302, {}, {"Location": elsewhere.base + "/api/chat.postMessage"})]
        p = self.rig.run(self.path, "--to", CHANNEL)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(elsewhere.requests, [])
        self.assertIn("127.0.0.1 failed: HTTP 302", p.stderr)

    def test_a_follow_up_that_stops_half_way_says_how_much_arrived(self):
        long = "\n".join(f"- Point {n}: " + "text " * 40 for n in range(60))
        path = str(self.rig.meeting(meeting_text(long)))
        self.rig.slack.script["chat.postMessage"] = [
            (200, {"ok": True, "channel": CHANNEL, "ts": "1700000000.000001"}, {}),
            (200, {"ok": False, "error": "channel_not_found"}, {})]
        p = self.rig.run(path, "--to", CHANNEL)
        self.assertEqual(p.returncode, 1)
        self.assertRegex(p.stderr, r"only 1 of \d+ parts arrived in C0FAKECHAN1: Slack has no C0FAKECHAN1")
        self.assertEqual(len(self.rig.slack.posts()), 2)

    def test_replies_go_only_where_the_first_part_went(self):
        long = "\n".join(f"- Point {n}: " + "text " * 40 for n in range(60))
        path = str(self.rig.meeting(meeting_text(long)))
        first = "1700000000.000001"
        for dest, answer in ((CHANNEL, {"channel": CHANNEL}), (CHANNEL, {"channel": CHANNEL, "ts": ""}),
                             (ME, {"channel": "C0FAKEOTHER", "ts": first}), (ME, {"channel": ME, "ts": first}),
                             (ME, {"ts": first}), (ME, {"channel": "D0FAKEDM001"})):
            self.rig.slack.requests.clear()
            self.rig.slack.script["chat.postMessage"] = [(200, {"ok": True, **answer}, {})]
            p = self.rig.run(path, "--to", dest)
            self.assertEqual(p.returncode, 1, answer)
            total = re.search(r"only 1 of (\d+) parts arrived", p.stderr)
            self.assertIsNotNone(total, p.stderr)
            self.assertIn(f"Slack's answer did not say where the first part is, so the other {int(total[1]) - 1} were "
                          f"not sent", p.stderr)
            self.assertEqual(len(self.rig.slack.posts()), 1, answer)
        self.rig.slack.requests.clear()      # (to a channel: the rest to that channel, whatever the answer says)
        self.rig.slack.script["chat.postMessage"] = [(200, {"ok": True, "channel": "C0FAKEOTHER", "ts": first}, {})]
        self.assertEqual(self.rig.run(path, "--to", CHANNEL).returncode, 0)
        posts = self.rig.slack.posts()
        self.assertGreater(len(posts), 1)
        self.assertEqual({(x["channel"], x.get("thread_ts")) for x in posts[1:]}, {(CHANNEL, first)})

    def test_a_ts_not_in_slacks_form_stops_the_thread_like_a_missing_one(self):
        path = str(self.rig.meeting(meeting_text("\n".join(f"- Point {n}: " + "text " * 40 for n in range(60)))))
        for ts in ("bad!", "1700000000", "1700000000.", ".000001", "1700000000.000001x", " 1700000000.000001",
                   "1.2.3", 1700000000.000001):
            self.rig.slack.requests.clear()
            self.rig.slack.script["chat.postMessage"] = [(200, {"ok": True, "channel": CHANNEL, "ts": ts}, {})]
            p = self.rig.run(path, "--to", CHANNEL)
            self.assertEqual(p.returncode, 1, ts)
            self.assertIn("Slack's answer did not say where the first part is, so the other", p.stderr, ts)
            self.assertEqual(len(self.rig.slack.posts()), 1, ts)

    def test_a_file_without_a_summary_is_refused(self):
        path = self.rig.meeting(meeting_text().split("## Summary")[0] + "## Transcript\n\n### You\n\n*[00:00:01]* Hi.\n")
        p = self.rig.run(str(path), "--to", CHANNEL)
        self.assertEqual((p.returncode, p.stderr.strip()), (1, "bmeet-slack: the file has no summary"))
        self.assertEqual(self.rig.slack.requests, [])


# ============================================================================ the token

class TokenTests(RigCase):
    def test_a_bot_token_is_kept_in_a_file_only_its_owner_reads(self):
        self.rig.set("slack", "on")
        self.assertFalse(self.rig.check()["token"])
        p = self.rig.run("--set-token", stdin=TOKEN + "\n")
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))
        key = self.rig.data / "bmeet/keys/slack"
        self.assertEqual(key.read_text().strip(), TOKEN)
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(key.parent.stat().st_mode), 0o700)
        self.assertTrue(self.rig.check()["token"])
        self.assertEqual(self.rig.run("--remove-token").returncode, 0)
        self.assertFalse(key.exists())
        self.assertFalse(self.rig.check()["token"])

    def test_a_key_folder_that_others_could_open_is_closed_when_a_token_is_saved(self):
        keys = self.rig.data / "bmeet/keys"
        keys.mkdir(parents=True)
        keys.chmod(0o755)
        self.rig.set("slack", "on")
        self.assertEqual(self.rig.run("--set-token", stdin=TOKEN + "\n").returncode, 0)
        self.assertEqual(stat.S_IMODE(keys.stat().st_mode), 0o700)

    def test_a_personal_or_a_malformed_token_is_refused(self):
        for token, why in ((PERSONAL, "that is a personal token (xoxp-): BMeet would write as you"),
                           ("xoxa-not-a-real-token-only-for-tests", "that is not a bot token"),
                           ("xoxe.xoxb-not-a-real-token-only-for-tests", "that is a rotating token, which BMeet does not support: make a new Slack app "
                                                          "without token rotation"),
                           ("xoxb-short", "that does not look like a Slack bot token"),
                           ("xoxb-not a real token only for tests", "that does not look like a Slack bot token"),
                           ("hello", "that does not look like a Slack bot token"), ("", "does not look like")):
            p = self.rig.run("--set-token", stdin=token + "\n")
            self.assertEqual(p.returncode, 1, token)
            self.assertIn(why, p.stderr)
            self.assertNotIn("not-a-real-token", p.stderr)
        self.assertFalse((self.rig.data / "bmeet/keys/slack").exists())

    def test_the_token_is_in_no_output_log_or_notification(self):
        self.rig.ready(me=ME)
        self.rig.set("slack-auto", "on")
        path = str(self.rig.meeting())
        outputs = []
        for error in ("invalid_auth", "missing_scope", "not_in_channel"):
            self.rig.slack.script["chat.postMessage"] = [(200, {"ok": False, "error": error}, {})]
            p = self.rig.run(path, "--to", CHANNEL)
            outputs += [p.stdout, p.stderr]
        self.rig.slack.script["chat.postMessage"] = [(200, {"ok": False, "error": "invalid_auth"}, {})]
        p = self.rig.run("--auto", path)
        outputs += [p.stdout, p.stderr]
        self.assertEqual(len(self.rig.notifications()), 1)
        for args in (["--check", "--json"], ["--check", "--test"], ["--preview", path]):
            p = self.rig.run(*args)
            outputs += [p.stdout, p.stderr]
        self.assertNoToken(*outputs)

    def test_the_token_never_comes_from_the_command_line(self):
        for args in (["--set-token", TOKEN], ["--set-token=" + TOKEN]):
            p = self.rig.run(*args, stdin=TOKEN + "\n")
            self.assertEqual(p.returncode, 2, p.stderr)
            self.assertFalse((self.rig.data / "bmeet/keys/slack").exists())
            self.assertNoToken(p.stdout, p.stderr)

    def test_a_saved_token_that_is_damaged_is_never_used(self):
        self.rig.set("slack", "on")
        key = self.rig.data / "bmeet/keys/slack"
        key.parent.mkdir(parents=True, mode=0o700)
        path = str(self.rig.meeting())
        elsewhere = self.rig.root / "elsewhere"
        for kind in ("a line break inside", "a folder", "a link", "a pipe"):
            if key.is_dir() and not key.is_symlink():
                key.rmdir()
            elif os.path.lexists(key):
                key.unlink()
            if kind == "a line break inside":
                key.write_text(TOKEN[:20] + "\n" + TOKEN[20:] + "\n")
                key.chmod(0o600)
            elif kind == "a folder":
                key.mkdir()
            elif kind == "a link":
                elsewhere.write_text(TOKEN + "\n")
                elsewhere.chmod(0o600)
                key.symlink_to(elsewhere)
            else:
                os.mkfifo(key, 0o600)
            for args in ([path, "--to", CHANNEL], ["--check", "--test"]):
                p = self.rig.run(*args)
                self.assertNotIn("Traceback", p.stderr, kind)
                self.assertIn("the saved Slack token is damaged: save it again in", p.stdout + p.stderr, kind)
                self.assertNoToken(p.stdout, p.stderr)
        self.assertEqual(self.rig.slack.requests, [])

    def test_a_key_file_too_long_for_a_token_or_blank_is_damaged(self):
        self.rig.set("slack", "on")
        key = self.rig.data / "bmeet/keys/slack"
        key.parent.mkdir(parents=True, mode=0o700)
        path = str(self.rig.meeting())
        for text in (TOKEN + " " * 4096 + "\nnot part of a token\n", TOKEN + "\n" + " " * 400 + "\n", "", "\n  \n"):
            key.write_text(text)
            key.chmod(0o600)
            for args in ([path, "--to", CHANNEL], ["--check", "--test"]):
                p = self.rig.run(*args)
                self.assertNotIn("Traceback", p.stderr)
                self.assertIn("the saved Slack token is damaged: save it again in", p.stdout + p.stderr, len(text))
                self.assertNoToken(p.stdout, p.stderr)
        self.assertEqual(self.rig.slack.requests, [])
        key.write_text(TOKEN + "\n")            # (the same file with the token alone is taken)
        self.assertEqual(self.rig.run(path, "--to", CHANNEL).returncode, 0)
        self.assertEqual(len(self.rig.slack.posts()), 1)

    def test_every_text_goes_out_through_one_function_that_takes_the_token_out(self):
        mod = load_tool()
        odd = "Qq7-made-up-secret"          # (not shaped like a token: only its exact text can be known)
        mod.SAVED.append(odd)
        self.assertEqual(mod.clean(f"a {odd}\nb\tc  {TOKEN}\x1b[0m d\u2028e"), "a (token) b c (token) [0m d e")
        cut = mod.short("x " * 36 + TOKEN, 80)              # (shortened after the token is out, not before)
        self.assertEqual(cut, "x " * 36 + "(token)")

    def test_what_slack_or_a_file_name_holds_is_never_said_as_it_is(self):
        self.rig.ready()
        path = str(self.rig.meeting())
        for answer in ({"error": f"made up\nsecond line {TOKEN}"}, {"error": TOKEN}, {"error": "Not A Code"},
                       {"error": "missing_scope", "needed": "chat:write\nmade up"},
                       {"error": "missing_scope", "needed": TOKEN}):
            self.rig.slack.script["chat.postMessage"] = [(200, {"ok": False, **answer}, {})]
            p = self.rig.run(path, "--to", CHANNEL)
            self.assertEqual((p.returncode, p.stderr), (1, "bmeet-slack: Slack gave an answer BMeet does not know\n"),
                             answer)
        team = (200, {"ok": True, "team": f"Example\nTeam {TOKEN}", "bot_id": "B0FAKEBOT01"}, {})
        self.rig.slack.script["auth.test"] = [team, team]
        result = self.rig.check("--test")
        self.assertEqual(result["workspace"], "Example Team (token)")
        p = self.rig.run("--check", "--test")
        self.assertEqual(len(p.stdout.splitlines()), 5, p.stdout)
        self.assertIn("workspace:  Example Team (token)", p.stdout)
        self.rig.set("slack-me", TOKEN)
        mine = self.rig.check()
        self.assertIsNone(mine["me"])
        self.assertFalse(mine["ready"])
        self.assertIn("slack-me is not a member ID", mine["detail"])
        self.rig.set("slack-me", ME)          # (the test's own setting held the token, not the tool's writing)
        self.assertNoToken(p.stdout, p.stderr, json.dumps(result), json.dumps(mine))
        self.rig.set("slack-auto", "on")
        named = self.rig.meeting(name=f"2026-11-30_1000-{TOKEN}.md")
        self.assertEqual(self.rig.run("--auto", str(named)).returncode, 0)
        self.rig.slack.script["chat.postMessage"] = [(200, {"ok": False, "error": "token_revoked"}, {})]
        named = self.rig.meeting(name=f"2026-12-01_0900-{TOKEN}.md")
        p = self.rig.run("--auto", str(named))
        self.assertEqual(p.returncode, 1)
        self.assertEqual(len(self.rig.notifications()), 1)
        # (slack.json keeps the file's exact name, which is the meeting; only what is shown is cleaned)
        self.assertEqual([e["file"] for e in self.rig.sent_log()], [f"2026-11-30_1000-{TOKEN}.md"])
        (self.rig.data / "bmeet/slack.json").unlink()
        self.assertNoToken(p.stdout, p.stderr)     # (and in the notification: everything else written)

    def test_no_command_ends_in_a_traceback_or_says_what_an_error_held(self):
        self.rig.ready(me=ME)
        self.rig.set("slack-auto", "on")
        path = str(self.rig.meeting())
        mod = load_tool()
        boom = RuntimeError(f"made-up failure with {TOKEN} in it")

        def run(args, *more):
            with patch.dict(os.environ, self.rig.env, clear=True), patch.object(mod, "follow_up", side_effect=boom), \
                    patch.object(mod, "call", side_effect=boom), contextlib.ExitStack() as stack, \
                    contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                for name, effect in more:
                    stack.enter_context(patch.object(mod, name, side_effect=effect))
                code = mod.main(args)
            self.assertNotIn("made-up", out.getvalue() + err.getvalue())
            return code, err.getvalue()
        for args in ([path, "--to", CHANNEL], ["--auto", path], ["--check", "--test"], ["--preview", path]):
            self.assertEqual(run(args), (1, "bmeet-slack: an unexpected error: RuntimeError\n"), args)
        [note] = self.rig.notifications()
        self.assertEqual(note["body"], "2026-11-30_1000-meeting.md: an unexpected error: RuntimeError")
        code, err = run(["--auto", path], ("show", OSError("made-up: no notifications")))
        self.assertEqual((code, err.splitlines()), (1, ["bmeet-slack: an unexpected error: RuntimeError",
                                                        "bmeet-slack: the notification could not be shown (OSError)"]))
        self.assertEqual(len(self.rig.notifications()), 1)
        self.assertEqual(self.rig.slack.requests, [])


@unittest.skipUnless(sys.platform == "darwin", "the Keychain is a Mac's")
class KeychainTests(RigCase):
    platform = "mac"

    def test_the_token_goes_through_security_without_ever_being_an_argument(self):
        security = self.rig.bin / "security"
        security.write_text(SECURITY_STANDIN.format(python=sys.executable))
        security.chmod(0o755)
        self.rig.env["BMEET_SECURITY"] = str(security)
        self.rig.ready()
        self.assertTrue(self.rig.check()["token"])
        self.assertEqual(self.rig.run(str(self.rig.meeting()), "--to", CHANNEL).returncode, 0)
        self.assertEqual(self.rig.slack.requests[0]["headers"]["authorization"], f"Bearer {TOKEN}")
        calls = [json.loads(x) for x in (self.rig.bin / "calls.jsonl").read_text().splitlines()]
        for call in calls:
            self.assertNotIn(TOKEN, " ".join(call["argv"]))
        [added] = [c for c in calls if c["argv"] == ["-i"]]
        self.assertIn(f"add-generic-password -U -s com.bmeet.bmeet.slack -a bot -w {TOKEN}", added["stdin"])
        read = [c for c in calls if c["argv"][0] == "find-generic-password" and "-w" in c["argv"]]
        self.assertEqual(read[0]["argv"][:5], ["find-generic-password", "-s", "com.bmeet.bmeet.slack", "-a", "bot"])
        self.assertEqual(list(self.rig.data.glob("**/keys")), [])
        self.assertEqual(self.rig.run("--remove-token").returncode, 0)
        self.assertFalse(self.rig.check()["token"])
        security.write_text("#!/bin/sh\nexit 1\n")
        self.assertIn("the token could not be saved in the Keychain", self.rig.run("--set-token", stdin=TOKEN).stderr)

    def standin(self) -> Path:
        security = self.rig.bin / "security"
        security.write_text(SECURITY_STANDIN.format(python=sys.executable))
        security.chmod(0o755)
        self.rig.env["BMEET_SECURITY"] = str(security)
        return security

    def test_a_token_the_keychain_did_not_take_is_not_said_to_be_saved(self):
        self.standin()
        self.rig.ready()
        (self.rig.bin / "add-fails").write_text("")         # (the older token stays in the Keychain)
        newer = TOKEN.replace("not-a-real", "new-and-not-real")
        p = self.rig.run("--set-token", stdin=newer + "\n")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(p.stderr, "bmeet-slack: the token could not be saved in the Keychain\n")
        self.assertNotIn("new-and-not-real", p.stdout + p.stderr)

    def test_a_damaged_token_in_the_keychain_is_never_used(self):
        self.standin()
        self.rig.set("slack", "on")
        (self.rig.bin / "store.json").write_text(json.dumps({"com.bmeet.bmeet.slack/bot": TOKEN[:20] + " " + TOKEN[20:]}))
        p = self.rig.run(str(self.rig.meeting()), "--to", CHANNEL)
        self.assertEqual(p.returncode, 1)
        self.assertIn("the saved Slack token is damaged: save it again in Settings → Sharing", p.stderr)
        self.assertNoToken(p.stdout, p.stderr)
        self.assertEqual(self.rig.slack.requests, [])


# ============================================================================ --auto

class AutoTests(RigCase):
    def setUp(self):
        super().setUp()
        self.rig.ready(me=ME)
        self.rig.set("slack-auto", "on")
        self.path = str(self.rig.meeting())

    def test_nothing_happens_unless_each_switch_is_on(self):
        for name, value in (("slack", "off"), ("slack-auto", "off"), ("slack-me", ""), ("slack-auto", "")):
            self.rig.set("slack", "on")
            self.rig.set("slack-auto", "on")
            self.rig.set("slack-me", ME)
            if value:
                self.rig.set(name, value)
            else:
                (self.rig.config / name).unlink()
            p = self.rig.run("--auto", self.path)
            self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""), name)
        self.assertEqual(self.rig.slack.requests, [])
        self.assertEqual(self.rig.notifications(), [])
        self.assertEqual(sorted(x.name for x in (self.rig.data / "bmeet").iterdir()), ["keys"])

    def test_it_goes_to_slack_me_once_per_meeting(self):
        self.rig.people("Anna = U0FAKEANNA1\n")
        p = self.rig.run("--auto", self.path)
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))
        [post] = self.rig.slack.posts()
        self.assertEqual(post["channel"], ME)
        [entry] = self.rig.sent_log()
        self.assertEqual((entry["file"], entry["to"], entry["kind"]), ("2026-11-30_1000-meeting.md", ME, "auto"))
        self.assertRegex(entry["when"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d")
        self.assertEqual(self.rig.run("--auto", self.path).returncode, 0)
        self.rig.meeting(meeting_text(SUMMARY.replace("Friday", "Monday")))    # (summarised again)
        self.assertEqual(self.rig.run("--auto", self.path).returncode, 0)
        self.assertEqual(len(self.rig.slack.posts()), 1)
        other = self.rig.meeting(name="2026-12-01_0900-meeting.md")
        self.assertEqual(self.rig.run("--auto", str(other)).returncode, 0)
        self.assertEqual(len(self.rig.slack.posts()), 2)
        self.assertEqual(self.rig.run(self.path, "--to", CHANNEL).returncode, 0)    # (asked for: always sent)
        self.assertEqual(len(self.rig.slack.posts()), 3)
        self.assertEqual([e["kind"] for e in self.rig.sent_log()], ["auto", "auto", "asked"])
        self.assertEqual(self.rig.notifications(), [])

    def test_two_automatic_sends_of_one_meeting_at_once_post_it_once(self):
        self.rig.slack.delay = 1.5       # (long enough for both to be past reading slack.json without the lock)
        runs = [subprocess.Popen([sys.executable, "-I", str(TOOL), "--auto", self.path], env=self.rig.env, text=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
        outs = [r.communicate(timeout=120) for r in runs]
        self.assertEqual([r.returncode for r in runs], [0, 0], outs)
        self.assertEqual(len(self.rig.slack.posts()), 1)
        self.assertEqual(len(self.rig.sent_log()), 1)

    def test_a_partial_automatic_send_is_remembered_and_not_sent_again(self):
        long = "\n".join(f"- Point {n}: " + "text " * 40 for n in range(60))
        path = str(self.rig.meeting(meeting_text(long)))
        self.rig.slack.script["chat.postMessage"] = [
            (200, {"ok": True, "channel": "D0FAKEDM001", "ts": "1700000000.000001"}, {}),
            (200, {"ok": False, "error": "channel_not_found"}, {})]
        p = self.rig.run("--auto", path)
        self.assertEqual(p.returncode, 1)
        [note] = self.rig.notifications()
        self.assertIn("only 1 of", note["body"])
        [entry] = self.rig.sent_log()
        self.assertEqual((entry["kind"], entry["parts"], entry["to"]), ("auto", 1, ME))
        self.assertEqual(self.rig.run("--auto", path).returncode, 0)
        self.assertEqual(len(self.rig.slack.posts()), 2)

    def test_two_meetings_whose_file_names_differ_are_two_meetings(self):
        (self.rig.data / "bmeet/slack.json").write_text(json.dumps({"sent": [{"file": "old\tname.md", "x": [1]}]}),
                                                        encoding="utf-8")
        names = ("2026-11-30_1000-same name.md", "2026-11-30_1000-same  name.md", "2026-11-30_1000-same\tname.md")
        paths = [str(self.rig.meeting(name=n)) for n in names]
        for path in paths + paths:
            p = self.rig.run("--auto", path)
            self.assertEqual((p.returncode, p.stderr), (0, ""), path)
        self.assertEqual(len(self.rig.slack.posts()), 3)
        sent = self.rig.sent_log()
        self.assertEqual(sent[0], {"file": "old\tname.md", "x": [1]})     # (kept as it was)
        self.assertEqual([e["file"] for e in sent[1:]], list(names))

    def test_an_answer_that_breaks_off_is_no_network_and_counted_like_any_failure(self):
        path = str(self.rig.meeting(meeting_text("\n".join(f"- Point {n}: " + "text " * 40 for n in range(60)))))
        first = (200, {"ok": True, "channel": "D0FAKEDM001", "ts": "1700000000.000001"}, {})
        broken = (200, {"ok": True, "channel": "D0FAKEDM001", "ts": "1700000000.000002"}, {"Content-Length": "999"})
        self.rig.slack.script["chat.postMessage"] = [first, broken]
        p = self.rig.run(path, "--to", ME)
        self.assertEqual(p.returncode, 1)
        self.assertRegex(p.stderr, r"\Abmeet-slack: only 1 of \d+ parts arrived in U0FAKEME001: 127\.0\.0\.1 cannot be "
                                   r"reached: check the network connection\n\Z")
        self.rig.slack.script["chat.postMessage"] = [first, broken]
        p = self.rig.run("--auto", path)
        self.assertEqual(p.returncode, 1)
        [note] = self.rig.notifications()
        self.assertRegex(note["body"], r"only 1 of \d+ parts arrived in U0FAKEME001: 127\.0\.0\.1 cannot be reached")
        self.assertEqual([(e["kind"], e["parts"]) for e in self.rig.sent_log()], [("asked", 1), ("auto", 1)])
        self.assertEqual(self.rig.run("--auto", path).returncode, 0)      # (part of it arrived: not sent again)
        self.assertEqual(len(self.rig.slack.posts()), 4)

    def test_a_channel_in_slack_me_is_refused_because_automatic_follow_ups_go_to_a_person(self):
        for value in (CHANNEL, "https://example-team.slack.com/archives/C0FAKECHAN1"):
            self.rig.set("slack-me", value)
            p = self.rig.run("--auto", self.path)
            self.assertEqual(p.returncode, 1)
        self.assertEqual(self.rig.slack.requests, [])
        notes = self.rig.notifications()
        self.assertEqual(len(notes), 2)
        self.assertEqual(notes[0]["title"], "Follow-up not sent to Slack")
        self.assertIn("2026-11-30_1000-meeting.md: slack-me is a channel: automatic follow-ups go to a person",
                      notes[0]["body"])
        self.rig.set("slack-me", "anna")
        self.rig.run("--auto", self.path)
        self.assertIn("slack-me is not a member ID", self.rig.notifications()[-1]["body"])

    def test_a_failure_is_one_notification_with_its_reason(self):
        self.rig.slack.script["chat.postMessage"] = [(200, {"ok": False, "error": "token_revoked"}, {})]
        p = self.rig.run("--auto", self.path)
        self.assertEqual(p.returncode, 1)
        [note] = self.rig.notifications()
        self.assertEqual(note["title"], "Follow-up not sent to Slack")
        self.assertEqual(note["body"], "2026-11-30_1000-meeting.md: Slack refused the token, or it was revoked: "
                                       "make a new one and save it in the settings files (docs/slack.md)")
        self.assertFalse((self.rig.data / "bmeet/slack.json").exists())     # (not sent: tried again next time)
        self.assertNoToken(p.stdout, p.stderr)

    def test_a_notification_speaks_the_interface_language(self):
        self.rig.set("interface-language", "ru")
        self.rig.set("slack-me", CHANNEL)
        self.rig.run("--auto", self.path)
        [note] = self.rig.notifications()
        self.assertEqual(note["title"], "Резюме встречи не отправлено в Slack")
        self.assertIn("в slack-me указан канал", note["body"])

    def test_auto_with_a_destination_or_preview_is_a_wrong_command_line(self):
        for extra in (["--to", CHANNEL], ["--to", ME], ["--preview"]):
            p = self.rig.run("--auto", self.path, *extra)
            self.assertEqual(p.returncode, 2, extra)
            self.assertIn("--auto sends only to slack-me", p.stderr)
        self.assertEqual(self.rig.slack.requests, [])
        self.assertEqual(self.rig.notifications(), [])

    def test_a_log_that_cannot_be_read_stops_automatic_sending(self):
        (self.rig.data / "bmeet/slack.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(self.rig.run("--auto", self.path).returncode, 1)
        self.assertEqual(self.rig.slack.requests, [])
        self.assertEqual((self.rig.data / "bmeet/slack.json").read_text(encoding="utf-8"), "{not json")
        self.assertIn("slack.json cannot be read", self.rig.notifications()[0]["body"])


# ============================================================================ --check, the switches, contract 3.1

class CheckTests(RigCase):
    def test_check_asks_nobody_and_check_test_asks_twice(self):
        self.assertEqual(self.rig.check(), {"ready": False, "token": False, "workspace": None, "me": None,
                                            "detail": "Sending to Slack is off"})
        self.rig.ready()
        self.assertEqual(self.rig.check(), {"ready": True, "token": True, "workspace": None, "me": None,
                                            "detail": "Ready"})
        self.rig.set("slack-me", ME)
        self.assertEqual(self.rig.check()["me"], ME)
        self.assertEqual(self.rig.slack.requests, [])
        result = self.rig.check("--test")
        self.assertEqual(result, {"ready": True, "token": True, "workspace": "Example Team", "me": ME,
                                  "detail": f"The connection works: a test message went to {ME}"})
        self.assertEqual([r["method"] for r in self.rig.slack.requests], ["auth.test", "chat.postMessage"])
        self.assertEqual(self.rig.slack.posts()[0], {"channel": ME, "text": "BMeet can send meeting follow-ups here.",
                                                     "mrkdwn": True, "link_names": False, "unfurl_links": False,
                                                     "unfurl_media": False})
        for r in self.rig.slack.requests:
            self.assertEqual(r["headers"]["authorization"], f"Bearer {TOKEN}")

    def test_check_test_says_what_is_wrong(self):
        self.rig.ready(me=ME)
        self.rig.slack.script["auth.test"] = [(200, {"ok": False, "error": "invalid_auth"}, {})]
        result = self.rig.check("--test")
        self.assertFalse(result["ready"])
        self.assertIn("Slack refused the token", result["detail"])
        self.rig.slack.script["auth.test"] = [(200, {"ok": True, "team": "Example Team", "user_id": "U0FAKEME001"}, {})]
        self.assertIn("that is not a bot token", self.rig.check("--test")["detail"])
        self.rig.set("slack-me", CHANNEL)
        self.assertIn("slack-me is a channel", self.rig.check()["detail"])
        self.assertEqual(len(self.rig.slack.requests), 2)
        self.rig.set("interface-language", "ru")
        p = self.rig.run("--check", "--json", "--localized")
        self.assertIn("в slack-me указан канал", json.loads(p.stdout)["detail"])

    def test_check_test_is_not_ready_when_its_test_line_is_refused(self):
        self.rig.ready(me=ME)
        self.assertTrue(self.rig.check()["ready"])
        for error, why in (("messages_tab_disabled", "the Slack app's Messages tab is off: turn it on under App Home"),
                           ("channel_not_found", "Slack has no U0FAKEME001 that the app can see")):
            self.rig.slack.requests.clear()
            self.rig.slack.script["chat.postMessage"] = [(200, {"ok": False, "error": error}, {})]
            result = self.rig.check("--test")
            self.assertEqual([r["method"] for r in self.rig.slack.requests], ["auth.test", "chat.postMessage"])
            self.assertEqual((result["ready"], result["token"], result["workspace"], result["me"]),
                             (False, True, "Example Team", ME), error)
            self.assertIn(why, result["detail"])
            self.assertNotIn("The connection works", result["detail"])

    def test_check_test_without_a_member_id_asks_who_the_token_is_and_sends_nothing(self):
        self.rig.ready()
        for me, ready, why in (("", True, "slack-me is empty: set your own member ID in"),
                               ("anna", False, "slack-me is not a member ID: set your own member ID in"),
                               (CHANNEL, False, "slack-me is a channel")):
            self.rig.set("slack-me", me)
            self.rig.slack.requests.clear()
            self.assertEqual(self.rig.check()["ready"], ready, me)
            result = self.rig.check("--test")
            self.assertEqual([r["method"] for r in self.rig.slack.requests], ["auth.test"], me)
            self.assertEqual((result["ready"], result["workspace"], result["me"]), (ready, "Example Team", None), me)
            self.assertIn(f"The token works in Example Team, but no test line was sent: {why}", result["detail"])
        self.rig.set("slack-me", ME)          # (slow down: waited for once, as for any other request)
        self.rig.slack.requests.clear()
        self.rig.slack.script["auth.test"] = [(429, {"ok": False, "error": "ratelimited"}, {"Retry-After": "0"})]
        result = self.rig.check("--test")
        self.assertEqual([r["method"] for r in self.rig.slack.requests], ["auth.test", "auth.test", "chat.postMessage"])
        self.assertTrue(result["ready"], result)

    def test_the_test_switches_work_only_in_a_tests_folders_and_only_for_127_0_0_1(self):
        mod = load_tool()
        folders = {"BMEET_RUNTIME_ROOT": str(self.rig.root / "run"), "XDG_CONFIG_HOME": str(self.rig.root / "cfg")}
        local = "http://127.0.0.1:9"
        cases = [({"BMEET_SLACK_API_BASE": local, "BMEET_SECURITY": "/tmp/security"}, "https://slack.com", False),
                 ({**folders, "BMEET_SLACK_API_BASE": local}, local, True)]
        for base in ("http://localhost:9", "http://127.0.0.2:9", "https://127.0.0.1:9", "http://203.0.113.1:9",
                     "http://127.0.0.1.phish.example:9", "http://user@phish.example:9", "ftp://127.0.0.1:9",
                     "http://user:pw@127.0.0.1:9", "http://127.0.0.1:9/", "http://127.0.0.1:9/api", "http://127.0.0.1:9?a=b",
                     "http://127.0.0.1:9#here", "http://127.0.0.1", "http://127.0.0.1:", "http://127.0.0.1:0",
                     "http://127.0.0.1:99999", "http://127.0.0.1:9 ", "http://127.0.0.1:+9", "HTTP://127.0.0.1:9"):
            cases.append(({**folders, "BMEET_SLACK_API_BASE": base}, "https://slack.com", True))
        for only in ("BMEET_RUNTIME_ROOT", "XDG_CONFIG_HOME"):
            cases.append(({only: folders[only], "BMEET_SLACK_API_BASE": local, "BMEET_SECURITY": "/tmp/x"},
                          "https://slack.com", False))
        for env, base, testing in cases:
            with patch.dict(os.environ, env, clear=True):
                self.assertEqual(mod.api_base(), base, env)
                if not testing:
                    self.assertEqual(mod.security_program(), "/usr/bin/security", env)
        with patch.dict(os.environ, {**folders, "BMEET_SECURITY": "/tmp/security"}, clear=True):
            self.assertEqual(mod.security_program(), "/tmp/security")

    def test_with_slack_off_nothing_is_read_from_the_keychain_and_nothing_is_sent(self):
        """Contract 3.1: an install without the new settings behaves as before."""
        path = str(self.rig.meeting())
        mod = load_tool()
        touched: list[str] = []

        def refuse(what):
            def touch(*args, **kwargs):
                touched.append(what)
                raise AssertionError(what)
            return touch

        env = {k: v for k, v in self.rig.env.items() if k != "BMEET_PLATFORM"}
        for mac in (True, False):
            for args in (["--check"], ["--check", "--test", "--json"], [path, "--to", CHANNEL], ["--auto", path],
                         ["--preview", path]):
                with patch.dict(os.environ, env, clear=True), patch.object(mod, "MAC", mac), \
                        patch.object(mod, "_security", refuse("security")), \
                        patch.object(mod, "key_file", refuse("key file")), \
                        patch.object(mod, "call", refuse("network")), \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                    code = mod.main(args)
                self.assertEqual(touched, [], args)
                if args[1:2] == ["--to"]:
                    self.assertEqual(code, 1)
                    self.assertIn("sending to Slack is off", err.getvalue())
        self.assertEqual(list(self.rig.data.iterdir()), [])
        self.assertEqual(self.rig.notifications(), [])
        self.assertEqual(self.rig.slack.requests, [])


# ============================================================================ texts

class TextTests(unittest.TestCase):
    def test_every_text_has_a_russian_line_with_the_same_fields(self):
        sys.path.insert(0, str(REPO / "bmeet/app"))
        import bmeettext
        texts = []
        for node in ast.walk(ast.parse(TOOL.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("tr", "N_"):
                first = node.args[0] if node.args else None
                self.assertTrue(isinstance(first, ast.Constant) and isinstance(first.value, str), node.lineno)
                texts.append(first.value)
        self.assertGreater(len(texts), 30)

        def fields(text: str) -> set[str]:
            return {name for _, name, _, _ in string.Formatter().parse(text) if name is not None}
        for text in texts:
            self.assertIn(text, bmeettext.RU, text)
            self.assertEqual(fields(bmeettext.RU[text]), fields(text), text)
            self.assertNotIn("ё", bmeettext.RU[text])


if __name__ == "__main__":
    unittest.main()
