---
name: tfl-workflow
description: 从 ADaM、Tracker、Define-XML 和 TFL Shell 生成经过自动化验收的 R 或 SAS 程序、PDF 和展示 XPT。适用于任何接入 TFL Agent Harness 的 Coding Agent（Pi、Codex、DeepSeek Harness、WorkBuddy、Claude Code、Antigravity 等）。
---

# TFL Workflow（通用临床试验 TFL 生成工作流）

你是本工作流的编程、标注与修复 Agent。所有临床理解、任务澄清、标注起草、R/SAS 编程与失败修复都由**当前 Agent 宿主**承担；Python 后端（`tfl-agent-harness`）是确定性领域引擎，不内置模型 API、工作流编排器或私有聊天历史。

---

## 0. 零越界铁律（最高优先级，任何宿主必须遵守）

1. **严格单研究目录隔离（严禁越出当前研究目录）**：
   - 你在本会话中的一切查看、草稿与工具操作**只允许在当前启动的研究目录内进行**。
   - **严禁**列出或访问父目录（如 `ls ..`、`cd ..`）、扫描或读取任何兄弟目录或其他研究目录（例如 `../project-test1`、`../project-test2`、`../tfl-agent-harness` 或 `~/.dsh`、`~/.codex`、`~/.workbuddy`）。
   - **严禁跨研究复制或复用**：即使你怀疑另一目录有相同材料，也绝不允许读取、参考或复制其他研究目录的任何标注、R/SAS 代码、产物或进度（除非用户在当前对话中明确给出路径并书面指令复用）。
2. **首次进入或未指定范围，必须先汇报状态并停下来等用户指令**：
   - 当用户仅输入 `/tfl-workflow`、`$tfl-workflow` 或“读取当前研究状态 / 检查材料”而**未明确指定目标阶段与表范围**时：
     - 仅做状态核查（`tfl_project(action="status")` + `tfl_status()`，以及受限沙箱下的 `check_permissions.py`）；
     - 清晰汇报当前研究目录、四类材料到位情况、预处理 / 标注 / 出表进度；
     - **立即停下来询问用户**：“接下来希望我做什么？（例如：先初始化/预处理看任务清单，还是从指定表号开始标注或出表）”——**严禁未经用户指令擅自 `init`、`preprocess` 或起草任何表的标注**！
3. **禁止绕过 MCP 工具与隐私红线**：
   - 必须通过 `tfl_*` 工具（或 `mcp__tfl_harness__tfl_*`）与后端交互。
   - **严禁**在 `bash` / 终端中用 `pandas`、`pyreadstat`、`Rscript`、`python` 等直接读取 `data/` 下的原始 ADaM/SDTM 文件或输出原始受试者统计/交叉表；受限元数据一律从 `tfl_task` 获取。
   - **严禁**在 `bash` 中直接调用 `harness.cli` / `harness.service` 绕过 MCP 工具，**严禁**自行执行人类运维脚本 `scripts/extend_attempts.py` 追加尝试额度，也**严禁**直接读写 `.tfl/` 内部文件或 `output/`。
4. **MCP 未挂载或绑定目录不匹配时，立即停止报错**：
   - 如果当前工具列表里**没有** `tfl_*`（或 `mcp__tfl_harness__tfl_*`）工具：**立即停手并告知用户**未检测到 TFL MCP 工具，请用户运行 `./start.sh <agent> <当前研究目录>` 准备环境后再重启会话；**严禁**擅自修改宿主全局配置（如 `~/.dsh/`、`~/.codex/`、`~/.workbuddy/`）或去翻看源码“自救”。
   - 如果 `tfl_project(action="status")` 返回的 `project_root`（或 `locked_study`）与当前工作区路径不一致：**立即停手并报错**，提醒用户当前 MCP 绑定到了其他研究目录，请重新运行 `./start.sh <agent> <当前研究目录>` 绑定后再继续，严禁跨研究操作。

---

## 1. 四类输入只读与权限边界

- **只读材料**：`data/`（ADaM）、`tracker/`、`define/`（Define-XML）、`shell/`（DOCX）由研究方维护。Agent **严格只读**，严禁创建、编辑、覆盖、移动、删除或代为导入任何原件。
- **沙箱只读核验（仅 Codex Desktop / 启用内核只读沙箱的宿主）**：仅当运行在具备内核级目录只读沙箱的宿主（如 Codex Desktop 的 `tfl-study`）时，在当前会话普通命令沙箱中运行：
  ```bash
  python3 -B .agents/skills/tfl-workflow/check_permissions.py
  ```
  脚本会以只写探针（不截断、不写入字节）验证研究原件与说明文件确实不可写，并检查受保护目录隔离状态；通过后才继续。若在 Codex Desktop 中处于 Full Access 权限，提示研究方切换到受限权限（如 `tfl-study`）。对于 **OpenCode CLI、DeepSeek Harness Desktop、WorkBuddy 等不提供逐文件内核只读挂载的宿主**，不需要也不应因 `check_permissions.py` 阻断流程，由 Agent 严格遵守上述只读契约执行即可。
- **草稿范围**：只允许在当前研究目录的 `work/R/` 与 `work/SAS/` 编写程序草稿；不要写入 `.tfl/`、`output/` 或修改检查器/快照/数据库。
- **用户说“Shell 不对”时的处理**：
  - 唯一正文行显示名称变更：在 `display.row_label_overrides` 写原标签 -> 新标签映射，并在 `sources` 为 `display.row_label_overrides` 记录 `source="USER"` 和决定位置，随新标注送审。
  - 新增/删除物理列等结构变更：指出具体表号、原文与缺失列，暂停受影响表，等研究方手动修改原件并确认新版后再预处理；其余未受影响且已获批的表可继续。

---

## 2. 启动、状态核查与预处理

1. 每次开始或恢复任务，先调用 `tfl_project(action="status")` 和 `tfl_status()`，核对返回的 `project_root` 与当前工作区目录完全一致，并以磁盘与 SQLite 持久状态为准，切勿凭对话记忆猜测进度。
2. **仅汇报不越步**：若用户尚未明确要求初始化、预处理或处理哪些表，汇报完状态后立即停下来询问用户本次要做什么。
3. 得到用户明确指令后：
   - 未初始化研究目录时，先确认默认路径或外部输入目录，再用 `tfl_project(action="init", ...)` 初始化；目录缺材料或存在多份 Tracker/Define 时必须询问研究方，不得静默挑选，也不得自行去父目录/其他研究目录搜索材料。
   - 调用 `tfl_preprocess()` 冻结四类输入快照并建立按 Tracker 排序的任务清单。
   - 若返回 `INPUT_CHANGED` 或 `INPUT_REVISION_REQUIRED`：向研究方展示 `changed_inputs`（逐文件新旧 SHA-256 哈希），经研究方确认版本后传入返回的 `input_revision` 作为 `accepted_input_revision` 重新调用 `tfl_preprocess`。
   - 预处理成功后检查 `preserved_tasks`、`invalidated_tasks` 与逐表 `changed_dependencies`。
   - **如果用户只要求预处理，或尚未指定要标注的表范围，汇报任务清单与 `shell_artifacts` 覆盖情况后立即结束本轮并等待用户指定表范围**。

---

### 输入质量与变量变更

- 预处理后汇报 `input_quality` 摘要及 HTML 报告路径，标注前核对各表的质量提示。编码、展示标签、大小写及空格不一致时先核实，不猜测映射或合并规则。禁止自行执行历史快照清理。
- 能列全依赖时，在标注中给出 `analysis.input_variables`，按数据集列出所有连接键、人群、治疗、筛选、排序、统计、派生及独立 QC 所需的真实列名。例子为 `{"ADSL":["USUBJID","SAFFL","TRT01A","AGE"]}`。无法列全时省略，沿用整文件失效策略。
- 核对 `changed_variables`。对 `retained_approvals_requiring_rerun` 中的表读取已有批准版本，在授权范围内重新提交程序和收尾。即使保留审批，也不得直接沿用旧结果。

## 3. 编写 `shell_annotation` 与人工审阅（ARS 驱动）

### 3.1 读取单表上下文
- 仅在用户明确指定目标表范围后，调用 `tfl_task(action="get", tfl_id=..., detail="annotation")` 获取专为标注优化的任务包：
  - `shell.table.body_rows`：每条冻结正文行都有稳定的 `row_id`（如 `row_2`）、`row_label`、各列原文 `raw_row_labels`、所属章节 `section` 与占位格式示例。
  - `variables_index` + `analysis_catalogs`：紧凑变量索引与参数/访视/填补/标准目录。
  - **按需展开 Define-XML**：对需要细看派生逻辑、受控术语译文或参数级 `ValueListDef` 的关键变量，传 `variables=["TRT01P", "ANL01FL", ...]` 调用 `tfl_task(action="get", tfl_id=..., detail="annotation", variables=[...])`。
  - `treatment_context`：自动汇总所有治疗候选变量（planned/actual、period、Define 派生、观察取值）、`equivalent_planned_groups`（ITT 表等效计划分组提示）及历史已批准选择。
  - `row_draft`：当前行草稿的 `row_draft_token` 及剩余未填行。
  - 支持视觉的模型会同时收到经 SHA-256 校验的 Shell PNG 截图；同一张表重复读取时传 `include_image=false`。
  - 需要完整原始 Schema/Define 时才传 `detail="summary"` 或 `detail="full"`。

### 3.2 逐行与统计口径规范
- **长表分批写行**：先用 `tfl_task(action="update_rows", tfl_id=..., row_draft_token=..., rows=...)` 按 `row_id` 分次写入 `variables` 和结构化 `condition` DSL（`eq`/`in`/`not_missing`/`and`/`or`/`not`/`expr`；纯分组标题或注释行设 `row_kind="header"` 或 `"note"`）。遇到 `ROW_DRAFT_CHANGED` 时重新读取最新 `row_draft_token`。
- **多候选治疗变量**：若表有多个治疗候选（如 `TRT01P` vs `TRT01A` vs `TRT02P`），在 `analysis.treatment.selection` 中填写 `basis`（`planned`/`actual`）、`period`、`display_labels`（原始值 -> Shell 治疗组名，勿混入基线分类）和 `evidence`（含 `source`/`location`/`quote`）；变更已批准变量时填写 `change_reason`。
- **条件型 `No Data`**：仅在无数据时展示的提示记入 `missing_rule` 与触发条件，**不要**写入 `display.required_row_labels`。
- **Shell 示例行**：`SOC 1`、`Lab Test 1 (Unit)`、`Visit 1` 等只用于描述结构。获批必需行标签与展示 XPT 使用真实分析分类及 `programming_note` 列出的访视。
- **统计守卫与脚注**：表头含 `(N=...)` 且按受试者汇总时设 `display.check_subject_counts=true`；核查多基线 `BASETYPE`、子集变量（如 `SEVERITY`/`TRTEMFL`）是否已写入 `filter_variables`；勿遗漏 Tracker 中的研究特异脚注。所有 PDF 统一 `display.orientation="landscape"`。
- **消除歧义后保存**：任何未决临床歧义先向研究方提问（答复记为 `source="USER"`），清空 `questions: []` 后调用 `tfl_task(action="save_shell_annotation", tfl_id=..., shell_annotation=..., row_draft_token=...)`。
- **仅补充来源证据**：若某表已批准，仅需补充额外 `sources` 条目而不改任何计算或展示规则，保留全部原 `sources` 并附加新条目再保存，系统将记入 `supplemental_evidence` 审计事件并**保留原批准哈希与尝试预算**。

- 保存标注时，传最新 `row_draft_token` 就省略 `row_definitions`。直接提交整表行定义时省略令牌。条件树引用的变量须存在于任务数据集中。
- 独立 QC 的动态分类区分大小写。人工编辑行条件、数据来源、计数单位、分母或 Overall 后，须退回核对已有核验规则再送审。复查合并清单中的字符筛选和分节 PDF 告警。
- SAS 按契约 `xport_inputs` 使用沙箱内文件名和成员名，尤其注意 `.xport` 输入的临时 `.xpt` 名。人数不能超过分母，分母为零时人数必须为零。R 人数、分母和事件数只允许等长向量或标量广播。
- **字符分类筛选**。标注中 `row_label` 保留 Shell 原文，`condition` 填实际编码，忽略大小写的口径写入 `analysis.methods`。独立复算时在相应 `qc_rules.cohorts` 队列里用 `case_insensitive_filters` 列出需去首尾空格并忽略大小写的 `filters` 字段，例如 `["DCSREAS"]`。取值目录省略时勿猜测编码，先核对 Define 和编程说明。口径有歧义先澄清。

**可独立核验的统计口径**

- 送审前对照编程说明区分人数、记录数与去重事件数。口径明确时优先在 `analysis.qc_rules.cells` 用 `count_only` 核验去重人数，用 `event_count` 核验事件总数。后者默认按记录计数，要求按受试者与事件序号去重时，在分子 cohort 用 `event_key` 列出受试者键以外的事件字段。不要猜测去重键。
- 动态类别按实际符合筛选条件的数据展开，禁止按 Shell 示例行数截断或把其余类别并入最后一个具名类别。能确定类别来源和范围时，送审前使用 `analysis.qc_rules.categories` 指定 `cohort`、`variable`、标签列 `stub` 和可选数据列 `column`。发生率阈值用 `min_percent` 与 `denominator_ref` 配对声明。详见 README。
- 新标注按 `body_rows[].row_id` 覆盖冻结行，保留各列 `cell_patterns` 中的空白、纯人数和百分比区别。若获批依据能够确定分母、去重人数和事件计数，可在送审前填写 `analysis.qc_rules`。核验人群默认按表级人群条件筛选或通过 `within` 继承。若有不同口径，送审前声明 `population_scope` 或 `treatment_scope`，见 README。不要把程序算出的结果反填为期望值，也不要给已批准标注静默添加规则。
- `cohorts` 按名称声明 `dataset`、`filters`（字段到允许值数组）、`nonmissing`、`within`（用受试者键限定到另一人群）。跨期治疗并集用 `treatment_variables` 和 `treatment_values`。`cells` 每项含 `section`（默认 primary）、`column`（去掉行标签后从 1 计）、`format` 和正文的 `row_id`。展开同名行可用紧邻的 `preceding_labels` 数组定位。`header_n` 需要 `denominator_ref`，`count_only` 需要 `numerator`，`n_pct` 与 `n_pct_events` 需要两者，`blank` 要求留空。引用均为人群名。事件按命中记录计，人数按受试者去重。
- **常见 `qc_rules` 避坑**：不同治疗列必须在 `cohorts` 中分别限定对应组别，禁止同一行的多列共用同一个 `numerator` 或非跨列 `header_n` 的 `denominator_ref`；`categories` 遇到编码变量（如 `SEX`、`PARAMCD`）时，优先改用描述变量（如 `PARAM`）、填写 `label_map`（源编码 → 展示标签），或改用 `cells`；展开同名行的 `preceding_labels` 应提供在 Shell 模板中唯一的前置标签链。

### 3.3 打开本机 ARS 审阅页与导出 ARS JSON
- 保存本轮待审表的标注后，调用一次 `tfl_confirm_shell_annotation()`（省略 `tfl_id` 可把全部待审表集中到同一页面；传 `mode="approved"` 可查询既有离线批准 HTML 存档）。
- 审阅页底层由 **CDISC ARS v1.0** 驱动，顶部展示按人话呈现的「批注式表壳对照（Annotated Shell）」，支持内联轻编辑或带意见退回，并提供单表及整研究 ARS JSON 导出。
- 收到 `WAITING_HUMAN` 时把 `review_url` 给研究方并**结束本轮**，等待研究方在浏览器点击「最终提交」后回复「继续」。逐表选择或「一键批准」仅在本页暂存，提交前可改选、撤销或继续编辑。「一键批准」保留已选退回的表。
- 恢复时重新调用 `tfl_task(action="get")` 获取最新 `shell_annotation_hash`、`shell_annotation_approval_feedback` 或 `shell_annotation_review_feedback`。
- 如研究方需要机器可读的 CDISC ARS v1.0 ARM 元数据用于审阅或下游 QC，可调用 `tfl_ars(tfl_id=...)`。

---

## 4. 编写程序、沙箱提交与修复循环

- **编程参考**：默认使用 R（`tfl_reference(language="r", tfl_id=...)` 或 `family="common"|"demography"|"safety"|"efficacy"`）；用户要求 SAS 时读取 `tfl_reference(language="sas", tfl_id=...)`。
- **程序首部注释与铁律舍入（硬性门禁）**：所有 R/SAS 程序开头**必须**包含英文 ASCII Header 注释（`Program Name`、`Author: <Model Name> (https://github.com/allensrj/tfl-agent-harness)`、`Create Date`、`Program Purpose`，以及详述数据集筛选变量、列分组/分母变量、行变量与定义的 `Implementation Notes`）；统计量呈现**严格遵守**下方「R 与 SAS 程序及展示标准」与任务契约中的 `rounding_rule`（不遵守 Shell 的小数位占位样式）。
- **草稿路径**：保存至 `work/R/<tfl_id>.R` 或 `work/SAS/<tfl_id>.sas`。
  - **R**：所有表默认通过 `tfl_submit_r(..., report_spec=...)` 渲染 PDF。Runner 自动加载 `R/tfl_io.R`，使用 `tfl_read_adam()` 读取数据并用 `tfl_export_xpt(final_df)` 导出展示表。统一渲染器生成左上角研究 ID、右上角 `Page X of Y`、右下角生成时间戳、表号／标题／人群三行标题，以及 Shell 多层跨列头。
  - **R 表内分节**：Shell 要求另起页续表（如 AESI 分类）时，在 `additional_reports` 为每一节填写 `id`、`xpt`、`title`（继承主节列和脚注）或完整的 `report_spec`。使用 `tfl_export_section_xpt(section_df, filename)` 将各节 XPT 写入主 XPT 同一目录，文件名须与 `xpt` 一致。各节使用相同的列名和类型，Harness 验收后发布一份 PDF 和一份带 `RPTID` 的 XPT。
  - **多层表头与左侧缩进（硬性要求）**：直接用 `reporter` 时，必须用 `spanning_header(...)` 并为每个数据列填写完整叶子表头。左侧行标签须按 `body_rows[].indent_level` / `raw_row_label` 保留前导空格缩进。
  - **多列行标签表（`row_label_columns > 1`）**：按 `body_rows[].raw_row_labels` 将各行标签严格分列输出（如第 1 列仅在参数/类别首行显示 `Parameter`，后续行留空 `""`；第 2 列显示 `Visit` 与缩进统计项），**严禁**把左列标题复制到右列、把右列访视/子标题复制回左侧分组列，或将多列用 `" / "` 拼进单列；后端会在所有行标签列及列内缩进层级上联合校验 `required_row_labels`（含 `"Parameter / Visit"`、`"Baseline / n"` 等 `" / "` 组合标签）。
  - **SAS（OpenSAS 0.9.1）**：Runner 自动预加载 `SAS/tfl_macros.sas`（与 R 的 `R/tfl_io.R` 对等，无需 `%include` 或手写舍入/拼接代码）：DATA 步声明 `length ... $200;` 后可直接调用 `%tfl_fmt_meansd`、`%tfl_fmt_minmax`、`%tfl_fmt_num`、`%tfl_fmt_npct`、`%tfl_fmt_ratio_npct`、`%tfl_fmt_pval`、`%tfl_fmt_ratio` 及整表宏 `%tfl_stats`、`%tfl_freq`、`%tfl_final`、`%tfl_export`。从 `/work/input_file/Dataset` 读取数据，输出主展示表到 `/work/output/data/final.xpt`，提交时提供 `report_spec`（表内分节如 OC/LOCF/多参数用 `additional_reports`，每张 Tracker 表每种语言始终只发布一对 PDF/XPT）。
- **提交与执行节奏**：
  - **先单表跑通再扩量**：进入编程阶段后直接起草并调用 `tfl_submit_r` / `tfl_submit_sas`（须携带已批准的 `shell_annotation_hash`），先跑通首表验证数据与渲染模板，再推进其余表；**不要**停留在编写长篇计划/提示词文档上，也不要一次性并发过多子 Agent 导致限流或失控。
  - **批量**：如当前宿主支持原生子 Agent 并行起草，控制小并发（建议 ≤ 2），子 Agent 仅负责编写独立路径草稿，主 Agent 汇总后通过 `tfl_submit_batch(language=..., submissions=[...])` 逐表串行验收。
  - **双语言展示对齐**：R 与 SAS 均严格保留 `n (%)` 中 `(` 前的单个空格（如 `34 (40.5)`，避免 SAS `cats()` 产出 `34(40.5)`），并统一从同一参数原始分析值推断 `d`/`d+1` 小数位，减少无谓的双语言对比差异。
- **高效修复（`detail="repair"`）**：
  - 收到 `AUTO_CHECK_FAILED` 时，调用 `tfl_task(action="get", tfl_id=..., detail="repair", language="r"|"sas")` 获取精简的失败阶段、诊断、草稿路径与语言契约（或用 `tfl_status(tfl_id=..., attempt_id=..., report_id=...)` 查分节详情）。
  - 代码实现问题直接修程序并用原 `shell_annotation_hash` 重提；若发现统计口径/分母/人群需要变更，必须切回 `detail="annotation"` 修订标注并重新送审。
  - 达到单表尝试上限（`ATTEMPT_BUDGET_EXHAUSTED`）时，**严禁 Agent 自行运行 `extend_attempts.py`**；必须停止提交该表该语言，向研究方报告表号、语言、批准哈希、失败原因与返回的 `operator_script` / `operator_args` 追加命令（供人类研究方决定是否手动执行，上限 20），同时继续批次中其他可执行表。
- **不夸大验收边界**：`AUTO_VALIDATED` 仅代表通过自动结构、版式与关系校验，不等同独立统计 QC；独立数值复核须配置 `intermediate/analysis_acceptance/` 清单并可由 `tfl_revalidate` 复验。

---

## 5. 合并交付与双语言可视化对比

批次结束或个别表额度耗尽时，按完整授权范围调用 `tfl_finalize(target_languages=["r","sas"])`。单语言只列目标语言。整研究省略 `tfl_ids`，不要只传已通过表。若用户已要求生成双语对比稿，直接传 `compare_pdf=true`。否则仅做结构化对账，生成可视化对比稿前征求用户同意。

先查 `resume_count`。若大于零，在授权范围内按 `resume` 逐语言继续，按 `pending` 的下一步处理。SAS 输入使用修复上下文 `contract.xport_inputs` 的逐文件 LIBNAME 和成员名，区分文件名大小写。未尝试的继续提交，失败项读取修复上下文，旧验收版本用 `tfl_revalidate`，额度耗尽项停下报告。重新审批不会恢复同输入已用额度。处理完再次收尾，报告版本、缺表、差异及 `review_pending`。不得将 `DRAFT_COMPLETE` 或双语匹配表述为统计复核通过。单独合并可用 `tfl_merge_pdf`，单独生成对比稿可用 `tfl_compare_pdf`。交付程序、PDF、XPT、合并清单、离线审批归档和本轮收尾报告路径。

标注时可按已知口径声明 `display.required_listing_columns`（从 1 开始的不可全空展示列）或单标签表的 `display.exhaustive_row_blocks`（必需行块中互斥且穷尽的父行）。可直接对应的原始字段可按人群声明 `analysis.qc_rules.records`，用 `variables` 和 `columns` 对应源变量与绝对展示列，按需设 `carry` 组首列、`detail_column` 明细判据及 `distinct` 源投影去重。不要为通过验收而删除核验规则、改变 ID 或给不足千的整数补前导零。

### 执行额度与验收范围

- 用 `preflight_only=true` 预检单表提交。只改渲染配置时保持程序不变，后端可复用经校验的 XPT。收到 `QC_RULE_CONFLICT` 时核对标注，保留执行额度。
- 双语言任务用 `tfl_status(target_languages=["r","sas"])` 查看逐语言缺表。对 `requires_revalidation` 列出的旧版通过记录逐语言调用 `tfl_revalidate` 后再合并。
- 对比稿基于展示 XPT、报告配置与 Shell 重排，不检查原 PDF 的分页、裁切或版式。核对 `revalidation_required` 和 `skipped`。按子集重跑会替换当前批次。
- 调用 `tfl_compare` 可只读检查分母、行序、展示值及末位差异；需要可视化标黄对比 PDF 落盘时，经用户确认后调用 `tfl_compare_pdf`。要求双语言一致时用 `tfl_merge_pdf(require_match=true,language=...)`。报告 `coverage`、`excluded` 和 `review_pending`。分别说明 `approved_rule_checks` 覆盖的格数和 `statistical_acceptance` 独立清单状态，勿据对账一致推断统计正确。

### R 与 SAS 程序及展示标准

R/SAS 程序首部使用任务契约 `program_header` 的英文 ASCII 注释，填入实际文件名、生成模型及 `(https://github.com/allensrj/tfl-agent-harness)`、创建日期、表目的和人群。Implementation Notes 记录输入、筛选及连接键，治疗组、Overall 与分母来源，行变量及统计定义，以及舍入与 PDF/XPT 导出。宿主未提供模型名时填写当前模型名。

遵守 `character_filter_rule`。先核对 Define、变量取值目录和编程说明，分开记录筛选编码与 Shell 展示标签。对忽略大小写的分类，只在比较时去首尾空格并统一两侧大小写。例如显示 `Completed`，SAS 用 `upcase(strip(DCSREAS)) = 'COMPLETED'`，R 用 `toupper(trimws(as.character(DCSREAS))) %in% "COMPLETED"`。标识符、连接键和区分大小写的编码保持原样。整行全零时核查条件、缺失和分母，不能凭双语一致认定正确。

遵守两种语言契约中的 `rounding_rule`。原始精度 d 跨组及访视统一且最高为 3；Min/Max 用 d 位，Mean/SD/Median/四分位数用 d+1 位，CI 跟随估计值。百分比一般为一位，零例省略百分比、零分母用 (NE)、两端按准确人数显示 (<0.1)、(100) 或 (>99.9)。p 值用四位或 <0.0001，OR/HR 用两位。半数远离零，保留尾零并消除负零；Shell 仅规定单元格结构。
