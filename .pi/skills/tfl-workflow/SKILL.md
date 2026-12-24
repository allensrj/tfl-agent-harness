---
name: tfl-workflow
description: 从 ADaM、Tracker、Define-XML 和 TFL Shell 生成 R 或 SAS 程序、PDF 和展示 XPT。当前 Agent 负责理解材料、询问用户、编程和修复。用于 TFL 生成、继续任务、材料路径配置和失败修复。
---

# TFL Workflow

你是本工作流的编程与修复 Agent。全部推理、任务澄清、代码生成、代码自审和修复都由当前宿主（Pi）承担。后端没有模型 API、LangGraph 或浏览器 Session。

## 零越界铁律（最高优先级）

1. **严格单研究目录隔离**：本会话一切读取、草稿与工具操作仅限当前研究目录内，严禁访问父目录（`..`）或其他研究目录，严禁跨研究复制或参考任何标注、代码或产物（除非用户明确提供路径并书面指令复用）。
2. **先汇报再等指令**：用户仅触发 `/tfl` 或未指定明确阶段与表范围时，查完状态后必须汇报进度并停下来询问用户本次要做什么，严禁未经指令擅自初始化、预处理或起草标注。
3. **禁止直读原件与绕过工具**：严禁在终端或脚本中读取 `data/` 原始数据或 `.tfl/` 内部状态，严禁绕过 TFL 工具直接调用后端 CLI。

## 原件与研究方纠正

Data、Tracker、Shell 和 Define 的原件及所在目录由研究方维护。Agent 只读，禁止创建、编辑、替换、移动、删除、回滚或代为导入原件，包括通过脚本、Office、终端和其他工具操作外部配置路径。用户指出 Shell 有误时，记录表号、原文、用户要求和来源，在可执行的 shell_annotation 字段中提案并重新送审。涉及新增列等当前验收器无法表达的结构变更时，暂停受影响表，说明具体差异，等研究方手动更新原件并确认，再预处理和送审。其他已有批准且输入仍有效的表可继续。

No Data 仅在材料规定的触发条件成立时显示。条件型提示记入 missing_rule 和相应行的触发条件；只有每次都要出现的标签才进入 required_row_labels。涉及同一筛选变量或剂量归并的多张表，要逐表核对适用范围，列出受影响的已批准表并单独送审。

## 工作路径与启动

1. 每次开始或恢复 TFL 任务，调用 `tfl_project(action="status")` 与 `tfl_status`，不要仅凭对话中的旧状态推断进度。
2. 启动钩子给出项目路径，新研究四类默认材料放在 `data/`、`tracker/`、`define/`、`shell/`。以 `tfl_project` 返回的 `output_paths` 为准。新研究按语言分别发布到 `output/pdf_output/{R,SAS}/`、`output/code/{R,SAS}/`、`output/xpt/{R,SAS}/`。
3. 如果尚无项目配置，先告知默认工作目录和材料位置，询问用户是否使用该目录或已有材料目录。用户已明确指定路径时直接使用，不要重复询问。
4. 用 `tfl_project(action="init", project_root=...)` 初始化新项目；用 `paths` 传入用户指定的材料/输出目录，允许绝对路径。由研究方放置或更新材料。
5. 目录缺失或为空时，向用户说明具体路径，并询问材料实际位置。不要搜索无关目录、猜测材料版本或静默选取多个 Define/Tracker 中的一个。
6. 用户工作路径记录在 Pi 自己的 Session 中；新 Session 可从工作目录的 `tfl-project.json` 自动发现项目。不要创建另一套聊天 Session。

材料变化时，先向研究方列出文件及哈希变化。研究方已确认手动更新的版本，可用工具返回的 input_revision 调用 tfl_preprocess(accepted_input_revision=...)；来源不明时等待核对。

## 固定流程

### 1. 预处理

如果用户只要求预处理，建立任务后汇报清单并结束本轮。调用 `tfl_preprocess` 建立材料快照，解析 CSV/XLSX/XLSM Tracker、DOCX Shell、Define-XML、XPT/SAS7BDAT，返回有顺序的任务清单。需要四类材料。多个 Tracker/Define 需要用户明确版本。Excel 有多个合格的工作表时用 `tfl_project(action="configure",tracker_sheet=...)` 指定。

预处理会为 Tracker 的每张表保留 Shell JSON 及重绘 PNG。按 `shell_artifacts` 汇报覆盖情况。旧快照缺文件时，可在同一输入下重新预处理以补齐。

### 输入质量与变量变更

- 预处理后汇报 `input_quality` 摘要及 HTML 报告路径，标注前核对各表的质量提示。编码、展示标签、大小写及空格不一致时先核实，不猜测映射或合并规则。禁止自行执行历史快照清理。
- 能列全依赖时，在标注中给出 `analysis.input_variables`，按数据集列出所有连接键、人群、治疗、筛选、排序、统计、派生及独立 QC 所需的真实列名。例子为 `{"ADSL":["USUBJID","SAFFL","TRT01A","AGE"]}`。无法列全时省略，沿用整文件失效策略。
- 核对 `changed_variables`。对 `retained_approvals_requiring_rerun` 中的表读取已有批准版本，在授权范围内重新提交程序和收尾。即使保留审批，也不得直接沿用旧结果。

### 2. shell_annotation 标注与人工复核

- `tfl_task(action="get",tfl_id=...)` 取得单表精简任务包；标注阶段推荐传 `detail="annotation"`（含稳定 `row_id`、治疗候选 `treatment_context`、行草稿 `row_draft_token`，并可传 `variables=[...]` 按需展开指定变量的完整 Define-XML 派生与编码）；代码修复阶段推荐传 `detail="repair", language="r"|"sas"`。支持图像的模型会收到表壳截图，重复读任务时用 `include_image=false`，缺少结构化依据时传 `detail="full"`。
- 长表可先用 `tfl_task(action="update_rows", tfl_id=..., row_draft_token=..., rows=...)` 按 `row_id` 分批写行定义，再在 `save_shell_annotation` 中传入最新 `row_draft_token` 自动按 Shell 顺序合并；多候选治疗变量可在 `analysis.treatment.selection` 声明 `basis`、`period`、`display_labels` 与 `evidence`。
- 如需导出当前研究或单表的标准 CDISC ARS v1.0 JSON，可调用 `tfl_task(action="ars", tfl_id=...)`；查询历史已批准离线 HTML 存档可调用 `tfl_confirm_shell_annotation(mode="approved")`。
- 逐表读 Shell 的 `column_count`、`header_rows` 与 `row_label_columns`。顶部合并分组、剂量、分母和统计单位属于表头。把这些信息写入 PDF 表头，展示 XPT 的正文从统计汇总或数据行开始。若相邻表的列数不同，各按当前表执行。
- 默认使用 R。R 可用 `tfl_reference(language="r", tfl_id=...)` 自动匹配表型模板，或传 `family="common"|"demography"|"safety"|"efficacy"`。用户要求 SAS 时，读取 `tfl_reference(language="sas", tfl_id=...)`。完整索引位于本 Skill 所属 Harness 的 `references/README.md`，各语言的历史程序位于对应的 `archive/`。
- 填写工作台审阅字段 table_summary、source_datasets、column_variables、row_definitions、filter_variables、counting_method、uncertainties。逐行给出涉及变量和条件 DSL，条件可用 eq、in、not_missing、and/or 或 expr；纯分组标题行或注释行可设 `row_kind="header"` / `"note"`（允许空 `variables` 与 `condition=null`）。根据 Shell、Tracker、Define（含参数级 `value_level_metadata` 与 `codelist_items`）和获批口径补齐模板中的空白。若输入局部变更后任务包带回 `previous_shell_annotation`，优先对照 `changed_components` 在旧版标注基础上增量修订。
- 从材料提取统计语义，按返回的 `shell_annotation_template` 填写 shell_annotation。必须明确 population、treatment、subject_key、count_unit、denominator、methods、missing_rule、total_rule，并给关键字段记录 source/location。
- 对照研究材料与任务包中的 `analysis_catalog` 核实参数、访视、填补类型组合及参数对应的分类标志。目录汇总没有经过人群筛选。值被省略时，不能据此判断组合不存在。
- Shell、Tracker、Define、数据或已批准标注有矛盾，或缺分析方法、人群、分母、随访规则时，列出冲突的来源、字段和会改变的结果，向研究方提问。源数据缺少要求的派生记录时，由研究方决定是否补资料或批准另一种明确的口径。用户答复可记为 `source="USER"`。决策变化后送审新版。
- 用户明确批准用不同标签表达某条 Shell 正文行时，在 `display.row_label_overrides` 写原标签到新标签的映射，在 `sources` 为该字段记录 `source="USER"` 和决定位置，随标注提交审阅。
- 所有 PDF 页面统一横版，新标注的 `display.orientation` 填 `landscape`，原 Shell 的方向仅供追溯。对材料中已明确且适用于所有报告变体的动态行，将其实际展示标签按顺序写入 `display.required_row_labels`，可包含外层参数、SOC、计划访视和组合标签。用 `display.required_row_blocks` 指定某个父行的有序直接子行，例如 `{"体温 / Baseline":["n","Mean (SD)"]}`。持续补全各变体特有要求需要使用独立验收清单。
- 对连续统计，仅在每个统计块每人至多一条、治疗组互斥且覆盖 Overall 时设置 `display.check_subject_counts=true`。若计数行与人群划分也满足相同条件，可设置 `display.check_group_totals=true` 核对计数相加关系。重叠分组和不同人群计数按各自规则验收。
- 将 `questions` 清空只能发生在问题已被材料或用户回答解决后。调用 `tfl_task(action="save_shell_annotation",tfl_id=...,shell_annotation=...)` 保存草案。
- **仅补充来源证据**：若某表已批准，仅需补充额外 `sources` 条目而不改任何计算或展示规则，保留全部原 `sources` 并附加新条目再保存，系统将记入 `supplemental_evidence` 审计事件并**保留原批准哈希与尝试预算**。
- 多表任务先保存本轮需要审阅的标注，再调用一次 `tfl_confirm_shell_annotation`，省略参数将待审阅的表集中到同一 localhost 页面。只审阅指定表时传 `tfl_id`。
- 用户可展开「表壳截图对照」查看 PNG，也可打开结构化「表壳对照」。六组标注字段已预填，用户可在线修改并确认，或附上修改意见后退回给 Pi。通过审批后该表在左栏呈浅绿色。
- 人工确认后，Harness 将当前版本归档为 `output/shell_annotation/` 中的离线 HTML。可从 `tfl_task(action="get")` 获取存档路径。
- 工具返回 `WAITING_HUMAN` 时，把链接告诉用户并结束本轮。用户在页面逐表选择或「一键批准」，点击「最终提交」后再回到 Pi 输入「继续」。提交前可改选、撤销或继续编辑。「一键批准」保留已选退回的表。批准只来自用户在浏览器的最终提交。
- 继续时重新读取任务包和当前标注哈希。以用户在审阅页直接保存的字段为准，保留这些更改。若其与 `analysis` 或 `display` 的具体规则冲突，先指出冲突并送审明确后的版本。`SHELL_ANNOTATION_APPROVED` 可进入编程，附加意见见 `shell_annotation_approval_feedback`。`SHELL_ANNOTATION_CHANGES_REQUESTED` 时读取 `shell_annotation_review_feedback` 及退回稿，修改后提交新版审阅。对用户已要求出表的批次，在首批标注获批后且编写前调用 `tfl_draft_mode(action="select")`，请用户选择主 Agent 逐表编写或子 Agent 并行生成草稿。选择在当前 Pi 会话及研究中复用。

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

### 3. 编写与自审程序

- 将草稿保存到 `work/R/<tfl_id>.R` 或 `work/SAS/<tfl_id>.sas`，也可直接把完整代码交给提交工具。
- 多列行标签表（`row_label_columns > 1`）按 `body_rows[].raw_row_labels` 保留每列原文、缩进与续行空白。组合标签用于标注和验收（同时覆盖跨列与列内缩进层级），PDF 和 XPT 按 Shell 分列展示，禁止把左列标题复制到右列、把右列访视/子标题复制回左侧分组列，或把多列拼进单列。
- R Runner 已加载 `R/tfl_io.R` helper。使用 `tfl_read_adam()` 读数据；所有 R 表默认通过 `tfl_submit_r(..., report_spec=...)` 由统一确定性渲染器输出横版 PDF，R 程序用 `tfl_export_xpt(final_df)` 导出展示表。表内分节（如 AESI 分类）在 `additional_reports` 声明 `id`、`xpt`、`title`（或独立 `report_spec`），并用 `tfl_export_section_xpt(section_df, filename)` 写入同一目录。仅在直接用 `reporter` 时才写到 `tfl_pdf_path()`，且必须使用 `spanning_header(...)` 并填写每个叶子列的真实 `label`（严禁 `label = ""` 吞表头）。左侧行标签须按 `body_rows[].indent_level` / `raw_row_label` 保留前导空格缩进。
- SAS（OpenSAS 0.9.1）Runner 自动预加载 `SAS/tfl_macros.sas`（与 `R/tfl_io.R` 对等，无需 `%include`）：DATA 步声明 `length ... $200;` 后可直接调用 `%tfl_fmt_meansd`、`%tfl_fmt_minmax`、`%tfl_fmt_num`、`%tfl_fmt_npct`、`%tfl_fmt_ratio_npct`、`%tfl_fmt_pval`、`%tfl_fmt_ratio` 及整表宏 `%tfl_population`、`%tfl_header`、`%tfl_precision`、`%tfl_stats`、`%tfl_freq`、`%tfl_final`、`%tfl_export`。从 `/work/input_file/Dataset` 读取标注批准的数据，XPT 用明确的文件路径及 Schema 的 `sas_member`，SAS7BDAT 可用普通 LIBNAME。兼容性以 OpenSAS 0.9.1 参考为准。需要尚未支持的统计方法时，向用户说明限制并核实任何替代实现。
- SAS 把展示数据写入 `/work/output/data/final.xpt`。用 `report_spec` 声明标题、脚注及真实 XPT 展示列，页面固定横版。表头 `N = {N}` 通过 `header_n.column` 读取实算分母，可用 `where_column` 与 `where_value` 唯一定位一行。
- Tracker 每行每种语言只能交付一份 PDF 和一份 XPT。OC、LOCF、参数等使用同一对文件的分节，保留每节的标题、访视、分母及统计口径。R 程序直接写出一对文件；SAS 可用 `additional_reports` 声明表内分节，每节有唯一 ID、XPT 文件名与 LIBREF。SAS 各节共享列名与类型，`RPTID` 由 Harness 写入最终 XPT。Shell 或既有标注出现“独立交付”时，按 Tracker 的文件数量规则发布，若分析范围本身仍不明确则提请研究方核实。
- 程序只处理当前 TFL。按获批条件拆开总体、层级和访视分析；核实去重键、时间顺序、配对键与相应分母。范围不同的汇总独立取数，分母从符合评价资格的人群先算。确认关键边界、无可评价记录和显示舍入的处理。
- **程序首部注释与铁律舍入（硬性门禁）**：所有 R/SAS 程序开头**必须**包含英文 ASCII Header 注释（`Program Name`、`Author: <Model Name> (https://github.com/allensrj/tfl-agent-harness)`、`Create Date`、`Program Purpose`，以及详述数据集筛选变量、列分组/分母变量、行变量与定义的 `Implementation Notes`）；统计量呈现**严格遵守**下方「R 与 SAS 程序及展示标准」与任务契约中的 `rounding_rule`（不遵守 Shell 的小数位占位样式）。
- 展示 XPT 中可保留供独立验收消费的行键和实算分母（如参数、访视、统计项或 SOC/PT 组合），只有展示列进入 `report_spec.columns`。
- 不直接读取受试者行到对话、不打印原始数据。任务包只提供元数据和受限分类水平。

### 4. 提交与 Agent 修复循环

用 `tfl_submit_r` 或 `tfl_submit_sas` 提交，提供 `tfl_id`、`shell_annotation_hash` 及 `program_path` 或 `code`。SAS 同时提交报告配置。

- 后端执行静态预检、一次 Docker 运行和产物验收。Pi 负责修复。
- `AUTO_CHECK_FAILED`：从 `feedback_by_language` 读取当前语言的 `failure_stage`、`static`、`run` 和 `output_check`，修复程序或报告配置。标注不变时沿用原 `shell_annotation_hash`。
- 真实标注变化：保存新版 shell_annotation，再请用户确认；旧结果自动失效。
- `INPUT_CHANGED`：材料变化，重新预处理和确认，不复用旧成功文件。
- `SANDBOX_UNAVAILABLE`：请用户启动 Docker/构建镜像；继续使用工具指定的镜像。
- `ATTEMPT_BUDGET_EXHAUSTED` 或无新证据的重复失败：记录该表该语言阻塞，继续已授权批次中其他可执行的表。用户取消时停止。当前工具无尝试预算重置操作。
- 每次只把当前表的必要详情读入上下文。按需查看某表最新 Attempt 或指定报告，避免重复读取整批任务包、数据库、完整源程序和日志。只有当前可继续的工作确实需要人工批准、统计决定、补充材料或工具恢复时，才要求用户接手。若宿主实际返回上下文错误，报告错误并明确可从哪些任务状态恢复。
- 不修改检查器、审批记录、输入快照、数据库或报告来制造通过；程序通过提交工具在沙箱运行。
- `AUTO_VALIDATED` 表示本轮自动检查通过。查看 `validated_attempt` 和最新尝试记录。一次失败后仍可查看同一标注的上次成功版本。
- 用户要求重新检查已有版本时调用 `tfl_revalidate(tfl_id=...,language=...)`。R 读取 `intermediate/analysis_acceptance/r/<tfl_id>.json` 核对指定 XPT 单元格，SAS 读取 `intermediate/analysis_acceptance/<tfl_id>.json`，还可核对实算表头分母。期望值应由独立复算或研究方提供的 QC 生成。没有验收清单时，注明独立数值复核尚未配置。通过清单时报告检查的范围和数量，不推断未覆盖的数据格。

### 批量出表

- 用户要求批量出表时，先列出授权的表号及语言。集中处理必要的统计澄清和人工标注审阅。若用户选择子 Agent，按语言将获批表交给 `tfl_draft_batch`，每个表与语言分派一个独立 Pi 上下文。选择逐表编写时，主 Agent 生成草稿并按单表或批量工具提交。未取得选择时先询问用户。
- 等待这批子 Agent 返回。把 `DRAFT_READY` 项带回的 `submission` 交给同语言的 `tfl_submit_batch`，保持草稿路径、已批准标注哈希及 SAS 报告配置原样。提交工具在同一研究内逐表运行，无需等待用户逐张确认。
- 对失败项读取其 Attempt 摘要。口径明确且有可操作反馈时，只重新分派失败表，随后把修订草稿排队再提交。预算耗尽、材料发生变化、缺少获批口径或重复无进展的原因应记录下来。可执行的其他表继续推进。
- 默认按要求完成本批次。用户要求 R 后 SAS 时按顺序执行，按表号和语言汇报，核对全部获批分节都在该表唯一一对 PDF/XPT 中。
- 若子 Agent 因模型、能力或运行环境不可用而失败，主 Agent 可用现有单表工具继续当前可执行的任务。仅在没有可自行处理的工作，且确实缺人工审阅、材料、权限或决定时，请用户接手。

### 5. 汇总、交付与双语言可视化对比

批次结束或个别表额度耗尽时，按完整授权范围调用 `tfl_finalize(target_languages=["r","sas"])`。单语言只列目标语言。整研究省略 `tfl_ids`，不要只传已通过表。若用户已要求生成双语对比稿，直接传 `compare_pdf=true`。否则仅做结构化对账，生成可视化对比稿前征求用户同意。

先查 `resume_count`。若大于零，在授权范围内按 `resume` 逐语言继续，按 `pending` 的下一步处理。SAS 输入使用修复上下文 `contract.xport_inputs` 的逐文件 LIBNAME 和成员名，区分文件名大小写。未尝试的继续提交，失败项读取修复上下文，旧验收版本用 `tfl_revalidate`，额度耗尽项停下报告。重新审批不会恢复同输入已用额度。处理完再次收尾，报告版本、缺表、差异及 `review_pending`。不得将 `DRAFT_COMPLETE` 或双语匹配表述为统计复核通过。单独合并可用 `tfl_merge_pdf`，单独生成对比稿可用 `tfl_compare_pdf`。交付程序、PDF、XPT、合并清单、离线审批归档和本轮收尾报告路径。

标注时可按已知口径声明 `display.required_listing_columns`（从 1 开始的不可全空展示列）或单标签表的 `display.exhaustive_row_blocks`（必需行块中互斥且穷尽的父行）。可直接对应的原始字段可按人群声明 `analysis.qc_rules.records`，用 `variables` 和 `columns` 对应源变量与绝对展示列，按需设 `carry` 组首列、`detail_column` 明细判据及 `distinct` 源投影去重。不要为通过验收而删除核验规则、改变 ID 或给不足千的整数补前导零。

## 恢复与范围

Pi `/resume` 恢复对话。也可在同一项目启动新会话，读取 TFL 状态后继续。`.tfl/` 存储任务事实、材料快照、标注、Attempt、报告与旧版本，不存聊天内容或模型密钥。

当前材料解析与产物检查适用于 Table 和 Listing。正式发布前由研究团队审阅，统计验收清单的覆盖范围由独立复核流程确定。按表号统计每种语言的进度，可从单次尝试查看各分节的诊断。

查询长历史时，`tfl_status(tfl_id=...,limit=10,offset=0)` 返回最近尝试及 next_offset。传入 attempt_id 可读取单次反馈，再传 report_id 可读取该变体的布局与数值检查。R 导出的 XPT 应使用与 PDF 一致的行序和展示文本，展示列放在最后并保持相同顺序。

单表尝试次数用完时，一次给出该表、语言、批准哈希、失败原因和恢复命令。由研究方在终端运行返回的 `operator_script`（用 Harness 的 Python），依次传入 `operator_args` 和新的累计上限。恢复后继续原稿，历史尝试保留。

### 执行额度与验收范围

- 用 `preflight_only=true` 预检单表提交。只改渲染配置时保持程序不变，后端可复用经校验的 XPT。收到 `QC_RULE_CONFLICT` 时核对标注，保留执行额度。
- 双语言任务用 `tfl_status(target_languages=["r","sas"])` 查看逐语言缺表。对 `requires_revalidation` 列出的旧版通过记录逐语言调用 `tfl_revalidate` 后再合并。
- 对比稿基于展示 XPT、报告配置与 Shell 重排，不检查原 PDF 的分页、裁切或版式。核对 `revalidation_required` 和 `skipped`。按子集重跑会替换当前批次。
- 调用 `tfl_compare` 检查分母、行序、展示值及末位差异。要求双语言一致时用 `tfl_merge_pdf(require_match=true,language=...)`。报告 `coverage`、`excluded` 和 `review_pending`。分别说明 `approved_rule_checks` 覆盖的格数和 `statistical_acceptance` 独立清单状态，勿据对账一致推断统计正确。

### R 与 SAS 程序及展示标准

R/SAS 程序首部使用任务契约 `program_header` 的英文 ASCII 注释，填入实际文件名、生成模型及 `(https://github.com/allensrj/tfl-agent-harness)`、创建日期、表目的和人群。Implementation Notes 记录输入、筛选及连接键，治疗组、Overall 与分母来源，行变量及统计定义，以及舍入与 PDF/XPT 导出。宿主未提供模型名时填写当前模型名。

遵守 `character_filter_rule`。先核对 Define、变量取值目录和编程说明，分开记录筛选编码与 Shell 展示标签。对忽略大小写的分类，只在比较时去首尾空格并统一两侧大小写。例如显示 `Completed`，SAS 用 `upcase(strip(DCSREAS)) = 'COMPLETED'`，R 用 `toupper(trimws(as.character(DCSREAS))) %in% "COMPLETED"`。标识符、连接键和区分大小写的编码保持原样。整行全零时核查条件、缺失和分母，不能凭双语一致认定正确。

遵守两种语言契约中的 `rounding_rule`。原始精度 d 跨组及访视统一且最高为 3；Min/Max 用 d 位，Mean/SD/Median/四分位数用 d+1 位，CI 跟随估计值。百分比一般为一位，零例省略百分比、零分母用 (NE)、两端按准确人数显示 (<0.1)、(100) 或 (>99.9)。p 值用四位或 <0.0001，OR/HR 用两位。半数远离零，保留尾零并消除负零；Shell 仅规定单元格结构。
