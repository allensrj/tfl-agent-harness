# Source: RConsortium/submissions-pilot3-adam  submission/programs/tlf-efficacy.r
# https://github.com/RConsortium/submissions-pilot3-adam/tree/main/submission/programs
# Efficacy 类参考：ANCOVA/emmeans 统计 + reporter 输出 PDF（本项目表格输出的主范式）

# Note to Reviewer
# To rerun the code below, please refer ADRG appendix.
# After required package are installed.
# The path variable needs to be defined by using example code below
#
# nolint start
# path <- list(
#   adam = "path/to/esub/analysis/adam",      # Modify path to the adam location
#   output = "path/to/esub/analysis/output"   # Modify path to the output location
# )
# nolint end

## ------------------------------------------------------------------------------------------------------------------------------
# Working directory requires write permission
if (file.access(".", 2) != 0) {
  warning(
    "The working directory '", normalizePath("."), "' is not writable.\n",
    "Please change it to a location with write permission."
  )
}


## ----setup, message=FALSE------------------------------------------------------------------------------------------------------
knitr::opts_chunk$set(echo = TRUE)

# CRAN package, please using install.packages() to install
library(dplyr)
library(haven)
library(reporter)
library(emmeans)
library(pilot3utils)


## ------------------------------------------------------------------------------------------------------------------------------
adsl <- read_xpt(file.path(path$adam, "adsl.xpt"))
adlb <- read_xpt(file.path(path$adam, "adlbc.xpt"))


## ------------------------------------------------------------------------------------------------------------------------------

itt <- adsl[adsl[["ITTFL"]] == "Y", c("STUDYID", "USUBJID")]

adlb1 <- adlb %>%
  dplyr::right_join(itt, by = c("STUDYID", "USUBJID")) %>%
  subset(TRTPN %in% c(0, 81) & PARAMCD == "GLUC" & !is.na(AVISITN)) %>%
  mutate(TRTPN = ifelse(TRTPN == 0, 99, TRTPN)) # change treatment order for pairwise comparison

## Fit data for linear model
gluc_lmfit <- adlb1 %>%
  filter(AVISITN == 20) %>%
  lm(CHG ~ BASE + TRTPN, data = .)

## Raw summary statistics
t10 <- adlb1 %>%
  filter(AVISITN == 0) %>%
  group_by(TRTPN, TRTP) %>%
  summarise(
    N = n(),
    mean_bl = mean(BASE),
    sd_bl = sd(BASE)
  )

t11 <- adlb1 %>%
  filter(AVISITN == 20, !is.na(CHG), !is.na(BASE)) %>%
  group_by(TRTPN, TRTP) %>%
  summarise(
    N_20 = n(),
    mean_chg = mean(CHG),
    sd_chg = sd(CHG),
    mean = mean(AVAL),
    sd = sd(AVAL)
  )

## Calculate LS mean
t12 <- emmeans(gluc_lmfit, "TRTPN")

## Merge and format data for reporting
apr0ancova1 <- merge(t10, t11) %>%
  merge(t12) %>%
  mutate(emmean_sd = SE * sqrt(df)) %>%
  mutate(
    Trt = c("Xanomeline High Dose", "Placebo"),
    N1 = N,
    Mean1 = pilot3utils::fmt_est(mean_bl, sd_bl),
    N2 = N_20,
    Mean2 = pilot3utils::fmt_est(mean, sd),
    N3 = N_20,
    Mean3 = pilot3utils::fmt_est(mean_chg, sd_chg),
    CI = pilot3utils::fmt_ci(emmean, lower.CL, upper.CL)
  ) %>%
  select(Trt:CI)

apr0ancova1


## ------------------------------------------------------------------------------------------------------------------------------
t2 <- data.frame(pairs(t12))

## Treatment Comparison
apr0ancova2 <- t2 %>%
  mutate(
    lower = estimate - 1.96 * SE,
    upper = estimate + 1.96 * SE
  ) %>%
  mutate(
    comp = "Xanomeline High Dose vs. Placebo",
    mean = pilot3utils::fmt_ci(estimate, lower, upper),
    p = pilot3utils::fmt_pval(p.value)
  ) %>%
  select(comp:p)

apr0ancova2


## ------------------------------------------------------------------------------------------------------------------------------
### Calculate root mean square and save data in output folder
apr0ancova3 <- data.frame(rmse = paste0(
  "Root Mean Squared Error of Change = ",
  formatC(sqrt(mean((gluc_lmfit$residuals)^2)), digits = 2, format = "f", flag = "0")
))

apr0ancova3


## ------------------------------------------------------------------------------------------------------------------------------
## 三线表 PDF 输出（reporter，项目主范式）：
##   - create_table(borders = c("top", "bottom"))：顶线 + 底线；表头下线自动绘制，
##     无竖线、无内部横线；禁止 borders = "none"/"all"/"outside"/"inside"/"body"
##   - spanning_header(from, to, label) 做多级表头，各级自带分隔线
##   - define(var, label = ..., width = ..., align = ...) 控制列头/列宽/对齐
##   - titles()/footnotes() 挂在 table_spec 上随表走（自然位于线框之外）；
##     挂在 report 上则每页页底重复（本例：标题随表、脚注落页底）
##   - 多个内容块同一页堆叠：add_content(..., page_break = FALSE)
tbl_1 <- apr0ancova1 %>%
  create_table(borders = c("top", "bottom")) %>%
  titles("ANCOVA of Change from Baseline at Week 20") %>%
  spanning_header(from = "N1", to = "Mean1", label = "Baseline[1]") %>%
  spanning_header(from = "N2", to = "Mean2", label = "Week 20") %>%
  spanning_header(from = "N3", to = "CI", label = "Change from Baseline") %>%
  define(Trt, label = "Treatment", width = 1.6, align = "left") %>%
  define(N1, label = "N", width = 0.5) %>%
  define(Mean1, label = "Mean (SD)", width = 1.1) %>%
  define(N2, label = "N", width = 0.5) %>%
  define(Mean2, label = "Mean (SD)", width = 1.1) %>%
  define(N3, label = "N", width = 0.5) %>%
  define(Mean3, label = "Mean (SD)", width = 1.1) %>%
  define(CI, label = "LS Mean (95% CI)[2]", width = 1.8)


## ------------------------------------------------------------------------------------------------------------------------------
## 堆叠的第二张子表（pairwise 比较）：page_break = FALSE 与上表同页
tbl_2 <- apr0ancova2 %>%
  create_table(borders = c("top", "bottom")) %>%
  define(comp, label = "Pairwise Comparison", width = 3.2, align = "left") %>%
  define(mean, label = "Difference in LS Mean (95% CI)[2]", width = 2.2) %>%
  define(p, label = "p-Value", width = 0.9)


## ------------------------------------------------------------------------------------------------------------------------------
## RMSE 单行文本块
txt_rmse <- create_text(apr0ancova3$rmse)


## ------------------------------------------------------------------------------------------------------------------------------
rpt <- create_report(
  file.path(path$output, "tlf-efficacy-pilot3.pdf"),
  output_type = "PDF",
  orientation = "landscape",
  font = "Times",
  font_size = 10
) %>%
  add_content(tbl_1, align = "left", page_break = FALSE) %>%
  add_content(tbl_2, align = "left", page_break = FALSE) %>%
  add_content(txt_rmse, align = "left") %>%
  footnotes(
    "[1] Table is based on participants who have observable data at Baseline and Week 20.",
    "[2] Based on an Analysis of covariance (ANCOVA) model with treatment and baseline value as covariates.",
    "CI = Confidence Interval, LS = Least Squares, SD = Standard Deviation",
    paste("Table generated on:", Sys.time()),
    "Source: [pilot3: adam-adsl; adlbc]"
  )

write_report(rpt)
