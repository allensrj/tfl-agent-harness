# Prefer tfl_submit_r(report_spec=...) for PDF. The reporter block illustrates direct rendering.
# Example: Longitudinal Continuous Endpoint (Observed Case & LOCF sections in one PDF/XPT).
# Adapt dataset, PARAMCD, AVISITN/AVISIT, population flag, treatment variable, and precision to shell_annotation.
library(haven)
library(dplyr)
library(reporter)

tfl_round <- function(x, digits = 0L) {
  posneg <- sign(x)
  res <- trunc(abs(x) * 10^digits + 0.5 + sqrt(.Machine$double.eps)) / 10^digits * posneg
  ifelse(res == 0, 0, res)
}

fmt_num <- function(x, digits = 1L) {
  if (length(x) == 0L || is.na(x)) return("NE")
  sprintf(paste0("%.", digits, "f"), tfl_round(x, digits))
}

summarize_vec <- function(x, d = 1L) {
  x <- x[!is.na(x)]
  n <- length(x)
  if (n == 0L) return(c("0", "NE", "NE", "NE"))
  c(
    as.character(n),
    paste0(fmt_num(mean(x), d + 1L), " (", if (n > 1L) fmt_num(sd(x), d + 2L) else "NE", ")"),
    fmt_num(median(x), d),
    paste0(fmt_num(min(x), d), ", ", fmt_num(max(x), d))
  )
}

build_section <- function(df_sec, visits, groups, d = 1L) {
  out <- list()
  for (v in visits) {
    sub_v <- filter(df_sec, AVISIT == v)
    stats_mat <- sapply(groups, function(g) summarize_vec(sub_v$AVAL[sub_v$TRTP == g], d = d))
    overall <- summarize_vec(sub_v$AVAL, d = d)
    block <- data.frame(
      VISIT = c(v, "", "", ""),
      STAT  = c("n", "Mean (SD)", "Median", "Min, Max"),
      stringsAsFactors = FALSE
    )
    for (i in seq_along(groups)) block[[paste0("COL", i)]] <- stats_mat[, i]
    block[[paste0("COL", length(groups) + 1L)]] <- overall
    out[[length(out) + 1L]] <- block
  }
  bind_rows(out)
}

adsl <- tfl_read_adam("ADSL") %>% filter(EFFFL == "Y")
study_id <- paste(unique(na.omit(adsl$STUDYID)), collapse = ", ")
bds <- tfl_read_adam("ADCIBC") %>% filter(EFFFL == "Y", PARAMCD == "CIBICVAL")
group_tbl <- adsl %>% distinct(TRT01PN, TRT01P) %>% arrange(TRT01PN)
groups <- as.character(group_tbl$TRT01P)
ns <- sapply(groups, function(g) sum(adsl$TRT01P == g, na.rm = TRUE))
n_all <- nrow(adsl)
visits <- bds %>% distinct(AVISITN, AVISIT) %>% arrange(AVISITN) %>% pull(AVISIT)

oc_df <- build_section(filter(bds, ANL01FL == "Y", is.na(DTYPE) | trimws(DTYPE) == ""), visits, groups, d = 1L)
locf_df <- build_section(filter(bds, toupper(DTYPE) == "LOCF"), visits, groups, d = 1L)

make_table <- function(df, subtitle) {
  tbl <- create_table(df, borders = c("top", "bottom")) %>%
    define(VISIT, label = "Visit", width = 1.6) %>%
    define(STAT, label = "Statistic", width = 1.4)
  col_w <- round((8.9 - 3.0) / (length(groups) + 1L), 2)
  for (i in seq_along(groups)) {
    tbl <- tbl %>% define(paste0("COL", i), label = sprintf("%s\n(N = %d)", groups[i], ns[i]), width = col_w, align = "center", standard_eval = TRUE)
  }
  tbl %>%
    define(paste0("COL", length(groups) + 1L), label = sprintf("Overall\n(N = %d)", n_all), width = col_w, align = "center", standard_eval = TRUE) %>%
    titles("Table 14.2.1", paste("Endpoint Summary -", subtitle), "Efficacy Set") %>%
    footnotes("Efficacy Population.")
}

# Explicit page_break = TRUE AFTER the first section so each section occupies its own page.
rpt <- create_report(tfl_pdf_path(), output_type = "PDF", orientation = "landscape", font = "Times", font_size = 10) %>%
  page_header(left = study_id, right = "Page [pg] of [tpg]") %>%
  page_footer(right = paste0("Output Generated: ", format(Sys.time(), "%Y-%m-%dT%H:%M:%S"))) %>%
  add_content(make_table(oc_df, "Observed Case"), align = "left", page_break = TRUE) %>%
  add_content(make_table(locf_df, "LOCF"), align = "left", page_break = FALSE)
write_report(rpt)

# Combine sections into one XPT with leading RPTID metadata column and display columns last.
final_xpt <- bind_rows(
  mutate(oc_df, RPTID = "primary"),
  mutate(locf_df, RPTID = "locf")
) %>% select(RPTID, everything())
tfl_export_xpt(final_xpt)
