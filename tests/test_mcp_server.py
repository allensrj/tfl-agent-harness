"""Live stdio JSON-RPC 2.0 end-to-end tests for harness.mcp_server."""
from __future__ import annotations

import base64
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import urlencode, urlsplit

from harness.common import read_json
from harness.project import Project
from harness.review import (
    CONTROL_SHUTDOWN_PATH,
    REVIEW_SERVER_STATE_FILE,
    start_detached_review_server,
    stop_detached_review_server,
)
from scripts.create_demo import create_demo

HARNESS_ROOT = Path(__file__).resolve().parents[1]


class _McpClient:
    def __init__(
        self,
        args: list[str],
        *,
        framed: bool = False,
        extra_env: dict[str, str] | None = None,
        cwd: Path | str | None = None,
    ):
        self.framed = framed
        self._id = 0
        env = dict(os.environ)
        env.setdefault("PYTHONPATH", str(HARNESS_ROOT))
        if extra_env:
            env.update(extra_env)
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "harness.mcp_server", *args],
            cwd=str(cwd or HARNESS_ROOT),
            env=env,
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
        assert len(tool_names) == 15
        readme = (HARNESS_ROOT / "README.md").read_text(encoding="utf-8")
        en_tools_table = readme.split("## Unified MCP Toolset", 1)[1].split("## ", 1)[0]
        en_documented = [row.split("`")[1] for row in en_tools_table.splitlines() if row.startswith("| `tfl_")]
        assert sorted(en_documented) == sorted(tool_names)
        readme_zh = (HARNESS_ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
        zh_tools_table = readme_zh.split("## 统一 MCP 工具集", 1)[1].split("## ", 1)[0]
        zh_documented = [row.split("`")[1] for row in zh_tools_table.splitlines() if row.startswith("| `tfl_")]
        assert sorted(zh_documented) == sorted(tool_names)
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
                         "tfl_revalidate", "tfl_finalize", "tfl_merge_pdf", "tfl_compare", "tfl_compare_pdf"):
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

        conflict, _ = client.call_tool("tfl_task", {
            "action": "save_shell_annotation", "tfl_id": tfl_id,
            "row_draft_token": upd["result"]["row_draft_token"], "shell_annotation": spec,
        })
        assert conflict["error"]["code"] == "ROW_DRAFT_CONFLICT"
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
        stop_detached_review_server(study)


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
        stop_detached_review_server(study)


def test_detached_review_server_survives_mcp_exit_and_auto_exits_after_approval(tmp_path):
    """Per-turn MCP hosts (e.g. WorkBuddy) close the MCP subprocess right after Turn 1;
    the detached localhost review server must survive until human confirmation and auto-exit."""
    study = create_demo(tmp_path / "study_detached")
    spec = read_json(study / "demo-shell_annotation.json")
    client1 = _McpClient(
        ["--host", "workbuddy", "--study", str(study)],
        extra_env={"TFL_REVIEW_COMPLETE_GRACE_SEC": "0.35"},
    )
    try:
        client1.request("initialize", {"protocolVersion": "2025-03-26"})
        client1.notify("notifications/initialized")
        prep, _ = client1.call_tool("tfl_preprocess", {})
        assert prep["ok"] is True
        tfl_id = prep["result"]["tasks"][0]["id"]

        saved, _ = client1.call_tool("tfl_task", {
            "action": "save_shell_annotation",
            "tfl_id": tfl_id,
            "shell_annotation": spec,
        })
        assert saved["ok"] is True, saved

        rev, _ = client1.call_tool("tfl_confirm_shell_annotation", {"mode": "review", "tfl_id": tfl_id})
        assert rev["ok"] is True, rev
        assert rev["result"]["state"] == "WAITING_HUMAN"
        assert rev["result"]["review_server_mode"] == "detached"
        review_url = rev["result"]["review_url"]
        assert urlsplit(review_url).hostname == "127.0.0.1"
    finally:
        # Simulate WorkBuddy tearing down the stdio MCP server completely at end of Turn 1
        assert client1.close() == 0

    parsed = urlsplit(review_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    state_file = Project(str(study)).state / REVIEW_SERVER_STATE_FILE
    assert state_file.is_file()

    try:
        # 1. Review page MUST still be reachable after MCP server exited
        conn = HTTPConnection(parsed.hostname, parsed.port, timeout=5)
        try:
            conn.request("GET", parsed.path, headers={"Host": parsed.netloc})
            r = conn.getresponse()
            body = r.read().decode("utf-8")
            assert r.status == 200
            assert "批注式表壳对照" in body

            # 2. Unauthorized control shutdown must be rejected with 403
            conn.request(
                "POST",
                CONTROL_SHUTDOWN_PATH,
                body=b"",
                headers={"Host": parsed.netloc, "X-TFL-Control-Token": "wrong-token", "Content-Length": "0"},
            )
            r = conn.getresponse()
            r.read()
            assert r.status == 403

            # 3. Approve via browser POST
            post_data = urlencode({"task_id": tfl_id, "decision": "approve", "comment": "Approved cross-turn"}).encode("utf-8")
            conn.request(
                "POST",
                parsed.path,
                body=post_data,
                headers={
                    "Host": parsed.netloc,
                    "Origin": origin,
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            )
            r = conn.getresponse()
            r.read()
            assert r.status == 303

            # 4. Immediate post-redirect GET still renders the confirmed page during grace window
            conn.request("GET", parsed.path, headers={"Host": parsed.netloc})
            r = conn.getresponse()
            confirmed_html = r.read().decode("utf-8")
            assert r.status == 200
            assert "已确认" in confirmed_html
        finally:
            conn.close()

        # 5. Detached daemon auto-exits shortly after complete_grace (0.35s) and removes review_server.json
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and state_file.is_file():
            time.sleep(0.05)
        assert not state_file.is_file()

        # 6. Fresh Turn 2 MCP process observes the confirmed approval cleanly
        client2 = _McpClient(["--host", "workbuddy", "--study", str(study)])
        try:
            client2.request("initialize", {"protocolVersion": "2025-03-26"})
            client2.notify("notifications/initialized")
            st, _ = client2.call_tool("tfl_task", {"action": "list"})
            assert st["ok"] is True
            approved_ids = [
                t["id"]
                for t in st["result"]["tasks"]
                if t["state"] in {"SPEC_APPROVED", "SHELL_ANNOTATION_APPROVED"}
            ]
            assert tfl_id in approved_ids, st["result"]["tasks"]
            archives, _ = client2.call_tool("tfl_confirm_shell_annotation", {"mode": "approved"})
            assert archives["ok"] is True and archives["result"]["state"] == "APPROVED_ARCHIVES"
        finally:
            assert client2.close() == 0
    finally:
        stop_detached_review_server(study)


def test_detached_review_server_replaces_prior_instance_and_stops_cleanly(tmp_path):
    study = create_demo(tmp_path / "study_replace")
    spec = read_json(study / "demo-shell_annotation.json")
    client = _McpClient(["--host", "workbuddy", "--study", str(study)])
    try:
        client.request("initialize", {"protocolVersion": "2025-03-26"})
        client.notify("notifications/initialized")
        prep, _ = client.call_tool("tfl_preprocess", {})
        tfl_id = prep["result"]["tasks"][0]["id"]
        saved, _ = client.call_tool("tfl_task", {
            "action": "save_shell_annotation",
            "tfl_id": tfl_id,
            "shell_annotation": spec,
        })
        assert saved["ok"] is True, saved
    finally:
        assert client.close() == 0

    project = Project(str(study))
    try:
        info1 = start_detached_review_server(project, {"tfl_id": tfl_id}, idle_timeout=60, complete_grace=5)
        p1 = urlsplit(info1["review_url"])
        conn1 = HTTPConnection(p1.hostname, p1.port, timeout=3)
        try:
            conn1.request("GET", p1.path, headers={"Host": p1.netloc})
            assert conn1.getresponse().status == 200
        finally:
            conn1.close()

        # Starting a second review server stops the first cleanly
        info2 = start_detached_review_server(project, {"tfl_id": tfl_id}, idle_timeout=60, complete_grace=5)
        p2 = urlsplit(info2["review_url"])
        assert p2.port != p1.port or p2.path != p1.path

        # Old port should now refuse connections
        old_alive = True
        try:
            c_old = HTTPConnection(p1.hostname, p1.port, timeout=1)
            c_old.request("GET", p1.path, headers={"Host": p1.netloc})
            c_old.getresponse().read()
            c_old.close()
        except OSError:
            old_alive = False
        assert not old_alive

        # New port responds 200
        conn2 = HTTPConnection(p2.hostname, p2.port, timeout=3)
        try:
            conn2.request("GET", p2.path, headers={"Host": p2.netloc})
            assert conn2.getresponse().status == 200
        finally:
            conn2.close()

        # Explicit stop shuts down port 2 and clears state file
        assert stop_detached_review_server(project) is True
        assert not (project.state / REVIEW_SERVER_STATE_FILE).is_file()
        assert stop_detached_review_server(project) is False
    finally:
        stop_detached_review_server(project)


def test_mcp_workbuddy_study_placeholder_probe_env_and_cwd_confinement(tmp_path):
    """Verify --study '${CODEBUDDY_PROJECT_DIR}' works across all 3 WorkBuddy launch modes
    without ever degrading single-study confinement."""
    from harness.mcp_server import _env_flag

    study_a = create_demo(tmp_path / "study_wb_a")
    study_b = create_demo(tmp_path / "study_wb_b")
    empty_dir = tmp_path / "non_study_probe"
    empty_dir.mkdir()

    # 1. Global host health probe (unexpanded placeholder, no env var, non-study cwd):
    #    initialize + tools/list MUST succeed with 14 locked-schema tools;
    #    actual tool calls MUST fail with PROJECT_SCOPE (never unlock multi-study).
    probe = _McpClient(
        ["--host", "workbuddy", "--study", "${CODEBUDDY_PROJECT_DIR}"],
        cwd=empty_dir,
        extra_env={"CODEBUDDY_PROJECT_DIR": "", "CLAUDE_PROJECT_DIR": "", "TFL_PROJECT_ROOT": ""},
    )
    try:
        init = probe.request("initialize", {"protocolVersion": "2025-03-26"})
        assert "result" in init
        tools = probe.request("tools/list")["result"]["tools"]
        assert len(tools) >= 14
        proj_tool = next(t for t in tools if t["name"] == "tfl_project")
        assert "project_root" not in proj_tool["inputSchema"]["properties"]

        blocked, _ = probe.call_tool("tfl_project", {"action": "status", "project_root": str(study_a)})
        assert blocked["ok"] is False
        assert blocked["error"]["code"] == "PROJECT_SCOPE"
    finally:
        assert probe.close() == 0

    # 2. Env-expanded mode (placeholder in args, CODEBUDDY_PROJECT_DIR in env, unrelated cwd):
    #    strictly locks to study_a and blocks study_b.
    env_client = _McpClient(
        ["--host", "workbuddy", "--study", "${CODEBUDDY_PROJECT_DIR}"],
        cwd=empty_dir,
        extra_env={"CODEBUDDY_PROJECT_DIR": str(study_a)},
    )
    try:
        env_client.request("initialize", {"protocolVersion": "2025-03-26"})
        st, _ = env_client.call_tool("tfl_project", {"action": "status"})
        assert st["ok"] is True
        assert Path(st["result"]["locked_study"]) == study_a.resolve()

        foreign, _ = env_client.call_tool(
            "tfl_project", {"action": "status", "project_root": str(study_b)}
        )
        assert foreign["ok"] is False and foreign["error"]["code"] == "PROJECT_SCOPE"
    finally:
        assert env_client.close() == 0

    # 3. Legacy cwd-fallback mode (placeholder in args, no env var, cwd == study_a):
    #    strictly locks to study_a and blocks study_b.
    cwd_client = _McpClient(
        ["--host", "workbuddy", "--study", "${CODEBUDDY_PROJECT_DIR}"],
        cwd=study_a,
        extra_env={"CODEBUDDY_PROJECT_DIR": "", "CLAUDE_PROJECT_DIR": "", "TFL_PROJECT_ROOT": ""},
    )
    try:
        cwd_client.request("initialize", {"protocolVersion": "2025-03-26"})
        st, _ = cwd_client.call_tool("tfl_project", {"action": "status"})
        assert st["ok"] is True
        assert Path(st["result"]["locked_study"]) == study_a.resolve()

        foreign, _ = cwd_client.call_tool(
            "tfl_project", {"action": "status", "project_root": str(study_b)}
        )
        assert foreign["ok"] is False and foreign["error"]["code"] == "PROJECT_SCOPE"
    finally:
        assert cwd_client.close() == 0

    # 4. TFL_OPEN_BROWSER env flag parser
    old = os.environ.get("TFL_OPEN_BROWSER")
    try:
        for val, expected in [("1", True), ("true", True), ("YES", True), ("0", False), ("false", False), ("", False)]:
            os.environ["TFL_OPEN_BROWSER"] = val
            assert _env_flag("TFL_OPEN_BROWSER") is expected
    finally:
        if old is None:
            os.environ.pop("TFL_OPEN_BROWSER", None)
        else:
            os.environ["TFL_OPEN_BROWSER"] = old


def test_mcp_server_survives_host_realpath_on_venv_python(tmp_path):
    """WorkBuddy 5.13+'s resolveHarnessMcpServers runs fs.realpath() on stdio command before
    exec, resolving .venv/bin/python to the base interpreter and bypassing pyvenv.cfg.
    harness/__init__.py must bootstrap .venv site-packages so MCP still starts cleanly."""
    study = create_demo(tmp_path / "study_realpath")
    real_python = os.path.realpath(sys.executable)
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "PYTHONPATH": str(HARNESS_ROOT),
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    proc = subprocess.Popen(
        [real_python, "-m", "harness.mcp_server", "--host", "workbuddy", "--study", str(study)],
        cwd=str(tmp_path),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin and proc.stdout and proc.stderr
    try:
        def send(msg: dict) -> None:
            proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
            proc.stdin.flush()

        def recv() -> dict:
            line = proc.stdout.readline()
            assert line, f"realpath MCP exited early; stderr={proc.stderr.read().decode('utf-8', 'replace')}"
            return json.loads(line.decode("utf-8"))

        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
        assert "result" in recv()
        send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools = recv()["result"]["tools"]
        assert len(tools) >= 14

        send({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "tfl_project", "arguments": {"action": "status"}},
        })
        resp = recv()
        payload = json.loads(resp["result"]["content"][0]["text"])
        assert payload["ok"] is True
        assert Path(payload["result"]["locked_study"]) == study.resolve()

        # Also confirm third-party deps (pyreadstat/lxml/openpyxl/python-docx) work via tfl_preprocess
        send({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "tfl_preprocess", "arguments": {}},
        })
        prep = json.loads(recv()["result"]["content"][0]["text"])
        assert prep["ok"] is True and prep["result"]["tasks"]
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def test_preprocessing_and_nested_condition_guards(tmp_path):
    study = create_demo(tmp_path / "study")
    spec = read_json(study / "demo-shell_annotation.json")
    tracker = study / "tracker/tracker.csv"
    original = tracker.read_text()
    tracker.write_text(original.replace(",ADSL,", ",ADSL ADAE,"))
    client = _McpClient(["--study", str(study)])
    try:
        client.request("initialize", {"protocolVersion": "2025-03-26"})
        bad = client.call_tool("tfl_preprocess")[0]
        assert bad["error"]["code"] == "DATASET_NOT_FOUND" and "ADAE" in bad["error"]["message"]
        tracker.write_text(original)
        define = study / "define/define.xml"
        define.write_text(define.read_text().replace("</Study>", '<MetaDataVersion OID="MDV.B"/></Study>')
                          .replace("</ItemGroupDef>", '<ItemRef ItemOID="MISSING"/></ItemGroupDef>'))
        prep = client.call_tool("tfl_preprocess")[0]
        assert prep["ok"] and "MISSING" in str(prep["result"]["warnings"])
        assert "MetaDataVersion" in str(prep["result"]["warnings"])
        spec["row_definitions"][0]["condition"] = {
            "op": "and", "conditions": [{"op": "not", "condition": {"op": "not_missing", "variable": "NO_VAR"}}]}
        saved = client.call_tool("tfl_task", {"action": "save_shell_annotation", "tfl_id": spec["tfl_id"],
                                               "shell_annotation": spec})[0]
        assert not saved["ok"] and "NO_VAR" in str(saved["error"])
    finally:
        client.close()
