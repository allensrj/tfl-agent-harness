#!/usr/bin/env bash
set -euo pipefail
HARNESS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$HARNESS_DIR"

MIRROR=""
IMAGE_ACTION=""
FALLBACK_BUILD=""
REGISTRY=""
DOCKER_CONTEXT_OPT=""
ONLY="all"
SKIP_DOCTOR="0"
IMAGE_EXIT="0"

require_value() {
  if [[ $# -lt 2 || -z "${2:-}" ]]; then
    echo "Error: Option $1 requires a value." >&2
    exit 1
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mirror)
      require_value "$1" "${2:-}"
      MIRROR="$2"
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
      require_value "$1" "${2:-}"
      REGISTRY="$2"
      shift 2
      ;;
    --docker-context)
      require_value "$1" "${2:-}"
      DOCKER_CONTEXT_OPT="$2"
      shift 2
      ;;
    --only)
      require_value "$1" "${2:-}"
      ONLY="$2"
      shift 2
      ;;
    --skip-doctor)
      SKIP_DOCTOR="1"
      shift
      ;;
    -h|--help)
      echo "Usage: ./scripts/setup.sh [--mirror cn] [--pull-images|--build-images] [--fallback-build] [--registry PREFIX] [--docker-context NAME] [--only all|r|sas] [--skip-doctor]"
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

if ! command -v uv >/dev/null 2>&1; then
  for dir in "$HOME/.local/bin" "$HOME/.cargo/bin"; do
    if [[ -x "$dir/uv" ]]; then
      export PATH="$dir:$PATH"
    fi
  done
fi

if command -v uv >/dev/null 2>&1; then
  echo "Using uv to install locked Python dependencies into .venv..."
  uv sync --frozen
else
  echo "uv not found; falling back to venv + pip (uv is recommended: https://docs.astral.sh/uv/getting-started/installation/)."
  SYS_PYTHON=""
  for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
      SYS_PYTHON="$candidate"
      break
    fi
  done
  if [[ -z "$SYS_PYTHON" ]]; then
    echo "Error: Python 3.11+ was not found on PATH." >&2
    echo "Install uv (curl -LsSf https://astral.sh/uv/install.sh | sh) or Python 3.11+, then re-run ./scripts/setup.sh." >&2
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
  if [[ -n "$DOCKER_CONTEXT_OPT" ]]; then
    PULL_ARGS+=(--context "$DOCKER_CONTEXT_OPT")
  fi
  if [[ -n "$FALLBACK_BUILD" ]]; then
    PULL_ARGS+=("$FALLBACK_BUILD")
  fi
  if ! "$VENV_PY" "${PULL_ARGS[@]}"; then
    IMAGE_EXIT="1"
  fi
elif [[ "$IMAGE_ACTION" == "build" ]]; then
  BUILD_ARGS=(scripts/sandboxes.py build --only "$ONLY")
  if [[ -n "$DOCKER_CONTEXT_OPT" ]]; then
    BUILD_ARGS+=(--context "$DOCKER_CONTEXT_OPT")
  fi
  if ! "$VENV_PY" "${BUILD_ARGS[@]}"; then
    IMAGE_EXIT="1"
  fi
fi

echo ""
if [[ "$IMAGE_EXIT" != "0" ]]; then
  echo "[WARN] Python dependencies are ready in .venv (Stages 1-3 work now),"
  echo "       but sandbox image setup did not complete."
  echo "       Start Docker and retry:"
  echo "         $VENV_PY scripts/sandboxes.py pull"
else
  echo "Python dependencies are ready in .venv."
fi
if [[ "$SKIP_DOCTOR" != "1" ]]; then
  echo ""
  echo "=== Environment Doctor ==="
  DOC_ARGS=(scripts/sandboxes.py doctor)
  if [[ -n "$DOCKER_CONTEXT_OPT" ]]; then
    DOC_ARGS+=(--context "$DOCKER_CONTEXT_OPT")
  fi
  "$VENV_PY" "${DOC_ARGS[@]}" || true
fi

if [[ -z "$IMAGE_ACTION" ]]; then
  echo ""
  echo "Next, start Docker and pull the prebuilt execution sandboxes:"
  echo "  ./scripts/setup.sh --pull-images"
  echo "  # Or: $VENV_PY scripts/sandboxes.py pull"
  echo "  # Fallback local build: $VENV_PY scripts/sandboxes.py build"
fi
echo ""
echo "Unified launcher (one Core, 11+ Coding Agent hosts):"
echo "  ./start.sh opencode    examples/demo1 --prepare-only"
echo "  ./start.sh codex       examples/demo1 --prepare-only"
echo "  ./start.sh pi          examples/demo1"
echo "  ./start.sh dsh         examples/demo1 --prepare-only"
echo "  ./start.sh workbuddy   examples/demo1 --prepare-only"
exit "$IMAGE_EXIT"
