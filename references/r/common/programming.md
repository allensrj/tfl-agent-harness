# R 编程契约

1. 当前任务的 Shell、Define、Schema 与获用户确认的 shell_annotation 是依据。参考代码只提供实现方式，不能覆盖本项目的人群、分母、治疗变量和统计规则。
2. Runner 已自动加载 `R/tfl_io.R`。使用 `tfl_read_adam("ADSL")` / `tfl_read_adam("ADAE")` 读取任务授权数据集。不要硬编码宿主路径。
3. 所有 R 表默认用 `tfl_submit_r(..., report_spec=...)` 渲染 PDF。R 程序用 `tfl_export_xpt(final_df)` 导出展示表，由统一渲染器生成横版三线表、研究 ID、`Page X of Y`、`Output Generated` 时间戳、表号／标题／人群三行标题以及 Shell 多层表头。展示列须与 Shell 列顺序一致并放在最后，XPT V5 列名不超过 8 个字符，且不能夹带未声明展示的 `USUBJID`、`SUBJID` 或 `STUDYID`。
4. 直接用 `reporter` 时，将横版三线表写到 `tfl_pdf_path()`，并导出同一份完整展示数据。使用 `create_table(..., borders=c("top", "bottom"))`、`page_header(left = study_id, right = "Page [pg] of [tpg]")`、`page_footer(right = paste0("Output Generated: ", format(Sys.time(), "%Y-%m-%dT%H:%M:%S")))` 和 `titles("Table 14.3.1.1", title_text, population)`。长表应为折行和脚注留足空间，每页只渲染一次标题、列头和脚注。基础镜像预装 haven、dplyr、tidyr、tibble、stringr、purrr、forcats、lubridate、reporter、survival、emmeans、broom、ggplot2。
5. 不安装 R 包、不访问网络、不调用 shell、不写其他表的文件。仅当前 Attempt 输出目录和 /tmp 可写；R 运行目录是 /work/output。
6. 使用真实数据计算人数和统计值。人数以获批 subject_key 去重；AE 人数和事件数不能混淆；Total 不自动等于各组结果之和。
7. 处理缺失与零分母：字符缺失可能为 NA 或空字符串；不能把所有 NA/不可估计结果随意改成零。按 shell_annotation 的 missing_rule 展示。
8. 先在 Agent 内自审，再用 tfl_submit_r 提交。后端一次调用只检查/执行一次。根据 static、run、output_check 返回的错误修改 R。不要自己调用 Docker/Rscript。
9. 每表默认最多 5 次不同代码尝试；相同代码/规格/环境重复提交会返回已有结果。相同失败连续出现两次时，先重新检查假设；没有新证据则向用户升级。
10. 自动验收检查运行、日志、PDF 基础规则、非空 XPT 等，不是独立统计 QC。AUTO_VALIDATED 的结果可合并为审阅稿，不能称为正式统计批准。

字符分类按获批编码筛选。忽略大小写时，例如 `F7 <- toupper(trimws(as.character(d$DCSREAS))) %in% "COMPLETED"`，缺失不命中。展示标签仍为 `Completed`。排除型筛选另按标注处理缺失，保留原始列、标识符和区分大小写的键。

推荐每个程序依次加载包、读入并检查键值、筛选人群、计算分母和统计结果、生成展示 data.frame、导出 XPT，并使用 `report_spec` 提交。

### 表内分节

用 `tfl_export_xpt(primary_df)` 写入主节。对 Shell 指定的每个附加分节，在 `additional_reports` 中声明 `id`、`xpt`，并填写 `title` 以继承主节列和脚注，或提供独立的 `report_spec`。例如 AESI 的 Orthostasis 分节使用 `{"id":"orthostasis","xpt":"orthostasis.xpt","title":"Table 14.3.1.8 … Category: Orthostasis"}`。在程序中调用 `tfl_export_section_xpt(orthostasis_df, "orthostasis.xpt")`，文件将写入 `dirname(tfl_xpt_path())`。各节共享列名和类型，Harness 验收分节后发布一份 PDF 和一份带 `RPTID` 的 XPT。参见 `safety/aesi_multisection.R`。

`reporter::add_content(page_break=...)` 控制当前表块**之后**是否分页。手动分成一个表块一页时用 `page_break = i < length(page_start)`，其中 `page_start` 是切片起点列表。按完整统计组切片，为表头、折行和页底脚注预留空间。重复出现相同题头的单页无法通过发布验收。

### `reporter` 与临床 R 常见避坑清单
- **`create_report()` 参数限制**：`units` 仅支持 `"inches"` 或 `"cm"`（不能写 `"in"`）；`font_size` 仅支持 `8`、`9`、`10`、`11`、`12`（不能写 `7`）；纸张参数名为 `paper_size = "letter"`（没有 `page_size` 参数）。
- **动态列 `define()` 写法**：`reporter::define()` 使用 base NSE，**不支持** `!!sym(col)` 或 `!!rlang::sym(col)`（会报 `Variable does not exist: !`）。循环定义列时必须用 `define(tbl, col, label = ..., width = ..., standard_eval = TRUE)` 或 `do.call(define, list(tbl, as.name(col), label = ..., width = ...))`。
- **用默认的 `report_spec` 渲染多层表头与宽表**：
  - 在 `tfl_submit_r` 传入 `report_spec`（R 程序只需导出 `tfl_export_xpt(final_df)`，其中 `final_df` 包含各展示列以及动态表头所需的 `N_*` 列），Harness 确定性 PDF 渲染器会直接按 Shell 的 `header_spans` 自动绘制多层跨列头、横线与自动字号缩放（10→9→8pt），彻底避免 `reporter` 宽度溢出或吞表头。
  - 示例（13 列移位表或 7 列剂量组表）：`report_spec.columns` 为每个数据列提供 `{"name": "P_LOW", "label": "Placebo Low (N={N})", "header_n": {"column": "N_PL"}}`（列名 ≤ 8 字符，与 Shell `columns[].validation_label` 一致）。
- **若直接用 `reporter` 绘制多层表头**：
  - 必须显式使用 `spanning_header(from = ..., to = ..., label = ..., level = 1)` / `level = 2`（如 `spanning_header(from = K50, to = K125, label = "KarXT", level = 1)`；移位表用 `level = 1` 放 `Placebo\n(N = 8)`、`level = 2` 放 `Baseline`）；
  - 每个数据列的 `define()` **必须填写真实叶子列头**（如 `label = "Low\nn (%)"`、`label = "50/20 mg\n(N = 8)"`），**严禁把数据列写成 `label = ""` 或把子列头塞进 `titles()`**（静态检查与 PDF 验收均会直接判错拦截）。
- **必须保留左侧行标签缩进层级**：Shell 正文行存在父子缩进时（参见 `body_rows[].indent_level` / `raw_row_label`），在 `final_df` 的行标签列保留对应前导空格（如一级缩进 `"  "` 或 `"    "`，二级缩进 `"    "` 或 `"        "`），不要把所有行拍平。
- **多列行标签表（`row_label_columns > 1`）**：按 Shell 分列输出每个层级的行标签，前导分组列（如 `Parameter`、`Visit`、`Baseline Category`）仅在每个分组首行输出，后续同组行留空 `""`；严禁把左列标题重复写入右侧列、把右列访视/子标题复制回左侧分组列，或把 `" / "` 拼接字符串塞进单个行标签列（后端跨全部行标签列及列内缩进层级联合校验 `required_row_labels`）。
- **`sprintf()` 字面百分号**：格式串中显示 `%` 必须双写为 `%%`（例如 `"%s\n(N = %d)\nn (%%) [e]"`）。
- **防 `left_join` 重名列静默冲突**：`ADCM`/`ADAE`/`ADLB` 等通常已自带 `ARM`/`TRT01P` 列；与 `ADSL` 合并治疗组时请重命名为独立列名（如 `adsl_pop %>% select(USUBJID, TRTGRP = TRT01P)`），避免产生 `ARM.x`/`ARM.y` 导致按组计数归零。
- **防多基线（`BASETYPE`）双计**：`ADVS`/`ADEG`/`ADLB` 含 `BASETYPE` 时，研究基线与同日给药前基线可能同为 `AVISIT == "Baseline"` 且 `ABLFL == "Y"`；必须按获批标注显式过滤 `BASETYPE == ""`（研究基线）后再去重计数。

原项目参考程序保存在 `references/r/archive/`，部分使用 rtables/tplyr 或旧路径，基础镜像不保证包含这些依赖。优先使用当前 `references/r/demography/baseline.R`，按获批 shell_annotation 改写。

### 计数、配对及双语言核对

用 `tfl_n_subjects(id, include)` 按获批条件去重。在最后一步使用 `tfl_round_display(x, digits)` 再格式化，保留原始精度用于计算。
重叠治疗组先按获批期别取并集再去重。配对变化量按同一参数、基线类型、受试者和访视计算。多条候选记录须按获批的分析标记或排序规则选取，不能依赖文件顺序。检查 Shell 的空白格、纯人数格及分母表头，只有动态 N 才用 `header_n` 配对 `N={N}`。先核对 `approved_rule_checks` 与独立清单，再检查 `tfl_compare` 的展示差异。

### 程序首部注释

R/SAS 程序首部使用任务契约 `program_header` 的英文 ASCII 注释，填入实际文件名、生成模型及 `(https://github.com/allensrj/tfl-agent-harness)`、创建日期、表目的和人群。Implementation Notes 记录输入、筛选及连接键，治疗组、Overall 与分母来源，行变量及统计定义，以及舍入与 PDF/XPT 导出。宿主未提供模型名时填写当前模型名。 示例中的文件名、日期、模型及方法须替换为本表实际值。

```r
# ============================================================================
# Program Name    : 01_14_1_1.R
# Author          : GPT-6 (https://github.com/allensrj/tfl-agent-harness)
# Create Date     : 2026-12-16
# Program Purpose : Generate age demographics (Safety Set).
# ----------------------------------------------------------------------------
# Implementation Notes:
#   1. Input Datasets & Filtering:
#      - Read ADSL where SAFFL = 'Y' and require one record per USUBJID.
#   2. Column Grouping & Denominators:
#      - Column header N counts distinct ADSL subjects by TRT01A for the two observed arms.
#   3. Row Variables & Definitions:
#      - Summarize AGE with n, mean (sample SD), median, minimum and maximum.
#   4. Formatting & Output:
#      - Apply ironclad TFL rounding; export display XPT and render the landscape PDF.
# ============================================================================
```

### 统计展示与舍入

从同一参数的原始分析值推断小数位数，忽略浮点尾差，在派生 CHG 和统计量前跨组、跨访视统一取最大值，令 `d = min(原始小数位数, 3)`。仅在最终展示时半数远离零舍入，保留尾零，消除负零。

| 统计量 | 展示规则 |
| --- | --- |
| n | 非负整数。n=0 时其余统计量显示 NE 或获批缺失标记。n=1 时显示 Mean (NE)。 |
| Mean、SD、Median、Q1/Q3、P25/P75 | 均用 d+1 位（1–4 位）。 |
| Min、Max | 均用 d 位（0–3 位）。 |
| n (%) 和 n (%) [E] | 先按准确人数判界。N=0 显示 `0 (NE)` 或 `0 (NE) [0]`。N>0 时，n=0 显示 `0` 或 `0 [0]`；0<pct<0.1 显示 `(<0.1)`；n=N 显示 `(100)`；99.9<pct<100 显示 `(>99.9)`；其余显示一位小数（含 0.1 和 99.9）。 |
| p-value | 原值 <0.0001 显示 `<0.0001`，其余固定四位小数。 |
| OR、HR | 固定两位小数。 |
| CI | 两个界限与点估计精度一致。均值和中位数用 d+1 位，OR/HR 用两位，百分比用一位。 |

Shell 的单元格示例决定空白格、纯人数格、区间和事件数等结构。示例中的 `xx.x` 与 `xx.xx` 不覆盖上述精度。

Runner 自动提供 `tfl_infer_precision(x)` 推断原始精度，`tfl_fmt_num(x, digits)` 格式化数字，`tfl_fmt_pct(n, N)` 返回带括号的百分比或空字符串，`tfl_fmt_npct(n, N, events = NULL)` 生成完整计数格。`tfl_fmt_pvalue(p)` 与 `tfl_fmt_ratio(x)` 分别处理 p 值及 OR/HR。`tfl_fmt_ci(lower, upper, digits)` 返回带括号的区间，digits 与点估计一致。
