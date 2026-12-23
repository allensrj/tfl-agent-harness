#!/usr/bin/env bash
set -euo pipefail

HARNESS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$HARNESS_DIR"

if ! command -v uv >/dev/null 2>&1; then
  echo "[INFO] Installing uv..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
fi

echo "[INFO] Setting up Python environment..."
./scripts/setup.sh --skip-doctor

echo "[INFO] Waiting for Docker-in-Docker daemon..."
for _ in $(seq 1 30); do
  if docker info >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

if docker info >/dev/null 2>&1; then
  echo "[INFO] Pulling prebuilt sandbox images (with local build fallback)..."
  .venv/bin/python scripts/sandboxes.py pull --fallback-build || true
else
  echo "[WARN] Docker daemon did not become ready in time. Stages 1-3 work immediately;"
  echo "       run '.venv/bin/python scripts/sandboxes.py pull' once Docker is ready."
fi

echo ""
echo "=== Environment Doctor ==="
.venv/bin/python scripts/sandboxes.py doctor || true

echo ""
echo "Codespaces environment is ready!"
echo "Quickstart (disable local browser auto-open in headless cloud terminals):"
echo "  ./start.sh opencode examples/demo1 --prepare-only --no-open-browser"
echo "  .venv/bin/python -m pytest -q"
