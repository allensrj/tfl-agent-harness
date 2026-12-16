# WorkBuddy & CodeBuddy Adapters

`workbuddy` 与 `codebuddy` 现已拆分为两个独立的一等宿主，均提供完整级 MCP 配置、免弹窗审批、`PreToolUse` 单研究硬护栏（`harness/host_guard.py`）、`CODEBUDDY.md` + `AGENTS.md` 与本地受管 Skill 副本。

## 统一启动方式

```bash
# WorkBuddy（准备配置与硬护栏，默认同步写入 ~/.workbuddy/mcp.json 以适配桌面端 strict MCP 模式，不自动拉起应用）
./start.sh workbuddy /path/to/your-study --prepare-only

# WorkBuddy（若不想修改 ~/.workbuddy/mcp.json，可加 --no-sync-workbuddy-mcp）
./start.sh workbuddy /path/to/your-study --prepare-only --no-sync-workbuddy-mcp

# WorkBuddy（额外安装全局 Skill 到 ~/.workbuddy/skills/ 并打开应用）
./start.sh workbuddy /path/to/your-study --install-global

# WorkBuddy（测试或项目结束后，安全移除 ~/.workbuddy/mcp.json 中的 tfl-harness，保留其他 MCP 服务）
./start.sh workbuddy --unregister-workbuddy-mcp

# CodeBuddy（独立使用 .codebuddy/，不混用 .workbuddy/）
./start.sh codebuddy /path/to/your-study --prepare-only
./start.sh codebuddy /path/to/your-study --install-global
```

## 生成内容

### WorkBuddy (`./start.sh workbuddy`)
1. 默认同步写入 `~/.workbuddy/mcp.json`（保留其余用户 MCP 服务），同时写入 `<study>/.workbuddy/mcp.json` 与 `<study>/.mcp.json`：锁定 `--study <study> --host workbuddy` 且声明 `"type": "stdio"` 的 `tfl-harness` MCP Server（适配 WorkBuddy 5.x 桌面端 `--strict-mcp-config` 跳过项目级 `.mcp.json` 的行为）。可传 `--no-sync-workbuddy-mcp` 跳过全局写入，或用 `./start.sh workbuddy --unregister-workbuddy-mcp` 一键安全移除。
2. `<study>/.workbuddy/settings.json` + `settings.local.json`（以及内置 `codebuddy-lite-wb` 引擎读取的 `<study>/.codebuddy/settings.json` + `settings.local.json`）：自动启用项目级 `tfl-harness`、设置 `MCP_TOOL_TIMEOUT=660000`、放行 `mcp__tfl-harness__*`、写入只读 `permissions.deny` 与 `PreToolUse` 单研究硬护栏。
3. `<study>/.workbuddy/skills/tfl-workflow` 与 `<study>/.agents/skills/tfl-workflow` 本地受管副本，以及 `CODEBUDDY.md` / `AGENTS.md`。
4. 加 `--install-global` 时，额外同步全局 Skill `~/.workbuddy/skills/tfl-workflow`。
5. `tfl_confirm_shell_annotation` 使用独立脱离子进程托管回环审阅页，即使 WorkBuddy 在单轮对话结束后回收 MCP 子进程，审阅链接仍持续可用，并在人工全部确认或闲置超时后自动退出。

### CodeBuddy (`./start.sh codebuddy`)
1. `<study>/.codebuddy/mcp.json` 与 `<study>/.mcp.json`（`--host codebuddy`）。
2. `<study>/.codebuddy/settings.json` + `settings.local.json`（免审批启用、660s 超时、`permissions.allow/deny`、`PreToolUse` 硬护栏）。
3. `<study>/.codebuddy/skills/tfl-workflow` 与 `<study>/.agents/skills/tfl-workflow` 本地受管副本，以及 `CODEBUDDY.md` / `AGENTS.md`。
4. 加 `--install-global` 时，额外合并写入 `~/.codebuddy/mcp.json` 与 `~/.codebuddy/skills/tfl-workflow`。
