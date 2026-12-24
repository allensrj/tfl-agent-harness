# Codex Desktop / Codex CLI Adapter

本适配器将 `tfl-agent-harness` 统一底座接入 Codex Desktop 或 Codex CLI，无需维护第二套后端代码。

## 快速使用

```bash
# 1. 首次准备 Python 环境并拉取预构建沙箱镜像（只需执行一次）
./scripts/setup.sh --pull-images
# Windows CMD: scripts\setup.bat --pull-images

# 2. 准备研究目录并在 Codex Desktop 打开（或加 --prepare-only 仅生成配置）
./start.sh codex /path/to/your-study
# Windows CMD: start.bat codex C:\path\to\your-study
```

## 做了什么

1. 在 `<study>/.codex/config.toml` 写入受管配置段：
   - 顶层 `default_permissions = "tfl-study"` 与细粒度 `approval_policy`（`mcp_elicitations = false, sandbox_approval = false`）；
   - `[permissions.tfl-study.filesystem]`（内核级 Seatbelt 单研究强隔离）：`":root" = "read"`、父目录 `"<study.parent>" = "none"`（阻断兄弟研究与 Harness 源码读取）、`"<study>" = "read"`、`"<study>/data" = "none"`、`"<study>/.tfl" = "none"`，仅开放 `<study>/work/R` 与 `<study>/work/SAS` 为 `"write"`；
   - `[mcp_servers.tfl_harness]`：直接以 `tfl-agent-harness/.venv/bin/python -m harness.mcp_server --study <study> --host codex-desktop` 启动**进程内 MCP Server**，并设置 `default_tools_approval_mode = "approve"` 消除形式化 MCP 弹窗（同时透传当前 `PATH` 保障 Docker 可用）。
2. 将 `skills/tfl-workflow/` 中的 `SKILL.md` 与 `check_permissions.py` 以自包含受管副本同步到 `<study>/.agents/skills/tfl-workflow/`（不依赖越出研究目录的符号链接）。
3. 若 `<study>/AGENTS.md` 尚不存在，从模板建立研究说明。

## 开始对话

在 Codex Desktop 打开已准备的研究目录，选择 **`tfl-study`** 权限，输入：

```text
$tfl-workflow 读取当前研究状态
```
