# TFL Agent Harness

**一套统一临床领域 Core，全栈完整级支持 12 款主流 Coding Agent 宿主**（Pi、Codex Desktop/CLI、DeepSeek Harness (`dsh`)、OpenCode、Claude Code、Kimi Code、Antigravity、WorkBuddy、CodeBuddy、Cursor、VS Code Copilot、Gemini CLI，及通用 MCP 宿主）。

由**当前 Coding Agent 宿主**负责临床理解、歧义澄清、标注起草、R 或 SAS 编程、自审与失败修复；由本仓库的 **Python 领域引擎（`harness/`）** 提供确定性材料解析、CDISC ARS v1.0 元数据与批注式表壳审阅页、Docker 沙箱执行、PDF/XPT 自动验收与 SQLite 持久化状态。

```text
任意 Coding Agent（Pi / Codex / Claude Code / Antigravity / Kimi / Cursor / DeepSeek）
  │  统一 Skill: skills/tfl-workflow/SKILL.md
  │  统一协议:  进程内 MCP Server (harness.mcp_server) / JSON CLI (harness.cli)
  ▼
Unified TFL Core (harness/)
  ├── 输入与快照:    ADaM + Define-XML 2.0/2.1 + Tracker + Shell DOCX/PNG + 逐表指纹增量保留
  ├── 临床标注治理:  稳定 row_id + update_rows 乐观锁 + 治疗变量候选/校验 + 场景化视图 (annotation/repair)
  ├── 人工审批与ARS: CDISC ARS v1.0 投影 + 批注式表壳本机审阅页 + 离线 HTML 归档 + ARS JSON 导出
  └── 执行与验收:    R / OpenSAS Docker 隔离沙箱 + 静态检查 + 版式/统计关系/独立数值验收 + PDF 合并
```

---

## 版本记录（Version History）

### `v1.0`（2026-12-06）— 统一多 Agent Core（演进自 `pi-tfl-agent-harness v1.1` 并融合 Codex Desktop 临床亮点）

- **多 Agent 统一启动与协议层**：
  - **统一启动入口（`./start.sh <agent> <study_dir>` / `tfl-start`）**：一套一致命令通吃 **Pi**、**Codex Desktop/CLI**、**DeepSeek Harness (`dsh`)**、**WorkBuddy**，以及 Claude Code / Antigravity / Cursor / Kimi。
  - **进程内零依赖标准 MCP Server**（`harness/mcp_server.py` / `tfl-mcp`）：直接内存调用 `harness.service.dispatch`（消除每次工具调用的 Python 子进程冷启动）；全部 15 个工具声明标准 MCP `ToolAnnotations`（`readOnlyHint` / `destructiveHint: false` / `openWorldHint: false`）；同时支持 `--study <dir>`（单研究锁定模式）与多研究动态模式；原生返回 MCP `ImageContent` 表壳 PNG；内置托管本机审阅页生命周期；支持 `tfl_submit_batch`（上限 100 表）与 `tfl_ars` 导出。
  - **统一通用工作流 Skill**（`skills/tfl-workflow/SKILL.md` + `check_permissions.py`）：一套宿主无关临床 SOP，所有 Agent 共用。
  - **薄宿主适配器（`adapters/`）**：
    - `adapters/codex/`：`[permissions.tfl-study.filesystem]`（`:root="read"`，仅 `work/{R,SAS}` 可写）+ `default_tools_approval_mode = "approve"`（免去形式化 MCP 弹窗）+ 锁定 `--study` MCP。
    - `adapters/dsh/`：生成 Cordis `--patch` YAML（`@deepseek-ai/dsh-mcp-client`、`toolCallTimeoutMs: 660000`）+ `.dsh/skills/tfl-workflow` 软链。
    - `adapters/workbuddy/`：默认向 `~/.workbuddy/mcp.json` 写入 `${CODEBUDDY_PROJECT_DIR}` 稳定模板（适配 WorkBuddy 5.13+ strict MCP 与 `McpTrustStore` 一次审批长期复用，兼容 5.11.x，支持 `--no-sync-workbuddy-mcp` 与 `--unregister-workbuddy-mcp`），并生成项目级配置与硬护栏。
    - `adapters/pi/` + 根目录 `.pi/`：保留 Pi 1.4+ 原生扩展、`tool_call` 拦截与子 Agent 并行起草能力，并统一由 `./start.sh pi <研究目录>` 启动。
- **融合 Codex Desktop 四项核心临床与治理增强**：
  1. **逐行 `row_id` 与增量行草稿（`harness/row_definitions.py`）**：冻结 Shell 每个非空正文行生成稳定 `row_id`（`row_<index>`）；支持 `tfl_task(action="update_rows")` 凭乐观锁 `row_draft_token` 分批填写长表（过期报 `ROW_DRAFT_CHANGED`）；保存标注时可传 `row_draft_token` 自动按 Shell 顺序合并并做全行覆盖校验（`SHELL_ROW_COVERAGE`）。也可不传令牌，直接提交完整 `row_definitions`。两种来源同时给出会报 `ROW_DRAFT_CONFLICT` 并保留草稿。
  2. **多候选治疗变量发现与校验（`harness/treatment.py`）**：自动汇总跨数据集治疗变量候选（planned/actual、period、Define 派生与观察取值），在 ITT/随机表自动识别 `equivalent_planned_groups`；支持可选结构化 `analysis.treatment.selection`（`basis`、`period`、`display_labels`、`evidence`、`change_reason`）与严格校验（`TREATMENT_SELECTION_INVALID`），向后兼容既有无 `selection` 标注。
  3. **场景化任务包投影（`harness/work_context.py`）**：新增 `detail="annotation"`（含 `body_rows`、`treatment_context`、`row_draft` 与按需 `variables=[...]` Define-XML 展开）与 `detail="repair"`（按 `language="r"|"sas"` 聚焦失败阶段、诊断、草稿路径与语言契约），并保留 `summary` / `full`。
  4. **预处理依赖拆分与补充证据保活**：`preprocess` 明确分离文件级 `changed_inputs` 与逐表组件级 `changed_dependencies`；已批准标注仅追加 `sources` 证据时记入 `supplemental_evidence` 事件并**保留原批准哈希与尝试预算**；`tfl_confirm_shell_annotation` 新增 `mode="approved"` 直接返回离线审批 HTML 存档；保留 `scripts/extend_attempts.py` 单表追加额度（上限 20）。
- **继承自 `pi-tfl-agent-harness v1.1` 的全部已验证能力**：
  - CDISC ARS v1.0 投影（`harness/ars_view.py`）与批注式表壳（Annotated Shell）审阅页（`harness/review_page.py`），支持研究级/单表 ARS JSON 导出；
  - Define-XML 2.0/2.1（含 `ValueListDef`、`WhereClauseDef`、`CodeListItem/Decode`）、通用编码冲突检测、`BASETYPE`/`SEVERITY`/Tracker 脚注预警、表头 `(N=...)` 默认 `check_subject_counts`；
  - R（`tfl-r-sandbox`，含 `report_spec` 统一确定性渲染）与 SAS（`tfl-sas-sandbox:0.9.1` + 分节合并）全链验收；SQLite WAL + 读写锁分离 + `rpc-stream`。

---

## 环境准备（只需执行一次）

前置依赖：Python 3.11+、`uv`、Docker Desktop / Engine（执行 R/SAS 时）。

```bash
# 1. 安装 Python 依赖（离线可用）
./scripts/setup.sh

# 2. 构建（或复用已有）Docker 执行沙箱
docker build -t tfl-r-sandbox sandbox/
docker build -t tfl-sas-sandbox:0.9.1 sandbox/sas/   # 需要 SAS 时
```

---

## 各 Coding Agent 统一启动方式

所有 Agent 使用**完全一致的启动命令** `./start.sh <agent> <研究目录> [选项]`，共提供 12 款目标宿主适配和 Generic MCP 接入。不同宿主的工具护栏及隔离范围见下表：

| Coding Agent | 统一启动命令 | MCP 配置与超时 | 原生硬护栏与隔离机制 |
|---|---|---|---|
| **Pi 1.4+** | `./start.sh pi <研究目录> [-- --resume]` | 原生扩展 RPC（660s） | 原生 `tool_call` Hook 拦截 + 后端 SHA-256 冻结 |
| **Codex Desktop / CLI** | `./start.sh codex <研究目录> [--prepare-only]` | `.codex/config.toml`（14400s + 免审批） | Seatbelt `[permissions.tfl-study.filesystem]`（`:root="read"`，禁 `data/`、`.tfl/`、父目录，仅 `work/{R,SAS}` 可写） |
| **DeepSeek Harness (`dsh`)** | `./start.sh dsh <研究目录> [--dsh-profile web] [--prepare-only]` | `.dsh/tfl-harness.patch.yml` + 桌面端受管 `cordis.patch.yml`（660s） | 锁定 `--study` MCP + 本地受管 `.dsh/skills` + 后端 SHA-256 冻结 |
| **OpenCode** | `./start.sh opencode <研究目录> [--prepare-only]` | `opencode.json`（`mcp.servers.tfl_harness`，`timeout: 660000`） | 锁定 `--study` MCP + 本地受管 `.opencode/skills` + `AGENTS.md` |
| **Claude Code** | `./start.sh claude-code <研究目录> [--install-global] [--prepare-only]` | `.mcp.json` + `.claude/settings.local.json` + `MCP_TOOL_TIMEOUT=660000` | `.claude/settings.json` `PreToolUse` 硬护栏（`harness/host_guard.py`）+ `permissions.allow/deny` + `CLAUDE.md` + `.claude/skills` |
| **Kimi Code** | `./start.sh kimi <研究目录> [--no-sync-kimi-config] [--install-global] [--prepare-only]` | `.kimi/mcp.json` + `~/.kimi/config.toml` `tool_call_timeout_ms=660000` | `~/.kimi/config.toml` 受管 `[[hooks]] PreToolUse`（`--auto-study` 仅在 TFL 研究目录生效）+ `.kimi/skills` + `AGENTS.md` |
| **Antigravity (`agy`)** | `./start.sh antigravity <研究目录> [--install-global] [--prepare-only]` | 原生插件 `.agents/plugins/tfl-agent-harness/mcp_config.json`（通过 `agy plugin validate --strict`） | 插件根 `hooks.json` `PreToolUse` 硬护栏（protojson `decision: deny`）+ `rules/AGENTS.md` + 插件内置 Skill |
| **WorkBuddy** | `./start.sh workbuddy <研究目录> [--no-sync-workbuddy-mcp] [--install-global] [--prepare-only]` | 自动同步 `~/.workbuddy/mcp.json`（`${CODEBUDDY_PROJECT_DIR}` 稳定模板、`type: stdio`、`timeout: 660000`）+ `.workbuddy/mcp.json` + `.mcp.json` | `.workbuddy/settings*.json` 与内置引擎 `.codebuddy/settings*.json` `PreToolUse` 硬护栏 + `CODEBUDDY.md` + `.workbuddy/skills` + 独立脱离审阅服务 |
| **CodeBuddy** | `./start.sh codebuddy <研究目录> [--install-global] [--prepare-only]` | `.codebuddy/mcp.json` + `.mcp.json` + `MCP_TOOL_TIMEOUT=660000` | `.codebuddy/settings*.json` `PreToolUse` 硬护栏 + `permissions.allow/deny` + `CODEBUDDY.md` + `.codebuddy/skills` |
| **Cursor** | `./start.sh cursor <研究目录> [--install-global] [--prepare-only]` | `.cursor/mcp.json` | `.cursor/hooks.json`（`beforeShellExecution` / `beforeReadFile` / `preToolUse`，`failClosed: true`）+ `.cursor/rules/tfl-study.mdc` + `.cursor/skills` |
| **VS Code Copilot** | `./start.sh vscode-copilot <研究目录> [--install-global] [--prepare-only]` | `.vscode/mcp.json`（顶层 `"servers"` + `"type": "stdio"`） | `.github/hooks/tfl-study-guard.json` `preToolUse` 硬护栏 + `.github/copilot-instructions.md` + `.github/skills` |
| **Gemini CLI** | `./start.sh gemini-cli <研究目录> [--install-global] [--prepare-only]` | `.gemini/settings.json`（`timeout: 660000` + `trust: true`） | `.gemini/settings.json` `hooks.BeforeTool` 硬护栏（ms 超时）+ `GEMINI.md` + `.gemini/skills` |
| **Generic MCP** | `./start.sh generic <研究目录> [--prepare-only]` | `.mcp.json` | 锁定 `--study` MCP + `.agents/skills` + `AGENTS.md` |

详细说明见：
- [Pi Adapter 说明](adapters/pi/README.md)
- [Codex Adapter 说明](adapters/codex/README.md)
- [DeepSeek Harness (`dsh`) Adapter 说明](adapters/dsh/README.md)
- [WorkBuddy & CodeBuddy Adapter 说明](adapters/workbuddy/README.md)
- [通用多宿主 MCP 与硬护栏说明](adapters/universal-mcp/README.md)

---

## 仓库目录结构

| 路径 | 用途 |
|---|---|
| `harness/` | **统一核心领域引擎**（`service.py`, `materials.py`, `row_definitions.py`, `treatment.py`, `work_context.py`, `ars_view.py`, `review.py`, `review_page.py`, `runner.py`, `sas_workflow.py`, `mcp_server.py`, `launcher.py`, `host_guard.py`, `cli.py`, `reused/`） |
| `skills/tfl-workflow/` | **统一通用工作流 Skill**（`SKILL.md`、`check_permissions.py`） |
| `adapters/codex/` | Codex Desktop / CLI 准备脚本、启动器与研究说明模板 |
| `adapters/universal-mcp/` | Claude Code / Antigravity / Kimi / WorkBuddy / CodeBuddy / Cursor / VS Code Copilot / Gemini CLI / OpenCode 配置生成器与指引 |
| `adapters/pi/` & `.pi/` | Pi 1.4+ 原生扩展、子 Agent 并行草稿与 `start-pi.sh` |
| `R/` & `sandbox/` | R I/O helper 与 R / OpenSAS Docker 沙箱构建文件 |
| `references/` | R 与 SAS（OpenSAS 0.9.1）编程规范与分表模板索引 |
| `scripts/` | `setup.sh`、`create_demo.py`、`extend_attempts.py`、`smoke_test.py`、`smoke_sas.py` |
| `examples/demo1/` | CDISC Pilot 样例研究 |
| `tests/` | Python Core/MCP/Codex 测试集与 Node Pi 扩展冒烟测试 |

---

## 统一 MCP 工具集

下表列出默认 MCP 服务的工具。起草模式 `--draft-only` 仅开放只读查询。Pi 原生扩展另有 `tfl_draft_mode` 和 `tfl_draft_batch`，当前未注册 `tfl_ars`。

| 工具 | 核心职责 |
|---|---|
| `tfl_project` | 研究路径与配额（`status` / `init` / `configure` / `doctor`） |
| `tfl_status` | 研究级进度或单表 Attempt 历史与分节诊断 |
| `tfl_preprocess` | 冻结四类原件、生成任务与 Shell JSON/PNG、增量保留未变表 |
| `tfl_task` | `list` / `get`（`annotation`\|`repair`\|`summary`\|`full` + `variables` + Shell PNG）/ `update_rows` / `save_shell_annotation` |
| `tfl_confirm_shell_annotation` | `mode="review"` 启动本机 CDISC ARS 批注式审阅页；`mode="approved"` 查询离线批准归档 |
| `tfl_ars` | 导出研究级或单表标准 CDISC ARS v1.0 JSON |
| `tfl_reference` | R / OpenSAS 编程参考与按表匹配模板 |
| `tfl_submit_r` | R 静态检查 + Docker 执行 + PDF/XPT 验收（支持可选 `report_spec`） |
| `tfl_submit_sas` | OpenSAS 执行 + 分节合并渲染 + PDF/XPT 验收 |
| `tfl_submit_batch` | 同语言批量串行提交（1–100 张表） |
| `tfl_revalidate` | 用最近通过的程序重新在沙箱复验（支持独立数值验收清单） |
| `tfl_compare` | 只读核对分节顺序、方法、参数、标题、实际展示表头与 XPT 数据行 |
| `tfl_compare_pdf` | 用展示 XPT、报告配置及 Shell 重排差异页，输出单表 PDF、目录汇总稿及清单到 `output/pdf_compare/` |
| `tfl_merge_pdf` | 按 Tracker 顺序合并审阅稿（自动生成首页可点击 TOC 与完整 PDF 书签），报告覆盖范围、排除项与待复核项 |
| `tfl_finalize` | 按目标范围自动合并、核对哈希与收录版本、双语对账，返回缺表原因和下一步 |

## 输入质量、变量依赖与历史版本

升级后对已有研究运行一次 `tfl_preprocess`。新版解析器会建立新快照。四类输入原件由研究方维护，文件变更时仍需确认 `accepted_input_revision`。

- `input_quality.html` 和 `input_quality.json` 保存在当前快照内。预处理结果的 `input_quality.html` 和 `input_quality.report` 给出两个文件的路径。`tfl_status` 返回汇总，标注视图按表返回相关问题。
- 检查包括缺失数据集与变量、变量类型、空数据集、主键缺失与重复、受控编码和展示标签混用、大小写和空格差异、未登记表壳。主键取 Define 的 KeySequence，未指定时仅对 ADSL 使用 USUBJID。报告只列问题和字段，不输出异常原值或重复记录。
- 质量提示供研究方核对。标注及 R/SAS 静态检查会拦截能明确识别的编码与标签混用。遇到大小写、空格差异须核实临床意义后再处理。不能合并的编码需先澄清或修订输入。

在标注的 `analysis` 中可以声明本表全部数据依赖，例如 `"input_variables":{"ADSL":["USUBJID","SAFFL","TRT01A","AGE"]}`。包括连接、分组、排序、筛选、统计、派生和 QC 用到的输入列。保存时检查实际变量名和标注中出现的变量。它不能证明动态代码的全部依赖，无法列全时请省略该字段。

预处理通过本地分块比较，返回 `changed_variables`，只列变化列名。`null` 表示无法安全逐列比较。仅当表的其他依赖和数据结构不变、审批已明确声明依赖、变化未触及这些变量时，才保留标注审批。原执行结果仍失效，需按 `retained_approvals_requiring_rerun` 重新提交并收尾。其他受影响表重新标注和审批。

### 快照保留与清理

新快照对上一版中内容一致、哈希核验成功的只读副本使用研究内硬链接，文件系统不支持时回退为独立复制。不会与原始输入建立硬链接。`shared_input_bytes` 为本次共享的逻辑字节数。共享副本使用相同文件内容，请勿修改权限或手工编辑。删除单个快照不会释放仍被其他版本引用的数据块。

默认不清理。以下命令仅供研究方在研究目录外的 Harness 安装目录运行。第一条仅预览。核对 `remove` 列表、归档义务与备份后，第二条使用本次预览返回的 token 永久删除列出的快照。

```bash
.venv/bin/python scripts/manage_snapshots.py /path/to/study --keep 3
.venv/bin/python scripts/manage_snapshots.py /path/to/study --keep 3 --apply <预览返回的token>
```

清理会保护当前快照、最近指定数量的快照、活动任务和上一版标注引用的快照，以及记录在当前审批事件中的快照。历史审批事件可能缺少快照引用。其他历史运行、归档仍保留，但清理其输入后可能无法复现。计划变更或执行未结束时拒绝删除。

### 通用 MCP 宿主的本机隔离

`--isolate-host` 适用于已初始化的研究和可直接启动的前台 MCP CLI。macOS 使用 sandbox-exec，Linux 需要可用的 bubblewrap。指定该选项后若无法隔离，启动会失败。示例中 `--` 后是完整的宿主命令。

```bash
./start.sh opencode /path/to/study --isolate-host -- opencode
./start.sh generic /path/to/study --isolate-host -- my-agent
```

宿主须加载生成的 stdio 配置并继承启动环境。启动器限制该进程及子进程访问默认和自定义 Data 目录、内部状态，保护已有研究输入和项目配置。隔离外的本机 MCP 服务只接受固定研究的工具请求，隔离期间不能重新配置项目。文件方式提交程序仅接受对应 `work/R/` 或 `work/SAS/` 下的独立草稿。

`--prepare-only` 只生成配置。Generic、DSH 和 OpenCode 的准备结果还提供 `guard_command`，可由支持命令钩子的宿主接入，拒绝时返回退出码 2。Pi 使用原生扩展。独立启动的桌面应用、已运行的远程服务及其他进程不会继承 CLI 隔离。真实研究请核实宿主权限和索引范围，MCP 绑定本身不限制宿主自己的文件工具。

## 在浏览器提交 Shell 标注审阅结果

在本机审阅页逐表选择「批准此表」或「退回给 Agent 修改」。也可以点「一键批准」，批量选中本页尚未选择的待审表，保留已选退回的表。退回时需填写意见。

点击「最终提交」并确认前，可以改选、撤销选择、清空选择或继续编辑。选择和编辑仅保留在当前页面，刷新或关闭会丢失。提交只处理已选择的表，按最新内容整批校验并保存。未选择的表仍然待审。提交成功后无法在该页撤销，回到 Agent 输入「继续」。

## 自动收尾和验收覆盖（验收器 2.9）

调用 `tfl_finalize(target_languages=["r","sas"], compare_pdf=true)` 生成目标范围的审阅稿和对比稿。省略 `tfl_ids` 覆盖当前 Tracker 全部任务，限定范围时传非空 ID 数组。单语言传 `target_languages=["r"]` 或 `["sas"]`。默认双语只做结构化对账，用户要求可视化对比时才设 `compare_pdf=true`。合并和对比稿使用原有发布位置，会替换相应批次。该操作不提交代码、不审批、不复验、不扩额。

- 在配置的 PDF 根目录生成 `tfl_finalization.json` 本次快照，记录每个有效版本、审阅风险、合并哈希、缺项及下一步。重新提交或审批后再次收尾。以快照列出的路径为准，某语言没有可收录任务时不会引用旧稿。
- 先看 `resume_count` 和按语言列出的 `resume`，按 `pending[].next_action` 续做，最后按原范围再次收尾。审批、规则冲突、环境问题和额度耗尽单独报告。当前版本复验已失败时转修复，避免重复复验旧稿。
- `INCOMPLETE` 表示还有目标缺失。按 `pending` 的语言及原因逐项处理，额度耗尽项停下报告。所有目标已收录但有双语差异、无法对账、运行或统计告警、待处理占位符，或使用较早的通过版本时返回 `REVIEW_REQUIRED`。其余返回 `DRAFT_COMPLETE`，仅表示审阅稿已收齐。
- `checks` 分开列执行、产物、统计关系、独立期望值、获批规则状态及已核验数量。`not_checked` 表示缺乏已执行的检查证据。部分单元格通过不能外推至全表。双语匹配也不证明统计正确。
- Listing 行头严格区分大小写和前导零，明确的独有键会阻止匹配。`alignment` 按明确的受试者标识、可识别的事件序号辅助定位差异。重复键和无键行不参加辅助对齐。双方都有 `report_spec` 时也会核对脚注。直接绘制的 R PDF 沿用标注脚注作为参考，未做双语脚注实值对账。
- `tfl_status` 的 `budget_used` 汇总当前有效任务的扣费次数。每项 `budget` 同时列出当前核准上限、同输入累计扣费和本版本扣费。相同输入或依赖指纹下重新审批不恢复已消耗额度，人工扩额仍受原批准版本约束。已移除后重新加入的任务按新生命周期统计。旧验收版本须先用 `tfl_revalidate` 免费复验。

## 增强核验契约

- 人数、分母、互斥汇总、连续统计量顺序及 SD 使用同一套 R/SAS 校验。仅基于缩进识别的父行有数但子行全零、访视编号范围缺项、Listing 非必需列全空、疑似重复事件或日期参考日差异只提示复核。
- 单标签表可在 `display.exhaustive_row_blocks` 列出 `required_row_blocks` 中互斥且穷尽的父行名。仅对这些父行强制直接子项计数合计相等。Listing 的 `display.required_listing_columns` 按从 1 开始的绝对列号声明不可整列缺失的字段，允许组首显示和续行留空。
- `analysis.qc_rules.categories` 可用 `label_variables` 追加同一来源的字段，按 `separator` 拼接复合标签，默认分隔符为 ` / `。只有能还原展示标签的字段才适用。
- `analysis.qc_rules.records` 对已筛选人群核对记录内容及每种组合出现次数。示例 `{"cohort":"eligible","variables":["SUBJID","SEQ","RESULT"],"columns":[1,3,4],"carry":[1],"detail_column":3}`。展示列从 1 开始，含标签列。`carry` 声明组首后沿用的列。`detail_column` 为空的行只更新组首信息。`distinct=true` 时先按声明的源字段组合去重，仍会发现展示端多余重复。仅用于能直接对应的字段，源数据日期数值与展示日期字符串不能直接相比。报告仅含差异数量，不返回原始键或投影。
- SAS 的 `contract.xport_inputs` 提供当前任务逐文件 LIBNAME 和成员名。OpenSAS 0.9.1 使用临时 `.xpt` 文件名挂载 `.xport`，请按契约编程。`.sas7bdat` 输入需选用 R 或由研究方提供 XPT。`SAS_UNINITIALIZED` 提供变量名。仅能证明该变量只控制不保留且未被读取的单个赋值时降为警告，复杂语法和未知影响仍阻断。
- 事件序号支持 AE No. 等明确表头。仅辅助对齐会归一纯数字序号的前导零，碰撞键排除。Listing 日期列整体错位、带编号的可评价人数汇总矛盾会阻断，部分日期、研究日缺项、可疑访视范围进入复核。
- 批量返回 `issues` 前四项及 `additional_issues` 后续最多 16 项，保留行列、正确值、错误代码与修复建议。SAS 明确的数据错误会阻断，隐式类型转换等风险进入 `run.diagnostics`。退出码 137 的 `oom_killed` 为 null 时缺少容器证据。

## 统计验收与迁移

- 用 `tfl_status(target_languages=["r","sas"])` 明确双语言目标。`tfl_task` 的 list 和 get 也支持同一参数。未指定时按本版已尝试的语言汇总，尚未尝试时默认 R。检查 `coverage`、`complete`、每表的 `languages` 和 `requires_revalidation`。旧版验收记录仍保留。验收版本或独立清单有变化时，对受影响的已通过表按语言调用 `tfl_revalidate`，不扣执行额度。未通过的表仍走提交路径。
- 单表提交支持 `preflight_only=true`，只做静态检查。单纯报告配置静态错误不扣执行额度。使用统一渲染器时，若程序、输入、审批、执行环境和框架实现均未变化，可复用经哈希核验的执行结果，只重做渲染和验收。主动复验总会重新执行程序。
- `tfl_compare(tfl_ids=[...])` 对最近通过的版本进行只读对账。查看 `attempts`、`counts` 和 `examples`。末位差异也算差异。默认合并可生成单语言审阅稿，`require_match=true` 要求所选表双语言均已通过当前验收、文件有效且对账一致。选取部分任务会增加缺表封面。核对合并清单的 `coverage`、`excluded`、`comparison` 和 `review_pending`。双语言一致不证明统计规则正确。
- MCP 服务以 `--host opencode` 启动时读取 `OPENCODE_SESSION_ID`。宿主也可显式提供 `TFL_HOST_SESSION_ID`、`TFL_PARENT_SESSION_ID`、`TFL_AGENT_ID` 和 `TFL_MODEL`。缺失的会话标识留空。可用 `--draft-only` 限制起草进程的 MCP 工具权限。批次有独立的 `batch_id`，取消通知在当前表处理完成后阻止后续提交。

### 对账与发布

- 先查看 `tfl_status` 中的 `requires_revalidation`，对旧版通过的记录按表和语言调用 `tfl_revalidate` 复验。旧规则与当前人群冲突时须修订标注并重新审批。
- `tfl_compare` 和 `tfl_compare_pdf` 共用同一份差异判定。清单列出两侧分节顺序、采用的尝试、最近状态和差异样例中的原始行号。仅末位差异也返回 `different`，另设 `last_digit_only=true`。版本或独立清单失效、复验失败的表标记为 `revalidation_required`，不生成该表的可视化稿。
- 可视化稿按两侧展示 XPT、报告配置和 Shell 重新排版，不检查原 PDF 的分页、裁切、像素或文字位置。直接 R 报告的表头人数来自原 PDF 提取结果，其他标题和表头使用获批配置与 Shell。发布以最近一次选择为准，重跑子集或没有共有表时会撤下旧批次。提交新通过版本或替换标注也会让关联批次失效。
- 获批标题明确指定 OC 或 LOCF 时，主报告必须提供匹配的 `report_spec.analysis_method`。可在标注的 `display.analysis_method` 和 `display.parameter` 固定标识。Tracker 或独立清单明确要求双方法时，按分节声明对应方法。方法和参数标识一致仍需验证实际算法。

### 标注中的可选统计约束

- 多列行标签表按 `body_rows[].raw_row_labels` 保留各列原文、缩进和空白。`row_label` 是本行非空标签的组合，用于标注。PDF 和 XPT 应按 Shell 分列展示，分组续行保留空白。
- `display.required_row_labels` 和 `display.required_row_blocks` 支持组合标签。例如 `{"体温 / Baseline":["n","Mean (SD)"]}` 只约束体温的基线统计行。续行可沿用左侧父标签，切换父组时下级标签随之重置。
- `display.required_row_labels` 按平铺顺序或缩进层级检查。层级列表中出现的子行在各父块内分别核对顺序。另用 `display.required_row_blocks` 指定每个父行必须出现的有序直接子行，例如 `{"脉搏":["Baseline","Day 3"],"体温":["Baseline"]}`。只适用于部分参数的访视仅在对应父块中声明。
- `display.check_subject_counts=true` 核对有明确表头人数的受试者计数，包括独立 n 行，且人数加事件数格式须满足事件数不小于人数。只有全表人数百分比均以表头 N 为分母时，才设 `display.percentage_denominator="header_n"`。混用可评价人群等分母时，用下方单格规则指定。
- `paired_count_checks` 记录 Change 的基线配对核验数及未核验原因。若必须从展示行找到基线，设 `display.paired_count_source="displayed"`。获批配对来源在表外时可设为 `"external"`，基线项会标记为未核验，仍检查已显示的观察人数上限。

### 统计验收与问题定位

验收器 2.9 对 R 直接绘制的 PDF 和两种语言的统一渲染路径执行相同的展示数据检查。旧版本通过的项目需复验。复验沿用原程序的模型署名，执行复验的宿主另行记录。

- 受试者比率的分母不得大于该组表头 N。仅对明确要求最高严重程度、且连续子行表示互斥等级的表检查子行人数之和是否超过父行。
- 按访视核对 Observed、Change 和 Percent Change。若编程说明明确逐参数指定 d，且参数能与冻结目录唯一对应，按统一舍入规则核对展示精度。
- SAS 预检报告静态 BY 键错误。动态宏无法解析时跳过该项。疑似重复的非零比率、局部全零的 Shift 表、额外访视和有风险的格式覆盖会产生复核提示。合并清单在 `review_pending.statistical_warnings` 列出相关任务，详情见各条目的 `statistical_warnings`。
- MCP 批量提交先列错误，`issues` 最多返回四条，再返回至多 16 条 `additional_issues`，总数见 `issue_count`。完整反馈仍可按任务和语言读取。

### 字符型筛选与展示

遵守 `character_filter_rule`。先核对 Define、变量取值目录和编程说明，分开记录筛选编码与 Shell 展示标签。对忽略大小写的分类，只在比较时去首尾空格并统一两侧大小写。例如显示 `Completed`，SAS 用 `upcase(strip(DCSREAS)) = 'COMPLETED'`，R 用 `toupper(trimws(as.character(DCSREAS))) %in% "COMPLETED"`。标识符、连接键和区分大小写的编码保持原样。整行全零时核查条件、缺失和分母，不能凭双语一致认定正确。

验收器 2.9 在 R、SAS 提交和复验时检查可静态识别的字面量比较（含相等、不等和集合成员判断）。完整取值目录能证明大小写或首尾空格不符时阻断。若同时存在多种写法且只命中部分写法，预检和收尾都会提示复核。R 支持相邻语句对同一字段先执行 `DCSREAS <- toupper(trimws(DCSREAS))` 再比较。字符型 `*REAS`、`EOSSTT`、`EOTSTT` 缺少完整目录时，对含字母的字面量要求显式规范化，不读取或公开额外原因值。宏展开、间接引用、动态取值等可能超出预检范围。可用 `preflight_only=true` 先检查。

独立计数的字符筛选会去除两侧首尾空格，默认区分大小写。动态分类保留大小写。需要忽略大小写时，在送审前为指定队列声明 `"filters":{"DCSREAS":["COMPLETED"]},"case_insensitive_filters":["DCSREAS"]`，并在 `analysis.methods` 写明口径。仅所列字符字段在复算时额外转大写，审阅页会标明。更改既有规则须重新审批。

### 让核心独立复算获批计数

在送审前可把以下对象放入 `analysis.qc_rules`。示例中的变量、取值、行号与列号需按本表材料确定。规则随标注一起审批并参与哈希。补充或改变规则须重新送审。旧审批不会自动增加规则。

```json
{
  "cohorts": {
    "active": {
      "dataset": "ADSL",
      "filters": {"SAFFL": ["Y"]},
      "treatment_variables": ["TRT01A", "TRT02A"],
      "treatment_values": ["Low", "High"]
    },
    "event": {
      "dataset": "ADAE",
      "within": "active",
      "filters": {"TRTEMFL": ["Y"]}
    }
  },
  "cells": [
    {"column": 3, "format": "header_n", "denominator_ref": "active"},
    {"column": 3, "row_id": "row_2", "format": "n_pct_events",
     "numerator": "event", "denominator_ref": "active"}
  ]
}
```

动态分类可以单独使用或与 `cells` 一起配置。例如在上述对象中加入 `"categories": [{"cohort":"event","variable":"AEDECOD","stub":1,"column":3,"min_percent":5,"denominator_ref":"active"}]`，可核验每个未舍入发生率达到 5% 的非空类别，以及相应展示人数。

`stub` 从 1 起算，指向显示原分类名称的标签列。省略 `min_percent` 和 `denominator_ref` 时检查全部非空类别。若同一类别可出现在多个父组下，应省略 `column`，只核对名称覆盖。指定 `column` 要求每个类别能唯一定位，核对该人群内每类去重人数。其他标题行和额外类别不参与核验。该规则适用于直接显示原始分类名称的表，不适用于自定义映射、合并分类或仅展示排名前几项的表。

- 每个队列的 `population_scope` 默认 `table`，须在同一数据集按表级人群变量和相同取值筛选，或用 `within` 继承。额外限制表级标志取值时用 `subset`，有意独立定义人群时用 `independent`。同一数据集的治疗分组应含获批治疗变量，另有分组依据时须显式声明 `treatment_scope="independent"`。审阅页修改人群、治疗变量或受试者键时，请退回更新核验规则，再送审。
- `filters` 同一字段内取并集，不同字段之间取交集。`nonmissing` 列出必须非缺失的字段。多个治疗变量中任一个命中允许的治疗值即入组。`within` 用 `analysis.subject_key` 限定人群，可跨已声明数据集。各人群分别计算去重人数与命中记录数。事件数等于命中记录数，要求每条命中记录代表一个事件。
- `section` 默认 `primary`。`column` 从 1 开始，只计展示数据列，排除行标签和辅助列。正文引用冻结的 `row_id`。同名行展开后可附 `preceding_labels` 指定紧邻的前置行标签序列，固定行优先按冻结出现顺序定位，并验证前置标签。路径不唯一或多条规则指向同一展示格会阻止发布。
- 单独展示事件数时用 `{"column":1,"row_id":"row_3","format":"event_count","numerator":"events"}`。默认每条符合条件的记录计一次事件。若人群 `events` 定义了 `"event_key":["SEQ"]`，按受试者键与 SEQ 的组合去重，`n_pct_events` 沿用相同定义。空事件键提示规则冲突，需按实际口径处理。仅凭事件数与人数相同不会拒绝。
- `header_n` 只引用分母。`blank` 检查指定单元格为空。`count_only` 只引用分子并校验去重人数。`n_pct` 与 `n_pct_events` 同时引用分子与分母，后者还校验事件数。百分比按精确分子、分母及统一舍入规则核对。禁止把主程序输出作为预期值。
- 核心在程序运行前从已校验的冻结副本独立复算，在发布前核对展示 XPT 和分母。只报告聚合结果。查看 `approved_rule_checks` 的状态和覆盖格数。未配置时为 `not_configured`。框架只覆盖明确声明的核验项，未对自然语言规则作自动推断。研究方提供的独立数值清单的核对格数和表头数见 `acceptance_coverage`，通过状态单独记录在 `statistical_acceptance` 中。

---

## 测试与验证

```bash
# 完整 Python 测试（Core + ARS + Row Drafts + Treatment + Work Context + MCP + Codex Adapter）
.venv/bin/python -m pytest -q

# Pi 1.4+ 适配器冒烟测试（需要本机已安装 pi）
node tests/pi-extension-smoke.mjs
node tests/pi-submit-batch-smoke.mjs
node tests/pi-draft-smoke.mjs
node tests/pi-remediations-smoke.mjs

# 合成研究经 MCP、R 和 OpenSAS 实测同错拦截、修复、对账与合并
TFL_TEST_DOCKER=1 .venv/bin/python -m pytest -q tests/test_qc_docker.py

# 真实 Docker 端到端冒烟（可选）
.venv/bin/python scripts/smoke_test.py /tmp/tfl-r-smoke
.venv/bin/python scripts/smoke_sas.py /tmp/tfl-sas-smoke
```

### R 与 SAS 程序及展示标准

R/SAS 程序首部使用任务契约 `program_header` 的英文 ASCII 注释，填入实际文件名、生成模型及 `(tfl-agent-harness)`、创建日期、表目的和人群。Implementation Notes 记录输入、筛选及连接键，治疗组、Overall 与分母来源，行变量及统计定义，以及舍入与 PDF/XPT 导出。宿主未提供模型名时填写当前模型名。

遵守两种语言契约中的 `rounding_rule`。原始精度 d 跨组及访视统一且最高为 3；Min/Max 用 d 位，Mean/SD/Median/四分位数用 d+1 位，CI 跟随估计值。百分比一般为一位，零例省略百分比、零分母用 (NE)、两端按准确人数显示 (<0.1)、(100) 或 (>99.9)。p 值用四位或 <0.0001，OR/HR 用两位。半数远离零，保留尾零并消除负零；Shell 仅规定单元格结构。
