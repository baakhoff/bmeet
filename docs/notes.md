# Meeting notes

BMeet can save a meeting's follow-up as a Markdown note in a folder you choose. It can also
collect the follow-up's tasks in one checklist. An Obsidian vault works like any Markdown
folder; no plugin is needed. Notes are off until you set a folder. Saving a note sends nothing:
if you choose a synced folder, your sync service can copy the note, including any transcript in it.

## Commands

| Command | What it does |
|---|---|
| `bmeet-notes FILE.md` | Saves or refreshes the note for a transcript with a summary. Prints the note's absolute path and exits 0, or prints one reason on stderr and exits 1. |
| `bmeet-notes --auto FILE.md` | Runs after BMeet saves a summary. Skips silently with exit 0 if automatic notes are off, there is no summary, or the note was edited, moved or deleted. On a save failure, such as a missing or unwritable folder, it reports the reason and posts one *Meeting note not saved* notification in the interface language. |
| `bmeet-notes --check [--json] [--localized]` | Checks the folder without writing anything. Prints a detail line or a JSON object. With `--localized`, the detail is in BMeet's interface language. |

`--check --json` returns `{"ready": bool, "folder": string or null, "detail": string}`. `folder`
is the resolved path when the setting gives one, even if it is not ready. The check does not
try a write, so it cannot tell whether the folder supports hard links or whether a detached process
will have permission to save there.

## Settings

Write the value on the first line of each file under `~/.config/bmeet/` on macOS or Linux
(`$XDG_CONFIG_HOME/bmeet/` if set); on a Mac, Settings → Sharing writes all four. Missing files use these defaults:

| File | Values | Default |
|---|---|---|
| `notes-folder` | The absolute path to an existing writable folder, or a path starting with `~/`. BMeet never creates it and refuses a meetings folder or anything inside one, including the Mac's fallback folder. | Empty (off) |
| `notes-auto` | `on` / `off`: save a note after each summary. `off` still lets you save on request. | `on` |
| `notes-transcript` | `on` / `off`: include the transcript below the follow-up. | `on` |
| `notes-tasks` | `on` / `off`: collect checkbox tasks in `Meeting tasks.md`. | `on` |

## Files BMeet writes

- **The meeting note:** `YYYY-MM-DD HHMM Title.md` uses the meeting's date, time and a safe
  version of its title. If the name belongs to another file, BMeet tries ` (2)`, ` (3)`, and so on.
  The note has YAML properties (`date`, `duration`, a list of `speakers`, and `source`, the
  transcript's absolute path), then the title and full follow-up, and optionally `## Transcript`.
  New notes, including the tasks note, are readable and writable only by you (mode `0600`), since
  they can contain private meeting text. BMeet does not change the source transcript.
- **Refreshes:** BMeet only replaces a note that still matches what it wrote. It keeps the note's
  existing path on a refresh. If you edited the note, an explicit save says which file it left
  alone. If the old path is gone or no longer in the chosen folder, only an explicit save makes
  a replacement note. BMeet publishes a finished new note with a hard link so it cannot take a
  name another app just used. If the folder does not support hard links, BMeet creates the name
  exclusively and writes to it directly, so a new note there may be visible before it is complete.
  If the run is killed during that write, an unfinished note can remain under its final name.
  Refreshes use a same-folder replace after checking that the old file still matches the bytes
  BMeet read.
- **The tasks note:** `Meeting tasks.md` is a flat Markdown checklist. Each entry has a stable
  `<!-- bmeet-task:STEM-N -->` comment, its detail lines if any, and a `[[meeting note]]` link with
  the date. Tick tasks off, move them around, edit them or delete them. Once the meeting's tasks
  have been added, later summaries neither add new tasks for that meeting nor put deleted tasks
  back. BMeet appends at the end without changing
  existing bytes. If it sees an edit while preparing the write, it reads again and tries once more.
  With no checkbox entries, there is nothing to add; the `brief` format does not ask for them. Use
  `detailed` or include checkbox entries in your [own summary format](summaries.md#choose-a-format).
- **BMeet's record:** `~/.local/share/bmeet/notes.json` (`$XDG_DATA_HOME/bmeet/notes.json` if set)
  maps transcript file names to `{path, sha256, tasks_added}`. The hash is of the last bytes BMeet
  wrote. A `notes.lock` next to it keeps two BMeet saves from changing the record or appending
  tasks at the same time. Leave the record in place so BMeet knows which notes it wrote.

## What it depends on

The tool uses BMeet's Python and the standard library. It runs
`bmeet-summarize --print --json FILE.md` with the same Python to read the saved follow-up, including
its task list, without calling a summary service. BMeet starts the automatic save in a separate
process and does not wait for it.

On macOS, [Files and Folders privacy controls](https://support.apple.com/guide/security/controlling-app-access-to-files-secddd1d86a6/web)
cover Documents and iCloud Drive. Setting a folder path does not grant access. The automatic save
is detached from the meeting runner. A folder in Documents is likely to work if BMeet already has
Documents access and macOS still attributes the detached process to BMeet. iCloud Drive may need
separate consent. A Terminal check does not prove what the automatic save can do, and a prompt may
not appear. [Apple's notes on file permissions](https://developer.apple.com/forums/thread/678819)
explain how permissions depend on which app macOS associates with a helper and whether it is in a
GUI login session. If an automatic save is refused and there is no permission to grant under
System Settings → Privacy & Security → Files and Folders, try a local folder such as `~/BMeet Notes`.

## Set it up and try it

Choose an existing folder and put its path in `notes-folder`. For example, on either system:

```bash
config="${XDG_CONFIG_HOME:-$HOME/.config}/bmeet"
printf '%s\n' '~/BMeet Notes' > "$config/notes-folder"
```

From Terminal, use the installed copy of the tool with BMeet's Python. For example, to check the
folder or to save a note from a transcript that already has a summary:

```bash
root="${XDG_DATA_HOME:-$HOME/.local/share}/bmeet"
"$root/venv/bin/python" -I "$root/src/bmeet/notes/bmeet-notes" --check --json
"$root/venv/bin/python" -I "$root/src/bmeet/notes/bmeet-notes" "$HOME/Documents/Meetings/2020-02-03_0405-meeting.md"
```

Clear `notes-folder` to turn notes off. Notes you already saved are left alone.

From a source checkout, `python3 -I bmeet/notes/tests/test_notes.py -v` runs the tests using
made-up follow-ups and temporary files, with notifications captured to a file.
