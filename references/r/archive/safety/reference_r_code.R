# Source: pharmaverse/examples  tlg/adverse_events.R
# https://github.com/pharmaverse/examples/tree/main/tlg
# Safety 类参考：tern/rtables AE SOC/PT 计数表 + cards ARD 路线，reporter 输出 PDF

# The path variable needs to be defined by using example code below
#
# nolint start
# path <- list(
#   adam = "path/to/esub/analysis/adam",      # Modify path to the adam location
#   output = "path/to/esub/analysis/output"   # Modify path to the output location
# )
# nolint end

## ----r setup, message=FALSE, warning=FALSE, results='hold'--------------------
library(pharmaverseadam)
library(tern)
library(dplyr)

adsl <- adsl %>%
  df_explicit_na()

adae <- adae %>%
  df_explicit_na()

## ----r preproc----------------------------------------------------------------
adae <- adae %>%
  var_relabel(
    AEBODSYS = "MedDRA System Organ Class",
    AEDECOD = "MedDRA Preferred Term"
  ) %>%
  filter(SAFFL == "Y")

# Define the split function
split_fun <- drop_split_levels

## ----r table------------------------------------------------------------------
lyt <- basic_table(show_colcounts = TRUE) %>%
  split_cols_by(var = "ACTARM") %>%
  add_overall_col(label = "All Patients") %>%
  analyze_num_patients(
    vars = "USUBJID",
    .stats = c("unique", "nonunique"),
    .labels = c(
      unique = "Total number of patients with at least one adverse event",
      nonunique = "Overall total number of events"
    )
  ) %>%
  split_rows_by(
    "AEBODSYS",
    child_labels = "visible",
    nested = FALSE,
    split_fun = split_fun,
    label_pos = "topleft",
    split_label = obj_label(adae$AEBODSYS)
  ) %>%
  summarize_num_patients(
    var = "USUBJID",
    .stats = c("unique", "nonunique"),
    .labels = c(
      unique = "Total number of patients with at least one adverse event",
      nonunique = "Total number of events"
    )
  ) %>%
  count_occurrences(
    vars = "AEDECOD",
    .indent_mods = -1L
  ) %>%
  append_varlabels(adae, "AEDECOD", indent = 1L)

result <- build_table(lyt, df = adae, alt_counts_df = adsl)

result

## ----output PDF（三线表，reporter）----------------------------------------------
# 交付物必须是 PDF：rtables 结果先转 data.frame，再交给 reporter
library(reporter)

result_df <- rtables::as_result_df(result)

rpt <- create_report(
  file.path(path$output, "tlf-ae-rtables-pilot3.pdf"),
  output_type = "PDF",
  orientation = "landscape",
  font = "Times",
  font_size = 10
) %>%
  add_content(
    create_table(result_df, borders = c("top", "bottom")) %>%
      titles("Adverse Events by System Organ Class and Preferred Term"),
    align = "left"
  )

write_report(rpt)

## ----r message=FALSE, warning=FALSE-------------------------------------------
library(pharmaverseadam) # for clinical trial data
library(dplyr) # for data manipulation
library(cards) # for creating analysis result displays

## ----r------------------------------------------------------------------------
# Filter to include only subjects marked as part of the safety population
adsl <- pharmaverseadam::adsl |>
  filter(SAFFL == "Y")
# Load adverse event data
adae <- pharmaverseadam::adae |>
  filter(SAFFL == "Y" & TRTEMFL == "Y")

## ----r------------------------------------------------------------------------
# Create an ARD that stacks hierarchical data of adverse events
# Grouping by treatment, system organ class, and preferred term
ae_ard <- ard_stack_hierarchical(
  data = adae,
  by = TRT01A, # Note: by variables must be present in the denominator dataset
  variables = c(AEBODSYS, AETERM),
  statistic = ~ c("n", "p"), # Calculate count and percentage
  denominator = adsl,
  id = USUBJID,
  over_variables = TRUE,
  overall = TRUE
)

# Filter adae and adsl with trt01a set to "Total" and create a new ARD for the total column
adae2 <- adae |>
  mutate(TRT01A = "Total")
adsl2 <- adsl |>
  mutate(TRT01A = "Total")

ae2_ard <- ard_stack_hierarchical(
  data = adae2,
  by = TRT01A, # Note: by variables must be present in the denominator dataset
  variables = c(AEBODSYS, AETERM),
  denominator = adsl2,
  statistic = ~ c("n", "p"),
  id = USUBJID,
  over_variables = TRUE,
  overall = TRUE
) |>
  filter(group2 == "TRT01A" | variable == "TRT01A") # filter to stats we need

## ----r------------------------------------------------------------------------
ae3_ard <- bind_ard(ae_ard, ae2_ard) |>
  # reshape the data
  shuffle_card(fill_hierarchical_overall = "ANY EVENT") |>
  # transform group-level freqs/pcts into a singular "bigN" row
  prep_big_n(vars = "TRT01A") |>
  # for nested variables, fill any missing values with "ANY EVENT"
  prep_hierarchical_fill(vars = c("AEBODSYS", "AETERM"), fill = "ANY EVENT") |>
  mutate(TRT01A = ifelse(TRT01A == "Overall TRT01A", "Total", TRT01A))

# create ordering columns, sort by AEBODSYS
ordering_aebodsys <- ae3_ard |>
  filter(TRT01A == "Total", stat_name == "n", AETERM == "ANY EVENT") |>
  arrange(desc(stat)) |>
  mutate(ord1 = row_number()) |>
  select(AEBODSYS, ord1)

# sort by AETERM after AEBODSYS order
ordering_aeterm <- ae3_ard |>
  filter(TRT01A == "Total", stat_name == "n") |>
  group_by(AEBODSYS) |>
  arrange(desc(stat)) |>
  mutate(ord2 = row_number()) |>
  select(AEBODSYS, AETERM, ord2)

# join on our ordering columns and keep required columns
ae4_ard <- ae3_ard |>
  full_join(ordering_aebodsys, by = "AEBODSYS") |>
  full_join(ordering_aeterm, by = c("AEBODSYS", "AETERM")) |>
  select(AEBODSYS, AETERM, ord1, ord2, stat, stat_name, TRT01A)

## ----output PDF（三线表，reporter）----------------------------------------------
# ARD → 展示用宽表：每行一个 SOC/PT，每列一个治疗组的 "n (pct%)" 字符串，
# 再按三线表契约交给 reporter（交付物必须是 PDF，不用 print_to_gt/gt 充当交付物）
library(tidyr)
library(reporter)

final_df <- ae4_ard %>%
  pivot_wider(names_from = stat_name, values_from = stat) %>%
  mutate(
    display = case_when(
      n == 0             ~ "0",
      p >= 0.995         ~ sprintf("%d (>99%%)", n),
      p > 0 & p <= 0.01  ~ sprintf("%d (<1%%)", n),
      TRUE               ~ sprintf("%d (%.1f%%)", n, 100 * p)
    )
  ) %>%
  select(AEBODSYS, AETERM, ord1, ord2, TRT01A, display) %>%
  pivot_wider(names_from = TRT01A, values_from = display, values_fill = "0") %>%
  arrange(ord1, ord2) %>%
  mutate(
    rowlabel = ifelse(AETERM == "ANY EVENT", AEBODSYS, paste0("  ", AETERM))
  ) %>%
  select(rowlabel, Placebo, `Xanomeline Low Dose`, `Xanomeline High Dose`, Total)

# 表头标签：治疗组标签 + 动态 denominator N（对应 tfrmt 的 big_n 效果）
big_n <- adsl %>%
  count(TRT01A, name = "N") %>%
  mutate(lbl = paste0(TRT01A, " (N = ", N, ")"))
total_n <- nrow(adsl)

tbl <- final_df %>%
  create_table(borders = c("top", "bottom")) %>%
  titles("Table 14-3.05  Adverse Events by System Organ Class and Preferred Term",
         "Safety Population") %>%
  footnotes("Source: ADAE; Program: adverse_events.R") %>%
  define(rowlabel, label = "System Organ Class\n  Preferred Term", width = 2.8, align = "left") %>%
  define(Placebo, label = big_n$lbl[big_n$TRT01A == "Placebo"], width = 1.4) %>%
  define(`Xanomeline Low Dose`, label = big_n$lbl[big_n$TRT01A == "Xanomeline Low Dose"], width = 1.4) %>%
  define(`Xanomeline High Dose`, label = big_n$lbl[big_n$TRT01A == "Xanomeline High Dose"], width = 1.4) %>%
  define(Total, label = paste0("Total (N = ", total_n, ")"), width = 1.4)

rpt <- create_report(
  file.path(path$output, "tlf-ae-pilot3.pdf"),
  output_type = "PDF",
  orientation = "landscape",
  font = "Times",
  font_size = 10
) %>%
  add_content(tbl, align = "left")

write_report(rpt)
