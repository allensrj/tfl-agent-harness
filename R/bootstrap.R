options(warn = 1)
source("/work/harness/tfl_io.R", local = .GlobalEnv)
setwd("/work/output")

.tfl_format_error <- function(e) {
  msg <- tryCatch(
    if (requireNamespace("rlang", quietly = TRUE)) {
      paste(capture.output(print(e)), collapse = "\n")
    } else {
      conditionMessage(e)
    },
    error = function(...) conditionMessage(e)
  )
  paste(msg, collapse = "\n")
}

tryCatch(
  withCallingHandlers(
    source("/work/job/program.R", local = .GlobalEnv, echo = FALSE),
    warning = function(w) cat("\n[TFL_WARNING] ", conditionMessage(w), "\n", sep = "", file = stderr())
  ),
  error = function(e) {
    cat("\n[TFL_ERROR_BEGIN]\n", .tfl_format_error(e), "\n[TFL_ERROR_END]\n", sep = "", file = stderr())
    quit(save = "no", status = 1L)
  }
)
