# WorkBuddy & CodeBuddy Adapters

`workbuddy` 与 `codebuddy` 现已拆分为两个独立的一等宿主，均提供完整级 MCP 配置、免弹窗审批、`PreToolUse` 单研究硬护栏（`harness/host_guard.py`）、`CODEBUDDY.md` + `AGENTS.md` 与本地受管 Skill 副本。

## 统一启动方式

```bash
# WorkBuddy（仅准备配置与硬护栏，不自动拉起应用）
./start.sh workbuddy /path/to/your-study --prepare-only

# WorkBuddy（同步安装到 ~/.workbuddy/mcp.json 与 ~/.workbuddy/skills/ 并打开应用）
./start.sh workbuddy /path/to/your-study --install-global

# CodeBuddy（独立使用 .codebuddy/，不混用 .workbuddy/）
./start.sh codebuddy /path/to/your-study --prepare-only
./start.sh codebuddy /path/to/your-study --install-global
```

## 生成内容

### WorkBuddy (`./start.sh workbuddy`)
1. `<study>/.workbuddy/mcp.json` 与 `<study>/.mcp.json`：锁定 `--study <study> --host workbuddy` 的 `tfl-harness` MCP Server（透传 `PATH` 与可选 `TFL_MODEL`）。
2. `<study>/.workbuddy/settings.json` + `settings.local.json`（以及内置 `codebuddy-lite-wb` 引擎读取的 `<study>/.codebuddy/settings.json` + `settings.local.json`）：自动启用项目级 `tfl-harness`、设置 `MCP_TOOL_TIMEOUT=660000`、放行 `mcp__tfl-harness__*`、写入只读 `permissions.deny` 与 `PreToolUse` 单研究硬护栏。
3. `<study>/.workbuddy/skills/tfl-workflow` 与 `<study>/.agents/skills/tfl-workflow` 本地受管副本，以及 `CODEBUDDY.md` / `AGENTS.md`。
4. 加 `--install-global` 时，额外合并写入 `~/.workbuddy/mcp.json` 与 `~/.workbuddy/skills/tfl-workflow`。

### CodeBuddy (`./start.sh codebuddy`)
1. `<study>/.codebuddy/mcp.json` 与 `<study>/.mcp.json`（`--host codebuddy`）。
2. `<study>/.codebuddy/settings.json` + `settings.local.json`（免审批启用、660s 超时、`permissions.allow/deny`、`PreToolUse` 硬护栏）。
3. `<study>/.codebuddy/skills/tfl-workflow` 与 `<study>/.agents/skills/tfl-workflow` 本地受管副本，以及 `CODEBUDDY.md` / `AGENTS.md`。
4. 加 `--install-global` 时，额外合并写入 `~/.codebuddy/mcp.json` 与 `~/.codebuddy/skills/tfl-workflow`。
