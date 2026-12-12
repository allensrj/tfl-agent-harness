#!/usr/bin/env bash
set -euo pipefail
HARNESS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$HARNESS_DIR"
if ! command -v uv >/dev/null 2>&1; then
  echo "请先安装 uv：https://docs.astral.sh/uv/getting-started/installation/" >&2
  exit 1
fi
uv sync --frozen
echo "Python 依赖已就绪。请启动 Docker，并按需执行：docker build -t tfl-r-sandbox sandbox/"
echo "使用 SAS 时构建 OpenSAS 镜像: docker build -t tfl-sas-sandbox:0.9.1 sandbox/sas/"
echo ""
echo "统一启动命令（同一套 Core，通吃多 Agent）："
echo "  ./start.sh pi        <研究目录>                   # Pi 1.4+"
echo "  ./start.sh codex     <研究目录> [--prepare-only]  # Codex Desktop / CLI"
echo "  ./start.sh dsh       <研究目录> [--prepare-only]  # DeepSeek Harness"
echo "  ./start.sh workbuddy <研究目录> [--install-global]# WorkBuddy / CodeBuddy"
