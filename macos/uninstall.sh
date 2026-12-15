#!/usr/bin/env bash
# BMeet uninstaller for macOS (the top-level uninstall.sh hands over to it on a Mac).
#
#   bash ~/.local/share/bmeet/src/uninstall.sh [--purge]
#
#   --purge   also delete the models (~/.local/share/npu-models), the download and build cache,
#             and the summary keys and Slack token BMeet saved in the login Keychain
#
# Always deleted, as on Linux: the remembered voices (~/.local/share/bmeet/voices), and
# remembering them is turned off. Never deleted: meeting transcripts (~/Documents/Meetings, the
# meeting index in ~/.local/share/bmeet/meetings, the titles you gave them in
# ~/.local/share/bmeet/meeting-titles.json), transcripts next to your media files, the
# transcription history and your other settings (~/.config/bmeet). macOS's permissions for BMeet
# (Microphone, System Audio Recording, Accessibility) stay listed in System Settings until you
# remove them. Homebrew's python@3.13 and ffmpeg and Apple's Command Line Tools stay installed.
set -euo pipefail

src="$(cd "$(dirname "$0")/.." && pwd)"
data="${XDG_DATA_HOME:-$HOME/.local/share}"
root="$data/bmeet"
config="${XDG_CONFIG_HOME:-$HOME/.config}/bmeet"
cache="${XDG_CACHE_HOME:-$HOME/.cache}/bmeet"
models="${NPU_MODELS_DIR:-$data/npu-models}"
app="$HOME/Applications/BMeet.app"
purge=
for a in "$@"; do
    case "$a" in
        --purge) purge=1 ;;
        --keep-system) ;;
        -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
        *) echo "unknown option: $a (see --help)" >&2; exit 2 ;;
    esac
done
say() { printf '\n==> %s\n' "$*"; }
run_dir="$(getconf DARWIN_USER_TEMP_DIR)bmeet"
# shellcheck source=/dev/null
. "$src/macos/meeting-busy.sh"
py="$root/venv/bin/python"
# The installed bmeet-meeting, the one BMeet.app and bmeet-ctl start, also when this script runs
# from another copy (a checkout): every question below goes to it, as only a reservation it takes
# keeps a meeting from starting. Nothing installed: nothing to reserve or ask, and the checks look
# at what a runner leaves in the runtime folder.
runner="$root/src/macos/bmeet-meeting"
# The state catches a meeting being recorded; the busy probe below also catches saves and
# speaker passes. Even when idle, do not detach a RAM disk that still holds a recording.
meeting_safe() {
    case "$(head -n1 "$run_dir/meeting_state" 2>/dev/null || echo idle)" in
        recording|paused) echo "A meeting is being recorded - stop it first (⌃⌥M or bmeet-ctl meeting stop), then run this again once BMeet says it is saved." >&2; exit 1 ;;
    esac
}
still_busy() {
    echo "BMeet is still saving a meeting or telling its speakers apart - run this again in a few minutes" \
        "(if it still says so, run bmeet-ctl meeting stop first: it finishes a meeting whose stop was cut short)." >&2
    exit 1
}
recordings_safe() {
    local recordings
    recordings="$(recordings_on_ram "$run_dir")"
    if [ -n "$recordings" ]; then
        echo "A meeting recording is still on BMeet's RAM disk, which uninstalling would delete:" >&2
        printf '  %s\n' "$recordings" >&2
        echo "Copy each folder somewhere else (in Finder: Go > Go to Folder), delete the original, then run this again." >&2
        exit 1
    fi
}
meeting_safe
if meeting_busy "$py" "$runner" "$run_dir"; then
    still_busy
fi
recordings_safe
# Reserved before anything is removed: from here on no meeting starts (BMeet.app, a hotkey,
# bmeet-ctl), as the runner refuses one while this process holds the reservation. It is kept to
# the end: it lives in the runtime folder, which goes last, after the program files - then nothing
# is left that could start one. (An installed runner that does not answer, or one older than the
# reservation, reserves nothing: then only the checks before and after this stand, as in 0.12.0.)
reserved=0
meeting_reserve "$py" "$runner" || reserved=$?   # [reserve]
case "$reserved" in
    3) meeting_safe; still_busy ;;
    4) echo "BMeet is being installed, updated or removed by another run of its installer - run this again once that is done." >&2
       exit 1 ;;
esac
# (an exit before the end gives it back; at the end there is no runner left to ask, nor a reservation)
trap 'meeting_release "$py" "$runner"' EXIT

say "BMeet.app"
pkill -TERM -f "$app/Contents/MacOS/BMeet" 2>/dev/null && sleep 1   # (it quits cleanly on SIGTERM) [removes]
pkill -KILL -f "$app/Contents/MacOS/BMeet" 2>/dev/null || true   # [removes]
if [ -d "$app" ]; then
    /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister \
        -u "$app" >/dev/null 2>&1 || true
    rm -rf "${app:?}"   # [removes]
    echo "  removed $app (and its login item)"
fi
/System/Library/CoreServices/pbs -update >/dev/null 2>&1 || true

say "Chrome extension's helper"
[ -f "$src/bmeet/chrome/install-user.sh" ] && { bash "$src/bmeet/chrome/install-user.sh" --uninstall || true; }   # [removes]

# Asked again right before the RAM disk goes: a stop that is still saving is waited for (none can
# have started since the reservation; without one, BMeet.app is gone, so no hotkey starts one).
meeting_safe
if ! wait_while_busy "$py" "$runner" "$run_dir" 300; then
    echo "BMeet is still saving a meeting or telling its speakers apart after 5 minutes; the app and Chrome helper may already be removed," \
        "but the recording and program files have been left in place. Run this again later." >&2
    exit 1
fi
meeting_safe
recordings_safe
pkill -f "$root/bin/bmeet-whisper" 2>/dev/null || true   # [removes]

say "Commands, program files, Python environment"
for f in npu-transcribe bmeet-ctl bmeet-summarize bmeet bmeet-chrome-host; do
    if [ -f "$HOME/.local/bin/$f" ] && grep -q "BMeet" "$HOME/.local/bin/$f" 2>/dev/null; then
        rm -f "$HOME/.local/bin/$f"   # [removes]
    fi
done
# (a RAM disk left by a crash: nothing on it is kept. Its memory is only freed when the RAM
# device is detached, after the unmount; mount shows the folder as /private/var/...)
ram="$(mount | awk -v p="$run_dir/meeting-audio" '!found && ($3 == p || $3 == "/private" p) {print $1; found = 1}')"
if [ -n "$ram" ]; then
    diskutil unmount force "$run_dir/meeting-audio" >/dev/null 2>&1 || true   # [removes]
    hdiutil detach "$ram" -force >/dev/null 2>&1 || true   # [removes]
fi
rm -rf "${HOME:?}/Library/Caches/bmeet-whisper"   # (what macOS compiled for the Neural Engine: ~1 GB) [removes]
rm -rf "${root:?}/voices"   # (remembered voice fingerprints) [removes]
rm -f "$config/remember-voices"   # [removes]
echo "  removed the remembered voices"
if [ -n "$purge" ]; then
    rm -rf "${models:?}" "${cache:?}"   # [removes]
    echo "  removed the models and the caches"
else
    rm -rf "${cache:?}/swift-build"   # [removes]
    echo "  kept the models in $models (--purge deletes them)"
fi
forget_keys "$purge"   # (only with --purge: the summary keys and the Slack token) [removes]
# last: this script lives in $root/src; and after it the runtime folder, with the reservation
cd "$HOME"
rm -rf "${root:?}/venv" "${root:?}/bin" "${root:?}/src"   # [removes]
rmdir "$root" 2>/dev/null || true   # [removes]
rm -rf "${run_dir:?}"   # [removes]
say "BMeet is uninstalled and the remembered voices are forgotten. Your transcripts and settings are still there."
kept_keys "$purge"
