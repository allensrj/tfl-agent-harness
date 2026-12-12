import os
import shutil
import subprocess

import pandas as pd
import pyreadstat
import pytest
from docx import Document
from pypdf import PdfReader
from reportlab.pdfgen import canvas

from harness import sas_workflow
from harness.common import HarnessError, read_json
from harness.project import HARNESS_ROOT
from harness.reused.pdf_checks import verify_pdf
from harness.reused.r_static import run_static_r_checks
from harness.reused.report_pdf import title_lines
from harness.reused.sas_reports import (
    ReportSpec,
    extract_required_continuation_sections,
    validate_display_row_labels,
    validate_summary_blocks_by_columns,
)
from harness.reused.shell_parser import parse_shell_docx, parse_title, record_to_dict
from harness.reused.statistical_checks import check_statistical_relationships
from harness.service import dispatch
from harness.specs import extract_programming_note_visits, validate_spec
from scripts.create_demo import create_demo


def report_config(title="Table 14.1.1 Example Safety Set"):
    return {"title": title, "columns": [
        {"name": "ROW", "label": "Statistic"},
        {"name": "VALUE", "label": "Placebo (N={N})", "header_n": {"column": "N1"}},
    ]}


def report_task(note="", **display):
    return {
        "payload": {"shell": {
            "table_number": "14.1.1", "analysis_population": "Safety Set",
            "programming_note": note, "table": {"column_count": 2, "row_label_columns": 1},
        }, "tracker": {"original": {}}},
        "spec": {"display": display},
    }


@pytest.mark.parametrize("r_mode", [False, True])
@pytest.mark.parametrize("allow_all_zero", [False, True])
def test_report_spec_all_zero_table_is_blocking_unless_approved(tmp_path, r_mode, allow_all_zero):
    task = report_task(allow_all_zero=allow_all_zero)
    errors, reports = sas_workflow.prepare_report_spec({"report_spec": report_config()}, task, None)
    assert errors == []
    output_dir = tmp_path / ("outputs" if r_mode else "outputs/data")
    primary_xpt = "output.xpt" if r_mode else "final.xpt"
    output_dir.mkdir(parents=True)
    pyreadstat.write_xport(pd.DataFrame({"ROW": ["Event", "Other"], "VALUE": ["0 (0.0)", "0"], "N1": [8, 8]}),
                           output_dir / primary_xpt, file_format_version=5)
    kwargs = {"xpt_dir": output_dir, "primary_xpt": primary_xpt} if r_mode else {}
    result, outputs = sas_workflow.check(tmp_path, task, reports, None, **kwargs)
    if allow_all_zero:
        assert result["status"] == "pass"
        warning, = result["reports"]["primary"]["pdf_warnings"]
        assert (warning["check"], warning["severity"]) == ("all_zero_table", "warning")
        assert outputs["pdf"].is_file()
    else:
        assert result["status"] == "fail"
        assert "全部" in result["issues"][0]["message"] and "0" in result["issues"][0]["message"]
        assert outputs == {}


@pytest.mark.parametrize("population", [
    "Modified Intent-to-Treat Set", "Modified Intention-to-Treat Set", "Intent-to-treat Set",
    "Intention-to-Treat Set", "mITT Set", "Safety Set", "Efficacy Set", "Pharmacokinetic Set",
    "PK Set", "All Screened Subjects Set", "All Randomized Subjects Set", "All Treated Subjects Set",
    "Enrolled Set", "Randomized Set",
])
def test_population_suffixes_without_line_breaks(population):
    assert parse_title(f"Subject Disposition {population}", "14.1.1") == ("Subject Disposition", None, population)


def test_docx_title_lines_population_part_and_category(tmp_path):
    doc = Document()
    doc.add_paragraph("Table 14.3.1.8\nSummary of AESI by SOC and PT\nDouble-Blind Part\nSafety Set")
    doc.add_paragraph("Category: All AESI")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 1).text = "Placebo (N = xx)"
    table.cell(1, 0).text = "Subjects with at least One TEAE"
    table.cell(1, 1).text = "xx (xx.x)"
    path = tmp_path / "shell.docx"
    doc.save(path)
    record, = parse_shell_docx(path)
    shell = record_to_dict(record)
    assert record.population == shell["analysis_population"] == "Safety Set"
    assert record.part == "Double-Blind Part"
    assert record.title_text == "Summary of AESI by SOC and PT Category: All AESI"
    assert "Safety Set Category: All AESI" in record.raw_title
    for model_title in (
        "Table 14.3.1.8\nSummary of AESI by SOC and PT\nSafety Set\nCategory: All AESI",
        "Table 14.3.1.8 Summary of AESI by SOC and PT SAFETY SET Category: All AESI",
    ):
        spec = ReportSpec.model_validate(report_config(model_title))
        assert title_lines(spec, shell) == ["Table 14.3.1.8", record.title_text, "Safety Set"]


PLACEHOLDERS = [
    "SOC 1", "PT 1", "PT 2", "PT …", "SOC …", "ATC Level 2 …", "ATC Level 3 …",
    "Lab Test 1 (Unit)", "Lab Test (Unit)", "Visit 1", "Visit 2", "Visit 2 – 2 h", "Visit 2 - 2 h",
    "Category for Protocol Deviation", "Subcategory for Protocol Deviation", "……", "………….", ".....", "…..",
]
CLINICAL_LABELS = [
    "Day 1 - 2 h", "Day 15/Early Term", "Baseline", "Worst-Case Post-Baseline [1]", "Grade 1",
    "Stage 1", "Type 1 Diabetes", "Dose Adjustment Related to COVID-19-n (%) [4]",
    "Other", "Missing", "Total", "No Data",
]


@pytest.mark.parametrize("label", PLACEHOLDERS)
def test_placeholder_cannot_be_exported_in_either_stub(label):
    shell = {"table": {"row_label_columns": 2}}
    for name in ("PARAM", "ROW"):
        data = {"PARAM": [""], "ROW": ["n"], "A": [3]}
        data[name][0] = label
        with pytest.raises(ValueError, match="Shell 占位") as exc:
            validate_display_row_labels(data, list(data), shell,
                                        annotation={"display": {"row_label_overrides": {"Original": label}}})
        assert label in str(exc.value)


def test_annotation_rejects_placeholder_required_labels_and_accepts_clinical_labels(tmp_path):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    task = dispatch(str(root), "get-task", {"tfl_id": "01_14_1_1"})["task"]
    spec = read_json(root / "demo-shell_annotation.json")
    for label in PLACEHOLDERS:
        spec["display"]["required_row_labels"] = [label]
        with pytest.raises(HarnessError) as exc:
            validate_spec(spec, task)
        assert exc.value.code == "SPEC_INVALID"
        assert any(label in error and "display.required_row_labels" in error for error in exc.value.details["errors"])
    spec["display"]["required_row_labels"] = CLINICAL_LABELS
    assert validate_spec(spec, task) == spec
    data = {"ROW": ["", *CLINICAL_LABELS], "A": [1] * (len(CLINICAL_LABELS) + 1)}
    assert validate_display_row_labels(data, list(data), {}, required_labels=CLINICAL_LABELS) == len(CLINICAL_LABELS)


def test_direct_reporter_pdf_furniture_is_warning_only(tmp_path):
    path = tmp_path / "legacy.pdf"
    pdf = canvas.Canvas(str(path), pagesize=(792, 612))
    pdf.drawString(40, 540, "Summary")
    pdf.showPage()
    pdf.drawString(600, 565, "Page 2 of 2")
    pdf.drawString(500, 45, "Output Generated: 2026-12-09T18:01:02")
    pdf.save()
    result = verify_pdf(path, {}, direct_reporter=True)
    issues = {i["check"]: i for i in result["issues"]}
    assert result["status"] == "warn"
    for key in ("missing_page_number", "missing_generation_timestamp"):
        assert issues[key]["severity"] == "warning"
        assert "[1]" in issues[key]["message"]


def test_deterministic_pdf_has_page_furniture_and_requires_normalized_visits(tmp_path):
    note = "Visits include Day 7 -Predose and Day 15/Early Term."
    assert extract_programming_note_visits(note) == ["Day 7 - Predose", "Day 15/Early Term"]
    task = report_task(note)
    cfg = {"report_spec": report_config()}
    errors, reports = sas_workflow.prepare_report_spec(cfg, task, None)
    assert not errors
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    xpt = outputs / "output.xpt"
    data = pd.DataFrame({"ROW": ["Day 70 - Predose", "Day 15 / Early Term"], "VALUE": ["1", "3"], "N1": [8, 8]})
    pyreadstat.write_xport(data, xpt, file_format_version=5)
    opts = {"study_id": "SYN-TEST", "xpt_dir": outputs, "primary_xpt": "output.xpt"}
    result, _ = sas_workflow.check(tmp_path, task, reports, None, **opts)
    assert result["status"] == "fail"
    assert "Day 7 - Predose" in result["issues"][0]["message"]

    data.loc[0, "ROW"] = "Day 7 –Predose"
    pyreadstat.write_xport(data, xpt, file_format_version=5)
    result, artifacts = sas_workflow.check(tmp_path, task, reports, None, **opts)
    assert result["status"] == "pass"
    text = PdfReader(artifacts["pdf"]).pages[0].extract_text()
    assert "SYN-TEST" in text and "Page 1 of 1" in text and "Output Generated:" in text
    assert "Table 14.1.1\nExample\nSafety Set" in "\n".join(line.strip() for line in text.splitlines())
    assert not any(i["check"].startswith("missing_")
                   for i in verify_pdf(artifacts["pdf"], task["payload"]["shell"], direct_reporter=True)["issues"])


def shift_table(leaves, *, matrix):
    arms = ("Placebo", "KarXT", "Overall")
    cols = ["ROW"] + [f"{g}{i}" for g in "PKO" for i in range(4)]
    headers = ["Result"] + [f"Baseline {a} (N=xx) {leaf} n (%)" for a in arms for leaf in leaves]
    table = {"table": {"row_label_columns": 1, "columns": [{"header": h} for h in headers]}}
    if matrix:
        table["table"].update(header_rows=5, matrix=[
            [""] + ["Baseline"] * 12,
            [""] + [arm for arm in arms for _ in leaves],
            [""] + ["(N = xx)"] * 12,
            ["Result"] + list(leaves) * 3,
            [""] + ["n (%)"] * 12,
        ])
    data = {"ROW": ["Normal", "Day 1", "Mean (SD)"]}
    values = [1, 2, 0, 3, 0, 3, 1, 4, 1, 5, 1, 7]
    data.update({col: [f"{n} (0.0)", "", 10] for col, n in zip(cols[1:], values)})
    return table, cols, data


@pytest.mark.parametrize("leaves,matrix", [
    (("Low", "Normal", "High", "Total"), False),
    (("Normal", "AB, NCS", "AB, CS", "Total"), True),
    (("Normal", "Abnormal, NCS", "Abnormal, CS", "Total"), True),
])
def test_shift_table_enforces_category_and_arm_conservation(leaves, matrix):
    shell, cols, data = shift_table(leaves, matrix=matrix)
    assert check_statistical_relationships(data, cols, shell, {}) == 7

    data["K3"][0] = "0 (0.0)"
    with pytest.raises(ValueError, match="Normal／KarXT 的 Total 为 0.*应为 4"):
        check_statistical_relationships(data, cols, shell, {"allow_all_zero": True})

    for prefix in "KO":
        for i in range(4):
            data[f"{prefix}{i}"][0] = data[f"P{i}"][0]
    with pytest.raises(ValueError, match="Overall.*互斥治疗组之和"):
        check_statistical_relationships(data, cols, shell, {})
    partition = {col: (16 if col.startswith("O") else 8) for col in cols[1:]}
    with pytest.raises(ValueError, match="Overall.*互斥治疗组之和"):
        check_statistical_relationships(data, cols, shell, {}, group_limits=partition)
    partition.update({col: 14 for col in cols[1:] if col.startswith("O")})
    assert check_statistical_relationships(data, cols, shell, {}, group_limits=partition) == 3


@pytest.mark.parametrize("multi", [False, True])
def test_all_zero_overall_column_with_nonzero_arm(multi):
    if multi:
        shell, cols, data = shift_table(("Low", "Normal", "High", "Total"), matrix=True)
        # One populated count row. Other rows are heading and continuous summary rows.
        data = {name: values[:2] for name, values in data.items()}
        for name in cols:
            if name.startswith("O"):
                data[name][0] = "0 (0.0)"
        # These limits establish an overlapping cohort so additivity does not apply.
        limits = {name: 10 for name in cols[1:]}
    else:
        cols = ["ROW", "P", "K", "O"]
        shell = {"table": {"columns": [{"header": h} for h in ("Statistic", "Placebo", "KarXT", "Overall")]}}
        data = {"ROW": ["Subjects with IPD", "Rare AE"], "P": ["0 (0.0)", "0"],
                "K": ["2 (5.0)", "1"], "O": ["0.0", ""]}
        limits = None
    with pytest.raises(ValueError, match="all_zero_overall_column"):
        check_statistical_relationships(data, cols, shell, {}, group_limits=limits)
    check_statistical_relationships(data, cols, shell, {"allow_all_zero": True}, group_limits=limits)
    if not multi:
        data["O"] = ["2 (4.0)", "1"]
        assert check_statistical_relationships(data, cols, shell, {"check_group_totals": True}) == 2


def test_continuous_summary_checks_whole_parameter_and_ignores_inactive_columns():
    labels = ["Duration", "    Day 1", "        n", "        Median", "    Day 7", "        n", "        Median",
              "Cumulative Dose", "    Day 1", "        n", "        Median", "    Day 7", "        n", "        Median"]
    data = {"ROW": labels, "P": [""] * len(labels),
            "K": ["", "", "0", "NE", "", "2", "1.5", "", "", "0", "NE", "", "0", "NE"]}
    data["P"][9] = "NA"
    shell = {"table": {"row_label_columns": 1}}
    with pytest.raises(ValueError, match="Cumulative Dose.*PARAMCD"):
        validate_summary_blocks_by_columns(data, list(data), shell)
    assert validate_summary_blocks_by_columns(data, list(data), shell, allow_all_zero=True) == 4
    data["K"][12:14] = ["2", "3.5"]
    assert validate_summary_blocks_by_columns(data, list(data), shell) == 4
    data["K"][5:7] = ["0", "NE"]
    data["K"][12:14] = ["0", "NE"]
    assert validate_summary_blocks_by_columns(data, list(data), shell) == 4


def test_continuous_summary_accepts_top_level_visits_without_parameter_headings():
    data = {"ROW": ["Day 1", "n", "Median", "Day 7", "n", "Median"], "K": ["", "0", "NE", "", "2", "3"]}
    assert validate_summary_blocks_by_columns(data, list(data), {}) == 2


def field(name, *levels, **profile):
    return {"name": name, "profile": {"levels": list(levels), "distinct_count": len(levels), **profile}}


def catalog_issues(code, schemas):
    return [i for i in run_static_r_checks(code, report_spec_mode=True, task_payload={"schemas": schemas})["issues"]
            if i["category"] == "observed_catalog"]


def test_r_catalog_blocks_invalid_equality_inequality_eqv_and_membership():
    schemas = {
        "ADLB": {"variables": [field("ANRIND", "LOW", "NORMAL", "HIGH"), field("BNRIND", "LOW")]},
        "ADEXSUM": {"variables": [field("PARAMCD", "CDXA", "CDTC")]},
    }
    code = """
filter(lb, ANRIND == "Low", lb$BNRIND != "Total", eqv(lb$ANRIND, "Normal"))
filter(ex, `PARAMCD` %in% c(
    "CDXA", 'CUMDOSE1', "CUMDOSE2"
))
"""
    issues = catalog_issues(code, schemas)
    assert len(issues) == 5
    assert all(issue["severity"] == "error" for issue in issues)
    assert ["'Low'", "'Total'", "'Normal'", "'CUMDOSE1'", "'CUMDOSE2'"] == [
        issue["message"].split("比较值 ")[1].split(" 未")[0] for issue in issues
    ]
    assert "'HIGH', 'LOW', 'NORMAL'" in issues[0]["message"]
    assert "'CDTC', 'CDXA'" in issues[-1]["message"]
    assert [issue["line"] for issue in issues] == [2, 2, 2, 4, 4]


def test_r_catalog_ignores_comments_display_text_and_incomplete_or_absent_profiles():
    schemas = {
        "ADLB": {"variables": [field("ANRIND", "LOW"), field("BNRIND", "LOW", truncated=True),
                               field("LBCAT", "CHEMISTRY", distinct_count=2),
                               field("PREFL", values_omitted=True), field("ABLFL", "<MISSING>")]},
        "ADEG": {"variables": [field("ANRIND", "NORMAL")]},
    }
    code = """
# ANRIND == "bad"
label <- 'ANRIND == "bad"'
filter(x, ANRIND == "", ANRIND != '', ANRIND %in% c("LOW", "NORMAL"))
case_when(ANRIND == "LOW" ~ "Low", eqv(ANRIND, "NORMAL") ~ "Normal")
filter(x, BNRIND == "High", LBCAT == "HEMATOLOGY", PARAMCD == "X",
          ABLFL == "Y", PREFL == "Y")
if (cc == "Total") label <- "Total"
"""
    assert catalog_issues(code, schemas) == []
    schemas["ADEG"]["variables"][0]["profile"]["values_omitted"] = True
    assert catalog_issues('ANRIND == "HIGH"', schemas) == []


@pytest.mark.parametrize("quotes", [("'", "'"), ('"', '"'), ("‘", "’"), ("“", "”")])
def test_explicit_continuations_require_each_report_title(quotes):
    left, right = quotes
    section_names = ["Category: Orthostasis", "Category: Drug-Induced Liver Injury"]
    note = (f"Start a new page and continue with {left}{section_names[0]}{right} and "
            f"{left}{section_names[1]}{right}, {left}{section_names[0]}{right} means one subset.")
    assert extract_required_continuation_sections(note) == section_names
    assert extract_required_continuation_sections("Continue with 'Overall' treatment group column.") == []
    task = report_task(note)
    primary = report_config("Table 14.1.1 Example Safety Set Category: All AESI")
    first = {"id": "orthostasis", "xpt": "orth.xpt", "title": "Example " + section_names[0].upper()}
    cfg = {"report_spec": primary, "additional_reports": [first]}
    errors, _ = sas_workflow.prepare_report_spec(cfg, task, None)
    assert len(errors) == 1 and section_names[1] in errors[0] and "additional_reports" in errors[0]
    combined = {**first, "title": " and ".join(section_names)}
    errors, _ = sas_workflow.prepare_report_spec({**cfg, "additional_reports": [combined]}, task, None)
    assert len(errors) == 1 and section_names[0] in errors[0]
    second = {"id": "dili", "xpt": "dili.xpt", "report_spec": report_config("Example " + section_names[1])}
    errors, reports = sas_workflow.prepare_report_spec({**cfg, "additional_reports": [first, second]}, task, None)
    assert not errors and [name for name, _, _ in reports] == ["primary", "orthostasis", "dili"]


def require_rscript(*packages):
    rscript = shutil.which("Rscript")
    checks = " && ".join(f'requireNamespace("{package}", quietly = TRUE)' for package in packages)
    if rscript is None or subprocess.run(
        [rscript, "--vanilla", "-e", f"quit(status = !({checks}))"],
        capture_output=True, timeout=10,
    ).returncode:
        pytest.skip(f"Rscript and {', '.join(packages)} are required for this integration test")
    return rscript


def test_r_helper_and_reference_export_section_xpts_consumed_by_renderer(tmp_path):
    rscript = require_rscript("haven")
    output = tmp_path / "outputs"
    output.mkdir()
    script = """
tfl_read_adam <- function(...) stop("No study data needed")
events <- data.frame(AESICAT = c("Orthostasis", "liver function tests requiring DILI monitoring"))
builder <- function(data) data.frame(ROW = "Subjects", VALUE = as.character(nrow(data)), N1 = 4L)
config <- export_aesi_sections(events, builder, list(), character())
stopifnot(config$additional_reports[[1]]$xpt == "orthostasis.xpt")
for (bad_name in c("../section.xpt", "output.xpt", "final.xpt")) {
    stopifnot(inherits(try(tfl_export_section_xpt(builder(events), bad_name), silent = TRUE), "try-error"))
}
"""
    program = tmp_path / "program.R"
    helper = (HARNESS_ROOT / "R/tfl_io.R").read_text()
    reference = (HARNESS_ROOT / "references/r/safety/aesi_multisection.R").read_text()
    program.write_text(helper + "\n" + reference + "\n" + script)
    run = subprocess.run([rscript, "--vanilla", str(program)], capture_output=True, text=True, timeout=30,
                         env={**os.environ, "TFL_XPT_PATH": str(output / "output.xpt")})
    assert run.returncode == 0, run.stderr
    note = "Start a new page and continue with ‘Category: Orthostasis’ and ‘Category: Drug-Induced Liver Injury’."
    task = report_task(note)
    task["payload"]["shell"]["table_number"] = "14.3.1.8"
    title = "Table 14.3.1.8 Summary of AESI by SOC and PT Category:"
    cfg = {
        "report_spec": report_config(title + " All AESI"),
        "additional_reports": [
            {"id": "orthostasis", "xpt": "orthostasis.xpt", "title": title + " Orthostasis"},
            {"id": "dili", "xpt": "dili.xpt", "title": title + " Drug-Induced Liver Injury"},
        ],
    }
    errors, reports = sas_workflow.prepare_report_spec(cfg, task, None)
    assert not errors
    opts = {"xpt_dir": output, "primary_xpt": "output.xpt"}
    result, artifacts = sas_workflow.check(tmp_path, task, reports, None, **opts)
    assert result["status"] == "pass", result["issues"]
    data, _ = pyreadstat.read_xport(artifacts["xpt"], output_format="dict")
    assert data["RPTID"] == ["primary", "orthostasis", "dili"]
    assert data["VALUE"] == ["2", "1", "1"]

    (output / "dili.xpt").unlink()
    result, artifacts = sas_workflow.check(tmp_path, task, reports, None, **opts)
    assert result["status"] == "fail" and not artifacts
    assert result["issues"][0]["report_id"] == "dili"


def test_active_reporter_examples_render_page_furniture_and_three_title_lines(tmp_path):
    rscript = require_rscript("haven", "dplyr", "reporter")
    examples = [
        ("demography/baseline.R", "Demographics - Age", "Safety Set"),
        ("safety/ae_soc_pt.R", "Treatment-Emergent Adverse Events by SOC and PT", "Safety Set"),
        ("safety/ae_summary.R", "Overall Summary of Treatment-Emergent Adverse Events", "Safety Set"),
        ("efficacy/continuous_change.R", "Endpoint Summary -", "Efficacy Set"),
    ]
    setup = """
adsl <- data.frame(STUDYID="SYN-R", USUBJID=c("1","2","3","4"), SAFFL="Y", EFFFL="Y",
  TRT01AN=c(1,1,2,2), TRT01PN=c(1,1,2,2), TRT01A=c("Placebo","Placebo","Active","Active"),
  TRT01P=c("Placebo","Placebo","Active","Active"), AGE=c(28,31,32,38))
adae <- data.frame(USUBJID=c("1","3","4"), SAFFL="Y", TRTEMFL="Y", AESER=c("N","Y","N"),
  AESEV=c("MILD","SEVERE","MODERATE"), TRTA=c("Placebo","Active","Active"),
  AEBODSYS="Infections", AEDECOD=c("Influenza","Influenza","Nasopharyngitis"))
bds <- data.frame(EFFFL="Y", PARAMCD="CIBICVAL", ANL01FL="Y", AVISIT="Day 7", AVISITN=7,
                  AVAL=c(1,2,3,4), TRTP=adsl$TRT01P)
bds <- rbind(transform(bds, DTYPE=""), transform(bds, DTYPE="LOCF"))
tfl_read_adam <- function(name) switch(name, ADSL=adsl, ADAE=adae, ADCIBC=bds)
"""
    helper = (HARNESS_ROOT / "R/tfl_io.R").read_text()
    for i, (example, title, population) in enumerate(examples):
        code = (HARNESS_ROOT / "references/r" / example).read_text()
        program = tmp_path / "program.R"
        program.write_text(helper + "\n" + setup + "\n" + code)
        pdf = tmp_path / f"table{i}.pdf"
        env = {**os.environ, "TFL_PDF_PATH": str(pdf), "TFL_XPT_PATH": str(pdf.with_suffix(".xpt"))}
        run = subprocess.run([rscript, "--vanilla", str(program)], capture_output=True, text=True, timeout=30, env=env)
        assert run.returncode == 0, run.stderr
        for page in PdfReader(pdf).pages:
            lines = [line.strip() for line in page.extract_text().splitlines()]
            table_line = next(j for j, line in enumerate(lines) if line.startswith("Table 14."))
            assert lines[table_line + 1].startswith(title)
            assert lines[table_line + 2] == population
            assert any("SYN-R" in line for line in lines)
        assert not any(i["check"] in {"missing_page_number", "missing_generation_timestamp"}
                       for i in verify_pdf(pdf, {}, direct_reporter=True)["issues"])


def test_observed_catalog_allows_programming_note_and_companion_domain_without_excusing_case_mismatch():
    payload = {
        "shell": {
            "programming_note": (
                "Start a new page and continue with ‘Category: Orthostasis’. "
                "‘Category: Orthostasis’ means ADAE.AESICAT = ‘Orthostasis’."
            ),
        },
        "schemas": {
            "ADAE": {
                "variables": [
                    {
                        "name": "AESICAT",
                        "profile": {
                            "levels": ["liver function tests requiring DILI monitoring"],
                            "distinct_count": 1,
                        },
                    },
                ],
            },
            "ADLB": {
                "variables": [
                    {"name": "ACLSIG", "profile": {"levels": ["Normal", "AB, NCS", "AB, CS"], "distinct_count": 3}},
                    {"name": "BCLSIG", "profile": {"levels": ["Normal", "AB, NCS"], "distinct_count": 2}},
                    {"name": "ANRIND", "profile": {"levels": ["LOW", "NORMAL", "HIGH"], "distinct_count": 3}},
                ],
            },
        },
    }
    valid_code = """
a <- adae[adae$AESICAT == "Orthostasis", ]
b <- adlb[adlb$BCLSIG == "AB, CS", ]
"""
    valid_res = run_static_r_checks(valid_code, report_spec_mode=True, task_payload=payload)
    assert not [i for i in valid_res["issues"] if i["category"] == "observed_catalog"]

    invalid_code = """
c <- adlb[adlb$ANRIND == "Low", ]
d <- adae[adae$AESICAT == "UnknownCategory", ]
"""
    invalid_res = run_static_r_checks(invalid_code, report_spec_mode=True, task_payload=payload)
    cat_issues = [i for i in invalid_res["issues"] if i["category"] == "observed_catalog"]
    assert len(cat_issues) == 2


def test_sas_char_is_na_guard_catches_bare_basetype_and_allows_empty_string_handling():
    payload = {
        "schemas": {
            "ADVS": {
                "variables": [
                    {"name": "BASETYPE", "type": "character"},
                    {"name": "DTYPE", "type": "character"},
                ],
            },
        },
    }
    bad_code = """
obs <- dv[is.na(dv$BASETYPE), , drop = FALSE]
"""
    res_bad = run_static_r_checks(bad_code, report_spec_mode=True, task_payload=payload)
    na_issues = [i for i in res_bad["issues"] if i["category"] == "sas_missing_char"]
    assert len(na_issues) == 1 and na_issues[0]["severity"] == "error"

    good_code = """
obs <- dv[is.na(dv$BASETYPE) | trimws(as.character(dv$BASETYPE)) == "", , drop = FALSE]
cfp <- dv[!is.na(dv$BASETYPE) & dv$BASETYPE == "Day 3 Predose", , drop = FALSE]
non_worst <- dv[is.na(dv$BASETYPE) | dv$BASETYPE != "WORST", , drop = FALSE]
dv$BASETYPE[is.na(dv$BASETYPE)] <- ""
"""
    res_good = run_static_r_checks(good_code, report_spec_mode=True, task_payload=payload)
    assert not [i for i in res_good["issues"] if i["category"] == "sas_missing_char"]

    na_if_code = """
dv$BASETYPE <- dplyr::na_if(dv$BASETYPE, "")
obs <- dv[is.na(dv$BASETYPE), , drop = FALSE]
"""
    res_na_if = run_static_r_checks(na_if_code, report_spec_mode=True, task_payload=payload)
    assert not [i for i in res_na_if["issues"] if i["category"] == "sas_missing_char"]


def test_summary_blocks_rejects_all_zero_baseline_when_other_blocks_nonzero():
    from harness.reused.sas_reports import validate_summary_blocks_by_columns

    shell = {"table": {"row_label_columns": 1}}
    data = {
        "LBL": [
            "Sitting Systolic Blood Pressure (mmHg)",
            "    Baseline", "        n", "        Mean (SD)",
            "    Day 3 - 2 h", "        Change from Predose [1]", "            n", "            Mean (SD)",
        ],
        "PBO": ["", "", "0", "NE", "", "", "8", "1.20 (2.100)"],
        "KRX": ["", "", "0", "NE", "", "", "24", "2.30 (3.100)"],
    }
    with pytest.raises(ValueError, match="Baseline"):
        validate_summary_blocks_by_columns(data, ["LBL", "PBO", "KRX"], shell)

    # Non-zero Baseline passes cleanly
    data["PBO"][2], data["PBO"][3] = "8", "112.00 (7.100)"
    data["KRX"][2], data["KRX"][3] = "24", "115.00 (8.200)"
    assert validate_summary_blocks_by_columns(data, ["LBL", "PBO", "KRX"], shell) >= 4


def test_header_n_span_consistency_catches_split_arm_denominators():
    from harness.reused.sas_reports import validate_header_n_consistency

    shell = {
        "table": {
            "row_label_columns": 1,
            "header_spans": [
                {"row": 1, "col": 1, "colspan": 4, "text": "Placebo"},
                {"row": 1, "col": 5, "colspan": 4, "text": "KarXT"},
                {"row": 2, "col": 1, "colspan": 4, "text": "(N = xx)"},
                {"row": 2, "col": 5, "colspan": 4, "text": "(N = xx)"},
            ],
        },
    }
    bad_headers = [
        "Lab Test",
        "Placebo (N=8)", "Placebo (N=0)", "Placebo (N=0)", "Placebo (N=8)",
        "KarXT (N=24)", "KarXT (N=0)", "KarXT (N=0)", "KarXT (N=24)",
    ]
    with pytest.raises(ValueError, match="跨列分母"):
        validate_header_n_consistency(bad_headers, shell)

    good_headers = [
        "Lab Test",
        "Placebo (N=8)", "Placebo (N=8)", "Placebo (N=8)", "Placebo (N=8)",
        "KarXT (N=24)", "KarXT (N=24)", "KarXT (N=24)", "KarXT (N=24)",
    ]
    validate_header_n_consistency(good_headers, shell)


def test_header_n_nonzero_arms_catches_zero_observed_dose_group():
    from harness.reused.sas_reports import validate_header_n_nonzero_arms

    shell = {
        "table": {
            "row_label_columns": 1,
            "columns": [
                {"header": "", "validation_label": None},
                {"header": "Placebo (N = xx)", "validation_label": "Placebo"},
                {"header": "KarXT 50/20 mg (N = xx)", "validation_label": "50/20 mg"},
                {"header": "KarXT 100/20 mg (N = xx)", "validation_label": "100/20 mg"},
                {"header": "KarXT Total (N = xx)", "validation_label": "Total"},
            ],
        },
    }
    annotation = {
        "analysis": {
            "treatment": {
                "dataset": "ADEXSUM",
                "variable": "TRTA",
                "selection": {
                    "display_labels": {
                        "Placebo": "Placebo",
                        "KarXT 50/20 mg": "50/20 mg",
                        "KarXT 100/20 mg": "100/20 mg",
                        "KarXT Total": "Total",
                    },
                },
            },
        },
    }
    schemas = {
        "ADEXSUM": {
            "variables": [
                {"name": "TRTA", "profile": {"levels": ["Placebo", "KarXT 50/20 mg", "KarXT 100/20 mg", "KarXT Total"]}},
            ],
        },
    }
    cols = ["ROW", "PLAC", "KX50", "KX100", "KXTOT"]
    with pytest.raises(ValueError, match="表头分母 N=0"):
        validate_header_n_nonzero_arms(
            ["", "Placebo (N=8)", "50/20 mg (N=24)", "100/20 mg (N=0)", "Total (N=24)"],
            cols, shell, annotation=annotation, schemas=schemas,
        )

    # All observed arms non-zero passes
    validate_header_n_nonzero_arms(
        ["", "Placebo (N=8)", "50/20 mg (N=24)", "100/20 mg (N=22)", "Total (N=24)"],
        cols, shell, annotation=annotation, schemas=schemas,
    )


def test_required_row_label_order_errors_catches_first_row_deadlock_and_allows_valid_order():
    from harness.reused.sas_reports import required_row_label_order_errors

    shell = {
        "table": {
            "row_label_columns": 1,
            "rows": [
                {"is_header": True, "cells": ["Visit", "Placebo"]},
                {"is_header": False, "cells": ["Worst-Case Post-Baseline [1]", ""]},
                {"is_header": False, "cells": ["    Normal", "xx (xx.x)"]},
                {"is_header": False, "cells": ["    Abnormal, NCS", "xx (xx.x)"]},
                {"is_header": False, "cells": ["    Total", "xx (xx.x)"]},
                {"is_header": False, "cells": ["Visit 1", ""]},
                {"is_header": False, "cells": ["    Normal", "xx (xx.x)"]},
                {"is_header": False, "cells": ["    Total", "xx (xx.x)"]},
            ],
        },
    }
    bad_req = ["Normal", "Abnormal, NCS", "Total", "Worst-Case Post-Baseline [1]", "Day 1 - 2 h"]
    errs = required_row_label_order_errors(shell, bad_req)
    assert errs and "首行规则冲突" in errs[0]

    good_req = ["Worst-Case Post-Baseline [1]", "Normal", "Abnormal, NCS", "Total", "Day 1 - 2 h"]
    assert not required_row_label_order_errors(shell, good_req)


