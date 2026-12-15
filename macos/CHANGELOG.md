# Changelog: BMeet for macOS

All notable changes to BMeet for macOS are documented here: its releases are the tags
`macos-vX.Y.Z`, and its version is in `macos/VERSION`. BMeet for Linux is released on its
own, with its own versions and changelog: [CHANGELOG.md](../CHANGELOG.md). Changes to the
code both share are in both ([docs/releasing.md](../docs/releasing.md)). The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- **Save meeting follow-ups to your notes:** put an existing folder (an Obsidian vault or any Markdown folder) in `~/.config/bmeet/notes-folder`. BMeet saves a note after each summary and collects checkbox tasks in `Meeting tasks.md` without changing the tasks you already have. See [how to set it up](https://github.com/baakhoff/bmeet/blob/main/docs/notes.md) ([#56](https://github.com/baakhoff/bmeet/pull/56)).
- **Send a meeting's follow-up to Slack:** `bmeet-slack FILE.md --to DEST` sends a meeting's summary (its short version when it has one, never the transcript) to the Slack channel or person you name, through a Slack app you make in your own workspace; `--preview` prints the text that would be sent. Names you list in `~/.config/bmeet/slack-people` become mentions, nothing in a summary can notify a channel, and a link always shows where it goes. To have each new summary sent to yourself, put your member ID in `slack-me` and `on` in `slack-auto`; BMeet records each meeting it sent that way and does not send it by itself again. Off until `echo on > ~/.config/bmeet/slack`; how to make the app and save its token: [docs/slack.md](../docs/slack.md) ([#57](https://github.com/baakhoff/bmeet/pull/57)).

### Fixed
- **A meeting could be lost with no transcript when the speaker pass failed:** after the pass, BMeet deleted the meeting's recording however the pass had ended. When the live transcript had written nothing too (one broken part, such as ffmpeg or the Whisper model, stops both), there was then no transcript and no audio, and the notification named a transcript that did not exist, or there was none. The same happened when neither `~/Documents/Meetings` nor `~/.local/share/bmeet/meetings` could be written. Now one rule decides wherever BMeet deletes a recording (at stop, after the speaker pass, at a cleanup or the next start, when a start fails): it is deleted only when it holds no sound, or when the meeting's words are in the transcript the stop wrote; a heading or a placeholder alone does not count, and neither does a pass that ends well without writing anything. Otherwise BMeet keeps it, in `~/.local/share/bmeet/meetings/YYYY-MM-DD_HHMM-recording` (or on the RAM disk, marked so that no cleanup deletes it, when that folder cannot be written), the meeting shows as *Failed* with *Open folder* leading to it, and the notification says where it is. A pass that fails before it starts (ffmpeg or the model missing) now says so too, and *Meeting stopped* no longer names a transcript file that the speaker pass has not written yet ([#43](https://github.com/baakhoff/bmeet/issues/43)).
- **A meeting whose microphone did not start looked like one that recorded:** when the microphone could not be started (no input device, or one that was not ready), the recorder only wrote it to its log. An in-person meeting then recorded nothing but silence, and an online one recorded only the other side of the call, while the menu bar and the notification said the meeting was recording. Now the recorder tells BMeet which tracks started. An in-person meeting is not started, leaves nothing in the meetings list, and the notification says to check the input device in System Settings → Sound. An online meeting starts with the track that did start, and the notification says which one is not recording (your microphone, or the other side when the system audio did not start); with neither, it does not start. Each resume after a pause checks again, and says so when a track did not come back; the meeting goes on. A bmeet-record older than this, which does not say which tracks started, costs each start a 10 s wait and is trusted, as before ([#44](https://github.com/baakhoff/bmeet/issues/44)).
- **An uninstall or an update during a stop could delete the meeting it was saving:** a stop says "idle" before it has saved the transcript, and the uninstaller and the installer only checked for "recording" or "paused", so they went on and deleted the recording and its live transcript. A stop cut short in that gap left a meeting that the next stop said was not there and the next start threw away. Now the uninstaller and the installer ask `bmeet-meeting busy` before they quit BMeet.app and again right before the step that would lose a meeting, and wait (for up to 5 minutes, asking every 5 seconds, so the last question can end a few seconds later; then they stop and say why) while a meeting is recorded or saved or its speaker pass runs. `busy` answers without taking the lock a start needs, so a hotkey press at that moment still starts the meeting. An installed copy that cannot answer is judged by what it leaves behind, never taken as idle. The uninstaller also refuses while a recording is kept on the RAM disk, and names it. The next stop or start saves a meeting whose stop was cut short. These checks alone do not keep a meeting from starting between the last question and the teardown: see the reservation below ([#45](https://github.com/baakhoff/bmeet/issues/45)).
- **An update or an uninstall could still race a meeting that started while it ran:** the update replaced the program files, the Python environment, the recorder and the Whisper server before its last check, and the uninstaller's last check was a look, not a lock, so a meeting started in between (from BMeet.app, a shortcut or `bmeet-ctl`) ran on files being replaced or lost its RAM disk. `busy` also answered idle in the moment between a start or stop taking the meeting lock and writing who held it, and any live process whose command line named `bmeet-meeting`, such as one that took over a dead runner's process ID, kept BMeet busy. Now both ask the installed BMeet to reserve it (`bmeet-meeting reserve`, decided under the meeting lock, granted only when nothing would be lost) before they replace or remove anything, after waiting for a save; the uninstaller asks the installed one also when it runs from a checkout. Once the reservation is confirmed, no meeting starts until they give it back, and a start that gets to that runner says *Meeting NOT started* with why. A reservation names its process by ID and start time, so one left by an installer that ended counts for nothing; one whose process cannot be looked up holds. The process that holds it may ask again and keeps it; another is refused. `busy` asks the lock itself, when it can read the lock file. When the installed BMeet cannot answer, a speaker-pass marker left by a crash no longer blocks an uninstall for good. When the installed BMeet does not confirm the reservation, the update and the uninstall go on with the checks before and after, as before: so it is for the update from 0.12.0 or older, whose runner knows neither `busy` nor the reservation, and for one that cannot be asked or fails to reserve for another reason ([#45](https://github.com/baakhoff/bmeet/issues/45)).
- **An uninstall left BMeet's keys in the Keychain without a word:** `uninstall.sh --purge` now also deletes the summary keys and the Slack token from the login Keychain (a key that was never saved is no error). One it cannot remove for another reason is named (by service and account, never its value), the others are still tried, and the last lines say how to remove it by hand. A plain uninstall keeps them, and its last lines say so and how they go ([#38](https://github.com/baakhoff/bmeet/issues/38)).

## [0.12.0] - 2026-12-11

### Added
- **Choose how BMeet summarises a meeting:** put `detailed` in `~/.config/bmeet/summary-format` for a follow-up by topic with time ranges, tasks and a short version, or choose `custom` and write `summary-format.md` in the same folder. The default is unchanged. Put your name in `name` to use it instead of “You”. Read a saved follow-up without contacting a model with `bmeet-summarize --print FILE.md [--json]` ([#55](https://github.com/baakhoff/bmeet/pull/55)).

### Fixed
- **Six of the BMeet window's icons were missing:** *Rename…* (in a meeting's menu and the toolbar), *What's New* and *Update…* in the update banner, and the done, cancelled and queued marks in *Transcribe a file*'s list had none. The installer draws the window's icons from SF Symbols, and these six names were not in its table (`macos/tools/make-symbols.swift`). They are now a pencil, an ⓘ, a down arrow, a check, a cross and a clock, and they appear once the update has installed them. A test now fails when the window asks for an icon that has no SF Symbol ([#41](https://github.com/baakhoff/bmeet/issues/41)).
- **Summarising could erase transcript text:** with a `## Summary` heading typed into a transcript, the next summary, the automatic one too, deleted everything from that heading to the next `## ` heading or the end of the file; and a reply with a bare `##` line left part of the old summary behind, to be read as transcript the next time. BMeet now replaces only its own `## Summary` above `## Transcript`, sends the transcript whole and never changes it ([#47](https://github.com/baakhoff/bmeet/issues/47)).
- **Naming speakers could erase a summary:** *Name speakers…* wrote back the transcript as it was when its dialog opened, so a summary (the automatic one starts just as the dialog becomes available) or an edit from another app saved meanwhile was lost without a word. It now reads the file again at *OK*; if it is not what the dialog was opened on, nothing is saved, no voices are remembered and a message says so. A transcript that is read-only, or that the window cannot read whole as UTF-8 (the window reads 16 MiB), is refused before the dialog opens instead of being cut or changed, and *Name speakers…* is greyed out, with the reason, while the window makes a summary of that meeting ([#48](https://github.com/baakhoff/bmeet/issues/48)).
- **The microphone stayed on after Stop or Cancel while the speech model was loading:** when *Free memory after* had released the model (after 5 minutes by default), or at the first dictation after an update, Stop and Cancel only took effect once the model was loaded again, seconds or minutes later. Until then BMeet went on recording: words said after Stop were pasted too, and after Cancel the menu said the dictation was over while the microphone was still on. A Whisper server that never answered kept a dictation *Transcribing* for good. Now Stop and Cancel turn the microphone off the moment you press them: after Stop, what you said up to it is pasted once the model is there, and nothing after it; after Cancel nothing is pasted, also when the load ends later. A dictation now gives the Whisper server 10 minutes to load the model and 60 seconds for a short request, with more time if a request carries more than 30 seconds of audio. If it does not answer in time, BMeet shows *Dictation failed* and turns the microphone off. A recorder that is slow to hand over what it holds at Stop loses nothing, and Russian dictation no longer drops what came after the first 30 seconds of sound that had piled up before the engine heard it ([#46](https://github.com/baakhoff/bmeet/issues/46)).
- **A few words at the start could put a whole meeting in the wrong language:** the speaker pass now listens across the recording. To fix the language yourself, put a code like `ru` in `~/.config/bmeet/meeting-language`; the live transcript and speaker pass will both use it without detection ([#59](https://github.com/baakhoff/bmeet/pull/59)).

## [0.11.0] - 2026-12-02

### Added
- **Meeting summaries through Claude, Codex or an API key, set up in Settings → Summaries (off until you turn them on):** once a meeting's transcript is final (after the speaker pass, however it ended, or at stop with speakers off), BMeet puts a summary above it (overview, decisions, action items, open questions, in the transcript's language), made by your Claude subscription (through the Claude Code you installed and signed in to), your ChatGPT subscription (through Codex) or an Anthropic or OpenAI API key. The page shows whether the program is found and signed in (*Sign In…* opens Terminal with the program's own login), saves an API key to the Keychain (shown afterwards only as saved; BMeet.app never reads or writes the Keychain itself: `bmeet-summarize` does, through `/usr/bin/security`), picks the model, turns *Summarise each meeting by itself* on or off and tests the connection. `summary`, `summary-model` and `summary-auto` are the files; the BMeet window has *Summarise* / *Summarise Again*, and `bmeet-ctl summarize` and `bmeet-ctl summary` work from Terminal. The Claude route runs `claude --safe-mode` with no tools and no saved session, so none of your `CLAUDE.md`, memory or hooks reaches the prompt. **This is the one thing BMeet sends off your Mac: the transcript's text, to Anthropic or OpenAI, and only when you turn it on** ([docs/summaries.md](https://github.com/baakhoff/bmeet/blob/main/docs/summaries.md)).
- **Rename a meeting in the BMeet window:** *Rename…* (also F2 and the list's context menu) gives a meeting another title. It shows in the list, the meeting's header, the search, the delete question and the names the export suggests, and the transcript's first `# Title` line (and its `-speakers.md`) changes with it; everything else in the file stays byte for byte, and the files keep their date-time names. BMeet keeps the title in its own record, `~/.local/share/bmeet/meeting-titles.json`, which wins over the meeting index's title (BMeet's own, which is not written) and which `bmeet-ctl` reads too, so the window and `bmeet-ctl` still pair every meeting with its own file, also two that started in the same minute. Greyed out, with the reason, while the meeting records or is being saved, its speaker pass runs or a summary is being made from the window; refused if the file changed or a speaker pass started while the dialog was open. A title is shown as text, never as markup; the uninstaller keeps the record. Russian texts included ([docs/macos.md](https://github.com/baakhoff/bmeet/blob/main/docs/macos.md#renaming-a-meeting)). Not in this change: renaming the files, `bmeet-ctl rename`.
- **Automatic dictation language:** with two or more dictation languages on, *Automatic* (`~/.config/bmeet/language` saying `auto`) hears which of them you speak and uses it for the dictation, so there is no ⌃⌥⇧H before each one. One language per dictation: BMeet records at once, listens to the first 1.5 s of sound (or until you stop, if that comes first), picks among your languages only, and the model for it (GigaAM for Russian, Whisper otherwise) then hears the dictation from its first word, so nothing said before the decision is lost. When the guess is not sure (a cough, one short word) it takes the language of your last dictation. Nothing changes until you choose *Automatic*; it is first in Settings → Languages, in the menu's *Dictation Language*, and in the ⌃⌥⇧H cycle (*Automatic*, then your languages, then *Automatic* again), and the panel shows *AUTO* until it has picked, then the language (*RU*). Measured with the Mac's voices: every clip from 0.5 s of speech up was right ([docs/macos.md](https://github.com/baakhoff/bmeet/blob/main/docs/macos.md#automatic-dictation-language)).
- **`bmeet-ctl lang auto`** sets it (refused with fewer than two languages on), and `bmeet-ctl status` reports `"language": "auto"`. The BMeet window's language button says *AUTO*.
- **bmeet-whisper's `detect` op takes `"languages"`** and answers the winner among them with `"probabilities"`: WhisperKit's own detection cannot be limited to candidates, so the server runs its public pieces itself (the encoder, one decoder step, a softmax over the candidates' tokens). Without `"languages"` it answers as before, so meetings and files detect as they did.
- **`transcribe/tests/detect_eval.py`** repeats the measurement with the Mac's voices or your own recordings.
- **Hold to talk:** hold ⌃⌥H (or ⌃⌥⌘H for the clipboard) while you speak and let go to stop: the text is pasted. A short press works as before: it starts a dictation and the next press stops it. It works with whatever keys the two dictation shortcuts are set to, and it is a switch, *Hold the dictation shortcut to talk*, in Settings → Shortcuts (`~/.config/bmeet/push-to-talk`, on by default) ([docs/macos.md](https://github.com/baakhoff/bmeet/blob/main/docs/macos.md#hold-to-talk)).
  - A key that repeats does nothing. Letting go before the microphone question is answered ends the start, so no dictation runs that nobody holds.

### Changed
- ⌃⌥⇧H and *Next Language* cycle *Automatic* first when two or more languages are on.
- While *Automatic* is chosen, the dictation engine keeps both GigaAM and Whisper loaded, also when you then dictate Russian (Whisper does the detecting). `unload-after` and memory pressure release both.
- `npu-transcribe --dictate-file FILE --language auto` detects the language (it dictated in English before).
- **The paste waits for ⌃, ⌥ and ⇧ to be up** (one second at most) before it presses ⌘V, so a ⌃⌥ that is still down after a hold does not turn the paste into ⌃⌥⌘V.

### Removed
- **BMeet's island around the camera housing** (0.10.0's *BMeet around the camera*, and its switch *Show BMeet around the camera* in Settings → Features). It was a black shape drawn around the camera housing, not the Dynamic Island, and macOS has no way into the real one. The words while you speak show in the panel at the bottom of the screen again, on every Mac. `~/.config/bmeet/island` is no longer read; a copy of it on your Mac does no harm and can be deleted.

### Fixed
- **A long dictation pushed the dictation panel past the screen's right edge**, on one line that ran off the screen. The panel now keeps its width (680 points at most, less on a narrow screen) and two lines of words: the newest words stay in view, the earlier ones give way to "…", and the whole text is still pasted. The cause: the words' label had no width of its own, so it asked for the whole text's width on one line, more strongly than the window keeps its size, and the window grew to the right. The panel also no longer changes its own height (it was 3 points taller than set with two lines, and 58 instead of 36 before the first word).
- **The menu bar icon should stay white on a dark menu bar** (and black on a light one) after a dictation or a meeting, where it turned black. The likely cause, not yet seen on a screen, is that the tint was set to a color and back to none, which probably left the template image black; BMeet no longer sets a tint on the button at all: the icon is a template, which macOS draws in the menu bar's own color, and while a dictation, a transcription or a meeting is on, the symbol itself is drawn in red or blue at the same size. A poll that changes nothing no longer replaces the image.

### Tests
- **Rename:** `bmeet/app/tests/test_bmeet.py` (`G0_RenameTests`, run with the Linux window's fake voxtype, shared by both platforms) covers *Rename…*: the new title in the list, header, search and `bmeet-ctl recent`; only the title line of the file and its twin changes (CRLF, summary, speakers kept); refusals, a file that changed meanwhile, a failed write; two meetings of one minute and `-meeting-EPOCH.md` / `-speakers.md` copies keep their own files; not while recording, in the speaker pass or while summarising; Summarise keeps the title; Delete drops the record.
- **Summaries:** `macos/tests/test_settings.py` works Settings → Summaries through a check mode with a stand-in `bmeet-summarize` (route, model and switch write their files; the status for a program found, missing and not signed in; Sign In… and Get… note what they would open and open nothing; a key reaches the tool on its standard input and no file; BMeet.app has no Keychain code); `macos/tests/test_macos.py`: `bmeet-meeting` starts the summary once after a speaker pass that ended 0 or 1, and at stop with speakers off, and never while summaries are off; `bmeet/summarize/tests/test_summarize.py` runs the tool against stand-ins and a local server, with the Keychain route against a stand-in `security`.
- The engine's detection with a fake detector: when it runs (once, after 1.5 s of sound, or at the stop), the candidates it is given, a language outside them, the threshold, a failed detection, silence, nothing lost before the decision, both models kept and released; the choice among candidates in bmeet-whisper (a softmax over just those, an unknown code refused); *Automatic* on the Languages page and in the menu, the cycle, and the dictation panel's first line (*LISTENING…  ·  AUTO* until the engine says which language it picked, then that language), in both languages.
- `--menu-check` prints the icon through idle, a dictation, idle, a transcription and idle on a button that is never shown (template or not, the color read from the pixels, the title, `contentTintColor`); `test_settings.py` checks that the plain states are templates, the colored ones are drawn in their color, and no tint is ever set, also after a colored state.
- **The dictation panel:** the new `BMeet --panel-check` lays it out off screen for given words on a given screen size and prints its frame, the words it shows and in how many lines; `test_settings.py` checks that a long dictation keeps the panel on the screen at the width BMeet set, in two lines ending with the newest words (also a draft, and one word longer than the lines), that a short one shows whole, that "…" never cuts a character in two (emoji of several code points, a mark after a space), and that without words only the first line shows, also on a panel that showed words before.
- **`macos/tests/test_settings.py`:** hold to talk through the new `BMeet --talk-check` (scripted presses and releases on a set clock, no keys), the paste's wait for the modifiers, and the switch on the Shortcuts page in English and Russian.
- `macos/tests/test_island.py` is gone with the island, and `--island-check`, `--screen`, `--housing`, `--act`, `--open` and the island's pictures with it. What it pinned that stays is pinned elsewhere: *Automatic*'s *AUTO* in the dictation panel (the first Tests line).

## [0.10.0] - 2026-11-28

A Settings window, BMeet in Russian, and BMeet around the camera housing of a MacBook's screen. Features you don't use can be turned off, models leave memory when nothing uses them, and the speaker pass no longer crashes in Core ML.

**To update:** BMeet 0.9.1 offers this release within a day: **Update to BMeet 0.10.0…** in its menu, or **Update…** in the BMeet window (*Check for Updates…* looks at once). In Terminal, `bmeet-ctl update` does the same. From 0.9.0, run the install line once:

```bash
curl -fsSL https://raw.githubusercontent.com/baakhoff/bmeet/main/install.sh | bash
```

### Added
- **BMeet around the camera:** on a Mac whose screen has a camera housing, BMeet shows what it is doing around it, the way an iPhone's Dynamic Island shows a call. macOS has no API for this, so BMeet draws its own black shape joined to the housing, above the menu bar, over full-screen apps and on every Space ([docs/macos.md](https://github.com/baakhoff/bmeet/blob/main/docs/macos.md#around-the-camera)).
  - **Closed,** beside the housing: a pulsing red dot and the language while you dictate, a spinner while it transcribes, a red dot and the time of a meeting (a pause sign while it is paused, two people for an in-person one), a spinner and *Speakers* during the speaker pass, a check mark and *Saved* for 5 seconds, a warning sign and *Failed* until you have looked at it. Idle, nothing shows.
  - **The words while you speak** open it downward, underlined while they may change. Where the island shows, it takes the place of the dictation panel at the bottom of the screen; without a housing, with the lid closed or with the island off, the panel shows them as before.
  - **Open,** with a click: the state in full, with **Pause** or **Resume** and **Stop** for a meeting, **Stop** and **Cancel** for a dictation, **Open** for the transcript, **OK** for a failure. A click outside, a second click or Esc closes it. It never takes the keyboard focus or activates BMeet, and BMeet holds Esc only while it is open.
  - *Failed* is a speaker pass that did not tell the voices apart, or a notification of BMeet's that something failed during or right after a meeting (not started, not saved, the recorder stopped; the control socket's `notify` op with `"ok": false`). One that comes while the island cannot show (off, the lid closed) is not kept for later.
  - It widens on a spring and grows a little under the mouse; with *Reduce motion* on, it fades.
  - It follows the housing macOS reports, so an older, wider notch gets its own island, and BMeet measures again when the screens change.
  - **Settings → Features → *Show BMeet around the camera*** (`~/.config/bmeet/island`, `on` by default), greyed on a Mac without a housing.
- **A Settings window** in BMeet.app: **Settings… ⌘,** in the menu (in place of the Settings submenu) and *About BMeet*. Five pages behind a toolbar, each control saved at once into its file in `~/.config/bmeet`:
  - **General:** the interface language, start at login, the daily update check, *Free memory after* (`unload-after`: right after use, 1, 5, 15, 30 or 60 minutes), pasting (Accessibility), the settings folder.
  - **Features:** dictation (with the words while you speak), online meetings, in-person meetings, telling speakers apart, remembered voices (with a question that says what is kept; off forgets them), file transcription.
  - **Languages:** every language Whisper knows, with a switch and a search, names in the interface language; the dictation language among the ones that are on. At least one stays on.
  - **Shortcuts:** each shortcut changed by pressing the new keys, or turned off, and registered again at once.
  - **About:** the version, **Check Now** or **Update…**, *What's New*, the models installed and their licences, the log folder.
  - **`bmeet-ctl settings [PAGE]`** opens it on a page (`general`, `features`, `languages`, `shortcuts`, `about`), through the control socket's new `{"op": "settings", "page": "general"}`; the BMeet window's *Settings…* (⌘,) and *About BMeet* use it. A BMeet.app that does not answer gets the folder `~/.config/bmeet`, as *Settings…* opened before.
- **Features can be turned off** (Settings → Features, or `~/.config/bmeet/dictation`, `meetings`, `in-person-meetings`, `file-transcription` saying `off`). A feature that is off is gone at once, and back when it is turned on:
  - **BMeet.app:** its shortcuts are not registered, its menu items go, and a dictation that runs is cancelled. The control socket's `dictate` and `meeting` ops refuse it (a meeting that runs can still be stopped). Finder's services stay, as macOS takes them from the signed Info.plist; with file transcription off they say so in a notification and transcribe nothing.
  - **The BMeet window,** while it is open: the feature's buttons, menu items and shortcuts (⌘3, ⌘O) go; the *Meetings* and *Transcribed Files* pages keep their lists.
  - **`bmeet-ctl`:** `dictate`, `lang` and `meeting start` refuse, with status 3.
- **BMeet in Russian:** BMeet.app (its menu, the Settings window and its notifications), the BMeet window and the meeting notifications, after Settings → General → *Language* (`~/.config/bmeet/interface-language`: `system`, `en` or `ru`).
  - `system`, the default, is the first of the Mac's preferred languages that is English or Russian. So on a Mac whose language is Russian, BMeet speaks Russian after this update; choose *English* to keep it as it was.
  - BMeet.app changes language while it runs; an open BMeet window offers **Restart**.
  - On a Mac whose language is Russian, Finder's services and the permission questions are in Russian too. A file transcription's notification, command-line output and transcripts stay English.
- **The engine in the BMeet window's *Transcribe a File*:** *Automatic* (GigaAM v3 for Russian, Whisper turbo otherwise), *GigaAM v3 (Russian)*, *Whisper large-v3 turbo* or *Whisper small*. Before, the page offered only a Whisper size, so GigaAM could not be chosen or seen, though BMeet already used it for Russian. GigaAM is offered when it is installed and Russian is one of your languages; it sets the language to Russian, and Translate turns it off. The *Options* column says what ran (`GigaAM v3 · ru`), and *Transcribed Files* names the model (`GigaAM v3`, `Whisper turbo`).
- **Models are released when nothing uses them,** by one setting: Settings → General → *Free memory after* (`~/.config/bmeet/unload-after`, in minutes: 0–60, default 5; `0`: right after each use). Each process reads it when it decides, so a change applies without a restart. What each process holds and when it lets go: [docs/macos.md](https://github.com/baakhoff/bmeet/blob/main/docs/macos.md#memory).
  - **bmeet-whisper** releases each model `unload-after` after its last use. The install's model (turbo) gets the whole time; small (for translating) and a copy on the CPU get at most 3 minutes. Before, turbo stayed loaded until the server exited, 10 minutes after the last request.
  - Only requests that use a model count. A client that only looks whether the server is up, or asks for its status, no longer keeps the server and turbo alive. The server exits once it has held no model and had no work for 10 minutes.
  - Its `status` says what is loaded, since when and when it goes. A new `unload` op releases every model, or one. `bmeetmac.whisper_unload()` is its client, and the installer's warm-up uses it to let go of small at once.
  - **Dictation:** BMeet.app ends the speech engine after `unload-after` without a dictation (it was 15 minutes), or right after each one with `0`, and when dictation is turned off. The engine (`npu-transcribe --dictate`) also releases GigaAM on the same clock by itself, and loads it again at the next dictation. It starts recording first, so nothing said meanwhile is lost.
  - **Memory pressure:** bmeet-whisper releases its models on macOS's memory-pressure warning or critical event, once the request that runs (if one does) is done, and says so in `whisper.log`. The dictation engine reads the same level on its idle tick, every 30 s while it holds a model (one system call, no process).
- **`npu-transcribe --queue`:** runs started with it go one at a time (a lock in the runtime folder, which a crash lets go of too). A file started while another is being transcribed then waits instead of loading the models a second time. Finder's services do not pass it yet.

### Changed
- **BMeet.app follows the files in `~/.config/bmeet`** while it runs (within 2 s), whoever wrote them: the shortcuts in `hotkeys` and a feature's switch no longer need a restart.
- **Languages in *Transcribe a File*:** *Detect automatically* and the languages that are on; English is no longer always offered.
- **`bmeet-ctl status`** adds `features` and `interface_language`. Its `live_dictation` is `on` without the file, as BMeet.app reads it (it said `off`), and its `language` is always one of `languages` (the first, when the file names none of them).

### Fixed
- **The speaker pass crashed in Core ML (status -11), and the meeting lost its speakers.** The installer's checks of the Core ML models could crash the same way. Now every Core ML input is a copy that BMeet keeps until Core ML has let go of it, so Core ML's release never frees anything (`bmeetmac.coreml_predict`, used by npu-transcribe and `macos/prepare-coreml`).
  - The cause: Core ML keeps a prediction's inputs after `predict()` returns, and later lets go of them on a thread of its own (`MLE5ExecutionStream`'s reset queue, 1.2 s after GigaAM's first prediction). coremltools 9.0 passes numpy arrays to it without a copy, and drops its reference to them there, without Python's lock. When that was an array's last reference, numpy freed it on a thread Python does not know, and Python crashed (`EXC_BAD_ACCESS` at `0x10`). The details: [docs/npu-transcribe.md](https://github.com/baakhoff/bmeet/blob/main/docs/npu-transcribe.md#findings-and-workarounds).
- **A speaker pass that crashed left no word of it:** the transcript stayed the live one (*You* / *Remote*, or *Room*), with nothing to say why. Now a pass that ends badly leaves a line under the transcript's Meeting Info: the voices were not told apart, and why (it crashed, was ended, or failed). When npu-transcribe could not report it itself (a crash or a kill), a notification says so too.
- **A translation, or the installer's warm-up, displaced turbo:** the server kept loaded the model of the last transcription, so one use of small made turbo the one released after 3 minutes. Turbo now keeps its time whatever was used last.
- **bmeet-whisper's `status` listed the models it had already released.**
- **An empty *Meetings* or *Transcribed Files* list in the BMeet window showed nothing:** the text that says it is empty never appeared. It does now.

### Tests
- `macos/tests/test_macos.py`, with the real bmeet-whisper and stand-in models (`BMEET_WHISPER_TEST=1`, tests only):
  - a model goes after `unload-after` while clients keep looking and asking for the status;
  - `unload`;
  - the setting is read when it is needed;
  - memory pressure, injected with a test-only op;
  - turbo keeps its time after small;
  - the server exits when idle.
- The speaker pass:
  - one that is killed leaves the line and a notification;
  - one that fails leaves the line without a second notification;
  - one that works leaves neither.
- `CoreMLPredict`: `coreml_predict` through coremltools' own `predict()` code, with a stand-in for Core ML that keeps what it is given: Core ML gets only the copies BMeet watches (a float16 input too), and they are freed once it lets go.
- `CoreMLInputs`, local only (CI has no models): the installed GigaAM, Nemotron and TitaNet on the Neural Engine, on Russian speech made with `say`, with pauses after each prediction longer than Core ML takes to let go of its inputs; and a speaker pass of an in-person recording.
- `transcribe/tests/test_dictation.py`: the dictation engine releases its model when idle, loads it again for the next dictation, reads `unload-after` when it is needed, and lets go on memory pressure.
- **Tests no longer reach the BMeet.app running on the Mac:**
  - `bmeet/dictate/tests/test_dictate.py` ran `bmeet-ctl` on its Mac path, which sent `dictate` to the real control socket and started dictations from the microphone in the running BMeet.app. Its commands now take bmeet-ctl's Linux path in a runtime folder of their own, and the file refuses to start a command that could reach the Mac's.
  - The meeting tests posted real notifications through `osascript`. A test's notifications now go to a file (`BMEET_NOTIFY_LOG`), and with a test's runtime folder (`BMEET_RUNTIME_ROOT`) `bmeetmac.notify` never runs `osascript`.
  - bmeet-ctl's tests fail instead of running `open` (which would open BMeet.app) or `osascript`.
- `macos/tests/test_settings.py`, through BMeet's own check modes, which show nothing and use a test's own folders: every Settings page in English and Russian fits a 13-inch screen and cuts no text; each feature off removes exactly its menu items and shortcuts; the controls write the files as HotKeys.swift and the rest read them back; shortcuts are registered again with macOS as the switches change (⌃⌥⇧⌘ with F13–F20 only); the control socket refuses what is off; the translations in the bundle.
- `macos/tools/check-strings.py` (CI's lint job): every text of BMeet.app has its Russian line, and no line is left over.
- `macos/tests/test_island.py`, through BMeet's new `--island-check` and a screen and housing given to any check (`--screen`, `--housing`), all off screen: the island centred on this Mac's housing and an older notch, at least as wide and as tall; none without a housing or with the switch off, and the dictation panel instead (a real dictation with the stand-in engine); every state, closed and open, in English and Russian with no text cut short, outside the island or under the camera; the Features page's row; clicks, Esc, hover and the controls, and Esc let go however the open island goes (the state ends, the switch, the housing); the states BMeet derives from `bmeet-ctl status`, its notifications and a stop's output; pictures of every state (`docs/macos-island-*.png`).
- **`bmeet/app/tests/test_bmeet.py`:** every text of the window and of bmeet-meeting's notifications has its Russian line (a test reads the sources); the window in Russian; a notification reaching a stand-in BMeet.app in Russian; the engine choice; the feature switches while the window is open, the Mac menus; `bmeet-ctl settings` with a stand-in control socket in a runtime folder of the test's own.

## [0.9.1] - 2026-10-27

### Added
- **Updates from the menu bar:** when a new release of BMeet for macOS is out, BMeet's menu shows **Update to BMeet X…**, and a notification says so once. Update opens Terminal with the new release's installer, which quits BMeet and opens the new one at the end. *Check for Updates…* asks now. The BMeet window shows the same, with **What's New**. In Terminal: `bmeet-ctl update`, or `bmeet-ctl update --check` to only look.
  - BMeet asks GitHub for its releases once a day, with no data about you or your use of BMeet. *Settings → Check for Updates Automatically* turns that off.
  - An update keeps the options you installed with (`--no-start` and the like). The installer keeps them in `~/.local/share/bmeet/install-options`.
  - It waits while a meeting is recorded or its speaker pass runs.
  - A BMeet window that was open during an update offers **Restart**, so it runs the new version.
  - Coming from 0.9.0, which has no update check: run the install line once.

## [0.9.0] - 2026-10-27

BMeet on Macs with Apple silicon: everything it does on Linux, with the models on the Neural Engine. The first release of BMeet for macOS.

Install (M1 or later, macOS 14.2 or later; no sudo):

```bash
curl -fsSL https://raw.githubusercontent.com/baakhoff/bmeet/main/install.sh | bash
```

### Added
- **macOS (M1 and later, macOS 14.2+):** the same one-line install (`install.sh` hands over to `macos/install.sh`; no sudo). It brings dictation, meeting transcripts with who said what, in-person meetings, file transcription, the BMeet window and the Chrome mute extension. Details, measurements and the differences from Linux are in `docs/macos.md`.
  - **The models on the Neural Engine,** Apple's NPU, with the CPU as the fallback, as with the Intel NPU on Linux:
    - **Whisper large-v3-turbo:** WhisperKit's Core ML models in `bmeet-whisper`, one server that every process shares (the model is loaded once on an 8 GB Mac; dictation goes first). A 23 s talk took 3.0 s on an M1.
    - **GigaAM v3, Nemotron 3 Diarization and TitaNet:** from the same pinned files as on Linux, built into float16 Core ML programs at install time by `macos/prepare-coreml`. GigaAM takes 112 ms per 30 s, the Nemotron encoder 72 ms per step, TitaNet 44 ms per 16 fingerprints; 98–99 % of their ops run on the Neural Engine, and each build is checked against the CPU.
  - **BMeet.app,** a menu bar app (Swift):
    - shortcuts: ⌃⌥H dictate, ⌃⌥⌘H to the clipboard, ⌃⌥M meeting, ⌃⌥⇧M in person, ⌃⌥⇧H language;
    - the menu bar icon and menu (the panel widget's job);
    - a floating panel with the words while you dictate, then a paste with ⌘V;
    - Finder's *Transcribe with BMeet* services, notifications, start at login.
    - Everything that records or pastes runs inside it, so macOS asks for the microphone, the system audio and Accessibility once, for BMeet.
  - **`bmeet-record`:** the microphone and the system audio (a Core Audio tap), in bmeet-meeting-audio's layout and lined up by hardware time.
  - **`bmeet-meeting`:** the meetings voxtype runs on Linux. The meeting audio stays on a RAM disk, never on the disk.
  - **The BMeet window:** the Linux app itself, inside `BMeet.app` (`macos/window/launcher.c` runs its Python in the bundle, so it is *BMeet* in the Dock).
  - **Health check and uninstall:** `macos/verify.sh` checks the install. `uninstall.sh` removes it (`--purge` also deletes the models).
  - **A Mac look:**
    - The window has SF Symbols drawn at install time, a Finder-style sidebar, Apple's system colors, transcripts in macOS's type, and the Mac menus (⌘1–3, ⌘F, ⌘O, ⌘,). Its texts say ⌃⌥ and Finder.
    - The menu bar menu has SF Symbols and native shortcut glyphs.
    - The dictation panel's dot pulses while BMeet listens.
  - **The installer on a Mac:**
    - Nine numbered steps with ✓ and timings, a spinner for the long ones, and the details in `~/Library/Logs/BMeet/install.log`.
    - It installs the Command Line Tools (Apple's own window) and offers Homebrew when they are missing.
    - `BMEET_REF=BRANCH` tries a branch with the same one line.
    - It warns when iCloud syncs your Documents folder, because the meeting transcripts saved there then go to iCloud too.
    - Each Core ML build is compared with the CPU, and a build that does not match stops the install. Interrupted model downloads resume.
  - **When something goes wrong in a meeting:**
    - Quitting BMeet during a meeting asks first, then stops and saves the meeting.
    - If the recorder stops (or the RAM disk is full), BMeet says so, stops the meeting and keeps what was recorded.
    - If BMeet may not write to Documents, the transcript goes to `~/.local/share/bmeet/meetings`, and BMeet says so.
    - A live transcript that did not finish is kept, marked incomplete, instead of being thrown away with the audio.
    - Switching headphones, AirPods or the output device during a meeting keeps both tracks right: the recorder follows the new device and does not drift.
  - **Dictation:** text pasted with ⌘V does not go to your other devices through Universal Clipboard, and clipboard managers skip it.

### Fixed
- **Words were lost from a dictation, or from a live meeting phrase, in clean speech** (on Linux too; in its changelog under *Unreleased*):
  - BMeet tells sound from quiet by the background noise, which it takes from the quietest tenth of the last 30 s. In the first seconds there may be no quiet in that window, and then the "noise" was speech.
  - With clean speech (−13 to −19 dBFS: a close microphone, synthetic speech) the threshold rose to −12.7 dBFS. A pause was heard in the middle of a sentence, the words before it became final too early, and the words after the cut were lost.
  - A "noise" louder than −30 dBFS is speech, so anything louder than −30 dBFS is then sound (`LIVE_SPEECH_DBFS`). A real background keeps the 12 dB margin as before, so a loud room still has its pauses.
  - Found on a Mac, where the slower passes on the Neural Engine made it show. `transcribe/tests/test_dictation.py` has the case, and a loud room too.

### Tests
- **`macos/tests/test_macos.py`** (CI: a new macOS job on Apple silicon) tests, without models or permissions:
  - the Whisper server protocol;
  - bmeet-record, playing files instead of the devices;
  - a whole meeting through bmeet-meeting, with a stand-in transcriber;
  - bmeet-ctl's commands to BMeet.app.
- **The app's tests on a Mac:** they run there too (`BMEET_PLATFORM=linux` runs the Linux window with its fake voxtype), and keep their files out of your own Trash.

[Unreleased]: https://github.com/baakhoff/bmeet/compare/macos-v0.12.0...main
[0.12.0]: https://github.com/baakhoff/bmeet/releases/tag/macos-v0.12.0
[0.11.0]: https://github.com/baakhoff/bmeet/releases/tag/macos-v0.11.0
[0.10.0]: https://github.com/baakhoff/bmeet/releases/tag/macos-v0.10.0
[0.9.1]: https://github.com/baakhoff/bmeet/releases/tag/macos-v0.9.1
[0.9.0]: https://github.com/baakhoff/bmeet/releases/tag/macos-v0.9.0
