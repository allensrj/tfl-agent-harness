#!/usr/bin/env bash
set -euo pipefail
HARNESS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$HARNESS_DIR"

MIRROR=""
IMAGE_ACTION=""
FALLBACK_BUILD=""
REGISTRY=""
ONLY="all"
SKIP_DOCTOR="0"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mirror)
      MIRROR="${2:-}"
      shift 2
      ;;
    --pull-images)
      IMAGE_ACTION="pull"
      shift
      ;;
    --build-images)
      IMAGE_ACTION="build"
      shift
      ;;
    --fallback-build)
      FALLBACK_BUILD="--fallback-build"
      shift
      ;;
    --registry)
      REGISTRY="${2:-}"
      shift 2
      ;;
    --only)
      ONLY="${2:-all}"
      shift 2
      ;;
    --skip-doctor)
      SKIP_DOCTOR="1"
      shift
      ;;
    -h|--help)
      echo "Usage: ./scripts/setup.sh [--mirror cn] [--pull-images|--build-images] [--fallback-build] [--registry PREFIX] [--only all|r|sas] [--skip-doctor]"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

if [[ "$MIRROR" == "cn" ]]; then
  echo "Using China mirrors for PyPI and uv-managed Python downloads."
  export UV_INDEX_URL="https://pypi.tuna.tsinghua.edu.cn/simple"
  export UV_PYTHON_INSTALL_MIRROR="https://registry.npmmirror.com/-/binary/python-build-standalone"
  export PIP_INDEX_URL="https://pypi.tuna.tsinghua.edu.cn/simple"
fi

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

if [[ -x ".venv/bin/python" ]]; then
  VENV_PY=".venv/bin/python"
elif [[ -x ".venv/Scripts/python.exe" ]]; then
  VENV_PY=".venv/Scripts/python.exe"
else
  echo "Error: python not found inside .venv." >&2
  exit 1
fi

if [[ "$IMAGE_ACTION" == "pull" ]]; then
  PULL_ARGS=(scripts/sandboxes.py pull --only "$ONLY")
  if [[ -n "$REGISTRY" ]]; then
    PULL_ARGS+=(--registry "$REGISTRY")
  fi
  if [[ -n "$FALLBACK_BUILD" ]]; then
    PULL_ARGS+=("$FALLBACK_BUILD")
  fi
  "$VENV_PY" "${PULL_ARGS[@]}"
elif [[ "$IMAGE_ACTION" == "build" ]]; then
  "$VENV_PY" scripts/sandboxes.py build --only "$ONLY"
fi

echo ""
echo "Python dependencies are ready in .venv."
if [[ "$SKIP_DOCTOR" != "1" ]]; then
  echo ""
  echo "=== Environment Doctor ==="
  "$VENV_PY" scripts/sandboxes.py doctor || true
fi

if [[ -z "$IMAGE_ACTION" ]]; then
  echo ""
  echo "Next, start Docker and pull the prebuilt execution sandboxes:"
  echo "  ./scripts/setup.sh --pull-images"
  echo "  # Or: $VENV_PY scripts/sandboxes.py pull"
  echo "  # Fallback local build: $VENV_PY scripts/sandboxes.py build"
fi
echo ""
echo "Unified launcher (one Core, 12+ Coding Agent hosts):"
echo "  ./start.sh opencode    examples/demo1 --prepare-only"
echo "  ./start.sh claude-code examples/demo1 --prepare-only"
echo "  ./start.sh codex       examples/demo1 --prepare-only"
echo "  ./start.sh pi          examples/demo1"
echo "  ./start.sh dsh         examples/demo1 --prepare-only"
echo "  ./start.sh workbuddy   examples/demo1 --prepare-only"
