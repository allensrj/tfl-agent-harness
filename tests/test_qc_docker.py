"""Opt-in real R/OpenSAS smoke test via MCP, entirely on synthetic material."""
import json
import os
from http.client import HTTPConnection
from urllib.parse import urlencode, urlsplit

import pytest

from test_mcp_server import _McpClient
from scripts.create_demo import create_demo, demo_program
from scripts.smoke_sas import PROGRAM


@pytest.mark.skipif(os.environ.get("TFL_TEST_DOCKER") != "1", reason="requires both local sandbox images")
@pytest.mark.parametrize("multi_stub", [False, True])
def test_real_dual_language_qc(tmp_path, multi_stub):
    root = create_demo(tmp_path / "synthetic")
    if multi_stub:
        from docx import Document
        from docx.shared import Inches

        path = root / "shell/shell.docx"
        doc = Document(path)
        table = doc.tables[0]
        table.add_column(Inches(1.5))
        for i, row in enumerate(table.rows):
            labels = ["Parameter" if i == 0 else "Age" if i == 1 else ""]
            labels.extend(cell.text for cell in row.cells[:-1])
            for cell, text in zip(row.cells, labels):
                cell.text = text
        doc.save(path)
    client = _McpClient(["--study", str(root), "--host", "opencode"])
    def call(name, **kwargs):
        response, _ = client.call_tool(name, kwargs)
        assert response["ok"], response
        return response["result"]
    try:
        client.request("initialize", {"protocolVersion": "2025-03-26"})
        assert call("tfl_project", action="status")["locked_study"] == str(root)
        call("tfl_status")
        call("tfl_preprocess")
        spec = json.loads((root/"demo-shell_annotation.json").read_text())
        tid = spec["tfl_id"]
        if multi_stub:
            view = call("tfl_task", action="get", tfl_id=tid, detail="annotation", include_image=False)
            assert view["shell"]["table"]["body_rows"][0]["raw_row_labels"] == ["Age", "n"]
            spec["row_definitions"][0]["row_label"] = "Age / n"
            spec["display"]["required_row_labels"] = ["Age / n", "Mean (SD)"]
        rules = {"cohorts": {}, "cells": []}
        for col, arm in enumerate(("Placebo", "Active"), 1):
            rules["cohorts"][arm] = {"dataset": "ADSL", "filters": {"SAFFL": ["Y"], "TRT01A": [arm]}}
            rules["cells"].extend([{"column": col, "format": "header_n", "denominator_ref": arm},
                                   {"column": col, "row_id": "row_1", "format": "count_only", "numerator": arm}])
        spec["analysis"]["qc_rules"] = rules
        result = call("tfl_task", action="save_shell_annotation", tfl_id=tid, shell_annotation=spec)
        key = result["shell_annotation_hash"]
        page = urlsplit(call("tfl_confirm_shell_annotation")["review_url"])
        assert page.hostname == "127.0.0.1"
        conn = HTTPConnection(page.hostname, page.port, timeout=10)
        try:
            conn.request("GET", page.path, headers={"Host": page.netloc})
            review = conn.getresponse().read().decode()
            assert "denominator_ref" in review and "只核验下列 4 个位置" in review
            assert ("row_1 Age / n" if multi_stub else "row_1 n") in review
            from test_review_edits import editable_fields
            form = editable_fields(review)
            form["edit.filter_variables.0.condition"] = json.dumps(
                {"op": "in", "variable": "SAFFL", "values": ["Y", "N"]})
            form.update(decision="approve", comment="synthetic population change")
            conn.request("POST", page.path, body=urlencode(form), headers={"Origin": f"http://{page.netloc}",
                         "Host": page.netloc, "Content-Type": "application/x-www-form-urlencoded"})
            response = conn.getresponse()
            assert response.status == 422 and "独立核验" in response.read().decode()
            body = urlencode({"task_id": tid, "decision": "approve", "comment": "synthetic test fixture"})
            conn.request("POST", page.path, body=body, headers={"Origin": f"http://{page.netloc}",
                         "Host": page.netloc, "Content-Type": "application/x-www-form-urlencoded"})
            assert conn.getresponse().status == 303
        finally:
            conn.close()
        report = {"title": "Demographics - Age", "columns": [
            {"name": "ROW", "label": "Statistic"},
            {"name": "A", "label": "Placebo (N={N})", "header_n": {"column": "NA"}},
            {"name": "B", "label": "Active (N={N})", "header_n": {"column": "NB"}}]}
        r = demo_program("""
d <- tfl_read_adam("ADSL")
d <- d[d$SAFFL == "Y",]
f <- function(g) {
 x <- d$AGE[d$TRT01A == g]
 c(as.character(length(x)), sprintf("%.1f (%.1f)", tfl_round_display(mean(x)), tfl_round_display(sd(x))),
   sprintf("%.1f", median(x)), sprintf("%.0f, %.0f", min(x), max(x)))
}
out <- data.frame(ROW=c("n","Mean (SD)","Median","Min, Max"), A=f("Placebo"), B=f("Active"))
out[["NA"]] <- tfl_n_subjects(d$USUBJID, d$TRT01A=="Placebo")
out[["NB"]] <- tfl_n_subjects(d$USUBJID, d$TRT01A=="Active")
tfl_export_xpt(out)
""")
        sas = PROGRAM.replace("src.pilot", "src.adsl").split("libname second")[0]
        if multi_stub:
            report["columns"].insert(0, {"name": "PARAM", "label": "Parameter"})
            r = r.replace("out <- data.frame(ROW=", 'out <- data.frame(PARAM=c("Age","","",""), ROW=')
            sas = (sas.replace("length ROW A B", "length PARAM ROW A B")
                   .replace("keep ROW A B", "keep PARAM ROW A B")
                   .replace("ROW='n';", "PARAM='Age'; ROW='n';")
                   .replace("ROW='Mean (SD)';", "PARAM=''; ROW='Mean (SD)';"))
        for lang, good, bad in [("r", r, r.replace('d$TRT01A=="Placebo"', 'd$SAFFL=="Y"')),
                                ("sas", sas, sas.replace("ROW='n';", "NA=NA+NB; ROW='n';"))]:
            def submit(code):
                return call(f"tfl_submit_{lang}", tfl_id=tid, code=code, report_spec=report,
                            shell_annotation_hash=key)
            if lang == "sas":
                bad += """
data work.optional;
  score=42;
  if missing(optional_flag) then do;
    marker=1;
  end;
  keep score;
run;
"""
            wrong = submit(bad)
            if lang == "sas":
                [note] = [d for d in wrong["run"]["diagnostics"] if d["code"] == "SAS_UNINITIALIZED"]
                assert note["severity"] == "warning" and note["variables"] == ["OPTIONAL_FLAG"]
            assert wrong.get("failure_stage") == "outputs", wrong
            assert wrong["output_check"]["issues"][0]["check"] == "approved_rule_checks", wrong
            passed = submit(good)
            assert passed["status"] == "AUTO_VALIDATED", passed
            assert passed["output_check"]["approved_rule_checks"]["cells_checked"] == 4
        assert call("tfl_compare")["summary"] == {"matched": 1}
        for lang in ("r", "sas"):
            bundle = call("tfl_merge_pdf", language=lang, require_match=True)
            assert bundle["coverage"]["complete"] and not bundle["review_pending"]["rule_checks"]
            assert bundle["review_pending"]["independent_qc"] == [tid]

        # Both languages can agree on an untested mean. A single changed side must
        # first fail comparison, and a trusted numerical fixture must catch both.
        shifted = {"r": r.replace("mean(x)", "mean(x)+1"),
                   "sas": sas.replace("ROW='Mean (SD)';", "MA=MA+1; MB=MB+1; ROW='Mean (SD)';")}
        for lang, code in shifted.items():
            result = call(f"tfl_submit_{lang}", tfl_id=tid, code=code, report_spec=report,
                          shell_annotation_hash=key)
            assert result["status"] == "AUTO_VALIDATED", result
            if lang == "r":
                diff = call("tfl_compare")["tables"][0]
                assert diff["counts"] == {"value": 2} and diff["examples"][0]["r"] == "56.0 (12.9)", diff
                assert diff["examples"][0]["sas"] == "55.0 (12.9)"
        assert call("tfl_compare")["summary"] == {"matched": 1}
        previous = call("tfl_compare_pdf")
        assert previous["summary"] == {"matched": 1}
        expected = {"schema_version": 1, "reference": "Fixed synthetic ages in create_demo",
                    "reports": {"primary": {"rows": [{"where": {"ROW": "Mean (SD)"},
                                 "cells": {"A": "55.0 (12.9)", "B": "45.0 (12.9)"}}]}}}
        for lang in shifted:
            target = root / "intermediate" / "analysis_acceptance"
            if lang == "r":
                target /= "r"
            target.mkdir(parents=True, exist_ok=True)
            (target / f"{tid}.json").write_text(json.dumps(expected))
            rejected = call("tfl_revalidate", language=lang, tfl_id=tid)
            assert rejected["failure_stage"] == "outputs" and "数据格不符" in str(rejected["output_check"]["issues"]), rejected
            assert rejected["remaining_attempts"] == 2
        assert not os.path.exists(previous["bundle_pdf"])
        comparison = call("tfl_compare")
        assert comparison["tables"][0]["revalidation_required"]
        visual = call("tfl_compare_pdf")
        assert visual["tables"] == comparison["tables"]
        assert visual["status"] == "NO_SHARED_TABLES"
        assert visual["summary"] == {"revalidation_required": 1}
        assert not os.path.exists(previous["bundle_pdf"])
        assert not os.path.exists(previous["tables"][0]["compare_pdf"])
        pending = call("tfl_status", target_languages=["r", "sas"])
        assert not pending["complete"] and pending["tasks"][0]["requires_revalidation"] == ["r", "sas"]
        for lang, code in [("r", r), ("sas", sas)]:
            fixed = call(f"tfl_submit_{lang}", tfl_id=tid, code=code, report_spec=report,
                         shell_annotation_hash=key)
            assert fixed["output_check"]["statistical_acceptance"]["status"] == "passed", fixed
        bundle = call("tfl_merge_pdf", language="r", require_match=True)
        assert not bundle["review_pending"]["independent_qc"]
        assert bundle["entries"][0]["acceptance_coverage"] == {"cells": 2, "headers": 0}
        assert bundle["entries"][0]["approved_rule_checks"]["requested_by_format"] == {"header_n": 2, "count_only": 2}
        assert call("tfl_status", target_languages=["r", "sas"])["complete"]
        final = call("tfl_finalize", compare_pdf=True)
        assert final["status"] == "DRAFT_COMPLETE"
        assert final["comparison"]["summary"] == {"matched": 1}
        assert all(b["checks"][tid]["source_checks"] == "passed" for b in final["bundles"].values())
    finally:
        client.close()
