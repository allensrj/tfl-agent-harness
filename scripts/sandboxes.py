#!/usr/bin/env python3
"""Cross-platform sandbox image manager and environment doctor for tfl-agent-harness.

Uses stdlib only (and reuses harness.project constants when importable) with ASCII
status markers so Windows CMD GBK terminals render cleanly.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

HARNESS_ROOT = Path(__file__).resolve().parents[1]
if str(HARNESS_ROOT) not in sys.path:
    sys.path.insert(0, str(HARNESS_ROOT))

try:
    from harness.project import (
        DEFAULT_IMAGE_REGISTRY,
        PREBUILT_SANDBOXES,
        prebuilt_image_candidates,
    )
except Exception:
    DEFAULT_IMAGE_REGISTRY = "ghcr.io/allensrj"
    PREBUILT_SANDBOXES = {
        "r": {
            "local_tag": "tfl-r-sandbox",
            "remote_name": "tfl-r-sandbox",
            "remote_tag": "4.5.2",
            "context": "sandbox",
        },
        "sas": {
            "local_tag": "tfl-sas-sandbox:0.9.1",
            "remote_name": "tfl-sas-sandbox",
            "remote_tag": "0.9.1",
            "context": "sandbox/sas",
        },
    }

    def prebuilt_image_candidates(image: str, registry: str | None = None) -> list[str]:
        spec = next(
            (
                item
                for item in PREBUILT_SANDBOXES.values()
                if image in {item["local_tag"], f"{item['local_tag']}:latest"}
            ),
            None,
        )
        if spec is None:
            return []
        registries: list[str] = []
        custom = (registry if registry is not None else os.environ.get("TFL_IMAGE_REGISTRY", "")).strip().rstrip("/")
        for reg in (custom, DEFAULT_IMAGE_REGISTRY):
            if reg and reg not in registries:
                registries.append(reg)
        candidates: list[str] = []
        for reg in registries:
            for tag in (spec["remote_tag"], "latest"):
                ref = f"{reg}/{spec['remote_name']}:{tag}"
                if ref not in candidates:
                    candidates.append(ref)
        return candidates


REQUIRED_MODULES = [
    "docx",
    "pypdf",
    "pyreadstat",
    "pandas",
    "openpyxl",
    "PIL",
    "pydantic",
    "reportlab",
    "yaml",
]


def _selected_keys(only: str) -> list[str]:
    return ["r", "sas"] if only == "all" else [only]


def _sandboxes_cmd_prefix() -> str:
    if os.name == "nt":
        return r".venv\Scripts\python.exe scripts\sandboxes.py"
    return ".venv/bin/python scripts/sandboxes.py"


def _docker_available() -> tuple[str | None, bool]:
    docker_cli = shutil.which("docker")
    if not docker_cli:
        return None, False
    try:
        info = subprocess.run([docker_cli, "info"], capture_output=True, text=True, timeout=10)
        return docker_cli, info.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return docker_cli, False


def _print_docker_missing_help(docker_cli: str | None) -> None:
    if not docker_cli:
        print("[MISSING] Docker CLI not found in PATH.")
    else:
        print("[WARN] Docker CLI is installed, but the Docker daemon is not running.")
    if os.name == "nt":
        print("  Windows fix:")
        print("    1. Install/start Docker Desktop: https://docs.docker.com/get-docker/")
        print("    2. Ensure WSL 2 is enabled (run in Administrator CMD if prompted):")
        print("         wsl --install")
        print("         wsl --update")
        print("    3. Wait until Docker Desktop reports 'Engine running', then re-run:")
        print("         .venv\\Scripts\\python.exe scripts\\sandboxes.py pull")
    elif sys.platform == "darwin":
        print("  macOS fix: Open Docker Desktop (or OrbStack) and wait until the engine is ready.")
    else:
        print("  Linux fix: Start Docker Engine (e.g. sudo systemctl start docker) and verify `docker info`.")


def _inspect_local(docker_cli: str, ref: str) -> bool:
    try:
        res = subprocess.run([docker_cli, "image", "inspect", ref], capture_output=True, timeout=10)
        return res.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _find_local_sandbox(docker_cli: str, key: str) -> str | None:
    local_tag = PREBUILT_SANDBOXES[key]["local_tag"]
    for cand in [local_tag, *prebuilt_image_candidates(local_tag)]:
        if _inspect_local(docker_cli, cand):
            return cand
    return None


def _run_streaming(cmd: list[str]) -> int:
    print(f"  > {' '.join(cmd)}")
    try:
        proc = subprocess.run(cmd)
        return proc.returncode
    except OSError as exc:
        print(f"[FAIL] Failed to execute {cmd[0]}: {exc}")
        return 1


def _build_one(docker_cli: str, key: str) -> bool:
    spec = PREBUILT_SANDBOXES[key]
    context_dir = HARNESS_ROOT / spec["context"]
    print(f"[BUILD] Building {spec['local_tag']} from {spec['context']}/ ...")
    rc = _run_streaming([docker_cli, "build", "-t", spec["local_tag"], str(context_dir)])
    if rc == 0:
        print(f"[OK] Built {spec['local_tag']}")
        return True
    print(f"[FAIL] docker build failed for {spec['local_tag']} (exit {rc})")
    return False


def cmd_pull(args: argparse.Namespace) -> int:
    docker_cli, running = _docker_available()
    if not docker_cli or not running:
        _print_docker_missing_help(docker_cli)
        return 1
    keys = _selected_keys(args.only)
    failed: list[str] = []
    for key in keys:
        spec = PREBUILT_SANDBOXES[key]
        local_tag = spec["local_tag"]
        if not args.force:
            existing = _find_local_sandbox(docker_cli, key)
            if existing:
                if existing != local_tag:
                    _run_streaming([docker_cli, "tag", existing, local_tag])
                print(f"[OK] {local_tag} is already available locally ({existing}).")
                continue
        candidates = prebuilt_image_candidates(local_tag, registry=args.registry)
        # Prefer exact versioned tags from custom registry then default registry
        reg_hint = (args.registry or os.environ.get("TFL_IMAGE_REGISTRY", "")).strip().rstrip("/")
        primary_reg = reg_hint or DEFAULT_IMAGE_REGISTRY
        preferred = f"{primary_reg}/{spec['remote_name']}:{spec['remote_tag']}"
        pull_order = [preferred] + [c for c in candidates if c != preferred and c.endswith(f":{spec['remote_tag']}")]
        pulled_ref = None
        for ref in pull_order:
            print(f"[PULL] Pulling {ref} ...")
            if _run_streaming([docker_cli, "pull", ref]) == 0:
                pulled_ref = ref
                break
        if pulled_ref:
            rc = _run_streaming([docker_cli, "tag", pulled_ref, local_tag])
            if rc == 0:
                print(f"[OK] Ready: {local_tag} (from {pulled_ref})")
                continue
            print(f"[FAIL] Failed to tag {pulled_ref} as {local_tag}")
            failed.append(key)
            continue
        if args.fallback_build:
            print(f"[WARN] Pull failed for {local_tag}; falling back to local docker build.")
            if _build_one(docker_cli, key):
                continue
        print(f"[FAIL] Could not pull prebuilt image for {local_tag}.")
        cmd_prefix = _sandboxes_cmd_prefix()
        print("  Options:")
        print(f"    1. Use a mirror registry: {cmd_prefix} pull --only {key} --registry <mirror-prefix>")
        print(f"    2. Load an offline archive: {cmd_prefix} load <archive.tar>")
        print(f"    3. Build locally: {cmd_prefix} build --only {key}")
        failed.append(key)
    return 1 if failed else 0


def cmd_build(args: argparse.Namespace) -> int:
    docker_cli, running = _docker_available()
    if not docker_cli or not running:
        _print_docker_missing_help(docker_cli)
        return 1
    failed = [key for key in _selected_keys(args.only) if not _build_one(docker_cli, key)]
    return 1 if failed else 0


def cmd_load(args: argparse.Namespace) -> int:
    docker_cli, running = _docker_available()
    if not docker_cli or not running:
        _print_docker_missing_help(docker_cli)
        return 1
    archive = Path(args.archive).expanduser()
    if not archive.is_file():
        print(f"[FAIL] Archive not found: {archive}")
        return 1
    print(f"[LOAD] Loading images from {archive} ...")
    try:
        proc = subprocess.run([docker_cli, "load", "-i", str(archive)], capture_output=True, text=True)
    except OSError as exc:
        print(f"[FAIL] Failed to run docker load: {exc}")
        return 1
    if proc.stdout:
        print(proc.stdout.rstrip())
    if proc.stderr:
        print(proc.stderr.rstrip(), file=sys.stderr)
    if proc.returncode != 0:
        print(f"[FAIL] docker load failed (exit {proc.returncode})")
        return proc.returncode
    loaded_refs = re.findall(r"Loaded image:\s+(\S+)", proc.stdout or "")
    for key, spec in PREBUILT_SANDBOXES.items():
        local_tag = spec["local_tag"]
        if _inspect_local(docker_cli, local_tag):
            print(f"[OK] {local_tag} is present.")
            continue
        match = next(
            (
                ref
                for ref in loaded_refs
                if f"/{spec['remote_name']}:" in ref or ref.startswith(f"{spec['remote_name']}:")
            ),
            None,
        )
        if not match:
            match = _find_local_sandbox(docker_cli, key)
        if match and match != local_tag:
            if _run_streaming([docker_cli, "tag", match, local_tag]) == 0:
                print(f"[OK] Tagged {match} -> {local_tag}")
    return 0


def cmd_save(args: argparse.Namespace) -> int:
    docker_cli, running = _docker_available()
    if not docker_cli or not running:
        _print_docker_missing_help(docker_cli)
        return 1
    images: list[str] = []
    for key in _selected_keys(args.only):
        found = _find_local_sandbox(docker_cli, key)
        if not found:
            print(f"[FAIL] Sandbox image for '{key}' is not available locally.")
            return 1
        images.append(found)
    archive = Path(args.archive).expanduser()
    archive.parent.mkdir(parents=True, exist_ok=True)
    print(f"[SAVE] Exporting {', '.join(images)} -> {archive} ...")
    rc = _run_streaming([docker_cli, "save", "-o", str(archive), *images])
    if rc == 0:
        print(f"[OK] Saved offline archive: {archive}")
    return rc


def _collect_doctor() -> dict:
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = sys.version_info >= (3, 11)
    uv_cli = shutil.which("uv")
    dependencies = {name: importlib.util.find_spec(name) is not None for name in REQUIRED_MODULES}
    docker_cli, docker_running = _docker_available()
    sandbox_images: dict[str, dict] = {}
    for key, spec in PREBUILT_SANDBOXES.items():
        local_tag = spec["local_tag"]
        matched = _find_local_sandbox(docker_cli, key) if (docker_cli and docker_running) else None
        sandbox_images[key] = {
            "local_tag": local_tag,
            "present": matched is not None,
            "matched_ref": matched,
            "prebuilt_ref": prebuilt_image_candidates(local_tag)[0],
        }
    sas_font_ready = False
    sas_font_error = None
    try:
        from harness.reused.report_pdf import _fonts

        _fonts(os.getenv("TFL_REPORT_FONT"))
        sas_font_ready = True
    except Exception as exc:
        sas_font_error = str(exc)
    deps_ok = all(dependencies.values())
    images_ok = all(item["present"] for item in sandbox_images.values())
    return {
        "python_version": py_ver,
        "python_executable": sys.executable,
        "python_ok": py_ok,
        "uv_cli": uv_cli,
        "dependencies": dependencies,
        "deps_ok": deps_ok,
        "docker_cli": docker_cli,
        "docker_running": docker_running,
        "sandbox_images": sandbox_images,
        "images_ok": images_ok,
        "sas_report_font_ready": sas_font_ready,
        **({"sas_report_font_error": sas_font_error} if sas_font_error else {}),
        "ready_for_stages_1_to_3": py_ok and deps_ok,
        "ready_for_execution": py_ok and deps_ok and docker_running and images_ok,
    }


def cmd_doctor(args: argparse.Namespace) -> int:
    info = _collect_doctor()
    if args.json:
        print(json.dumps(info, ensure_ascii=True, indent=2))
    else:
        py_tag = "[OK]" if info["python_ok"] else "[FAIL]"
        print(f"{py_tag} Python {info['python_version']} ({info['python_executable']})")
        if info["uv_cli"]:
            print(f"[OK] uv found ({info['uv_cli']})")
        else:
            print("[WARN] uv not found (optional; pip fallback works)")
        missing_deps = [k for k, v in info["dependencies"].items() if not v]
        if not missing_deps:
            print(f"[OK] Python packages ready ({len(info['dependencies'])}/{len(info['dependencies'])})")
        else:
            print(f"[MISSING] Python packages missing: {', '.join(missing_deps)}")
            print("  Fix: scripts\\setup.bat (Windows CMD) or ./scripts/setup.sh (macOS/Linux)")
        if info["sas_report_font_ready"]:
            print("[OK] ReportLab PDF font ready")
        else:
            print(f"[WARN] ReportLab PDF font issue: {info.get('sas_report_font_error', 'unknown')}")
        if not info["docker_cli"]:
            _print_docker_missing_help(None)
        elif not info["docker_running"]:
            _print_docker_missing_help(info["docker_cli"])
        else:
            print(f"[OK] Docker daemon running ({info['docker_cli']})")
        for key, item in info["sandbox_images"].items():
            if item["present"]:
                print(f"[OK] Sandbox {key.upper()}: {item['local_tag']} ({item['matched_ref']})")
            else:
                print(f"[MISSING] Sandbox {key.upper()}: {item['local_tag']}")
                print(f"  Fix: {_sandboxes_cmd_prefix()} pull --only {key}")
                print(f"  Alt: docker build -t {item['local_tag']} {PREBUILT_SANDBOXES[key]['context']}/")
        print("")
        if info["ready_for_execution"]:
            print("Summary: READY for all 5 stages (R & OpenSAS Docker execution enabled).")
        elif info["ready_for_stages_1_to_3"]:
            print("Summary: READY for Stages 1-3 (preprocess, annotation, browser ARS review).")
            print("         Start Docker and pull sandbox images to enable Stages 4-5 execution.")
        else:
            print("Summary: Incomplete Python setup. Run the installer/setup script above first.")
    if args.strict and not info["ready_for_execution"]:
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Manage prebuilt/local tfl-agent-harness Docker sandboxes and diagnose setup."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_pull = sub.add_parser("pull", help="Pull prebuilt GHCR/mirror sandbox images and tag locally.")
    p_pull.add_argument("--only", choices=("all", "r", "sas"), default="all")
    p_pull.add_argument("--registry", help="Override registry prefix (or set TFL_IMAGE_REGISTRY).")
    p_pull.add_argument("--force", action="store_true", help="Pull even if a local tag already exists.")
    p_pull.add_argument("--fallback-build", action="store_true", help="Build locally if pull fails.")
    p_pull.set_defaults(func=cmd_pull)

    p_build = sub.add_parser("build", help="Build sandbox images locally from sandbox/ Dockerfiles.")
    p_build.add_argument("--only", choices=("all", "r", "sas"), default="all")
    p_build.set_defaults(func=cmd_build)

    p_load = sub.add_parser("load", help="Load sandbox images from an offline tar/tar.gz archive.")
    p_load.add_argument("archive", help="Path to archive created by docker save / sandboxes.py save.")
    p_load.set_defaults(func=cmd_load)

    p_save = sub.add_parser("save", help="Export local sandbox images to an offline archive.")
    p_save.add_argument("archive", help="Output .tar archive path.")
    p_save.add_argument("--only", choices=("all", "r", "sas"), default="all")
    p_save.set_defaults(func=cmd_save)

    p_doc = sub.add_parser("doctor", help="Check Python, uv, packages, Docker, and sandbox images.")
    p_doc.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_doc.add_argument("--strict", action="store_true", help="Exit 1 unless all 5 stages are ready.")
    p_doc.set_defaults(func=cmd_doctor)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
