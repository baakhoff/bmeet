# BMeet

Voice typing, meeting transcripts and file transcription for **Macs with Apple silicon** and
for **KDE Plasma 6**. Whisper runs locally on the **Neural Engine** of an M1 or later, or on
the **Intel NPU** of Core Ultra laptops. It's fast, the audio never leaves your machine, a
meeting's text leaves it only when you turn on [meeting summaries](docs/summaries.md) or
[Slack follow-ups](docs/slack.md), and the CPU and GPU are left alone. On a Mac it is a menu
bar app with ⌃⌥ shortcuts and a Settings
window, in English or Russian: see [docs/macos.md](docs/macos.md).

[![CI](https://github.com/baakhoff/bmeet/actions/workflows/ci.yml/badge.svg)](https://github.com/baakhoff/bmeet/actions/workflows/ci.yml)
[![Linux release](https://img.shields.io/github/v/release/baakhoff/bmeet?filter=v*&label=linux)](https://github.com/baakhoff/bmeet/releases/latest)
[![macOS release](https://img.shields.io/github/v/release/baakhoff/bmeet?filter=macos-v*&label=macOS)](https://github.com/baakhoff/bmeet/releases?q=macos-v&expanded=true)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

> **Linux is not supported for now.** BMeet for Linux (KDE Plasma 6, Intel NPU) is not being
> developed or tested at the moment, and no new Linux release is planned until that changes:
> the work goes into BMeet for macOS. The code stays here and the latest Linux release still
> installs as described below, but new features may be Mac-only and problems on Linux are not
> being fixed for now.

![BMeet app](docs/screenshot.png)

## What you get

- **Dictation anywhere:**
  - Press **Meta+H**, speak, and press it again. The text is typed at the cursor in any app.
  - Speed: about 0.5 s for a 5 s sentence on the NPU.
- **Meeting transcripts, with who said what:**
  - Press **Meta+Alt+M** to record your microphone and the system audio.
  - **Live:** while the meeting runs, the BMeet window shows what has been said so far, **You** and **Remote**, and keeps up as people talk. In Russian you see the sentence still being said, in italics; other languages appear a phrase at a time. Your words from while you were muted and the echo from your speakers are left out here too.
  - When you stop, that transcript is saved to `~/Documents/Meetings` right away.
  - A few minutes later it is replaced by one where the other side is split by voice: **You**, **Person 1**, **Person 2**, … Each line sits under whoever said it, in the order it was said, and the speech your microphone picked up from your speakers is left out. A 1-hour Russian meeting takes about 1 minute on a Core Ultra 7 258V (other languages, with Whisper: ~7 minutes).
  - The audio is held in RAM only until that is done, then deleted. It never reaches the disk, except in a meeting with video (next line).
  - **With video, on a Mac:** *Start Meeting with Video…* also records one window you choose, and saves an MP4 with both sides' sound next to the transcript ([docs/macos.md](docs/macos.md#a-meeting-with-video)).
  - **Tidy text:** fillers (э-э, а-а, хмм, um), stutters and doubled words are left out (`npu-transcribe --verbatim` keeps them).
  - **Title:** *Rename…* in the app (or F2) changes a meeting's title, "Meeting 2026-11-30 14:37" until you do. The transcript's first line changes with it and nothing else in the file does; the files keep their date-time names. Not while the meeting records or is being saved, its speakers are being told apart, or the app is making its summary ([docs/voxtype.md](docs/voxtype.md#meeting-mode)).
  - **Names:** *Name speakers…* in the app turns *Person 1* into *Viktor*. If you let it remember voices, later meetings call Viktor by name on their own.
  - **Muted means muted:** with the small Chrome extension loaded, what you say while muted in Google Meet or a Slack huddle is left out of the transcript (see [Chrome extension](#chrome-extension)).
- **Meeting summaries, off until you turn them on:** once a transcript is final, BMeet can add a summary above it (overview, decisions, action items, open questions, in the meeting's language), made by the AI you already pay for: your Claude subscription (through the Claude Code you installed), your ChatGPT subscription (through Codex) or an Anthropic or OpenAI API key. On a Mac, Settings → Summaries sets it up; the window's *Summarise* does one on request. Choose a detailed follow-up by topic with a task register and a short version, or write your own format. This sends text off your computer only when summaries are on ([docs/summaries.md](docs/summaries.md), [Privacy](#privacy)).
- **Meeting follow-ups in your notes:** choose a Markdown folder, including an Obsidian vault, and BMeet saves each follow-up there and adds its tasks to one checklist ([docs/notes.md](docs/notes.md)).
- **Follow-ups in Slack, off until you turn them on:** send a meeting's summary to a Slack channel or person you choose, or have each one sent by itself to the member ID you set as your own, ready to forward, through a Slack app you make in your own workspace ([docs/slack.md](docs/slack.md)).
- **In-person meetings:** press **Meta+Alt+Shift+M** (or *In person* in the app or widget) for a meeting in the room. Only your microphone is recorded, and the voices on it are told apart: **You**, **Person 1**, **Person 2**, … BMeet knows your voice from your online meetings, and remembered people get their names.
- **File transcription:**
  - Run `npu-transcribe talk.mp4`, or right-click a file in Dolphin → *Transcribe (NPU)*. You get `.srt` subtitles and a readable `.md` transcript.
  - `--speakers` (or *Transcribe with speakers* in Dolphin) labels the lines Speaker 1, Speaker 2, …
  - Whisper large-v3-turbo runs at ~25x realtime on the NPU.
  - In the app's *Transcribe a file*, **Engine** chooses the model: *Automatic* (GigaAM v3 for Russian, Whisper turbo otherwise), *GigaAM v3 (Russian)*, *Whisper large-v3 turbo* or *Whisper small*. GigaAM is offered when it is installed and Russian is one of your languages; it sets the language to Russian, and Translate turns it off. The queue's *Options* column says which model ran (`GigaAM v3 · ru`).
- **Russian with GigaAM v3** (Sber): about 20 % fewer word errors than Whisper on Russian conversation, at ~200x realtime on the NPU. It's used for Russian meetings and files automatically. GigaAM garbles English terms, so Whisper redoes the sentences where it hears some: on a Russian IT podcast, 54 % of the English terms came out right instead of 22 % (details in [docs/npu-transcribe.md](docs/npu-transcribe.md#english-terms-in-russian-speech)).
- **Everything on the NPU:** speech recognition, language detection and telling the speakers apart. The CPU only decodes audio and does small arithmetic.
- **BMeet app:**
  - Meeting history, transcribed files and a transcription queue, with search.
  - Export, copy and delete transcripts.
  - In English or Russian (see [Configure](#configure)).
- **Panel widget:** a microphone icon that shows what is happening (ready, listening, transcribing, recording). Click it for dictation, meeting and language controls and your recent transcripts.
- **Several languages:** any language Whisper knows. **Meta+Shift+H** cycles through the ones you pick.
- **On a Mac:** a menu bar app with ⌃⌥ shortcuts and a Settings window. With two or more dictation languages on, *Automatic* hears which one you speak (English or Russian, say) in the first seconds of each dictation and uses it for that dictation, with no switching by hand ([docs/macos.md](docs/macos.md#automatic-dictation-language)).

It builds on [voxtype](https://github.com/peteonrails/voxtype) (dictation and meetings) and
[OpenVINO GenAI](https://github.com/openvinotoolkit/openvino.genai) (Whisper on the NPU).
BMeet adds:
- the NPU setup,
- the KDE integration,
- the file transcriber,
- the app and the panel widget,
- a one-line installer.

## Requirements

**Mac:** Apple silicon (M1 or later), macOS 14.2 or later, the Command Line Tools
(`xcode-select --install`) and [Homebrew](https://brew.sh); about 5 GB of disk. The rest of
this page describes BMeet for Linux, which is not supported for now; the Mac guide is
[docs/macos.md](docs/macos.md).

**Linux** (not supported for now):

- **CPU:** an Intel Core Ultra with an NPU (`/dev/accel/accel0`).
  - Tested on Lunar Lake (Core Ultra 7 258V).
  - Meteor Lake and Arrow Lake should work, but are untested.
  - Without an NPU, everything still works on the CPU, more slowly.
- **System:** Ubuntu or Kubuntu **26.04** (x86_64), with **KDE Plasma 6 on Wayland**.
- **Disk and network:** about 7 GB of free disk space, and internet access for the first install (~2.2 GB of downloads).

## Install

BMeet for Linux is not supported for now (see the notice above).

```bash
curl -fsSL https://raw.githubusercontent.com/baakhoff/bmeet/main/install.sh | bash
```

On a Mac the same line installs the Mac version, without sudo ([docs/macos.md](docs/macos.md)).
Linux and macOS are released separately, each with its own version and changelog
([CHANGELOG.md](CHANGELOG.md), [macos/CHANGELOG.md](macos/CHANGELOG.md),
[docs/releasing.md](docs/releasing.md)); the line installs the latest release for your system.
On Linux the installer asks for your sudo password once. It then:

1. **Installs packages:** voxtype 1.1.0, the OpenVINO GenAI SDK, ydotool, ffmpeg and PyQt6, plus Intel's NPU driver if it's missing.
   - Every download is checked against a pinned sha256.
   - voxtype and the NPU driver are also checked against their upstream GPG signatures.
2. **Sets up the Python side:** creates a Python venv and downloads the Whisper models (small, plus large-v3-turbo) from Hugging Face, pinned to tested revisions.
3. **Compiles for the NPU** once (about 1 minute).
4. **Adds the KDE integration:**
   - the keyboard shortcuts and the `voxtype` user service,
   - the Dolphin menu,
   - the BMeet app,
   - the panel widget, added to the bottom panel.

To pass options:

```bash
curl -fsSL https://raw.githubusercontent.com/baakhoff/bmeet/main/install.sh | bash -s -- --languages "en de"
```

| Option | |
|---|---|
| `--languages "en de"` | dictation languages for Meta+Shift+H (Whisper codes; default: English + your desktop language) |
| `--no-turbo` | skip Whisper large-v3-turbo (~1 GB); file transcription then uses small |
| `--no-speakers` | don't tell meeting speakers apart (no speaker models, ~0.5 GB): transcripts keep the *You* / *Remote* labels, and no meeting audio is held, not even in RAM |
| `--no-gigaam` | skip GigaAM v3 (~480 MB): Russian is then transcribed with Whisper |
| `--no-panel` | don't add the widget to the panel |
| `--no-npu-driver` | don't install Intel's NPU driver |
| `--skip-system` | skip the sudo part (it must have run before) |
| `--reset-config` | replace your voxtype config with the default |

**From a checkout:** run `git clone https://github.com/baakhoff/bmeet && cd bmeet && ./install.sh`.

**Updating:** when a new release is out, the BMeet window and the panel widget say so, with an **Update…** button. It opens a terminal window that runs the new release's installer, which asks for your sudo password there. In a terminal, `bmeet-ctl update` does the same, and `bmeet-ctl update --check` only looks.
- **Your options are kept:** an update uses the options you installed with (`--no-turbo`, `--no-speakers`, `--no-gigaam`, `--no-panel`, `--no-npu-driver`, `--force`). For one-time options, add them after `--`, as in `bmeet-ctl update -- --skip-system`.
- **Your settings are kept,** and models already downloaded are not downloaded again.
- **Not during a meeting:** an update waits until no meeting is being recorded and no speaker pass is running.
- **Running the same command again** also works: it installs the newest release.

## Use

| | |
|---|---|
| **Meta+H** | start dictation; press again to stop. The text is pasted at the cursor |
| **Meta+Alt+H** | same, but only copies to the clipboard (for terminals: then Ctrl+Shift+V) |
| **Meta+Alt+M** | start or stop a meeting transcript |
| **Meta+Alt+Shift+M** | start or stop an in-person meeting (microphone only, split by voice) |
| **Meta+Shift+H** | next dictation language (restarts the engine, ~3 s) |
| Panel widget | click for controls; middle-click starts or stops a meeting |
| **BMeet** (app menu) | meetings, transcribed files, *Transcribe a file* |
| Dolphin | right-click audio or video → *Transcribe (NPU)*, or *Open With → BMeet* |

```bash
npu-transcribe interview.m4a                    # interview.srt + interview.md
npu-transcribe --speakers interview.m4a         # ... with Speaker 1, Speaker 2, ...
npu-transcribe --language de --translate a.ogg  # German speech -> English text
bmeet-ctl status                                # JSON state (what the widget shows)
bmeet-ctl lang CODE                             # set dictation language (Mac: status 4 if it is not on)
bmeet-ctl settings                              # the settings (on Linux: the folder ~/.config/bmeet)
bmeet-ctl settings sharing                      # open Settings → Sharing on macOS
bmeet-ctl summary [--test]                      # is the meeting summary route ready? (docs/summaries.md)
bmeet-ctl summarize ID_OR_FILE                  # summarise a meeting now (a Summary section in its .md)
voxtype meeting list                            # all meetings
```

**Shortcuts after a fresh install:** they're registered automatically, but KDE may only pick them up after you log out and in once.

### Text while you speak (prototype, off by default)

`echo on > ~/.config/bmeet/live-dictation` makes Meta+H use BMeet's own dictation instead of voxtype's. The words appear in the text field you are in while you speak, underlined until they are final, and each sentence goes in for good when you pause after it. Russian uses GigaAM v3 and has half the word errors of today's dictation; other languages use Whisper turbo. Both run on the NPU.

To do this, BMeet becomes KWin's input method for the length of each dictation (the slot of System Settings → *Virtual Keyboard*) and puts yours back afterwards. In X11 programs a panel at the bottom shows the text, and it is pasted when you stop. `panel` instead of `on` always uses the panel and leaves KWin alone. Details and measurements: [docs/live-dictation.md](docs/live-dictation.md).

### Chrome extension

BMeet records your microphone straight from the system, so it hears you even while the call
app has you muted. The **BMeet** Chrome extension tells it when a Google Meet or Slack
huddle tab sends no sound from your microphone. The speaker pass then leaves out what you
said in those stretches, and the transcript says how long that was.

Load it once (browsers don't let an installer add it):

1. Open `chrome://extensions` and switch on *Developer mode*.
2. Click *Load unpacked* and pick `~/.local/share/bmeet/src/bmeet/chrome/extension`.

Load it in the Chrome profile you take calls in. `bash ~/.local/share/bmeet/src/voxtype/verify.sh`
shows which profiles have it. It works in Chromium, Brave, Edge and Vivaldi too. The
extension only reads how loud the sound it sends is, never the audio itself, and only on
meet.google.com and app.slack.com. Its helper (`bmeet-chrome-host`) writes that state into
the meeting being recorded, in RAM, and nowhere else. Without the extension, nothing changes.

## Configure

- **Dictation languages:** `~/.config/bmeet/languages`, for example `en de fr`. They are also the languages the app's *Transcribe a file* offers, next to *Detect automatically*. On a Mac, `~/.config/bmeet/language` may say `auto` (*Automatic*, with two or more languages): BMeet picks one of them for each dictation; `bmeet-ctl lang auto` sets it, and Linux keeps one fixed language.
- **Meeting language:** `~/.config/bmeet/meeting-language` says `auto` (default) or a code like `ru` to use for the live transcript and the speaker pass without detection. On a Mac, automatic speaker passes listen across the recording, not just at the start.
- **Features you don't use:** `~/.config/bmeet/dictation`, `meetings`, `in-person-meetings` and `file-transcription` each say `on` (the default) or `off`. A feature that is off disappears from the app while it is open: its buttons, its *Transcribe a file* page, its shortcuts in the app. What it made stays listed under *Meetings* and *Transcribed files*. `bmeet-ctl dictate` and `bmeet-ctl lang` then refuse, and so does `bmeet-ctl meeting start`; a meeting that runs can still be stopped. A refusal says why and exits with status 3.
- **Interface language:** `~/.config/bmeet/interface-language` says `system` (the default: the first of your system's languages that is English or Russian, else English; on Linux the locale, `LC_ALL`, `LC_MESSAGES` or `LANG`), `en` or `ru`. The app, and on a Mac the meeting notifications, speak it; command-line output and transcripts stay English. After a change, the open app offers **Restart**.
- **Text while you speak:** `~/.config/bmeet/live-dictation` says `on`, `panel` or `off` (the default on Linux, see above; on a Mac the default is `on`, as BMeet.app and `bmeet-ctl` read it).
- **Meeting summaries:** `~/.config/bmeet/summary` says `off` (the default), `claude`, `codex`, `anthropic` or `openai`; `summary-model` names a model (empty: the route's default); `summary-auto` says `on` (the default) or `off`: summarise each meeting by itself once its transcript is final. API keys are never in these files: the macOS Keychain, on Linux a file only you can read ([docs/summaries.md](docs/summaries.md)). On a Mac, Settings → Summaries writes them and saves the key.
- **Meeting speakers:** `~/.config/bmeet/speakers` says `on` or `off`. When two people end up as one, or one person is split in two, see [docs/troubleshooting.md](docs/troubleshooting.md#meeting-speakers).
- **Memory:** `~/.config/bmeet/unload-after` holds the minutes a process that waits for work keeps a model after its last use: 0 to 60, default 5, and `0` releases it right after each use. On Linux this is the engine of text while you speak, which `bmeet-dictate` ends after that time; voxtype keeps its own whisper-small loaded, because its `on_demand_loading` would reload it for every dictation (~3 s each time). On a Mac it also covers the Whisper server ([docs/macos.md](docs/macos.md#memory)).
- **Remembered voices:** off until you tick *Recognise them by voice in later meetings* in the app's *Name speakers…* dialog (stored in `~/.config/bmeet/remember-voices`). With them on, BMeet also learns your own voice from your microphone in online meetings, for in-person meetings.
- **voxtype:** `~/.config/voxtype/config.toml`. Change single values with `voxtype config set KEY VALUE`, then run `systemctl --user restart voxtype`. The defaults and the reasons for them are in [docs/voxtype.md](docs/voxtype.md).
- **Shortcuts:** System Settings → Keyboard → Shortcuts → *Voxtype: …*.
- **On a Mac:** BMeet's Settings window (*Settings… ⌘,* in its menu) writes these files and a few more: it turns dictation, meetings, in-person meetings and file transcription off (each then leaves the menu and frees its shortcuts), turns dictation languages on and off, changes the shortcuts (and turns holding the dictation shortcut to talk on and off, `push-to-talk`), sets how long a model stays in memory and the interface language (English or Russian). See [docs/macos.md](docs/macos.md#settings).

## Privacy

- **Local only:** audio is transcribed on your machine, and nothing is uploaded. The exceptions are meeting summaries and Slack follow-ups, below, both off until you turn them on.
- **Meeting summaries (off until you turn them on):** when you turn them on, the transcript text of each meeting summarised (by itself once it is final, unless `summary-auto` is `off`, or when you ask for one) goes to Anthropic (Claude, or an Anthropic API key) or to OpenAI (ChatGPT through Codex, or an OpenAI API key), whichever you chose, under your own account and its terms, with the summary format's text (your own, if you wrote one) and your name from `name` when you set it. The audio and the voices never leave the computer. BMeet runs the `claude` you installed and signed in to with no tools and, through Claude Code's own `--safe-mode`, none of your own settings or memory, or the `codex` you installed in its read-only sandbox (which can still read files), and never reads their logins; API keys stay in the Keychain (on Linux a file only you can read). The summary is written into the meeting's own file. `echo off > ~/.config/bmeet/summary` (or Settings → Summaries on a Mac) stops it ([docs/summaries.md](docs/summaries.md)).
- **Slack follow-ups (off until you turn them on):** BMeet sends a meeting's title, date and summary (its short version when it has one, never the transcript) to Slack only through an app you make in your own workspace, and only where you say: to the channel or person you name for that one meeting, or, when each summary is sent by itself, to the member ID you set as your own. Nothing in a summary can notify a channel or anyone you did not list, a link always shows where it goes, and anything in it shaped like a Slack token is sent as `(token)`. The app's token is saved in the Keychain (on Linux in a file only your user can read), is sent only to `slack.com`, and is never in a settings file, a command line or a message ([docs/slack.md](docs/slack.md)).
- **Update check:** once a day, BMeet asks GitHub for the list of its releases, a plain request with no data about you or your use of BMeet. GitHub sees your IP address, as with any website. To turn it off: `echo off > ~/.config/bmeet/update-check`, or on a Mac Settings → General (`bmeet-ctl update` still works).
- **Meetings:** only the text is stored, unless you start a meeting with video.
  - **A meeting with video (Mac only, started by hand each time)** keeps a movie on the disk, in `~/Documents/Meetings`: the one window you chose, your microphone, and what that window's application plays (its other windows and tabs too), or everything the Mac plays if you chose that in Settings → Features. BMeet does not upload it, but iCloud Drive does if it syncs your Documents folder. BMeet never deletes a finished movie. Tell the others before you record them.
  - To tell the speakers apart, the meeting audio is recorded into RAM (`$XDG_RUNTIME_DIR`, a tmpfs; ~230 MB per hour) while the meeting runs. It is deleted as soon as the speaker pass ends, whether it succeeds, fails or is stopped. A logout or reboot clears it too.
  - Nothing is recorded while a meeting is paused.
  - `--no-speakers` turns this off.
- **Remembered voices (off unless you turn them on):**
  - BMeet then keeps a voice fingerprint per person, 192 numbers from which no audio or words can be recovered, in `~/.local/share/bmeet/voices` (only your user can read it).
  - That covers each meeting's people, plus the people you named, under their names (at most their last 10 meetings).
  - Your own voice (`you.json`) is learned from your microphone in online meetings (the last 10), so in-person meetings can tell you from the others.
  - Fingerprints are biometric data about other people: turn it on only where that is fine.
  - *Remembered voices…* in the app forgets one person. Unticking the option forgets everyone, and so does the uninstaller.
- **Chrome extension:** it reads only how much sound your call tab sends (a number, twice a second, during calls), and its helper writes call on/off and muted/unmuted with times into the meeting being recorded. That file is in RAM and is deleted with the meeting audio.
- **Telemetry:** OpenVINO's telemetry is blocked in npu-transcribe (it's on by default upstream; see [docs/npu-transcribe.md](docs/npu-transcribe.md)). Hugging Face telemetry is turned off for the model download.
- **Clipboard:** dictation goes through the clipboard (that's how text gets into every app on KWin), so it shows up in Klipper's history.

## Uninstall

```bash
bash ~/.local/share/bmeet/src/uninstall.sh
```

- **What it removes:** everything the installer added, including the packages it installed, unless they were there before.
- **What it keeps:** your meeting transcripts and the titles you gave them (`~/.local/share/bmeet/meeting-titles.json`), transcripts next to your files, and the Whisper and speaker models. Add `--purge` to also delete the models and caches. Intel's NPU driver also stays.

## How it fits together

```
 Meta+H / Meta+Alt+M ─┐
 panel widget (QML) ──┼─> bmeet-ctl ──> voxtype daemon ──> OpenVINO GenAI ──> NPU
 BMeet app (PyQt6) ───┘    (JSON)      (systemd --user)    (C SDK, /opt/intel)
         │
         └──────────────> npu-transcribe ──> OpenVINO GenAI (Python venv) ──> NPU, CPU fallback
                          (+ Dolphin menu)    GigaAM v3 for Russian ────────────> NPU
                                              speakers: Nemotron + TitaNet ────> NPU

 meeting: voxtype-meeting-toggle ─> bmeet-meeting-audio (pw-record, RAM) ─> npu-transcribe --meeting
          npu-transcribe --live follows the recording: live.md, shown in the app (You/Remote)
          (it is the Markdown copy until the speaker pass replaces it with You/Person 1/...)
          Chrome extension ─> bmeet-chrome-host ─> call-mic.jsonl (muted stretches left out)

 dictation, with live-dictation on: bmeet-ctl ─> bmeet-dictate (user unit) ─> npu-transcribe --dictate ─> NPU
          the text into the field through bmeet-im (KWin's input method while you dictate),
          or a panel at the bottom + a paste at the end (X11 programs)
```

| Path | |
|---|---|
| [`install.sh`](install.sh), [`uninstall.sh`](uninstall.sh) | one-line installer / uninstaller |
| [`system/`](system) | the sudo part: packages, NPU driver, voxtype binary, OpenVINO SDK, uinput |
| [`voxtype/`](voxtype) | voxtype config, shortcuts, meeting and language helpers, `verify.sh` |
| [`transcribe/`](transcribe) | `npu-transcribe` and its tests |
| [`bmeet/`](bmeet) | `bmeet-ctl`, the BMeet app, the Plasma widget and the Chrome extension |
| [`macos/`](macos) | the Mac version: BMeet.app (menu bar, Swift), the Whisper server on the Neural Engine (WhisperKit), the recorder, the meeting runner, the Core ML builds of the models, the installer ([docs/macos.md](docs/macos.md)) |
| [`release/`](release) | the release process, one platform at a time: `release/release` ([docs/releasing.md](docs/releasing.md)) |
| [`docs/`](docs) | design notes, benchmarks, troubleshooting |

## Development

```bash
bmeet/app/tests/run-tests.sh --quick              # app + bmeet-ctl, offscreen, no NPU needed
bmeet/app/tests/run-tests.sh                      # + real Whisper runs on the NPU
bmeet/plasmoid/tests/check_qml.py --strict bmeet/plasmoid/*/contents/ui/*.qml
transcribe/tests/run-tests.sh /tmp/npt "NPU CPU"  # npu-transcribe benchmark / regression
transcribe/tests/meeting_test.py /tmp/npt         # meeting speaker pass with real voices (ru; --language en,
                                                  #   --remember, --muted, --in-person, --espeak;
                                                  #   --live: the live transcript, in real time)
transcribe/tests/speakers_test.py /tmp/npt        # who speaks when on real recordings (--ami: meetings)
transcribe/tests/english_terms_test.py /tmp/npt   # English terms in Russian speech (downloads Podlodka)
python3 -I transcribe/tests/test_dictation.py     # live dictation engine (offline, fake model)
python3 -I bmeet/dictate/tests/test_dictate.py    # bmeet-dictate + bmeet-im (offscreen and in a private KWin)
transcribe/tests/dictate_test.py /tmp/npt         # live dictation on real speech (--language en; NPU)
python3 -I bmeet/chrome/tests/test_host.py        # Chrome extension's host (offline)
bmeet/chrome/tests/test_extension.py              # the extension in a throwaway headless Chrome
bash voxtype/verify.sh                            # health check of an installed system
```

The tests never record audio. They use synthetic speech from espeak-ng, public recordings
they download into the work folder (LibriSpeech, AMI, podcast clips), and a scratch
database, and never open your real one.

## Known limitations

- **whisper-large-v3-turbo fails inside voxtype on the NPU,** so dictation uses whisper-small. npu-transcribe runs turbo fine.
- **One language per dictation session:** the OpenVINO engine has no auto-detection. Switch with Meta+Shift+H. File transcription does detect the language.
- **voxtype can't rename meetings yet.**
- **Speakers:**
  - In an online meeting only the system audio is split by voice, and everyone on your microphone is *You*. For people in the room with you, use an in-person meeting. Hybrid meetings (people in the room and on the call) are not split on both sides yet.
  - In person, everyone shares one microphone: a quick reply between two lines of someone else can end up under them.
  - When two people talk at the same time, the words go to whoever is louder.
  - Up to 8 voices are told apart per track; with more people, some share a label.
  - People are numbered until you name them in the app; only remembered voices are named automatically.
- **Muted in the call:** only Google Meet and Slack in Chrome (or another Chromium-based browser), with the extension loaded. Desktop call apps (Zoom, Teams) are not seen. The first second or so after you mute can still be transcribed.
- **Opening the app from the widget** may only flash it in the task bar (Wayland focus-stealing prevention).
- **Only Ubuntu/Kubuntu 26.04 has been tested;** the pinned packages are built for it. On the Mac side: an M1 with macOS 27; the differences from Linux are in [docs/macos.md](docs/macos.md#differences-from-linux).

More in [docs/troubleshooting.md](docs/troubleshooting.md).

## Credits

- [voxtype](https://github.com/peteonrails/voxtype) (peteonrails/voxtype).
- [OpenVINO](https://github.com/openvinotoolkit/openvino) and the [Intel NPU driver](https://github.com/intel/linux-npu-driver) by Intel.
- [Whisper](https://github.com/openai/whisper) by OpenAI, in the int8 OpenVINO exports from [huggingface.co/OpenVINO](https://huggingface.co/OpenVINO).
- [GigaAM v3](https://github.com/salute-developers/GigaAM) by Sber (MIT): Russian speech recognition.
- NVIDIA's [Nemotron 3 Diarization](https://huggingface.co/nvidia/Nemotron-3-Diarization) ([OpenMDW-1.1](https://openmdw.ai/license/1-1/)): who speaks when.
- NVIDIA's [TitaNet-small](https://catalog.ngc.nvidia.com/orgs/nvidia/teams/nemo/models/titanet_small) (CC-BY-4.0): voice fingerprints, for remembered voices; [pyannote segmentation-3.0](https://huggingface.co/pyannote/segmentation-3.0) (MIT): the way of telling voices apart before 0.6.0, kept as a fallback.
- [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) (Apache-2.0): the ONNX exports of these models, and the GTCRN speech enhancement model.
- On a Mac: [WhisperKit](https://github.com/argmaxinc/argmax-oss-swift) by Argmax (MIT) and its [Core ML exports of Whisper](https://huggingface.co/argmaxinc/whisperkit-coreml); Apple's [coremltools](https://github.com/apple/coremltools) (BSD-3-Clause) and Microsoft's [ONNX Runtime](https://github.com/microsoft/onnxruntime) (MIT) for building the Core ML models.

They're downloaded at install time under their own licenses. This repository is [MIT](LICENSE).
