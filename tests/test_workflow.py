from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path

import pandas as pd
import pyreadstat
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from harness.cli import handle
from harness.common import HarnessError, ProjectLock, read_json
from harness.project import HARNESS_ROOT, Project, initialize
from harness.runner import check_outputs, sandbox_command
from harness.service import dispatch
from scripts.create_demo import create_demo, demo_program


@pytest.fixture
def study(tmp_path):
    root = create_demo(tmp_path / "study with spaces")
    return root


@pytest.fixture
def prepared(study):
    dispatch(str(study), "preprocess", {})
    return study


@pytest.fixture
def approved(prepared):
    spec = read_json(prepared / "demo-shell_annotation.json")
    result = dispatch(str(prepared), "save-spec", {"tfl_id": "01_14_1_1", "spec": spec})
    dispatch(str(prepared), "approve-spec", {"tfl_id": "01_14_1_1", "spec_hash": result["spec_hash"]})
    return prepared, result["spec_hash"]


def submit(root, spec_hash, **kwargs):
    if "code" in kwargs:
        kwargs["code"] = demo_program(kwargs["code"], kwargs.get("language", "r"))
    return dispatch(str(root), "submit", {"tfl_id": "01_14_1_1", "spec_hash": spec_hash, **kwargs})


def make_pdf(path):
    writer = PdfWriter()
    page = writer.add_blank_page(width=792, height=612)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 50 550 Td (Demographics - Age) Tj 0 -25 Td (Statistic       Placebo       Active) Tj 0 -16 Td (                     N=4             N=4) Tj 0 -25 Td (n                 4             4) Tj 0 -25 Td (Mean \\(SD\\)   5.0 \\(1.0\\)   6.0 \\(1.0\\)) Tj 0 -25 Td (Median   5.0   6.0) Tj 0 -25 Td (Min, Max   3, 7   4, 8) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    with path.open("wb") as f:
        writer.write(f)


def fake_runner(monkeypatch, *, fail=False):
    calls = []
    monkeypatch.setattr("harness.runner.image_info", lambda project: {"id": "sha256:test-image"})
    def execute(project, directory, environment, data_dir, spec_path):
        calls.append(directory)
        assert sorted(p.name for p in data_dir.iterdir()) == ["adsl.xpt"]
        outputs = directory / "outputs"
        outputs.mkdir()
        if not fail:
            make_pdf(outputs / "output.pdf")
            pyreadstat.write_xport(pd.DataFrame({"ROW": ["n", "Mean (SD)", "Median", "Min, Max"], "GROUP1": ["4", "5.0 (1.0)", "5.0", "3, 7"], "GROUP2": ["4", "6.0 (1.0)", "6.0", "4, 8"]}), outputs / "output.xpt", file_format_version=5)
        return {"status": "failed" if fail else "passed", "returncode": 1 if fail else 0,
                "warning_count": 0, "errors": ["simulated R error"] if fail else []}
    monkeypatch.setattr("harness.runner.execute_r", execute)
    return calls


def test_language_output_layout_and_legacy_compatibility(tmp_path):
    root = tmp_path / "study"
    result = initialize(str(root))
    for language in ("r", "sas"):
        code = language.upper()
        expected = {"pdf": root / "output/pdf_output" / code,
                    "code": root / "output/code" / code,
                    "xpt": root / "output/xpt" / code}
        assert result["output_paths"][language] == {kind: str(path) for kind, path in expected.items()}
        assert all(path.is_dir() for path in expected.values())

    legacy = tmp_path / "old-study"
    legacy.mkdir()
    config = read_json(root / "tfl-project.json")
    config.pop("output_layout")
    config["paths"] = {"pdf": "reports", "xpt": "datasets"}
    (legacy / "tfl-project.json").write_text(json.dumps(config))
    previous = Project(legacy).summary()["output_paths"]
    assert previous["r"]["pdf"] == str(legacy / "reports")
    assert previous["sas"]["pdf"] == str(legacy / "reports/sas")
    assert previous["sas"]["xpt"] == str(legacy / "datasets/sas")
    assert previous["sas"]["code"] == str(legacy / "output/SAS")

    explicit = tmp_path / "nested-study"
    explicit.mkdir()
    config["output_layout"] = "by_language"
    config["paths"] = {"pdf": "reports", "xpt": "output/xpt/XPT",
                       "r": "output/code/Code/R", "sas": "output/code/Code/SAS"}
    (explicit / "tfl-project.json").write_text(json.dumps(config))
    nested = Project(explicit).summary()["output_paths"]
    assert nested["r"]["pdf"] == str(explicit / "reports/R")
    assert nested["r"]["code"] == str(explicit / "output/code/Code/R")
    assert nested["sas"]["xpt"] == str(explicit / "output/xpt/XPT/SAS")
    assert nested["sas"]["code"] == str(explicit / "output/code/Code/SAS")


def test_missing_materials_report_exact_paths(tmp_path):
    initialize(str(tmp_path))
    result = handle({"project_root": str(tmp_path), "operation": "preprocess"})
    assert result["error"]["code"] == "MATERIALS_MISSING"
    assert result["error"]["paths"]["data"] == str(tmp_path / "data")


def test_no_implicit_workspace_choice(tmp_path):
    result = handle({"project_root": str(tmp_path), "operation": "status"})
    assert result["error"]["code"] == "PROJECT_NOT_CONFIGURED"
    assert not (tmp_path / "tfl-project.json").exists()


def test_real_material_parse_and_no_subject_rows(prepared):
    result = dispatch(str(prepared), "get-task", {"tfl_id": "01_14_1_1"})
    assert result["task"]["datasets"] == ["ADSL"]
    assert result["task"]["shell"]["page_orientation"] == "landscape"
    assert result["state"] == "NEEDS_SPEC"
    assert "SYN-001" not in json.dumps(result)
    identifier = next(v for v in result["task"]["schemas"]["ADSL"]["variables"] if v["name"] == "USUBJID")
    assert "profile" not in identifier


def test_compact_task_preserves_table_and_metadata_and_allows_full_detail(prepared):
    task_id = {"tfl_id": "01_14_1_1"}
    full = dispatch(str(prepared), "get-task", task_id)
    summary = dispatch(str(prepared), "get-task", {**task_id, "compact": True})
    assert summary["task_detail"] == "summary" and 'detail="full"' in summary["detail_available"]
    assert summary["task"]["schemas"] == full["task"]["schemas"]
    assert summary["task"]["tracker"] == full["task"]["tracker"]
    table = full["task"]["shell"]["table"]
    reduced_table = summary["task"]["shell"]["table"]
    assert "matrix" not in reduced_table
    assert [row["cells"] for row in reduced_table["rows"]] == [row["cells"] for row in table["rows"]]
    assert summary["spec_template"] == full["spec_template"]
    assert dispatch(str(prepared), "get-task", {**task_id, "compact": True, "detail": "full"}) == full


def test_compact_approved_task_preserves_active_annotation(approved):
    root, annotation_hash = approved
    task_id = {"tfl_id": "01_14_1_1"}
    compact = dispatch(str(root), "get-task", {**task_id, "detail": "summary"})
    full = dispatch(str(root), "get-task", task_id)
    assert compact["spec"] == full["spec"]
    assert compact["spec_hash"] == annotation_hash
    assert "spec_template" not in compact
    assert "spec_template" in full


@pytest.mark.parametrize("change", ["variable", "source", "questions"])
def test_spec_blocks_bad_semantics(prepared, change):
    spec = read_json(prepared / "demo-shell_annotation.json")
    if change == "variable":
        spec["analysis"]["treatment"]["variable"] = "NONEXIST"
    elif change == "source":
        spec["sources"] = []
    else:
        spec["questions"] = ["Which denominator?"]
    with pytest.raises(HarnessError, match="规格尚不能执行"):
        dispatch(str(prepared), "save-spec", {"tfl_id": "01_14_1_1", "spec": spec})


def test_unconfirmed_spec_cannot_execute(prepared):
    with pytest.raises(HarnessError) as e:
        submit(prepared, "invented", code="print(1)")
    assert e.value.code == "SPEC_NOT_CONFIRMED"


def test_confirmation_binds_hash(prepared):
    spec = read_json(prepared / "demo-shell_annotation.json")
    saved = dispatch(str(prepared), "save-spec", {"tfl_id": "01_14_1_1", "spec": spec})
    with pytest.raises(HarnessError) as e:
        dispatch(str(prepared), "approve-spec", {"tfl_id": "01_14_1_1", "spec_hash": "old"})
    assert e.value.code == "SPEC_CHANGED"
    assert saved["state"] == "SPEC_READY"


def test_static_failure_never_runs_docker(approved, monkeypatch):
    root, spec_hash = approved
    monkeypatch.setattr("harness.runner.image_info", lambda _: pytest.fail("static errors must not invoke Docker"))
    result = submit(root, spec_hash, code='system("whoami")')
    assert result["failure_stage"] == "static"
    assert result["status"] == "AUTO_CHECK_FAILED"
    assert not list((root / "output/code/R").glob("*.R"))


def test_no_retry_in_backend_and_duplicate_submission(approved, monkeypatch):
    root, spec_hash = approved
    calls = fake_runner(monkeypatch, fail=True)
    first = submit(root, spec_hash, code="print(1)")
    assert first["failure_stage"] == "r_execution"
    assert len(calls) == 1
    second = submit(root, spec_hash, code="print(1)")
    assert second["deduplicated"] and len(calls) == 1
    submit(root, spec_hash, code="print(2)")
    assert len(calls) == 2


def test_budget_survives_new_backend_processes(approved):
    root, spec_hash = approved
    for i in range(5):
        assert submit(root, spec_hash, code=f'system("bad") # {i}')["status"] == "AUTO_CHECK_FAILED"
    with pytest.raises(HarnessError) as e:
        submit(root, spec_hash, code='system("sixth")')
    assert e.value.code == "ATTEMPT_BUDGET_EXHAUSTED"


def test_success_promotes_outputs_and_merge_checks_tampering(approved, monkeypatch):
    root, spec_hash = approved
    fake_runner(monkeypatch)
    result = submit(root, spec_hash, code="print(1)")
    assert result["status"] == "AUTO_VALIDATED", result
    assert all(Path(a["path"]).is_file() for a in result["artifacts"].values())
    assert dispatch(str(root), "merge", {})["status"] == "DRAFT_BUNDLE"
    Path(result["artifacts"]["r"]["path"]).write_text("modified")
    with pytest.raises(HarnessError) as e:
        dispatch(str(root), "merge", {})
    assert e.value.code == "ARTIFACT_CHANGED"


def test_changed_spec_revokes_approval_and_moves_old_files(approved, monkeypatch):
    root, spec_hash = approved
    fake_runner(monkeypatch)
    submit(root, spec_hash, code="print(1)")
    spec = read_json(root / "demo-shell_annotation.json")
    spec["analysis"]["missing_rule"] = "Exclude missing AGE; display NE for non-estimable SD"
    saved = dispatch(str(root), "save-spec", {"tfl_id": "01_14_1_1", "spec": spec})
    assert saved["spec_hash"] != spec_hash
    assert not (root / "output/pdf_output/R/01_14_1_1.pdf").exists()
    assert list((root / ".tfl/superseded").rglob("*.pdf"))
    with pytest.raises(HarnessError) as e:
        submit(root, spec_hash, code="print(1)")
    assert e.value.code == "SPEC_NOT_CONFIRMED"


def test_changed_input_blocks_old_result(approved):
    root, spec_hash = approved
    tracker = root / "tracker/tracker.csv"
    tracker.write_text(tracker.read_text().replace("Demographics - Age", "Demographics - Age Revised"))
    with pytest.raises(HarnessError) as e:
        submit(root, spec_hash, code="print(1)")
    assert e.value.code == "INPUT_CHANGED"
    dispatch(str(root), "preprocess", {})
    task = dispatch(str(root), "get-task", {"tfl_id": "01_14_1_1"})
    assert task["state"] == "NEEDS_SPEC"
    assert task["previous_shell_annotation"]["spec_hash"] == spec_hash
    assert "tracker" in task["previous_shell_annotation"]["changed_components"]


def test_project_lock_no_duplicate_execution(prepared):
    with ProjectLock(prepared / ".tfl"):
        with pytest.raises(HarnessError) as e:
            dispatch(str(prepared), "preprocess", {})
        assert e.value.code == "PROJECT_BUSY"


def test_blank_pdf_is_not_success(approved, tmp_path):
    root, _ = approved
    out = tmp_path / "outputs"
    out.mkdir()
    writer = PdfWriter()
    writer.add_blank_page(width=792, height=612)
    with (out / "output.pdf").open("wb") as f:
        writer.write(f)
    pyreadstat.write_xport(pd.DataFrame({"N": [4.]}), out / "output.xpt", file_format_version=5)
    task = dispatch(str(root), "get-task", {"tfl_id": "01_14_1_1"})
    result = check_outputs(tmp_path, task["task"], task["spec"])
    assert result["status"] == "fail"
    assert any(i["check"] == "PDF_UNREADABLE" for i in result["issues"])


def test_sandbox_only_mounts_attempt_outputs(approved, tmp_path):
    root, _ = approved
    command, _ = sandbox_command(Project(root), tmp_path, {"id": "sha256:exact"}, root / "data", root / "demo-shell_annotation.json")
    assert "--network" in command and "none" in command
    assert "--read-only" in command and "--vanilla" in command
    assert command[-4] == "sha256:exact"
    mounts = [command[i + 1] for i, arg in enumerate(command) if arg == "--volume"]
    assert any(str(tmp_path / "outputs") in m and m.endswith(":rw") for m in mounts)
    assert all(str(root / "output") not in m for m in mounts)


def test_path_overlap_cannot_clobber_inputs(tmp_path):
    with pytest.raises(HarnessError) as e:
        initialize(str(tmp_path), paths={"pdf": "data/pdf"})
    assert e.value.code == "OVERLAPPING_PATHS"


def test_import_never_overwrites_materials(study, tmp_path):
    source = tmp_path / "tracker.csv"
    source.write_text("different")
    with pytest.raises(HarnessError) as e:
        dispatch(str(study), "import", {"kind": "tracker", "source_paths": [str(source)]})
    assert e.value.code == "INPUT_READ_ONLY"


def test_cli_json_protocol_is_host_neutral(study):
    p = subprocess.run([str(HARNESS_ROOT / ".venv/bin/python"), "-m", "harness.cli", "rpc"],
                       cwd=HARNESS_ROOT, input=json.dumps({"project_root": str(study), "operation": "status"}),
                       capture_output=True, text=True)
    assert p.returncode == 0
    assert json.loads(p.stdout)["result"]["conversation_owner"] == "agent_host"


def test_cancellation_persists_attempt_and_allows_later_repair(approved, monkeypatch):
    root, spec_hash = approved
    monkeypatch.setattr("harness.runner.image_info", lambda _: {"id": "sha256:test-image"})
    def cancel(*args):
        raise KeyboardInterrupt
    monkeypatch.setattr("harness.runner.execute_r", cancel)
    with pytest.raises(KeyboardInterrupt):
        submit(root, spec_hash, code="print(1)")
    attempts = dispatch(str(root), "attempts", {"tfl_id": "01_14_1_1"})["attempts"]
    assert attempts[-1]["state"] == "CANCELLED"
    calls = fake_runner(monkeypatch)
    assert submit(root, spec_hash, code="print(2)")["status"] == "AUTO_VALIDATED"
    assert len(calls) == 1


def test_crash_recovery_does_not_replay_agent_or_r(approved):
    from harness.store import Store
    root, spec_hash = approved
    directory = root / ".tfl/attempts/01_14_1_1/interrupted-fixture"
    directory.mkdir(parents=True)
    store = Store(root / ".tfl")
    store.begin_attempt("interrupted-fixture", "01_14_1_1", "fp", "hash", directory,
                        {"spec_hash": spec_hash, "status": "RUNNING"})
    store.close()
    package = dispatch(str(root), "get-task", {"tfl_id": "01_14_1_1"})
    assert package["state"] == "AUTO_CHECK_FAILED"
    attempts = dispatch(str(root), "attempts", {"tfl_id": "01_14_1_1"})["attempts"]
    assert attempts[-1]["state"] == "INTERRUPTED"
    assert read_json(directory / "report.json")["status"] == "INTERRUPTED"


def test_removed_task_cannot_be_reused_after_tracker_change(approved):
    from docx import Document
    root, _ = approved
    # Re-number the only table; the prior ID must become unusable.
    doc = Document(root / "shell/shell.docx")
    doc.paragraphs[0].text = "Table 14.1.2 Demographics - Age"
    doc.save(root / "shell/shell.docx")
    p = root / "tracker/tracker.csv"
    p.write_text(p.read_text().replace("14.1.1", "14.1.2"))
    dispatch(str(root), "preprocess", {})
    with pytest.raises(HarnessError) as e:
        dispatch(str(root), "get-task", {"tfl_id": "01_14_1_1"})
    assert e.value.code == "STALE_TASK"


def test_xlsx_tracker_is_parsed(study):
    from openpyxl import Workbook
    book = Workbook()
    book.active.append(["Table Number", "Table Title", "Source", "category"])
    book.active.append(["14.1.1", "Demographics - Age", "ADSL", "demography"])
    book.save(study / "tracker/tracker.xlsx")
    (study / "tracker/tracker.csv").unlink()
    result = dispatch(str(study), "preprocess", {})
    assert result["tasks"][0]["id"] == "01_14_1_1"


def test_failed_revision_preserves_the_current_accepted_r(approved, monkeypatch):
    root, spec_hash = approved
    fake_runner(monkeypatch)
    passed = submit(root, spec_hash, code="print(1)")
    failed = submit(root, spec_hash, code='system("invalid")')
    assert failed["validated_attempt"] == passed["attempt_id"]
    status = dispatch(str(root), "status", {})["tasks"][0]["languages"]["r"]
    assert status == {"latest_attempt": failed["attempt_id"], "latest_status": "AUTO_CHECK_FAILED", "remaining_attempts": 3,
                      "validated_attempt": passed["attempt_id"], "landscape_checked": True, "statistical_acceptance": "not_configured",
                      "files_present": True, "approved_rule_checks": {"status": "not_configured"}}
    bundle = dispatch(str(root), "merge", {})
    assert bundle["entries"][0]["attempt_id"] == passed["attempt_id"]
    assert bundle["entries"][0]["latest_attempt"] == failed["attempt_id"]
    check = dispatch(str(root), "revalidate", {"tfl_id": "01_14_1_1", "language": "r"})
    assert check["status"] == "AUTO_VALIDATED"
    assert check["source_run_id"] == passed["attempt_id"]
    assert check["remaining_attempts"] == failed["remaining_attempts"]


def test_xlsm_selected_sheet_and_legacy_columns(study):
    from openpyxl import Workbook

    book = Workbook()
    book.active.title = "Cover"
    book.active.append(["Study information"])
    sheet = book.create_sheet("TFL")
    sheet.append(["table_number", "Table Title", "Source data", "category", "Code"])
    sheet.append(["14.1.1", "Demographics - Age", "ADSL", "demography", 7])
    sheet["E2"].number_format = "000"
    book.save(study / "tracker/tracker.xlsm")
    (study / "tracker/tracker.csv").unlink()
    result = dispatch(str(study), "preprocess", {})
    task = dispatch(str(study), "get-task", {"tfl_id": result["tasks"][0]["id"]})
    assert task["task"]["tracker"]["original"]["Code"] == "007"
    assert task["task"]["schemas"]["ADSL"]["sas_member"] == "ADSL"
    dispatch(str(study), "init", {"tracker_sheet": "TFL"})
    assert dispatch(str(study), "status", {})["input_status"]["code"] == "INPUT_CHANGED"


def test_preprocessing_unchanged_snapshot_preserves_spec(approved):
    root, spec_hash = approved
    package = dispatch(str(root), "get-task", {"tfl_id": "01_14_1_1"})
    assert dispatch(str(root), "preprocess", {})["snapshot"] == package["snapshot"]
    after = dispatch(str(root), "get-task", {"tfl_id": "01_14_1_1"})
    assert after["spec_hash"] == spec_hash and after["state"] == "SPEC_APPROVED"


def test_interrupted_publication_restores_previous_output(approved, monkeypatch):
    from harness.publication import publish
    from harness.store import Store

    root, spec_hash = approved
    fake_runner(monkeypatch)
    passed = submit(root, spec_hash, code="print(1)")
    tfl_id = passed["tfl_id"]
    directory = root / ".tfl/attempts" / tfl_id / "interrupted-promotion"
    directory.mkdir()
    program = directory / "program.R"
    program.write_text("print(2)")
    store = Store(root / ".tfl")
    try:
        store.begin_attempt(directory.name, tfl_id, "fp", "hash", directory, {
            "attempt_id": directory.name, "snapshot": passed["snapshot"], "spec_hash": spec_hash, "status": "RUNNING"})
        publish(Project(root), tfl_id, "r", directory, {"r": program})
    finally:
        store.close()
    dispatch(str(root), "get-task", {"tfl_id": tfl_id})
    assert Path(passed["artifacts"]["r"]["path"]).read_text() == demo_program("print(1)")
    assert dispatch(str(root), "merge", {})["entries"][0]["attempt_id"] == passed["attempt_id"]


def test_r_display_must_match_pdf(prepared, tmp_path):
    from harness.runner import check_display_rows
    from pypdf import PdfReader
    pdf = tmp_path / "fixture.pdf"
    make_pdf(pdf)
    shell = dispatch(str(prepared), "get-task", {"tfl_id": "01_14_1_1"})["task"]["shell"]
    with pytest.raises(ValueError, match="列数"):
        check_display_rows(PdfReader(pdf), {"OTHER": ["unrelated"]}, shell)
    with pytest.raises(ValueError, match="第 2 行"):
        check_display_rows(PdfReader(pdf), {
            "ROW": ["n", "Mean (SD)", "Median", "Min, Max"],
            "A": [4, 100, 5, 5], "B": [4, 6, 6, 6],
        }, shell)


def test_tracker_and_method_apply_with_qc():
    from harness.reused.sas_reports import report_set
    from harness.reused.statistical_acceptance import StatisticalAcceptance
    primary = {"title": "Change - OC", "analysis_method": "OC", "columns": [{"name": "ROW", "label": ""}]}
    tracker = {"Programming Note": "Produce separate Observed Case and LOCF reports"}
    qc = StatisticalAcceptance(schema_version=1, reference="fixture", reports={"primary": {}})
    with pytest.raises(ValueError, match="Tracker"):
        report_set(primary, [], tracker, qc)
    with pytest.raises(ValueError, match="冲突"):
        report_set({**primary, "title": "Change - LOCF"}, [], {})
    section = {"id": "locf", "xpt": "locf.xpt", "title": "Change - LOCF", "analysis_method": "LOCF"}
    assert len(report_set(primary, [section], tracker)) == 2
    tracker["Programming Note"] += "; PARAMCD = TOTAL; PARAMCD = ITEM007–ITEM008"
    with pytest.raises(ValueError, match="ITEM008"):
        report_set({**primary, "parameter": "TOTAL"}, [section], tracker)


def test_spec_switch_recovers_after_partial_removal(approved, monkeypatch):
    from harness.publication import begin_file_change
    root, spec_hash = approved
    fake_runner(monkeypatch)
    passed = submit(root, spec_hash, code="print(1)")
    paths = [Path(item["path"]) for item in passed["artifacts"].values()]
    originals = [p.read_bytes() for p in paths]
    begin_file_change(Project(root), paths, task_id=passed["tfl_id"], spec_hash="new-hash")
    paths[0].unlink()
    task = dispatch(str(root), "get-task", {"tfl_id": passed["tfl_id"]})
    assert task["spec_hash"] == spec_hash
    assert [p.read_bytes() for p in paths] == originals


def test_merge_restores_old_pair_on_manifest_failure(approved, monkeypatch):
    from harness import service
    root, spec_hash = approved
    fake_runner(monkeypatch)
    submit(root, spec_hash, code="print(1)")
    old = dispatch(str(root), "merge", {})
    pdf = Path(old["path"])
    manifest = pdf.with_suffix(".manifest.json")
    old_pdf, old_manifest = pdf.read_bytes(), manifest.read_bytes()
    def fail_write(path, value):
        assert path == manifest
        pdf.write_bytes(b"partial replacement")
        raise OSError("fixture disk error")
    monkeypatch.setattr(service, "atomic_json", fail_write)
    with pytest.raises(OSError, match="fixture disk error"):
        dispatch(str(root), "merge", {})
    assert (pdf.read_bytes(), manifest.read_bytes()) == (old_pdf, old_manifest)


def test_publication_orientation_and_study_header(tmp_path, prepared):
    from harness.reused.sas_reports import ReportSpec
    from harness.reused.report_pdf import render_tfl_pdf
    from pypdf import PdfReader
    spec = read_json(prepared / "demo-shell_annotation.json")
    spec["display"]["orientation"] = "portrait"
    with pytest.raises(HarnessError) as error:
        dispatch(str(prepared), "save-spec", {"tfl_id": "01_14_1_1", "spec": spec})
    assert error.value.code == "SPEC_INVALID"

    columns = [{"name": "ROW", "label": "Statistic"}]
    with pytest.raises(ValueError, match="landscape"):
        ReportSpec(title="Study OC", orientation="portrait", columns=columns)
    report_spec = ReportSpec(title="Study OC", analysis_method="OC", columns=columns)
    path = tmp_path / "study.pdf"
    render_tfl_pdf({"ROW": ["Count"]}, report_spec, ["Statistic"], path,
                   shell={"page_orientation": "portrait"}, study_id="My Study")
    page = PdfReader(path).pages[0]
    assert page.mediabox.width > page.mediabox.height
    assert "My Study" in page.extract_text()
    assert "WeChat" not in page.extract_text()


def test_r_and_merge_reject_later_non_landscape_pages(approved, monkeypatch):
    from harness.publication import unchanged
    from harness.reused.pdf_checks import non_landscape_pages
    from pypdf import PdfReader

    root, spec_hash = approved
    fake_runner(monkeypatch)
    passed = submit(root, spec_hash, code="print(1)")
    pdf = Path(passed["artifacts"]["pdf"]["path"])
    writer = PdfWriter(clone_from=str(pdf))
    writer.add_blank_page(width=612, height=792)
    writer.write(str(pdf))
    assert non_landscape_pages(PdfReader(pdf).pages) == [2]
    workdir = Path(passed["attempt_directory"])
    (workdir / "outputs/output.pdf").write_bytes(pdf.read_bytes())
    task = dispatch(str(root), "get-task", {"tfl_id": "01_14_1_1"})
    checked = check_outputs(workdir, task["task"], task["spec"])
    assert any(item["check"] == "orientation_mismatch" and item["examples"] == [{"page": 2}]
               for item in checked["issues"])

    # Simulate a legacy accepted PDF with a valid hash.
    monkeypatch.setattr("harness.service.unchanged", lambda artifact:
                        artifact["path"] == str(pdf) or unchanged(artifact))
    with pytest.raises(HarnessError) as error:
        dispatch(str(root), "merge", {})
    assert error.value.code == "BUNDLE_ORIENTATION"


def test_pdf_text_bounds_respect_crop_and_transforms():
    from io import BytesIO

    from pypdf import PdfReader
    from reportlab.pdfgen import canvas
    from harness.reused.pdf_checks import text_outside_page

    dest = BytesIO()
    pdf = canvas.Canvas(dest, pagesize=(792, 612))
    pdf.saveState()
    pdf.translate(120, 160)
    pdf.rotate(90)
    pdf.drawString(-15, 10, "Visible after placement")
    pdf.restoreState()
    pdf.beginForm("stamp", lowerx=-25, lowery=0, upperx=200, uppery=35)
    pdf.drawString(-20, 12, "Visible form")
    pdf.endForm()
    pdf.saveState()
    pdf.translate(200, 400)
    pdf.doForm("stamp")
    pdf.restoreState()
    pdf.showPage()
    pdf.drawString(20, 510, "Inside MediaBox but outside CropBox")
    pdf.save()
    pages = PdfReader(dest).pages
    for page in pages:
        page.cropbox.lower_left = (40, 40)
        page.cropbox.upper_right = (752, 572)
        page.rotate(90)
    assert text_outside_page(pages) == [{"page": 2, "text_runs": 1}]


def test_r_and_merge_reject_text_outside_visible_page(approved, monkeypatch):
    from io import BytesIO

    from pypdf import PdfReader
    from reportlab.pdfgen import canvas
    from harness.publication import unchanged

    root, spec_hash = approved
    fake_runner(monkeypatch)
    passed = submit(root, spec_hash, code="print(1)")
    pdf = Path(passed["artifacts"]["pdf"]["path"])
    overflow = BytesIO()
    page = canvas.Canvas(overflow, pagesize=(792, 612))
    page.drawString(50, 40, "Only the top of the continued table is visible")
    page.drawString(50, -50, "The remainder is searchable but clipped")
    page.save()
    extra = PdfReader(overflow).pages[0]
    assert "searchable but clipped" in extra.extract_text()
    writer = PdfWriter(clone_from=str(pdf))
    writer.add_page(extra)
    writer.write(pdf)
    workdir = Path(passed["attempt_directory"])
    (workdir / "outputs/output.pdf").write_bytes(pdf.read_bytes())
    task = dispatch(str(root), "get-task", {"tfl_id": "01_14_1_1"})
    checked = check_outputs(workdir, task["task"], task["spec"])
    assert checked["status"] == "fail"
    assert [(i["check"], i["examples"]) for i in checked["issues"] if i["severity"] == "error"] == [
        ("text_outside_page", [{"page": 2, "text_runs": 1}])
    ]

    # Reproduce an old accepted report whose PDF matches its stored hash.
    monkeypatch.setattr("harness.service.unchanged", lambda artifact:
                        artifact["path"] == str(pdf) or unchanged(artifact))
    with pytest.raises(HarnessError) as error:
        dispatch(str(root), "merge", {})
    assert error.value.code == "BUNDLE_PDF_TEXT_OUTSIDE_PAGE"
    assert error.value.details["pages"] == [2]


def test_r_and_merge_reject_a_repeated_heading_in_bounds(approved, monkeypatch):
    from io import BytesIO

    from pypdf import PdfReader
    from reportlab.pdfgen import canvas
    from harness.publication import unchanged
    from harness.reused.pdf_checks import text_outside_page

    root, spec_hash = approved
    fake_runner(monkeypatch)
    passed = submit(root, spec_hash, code="print(1)")
    published = Path(passed["artifacts"]["pdf"]["path"])
    repeated = BytesIO()
    fixture = canvas.Canvas(repeated, pagesize=(792, 612))
    for y in (550, 210):
        fixture.drawString(50, y, "Table 14.1.1")
        fixture.drawString(50, y - 15, "Demographics - Age")
    fixture.save()
    writer = PdfWriter(clone_from=str(published))
    writer.add_page(PdfReader(repeated).pages[0])
    writer.write(published)
    reader = PdfReader(published)
    assert text_outside_page(reader.pages) == []
    workdir = Path(passed["attempt_directory"])
    (workdir / "outputs/output.pdf").write_bytes(published.read_bytes())
    task = dispatch(str(root), "get-task", {"tfl_id": "01_14_1_1"})
    checked = check_outputs(workdir, task["task"], task["spec"])
    assert checked["status"] == "fail"
    assert [(i["check"], i["examples"]) for i in checked["issues"] if i["severity"] == "error"] == [
        ("repeated_table_heading", [{"page": 2, "occurrences": 2}])
    ]

    monkeypatch.setattr("harness.service.unchanged", lambda artifact:
                        artifact["path"] == str(published) or unchanged(artifact))
    with pytest.raises(HarnessError) as error:
        dispatch(str(root), "merge", {})
    assert error.value.code == "BUNDLE_REPEATED_TABLE_HEADING"
    assert error.value.details["pages"] == [2]


def test_r_pagination_allows_distinct_sections_and_identical_headings_on_separate_pages():
    from harness.reused.pdf_checks import repeated_table_headings
    from harness.reused.r_static import run_static_r_checks

    oc = "Table 14.1.1\n\nDemographics, Observed Cases"
    locf = "Table 14.1.1\nDemographics, LOCF"
    assert repeated_table_headings([oc, oc, f"{oc}\n{locf}"], "14.1.1") == []
    assert repeated_table_headings([f"{oc}\nOther\nOther\n{oc}"], "14.1.1") == [
        {"page": 1, "occurrences": 2}
    ]
    risky = "rpt <- reporter::add_content(rpt, page(x), page_break = idx > 1L)"
    corrected = risky.replace("idx > 1L", "idx < length(starts)")
    advice = lambda code: [i for i in run_static_r_checks(code)["issues"] if "page_break" in i["message"]]
    assert [i["severity"] for i in advice(risky)] == ["warning"]
    assert not advice(corrected)


def test_legacy_sas_revalidation_updates_only_layout(tmp_path, monkeypatch):
    from harness import service
    from harness.common import digest, file_hash

    program = "data work.example; run;"
    (tmp_path / "program.sas").write_text(program)
    original = {"report_spec": {"title": "Example", "orientation": "portrait"},
                "additional_reports": [{"id": "inherited", "title": "Additional"},
                                       {"id": "explicit", "report_spec": {"orientation": "portrait"}}]}
    saved_config = tmp_path / "report-config.json"
    saved_config.write_text(json.dumps(original))
    report = {"attempt_id": "a_legacy", "attempt_directory": str(tmp_path),
              "code_hash": digest(program), "report_config_sha256": file_hash(saved_config)}
    monkeypatch.setattr(service, "active_task", lambda *_: {"spec_hash": "approved-hash"})
    monkeypatch.setattr(service, "accepted", lambda _: report)
    monkeypatch.setattr(service, "attempts_for", lambda *args: [])
    monkeypatch.setattr(service, "submit", lambda project, store, task_id, spec_hash, **kwargs:
                        {"spec_hash": spec_hash, **kwargs})

    class Store:
        def attempts(self, task_id):
            return []

    result = service.revalidate(None, Store(), "table", "sas", {})
    assert result["spec_hash"] == "approved-hash" and result["source_run_id"] == "a_legacy"
    assert result["code"] == program
    assert result["report_spec"]["orientation"] == "landscape"
    assert result["additional_reports"][1]["report_spec"]["orientation"] == "landscape"
    assert read_json(saved_config) == original


def test_dynamic_report_rows_and_subject_count_limit(tmp_path):
    from harness.reused.sas_reports import ReportSpec, render_report

    xpt = tmp_path / "final.xpt"
    pdf = tmp_path / "final.pdf"
    rows = ["Day 1", "n", "Mean (SD)", "Median", "Min, Max", "Da"]
    values = ["", "15", "4.0 (1.0)", "4.0", "1, 8", ""]
    pyreadstat.write_xport(pd.DataFrame({"ROW": rows, "DATA": values, "N1": [10] * 6}), xpt, file_format_version=5)
    spec = ReportSpec(title="Example", columns=[{"name": "ROW", "label": "Statistic"},
                     {"name": "DATA", "label": "Active (N={N})", "header_n": {"column": "N1"}}])
    shell = {"table": {"row_label_columns": 1}}
    with pytest.raises(ValueError, match="Day 7"):
        render_report(xpt, spec, pdf, shell=shell, display={"required_row_labels": ["Day 1", "Day 7"]})
    with pytest.raises(ValueError, match="超过该列组人数 N=10"):
        render_report(xpt, spec, pdf, shell=shell, display={"check_subject_counts": True})
    assert render_report(xpt, spec, pdf, shell=shell)["rows"] == 6


def test_analysis_catalog_keeps_method_and_flag_by_parameter():
    from harness.materials import analysis_catalog

    catalog = analysis_catalog({"PARAMCD": ["A", "B", "B"], "AVISITN": [2, 2, 4],
                                "DTYPE": ["", "", "LOCF"], "CRIT1FL": ["", "Y", ""]})
    assert {"PARAMCD": "B", "AVISITN": 4, "DTYPE": "LOCF"} in catalog["parameter_visit_imputation"]["values"]
    assert {"PARAMCD": "A", "CRIT1FL": ""} in catalog["parameter_criteria_flags"]["values"]
    assert not any(v["PARAMCD"] == "A" and v["DTYPE"] == "LOCF" for v in catalog["parameter_visit_imputation"]["values"])


def test_startup_counts_only_present_outputs(approved, monkeypatch):
    root, annotation_hash = approved
    fake_runner(monkeypatch)
    passed = submit(root, annotation_hash, code="print(1)")
    def r_status():
        return dispatch(str(root), "status", {"startup": True})["tasks"][0]["languages"]["r"]
    assert r_status()["files_present"]
    Path(passed["artifacts"]["pdf"]["path"]).unlink()
    assert r_status()["files_present"] is False


def test_relationship_checks_only_require_additivity_when_enabled():
    from harness.reused.statistical_checks import check_statistical_relationships

    columns = ["ROW", "CONTROL", "ACTIVE", "TOTAL"]
    shell = {"table": {"row_label_columns": 1, "columns": [
        {"header": label} for label in ("Statistic", "Control", "Active", "Overall")
    ]}}
    data = {"ROW": ["n", "Median (95% CI)", "Event"],
            "CONTROL": [10, "7.3 (6.3, 10.0)", "1/6 (16.7)"],
            "ACTIVE": [12.0, "", ""], "TOTAL": [22, "", "1 (4.5)"]}
    display = {"check_subject_counts": True}
    assert check_statistical_relationships(data, columns, shell, display) == 3
    data["TOTAL"][0] = 0
    assert check_statistical_relationships(data, columns, shell, {}) == 2
    with pytest.raises(ValueError, match="Overall 人数 0"):
        check_statistical_relationships(data, columns, shell, display)
    data["TOTAL"][0] = 22
    data["ROW"][0] = "Any event"
    data["TOTAL"][0] = "5 (22.7)"
    with pytest.raises(ValueError, match="Overall 人数 5"):
        check_statistical_relationships(data, columns, shell, {"check_group_totals": True})
    data["CONTROL"][1] = "7.3 (10.0, 6.3)"
    with pytest.raises(ValueError, match="置信区间下限大于上限"):
        check_statistical_relationships(data, columns, shell, {})
    data["CONTROL"][1] = "7.3 (6.3, 10.0)"
    data["CONTROL"][2] = "1/6 (17.7)"
    with pytest.raises(ValueError, match="百分比不能"):
        check_statistical_relationships(data, columns, shell, {})


def test_r_independent_acceptance_accepts_matching_cells_and_blocks_stale_bundle(approved, monkeypatch):
    from harness.sas_workflow import acceptance_path

    root, spec_hash = approved
    fake_runner(monkeypatch)
    task_id = "01_14_1_1"
    assert submit(root, spec_hash, code="print(1)")["status"] == "AUTO_VALIDATED"
    manifest = acceptance_path(Project(root), task_id, language="r")
    manifest.parent.mkdir(parents=True)
    qc = {"schema_version": 1, "reference": "Independent fixture",
          "reports": {"primary": {"rows": [{"where": {"ROW": "n"}, "cells": {"GROUP1": "4"}}]}}}
    manifest.write_text(json.dumps(qc))
    with pytest.raises(HarnessError) as error:
        dispatch(str(root), "merge", {})
    assert error.value.code == "BUNDLE_QC_CHANGED"
    verified = dispatch(str(root), "revalidate", {"tfl_id": task_id, "language": "r"})
    assert verified["status"] == "AUTO_VALIDATED"
    assert verified["output_check"]["statistical_acceptance"]["cells"] == 1
    assert dispatch(str(root), "merge", {})["entries"][0]["attempt_id"] == verified["attempt_id"]

    qc["reports"]["primary"]["rows"][0]["cells"]["GROUP1"] = "5"
    manifest.write_text(json.dumps(qc))
    failed = dispatch(str(root), "revalidate", {"tfl_id": task_id, "language": "r"})
    assert failed["failure_stage"] == "outputs"
    assert "数据格不符" in failed["output_check"]["issues"][-1]["message"]
    assert Path(verified["artifacts"]["pdf"]["path"]).is_file()


@pytest.mark.parametrize("report_spec_mode", [False, True])
def test_r_submission_gets_observed_catalog_from_the_task(approved, monkeypatch, report_spec_mode):
    root, spec_hash = approved
    monkeypatch.setattr("harness.runner.image_info", lambda *_: pytest.fail("Static errors must block execution"))
    options = {}
    if report_spec_mode:
        options["report_spec"] = demo_r_report()
    result = submit(root, spec_hash, code='data <- subset(tfl_read_adam("ADSL"), SAFFL == "Yes")', **options)
    assert result["failure_stage"] == "static"
    issue, = [i for i in result["static"]["issues"] if i.get("category") == "observed_catalog"]
    assert "'Yes'" in issue["message"] and "'Y'" in issue["message"]


def demo_r_report():
    return {
        "title": "Table 14.1.1 Demographics - Age",
        "columns": [
            {"name": "ROW", "label": "Statistic"},
            {"name": "G1", "label": "Placebo (N={N})", "header_n": {"column": "N1"}},
            {"name": "G2", "label": "Active (N={N})", "header_n": {"column": "N2"}},
        ],
    }


def test_r_additional_reports_publish_one_pdf_and_one_xpt(approved, monkeypatch):
    from pypdf import PdfReader

    root, spec_hash = approved
    monkeypatch.setattr("harness.runner.image_info", lambda _: {"id": "sha256:test-image"})

    def run_sections(project, directory, environment, data_dir, spec_path):
        output = directory / "outputs"
        output.mkdir()
        for name, n in (("output.xpt", 4), ("orthostasis.xpt", 3), ("dili.xpt", 2)):
            data = pd.DataFrame({"ROW": ["n", "Mean (SD)", "Median", "Min, Max"],
                                 "G1": [str(n), "4.0 (1.0)", "4.0", "2, 5"],
                                 "G2": [str(n), "5.0 (2.0)", "5.0", "3, 6"],
                                 "N1": [4] * 4, "N2": [4] * 4})
            pyreadstat.write_xport(data, output / name, file_format_version=5)
        return {"status": "passed", "returncode": 0, "warning_count": 0, "errors": []}

    monkeypatch.setattr("harness.runner.execute_r", run_sections)
    additional = [
        {"id": "orthostasis", "xpt": "orthostasis.xpt", "title": "Demographics - Age Category: Orthostasis"},
        {"id": "dili", "xpt": "dili.xpt", "title": "Demographics - Age Category: Drug-Induced Liver Injury"},
    ]
    failed = submit(root, spec_hash, code="tfl_export_xpt(df)", additional_reports=additional)
    assert failed["failure_stage"] == "static"
    assert any(i.get("check") == "r_report_spec" for i in failed["static"]["issues"])

    result = submit(root, spec_hash, code="tfl_export_xpt(df)", report_spec=demo_r_report(), additional_reports=additional)
    assert result["status"] == "AUTO_VALIDATED", result.get("output_check")
    data, _ = pyreadstat.read_xport(result["artifacts"]["xpt"]["path"], output_format="dict")
    assert data["RPTID"] == ["primary"] * 4 + ["orthostasis"] * 4 + ["dili"] * 4
    pdf = PdfReader(result["artifacts"]["pdf"]["path"])
    assert len(pdf.pages) == 3
    assert "Category: Orthostasis" in pdf.pages[1].extract_text()
    assert "Category: Drug-Induced Liver Injury" in pdf.pages[2].extract_text()
    assert [item.title for item in pdf.outline] == ["primary", "orthostasis", "dili"]


def test_reapproval_preserves_charges_and_finalization_obeys_stop(approved):
    root, original = approved
    spec = read_json(root / "demo-shell_annotation.json")
    tid = spec["tfl_id"]
    for i in range(3):
        submit(root, original, code=f'system("invalid") # {i}')
    spec["analysis"]["missing_rule"] = "Report NE when missing"
    revised = dispatch(str(root), "save-spec", {"tfl_id": tid, "spec": spec})["spec_hash"]
    assert revised != original
    dispatch(str(root), "approve-spec", {"tfl_id": tid, "spec_hash": revised})
    state = dispatch(str(root), "status", {})
    assert state["budget_used"] == {"r": 3, "sas": 0}
    task = state["tasks"][0]
    assert task["budget"]["r"] == {"limit": 5, "charged": 3, "current_version": 0}
    assert task["languages"]["r"]["remaining_attempts"] == 2
    assert task["languages"]["r"]["latest_attempt"] is None
    for i in range(2):
        assert submit(root, revised, code=f'system("invalid") # {i}')["remaining_attempts"] == 1-i
    with pytest.raises(HarnessError) as e:
        submit(root, revised, code='system("sixth")')
    assert e.value.code == "ATTEMPT_BUDGET_EXHAUSTED"
    result = dispatch(str(root), "finalize", {})
    assert result["status"] == "INCOMPLETE"
    assert result["pending_by_reason"] == {"ATTEMPT_BUDGET_EXHAUSTED": 1, "NOT_ATTEMPTED": 1}
    assert result["pending"][0]["next_action"] == "stop_and_report"
    assert result["pending"][1]["next_action"] == "tfl_submit_sas"


def test_direct_r_respects_tracker_required_sections(study):
    tracker = study / "tracker/tracker.csv"
    tracker.write_text(tracker.read_text().replace("category\n", "category,Programming_Note\n")
                       .replace("demography\n", "demography,separate Observed Case and LOCF\n"))
    dispatch(str(study), "preprocess", {})
    spec = read_json(study / "demo-shell_annotation.json")
    version = dispatch(str(study), "save-spec", {"tfl_id": spec["tfl_id"], "spec": spec})
    dispatch(str(study), "approve-spec", {"tfl_id": spec["tfl_id"], "spec_hash": version["spec_hash"]})
    result = submit(study, version["spec_hash"], code="print(1)", preflight_only=True)
    assert any(i.get("check") == "r_report_spec" for i in result["static"]["issues"])
