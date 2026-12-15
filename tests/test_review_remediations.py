"""Regression tests covering all P0/P1/P2/P3 audit remediations."""
from __future__ import annotations

import json
import subprocess
from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlencode

import pandas as pd
import pyreadstat
import pytest
from docx import Document
from docx.enum.section import WD_ORIENT
from openpyxl import Workbook
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from harness.common import HarnessError, ProjectLock, read_json
from harness.materials import dataset_schema
from harness.project import HARNESS_ROOT, Project, doctor, initialize
from harness.reused.annotation_schema import validate_annotation
from harness.reused.define_parser import parse_define
from harness.reused.pdf_checks import repeated_table_headings
from harness.reused.r_static import run_static_r_checks
from harness.reused.sas_reports import ReportSpec, static_sas, validate_summary_blocks_by_columns
from harness.reused.shell_parser import parse_shell_docx
from harness.reused.statistical_checks import check_statistical_relationships
from harness.reused.tracker_reader import read_tracker
from harness.review import handler_for
from harness.runner import _extract_r_errors, _redact_diagnostic, check_outputs, sandbox_command
from harness.service import dispatch
from harness.shell_annotation import public_result, review_revision
from harness.specs import annotation_warnings, flag_coding_errors, validate_spec
from scripts.create_demo import create_demo, demo_program


# ---- P0-2: Define-XML 2.0 namespace + ValueListDef + CodeList Decode ----

def test_define_xml_2_0_namespace_and_decode_and_value_list(tmp_path):
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" xmlns:def="http://www.cdisc.org/ns/def/v2.0">
      <Study OID="S"><MetaDataVersion OID="M">
        <def:ValueListDef OID="VL.ADCIBC.AVAL">
          <ItemRef ItemOID="IT.ADCIBC.AVAL.CIBIC" MethodOID="MT.CIBIC" Mandatory="No">
            <def:WhereClauseRef WhereClauseOID="WC.CIBIC"/>
          </ItemRef>
        </def:ValueListDef>
        <def:WhereClauseDef OID="WC.CIBIC">
          <RangeCheck Comparator="EQ" def:ItemOID="IT.ADCIBC.PARAMCD">
            <CheckValue>CIBICVAL</CheckValue>
          </RangeCheck>
        </def:WhereClauseDef>
        <ItemGroupDef OID="IG.ADCIBC" Name="ADCIBC" def:Structure="One record per subject per param per visit" def:CommentOID="COM.DS">
          <def:Class Name="BDS"/>
          <ItemRef ItemOID="IT.ADCIBC.PARAMCD" Mandatory="Yes"/>
          <ItemRef ItemOID="IT.ADCIBC.AVAL" Mandatory="No"/>
        </ItemGroupDef>
        <ItemDef OID="IT.ADCIBC.PARAMCD" Name="PARAMCD" DataType="text">
          <Description><TranslatedText>Parameter Code</TranslatedText></Description>
          <CodeListRef CodeListOID="CL.PARAMCD"/>
          <def:Origin Type="Assigned"/>
        </ItemDef>
        <ItemDef OID="IT.ADCIBC.AVAL" Name="AVAL" DataType="float" def:CommentOID="COM.AVAL">
          <Description><TranslatedText>Analysis Value</TranslatedText></Description>
          <def:Origin Type="Derived"/>
          <def:ValueListRef ValueListOID="VL.ADCIBC.AVAL"/>
        </ItemDef>
        <ItemDef OID="IT.ADCIBC.AVAL.CIBIC" Name="CIBICVAL" DataType="integer">
          <Description><TranslatedText>CIBIC+ Score</TranslatedText></Description>
          <def:Origin Type="Collected"/>
        </ItemDef>
        <CodeList OID="CL.PARAMCD" Name="PARAMCD" DataType="text">
          <CodeListItem CodedValue="CIBICVAL"><Decode><TranslatedText>CIBIC+ Global Score</TranslatedText></Decode></CodeListItem>
        </CodeList>
        <MethodDef OID="MT.CIBIC" Name="CIBIC derivation"><Description><TranslatedText>Derived via LOCF for Week 24</TranslatedText></Description></MethodDef>
        <def:CommentDef OID="COM.DS"><Description><TranslatedText>BDS dataset</TranslatedText></Description></def:CommentDef>
        <def:CommentDef OID="COM.AVAL"><Description><TranslatedText>See VLM</TranslatedText></Description></def:CommentDef>
      </MetaDataVersion></Study>
    </ODM>"""
    path = tmp_path / "define20.xml"
    path.write_text(xml, encoding="utf-8")
    parsed = parse_define(path)
    assert parsed["define_namespace"] == "http://www.cdisc.org/ns/def/v2.0"
    ds = parsed["datasets"][0]
    assert ds["structure"] == "One record per subject per param per visit"
    assert ds["class"] == "BDS"
    assert ds["comment"] == "BDS dataset"
    paramcd = next(v for v in ds["variables"] if v["name"] == "PARAMCD")
    assert paramcd["origin"]["type"] == "Assigned"
    assert paramcd["codelist_values"] == ["CIBICVAL"]
    assert paramcd["codelist_items"] == [{"code": "CIBICVAL", "decode": "CIBIC+ Global Score"}]
    aval = next(v for v in ds["variables"] if v["name"] == "AVAL")
    assert aval["origin"]["type"] == "Derived"
    assert aval["comment"] == "See VLM"
    vlm = aval["value_level_metadata"]
    assert len(vlm) == 1
    assert vlm[0]["derivation"] == "Derived via LOCF for Week 24"
    assert vlm[0]["where"] == [{"item_oid": "IT.ADCIBC.PARAMCD", "variable": "PARAMCD", "comparator": "EQ", "values": ["CIBICVAL"]}]


def test_demo1_define_extracts_parameter_level_metadata():
    parsed = parse_define(HARNESS_ROOT / "examples/demo1/define/define.xml")
    adcibc = next(d for d in parsed["datasets"] if d["name"] == "ADCIBC")
    aval = next(v for v in adcibc["variables"] if v["name"] == "AVAL")
    assert aval.get("value_level_metadata")
    assert aval["value_level_metadata"][0]["where"][0]["values"] == ["CIBICVAL"]


# ---- P0-3: Multi-filter/column sync & editable execution/display rules ----

def test_multi_filter_review_revision_syncs_population_and_rules(tmp_path):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    spec["filter_variables"] = [
        {"variable": "SAFFL", "dataset": "ADSL", "condition": {"op": "eq", "variable": "SAFFL", "value": "Y"}, "reason": "pop"},
        {"variable": "SEX", "dataset": "ADSL", "condition": {"op": "in", "variable": "SEX", "values": ["M", "F"]}, "reason": "sex"},
    ]
    saved = dispatch(str(root), "save-spec", {"tfl_id": spec["tfl_id"], "spec": spec})
    # Edit ONLY the population filter row while keeping the second filter unchanged, plus edit analysis_rules & display_rules
    rev = dispatch(str(root), "review-spec", {
        "tfl_id": spec["tfl_id"], "spec_hash": saved["spec_hash"], "decision": "approve",
        "edits": {
            "filter_variables": [
                {"variable": "SAFFL", "dataset": "ADSL", "condition": {"op": "in", "variable": "SAFFL", "values": ["Y", "N"]}, "reason": "updated pop"},
                {"variable": "SEX", "dataset": "ADSL", "condition": {"op": "in", "variable": "SEX", "values": ["M", "F"]}, "reason": "sex"},
            ],
            "counting_method": {**spec["counting_method"], "numerator": "Unique subjects with non-missing AGE"},
            "analysis_rules": {"methods": "Updated methods for AGE summary"},
            "display_rules": {"allow_all_zero": True, "check_subject_counts": True, "check_group_totals": False},
        },
    })
    assert rev["state"] == "SPEC_APPROVED"
    approved = dispatch(str(root), "get-task", {"tfl_id": spec["tfl_id"]})["spec"]
    assert approved["analysis"]["population"]["values"] == ["Y", "N"]
    assert approved["analysis"]["count_unit"] == "Unique subjects with non-missing AGE"
    assert approved["analysis"]["methods"] == "Updated methods for AGE summary"
    assert approved["display"]["allow_all_zero"] is True
    assert approved["display"]["check_subject_counts"] is True


# ---- P0-4: r_static multi-section table, comments, absolute path ----

def test_r_static_fixes_multi_table_comments_and_paths():
    code = '''
library(reporter)
# Never use orientation = "portrait" here!
tbl1 <- create_table(df1, borders = c("top", "bottom")) %>%
  define(ROW, width = 3.0) %>% define(G1, width = 2.9) %>% define(G2, width = 2.9)
tbl2 <- create_table(df2, borders = c("top", "bottom")) %>%
  define(ROW, width = 3.0) %>% define(G1, width = 2.9) %>% define(G2, width = 2.9)
rpt <- create_report(tfl_pdf_path(), output_type = "PDF", orientation = "landscape") %>%
  add_content(tbl1, page_break = TRUE) %>% add_content(tbl2, page_break = FALSE)
write_report(rpt)
tfl_export_xpt(df1)
'''
    res = run_static_r_checks(code, expected_orientation="landscape")
    assert res["counts"]["error"] == 0, res["issues"]

    bad_path = 'library(haven)\nx <- haven::read_xpt("/Users/alice/secret/adsl.xpt")\n'
    res_path = run_static_r_checks(bad_path, report_spec_mode=True)
    assert any("绝对路径" in i["message"] for i in res_path["issues"]), res_path


# ---- P0-5: doctor checks pandas, PIL, docker_running, sas_report_font_ready ----

def test_doctor_reports_full_runtime_dependencies(tmp_path):
    root = create_demo(tmp_path / "study")
    info = doctor(Project(root))
    assert info["dependencies"]["pandas"] is True
    assert info["dependencies"]["PIL"] is True
    assert "docker_running" in info
    assert "sas_report_font_ready" in info


# ---- P0-6: statistical_checks continuous rows, AE [m], Total + p-value, CI ----

def test_statistical_checks_continuous_event_counts_and_ci():
    shell = {"table": {"row_label_columns": 1, "columns": [
        {"header": "Stat"}, {"header": "Arm A (N=xx)"}, {"header": "Arm B (N=xx)"},
        {"header": "Total (N=xx)"}, {"header": "p-value"},
    ]}}
    data = {
        "ROW": ["n", "Mean (SD)", "Median", "Any TEAE", "95% CI"],
        "A": ["4", "55.0 (12.9)", "55.0", "2 (50.0) [3]", "[1.2, 4.5]"],
        "B": ["4", "45.0 (12.9)", "45.0", "1 (25.0) [1]", "(2.0 to 5.0)"],
        "T": ["8", "50.0 (12.9)", "50.0", "3 (37.5) [4]", "(1.5, 4.8)"],
        "P": ["", "0.2100", "0.3300", "0.5000", ""],
    }
    # Must NOT false-fail on Median (55+45!=50) or Mean (SD) (55+45!=50), and MUST check AE [m] & CI!
    checked = check_statistical_relationships(data, ["ROW", "A", "B", "T", "P"], shell, {"check_group_totals": True})
    assert checked >= 5

    # Invalid standalone bracket CI must fail
    data["A"][4] = "[5.0, 1.0]"
    with pytest.raises(ValueError, match="置信区间"):
        check_statistical_relationships(data, ["ROW", "A", "B", "T", "P"], shell, {})

    # Invalid AE [m] total must fail
    data["A"][4] = "[1.2, 4.5]"
    data["T"][3] = "9 (99.0) [9]"
    with pytest.raises(ValueError, match="Overall 人数 9"):
        check_statistical_relationships(data, ["ROW", "A", "B", "T", "P"], shell, {"check_group_totals": True})


# ---- P0-7: public_result word boundary & static_sas comments ----

def test_public_result_preserves_words_containing_spec():
    out = public_result({
        "message": "Adverse Events of Special Interest / Specific Specimen / Specification; Spec invalid"
    })
    assert out["message"] == "Adverse Events of Special Interest / Specific Specimen / Specification; shell_annotation invalid"


def test_static_sas_strips_star_comments_and_ignores_put_x():
    sas = """
    * Don't touch &foo or x 'not_a_cmd';
    %let foo = bar;
    data work.a; set work.b; put x 'hello'; run;
    """
    assert static_sas(sas) == []
    # Actual statement-level X command is still blocked
    assert static_sas("data a; run; x 'whoami';") != []


# ---- P1-1: Shell parser, Tracker, Dynamic profiling, SDTM, analysis_method ----

def test_shell_parser_generalized_numbers_multiline_titles_and_sdtm(tmp_path):
    doc = Document()
    doc.add_paragraph("Table 10.1a")
    doc.add_paragraph("Summary of Demographics and Baseline Characteristics")
    doc.add_paragraph("Full Analysis Set")
    t1 = doc.add_table(rows=2, cols=3)
    for c, v in zip(t1.rows[0].cells, ["Parameter", "Placebo (N=XXX)", "Active N=XX"]):
        c.text = v
    for c, v in zip(t1.rows[1].cells, ["n", "xx", "xx"]):
        c.text = v
    doc.add_paragraph("Source dataset: DM (additional adverse note)")
    doc.add_paragraph("Programming Notes: Check baseline.")

    doc.add_paragraph("Listing 16.2.1: Discontinued Subjects")
    t2 = doc.add_table(rows=2, cols=2)
    t2.rows[0].cells[0].text = "Subject"
    t2.rows[0].cells[1].text = "Reason"
    t2.rows[1].cells[0].text = "xxx"
    t2.rows[1].cells[1].text = "xxx"
    doc.add_paragraph("Source: DS")

    path = tmp_path / "general.docx"
    doc.save(path)
    recs = parse_shell_docx(path, known_datasets={"DM", "DS"})
    assert len(recs) == 2
    assert recs[0].table_number == "10.1a"
    assert recs[0].title_text == "Summary of Demographics and Baseline Characteristics"
    assert recs[0].population == "Full Analysis Set"
    assert recs[0].treatment_groups == ["Placebo", "Active"]
    assert recs[0].source_datasets == ["DM"]  # Did NOT match "ADDITIONAL" or "ADVERSE"
    assert recs[0].programming_note == "Check baseline."
    assert recs[1].tfl_type == "Listing" and recs[1].table_number == "16.2.1" and recs[1].source_datasets == ["DS"]


def test_tracker_reader_banner_rows_and_decimal_format(tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.append(["Study XYZ - TFL Tracker v2.0"])
    ws.append(["Generated 2026-12-04"])
    ws.append(["Table Number", "Table Title", "Source", "category"])
    ws.append([14.10, "Demographics", "ADSL", "demography"])
    ws["A4"].number_format = "0.00"
    path = tmp_path / "banner.xlsx"
    wb.save(path)
    tracker = read_tracker(path)
    assert len(tracker.rows) == 1
    assert tracker.rows[0]["Table Number"] == "14.10"


def test_dynamic_profiling_captures_demo1_columns_and_sas_empty_missing(tmp_path):
    df = pd.DataFrame({
        "USUBJID": ["S1", "S2", "S3"],
        "AETERM": ["Headache", "Nausea", ""],
        "TRTA": ["Placebo", "Active", ""],
        "AESEV": ["MILD", "SEVERE", ""],
        "EOSSTT": ["COMPLETED", "DISCONTINUED", "COMPLETED"],
        "CQ01NAM": ["DERMATOLOGIC EVENTS", "", ""],
    })
    xpt = tmp_path / "adae.xpt"
    pyreadstat.write_xport(df, xpt, table_name="ADAE", file_format_version=5)
    schema = dataset_schema(xpt, "0" * 64)
    by_name = {v["name"]: v for v in schema["variables"]}
    assert "profile" not in by_name["USUBJID"]
    assert "profile" not in by_name["AETERM"]
    assert "<MISSING>" in by_name["TRTA"]["profile"]["levels"]
    assert "SEVERE" in by_name["AESEV"]["profile"]["levels"]
    assert "COMPLETED" in by_name["EOSSTT"]["profile"]["levels"]
    assert "DERMATOLOGIC EVENTS" in by_name["CQ01NAM"]["profile"]["levels"]


def test_sas_report_spec_supports_general_clinical_methods():
    spec = ReportSpec(title="Primary Efficacy - MMRM", analysis_method="MMRM", columns=[{"name": "ROW", "label": "Visit"}])
    assert spec.analysis_method == "MMRM"
    # Flexible summary block validation (with Q1, Q3)
    data = {"ROW": ["n", "Mean (SD)", "Median", "Q1, Q3", "Min, Max"], "G1": ["1", "5.0 (1.2)", "5.0", "5.0, 5.0", "5, 5"]}
    with pytest.raises(ValueError, match="n=1"):
        validate_summary_blocks_by_columns(data, ["ROW", "G1"], {"table": {"row_label_columns": 1}})


# ---- P1-2: R/SAS parity (PII check, header_n, report_spec R rendering, R errors/redaction, R catalog) ----

def test_r_error_extraction_and_smart_redaction():
    log = "[TFL_ERROR_BEGIN]\nError in dplyr::mutate():\n! Column `FOO` doesn't exist.\n[TFL_ERROR_END]\n"
    errors = _extract_r_errors(log, 1)
    assert len(errors) == 1 and "FOO" in errors[0]
    assert "OOM" in _extract_r_errors("", 137)[0]
    redacted = _redact_diagnostic("Date 2026-10-29 in tfl-r-sandbox failed for subject 01-701-1015 and SYN-001")
    assert "2026-10-29" in redacted
    assert "tfl-r-sandbox" in redacted
    assert "01-701-1015" not in redacted and "SYN-001" not in redacted


def test_r_check_outputs_blocks_leaked_usubjid_and_checks_pdf_header_n(tmp_path):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    spec["display"]["check_subject_counts"] = True
    task = dispatch(str(root), "get-task", {"tfl_id": "01_14_1_1"})["task"]

    workdir = tmp_path / "attempt"
    out = workdir / "outputs"
    out.mkdir(parents=True)
    writer = PdfWriter()
    page = writer.add_blank_page(width=792, height=612)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 50 550 Td (Demographics - Age) Tj 0 -25 Td (Statistic   Placebo \\(N = 4\\)   Active \\(N = 4\\)) Tj 0 -25 Td (n   5   4) Tj 0 -25 Td (Mean \\(SD\\)   55.0 \\(12.9\\)   45.0 \\(12.9\\)) Tj 0 -25 Td (Median   55.0   45.0) Tj 0 -25 Td (Min, Max   40, 70   30, 60) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    with (out / "output.pdf").open("wb") as f:
        writer.write(f)

    # 1. Leaked USUBJID in R XPT must fail
    pyreadstat.write_xport(pd.DataFrame({
        "USUBJID": ["S1", "S2", "S3", "S4"],
        "ROW": ["n", "Mean (SD)", "Median", "Min, Max"],
        "G1": ["4", "55.0 (12.9)", "55.0", "40, 70"],
        "G2": ["4", "45.0 (12.9)", "45.0", "30, 60"],
    }), out / "output.xpt", file_format_version=5)
    leaked = check_outputs(workdir, task, spec)
    assert leaked["status"] == "fail" and any("原始标识列" in i["message"] for i in leaked["issues"])

    # 2. n=5 > N=4 extracted from R PDF header must fail
    pyreadstat.write_xport(pd.DataFrame({
        "ROW": ["n", "Mean (SD)", "Median", "Min, Max"],
        "G1": ["5", "55.0 (12.9)", "55.0", "40, 70"],
        "G2": ["4", "45.0 (12.9)", "45.0", "30, 60"],
    }), out / "output.xpt", file_format_version=5)
    over = check_outputs(workdir, task, spec)
    assert over["status"] == "fail" and any("超过该列组人数 N=4" in i["message"] for i in over["issues"])


def test_r_submit_with_deterministic_report_spec_and_data_cleanup(tmp_path, monkeypatch):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    saved = dispatch(str(root), "save-spec", {"tfl_id": "01_14_1_1", "spec": spec})
    dispatch(str(root), "approve-spec", {"tfl_id": "01_14_1_1", "spec_hash": saved["spec_hash"]})

    monkeypatch.setattr("harness.runner.image_info", lambda project: {"id": "sha256:test-r"})
    captured_dirs = []

    def fake_r(project, directory, environment, data_dir, spec_path):
        captured_dirs.append(data_dir)
        assert (data_dir / "adsl.xpt").is_file()
        outputs = directory / "outputs"
        outputs.mkdir()
        pyreadstat.write_xport(pd.DataFrame({
            "ROW": ["n", "Mean (SD)", "Median", "Min, Max"],
            "G1": ["4", "55.0 (12.9)", "55.0", "40, 70"],
            "G2": ["4", "45.0 (12.9)", "45.0", "30, 60"],
            "N1": [4, 4, 4, 4], "N2": [4, 4, 4, 4],
        }), outputs / "output.xpt", file_format_version=5)
        return {"status": "passed", "returncode": 0, "warning_count": 0, "errors": [], "warnings": []}

    monkeypatch.setattr("harness.runner.execute_r", fake_r)
    result = dispatch(str(root), "submit", {
        "tfl_id": "01_14_1_1", "spec_hash": saved["spec_hash"],
        "code": demo_program("library(dplyr)\ntfl_export_xpt(df)"),
        "report_spec": {
            "title": "Demographics - Age",
            "columns": [
                {"name": "ROW", "label": "Statistic"},
                {"name": "G1", "label": "Placebo (N = {N})", "header_n": {"column": "N1"}},
                {"name": "G2", "label": "Active (N = {N})", "header_n": {"column": "N2"}},
            ],
        },
    })
    assert result["status"] == "AUTO_VALIDATED", result
    assert Path(result["artifacts"]["pdf"]["path"]).is_file()
    assert "55.0 (12.9)" in PdfReader(result["artifacts"]["pdf"]["path"]).pages[0].extract_text()
    # P2-1: transient attempt data/ directory MUST be cleaned up after submit finishes
    assert not captured_dirs[0].exists()


def test_r_reference_catalog_supports_families_and_auto_routing(tmp_path):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    assert "ae_summary" in dispatch(str(root), "reference", {"language": "r", "family": "safety"})["path"]
    assert "continuous_change" in dispatch(str(root), "reference", {"language": "r", "family": "efficacy"})["path"]
    routed = dispatch(str(root), "reference", {"language": "r", "tfl_id": "01_14_1_1"})
    assert routed["template"] == "demography_baseline"


def test_single_line_repeated_table_headings_detected():
    page = "Table 14.1.1 Demographics\nRow 1\nTable 14.1.1 Demographics\nRow 2"
    assert repeated_table_headings([page], "14.1.1") == [{"page": 1, "occurrences": 2}]


# ---- P1-3: Per-table incremental invalidation & prior_spec carry-over ----

def test_per_table_incremental_invalidation_preserves_unchanged_tables(tmp_path):
    root = create_demo(tmp_path / "study")
    # Add a second dataset ADAE and a second table 14.3.1 using ADAE
    adae_df = pd.DataFrame({
        "USUBJID": ["SYN-001", "SYN-002"], "SAFFL": ["Y", "Y"], "TRTEMFL": ["Y", "Y"], "TRTA": ["Placebo", "Active"],
    })
    pyreadstat.write_xport(adae_df, root / "data/adae.xpt", table_name="ADAE", file_format_version=5)
    doc = Document(root / "shell/shell.docx")
    doc.add_paragraph("Table 14.3.1 Adverse Events Summary")
    t2 = doc.add_table(rows=2, cols=3)
    for c, v in zip(t2.rows[0].cells, ["Category", "Placebo (N = xx)", "Active (N = xx)"]):
        c.text = v
    for c, v in zip(t2.rows[1].cells, ["Any TEAE", "xx (xx.x)", "xx (xx.x)"]):
        c.text = v
    doc.add_paragraph("Source data: ADSL, ADAE")
    doc.save(root / "shell/shell.docx")
    with (root / "tracker/tracker.csv").open("a") as f:
        f.write("14.3.1,Adverse Events Summary,\"ADSL, ADAE\",safety\n")

    dispatch(str(root), "preprocess", {})
    spec1 = read_json(root / "demo-shell_annotation.json")
    s1 = dispatch(str(root), "save-spec", {"tfl_id": "01_14_1_1", "spec": spec1})
    dispatch(str(root), "approve-spec", {"tfl_id": "01_14_1_1", "spec_hash": s1["spec_hash"]})

    spec2 = {**spec1, "tfl_id": "02_14_3_1", "analysis": {**spec1["analysis"], "datasets": ["ADSL", "ADAE"]}}
    s2 = dispatch(str(root), "save-spec", {"tfl_id": "02_14_3_1", "spec": spec2})
    dispatch(str(root), "approve-spec", {"tfl_id": "02_14_3_1", "spec_hash": s2["spec_hash"]})

    # Modify ONLY adae.xpt (Table 1 only uses ADSL; Table 2 uses ADSL + ADAE)
    adae_df2 = pd.DataFrame({
        "USUBJID": ["SYN-001", "SYN-002", "SYN-003"], "SAFFL": ["Y", "Y", "Y"], "TRTEMFL": ["Y", "Y", "Y"], "TRTA": ["Placebo", "Active", "Active"],
    })
    pyreadstat.write_xport(adae_df2, root / "data/adae.xpt", table_name="ADAE", file_format_version=5)
    prep = dispatch(str(root), "preprocess", {})
    assert "01_14_1_1" in prep["preserved_tasks"]
    assert "02_14_3_1" in prep["invalidated_tasks"]

    t1_after = dispatch(str(root), "get-task", {"tfl_id": "01_14_1_1"})
    t2_after = dispatch(str(root), "get-task", {"tfl_id": "02_14_3_1"})
    assert t1_after["state"] == "SPEC_APPROVED" and t1_after["spec_hash"] == s1["spec_hash"]
    assert t2_after["state"] == "NEEDS_SPEC"
    assert t2_after["previous_shell_annotation"]["spec_hash"] == s2["spec_hash"]
    assert "datasets" in t2_after["previous_shell_annotation"]["changed_components"]


# ---- P1-4: row_kind=header, generalized coding check, Chinese No Data, review 422 ----

def test_annotation_row_kind_coding_errors_and_chinese_no_data(tmp_path):
    val = validate_annotation({
        "table_summary": "Demo",
        "column_variables": [{"variable": "TRT01A", "dataset": "ADSL", "usage": "group"}],
        "row_definitions": [
            {"row_label": "Age (years)", "row_kind": "header", "variables": [], "condition": None},
            {"row_label": "n", "row_kind": "stat", "variables": ["AGE"], "condition": {"op": "not_missing", "variable": "AGE"}},
        ],
        "filter_variables": [],
        "counting_method": {"subject_key": "USUBJID", "numerator": "n", "denominator": "N", "overall": "none"},
    })
    assert val.ok, val.errors

    # Generalized coding mismatch for SAFFL & SEX (not just AESI!)
    schemas = {"ADSL": {"variables": [
        {"name": "SAFFL", "profile": {"levels": ["Y", "N"], "values_omitted": False}},
        {"name": "SEX", "profile": {"levels": ["M", "F"], "values_omitted": False}},
    ]}}
    spec_bad = {
        "analysis": {"datasets": ["ADSL"], "population": {"dataset": "ADSL", "variable": "SAFFL", "values": ["Yes"]}},
        "row_definitions": [{"condition": {"op": "eq", "variable": "SEX", "value": "Male"}}],
    }
    errs = flag_coding_errors(spec_bad, schemas)
    assert any("SAFFL" in e and "'Y'" in e for e in errs)
    assert any("SEX" in e and "'M'" in e for e in errs)

    # Warnings surfaced for expr & unknown review column
    warns = annotation_warnings({
        "table_summary": "x", "column_variables": [{"variable": "GHOST", "dataset": "ADSL", "usage": "u"}],
        "row_definitions": [{"row_label": "r", "variables": ["AGE"], "condition": {"op": "expr", "text": "free text"}}],
        "filter_variables": [], "counting_method": {"subject_key": "USUBJID", "numerator": "n", "denominator": "N", "overall": "o"},
    }, schemas)
    assert any("expr" in w for w in warns)
    assert any("GHOST" in w for w in warns)

    # Chinese conditional No Data rule caught
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    spec["analysis"]["missing_rule"] = "若无数据时显示 No Data。"
    spec["display"]["required_row_labels"] = ["No Data"]
    with pytest.raises(HarnessError) as err:
        validate_spec(spec, dispatch(str(root), "get-task", {"tfl_id": "01_14_1_1"})["task"])
    assert any("No Data" in m for m in err.value.details["errors"])


def test_review_returns_422_on_coding_conflict_preserving_form(tmp_path):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    saved = dispatch(str(root), "save-spec", {"tfl_id": spec["tfl_id"], "spec": spec})
    project = Project(root)
    path = "/review/conflict-test"
    with ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        server.RequestHandlerClass = handler_for(project, {spec["tfl_id"]: saved["spec_hash"]}, path, origin)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as conn:
                conn.request("GET", path)
                html = conn.getresponse().read().decode("utf-8")
            import re
            token = re.search(r'name="edit_version" value="([^"]+)"', html).group(1)
            form = {
                "task_id": spec["tfl_id"], "edit_fields": "1", "edit_version": token,
                "decision": "approve", "comment": "preserve me",
                "edit.table_summary": "Edited summary retained on 422",
                "edit.source_datasets.0.sas_member": "ADSL", "edit.source_datasets.0.file_name": "adsl.xpt",
                "edit.column_variables.0.variable": "TRT01A", "edit.column_variables.0.dataset": "ADSL", "edit.column_variables.0.usage": "group",
                "edit.row_definitions.0.row_label": "n", "edit.row_definitions.0.variables": "AGE",
                "edit.row_definitions.0.condition": json.dumps({"op": "eq", "variable": "SEX", "value": "Male"}),
                "edit.filter_variables.0.variable": "SAFFL", "edit.filter_variables.0.dataset": "ADSL",
                "edit.filter_variables.0.condition": json.dumps({"op": "eq", "variable": "SAFFL", "value": "Y"}),
                "edit.counting_method.subject_key": "USUBJID", "edit.counting_method.numerator": "n",
                "edit.counting_method.denominator": "N", "edit.counting_method.overall": "none",
            }
            with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as conn:
                conn.request("POST", path, body=urlencode(form),
                             headers={"Content-Type": "application/x-www-form-urlencoded", "Origin": origin})
                resp = conn.getresponse()
                body = resp.read().decode("utf-8")
            assert resp.status == 422
            assert "Edited summary retained on 422" in body
            assert "preserve me" in body
        finally:
            server.shutdown()
            thread.join()


# ---- P2: Shared read locks, configurable execution limits, rpc-stream ----

def test_shared_locks_allow_concurrent_reads(tmp_path):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    with ProjectLock(root / ".tfl", shared=True):
        # Another shared read inside dispatch('tasks') must succeed concurrently!
        res = dispatch(str(root), "tasks", {})
        assert len(res["tasks"]) == 1


def test_execution_config_and_rpc_stream(tmp_path):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    # Updating execution limits is allowed even after state.sqlite exists
    updated = initialize(str(root), execution={"memory": "4096m", "tmpfs_size": "1024m", "pids_limit": 512})
    assert updated["execution"]["tmpfs_size"] == "1024m"
    att = tmp_path / "att"
    att.mkdir()
    cmd, _ = sandbox_command(Project(root), att, {"id": "sha256:x"}, root / "data", root / "demo-shell_annotation.json")
    assert "size=1024m" in " ".join(cmd)
    assert "512" in cmd

    # rpc-stream handles multiple NDJSON calls in one Python process
    reqs = "\n".join([
        json.dumps({"project_root": str(root), "operation": "status", "payload": {}}),
        json.dumps({"project_root": str(root), "operation": "tasks", "payload": {}}),
    ]) + "\n"
    proc = subprocess.run([str(HARNESS_ROOT / ".venv/bin/python"), "-m", "harness.cli", "rpc-stream"],
                          cwd=HARNESS_ROOT, input=reqs, capture_output=True, text=True)
    assert proc.returncode == 0
    lines = [json.loads(line) for line in proc.stdout.strip().splitlines()]
    assert len(lines) == 2 and all(line["ok"] for line in lines)


# ---- Post-run production hardening (23-table project-test1 diagnostics) ----

def test_validate_display_row_labels_placeholders_conditionals_and_punctuation():
    from harness.reused.sas_reports import validate_display_row_labels

    # 1. Dynamic Lab Test / Visit placeholders + en-dash vs hyphen normalization
    lab_shell = {
        "table": {
            "row_label_columns": 1,
            "rows": [
                {"is_header": True, "cells": ["Lab Test (Unit)", "Placebo (N=xx)", "KarXT (N=xx)"]},
                {"is_header": False, "cells": ["Lab Test 1 (Unit)", "", ""]},
                {"is_header": False, "cells": ["    Baseline", "", ""]},
                {"is_header": False, "cells": ["        n", "xx", "xx"]},
                {"is_header": False, "cells": ["    Visit 1", "", ""]},
                {"is_header": False, "cells": ["        n", "xx", "xx"]},
                {"is_header": False, "cells": ["        Change from Baseline", "", ""]},
                {"is_header": False, "cells": ["    Visit 2 – 2 h", "", ""]},
                {"is_header": False, "cells": ["        n", "xx", "xx"]},
            ],
        },
    }
    xpt_lab = {
        "ROW": [
            "Basophils (10^9/L)", "Baseline", "n",
            "Day 1 - 2 h", "n", "Change from Baseline",
            "Day 7 - 2 h", "n",
        ],
        "PBO": ["", "", "8", "", "8", "", "", "8"],
        "KXT": ["", "", "24", "", "24", "", "", "24"],
    }
    assert validate_display_row_labels(
        xpt_lab, ["ROW", "PBO", "KXT"], lab_shell,
        required_labels=["Baseline", "Day 1 – 2 h", "Change from Baseline", "Day 7 – 2 h"],
    ) > 0

    # 2. Category/Subcategory placeholders + conditional COVID-19 Related row + curly apostrophe normalization
    disp_shell = {
        "programming_note": "If the reason for not completing the treatment or study is related to COVID-19, add ‘COVID-19 Related’ row.",
        "table": {
            "row_label_columns": 1,
            "rows": [
                {"is_header": True, "cells": ["", "Overall"]},
                {"is_header": False, "cells": ["Number of Screened", "xx"]},
                {"is_header": False, "cells": ["COVID-19 Related", "xx (xx.x)"]},
                {"is_header": False, "cells": ["Investigator’s Decision", "xx (xx.x)"]},
                {"is_header": False, "cells": ["Category for Protocol Deviation", "xx (xx.x)"]},
                {"is_header": False, "cells": ["Subcategory for Protocol Deviation", "xx (xx.x)"]},
            ],
        },
    }
    xpt_disp = {
        "ROW": ["Number of Screened", "Investigator's Decision", "Treatment Compliance", "Dosing & Administration"],
        "OVR": ["132", "0", "1 (3.1)", "1 (3.1)"],
    }
    assert validate_display_row_labels(
        xpt_disp, ["ROW", "OVR"], disp_shell,
        required_labels=["Number of Screened"],
        annotation={"analysis": {"missing_rule": "COVID-19 Related row shown only when a subject qualifies."}},
    ) > 0


def test_r_static_catches_reporter_api_sprintf_and_dynamic_widths():
    bad_code = """
library(reporter)
tbl <- create_table(final_df, borders = c("top", "bottom")) %>%
  define(ROW, label = "", width = 2.5)
for (k in cols) {
  lbl <- sprintf("Group\\n(N = %d)\\nn (%) [e]", 10)
  tbl <- tbl %>% define(!!rlang::sym(k), label = lbl, width = col_w)
}
rpt <- create_report(tfl_pdf_path(), output_type = "PDF", orientation = "landscape",
                     font = "Times", font_size = 7, units = "in", page_size = "letter") %>%
  add_content(tbl)
write_report(rpt)
tfl_export_xpt(final_df)
"""
    res = run_static_r_checks(bad_code, expected_orientation="landscape")
    assert res["status"] == "error"
    msgs = " | ".join(i["message"] for i in res["issues"] if i["severity"] == "error")
    assert "!! / !!sym" in msgs
    assert "page_size" in msgs
    assert "units" in msgs
    assert "font_size" in msgs
    assert "sprintf" in msgs
    # Dynamic width=col_w should NOT trigger the false narrow-table warning
    assert not any("明显小于单页可用宽度" in i["message"] for i in res["issues"])

    good_code = """
library(reporter)
tbl <- create_table(final_df, borders = c("top", "bottom")) %>%
  define(ROW, label = "", width = 2.5)
for (k in cols) {
  lbl <- sprintf("Group\\n(N = %d)\\nn (%%) [e]", 10)
  tbl <- tbl %>% define(k, label = lbl, width = col_w, standard_eval = TRUE)
}
rpt <- create_report(tfl_pdf_path(), output_type = "PDF", orientation = "landscape",
                     font = "Times", font_size = 8, units = "inches", paper_size = "letter") %>%
  add_content(tbl)
write_report(rpt)
tfl_export_xpt(final_df)
"""
    res_ok = run_static_r_checks(good_code, expected_orientation="landscape")
    assert res_ok["counts"]["error"] == 0, res_ok
    assert not any("明显小于单页可用宽度" in i["message"] for i in res_ok["issues"])


def test_pdf_checks_wrapped_shell_pattern_and_footer_not_orphan(tmp_path):
    from reportlab.lib.pagesizes import landscape, letter
    from reportlab.pdfgen import canvas
    from harness.reused.pdf_checks import verify_pdf

    pdf = tmp_path / "shift.pdf"
    c = canvas.Canvas(str(pdf), pagesize=landscape(letter))
    c.drawString(50, 560, "Table 14.3.4.6.2 Shift Table")
    c.drawString(50, 530, "Visit             Normal (N = 8)")
    c.drawString(50, 500, "Normal            6 (75.0)")
    c.drawString(50, 470, "Source data: ADSL")
    c.save()

    shell = {
        "table_number": "14.3.4.6.2",
        "page_orientation": "landscape",
        "footnotes": [],
        "table": {
            "row_label_columns": 1,
            "rows": [
                {"is_header": True, "cells": ["Visit", "Normal (N=xx)"]},
                {"is_header": False, "cells": ["Normal", "xx\n(xx.x)"]},
            ],
        },
    }
    res = verify_pdf(pdf, shell)
    checks = {i["check"] for i in res["issues"]}
    assert "format_pattern_mismatch" not in checks, res
    assert "orphan_heading" not in checks, res


def test_spec_template_defaults_and_clinical_annotation_warnings():
    from harness.materials import _should_profile_column, tracker_footnotes
    from harness.specs import template

    for col in ("BASETYPE", "SEVERITY", "SCRFREA", "DCT19REL", "DCS19REL", "BCLSIG", "ACLSIG"):
        assert _should_profile_column(col), col

    fns = tracker_footnotes({"original": {"Footnotes": "Line 1^nLine 2\\line Subject 10011090 only had 2 valid ECG assessments."}})
    assert len(fns) == 3 and "10011090" in fns[2]

    task = {
        "id": "18_14_3_4_5_1",
        "category": "Safety",
        "datasets": ["ADSL", "ADVS"],
        "schemas": {
            "ADSL": {"file": "adsl.sas7bdat"},
            "ADVS": {"file": "advs.sas7bdat"},
        },
        "shell": {
            "title": {"text": "Vital Signs"},
            "footnotes": ["Line 1"],
            "table": {"rows": [{"is_header": True, "cells": ["Param", "Placebo (N=xx)", "KarXT (N=xx)"]}]},
        },
        "tracker": {"original": {"Footnotes": "Line 1^nSubject 10011090 only had 2 valid ECG assessments."}},
    }
    tpl = template(task)
    assert tpl["display"]["check_subject_counts"] is True

    schemas = {
        "ADSL": {"variables": [{"name": "SAFFL"}]},
        "ADVS": {"variables": [
            {"name": "BASETYPE", "profile": {"levels": ["<MISSING>", "Day 3 Predose", "Day 7 Predose"]}},
            {"name": "SEVERITY"},
            {"name": "PARAM"},
        ]},
    }
    spec = {
        "analysis": {"datasets": ["ADSL", "ADVS"], "methods": "Summary by visit"},
        "display": {"check_subject_counts": False, "footnotes": ["Line 1"]},
        "filter_variables": [{"dataset": "ADSL", "variable": "SAFFL"}],
        "row_definitions": [
            {"row_label": "Total", "variables": ["SEVERITY"], "condition": {"op": "eq", "variable": "SEVERITY", "value": "IPD"}},
            {"row_label": "Cat", "variables": ["PARAM"], "condition": {"op": "not_missing", "variable": "PARAM"}},
        ],
    }
    warns = " | ".join(annotation_warnings(spec, schemas, task))
    assert "BASETYPE" in warns
    assert "SEVERITY" in warns
    assert "check_subject_counts" in warns
    assert "10011090" in warns
