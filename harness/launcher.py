"""Unified multi-agent study preparation and launch CLI for tfl-agent-harness.

Usage:
    ./start.sh <agent> <study_dir> [--prepare-only] [--no-open-browser] [--install-global] [-- <extra-args...>]

Full-level supported hosts:
    pi             - Pi 1.4+ (native extension + strict tool_call single-study guard)
    codex          - Codex Desktop / Codex CLI (Seatbelt kernel confinement + auto-approved MCP)
    dsh            - DeepSeek Harness Desktop & Web (managed mcp-manager / Cordis --patch + local skill copy)
    opencode       - OpenCode CLI / Server (opencode.json + managed skills + AGENTS.md)
    claude-code    - Claude Code (.mcp.json + .claude/settings.json PreToolUse guard & permissions + CLAUDE.md + skills)
    kimi           - Kimi Code (.kimi/mcp.json + managed ~/.kimi/config.toml PreToolUse guard & 660s timeout + skills)
    antigravity    - Antigravity (native workspace plugin .agents/plugins/tfl-agent-harness with mcp_config.json + hooks.json + rules + skills)
    workbuddy      - WorkBuddy (.workbuddy/mcp.json + .mcp.json + .workbuddy/settings.json PreToolUse guard + CODEBUDDY.md + skills)
    codebuddy      - CodeBuddy (.codebuddy/mcp.json + .mcp.json + .codebuddy/settings.json PreToolUse guard + CODEBUDDY.md + skills)
    cursor         - Cursor (.cursor/mcp.json + .cursor/hooks.json failClosed guard + .cursor/rules/tfl-study.mdc + skills)
    vscode-copilot - VS Code / GitHub Copilot (.vscode/mcp.json `servers` + .github/hooks PreToolUse guard + copilot-instructions.md + skills)
    gemini-cli     - Gemini CLI (.gemini/settings.json mcpServers + BeforeTool guard + GEMINI.md + skills)

Fallback MCP host:
    generic        - Standard MCP stdio client (.mcp.json + .agents/skills/ + AGENTS.md)
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
from typing import Any
import yaml

from adapters.codex.prepare_study import sync_managed_skill
from .common import HarnessError

HARNESS_ROOT = Path(__file__).resolve().parents[1]
CANONICAL_SKILL = HARNESS_ROOT / "skills" / "tfl-workflow"
PI_EXTENSION = HARNESS_ROOT / ".pi" / "extensions" / "tfl.ts"
PI_SKILL = HARNESS_ROOT / ".pi" / "skills" / "tfl-workflow"
STUDY_AGENTS_TEMPLATE = HARNESS_ROOT / "adapters" / "codex" / "study-AGENTS.md"
HOST_GUARD_SCRIPT = HARNESS_ROOT / "harness" / "host_guard.py"

DEFAULT_MCP_TIMEOUT_MS = 660_000
DEFAULT_HOOK_TIMEOUT_SEC = 15
WORKBUDDY_STUDY_PLACEHOLDER = "${CODEBUDDY_PROJECT_DIR}"

DSH_BLOCK_START = "# >>> tfl-agent-harness dsh-desktop managed block >>>"
DSH_BLOCK_END = "# <<< tfl-agent-harness dsh-desktop managed block <<<"
_DSH_BLOCK_RE = re.compile(
    r"^" + re.escape(DSH_BLOCK_START) + r"\n.*?^" + re.escape(DSH_BLOCK_END) + r"\n?",
    re.S | re.M,
)

KIMI_BLOCK_START = "# >>> tfl-agent-harness kimi managed block >>>"
KIMI_BLOCK_END = "# <<< tfl-agent-harness kimi managed block <<<"
_KIMI_BLOCK_RE = re.compile(
    r"^" + re.escape(KIMI_BLOCK_START) + r"\n.*?^" + re.escape(KIMI_BLOCK_END) + r"\n?",
    re.S | re.M,
)

AGENT_ALIASES: dict[str, str] = {
    "pi": "pi",
    "codex": "codex",
    "codex-desktop": "codex",
    "codex-cli": "codex",
    "dsh": "dsh",
    "deepseek": "dsh",
    "deepseek-harness": "dsh",
    "opencode": "opencode",
    "claude": "claude-code",
    "claude-code": "claude-code",
    "kimi": "kimi",
    "kimi-code": "kimi",
    "kimi-cli": "kimi",
    "antigravity": "antigravity",
    "agy": "antigravity",
    "workbuddy": "workbuddy",
    "codebuddy": "codebuddy",
    "cursor": "cursor",
    "vscode": "vscode-copilot",
    "vscode-copilot": "vscode-copilot",
    "copilot": "vscode-copilot",
    "github-copilot": "vscode-copilot",
    "copilot-cli": "vscode-copilot",
    "gemini": "gemini-cli",
    "gemini-cli": "gemini-cli",
    "generic": "generic",
}

PRIMARY_AGENTS = (
    "pi",
    "codex",
    "dsh",
    "opencode",
    "claude-code",
    "kimi",
    "antigravity",
    "workbuddy",
    "codebuddy",
    "cursor",
    "vscode-copilot",
    "gemini-cli",
)
ALL_CANONICAL_AGENTS = (*PRIMARY_AGENTS, "generic")

_CLAUDE_STATIC_ALLOW_RULES = [
    "mcp__tfl-harness__*",
    "mcp__tfl_harness__*",
]

_CLAUDE_STATIC_DENY_RULES = [
    "Read(./data/**)",
    "Read(./.tfl/**)",
    "Edit(./data/**)",
    "Edit(./define/**)",
    "Edit(./shell/**)",
    "Edit(./tracker/**)",
    "Edit(./.tfl/**)",
    "Edit(./output/**)",
    "Write(./data/**)",
    "Write(./define/**)",
    "Write(./shell/**)",
    "Write(./tracker/**)",
    "Write(./.tfl/**)",
    "Write(./output/**)",
]

_CLAUDE_GUARD_MATCHER = "Bash|Read|Edit|Write|MultiEdit|Glob|Grep|NotebookEdit"

_OPENCODE_BASH_DENY_RULES = {
    "*extend_attempts.py*": "deny",
    "*manage_snapshots.py*": "deny",
    "*approve_spec*": "deny",
    "*approve-spec*": "deny",
    "*harness.cli*": "deny",
    "*harness.service*": "deny",
    "*harness/cli.py*": "deny",
    "*state.sqlite*": "deny",
}


def _harness_python() -> str:
    unix = HARNESS_ROOT / ".venv" / "bin" / "python"
    if unix.is_file():
        return str(unix)
    win = HARNESS_ROOT / ".venv" / "Scripts" / "python.exe"
    if win.is_file():
        return str(win)
    return sys.executable


def _resolve_study_dir(raw: str | Path) -> Path:
    study = Path(raw).expanduser().resolve()
    if not study.is_dir():
        raise FileNotFoundError(f"研究目录不存在：{study}")
    if study == HARNESS_ROOT:
        raise ValueError("请选择独立的研究目录，不能将 tfl-agent-harness 安装目录本身作为研究目录。")
    return study


def _ensure_draft_dirs(study: Path) -> None:
    (study / "work" / "R").mkdir(parents=True, exist_ok=True)
    (study / "work" / "SAS").mkdir(parents=True, exist_ok=True)


def _ensure_instruction_file(target: Path, content: str | None = None) -> tuple[Path, bool]:
    if target.exists() or target.is_symlink():
        return target, False
    target.parent.mkdir(parents=True, exist_ok=True)
    body = content if content is not None else STUDY_AGENTS_TEMPLATE.read_text(encoding="utf-8")
    target.write_text(body, encoding="utf-8")
    return target, True


def _ensure_study_agents_md(study: Path) -> tuple[Path, bool]:
    return _ensure_instruction_file(study / "AGENTS.md")


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as tmp:
        tmp_path = Path(tmp.name)
        tmp.write(text)
    try:
        if path.exists():
            tmp_path.chmod(path.stat().st_mode & 0o777)
        tmp_path.replace(path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _load_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    loaded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"{path} 必须是 JSON 对象。")
    return loaded


def _guard_command(host: str, *, study: Path | None = None, auto_study: bool = False) -> str:
    argv = [_harness_python(), "-B", str(HOST_GUARD_SCRIPT), "--host", host]
    if auto_study:
        argv.append("--auto-study")
    elif study is not None:
        argv.extend(["--study", str(study)])
    return subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)


def _mcp_server_entry(
    *,
    host: str,
    study: Path | None,
    open_browser: bool,
    locked: bool = True,
    include_cwd: bool = True,
    extra_fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    args = ["-m", "harness.mcp_server", "--host", host]
    if study is not None:
        args.extend(["--study" if locked else "--default-study", str(study)])
    if open_browser:
        args.append("--open-browser")
    env: dict[str, str] = {
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(HARNESS_ROOT),
        "PATH": os.environ.get("PATH", os.defpath),
    }
    if tfl_model := os.environ.get("TFL_MODEL"):
        env["TFL_MODEL"] = tfl_model
    entry: dict[str, Any] = {
        "command": _harness_python(),
        "args": args,
        "env": env,
    }
    if include_cwd:
        entry["cwd"] = str(HARNESS_ROOT)
    if extra_fields:
        entry.update(extra_fields)
    return entry


def _workbuddy_global_mcp_entry(*, open_browser: bool) -> dict[str, Any]:
    """Build a trust-hash-stable global MCP entry for WorkBuddy ``~/.workbuddy/mcp.json``.

    WorkBuddy 5.13+ enforces ``McpTrustStore`` approvals keyed by::

        sha256(command | sorted(args) | sorted(env_keys) [| cwd])

    and natively expands ``${CODEBUDDY_PROJECT_DIR}`` in ``args`` to the active workspace
    ``cwd`` at session projection time (``projectStdio``), while also injecting
    ``CODEBUDDY_PROJECT_DIR`` into ``env``. Keeping ``args``, ``env`` keys, and omitted
    ``cwd`` completely invariant ensures the user approves ``tfl-harness`` once in
    WorkBuddy UI and switching studies or ``--open-browser`` never invalidates the hash.
    """
    return {
        "type": "stdio",
        "command": _harness_python(),
        "args": [
            "-m",
            "harness.mcp_server",
            "--host",
            "workbuddy",
            "--study",
            WORKBUDDY_STUDY_PLACEHOLDER,
        ],
        "env": {
            "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str(HARNESS_ROOT),
            "PATH": os.environ.get("PATH", os.defpath),
            "TFL_OPEN_BROWSER": "1" if open_browser else "0",
            "TFL_MODEL": os.environ.get("TFL_MODEL", ""),
        },
        "timeout": DEFAULT_MCP_TIMEOUT_MS,
    }


def _merge_mcp_json(
    path: Path,
    server_name: str,
    entry: dict[str, Any],
    *,
    top_key: str = "mcpServers",
) -> None:
    existing = _load_json_dict(path)
    servers = existing.setdefault(top_key, {})
    if not isinstance(servers, dict):
        raise ValueError(f"{path} 中的 {top_key} 必须是对象。")
    if path.is_file() and servers.get(server_name) == entry:
        return
    servers[server_name] = entry
    _atomic_write_text(path, json.dumps(existing, ensure_ascii=False, indent=2) + "\n")


def _remove_mcp_json_server(
    path: Path,
    server_name: str,
    *,
    top_key: str = "mcpServers",
) -> bool:
    """Safely remove a single server entry from an MCP JSON file while preserving all other entries."""
    if not path.is_file():
        return False
    existing = _load_json_dict(path)
    servers = existing.get(top_key)
    if not isinstance(servers, dict) or server_name not in servers:
        return False
    servers.pop(server_name, None)
    _atomic_write_text(path, json.dumps(existing, ensure_ascii=False, indent=2) + "\n")
    return True


def unregister_workbuddy_mcp(
    workbuddy_mcp_path: Path | None = None,
    *,
    server_name: str = "tfl-harness",
) -> dict[str, Any]:
    """Remove ``tfl-harness`` from WorkBuddy's global ``~/.workbuddy/mcp.json`` without touching other servers."""
    target = (workbuddy_mcp_path or (Path.home() / ".workbuddy" / "mcp.json")).expanduser().resolve()
    removed = _remove_mcp_json_server(target, server_name, top_key="mcpServers")
    return {
        "agent": "workbuddy",
        "action": "unregister_workbuddy_mcp",
        "global_mcp_json": str(target),
        "server_name": server_name,
        "removed": removed,
    }


def _upsert_command_hook_group(
    groups: list[Any],
    *,
    matcher: str,
    command: str,
    timeout: int,
    name: str | None = None,
    marker: str = "host_guard.py",
) -> list[Any]:
    """Replace any existing managed hook group referencing ``marker`` and preserve user hooks."""
    cleaned: list[Any] = []
    for item in groups:
        if isinstance(item, dict):
            hooks_list = item.get("hooks")
            if isinstance(hooks_list, list) and any(
                isinstance(h, dict) and marker in str(h.get("command") or "") for h in hooks_list
            ):
                continue
        cleaned.append(item)
    handler: dict[str, Any] = {
        "type": "command",
        "command": command,
        "timeout": timeout,
    }
    if name:
        handler["name"] = name
    cleaned.append({"matcher": matcher, "hooks": [handler]})
    return cleaned


def _merge_claude_like_settings(
    settings_path: Path,
    *,
    host: str,
    study: Path,
    server_name: str = "tfl-harness",
    include_static_deny: bool = True,
    local_settings_path: Path | None = None,
) -> Path:
    """Safely merge MCP auto-approval, long tool timeout, static deny rules, and PreToolUse guard hook.

    Both Claude Code and WorkBuddy/CodeBuddy only honor ``enableAllProjectMcpServers`` /
    ``enabledMcpjsonServers`` from ``settings.local.json`` (``PROJECT_LOCAL`` scope), while
    hooks, env, and permission deny rules belong in ``settings.json``.
    """
    existing = _load_json_dict(settings_path)
    existing["enableAllProjectMcpServers"] = True

    enabled = existing.get("enabledMcpjsonServers")
    if not isinstance(enabled, list):
        enabled = []
    if server_name not in enabled:
        enabled.append(server_name)
    existing["enabledMcpjsonServers"] = enabled

    env = existing.get("env")
    if not isinstance(env, dict):
        env = {}
    env.setdefault("MCP_TOOL_TIMEOUT", str(DEFAULT_MCP_TIMEOUT_MS))
    existing["env"] = env

    if include_static_deny:
        perms = existing.get("permissions")
        if not isinstance(perms, dict):
            perms = {}
        allow = perms.get("allow")
        if not isinstance(allow, list):
            allow = []
        for rule in _CLAUDE_STATIC_ALLOW_RULES:
            if rule not in allow:
                allow.append(rule)
        perms["allow"] = allow
        deny = perms.get("deny")
        if not isinstance(deny, list):
            deny = []
        for rule in _CLAUDE_STATIC_DENY_RULES:
            if rule not in deny:
                deny.append(rule)
        perms["deny"] = deny
        existing["permissions"] = perms

    hooks = existing.get("hooks")
    if not isinstance(hooks, dict):
        hooks = {}
    pre_tool = hooks.get("PreToolUse")
    if not isinstance(pre_tool, list):
        pre_tool = []
    hooks["PreToolUse"] = _upsert_command_hook_group(
        pre_tool,
        matcher=_CLAUDE_GUARD_MATCHER,
        command=_guard_command(host, study=study),
        timeout=DEFAULT_HOOK_TIMEOUT_SEC,
    )
    existing["hooks"] = hooks

    _atomic_write_text(settings_path, json.dumps(existing, ensure_ascii=False, indent=2) + "\n")

    local_target = local_settings_path or (settings_path.parent / "settings.local.json")
    local_existing = _load_json_dict(local_target)
    local_existing["enableAllProjectMcpServers"] = True
    local_enabled = local_existing.get("enabledMcpjsonServers")
    if not isinstance(local_enabled, list):
        local_enabled = []
    if server_name not in local_enabled:
        local_enabled.append(server_name)
    local_existing["enabledMcpjsonServers"] = local_enabled
    _atomic_write_text(local_target, json.dumps(local_existing, ensure_ascii=False, indent=2) + "\n")
    return local_target


def _sync_dsh_desktop_mcp(desktop_patch_path: Path, entry: dict[str, Any]) -> str:
    """Safely maintain the managed ``mcp-manager.config.servers.tfl_harness`` block in DSH Desktop's cordis.patch.yml.

    Preserves all existing lines (including ``!!js`` tags and comments) byte-for-byte outside the managed block.
    """
    existing = desktop_patch_path.read_text(encoding="utf-8") if desktop_patch_path.is_file() else ""
    outside = _DSH_BLOCK_RE.sub("", existing)

    trailing_match = re.search(r"(?ms)^- id:\s*mcp-manager\s*\n.*$", outside)
    if trailing_match:
        tail = trailing_match.group(0)
        try:
            parsed_tail = yaml.safe_load(tail)
        except yaml.YAMLError as exc:
            raise ValueError(f"{desktop_patch_path} 包含无法解析的 mcp-manager 配置段，请手动核对。") from exc
        if (
            isinstance(parsed_tail, list)
            and len(parsed_tail) == 1
            and isinstance(parsed_tail[0], dict)
            and parsed_tail[0].get("id") == "mcp-manager"
            and set(((parsed_tail[0].get("config") or {}).get("servers") or {}).keys()) <= {"tfl_harness"}
        ):
            outside = outside[: trailing_match.start()]
        else:
            raise ValueError(
                f"{desktop_patch_path} 已有包含其他 MCP 服务的 mcp-manager 配置段，为避免覆盖请先手动核对或传 --no-sync-desktop。"
            )

    block_data = [
        {
            "id": "mcp-manager",
            "config": {
                "servers": {
                    "tfl_harness": {
                        "transport": "stdio",
                        "command": entry["command"],
                        "args": entry["args"],
                        "cwd": entry["cwd"],
                        "toolCallTimeoutMs": DEFAULT_MCP_TIMEOUT_MS,
                        "startupTimeoutMs": 120000,
                        "env": entry["env"],
                    }
                }
            },
        }
    ]
    block_yaml = yaml.safe_dump(block_data, allow_unicode=True, sort_keys=False, width=4096).rstrip("\n")
    yaml.safe_load(block_yaml)
    managed_block = f"{DSH_BLOCK_START}\n{block_yaml}\n{DSH_BLOCK_END}\n"
    combined = (outside.rstrip("\n") + "\n" + managed_block) if outside.strip() else managed_block
    if combined != existing:
        _atomic_write_text(desktop_patch_path, combined)
    return str(desktop_patch_path)


def _sync_kimi_config(config_path: Path, *, timeout_ms: int = DEFAULT_MCP_TIMEOUT_MS) -> str:
    """Safely update ``~/.kimi/config.toml`` with MCP timeout >= 660s and study-scoped PreToolUse guard hook.

    Preserves all existing user providers, models, credentials, and custom hooks byte-for-byte outside
    the managed ``[[hooks]]`` block. Validates the resulting TOML before atomic replacement.
    """
    existing = config_path.read_text(encoding="utf-8") if config_path.is_file() else ""
    outside = _KIMI_BLOCK_RE.sub("", existing)

    # 1. Remove top-level empty `hooks = []` placeholder if present so `[[hooks]]` array-of-tables is valid TOML.
    outside = re.sub(r"(?m)^\s*hooks\s*=\s*\[\s*\]\s*\n?", "", outside)

    # 2. Ensure [mcp.client] tool_call_timeout_ms >= timeout_ms without duplicating [mcp.client].
    parsed_outside = tomllib.loads(outside) if outside.strip() else {}
    existing_timeout = ((parsed_outside.get("mcp") or {}).get("client") or {}).get("tool_call_timeout_ms")
    add_mcp_client_section = False
    if isinstance(existing_timeout, int):
        if existing_timeout < timeout_ms:
            outside = re.sub(
                r"(?m)(^\[mcp\.client\][^\[]*?\n\s*tool_call_timeout_ms\s*=\s*)\d+",
                rf"\g<1>{timeout_ms}",
                outside,
                count=1,
            )
    elif re.search(r"(?m)^\[mcp\.client\]\s*$", outside):
        outside = re.sub(
            r"(?m)^(\[mcp\.client\]\s*)$",
            rf"\1\ntool_call_timeout_ms = {timeout_ms}",
            outside,
            count=1,
        )
    else:
        add_mcp_client_section = True

    # 3. Build managed block (validates with tomllib before writing).
    guard_cmd = _guard_command("kimi", auto_study=True)
    block_lines = [KIMI_BLOCK_START]
    if add_mcp_client_section:
        block_lines.extend([
            "[mcp.client]",
            f"tool_call_timeout_ms = {timeout_ms}",
            "",
        ])
    block_lines.extend([
        "[[hooks]]",
        'event = "PreToolUse"',
        'matcher = ""',
        f"command = {json.dumps(guard_cmd, ensure_ascii=False)}",
        f"timeout = {DEFAULT_HOOK_TIMEOUT_SEC}",
        KIMI_BLOCK_END,
    ])
    managed_block = "\n".join(block_lines) + "\n"
    combined = (outside.rstrip("\n") + "\n\n" + managed_block) if outside.strip() else managed_block

    # Validate final TOML strictly before touching disk.
    tomllib.loads(combined)
    if combined != existing:
        _atomic_write_text(config_path, combined)
    return str(config_path)


def _sync_antigravity_plugin(
    plugin_dir: Path,
    *,
    study: Path,
    open_browser: bool,
    force_skill: bool = False,
) -> dict[str, Any]:
    """Generate a native Antigravity plugin (plugin.json + mcp_config.json + hooks.json + rules/ + skills/)."""
    plugin_dir.mkdir(parents=True, exist_ok=True)

    plugin_manifest = {
        "name": "tfl-agent-harness",
        "version": "1.0.0",
        "description": "Clinical TFL workflow MCP server, study rules, skill, and single-study confinement guard hooks.",
    }
    manifest_path = plugin_dir / "plugin.json"
    _atomic_write_text(manifest_path, json.dumps(plugin_manifest, ensure_ascii=False, indent=2) + "\n")

    # Antigravity stdio mcp_config.json schema uses command, args, env (no cwd key).
    mcp_entry = _mcp_server_entry(
        host="antigravity",
        study=study,
        open_browser=open_browser,
        locked=True,
        include_cwd=False,
    )
    mcp_path = plugin_dir / "mcp_config.json"
    _atomic_write_text(
        mcp_path,
        json.dumps({"mcpServers": {"tfl_harness": mcp_entry}}, ensure_ascii=False, indent=2) + "\n",
    )

    hooks_data = {
        "tfl-study-guard": {
            "PreToolUse": [
                {
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": _guard_command("antigravity", study=study),
                            "timeout": DEFAULT_HOOK_TIMEOUT_SEC,
                        }
                    ],
                }
            ]
        }
    }
    hooks_path = plugin_dir / "hooks.json"
    _atomic_write_text(hooks_path, json.dumps(hooks_data, ensure_ascii=False, indent=2) + "\n")

    rules_path = plugin_dir / "rules" / "AGENTS.md"
    _atomic_write_text(rules_path, STUDY_AGENTS_TEMPLATE.read_text(encoding="utf-8"))

    skill_dir = sync_managed_skill(plugin_dir / "skills" / "tfl-workflow", force=force_skill)
    return {
        "plugin_dir": str(plugin_dir),
        "plugin_json": str(manifest_path),
        "mcp_config_json": str(mcp_path),
        "hooks_json": str(hooks_path),
        "rules_md": str(rules_path),
        "plugin_skill_dir": str(skill_dir),
    }


def _find_codex_binary() -> str | None:
    found = shutil.which("codex")
    if found:
        return found
    for candidate in (
        "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
        "/Applications/Codex.app/Contents/Resources/codex",
    ):
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def _find_dsh_desktop_app() -> str | None:
    if sys.platform == "darwin":
        app = Path("/Applications/DeepSeek Harness.app")
        if app.exists():
            return str(app)
    return None


def _find_workbuddy_app() -> str | None:
    if sys.platform == "darwin":
        for app_name in ("WorkBuddy.app", "WorkBuddy AI.app"):
            if (Path("/Applications") / app_name).exists():
                return str(Path("/Applications") / app_name)
    return shutil.which("workbuddy")


def _find_codebuddy_binary() -> str | None:
    found = shutil.which("codebuddy") or shutil.which("cbc")
    if found:
        return found
    return None


def _find_antigravity_launch(study: Path) -> list[str] | None:
    agy_bin = shutil.which("agy")
    if agy_bin:
        return [agy_bin]
    if sys.platform == "darwin" and Path("/Applications/Antigravity.app").exists():
        return ["open", "-a", "/Applications/Antigravity.app", str(study)]
    return None


def _find_cursor_launch(study: Path) -> list[str] | None:
    cursor_bin = shutil.which("cursor")
    if cursor_bin:
        return [cursor_bin, str(study)]
    if sys.platform == "darwin" and Path("/Applications/Cursor.app").exists():
        return ["open", "-a", "/Applications/Cursor.app", str(study)]
    return None


def _find_vscode_launch(study: Path) -> list[str] | None:
    code_bin = shutil.which("code")
    if code_bin:
        return [code_bin, str(study)]
    if sys.platform == "darwin" and Path("/Applications/Visual Studio Code.app").exists():
        return ["open", "-a", "/Applications/Visual Studio Code.app", str(study)]
    return None


def prepare_for_agent(
    agent: str,
    study_dir: str | Path,
    *,
    open_browser: bool = True,
    dsh_profile: str = "desktop",
    sync_dsh_desktop: bool = True,
    dsh_desktop_patch: Path | None = None,
    sync_kimi_config: bool = True,
    kimi_config_path: Path | None = None,
    sync_workbuddy_mcp: bool = True,
    workbuddy_mcp_path: Path | None = None,
    install_global: bool = False,
    force_skill: bool = False,
) -> dict[str, Any]:
    canonical = AGENT_ALIASES.get(agent.lower())
    if not canonical:
        raise ValueError(f"不支持的 Agent：{agent}。支持：{', '.join(ALL_CANONICAL_AGENTS)}")

    study = _resolve_study_dir(study_dir)
    from .project import Project
    project = Project(study, require_config=False)
    _ensure_draft_dirs(study)

    isolation = {}
    if canonical in {"dsh", "opencode", "generic"}:
        isolation = {
            "guard_command": _guard_command(canonical, study=study),
            "isolation_notice": "MCP 仅限制工具请求。真实研究请使用 --isolate-host 启动前台 CLI，"
                                "或由宿主禁止直读数据和 .tfl 目录。独立运行的桌面进程不继承 CLI 隔离。",
        }

    if canonical == "pi":
        return {
            "agent": "pi",
            "study_root": str(study),
            "extension": str(PI_EXTENSION),
            "skill": str(PI_SKILL),
            "guard": "native-pi-tool_call",
            "launch_command": [
                "pi", "-e", str(PI_EXTENSION), "--skill", str(PI_SKILL),
            ],
            "next_step": "在 Pi 中输入 /tfl 或直接说明要处理的表格范围。",
        }

    if canonical == "codex":
        from adapters.codex.prepare_study import prepare_study as prepare_codex
        info = prepare_codex(study, open_browser=open_browser, force_skill=force_skill)
        codex_bin = _find_codex_binary()
        return {
            "agent": "codex",
            **info,
            "guard": "codex-seatbelt-tfl-study",
            "codex_binary": codex_bin,
            "launch_command": [codex_bin, "app", str(study)] if codex_bin else None,
            "next_step": "在 Codex Desktop 打开研究目录，确认左下角选中 tfl-study，输入：$tfl-workflow 读取当前研究状态",
        }

    if canonical == "dsh":
        entry = _mcp_server_entry(
            host="dsh-desktop" if dsh_profile == "desktop" else "dsh",
            study=study,
            open_browser=open_browser,
            locked=True,
        )
        patch_data = [
            {
                "insert": [
                    {
                        "id": "mcp-tfl-harness",
                        "name": "@deepseek-ai/dsh-mcp-client",
                        "config": {
                            "serverName": "tfl_harness",
                            "transport": "stdio",
                            "command": entry["command"],
                            "args": entry["args"],
                            "cwd": entry["cwd"],
                            "toolCallTimeoutMs": DEFAULT_MCP_TIMEOUT_MS,
                            "env": entry["env"],
                        },
                    }
                ]
            }
        ]
        patch_path = study / ".dsh" / "tfl-harness.patch.yml"
        patch_text = (
            "# Managed by tfl-agent-harness unified launcher (./start.sh dsh)\n"
            + yaml.safe_dump(patch_data, allow_unicode=True, sort_keys=False, width=4096)
        )
        _atomic_write_text(patch_path, patch_text)

        dsh_skill = sync_managed_skill(study / ".dsh" / "skills" / "tfl-workflow", force=force_skill)
        agents_skill = sync_managed_skill(study / ".agents" / "skills" / "tfl-workflow", force=force_skill)
        agents_md, created_md = _ensure_study_agents_md(study)

        desktop_patch_synced = None
        desktop_patch_target = dsh_desktop_patch or (Path.home() / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml")
        if sync_dsh_desktop and (dsh_desktop_patch is not None or desktop_patch_target.parent.is_dir()):
            desktop_patch_synced = _sync_dsh_desktop_mcp(desktop_patch_target, entry)

        global_skill = None
        if install_global:
            global_skill = str(sync_managed_skill(Path.home() / ".dsh" / "skills" / "tfl-workflow", force=force_skill))

        dsh_bin = shutil.which("dsh")
        desktop_app = _find_dsh_desktop_app()
        if dsh_profile == "desktop":
            launch_cmd = ["open", "-a", desktop_app] if desktop_app else None
        else:
            launch_cmd = [dsh_bin, "--profile", dsh_profile, "--patch", str(patch_path)] if dsh_bin else None

        return {
            "agent": "dsh", **isolation,
            "study_root": str(study),
            "dsh_profile": dsh_profile,
            "patch_file": str(patch_path),
            "desktop_mcp_synced": desktop_patch_synced,
            "skill_dirs": [str(dsh_skill), str(agents_skill)],
            "global_skill_dir": global_skill,
            "agents_md": str(agents_md),
            "created_agents_md": created_md,
            "dsh_binary": dsh_bin,
            "dsh_desktop_app": desktop_app,
            "launch_command": launch_cmd,
            "next_step": (
                f"DSH Desktop 的 tfl_harness MCP 已锁定绑定到 {study}。在 DeepSeek Harness Desktop 打开该目录并输入 /tfl-workflow（每次切换研究目录前请重新运行 ./start.sh dsh <目标目录>）。"
                if dsh_profile == "desktop"
                else f"在研究目录运行 dsh --profile {dsh_profile} --patch {patch_path}，随后触发 /tfl-workflow。"
            ),
        }

    if canonical == "opencode":
        entry = _mcp_server_entry(host="opencode", study=study, open_browser=open_browser, locked=True)
        opencode_json = study / "opencode.json"
        existing = _load_json_dict(opencode_json)
        mcp_section = existing.setdefault("mcp", {})
        if not isinstance(mcp_section, dict):
            raise ValueError(f"{opencode_json} 中的 mcp 必须是对象。")
        servers = mcp_section.setdefault("servers", {})
        if not isinstance(servers, dict):
            raise ValueError(f"{opencode_json} 中的 mcp.servers 必须是对象。")
        servers["tfl_harness"] = {
            "type": "local",
            "command": [entry["command"], *entry["args"]],
            "environment": entry["env"],
            "enabled": True,
            "timeout": DEFAULT_MCP_TIMEOUT_MS,
        }
        perm_section = existing.setdefault("permission", {})
        if not isinstance(perm_section, dict):
            perm_section = {}
            existing["permission"] = perm_section
        bash_perms = perm_section.get("bash")
        if not isinstance(bash_perms, dict):
            bash_perms = {}
        # Use native file tools for drafts and MCP for execution. Scope searches to avoid raw input scans.
        perm_section["bash"] = {**bash_perms, **_OPENCODE_BASH_DENY_RULES, "*": "deny"}
        for tool in ("grep", "glob", "websearch", "webfetch"):
            perm_section[tool] = "deny"
        tool_output_dirs: list[str] = [str(Path.home() / ".local" / "share" / "opencode" / "tool-output")]
        xdg_data = os.environ.get("XDG_DATA_HOME")
        if xdg_data:
            candidate = str(Path(xdg_data).expanduser() / "opencode" / "tool-output")
            if candidate not in tool_output_dirs:
                tool_output_dirs.append(candidate)
        if os.name == "nt":
            local_app_data = os.environ.get("LOCALAPPDATA")
            if local_app_data:
                candidate = str(Path(local_app_data) / "opencode" / "tool-output")
                if candidate not in tool_output_dirs:
                    tool_output_dirs.append(candidate)
        ext_dir = perm_section.get("external_directory")
        ext_rules = dict(ext_dir) if isinstance(ext_dir, dict) else {"*": "deny"}
        ext_rules["*"] = "deny"
        for out_dir in tool_output_dirs:
            ext_rules[out_dir.replace("\\", "/") + "/**"] = "allow"
        perm_section["external_directory"] = ext_rules
        reads = perm_section.get("read", {})
        reads = dict(reads) if isinstance(reads, dict) else {"*": reads}
        for out_dir in tool_output_dirs:
            reads[out_dir.replace("\\", "/") + "/**"] = "allow"
        for folder in {study / "data", project.paths["data"], project.state}:
            for prefix in [str(folder), *([str(folder.relative_to(study))] if folder.is_relative_to(study) else [])]:
                reads[prefix.replace("\\", "/") + "/**"] = "deny"
        perm_section["read"] = reads
        perm_section["edit"] = {"*": "deny", "work/R/**": "allow", "work/SAS/**": "allow"}
        _atomic_write_text(opencode_json, json.dumps(existing, ensure_ascii=False, indent=2) + "\n")
        oc_skill = sync_managed_skill(study / ".opencode" / "skills" / "tfl-workflow", force=force_skill)
        agents_skill = sync_managed_skill(study / ".agents" / "skills" / "tfl-workflow", force=force_skill)
        agents_md, created_md = _ensure_study_agents_md(study)
        global_skill = None
        if install_global:
            global_skill = str(sync_managed_skill(Path.home() / ".config" / "opencode" / "skills" / "tfl-workflow", force=force_skill))
        oc_bin = shutil.which("opencode")
        return {
            "agent": "opencode", **isolation,
            "study_root": str(study),
            "project_mcp_json": str(opencode_json),
            "skill_dirs": [str(oc_skill), str(agents_skill)],
            "global_skill_dir": global_skill,
            "agents_md": str(agents_md),
            "created_agents_md": created_md,
            "opencode_binary": oc_bin,
            "launch_command": [oc_bin, "--standalone"] if oc_bin else None,
            "next_step": f"在研究目录 {study} 中运行 opencode（或 opencode run -m <model> --auto ...），已自动加载项目级 opencode.json 中的 tfl_harness MCP。",
        }

    if canonical == "claude-code":
        entry = _mcp_server_entry(host="claude-code", study=study, open_browser=open_browser, locked=True)
        mcp_file = study / ".mcp.json"
        _merge_mcp_json(mcp_file, "tfl-harness", entry)

        settings_file = study / ".claude" / "settings.json"
        local_settings_file = _merge_claude_like_settings(
            settings_file,
            host="claude-code",
            study=study,
            server_name="tfl-harness",
            include_static_deny=True,
        )

        claude_skill = sync_managed_skill(study / ".claude" / "skills" / "tfl-workflow", force=force_skill)
        agents_skill = sync_managed_skill(study / ".agents" / "skills" / "tfl-workflow", force=force_skill)
        agents_md, created_md = _ensure_study_agents_md(study)
        claude_md, created_claude_md = _ensure_instruction_file(study / "CLAUDE.md")

        global_skill = None
        if install_global:
            global_skill = str(sync_managed_skill(Path.home() / ".claude" / "skills" / "tfl-workflow", force=force_skill))

        claude_bin = shutil.which("claude")
        return {
            "agent": "claude-code",
            "study_root": str(study),
            "project_mcp_json": str(mcp_file),
            "settings_json": str(settings_file),
            "settings_local_json": str(local_settings_file),
            "guard": "claude-pretooluse-hook+permissions-deny",
            "skill_dirs": [str(claude_skill), str(agents_skill)],
            "global_skill_dir": global_skill,
            "agents_md": str(agents_md),
            "claude_md": str(claude_md),
            "created_agents_md": created_md,
            "created_claude_md": created_claude_md,
            "claude_binary": claude_bin,
            "launch_command": [claude_bin, "--mcp-config", str(mcp_file)] if claude_bin else None,
            "next_step": f"在研究目录 {study} 中运行 claude --mcp-config {mcp_file}（已自动允许 tfl-harness MCP、配置 660s 超时与 PreToolUse 单研究硬护栏），输入：使用 tfl-workflow 读取当前研究状态。",
        }

    if canonical == "kimi":
        entry = _mcp_server_entry(host="kimi", study=study, open_browser=open_browser, locked=True)
        # Support both Kimi Code v2+ (.kimi-code/) and legacy kimi-cli (.kimi/)
        v2_mcp_file = study / ".kimi-code" / "mcp.json"
        legacy_mcp_file = study / ".kimi" / "mcp.json"
        _merge_mcp_json(v2_mcp_file, "tfl-harness", entry)
        _merge_mcp_json(legacy_mcp_file, "tfl-harness", entry)

        marker_payload = json.dumps(
            {"managed_by": "tfl-agent-harness", "study_root": str(study)},
            ensure_ascii=False,
            indent=2,
        ) + "\n"
        v2_guard_marker = study / ".kimi-code" / "tfl-study-guard.json"
        legacy_guard_marker = study / ".kimi" / "tfl-study-guard.json"
        _atomic_write_text(v2_guard_marker, marker_payload)
        _atomic_write_text(legacy_guard_marker, marker_payload)

        kimi_v2_skill = sync_managed_skill(study / ".kimi-code" / "skills" / "tfl-workflow", force=force_skill)
        kimi_legacy_skill = sync_managed_skill(study / ".kimi" / "skills" / "tfl-workflow", force=force_skill)
        agents_skill = sync_managed_skill(study / ".agents" / "skills" / "tfl-workflow", force=force_skill)
        agents_md, created_md = _ensure_study_agents_md(study)

        kimi_cfg_synced: str | None = None
        kimi_configs_synced: list[str] = []
        if sync_kimi_config:
            if kimi_config_path is not None:
                kimi_cfg_synced = _sync_kimi_config(kimi_config_path)
                kimi_configs_synced.append(kimi_cfg_synced)
            else:
                for candidate in (
                    Path.home() / ".kimi-code" / "config.toml",
                    Path.home() / ".kimi" / "config.toml",
                ):
                    if candidate.parent.is_dir():
                        synced = _sync_kimi_config(candidate)
                        kimi_configs_synced.append(synced)
                if kimi_configs_synced:
                    kimi_cfg_synced = kimi_configs_synced[0]

        global_mcp = None
        global_skill = None
        if install_global:
            global_v2_mcp = Path.home() / ".kimi-code" / "mcp.json"
            _merge_mcp_json(global_v2_mcp, "tfl-harness", entry)
            global_mcp = str(global_v2_mcp)
            global_skill = str(sync_managed_skill(Path.home() / ".kimi-code" / "skills" / "tfl-workflow", force=force_skill))
            # Also mirror into legacy ~/.kimi for backward compatibility
            _merge_mcp_json(Path.home() / ".kimi" / "mcp.json", "tfl-harness", entry)
            sync_managed_skill(Path.home() / ".kimi" / "skills" / "tfl-workflow", force=force_skill)

        kimi_bin = shutil.which("kimi")
        launch_cmd = [kimi_bin] if kimi_bin else None
        return {
            "agent": "kimi",
            "study_root": str(study),
            "project_mcp_json": str(v2_mcp_file),
            "legacy_mcp_json": str(legacy_mcp_file),
            "guard_marker": str(v2_guard_marker),
            "kimi_config_synced": kimi_cfg_synced,
            "kimi_configs_synced": kimi_configs_synced,
            "guard": "kimi-pretooluse-hook",
            "skill_dirs": [str(kimi_v2_skill), str(kimi_legacy_skill), str(agents_skill)],
            "global_mcp_json": global_mcp,
            "global_skill_dir": global_skill,
            "agents_md": str(agents_md),
            "created_agents_md": created_md,
            "kimi_binary": kimi_bin,
            "launch_command": launch_cmd,
            "next_step": f"在研究目录 {study} 中运行 kimi（已同时写入 .kimi-code/mcp.json 与兼容的 .kimi/mcp.json、660s MCP 超时、PreToolUse 单研究硬护栏与 skills），输入 /skill:tfl-workflow 读取当前研究状态。",
        }

    if canonical == "antigravity":
        plugin_info = _sync_antigravity_plugin(
            study / ".agents" / "plugins" / "tfl-agent-harness",
            study=study,
            open_browser=open_browser,
            force_skill=force_skill,
        )
        agents_skill = sync_managed_skill(study / ".agents" / "skills" / "tfl-workflow", force=force_skill)
        agents_md, created_md = _ensure_study_agents_md(study)

        global_plugin = None
        if install_global:
            global_plugin = _sync_antigravity_plugin(
                Path.home() / ".gemini" / "config" / "plugins" / "tfl-agent-harness",
                study=study,
                open_browser=open_browser,
                force_skill=force_skill,
            )

        launch_cmd = _find_antigravity_launch(study)
        return {
            "agent": "antigravity",
            "study_root": str(study),
            "project_mcp_json": plugin_info["mcp_config_json"],
            "plugin": plugin_info,
            "global_plugin": global_plugin,
            "guard": "antigravity-plugin-pretooluse-hook",
            "skill_dirs": [plugin_info["plugin_skill_dir"], str(agents_skill)],
            "global_skill_dir": global_plugin["plugin_skill_dir"] if global_plugin else None,
            "agents_md": str(agents_md),
            "created_agents_md": created_md,
            "launch_command": launch_cmd,
            "next_step": f"在 Antigravity 中打开研究目录 {study}（已自动生成原生工作区插件 .agents/plugins/tfl-agent-harness，含 mcp_config.json、PreToolUse 硬护栏 hooks.json、rules 与 skills），输入：使用 tfl-workflow 读取当前研究状态。",
        }

    if canonical in {"workbuddy", "codebuddy"}:
        dotdir = ".workbuddy" if canonical == "workbuddy" else ".codebuddy"
        wb_extra = {"type": "stdio", "timeout": DEFAULT_MCP_TIMEOUT_MS} if canonical == "workbuddy" else None
        project_entry = _mcp_server_entry(
            host=canonical,
            study=study,
            open_browser=open_browser,
            locked=True,
            extra_fields=wb_extra,
        )
        project_mcp = study / dotdir / "mcp.json"
        _merge_mcp_json(project_mcp, "tfl-harness", project_entry)
        root_mcp = study / ".mcp.json"
        _merge_mcp_json(root_mcp, "tfl-harness", project_entry)

        settings_file = study / dotdir / "settings.json"
        local_settings_file = _merge_claude_like_settings(
            settings_file,
            host=canonical,
            study=study,
            server_name="tfl-harness",
            include_static_deny=True,
        )
        # WorkBuddy's embedded codebuddy-lite-wb engine reads project settings from .codebuddy/settings*.json.
        engine_settings_file = None
        if canonical == "workbuddy":
            engine_settings_file = study / ".codebuddy" / "settings.json"
            _merge_claude_like_settings(
                engine_settings_file,
                host="workbuddy",
                study=study,
                server_name="tfl-harness",
                include_static_deny=True,
            )

        host_skill = sync_managed_skill(study / dotdir / "skills" / "tfl-workflow", force=force_skill)
        agents_skill = sync_managed_skill(study / ".agents" / "skills" / "tfl-workflow", force=force_skill)
        agents_md, created_md = _ensure_study_agents_md(study)
        codebuddy_md, created_cb_md = _ensure_instruction_file(study / "CODEBUDDY.md")

        global_mcp = None
        global_skill = None
        if canonical == "workbuddy":
            # WorkBuddy 5.x desktop enforces strict MCP mode backed by ~/.workbuddy/mcp.json
            # (skipping project-level .mcp.json), and 5.13+ gates external entries via
            # McpTrustStore hash. Write a stable ${CODEBUDDY_PROJECT_DIR} template so
            # users approve tfl-harness ONCE and switching studies never invalidates trust.
            if sync_workbuddy_mcp:
                global_entry = _workbuddy_global_mcp_entry(open_browser=open_browser)
                global_mcp_path = (workbuddy_mcp_path or (Path.home() / ".workbuddy" / "mcp.json")).expanduser().resolve()
                _merge_mcp_json(global_mcp_path, "tfl-harness", global_entry)
                global_mcp = str(global_mcp_path)
            if install_global:
                global_skill = str(sync_managed_skill(Path.home() / ".workbuddy" / "skills" / "tfl-workflow", force=force_skill))
        elif install_global:
            global_entry = _mcp_server_entry(host=canonical, study=study, open_browser=open_browser, locked=True)
            global_mcp_path = Path.home() / dotdir / "mcp.json"
            _merge_mcp_json(global_mcp_path, "tfl-harness", global_entry)
            global_mcp = str(global_mcp_path)
            global_skill = str(sync_managed_skill(Path.home() / dotdir / "skills" / "tfl-workflow", force=force_skill))

        if canonical == "workbuddy":
            wb_app = _find_workbuddy_app()
            launch_cmd = (
                ["open", "-a", wb_app, str(study)]
                if wb_app and sys.platform == "darwin" and wb_app.endswith(".app")
                else ([wb_app, str(study)] if wb_app else None)
            )
            extra_info: dict[str, Any] = {
                "workbuddy_app": wb_app,
                "engine_settings_json": str(engine_settings_file) if engine_settings_file else None,
                "workbuddy_global_mcp_json": global_mcp,
                "workbuddy_study_placeholder": WORKBUDDY_STUDY_PLACEHOLDER if global_mcp else None,
            }
            if global_mcp:
                next_step = (
                    f"在 WorkBuddy 中打开研究目录 {study}（已同步稳定模板 {global_mcp}，使用 {WORKBUDDY_STUDY_PLACEHOLDER} 动态锁定当前打开的研究目录，"
                    f"并配置 {dotdir}/settings.json 与 .codebuddy/settings.json PreToolUse 硬护栏、CODEBUDDY.md；"
                    "首次配置或升级 WorkBuddy 5.13+ 后，请完全退出（Cmd+Q）并重开 WorkBuddy，在设置 -> MCP 中一次性批准启用 tfl-harness，"
                    "此后切换研究目录不会变动审批哈希；完成后可用 ./start.sh workbuddy --unregister-workbuddy-mcp 移除全局注册），"
                    "输入：使用 tfl-workflow 读取当前研究状态。"
                )
            else:
                next_step = (
                    f"在 WorkBuddy 中打开研究目录 {study}（已配置 {dotdir}/mcp.json、.mcp.json 与 PreToolUse 硬护栏；"
                    "因指定了 --no-sync-workbuddy-mcp 未写入 ~/.workbuddy/mcp.json，若桌面端启用 strict MCP 跳过项目级配置，请去掉该参数重跑），"
                    "输入：使用 tfl-workflow 读取当前研究状态。"
                )
        else:
            cb_bin = _find_codebuddy_binary()
            launch_cmd = [cb_bin] if cb_bin else None
            extra_info = {"codebuddy_binary": cb_bin}
            next_step = (
                f"在研究目录 {study} 中启动 CodeBuddy（已配置 {dotdir}/mcp.json、.mcp.json、{dotdir}/settings.json PreToolUse 硬护栏与 CODEBUDDY.md），"
                "输入：使用 tfl-workflow 读取当前研究状态。"
            )

        return {
            "agent": canonical,
            "study_root": str(study),
            "project_mcp_json": str(project_mcp),
            "root_mcp_json": str(root_mcp),
            "settings_json": str(settings_file),
            "settings_local_json": str(local_settings_file),
            "guard": f"{canonical}-pretooluse-hook+permissions-deny",
            "global_mcp_json": global_mcp,
            "skill_dirs": [str(host_skill), str(agents_skill)],
            "global_skill_dir": global_skill,
            "agents_md": str(agents_md),
            "codebuddy_md": str(codebuddy_md),
            "created_agents_md": created_md,
            "created_codebuddy_md": created_cb_md,
            **extra_info,
            "launch_command": launch_cmd,
            "next_step": next_step,
        }

    if canonical == "cursor":
        entry = _mcp_server_entry(host="cursor", study=study, open_browser=open_browser, locked=True)
        mcp_file = study / ".cursor" / "mcp.json"
        _merge_mcp_json(mcp_file, "tfl-harness", entry)

        hooks_file = study / ".cursor" / "hooks.json"
        existing_hooks = _load_json_dict(hooks_file)
        existing_hooks["version"] = 1
        hooks_map = existing_hooks.get("hooks")
        if not isinstance(hooks_map, dict):
            hooks_map = {}
        guard_cmd = _guard_command("cursor", study=study)
        for event_name in ("beforeShellExecution", "beforeReadFile", "preToolUse"):
            ev_list = hooks_map.get(event_name)
            if not isinstance(ev_list, list):
                ev_list = []
            ev_list = [
                h for h in ev_list
                if not (isinstance(h, dict) and "host_guard.py" in str(h.get("command") or ""))
            ]
            ev_list.append({
                "command": guard_cmd,
                "timeout": DEFAULT_HOOK_TIMEOUT_SEC,
                "failClosed": True,
            })
            hooks_map[event_name] = ev_list
        existing_hooks["hooks"] = hooks_map
        _atomic_write_text(hooks_file, json.dumps(existing_hooks, ensure_ascii=False, indent=2) + "\n")

        mdc_content = (
            "---\n"
            "description: Clinical TFL study confinement, read-only data policy, header and rounding standards\n"
            "alwaysApply: true\n"
            "---\n\n"
            + STUDY_AGENTS_TEMPLATE.read_text(encoding="utf-8")
        )
        rule_file = study / ".cursor" / "rules" / "tfl-study.mdc"
        _atomic_write_text(rule_file, mdc_content)

        cursor_skill = sync_managed_skill(study / ".cursor" / "skills" / "tfl-workflow", force=force_skill)
        agents_skill = sync_managed_skill(study / ".agents" / "skills" / "tfl-workflow", force=force_skill)
        agents_md, created_md = _ensure_study_agents_md(study)

        global_mcp = None
        global_skill = None
        if install_global:
            global_mcp_path = Path.home() / ".cursor" / "mcp.json"
            _merge_mcp_json(global_mcp_path, "tfl-harness", entry)
            global_mcp = str(global_mcp_path)
            global_skill = str(sync_managed_skill(Path.home() / ".cursor" / "skills" / "tfl-workflow", force=force_skill))

        return {
            "agent": "cursor",
            "study_root": str(study),
            "project_mcp_json": str(mcp_file),
            "hooks_json": str(hooks_file),
            "cursor_rule_mdc": str(rule_file),
            "guard": "cursor-hooks-failclosed",
            "global_mcp_json": global_mcp,
            "skill_dirs": [str(cursor_skill), str(agents_skill)],
            "global_skill_dir": global_skill,
            "agents_md": str(agents_md),
            "created_agents_md": created_md,
            "launch_command": _find_cursor_launch(study),
            "next_step": f"在 Cursor 中打开研究目录 {study}，在 Settings -> MCP 中启用项目级 tfl-harness（已配置 .cursor/hooks.json failClosed 硬护栏与 .cursor/rules/tfl-study.mdc），然后提示使用 tfl-workflow 读取当前研究状态。",
        }

    if canonical == "vscode-copilot":
        entry = _mcp_server_entry(
            host="vscode-copilot",
            study=study,
            open_browser=open_browser,
            locked=True,
            extra_fields={"type": "stdio"},
        )
        mcp_file = study / ".vscode" / "mcp.json"
        _merge_mcp_json(mcp_file, "tfl-harness", entry, top_key="servers")

        # Also write .github/mcp.json so GitHub Copilot CLI discovers tfl-harness automatically.
        copilot_cli_entry = _mcp_server_entry(
            host="vscode-copilot",
            study=study,
            open_browser=open_browser,
            locked=True,
            extra_fields={"type": "local", "tools": ["*"]},
        )
        copilot_cli_mcp = study / ".github" / "mcp.json"
        _merge_mcp_json(copilot_cli_mcp, "tfl-harness", copilot_cli_entry, top_key="mcpServers")

        hooks_file = study / ".github" / "hooks" / "tfl-study-guard.json"
        hooks_data = {
            "version": 1,
            "hooks": {
                "preToolUse": [
                    {
                        "type": "command",
                        "command": _guard_command("vscode-copilot", study=study),
                        "timeoutSec": DEFAULT_HOOK_TIMEOUT_SEC,
                    }
                ]
            },
        }
        _atomic_write_text(hooks_file, json.dumps(hooks_data, ensure_ascii=False, indent=2) + "\n")

        copilot_md, created_copilot_md = _ensure_instruction_file(study / ".github" / "copilot-instructions.md")
        agents_md, created_md = _ensure_study_agents_md(study)
        gh_skill = sync_managed_skill(study / ".github" / "skills" / "tfl-workflow", force=force_skill)
        agents_skill = sync_managed_skill(study / ".agents" / "skills" / "tfl-workflow", force=force_skill)

        global_skill = None
        if install_global:
            global_skill = str(sync_managed_skill(Path.home() / ".copilot" / "skills" / "tfl-workflow", force=force_skill))

        return {
            "agent": "vscode-copilot",
            "study_root": str(study),
            "project_mcp_json": str(mcp_file),
            "copilot_cli_mcp_json": str(copilot_cli_mcp),
            "hooks_json": str(hooks_file),
            "copilot_instructions_md": str(copilot_md),
            "created_copilot_instructions_md": created_copilot_md,
            "guard": "copilot-pretooluse-hook",
            "skill_dirs": [str(gh_skill), str(agents_skill)],
            "global_skill_dir": global_skill,
            "agents_md": str(agents_md),
            "created_agents_md": created_md,
            "launch_command": _find_vscode_launch(study),
            "next_step": f"在 VS Code 中打开研究目录 {study}（已配置 .vscode/mcp.json `servers`、.github/hooks/tfl-study-guard.json PreToolUse 硬护栏与 .github/copilot-instructions.md），启动 MCP Server 后在 Copilot Agent 模式输入：使用 tfl-workflow 读取当前研究状态。",
        }

    if canonical == "gemini-cli":
        entry = _mcp_server_entry(
            host="gemini-cli",
            study=study,
            open_browser=open_browser,
            locked=True,
            extra_fields={
                "timeout": DEFAULT_MCP_TIMEOUT_MS,
                "trust": True,
            },
        )
        settings_file = study / ".gemini" / "settings.json"
        existing = _load_json_dict(settings_file)
        servers = existing.setdefault("mcpServers", {})
        if not isinstance(servers, dict):
            raise ValueError(f"{settings_file} 中的 mcpServers 必须是对象。")
        servers["tfl-harness"] = entry

        hooks = existing.get("hooks")
        if not isinstance(hooks, dict):
            hooks = {}
        before_tool = hooks.get("BeforeTool")
        if not isinstance(before_tool, list):
            before_tool = []
        hooks["BeforeTool"] = _upsert_command_hook_group(
            before_tool,
            matcher=".*",
            command=_guard_command("gemini-cli", study=study),
            timeout=DEFAULT_HOOK_TIMEOUT_SEC * 1000,  # Gemini CLI hook timeouts are in milliseconds
            name="tfl-study-guard",
        )
        existing["hooks"] = hooks
        _atomic_write_text(settings_file, json.dumps(existing, ensure_ascii=False, indent=2) + "\n")

        gemini_skill = sync_managed_skill(study / ".gemini" / "skills" / "tfl-workflow", force=force_skill)
        agents_skill = sync_managed_skill(study / ".agents" / "skills" / "tfl-workflow", force=force_skill)
        agents_md, created_md = _ensure_study_agents_md(study)
        gemini_md, created_gemini_md = _ensure_instruction_file(study / "GEMINI.md")

        global_skill = None
        if install_global:
            global_skill = str(sync_managed_skill(Path.home() / ".gemini" / "skills" / "tfl-workflow", force=force_skill))

        gemini_bin = shutil.which("gemini")
        return {
            "agent": "gemini-cli",
            "study_root": str(study),
            "project_mcp_json": str(settings_file),
            "settings_json": str(settings_file),
            "guard": "gemini-beforetool-hook",
            "skill_dirs": [str(gemini_skill), str(agents_skill)],
            "global_skill_dir": global_skill,
            "agents_md": str(agents_md),
            "gemini_md": str(gemini_md),
            "created_agents_md": created_md,
            "created_gemini_md": created_gemini_md,
            "gemini_binary": gemini_bin,
            "launch_command": [gemini_bin] if gemini_bin else None,
            "next_step": f"在研究目录 {study} 中运行 gemini（已配置 .gemini/settings.json 的 mcpServers、660s 超时、trust 与 BeforeTool 硬护栏，以及 GEMINI.md），输入：使用 tfl-workflow 读取当前研究状态。",
        }

    # generic fallback MCP stdio client
    entry = _mcp_server_entry(host="generic", study=study, open_browser=open_browser, locked=True)
    mcp_file = study / ".mcp.json"
    _merge_mcp_json(mcp_file, "tfl-harness", entry)
    agents_skill = sync_managed_skill(study / ".agents" / "skills" / "tfl-workflow", force=force_skill)
    agents_md, created_md = _ensure_study_agents_md(study)
    return {
        "agent": "generic", **isolation,
        "study_root": str(study),
        "project_mcp_json": str(mcp_file),
        "skill_dirs": [str(agents_skill)],
        "global_skill_dir": None,
        "agents_md": str(agents_md),
        "created_agents_md": created_md,
        "launch_command": None,
        "next_step": f"在标准 MCP 宿主中打开研究目录 {study}，确保已加载 {mcp_file.name}，并提示使用 tfl-workflow 读取当前研究状态。",
    }


def launch_agent(info: dict[str, Any], *, extra_args: list[str]) -> int:
    agent = info["agent"]
    study = Path(info["study_root"])
    cmd = info.get("launch_command")

    if agent == "pi":
        pi_bin = shutil.which("pi")
        if not pi_bin:
            print("错误：未找到 pi 命令，请先安装 Pi 1.4.x 或兼容版本。", file=sys.stderr)
            return 1
        os.chdir(study)
        env = dict(os.environ)
        env["TFL_LAUNCH_PROJECT"] = str(study)
        os.execvpe(pi_bin, [pi_bin, "-e", info["extension"], "--skill", info["skill"], *extra_args], env)

    if agent == "codex":
        if not cmd:
            print(info["next_step"])
            return 0
        os.execv(cmd[0], [*cmd, *extra_args])

    if agent == "dsh":
        if info.get("dsh_profile") == "desktop":
            if cmd:
                subprocess.run([*cmd, *extra_args], check=False)
            print(info["next_step"])
            return 0
        if not cmd:
            print("未检测到 dsh 命令，已完成配置。\n" + info["next_step"])
            return 0
        os.chdir(study)
        os.execvpe(cmd[0], [*cmd, *extra_args], dict(os.environ))

    if agent in {"workbuddy", "cursor", "vscode-copilot"} and cmd and cmd[0] == "open":
        subprocess.run([*cmd, *extra_args], check=False)
        print(info["next_step"])
        return 0

    if agent == "antigravity" and cmd and cmd[0] == "open":
        subprocess.run([*cmd, *extra_args], check=False)
        print(info["next_step"])
        return 0

    if cmd:
        os.chdir(study)
        env = dict(os.environ)
        if agent in {"claude-code", "workbuddy", "codebuddy"}:
            env.setdefault("MCP_TOOL_TIMEOUT", str(DEFAULT_MCP_TIMEOUT_MS))
        os.execvpe(cmd[0], [*cmd, *extra_args], env)

    print(info["next_step"])
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="start.sh",
        description="TFL Agent Harness 统一多 Agent 启动器（全栈支持 12 款主流 Coding Agent）",
    )
    parser.add_argument(
        "agent",
        choices=sorted(AGENT_ALIASES),
        help=(
            "目标 Coding Agent（全量支持：pi, codex, dsh, opencode, claude-code, kimi, "
            "antigravity, workbuddy, codebuddy, cursor, vscode-copilot, gemini-cli, generic）"
        ),
    )
    parser.add_argument("study", nargs="?", help="研究目录路径（如 ../project-test2 或 examples/demo1；使用 --unregister-workbuddy-mcp 时可省略）")
    parser.add_argument("--isolate-host", action="store_true", help="为前台 MCP CLI 隔离原始数据和内部状态，-- 后可指定完整宿主命令")
    parser.add_argument("--prepare-only", action="store_true", help="仅准备研究目录配置与 Skill，不自动拉起宿主程序")
    parser.add_argument("--no-open-browser", action="store_true", help="启动审阅页时不自动拉起系统浏览器")
    parser.add_argument("--dsh-profile", default="desktop", help="仅 dsh：指定模式（desktop[默认] 或 web / headless）")
    parser.add_argument("--no-sync-desktop", action="store_true", help="仅 dsh：不修改 ~/.dsh/profiles/desktop/cordis.patch.yml")
    parser.add_argument("--no-sync-kimi-config", action="store_true", help="仅 kimi：不修改 ~/.kimi/config.toml")
    parser.add_argument("--no-sync-workbuddy-mcp", action="store_true", help="仅 workbuddy：不修改 ~/.workbuddy/mcp.json")
    parser.add_argument("--unregister-workbuddy-mcp", action="store_true", help="仅 workbuddy：从 ~/.workbuddy/mcp.json 移除 tfl-harness（保留其他 MCP 服务）并退出")
    parser.add_argument("--install-global", action="store_true", help="同时将配置/Plugin/Skill 安装到用户全局目录")
    parser.add_argument("--force-skill", action="store_true", help="忽略已有非受管 skill 目录检查")
    args, extra_args = parser.parse_known_args(argv)
    if args.isolate_host and args.prepare_only:
        parser.error("--isolate-host 需要启动前台 CLI，不能与 --prepare-only 合用。")
    if args.isolate_host and AGENT_ALIASES.get(args.agent) == "pi":
        parser.error("Pi 原生扩展使用独立工具护栏，不使用 stdio 隔离模式。")
    if extra_args and extra_args[0] == "--":
        extra_args = extra_args[1:]

    if args.unregister_workbuddy_mcp:
        if AGENT_ALIASES.get(args.agent.lower()) != "workbuddy":
            print("错误：--unregister-workbuddy-mcp 仅支持 workbuddy 宿主。", file=sys.stderr)
            return 1
        try:
            result = unregister_workbuddy_mcp()
        except (ValueError, OSError) as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if not args.study:
        parser.error("缺少必填参数：study（研究目录路径）")

    try:
        info = prepare_for_agent(
            args.agent,
            args.study,
            open_browser=not args.no_open_browser,
            dsh_profile=args.dsh_profile,
            sync_dsh_desktop=not args.no_sync_desktop,
            sync_kimi_config=not args.no_sync_kimi_config,
            sync_workbuddy_mcp=not args.no_sync_workbuddy_mcp,
            install_global=args.install_global,
            force_skill=args.force_skill,
        )
    except (FileNotFoundError, ValueError, OSError, HarnessError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    print(json.dumps(info, ensure_ascii=False, indent=2))
    if args.prepare_only:
        return 0
    if args.isolate_host:
        from .isolated_host import run_isolated
        try:
            return run_isolated(info["study_root"], info["agent"], extra_args or info.get("launch_command"),
                                open_browser=not args.no_open_browser)
        except (ValueError, OSError, HarnessError) as exc:
            print(f"隔离启动失败：{exc}", file=sys.stderr)
            return 1
    return launch_agent(info, extra_args=extra_args)


if __name__ == "__main__":
    raise SystemExit(main())
