#!/usr/bin/env bash
set -euo pipefail
HARNESS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$HARNESS_DIR"

if command -v uv >/dev/null 2>&1; then
  echo "Using uv to install locked Python dependencies into .venv..."
  uv sync --frozen
else
  echo "uv not found; falling back to venv + pip (uv is recommended: https://docs.astral.sh/uv/getting-started/installation/)."
  if command -v python3 >/dev/null 2>&1; then
    SYS_PYTHON="python3"
  elif command -v python >/dev/null 2>&1; then
    SYS_PYTHON="python"
  else
    echo "Error: python3/python (>=3.11) is required." >&2
    exit 1
  fi
  "$SYS_PYTHON" -m venv .venv
  if [[ -x ".venv/bin/pip" ]]; then
    PIP_BIN=".venv/bin/pip"
  elif [[ -x ".venv/Scripts/pip.exe" ]]; then
    PIP_BIN=".venv/Scripts/pip.exe"
  else
    echo "Error: pip not found inside .venv." >&2
    exit 1
  fi
  "$PIP_BIN" install --upgrade pip
  "$PIP_BIN" install -e ".[dev]"
fi

echo ""
echo "Python dependencies are ready in .venv."
echo "Next, start Docker and build the isolated execution sandboxes:"
echo "  docker build -t tfl-r-sandbox sandbox/"
echo "  docker build -t tfl-sas-sandbox:0.9.1 sandbox/sas/   # required for SAS"
echo ""
echo "Unified launcher (one Core, 12+ Coding Agent hosts):"
echo "  ./start.sh opencode    <study_dir> --prepare-only"
echo "  ./start.sh claude-code <study_dir> --prepare-only"
echo "  ./start.sh codex       <study_dir> --prepare-only"
echo "  ./start.sh pi          <study_dir>"
echo "  ./start.sh dsh         <study_dir> --prepare-only"
echo "  ./start.sh workbuddy   <study_dir> --prepare-only"
