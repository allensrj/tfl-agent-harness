# ============================================================================
# Program Name    : ae_soc_pt.R
# Author          : GPT-6 (https://github.com/allensrj/tfl-agent-harness)
# Create Date     : 2026-12-16
# Program Purpose : Generate TEAE incidence by SOC and PT (Safety Set).
# ----------------------------------------------------------------------------
# Implementation Notes:
#   1. Input Datasets & Filtering:
#      - Filter ADSL by SAFFL = 'Y' and ADAE by SAFFL and TRTEMFL = 'Y'.
#   2. Column Grouping & Denominators:
#      - Column header N counts distinct ADSL subjects by TRT01A, plus Overall. Compare event TRTA to each arm.
#   3. Row Variables & Definitions:
#      - Count distinct USUBJID separately for any TEAE, each AEBODSYS and nested AEDECOD.
#   4. Formatting & Output:
#      - Apply ironclad TFL rounding; export display XPT and render the landscape PDF.
# ============================================================================

# Prefer tfl_submit_r(report_spec=...) for PDF. The reporter block illustrates direct rendering.
# Example: Treatment-Emergent Adverse Events by System Organ Class (SOC) and Preferred Term (PT).
# Aggregate Overall, SOC, and PT levels independently from the full event set before combining.
library(haven)
library(dplyr)
library(reporter)

adsl <- tfl_read_adam("ADSL") %>% filter(SAFFL == "Y")
study_id <- paste(unique(na.omit(adsl$STUDYID)), collapse = ", ")
adae <- tfl_read_adam("ADAE") %>%
  filter(SAFFL == "Y", TRTEMFL == "Y") %>%
  mutate(
    AEBODSYS = ifelse(is.na(AEBODSYS) | trimws(AEBODSYS) == "", "Uncoded", AEBODSYS),
    AEDECOD  = ifelse(is.na(AEDECOD)  | trimws(AEDECOD)  == "", "Uncoded", AEDECOD)
  )

group_tbl <- adsl %>% distinct(TRT01AN, TRT01A) %>% arrange(TRT01AN)
groups <- as.character(group_tbl$TRT01A)
ns <- sapply(groups, function(g) sum(adsl$TRT01A == g, na.rm = TRUE))
n_all <- nrow(adsl)

summarize_level <- function(df_sub, label) {
  vals <- vapply(seq_along(groups), function(i) {
    tfl_fmt_npct(n_distinct(df_sub$USUBJID[df_sub$TRTA == groups[i]]), ns[i])
  }, character(1))
  c(label, vals, tfl_fmt_npct(n_distinct(df_sub$USUBJID), n_all))
}

rows <- list(summarize_level(adae, "Any TEAE"))
soc_order <- adae %>%
  group_by(AEBODSYS) %>%
  summarise(n_subj = n_distinct(USUBJID), .groups = "drop") %>%
  arrange(desc(n_subj), AEBODSYS)

for (soc in soc_order$AEBODSYS) {
  sub_soc <- filter(adae, AEBODSYS == soc)
  rows[[length(rows) + 1L]] <- summarize_level(sub_soc, soc)
  pt_order <- sub_soc %>%
    group_by(AEDECOD) %>%
    summarise(n_subj = n_distinct(USUBJID), .groups = "drop") %>%
    arrange(desc(n_subj), AEDECOD)
  for (pt in pt_order$AEDECOD) {
    rows[[length(rows) + 1L]] <- summarize_level(filter(sub_soc, AEDECOD == pt), paste0("  ", pt))
  }
}

mat <- do.call(rbind, rows)
final_df <- as.data.frame(mat, stringsAsFactors = FALSE)
names(final_df) <- c("ROW", paste0("COL", seq_len(length(groups) + 1L)))

# Export complete display XPT; paginate PDF cleanly by complete SOC blocks when long.
tbl <- create_table(final_df, borders = c("top", "bottom")) %>%
  define(ROW, label = "System Organ Class\n  Preferred Term", width = 3.5)
col_w <- round((8.9 - 3.5) / (length(groups) + 1L), 2)
for (i in seq_along(groups)) {
  tbl <- tbl %>% define(paste0("COL", i), label = sprintf("%s\n(N = %d)", groups[i], ns[i]), width = col_w, align = "center", standard_eval = TRUE)
}
tbl <- tbl %>%
  define(paste0("COL", length(groups) + 1L), label = sprintf("Overall\n(N = %d)", n_all), width = col_w, align = "center", standard_eval = TRUE) %>%
  titles("Table 14.3.1.2", "Treatment-Emergent Adverse Events by SOC and PT", "Safety Set") %>%
  footnotes("Safety Population.")

rpt <- create_report(tfl_pdf_path(), output_type = "PDF", orientation = "landscape", font = "Times", font_size = 10) %>%
  page_header(left = study_id, right = "Page [pg] of [tpg]") %>%
  page_footer(right = paste0("Output Generated: ", format(Sys.time(), "%Y-%m-%dT%H:%M:%S"))) %>%
  add_content(tbl, align = "left")
write_report(rpt)
tfl_export_xpt(final_df)
