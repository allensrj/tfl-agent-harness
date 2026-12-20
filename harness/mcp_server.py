"""Zero-dependency, in-process standard MCP stdio server for tfl-agent-harness.

Works with any MCP-compatible coding agent host:
- Codex Desktop / Codex CLI (locked single-study mode via ``--study <dir>``)
- Claude Code, Antigravity, Kimi Code, Cursor, DeepSeek CLI (multi-study or locked mode)

Calls ``harness.cli.handle`` directly in-process (zero Python subprocess cold-start)
and hosts the localhost CDISC ARS review server in a managed background thread.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Event, Lock
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from typing import Any

from .cli import handle as cli_handle
from .common import HarnessError
from .project import Project, discover
from .reused.annotation_schema import coerce_json_value
from .reused.program_header import resolve_author_model
from .reused.sas_reports import ADDITIONAL_REPORTS, ReportSpec
from .review import start_detached_review_server

SERVER_NAME = "tfl-agent-harness"
SERVER_VERSION = "1.0.0"
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_BATCH_SUBMISSIONS = 100
_STUDY_STOP_CODES = frozenset({
    "INPUT_CHANGED",
    "INPUT_REVISION_REQUIRED",
    "PREPROCESS_REQUIRED",
    "PROJECT_BUSY",
    "PROJECT_NOT_CONFIGURED",
    "SANDBOX_UNAVAILABLE",
    "SNAPSHOT_CHANGED",
    "CANCELLED",
})


def _inline_model_schema(schema: dict[str, Any]) -> dict[str, Any]:
    definitions = schema.pop("$defs", {})

    def expand(value):
        if isinstance(value, list):
            return [expand(item) for item in value]
        if isinstance(value, dict):
            fields = {key: expand(item) for key, item in value.items() if key != "$ref"}
            if "$ref" in value:
                name = value["$ref"].removeprefix("#/$defs/")
                return {**expand(definitions[name]), **fields}
            return fields
        return value

    return expand(schema)


_REPORT_SPEC_SCHEMA = _inline_model_schema(ReportSpec.model_json_schema())
_ADDITIONAL_REPORTS_SCHEMA = _inline_model_schema(ADDITIONAL_REPORTS.json_schema())
_SUBMISSION_SCHEMA = {
    "type": "object",
    "required": ["tfl_id", "shell_annotation_hash"],
    "properties": {
        "tfl_id": {"type": "string"},
        "shell_annotation_hash": {"type": "string"},
        "code": {"type": "string"},
        "program_path": {"type": "string"},
        "preflight_only": {"type": "boolean", "description": "仅执行契约及静态预检，不运行沙箱、不扣额度。"},
        "report_spec": _REPORT_SPEC_SCHEMA,
        "additional_reports": _ADDITIONAL_REPORTS_SCHEMA,
    },
    "additionalProperties": False,
}


_READ_ONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
_LOCAL_STATE_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}
_READ_ONLY_TOOLS = frozenset({"tfl_status", "tfl_ars", "tfl_reference", "tfl_compare"})


def _tool_definitions(*, include_project_root: bool) -> list[dict[str, Any]]:
    def with_root(props: dict[str, Any]) -> dict[str, Any]:
        if include_project_root:
            return {
                "project_root": {
                    "type": "string",
                    "description": "研究目录路径（多研究模式可选；省略时使用当前会话已选研究或 cwd 自动发现）",
                },
                **props,
            }
        return props

    return [
        {
            "name": "tfl_project",
            "description": "查看、初始化或配置研究输入、发布目录与沙箱执行配额（status / init / configure / doctor）。四类研究输入（data/tracker/define/shell）只读。生成项目状态后锁定镜像及基础尝试次数；按表追加额度仅供人类研究方手动执行 scripts/extend_attempts.py（严禁 Agent 自行运行）。",
            "inputSchema": {
                "type": "object",
                "required": ["action"],
                "properties": with_root({
                    "action": {"type": "string", "enum": ["status", "init", "configure", "doctor"]},
                    "paths": {"type": "object", "additionalProperties": {"type": "string"}},
                    "study_id": {"type": "string"},
                    "tracker_sheet": {"type": ["string", "null"]},
                    "execution": {
                        "type": "object",
                        "properties": {
                            "image": {"type": "string"},
                            "sas_image": {"type": "string"},
                            "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 600},
                            "max_attempts": {"type": "integer", "minimum": 1, "maximum": 20},
                            "memory": {"type": "string"},
                            "cpus": {"type": "number", "minimum": 0.25, "maximum": 8},
                            "tmpfs_size": {"type": "string"},
                            "pids_limit": {"type": "integer", "minimum": 32, "maximum": 4096},
                        },
                    },
                }),
            },
        },
        {
            "name": "tfl_status",
            "description": "读取研究级持久任务进度；传入 tfl_id 时查询单表历次 Attempt 反馈，可附 attempt_id、report_id、limit、offset。",
            "inputSchema": {
                "type": "object",
                "properties": with_root({
                    "tfl_id": {"type": "string"},
                    "target_languages": {"type": "array", "minItems": 1, "uniqueItems": True,
                                         "items": {"type": "string", "enum": ["r", "sas"]}},
                    "attempt_id": {"type": "string"},
                    "report_id": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "offset": {"type": "integer", "minimum": 0},
                }),
            },
        },
        {
            "name": "tfl_preprocess",
            "description": "冻结四类输入快照并解析 Tracker、Shell DOCX、Define-XML 与 ADaM，生成输入质量报告、逐表任务、Shell JSON 与 Shell PNG。返回 changed_variables 和需重跑的 retained_approvals_requiring_rerun。输入变更时先核对哈希再传 accepted_input_revision。",
            "inputSchema": {
                "type": "object",
                "properties": with_root({
                    "accepted_input_revision": {"type": "string"},
                }),
            },
        },
        {
            "name": "tfl_task",
            "description": (
                "管理单表任务与 shell_annotation：list 列出任务；get 读取任务包（detail 默认 annotation，含稳定 row_id、treatment_context、row_draft_token，可传 variables 按需展开 Define 细节；也支持 repair / summary / full；支持图像时附 Shell PNG）；"
                "update_rows 凭 row_draft_token 分批写入逐行定义；save_shell_annotation 保存完整标注草案（传 row_draft_token 时省略 row_definitions，自动合并行草稿）。"
            ),
            "inputSchema": {
                "type": "object",
                "required": ["action"],
                "properties": with_root({
                    "action": {"type": "string", "enum": ["list", "get", "update_rows", "save_shell_annotation"]},
                    "tfl_id": {"type": "string"},
                    "detail": {"type": "string", "enum": ["annotation", "repair", "summary", "full"]},
                    "target_languages": {"type": "array", "minItems": 1, "uniqueItems": True,
                                         "items": {"type": "string", "enum": ["r", "sas"]}},
                    "variables": {"type": "array", "items": {"type": "string"}, "description": "detail=annotation 时按需展开完整 Define-XML 细节的变量名数组"},
                    "language": {"type": "string", "enum": ["r", "sas"], "description": "detail=repair 时指定要修复的语言"},
                    "include_image": {"type": "boolean", "description": "detail=get 时是否附带表壳 PNG（默认 true；重复读取建议 false）"},
                    "row_draft_token": {"type": "string", "description": "update_rows 乐观锁 token，或 save_shell_annotation 合并行草稿时使用"},
                    "rows": {"description": "update_rows 的逐行更新：{row_id: {...}} 映射或含 row_id 的对象数组"},
                    "shell_annotation": {"type": "object", "description": "按冻结 row_id 填写的标注对象。可选 analysis.qc_rules 包含 cohorts 及 cells、categories 或 records，供获批后按格、按类别或按记录复算。"},
                }),
            },
        },
        {
            "name": "tfl_confirm_shell_annotation",
            "description": "mode=review（默认）在 localhost 启动 CDISC ARS 标注审阅页，返回 WAITING_HUMAN 与 review_url 请研究方人工确认或退回；mode=approved 返回已批准表的离线 HTML 存档路径。",
            "inputSchema": {
                "type": "object",
                "properties": with_root({
                    "mode": {"type": "string", "enum": ["review", "approved"]},
                    "tfl_id": {"type": "string"},
                    "shell_annotation_hash": {"type": "string"},
                }),
            },
        },
        {
            "name": "tfl_ars",
            "description": "导出当前研究或单表的标准 CDISC ARS v1.0 ReportingEvent JSON（ARM 元数据，含分析人群、治疗分组、行分析与来源溯源），可用于审阅、互操作与后续 ARD/QC。",
            "inputSchema": {
                "type": "object",
                "properties": with_root({
                    "tfl_id": {"type": "string", "description": "省略时导出整项研究的 ReportingEvent；提供时导出单表 ARS JSON"},
                }),
            },
        },
        {
            "name": "tfl_reference",
            "description": "获取 R 或 SAS（OpenSAS 0.9.1）编程参考与模板。传 tfl_id 自动匹配表型模板，或传 family（common/demography/safety/efficacy）。",
            "inputSchema": {
                "type": "object",
                "properties": with_root({
                    "language": {"type": "string", "enum": ["r", "sas"]},
                    "tfl_id": {"type": "string"},
                    "family": {"type": "string", "enum": ["common", "demography", "safety", "efficacy"]},
                }),
            },
        },
        {
            "name": "tfl_submit_r",
            "description": "提交 R 程序进行静态检查、隔离 Docker 运行与 PDF/XPT 自动验收。code 与 program_path 二选一；推荐所有表提供 report_spec，表内分节使用 additional_reports。",
            "inputSchema": {
                **_SUBMISSION_SCHEMA,
                "properties": with_root(_SUBMISSION_SCHEMA["properties"]),
            },
        },
        {
            "name": "tfl_submit_sas",
            "description": "提交 SAS 程序及 report_spec（可选 additional_reports 分节）在 OpenSAS 容器运行并验收，发布一对 PDF 和 XPT。",
            "inputSchema": {
                **_SUBMISSION_SCHEMA,
                "required": [*_SUBMISSION_SCHEMA["required"], "report_spec"],
                "properties": with_root(_SUBMISSION_SCHEMA["properties"]),
            },
        },
        {
            "name": "tfl_submit_batch",
            "description": f"同一语言批量串行提交（1–{MAX_BATCH_SUBMISSIONS} 张表）到标准沙箱验收；单表失败继续后续表，研究级错误时余下记为 NOT_RUN。",
            "inputSchema": {
                "type": "object",
                "required": ["language", "submissions"],
                "properties": with_root({
                    "language": {"type": "string", "enum": ["r", "sas"]},
                    "submissions": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": MAX_BATCH_SUBMISSIONS,
                        "items": _SUBMISSION_SCHEMA,
                    },
                }),
            },
        },
        {
            "name": "tfl_revalidate",
            "description": "使用指定语言最近通过的程序与报告配置重新在沙箱执行并验收（如更新独立统计验收清单或重新生成产物）。",
            "inputSchema": {
                "type": "object",
                "required": ["tfl_id"],
                "properties": with_root({
                    "tfl_id": {"type": "string"},
                    "language": {"type": "string", "enum": ["r", "sas"]},
                }),
            },
        },
        {
            "name": "tfl_compare",
            "description": "只读核对当前有效的 R/SAS 分节顺序、方法、参数、标题、表头与展示 XPT。末位差异需复核。",
            "inputSchema": {"type": "object", "properties": with_root({
                "tfl_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            })},
        },
        {
            "name": "tfl_compare_pdf",
            "description": "依据展示 XPT、报告配置和 Shell 重排 R/SAS 差异，跳过待复验表。以本次选择替换 output/pdf_compare/ 中的对比稿、目录和清单。不检查原 PDF 分页、裁切或版式。须在用户确认需要对比后调用。",
            "inputSchema": {"type": "object", "properties": with_root({
                "tfl_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            })},
        },
        {
            "name": "tfl_finalize",
            "description": "自动收尾。按目标语言合并全部有效产物、核对版本及哈希，列出未完成任务和剩余额度。resume_count 非零时继续处理 resume 中的任务后重新收尾。双语自动对账。用户已要求生成对比稿时传 compare_pdf=true。不会提交或扩额。",
            "inputSchema": {"type": "object", "properties": with_root({
                "target_languages": {"type": "array", "minItems": 1, "uniqueItems": True,
                                     "items": {"type": "string", "enum": ["r", "sas"]}},
                "tfl_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "compare_pdf": {"type": "boolean"},
            })},
        },
        {
            "name": "tfl_merge_pdf",
            "description": "按 Tracker 顺序合并指定语言最近通过的单表 PDF，校验产物哈希、横版版式与独立清单，自动生成带首页 TOC、可点击目录与书签的合并稿及清单 JSON。",
            "inputSchema": {
                "type": "object",
                "properties": with_root({
                    "language": {"type": "string", "enum": ["r", "sas"]},
                    "tfl_ids": {"type": "array", "items": {"type": "string"}},
                    "require_match": {"type": "boolean", "description": "仅在双语言验收、对账均完成且无差异时合并。"},
                }),
            },
        },
    ]


def _annotated_tool_definitions(*, include_project_root: bool) -> list[dict[str, Any]]:
    tools = _tool_definitions(include_project_root=include_project_root)
    return [
        {
            **tool,
            "annotations": dict(_READ_ONLY_ANNOTATIONS if tool["name"] in _READ_ONLY_TOOLS else _LOCAL_STATE_ANNOTATIONS),
        }
        for tool in tools
    ]


def _open_browser_best_effort(url: str) -> None:
    if sys.platform == "darwin":
        cmd = ["open", url]
    elif sys.platform.startswith("win"):
        cmd = ["rundll32.exe", "url.dll,FileProtocolHandler", url]
    else:
        cmd = ["xdg-open", url]
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def _verified_shell_png(project_root: str, task_result: dict[str, Any]) -> bytes | None:
    artifacts = task_result.get("shell_artifacts")
    if not isinstance(artifacts, dict):
        return None
    picture = artifacts.get("picture")
    if not isinstance(picture, dict) or picture.get("status") != "available":
        return None
    raw_path = picture.get("path")
    expected_sha = picture.get("sha256")
    if not isinstance(raw_path, str) or not isinstance(expected_sha, str):
        return None
    root = Path(project_root).resolve()
    raw = Path(raw_path)
    if raw.is_symlink():
        return None
    raw_abs = Path(os.path.abspath(str(raw)))
    matched_base = None
    for base in (root, Path(os.path.abspath(str(project_root)))):
        try:
            matched_base = (base, raw_abs.relative_to(base).parts)
            break
        except ValueError:
            continue
    if matched_base is None or not matched_base[1]:
        return None
    cur, rel_parts = matched_base
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            return None
    pic_path = raw.resolve()
    if root not in pic_path.parents or not pic_path.is_file():
        return None
    if pic_path.stat().st_size > 10 * 1024 * 1024:
        return None
    data = pic_path.read_bytes()
    if (len(data) > 10 * 1024 * 1024
            or not data.startswith(b"\x89PNG\r\n\x1a\n")
            or hashlib.sha256(data).hexdigest() != expected_sha):
        return None
    return data


_STUDY_PLACEHOLDER_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_HARNESS_ROOT = Path(__file__).resolve().parents[1]


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    val = raw.strip().lower()
    if val in {"1", "true", "yes", "on"}:
        return True
    if val in {"0", "false", "no", "off", ""}:
        return False
    return default


def _looks_like_prepared_study(directory: Path) -> bool:
    """Conservative fallback check when a host passes an unexpanded workspace placeholder
    (e.g. ``--study ${CODEBUDDY_PROJECT_DIR}``) and spawns stdio MCP inside the study folder."""
    try:
        resolved = directory.resolve()
    except OSError:
        return False
    if not resolved.is_dir():
        return False
    if resolved in {_HARNESS_ROOT.resolve(), Path.home().resolve(), Path(resolved.anchor)}:
        return False
    if (resolved / ".tfl").is_dir():
        return True
    if (resolved / ".workbuddy" / "mcp.json").is_file() or (resolved / ".codebuddy" / "mcp.json").is_file():
        return True
    return all((resolved / sub).is_dir() for sub in ("data", "define", "shell", "tracker"))


def _resolve_locked_study_spec(raw: str | None) -> tuple[str | None, str | None]:
    """Resolve ``--study`` into ``(locked_path, unresolved_placeholder)``.

    Supports host workspace placeholders such as ``${CODEBUDDY_PROJECT_DIR}`` and
    ``${CLAUDE_PROJECT_DIR}`` so global MCP configs keep an invariant trust-approval
    hash across studies while preserving strict single-study confinement.
    """
    if raw is None:
        return None, None
    text = raw.strip()
    if not text:
        for env_key in ("CODEBUDDY_PROJECT_DIR", "CLAUDE_PROJECT_DIR", "TFL_PROJECT_ROOT"):
            val = os.environ.get(env_key, "").strip()
            if val and not _STUDY_PLACEHOLDER_RE.match(val):
                return str(Path(val).expanduser().resolve()), None
        cwd = Path.cwd()
        if _looks_like_prepared_study(cwd):
            return str(cwd.resolve()), None
        return None, "<empty --study>"
    match = _STUDY_PLACEHOLDER_RE.match(text)
    if not match:
        return str(Path(text).expanduser().resolve()), None
    var_name = match.group(1)
    candidates = [var_name]
    if var_name in {"CODEBUDDY_PROJECT_DIR", "CLAUDE_PROJECT_DIR"}:
        for alias in ("CODEBUDDY_PROJECT_DIR", "CLAUDE_PROJECT_DIR", "TFL_PROJECT_ROOT"):
            if alias not in candidates:
                candidates.append(alias)
    for cand in candidates:
        val = os.environ.get(cand, "").strip()
        if val and not _STUDY_PLACEHOLDER_RE.match(val):
            return str(Path(val).expanduser().resolve()), None
    cwd = Path.cwd()
    if _looks_like_prepared_study(cwd):
        return str(cwd.resolve()), None
    return None, text


class TflMcpServer:
    """In-process MCP JSON-RPC 2.0 server backed directly by ``harness.service``."""

    def __init__(
        self,
        *,
        locked_study: str | None = None,
        default_study: str | None = None,
        host_name: str = "mcp",
        open_browser: bool = False,
        draft_only: bool = False,
    ) -> None:
        resolved_locked, unresolved_placeholder = _resolve_locked_study_spec(locked_study)
        self.locked_study = resolved_locked
        self._unresolved_study_placeholder = unresolved_placeholder
        self.active_study: str | None = (
            self.locked_study
            or (None if self._unresolved_study_placeholder is not None else (
                (str(Path(default_study).expanduser().resolve()) if default_study else None)
                or (str(Path(os.environ["TFL_PROJECT_ROOT"]).expanduser().resolve()) if os.environ.get("TFL_PROJECT_ROOT") else None)
            ))
        )
        self.host_name = host_name
        self.open_browser = open_browser
        self.draft_only = draft_only
        self._cancel_lock = Lock()
        self._batches = {}
        self._tools = _annotated_tool_definitions(
            include_project_root=(self.locked_study is None and self._unresolved_study_placeholder is None)
        )

        if draft_only:
            self._tools = [tool for tool in self._tools if tool["name"] in _READ_ONLY_TOOLS | {"tfl_project", "tfl_task"}]

    def _register_batch(self, message):
        if not isinstance(message, dict) or message.get("method") != "tools/call":
            return None
        params = message.get("params")
        key = message.get("id")
        if not isinstance(params, dict) or params.get("name") != "tfl_submit_batch" or not isinstance(key, (str, int)):
            return None
        with self._cancel_lock:
            return self._batches.setdefault(key, Event())

    def close(self) -> None:
        return None

    def _resolve_project_root(self, args: dict[str, Any]) -> str:
        if self._unresolved_study_placeholder is not None:
            raise HarnessError(
                "PROJECT_SCOPE",
                f"当前 MCP 实例处于单研究锁定模式，但宿主尚未展开工作区变量 {self._unresolved_study_placeholder}。"
                "请在宿主中打开目标研究目录并新建会话后重试。",
            )
        requested = args.get("project_root")
        if self.locked_study is not None:
            if requested is not None:
                resolved = str(Path(str(requested)).expanduser().resolve())
                if resolved != self.locked_study:
                    raise HarnessError("PROJECT_SCOPE", f"当前 MCP 实例已锁定研究目录 {self.locked_study}，不可切换到其他目录。")
            return self.locked_study
        if isinstance(requested, str) and requested.strip():
            return str(Path(requested).expanduser().resolve())
        if self.active_study:
            return self.active_study
        return str(discover(os.getcwd()))

    def _host_context(self) -> dict[str, Any]:
        ctx: dict[str, Any] = {"host": self.host_name, "adapter_version": SERVER_VERSION, "transport": "mcp-stdio"}
        host = self.host_name.lower()
        variable = {
            "opencode": "OPENCODE_SESSION_ID",
            "codex": "CODEX_THREAD_ID",
            "codex-cli": "CODEX_THREAD_ID",
            "codex-desktop": "CODEX_THREAD_ID",
            "claude": "CLAUDE_CODE_SESSION_ID",
            "claude-code": "CLAUDE_CODE_SESSION_ID",
            "kimi": "KIMI_SESSION_ID",
            "gemini-cli": "GEMINI_SESSION_ID",
            "antigravity": "ANTIGRAVITY_CONVERSATION_ID",
            "workbuddy": "WORKBUDDY_SESSION_ID",
            "codebuddy": "CODEBUDDY_SESSION_ID",
            "cursor": "CURSOR_SESSION_ID",
            "vscode-copilot": "COPILOT_SESSION_ID",
        }.get(host)
        session = os.environ.get("TFL_HOST_SESSION_ID") or (os.environ.get(variable) if variable else None)
        if session:
            ctx["host_session_id"] = session
        for field in ("agent_id", "parent_session_id"):
            if value := os.environ.get("TFL_" + field.upper()):
                ctx[field] = value
        if model := resolve_author_model():
            ctx["model"] = model
        return ctx

    def _call_core(self, project_root: str, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        return cli_handle({
            "project_root": project_root,
            "terminology": "shell_annotation",
            "operation": operation,
            "payload": payload,
        })

    def _tool_result(self, response: dict[str, Any], *, compact_json: bool = False, extra_content: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        text = json.dumps(response, ensure_ascii=False, indent=None if compact_json else 2, allow_nan=False)
        content: list[dict[str, Any]] = [{"type": "text", "text": text}]
        if extra_content:
            content.extend(extra_content)
        return {"content": content, "isError": not bool(response.get("ok"))}

    def call_tool(self, name: str, raw_args: Any, *, cancel=None) -> dict[str, Any]:
        args = dict(raw_args) if isinstance(raw_args, dict) else {}
        try:
            project_root = self._resolve_project_root(args)
        except HarnessError as exc:
            return self._tool_result({"ok": False, "error": {"code": exc.code, "message": exc.message, **exc.details}})
        args.pop("project_root", None)
        if self.draft_only and not (name in _READ_ONLY_TOOLS
            or (name == "tfl_project" and args.get("action", "status") == "status")
            or (name == "tfl_task" and args.get("action") in ("get", "list"))):
            return self._tool_result({"ok": False, "error": {"code": "DRAFT_ONLY", "message": "起草角色不可提交或修改研究状态。"}})

        if name == "tfl_project":
            action = args.get("action")
            op = "init" if action == "configure" else str(action or "")
            if op not in {"status", "init", "doctor"}:
                return self._tool_result({"ok": False, "error": {"code": "INVALID_REQUEST", "message": "tfl_project.action 必须为 status / init / configure / doctor。"}})
            if op == "init" and os.environ.get("TFL_LOCK_INPUTS") == "1":
                return self._tool_result({"ok": False, "error": {"code": "INPUTS_LOCKED",
                    "message": "隔离期间不能修改项目配置，请由研究方在启动前准备好研究目录。"}})
            payload = {k: v for k, v in args.items() if k != "action"}
            resp = self._call_core(project_root, op, payload)
            if resp.get("ok") and isinstance(resp.get("result"), dict):
                if self.locked_study is not None:
                    resp["result"]["locked_study"] = self.locked_study
                else:
                    self.active_study = resp["result"].get("project_root") or project_root
            return self._tool_result(resp)

        if name == "tfl_status":
            op = "attempts" if args.get("tfl_id") else "status"
            payload = {"limit": 10, **args} if op == "attempts" and "attempt_id" not in args else args
            resp = self._call_core(project_root, op, payload)
            if resp.get("ok") and self.locked_study is not None and isinstance(resp.get("result"), dict):
                resp["result"]["locked_study"] = self.locked_study
            return self._tool_result(resp)

        if name == "tfl_preprocess":
            return self._tool_result(self._call_core(project_root, "preprocess", {**args, "require_revision": True}))

        if name == "tfl_task":
            action = args.get("action")
            if action == "list":
                return self._tool_result(self._call_core(project_root, "tasks", {"target_languages": args.get("target_languages")}))
            if action == "get":
                include_image = args.get("include_image", True)
                detail = args.get("detail", "annotation")
                payload = {k: v for k, v in args.items() if k not in {"action", "include_image"}}
                payload["detail"] = detail
                payload["host_context"] = self._host_context()
                resp = self._call_core(project_root, "get-task", payload)
                extra: list[dict[str, Any]] = []
                if resp.get("ok") and include_image is not False and detail != "repair":
                    png = _verified_shell_png(project_root, resp["result"])
                    if png:
                        extra.append({
                            "type": "image",
                            "data": base64.b64encode(png).decode("ascii"),
                            "mimeType": "image/png",
                        })
                return self._tool_result(resp, compact_json=(detail in {"summary", "annotation"}), extra_content=extra)
            if action == "update_rows":
                payload = {k: v for k, v in args.items() if k != "action"}
                return self._tool_result(self._call_core(project_root, "update-rows", payload))
            if action == "save_shell_annotation":
                payload = {
                    k: v for k, v in args.items()
                    if k != "action" and not (k == "row_draft_token" and v == "")
                }
                return self._tool_result(self._call_core(project_root, "save-shell-annotation", payload))
            return self._tool_result({"ok": False, "error": {"code": "INVALID_REQUEST", "message": f"不支持的 tfl_task action: {action}"}})

        if name == "tfl_confirm_shell_annotation":
            mode = args.get("mode", "review")
            if mode == "approved":
                payload = {
                    k: v for k, v in args.items()
                    if k != "mode" and not (k == "tfl_id" and v == "")
                }
                return self._tool_result(self._call_core(project_root, "approved-archives", payload))
            if mode != "review":
                return self._tool_result({"ok": False, "error": {"code": "INVALID_REQUEST", "message": "mode 必须为 review 或 approved。"}})
            try:
                project = Project(project_root)
                review_args = {
                    k: v for k, v in args.items()
                    if k != "mode" and not (k == "tfl_id" and v == "")
                }
                info = start_detached_review_server(project, review_args)
                if self.open_browser and info.get("review_url"):
                    _open_browser_best_effort(info["review_url"])
                return self._tool_result({"ok": True, "result": info})
            except HarnessError as exc:
                return self._tool_result({"ok": False, "error": {"code": exc.code, "message": exc.message, **exc.details}})
            except OSError as exc:
                return self._tool_result({"ok": False, "error": {"code": "REVIEW_UNAVAILABLE", "message": str(exc)}})

        if name == "tfl_ars":
            return self._tool_result(self._call_core(project_root, "ars", args))

        if name == "tfl_reference":
            return self._tool_result(self._call_core(project_root, "reference", args))

        if name == "tfl_submit_r":
            payload = {**args, "language": "r", "compact": True, "host_context": self._host_context()}
            return self._tool_result(self._call_core(project_root, "submit", payload))

        if name == "tfl_submit_sas":
            payload = {**args, "language": "sas", "compact": True, "host_context": self._host_context()}
            return self._tool_result(self._call_core(project_root, "submit", payload))

        if name == "tfl_submit_batch":
            language = args.get("language")
            submissions = coerce_json_value(args.get("submissions"), list)
            if language not in {"r", "sas"}:
                return self._tool_result({"ok": False, "error": {"code": "LANGUAGE_INVALID", "message": "language 必须为 r 或 sas。"}})
            if not isinstance(submissions, list) or not 1 <= len(submissions) <= MAX_BATCH_SUBMISSIONS:
                return self._tool_result({"ok": False, "error": {"code": "INVALID_REQUEST", "message": f"submissions 必须是 1–{MAX_BATCH_SUBMISSIONS} 项的数组。"}})
            results: list[dict[str, Any]] = []
            stopped_reason: dict[str, Any] | None = None
            seen_ids: set[str] = set()
            batch_id = uuid4().hex
            for item in submissions:
                if cancel is not None and cancel.is_set():
                    stopped_reason = {"code": "CANCELLED", "message": "已取消批量提交，未启动的表保留额度。"}
                if not isinstance(item, dict) or not isinstance(item.get("tfl_id"), str) or not item["tfl_id"].strip():
                    results.append({"tfl_id": None, "status": "INVALID_SUBMISSION", "error": {"code": "INVALID_REQUEST", "message": "每项提交必须包含 tfl_id。"}})
                    continue
                tid = item["tfl_id"]
                if tid in seen_ids:
                    results.append({"tfl_id": tid, "status": "DUPLICATE_IN_BATCH", "error": {"code": "DUPLICATE_SUBMISSION", "message": f"同一批次中重复提交 {tid}。"}})
                    continue
                seen_ids.add(tid)
                if stopped_reason is not None:
                    results.append({"tfl_id": tid, "status": "NOT_RUN", "reason": stopped_reason})
                    continue
                resp = self._call_core(project_root, "submit", {**item, "language": language, "compact": True, "host_context": {**self._host_context(), "batch_id": batch_id}})
                if resp.get("ok"):
                    r = resp["result"]
                    issues = [issue for stage in ("static", "output_check")
                              for issue in (r.get(stage) or {}).get("issues", [])]
                    run = r.get("run") or {}
                    for field in ("errors", "critical_warnings", "warnings"):
                        for message in run.get(field) or []:
                            issues.append({"check": field, "severity": "warning" if field == "warnings" else "error",
                                           "message": message})
                    if r.get("error"):
                        issues.append({**r["error"], "severity": "error"})
                        if r["error"].get("code") in _STUDY_STOP_CODES:
                            stopped_reason = r["error"]
                    issues.sort(key=lambda issue: issue.get("severity") != "error")
                    results.append({
                        "issues": issues[:4],
                        "additional_issues": issues[4:20],
                        "issue_count": len(issues),
                        "checks": r.get("checks"),
                        "diagnostics": run.get("diagnostics", []),
                        "tfl_id": tid,
                        "status": r.get("status"),
                        "attempt_id": r.get("attempt_id"),
                        "failure_stage": r.get("failure_stage"),
                        "validated_attempt": r.get("validated_attempt"),
                        "remaining_attempts": r.get("remaining_attempts"),
                        "deduplicated": r.get("deduplicated", False),
                        "next_action": r.get("next_action"),
                    })
                else:
                    err = resp.get("error", {})
                    results.append({"tfl_id": tid, "status": "ERROR", "error": err})
                    if err.get("code") in _STUDY_STOP_CODES:
                        stopped_reason = err
            passed = sum(1 for r in results if r.get("status") == "AUTO_VALIDATED")
            preflight = sum(1 for r in results if r.get("status") == "PREFLIGHT_PASSED")
            not_run = sum(1 for r in results if r.get("status") == "NOT_RUN")
            return self._tool_result({
                "ok": True,
                "result": {
                    "language": language,
                    "batch_id": batch_id,
                    "total": len(results),
                    "passed": passed,
                    "preflight_passed": preflight,
                    "not_run": not_run,
                    "failed": len(results) - passed - preflight - not_run,
                    "stopped_reason": stopped_reason,
                    "results": results,
                },
            }, compact_json=True)

        if name == "tfl_revalidate":
            payload = {**args, "compact": True, "host_context": self._host_context()}
            return self._tool_result(self._call_core(project_root, "revalidate", payload))

        if name == "tfl_compare":
            return self._tool_result(self._call_core(project_root, "compare", args))

        if name == "tfl_compare_pdf":
            return self._tool_result(self._call_core(project_root, "compare-pdf", args))

        if name == "tfl_finalize":
            return self._tool_result(self._call_core(project_root, "finalize", args), compact_json=True)

        if name == "tfl_merge_pdf":
            return self._tool_result(self._call_core(project_root, "merge", args))

        return self._tool_result({"ok": False, "error": {"code": "UNKNOWN_TOOL", "message": f"未知工具：{name}"}})

    def handle_jsonrpc(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 request/notification dict and return response dict (or None for notifications)."""
        if not isinstance(message, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        req_id = message.get("id")
        method = message.get("method")
        params = message.get("params") or {}

        # Notifications have no id (or explicit notifications/* prefix)
        is_notification = "id" not in message

        if method == "initialize":
            client_version = params.get("protocolVersion") if isinstance(params, dict) else None
            protocol = client_version if client_version in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[1]
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": protocol,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                    "instructions": (
                        "TFL Agent Harness (Unified Multi-Agent Core). STRICT SINGLE-STUDY CONFINEMENT: operate ONLY inside the active study directory; "
                        "NEVER list/read parent or sibling study directories, NEVER copy annotations/code across studies, NEVER read raw data/ files via bash/python, "
                        "and NEVER invoke harness.cli directly to bypass MCP. On workflow start without explicit table scope, call tfl_project(status) & tfl_status(), "
                        "verify project_root matches current workspace, report status, and STOP to ask the user what to do next before running init/preprocess/annotation."
                    ),
                },
            }

        if method == "notifications/cancelled" and isinstance(params, dict):
            key = params.get("requestId")
            with self._cancel_lock:
                if isinstance(key, (int, str)) and key in self._batches:
                    self._batches[key].set()
            return None
        if method == "notifications/initialized":
            return None

        if method == "ping":
            return None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self._tools}}

        if method == "tools/call":
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return None if is_notification else {
                    "jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "tools/call requires string 'name'"},
                }
            cancel = self._register_batch(message)
            try:
                result = self.call_tool(params["name"], params.get("arguments"), cancel=cancel)
            finally:
                if cancel is not None:
                    with self._cancel_lock:
                        self._batches.pop(req_id, None)
            return None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": result}

        if is_notification:
            return None
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }


def _read_message(stream) -> tuple[dict[str, Any] | None, bool]:
    """Read one JSON-RPC message supporting both newline-delimited JSON (MCP stdio) and Content-Length framing."""
    while True:
        line = stream.readline()
        if not line:
            return None, False
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith(b"content-length:"):
            length = int(stripped.split(b":", 1)[1].strip())
            if not 0 <= length <= 32 * 1024 * 1024:
                raise ValueError("Invalid MCP Content-Length")
            # Consume remaining headers until blank line
            while True:
                hdr = stream.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = stream.read(length)
            return json.loads(body.decode("utf-8")), True
        return json.loads(stripped.decode("utf-8")), False


def _write_message(stream, payload: dict[str, Any], *, framed: bool) -> None:
    encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if framed:
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stream.write(header + encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


def serve_stdio(server: TflMcpServer) -> int:
    stdin_bin = sys.stdin.buffer
    stdout_bin = sys.stdout.buffer
    # One serial worker owns the study. The reader can signal cancellation even
    # while the current sandbox is finishing. Never interrupt publication mid-table.
    def dispatch_message(message, framed):
        try:
            with contextlib.redirect_stdout(sys.stderr):
                response = server.handle_jsonrpc(message)
        except Exception as exc:
            response = {"jsonrpc": "2.0", "id": message.get("id") if isinstance(message, dict) else None,
                        "error": {"code": -32603, "message": type(exc).__name__}}
        if response is not None:
            _write_message(stdout_bin, response, framed=framed)
    try:
        with ThreadPoolExecutor(max_workers=1) as worker:
            while True:
                try:
                    message, framed = _read_message(stdin_bin)
                except (ValueError, UnicodeDecodeError) as exc:
                    worker.submit(_write_message, stdout_bin, {"jsonrpc": "2.0", "id": None,
                                  "error": {"code": -32700, "message": f"Parse error: {exc}"}}, framed=False)
                    continue
                if message is None:
                    break
                if isinstance(message, dict) and message.get("method") == "notifications/cancelled":
                    server.handle_jsonrpc(message)
                else:
                    server._register_batch(message)
                    worker.submit(dispatch_message, message, framed)
    except KeyboardInterrupt:
        pass
    finally:
        server.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TFL Agent Harness unified MCP stdio server")
    parser.add_argument("--study", help="锁定单个研究目录（如 Codex Desktop 单研究模式）")
    parser.add_argument("--default-study", help="多研究模式下的默认研究目录")
    parser.add_argument("--host", default=os.environ.get("TFL_MCP_HOST", "mcp"), help="宿主标识（写入 host_context）")
    parser.add_argument("--open-browser", action="store_true", default=_env_flag("TFL_OPEN_BROWSER", False),
                        help="启动审阅页时自动尝试打开系统浏览器（亦可通过环境变量 TFL_OPEN_BROWSER=1/0 控制）")
    parser.add_argument("--draft-only", action="store_true", help="子 Agent 仅可查询，不可提交、审批或合并")
    args = parser.parse_args(argv)
    if channel := os.environ.get("TFL_STDIO_SOCKET"):
        if args.draft_only or not args.study or str(Path(args.study).resolve()) != os.environ.get("TFL_SOCKET_STUDY"):
            parser.error("隔离连接必须使用本次启动的研究和权限。")
        from .isolated_host import relay
        return relay(channel)
    server = TflMcpServer(
        locked_study=args.study,
        default_study=args.default_study,
        host_name=args.host,
        open_browser=args.open_browser, draft_only=args.draft_only,
    )
    return serve_stdio(server)


if __name__ == "__main__":
    raise SystemExit(main())
