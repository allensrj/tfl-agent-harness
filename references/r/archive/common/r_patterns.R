# ============================================================================
# R 正确范式集（临床 TLF 出表）
# 本文件与各 category 目录下的 reference_r_code.R 一起注入 prompt，作为
# 程序架构与代码风格参考。每个范式对应一类模型高频错误，生成代码时优先套用。
#
# 适用约定：
#   - 输入数据为 ADaM .xpt 文件，用 haven::read_xpt 读取；
#   - 最终交付物为 PDF 文件，用 reporter 输出（create_table/titles/footnotes/
#     define/spanning_header/create_report/add_content/write_report）；
#   - 统计汇总用 dplyr/tidyr（必要时 rtables/tern、cards/tfrmt），
#     最终都要整理成一个「展示用 data.frame」再交给 reporter。
# ============================================================================


## ---------------------------------------------------------------------------
## 范式 1：读取 xpt 并保留变量标签
## 错误写法：read.dta / foreign::read.xport（标签丢失且类型错乱）
## ---------------------------------------------------------------------------
library(haven)
library(dplyr)
library(tidyr)

adam_dir <- "input_file/Dataset"   # 项目内固定相对路径

adsl <- read_xpt(file.path(adam_dir, "adsl.xpt"))
adsl_labels <- sapply(adsl, function(x) attr(x, "label"))

# haven 读入的字符变量通常保持 character；数值变量带 labelled 属性，
# 参与运算前用 zap_labels() 去掉标签类，避免 dplyr 汇总时报类型错误。
adsl <- adsl %>% mutate(across(where(haven::is.labelled), haven::zap_labels))


## ---------------------------------------------------------------------------
## 范式 2：人群筛选 + 治疗组因子定序
## 错误写法：直接用字符型 TRT01P 分组（字母序 ≠ 展示序），Overall 列缺失
## ---------------------------------------------------------------------------
adsl_ana <- adsl %>%
  filter(ITTFL == "Y") %>%
  mutate(
    TRT01P = factor(TRT01P, levels = c("Placebo", "Xanomeline Low Dose", "Xanomeline High Dose"))
  )
# Overall 列：复制一份并把分组统一成 "Overall"，与原数据 rbind 后一并汇总
adsl_all <- adsl_ana %>% mutate(TRT01P = factor("Overall", levels = c(levels(adsl_ana$TRT01P), "Overall")))
trt_levels <- c(levels(adsl_ana$TRT01P), "Overall")


## ---------------------------------------------------------------------------
## 范式 3：受试者级去重计数
## 错误写法：n() 直接数行（同一受试者多条记录会重复计数）
## ---------------------------------------------------------------------------
n_subj <- adsl_ana %>%
  group_by(TRT01P) %>%
  summarise(n = n_distinct(USUBJID), .groups = "drop")


## ---------------------------------------------------------------------------
## 范式 4：分类变量 n (%) 与 dummy frame（0-count 分类也要显示）
## 错误写法：只对出现过的分类计数（n=0 的行在表中消失）
## ---------------------------------------------------------------------------
denom <- adsl_ana %>% group_by(TRT01P) %>% summarise(N = n_distinct(USUBJID), .groups = "drop")

race_frame <- expand_grid(
  TRT01P = factor(levels(adsl_ana$TRT01P), levels = levels(adsl_ana$TRT01P)),
  RACE = c("WHITE", "BLACK OR AFRICAN AMERICAN", "AMERICAN INDIAN OR ALASKA NATIVE")
)

race_counts <- race_frame %>%
  left_join(
    adsl_ana %>% group_by(TRT01P, RACE) %>% summarise(n = n_distinct(USUBJID), .groups = "drop"),
    by = c("TRT01P", "RACE")
  ) %>%
  left_join(denom, by = "TRT01P") %>%
  mutate(
    n = replace_na(n, 0L),
    display = sprintf("%d (%.1f%%)", n, 100 * n / N)
  )


## ---------------------------------------------------------------------------
## 范式 5：连续变量统计——na.rm 与固定显示顺序
## 错误写法：mean(x) 遇 NA 返回 NA；统计量按字母序排列
## ---------------------------------------------------------------------------
cont_stats <- adsl_ana %>%
  group_by(TRT01P) %>%
  summarise(
    n        = sum(!is.na(AGE)),
    mean_sd  = sprintf("%.1f (%.2f)", mean(AGE, na.rm = TRUE), sd(AGE, na.rm = TRUE)),
    median   = sprintf("%.1f", median(AGE, na.rm = TRUE)),
    min_max  = sprintf("%.0f, %.0f", min(AGE, na.rm = TRUE), max(AGE, na.rm = TRUE)),
    .groups  = "drop"
  ) %>%
  # 长表 + 数值排序键：统计标签的展示顺序由 ord_stat 决定，不依赖字母序
  pivot_longer(-TRT01P, names_to = "stat", values_to = "value") %>%
  mutate(ord_stat = match(stat, c("n", "mean_sd", "median", "min_max")))


## ---------------------------------------------------------------------------
## 范式 6：拼宽表——行标签 + 每个治疗列一个展示列
## 最终展示 data.frame 的「契约」：
##   ord      数值排序键（隐藏，不进 RTF）
##   rowlabel 首列行标签
##   col1..colK 各治疗组（含 Overall）的展示字符串，列序 = 表壳列序
## ---------------------------------------------------------------------------
wide <- cont_stats %>%
  select(TRT01P, stat, value) %>%
  pivot_wider(names_from = TRT01P, values_from = value, values_fill = "0")

final_df <- wide %>%
  mutate(
    ord = 1L,
    rowlabel = recode(stat,
      "n"       = "n",
      "mean_sd" = "Mean (SD)",
      "median"  = "Median",
      "min_max" = "Min, Max"
    )
  ) %>%
  arrange(ord) %>%
  select(rowlabel, all_of(trt_levels))


## ---------------------------------------------------------------------------
## 范式 7：reporter 输出 PDF——三线表（本项目唯一的表格输出范式）
## 错误写法 1：把表格 writeLines/toString 成 .out/.txt —— 交付物必须是 PDF
## 错误写法 2：create_table 用默认 borders = "none" —— 只有表头下线，
##             缺顶线和底线，不是三线表
## 三线表契约：
##   - create_table(df, borders = c("top", "bottom"))：顶线 + 底线；
##     表头下线由 reporter 自动绘制，任何 borders 取值下均无竖线、无内部横线；
##     禁止 "all"/"outside"/"inside"/"body"（会画出竖线或方框）
##   - 多级表头用 spanning_header(from, to, label)，各级自带分隔线，
##     不要把多级表头拼进一个字符串
##   - titles()/footnotes() 挂在 table_spec 上（跟随该表），footnote 自然位于
##     底线之下、线框之外；report 级 footnotes() 则每页页底重复
##   - define(var, label = ..., width = ..., align = ...) 控制列头/列宽/对齐，
##     column_defaults() 设统一默认；首列行标签列 label = ""、align = "left"
##   - create_report(output_type = "PDF", font = "Times", font_size = 10)
##     （Times/Arial 为比例字体；默认 Courier 是等宽风格）
##   - 多个内容块同一页堆叠：add_content(..., page_break = FALSE)
## 展示契约（与 shell 一致）：
##   - 标题：Table number / Table title / Analysis population 作为 titles() 的
##     独立字符串逐行传入（自动逐行居中），不得拼接成一行
##   - 表头：define 的 label 用 "\n" 显式分行——治疗标签/(N = xx)/n (%) 各占一行
##   - 命名：rpt_name = "table<顺序号>_<表号>.pdf"（如 table01_14_1_2.pdf）
##   - 宽度预算：landscape letter 默认左右边距各 1 英寸 → 可用 9.0 英寸，
##     所有 define 的 width 之和必须 ≤ 可用宽度 − 0.1 安全余量（默认 8.9；
##     正好等于预算时 reporter 仍可能把放不下的列挪到下一页，实测复现）；
##     不够时 set_margins(left=0.5, right=0.5) 预算扩到 10.0（目标 9.9）；
##     收窄靠 rowlabel 1.6–2.2、统计列 1.0–1.2、长表头 \n 分行
## ---------------------------------------------------------------------------
library(reporter)

dir.create("output/pdf", recursive = TRUE, showWarnings = FALSE)

# 表头标签：治疗组标签 + 动态 denominator N + 统计口径，"\n" 分行（示意）
col_labels <- paste0(trt_levels, "\n(N = ", denom$N, ")\nn (%)")

tbl <- final_df %>%
  create_table(borders = c("top", "bottom")) %>%
  titles(
    "Table 14.1.2",
    "Demographics and Baseline Characteristics",
    "Intent-to-Treat Population"
  ) %>%
  footnotes("Abbreviation: SD = Standard deviation.") %>%
  define(rowlabel, label = "", width = 2.2, align = "left") %>%
  define(col1, label = col_labels[1], width = 1.1) %>%
  define(col2, label = col_labels[2], width = 1.1) %>%
  define(col3, label = col_labels[3], width = 1.1) %>%
  define(col4, label = col_labels[4], width = 1.1)
# 宽度合计 2.2 + 4 × 1.1 = 6.6 ≤ 9.0，整表一页放下

rpt <- create_report(
  file.path("output/pdf", "table01_14_1_2.pdf"),
  output_type = "PDF",
  orientation = "landscape",
  font = "Times",
  font_size = 10
) %>%
  add_content(tbl, align = "left")

write_report(rpt)


## ---------------------------------------------------------------------------
## 范式 8：命名空间与常见陷阱
## ---------------------------------------------------------------------------
# 1. dplyr::filter / dplyr::select 会被 stats::filter / MASS::select 覆盖，
#    报错 "unused argument" / "object not found" 时先加 dplyr:: 前缀。
# 2. rtables 的 analyze/summarize 与 dplyr 动词同名，二者不要同时 library
#    或显式 rtables:: 前缀。
# 3. haven 的 labelled 向量不能做 mean/sd：先 haven::zap_labels()。
# 4. pivot_wider 的列名来自因子水平，含空格/括号时后续引用要用反引号，
#    或先 janitor::clean_names() / 统一改成 col1..colK 再拼展示表头。
# 5. 字符型百分比用 sprintf 一次性格式化，不要在出表阶段再做数值运算。
