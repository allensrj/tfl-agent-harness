"""Regression tests for:
1. Hierarchical level-grouped required_row_labels validation (18_14_3_4_5_1 Vital Signs deadlock fix).
2. Merged bundle PDF front-page clickable TOC + PDF bookmarks + /UseOutlines.
3. Dual-language R vs SAS visual comparison PDFs written to output/pdf_compare/ (identical cells
   preserved as-is, differing cells yellow-highlighted with two-line R / SAS display).
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pyreadstat
import pytest
from pypdf import PdfReader

from harness.common import read_json
from harness.reused.sas_reports import validate_display_row_labels
from harness.service import dispatch
from scripts.create_demo import create_demo, demo_program


def _vital_signs_rows(*, swap_change=False, strip_predose_indent=False, swap_params=False):
    params = ["Temperature (C)", "Sitting Systolic Blood Pressure (mmHg)"] if swap_params else [
        "Sitting Systolic Blood Pressure (mmHg)", "Temperature (C)",
    ]
    rows = []
    for param in params:
        rows.append(param)
        for visit, has_predose in (("Baseline", False), ("Day 3 – 2 h", True), ("Day 15/Early Term", False)):
            rows.append(f"    {visit}")
            for stat in ("n", "Mean (SD)", "Median", "Min, Max"):
                rows.append(f"        {stat}")
            if visit != "Baseline":
                blocks = [("Change from Predose [1]", has_predose), ("Change from Baseline", True)] if swap_change else [
                    ("Change from Baseline", True), ("Change from Predose [1]", has_predose),
                ]
                for blk, include in blocks:
                    if not include:
                        continue
                    indent = "" if (strip_predose_indent and blk == "Change from Predose [1]") else "        "
                    rows.append(f"{indent}{blk}")
                    for stat in ("n", "Mean (SD)", "Median", "Min, Max"):
                        rows.append(f"            {stat}")
    return rows


def test_hierarchical_required_row_labels_accepts_vital_signs_and_rejects_inversions():
    shell = {"table": {"column_count": 2, "row_label_columns": 1, "rows": []}}
    required = [
        "Sitting Systolic Blood Pressure (mmHg)",
        "Temperature (C)",
        "Baseline",
        "Day 3 – 2 h",
        "Day 15/Early Term",
        "n",
        "Mean (SD)",
        "Median",
        "Min, Max",
        "Change from Baseline",
        "Change from Predose [1]",
    ]
    valid_rows = _vital_signs_rows()
    validate_display_row_labels(
        {"COL0": valid_rows, "COL1": [""] * len(valid_rows)},
        ["COL0", "COL1"],
        shell,
        required_labels=required,
    )

    # Swapping Change from Predose before Change from Baseline must still fail
    swapped_change = _vital_signs_rows(swap_change=True)
    with pytest.raises(ValueError, match="Change from Baseline|Change from Predose"):
        validate_display_row_labels(
            {"COL0": swapped_change, "COL1": [""] * len(swapped_change)},
            ["COL0", "COL1"],
            shell,
            required_labels=required,
        )

    # Swapping top-level parameter order must still fail
    swapped_params = _vital_signs_rows(swap_params=True)
    with pytest.raises(ValueError, match="Temperature|Sitting"):
        validate_display_row_labels(
            {"COL0": swapped_params, "COL1": [""] * len(swapped_params)},
            ["COL0", "COL1"],
            shell,
            required_labels=required,
        )

    # Stripping indentation breaks depth hierarchy and must still fail
    flat_predose = _vital_signs_rows(strip_predose_indent=True)
    with pytest.raises(ValueError, match="Change from Predose"):
        validate_display_row_labels(
            {"COL0": flat_predose, "COL1": [""] * len(flat_predose)},
            ["COL0", "COL1"],
            shell,
            required_labels=required,
        )

    # Missing required label must still fail
    with pytest.raises(ValueError, match="Standing Pulse Rate"):
        validate_display_row_labels(
            {"COL0": valid_rows, "COL1": [""] * len(valid_rows)},
            ["COL0", "COL1"],
            shell,
            required_labels=[*required, "Standing Pulse Rate"],
        )


def _dual_pipeline(tmp_path, monkeypatch, *, sas_mean_override=None, sas_n1_override=None):
    root = create_demo(tmp_path / "study")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    tid = spec["tfl_id"]
    saved = dispatch(str(root), "save-spec", {"tfl_id": tid, "spec": spec, "validate_review": True})
    version = {"tfl_id": tid, "spec_hash": saved["spec_hash"]}
    dispatch(str(root), "approve-spec", version)

    monkeypatch.setattr("harness.runner.image_info", lambda *a, **k: {"id": "test"})

    def simulate(lang, directory):
        path = directory / "outputs" / ("output.xpt" if lang == "r" else "data/final.xpt")
        path.parent.mkdir(parents=True, exist_ok=True)
        g1_mean = sas_mean_override if (lang == "sas" and sas_mean_override) else "4.0 (1.0)"
        n1_val = sas_n1_override if (lang == "sas" and sas_n1_override is not None) else 4
        frame = pd.DataFrame({
            "ROW": ["n", "Mean (SD)", "Median", "Min, Max"],
            "G1": [str(n1_val), g1_mean, "4.0", "2, 5"],
            "G2": ["4", "5.0 (2.0)", "5.0", "3, 6"],
            "N1": [n1_val] * 4,
            "N2": [4] * 4,
        })
        pyreadstat.write_xport(frame, path, file_format_version=5)
        return {"status": "passed", "returncode": 0, "warning_count": 0, "errors": []}

    monkeypatch.setattr("harness.runner.execute_r", lambda project, directory, *a: simulate("r", directory))
    monkeypatch.setattr("harness.runner.execute", lambda project, directory, *a, **kw: simulate("sas", directory))

    report = {
        "title": "Demographics - Age",
        "columns": [
            {"name": "ROW", "label": "Statistic"},
            {"name": "G1", "label": "Placebo (N={N})", "header_n": {"column": "N1"}},
            {"name": "G2", "label": "Active (N={N})", "header_n": {"column": "N2"}},
        ],
    }
    for lang in ("r", "sas"):
        code = "tfl_export_xpt(df)" if lang == "r" else "data work.x; run;"
        res = dispatch(str(root), "submit", {**version, "language": lang, "code": demo_program(code, lang), "report_spec": report})
        assert res["status"] == "AUTO_VALIDATED", res
    return root, tid


def test_merge_pdf_includes_clickable_toc_and_bookmarks(tmp_path, monkeypatch):
    root, tid = _dual_pipeline(tmp_path, monkeypatch)
    bundle = dispatch(str(root), "merge", {"language": "r"})
    assert bundle["toc_pages"] >= 1
    assert bundle["cover_pages"] == bundle["toc_pages"]
    assert bundle["entries"][0]["start_page"] == bundle["toc_pages"] + 1

    reader = PdfReader(bundle["path"])
    assert len(reader.pages) == bundle["toc_pages"] + bundle["entries"][0]["pages"]
    assert reader.page_mode == "/UseOutlines"

    toc_text = reader.pages[0].extract_text() or ""
    assert "Table of Contents" in toc_text
    assert "14.1.1" in toc_text
    assert "Demographics - Age" in toc_text

    # Verify clickable Link annotation on TOC page pointing to table start page
    annots = reader.pages[0].get("/Annots") or []
    assert len(annots) >= 1
    link_obj = annots[0].get_object()
    assert link_obj.get("/Subtype") == "/Link"

    # Verify PDF bookmarks include Table of Contents and the table entry
    outline_titles = [item.title for item in reader.outline if hasattr(item, "title")]
    assert outline_titles[0] == "Table of Contents"
    assert any(tid in title for title in outline_titles[1:])


def test_compare_pdf_outputs_to_pdf_compare_with_yellow_diff_highlights(tmp_path, monkeypatch):
    # Case 1: Differing Mean (SD) value between R ("4.0 (1.0)") and SAS ("4.5 (1.2)")
    root, tid = _dual_pipeline(tmp_path, monkeypatch, sas_mean_override="4.5 (1.2)")
    res = dispatch(str(root), "compare-pdf", {})
    assert res["status"] == "COMPARE_PDF_GENERATED"
    assert res["shared_count"] == 1
    assert res["summary"] == {"different": 1}

    out_dir = Path(res["output_dir"])
    assert out_dir == root / "output" / "pdf_compare"
    table_pdf = Path(res["tables"][0]["compare_pdf"])
    bundle_pdf = Path(res["bundle_pdf"])
    summary_json = Path(res["summary_json"])
    assert table_pdf.is_file() and bundle_pdf.is_file() and summary_json.is_file()
    assert json.loads(summary_json.read_text(encoding="utf-8"))["shared_count"] == 1

    # Verify single-table compare PDF shows R: / SAS: two-line diff and yellow fill in content stream
    table_reader = PdfReader(table_pdf)
    text = table_reader.pages[0].extract_text() or ""
    assert "DIFFERENT" in text
    assert "R: 4.0 (1.0)" in text
    assert "SAS: 4.5 (1.2)" in text
    # Unchanged cells keep original single value without R:/SAS: prefix
    assert "5.0 (2.0)" in text and "R: 5.0 (2.0)" not in text
    stream = table_reader.pages[0].get_contents().get_data().decode("latin-1", errors="ignore")
    # ReportLab emits RGB fill "1 .929 .502 rg" (or "1 0.929 0.502 rg") for _YELLOW_VALUE_BG
    assert ".929" in stream and ".502" in stream

    # Verify compare bundle PDF has TOC + clickable link + bookmarks
    bundle_reader = PdfReader(bundle_pdf)
    assert bundle_reader.page_mode == "/UseOutlines"
    assert "Table of Contents" in (bundle_reader.pages[0].extract_text() or "")
    assert len(bundle_reader.pages[0].get("/Annots") or []) >= 1
    outline_titles = [item.title for item in bundle_reader.outline if hasattr(item, "title")]
    assert outline_titles[0] == "Table of Contents"
    assert any(tid in title and "DIFF" in title for title in outline_titles[1:])

    # Case 2: Matched table keeps clean layout with zero yellow diff markers
    root2, _ = _dual_pipeline(tmp_path / "matched", monkeypatch)
    res2 = dispatch(str(root2), "compare-pdf", {})
    assert res2["summary"] == {"matched": 1}
    matched_text = PdfReader(res2["tables"][0]["compare_pdf"]).pages[0].extract_text() or ""
    assert "MATCHED" in matched_text
    assert "SAS: " not in matched_text


def test_comparison_publication_is_one_recoverable_batch(tmp_path, monkeypatch):
    from harness import comparison
    from harness.project import Project
    from harness.reused import bundle_pdf, compare_pdf
    from harness.store import Store

    root, tid = _dual_pipeline(tmp_path, monkeypatch)
    project = Project(root)
    store = Store(project.state)
    task = store.task(tid)
    other = {**task, "id": "second"}
    real_compare = comparison._compare_task

    def compare(project, store, current, limit):
        item, plans, shell = real_compare(project, store, task, limit)
        return {**item, "tfl_id": current["id"]}, plans, shell

    monkeypatch.setattr(comparison, "_compare_task", compare)
    out = project.paths["pdf_compare"]

    def publish(tasks):
        return comparison.compare_pdf_deliverables(project, store, tasks)

    def snapshot():
        return {p.name: p.read_bytes() for p in out.iterdir()}

    try:
        initial = publish([task, other])
        assert initial["shared_count"] == 2
        (out / "personal.pdf").write_bytes(b"not part of the batch")
        before = snapshot()
        original = compare_pdf.render_table_compare_pdf

        def fail_second(**kwargs):
            if kwargs["output_pdf"].name.startswith("second"):
                raise OSError("injected render error")
            return original(**kwargs)

        def fail(*args, **kwargs):
            raise OSError("injected write error")

        for module, name, function in [(compare_pdf, "render_table_compare_pdf", fail_second),
                                       (bundle_pdf, "build_bundle_pdf", fail),
                                       (comparison, "atomic_json", fail)]:
            with monkeypatch.context() as m:
                m.setattr(module, name, function)
                with pytest.raises(OSError, match="injected"):
                    publish([task, other])
            assert snapshot() == before
        replace = Path.replace

        def fail_manifest(path, target):
            if path.name == "comparison_summary.json":
                raise OSError("injected manifest error")
            return replace(path, target)

        with monkeypatch.context() as m:
            m.setattr(Path, "replace", fail_manifest)
            with pytest.raises(OSError, match="injected"):
                publish([task])
        assert snapshot() == before
        assert not (project.state / "file-change.json").exists()
        publish([task])
        assert not (out / "second_compare.pdf").exists()
        assert publish([])["status"] == "NO_SHARED_TABLES"
        assert set(snapshot()) == {"personal.pdf", "comparison_summary.json"}
    finally:
        store.close()


@pytest.mark.parametrize("arms", [1, 6])
def test_parent_n_difference_is_highlighted_once_per_spanning_arm(tmp_path, arms):
    from harness.reused.comparison_plan import table_plan
    from harness.reused.compare_pdf import render_table_compare_pdf
    from harness.reused.sas_reports import ReportSpec

    groups = ["Placebo"] + [f"Dose {i}" for i in range(1, arms)]
    parents = ["Statistic"]+[g+" (N=xx)" for g in groups for _ in range(2)]
    leaves = [""]+["Low", "High"]*arms
    shell = {"table": {"header_rows": 2, "row_label_columns": 1, "matrix": [parents, leaves]}}
    spec = ReportSpec(title="Shift", columns=[{"name": f"C{i}", "label": h} for i, h in enumerate(parents)])

    def side(n):
        headers = [s.replace("xx", str(n) if s.startswith("Placebo") else "8") for s in parents]
        return [{"section": "primary", "spec": spec, "headers": headers,
                 "rows": [(f"Row {i}", *(["1"]*2*arms)) for i in range(80)]}]

    item, plans = table_plan(side(4), side(6), shell, 1)
    assert item["counts"] == {"denominator": 1}
    assert item["examples"][0]["header_level"] == 1 and item["examples"][0]["end_column"] == 3
    pdf = tmp_path / "multilevel.pdf"
    render_table_compare_pdf(sections=plans, shell=shell, study_id="S", output_pdf=pdf)
    pages = PdfReader(pdf).pages
    assert len(pages) >= 2
    for page in pages:
        text = " ".join(page.extract_text().split())
        assert text.count("Placebo (N=4)") == 1 and "R: Placebo (N=4)" in text
        assert text.count("Placebo (N=6)") == 1 and "SAS: Placebo (N=6)" in text
        assert "Low" in text and "High" in text and "DIFFERENT" in text


def test_plan_compares_order_identity_effective_headers_and_aligned_rows(tmp_path):
    from harness.reused.comparison_plan import table_plan
    from harness.reused.compare_pdf import render_table_compare_pdf
    from harness.reused.sas_reports import ReportSpec

    shell = {"table": {"header_rows": 1, "matrix": [["Statistic", "Arm (N=xx)"]]}}
    spec = ReportSpec(title="Age", columns=[{"name": "R", "label": ""}, {"name": "P", "label": ""}])
    base = {"spec": spec, "headers": ["Statistic", "Arm (N=5)"], "rows": [("n", "4"), ("n", "3")]}
    a = [{**base, "section": s} for s in ("primary", "alpha", "beta")]
    b = [{**s, "headers": ["Characteristic", "Arm (N=5)"]} for s in a]
    assert table_plan(a, b, shell, 1)[0]["status"] == "matched"
    b[1:] = b[1:][::-1]
    result, plans = table_plan(a, b, shell, 1)
    assert result["counts"] == {"sections": 1}
    pdf = tmp_path / "order.pdf"
    info = render_table_compare_pdf(sections=plans, shell=shell, study_id="S", output_pdf=pdf)
    assert info["counts"] == result["counts"] and info["status"] == "different"
    assert "Section order" in PdfReader(pdf).pages[0].extract_text()
    b[0]["spec"] = spec.model_copy(update={"analysis_method": "LOCF", "parameter": "AGE"})
    b[0]["rows"] = [("n", "4"), ("Visit", ""), ("n", "2")]
    result, plans = table_plan(a, b, shell, 1)
    assert result["counts"] == dict(sections=1, title=1, parameter=1, analysis_method=1, sas_only_row=1, value=1)
    diff = next(x for x in result["examples"] if x["kind"] == "value")
    assert (diff["r_row"], diff["sas_row"]) == (2, 3)
