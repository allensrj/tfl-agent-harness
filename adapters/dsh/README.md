# DeepSeek Harness (`dsh`) Adapter

本适配器同时支持 **DeepSeek Harness Desktop（桌面端 App）** 与 **CLI `dsh --profile web`**，将统一 `tfl-agent-harness` 锁定绑定到指定研究目录。

## 统一启动方式

```bash
# 1. DSH Desktop（默认：同步受管 mcp-manager 块到 ~/.dsh/profiles/desktop/cordis.patch.yml 并锁定当前研究）
./start.sh dsh /path/to/your-study --prepare-only
./start.sh dsh /path/to/your-study

# 2. DSH CLI Web（完全通过 --patch 挂载，可加 --no-sync-desktop 不触碰全局 desktop profile）
./start.sh dsh /path/to/your-study --dsh-profile web --no-sync-desktop
```

## 生成与隔离机制

1. **DSH Desktop 锁定绑定**：在 `~/.dsh/profiles/desktop/cordis.patch.yml` 末尾维护带标记的受管块（`- id: mcp-manager -> config.servers.tfl_harness`），严格锁定 `--study <当前研究目录>`，保留其余所有插件与 `!!js` 配置一字不动。**每次切换研究目录前，请重新运行 `./start.sh dsh <目标研究目录>`**；若忘记切换，Skill 会核对 `project_root` 与当前目录并立即停手报错，防止串项目。
2. **CLI Patch 文件**：同步生成 `<study>/.dsh/tfl-harness.patch.yml`（`@deepseek-ai/dsh-mcp-client`、`toolCallTimeoutMs: 660000`）。
3. **本地自包含 Skill 副本**：将 `SKILL.md` 与 `check_permissions.py` 直接复制到 `<study>/.dsh/skills/tfl-workflow/` 与 `<study>/.agents/skills/tfl-workflow/`（不留指向研究目录外部的符号链接）。
4. `<study>/AGENTS.md`（若不存在则从模板生成，内置零越界铁律）。
