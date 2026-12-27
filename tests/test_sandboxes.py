"""Tests for prebuilt GHCR sandbox resolution, scripts/sandboxes.py, setup scripts, and Codespaces config."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest
import yaml

from harness.common import HarnessError
from harness.project import (
    DEFAULT_IMAGE_REGISTRY,
    HARNESS_ROOT,
    Project,
    docker_command,
    initialize,
    prebuilt_image_candidates,
    resolve_docker_context,
)
from harness.host_guard import evaluate_tool_call
from harness.runner import image_info, sandbox_command
from scripts import sandboxes
from scripts.create_demo import create_demo


def test_publish_sandboxes_workflow_structure():
    wf_path = HARNESS_ROOT / ".github" / "workflows" / "publish-sandboxes.yml"
    assert wf_path.is_file()
    wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    # PyYAML parses the YAML key `on` as boolean True in YAML 1.1
    triggers = wf.get("on") or wf.get(True)
    assert "workflow_dispatch" in triggers
    assert wf["permissions"]["packages"] == "write"
    job = wf["jobs"]["build-and-publish"]
    includes = job["strategy"]["matrix"]["include"]
    by_name = {item["image_name"]: item for item in includes}
    assert by_name["tfl-r-sandbox"]["version_tag"] == "4.5.2"
    assert by_name["tfl-r-sandbox"]["context"] == "sandbox"
    assert by_name["tfl-sas-sandbox"]["version_tag"] == "0.9.1"
    assert by_name["tfl-sas-sandbox"]["context"] == "sandbox/sas"
    build_step = next(s for s in job["steps"] if "build-push-action" in s.get("uses", ""))
    assert build_step["with"]["platforms"] == "linux/amd64,linux/arm64"


def test_devcontainer_and_setup_scripts_integrity():
    dc_path = HARNESS_ROOT / ".devcontainer" / "devcontainer.json"
    post_create = HARNESS_ROOT / ".devcontainer" / "post-create.sh"
    assert dc_path.is_file() and post_create.is_file()
    dc = json.loads(dc_path.read_text(encoding="utf-8"))
    assert any("docker-in-docker" in key for key in dc["features"])
    assert ".devcontainer/post-create.sh" in dc["postCreateCommand"]

    assert not (HARNESS_ROOT / "scripts" / "install.ps1").exists()

    setup_bat = HARNESS_ROOT / "scripts" / "setup.bat"
    assert setup_bat.is_file()
    raw_bat = setup_bat.read_bytes()
    assert b"\r\n" in raw_bat
    assert b"\n" not in raw_bat.replace(b"\r\n", b"")
    bat_text = raw_bat.decode("ascii")
    for token in (
        "PYTHONUTF8=1",
        "--help",
        "--mirror",
        "--pull-images",
        "--build-images",
        "--registry",
        "--docker-context",
        "--only",
        "--fallback-build",
        "uv sync --frozen",
        "sandboxes.py",
    ):
        assert token in bat_text
    assert "install.ps1" not in bat_text.lower()
    assert "powershell" not in bat_text.lower()
    for line in bat_text.splitlines():
        if line.lstrip().lower().startswith("if "):
            assert "%errorlevel%" not in line.lower(), f"Avoid %ERRORLEVEL% in IF line: {line}"

    setup_sh = HARNESS_ROOT / "scripts" / "setup.sh"
    assert setup_sh.is_file()
    sh_text = setup_sh.read_text(encoding="utf-8")
    for token in ("--mirror", "--pull-images", "--docker-context", "sandboxes.py", "uv sync --frozen"):
        assert token in sh_text


def test_docs_use_cmd_only_without_powershell():
    rel_paths = (
        "README.md",
        "README.zh-CN.md",
        "AGENT_README.md",
        "llms.txt",
        "adapters/codex/README.md",
        "adapters/pi/README.md",
        "scripts/sandboxes.py",
        "scripts/setup.bat",
    )
    for rel in rel_paths:
        text = (HARNESS_ROOT / rel).read_text(encoding="utf-8").lower()
        assert "install.ps1" not in text, f"Unexpected install.ps1 reference in {rel}"
        assert "powershell" not in text, f"Unexpected PowerShell reference in {rel}"


def test_prebuilt_image_candidates(monkeypatch):
    monkeypatch.delenv("TFL_IMAGE_REGISTRY", raising=False)
    r_refs = prebuilt_image_candidates("tfl-r-sandbox")
    assert r_refs == [
        f"{DEFAULT_IMAGE_REGISTRY}/tfl-r-sandbox:4.5.2",
        f"{DEFAULT_IMAGE_REGISTRY}/tfl-r-sandbox:latest",
    ]
    assert prebuilt_image_candidates("tfl-r-sandbox:latest") == r_refs

    sas_refs = prebuilt_image_candidates("tfl-sas-sandbox:0.9.1")
    assert sas_refs[0] == f"{DEFAULT_IMAGE_REGISTRY}/tfl-sas-sandbox:0.9.1"

    monkeypatch.setenv("TFL_IMAGE_REGISTRY", "registry.cn-hangzhou.aliyuncs.com/demo/")
    custom_refs = prebuilt_image_candidates("tfl-r-sandbox")
    assert custom_refs[0] == "registry.cn-hangzhou.aliyuncs.com/demo/tfl-r-sandbox:4.5.2"
    assert f"{DEFAULT_IMAGE_REGISTRY}/tfl-r-sandbox:4.5.2" in custom_refs

    assert prebuilt_image_candidates("my-custom-r-image:1.0") == []


def test_image_info_falls_back_to_local_prebuilt_ref_without_pull(tmp_path, monkeypatch):
    root = create_demo(tmp_path / "study")
    project = Project(root)
    monkeypatch.delenv("TFL_IMAGE_REGISTRY", raising=False)
    monkeypatch.setattr("harness.runner.shutil.which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr("harness.runner._resolve_local_image_id", lambda img: None)

    expected_ref = f"{DEFAULT_IMAGE_REGISTRY}/tfl-r-sandbox:4.5.2"
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[:3] == ["docker", "image", "inspect"] and cmd[3] == expected_ref:
            payload = json.dumps([{"Id": "sha256:prebuilt123", "RepoDigests": [f"{expected_ref}@sha256:abc"]}])
            return subprocess.CompletedProcess(cmd, 0, stdout=payload, stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="No such image")

    monkeypatch.setattr("harness.runner.subprocess.run", fake_run)
    info = image_info(project, language="r")
    assert info["id"] == "sha256:prebuilt123"
    assert all(cmd[:2] != ["docker", "pull"] for cmd in calls)


def test_image_info_missing_message_recommends_pull_and_build(tmp_path, monkeypatch):
    root = create_demo(tmp_path / "study")
    project = Project(root)
    monkeypatch.setattr("harness.runner.shutil.which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr("harness.runner._resolve_local_image_id", lambda img: None)
    monkeypatch.setattr(
        "harness.runner.subprocess.run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="No such image"),
    )
    with pytest.raises(HarnessError) as exc_info:
        image_info(project, language="sas")
    assert exc_info.value.code == "SANDBOX_UNAVAILABLE"
    assert "sandboxes.py pull" in exc_info.value.message
    assert "docker build" in exc_info.value.message


def test_sandboxes_cli_pull_skip_and_tag(monkeypatch):
    monkeypatch.setattr(sandboxes, "_docker_available", lambda: ("/usr/bin/docker", True))
    monkeypatch.setattr(sandboxes, "_find_local_sandbox", lambda cli, key: "tfl-r-sandbox" if key == "r" else None)

    executed: list[list[str]] = []

    def fake_run(cmd):
        executed.append(cmd)
        return 0

    monkeypatch.setattr(sandboxes, "_run_streaming", fake_run)
    rc = sandboxes.cmd_pull(SimpleNamespace(only="all", registry="mirror.example.com/org", force=False, fallback_build=False))
    assert rc == 0
    assert executed == [
        ["/usr/bin/docker", "pull", "mirror.example.com/org/tfl-sas-sandbox:0.9.1"],
        ["/usr/bin/docker", "tag", "mirror.example.com/org/tfl-sas-sandbox:0.9.1", "tfl-sas-sandbox:0.9.1"],
    ]


def test_sandboxes_cli_pull_fallback_build(monkeypatch):
    monkeypatch.setattr(sandboxes, "_docker_available", lambda: ("/usr/bin/docker", True))
    monkeypatch.setattr(sandboxes, "_find_local_sandbox", lambda cli, key: None)
    monkeypatch.setattr(sandboxes, "_run_streaming", lambda cmd: 1)
    built: list[str] = []
    monkeypatch.setattr(sandboxes, "_build_one", lambda cli, key: (built.append(key), True)[1])

    rc = sandboxes.cmd_pull(SimpleNamespace(only="r", registry=None, force=False, fallback_build=True))
    assert rc == 0
    assert built == ["r"]


def test_sandboxes_cli_load_auto_tags(tmp_path, monkeypatch):
    archive = tmp_path / "sandboxes.tar"
    archive.write_bytes(b"fake")
    monkeypatch.setattr(sandboxes, "_docker_available", lambda: ("/usr/bin/docker", True))
    monkeypatch.setattr(sandboxes, "_inspect_local", lambda cli, ref: False)
    monkeypatch.setattr(sandboxes, "_find_local_sandbox", lambda cli, key: None)

    stdout = (
        "Loaded image: ghcr.io/allensrj/tfl-r-sandbox:4.5.2\n"
        "Loaded image: ghcr.io/allensrj/tfl-sas-sandbox:0.9.1\n"
    )
    monkeypatch.setattr(
        sandboxes.subprocess,
        "run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr=""),
    )
    tagged: list[list[str]] = []
    monkeypatch.setattr(sandboxes, "_run_streaming", lambda cmd: (tagged.append(cmd), 0)[1])

    assert sandboxes.cmd_load(SimpleNamespace(archive=str(archive))) == 0
    assert ["/usr/bin/docker", "tag", "ghcr.io/allensrj/tfl-r-sandbox:4.5.2", "tfl-r-sandbox"] in tagged
    assert ["/usr/bin/docker", "tag", "ghcr.io/allensrj/tfl-sas-sandbox:0.9.1", "tfl-sas-sandbox:0.9.1"] in tagged


def test_sandboxes_cli_doctor_json(monkeypatch, capsys):
    monkeypatch.setattr(sandboxes, "_docker_available", lambda: ("/usr/bin/docker", False))
    rc = sandboxes.cmd_doctor(SimpleNamespace(json=True, strict=False))
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["python_ok"] is True
    assert data["deps_ok"] is True
    assert data["ready_for_stages_1_to_3"] is True
    assert data["ready_for_execution"] is False

    rc_strict = sandboxes.cmd_doctor(SimpleNamespace(json=False, strict=True))
    assert rc_strict == 1


def test_resolve_docker_context_and_command(monkeypatch):
    monkeypatch.delenv("TFL_DOCKER_CONTEXT", raising=False)
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    assert resolve_docker_context() is None
    assert docker_command() == ["docker"]

    monkeypatch.setenv("DOCKER_CONTEXT", "kiri")
    assert resolve_docker_context() == "kiri"
    assert docker_command() == ["docker", "--context", "kiri"]

    monkeypatch.setenv("TFL_DOCKER_CONTEXT", "desktop-linux")
    assert resolve_docker_context() == "desktop-linux"
    assert resolve_docker_context("kiri") == "kiri"
    assert resolve_docker_context("") is None
    assert docker_command("docker", docker_context="kiri") == ["docker", "--context", "kiri"]

    for bad in ("--host=unix:///tmp/x", "kiri;rm", "-bad", "a b"):
        with pytest.raises(HarnessError) as exc_info:
            resolve_docker_context(bad)
        assert exc_info.value.code == "CONFIG_INVALID"


def test_runner_uses_env_docker_context(tmp_path, monkeypatch):
    root = create_demo(tmp_path / "study")
    with pytest.raises(HarnessError) as exc_info:
        initialize(str(root), execution={"docker_context": "kiri"})
    assert exc_info.value.code == "CONFIG_INVALID"

    project = Project(root)
    monkeypatch.setenv("TFL_DOCKER_CONTEXT", "kiri")
    monkeypatch.setattr("harness.runner.shutil.which", lambda name: "/usr/bin/docker")
    seen: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        seen.append(cmd)
        payload = json.dumps([{"Id": "sha256:kiri123", "RepoDigests": []}])
        return subprocess.CompletedProcess(cmd, 0, stdout=payload, stderr="")

    monkeypatch.setattr("harness.runner.subprocess.run", fake_run)
    info = image_info(project, language="r")
    assert info["id"] == "sha256:kiri123"
    assert seen[0][:4] == ["docker", "--context", "kiri", "image"]

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    cmd, _name = sandbox_command(
        project,
        run_dir,
        info,
        root / "data",
        tmp_path / "spec.json",
        language="r",
    )
    assert cmd[:4] == ["docker", "--context", "kiri", "run"]


def test_sandboxes_cli_context_flag(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sandboxes, "_docker_available", lambda context=None: ("/usr/bin/docker", True))
    monkeypatch.setattr(sandboxes, "_find_local_sandbox", lambda cli, key, context=None: None)
    monkeypatch.setattr(sandboxes, "_inspect_local", lambda cli, ref, context=None: False)
    executed: list[list[str]] = []
    monkeypatch.setattr(sandboxes, "_run_streaming", lambda cmd: (executed.append(cmd), 0)[1])

    assert sandboxes.cmd_pull(
        SimpleNamespace(only="r", registry=None, context="kiri", force=False, fallback_build=False)
    ) == 0
    assert executed[0][:4] == ["/usr/bin/docker", "--context", "kiri", "pull"]
    assert executed[1][:4] == ["/usr/bin/docker", "--context", "kiri", "tag"]

    archive = tmp_path / "s.tar"
    archive.write_bytes(b"fake")
    load_cmds: list[list[str]] = []

    def fake_load_run(cmd, **kwargs):
        load_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="Loaded image: tfl-r-sandbox:latest\n", stderr="")

    monkeypatch.setattr(sandboxes.subprocess, "run", fake_load_run)
    assert sandboxes.cmd_load(SimpleNamespace(archive=str(archive), context="kiri")) == 0
    assert load_cmds[0][:4] == ["/usr/bin/docker", "--context", "kiri", "load"]

    monkeypatch.setattr(sandboxes, "_docker_runtime_info", lambda cli, context=None: (context, "Kiri 28.0.0"))
    capsys.readouterr()
    assert sandboxes.cmd_doctor(SimpleNamespace(context="kiri", json=True, strict=False)) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["docker_context"] == "kiri"
    assert data["docker_runtime"] == "Kiri 28.0.0"

    assert sandboxes.cmd_doctor(SimpleNamespace(context="bad;ctx", json=False, strict=False)) == 1


def test_host_guard_blocks_direct_kiri_cli(tmp_path):
    study = create_demo(tmp_path / "study")
    decision = evaluate_tool_call(study, "bash", {"command": "kiri run --rm alpine echo hi"})
    assert decision.allowed is False
    assert decision.reason
