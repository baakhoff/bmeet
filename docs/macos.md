# BMeet on macOS (Apple silicon)

BMeet runs on Macs with Apple silicon (M1 and later) with macOS 14.2 or later. On Linux the speech models run on the Intel NPU. On a Mac they run on the **Neural Engine**, Apple's NPU, and the CPU is only the fallback. The features are the same:
- dictation;
- meeting transcripts with who said what;
- in-person meetings;
- file transcription;
- the app;
- the Chrome mute extension.

The transcription engine (`transcribe/npu-transcribe`), the app and the Chrome extension are shared with Linux. The Mac-only parts live in `macos/`.

![The BMeet window on a Mac](macos-window.png)

## Install

The installer is the same one line as on Linux. On a Mac `install.sh` hands over to `macos/install.sh`:

```bash
curl -fsSL https://raw.githubusercontent.com/baakhoff/bmeet/main/install.sh | bash
```

It installs the latest release of BMeet for macOS. The Mac has a release line of its own, separate from Linux: its version is `macos/VERSION`, its releases are the tags `macos-vX.Y.Z`, and what changed is in [macos/CHANGELOG.md](../macos/CHANGELOG.md). How a release is made: [releasing.md](releasing.md).

It goes through nine numbered steps, each with a ✓ and how long it took, a spinner for the long ones and their details in `~/Library/Logs/BMeet/install.log` (on a failure, the last lines of it are shown). Starting from a new Mac:

- **Command Line Tools missing:** macOS shows its own window to install them, and the installer waits.
- **Homebrew missing:** it offers to run Homebrew's official installer, which asks for your password itself.

To try a branch before it is released, name it (`BRANCH` below; `main` is the code that will be in the next release):

```bash
curl -fsSL https://raw.githubusercontent.com/baakhoff/bmeet/main/install.sh | BMEET_REF=BRANCH bash
```

What it needs and what it does:

- **Needs:**
  - the Command Line Tools (`xcode-select --install`; Xcode itself is not needed);
  - [Homebrew](https://brew.sh);
  - about 5 GB of free disk.
  - No sudo.
- **Installs:**
  - `python@3.13` and `ffmpeg` with Homebrew;
  - a Python venv in `~/.local/share/bmeet/venv`;
  - the models in `~/.local/share/npu-models` (about 1.6 GB, every download checked against a pinned hash);
  - `~/Applications/BMeet.app`;
  - `npu-transcribe`, `bmeet-ctl` and `bmeet` in `~/.local/bin`.
- **Builds:**
  - BMeet's Swift parts, with the Command Line Tools;
  - the Core ML versions of GigaAM and the speaker models (`macos/prepare-coreml`, a few minutes).
- **Warms up:** macOS compiles each model for the Neural Engine the first time it is loaded (Whisper turbo: about 2 minutes on an M1). The installer does that once at the end, so the first dictation does not wait.

Options are the Linux ones that apply: `--languages "en ru"`, `--no-turbo`, `--no-speakers`, `--no-gigaam`, plus `--no-start` (do not start BMeet.app, and not at login) and `--skip-system` (no Homebrew packages). **Update:** when a new release of BMeet for macOS is out, BMeet's menu shows **Update to BMeet X…**, and a notification says so once. It opens Terminal with the new release's installer, which uses the options you installed with. BMeet asks GitHub once a day; *Check for updates automatically* in Settings → General turns that off, and *Check for Updates…* in the menu (or *Check Now* on the About page of the Settings window) asks now. In Terminal: `bmeet-ctl update` (or `--check` to only look). Running the install line again works too. **Uninstall:** `bash ~/.local/share/bmeet/src/uninstall.sh`. `--purge` also deletes the models, the download and build cache, and the keys BMeet saved in the login Keychain: the summary keys and the Slack token (`com.bmeet.bmeet.summary`, `com.bmeet.bmeet.slack`). A key that `security` says is not there is not mentioned; but the tool gives that same answer when its search fails, so a quiet one is not proof that the key was absent. One that `security` fails to remove otherwise is named as not removed or confirmed (a failure does not prove the key is still there), and the last lines say how to remove it by hand; the uninstall still ends with status 0. Without it the keys stay, and the uninstaller's last lines say so; with BMeet gone, Keychain Access deletes them too.

**An update or an uninstall while a meeting is on:** neither takes BMeet down under a meeting. While one is recorded or paused, they stop and say to stop it first; while a stop is still saving or a speaker pass runs, they say to run them again in a few minutes. Before the update replaces the first file a meeting runs on (the program files, the Python environment, the recorder, the Whisper server), and before the uninstaller removes anything, they ask the installed BMeet to reserve it: its `bmeet-meeting` in `~/.local/share/bmeet/src`, the one BMeet.app and `bmeet-ctl` start, also when the uninstaller runs from another copy. Once it confirms the reservation, no meeting starts, from BMeet.app, a shortcut or `bmeet-ctl`, until they give it back, and a start that gets to that runner says *Meeting NOT started*: *BMeet is being updated or removed* (while the update swaps the program files or the Python environment, a start cannot get that far). While a save that began after its first look still runs, the update waits for it, for up to 5 minutes: it asks every 5 seconds, and its last question and its last try to reserve can end a few seconds after that. It tries to give BMeet back before it starts it again, and also when it fails or is stopped with Ctrl-C (that works when the installed runner and its Python do); one that is killed cannot, and its reservation counts for nothing once a start confirms, by asking macOS (`ps`), that its process is gone or that its ID belongs to another process. The uninstaller keeps it to the end. When the installed BMeet cannot give a reservation (one from 0.12.0 or older, which knows neither the reservation nor the question, answers that it has none to give; or the runner is missing, fails, or does not answer within 5 seconds), the update and the uninstaller go on with their looks alone. When it refuses one (a meeting is recorded or saved, or another run of the installer holds it), they stop. They look at what it leaves behind (the meeting state, the recording folder of a meeting being stopped, a speaker pass) before they start and again before they quit BMeet.app, replace the Whisper server or detach the RAM disk, but a meeting started in between (from BMeet.app or `bmeet-ctl`) is not kept from starting.

### Permissions

macOS asks once for each, the first time BMeet needs it. They are all for **BMeet**, because everything that records, pastes or saves runs inside BMeet.app.

| Permission | When it is asked | Without it |
|---|---|---|
| Microphone | the first dictation or meeting | nothing can be recorded |
| System Audio Recording | the first meeting | the other side of a call is silent: only *You* is transcribed |
| Accessibility | the first dictation that should be pasted | the text stays on the clipboard (press ⌘V); BMeet says so |
| Screen & System Audio Recording | a [meeting with video](#a-meeting-with-video), if macOS asks: you choose the window in macOS's own picker | a meeting with video does not start; the others are not affected |
| Documents folder | the first meeting transcript | it is saved in `~/.local/share/bmeet/meetings` instead, where the window and `bmeet-ctl` find it too; BMeet says so |

**iCloud:** the transcripts go to `~/Documents/Meetings`. If iCloud Drive syncs your Desktop and Documents folders (System Settings → Apple Account → iCloud → iCloud Drive), it uploads them too, and the movies of meetings with video, which are in the same folder. The installer tells you when that setting is on. The audio of a meeting without video is saved only when its words are in no transcript (see *Troubleshooting*), and then in `~/.local/share/bmeet/meetings`, outside Documents, so iCloud Drive does not upload it.

They can be changed later in System Settings → Privacy & Security. BMeet is signed "ad hoc" (no Apple developer certificate), so after an upgrade macOS may ask for them again. To avoid that, sign with an identity of your own: run the installer with `BMEET_SIGN_IDENTITY="Your identity" ./install.sh` (`security find-identity -p codesigning` lists yours).

## Use

BMeet lives in the menu bar: a microphone. It turns red while you dictate or a meeting records, and shows the meeting's time.

| | |
|---|---|
| **⌃⌥H** | dictate: press, speak, press again (or hold it while you speak and let go: [below](#hold-to-talk)). The text is pasted where you were typing |
| **⌃⌥⌘H** | the same, but only copied to the clipboard |
| **⌃⌥M** | start or stop a meeting transcript (microphone + system audio) |
| **⌃⌥⇧M** | start or stop an in-person meeting (microphone only, split by voice) |
| **⌃⌥⇧H** | next dictation language: *Automatic*, then the languages that are on in their order (with two or more on), then *Automatic* again. The notification says which, *Dictation language: Automatic* too |
| Menu bar icon | the same, plus pause and resume, languages, recent transcripts, *Open BMeet…*, *Settings… ⌘,* (the [Settings window](#settings)) |
| Finder | right-click audio or video → *Quick Actions* or *Services* → *Transcribe with BMeet*, *… with Speakers*, *Translate Speech to English*, *Open in BMeet* |
| Terminal | `npu-transcribe talk.m4a`, `bmeet-ctl status`, `bmeet` (the window), as on Linux |

A feature turned off in Settings → Features is gone from the menu and its shortcuts are free for other apps; the menu shows only what is on (with everything off, its first line says so). A meeting that runs can always be stopped from the menu, even with meetings turned off.

While you dictate, a small panel at the bottom of the screen shows the words as you say them. It is underlined while a word may still change, and it floats over full-screen apps too. It keeps its width and two lines of words: in a long dictation the newest words stay in view and the earlier ones give way to "…" (all of them are pasted). It never takes the keyboard focus, so the text goes where you were typing. When you stop, BMeet puts the text on the clipboard, presses ⌘V, and gives you your clipboard back. Stop and Cancel turn the microphone off at once, also while the speech model is still loading (after *Free memory after*, or at the first dictation after an update): what you said up to Stop is pasted once the model is there, and nothing after it. `~/.config/bmeet/live-dictation` saying `off` hides the words (the panel then only shows *Listening…*).

### A meeting with video

*Start Meeting with Video…* in the menu records an online meeting and one window with it. It has no shortcut, and nothing starts it by itself.

1. BMeet says what it will record: the window, which sound, and your microphone. **Tell the others that you record them**; BMeet does not tell them.
2. *Choose a Window…* opens macOS's own picker. You choose one window, each time anew: BMeet refuses a screen or a whole application, and does not remember what you chose. Nothing is recorded before you choose. Cancelling the picker, or *Cancel Choosing a Window* in the menu, starts nothing.
3. The meeting starts once the window gives a picture. If it gives none within 10 seconds (a window in the Dock, say), no meeting starts, and BMeet says so.

From then on it is a meeting like any other: ⌃⌥M or the menu stops it, the menu pauses and resumes it, and it gets its transcript. The menu bar shows a camera while it records. The menu says what is recorded, that the video is paused, that it is being saved, or why it ended.

**The sound** (Settings → Features → *Sound of a meeting with video*, `video-audio`) is chosen before the meeting. A meeting that runs keeps the one it started with:

| | What is recorded next to your microphone |
|---|---|
| **The window's application** (`app`, the default) | What that application plays. macOS gives the sound by application, not by window: with a call in a browser, its other tabs and windows are in it too. Other applications are not, in the movie or in the transcript |
| **Everything this Mac plays** (`system`) | Every application's sound, notifications and music too. The picture stays the one window |

BMeet never changes from one to the other by itself. If the application plays nothing, the other side is silent. If its sound comes in a form BMeet cannot read, the menu says so, and only the window and your microphone are recorded.

**The movie** is an MP4 (H.264, one sound track with both sides) next to the transcript, with the same name: `~/Documents/Meetings/YYYY-MM-DD_HHMM-meeting.mp4`. If there is a file of that name, it becomes `…-meeting-2.mp4`: nothing is overwritten. *Show the Last Video in Finder* in the menu shows it. BMeet makes it after the stop, while the transcript is finished; you can start another meeting meanwhile. Pauses are left out. BMeet never deletes a finished movie, also not when you delete the meeting in BMeet.

**Where it is meanwhile:** the picture goes to the disk while the meeting records (`~/.local/share/bmeet/meetings/NAME-video`), because the RAM disk is too small for it. At the stop, a copy of the meeting's sound goes there too. BMeet deletes that folder once it has read the finished movie back. When the movie cannot be made, the folder stays, and *The video was not saved: Show Its Parts* in the menu shows it. When something of the recording is missing or damaged (BMeet crashed while it recorded, say), the movie is made of the rest, the folder stays too, and the menu says *The last video is not complete: Show Its Parts*. A movie that BMeet or the Mac did not finish is made at the next start of a meeting. An hour of video takes up to about 2.7 GB, and the same again while the movie is made.

**What to know:**

- **The meeting ends with the window.** When the window is closed or its stream ends, BMeet stops the meeting, says why, and saves the transcript and the video up to that point. It does not go on with another window or with sound alone. macOS says that a window was closed from version 15.2 on; on an older one, the movie may keep the window's last picture until you stop the meeting.
- A window in the Dock gives no new pictures: the movie keeps the last one, and the sound goes on.
- The window's menus, sheets and pop-up windows are windows of their own, and are not recorded.
- The movie keeps the shape the window had at the start, at most 2560 pixels on the longer side. A window that changes its shape later is fitted into it.
- During a pause nothing is written, but macOS may go on showing that BMeet records the window, because BMeet keeps its stream open for the resume.

### Renaming a meeting

*Rename…* in the BMeet window's Meetings page (also in the list's context menu, and **F2**) asks for a new title, prefilled with the current one. The title is tidied (line breaks, tabs and runs of spaces become one space; at most 200 characters; it cannot be empty) and shows in the list, the meeting's header, the search, the delete question and the file names the export suggests. The transcript's own first line, `# Title`, changes with it, and the same line in its `-speakers.md` next to it; everything else in the file is kept byte for byte (Meeting Info, summary, speakers, text, line endings). It is written atomically, and if the file changed while the dialog was open nothing is changed and the window says so. The files keep their date-time names (`2026-11-30_1437-meeting.md`): BMeet finds a finished meeting's file by that name, and by the title when two meetings started in the same minute, but for a failed meeting with a kept recording it uses only a transcript explicitly recorded in the index for that meeting.

BMeet keeps the title in a record of its own, `~/.local/share/bmeet/meeting-titles.json` (`{"version": 1, "titles": {meeting id: title}}`, written atomically and readable only by you), and it wins over the title in the meeting index, which BMeet does not change. `bmeet-ctl` reads the same record, so its list (`bmeet-ctl recent`, the menu's *Recent Transcripts*) and its choice of file agree with the window. Deleting the meeting in the window drops its entry. *Rename…* is greyed out, with the reason, while the meeting is recording or just stopped and being saved, while its speaker pass runs (the pass writes the file when it ends) and while a summary is being made from the window; it also looks again at the speaker pass when you press *OK*, as one may have started while the dialog was open. A title you type is shown as text, never as markup, and a lone character that cannot be saved becomes a “?”. A summary that starts by itself after the pass does not tell the window: a rename that lands meanwhile wins, and the summary says so and can be made again. A meeting with no Markdown copy has no file to change: only the record changes. A record that cannot be read as version 1 (damaged, or written by another version) is shown as no titles and, before the next rename replaces it, kept next to it as `meeting-titles.json.bad`; one that cannot be opened is not written over, and the rename says so. The uninstaller keeps the record, as it keeps the transcripts. There is no `bmeet-ctl rename`, and renaming does not rename the files.

### Naming speakers

*Name speakers…* is greyed out, with the reason, while the window is making a summary of that meeting. It refuses, with the reason and before the dialog opens, a transcript that is read-only or that cannot be read in full as UTF-8 (the window reads up to 16 MiB). When you press *OK* it reads the file again: if it is not what the dialog was opened on (an automatic summary arrived, or another app saved it), it says so and changes nothing, and no voices are remembered. Otherwise only the names change; the rest of the file, its line ends and its permissions stay as they were.

### Hold to talk

The two dictation shortcuts work two ways on the same key. A press starts a dictation at once. If you let go of the key within 0.35 seconds, nothing more happens: the dictation runs until the next press, as above. If you hold it for 0.35 seconds or longer, letting go stops the dictation and the text is pasted (or copied, for ⌃⌥⌘H). The same goes for whatever keys the two shortcuts are set to in Settings → Shortcuts. The language and meeting shortcuts are not held.

- **A key that repeats does nothing:** a press that arrives while BMeet knows the key is still down is ignored, so a held key never stops its own dictation.
- **Before the microphone has answered** (the first time, while macOS asks): a quick release changes nothing, and the dictation starts when you allow it. After a hold of 0.35 seconds or more, or a second press, nothing starts at all, because nobody is holding the key by then.
- **The paste waits for the keys:** after a hold, ⌃ and ⌥ may still be down when the text is ready. BMeet waits until ⌃, ⌥ and ⇧ are up (⌘ is the one key the paste needs), for one second at most, and then pastes anyway. The ⌘V BMeet posts carries ⌘ alone as its own flags, which most apps read, but an app that asks the keyboard for the modifiers itself would see ⌃⌥⌘V.
- **A release BMeet never hears** (it let go of the shortcuts while you held the key, for example while Settings → Shortcuts records one) leaves the dictation running as after a tap, and the next press after it is a press again.
- **The switch:** *Hold the dictation shortcut to talk* in Settings → Shortcuts, `~/.config/bmeet/push-to-talk`, `on` (the default) or `off`. Off, letting go does nothing, as before; it is read each time a key is let go. It is greyed while dictation is off.
- **Linux** is not touched: KDE's global shortcuts give no release event.

### How it looks

- **The window:** the same window as on Linux, dressed as a Mac app.
  - Its icons are SF Symbols, drawn on your Mac by the installer (`macos/tools/make-symbols.swift`), in light and dark versions. An icon the window uses needs its line in that file's table, or it shows no icon on a Mac; `bmeet/app/tests/test_bmeet.py` checks that each has one.
  - A Finder-style sidebar, Apple's system colors for the states.
  - Transcripts in macOS's type: small gray section labels, the speakers in accent blue, the times in gray.
  - The menus a Mac app has: *View* → Meetings ⌘1, Transcribed Files ⌘2, Transcribe a File ⌘3; ⌘F to search, ⌘O to transcribe files; *Controls* for dictation and meetings. *Settings…* (⌘,) and *About BMeet* open BMeet's Settings window (`bmeet-ctl settings`, `bmeet-ctl settings about`); a BMeet.app that does not answer gets the settings folder instead.
  - Its texts name ⌃⌥ and Finder where Linux's name Meta and Dolphin.
  - It speaks BMeet's interface language, English or Russian, and so do the meeting notifications; after a change, the open window offers **Restart**.
  - A feature turned off in the settings (dictation, online or in-person meetings, file transcription) leaves the window while it is open, with its menu items and shortcuts (⌘3, ⌘O). The Meetings and Transcribed Files pages keep listing what was made.
  - *Transcribe a File* offers the engine: *Automatic* (GigaAM v3 for Russian), *GigaAM v3*, *Whisper turbo*, *Whisper small* ([npu-transcribe.md](npu-transcribe.md)).
- **The menu bar:** each item has an SF Symbol, and the shortcuts show the Mac way, from the same `hotkeys` file. The first line shows the state with a colored dot.
- **The dictation panel:** a red dot pulses while BMeet listens, next to the language (*AUTO* with *Automatic* until it has picked one, then that language).
- **The Settings window:** a toolbar with seven pages, as in Apple's own apps (below).

![… and in dark mode](macos-window-dark.png)

## Settings

![The Settings window: Features](macos-settings.png)

**Settings… ⌘,** opens BMeet's Settings window, *About BMeet* opens its About page, and `bmeet-ctl settings [general|features|languages|shortcuts|about|summaries|sharing]` opens the page it names. Each control saves at once, into its file in `~/.config/bmeet` (the same files as on Linux, one value per file, a missing file meaning the default), and BMeet follows it at once: a shortcut is registered again, a menu item comes or goes, without a restart. BMeet also follows changes made to those files by hand, within two seconds. The BMeet window and `bmeet-ctl` read the same files.

| Page | What is on it |
|---|---|
| **General** | *Language*: BMeet's interface language, *System*, *English* or *Русский* (`interface-language`). *Start BMeet at login* (`start-at-login`). *Check for updates automatically* (`update-check`). *Free memory after*: right after use, 1, 5 (the default), 15, 30 or 60 minutes (`unload-after`): how long a speech model stays in memory after its last use; loading Whisper turbo again takes a few seconds, and a few minutes the first time after an update, while macOS compiles it. *Pasting*: whether macOS lets BMeet paste (Accessibility), with *Allow Pasting…* (shown while dictation is on). *Open in Finder* for the settings folder |
| **Features** | Switches for **dictation** (`dictation`, with *Show the words while you speak*, `live-dictation`, under it while dictation is on), **online meetings** (`meetings`, with *Sound of a meeting with video*, `video-audio`, under it), **in-person meetings** (`in-person-meetings`), *Tell speakers apart* (`speakers`), *Remember voices* (`remember-voices`) and **file transcription** (`file-transcription`), each with a line on what it does |
| **Languages** | The dictation language, chosen among the ones that are on (`language`), with *Automatic* first once two or more are on, and every language Whisper knows with a switch (`languages`), searchable by name or code, names in the interface language, the ones on first. At least one stays on; when the current one is turned off, the first one left takes its place. A note says that Russian goes to GigaAM v3 (or to Whisper, without it), and, with two or more languages on, what *Automatic* does (below). *Meeting language* (`meeting-language`), between the two: the language of each meeting's transcript, *Automatic* (the default: BMeet listens to several parts of the recording and picks one language for the whole meeting) or one of the languages that are on; a language the file names that is not on is shown as one more item and kept. It applies to the next meeting pass, and the dictation language stays apart from it |
| **Shortcuts** | *Hold the dictation shortcut to talk* (`push-to-talk`, [hold to talk](#hold-to-talk)), with a line on what it does. Each of the five shortcuts, changed by clicking it and pressing the new keys (⌃, ⌥ or ⌘ with a letter, a digit or Space, or an F key alone); ⌫ turns one off, Esc keeps it, *Restore Defaults* (`hotkeys`). Keys that another of BMeet's shortcuts has are refused; a shortcut another app holds says *Taken by another app*. The shortcuts of a feature that is off are greyed: *Off on the Features page* |
| **Summaries** | How meeting summaries are made (`summary`): *Off* (the default), *Claude* (your subscription, through the Claude Code you installed), *ChatGPT* (your subscription, through Codex), *Anthropic API key* or *OpenAI API key*, with a line on what each does. For Claude and ChatGPT: whether the program is found (and where) and signed in (as whom, as the program says), *Sign In…* (Terminal runs `claude auth login` or `codex login`: your own action) and, while it is missing, *Get Claude Code…* / *Get Codex…* (the official install page). For the API routes: a secure field, saved to the Keychain on Return or *Save* and afterwards shown only as *Key saved*, with *Remove*. *Model* (`summary-model`, optional; the placeholder shows the default; another route clears it), *Format* (`summary-format`): *Brief* (the default), *Detailed* or *Custom*, with a line on each; with *Custom*, *Edit Format…* opens `summary-format.md` in the Mac's text editor, made first from the Detailed format's text when it is missing (a file that is there, even an empty one, is never written). *Your name* (`name`), which a summary uses instead of “You”. *Summarise each meeting by itself* (`summary-auto`), *Test Connection* (one tiny made-up prompt, and whether an answer came back), and a line on privacy. The page follows `summary`, `summary-format` and `name` when they change elsewhere ([docs/summaries.md](summaries.md), [picture](macos-settings-summaries.png)) |
| **Sharing** | Where a meeting's follow-up goes besides the BMeet window. **Notes**: the notes folder (`notes-folder`), an Obsidian vault or any folder of Markdown notes, with *Choose…* and *Clear* (empty: notes are off), and what `bmeet-notes` says of it; *Save each follow-up there by itself* (`notes-auto`), *Include the transcript* (`notes-transcript`) and *Keep a tasks note* (`notes-tasks`, `Meeting tasks.md`), which can be changed once a folder is chosen ([docs/notes.md](notes.md)). **Slack**: *Send follow-ups to Slack* (`slack`; off by default, and while it is off the rest cannot be changed and `bmeet-slack` is never started); what `bmeet-slack` says of it; the bot token in a secure field, given to `bmeet-slack` on its standard input on Return or *Save*, kept in the Keychain and afterwards shown only as *Token saved*, with *Remove*; *Your member ID* (`slack-me`); *Send each follow-up to me by itself* (`slack-auto`: to your own direct message only); *Edit People…* opens `slack-people` in the Mac's text editor, made first with two commented examples when it is missing (a file that is there, even an empty one, is never written); *Test Connection* (`bmeet-slack --check --test`: one test line to your member ID) and *How to set up Slack* ([docs/slack.md](slack.md)). The page follows these files when they change elsewhere |
| **About** | The version, whether a newer release is out with **Check Now** or **Update…** (as the menu's update items), *What's New* (the new release's notes, else this changelog), the models installed and their licences (Whisper and WhisperKit: MIT; GigaAM v3: MIT; Nemotron 3 Diarization: OpenMDW-1.1; TitaNet-small: CC-BY-4.0; BMeet: MIT), github.com/baakhoff/bmeet and *Open Log Folder* |

**A feature that is off** is gone everywhere in BMeet.app, and comes back when it is turned on:

| Off | What goes |
|---|---|
| Dictation | ⌃⌥H, ⌃⌥⌘H and ⌃⌥⇧H are not registered; the dictation items and the language submenu leave the menu; the panel never shows; a dictation that runs is cancelled and the speech engine ends; `{"op": "dictate"}` on the control socket answers `{"ok": false, "error": "dictation is off (BMeet's Settings → Features)"}` |
| Online meetings | ⌃⌥M is not registered; *Start Meeting* and *Start Meeting with Video…* leave the menu; `{"op": "meeting"}` refuses to start one (`"meetings are off …"`), but stops, pauses and resumes one that runs |
| In-person meetings | the same for ⌃⌥⇧M, *Start In-Person Meeting* and `"in_person": true` |
| File transcription | *Transcribe a File…* leaves the menu. Finder's four services and *Open With → BMeet* stay in Finder: macOS takes them from BMeet.app's signed Info.plist, and an app cannot hide its own services while it runs (you can, in System Settings → Keyboard → Keyboard Shortcuts → Services). Choosing one gives a notification that file transcription is off, and nothing is transcribed |

The meetings and files transcribed before stay in the BMeet window and in *Recent Transcripts*. The menu bar icon is the microphone while dictation or a kind of meeting is on, and a waveform with file transcription alone.

**Remembered voices** are turned on in Settings only after a question that says what is kept: a voice fingerprint per person, biometric data about other people (the README's Privacy section). Turning them off forgets every fingerprint, after a question when there are some, as in the BMeet window's *Name speakers…*.

**The interface language** (`interface-language`): *System* is the first of the Mac's languages that BMeet comes in (or the language chosen for BMeet alone in System Settings → General → Language & Region), else English. Changing it changes BMeet's menu, an open Settings window and BMeet's notifications at once. macOS decides some texts by the Mac's own language instead: the app's name, the titles of Finder's services (Russian ones on a Mac whose language is Russian), the questions for the permissions, and AppKit's own texts such as a text field's *Copy* and *Paste*. Command-line output and the contents of transcripts (*You*, *Person 1*) stay English. The Russian texts are `macos/app/ru.lproj` in the source; `macos/tools/check-strings.py` checks in CI that every text has its line.

| File | |
|---|---|
| `dictation`, `meetings`, `in-person-meetings`, `file-transcription` | `on` (default) / `off`: the features above |
| `languages` | the dictation languages ⌃⌥⇧H cycles through, in this order, e.g. `en ru` (the installer's default: English + your Mac's languages); never empty |
| `language` | the current dictation language: one of `languages`, or `auto` (default: the first of `languages`, so nothing changes until you choose *Automatic*). `auto` is offered while two or more languages are on; with one on, a stored `auto` reads as that language, and turning a language off keeps it while two or more remain (on Linux it is in voxtype's config, and has no `auto`) |
| `interface-language` | `system` (default), `en` or `ru` |
| `unload-after` | minutes, 0–60 (default 5): how long a process that waits for work keeps a model after its last use; `0`: right after each use. BMeet.app ends its speech engine after that long without a dictation ([Memory](#memory)) |
| `live-dictation` | `on` (default on a Mac) or `off`: the words while you speak |
| `push-to-talk` | `on` (default) / `off`: holding a dictation shortcut records while it is held and letting go stops and pastes ([Hold to talk](#hold-to-talk)); off, a release does nothing |
| `video-audio` | `app` (default) or `system`: the sound of a [meeting with video](#a-meeting-with-video), next to the microphone: what the window's application plays, or everything the Mac plays. Any other word counts as `app` |
| `speakers` | `on` / `off`: tell meeting speakers apart (Person 1, Person 2, …) |
| `meeting-language` | `auto` (default) or a language code, e.g. `ru`: use it for the live transcript and the speaker pass without detection. Settings → Languages → *Meeting language* sets it; to set it by hand, run `echo ru > ~/.config/bmeet/meeting-language`; write `auto` to go back to detection. A missing file, an empty one or a word that is no language code counts as `auto`; any language Whisper knows works, on or not. With `auto`, the live transcript guesses at the start and the speaker pass listens across the recording. Dictation is unchanged. |
| `remember-voices` | `on` / `off` (default): as on Linux; also set in the window's *Name speakers…* |
| `summary` | `off` (default), `claude`, `codex`, `anthropic` or `openai`: how meeting summaries are made. **One of the two settings that send something off the Mac** (the other is `slack`, below): with a route chosen, each finished transcript's text goes to Anthropic or OpenAI, with the summary format's text and your name if you set one (`name`) ([docs/summaries.md](summaries.md)) |
| `summary-model` | a model name for that route; empty (default): the route's own. Choosing another route in Settings empties it |
| `summary-auto` | `on` (default) / `off`: summarise each meeting by itself once its transcript is final (after the speaker pass, or at stop with speakers off) |
| `summary-format` | `brief` (default), `detailed` or `custom`: how a summary is written ([docs/summaries.md](summaries.md#choose-a-format)); another word counts as `brief`. Settings → Summaries → *Format* |
| `summary-format.md` | the whole file is your own format, used with `custom` (at most 8,000 characters). *Edit Format…* makes it from the Detailed format's text when it is missing, and never writes it once it is there |
| `name` | your own name, which a summary uses instead of “You”; empty (default): “You” stays. Settings → Summaries → *Your name* |
| `notes-folder`, `notes-auto`, `notes-transcript`, `notes-tasks` | where follow-ups are saved as notes and how ([docs/notes.md](notes.md)); empty folder (default): notes are off; the three switches `on` (default) / `off`. Settings → Sharing |
| `slack`, `slack-me`, `slack-auto`, `slack-people` | sending follow-ups to Slack ([docs/slack.md](slack.md)): `slack` `on` / `off` (default), your member ID, `slack-auto` `on` / `off` (default), and the people a follow-up may mention. With `slack` on, a follow-up you send (or, with `slack-auto`, each one, to your own direct message) goes to your Slack workspace. On a Mac the bot token is in the Keychain. Settings → Sharing |
| `start-at-login` | `on` / `off` |
| `update-check` | `on` (default) / `off`: the daily look for a newer release |
| `hotkeys` | the shortcuts that differ from the defaults, one per line: `dictate = ctrl+option+h`, `dictate-clipboard`, `language`, `meeting`, `meeting-in-person`; modifiers `ctrl`, `option`, `cmd`, `shift`, a key `a`–`z`, `0`–`9`, `space` or `f1`–`f20`; `none` turns one off. Settings → Shortcuts writes it |

## How it works

```
 ⌃⌥H / menu ──┐
 ⌃⌥M / menu ──┼─> BMeet.app (menu bar, Swift) ─┬─> npu-transcribe --dictate ──> bmeet-record raw (microphone)
 bmeet-ctl ───┘   agent.sock                   │       text events -> the panel; ⌘V at the end
                                               └─> bmeet-meeting start|stop (Python)
                                                     ├─ RAM disk on $XDG_RUNTIME_DIR/bmeet/meeting-audio
                                                     ├─ bmeet-record meeting DIR   (mic + Core Audio tap of the system audio)
                                                     ├─ npu-transcribe --live DIR  (live.md: You / Remote)
                                                     ├─ npu-transcribe --meeting   (the speaker pass) -> ~/Documents/Meetings
                                                     └─ bmeet-record movie         (with video, after the stop) -> ~/Documents/Meetings

 npu-transcribe ─┬─> bmeet-whisper (WhisperKit, Core ML, one server for all) ──────────> Neural Engine
                 ├─> GigaAM v3 (Core ML program built by macos/prepare-coreml) ────────> Neural Engine
                 └─> Nemotron 3 Diarization + TitaNet (Core ML programs) ──────────────> Neural Engine
```

| Linux | macOS |
|---|---|
| Whisper with OpenVINO GenAI on the NPU, in each process | **bmeet-whisper** (`macos/Sources/bmeet-whisper`): [WhisperKit](https://github.com/argmaxinc/argmax-oss-swift) (Argmax, MIT) runs Whisper large-v3-turbo as Core ML models, encoder and decoder on the Neural Engine. One server holds the model for every process: an 8 GB Mac loads it once. Dictation goes first, then the live transcript, then files. It releases a model `unload-after` minutes after its last use, at once when macOS says memory is short, and exits once it has held no model for 10 minutes ([Memory](#memory)). The models are pinned in `macos/models/whisperkit.tsv` (`openai_whisper-large-v3-v20240930_626MB`, and `openai_whisper-small_216MB` for `--translate`) |
| GigaAM, Nemotron, TitaNet with OpenVINO on the NPU | the same pinned files, built into **Core ML programs** by `macos/prepare-coreml` (see below) and run with coremltools on the Neural Engine |
| voxtype: the dictation daemon and meetings | **BMeet.app**: dictation, through the same `npu-transcribe --dictate` engine as the Linux text-while-you-speak. **`macos/bmeet-meeting`**: meetings, with voxtype's state files and voxtype's meeting index columns (`~/.local/share/bmeet/meetings/index.db`), so bmeet-ctl and the app read both alike |
| pw-record, bmeet-meeting-audio | **bmeet-record** (`macos/Sources/bmeet-record`): the microphone (AVAudioEngine) and the system audio, a Core Audio process tap of every process (macOS 14.2+). Both are written as 16 kHz mono WAV parts, the layout of bmeet-meeting-audio, and lined up by their hardware timestamps |
| `$XDG_RUNTIME_DIR` (tmpfs) | macOS has no such variable: `macos/bmeetmac.py` points it at your user's temp folder, the same for every process. The meeting audio goes to a RAM disk that bmeet-meeting mounts there (hidden from Finder) and detaches when no recording is left: it never reaches the disk, unless a meeting's words are in no transcript (see *Troubleshooting*) or it is a [meeting with video](#a-meeting-with-video) |
| *(no meetings with video)* | **BMeet.app** has macOS's window picker (`SCContentSharingPicker`, a single window) and that window's stream (ScreenCaptureKit), and writes the picture. It offers the window on a socket in the runtime folder; `bmeet-record meeting … --window SOCKET --sound app\|system --video DIR` records only while it is connected to it, and says there when each part starts and ends. With `app` it gets the application's sound over the socket and makes no Core Audio tap; with `system` it is the other way round. `bmeet-record movie DIR OUT.mp4` then joins the parts |
| systemd user units | bmeet-meeting's "units": detached processes with pid files in `$XDG_RUNTIME_DIR/bmeet/units`, and what to run when each ends |
| KDE shortcuts, the panel widget | BMeet.app's shortcuts (Carbon hot keys: no Input Monitoring permission) and its menu bar icon |
| ydotool / wl-copy, KWin's input method | the clipboard, ⌘V (CGEvent; Accessibility), and the panel at the bottom of the screen |
| Dolphin service menu | BMeet.app's Services (Finder → Quick Actions / Services) |
| notify-send | BMeet.app's notifications (`bmeetmac.notify`) |
| The app on the system PyQt6 | the same app on the venv's PyQt6, inside `BMeet.app/Contents/Helpers/BMeet Window.app`: `macos/window/launcher.c` runs Python inside that bundle, so macOS shows *BMeet* with its icon, not *Python* |

### The models on the Neural Engine

The Neural Engine computes in float16 and only Core ML can reach it. ONNX Runtime's Core ML backend keeps an ONNX model in float32 and so leaves it on the CPU. On an M1, TitaNet ran exactly as fast with the Neural Engine allowed as without, and its output was bit-identical to the CPU's. So `macos/prepare-coreml` builds real Core ML programs at install time:

- **GigaAM v3 and TitaNet:** the ONNX model gets fixed input shapes and is constant-folded by ONNX Runtime's basic optimiser, which turns all shape arithmetic into constants. It is then translated op by op into an ML Program (`OnnxToMil`: the ~35 ONNX ops these two use) and saved with float16 compute precision. GigaAM's int8 weights are turned back into float first, by `prepare-models`' `dequantize`, as for the NPU. TitaNet gets the same float16 fix as on the NPU (`titanet_fp16_safe`: its statistics pooling underflows in float16).
- **Nemotron 3 Diarization:** built from its weights by `transcribe/prepare-diarization`'s own graph code (`build_graph`), with Core ML ops in place of OpenVINO's (`MilOps`). It is the same model as on the NPU.
- **Checks:** each build is checked against the CPU, and Core ML's compute plan is asked where each op runs.

Measured on an M1 with 8 GB (macOS 27):

| Model | On the Neural Engine | Check against the CPU |
|---|---|---|
| Whisper large-v3-turbo (WhisperKit 626 MB) | a 23 s English talk in 3.0 s (7.7× real time), every word right; first load ever 137 s, then 1.7 s | — |
| GigaAM v3 | 112 ms per 30 s block (~270× real time); 1148 of 1162 ops on the Neural Engine | 100 % of the output frames agree |
| TitaNet-small | 44 ms per 16 fingerprints (the CPU: 420 ms); 132 of 156 ops | 0.9998 alike at worst |
| Nemotron 3 Diarization | 72 ms per 27 s step; 1137 of 1140 ops | 100 % of the 10 ms voice decisions agree with float32 |
| A 20 s meeting's speaker pass | 8 s, 1 s of CPU | — |

Whisper is the slow part. A 30 s window takes about 1 s in the encoder and ~30 tokens per second in the decoder. That is slower than the GPU would be, and that is the point: like the NPU on Linux, it leaves the CPU and the GPU to your calls and apps. Russian goes to GigaAM, which is ~35× faster than Whisper.

### Automatic dictation language

With *Automatic* (`language` says `auto`, offered with two or more languages on) BMeet picks the language for each dictation by itself, one language for the whole dictation. It records at once and transcribes nothing until the language is known. Once the dictation holds 1.5 s of sound (or when you stop, if that comes first) it asks Whisper which of your languages is spoken, among those only, and from then on the model for that language (GigaAM for Russian, Whisper otherwise) hears the dictation from its first word: nothing said before the decision is lost. The panel shows *AUTO* until then, and the language it picked after (*RU*).

- **Not sure:** when the winner has less than 60 % among your languages (a cough, one short word), or the detection fails, BMeet takes the language of your last dictation that was sure (kept while BMeet.app runs, else the first of your languages). A dictation with no sound at all ends empty.
- **What it costs:** one detection per dictation, ~0.5 s on the Neural Engine, run while you keep talking. Both models stay loaded while you dictate and after, until `unload-after` or memory pressure releases them ([Memory](#memory)).
- **Measured** with the Mac's own voices (not yours, so a guide to the lengths and not to your accent), candidates English and Russian: [npu-transcribe.md](npu-transcribe.md#dictation-engine). `transcribe/tests/detect_eval.py` repeats it, and takes your own recordings with `--wav FILE:LANG`.
- **Not yet:** a change of language in the middle of a dictation.

### Memory

BMeet keeps a model loaded only while it may be needed soon. One setting says how long: `~/.config/bmeet/unload-after`, in minutes. It goes from 0 to 60, the default is 5, and `0` releases a model right after each use. Every process reads it when it decides, so a change applies at once.

| Process | Holds | Lets go |
|---|---|---|
| **bmeet-whisper** | Whisper turbo, and small when something translates, for every process | each model `unload-after` after its last use; small, and a copy on the CPU, after at most 3 minutes; every model when macOS says memory is short. The process exits once it has held no model and had no work for 10 minutes |
| **the dictation engine** (`npu-transcribe --dictate`, run by BMeet.app) | GigaAM for Russian (for other languages it is only a client of bmeet-whisper); with *Automatic*, a client of bmeet-whisper too, which holds Whisper for the detection, also when you then dictate Russian | `unload-after` after the last dictation, or when macOS says memory is short. BMeet.app ends the engine after the same time without a dictation |
| **the live transcript** (`bmeet-live`) | GigaAM, or a client of bmeet-whisper | when the meeting ends |
| **the speaker pass, file transcriptions** | GigaAM, Nemotron, TitaNet (Whisper through bmeet-whisper) | when they end |
| BMeet.app, the window | no model | – |

- **Only real use counts:** for bmeet-whisper, a use is a request that transcribes, detects a language or loads a model. Asking for its status, `{"op": "unload"}`, or a client that only checks whether it is up keeps nothing loaded and does not keep the server running. Its `status` lists what is loaded, since when, and how long until it goes.
- **The install's model keeps its time:** turbo (small, on an install without turbo) gets the whole of `unload-after`, whatever was used last. A translation with small no longer makes turbo the model that goes first.
- **Memory pressure:** bmeet-whisper listens to macOS's memory-pressure events (warning and critical). It releases every model as soon as the request that runs, if one does, is done, and logs it in `whisper.log`. The dictation engine reads the same level (`kern.memorystatus_vm_pressure_level`) when it looks at the setting, every 30 s while it holds a model. That is one system call and no process, and without a model it does not wake at all.
- **No idle copies:** GigaAM can be loaded in up to three processes while they work: a dictation during a meeting, with the speaker pass of the meeting before it still running. Once the dictation engine waits, its copy goes by the setting; the other two end with their work.
- **Files from Finder:** each request of Finder's services starts its own run, side by side. `npu-transcribe --queue` makes runs wait for one another; the services do not pass it yet.
- **What a reload costs** (M5 Pro, macOS 27.2, private servers of the installed bmeet-whisper):
  - Once macOS has compiled turbo for a bmeet-whisper binary, a new server process loads it in 2.6 s, and the same process loads it again after a release in 2.5 s (small: 1.3 s). So a release costs a few seconds at the next use, whether the server is still up or has exited.
  - The compile itself took ~190 s here (small: 46 s). It happens once per bmeet-whisper binary: the installer's warm-up does it after an update that rebuilds the server. A bmeet-whisper of another build that loads the models under the same name (a development build) has macOS compile them again for itself, and the installed one then compiles once more at its next load.
  - GigaAM loads in a fraction of a second once compiled (0.2-0.4 s in the logs).
- **A dictation does not wait for good:** the dictation engine gives bmeet-whisper 600 s to load a model (three times the compile above) and 60 s for a request with up to 30 s of audio. Each additional 30 s or part of it adds 12 s. A request still unanswered then ends the dictation as a failed one ends (*Dictation failed*, the panel goes) and turns the microphone off; the next dictation asks again. Meetings and files wait as long as it takes ([npu-transcribe.md](npu-transcribe.md#memory)).
- **What it frees:** `footprint` shows the server at ~70 MB with turbo loaded and about the same after the release. The weights the Neural Engine runs are not counted in a process's footprint, so how much a release frees is not shown there.
- **Tests only:** `BMEET_UNLOAD_AFTER_SECONDS` gives the time in seconds. `BMEET_WHISPER_TEST=1` gives bmeet-whisper stand-in models and an op that does what a memory-pressure event does.

## Differences from Linux

- **No text into the field while you speak:** on Linux BMeet can be KWin's input method. On a Mac the words show in the floating panel and are pasted when you stop.
- **No pyannote fallback** for telling voices apart. The Mac install always has Nemotron, and ONNX Runtime, which pyannote would need, crashes next to Core ML in one process.
- **One Whisper model:** dictation uses Whisper turbo, like files and meetings; Linux's voxtype uses Whisper small. It is fast enough on the Neural Engine, and it is already loaded.
- **Meetings with video:** only on a Mac ([above](#a-meeting-with-video)).
- **Meeting recordings normally stay in RAM**, except those with video. BMeet can discard the audio once the saved transcript contains the live words, or once the speaker pass has written its result. It checks the transcript section; words quoted in a summary do not count. A successful speaker pass may hear different words. If you edit the live copy while it runs, the pass writes a separate `-speakers.md` rather than overwriting the edit. If BMeet cannot confirm that the transcript was saved, it keeps the recording (see *Troubleshooting*).
- **A Settings window:** the Mac has BMeet.app's; on Linux the same files in `~/.config/bmeet` are written by hand.

## Development

```bash
swift build -c release --package-path macos                 # BMeet, bmeet-whisper, bmeet-record (Command Line Tools)
macos/.build/release/bmeet-whisper transcribe talk.f32 --words   # raw float32 16 kHz mono -> JSON
QT_QPA_PLATFORM=offscreen ~/.local/share/bmeet/venv/bin/python -I bmeet/app/tests/test_bmeet.py   # the app's tests
~/.local/share/bmeet/venv/bin/python -I macos/tests/test_macos.py                               # the Mac parts
python3 -I macos/tests/test_settings.py                                                        # BMeet.app's Settings window
python3 -I macos/tools/check-strings.py                                                        # BMeet.app's Russian texts
```

- The app's tests run the Linux window with a fake voxtype on a Mac too: they set `BMEET_PLATFORM=linux`, which bmeet-ctl and the app read.
- `macos/tests/test_macos.py` tests the Mac parts without models or permissions:
  - the WhisperKit server protocol, with a stand-in;
  - bmeet-record, playing files instead of the devices (`BMEET_RECORD_MIC_FILE`, `BMEET_RECORD_SYSTEM_FILE`): parts, pauses, WAV headers, which tracks started;
  - bmeet-meeting's start, pause, stop and index, without the RAM disk (`BMEET_NO_RAMDISK=1`), a speaker pass that fails or is killed, a recording that is kept because nothing transcribed it, a microphone or system audio that does not start (also after a resume), a bmeet-record that does not say which tracks started, a stop cut short at each step before it saved the meeting, the `busy` question the installers ask (it never takes the lock a start needs, says busy from the moment a start or stop holds it while its lock file can be read, and says idle when only the installers' own reservation is held), and the reservation the installers take and give back: `bmeet-meeting reserve PID` (0 reserved, also when PID already holds it and asks again; 3 refused as busy; 4 held by another process) and `bmeet-meeting release PID`. The reservation names its process by ID and start time and lives in the runtime folder (`meeting.reserved`), so one counts for nothing once `ps` confirms that its process is gone (it exits 1 with nothing on either output) or that its ID belongs to another process (it exits 0 with another start time); with any other answer of `ps`, or none within 2 s, it holds; and it holds while the program files are replaced;
  - `macos/meeting-busy.sh`, which the installer and the uninstaller source, with a stand-in for the venv's Python: what each answer of `busy` leads to, and what is looked at when there is no clean yes or no; the helpers that reserve and give back, against the runner, an older one, a missing and a stuck one; and the keys `--purge` deletes, the ones `security` says are not there and the ones it could not remove or confirm, with a stand-in `security` first on `PATH`. The installers themselves are not run: that nothing is replaced or removed before the reservation is read from them, by the markers `[reserve]`, `[replaces]` and `[removes]` on their lines; what they do with each answer of the reservation, and which runner the uninstaller asks, is run from the lines read out of them, with stand-ins;
  - bmeet-whisper's memory: idle release, `unload`, the setting, memory pressure, with stand-in models (`BMEET_WHISPER_TEST=1`);
  - bmeet-ctl's Mac commands;
  - a meeting with video, when `ffmpeg` is there: `BMeet --video-check ACT...` runs BMeet.app's own code from the menu item on, with a painted window in place of macOS's picker and stream, and bmeet-meeting and bmeet-record as they are. The tests read the finished movies back: their colours, their length and which tones are in their sound. `BMEET_TEST_MOVIES=FOLDER` keeps the movies of the two sounds there, as `app.mp4` and `system.mp4`, and those of an encoder that is slow to start, as `app-slow.mp4` and `system-slow.mp4`. Not tested, because it needs a screen, a person and permissions: macOS's picker, its questions, and what ScreenCaptureKit gives for a real window and application.
  - Everything they start gets a runtime folder of its own (`BMEET_RUNTIME_ROOT`), and notifications go to a file (`BMEET_NOTIFY_LOG`), so nothing reaches the BMeet.app running on that Mac or its screen.
  - `CoreMLInputs` runs the installed GigaAM, Nemotron and TitaNet on speech made with `say`, with pauses longer than Core ML takes to let go of a prediction's inputs. It runs only where the models are installed (not in CI).
- `macos/tests/test_settings.py` drives BMeet's own check modes (`BMeet --help` lists them), which show nothing and need a test's own `XDG_CONFIG_HOME` and `BMEET_RUNTIME_ROOT`:
  - `--settings-check PAGE|all --lang en|ru`: each page of the Settings window built off screen, in both languages: at most 600 points tall, no text cut short, every text translated. `--picture DIR` draws the window into PNG files (`docs/macos-settings.png` is one);
  - `--menu-check`: the menu and the shortcuts for the settings in that folder, so turning each feature off removes exactly its items and shortcuts;
  - `--settings-act`: the Settings window's controls worked as a click or a key press would, and the files they wrote;
  - `--control-check`: the control socket with a stand-in for BMeet's Python, so nothing records: the `settings` op, and `dictate` and `meeting` refusing what is off;
  - `--hotkey-check`: shortcuts registered with macOS again as the switches change, with ⌃⌥⇧⌘ and F13–F20 only, which nobody uses.
  - `--talk-check EVENT...`: hold to talk without keys. It needs a stand-in for BMeet's Python (like `--control-check`), calls BMeet's handlers of the dictation shortcuts for the scripted presses and releases on a clock the script sets (`at:SECONDS press:ACTION release:ACTION up:ACTION`), answers the microphone question when told (`mic:yes|no`), and prints the dictation's phase after each event. `modifiers:FLAGS,...` runs the paste's wait for the modifier keys with the keys the script says it sees at each look. No key is pressed or posted, nothing is pasted and the clipboard is not touched. The tests: tap, hold, repeats, a release before the microphone answers, the switch, the clipboard shortcut, a release that never comes, and the wait (up at once, up later, never up). Not tested by a check, because it needs real keys: that Carbon delivers the release, whether it delivers it when ⌃⌥ go up before H, and the paste into an app.
- The native parts build with the Command Line Tools alone (`swift build`). WhisperKit is pinned in `macos/Package.resolved`.

## Troubleshooting

- **Nothing happens on ⌃⌥H:**
  - Is BMeet in the menu bar? If not, open `~/Applications/BMeet.app`.
  - Is dictation on? Settings → Features.
  - Is the shortcut taken? Settings → Shortcuts says *Taken by another app*; pick other keys there (`~/Library/Logs/BMeet/BMeet.log` names it too).
- **The dictated text does not appear:** allow BMeet in System Settings → Privacy & Security → Accessibility (Settings → General → *Allow Pasting…*). Until then, the text is on the clipboard.
- **A meeting has only *You*:** allow BMeet in System Settings → Privacy & Security → *Screen & System Audio Recording*, under *System Audio Recording Only*.
- **The uninstaller or an update says "BMeet is still saving a meeting or telling its speakers apart":** a stop is still saving the last meeting (it says "idle" before the transcript is written), a speaker pass runs, or a stop was cut short before it saved the meeting (the runner was killed while it saved). Going on would delete that recording and its live transcript, so they do not. They ask before they quit BMeet.app, and again right before the step that would lose the meeting (the uninstaller detaching the RAM disk, the update replacing the Whisper server); then they wait for the save, for up to 5 minutes (the last question can end a few seconds after that), and stop with this message if it has not finished. Run them again in a few minutes. A stop that was cut short is finished by the next stop or start: `bmeet-ctl meeting stop` saves that meeting to ~/Documents/Meetings, and then the uninstaller or the update goes on. When the installed BMeet cannot answer the question (one older than this, or its Python is missing), they look at what it leaves: the meeting state, the recording folder of the meeting being stopped, a speaker pass (one whose pass never wrote its process ID counts for a minute: one a crash left behind does not block them for good); they never take "no answer" for "nothing to save". Once BMeet is idle they ask the installed BMeet to reserve it before they replace or remove anything (see [Install](#install)); once it confirms, no meeting can start between the last question and the teardown. When it cannot give one (the update from 0.12.0 or older, or an installed BMeet that cannot be asked), they go on with the questions alone; when it refuses one, they stop.
- **"Meeting NOT started" with "BMeet is being updated or removed":** the installer (an update) or the uninstaller holds BMeet, and no meeting starts until it is done. Once neither is running any more, the reservation counts for nothing as soon as a start confirms, by asking macOS (`ps`), that the process that held it is gone or that its ID belongs to another process; that start works. When `ps` gives no clean answer, the reservation holds, and the next start asks again. **"BMeet is being installed, updated or removed by another run of its installer":** two of them ran at once; run it again once the other has finished.
- **"Meeting NOT started", "Meeting started: your microphone is not recording" or "Meeting started: the other side is not recording":** a track did not start: the microphone (no input device, or one that was not ready), or the system audio (BMeet not allowed under *System Audio Recording Only*: see above). In person there is nothing but the microphone, so no meeting starts, and none shows in the list. Online the meeting starts with the track that did start; when neither did, it does not start. Check the input device in System Settings → Sound → Input. Each resume after a pause starts the devices again: if the microphone or the system audio does not come back, *Meeting resumed: …* says so; the meeting goes on, and what was recorded before stays. A bmeet-record older than this one does not say which tracks started: each start then waits 10 s for it and starts the meeting unchecked, as before.
- **A meeting with video does not start, or its video was not saved:** the menu and the notification say why. *macOS did not let BMeet record the window*: allow BMeet in System Settings → Privacy & Security → *Screen & System Audio Recording*. *BMeet gets no picture of the window*: open the window first if it is in the Dock. *The video was not saved: Show Its Parts*: the folder has the picture (`part-N.mov`) and the sound (`part-N-mic.wav`, `part-N-remote.wav`) of each stretch between pauses, and `failed` says why; the transcript is made all the same. With space on the disk again, `~/.local/share/bmeet/bin/bmeet-record movie FOLDER OUT.mp4` tries once more. BMeet does not delete that folder: delete it once you have what you need.
- **"Meeting transcript NOT saved" and "The meeting recording is kept in …":** neither the live transcript nor the speaker pass wrote the meeting's words (usually one broken part stops both: see the speaker pass's log below), or no folder could be written. BMeet then keeps the recording instead of deleting it: in `~/.local/share/bmeet/meetings/YYYY-MM-DD_HHMM-recording`, or, if that folder cannot be written either, where it was recorded, on the RAM disk, with a file `kept` in it. The meeting shows as *Failed* in the BMeet window, and *Open folder* opens the recording. A recording on the RAM disk is gone after a restart: copy it out first. The uninstaller does not run while one is there: it names the folder to copy out and delete. BMeet checks the copy before removing the original when it moves the recording to disk. The folder holds `part-N-mic.wav` and, for an online meeting, `part-N-remote.wav` (16 kHz WAV; `npu-transcribe` transcribes them). It also holds `live.md` if the live transcript wrote one. BMeet never deletes a kept recording: delete the folder once you have what you need.
- **Logs:**
  - `~/Library/Logs/BMeet/` (dictation, meetings, file jobs);
  - `$(getconf DARWIN_USER_TEMP_DIR)bmeet/whisper.log` (the Whisper server);
  - `$(getconf DARWIN_USER_TEMP_DIR)bmeet/units/*.log` (a meeting's recorder, live transcript, speaker pass).
- **Check everything:** `bash ~/.local/share/bmeet/src/macos/verify.sh`
- **Ask for a permission again:** `tccutil reset Microphone io.github.baakhoff.bmeet`, and the same with `Accessibility` or `AudioCapture`.
