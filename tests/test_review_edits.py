import json
from contextlib import closing
from copy import deepcopy
from html.parser import HTMLParser
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlencode, urlsplit

import pytest
from docx import Document

from harness.common import file_hash, read_json
from harness.project import Project
from harness.review import handler_for, start_review_server
from harness.store import Store
from harness.service import dispatch
from scripts.create_demo import create_demo


class FormControls(HTMLParser):
    """Read the rendered form values, skipping inert row-addition templates."""

    def __init__(self):
        super().__init__()
        self.forms = {}
        self.current_form = None
        self.template_depth = 0
        self.textarea = None
        self.select = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "template":
            self.template_depth += 1
        if self.template_depth:
            return
        if tag == "form":
            self.current_form = attrs.get("id")
        owner = attrs.get("form", self.current_form)
        name = attrs.get("name")
        if tag == "option" and self.select is not None:
            values, key, is_selected = self.select
            if "selected" in attrs or not is_selected:
                values[key] = attrs.get("value", "")
            self.select = values, key, True
        if owner is None or not name or "disabled" in attrs:
            return
        values = self.forms.setdefault(owner, {})
        if tag == "input" and attrs.get("type") not in {"submit", "button"}:
            values[name] = attrs.get("value", "")
        elif tag == "textarea":
            values[name] = ""
            self.textarea = values, name
        elif tag == "select":
            self.select = values, name, False

    def handle_endtag(self, tag):
        if tag == "template":
            self.template_depth -= 1
            return
        if self.template_depth:
            return
        if tag == "form":
            self.current_form = None
        elif tag == "textarea" and self.textarea is not None:
            values, name = self.textarea
            # HTML discards the first newline after an opening textarea tag.
            values[name] = values[name].removeprefix("\n")
            self.textarea = None
        elif tag == "select":
            self.select = None

    def handle_data(self, data):
        if self.textarea is not None:
            values, name = self.textarea
            values[name] += data


def editable_fields(html):
    parser = FormControls()
    parser.feed(html)
    (fields,) = [fields for fields in parser.forms.values() if fields.get("edit_fields") == "1"]
    return fields


@pytest.fixture
def localhost_review(tmp_path):
    root = create_demo(tmp_path / "study")
    project = Project(root)
    original = read_json(root / "demo-shell_annotation.json")
    task_id = original["tfl_id"]
    dispatch(str(root), "preprocess", {})
    saved = dispatch(str(root), "save-spec", {"tfl_id": task_id, "spec": original})
    path = "/review/test-edit-token"

    with ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        server.RequestHandlerClass = handler_for(project, {task_id: saved["spec_hash"]}, path, origin)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def request(form=None, *, request_origin=origin):
            headers = {}
            if form is not None:
                headers = {"Content-Type": "application/x-www-form-urlencoded", "Origin": request_origin}
            with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as connection:
                connection.request(
                    "GET" if form is None else "POST", path,
                    body=None if form is None else urlencode(form), headers=headers,
                )
                response = connection.getresponse()
                return response.status, response.headers, response.read().decode("utf-8")

        try:
            yield root, original, saved, request
        finally:
            server.shutdown()
            thread.join()


def test_localhost_approval_archives_the_edited_annotation(localhost_review):
    root, original, saved, request = localhost_review
    task_id = original["tfl_id"]
    status, _, html = request()
    assert status == 200
    form = editable_fields(html)
    assert form["task_id"] == task_id
    prefilled = {
        "edit.table_summary": original["table_summary"],
        "edit.source_datasets.0.sas_member": "ADSL",
        "edit.column_variables.0.variable": "TRT01A",
        "edit.row_definitions.0.variables": "AGE",
        "edit.filter_variables.0.variable": "SAFFL",
        "edit.counting_method.denominator": original["counting_method"]["denominator"],
    }
    assert {key: form[key] for key in prefilled} == prefilled

    note = "同意修改分母说明。"
    summary = "人工修订：组别 & 年龄 < 18 不纳入"
    plain_condition = "仅纳入 SAFFL 为 Y 的记录"
    condition = {"op": "ge", "variable": "AGE", "value": 18}
    for field in ("row_label", "condition", "variables"):
        del form[f"edit.row_definitions.2.{field}"]
    form.update({
        "decision": "approve",
        "comment": note,
        "edit.table_summary": summary,
        "edit.source_datasets.0.role": "supplementary",
        "edit.column_variables.0.label": "治疗组（已复核）",
        "edit.row_definitions.0.condition": json.dumps(condition),
        "edit.row_definitions.0.variables": "AGE, SAFFL",
        "edit.row_definitions.5.row_label": "新增年龄统计",
        "edit.row_definitions.5.variables": "AGE",
        "edit.row_definitions.5.condition": json.dumps({"op": "not_missing", "variable": "AGE"}),
        "edit.filter_variables.0.condition": plain_condition,
        "edit.counting_method.denominator": "按实际治疗组计算安全人群分母",
    })
    assert request(form, request_origin="https://example.invalid")[0] == 403
    status, headers, _ = request(form)
    assert status == 303
    assert headers["Location"] == f"/review/test-edit-token#{task_id}"

    task = dispatch(str(root), "get-task", {"tfl_id": task_id})
    assert task["state"] == "SPEC_APPROVED"
    assert task["spec_hash"] != saved["spec_hash"]
    assert task["spec_approval_feedback"] == note
    assert read_json(Path(saved["spec_path"])) == original
    edited = task["spec"]
    assert edited["table_summary"] == summary
    assert edited["source_datasets"] == [{"file_name": "adsl.xpt", "sas_member": "ADSL", "role": "supplementary"}]
    assert edited["column_variables"][0]["label"] == form["edit.column_variables.0.label"]
    assert edited["row_definitions"][0]["variables"] == ["AGE", "SAFFL"]
    assert edited["row_definitions"][0]["condition"] == condition
    assert [row["row_label"] for row in edited["row_definitions"]] == ["n", "Mean (SD)", "Min, Max", "新增年龄统计"]
    assert edited["filter_variables"][0]["condition"] == {"op": "expr", "text": plain_condition}
    assert edited["counting_method"]["denominator"] == form["edit.counting_method.denominator"]
    assert edited["analysis"]["denominator"] == form["edit.counting_method.denominator"]

    status, _, approved_html = request()
    assert status == 200 and "标注已确认" in approved_html
    assert "人工修订：组别 &amp; 年龄 &lt; 18 不纳入" in approved_html
    assert note in approved_html
    assert "edit_fields" not in approved_html

    archive = task["shell_annotation_archive"]
    path = Path(archive["path"])
    assert path.parent == root / "output/shell_annotation"
    assert file_hash(path) == archive["sha256"]
    html = path.read_text()
    assert task["spec_hash"] in html and saved["spec_hash"] not in html
    assert "人工修订：组别 &amp; 年龄 &lt; 18 不纳入" in html and note in html
    assert "<form" not in html and "<script" not in html


def test_approval_without_edits_keeps_the_original_hash(localhost_review):
    root, original, saved, request = localhost_review
    form = editable_fields(request()[2])
    form["decision"] = "approve"

    assert request(form)[0] == 303
    task = dispatch(str(root), "get-task", {"tfl_id": original["tfl_id"]})
    assert task["state"] == "SPEC_APPROVED" and task["spec_hash"] == saved["spec_hash"]
    assert task["spec"] == original and task["shell_annotation_archive"] is not None


def test_invalid_edit_renders_submitted_values_and_cannot_be_approved(localhost_review):
    root, original, saved, request = localhost_review
    form = editable_fields(request()[2])
    form.update({
        "decision": "approve",
        "comment": "保留已填写的复核备注",
        "edit.table_summary": "",
        "edit.column_variables.0.label": "保留 <已编辑> 标签",
    })

    status, _, html = request(form)
    assert status == 422
    edited = editable_fields(html)
    assert edited["edit.table_summary"] == ""
    assert edited["edit.column_variables.0.label"] == form["edit.column_variables.0.label"]
    assert edited["comment"] == form["comment"]
    assert "保留 &lt;已编辑&gt; 标签" in html

    task = dispatch(str(root), "get-task", {"tfl_id": original["tfl_id"]})
    assert task["state"] == "SPEC_READY" and task["spec_hash"] == saved["spec_hash"]
    assert task["spec"] == original and task["shell_annotation_archive"] is None


def test_stale_page_cannot_apply_edits_to_a_replaced_annotation(localhost_review):
    root, original, saved, request = localhost_review
    task_id = original["tfl_id"]
    form = editable_fields(request()[2])
    form.update({"decision": "approve", "edit.table_summary": "过期页面修改"})
    newer = {**original, "table_summary": "在另一处已提交的新版本"}
    revision = dispatch(str(root), "save-spec", {"tfl_id": task_id, "spec": newer})
    assert revision["spec_hash"] != saved["spec_hash"]

    assert request(form)[0] == 409
    task = dispatch(str(root), "get-task", {"tfl_id": task_id})
    assert task["state"] == "SPEC_READY" and task["spec_hash"] == revision["spec_hash"]
    assert task["spec"] == newer and task["shell_annotation_archive"] is None


def test_returned_edits_require_a_note_and_save_to_current_draft(localhost_review):
    root, original, saved, request = localhost_review
    task_id = original["tfl_id"]
    summary = "修改后的表格简介"
    note = "请 Pi 再核对统计口径。"
    form = editable_fields(request()[2])
    form.update({"decision": "request_changes", "comment": "", "edit.table_summary": summary})

    status, _, html = request(form)
    assert status == 422
    assert editable_fields(html)["edit.table_summary"] == summary
    unchanged = dispatch(str(root), "get-task", {"tfl_id": task_id})
    assert unchanged["state"] == "SPEC_READY" and unchanged["spec_hash"] == saved["spec_hash"]

    form["comment"] = note
    status, _, _ = request(form)
    assert status == 303
    task = dispatch(str(root), "get-task", {"tfl_id": task_id})
    assert task["state"] == "SPEC_CHANGES_REQUESTED" and task["spec_hash"] != saved["spec_hash"]
    assert task["spec"]["table_summary"] == summary
    assert task["spec_review_feedback"] == note and task["shell_annotation_archive"] is None
    assert note in request()[2]


def test_second_browser_tab_cannot_reuse_the_replaced_version(localhost_review):
    root, original, _, request = localhost_review
    old_tab = editable_fields(request()[2])
    first_tab = editable_fields(request()[2])
    assert first_tab["edit_version"] == old_tab["edit_version"] and first_tab["edit_version"]
    first_tab.update({
        "decision": "request_changes", "comment": "需重看数据筛选。", "edit.table_summary": "已复核并退回。",
    })
    assert request(first_tab)[0] == 303

    old_tab.update({"decision": "approve", "edit.table_summary": "旧标签页批准了另一内容。"})
    assert request(old_tab)[0] == 409
    task = dispatch(str(root), "get-task", {"tfl_id": original["tfl_id"]})
    assert task["state"] == "SPEC_CHANGES_REQUESTED"
    assert task["spec"]["table_summary"] == first_tab["edit.table_summary"]
    assert task["spec_review_feedback"] == first_tab["comment"] and task["shell_annotation_archive"] is None


def two_pending_tables(tmp_path):
    root = create_demo(tmp_path / "study")
    shell = root / "shell/shell.docx"
    doc = Document(shell)
    for block in list(doc.iter_inner_content()):
        doc.element.body.sectPr.addprevious(deepcopy(block._element))
    doc.paragraphs[3].text = "Table 14.1.2 Demographics - Age by treatment"
    doc.save(shell)
    with (root / "tracker/tracker.csv").open("a") as tracker:
        tracker.write("14.1.2,Demographics - Age by treatment,ADSL,demography\n")
    dispatch(str(root), "preprocess", {})
    spec = read_json(root / "demo-shell_annotation.json")
    for task_id in (spec["tfl_id"], "02_14_1_2"):
        dispatch(str(root), "save-spec", {"tfl_id": task_id, "spec": {**spec, "tfl_id": task_id}})
    return Project(root)


@pytest.fixture
def batch_review(tmp_path):
    project = two_pending_tables(tmp_path)
    server, info = start_review_server(project, {})
    url = urlsplit(info["review_url"])

    def request(forms=None):
        with closing(HTTPConnection(url.hostname, url.port, timeout=5)) as connection:
            connection.request("GET" if forms is None else "POST", url.path,
                               body=None if forms is None else json.dumps(forms),
                               headers={"Content-Type": "application/json", "Origin": f"http://{url.netloc}"})
            response = connection.getresponse()
            return response.status, response.read().decode()

    try:
        status, html = request()
        assert status == 200 and "一键批准" in html and "最终提交" in html
        assert 'name="decision"' not in html and html.count('data-choice="approve"') == 2
        parser = FormControls()
        parser.feed(html)
        first, second = parser.forms.values()
        yield project, request, dict(first, decision="approve"), dict(second, decision="approve")
    finally:
        server.shutdown()
        server.server_close()


def test_final_review_validates_all_choices_and_saves_latest_edits(batch_review):
    project, request, first, second = batch_review
    first["edit.table_summary"] = "Final reviewed summary"
    second.update(decision="request_changes", comment="  ")
    assert request([first, first])[0] == 422
    assert request([first, dict(second, task_id="unlisted")])[0] == 400
    assert request([first, dict(second, edit_version=first["edit_version"])])[0] == 409
    status, body = request([first, second])
    assert status == 422 and json.loads(body)["task_id"] == second["task_id"]
    with closing(Store(project.state)) as store:
        assert all(t["state"] == "SPEC_READY" for t in store.tasks())
    assert not list(project.paths["shell_annotation"].glob("*.html"))

    second.update(comment="Please check population.")
    assert request([first, second])[0] == 200
    assert request([first, second])[0] == 409
    with closing(Store(project.state)) as store:
        approved, returned = store.tasks()
        assert approved["state"] == "SPEC_APPROVED"
        assert approved["spec"]["table_summary"] == first["edit.table_summary"]
        assert store.spec_review_feedback(returned) == second["comment"]
    assert len(list(project.paths["shell_annotation"].glob("*.html"))) == 1
    assert "<form" not in request()[1]


def test_final_review_rolls_back_files_and_events_on_second_failure(batch_review, monkeypatch):
    project, request, first, second = batch_review
    from harness.publication import bundle_path
    bundle = bundle_path(project, "r")
    bundle.parent.mkdir(parents=True, exist_ok=True)
    bundle.write_bytes(b"prior bundle")
    first["edit.table_summary"] = "First revised summary"
    second["edit.table_summary"] = "Second revised summary"
    before = set((project.state / "shell_annotations").glob("*.json"))
    approve = Store.approve

    def failure(store, task_id, *args, **kwargs):
        approve(store, task_id, *args, **kwargs)
        if task_id == second["task_id"]:
            raise OSError("simulated failure after approving second table")

    with monkeypatch.context() as patch:
        patch.setattr(Store, "approve", failure)
        assert request([first, second])[0] == 503
    assert bundle.read_bytes() == b"prior bundle"
    assert not list(project.paths["shell_annotation"].glob("*.html"))
    assert set((project.state / "shell_annotations").glob("*.json")) == before
    with closing(Store(project.state)) as store:
        assert all(t["state"] == "SPEC_READY" for t in store.tasks())
        assert not store.db.execute("SELECT 1 FROM event WHERE kind='spec_confirmed_by_user'").fetchone()
    assert request([first, second])[0] == 200
    assert len(list(project.paths["shell_annotation"].glob("*.html"))) == 2
    assert not bundle.exists()
