#!/bin/sh
set -eu
cd -- "$(dirname -- "$0")"
exec "${DARNAHI_PYTHON:-python3}" setupapp.py "$@"
