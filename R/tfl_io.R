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
  length(unique(selected))
}

# Round the final display value only. Ties go away from zero, as with SAS ROUND.
tfl_round_display <- function(x, digits = 1L) {
  stopifnot(is.numeric(x), length(digits) == 1L, digits %in% 0:12)
  scale <- 10^digits
  z <- abs(x) * scale
  delta <- pmin(1e-9, 4 * .Machine$double.eps * pmax(1, z))
  value <- sign(x) * floor(z + 0.5 + delta) / scale
  value[!is.na(value) & value == 0] <- 0
  value
}
