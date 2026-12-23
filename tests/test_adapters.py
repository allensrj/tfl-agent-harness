"""Tests for Codex adapter, check_permissions.py, and Universal MCP configuration helper."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

from adapters.codex.prepare_study import BLOCK_END, BLOCK_START, PERM_END, PERM_START, prepare_study
from scripts.create_demo import create_demo

HARNESS_ROOT = Path(__file__).resolve().parents[1]
CHECK_PERMS = HARNESS_ROOT / "skills" / "tfl-workflow" / "check_permissions.py"
CONFIGURE_MCP = HARNESS_ROOT / "adapters" / "universal-mcp" / "configure_mcp.py"


def test_codex_prepare_study_idempotent_and_conflict_guard(tmp_path):
    import tomllib

    study = create_demo(tmp_path / "study")
    info = prepare_study(study, open_browser=False)

    cfg = Path(info["codex_config"]).read_text(encoding="utf-8")
    assert PERM_START in cfg and PERM_END in cfg
    assert BLOCK_START in cfg and BLOCK_END in cfg
    parsed = tomllib.loads(cfg)
    assert parsed["default_permissions"] == "tfl-study"
    assert parsed["approval_policy"]["granular"]["mcp_elicitations"] is False
    assert parsed["approval_policy"]["granular"]["sandbox_approval"] is False
    assert "sandbox_mode" not in parsed
    assert "profiles" not in parsed
    fs = parsed["permissions"]["tfl-study"]["filesystem"]
    assert fs[":root"] == "read"
    assert fs[str(study.resolve().parent)] == "none"
    assert fs[str(study.resolve())] == "read"
    assert fs[str((study / "data").resolve())] == "none"
    assert fs[str((study / ".tfl").resolve())] == "none"
    assert fs[str((study / "work" / "R").resolve())] == "write"
    assert fs[str((study / "work" / "SAS").resolve())] == "write"
    assert parsed["mcp_servers"]["tfl_harness"]["default_tools_approval_mode"] == "approve"
    assert parsed["mcp_servers"]["tfl_harness"]["args"][:4] == [
        "-m", "harness.mcp_server", "--study", str(study.resolve()),
    ]
    assert "PATH" in parsed["mcp_servers"]["tfl_harness"]["env"]
    skill_dir = study / ".agents" / "skills" / "tfl-workflow"
    assert skill_dir.is_dir() and not skill_dir.is_symlink()
    assert (skill_dir / "SKILL.md").is_file()
    assert (skill_dir / "check_permissions.py").is_file()
    assert (skill_dir / ".tfl-managed-skill").is_file()
    assert info["created_agents_md"] is True

    # Custom user content in AGENTS.md and outside managed config block is preserved on re-run
    (study / "AGENTS.md").write_text("# Custom study guide\n", encoding="utf-8")
    Path(info["codex_config"]).write_text('model = "gpt-5"\n\n' + cfg, encoding="utf-8")
    info2 = prepare_study(study, open_browser=True)
    assert info2["created_agents_md"] is False
    assert (study / "AGENTS.md").read_text(encoding="utf-8") == "# Custom study guide\n"
    cfg2 = Path(info2["codex_config"]).read_text(encoding="utf-8")
    parsed2 = tomllib.loads(cfg2)
    assert parsed2["default_permissions"] == "tfl-study"
    assert parsed2["model"] == "gpt-5"
    assert "--open-browser" in parsed2["mcp_servers"]["tfl_harness"]["args"]

    # Conflicting custom section outside managed markers raises ValueError
    Path(info["codex_config"]).write_text("[mcp_servers.tfl_harness]\ncommand = 'other'\n", encoding="utf-8")
    with pytest.raises(ValueError, match="冲突"):
        prepare_study(study)

    # Conflicting legacy sandbox_mode outside managed markers also raises ValueError
    Path(info["codex_config"]).write_text('sandbox_mode = "workspace-write"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="冲突"):
        prepare_study(study)


def test_check_permissions_detects_writable_vs_readonly_inputs(tmp_path):
    study = create_demo(tmp_path / "study")
    prepare_study(study, open_browser=False)

    # Normal writable workspace should fail read-only probe
    res_rw = subprocess.run(
        [sys.executable, "-B", str(CHECK_PERMS), str(study)],
        capture_output=True, text=True, check=False,
    )
    assert res_rw.returncode == 1
    payload_rw = json.loads(res_rw.stdout)
    assert payload_rw["ok"] is False
    assert payload_rw["writable_violations"]

    # Lock protected files read-only (0444) -> check_permissions passes without modifying any file
    locked: list[tuple[Path, int]] = []
    try:
        candidates = [study / "AGENTS.md", study / "tfl-project.json"]
        for kind in ("data", "tracker", "define", "shell"):
            candidates.extend(p for p in (study / kind).iterdir() if p.is_file())
        for path in candidates:
            if path.is_file():
                locked.append((path, stat.S_IMODE(path.stat().st_mode)))
                os.chmod(path, 0o444)

        res_ro = subprocess.run(
            [sys.executable, "-B", str(CHECK_PERMS), str(study)],
            capture_output=True, text=True, check=False,
        )
        assert res_ro.returncode == 0, res_ro.stdout
        payload_ro = json.loads(res_ro.stdout)
        assert payload_ro["ok"] is True
        assert payload_ro["checked_protected_files"] >= 4
        assert payload_ro["draft_dirs_writable"]["work/R"] is True
    finally:
        for path, mode in locked:
            os.chmod(path, mode)


def test_universal_mcp_configure_script_for_all_agents(tmp_path):
    out_json = tmp_path / "mcp.json"
    skills_dir = tmp_path / "skills"

    for agent in ("claude-code", "antigravity", "kimi", "cursor", "deepseek", "generic"):
        res = subprocess.run(
            [sys.executable, str(CONFIGURE_MCP), "--agent", agent, "--write-json", str(out_json)],
            capture_output=True, text=True, check=True,
        )
        assert "tfl-harness" in res.stdout
        written = json.loads(out_json.read_text(encoding="utf-8"))
        entry = written["mcpServers"]["tfl-harness"]
        assert "harness.mcp_server" in entry["args"]
        assert "--host" in entry["args"] and agent in entry["args"]

    # TOML output for codex-cli + skill symlink installation
    res_toml = subprocess.run(
        [sys.executable, str(CONFIGURE_MCP), "--agent", "codex-cli", "--install-skill", str(skills_dir)],
        capture_output=True, text=True, check=True,
    )
    assert "[mcp_servers.tfl_harness]" in res_toml.stdout
    assert (skills_dir / "tfl-workflow").is_symlink()
    assert (skills_dir / "tfl-workflow" / "SKILL.md").is_file()


def test_unified_launcher_prepares_pi_codex_dsh_workbuddy(tmp_path):
    import yaml

    start_sh = HARNESS_ROOT / "start.sh"

    # 1. Pi
    s_pi = create_demo(tmp_path / "study_pi")
    r_pi = subprocess.run([str(start_sh), "pi", str(s_pi), "--prepare-only"], capture_output=True, text=True, check=True)
    d_pi = json.loads(r_pi.stdout)
    assert d_pi["agent"] == "pi"
    assert d_pi["extension"].endswith(".pi/extensions/tfl.ts")

    # 2. Codex
    s_codex = create_demo(tmp_path / "study_codex")
    r_codex = subprocess.run([str(start_sh), "codex", str(s_codex), "--prepare-only"], capture_output=True, text=True, check=True)
    d_codex = json.loads(r_codex.stdout)
    assert d_codex["agent"] == "codex"
    assert 'default_tools_approval_mode = "approve"' in Path(d_codex["codex_config"]).read_text(encoding="utf-8")

    # 3. DeepSeek Harness (dsh) with isolated temp desktop patch
    s_dsh = create_demo(tmp_path / "study_dsh")
    r_dsh = subprocess.run(
        [str(start_sh), "dsh", str(s_dsh), "--prepare-only", "--no-sync-desktop"],
        capture_output=True, text=True, check=True,
    )
    d_dsh = json.loads(r_dsh.stdout)
    assert d_dsh["agent"] == "dsh"
    patch = yaml.safe_load(Path(d_dsh["patch_file"]).read_text(encoding="utf-8"))
    inserted = patch[0]["insert"][0]
    assert inserted["name"] == "@deepseek-ai/dsh-mcp-client"
    assert inserted["config"]["serverName"] == "tfl_harness"
    assert inserted["config"]["toolCallTimeoutMs"] == 660000
    assert (s_dsh / ".dsh" / "skills" / "tfl-workflow" / "SKILL.md").is_file()
    assert not (s_dsh / ".dsh" / "skills" / "tfl-workflow").is_symlink()
    assert (s_dsh / ".agents" / "skills" / "tfl-workflow" / "SKILL.md").is_file()

    # 4. WorkBuddy
    s_wb = create_demo(tmp_path / "study_wb")
    r_wb = subprocess.run(
        [str(start_sh), "workbuddy", str(s_wb), "--prepare-only", "--no-sync-workbuddy-mcp"],
        capture_output=True, text=True, check=True,
    )
    d_wb = json.loads(r_wb.stdout)
    assert d_wb["agent"] == "workbuddy"
    wb_mcp = json.loads(Path(d_wb["project_mcp_json"]).read_text(encoding="utf-8"))
    assert "tfl-harness" in wb_mcp["mcpServers"]
    assert wb_mcp["mcpServers"]["tfl-harness"]["type"] == "stdio"
    assert "--host" in wb_mcp["mcpServers"]["tfl-harness"]["args"]
    assert "workbuddy" in wb_mcp["mcpServers"]["tfl-harness"]["args"]
    assert (s_wb / ".workbuddy" / "skills" / "tfl-workflow" / "SKILL.md").is_file()
    assert not (s_wb / ".workbuddy" / "skills" / "tfl-workflow").is_symlink()
    assert (s_wb / ".agents" / "skills" / "tfl-workflow" / "SKILL.md").is_file()


def test_dsh_desktop_mcp_manager_sync_preserves_js_tags_and_guards_conflicts(tmp_path):
    from harness.launcher import DSH_BLOCK_END, DSH_BLOCK_START, prepare_for_agent

    study_a = create_demo(tmp_path / "study_a")
    study_b = create_demo(tmp_path / "study_b")
    desktop_patch = tmp_path / "cordis.patch.yml"

    # Existing DSH desktop patch with !!js expression and an unmarked trailing tfl_harness block
    desktop_patch.write_text(
        "# header\n"
        "- id: custom-plugin\n"
        "  config:\n"
        "    expr: !!js process.env.USER\n"
        "- id: mcp-manager\n"
        "  config:\n"
        "    servers:\n"
        "      tfl_harness:\n"
        "        transport: stdio\n"
        "        command: old\n",
        encoding="utf-8",
    )

    info_a = prepare_for_agent("dsh", study_a, dsh_desktop_patch=desktop_patch)
    assert info_a["desktop_mcp_synced"] == str(desktop_patch)
    txt_a = desktop_patch.read_text(encoding="utf-8")
    assert "expr: !!js process.env.USER" in txt_a
    assert DSH_BLOCK_START in txt_a and DSH_BLOCK_END in txt_a
    assert str(study_a.resolve()) in txt_a

    # Switching to study_b cleanly replaces the managed block
    prepare_for_agent("dsh", study_b, dsh_desktop_patch=desktop_patch)
    txt_b = desktop_patch.read_text(encoding="utf-8")
    assert "expr: !!js process.env.USER" in txt_b
    assert str(study_b.resolve()) in txt_b
    assert str(study_a.resolve()) not in txt_b

    # If user has another MCP server inside an unmarked mcp-manager block, refuse to clobber it
    desktop_patch.write_text(
        "- id: mcp-manager\n"
        "  config:\n"
        "    servers:\n"
        "      other_server:\n"
        "        transport: stdio\n"
        "        command: foo\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="其他 MCP 服务"):
        prepare_for_agent("dsh", study_a, dsh_desktop_patch=desktop_patch)


def test_windows_batch_scripts_and_launcher_compat(tmp_path, monkeypatch):
    from harness import launcher

    start_bat = HARNESS_ROOT / "start.bat"
    setup_bat = HARNESS_ROOT / "scripts" / "setup.bat"
    assert start_bat.is_file()
    assert setup_bat.is_file()

    start_text = start_bat.read_text(encoding="ascii")
    setup_text = setup_bat.read_text(encoding="ascii")
    assert "harness.launcher" in start_text
    assert ".venv\\Scripts\\python.exe" in start_text
    assert "uv sync --frozen" in setup_text
    assert 'install -e ".[dev]"' in setup_text

    # Proxy launcher.os instead of mutating stdlib os.name so pathlib.Path stays PosixPath on macOS/Linux.
    from types import SimpleNamespace

    fake_os = SimpleNamespace(
        name="nt",
        environ={**os.environ, "LOCALAPPDATA": str(tmp_path / "LocalAppData")},
        defpath=os.defpath,
    )
    spaced_study = tmp_path / "My Study"
    spaced_study.mkdir()
    study = create_demo(tmp_path / "oc_study")
    monkeypatch.setattr(launcher, "os", fake_os)
    monkeypatch.setattr(launcher, "_harness_python", lambda: r"C:\My Harness\.venv\Scripts\python.exe")
    cmd = launcher._guard_command("claude-code", study=spaced_study)
    assert cmd.startswith('"C:\\My Harness\\.venv\\Scripts\\python.exe"')
    assert "'" not in cmd
    assert str(spaced_study) in cmd

    # OpenCode permission globs must use forward slashes and include LOCALAPPDATA tool-output on Windows
    local_app = tmp_path / "LocalAppData"
    info = launcher.prepare_for_agent("opencode", study)
    oc_cfg = json.loads(Path(info["project_mcp_json"]).read_text(encoding="utf-8"))
    ext_rules = oc_cfg["permission"]["external_directory"]
    read_rules = oc_cfg["permission"]["read"]
    expected_out = (str(local_app / "opencode" / "tool-output").replace("\\", "/")) + "/**"
    assert ext_rules.get(expected_out) == "allow"
    assert read_rules.get(expected_out) == "allow"
    for rule_map in (ext_rules, read_rules):
        for pat in rule_map:
            if pat.endswith("/**"):
                assert "\\" not in pat
