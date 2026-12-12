# SAS Table 模板

写法原则：**六步正文、两项核心宏、明确的行骨架、最小 final**。宏定义集中在开头，注释说明口径与输入契约；统计宏不混入展示排版。

`catalog.yaml` 是唯一加载清单，路径均相对于本目录。修改已有代码直接编辑正文；更换文件、增加模板、改变类别关联或专用算法的触发条件，集中修改清单，不再分散修改 Python 路径。

| 目录 | 内容 |
|---|---|
| `common/table_macros.sas` | `tfl_freq`、`tfl_stats` 及精度、ADSL 表头、final 辅助宏 |
| `common/table_style.md` | 三个模型阶段共同遵守的写法、精度与 final 规范 |
| `common/longitudinal_macros.sas` | 连续参数-访视原值/变化值的共用计算流程 |
| `demography/baseline.sas` | 人口学分类 + 连续基线统计 |
| `safety/ae_summary.sas` | 固定行 AE 汇总 |
| `safety/ae_soc_pt.sas` | 总计/SOC/PT 分层发生率 |
| `safety/continuous_change.sas` | 安全性连续指标与变化值 |
| `efficacy/continuous_change.sas` | 分开的 OC/LOCF 疗效描述统计 |
| `common/compatibility.md` | OpenSAS 兼容模式与已验证边界 |
| `algorithms/` | 评分项遍历、Kaplan–Meier 等按条件加载的专用算法 |
| `archive/` | 未注册、不会自动注入的历史示例 |

在 Pi 中调用 `tfl_reference(language="sas")` 查看可用模板。研究已预处理时，传入当前表的 `tfl_id` 即可读取适用的模板、宏和兼容性说明。

## 宏接口

```sas
/* 原始参数 -> 统一精度，只有元数据明确时才用 digits= 指定。 */
%tfl_precision(data=work.original,var=AVAL,out=work.prec,digits=AUTO);

/* 行-组-受试者记录 + 完整分母网格 -> 每格 n (%)。 */
%tfl_freq(data=work.incidence,cells=work.cells,out=work.long,pctdp=1);

/* 参数/访视单元的原值 + 完整单元网格 -> 每格连续统计。 */
%tfl_stats(data=work.analysis,cells=work.statcells,out=work.statlong);

/* 已确定的行序 + 统计长表 + ADSL 表头 N -> col0-colX。 */
%tfl_final(rows=work.rows,data=work.long,den=work.header,start=1,ncols=3);
%tfl_export;
```

字段的职责保持单一：`PARAMN` 标识原始参数，`BLOCK` 标识连续统计单元，`STAT` 标识统计行，`ROWID` 标识最终行序，`GRP` 标识展示组。`DP` 是源精度，`DN` 是显式分母，`VALUE` 是已经格式化的展示字符串。

`tfl_stats` 的 STAT：1=n，2=Mean (SD)，3=Median，4=P25，5=P75，6=Min, Max。不需要的统计行从 Shell 行骨架中省略；不要增加 Shell 未要求的行。

final 的展示列统一 `$200`、按 `col0-colX` 命名，仅额外保留数值型 `N1-Nncols` 供 `header_n` 读取。XPT 的内部成员名保持 `final`。

## 接入具体表前

替换示例治疗编码/标签、人口标志、参数和访视框架；确认唯一分析记录、单位、原值精度以及 ADSL/可评价分母的区别。多于两组治疗时同时调整组映射、Overall 编码、`ncols=` 和 report-spec。使用多个文件时给每个文件不同的 LIBREF。

详细写法与精度规范见同目录 [common/table_style.md](common/table_style.md) 与 [common/compatibility.md](common/compatibility.md)。

## 工作台自动加载

本目录已由默认 SAS 生成、修复、审查三步自动读取，单表与批量共用。按清单先加载 common，再按 Tracker 类别与表结构选择正文及 includes，最后按条件加入算法；每次调用重新读清单和文件。不要把源码搬到会话的 input_file/output 或只保留构建出来的 program.sas。

工作台启动会校验清单及全部已注册参考（当前 12 个文件）；Docker 镜像自带整个 prompts 目录。在每轮的 `generation/repair/review-references.json` 可核对清单和实际文件的哈希。显式设置 `TFL_SAS_PROMPT_DIR` 时保持自定义提示词优先，不额外叠加这里的内置参考。

## 更换或新增模板

1. 编辑或添加 `demography/`、`safety/`、`efficacy/` 中的 `.sas`。
2. 在 `catalog.yaml` 的 `templates` 下登记 ID、file、必要的 includes，以及单文件示例用的标题/报告配置。
3. 在 `routing` 中把适用类别/结构关联到该 ID；值设为 `null` 时，该类只加载 common。
4. 构建工具的 `--template` 可选项会自动读取清单。新增代码文件但不登记，不会影响工作台。
5. 如需新增专用算法，登记到 `algorithms`：用 `match_note` 明确匹配 Tracker 的 Programming Note，并写清借鉴范围。

所有路径必须留在当前参考库内。无效 YAML、缺文件、空文件、错误模板 ID 会报错，避免“改了文件但系统仍用别处的旧参考”。
