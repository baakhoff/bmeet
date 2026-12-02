#!/usr/bin/env bash
# Install bmeet-summarize for the current user (Linux; macos/install.sh does the same for a Mac):
#   ~/.local/bin/bmeet-summarize   wrapper: runs bmeet-summarize in this directory with BMeet's venv
#                                  Python, which has the SDKs of the API routes
#
# Usage: ./install-user.sh [--venv DIR]     install / update (idempotent)
#        ./install-user.sh --uninstall
set -euo pipefail

here="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
script="$here/bmeet-summarize"
venv="${BMEET_VENV:-${XDG_DATA_HOME:-$HOME/.local/share}/bmeet/venv}"
link="$HOME/.local/bin/bmeet-summarize"
marker="# BMeet wrapper"

case "${1:-}" in
    --uninstall)
        # Only what this script wrote: a wrapper with our marker.
        if [[ -f $link ]] && grep -qF "$marker" "$link"; then
            rm -f "$link"
            echo "removed $link"
        fi
        exit 0 ;;
    --venv) venv=${2:?--venv needs a directory} ;;
    "") ;;
    *) echo "usage: $0 [--venv DIR] | --uninstall" >&2; exit 2 ;;
esac

python="$venv/bin/python"
[[ -x $python ]] || { echo "error: no Python venv at $venv (run the top-level install.sh)" >&2; exit 1; }
if [[ -e $link && ! -L $link ]] && ! grep -qF "$marker" "$link"; then
    echo "error: $link exists and was not written by this installer; not touching it" >&2
    exit 1
fi
case "$link$script$python" in *[\"\\\$\`]*)
    echo "error: paths containing \" \\ \$ or \` are not supported" >&2; exit 1;; esac

# A wrapper rather than a symlink: the script's own shebang is the system python3, which has no
# SDKs. -I keeps the user's PYTHONPATH and cwd out of it.
mkdir -p "$(dirname "$link")"
tmp=$(mktemp "$(dirname "$link")/.bmeet-summarize.XXXXXX")
trap 'rm -f "$tmp"' EXIT
cat > "$tmp" <<WRAP
#!/bin/sh
$marker (rewritten by install.sh, removed by uninstall.sh)
exec "$python" -I "$script" "\$@"
WRAP
chmod 755 "$tmp"
mv -f "$tmp" "$link"
trap - EXIT
echo "installed $link -> $script"
"$link" --check >/dev/null   # imports nothing heavy: fails early if the venv is broken
