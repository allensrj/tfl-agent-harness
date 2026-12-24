这是当前项目 SAS table 的写法规范，适用于生成、修复和审查。后面的程序是可适配的结构参考，不是当前表的输入配置。

按六步展开：1. 沿用上传目录引入数据；2. 在正文之前定义本表用到的宏；3. 读取、筛选分析数据；4. 从 ADSL 计算对应人群的表头大 N；5. 完成各 ADaM 的统计；6. 按 Shell 行序拼成 work.final 并导出 XPT。SAS 到此结束，PDF 交给独立渲染器。

写法要优雅、简洁、明朗：重复的频数/百分比与连续统计优先收进 tfl_freq、tfl_stats 一类的宏，只内联当前表实际用到的宏。正文保留明确的人群、变量、筛选、分母和行框架。使用一致而有意义的命名与简短口径注释，不堆砌无关宏、分支、循环、临时数据集或解释材料的大段注释。可以适配宏接口，不要求机械照搬示例。


表头大 N 从 ADSL 的相应人群及治疗映射实算，包含无事件或无测量的合格受试者。比例默认用该大 N；有女性子组、访视可评价 N1 等要求时，显式计算并传入该行的分母。按当前表要求区分受试者发生率和事件次数；频数去重宏不能用于事件次数。保留 Shell 要求的零例类别及计划访视。

work.final 的展示列按 col0、col1、...、colX 连续命名，首列为行标签，多标签列和统计列依次排列；每个展示字符列在首次赋值及 SET/MERGE 前声明足够长度，上游行框架和中间表中的同名标签列也要提前声明。多列行标签表（`row_label_columns > 1`）中，各层级标签必须严格分别输出到对应 `col0..col(k-1)`，前导分组列仅在每组首行输出、后续同组行留空 `""`，严禁将左列标题复制到右列、将右列访视/子标题复制回左侧分组列，或用 `" / "` 拼接塞进单列（后端跨全部行标签列及列内缩进层级联合校验 `required_row_labels`）。只保留展示列、实际被 header_n 引用的数值型 N1...Nn 及独立复核明确使用的参数码、访视码、统计项、层级键或分母等辅助字段，删除原始受试者标识和无关中间变量。report_spec.columns 必须同步使用这些真实列名。导出 final.xpt 的内部成员名保持 final，每个附加输出用独立 LIBREF。不得添加 PROC REPORT 或 ODS PDF/RTF。

示例中的治疗编码 1/2、Overall=3、Control/Active 标签、SYSBP/ACTOT、ITTFL/SAFFL/EFFFL 和访视 0/8/16 都要按本表材料替换；组数变化时同步调整组框架、ncols、Overall 编码和 report_spec。只输出当前 Shell/Tracker 要求的统计行和方法变体；没有要求时不要增添 P25/P75、SOC 层或 LOCF。共同基线只能在当前分析决策已允许时使用。

生存分析、MMRM/ANCOVA/CMH、加权统计等需实现各自要求的方法。下面的描述性宏不能替代模型估计、KM 分位数或模型置信区间。若另附历史已验证算法，仅借鉴其统计实现和引擎兼容模式；旧示例的项目名、治疗映射、精度和最终列结构不覆盖上述规范及当前材料。


总体、SOC、PT 等层级应分别从同一份完整事件集聚合。各层级去重输出到自己的数据集，避免在同一中间表上依次覆盖更细的粒度。按计划访视顺序处理连续性，使用经确认的访视配对键和漏访规则。按访视报告或汇总所有符合条件的记录时，分别落实各自的筛选范围。

涉及源派生记录和阈值时，先按任务包核对参数、访视、方法及字段取值，再对照批准标注。对精确边界使用与源数据表示精度相符的比较，保留大于或大于等于的差异。先算统计值和人数，再按报告规范舍入。

### 程序首部注释

R/SAS 程序首部使用任务契约 `program_header` 的英文 ASCII 注释，填入实际文件名、生成模型及 `(https://github.com/allensrj/tfl-agent-harness)`、创建日期、表目的和人群。Implementation Notes 记录输入、筛选及连接键，治疗组、Overall 与分母来源，行变量及统计定义，以及舍入与 PDF/XPT 导出。宿主未提供模型名时填写当前模型名。 示例中的文件名、日期、模型及方法须替换为本表实际值。

```sas
/*****************************************************************************
* Program Name    : 01_14_1_1.sas
* Author          : GPT-6 (https://github.com/allensrj/tfl-agent-harness)
* Create Date     : 2026-12-16
* Program Purpose : Generate baseline characteristics (Intent-to-Treat Population).
* ----------------------------------------------------------------------------
* Implementation Notes:
*   1. Input Datasets & Filtering:
*      - Filter ADAM.ADSL by ITTFL = 'Y' and join characteristics by USUBJID.
*   2. Column Grouping & Denominators:
*      - Column header N counts distinct ADSL subjects by TRT01PN levels 1 and 2; duplicate each subject into Overall group 3.
*   3. Row Variables & Definitions:
*      - Report SEX frequencies and n, mean (SD), median, quartiles and extrema for AGE and BMIBL.
*   4. Formatting & Output:
*      - Apply ironclad TFL rounding; export display XPT and render the landscape PDF.
*****************************************************************************/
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
