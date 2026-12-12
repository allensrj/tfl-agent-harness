# Source: RConsortium/submissions-pilot3-adam  submission/programs/tlf-primary.r
# https://github.com/RConsortium/submissions-pilot3-adam/tree/main/submission/programs
# Efficacy 类参考（备选栈）：Tplyr 分层汇总 + reporter 输出 PDF（三线表）

# Note to Reviewer
# To rerun the code below, please refer ADRG appendix.
# After required package are installed.
# The path variable needs to be defined by using example code below
#
# nolint start
# path <- list(
#  sdtm = "path/to/esub/tabulations/sdtm",   # Modify path to the sdtm location
#  adam = "path/to/esub/analysis/adam",    # Modify path to the adam location
#  output = "path/to/esub/.../output"    # Modify path to the output location
# )
# nolint end

## ----setup, message=FALSE------------------------------------------------------------------------------------------------------
# CRAN package, please using install.packages() to install
library(tidyr)
library(dplyr)
library(Tplyr)
library(reporter)
library(pilot3utils)

## ------------------------------------------------------------------------------------------------------------------------------
adas <- haven::read_xpt(file.path(path$adam, "adadas.xpt"))
adsl <- haven::read_xpt(file.path(path$adam, "adsl.xpt"))


## ------------------------------------------------------------------------------------------------------------------------------
adas <- adas %>%
  filter(
    EFFFL == "Y",
    ITTFL == "Y",
    PARAMCD == "ACTOT",
    ANL01FL == "Y"
  )


## ------------------------------------------------------------------------------------------------------------------------------
t <- tplyr_table(adas, TRTP) %>%
  set_pop_data(adsl) %>%
  set_pop_treat_var(TRT01P) %>%
  set_pop_where(EFFFL == "Y" & ITTFL == "Y") %>%
  set_distinct_by(USUBJID) %>%
  set_desc_layer_formats(
    "n" = f_str("xx", n),
    "Mean (SD)" = f_str("xx.x (xx.xx)", mean, sd),
    "Median (Range)" = f_str("xx.x (xxx;xx)", median, min, max)
  ) %>%
  add_layer(
    group_desc(AVAL, where = AVISITN == 0, by = "Baseline")
  ) %>%
  add_layer(
    group_desc(AVAL, where = AVISITN == 24, by = "Week 24")
  ) %>%
  add_layer(
    group_desc(CHG, where = AVISITN == 24, by = "Change from Baseline")
  )

hdr <- adas %>%
  distinct(TRTP, TRTPN) %>%
  arrange(TRTPN) %>%
  pull(TRTP)

# 表头标签：治疗组标签 + 动态 population N（reporter 的 define(label=...) 直接展示，
# 不需要 Tplyr/pharmaRTF 的 add_column_headers 占位语法）
pop_n <- adsl %>%
  filter(EFFFL == "Y", ITTFL == "Y") %>%
  count(TRT01P, name = "N") %>%
  mutate(lbl = paste0(TRT01P, " (N = ", N, ")"))
col_labels <- pop_n$lbl[match(hdr, pop_n$TRT01P)]

sum_data <- t %>%
  build() %>%
  nest_rowlabels() %>%
  select(row_label, var1_Placebo, `var1_Xanomeline Low Dose`, `var1_Xanomeline High Dose`)


## ------------------------------------------------------------------------------------------------------------------------------
model_portion <- efficacy_models(adas, "CHG", 24)


## ------------------------------------------------------------------------------------------------------------------------------
final <- bind_rows(sum_data, model_portion)


## ------------------------------------------------------------------------------------------------------------------------------
## 输出 PDF（三线表，reporter 范式）：
##   create_table(borders = c("top", "bottom")) → 顶线 + 底线，表头下线自动绘制，
##   无竖线、无内部横线；titles/footnotes 随表走，自然位于线框之外
tbl <- final %>%
  create_table(borders = c("top", "bottom")) %>%
  titles(
    "Protocol: CDISCPILOT01",
    "Population: Efficacy",
    "Table 14-3.01",
    "Primary Endpoint Analysis: ADAS Cog (11) - Change from Baseline to Week 24 - LOCF"
  ) %>%
  footnotes(
    "[1] Based on Analysis of covariance (ANCOVA) model with treatment and site group as factors and baseline value as a covariate.",
    "[2] Test for a non-zero coefficient for treatment (dose) as a continuous variable.",
    "[3] Pairwise comparison with treatment as a categorical variable: p-values without adjustment for multiple comparisons.",
    paste("Source:", file.path(path$output, "tlf-primary-pilot3.pdf")),
    format(Sys.time(), "%H:%M %A, %B %d, %Y")
  ) %>%
  define(row_label, label = "", width = 2.6, align = "left") %>%
  define(var1_Placebo, label = col_labels[hdr == "Placebo"], width = 1.4) %>%
  define(`var1_Xanomeline Low Dose`, label = col_labels[hdr == "Xanomeline Low Dose"], width = 1.4) %>%
  define(`var1_Xanomeline High Dose`, label = col_labels[hdr == "Xanomeline High Dose"], width = 1.4)

rpt <- create_report(
  file.path(path$output, "tlf-primary-pilot3.pdf"),
  output_type = "PDF",
  orientation = "landscape",
  font = "Times",
  font_size = 10
) %>%
  add_content(tbl, align = "left")

# Write out the PDF
write_report(rpt)
