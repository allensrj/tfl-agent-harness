"""Serve annotation review on loopback while the calling host keeps stdin open."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
from secrets import token_bytes, token_urlsafe
import sys
from threading import Lock, Thread
from urllib.parse import parse_qs, urlsplit

from .ars_view import build_study_ars_bundle
from .common import HarnessError, canonical, safe_id
from .materials import current_manifest
from .project import Project
from .review_page import EDIT_SCRIPT_CSP, render_page
from .service import dispatch
from .shell_artifacts import read_shell_picture, shell_artifacts
from .specs import annotation_warnings
from .store import Store


EDIT_LISTS = {
    "source_datasets": ("sas_member", "file_name", "role"),
    "column_variables": ("variable", "dataset", "label", "usage"),
    "row_definitions": ("row_label", "row_kind", "variables", "condition", "row_id"),
    "filter_variables": ("variable", "dataset", "condition", "reason"),
}
COUNT_FIELDS = ("subject_key", "numerator", "denominator", "overall")
ANALYSIS_RULE_FIELDS = ("methods", "missing_rule")
DISPLAY_BOOL_FIELDS = ("allow_all_zero", "check_subject_counts", "check_group_totals")
ROW_FIELD = re.compile(r"edit\.([a-z_]+)\.(0|[1-9]\d{0,4})\.([a-z_]+)")
MAX_FORM_BYTES = 2 * 1024 * 1024
MAX_FORM_FIELDS = 20_000


def review_edits(form):
    """Decode editor sections, retaining row order after insert/delete."""
    inputs = {name: value for name, value in form.items() if name.startswith("edit.")}
    if not inputs and "edit_fields" not in form:
        return None
    prefix = "edit.counting_method."
    summary = inputs.pop("edit.table_summary", None)
    counting = {key: inputs.pop(prefix + key, None) for key in COUNT_FIELDS}
    if form.get("edit_fields") != "1" or summary is None or None in counting.values():
        raise HarnessError("REVIEW_FORM_INVALID", "标注表单字段不完整，请检查后再次保存。")

    # Optional execution/display rules (present when rendered in the expanded review form)
    analysis_rules = {}
    for key in ANALYSIS_RULE_FIELDS:
        full_key = f"edit.analysis_rules.{key}"
        if full_key in inputs:
            analysis_rules[key] = inputs.pop(full_key)
    display_rules = {}
    if "edit.display_rules.title" in inputs:
        display_rules["title"] = inputs.pop("edit.display_rules.title")
    for key in DISPLAY_BOOL_FIELDS:
        full_key = f"edit.display_rules.{key}"
        if full_key in inputs:
            raw_bool = inputs.pop(full_key).strip().lower()
            if raw_bool not in {"true", "false"}:
                raise HarnessError("REVIEW_FORM_INVALID", f"展示规则 {key} 必须为 true 或 false。")
            display_rules[key] = raw_bool == "true"
    if "edit.display_rules.required_row_labels" in inputs:
        raw_labels = inputs.pop("edit.display_rules.required_row_labels")
        display_rules["required_row_labels"] = [line.strip() for line in raw_labels.splitlines() if line.strip()]

    collections = {key: {} for key in EDIT_LISTS}
    for name, value in inputs.items():
        match = ROW_FIELD.fullmatch(name)
        if not match:
            raise HarnessError("REVIEW_FORM_INVALID", f"无法识别的表单字段：{name}")
        group, index, key = match.groups()
        if key not in EDIT_LISTS.get(group, ()):
            raise HarnessError("REVIEW_FORM_INVALID", f"无法识别的表单字段：{name}")
        if key in {"role", "row_kind"} and not value.strip():
            continue
        row = collections[group].setdefault(int(index), {})
        try:
            if key == "variables":
                value = json.loads(value) if value.lstrip().startswith("[") else [
                    variable.strip() for variable in re.split(r"[,，、\n]", value) if variable.strip()
                ]
                if not isinstance(value, list):
                    raise ValueError("请用逗号分隔变量名。")
            elif key == "condition":
                condition = value.strip()
                if not condition or condition == "null":
                    value = None
                elif condition.startswith(("{", "[")):
                    value = json.loads(condition)
                    if not isinstance(value, dict):
                        raise ValueError("条件 JSON 必须是对象。")
                else:
                    value = {"op": "expr", "text": condition}
            if key in {"variables", "condition"}:
                canonical(value).encode("utf-8")
        except (ValueError, RecursionError) as error:
            visible_row = sum(row_index <= int(index) for row_index in collections[group])
            raise HarnessError("REVIEW_FORM_INVALID", "无法读取条件或变量，请检查表单。",
                               errors=[f"{group} 第 {visible_row} 行 {key}：{error}"]) from error
        row[key] = value
    result = {"table_summary": summary, "counting_method": counting,
              **{group: [rows[index] for index in sorted(rows)] for group, rows in collections.items()}}
    if analysis_rules:
        result["analysis_rules"] = analysis_rules
    if display_rules:
        result["display_rules"] = display_rules
    return result


def review_items(project, selection=None):
    snapshot = current_manifest(project, check_inputs=False)["snapshot"]
    with closing(Store(project.state)) as store:
        items = {
            task["id"]: task for task in store.tasks()
            if task["spec"] and task["snapshot"] == snapshot and task["state"] != "REMOVED"
        }
        if selection is None:
            return list(items.values())
        result = []
        for task_id, spec_hash in selection.items():
            task = items.get(task_id)
            if task and task["spec_hash"] == spec_hash:
                task["review_feedback"] = store.spec_review_feedback(task)
                task["approval_feedback"] = store.spec_approval_feedback(task)
                result.append(task)
            else:
                result.append({"id": task_id, "state": "SPEC_CHANGED"})
        return result


def handler_for(project, selection, path, origin):
    host = origin.removeprefix("http://")
    picture_routes = {f"{path}/shell/{task_id}.png": task_id for task_id in selection}
    ars_study_route = f"{path}/ars.json"
    ars_task_routes = {f"{path}/ars/{task_id}.json": task_id for task_id in selection}
    version_key = token_bytes(32)
    selection_lock = Lock()

    def edit_version(task_id, spec_hash):
        return hmac.new(version_key, f"{task_id}:{spec_hash}".encode(), "sha256").hexdigest()

    class ReviewHandler(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *_args):
            pass  # Avoid writing the private review URL or request content to logs.

        def valid_path(self):
            if self.headers.get("Host") != host or self.path != path:
                self.send_error(404)
                return False
            return True

        def page(self, status=200, error=None, *, form_task_id=None, form_values=None, form_errors=()):
            try:
                with selection_lock:
                    snapshot_selection = dict(selection)
                items = review_items(project, snapshot_selection)
            except (HarnessError, OSError, ValueError):
                items = []
                status, error = 409, "无法读取当前标注。请回到 Agent 检查项目状态。"
            pictures = {}
            for task in items:
                if task["state"] == "SPEC_CHANGED":
                    continue
                task["review_edit_token"] = edit_version(task["id"], task["spec_hash"])
                task["annotation_warnings"] = annotation_warnings(task["spec"], task["payload"]["schemas"], task["payload"])
                picture = shell_artifacts(project, task)["picture"]
                pictures[task["id"]] = {
                    "url": f"{path}/shell/{task['id']}.png" if picture["status"] == "available" else None,
                    "reason": picture.get("reason"),
                }
            body = render_page(project.config["study_id"], items, pictures=pictures, error=error,
                               form_task_id=form_task_id, form_values=form_values, form_errors=form_errors,
                               review_path=path).encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; "
                             f"script-src {EDIT_SCRIPT_CSP}; form-action 'self'; frame-ancestors 'none'")
            # Preserve Origin on same-origin form POSTs and omit referrers to other sites.
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.headers.get("Host") != host:
                self.send_error(404)
                return
            if self.path == path:
                self.page()
            elif self.path in picture_routes:
                self.picture(picture_routes[self.path])
            elif self.path in {ars_study_route, f"{ars_study_route}?download=1"}:
                self.ars_export(None, download=self.path.endswith("?download=1"))
            else:
                parsed = urlsplit(self.path)
                if parsed.path in ars_task_routes and parsed.query in {"", "download=1"}:
                    self.ars_export(ars_task_routes[parsed.path], download=parsed.query == "download=1")
                else:
                    self.send_error(404)

        def ars_export(self, task_id=None, *, download=False):
            try:
                with selection_lock:
                    snapshot_selection = dict(selection)
                items = [t for t in review_items(project, snapshot_selection) if t.get("state") != "SPEC_CHANGED"]
                study_id = project.config.get("study_id") or project.root.name
                bundle = build_study_ars_bundle(study_id, items)
                if task_id is None:
                    payload = bundle["reporting_event"]
                    filename = f"{safe_id(study_id)}-ars-v1.0.json"
                else:
                    if task_id not in bundle["per_table_ars"]:
                        self.send_error(404)
                        return
                    payload = bundle["per_table_ars"][task_id]
                    filename = f"{safe_id(task_id)}-ars-v1.0.json"
                body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            except (HarnessError, OSError, ValueError):
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            if download:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def picture(self, task_id):
            try:
                with selection_lock:
                    expected_hash = selection[task_id]
                task, = review_items(project, {task_id: expected_hash})
                body = read_shell_picture(project, task) if task["state"] != "SPEC_CHANGED" else None
            except (HarnessError, OSError, ValueError):
                body = None
            if not body:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if not self.valid_path():
                return
            if self.headers.get("Origin") != origin:
                self.send_error(403)
                return
            if self.headers.get_content_type() != "application/x-www-form-urlencoded":
                self.send_error(415)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if size > MAX_FORM_BYTES:
                    self.send_error(413)
                    return
                if size <= 0:
                    raise ValueError
                raw = self.rfile.read(size)
                if len(raw) != size:
                    raise ValueError
                fields = parse_qs(raw.decode("utf-8"), max_num_fields=MAX_FORM_FIELDS, errors="strict",
                                  strict_parsing=True, keep_blank_values=True)
                if any(len(values) != 1 for values in fields.values()):
                    raise ValueError
                form = {key: values[0].replace("\r\n", "\n") for key, values in fields.items()}
                task_id = form["task_id"]
                decision = form["decision"]
                with selection_lock:
                    spec_hash = selection[task_id]
            except (ValueError, KeyError):
                self.send_error(400)
                return
            try:
                if "edit_fields" in form and not hmac.compare_digest(
                    form.get("edit_version", "").encode(), edit_version(task_id, spec_hash).encode()
                ):
                    raise HarnessError("SPEC_CHANGED", "当前表单对应的标注已变化，请刷新审阅页后再提交。")
                edits = review_edits(form)
                result = dispatch(str(project.root), "review-spec", {
                    "tfl_id": task_id, "spec_hash": spec_hash,
                    "decision": decision, "comment": form.get("comment", ""),
                    **({"edits": edits} if edits is not None else {}),
                })
            except HarnessError as error:
                if error.code in {"COMMENT_REQUIRED", "COMMENT_INVALID", "REVIEW_FORM_INVALID",
                                  "SPEC_INVALID", "SHELL_ANNOTATION_INVALID", "INVALID_DECISION",
                                  "ANNOTATION_CODING_CONFLICT", "SHELL_ROW_COVERAGE",
                                  "TREATMENT_SELECTION_INVALID", "QC_RULE_CONFLICT", "QC_RULE_INVALID"}:
                    self.page(422, error.message, form_task_id=task_id, form_values=form,
                              form_errors=error.details.get("errors", ()))
                elif error.code in {"PROJECT_BUSY", "ANNOTATION_ARCHIVE_WRITE_FAILED"}:
                    self.page(503, error.message, form_task_id=task_id, form_values=form)
                else:
                    self.page(409, error.message, form_task_id=task_id)
                return
            except OSError:
                self.page(503, "暂时无法保存标注，请检查研究目录后重试。",
                          form_task_id=task_id, form_values=form)
                return
            with selection_lock:
                selection[task_id] = result["spec_hash"]
            self.send_response(303)
            self.send_header("Location", path + "#" + task_id)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

    return ReviewHandler


def prepare_review_session(project, payload):
    """Validate review selection and return (selection, summary_dict) or (None, early_response_dict)."""
    task_id = payload.get("tfl_id")
    items = review_items(project)
    if task_id is not None:
        task_id = safe_id(task_id)
        items = [task for task in items if task["id"] == task_id]
        if not items:
            raise HarnessError("SPEC_NOT_READY", "这个表还没有保存标注草案。")
        expected_hash = payload.get("shell_annotation_hash", payload.get("spec_hash"))
        if expected_hash and expected_hash != items[0]["spec_hash"]:
            raise HarnessError("SPEC_CHANGED", "标注已更新。请先重新读取当前标注后再打开审阅页。")
    else:
        reviewable = {"SPEC_READY", "SPEC_CHANGES_REQUESTED"}
        pending = [task for task in items if task["state"] in reviewable]
        if not pending:
            return None, {"state": "NO_PENDING_SHELL_ANNOTATIONS", "message": "当前没有待审阅的标注。"}
        items = [task for task in items if task["approved_at"] or task["state"] in reviewable]

    selection = {task["id"]: task["spec_hash"] for task in items}
    counts = Counter(task["state"] for task in items)
    review_state = items[0]["state"] if task_id is not None else pending[0]["state"]
    info = {
        "state": "WAITING_HUMAN" if counts["SPEC_READY"] else review_state.replace("SPEC_", "SHELL_ANNOTATION_"),
        "pending": counts["SPEC_READY"],
        "tfl_ids": list(selection),
        "message": "请在浏览器审阅。处理完后回到对话输入「继续」。",
    }
    return selection, info


def start_review_server(project, payload):
    """Start an in-process localhost review server in a daemon thread.

    Returns ``(server, result_dict)`` where ``server`` is ``None`` if no pending items exist.
    Call ``server.shutdown(); server.server_close()`` when done.
    """
    selection, info = prepare_review_session(project, payload)
    if selection is None:
        return None, info
    path = "/review/" + token_urlsafe(24)
    server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    origin = f"http://127.0.0.1:{server.server_port}"
    server.RequestHandlerClass = handler_for(project, selection, path, origin)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    result = {**info, "review_url": origin + path}
    return server, result


def serve(request):
    project = Project(request["project_root"])
    payload = request.get("payload", {})
    selection, info = prepare_review_session(project, payload)
    if selection is None:
        return info
    path = "/review/" + token_urlsafe(24)
    with ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        server.RequestHandlerClass = handler_for(project, selection, path, origin)
        announce({
            **info,
            "review_url": origin + path,
            "message": "请在浏览器审阅。处理完后回到 Agent 输入「继续」。",
        })
        Thread(target=wait_for_host, args=(server,), daemon=True).start()
        server.serve_forever(poll_interval=0.1)


def wait_for_host(server):
    sys.stdin.read()
    server.shutdown()


def announce(result):
    print(json.dumps({"ok": True, "result": result}, ensure_ascii=False), flush=True)


def main():
    try:
        result = serve(json.loads(sys.stdin.readline()))
        if result:
            announce(result)
        return 0
    except HarnessError as exc:
        print(json.dumps({"ok": False, "error": {"code": exc.code, "message": exc.message}},
                         ensure_ascii=False), flush=True)
    except (KeyError, ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": {"code": "REVIEW_UNAVAILABLE", "message": str(exc)}},
                         ensure_ascii=False), flush=True)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
