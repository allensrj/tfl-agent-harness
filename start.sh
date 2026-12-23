#!/usr/bin/env bash
set -euo pipefail

HARNESS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -x "$HARNESS_DIR/.venv/bin/python" ]]; then
  PYTHON_BIN="$HARNESS_DIR/.venv/bin/python"
elif [[ -x "$HARNESS_DIR/.venv/Scripts/python.exe" ]]; then
  PYTHON_BIN="$HARNESS_DIR/.venv/Scripts/python.exe"
else
  echo "请先执行 $HARNESS_DIR/scripts/setup.sh（Windows 请运行 scripts\\setup.bat）准备 Python 环境。" >&2
  exit 1
fi

export PYTHONPATH="$HARNESS_DIR${PYTHONPATH:+:$PYTHONPATH}"
exec "$PYTHON_BIN" -m harness.launcher "$@"
