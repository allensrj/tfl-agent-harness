# Universal MCP Adapter（Claude Code / Antigravity / Kimi Code / Cursor / DeepSeek CLI）

所有支持标准 **MCP (Model Context Protocol, stdio)** 的 Coding Agent 都可以直接接入 `tfl-agent-harness`，共享完全一致的领域引擎、CDISC ARS 审阅页、Docker 沙箱验收与持久化状态。

## 一键生成配置

使用内置辅助脚本生成对应 Agent 的配置（支持多研究动态模式，或加 `--study <dir>` 锁定单个研究）：

```bash
# Claude Code（输出 .mcp.json 及 claude mcp add 命令）
.venv/bin/python adapters/universal-mcp/configure_mcp.py --agent claude-code

# Antigravity
.venv/bin/python adapters/universal-mcp/configure_mcp.py --agent antigravity

# Kimi Code
.venv/bin/python adapters/universal-mcp/configure_mcp.py --agent kimi

# Cursor
.venv/bin/python adapters/universal-mcp/configure_mcp.py --agent cursor

# DeepSeek CLI / 其他标准 MCP 客户端
.venv/bin/python adapters/universal-mcp/configure_mcp.py --agent deepseek
```

## 挂载统一工作流 Skill

可直接将 `skills/tfl-workflow` 链接到各 Agent 的 Skills 目录，例如：

```bash
# Claude Code
.venv/bin/python adapters/universal-mcp/configure_mcp.py --agent claude-code --install-skill ~/.claude/skills

# Antigravity
.venv/bin/python adapters/universal-mcp/configure_mcp.py --agent antigravity --install-skill ~/.gemini/antigravity/skills

# 项目级通用 .agents/skills
.venv/bin/python adapters/universal-mcp/configure_mcp.py --agent generic --install-skill /path/to/your-study/.agents/skills
```

## 外部只读输入目录（推荐用于无原生目录级写沙箱的宿主）

对于没有内置“目录级白名单只读沙箱”的通用 Coding Agent，推荐将四类原件放在研究工作目录之外的只读目录（例如 `/data/readonly-study-inputs/{data,tracker,define,shell}`），再通过：

```text
tfl_project(action="init", paths={
  "data": "/data/readonly-study-inputs/data",
  "tracker": "/data/readonly-study-inputs/tracker",
  "define": "/data/readonly-study-inputs/define",
  "shell": "/data/readonly-study-inputs/shell"
})
```

将原件物理隔离在 Agent 的 `cwd` 之外，同时配合 `tfl_preprocess` 的 SHA-256 变更拦截，实现跨宿主同等级的防篡改保障。
