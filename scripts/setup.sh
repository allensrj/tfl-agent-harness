#!/usr/bin/env bash
set -euo pipefail
HARNESS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$HARNESS_DIR"

if command -v uv >/dev/null 2>&1; then
  echo "Using uv to install locked Python dependencies into .venv..."
  uv sync --frozen
else
  echo "uv not found; falling back to python3 -m venv + pip (uv is recommended: https://docs.astral.sh/uv/getting-started/installation/)."
  if ! command -v python3 >/dev/null 2>&1; then
    echo "Error: python3 (>=3.11) is required." >&2
    exit 1
  fi
  python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -e ".[dev]"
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
