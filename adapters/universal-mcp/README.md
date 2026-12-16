# Universal Multi-Host MCP & Guard Adapters

推荐直接使用统一启动器 `./start.sh <agent> <study_dir> [--prepare-only] [--install-global]`，为每个宿主自动生成完整级配置（原生 MCP Schema + 660s 超时 + 本地受管 Skill + 原生指令文件 + `harness/host_guard.py` 硬护栏）：

```bash
# 已实机验证 / 重点修复宿主
./start.sh claude-code /path/to/study --prepare-only
./start.sh kimi /path/to/study --prepare-only
./start.sh antigravity /path/to/study --prepare-only
./start.sh workbuddy /path/to/study --prepare-only
./start.sh codebuddy /path/to/study --prepare-only

# 新增完整级支持宿主
./start.sh cursor /path/to/study --prepare-only
./start.sh vscode-copilot /path/to/study --prepare-only
./start.sh gemini-cli /path/to/study --prepare-only
```

## 跨宿主硬护栏（`harness/host_guard.py`）

除 Pi（原生 `tool_call`）和 Codex（Seatbelt `tfl-study` 内核沙箱）外，以下 8 类宿主全部通过各自的原生 Hook 协议接入统一护栏 `harness/host_guard.py`：

| 宿主 | Hook 配置文件 | 事件与协议 |
|---|---|---|
| `claude-code` | `.claude/settings.json` | `PreToolUse`（`hookSpecificOutput.permissionDecision`）+ 静态 `permissions.deny` |
| `antigravity` | `.agents/plugins/tfl-agent-harness/hooks.json` | `PreToolUse`（protojson `decision: deny`） |
| `kimi` | `~/.kimi/config.toml`（受管 `[[hooks]]`） | `PreToolUse`（`--auto-study` 仅在 TFL 研究目录激活） |
| `workbuddy` / `codebuddy` | `.workbuddy/settings.json` / `.codebuddy/settings.json` | `PreToolUse`（`hookSpecificOutput.permissionDecision`）+ `settings.local.json` 免审批 |
| `cursor` | `.cursor/hooks.json` | `beforeShellExecution` / `beforeReadFile` / `preToolUse`（`failClosed: true`） |
| `vscode-copilot` | `.github/hooks/tfl-study-guard.json` | `preToolUse`（`permissionDecision: deny`） |
| `gemini-cli` | `.gemini/settings.json` | `BeforeTool`（`decision: deny`，毫秒超时） |

统一拦截边界：
- 放行所有 `tfl_*` MCP 工具；
- 禁止读取研究目录之外路径，以及研究目录内的 `data/`（含自定义 `paths.data`）和 `.tfl/`；
- 禁止向 `work/R/` 与 `work/SAS/` 之外写入（含符号链接/硬链接逃逸检测）；
- 禁止在终端绕过 MCP 直接执行 `docker`、`Rscript`、`opensas`、`harness.cli` 或 `pyreadstat`。

## 独立配置片段生成器（`configure_mcp.py`）

如需仅导出单个宿主的 MCP 配置片段或安装 Skill 软链：

```bash
.venv/bin/python adapters/universal-mcp/configure_mcp.py --agent claude-code
.venv/bin/python adapters/universal-mcp/configure_mcp.py --agent antigravity
.venv/bin/python adapters/universal-mcp/configure_mcp.py --agent kimi
.venv/bin/python adapters/universal-mcp/configure_mcp.py --agent workbuddy
.venv/bin/python adapters/universal-mcp/configure_mcp.py --agent codebuddy
.venv/bin/python adapters/universal-mcp/configure_mcp.py --agent cursor
.venv/bin/python adapters/universal-mcp/configure_mcp.py --agent vscode-copilot
.venv/bin/python adapters/universal-mcp/configure_mcp.py --agent gemini-cli
.venv/bin/python adapters/universal-mcp/configure_mcp.py --agent opencode
```
