# ============================================================================
# Program Name    : ae_summary.R
# Author          : GPT-6 (https://github.com/allensrj/tfl-agent-harness)
# Create Date     : 2026-12-16
# Program Purpose : Generate the overall adverse event summary (Safety Set).
# ----------------------------------------------------------------------------
# Implementation Notes:
#   1. Input Datasets & Filtering:
#      - Read ADSL and ADAE where SAFFL = 'Y'; keep TRTEMFL = 'Y' events linked by USUBJID.
#   2. Column Grouping & Denominators:
#      - Column header N counts distinct ADSL subjects by TRT01A and across arms for Overall. Match TRTA to each arm.
#   3. Row Variables & Definitions:
#      - Count unique subjects with any TEAE, AESER = 'Y' or severe AESEV.
#   4. Formatting & Output:
#      - Apply ironclad TFL rounding; export display XPT and render the landscape PDF.
# ============================================================================

# Prefer tfl_submit_r(report_spec=...) for PDF. The reporter block illustrates direct rendering.
# Example: Overall Summary of Treatment-Emergent Adverse Events (TEAE).
# Adapt population flag, treatment mapping, category flags, and zero formatting to shell_annotation.
library(haven)
library(dplyr)
library(reporter)

adsl <- tfl_read_adam("ADSL") %>% filter(SAFFL == "Y")
study_id <- paste(unique(na.omit(adsl$STUDYID)), collapse = ", ")
if (anyDuplicated(adsl$USUBJID)) stop("ADSL subject key is not unique")
adae <- tfl_read_adam("ADAE") %>%
  filter(SAFFL == "Y", TRTEMFL == "Y") %>%
  semi_join(adsl %>% select(USUBJID), by = "USUBJID")

group_tbl <- adsl %>%
  distinct(TRT01AN, TRT01A) %>%
  arrange(TRT01AN)
groups <- as.character(group_tbl$TRT01A)
ns <- sapply(groups, function(g) sum(adsl$TRT01A == g, na.rm = TRUE))
n_all <- nrow(adsl)

count_cat <- function(df_sub) {
  vals <- vapply(seq_along(groups), function(i) {
    n <- n_distinct(df_sub$USUBJID[df_sub$TRTA == groups[i]])
    tfl_fmt_npct(n, ns[i])
  }, character(1))
  c(vals, tfl_fmt_npct(n_distinct(df_sub$USUBJID), n_all))
}

rows <- list(
  list(label = "Subjects with at least one TEAE", df = adae),
  list(label = "Subjects with at least one serious TEAE", df = filter(adae, AESER == "Y")),
  list(label = "Subjects with at least one severe TEAE", df = filter(adae, toupper(AESEV) == "SEVERE"))
)

mat <- do.call(rbind, lapply(rows, function(r) c(r$label, count_cat(r$df))))
col_names <- c("ROW", paste0("COL", seq_len(length(groups) + 1L)))
final_df <- as.data.frame(mat, stringsAsFactors = FALSE)
names(final_df) <- col_names

tbl <- create_table(final_df, borders = c("top", "bottom")) %>%
  define(ROW, label = "Category", width = 3.2)
col_w <- round((8.9 - 3.2) / (length(groups) + 1L), 2)
for (i in seq_along(groups)) {
  tbl <- tbl %>% define(paste0("COL", i), label = sprintf("%s\n(N = %d)", groups[i], ns[i]), width = col_w, align = "center", standard_eval = TRUE)
}
tbl <- tbl %>%
  define(paste0("COL", length(groups) + 1L), label = sprintf("Overall\n(N = %d)", n_all), width = col_w, align = "center", standard_eval = TRUE) %>%
  titles("Table 14.3.1.1", "Overall Summary of Treatment-Emergent Adverse Events", "Safety Set") %>%
  footnotes("Safety Population.")

rpt <- create_report(tfl_pdf_path(), output_type = "PDF", orientation = "landscape", font = "Times", font_size = 10) %>%
  page_header(left = study_id, right = "Page [pg] of [tpg]") %>%
  page_footer(right = paste0("Output Generated: ", format(Sys.time(), "%Y-%m-%dT%H:%M:%S"))) %>%
  add_content(tbl, align = "left")
write_report(rpt)
tfl_export_xpt(final_df)
