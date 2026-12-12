# OpenSAS 0.9.1 兼容性

变量、人群、分组、分母、精度和行序必须来自当前材料。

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
  TXT_MS=strip(put(round(MEAN,.01),8.2)) || ' (' || strip(put(round(SD,.001),8.3)) || ')';
  TXT_MED=strip(put(round(MED,.1),8.1));
  TXT_MM=strip(put(round(MIN,.1),8.1)) || ', ' || strip(put(round(MAX,.1),8.1));
run;
```

例中假设原始精度 d=1，具体格式化与 n=0/1 处理采用同目录 table_macros.sas 中的宏；材料明确指定不同精度时适配。`CATS` 会吞掉分隔空格，不能用它拼接 `n (pct)`、`mean (SD)` 或 `min, max`。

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
连续分析某单元格只有1个非缺失值时，样本SD不可估计，仍保留完整 `mean (NE)` 或 `mean (.)` 结构，不能用 SD=0 或仅一个均值冒充完整统计；n=0 必须显示0，其他不可估计统计可用 NE/空白按报告规则处理。区间一端不可估计时允许如 `7.3 (3.9, NE)`，精度和分隔空格仍遵循Shell。
统计量算完后，展示时先按Shell精度显式 ROUND 再 PUT：如 `put(round(MEAN,0.1),8.1)`、`put(round(SD,0.01),8.2)`；不提前舍入分析原值。实测直接 `put(24.45,8.1)`/`put(0.15,8.1)` 会因二进制边界得到24.4/0.1，而 ROUND后得到24.5/0.2。负数半位同样处理，显示负零归零。
构造 TEAE 总计/SOC/PT 的层级记录时，总计的 SOC/PT 和 SOC 小计的 PT 可能故意为空。使用 `PROC SUMMARY/MEANS ... NWAY MISSING; CLASS ...; VAR ONE; OUTPUT ... N=N;` 保留这些缺失 CLASS 组；省略 MISSING 会把总计和 SOC 小计整层丢掉。也可分层分别聚合，不能删除汇总层来绕过问题。最终行必须按 Shell 总计→SOC→其 PT 的层级顺序输出。


## OpenSAS 0.9.1 运行行为

- 长 `PUT` 输出行使用 `OPTIONS LINESIZE=MAX;` 避免截断。
- 默认 `YEARCUTOFF=1940`。处理两位年份时请核对日期解析窗口。
- 与 SAS 一致，`ORDER BY` 不接受直接使用汇总函数。先为汇总列设置别名，再按该列排序。

[OpenSAS 0.9.1 发布说明](https://github.com/kirha-ai/opensas/releases/tag/v0.9.1)

### 计数、配对及双语言核对

按受试者键去重后统计人数，另按符合条件的记录统计事件。只在最终展示时按获批精度使用 ROUND 并格式化。
重叠治疗组先按获批期别取并集再去重。配对变化量按同一参数、基线类型、受试者和访视计算。多条候选记录须按获批的分析标记或排序规则选取，不能依赖文件顺序。检查 Shell 的空白格、纯人数格及分母表头，只有动态 N 才用 `header_n` 配对 `N={N}`。先核对 `approved_rule_checks` 与独立清单，再检查 `tfl_compare` 的展示差异。
