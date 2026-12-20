"""Tests for CDISC ARS v1.0 projection, Plan A Annotated Shell review UI, and ARS export endpoints."""
from __future__ import annotations

from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Thread

from harness.ars_view import build_study_ars_bundle, human_condition
from harness.common import read_json
from harness.project import Project
from harness.review import handler_for
from harness.review_page import render_page
from harness.service import dispatch
from scripts.create_demo import create_demo


def test_human_condition_renders_readable_chinese_rules():
    assert human_condition({"op": "eq", "variable": "SAFFL", "value": "Y"}, dataset="ADSL") == "ADSL.SAFFL = Y"
    assert human_condition({"op": "in", "variable": "SCRFREA", "values": ["Other", "Met Eligibility"]}) == "SCRFREA ∈ [Other、Met Eligibility]"
    assert human_condition({"op": "is_missing", "variable": "BASETYPE"}, dataset="ADVS") == "ADVS.BASETYPE 缺失（空）"
    nested = {
        "op": "and",
        "conditions": [
            {"op": "not_missing", "variable": "RANDDT"},
            {"op": "eq", "variable": "SAFFL", "value": "Y"},
        ],
    }
    assert human_condition(nested) == "（RANDDT 非缺失 且 SAFFL = Y）"


def test_ars_projection_and_cli_dispatch(tmp_path):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    task_id = spec["tfl_id"]
    dispatch(str(root), "save-spec", {"tfl_id": task_id, "spec": spec})

    study_ars = dispatch(str(root), "ars", {})
    assert study_ars["ars_version"] == "1.0"
    re_doc = study_ars["reporting_event"]
    assert re_doc["version"] == "1.0"
    assert len(re_doc["analysisSets"]) == 1
    assert re_doc["analysisSets"][0]["condition"]["comparator"] in {"EQ", "IN"}
    assert len(re_doc["methods"]) == 1
    assert len(re_doc["analyses"]) == 1
    assert len(re_doc["outputs"]) == 1
    assert re_doc["outputs"][0]["displays"][0]["display"]["displaySections"]

    single = dispatch(str(root), "ars", {"tfl_id": task_id})
    assert single["tfl_id"] == task_id
    assert len(single["reporting_event"]["analyses"]) == 1


def test_review_page_renders_annotated_shell_and_serves_ars_exports(tmp_path):
    root = create_demo(tmp_path / "study")
    project = Project(root)
    spec = read_json(root / "demo-shell_annotation.json")
    task_id = spec["tfl_id"]
    dispatch(str(root), "preprocess", {})
    saved = dispatch(str(root), "save-spec", {"tfl_id": task_id, "spec": spec})

    path = "/review/ars-test-token"
    with ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        server.RequestHandlerClass = handler_for(project, {task_id: saved["spec_hash"]}, path, origin)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def get(url):
            with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as conn:
                conn.request("GET", url)
                resp = conn.getresponse()
                return resp.status, resp.headers, resp.read().decode("utf-8")

        try:
            code, _, html = get(path)
            assert code == 200
            assert "批注式表壳对照" in html
            assert "研究级公共口径总览" in html
            assert "CDISC ARS v1.0 元数据" in html
            assert f"{path}/ars.json?download=1" in html
            assert f"{path}/ars/{task_id}.json?download=1" in html
            # Default view keeps edit drawers collapsed (not open) when there are no form errors
            assert '<details class="block edit-drawer" >' in html or '<details class="block edit-drawer">' in html

            # Study-level ARS JSON export (inline + download attachment)
            code, headers, body = get(f"{path}/ars.json")
            assert code == 200 and "application/json" in headers["Content-Type"]
            parsed = json.loads(body)
            assert parsed["version"] == "1.0" and len(parsed["outputs"]) == 1

            code, headers, _ = get(f"{path}/ars.json?download=1")
            assert code == 200 and "attachment;" in headers["Content-Disposition"]

            # Per-table ARS JSON export + strict query validation
            code, headers, body = get(f"{path}/ars/{task_id}.json?download=1")
            assert code == 200 and f"{task_id}-ars-v1.0.json" in headers["Content-Disposition"]
            single = json.loads(body)
            assert len(single["analyses"]) == 1

            assert get(f"{path}/ars/{task_id}.json?other=1")[0] == 404
            assert get(f"{path}/ars/unknown.json")[0] == 404
            assert get("/review/wrong-token/ars.json")[0] == 404
        finally:
            server.shutdown()
            thread.join()


def test_annotated_shell_classifies_dynamic_conditional_and_shared_objects():
    shell_common = {
        "source_document": "shell.docx",
        "programming_note": "If the reason is related to COVID-19, add 'COVID-19 Related' row.",
        "footnotes": ["Footnote 1"],
        "table": {
            "row_label_columns": 1,
            "column_count": 4,
            "rows": [
                {"is_header": True, "cells": ["Category", "Placebo (N=xx)", "KarXT (N=xx)", "Overall (N=xx)"]},
                {"is_header": False, "cells": ["Subjects with at least One Event", "xx (xx.x)", "xx (xx.x)", "xx (xx.x)"]},
                {"is_header": False, "cells": ["COVID-19 Related", "xx (xx.x)", "xx (xx.x)", "xx (xx.x)"]},
                {"is_header": False, "cells": ["Category for Protocol Deviation", "xx (xx.x)", "xx (xx.x)", "xx (xx.x)"]},
            ],
        },
    }
    base_spec = {
        "schema_version": "1.0",
        "family": "Demographic",
        "table_summary": "IPD Summary",
        "analysis": {
            "datasets": ["ADSL", "ADDV"],
            "subject_key": "USUBJID",
            "count_unit": "subject",
            "population": {"dataset": "ADSL", "variable": "ITTFL", "values": ["Y"], "description": "Intent-to-treat Set"},
            "treatment": {"dataset": "ADSL", "variable": "ARM"},
            "denominator": "ITT N",
            "methods": "Count distinct subjects.",
            "missing_rule": "COVID-19 Related row shown only when a subject qualifies.",
            "total_rule": "All ITT subjects",
        },
        "display": {
            "title": "Table 14.1.3",
            "orientation": "landscape",
            "required_row_labels": ["Subjects with at least One Event"],
            "check_subject_counts": True,
            "check_group_totals": True,
            "allow_all_zero": False,
            "footnotes": ["Footnote 1"],
        },
        "source_datasets": [{"sas_member": "ADSL", "file_name": "adsl.sas7bdat"}, {"sas_member": "ADDV", "file_name": "addv.sas7bdat"}],
        "column_variables": [{"dataset": "ADSL", "variable": "ARM", "label": "Arm", "usage": "治疗分组"}],
        "filter_variables": [
            {"dataset": "ADSL", "variable": "ITTFL", "condition": {"op": "eq", "variable": "ITTFL", "value": "Y"}, "reason": "ITT"},
            {"dataset": "ADDV", "variable": "SEVERITY", "condition": {"op": "eq", "variable": "SEVERITY", "value": "IPD"}, "reason": "IPD only"},
        ],
        "row_definitions": [
            {"row_label": "Subjects with at least One Event", "row_kind": "total", "variables": ["USUBJID"], "condition": {"op": "not_missing", "variable": "USUBJID"}},
            {"row_label": "COVID-19 Related", "variables": ["DCT19REL"], "condition": {"op": "eq", "variable": "DCT19REL", "value": "Yes"}},
            {"row_label": "Category for Protocol Deviation", "row_kind": "category", "variables": ["DVCAT"], "condition": {"op": "not_missing", "variable": "DVCAT"}},
        ],
        "counting_method": {"subject_key": "USUBJID", "numerator": "n", "denominator": "ITT N", "overall": "All ITT"},
        "sources": [],
        "uncertainties": [],
    }
    schemas = {"ADSL": {"file": "adsl.sas7bdat"}, "ADDV": {"file": "addv.sas7bdat"}}
    tasks = [
        {"id": "01_14_1_3", "state": "SPEC_READY", "spec_hash": "a" * 64, "spec": base_spec, "payload": {"number": "14.1.3", "shell": shell_common, "schemas": schemas}},
        {"id": "02_14_1_4", "state": "SPEC_READY", "spec_hash": "b" * 64, "spec": base_spec, "payload": {"number": "14.1.4", "shell": shell_common, "schemas": schemas}},
    ]
    bundle = build_study_ars_bundle("TEST-STUDY", tasks)
    # Deduplicated study-level ARS objects shared across both tables
    assert len(bundle["study_summary"]["analysis_sets"]) == 1
    assert len(bundle["study_summary"]["analysis_sets"][0]["tables"]) == 2
    assert len(bundle["study_summary"]["data_subsets"]) == 1

    view = bundle["table_views"]["01_14_1_3"]
    assert [r["kind"] for r in view["annotated_rows"]] == ["total", "conditional", "data_driven"]
    assert view["annotated_columns"][2]["var_ref"] == "全体合并"
    # Render HTML cleanly with study overview opened for 2+ tables
    html = render_page("TEST-STUDY", tasks, review_path="/review/tok")
    assert '<details class="study-ars" open>' in html
    assert "条件显示" in html and "动态展开" in html

    base_spec["filter_variables"][0]["condition"]["value"] = "N"
    changed = build_study_ars_bundle("TEST-STUDY", tasks)
    assert len(changed["study_summary"]["data_subsets"]) == 2
