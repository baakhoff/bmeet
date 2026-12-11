#!/usr/bin/env python3
"""The notes CLI against saved, made-up summaries; nothing reads a real meeting."""

import errno
import hashlib
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True

TOOL = Path(__file__).resolve().parents[1] / "bmeet-notes"
FILENAME = "2020-02-03_0405-meeting.md"
SUMMARY = "#### Result\n\nPut blue trays on the lower shelf."
TRANSCRIPT = "### Speaker 1\n\n*[00:01]* The blue trays fit below."


class NotesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "home"
        self.config = self.root / "config/bmeet"
        self.folder = self.root / "Tray notes"
        self.data = self.root / "data"
        self.meetings = self.home / "Documents/Meetings"
        self.log = self.root / "notifications.jsonl"
        for directory in (self.config, self.folder, self.meetings):
            directory.mkdir(parents=True)
        # An allowlist: even a broken run has a private home, config, data, runtime and
        # notification log. No PATH to a desktop or model program; the reader only prints.
        self.env = {"HOME": str(self.home), "XDG_CONFIG_HOME": str(self.config.parent),
                    "XDG_DATA_HOME": str(self.data), "BMEET_RUNTIME_ROOT": str(self.root / "run"),
                    "TMPDIR": str(self.root), "PATH": str(self.root / "no-programs"),
                    "BMEET_NOTIFY_LOG": str(self.log)}
        self.setting("interface-language", "en")
        self.setting("notes-folder", str(self.folder))
        self.transcript = self.meeting()
        self.note = self.folder / "2020-02-03 0405 Tray layout.md"
        self.state = self.data / "bmeet/notes.json"

    def setting(self, name, value):
        (self.config / name).write_text(value + "\n", encoding="utf-8")

    def meeting(self, title="Tray layout", summary: str | None = SUMMARY, filename=FILENAME,
                speakers='Speaker "1", Shelf: #2'):
        path = self.meetings / filename
        follow_up = f"## Summary\n\n{summary}\n\n" if summary is not None else ""
        path.write_text(f'# {title}\n\n## Meeting Info\n\n'
                        '- **Date:** 2020-02-03 04:05\n- **Duration:** 1m 2s\n'
                        f'- **Speakers:** {speakers}\n\n'
                        f'{follow_up}## Transcript\n\n{TRANSCRIPT}\n', encoding="utf-8")
        return path

    def call(self, *args):
        return subprocess.run([sys.executable, "-I", "-B", str(TOOL), *map(str, args)],
                              env=self.env, capture_output=True, encoding="utf-8", timeout=10)

    def load_tool(self):
        loader = SourceFileLoader("bmeet_notes", str(TOOL))
        spec = spec_from_loader(loader.name, loader)
        assert spec is not None
        module = module_from_spec(spec)
        with patch.dict(sys.modules, {loader.name: module}):
            loader.exec_module(module)
        return module

    def run_tool(self, module, *args):
        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO
        out, err = StringIO(), StringIO()
        with patch.dict(os.environ, self.env, clear=True), redirect_stdout(out), redirect_stderr(err):
            code = module.main(list(map(str, args)))
        return subprocess.CompletedProcess(args, code, out.getvalue(), err.getvalue())

    def saved(self, result, path=None):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout, f"{path or self.note}\n")
        self.assertTrue((path or self.note).is_file())

    def silent(self, result):
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertFalse(self.log.exists())

    def refused(self, result, reason):
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)
        self.assertIn(reason, result.stderr)

    def test_note_name_properties_and_contents(self):
        self.setting("notes-folder", "~/../Tray notes\n/not/the/first/line")
        original = self.transcript.read_bytes()
        self.saved(self.call(self.transcript))
        self.assertEqual(self.note.read_text(encoding="utf-8"),
                         '---\ndate: "2020-02-03 04:05"\nduration: "1m 2s"\nspeakers:\n'
                         '  - "Speaker \\"1\\""\n  - "Shelf: #2"\n'
                         f'source: {json.dumps(str(self.transcript))}\n---\n\n'
                         f'# Tray layout\n\n{SUMMARY}\n\n## Transcript\n\n{TRANSCRIPT}\n')
        self.assertEqual(self.transcript.read_bytes(), original)
        record = json.loads(self.state.read_text())[FILENAME]
        self.assertEqual(record, {"path": str(self.note),
                                  "sha256": hashlib.sha256(self.note.read_bytes()).hexdigest(),
                                  "tasks_added": False})

    def test_transcript_off_keeps_full_follow_up(self):
        self.setting("notes-transcript", "off")
        summary = SUMMARY + "\n\n<!-- bmeet:short -->\n\nBlue trays below."
        self.meeting(summary=summary)
        self.saved(self.call(self.transcript))
        self.assertTrue(self.note.read_text().endswith(summary + "\n"))

    def test_unsafe_title(self):
        title = '. / \\ : * ? " < > | # ^ [ ] ' + 'Box' * 40
        self.meeting(title=title)
        result = self.call(self.transcript)
        self.assertEqual(result.returncode, 0, result.stderr)
        path = Path(result.stdout.rstrip("\n"))
        self.assertEqual(path.parent, self.folder)
        name = path.stem.removeprefix("2020-02-03 0405 ")
        self.assertTrue(name.startswith("Box"), name)
        self.assertLessEqual(len(name), 80)
        self.assertFalse(re.search(r'[/\\:*?"<>|#^\[\]]', name))
        self.assertIn(f"# {title}\n", path.read_text())

    def test_cyrillic_title(self):
        self.meeting(title="Полки для образцов")
        self.saved(self.call(self.transcript), self.folder / "2020-02-03 0405 Полки для образцов.md")

    def test_multibyte_title_fits_a_filename(self):
        self.meeting(title="🟦" * 80)
        result = self.call(self.transcript)
        self.assertEqual(result.returncode, 0, result.stderr)
        path = Path(result.stdout.rstrip("\n"))
        self.assertTrue(path.is_file())
        self.assertLessEqual(len(os.fsencode(path.name)), 255)

    def test_auto_saves_new_note(self):
        self.saved(self.call("--auto", self.transcript))

    def test_unchanged_note_is_refreshed(self):
        for flags, body in (((), "First refresh."), (("--auto",), "Second refresh.")):
            old = self.call(self.transcript)
            self.saved(old)
            self.meeting(summary=body)
            self.saved(self.call(*flags, self.transcript))
            self.assertIn(body, self.note.read_text())
        self.assertEqual(list(self.folder.iterdir()), [self.note])

    def test_edited_note_is_never_replaced(self):
        self.saved(self.call(self.transcript))
        edit = b"Personal notes\r\n"
        self.note.write_bytes(edit)
        self.meeting(summary="New follow-up.")
        self.silent(self.call("--auto", self.transcript))
        self.refused(self.call(self.transcript), str(self.note))
        self.assertEqual(self.note.read_bytes(), edit)
        self.assertEqual(list(self.folder.iterdir()), [self.note])

    def test_removed_note_is_only_recreated_on_request(self):
        self.saved(self.call(self.transcript))
        moved = self.note.with_name("Kept elsewhere.md")
        self.note.rename(moved)
        before = moved.read_bytes()
        self.silent(self.call("--auto", self.transcript))
        self.assertFalse(self.note.exists())
        self.meeting(summary="New follow-up.")
        self.saved(self.call(self.transcript))
        self.assertIn("New follow-up.", self.note.read_text())
        self.assertEqual(moved.read_bytes(), before)

    def test_foreign_note_and_dangling_link_get_numbered(self):
        self.note.write_bytes(b"Do not replace me.\n")
        second = self.note.with_stem(self.note.stem + " (2)")
        second.symlink_to(self.root / "missing.md")
        third = self.note.with_stem(self.note.stem + " (3)")
        self.saved(self.call(self.transcript), third)
        self.assertEqual(self.note.read_bytes(), b"Do not replace me.\n")
        self.assertTrue(second.is_symlink())
        self.assertFalse((self.root / "missing.md").exists())

    def test_saves_without_hard_links(self):
        module = self.load_tool()
        for number in {errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM, errno.EXDEV, errno.ENOSYS, errno.EMLINK}:
            with self.subTest(errno=number):
                self.meeting(summary="- [ ] Count the lids")
                with patch.object(os, "link", side_effect=OSError(number, os.strerror(number))):
                    self.saved(self.run_tool(module, self.transcript))
                self.assertIn("Count the lids", self.note.read_text())
                tasks = self.folder / "Meeting tasks.md"
                self.assertIn("Count the lids", tasks.read_text())
                self.assertEqual(set(self.folder.iterdir()), {self.note, tasks})
                for path in (self.note, tasks, self.state):
                    path.unlink()

    def test_note_name_taken_before_exclusive_create(self):
        module = self.load_tool()
        real_open = os.open
        foreign = b"Do not replace this.\n"

        def open_after_edit(path, flags, *args, **kwargs):
            if path == self.note and flags & os.O_CREAT:
                self.note.write_bytes(foreign)
            return real_open(path, flags, *args, **kwargs)

        with patch.object(os, "open", open_after_edit), patch.object(os, "link", side_effect=OSError(errno.ENOTSUP, "")):
            self.saved(self.run_tool(module, self.transcript), self.note.with_stem(self.note.stem + " (2)"))
        self.assertEqual(self.note.read_bytes(), foreign)

    def test_failed_exclusive_write_cleans_up_only_its_file(self):
        module = self.load_tool()
        real_fsync = os.fsync
        own_file = None
        foreign = b"An edit saved under the old name.\n"

        def fail_fsync(fd):
            info = os.fstat(fd)
            if not self.note.exists() or self.note.stat().st_ino != info.st_ino:
                return real_fsync(fd)
            if own_file is not None:
                self.note.rename(own_file)
                self.note.write_bytes(foreign)
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

        with patch.object(os, "link", side_effect=OSError(errno.ENOTSUP, "")), patch.object(os, "fsync", fail_fsync):
            result = self.run_tool(module, self.transcript)
            self.refused(result, str(self.note))
            self.assertNotIn(".bmeet-notes-", result.stderr)
            self.assertEqual(list(self.folder.iterdir()), [])
            own_file = self.root / "Moved during save.md"
            result = self.run_tool(module, self.transcript)
            self.refused(result, str(self.note))
            self.assertEqual(self.note.read_bytes(), foreign)
            self.assertEqual(list(self.folder.iterdir()), [self.note])
        self.assertFalse(self.state.exists())

    def test_unexpected_link_error_names_final_path(self):
        module = self.load_tool()
        with patch.object(os, "link", side_effect=OSError(errno.EIO, "I/O error")):
            result = self.run_tool(module, self.transcript)
        self.refused(result, str(self.note))
        self.assertNotIn(".bmeet-notes-", result.stderr)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_note_name_taken_while_saving(self):
        module = self.load_tool()
        foreign = b"A note made while BMeet was saving.\n"
        real_fsync = os.fsync

        def sync_after_edit(fd):
            real_fsync(fd)
            if not self.note.exists():
                self.note.write_bytes(foreign)

        with patch.object(os, "fsync", sync_after_edit):
            self.saved(self.run_tool(module, self.transcript), self.note.with_stem(self.note.stem + " (2)"))
        self.assertEqual(self.note.read_bytes(), foreign)

    def test_concurrent_auto_saves_keep_every_note_and_task(self):
        # Rendezvous after reading each follow-up. Then stretch the first empty state
        # read: without the lock every process sees that same empty record.
        script = '''
import runpy, sys, time
from pathlib import Path
from unittest.mock import patch

tool, gate, total, name = sys.argv[1:]
gate, total = Path(gate), int(total)
cli = runpy.run_path(tool)["main"]
ns = cli.__globals__
read, snapshot = ns["follow_up"], ns["snapshot"]

def meet(phase, seconds):
    (gate / (phase + name)).touch()
    until = time.monotonic() + seconds
    while len(list(gate.glob(phase + "*"))) < total and time.monotonic() < until:
        time.sleep(0.01)
    return len(list(gate.glob(phase + "*"))) == total

def read_together(source):
    result = read(source)
    if not meet("reader-", 8):
        raise RuntimeError("The test processes did not meet.")
    return result

def read_state(path):
    found = snapshot(path)
    if path.name == "notes.json" and found is None:
        meet("state-", 2)
    return found

with patch.dict(ns, follow_up=read_together, snapshot=read_state):
    sys.exit(cli(["--auto", name]))
'''
        gate = self.root / "barriers"
        gate.mkdir()
        paths = [self.meeting(title="Shelf plan", summary=f"- [ ] Count tray {n}",
                              filename=f"2020-02-03_0405-meeting-{n}.md") for n in range(5)]
        children = []
        try:
            for path in paths:
                argv = [sys.executable, "-I", "-B", "-c", script, str(TOOL), str(gate), str(len(paths)), path.name]
                children.append(subprocess.Popen(argv, cwd=self.meetings, env=self.env,
                                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8"))
            for child in children:
                out, err = child.communicate(timeout=15)
                self.saved(subprocess.CompletedProcess(child.args, child.returncode, out, err), Path(out.strip()))
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                child.communicate()
        records = json.loads(self.state.read_text())
        self.assertEqual(set(records), {path.name for path in paths})
        self.assertEqual(len({record["path"] for record in records.values()}), len(paths))
        self.assertTrue(all(record["tasks_added"] for record in records.values()))
        tasks = (self.folder / "Meeting tasks.md").read_text()
        self.assertEqual(tasks.count("<!-- bmeet-task:"), len(paths))
        for path in paths:
            self.assertEqual(tasks.count(f"<!-- bmeet-task:{path.stem}-1 -->"), 1)
        self.assertFalse(self.log.exists())
        self.assertEqual(len(list(self.folder.iterdir())), len(paths) + 1)

    def test_tasks_are_linked_once_even_if_deleted(self):
        self.meeting(summary=SUMMARY + "\n\n- [ ] Mark the slots\n    With chalk\n    Use the blue tray\n"
                     "- [x] Count the lids\n- [ ] Label the boxes\n\n"
                     "<!-- bmeet:short -->\n\n- [ ] Not an exported task")
        self.saved(self.call(self.transcript))
        tasks = self.folder / "Meeting tasks.md"
        expected = ("- [ ] Mark the slots <!-- bmeet-task:2020-02-03_0405-meeting-1 -->\n"
                    "    - With chalk\n    - Use the blue tray\n"
                    "    - [[2020-02-03 0405 Tray layout]] · 2020-02-03\n"
                    "- [ ] Count the lids <!-- bmeet-task:2020-02-03_0405-meeting-2 -->\n"
                    "    - [[2020-02-03 0405 Tray layout]] · 2020-02-03\n"
                    "- [ ] Label the boxes <!-- bmeet-task:2020-02-03_0405-meeting-3 -->\n"
                    "    - [[2020-02-03 0405 Tray layout]] · 2020-02-03\n").encode()
        self.assertTrue(tasks.exists())
        self.assertEqual(tasks.read_bytes(), expected)
        self.assertIs(json.loads(self.state.read_text())[FILENAME]["tasks_added"], True)
        self.meeting(summary="- [ ] Fill the top shelf")
        self.saved(self.call("--auto", self.transcript))
        self.assertEqual(tasks.read_bytes(), expected)
        tasks.unlink()
        self.saved(self.call(self.transcript))
        self.assertFalse(tasks.exists())

    def test_tasks_preserve_every_byte_of_user_edits(self):
        self.meeting(summary="- [ ] Mark the slots")
        self.saved(self.call(self.transcript))
        tasks = self.folder / "Meeting tasks.md"
        edit = b"- [x] Marked some slots\r\n\r\n  My tally: 3  "
        tasks.write_bytes(edit)
        second = self.meeting(title="Lid layout", summary="- [ ] Count the lids",
                              filename="2020-02-03_0405-meeting-2.md")
        self.saved(self.call(second), self.folder / "2020-02-03 0405 Lid layout.md")
        self.assertTrue(tasks.read_bytes().startswith(edit + b"\n"))
        self.assertIn(b"- [ ] Count the lids <!-- bmeet-task:2020-02-03_0405-meeting-2-1 -->",
                      tasks.read_bytes())

    def test_tasks_retry_when_changed_during_write(self):
        # Change the real file after it has been read but before the publish check.
        module = self.load_tool()
        self.meeting(summary="- [ ] Count the lids")
        tasks = self.folder / "Meeting tasks.md"
        tasks.write_bytes(b"- [ ] Old task\n")
        edit = b"- [x] Renamed while saving\r\n"
        real_write = module.atomic_write
        attempts = []

        def edit_during_write(path, data, before, **kwargs):
            if path == tasks:
                attempts.append(before.data)
                if len(attempts) == 1:
                    tasks.write_bytes(edit)
            return real_write(path, data, before, **kwargs)

        with patch.dict(os.environ, self.env, clear=True), patch.object(module, "atomic_write", edit_during_write):
            self.assertEqual(module.save(self.transcript, self.folder, False), self.note)
        self.assertEqual(attempts, [b"- [ ] Old task\n", edit])
        self.assertTrue(tasks.read_bytes().startswith(edit))
        self.assertEqual(tasks.read_bytes().count(b"- [ ] Count the lids"), 1)

    def test_no_task_entries_do_not_create_tasks_note(self):
        self.meeting(summary=SUMMARY + "\n\n<!-- bmeet:short -->\n\n- [ ] Not an exported task")
        self.saved(self.call(self.transcript))
        self.assertFalse((self.folder / "Meeting tasks.md").exists())
        self.assertIs(json.loads(self.state.read_text())[FILENAME]["tasks_added"], False)

    def test_tasks_setting_off_leaves_tasks_note_alone(self):
        self.setting("notes-tasks", "off")
        self.meeting(summary="- [ ] Mark the slots")
        self.saved(self.call(self.transcript))
        tasks = self.folder / "Meeting tasks.md"
        self.assertFalse(tasks.exists())
        self.setting("notes-tasks", "on")
        self.saved(self.call(self.transcript))
        self.assertTrue(tasks.exists())

    def test_auto_off_does_not_read_follow_up(self):
        self.setting("notes-auto", "off\non")
        self.silent(self.call("--auto", self.root / "nonexistent.md"))
        self.assertFalse(self.data.exists())
        self.assertEqual(list(self.folder.iterdir()), [])
        self.saved(self.call(self.transcript))

    def test_empty_notes_folder_does_nothing(self):
        for empty in (False, True):
            if empty:
                self.setting("notes-folder", "  \n" + str(self.folder))
            else:
                (self.config / "notes-folder").unlink()
            before = sorted(self.root.rglob("*"))
            self.silent(self.call("--auto", self.transcript))
            self.assertEqual(sorted(self.root.rglob("*")), before)
        self.assertFalse(self.data.exists())
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_symlinked_notes_folder_is_used(self):
        setting = self.config / "notes-folder"
        target = setting.rename(self.root / "folder setting")
        setting.symlink_to(target)
        self.saved(self.call("--auto", self.transcript))

    def test_symlinked_notes_auto_is_used(self):
        target = self.root / "auto setting"
        target.write_text("off\n", encoding="utf-8")
        (self.config / "notes-auto").symlink_to(target)
        self.silent(self.call("--auto", self.transcript))
        self.assertFalse(self.note.exists())
        target.write_text("on\n", encoding="utf-8")
        self.saved(self.call("--auto", self.transcript))

    def test_invalid_notes_folder_setting_uses_default(self):
        setting = self.config / "notes-folder"
        setting.unlink()
        for name, make in (("non-UTF-8", lambda p: p.write_bytes(b"\xff\xfe")),
                           ("directory", Path.mkdir), ("FIFO", os.mkfifo)):
            with self.subTest(kind=name):
                make(setting)
                try:
                    with self.subTest(mode="auto"):
                        self.silent(self.call("--auto", self.transcript))
                        self.assertFalse(self.note.exists())
                    with self.subTest(mode="check"):
                        result = self.call("--check")
                        self.assertEqual((result.returncode, result.stdout, result.stderr),
                                         (0, "No notes folder is set.\n", ""))
                finally:
                    if setting.is_dir():
                        setting.rmdir()
                    else:
                        setting.unlink()
                    self.log.unlink(missing_ok=True)

    def test_no_summary_is_an_ordinary_refusal(self):
        self.meeting(summary=None)
        self.refused(self.call(self.transcript), "the file has no summary")
        self.silent(self.call("--auto", self.transcript))
        self.assertFalse(self.data.exists())
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_meetings_folder_descendants_and_symlinks_are_refused(self):
        custom = self.root / "Other transcripts"
        custom.mkdir()
        self.env["VOXTYPE_MEETING_DIR"] = str(custom)
        sub = self.meetings / "archive"
        sub.mkdir()
        alias = self.root / "Linked notes"
        alias.symlink_to(sub, target_is_directory=True)
        for path in (self.meetings, sub, alias, custom):
            with self.subTest(path=path):
                self.setting("notes-folder", str(path))
                self.refused(self.call(self.transcript), "inside the meetings folder")
        self.assertFalse(self.data.exists())
        self.assertEqual(list(sub.iterdir()), [])
        self.assertEqual(list(custom.iterdir()), [])

    @unittest.skipUnless(sys.platform == "darwin", "macOS transcript fallback")
    def test_mac_fallback_meetings_folder_is_refused(self):
        spare = self.data / "bmeet/meetings"
        spare.mkdir(parents=True)
        self.setting("notes-folder", str(spare))
        self.refused(self.call(self.transcript), "inside the meetings folder")
        self.assertEqual(list(spare.iterdir()), [])
        self.assertFalse(self.state.exists())

    def test_missing_folder_asked_and_auto(self):
        missing = self.root / "Missing notes"
        self.setting("notes-folder", str(missing))
        self.refused(self.call(self.transcript), str(missing))
        self.assertFalse(self.log.exists())
        self.refused(self.call("--auto", self.transcript), str(missing))
        notices = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0]["title"], "Meeting note not saved")
        self.assertIn(str(missing), notices[0]["body"])
        self.assertIs(notices[0]["ok"], False)
        self.assertFalse(missing.exists())
        self.assertFalse(self.data.exists())

    def test_unwritable_folder_is_refused(self):
        self.folder.chmod(0o500)
        try:
            self.refused(self.call(self.transcript), "not writable")
        finally:
            self.folder.chmod(0o700)
        self.assertFalse(self.data.exists())
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_check_json_never_writes(self):
        baseline = sorted(self.root.rglob("*"))
        result = self.call("--check", "--json")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(json.loads(result.stdout), {"ready": True, "folder": str(self.folder),
                                                     "detail": "The notes folder is ready."})
        self.assertEqual(sorted(self.root.rglob("*")), baseline)
        missing = self.root / "No notes folder here"
        self.setting("notes-folder", str(missing))
        result = self.call("--check", "--json")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        payload = json.loads(result.stdout)
        self.assertEqual(set(payload), {"ready", "folder", "detail"})
        self.assertIs(payload["ready"], False)
        self.assertEqual(payload["folder"], str(missing))
        self.assertIn(str(missing), payload["detail"])
        self.assertEqual(sorted(self.root.rglob("*")), baseline)
        self.setting("notes-folder", "")
        result = self.call("--check", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertIs(payload["ready"], False)
        self.assertIsNone(payload["folder"])

    def test_localized_check_and_notification(self):
        self.setting("interface-language", "ru")
        result = self.call("--check", "--json", "--localized")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(json.loads(result.stdout)["detail"], "Папка заметок готова.")
        missing = self.root / "Missing notes"
        self.setting("notes-folder", str(missing))
        self.refused(self.call("--auto", self.transcript), "The notes folder does not exist")
        notice = json.loads(self.log.read_text())
        self.assertEqual(notice["title"], "Заметка о встрече не сохранена")
        self.assertIn("Папка заметок не найдена", notice["body"])
        self.assertIn(str(missing), notice["body"])

    def test_title_cut_keeps_complete_endings(self):
        for title, kept in (("a" * 78 + "👨‍👩", "a" * 78 + "👨"),
                            ("b" * 78 + "a\u200cb", "b" * 78 + "a"),
                            ("c" * 79 + "🇦🇦", "c" * 79),
                            ("d" * 78 + "🇦🇦🇦", "d" * 78 + "🇦🇦"),
                            ("e" * 79 + "a\u0301", "e" * 79),
                            ("🟦" * 55 + "\u0301", "🟦" * 54)):
            with self.subTest(title=title):
                source = self.meeting(title=title, filename=f"tray-{len(list(self.folder.iterdir()))}.md")
                self.saved(self.call(source), self.folder / f"2020-02-03 0405 {kept}.md")

    def test_title_with_no_safe_characters_uses_meeting(self):
        self.meeting(title="... / \\ [ ] #")
        path = self.folder / "2020-02-03 0405 Meeting.md"
        self.saved(self.call(self.transcript), path)

    def test_properties_escape_control_characters(self):
        self.meeting(speakers="Tray\x85marker\x7fA, Shelf\ufffeB")
        self.saved(self.call(self.transcript))
        self.assertIn(b'  - "Tray\\u0085marker\\u007fA"\n  - "Shelf\\ufffeB"\n', self.note.read_bytes())

    def test_markers_prevent_duplicates_after_record_is_lost(self):
        self.meeting(summary="- [ ] Count the lids")
        self.saved(self.call(self.transcript))
        tasks = self.folder / "Meeting tasks.md"
        edit = tasks.read_bytes().replace(b"- [ ] Count the lids", b"- [x] Lids counted")
        tasks.write_bytes(edit)
        self.state.unlink()
        self.saved(self.call(self.transcript), self.note.with_stem(self.note.stem + " (2)"))
        self.assertEqual(tasks.read_bytes(), edit)
        self.assertIs(json.loads(self.state.read_text())[FILENAME]["tasks_added"], True)

    @unittest.skipUnless(sys.platform == "darwin", "macOS meetings-folder matching")
    def test_mac_meetings_folder_matches_case_and_normalization(self):
        path = self.root / "Trays café"
        path.mkdir()
        self.env["VOXTYPE_MEETING_DIR"] = str(self.root / "TRAYS CAFE\u0301")
        self.setting("notes-folder", str(path))
        self.refused(self.call(self.transcript), "inside the meetings folder")
        self.assertEqual(list(path.iterdir()), [])
        self.assertFalse(self.state.exists())

    def test_symlinked_note_is_left_alone(self):
        self.saved(self.call(self.transcript))
        other = self.root / "Saved elsewhere.md"
        self.note.rename(other)
        original = other.read_bytes()
        self.note.symlink_to(other)
        self.meeting(summary="A changed follow-up.")
        self.silent(self.call("--auto", self.transcript))
        self.refused(self.call(self.transcript), str(self.note))
        self.assertTrue(self.note.is_symlink())
        self.assertEqual(other.read_bytes(), original)

    def test_symlinked_tasks_note_is_left_alone(self):
        self.meeting(summary="- [ ] Count the lids")
        target = self.root / "Checklist saved elsewhere.md"
        target.write_bytes(b"Leave my list alone.\n")
        tasks = self.folder / "Meeting tasks.md"
        tasks.symlink_to(target)
        self.refused(self.call(self.transcript), str(tasks))
        self.assertTrue(tasks.is_symlink())
        self.assertEqual(target.read_bytes(), b"Leave my list alone.\n")
        self.assertTrue(self.note.is_file())
        self.assertIs(json.loads(self.state.read_text())[FILENAME]["tasks_added"], False)

    def test_recorded_note_outside_current_folder_is_left_alone(self):
        self.saved(self.call(self.transcript))
        original = self.note.read_bytes()
        new = self.root / "New tray notes"
        new.mkdir()
        self.setting("notes-folder", str(new))
        self.meeting(summary="A changed follow-up.")
        self.silent(self.call("--auto", self.transcript))
        self.assertEqual(list(new.iterdir()), [])
        new_note = new / self.note.name
        self.saved(self.call(self.transcript), new_note)
        self.assertIn("A changed follow-up.", new_note.read_text())
        self.assertEqual(self.note.read_bytes(), original)

    def test_wrong_file_types_name_the_path(self):
        self.meeting(summary="- [ ] Count the lids")
        tasks = self.folder / "Meeting tasks.md"
        self.state.parent.mkdir(parents=True)
        for path in (self.state, tasks):
            for make in (Path.mkdir, os.mkfifo, lambda p: p.symlink_to(self.transcript)):
                with self.subTest(path=path, make=make):
                    path.unlink(missing_ok=True)
                    make(path)
                    result = self.call(self.transcript)
                    self.refused(result, str(path))
                    self.assertIn("not a regular file", result.stderr)
                    if path.is_dir():
                        path.rmdir()
                    else:
                        path.unlink()

    def test_unexpected_error_omits_exception_text(self):
        module = self.load_tool()
        with patch.object(module, "follow_up", side_effect=RuntimeError("private program command")):
            result = self.run_tool(module, "--auto", self.transcript)
        self.refused(result, "Unexpected error while saving the meeting note.")
        self.assertNotIn("private program command", result.stderr)
        self.assertNotIn("private program command", self.log.read_text())

    def test_follow_up_reader_timeout_has_its_own_reason(self):
        module = self.load_tool()
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired(["/fake/private-program"], 30)):
            result = self.run_tool(module, "--auto", self.transcript)
        self.refused(result, "Reading the follow-up took too long")
        self.assertIn(str(self.transcript), result.stderr)
        self.assertNotIn("private-program", result.stderr)
        self.assertNotIn("private-program", self.log.read_text())
        self.assertFalse(self.state.exists())

    def test_follow_up_reader_nonsense_has_its_own_reason(self):
        module = self.load_tool()
        for text in ("private program text", "{}", json.dumps({"title": "", "summary": "Follow-up",
                     "info": {"Date": "2020-02-03 04:05"}, "transcript": "", "short": None, "tasks": [1]})):
            with self.subTest(text=text), patch.object(subprocess, "run", return_value=
                                                       subprocess.CompletedProcess([], 0, text, "")):
                result = self.run_tool(module, "--auto", self.transcript)
                self.refused(result, "The follow-up reader returned an unreadable result")
                self.assertIn(str(self.transcript), result.stderr)
                self.assertNotIn("private program text", self.log.read_text())
        self.assertFalse(self.state.exists())

    def test_empty_record_starts_fresh(self):
        self.state.parent.mkdir(parents=True)
        self.state.touch()
        self.saved(self.call(self.transcript))
        self.assertEqual(set(json.loads(self.state.read_text())), {FILENAME})

    def test_unknown_record_fields_survive_refresh(self):
        self.saved(self.call(self.transcript))
        records = json.loads(self.state.read_text())
        records[FILENAME]["next_version"] = {"flags": [True, "sample"]}
        self.state.write_text(json.dumps(records))
        self.meeting(summary="- [ ] Count the lids")
        self.saved(self.call(self.transcript))
        updated = json.loads(self.state.read_text())[FILENAME]
        self.assertEqual(updated.get("next_version"), records[FILENAME]["next_version"])
        self.assertIs(updated["tasks_added"], True)
        self.assertNotEqual(updated["sha256"], records[FILENAME]["sha256"])

    def test_corrupt_state_fails_closed(self):
        self.state.parent.mkdir(parents=True)
        self.state.write_bytes(b"[null]\n")
        result = self.call(self.transcript)
        self.refused(result, str(self.state))
        self.assertIn("Move it away to start a new record; saved notes stay as they are.", result.stderr)
        self.assertEqual(self.state.read_bytes(), b"[null]\n")
        self.assertEqual(list(self.folder.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
