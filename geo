#!/usr/bin/env bash
# geo — place name in, coordinates on the clipboard.
# First run creates .venv and installs the libraries this command imports.
set -euo pipefail

SOURCE="${BASH_SOURCE[0]}"
while [ -L "$SOURCE" ]; do
  DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
  SOURCE="$(readlink "$SOURCE")"
  case "$SOURCE" in
    /*) ;;
    *) SOURCE="$DIR/$SOURCE" ;;
  esac
done
ROOT="$(cd -P "$(dirname "$SOURCE")" && pwd)"
VENV="$ROOT/.venv"
PY="$VENV/bin/python"
STAMP="$VENV/.requirements.stamp"

# --system-site-packages lets the window import the system gi / GTK typelibs.
if [ ! -x "$PY" ] || ! "$PY" -c "import gi" >/dev/null 2>&1; then
  rm -rf "$VENV"
  python3 -m venv --system-site-packages "$VENV"
  rm -f "$STAMP"
fi
if [ ! -f "$STAMP" ] || [ "$ROOT/requirements.txt" -nt "$STAMP" ]; then
  "$PY" -m pip install -q -U pip
  "$PY" -m pip install -q -r "$ROOT/requirements.txt"
  touch "$STAMP"
fi

export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
exec "$PY" -m geophoto.cli "$@"
