# shellcheck shell=bash
# Sourced by macos/install.sh and macos/uninstall.sh: may BMeet be taken down now (BMeet.app
# quit, the Whisper server replaced, the RAM disk detached) without losing a meeting?

# meeting_busy PYTHON RUNNER RUN_DIR: status 0 when taking BMeet down now would lose a meeting
# (one being recorded, saved, finished after a stop that was cut short, or told apart by
# speakers), 1 when not. RUNNER (bmeet-meeting) knows: its `busy` answers 0 or 1. Any other
# answer (2: a runner older than `busy`; 126 or 127: no Python; 128+N: a signal) means "do not
# know", and then what a runner leaves behind decides: the meeting state, the recording folder
# the stamp names, a speaker-pass marker whose pass runs or has no pid file yet.
meeting_busy() {
    local py="$1" runner="$2" run_dir="$3" status=0 name marker pid
    if [ -x "$py" ] && [ -r "$runner" ]; then
        # A stuck interpreter or filesystem must not prevent the wait from giving up.
        /usr/bin/perl -e 'alarm shift; exec @ARGV or exit 126' 5 "$py" -I "$runner" busy >/dev/null 2>&1 || status=$?
    else
        status=127   # (macOS's bash 3.2 under set -e says 1, not 127, for a program that is not there)
    fi
    case "$status" in
        0) return 0 ;;
        1) return 1 ;;
    esac
    case "$(head -n1 "$run_dir/meeting_state" 2>/dev/null || echo idle)" in
        recording|paused) return 0 ;;
    esac
    name="$(head -n1 "$run_dir/meeting-toggle.started" 2>/dev/null || true)"
    if [ -n "$name" ] && [ -d "$run_dir/meeting-audio/$name" ]; then
        return 0
    fi
    for marker in "$run_dir"/meeting-audio/*/speaker-pass; do
        [ -f "$marker" ] || continue
        name="$(basename "$(dirname "$marker")")"
        pid="$(head -n1 "$run_dir/units/bmeet-speakers-$name.pid" 2>/dev/null || true)"
        [ -n "$pid" ] || return 0
        case "$(ps -ww -o command= -p "$pid" 2>/dev/null || true)" in
            *" run-unit bmeet-speakers-$name "*) return 0 ;;
        esac
    done
    return 1
}

# recordings_on_ram RUN_DIR: every remaining recording folder, not just ones with a kept
# marker. A killed speaker pass, or a full RAM disk, can leave the only copy unmarked.
recordings_on_ram() {
    local folder
    for folder in "$1"/meeting-audio/*; do
        if [ -d "$folder" ]; then
            printf '%s\n' "$folder"
        fi
    done
}

# wait_while_busy PYTHON RUNNER RUN_DIR SECONDS: waits while meeting_busy says a meeting would be
# lost, saying so once; status 1 if it still does at the deadline.
wait_while_busy() {
    local deadline=$((SECONDS + $4)) announced='' remaining
    while meeting_busy "$1" "$2" "$3"; do
        remaining=$((deadline - SECONDS))
        [ "$remaining" -gt 0 ] || return 1
        if [ -z "$announced" ]; then
            echo "  BMeet is still saving a meeting or telling its speakers apart: waiting for it (up to $4 s)" >&2
            announced=1
        fi
        if [ "$remaining" -gt 5 ]; then remaining=5; fi
        sleep "$remaining"
    done
}
