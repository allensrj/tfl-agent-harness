"""All inputs are generated locally. No patient records are used."""
from contextlib import closing
from pathlib import Path
import sys

import pandas as pd
import pyreadstat
import pytest

from harness.common import HarnessError, read_json
from harness.host_guard import evaluate_tool_call
from harness.launcher import prepare_for_agent
from harness.project import Project
from harness.reused.character_filters import character_filter_issues
from harness.service import dispatch
from harness.snapshots import retention
from harness.store import Store
from scripts.create_demo import create_demo


def prepare(root):
    return dispatch(str(root), "preprocess", {})


def replace_data(root, *, age=34., sex="M", flag="Y", duplicate=False):
    frame = pd.DataFrame({
        "USUBJID": ["PRIVATE-SUBJECT-01", "PRIVATE-SUBJECT-01" if duplicate else "PRIVATE-SUBJECT-02"],
        "SAFFL": [flag, "Y"], "TRT01A": ["Placebo", "Active"], "AGE": [age, 53.], "SEX": [sex, "F"],
    })
    pyreadstat.write_xport(frame, root / "data/adsl.xpt", table_name="ADSL", file_format_version=5)


def test_input_report_and_controlled_codes(tmp_path):
    root = create_demo(tmp_path / "study")
    replace_data(root, flag="y", sex="Female", duplicate=True)
    xml = root / "define/define.xml"
    text = xml.read_text()
    for name in ("SEX", "SAFFL"):
        text = text.replace(f'Name="{name}" DataType="text" Length="40">',
                            f'Name="{name}" DataType="text" Length="40"><CodeListRef CodeListOID="CL.{name}"/>')
    xml.write_text(text.replace("</MetaDataVersion>", """
        <CodeList OID="CL.SEX" DataType="text"><CodeListItem CodedValue="F"><Decode>
        <TranslatedText>Female</TranslatedText></Decode></CodeListItem></CodeList>
        <CodeList OID="CL.SAFFL" DataType="text"><EnumeratedItem CodedValue="Y"/></CodeList>
        </MetaDataVersion>"""))
    result = prepare(root)
    html = Path(result["input_quality"]["html"]).read_text()
    assert "存在重复主键" in html and "PRIVATE-SUBJECT" not in html
    codes = result["input_quality"]["by_code"]
    assert {"DUPLICATE_KEY", "CODE_CASE_OR_SPACE", "DECODE_AS_CODE"} <= codes.keys()
    report = read_json(Path(result["input_quality"]["report"]))
    assert "PRIVATE-SUBJECT" not in str(report) and "Female" not in str(report)
    assert dispatch(str(root), "status", {})["input_quality"] == report["summary"]
    spec = read_json(root / "demo-shell_annotation.json")
    detail = dispatch(str(root), "get-task", {"tfl_id": spec["tfl_id"], "detail": "annotation"})
    assert detail["input_quality"]["ADSL"]["issues"] and "PRIVATE-SUBJECT" not in str(detail)
    spec["filter_variables"][0].update(variable="SEX", condition={"op": "eq", "variable": "SEX", "value": "Female"})
    with pytest.raises(HarnessError) as exc:
        dispatch(str(root), "save-spec", {"tfl_id": spec["tfl_id"], "spec": spec})
    assert "展示标签" in str(exc.value.details)
    field = {"name": "SEX", "controlled_codes": ["F"], "display_labels": ["Female"]}
    payload = {"schemas": {"ADSL": {"variables": [field]}}}
    for language, code in [("r", 'x$SEX == "Female"'), ("sas", 'if SEX = "Female" then flag=1;')]:
        assert character_filter_issues(code, payload, language)[0]["severity"] == "error"


def test_reuse_readonly_snapshot_and_retention(tmp_path):
    root = create_demo(tmp_path / "study")
    project = Project(root)
    tracker = root / "tracker/tracker.csv"
    snapshots = []
    for i in range(4):
        with tracker.open("a") as f:
            f.write("\n")
        result = prepare(root)
        snapshots.append(project.state / "snapshots" / result["snapshot"])
        if i:
            assert result["shared_input_bytes"] > 0
            assert (snapshots[i] / "data/adsl.xpt").samefile(snapshots[0] / "data/adsl.xpt")
    assert not (root / "data/adsl.xpt").samefile(snapshots[0] / "data/adsl.xpt")
    assert not ((snapshots[0] / "data/adsl.xpt").stat().st_mode & 0o222)
    preview = retention(project, keep=2)
    assert set(preview["remove"]) == {s.name for s in snapshots[:2]}
    assert all(s.exists() for s in snapshots)
    with pytest.raises(HarnessError, match="预览"):
        retention(project, keep=1, apply_token=preview["token"])
    assert not retention(project, keep=2, apply_token=preview["token"])["preview"]
    assert not snapshots[0].exists() and all(s.is_dir() for s in snapshots[2:])
    assert prepare(root)["snapshot"] == snapshots[-1].name


def test_changed_variables_and_approval_scope(tmp_path):
    root = create_demo(tmp_path / "study")
    replace_data(root)
    initial = prepare(root)
    spec = read_json(root / "demo-shell_annotation.json")
    task = spec["tfl_id"]
    payload = {"tfl_id": task, "spec": spec}
    cols = spec["analysis"]["input_variables"] = {"ADSL": ["USUBJID", "SAFFL", "TRT01A"]}
    with pytest.raises(HarnessError) as exc:
        dispatch(str(root), "save-spec", payload)
    assert "AGE" in str(exc.value.details)
    cols["ADSL"].append("AGE")
    saved = dispatch(str(root), "save-spec", payload)
    dispatch(str(root), "approve-spec", saved)
    replace_data(root, sex="F")
    next_version = prepare(root)
    assert next_version["changed_variables"] == {task: {"ADSL": ["SEX"]}}
    assert next_version["retained_approvals_requiring_rerun"] == [task]
    with closing(Store(Project(root).state)) as store:
        current = store.task(task)
        assert current["spec_hash"] == saved["spec_hash"] and current["state"] == "SPEC_APPROVED"
        assert current["latest_attempt"] is None
    assert initial["snapshot"] in retention(Project(root), keep=1)["retained"]
    replace_data(root, sex="F", age=80.)
    next_version = prepare(root)
    assert next_version["changed_variables"] == {task: {"ADSL": ["AGE"]}}
    assert next_version["retained_approvals_requiring_rerun"] == []
    with closing(Store(Project(root).state)) as store:
        assert store.task(task)["state"] == "NEEDS_SPEC"


def test_host_search_and_permissions(tmp_path):
    root = create_demo(tmp_path / "study")
    for tool, args in [("Grep", {"pattern": "foo"}), ("Glob", {"pattern": "**/*", "path": "."}),
                       ("Bash", {"command": "cat *.xpt"}), ("Bash", {"command": "python helper.py"})]:
        assert not evaluate_tool_call(root, tool, args).allowed
    assert evaluate_tool_call(root, "Grep", {"pattern": "foo", "path": "work/R"}).allowed
    info = prepare_for_agent("opencode", root)
    policy = read_json(Path(info["project_mcp_json"]))["permission"]
    assert policy["read"]["data/**"] == policy["read"][".tfl/**"] == policy["bash"]["*"] == "deny"
    assert "guard_command" in prepare_for_agent("generic", root)


@pytest.mark.skipif(sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").exists(), reason="macOS only")
def test_isolated_cli_can_call_mcp_but_cannot_access_state(tmp_path):
    from harness.isolated_host import run_isolated
    root = create_demo(tmp_path / "study")
    prepare(root)
    prepare_for_agent("generic", root, open_browser=False)
    probe = """
import json, os, subprocess
from pathlib import Path
for folder in ['data', '.tfl']:
    try:
        os.listdir(folder)
    except PermissionError:
        continue
    raise AssertionError('visible ' + folder)
Path('work/R/probe.R').write_text('# synthetic')
entry = json.loads(Path('.mcp.json').read_text())['mcpServers']['tfl-harness']
proc = subprocess.Popen([entry['command'], *entry['args']], env={**os.environ, **entry['env']},
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=entry['cwd'], text=True)
messages = [
    ('initialize', {'protocolVersion':'2025-03-26'}),
    ('tools/call', {'name':'tfl_status','arguments':{}}),
    ('tools/call', {'name':'tfl_project','arguments':{'action':'configure'}}),
]
lines = [json.dumps(dict(jsonrpc='2.0', id=i, method=m, params=p)) for i,(m,p) in enumerate(messages)]
out = proc.communicate('\\n'.join(lines)+'\\n', timeout=15)[0]
results = [json.loads(line)['result'] for line in out.splitlines()]
assert json.loads(results[1]['content'][0]['text'])['ok']
assert 'INPUTS_LOCKED' in str(results[2])
"""
    assert run_isolated(root, "generic", [sys.executable, "-c", probe], open_browser=False) == 0


def test_reverting_to_previous_inputs_never_reuses_old_result(tmp_path):
    from harness.service import attempts_for
    root = create_demo(tmp_path / "study")
    replace_data(root)
    prepare(root)
    spec = read_json(root / "demo-shell_annotation.json")
    task_id = spec["tfl_id"]
    spec["analysis"]["input_variables"] = {"ADSL": ["USUBJID", "SAFFL", "TRT01A", "AGE"]}
    saved = dispatch(str(root), "save-spec", {"tfl_id": task_id, "spec": spec})
    dispatch(str(root), "approve-spec", saved)
    with closing(Store(Project(root).state)) as store:
        first = store.task(task_id)
    prior = [{"started_at": first["approved_at"],
              "report": {"language": "r", "spec_hash": first["spec_hash"], "snapshot": first["snapshot"]}}]
    assert attempts_for(prior, first, "r")
    replace_data(root, sex="F")
    prepare(root)
    replace_data(root, sex="M")
    prepare(root)
    prepare(root)
    with closing(Store(Project(root).state)) as store:
        latest = store.task(task_id)
    assert latest["approved_at"] == first["approved_at"]
    prior[0]["report"]["snapshot"] = latest["snapshot"]
    assert attempts_for(prior, latest, "r") == []


def test_undeclared_dependencies_and_linked_drafts_fail_closed(tmp_path):
    root = create_demo(tmp_path / "study")
    replace_data(root)
    prepare(root)
    spec = read_json(root / "demo-shell_annotation.json")
    task_id = spec["tfl_id"]
    saved = dispatch(str(root), "save-spec", {"tfl_id": task_id, "spec": spec})
    dispatch(str(root), "approve-spec", saved)
    outside = root / "example.R"
    outside.write_text("# synthetic")
    linked = root / "work/R/linked.R"
    linked.symlink_to(outside)
    for path in (outside, linked):
        with pytest.raises(HarnessError) as exc:
            dispatch(str(root), "submit", {**saved, "program_path": str(path), "preflight_only": True})
        assert exc.value.code == "INVALID_PROGRAM_PATH"
    replace_data(root, sex="F")
    result = prepare(root)
    assert result["retained_approvals_requiring_rerun"] == []
    with closing(Store(Project(root).state)) as store:
        assert store.task(task_id)["state"] == "NEEDS_SPEC"


def test_quality_key_and_missing_variable_checks_are_aggregate_only():
    from harness.input_quality import inspect_dataset
    definition = {"variables": [
        {"name": "USUBJID", "key_sequence": "1"}, {"name": "AESEQ", "key_sequence": "2"},
        {"name": "FLAG", "codelist_values": ["Y", "N"]}, {"name": "ABSENT"},
    ]}
    data = {"USUBJID": ["SYNTHETIC-PRIVATE"] * 3, "AESEQ": [1, 1, None], "FLAG": ["Y", "N", "SECRET"]}
    schema = {"dataset": "ADAE", "row_count": 3,
              "variables": [{"name": name, "type": "string"} for name in data]}
    report = inspect_dataset(schema, definition, data, lambda v: v is None)
    assert {"DUPLICATE_KEY", "MISSING_KEY", "MISSING_VARIABLE", "UNDEFINED_CODE"} == {
        item["code"] for item in report["issues"]}
    assert "SECRET" not in str(report) and "PRIVATE" not in str(report)


def test_snapshot_copy_fallback_and_stale_plan(tmp_path, monkeypatch):
    from harness import snapshots
    root = create_demo(tmp_path / "study")
    project = Project(root)
    prepare(root)
    token = retention(project, keep=1)["token"]
    with (root / "tracker/tracker.csv").open("a") as f:
        f.write("\n")

    def unsupported(*args, **kwargs):
        raise OSError("No links on this volume")

    monkeypatch.setattr(snapshots.os, "link", unsupported)
    assert prepare(root)["shared_input_bytes"] == 0
    with pytest.raises(HarnessError, match="预览"):
        retention(project, keep=1, apply_token=token)
    assert len(retention(project, keep=1)["remove"]) == 1
