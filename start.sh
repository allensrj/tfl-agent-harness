#!/usr/bin/env bash
set -euo pipefail

HARNESS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="$HARNESS_DIR/.venv/bin/python"

if [[ ! -x "$PYTHON_BIN" ]]; then
  echo "请先执行 $HARNESS_DIR/scripts/setup.sh 准备 Python 环境。" >&2
  exit 1
fi

export PYTHONPATH="$HARNESS_DIR${PYTHONPATH:+:$PYTHONPATH}"
exec "$PYTHON_BIN" -m harness.launcher "$@"
