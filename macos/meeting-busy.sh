# shellcheck shell=bash
# Sourced by macos/install.sh and macos/uninstall.sh: may BMeet be taken down now (BMeet.app
# quit, the Whisper server replaced, the RAM disk detached) without losing a meeting? And, once it
# may, keeping any meeting from starting until they are done (the reservation). Last, what the
# uninstaller does with the keys BMeet saved in the login Keychain (forget_keys, kept_keys).

# meeting_busy PYTHON RUNNER RUN_DIR: status 0 when taking BMeet down now would lose a meeting
# (one being recorded, saved, finished after a stop that was cut short, or told apart by
# speakers), 1 when not. RUNNER (bmeet-meeting) knows: its `busy` answers 0 or 1. Any other
# answer (2: a runner older than `busy`; 126 or 127: no Python; 128+N: a signal) means "do not
# know", and then what a runner leaves behind decides: the meeting state, the recording folder
# the stamp names, a speaker-pass marker whose pass runs or, for a minute, one with no pid file
# yet (the runner's PASS_GRACE: a marker that a crash left behind does not count for ever).
meeting_busy() {
    local py="$1" runner="$2" run_dir="$3" status=0 name marker pid changed pass_grace=60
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
        if [ -z "$pid" ]; then
            changed="$(stat -f %m "$marker" 2>/dev/null || echo 0)"
            [ $(($(date +%s) - changed)) -ge "$pass_grace" ] || return 0
            continue
        fi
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

# meeting_reserve PYTHON RUNNER: asks RUNNER (bmeet-meeting reserve) to keep any meeting from
# starting - from BMeet.app, a hotkey, bmeet-ctl - until this script gives it back or ends: the
# reservation names this script's process. Status 0: reserved; 3: refused, as a meeting is being
# recorded or saved, or a speaker pass, start or stop runs; 4: refused, as another installer or
# uninstaller holds it; 2: no reservation to be had - a runner older than it (its usage, status
# 2), none (no Python, no runner: a fresh install) or one that does not answer. Then the script
# goes on as before the reservation: its busy checks are all.
meeting_reserve() {
    local status=0
    if [ -x "$1" ] && [ -r "$2" ]; then
        /usr/bin/perl -e 'alarm shift; exec @ARGV or exit 126' 5 "$1" -I "$2" reserve "$$" >/dev/null 2>&1 || status=$?
    else
        status=127
    fi
    case "$status" in
        0|3|4) return "$status" ;;
    esac
    return 2
}

# meeting_release PYTHON RUNNER: gives this script's reservation back (one it does not hold stays
# as it is). Never fails: a reservation whose process has ended counts for nothing anyway.
meeting_release() {
    if [ -x "$1" ] && [ -r "$2" ]; then
        /usr/bin/perl -e 'alarm shift; exec @ARGV or exit 126' 5 "$1" -I "$2" release "$$" >/dev/null 2>&1 || true
    fi
}

# reserve_when_idle PYTHON RUNNER RUN_DIR SECONDS: reserves BMeet (meeting_reserve) once a stop
# that is still saving, or a speaker pass, has finished (wait_while_busy), for up to SECONDS.
# Status 0: reserved; 1: a meeting is being recorded; 2: no reservation to be had (as
# meeting_reserve: nothing was waited for); 3: still saving at the deadline; 4: another installer
# or uninstaller holds it.
reserve_when_idle() {
    local deadline=$((SECONDS + $4)) status remaining
    while :; do
        status=0
        meeting_reserve "$1" "$2" || status=$?
        [ "$status" -eq 3 ] || return "$status"
        case "$(head -n1 "$3/meeting_state" 2>/dev/null || echo idle)" in
            recording|paused) return 1 ;;
        esac
        remaining=$((deadline - SECONDS))
        [ "$remaining" -gt 0 ] || return 3
        if ! wait_while_busy "$1" "$2" "$3" "$remaining"; then
            case "$(head -n1 "$3/meeting_state" 2>/dev/null || echo idle)" in
                recording|paused) return 1 ;;
            esac
            return 3
        fi
        sleep 1   # (refused while a start or stop held meeting.lock: it has let go by now, or is busy)
    done
}

# forget_keys PURGE: with PURGE not empty (uninstall.sh --purge), deletes BMeet's secrets from the
# login Keychain: the summary keys (service com.bmeet.bmeet.summary, accounts anthropic and openai)
# and the Slack token (com.bmeet.bmeet.slack, bot), and says which it removed. One that is not
# there is no error and is not mentioned: for it `security` exits with 44, the low byte of
# errSecItemNotFound (-25300). The tool can give 44 when its search fails, too, so a quiet 44 does
# not prove the item was absent. Any other failure is named by service and account (never a
# value), the other items are still tried, and kept_keys names it again at the end (keys_left) as
# one that could not be removed or confirmed: a failure does not prove the item is still there.
# The status stays 0. Without PURGE it asks `security` nothing.
forget_keys() {
    local service account status
    keys_left=''
    [ -n "$1" ] || return 0
    while read -r service account; do
        status=0
        security delete-generic-password -s "$service" -a "$account" >/dev/null 2>&1 || status=$?
        case "$status" in
            0) echo "  removed $service ($account) from the login Keychain" ;;
            44) ;;
            *) echo "  could not remove $service ($account) from the login Keychain (security: status $status)" >&2
               keys_left="$keys_left    security delete-generic-password -s $service -a $account"$'\n' ;;
        esac
    done <<'ITEMS'
com.bmeet.bmeet.summary anthropic
com.bmeet.bmeet.summary openai
com.bmeet.bmeet.slack bot
ITEMS
}

# kept_keys PURGE: without PURGE, says that the keys stay in the login Keychain and how they go
# (the uninstaller's last lines). It does not look whether there are any: no `security`. With
# PURGE, names the ones forget_keys could not remove or confirm, and how to remove them by hand.
kept_keys() {
    if [ -n "$1" ]; then
        [ -n "${keys_left:-}" ] || return 0
        echo "  These could not be removed or confirmed in your login Keychain: delete any that are there"
        echo "  in Keychain Access (search for com.bmeet.bmeet), or in Terminal:"
        printf '%s' "$keys_left"
        return 0
    fi
    echo "  Kept in your login Keychain: the summary keys and the Slack token, if you saved any"
    echo "  (com.bmeet.bmeet.summary, com.bmeet.bmeet.slack). An uninstall with --purge deletes them;"
    echo "  with BMeet gone, delete them in Keychain Access (search for com.bmeet.bmeet)."
}
