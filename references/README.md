# TFL 编程参考

Pi 先确定本次出表语言，再调用 `tfl_reference` 读取对应参考。统计口径取自当前研究获批的 shell_annotation。

| 语言 | 工具调用 | 读取内容 |
|---|---|---|
| R | `tfl_reference(language="r", family="common")` | [R 输入输出与编程约定](r/common/programming.md) |
| R | `tfl_reference(language="r", family="demography"\|"safety"\|"efficacy")` 或传 `tfl_id` | 按表型路由的 R 模板（[R 加载清单](r/catalog.yaml)）：[人口学基线](r/demography/baseline.R)、[AE 汇总](r/safety/ae_summary.R)、[AE SOC/PT](r/safety/ae_soc_pt.R)、[纵向连续疗效](r/efficacy/continuous_change.R) |
| SAS | `tfl_reference(language="sas")` | OpenSAS 兼容性说明和可用模板列表 |
| SAS | `tfl_reference(language="sas", tfl_id=...)` | 按当前表的 Tracker、Shell 和数据域选取模板及宏。[SAS 模板目录](sas/README.md) · [加载清单](sas/catalog.yaml) |

两种语言均将公共约定放在 `common/`，表型示例放在相应类别下，旧参考保存在各语言的 `archive/`。R 的历史疗效和安全性程序可用于查阅算法，采用前需要核对当前研究变量、包依赖和 I/O 约定。
