# ============================================================================
# Program Name    : baseline.R
# Author          : GPT-6 (https://github.com/allensrj/tfl-agent-harness)
# Create Date     : 2026-12-16
# Program Purpose : Generate age demographics (Safety Set).
# ----------------------------------------------------------------------------
# Implementation Notes:
#   1. Input Datasets & Filtering:
#      - Read ADSL where SAFFL = 'Y' and require one record per USUBJID.
#   2. Column Grouping & Denominators:
#      - Column header N counts distinct ADSL subjects by TRT01A for the two observed arms.
#   3. Row Variables & Definitions:
#      - Summarize AGE with n, mean (sample SD), median, minimum and maximum.
#   4. Formatting & Output:
#      - Apply ironclad TFL rounding; export display XPT and render the landscape PDF.
# ============================================================================

# Prefer tfl_submit_r(report_spec=...) for PDF. The reporter block illustrates direct rendering.
# Example: AGE summary in the safety population by actual treatment.
# Adapt filters, treatment ordering, statistics, precision, and labels to the confirmed shell_annotation.
library(haven)
library(dplyr)
library(reporter)

# Clinical half-away-from-zero rounding & negative-zero suppression.
summarize_continuous <- function(x, d = 0L) {
  x <- x[!is.na(x)]
  n <- length(x)
  if (n == 0L) return(c("0", "NE", "NE", "NE"))
  mean_txt <- tfl_fmt_num(mean(x), d + 1L)
  sd_txt <- if (n > 1L) tfl_fmt_num(sd(x), d + 1L) else "NE"
  c(
    as.character(n),
    paste0(mean_txt, " (", sd_txt, ")"),
    tfl_fmt_num(median(x), d + 1L),
    paste0(tfl_fmt_num(min(x), d), ", ", tfl_fmt_num(max(x), d))
  )
}

adsl <- tfl_read_adam("ADSL") %>% filter(SAFFL == "Y")
study_id <- paste(unique(na.omit(adsl$STUDYID)), collapse = ", ")
if (anyDuplicated(adsl$USUBJID)) stop("ADSL subject key is not unique")

# Order treatment arms deterministically (use TRT01AN when present, otherwise Shell order).
if ("TRT01AN" %in% names(adsl)) {
  group_tbl <- adsl %>%
    distinct(TRT01AN, TRT01A) %>%
    arrange(TRT01AN)
  groups <- as.character(group_tbl$TRT01A)
} else {
  groups <- sort(unique(as.character(adsl$TRT01A)), decreasing = TRUE)
}
if (length(groups) != 2L) stop("Adapt treatment group count to match the confirmed Shell.")

n1 <- sum(adsl$TRT01A == groups[1], na.rm = TRUE)
n2 <- sum(adsl$TRT01A == groups[2], na.rm = TRUE)

# Display columns MUST be placed last in XPT and match the Shell column order.
d <- tfl_infer_precision(adsl$AGE)
final_df <- data.frame(
  ROW = c("n", "Mean (SD)", "Median", "Min, Max"),
  GROUP1 = summarize_continuous(adsl$AGE[adsl$TRT01A == groups[1]], d = d),
  GROUP2 = summarize_continuous(adsl$AGE[adsl$TRT01A == groups[2]], d = d),
  check.names = FALSE,
  stringsAsFactors = FALSE
)

tbl <- create_table(final_df, borders = c("top", "bottom")) %>%
  define(ROW, label = "Statistic", width = 3.1) %>%
  define(GROUP1, label = sprintf("%s\n(N = %d)", groups[1], n1), width = 2.9, align = "center") %>%
  define(GROUP2, label = sprintf("%s\n(N = %d)", groups[2], n2), width = 2.9, align = "center") %>%
  titles("Table 14.1.5", "Demographics - Age", "Safety Set") %>%
  footnotes("Safety population. Age in years.")

rpt <- create_report(tfl_pdf_path(), output_type = "PDF", orientation = "landscape",
                     font = "Times", font_size = 10) %>%
  page_header(left = study_id, right = "Page [pg] of [tpg]") %>%
  page_footer(right = paste0("Output Generated: ", format(Sys.time(), "%Y-%m-%dT%H:%M:%S"))) %>%
  add_content(tbl, align = "left")
write_report(rpt)
tfl_export_xpt(final_df)
