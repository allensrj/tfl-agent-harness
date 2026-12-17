"""Comprehensive tests for full-level multi-agent adapters and cross-host guard hooks.

Covers all 12 full-level supported coding agents (+ generic fallback):
  pi, codex, dsh, opencode, claude-code, kimi, antigravity,
  workbuddy, codebuddy, cursor, vscode-copilot, gemini-cli, generic
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib

import pytest

from harness.host_guard import GuardDecision, evaluate_tool_call
from harness.launcher import (
    ALL_CANONICAL_AGENTS,
    DEFAULT_MCP_TIMEOUT_MS,
    KIMI_BLOCK_END,
    KIMI_BLOCK_START,
    WORKBUDDY_STUDY_PLACEHOLDER,
    _sync_kimi_config,
    prepare_for_agent,
)
from scripts.create_demo import create_demo

HARNESS_ROOT = Path(__file__).resolve().parents[1]
START_SH = HARNESS_ROOT / "start.sh"
HOST_GUARD = HARNESS_ROOT / "harness" / "host_guard.py"
CONFIGURE_MCP = HARNESS_ROOT / "adapters" / "universal-mcp" / "configure_mcp.py"


def _mcp_handshake_from_entry(entry: dict, *, expect_study: Path) -> dict:
    """Spawn the exact MCP command/args/env written into a host config and call tfl_project(status)."""
    cmd = entry["command"]
    if isinstance(cmd, list):
        argv = cmd
    else:
        argv = [cmd, *(entry.get("args") or [])]
    env = {**os.environ, **(entry.get("env") or entry.get("environment") or {})}
    cwd = entry.get("cwd") or str(expect_study)

    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=env,
        text=True,
    )
    assert proc.stdin and proc.stdout
    try:
        def send(msg: dict) -> None:
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()

        def recv() -> dict:
            line = proc.stdout.readline()
            assert line, f"MCP server exited early; stderr={proc.stderr.read() if proc.stderr else ''}"
            return json.loads(line)

        send({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0"},
            },
        })
        init_resp = recv()
        assert "result" in init_resp
        send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools_resp = recv()
        tools = [t["name"] for t in tools_resp["result"]["tools"]]
        assert "tfl_project" in tools and "tfl_status" in tools and len(tools) >= 14

        send({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "tfl_project", "arguments": {"action": "status"}},
        })
        status_resp = recv()
        text = status_resp["result"]["content"][0]["text"]
        payload = json.loads(text)
        assert payload["ok"] is True
        assert payload["result"]["locked_study"] == str(expect_study.resolve())
        return payload
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_claude_code_full_adaptation_and_mcp_handshake(tmp_path):
    study = create_demo(tmp_path / "study_claude")
    # Pre-populate user custom setting to verify non-destructive merge
    (study / ".claude").mkdir(parents=True)
    (study / ".claude" / "settings.json").write_text(
        json.dumps({
            "env": {"CUSTOM_FLAG": "keep"},
            "hooks": {"PreToolUse": [{"matcher": "WebFetch", "hooks": [{"type": "command", "command": "echo user"}]}]},
        }),
        encoding="utf-8",
    )

    info = prepare_for_agent("claude-code", study, open_browser=False)
    assert info["agent"] == "claude-code"
    assert info["guard"] == "claude-pretooluse-hook+permissions-deny"

    mcp = json.loads((study / ".mcp.json").read_text(encoding="utf-8"))
    entry = mcp["mcpServers"]["tfl-harness"]
    assert "--host" in entry["args"] and "claude-code" in entry["args"]

    settings = json.loads((study / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert settings["env"]["CUSTOM_FLAG"] == "keep"
    assert settings["env"]["MCP_TOOL_TIMEOUT"] == str(DEFAULT_MCP_TIMEOUT_MS)
    assert "mcp__tfl-harness__*" in settings["permissions"]["allow"]
    assert "Read(./data/**)" in settings["permissions"]["deny"]
    assert "Write(./output/**)" in settings["permissions"]["deny"]
    pre_hooks = settings["hooks"]["PreToolUse"]
    assert len(pre_hooks) == 2  # preserved user hook + managed guard hook
    assert any("host_guard.py" in h["hooks"][0]["command"] and "--host claude-code" in h["hooks"][0]["command"] for h in pre_hooks)

    local_settings = json.loads((study / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    assert local_settings["enableAllProjectMcpServers"] is True
    assert "tfl-harness" in local_settings["enabledMcpjsonServers"]

    assert (study / ".claude" / "skills" / "tfl-workflow" / "SKILL.md").is_file()
    assert (study / ".agents" / "skills" / "tfl-workflow" / "SKILL.md").is_file()
    assert (study / "AGENTS.md").is_file()
    assert (study / "CLAUDE.md").is_file()

    # Re-running must be idempotent (no duplicate hooks)
    prepare_for_agent("claude", study, open_browser=False)
    settings2 = json.loads((study / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert len(settings2["hooks"]["PreToolUse"]) == 2

    # Real MCP stdio handshake using generated .mcp.json entry
    _mcp_handshake_from_entry(entry, expect_study=study)


def test_kimi_full_adaptation_config_sync_and_mcp_handshake(tmp_path):
    study = create_demo(tmp_path / "study_kimi")
    kimi_cfg = tmp_path / "kimi_config.toml"
    kimi_cfg.write_text(
        'default_model = "kimi-k2"\n'
        'hooks = []\n\n'
        '[providers.moonshot]\n'
        'api_key = "secret-preserve-me"\n\n'
        '[mcp.client]\n'
        'tool_call_timeout_ms = 60000\n',
        encoding="utf-8",
    )

    info = prepare_for_agent("kimi-code", study, open_browser=False, kimi_config_path=kimi_cfg)
    assert info["agent"] == "kimi"
    assert info["kimi_config_synced"] == str(kimi_cfg)
    assert (study / ".kimi-code" / "mcp.json").is_file()
    assert (study / ".kimi-code" / "tfl-study-guard.json").is_file()
    assert (study / ".kimi-code" / "skills" / "tfl-workflow" / "SKILL.md").is_file()
    assert (study / ".kimi" / "tfl-study-guard.json").is_file()
    assert (study / ".kimi" / "skills" / "tfl-workflow" / "SKILL.md").is_file()
    assert (study / ".agents" / "skills" / "tfl-workflow" / "SKILL.md").is_file()

    # Verify TOML validity, preserved secrets/providers, upgraded timeout, and hook injection
    cfg_text = kimi_cfg.read_text(encoding="utf-8")
    assert KIMI_BLOCK_START in cfg_text and KIMI_BLOCK_END in cfg_text
    assert 'api_key = "secret-preserve-me"' in cfg_text
    parsed = tomllib.loads(cfg_text)
    assert parsed["mcp"]["client"]["tool_call_timeout_ms"] == DEFAULT_MCP_TIMEOUT_MS
    assert len(parsed["hooks"]) == 1
    assert parsed["hooks"][0]["event"] == "PreToolUse"
    assert "--host kimi" in parsed["hooks"][0]["command"]
    assert "--auto-study" in parsed["hooks"][0]["command"]

    # Idempotent re-run preserves existing user hooks and higher timeout
    _sync_kimi_config(kimi_cfg)
    parsed2 = tomllib.loads(kimi_cfg.read_text(encoding="utf-8"))
    assert len(parsed2["hooks"]) == 1

    mcp = json.loads((study / ".kimi" / "mcp.json").read_text(encoding="utf-8"))
    _mcp_handshake_from_entry(mcp["mcpServers"]["tfl-harness"], expect_study=study)


def test_antigravity_native_workspace_plugin_and_mcp_handshake(tmp_path):
    study = create_demo(tmp_path / "study_agy")
    info = prepare_for_agent("agy", study, open_browser=False)
    assert info["agent"] == "antigravity"
    assert info["guard"] == "antigravity-plugin-pretooluse-hook"

    plugin_dir = study / ".agents" / "plugins" / "tfl-agent-harness"
    manifest = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "tfl-agent-harness"
    assert manifest["version"] == "1.0.0"

    mcp_cfg = json.loads((plugin_dir / "mcp_config.json").read_text(encoding="utf-8"))
    entry = mcp_cfg["mcpServers"]["tfl_harness"]
    assert "cwd" not in entry  # Antigravity strict stdio schema
    assert "--host" in entry["args"] and "antigravity" in entry["args"]

    hooks = json.loads((plugin_dir / "hooks.json").read_text(encoding="utf-8"))
    guard_entry = hooks["tfl-study-guard"]["PreToolUse"][0]
    assert guard_entry["matcher"] == "*"
    assert "--host antigravity" in guard_entry["hooks"][0]["command"]

    assert (plugin_dir / "rules" / "AGENTS.md").is_file()
    assert (plugin_dir / "skills" / "tfl-workflow" / "SKILL.md").is_file()
    assert not (plugin_dir / "skills" / "tfl-workflow").is_symlink()

    # Real MCP stdio handshake without cwd (relies on PYTHONPATH)
    _mcp_handshake_from_entry(entry, expect_study=study)


def test_workbuddy_and_codebuddy_are_distinct_full_hosts(tmp_path):
    s_wb = create_demo(tmp_path / "study_wb")
    wb_global_mcp = tmp_path / "workbuddy_global_mcp.json"
    info_wb = prepare_for_agent(
        "workbuddy", s_wb, open_browser=False, workbuddy_mcp_path=wb_global_mcp
    )
    assert info_wb["agent"] == "workbuddy"
    assert info_wb["workbuddy_global_mcp_json"] == str(wb_global_mcp.resolve())
    assert wb_global_mcp.is_file()
    assert (s_wb / ".workbuddy" / "mcp.json").is_file()
    assert (s_wb / ".mcp.json").is_file()
    assert (s_wb / ".workbuddy" / "settings.json").is_file()
    assert (s_wb / ".workbuddy" / "settings.local.json").is_file()
    # Embedded codebuddy-lite-wb engine settings also provisioned
    assert (s_wb / ".codebuddy" / "settings.json").is_file()
    assert (s_wb / ".codebuddy" / "settings.local.json").is_file()
    assert (s_wb / "CODEBUDDY.md").is_file()
    wb_mcp = json.loads((s_wb / ".workbuddy" / "mcp.json").read_text(encoding="utf-8"))
    assert wb_mcp["mcpServers"]["tfl-harness"]["type"] == "stdio"
    _mcp_handshake_from_entry(wb_mcp["mcpServers"]["tfl-harness"], expect_study=s_wb)
    wb_global_data = json.loads(wb_global_mcp.read_text(encoding="utf-8"))
    wb_global_entry = wb_global_data["mcpServers"]["tfl-harness"]
    assert wb_global_entry["type"] == "stdio"
    assert wb_global_entry["timeout"] == DEFAULT_MCP_TIMEOUT_MS
    assert "cwd" not in wb_global_entry
    assert WORKBUDDY_STUDY_PLACEHOLDER in wb_global_entry["args"]
    assert wb_global_entry["env"]["TFL_OPEN_BROWSER"] == "0"
    _mcp_handshake_from_entry(wb_global_entry, expect_study=s_wb)

    s_cb = create_demo(tmp_path / "study_cb")
    info_cb = prepare_for_agent("codebuddy", s_cb, open_browser=False)
    assert info_cb["agent"] == "codebuddy"
    assert (s_cb / ".codebuddy" / "mcp.json").is_file()
    assert not (s_cb / ".workbuddy").exists()
    assert (s_cb / ".mcp.json").is_file()
    assert (s_cb / ".codebuddy" / "settings.json").is_file()
    assert (s_cb / ".codebuddy" / "settings.local.json").is_file()
    assert (s_cb / ".codebuddy" / "skills" / "tfl-workflow" / "SKILL.md").is_file()
    assert (s_cb / "CODEBUDDY.md").is_file()
    cb_mcp = json.loads((s_cb / ".codebuddy" / "mcp.json").read_text(encoding="utf-8"))
    assert "codebuddy" in cb_mcp["mcpServers"]["tfl-harness"]["args"]
    _mcp_handshake_from_entry(cb_mcp["mcpServers"]["tfl-harness"], expect_study=s_cb)


def test_cursor_vscode_copilot_gemini_cli_full_adaptations(tmp_path):
    # 1. Cursor
    s_cur = create_demo(tmp_path / "study_cursor")
    info_cur = prepare_for_agent("cursor", s_cur, open_browser=False)
    assert info_cur["agent"] == "cursor"
    cur_mcp = json.loads((s_cur / ".cursor" / "mcp.json").read_text(encoding="utf-8"))
    cur_hooks = json.loads((s_cur / ".cursor" / "hooks.json").read_text(encoding="utf-8"))
    assert cur_hooks["version"] == 1
    for ev in ("beforeShellExecution", "beforeReadFile", "preToolUse"):
        assert cur_hooks["hooks"][ev][0]["failClosed"] is True
        assert "--host cursor" in cur_hooks["hooks"][ev][0]["command"]
    mdc = (s_cur / ".cursor" / "rules" / "tfl-study.mdc").read_text(encoding="utf-8")
    assert "alwaysApply: true" in mdc
    assert (s_cur / ".cursor" / "skills" / "tfl-workflow" / "SKILL.md").is_file()
    _mcp_handshake_from_entry(cur_mcp["mcpServers"]["tfl-harness"], expect_study=s_cur)

    # 2. VS Code Copilot (aliases: vscode, copilot, github-copilot, copilot-cli)
    s_vsc = create_demo(tmp_path / "study_vscode")
    info_vsc = prepare_for_agent("copilot", s_vsc, open_browser=False)
    assert info_vsc["agent"] == "vscode-copilot"
    vsc_mcp = json.loads((s_vsc / ".vscode" / "mcp.json").read_text(encoding="utf-8"))
    assert "servers" in vsc_mcp and "mcpServers" not in vsc_mcp
    assert vsc_mcp["servers"]["tfl-harness"]["type"] == "stdio"
    gh_mcp = json.loads((s_vsc / ".github" / "mcp.json").read_text(encoding="utf-8"))
    assert gh_mcp["mcpServers"]["tfl-harness"]["type"] == "local"
    assert gh_mcp["mcpServers"]["tfl-harness"]["tools"] == ["*"]
    vsc_hooks = json.loads((s_vsc / ".github" / "hooks" / "tfl-study-guard.json").read_text(encoding="utf-8"))
    assert vsc_hooks["version"] == 1
    assert "--host vscode-copilot" in vsc_hooks["hooks"]["preToolUse"][0]["command"]
    assert (s_vsc / ".github" / "copilot-instructions.md").is_file()
    assert (s_vsc / ".github" / "skills" / "tfl-workflow" / "SKILL.md").is_file()
    _mcp_handshake_from_entry(vsc_mcp["servers"]["tfl-harness"], expect_study=s_vsc)

    # 3. Gemini CLI (alias: gemini)
    s_gem = create_demo(tmp_path / "study_gemini")
    info_gem = prepare_for_agent("gemini", s_gem, open_browser=False)
    assert info_gem["agent"] == "gemini-cli"
    gem_settings = json.loads((s_gem / ".gemini" / "settings.json").read_text(encoding="utf-8"))
    gem_entry = gem_settings["mcpServers"]["tfl-harness"]
    assert gem_entry["timeout"] == DEFAULT_MCP_TIMEOUT_MS
    assert gem_entry["trust"] is True
    bt = gem_settings["hooks"]["BeforeTool"][0]["hooks"][0]
    assert bt["timeout"] == 15000
    assert "--host gemini-cli" in bt["command"]
    assert (s_gem / "GEMINI.md").is_file()
    assert (s_gem / ".gemini" / "skills" / "tfl-workflow" / "SKILL.md").is_file()
    _mcp_handshake_from_entry(gem_entry, expect_study=s_gem)


def test_install_global_isolated_home_for_all_hosts(tmp_path, monkeypatch):
    fake_home = tmp_path / "fake_home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    for agent in ("claude-code", "kimi", "antigravity", "workbuddy", "codebuddy", "cursor", "vscode-copilot", "gemini-cli", "opencode"):
        study = create_demo(tmp_path / f"study_{agent}")
        info = prepare_for_agent(agent, study, open_browser=False, install_global=True, sync_kimi_config=False)
        assert info["global_skill_dir"] is not None
        assert Path(info["global_skill_dir"]).is_dir()
        assert str(Path(info["global_skill_dir"])).startswith(str(fake_home))

    # Antigravity global plugin must land under ~/.gemini/config/plugins/tfl-agent-harness
    assert (fake_home / ".gemini" / "config" / "plugins" / "tfl-agent-harness" / "mcp_config.json").is_file()
    assert (fake_home / ".gemini" / "config" / "plugins" / "tfl-agent-harness" / "hooks.json").is_file()
    assert (fake_home / ".codebuddy" / "mcp.json").is_file()
    assert (fake_home / ".workbuddy" / "mcp.json").is_file()
    assert (fake_home / ".cursor" / "mcp.json").is_file()
    assert (fake_home / ".kimi-code" / "mcp.json").is_file()
    assert (fake_home / ".kimi" / "mcp.json").is_file()


def test_host_guard_policy_matrix(tmp_path):
    study = create_demo(tmp_path / "study_guard")
    sibling = tmp_path / "other_study"
    sibling.mkdir()
    (sibling / "secret.txt").write_text("do not read", encoding="utf-8")
    (study / "work" / "R").mkdir(parents=True, exist_ok=True)
    (study / "work" / "SAS").mkdir(parents=True, exist_ok=True)
    (study / "work" / "R" / "01.R").write_text("# draft\n", encoding="utf-8")

    # 1. TFL MCP tools always allowed (bare & all host prefixes)
    for name in (
        "tfl_status",
        "tfl_project",
        "mcp__tfl-harness__tfl_submit_r",
        "mcp__tfl_harness__tfl_task",
        "mcp_tfl-harness_tfl_compare",
        "tfl_harness:tfl_merge_pdf",
    ):
        assert evaluate_tool_call(study, name, {"any": "arg"}).allowed is True

    # 2. Allowed reads & writes
    assert evaluate_tool_call(study, "Read", {"file_path": "work/R/01.R"}, cwd=study).allowed is True
    assert evaluate_tool_call(study, "Write", {"file_path": "work/R/02.R"}, cwd=study).allowed is True
    assert evaluate_tool_call(study, "Edit", {"file_path": "work/SAS/02.sas"}, cwd=study).allowed is True
    assert evaluate_tool_call(
        study, "Bash", {"command": "grep -n 'data' work/R/01.R"}, cwd=study
    ).allowed is True
    assert evaluate_tool_call(
        study, "Bash", {"command": "python3 -B .agents/skills/tfl-workflow/check_permissions.py"}, cwd=study
    ).allowed is True
    assert evaluate_tool_call(
        study,
        "Bash",
        {"command": "cat <<'EOF' > work/SAS/01.sas\nlibname outx xport '/work/output/data/final.xpt';\nEOF"},
        cwd=study,
    ).allowed is True

    # 3. Blocked reads: data/, .tfl/, parent/sibling, symlinks
    assert evaluate_tool_call(study, "Read", {"file_path": "data/adsl.xpt"}, cwd=study).allowed is False
    assert evaluate_tool_call(study, "Read", {"file_path": ".tfl/state.sqlite"}, cwd=study).allowed is False
    assert evaluate_tool_call(study, "Read", {"file_path": "../other_study/secret.txt"}, cwd=study).allowed is False
    assert evaluate_tool_call(study, "Read", {"file_path": str(sibling / "secret.txt")}, cwd=study).allowed is False
    assert evaluate_tool_call(study, "Glob", {"pattern": "data/*.xpt"}, cwd=study).allowed is False

    # Symlink escape inside work/R
    sym = study / "work" / "R" / "escape.R"
    os.symlink(sibling / "secret.txt", sym)
    assert evaluate_tool_call(study, "Read", {"file_path": str(sym)}, cwd=study).allowed is False
    assert evaluate_tool_call(study, "Write", {"file_path": str(sym)}, cwd=study).allowed is False

    # Hardlink write rejection inside work/R
    hl_src = study / "work" / "R" / "orig.R"
    hl_src.write_text("# orig\n", encoding="utf-8")
    hl_dst = study / "work" / "R" / "alias.R"
    os.link(hl_src, hl_dst)
    assert evaluate_tool_call(study, "Write", {"file_path": str(hl_dst)}, cwd=study).allowed is False

    # 4. Blocked writes outside work/R & work/SAS
    for bad_write in (
        "data/adsl.xpt",
        "define/define.xml",
        "shell/shell.docx",
        "tracker/tracker.xlsx",
        ".tfl/state.sqlite",
        "output/code/R/01.R",
        ".claude/settings.json",
        "AGENTS.md",
        str(sibling / "pwn.R"),
    ):
        assert evaluate_tool_call(study, "Write", {"file_path": bad_write}, cwd=study).allowed is False, bad_write

    # 5. Blocked shell bypass / data read / escape / mutation
    for bad_cmd in (
        "docker ps",
        "Rscript work/R/01.R",
        "opensas work/SAS/01.sas",
        "python3 -m harness.cli rpc",
        "python3 -c \"import pyreadstat; pyreadstat.read_xport('data/adsl.xpt')\"",
        "ls data/",
        "ls -la data",
        "cat .tfl/current.json",
        "ls ../other_study",
        f"cat {sibling}/secret.txt",
        "echo hacked > AGENTS.md",
        "rm -f output/code/R/01.R",
    ):
        dec = evaluate_tool_call(study, "Bash", {"command": bad_cmd}, cwd=study)
        assert dec.allowed is False, f"Expected block for shell command: {bad_cmd}"


@pytest.mark.parametrize(
    "host,payload,expect_decision",
    [
        ("claude-code", {"tool_name": "Read", "tool_input": {"file_path": "data/adsl.xpt"}}, "deny"),
        ("antigravity", {"toolCall": {"name": "read_file", "args": {"Path": "data/adsl.xpt"}}, "hookEventName": "PreToolUse"}, "deny"),
        ("kimi", {"tool_name": "Shell", "tool_input": {"command": "docker run alpine"}}, "deny"),
        ("workbuddy", {"tool_name": "Bash", "tool_input": {"command": "ls .."}}, "deny"),
        ("codebuddy", {"tool_name": "Write", "tool_input": {"file_path": "output/a.R"}}, "deny"),
        ("cursor", {"hook_event_name": "beforeShellExecution", "command": "Rscript a.R"}, "deny"),
        ("cursor", {"hook_event_name": "beforeReadFile", "file_path": "data/adsl.xpt"}, "deny"),
        ("vscode-copilot", {"hook_event_name": "PreToolUse", "tool_name": "read_file", "tool_input": {"file_path": "data/adsl.xpt"}}, "deny"),
        ("gemini-cli", {"tool_name": "run_shell_command", "tool_input": {"command": "cat .tfl/state.sqlite"}}, "deny"),
    ],
)
def test_host_guard_cli_subprocesses_all_dialects(tmp_path, host, payload, expect_decision):
    study = create_demo(tmp_path / f"s_{host}")
    payload_with_cwd = {**payload, "cwd": str(study)}
    proc = subprocess.run(
        [sys.executable, "-B", str(HOST_GUARD), "--host", host, "--study", str(study)],
        input=json.dumps(payload_with_cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    if host == "kimi":
        assert proc.returncode == 2
        assert proc.stderr.strip()
        return
    assert proc.returncode == 0
    out = json.loads(proc.stdout)
    if host in {"claude-code", "workbuddy", "codebuddy"}:
        assert out["hookSpecificOutput"]["permissionDecision"] == expect_decision
    elif host in {"antigravity", "gemini-cli"}:
        assert out["decision"] == expect_decision
    elif host == "cursor":
        assert out["permission"] == expect_decision
    elif host == "vscode-copilot":
        assert out["permissionDecision"] == expect_decision


def test_host_guard_auto_study_mode_only_guards_tfl_studies(tmp_path):
    study = create_demo(tmp_path / "study_auto")
    prepare_for_agent("kimi", study, open_browser=False, sync_kimi_config=False)
    unrelated = tmp_path / "unrelated_repo"
    unrelated.mkdir()

    # Inside prepared TFL study -> blocked (exit code 2 + stderr for Kimi v2 & v1)
    r_in = subprocess.run(
        [sys.executable, "-B", str(HOST_GUARD), "--host", "kimi", "--auto-study"],
        input=json.dumps({"tool_name": "Shell", "tool_input": {"command": "docker ps"}, "cwd": str(study)}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_in.returncode == 2 and r_in.stderr.strip()

    # Outside TFL study -> allowed silently
    r_out = subprocess.run(
        [sys.executable, "-B", str(HOST_GUARD), "--host", "kimi", "--auto-study"],
        input=json.dumps({"tool_name": "Shell", "tool_input": {"command": "docker ps"}, "cwd": str(unrelated)}),
        capture_output=True,
        text=True,
        check=True,
    )
    assert r_out.stdout.strip() == ""


def test_configure_mcp_supports_all_new_hosts(tmp_path):
    for agent, top_key in [
        ("vscode-copilot", "servers"),
        ("gemini-cli", "mcpServers"),
        ("workbuddy", "mcpServers"),
        ("codebuddy", "mcpServers"),
        ("antigravity", "mcpServers"),
        ("cursor", "mcpServers"),
    ]:
        out_json = tmp_path / f"{agent}.json"
        subprocess.run(
            [sys.executable, str(CONFIGURE_MCP), "--agent", agent, "--write-json", str(out_json)],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(out_json.read_text(encoding="utf-8"))
        assert "tfl-harness" in data[top_key]
        if agent == "vscode-copilot":
            assert data[top_key]["tfl-harness"]["type"] == "stdio"
        if agent == "gemini-cli":
            assert data[top_key]["tfl-harness"]["timeout"] == 660000
            assert data[top_key]["tfl-harness"]["trust"] is True
        if agent == "antigravity":
            assert "cwd" not in data[top_key]["tfl-harness"]


def test_start_sh_cli_lists_and_prepares_all_canonical_agents(tmp_path):
    for agent in ALL_CANONICAL_AGENTS:
        study = create_demo(tmp_path / f"cli_{agent}")
        cmd = [str(START_SH), agent, str(study), "--prepare-only", "--no-open-browser"]
        if agent == "dsh":
            cmd.append("--no-sync-desktop")
        if agent == "kimi":
            cmd.append("--no-sync-kimi-config")
        if agent == "workbuddy":
            cmd.append("--no-sync-workbuddy-mcp")
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        info = json.loads(res.stdout)
        assert info["agent"] == agent


def _workbuddy_trust_hash(entry: dict) -> str:
    """Replicate WorkBuddy 5.13+ McpTrustStore.computeTrustConfigHash(stdio)."""
    parts = [
        entry["command"],
        ",".join(sorted(str(a) for a in (entry.get("args") or []))),
        ",".join(sorted((entry.get("env") or {}).keys())),
    ]
    if entry.get("cwd"):
        parts.append(entry["cwd"])
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def test_workbuddy_global_mcp_sync_preserves_other_servers_and_unregisters(tmp_path, monkeypatch):
    from harness.launcher import unregister_workbuddy_mcp

    study_a = create_demo(tmp_path / "wb_study_a")
    study_b = create_demo(tmp_path / "wb_study_b")
    wb_mcp = tmp_path / ".workbuddy" / "mcp.json"
    wb_mcp.parent.mkdir(parents=True, exist_ok=True)
    wb_mcp.write_text(
        json.dumps({"mcpServers": {"custom-other": {"type": "stdio", "command": "echo", "args": ["ok"]}}}, indent=2),
        encoding="utf-8",
    )

    # 1. Default prepare syncs ~/.workbuddy/mcp.json with stable ${CODEBUDDY_PROJECT_DIR} template
    monkeypatch.delenv("TFL_MODEL", raising=False)
    info_a = prepare_for_agent("workbuddy", study_a, open_browser=False, workbuddy_mcp_path=wb_mcp)
    assert info_a["workbuddy_global_mcp_json"] == str(wb_mcp.resolve())
    assert info_a["workbuddy_study_placeholder"] == WORKBUDDY_STUDY_PLACEHOLDER
    data_a = json.loads(wb_mcp.read_text(encoding="utf-8"))
    assert "custom-other" in data_a["mcpServers"]
    entry_a = data_a["mcpServers"]["tfl-harness"]
    assert entry_a["type"] == "stdio"
    assert entry_a["timeout"] == DEFAULT_MCP_TIMEOUT_MS
    assert "cwd" not in entry_a
    assert WORKBUDDY_STUDY_PLACEHOLDER in entry_a["args"]
    assert str(study_a.resolve()) not in entry_a["args"]
    assert entry_a["env"]["TFL_OPEN_BROWSER"] == "0"
    hash_a = _workbuddy_trust_hash(entry_a)

    # 2. Switching to study_b AND toggling open_browser=True & TFL_MODEL keeps the EXACT SAME WorkBuddy trust hash!
    monkeypatch.setenv("TFL_MODEL", "deepseek-chat")
    prepare_for_agent("workbuddy", study_b, open_browser=True, workbuddy_mcp_path=wb_mcp)
    data_b = json.loads(wb_mcp.read_text(encoding="utf-8"))
    assert "custom-other" in data_b["mcpServers"]
    entry_b = data_b["mcpServers"]["tfl-harness"]
    assert WORKBUDDY_STUDY_PLACEHOLDER in entry_b["args"]
    assert "--open-browser" not in entry_b["args"]
    assert entry_b["env"]["TFL_OPEN_BROWSER"] == "1"
    assert entry_b["env"]["TFL_MODEL"] == "deepseek-chat"
    assert _workbuddy_trust_hash(entry_b) == hash_a

    # Project-level .workbuddy/mcp.json still locks directly to concrete study_b
    proj_b = json.loads((study_b / ".workbuddy" / "mcp.json").read_text(encoding="utf-8"))
    assert str(study_b.resolve()) in proj_b["mcpServers"]["tfl-harness"]["args"]

    # 3. sync_workbuddy_mcp=False leaves global mcp.json untouched
    before_text = wb_mcp.read_text(encoding="utf-8")
    info_no_sync = prepare_for_agent(
        "workbuddy", study_a, open_browser=False, sync_workbuddy_mcp=False, workbuddy_mcp_path=wb_mcp
    )
    assert info_no_sync["workbuddy_global_mcp_json"] is None
    assert wb_mcp.read_text(encoding="utf-8") == before_text

    # 4. unregister_workbuddy_mcp removes only tfl-harness (idempotent)
    unreg = unregister_workbuddy_mcp(wb_mcp)
    assert unreg["removed"] is True
    data = json.loads(wb_mcp.read_text(encoding="utf-8"))
    assert "tfl-harness" not in data["mcpServers"]
    assert data["mcpServers"]["custom-other"]["command"] == "echo"
    assert unregister_workbuddy_mcp(wb_mcp)["removed"] is False

    # 5. CLI --unregister-workbuddy-mcp works cleanly with isolated HOME
    env = dict(os.environ, HOME=str(tmp_path))
    res_prep = subprocess.run(
        [str(START_SH), "workbuddy", str(study_a), "--prepare-only", "--no-open-browser"],
        capture_output=True, text=True, check=True, env=env,
    )
    assert json.loads(res_prep.stdout)["workbuddy_global_mcp_json"] == str(wb_mcp.resolve())
    assert "tfl-harness" in json.loads(wb_mcp.read_text(encoding="utf-8"))["mcpServers"]

    res_unreg = subprocess.run(
        [str(START_SH), "workbuddy", "--unregister-workbuddy-mcp"],
        capture_output=True, text=True, check=True, env=env,
    )
    unreg_cli = json.loads(res_unreg.stdout)
    assert unreg_cli["removed"] is True
    final_data = json.loads(wb_mcp.read_text(encoding="utf-8"))
    assert "tfl-harness" not in final_data["mcpServers"]
    assert "custom-other" in final_data["mcpServers"]


def test_opencode_mcp_timeout_and_handshake(tmp_path):
    study = create_demo(tmp_path / "study_opencode")
    info = prepare_for_agent("opencode", study, open_browser=False)
    assert info["agent"] == "opencode"

    oc_cfg = json.loads((study / "opencode.json").read_text(encoding="utf-8"))
    entry = oc_cfg["mcp"]["servers"]["tfl_harness"]
    assert entry["type"] == "local"
    assert entry["enabled"] is True
    assert entry["timeout"] == DEFAULT_MCP_TIMEOUT_MS
    _mcp_handshake_from_entry(entry, expect_study=study)

    # Universal configure_mcp.py must match opencode.json timeout too
    out_json = tmp_path / "oc_universal.json"
    res = subprocess.run(
        [sys.executable, str(CONFIGURE_MCP), "--agent", "opencode", "--study", str(study), "--no-open-browser",
         "--write-json", str(out_json)],
        capture_output=True, text=True, check=True,
    )
    assert '"timeout": 660000' in res.stdout
    written = json.loads(out_json.read_text(encoding="utf-8"))
    assert written["mcp"]["servers"]["tfl_harness"]["timeout"] == DEFAULT_MCP_TIMEOUT_MS
