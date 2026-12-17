#!/usr/bin/env bash
set -eu
cd -- "$(dirname -- "$0")"
if command -v python3 >/dev/null && python3 -V >/dev/null 2>&1; then
  exec python3 -B verify_e2e.py "$@"
fi
exec python -B verify_e2e.py "$@"
