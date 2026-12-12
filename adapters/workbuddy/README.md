# WorkBuddy Adapter

本适配器通过标准 `mcpServers` JSON（`.workbuddy/mcp.json`）与 `SKILL.md` 目录（`.workbuddy/skills/tfl-workflow`）将统一 `tfl-agent-harness` 接入 WorkBuddy / CodeBuddy。

## 统一启动方式

```bash
# 仅准备项目级配置与 Skill 软链
./start.sh workbuddy /path/to/your-study --prepare-only

# 准备并同步安装到用户全局 ~/.workbuddy/mcp.json 与 ~/.workbuddy/skills/（首次在桌面端使用推荐），随后打开 WorkBuddy
./start.sh workbuddy /path/to/your-study --install-global
```

## 生成内容

1. `<study>/.workbuddy/mcp.json`：写入锁定 `--study <study>` 的 `tfl-harness` MCP Server 配置（透传 `PATH` 保障 Docker 可用）。
2. `<study>/.workbuddy/skills/tfl-workflow` 与 `<study>/.agents/skills/tfl-workflow` 符号链接到统一 `skills/tfl-workflow/`。
3. 加 `--install-global` 时，额外将多研究模式的 `tfl-harness` 合并写入 `~/.workbuddy/mcp.json` 并软链 `~/.workbuddy/skills/tfl-workflow`，方便 WorkBuddy 桌面端跨研究直接使用。
