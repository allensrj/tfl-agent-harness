# ============================================================================
# Program Name    : aesi_multisection.R
# Author          : GPT-6 (https://github.com/allensrj/tfl-agent-harness)
# Create Date     : 2026-12-16
# Program Purpose : Generate AESI incidence sections (Safety Set).
# ----------------------------------------------------------------------------
# Implementation Notes:
#   1. Input Datasets & Filtering:
#      - Use the supplied ADAE subset after approved safety and TEAE filters by subject.
#   2. Column Grouping & Denominators:
#      - Reuse the caller's ADSL safety denominators and treatment columns across all sections.
#   3. Row Variables & Definitions:
#      - Split on AESICAT; the supplied display function summarizes incidence by SOC and PT.
#   4. Formatting & Output:
#      - Apply ironclad TFL rounding; export display XPT and render the landscape PDF.
# ============================================================================

# Table 14.3.1.8: export one display XPT per AESI category for report_spec rendering.
# Use the approved AESI/TEAE filter to build adae_aesi. build_display() summarizes
# SOC/PT using the same safety denominators and the same columns for every section.
# Pass the returned report_spec and additional_reports to tfl_submit_r along with
# the program and approved shell_annotation_hash. The program writes the three XPTs;
# Harness renders the sections and publishes one PDF/XPT pair.

export_aesi_sections <- function(adae_aesi, build_display, columns, footnotes) {
  title <- paste(
    "Table 14.3.1.8 Summary of Treatment-Emergent Adverse Event of Special Interest (AESI)",
    "- by SOC and PT"
  )
  title_for <- function(category) paste(title, "Category:", category)
  report_spec <- list(title = title_for("All AESI"), columns = columns, footnotes = footnotes)
  additional_reports <- list(
    list(id = "orthostasis", xpt = "orthostasis.xpt", title = title_for("Orthostasis")),
    list(id = "dili", xpt = "dili.xpt", title = title_for("Drug-Induced Liver Injury"))
  )

  tfl_export_xpt(build_display(adae_aesi))
  tfl_export_section_xpt(
    build_display(adae_aesi[which(adae_aesi$AESICAT == "Orthostasis"), , drop = FALSE]),
    additional_reports[[1]]$xpt
  )
  tfl_export_section_xpt(
    build_display(adae_aesi[which(adae_aesi$AESICAT == "liver function tests requiring DILI monitoring"), , drop = FALSE]),
    additional_reports[[2]]$xpt
  )
  invisible(list(report_spec = report_spec, additional_reports = additional_reports))
}
