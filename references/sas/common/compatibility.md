# OpenSAS 0.9.1 兼容性

> **自动预加载宏库（`SAS/tfl_macros.sas`，与 R 的 `R/tfl_io.R` 对等）**：沙箱运行前自动通过 `bootstrap.sas` 加载全部格式化与汇总宏（**无需 `%include` 或手写舍入/拼接代码**）。DATA 步输出列先声明 `length col0-col5 $200;` 后即可直接调用：
> - 格式化宏（DATA 步内，已内置半数远离零舍入、尾零保留、`-0.0` 归零与 `n=0/1` 边界）：
>   - `%tfl_fmt_num(value=, dp=, out=)`（保留 `dp` 位固定小数，缺值输出 `NE`）
>   - `%tfl_fmt_meansd(nn=, mean=, sd=, dp=, out=)`（按原始精度 `dp` 输出 `dp+1` 位 `Mean (SD)`：`n=0`→`NE`，`n=1`→`mean (NE)`）
>   - `%tfl_fmt_minmax(nn=, min=, max=, dp=, out=)`（按 `dp` 位输出 `Min, Max`）
>   - `%tfl_fmt_npct(n=, dn=, out=)` / `%tfl_fmt_npct_e(n=, dn=, e=, out=)` / `%tfl_fmt_ratio_npct(n=, dn=, out=)`（铁律边界：`0`、`(100)`、`(<0.1)`、`(>99.9)`、`(NE)`，严格保留单空格）
>   - `%tfl_fmt_pval(value=, out=)` / `%tfl_fmt_ratio(value=, out=)`
> - 整表与汇总宏：`%tfl_population`、`%tfl_header`、`%tfl_precision`、`%tfl_freq`、`%tfl_stats`、`%tfl_final`、`%tfl_export`。

变量、人群、分组、分母和行序必须来自当前材料。

字符分类按获批编码筛选。忽略大小写时，例如 `F7 = (upcase(strip(DCSREAS)) = 'COMPLETED');`，缺失不命中。展示标签仍为 `Completed`。排除型筛选另按标注处理缺失，保留原始列、标识符和区分大小写的键。

优先组合 DATA、SORT、FREQ、MEANS 和 TRANSPOSE。避免 PROC SQL SELECT INTO 宏变量、内联子查询和 SELECT UNION 拼接行框架；用 DATA 步生成行框架。ARRAY 声明用花括号，例如 `array counts{4} _temporary_ (4*0);`。

人数从已按受试者去重的人群数据计算，不把 CLASS 变量同时作为分析 VAR：

```sas
proc sort data=work.population out=work.population_u nodupkey;
  by GRPC USUBJID;
run;
proc freq data=work.population_u noprint;
  tables GRPC / out=work.den;
run;
/* work.den 的 COUNT 是各组已计算人数；以数据集传递，不用 SELECT INTO。 */
```

连续统计量必须显式声明 OUTPUT 统计量和别名。假设当前分析数值已映射为 AVAL，分组已映射为 GRPC：

```sas
proc means data=work.analysis nway noprint;
  class GRPC;
  var AVAL;
  output out=work.stats(drop=_TYPE_ _FREQ_)
    n=NN mean=MEAN std=SD median=MED min=MIN max=MAX;
run;
data work.formatted;
  set work.stats;
  length TXT_N TXT_MS TXT_MED TXT_MM $200;
  TXT_N=strip(put(NN,best12.));
  TXT_MS=strip(put(round(MEAN,.01),8.2)) || ' (' || strip(put(round(SD,.01),8.2)) || ')';
  TXT_MED=strip(put(round(MED,.01),8.2));
  TXT_MM=strip(put(round(MIN,.1),8.1)) || ', ' || strip(put(round(MAX,.1),8.1));
run;
```

例中假设原始精度 d=1，具体格式化与 n=0/1 处理采用同目录 table_macros.sas 中的宏。`CATS` 会吞掉分隔空格，不能用它拼接 `n (pct)`、`mean (SD)` 或 `min, max`。

转置字符展示值可以使用 `PROC TRANSPOSE ...; BY ORD; ID GRPC; VAR VAL; RUN;`，但不要给转置/MERGE 继承列做 `IF MISSING(P) THEN P=''` 的冗余补缺。本引擎会将该来源列错误推断为长度 1。缺失字符本来就是空白，直接复制；可以在 MERGE 前显式声明输出列长度：

```sas
data work.final;
  length col0-col4 $200;
  merge work.rows work.wide work.den_by_row;
  by ORD;
  col1=P;
  col2=L;
  col3=H;
  col4=A;
  keep col0-col4 N1-N4;
run;
```

所有源数据集和派生列必须事先正确创建并排序；例中 work.rows 已提供 col0 行标签，work.den_by_row 已提供 ADSL 实算的 N1-N4。上述 P/L/H/A 是示意分组代码，不能假定输入已存在；Overall 及空分组须按实际人群处理。分母辅助列须保留在最终 XPT，并在每个 `report_spec.columns[]` 项内给出 `header_n`，例如 `{"name":"col1","label":"Placebo (N={N})","header_n":{"column":"N1"}}`，不要把 header_n 放在 report_spec 顶层。
# 已验证的边界

基础 `PROC APPEND BASE=... DATA=... FORCE; RUN;` 已验证可用；请先让 BASE 与 DATA 的列类型和字符长度一致。
`PROC LIFETEST`、`PROC REG` 和 `PROC LOGISTIC` 可用。用沙箱核对具体选项与材料要求的统计方法，包含所需标准误和置信区间。
`PROC REG`、`PROC LOGISTIC` 也已在真实容器确认不支持；基础 `PROC UNIVARIATE ... OUTPUT ... MEAN=... MEDIAN=...` 可用，但不代表支持其所有选项。
ARRAY 使用花括号声明和显式变量列表：`array S{3} S01 S02 S03;`。双横线范围 `S01--S03` 在本引擎产生 `expected range end variable`，不要使用。
SAS 宏变量在单引号内不展开。宏内写 `libname out xport "/work/output/data/&xpt";` 及 `where PARAMCD="&pc";`；不能使用含宏变量的单引号字符串，否则输出文件会真的叫 `&xpt`，筛选也可能为空。固定常量路径可使用单引号。
同一程序多次调用导出宏时，OpenSAS 的 XPORT LIBREF 重绑定会让写入指向最后一个文件。每个文件必须有唯一的 1–8 位 LIBREF，例如 `%macro save(mem=,xpt=); libname &mem xport "/work/output/data/&xpt"; data &mem..final; set work.display; run; %mend;`。`&mem..final` 的两个点中，第一个结束宏变量名，第二个是 SAS 库/成员分隔符，不能少一个点。用唯一 mem 调用；不要复用常量 dout/outx。
连续分析某单元格只有1个非缺失值时，样本SD不可估计，仍保留完整 `mean (NE)` 或 `mean (.)` 结构，不能用 SD=0 或仅一个均值冒充完整统计；n=0 必须显示0，其他不可估计统计可用 NE/空白按报告规则处理。区间一端不可估计时允许如 `7.3 (3.9, NE)`，数值界限与点估计精度一致。
统计量算完后，展示时先按统一精度显式 ROUND 再 PUT：如 `put(round(MEAN,0.1),8.1)`、`put(round(SD,0.1),8.1)`；不提前舍入分析原值。实测直接 `put(24.45,8.1)`/`put(0.15,8.1)` 会因二进制边界得到24.4/0.1，而 ROUND后得到24.5/0.2。负数半位同样处理，显示负零归零。
构造 TEAE 总计/SOC/PT 的层级记录时，总计的 SOC/PT 和 SOC 小计的 PT 可能故意为空。使用 `PROC SUMMARY/MEANS ... NWAY MISSING; CLASS ...; VAR ONE; OUTPUT ... N=N;` 保留这些缺失 CLASS 组；省略 MISSING 会把总计和 SOC 小计整层丢掉。也可分层分别聚合，不能删除汇总层来绕过问题。最终行必须按 Shell 总计→SOC→其 PT 的层级顺序输出。


## OpenSAS 0.9.1 运行行为

- 长 `PUT` 输出行使用 `OPTIONS LINESIZE=MAX;` 避免截断。
- 默认 `YEARCUTOFF=1940`。处理两位年份时请核对日期解析窗口。
- 与 SAS 一致，`ORDER BY` 不接受直接使用汇总函数。先为汇总列设置别名，再按该列排序。

### 多参数 Lab / Vitals 高频避坑清单

- **先 `PROC SORT` 再 `BY`**：每次 `MERGE ...; BY ...;`、`PROC MEANS/FREQ/TRANSPOSE ...; BY ...;` 前都必须先对所有输入数据集按完全相同的 `BY` 变量显式排序。
- **`PROC TRANSPOSE` 语法**：`ID` 和 `VAR` 是独立语句，不能写在 `PROC TRANSPOSE` 语句选项中（应写 `proc transpose data=... out=... prefix=V; by ...; id grp; var val; run;`）。
- **提前声明字符长度与去空格**：每个 DATA 步（包含元数据/行框架/映射表如 `work.spec`）第一行必须先声明所有字符变量长度（如 `length PARAMCD $20 CAT $40 col0-col5 $200;`），避免首个短赋值把后续长值截断（如 `'NORMAL'→'NOR'`、`'SYSBP'→'SYS'`、`'NE'→$2` 截断 SD）；严禁写 `var1 || ' (' || var2` 或 `cats(..., ' ', ...)`（`||` 保留定长空格，`cats` 吞掉空格导致 `2/86` 粘连为 `2/862`），优先直接调用 `%tfl_fmt_meansd` / `%tfl_fmt_minmax` / `%tfl_fmt_npct` / `%tfl_fmt_ratio_npct`；**绝对不要用 `best12.` 格式化连续统计量**（吞尾零）。
- **`%tfl_precision` 仅传入原始观察值 `AVAL`**：严禁将派生 `CHG`/`PCHG` 叠进 `%tfl_precision` 输入，否则浮点减法尾差会把 `d` 误抬高 1 位导致 R/SAS 精度不一致。
- **语法注意**：OpenSAS 不支持 `notmissing()`（用 `not missing()`）；`PROC TRANSPOSE` 中 `PREFIX=V` 是 PROC 选项而非独立语句；`ID` 和 `VAR` 才是独立语句。
- **`if _N_=1 then set ...;` 必须配 `stop;`**：DATA 步若仅用 `if _N_=1 then set work.header;` 读入单行数据集且内部用多条 `output;` 构造行框架（无其他 `set`/`merge`），末尾**必须写 `stop;`**（或改为无条件 `set work.header;`），否则 OpenSAS 会多执行一轮循环导致整表行静默翻倍（如 21 行变 42 行）。
- **日期格式直接使用 `yymmdd10.`（严禁减 `3653` 天）**：OpenSAS 0.9.1 的 `put(TRTSDT, yymmdd10.)` 与 `year()`/`month()`/`day()` 均严格使用 SAS `1960-01-01` 纪元（例如 `2014-01-02`）；若 R 与 SAS 相差 10 年，根因在 R 端误对 `haven` 已解码的 `Date` 列做了 `as.Date(as.numeric(x), origin="1960-01-01")`，请修复 R 端为 `tfl_fmt_date(x)` 而不要在 SAS 中减 `3653`。
- **空行标签用空串 `""` 而非缺失符 `.`**：分组续行或空行标签列必须声明为字符并赋值 `""`，严禁写入 SAS 数值缺失符 `.`；`RETAIN` 语句中不能写 `$200` 长度说明（长度写在 `LENGTH`）。
- **避开不支持语法**：OpenSAS 不支持 `INPUT` 的 `&` 修饰符（用 DATA 步显式赋值加 `output` 构造元数据行框架），避免二维数组如 `array dn{3,4}` 与跨维度逗号参数传宏（改用一维数组或数据集 `MERGE`）。
- **大数据集先筛后算防 OOM**：读取 `ADLB` 等大型数据集时，在第一个 DATA 步尽早用 `where` 筛选目标 `PARAMCD` 与人群，并 `keep` 必要变量后再做汇总与转置。
- **空单元（`n=0` / `n=1`）**：`n=0` 时计数显示 `0`，`Mean (SD)` 可显示 `NE` 或 `NE (NE)`；`n=1` 时显示 `Mean (NE)`。

[OpenSAS 0.9.1 发布说明](https://github.com/kirha-ai/opensas/releases/tag/v0.9.1)

### 计数、配对及双语言核对

按受试者键去重后统计人数，另按符合条件的记录统计事件。只在最终展示时按统一精度使用 ROUND 并格式化。
重叠治疗组先按获批期别取并集再去重。配对变化量按同一参数、基线类型、受试者和访视计算。多条候选记录须按获批的分析标记或排序规则选取，不能依赖文件顺序。检查 Shell 的空白格、纯人数格及分母表头，只有动态 N 才用 `header_n` 配对 `N={N}`。先核对 `approved_rule_checks` 与独立清单，再检查 `tfl_compare` 的展示差异。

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
