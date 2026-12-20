# The only stable R I/O contract. Mounted read-only by the trusted runner.
tfl_read_adam <- function(name) {
  if (!grepl("^[A-Za-z][A-Za-z0-9_]*$", name)) stop("Invalid ADaM name")
  directory <- Sys.getenv("TFL_DATA_DIR")
  files <- list.files(directory, full.names = TRUE)
  matching <- files[toupper(tools::file_path_sans_ext(basename(files))) == toupper(name)]
  if (length(matching) != 1L) stop("Dataset missing or ambiguous: ", name)
  extension <- tolower(tools::file_ext(matching))
  if (extension == "sas7bdat") return(haven::read_sas(matching))
  if (extension %in% c("xpt", "xport")) return(haven::read_xpt(matching))
  stop("Unsupported dataset extension")
}

tfl_pdf_path <- function() Sys.getenv("TFL_PDF_PATH")
tfl_xpt_path <- function() Sys.getenv("TFL_XPT_PATH")
tfl_spec_path <- function() Sys.getenv("TFL_SPEC_PATH")

.tfl_write_display_xpt <- function(final_df, path, name = NULL) {
  if (!is.data.frame(final_df) || ncol(final_df) == 0L || nrow(final_df) == 0L)
    stop("Export a nonempty final display data.frame")
  # SAS V5 transport is widely readable. Keep names at most 8 characters.
  if (any(nchar(names(final_df)) > 8L)) stop("XPT column names must be <=8 characters")
  haven::write_xpt(final_df, path, version = 5, name = name)
  invisible(path)
}

tfl_export_xpt <- function(final_df) {
  .tfl_write_display_xpt(final_df, tfl_xpt_path())
}

tfl_export_section_xpt <- function(final_df, filename) {
  if (!is.character(filename) || length(filename) != 1L || is.na(filename) ||
      !grepl("^[A-Za-z][A-Za-z0-9_-]{0,47}\\.xpt$", filename) ||
      tolower(filename) %in% c("output.xpt", "final.xpt"))
    stop("Use a distinct section .xpt filename matching additional_reports$xpt")
  # The V5 member name is limited to 8 characters independently of the filename.
  .tfl_write_display_xpt(final_df, file.path(dirname(tfl_xpt_path()), filename), name = "SECTION")
}

# Use the same subject set for each numerator, denominator and sort key.
tfl_n_subjects <- function(id, include = rep(TRUE, length(id))) {
  if (!is.logical(include) || length(include) != length(id))
    stop("Use one logical inclusion flag per record")
  selected <- id[!is.na(include) & include]
  if (anyNA(selected) || any(trimws(as.character(selected)) == ""))
    stop("Selected records have missing subject keys")
  if (is.character(selected) || is.factor(selected)) selected <- trimws(as.character(selected))
  length(unique(selected))
}

# Round the final display value only. Ties go away from zero, matching SAS ROUND() 1e-12 fuzz.
tfl_round_display <- function(x, digits = 1L) {
  stopifnot(is.numeric(x), length(digits) == 1L, digits %in% 0:12)
  scale <- 10^digits
  z <- abs(x) * scale
  delta <- pmin(1e-9, 1e-12 * pmax(1, z))
  value <- sign(x) * floor(z + 0.5 + delta) / scale
  value[!is.na(value) & value == 0] <- 0
  value
}

# Infer d once per parameter from original values pooled across arms and visits.
tfl_infer_precision <- function(x, max_digits = 3L) {
  stopifnot(length(max_digits) == 1L, max_digits >= 0, max_digits == trunc(max_digits))
  cap <- as.integer(min(3L, max_digits))
  x <- x[is.finite(x)]
  for (d in 0L:cap) {
    rounded <- round(x, d)
    tolerance <- 2 * .Machine$double.eps * pmax(abs(x), abs(rounded))
    if (all(abs(x - rounded) <= tolerance)) return(d)
  }
  cap
}

tfl_fmt_num <- function(x, digits = 1L, na_str = "NE") {
  out <- sprintf("%.*f", as.integer(digits), tfl_round_display(as.numeric(x), digits))
  out[!is.finite(x)] <- na_str
  out
}

tfl_fmt_pct <- function(n, N) {
  sizes <- c(length(n), length(N))
  len <- max(sizes)
  stopifnot(all(sizes %in% c(1L, len)))
  if (len == 0L) return(character(0))
  n <- rep_len(as.double(n), len)
  N <- rep_len(as.double(N), len)
  stopifnot(all(is.finite(n) & n == trunc(n) & n >= 0),
            all(is.na(N) | (is.finite(N) & N == trunc(N) & N >= n)))
  out <- character(len)
  miss_den <- is.na(N) | N == 0
  out[miss_den] <- "(NE)"
  pos <- !miss_den & n > 0
  out[pos & n == N] <- "(100)"
  mid <- pos & n < N
  lt <- mid & (1000 * n < N)
  gt <- mid & (1000 * (N - n) < N)
  out[lt] <- "(<0.1)"
  out[gt] <- "(>99.9)"
  reg <- mid & !lt & !gt
  if (any(reg)) {
    nn <- n[reg]
    dd <- N[reg]
    # Use the integer remainder for half-away rounding, before formatting.
    tenths <- (1000 * nn) %/% dd
    tenths <- tenths + as.double(2 * ((1000 * nn) %% dd) >= dd)
    out[reg] <- paste0("(", sprintf("%.1f", tenths / 10), ")")
  }
  out
}

tfl_fmt_npct <- function(n, N, events = NULL) {
  sizes <- c(length(n), length(N), if (!is.null(events)) length(events))
  len <- max(sizes)
  stopifnot(all(sizes %in% c(1L, len)))
  if (len == 0L) return(character(0))
  n <- rep_len(as.double(n), len)
  N <- rep_len(as.double(N), len)
  pct <- tfl_fmt_pct(n, N)
  out <- paste0(sprintf("%.0f", n), ifelse(nzchar(pct), " ", ""), pct)
  if (!is.null(events)) {
    events <- rep_len(as.double(events), len)
    stopifnot(all(is.finite(events) & events == trunc(events) & events >= n),
              all(n != 0 | events == 0))
    out <- paste0(out, " [", sprintf("%.0f", events), "]")
  }
  out
}

tfl_fmt_pvalue <- function(p, na_str = "NE") {
  stopifnot(all(is.na(p) | (p >= 0 & p <= 1)))
  out <- tfl_fmt_num(p, 4L, na_str)
  out[!is.na(p) & p < 0.0001] <- "<0.0001"
  out
}

tfl_fmt_ratio <- function(x, na_str = "NE") tfl_fmt_num(x, 2L, na_str)

tfl_fmt_ci <- function(lower, upper, digits = 1L, sep = ", ", na_str = "NE") {
  paste0("(", tfl_fmt_num(lower, digits, na_str), sep, tfl_fmt_num(upper, digits, na_str), ")")
}

# Format ADaM date columns as ISO YYYY-MM-DD. haven::read_xpt()/read_sas()
# already decodes SAS date columns to R Date objects (1970-01-01 epoch), so
# calling as.Date(as.numeric(x), origin = "1960-01-01") would shift dates back 10 years.
tfl_fmt_date <- function(x, na_str = "") {
  if (length(x) == 0L) return(character(0))
  d <- if (inherits(x, "Date")) {
    x
  } else if (inherits(x, "POSIXt")) {
    as.Date(x)
  } else if (is.numeric(x)) {
    as.Date(x, origin = "1960-01-01")
  } else {
    as.Date(as.character(x))
  }
  out <- format(d, "%Y-%m-%d")
  out[is.na(d)] <- na_str
  out
}
