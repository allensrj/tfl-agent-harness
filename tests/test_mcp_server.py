"""Live stdio JSON-RPC 2.0 end-to-end tests for harness.mcp_server."""
from __future__ import annotations

import base64
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlencode, urlsplit

from harness.common import read_json
from scripts.create_demo import create_demo

HARNESS_ROOT = Path(__file__).resolve().parents[1]


class _McpClient:
    def __init__(self, args: list[str], *, framed: bool = False):
        self.framed = framed
        self._id = 0
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "harness.mcp_server", *args],
            cwd=str(HARNESS_ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def _send(self, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if self.framed:
            self.proc.stdin.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw)
        else:
            self.proc.stdin.write(raw + b"\n")
        self.proc.stdin.flush()

    def _recv(self) -> dict:
        if self.framed:
            line = self.proc.stdout.readline()
            assert line.lower().startswith(b"content-length:"), f"Unexpected header: {line!r}"
            length = int(line.split(b":", 1)[1].strip())
            while self.proc.stdout.readline() not in (b"\r\n", b"\n", b""):
                pass
            return json.loads(self.proc.stdout.read(length).decode("utf-8"))
        line = self.proc.stdout.readline()
        assert line, f"MCP server closed stdout early. stderr={self.proc.stderr.read().decode('utf-8', 'replace')}"
        return json.loads(line.decode("utf-8"))

    def request(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        msg = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)
        resp = self._recv()
        assert resp["id"] == self._id
        return resp

    def notify(self, method: str, params: dict | None = None) -> None:
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)

    def call_tool(self, name: str, arguments: dict | None = None) -> tuple[dict, list[dict]]:
        resp = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        assert "result" in resp, f"JSON-RPC error: {resp}"
        content = resp["result"]["content"]
        parsed = json.loads(content[0]["text"])
        return parsed, content

    def close(self) -> int:
        if self.proc.stdin and not self.proc.stdin.closed:
            self.proc.stdin.close()
        rc = self.proc.wait(timeout=10)
        return rc


def test_mcp_end_to_end_locked_study_review_ars_and_batch(tmp_path):
    study = create_demo(tmp_path / "study")
    spec = read_json(study / "demo-shell_annotation.json")
    tfl_id = spec["tfl_id"]

    client = _McpClient(["--study", str(study), "--host", "test-codex"])
    try:
        init = client.request("initialize", {"protocolVersion": "2025-03-26", "clientInfo": {"name": "pytest", "version": "1.0"}})
        assert init["result"]["protocolVersion"] == "2025-03-26"
        assert init["result"]["serverInfo"]["name"] == "tfl-agent-harness"
        client.notify("notifications/initialized")
        assert client.request("ping")["result"] == {}

        tools_resp = client.request("tools/list")
        tools_list = tools_resp["result"]["tools"]
        tool_names = [t["name"] for t in tools_list]
        assert len(tool_names) == 14
        readme = (HARNESS_ROOT / "README.md").read_text()
        tools_table = readme.split("## 统一 MCP 工具集", 1)[1].split("## ", 1)[0]
        documented = [row.split("`")[1] for row in tools_table.splitlines() if row.startswith("| `tfl_")]
        assert sorted(documented) == sorted(tool_names)
        for tool in tools_list:
            ann = tool.get("annotations") or {}
            assert ann.get("destructiveHint") is False
            assert ann.get("openWorldHint") is False
            if tool["name"] in {"tfl_status", "tfl_ars", "tfl_reference", "tfl_compare"}:
                assert ann.get("readOnlyHint") is True
            else:
                assert ann.get("readOnlyHint") is False
        for expected in ("tfl_project", "tfl_status", "tfl_preprocess", "tfl_task",
                         "tfl_confirm_shell_annotation", "tfl_ars", "tfl_reference",
                         "tfl_submit_r", "tfl_submit_sas", "tfl_submit_batch",
                         "tfl_revalidate", "tfl_merge_pdf", "tfl_compare", "tfl_compare_pdf"):
            assert expected in tool_names

        # Locked --study rejects foreign project_root
        scope_err, _ = client.call_tool("tfl_project", {"action": "status", "project_root": str(tmp_path)})
        assert scope_err["ok"] is False and scope_err["error"]["code"] == "PROJECT_SCOPE"

        # Preprocess -> get annotation with Shell PNG ImageContent
        prep, _ = client.call_tool("tfl_preprocess", {})
        assert prep["ok"] is True and len(prep["result"]["tasks"]) == 1

        ann, content = client.call_tool("tfl_task", {"action": "get", "tfl_id": tfl_id, "detail": "annotation", "include_image": True})
        assert ann["ok"] is True
        assert ann["result"]["task_detail"] == "annotation"
        assert len(content) == 2 and content[1]["type"] == "image" and content[1]["mimeType"] == "image/png"
        png_bytes = base64.b64decode(content[1]["data"])
        assert png_bytes.startswith(b"\x89PNG")

        # Update rows via MCP and save shell_annotation using row_draft_token
        body_rows = ann["result"]["shell"]["table"]["body_rows"]
        token = ann["result"]["row_draft"]["row_draft_token"]
        row_payload = {
            r["row_id"]: (
                {"row_kind": "header", "variables": [], "condition": None}
                if not r["has_values"]
                else {"variables": ["AGE"], "condition": {"op": "not_missing", "variable": "AGE"}}
            )
            for r in body_rows
        }
        upd, _ = client.call_tool("tfl_task", {"action": "update_rows", "tfl_id": tfl_id, "row_draft_token": token, "rows": row_payload})
        assert upd["ok"] is True and upd["result"]["remaining_count"] == 0

        spec_no_rows = {k: v for k, v in spec.items() if k != "row_definitions"}
        saved, _ = client.call_tool("tfl_task", {
            "action": "save_shell_annotation",
            "tfl_id": tfl_id,
            "row_draft_token": upd["result"]["row_draft_token"],
            "shell_annotation": spec_no_rows,
        })
        assert saved["ok"] is True
        spec_hash = saved["result"]["shell_annotation_hash"]

        # Start embedded localhost ARS review server via MCP
        rev, _ = client.call_tool("tfl_confirm_shell_annotation", {"mode": "review"})
        assert rev["ok"] is True and rev["result"]["state"] == "WAITING_HUMAN"
        review_url = rev["result"]["review_url"]
        assert urlsplit(review_url).hostname == "127.0.0.1"

        # Fetch live ARS HTML + /ars.json endpoint, then approve via POST (direct loopback, bypassing system proxies)
        parsed = urlsplit(review_url)
        conn = HTTPConnection(parsed.hostname, parsed.port, timeout=5)
        try:
            conn.request("GET", parsed.path, headers={"Host": parsed.netloc})
            r = conn.getresponse()
            assert r.status == 200
            html = r.read().decode("utf-8")
            assert "批注式表壳对照" in html

            conn.request("GET", parsed.path + "/ars.json", headers={"Host": parsed.netloc})
            r = conn.getresponse()
            assert r.status == 200
            ars_http = json.loads(r.read().decode("utf-8"))
            assert ars_http["id"].startswith("RE_")

            origin = f"{parsed.scheme}://{parsed.netloc}"
            post_data = urlencode({"task_id": tfl_id, "decision": "approve", "comment": "MCP approved"}).encode("utf-8")
            conn.request("POST", parsed.path, body=post_data, headers={
                "Host": parsed.netloc,
                "Origin": origin,
                "Content-Type": "application/x-www-form-urlencoded",
            })
            r = conn.getresponse()
            r.read()
            assert r.status == 303
        finally:
            conn.close()

        # Query approved archive via mode="approved"
        archives, _ = client.call_tool("tfl_confirm_shell_annotation", {"mode": "approved"})
        assert archives["ok"] is True
        assert archives["result"]["state"] == "APPROVED_ARCHIVES"
        assert Path(archives["result"]["archives"][0]["shell_annotation_archive"]["path"]).is_file()

        # Export ARS via tfl_ars tool
        ars_resp, _ = client.call_tool("tfl_ars", {"tfl_id": tfl_id})
        assert ars_resp["ok"] is True
        assert ars_resp["result"]["ars_version"] == "1.0"
        assert ars_resp["result"]["reporting_event"]["analyses"]

        # Exercise tfl_submit_batch duplicate & validation handling (without requiring Docker)
        batch, _ = client.call_tool("tfl_submit_batch", {
            "language": "r",
            "submissions": [
                {"tfl_id": tfl_id, "shell_annotation_hash": "stale-hash", "code": "x <- 1"},
                {"tfl_id": tfl_id, "shell_annotation_hash": spec_hash, "code": "x <- 1"},
            ],
        })
        assert batch["ok"] is True
        assert batch["result"]["results"][0]["status"] == "ERROR"
        assert batch["result"]["results"][1]["status"] == "DUPLICATE_IN_BATCH"
    finally:
        assert client.close() == 0


def test_mcp_multi_study_mode_and_content_length_framing(tmp_path):
    study_a = create_demo(tmp_path / "study_a")
    study_b = create_demo(tmp_path / "study_b")

    client = _McpClient(["--host", "claude-code"], framed=True)
    try:
        init = client.request("initialize", {"protocolVersion": "2024-11-05"})
        assert init["result"]["protocolVersion"] == "2024-11-05"
        tools = client.request("tools/list")["result"]["tools"]
        # Multi-study mode exposes project_root on tool schemas
        proj_tool = next(t for t in tools if t["name"] == "tfl_project")
        assert "project_root" in proj_tool["inputSchema"]["properties"]

        # Switch seamlessly between study_a and study_b
        sa, _ = client.call_tool("tfl_project", {"action": "status", "project_root": str(study_a)})
        assert sa["ok"] is True and Path(sa["result"]["project_root"]) == study_a.resolve()
        sb, _ = client.call_tool("tfl_project", {"action": "status", "project_root": str(study_b)})
        assert sb["ok"] is True and Path(sb["result"]["project_root"]) == study_b.resolve()
    finally:
        assert client.close() == 0


def test_mcp_tolerates_gateway_empty_string_containers_without_weakening_questions_gate(tmp_path):
    """Upstream gateways (e.g. workbuddy/minimax-m4) may serialize nested [] / {} as ''."""
    study = create_demo(tmp_path / "study_corrupt_empty")
    spec = read_json(study / "demo-shell_annotation.json")
    tfl_id = spec["tfl_id"]

    client = _McpClient(["--study", str(study), "--host", "dsh"])
    try:
        client.request("initialize", {"protocolVersion": "2025-06-18"})
        pre, _ = client.call_tool("tfl_preprocess", {})
        assert pre["ok"] is True

        # 1. Non-empty questions MUST still be rejected with received type/value preview
        bad_q = {**spec, "questions": ["Which denominator?"]}
        resp_bad, _ = client.call_tool("tfl_task", {
            "action": "save_shell_annotation",
            "tfl_id": tfl_id,
            "shell_annotation": bad_q,
        })
        assert resp_bad["ok"] is False
        assert any("实际收到 list" in err for err in resp_bad["error"]["errors"])

        # 2. Corrupted empty arrays/objects ("" for [], "" for {}) save cleanly & normalize on disk
        corrupted = {
            **spec,
            "questions": "",
            "uncertainties": "",
            "filter_variables": "",
            "display": {
                **spec["display"],
                "required_row_labels": "",
                "row_label_overrides": "",
            },
        }
        resp_ok, _ = client.call_tool("tfl_task", {
            "action": "save_shell_annotation",
            "tfl_id": tfl_id,
            "row_draft_token": "",
            "shell_annotation": corrupted,
        })
        assert resp_ok["ok"] is True, resp_ok
        saved_path = Path(resp_ok["result"]["shell_annotation_path"])
        saved_doc = read_json(saved_path)
        assert saved_doc["questions"] == []
        assert saved_doc["uncertainties"] == []
        assert saved_doc["filter_variables"] == []
        assert saved_doc["display"]["required_row_labels"] == []
        assert saved_doc["display"]["row_label_overrides"] == {}

        # 3. Stringified JSON shell_annotation & omitted questions also save cleanly
        omitted_q = {k: v for k, v in spec.items() if k != "questions"}
        resp_str, _ = client.call_tool("tfl_task", {
            "action": "save_shell_annotation",
            "tfl_id": tfl_id,
            "shell_annotation": json.dumps(omitted_q, ensure_ascii=False),
        })
        assert resp_str["ok"] is True, resp_str

        # 4. Empty string tfl_id on tfl_confirm_shell_annotation opens batch review cleanly
        rev, _ = client.call_tool("tfl_confirm_shell_annotation", {"tfl_id": ""})
        assert rev["ok"] is True and rev["result"]["state"] == "WAITING_HUMAN"
    finally:
        assert client.close() == 0
