"""JSON protocol adapter; usable by any agent host without a Python SDK."""
from __future__ import annotations

import argparse
import contextlib
import json
import signal
import sys

from .common import HarnessError
from .reused.annotation_schema import coerce_json_value, sanitize_annotation_payload, sanitize_row_entry
from .shell_annotation import public_result, validate_review_fields
from .project import discover
from .service import dispatch


def handle(request):
    public = True
    try:
        if not isinstance(request, dict) or not isinstance(request.get("payload", {}), dict):
            raise HarnessError("INVALID_REQUEST", "请求必须为 {project_root,operation,payload} JSON 对象。")
        with contextlib.redirect_stdout(sys.stderr):
            operation = request["operation"]
            payload = dict(request.get("payload", {}))
            public = request.get("terminology", "shell_annotation") == "shell_annotation" and not (operation.endswith("-spec") or "spec_hash" in payload)
            if operation == "save-shell-annotation":
                annotation = sanitize_annotation_payload(payload.get("shell_annotation"))
                payload["shell_annotation"] = annotation
                if payload.get("row_draft_token") and isinstance(annotation, dict) and not annotation.get("row_definitions"):
                    fields = {"table_summary", "column_variables", "filter_variables", "counting_method", "uncertainties", "source_datasets"}
                    validate_review_fields(annotation, fields=fields)
                else:
                    validate_review_fields(annotation)
                payload["spec"] = payload.pop("shell_annotation")
                payload["validate_review"] = True
            elif operation == "save-spec" and "spec" in payload:
                payload["spec"] = sanitize_annotation_payload(payload["spec"])
            elif operation == "update-rows" and "rows" in payload:
                rows_val = coerce_json_value(payload["rows"], list)
                payload["rows"] = [sanitize_row_entry(item) for item in rows_val] if isinstance(rows_val, list) else rows_val
            elif operation == "get-task" and "variables" in payload:
                if payload["variables"] in ("", None):
                    payload.pop("variables", None)
                else:
                    payload["variables"] = coerce_json_value(payload["variables"], list)
            elif operation in {"merge", "compare", "compare-pdf", "finalize"} and "tfl_ids" in payload:
                if payload["tfl_ids"] in ("", None):
                    payload["tfl_ids"] = None
                else:
                    payload["tfl_ids"] = coerce_json_value(payload["tfl_ids"], list)
            operation = operation.replace("-shell-annotation", "-spec")
            if "shell_annotation_hash" in payload:
                payload["spec_hash"] = payload.pop("shell_annotation_hash")
            result = dispatch(request["project_root"], operation, payload)
            if public:
                result = public_result(result)
        return {"ok": True, "result": result}
    except HarnessError as e:
        error = {"code": e.code, "message": e.message, **e.details}
        return {"ok": False, "error": public_result(error) if public else error}
    except (KeyboardInterrupt, SystemExit):
        return {"ok": False, "error": {"code": "CANCELLED", "message": "操作已取消。"}}
    except (KeyError, ValueError, TypeError, FileNotFoundError) as e:
        return {"ok": False, "error": {"code": "INVALID_REQUEST", "message": str(e)}}
    except ImportError as e:
        return {"ok": False, "error": {"code": "DEPENDENCY_MISSING", "message": str(e), "next_action": "请运行 scripts/setup.sh（Windows CMD 请运行 scripts\\setup.bat）。"}}
    except Exception as e:
        return {"ok": False, "error": {"code": "INTERNAL_ERROR", "message": f"{type(e).__name__}: {e}"}}


def main():
    parser = argparse.ArgumentParser(description="TFL workflow tools — no model/session/orchestrator")
    parser.add_argument("operation", help="rpc | rpc-stream | init | status | doctor | preprocess | tasks | get-task | update-rows | save-shell-annotation | approve-shell-annotation | approved-archives | ars | submit | revalidate | compare | compare-pdf | merge | finalize | attempts | reference")
    parser.add_argument("--project", default=".")
    parser.add_argument("--payload", help="JSON payload; for long programs/annotations use rpc and stdin")
    args = parser.parse_args()
    def cancel(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, cancel)
    if args.operation == "rpc-stream":
        for line in sys.stdin:
            text = line.strip()
            if not text:
                continue
            try:
                response = handle(json.loads(text))
            except (ValueError, KeyError) as e:
                response = {"ok": False, "error": {"code": "INVALID_JSON", "message": str(e)}}
            print(json.dumps(response, ensure_ascii=False, allow_nan=False), flush=True)
        return 0
    try:
        request = json.load(sys.stdin) if args.operation == "rpc" else {
            "project_root": str(discover(args.project)), "operation": args.operation,
            "payload": json.loads(args.payload) if args.payload else {}}
        response = handle(request)
    except (ValueError, KeyError) as e:
        response = {"ok": False, "error": {"code": "INVALID_JSON", "message": str(e)}}
    print(json.dumps(response, ensure_ascii=False, allow_nan=False))
    return 0 if response["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
