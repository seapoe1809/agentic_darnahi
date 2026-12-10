#!/bin/sh
set -eu
cd -- "$(dirname -- "$0")/.."
if ! command -v brew >/dev/null 2>&1; then
    for brew_path in /opt/homebrew/bin/brew /usr/local/bin/brew; do
        if [ -x "$brew_path" ]; then
            eval "$("$brew_path" shellenv)"
            break
        fi
    done
fi
if ! command -v brew >/dev/null 2>&1; then
    printf '%s\n' 'Install Homebrew from https://brew.sh/ and rerun this script.' >&2
    exit 1
fi
if ! command -v python3.12 >/dev/null 2>&1; then
    brew install python@3.12
fi
exec python3.12 setupapp.py "$@"
