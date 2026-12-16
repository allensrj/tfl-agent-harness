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
1. 默认同步写入 `~/.workbuddy/mcp.json`（保留其余用户 MCP 服务），采用 WorkBuddy 5.13+ 原生工作区变量 `--study "${CODEBUDDY_PROJECT_DIR}"`、`type: "stdio"`、`timeout: 660000` 及固定键集环境变量（含 `TFL_OPEN_BROWSER`）：
   - **审批哈希恒定（一次审批长期复用）**：WorkBuddy 5.13+ 通过 `McpTrustStore`（`~/.workbuddy/mcp-approvals.json`）对 `command`、`args`、`env` 键名与 `cwd` 计算审批哈希；采用 `${CODEBUDDY_PROJECT_DIR}` 稳定模板后，首次配置或升级 WorkBuddy 5.13+ 时只需**完全退出（Cmd+Q）重开并在「设置 → MCP」中批准启用 `tfl-harness` 一次**，后续切换不同研究目录或 `--no-open-browser` 均不会改变哈希、无需重复审批。
   - **三层兼容与单研究锁定**：WorkBuddy 5.13+ 会在会话投影时自动展开 `${CODEBUDDY_PROJECT_DIR}` 并注入环境变量；若旧版 WorkBuddy（如 5.11.x）未展开占位符但以研究目录为 `cwd` 启动，`harness.mcp_server` 会自动回退锁定当前研究目录；在无研究目录的全局探测场景下，`initialize` / `tools/list` 正常返回 14 个工具，而工具调用仍严格受单研究护栏限制（`PROJECT_SCOPE`）。
   - **防 `realpath` 破坏虚拟环境**：WorkBuddy 5.13+ 会话投影前会对 `command` 执行 `fs.realpath()`，导致 `.venv/bin/python` 符号链接解析为基础 Python 并跳过 `pyvenv.cfg`；`harness/__init__.py` 会在包加载阶段自动补挂 `.venv` `site-packages`，确保所有第三方依赖与脱离审阅子进程正常加载。
   - 同时写入 `<study>/.workbuddy/mcp.json` 与 `<study>/.mcp.json`（锁定具体 `<study>` 路径）。可传 `--no-sync-workbuddy-mcp` 跳过全局写入，或用 `./start.sh workbuddy --unregister-workbuddy-mcp` 一键安全移除。
2. `<study>/.workbuddy/settings.json` + `settings.local.json`（以及内置 `codebuddy-lite-wb` 引擎读取的 `<study>/.codebuddy/settings.json` + `settings.local.json`）：自动启用项目级 `tfl-harness`、设置 `MCP_TOOL_TIMEOUT=660000`、放行 `mcp__tfl-harness__*`、写入只读 `permissions.deny` 与 `PreToolUse` 单研究硬护栏。
3. `<study>/.workbuddy/skills/tfl-workflow` 与 `<study>/.agents/skills/tfl-workflow` 本地受管副本，以及 `CODEBUDDY.md` / `AGENTS.md`。
4. 加 `--install-global` 时，额外同步全局 Skill `~/.workbuddy/skills/tfl-workflow`。
5. `tfl_confirm_shell_annotation` 使用独立脱离子进程托管回环审阅页，即使 WorkBuddy 在单轮对话结束后回收 MCP 子进程，审阅链接仍持续可用，并在人工全部确认或闲置超时后自动退出。

### CodeBuddy (`./start.sh codebuddy`)
1. `<study>/.codebuddy/mcp.json` 与 `<study>/.mcp.json`（`--host codebuddy`）。
2. `<study>/.codebuddy/settings.json` + `settings.local.json`（免审批启用、660s 超时、`permissions.allow/deny`、`PreToolUse` 硬护栏）。
3. `<study>/.codebuddy/skills/tfl-workflow` 与 `<study>/.agents/skills/tfl-workflow` 本地受管副本，以及 `CODEBUDDY.md` / `AGENTS.md`。
4. 加 `--install-global` 时，额外合并写入 `~/.codebuddy/mcp.json` 与 `~/.codebuddy/skills/tfl-workflow`。
