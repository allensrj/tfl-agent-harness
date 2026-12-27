"""Explicit project paths, independent of any agent conversation/session."""
from __future__ import annotations

import copy
import importlib.util
import math
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

from .common import HarnessError, ProjectLock, atomic_json, file_hash, read_json

HARNESS_ROOT = Path(__file__).resolve().parents[1]
CONFIG_NAME = "tfl-project.json"
R_IMAGE = "tfl-r-sandbox"
SAS_IMAGE = "tfl-sas-sandbox:0.9.1"
DEFAULT_IMAGE_REGISTRY = "ghcr.io/allensrj"
DOCKER_CONTEXT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PREBUILT_SANDBOXES = {
    "r": {
        "local_tag": R_IMAGE,
        "remote_name": "tfl-r-sandbox",
        "remote_tag": "4.5.2",
        "context": "sandbox",
    },
    "sas": {
        "local_tag": SAS_IMAGE,
        "remote_name": "tfl-sas-sandbox",
        "remote_tag": "0.9.1",
        "context": "sandbox/sas",
    },
}


def prebuilt_image_candidates(image: str, registry: str | None = None) -> list[str]:
    """Return remote prebuilt image references matching a default local sandbox tag."""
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


def resolve_docker_context(docker_context: str | None = None) -> str | None:
    """Resolve and validate an optional Docker CLI context name (e.g. 'kiri')."""
    if docker_context is not None:
        if not isinstance(docker_context, str):
            raise HarnessError("CONFIG_INVALID", "docker_context 必须是字符串。")
        raw = docker_context.strip()
    else:
        raw = (os.environ.get("TFL_DOCKER_CONTEXT") or os.environ.get("DOCKER_CONTEXT") or "").strip()
    if not raw:
        return None
    if not DOCKER_CONTEXT_RE.fullmatch(raw):
        raise HarnessError("CONFIG_INVALID", "docker_context 必须是有效的 Docker Context 名称，如 kiri 或 desktop-linux。")
    return raw


def docker_command(docker_cli: str = "docker", *, docker_context: str | None = None) -> list[str]:
    """Return the Docker CLI invocation prefix, optionally pinned to a context."""
    ctx = resolve_docker_context(docker_context)
    return [docker_cli, "--context", ctx] if ctx else [docker_cli]


LANGUAGE_OUTPUT_LAYOUT = "by_language"
LEGACY_PATHS = {"data": "data", "tracker": "tracker", "define": "define", "shell": "shell",
                "pdf": "output/pdf", "r": "output/R", "xpt": "output/xpt", "sas": "output/SAS",
                "shell_annotation": "output/shell_annotation", "pdf_compare": "output/pdf_compare"}
PATHS = {**LEGACY_PATHS, "pdf": "output/pdf_output", "r": "output/code/R",
         "xpt": "output/xpt", "sas": "output/code/SAS"}
DEFAULT = {"schema_version": 1, "paths": PATHS, "output_layout": LANGUAGE_OUTPUT_LAYOUT,
           "execution": {"image": "tfl-r-sandbox", "sas_image": SAS_IMAGE, "timeout_seconds": 300,
                         "max_attempts": 5, "memory": "2048m", "cpus": 1,
                         "tmpfs_size": "512m", "pids_limit": 256}}
EXTENSIONS = {"data": {".sas7bdat", ".xpt", ".xport"}, "tracker": {".csv", ".xlsx", ".xlsm"},
              "define": {".xml"}, "shell": {".docx"}}
_FAST_HASH_THRESHOLD_BYTES = 4 * 1024 * 1024  # Only cache hashes for large files (> 4 MiB)


def overlaps(left: Path, right: Path) -> bool:
    # macOS volumes often resolve case- and normalization-equivalent names to the same directory.
    if sys.platform == "darwin":
        left, right = (Path(unicodedata.normalize("NFD", str(p)).casefold()) for p in (left, right))
    return left == right or left in right.parents or right in left.parents


def discover(start: str | Path) -> Path:
    p = Path(start).expanduser().resolve()
    for candidate in (p, *p.parents):
        if (candidate / CONFIG_NAME).is_file():
            return candidate
    return p


def _validate_execution(cfg: dict) -> None:
    if not isinstance(cfg.get("image"), str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9./:@_-]*", cfg["image"]):
        raise HarnessError("CONFIG_INVALID", "execution.image 必须是有效镜像名称/ID。")
    sas_image = cfg.setdefault("sas_image", SAS_IMAGE)
    if not isinstance(sas_image, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9./:@_-]*", sas_image):
        raise HarnessError("CONFIG_INVALID", "execution.sas_image 必须是有效镜像名称/ID。")
    if type(cfg.get("timeout_seconds")) is not int or not 1 <= cfg["timeout_seconds"] <= 600:
        raise HarnessError("CONFIG_INVALID", "执行超时必须为 1–600 秒。")
    if type(cfg.get("max_attempts")) is not int or not 1 <= cfg["max_attempts"] <= 20:
        raise HarnessError("CONFIG_INVALID", "max_attempts 必须为 1–20。")
    if not isinstance(cfg.get("memory"), str) or not re.fullmatch(r"[1-9][0-9]*[mg]", cfg["memory"]):
        raise HarnessError("CONFIG_INVALID", "memory 使用 Docker 形式，如 2048m。")
    if not isinstance(cfg.get("cpus"), (int, float)) or isinstance(cfg.get("cpus"), bool) or not math.isfinite(cfg["cpus"]) or not 0 < cfg["cpus"] <= 8:
        raise HarnessError("CONFIG_INVALID", "cpus 必须在 0–8 之间。")
    tmpfs_size = cfg.get("tmpfs_size", "512m")
    if not isinstance(tmpfs_size, str) or not re.fullmatch(r"[1-9][0-9]*[mg]", tmpfs_size):
        raise HarnessError("CONFIG_INVALID", "tmpfs_size 使用 Docker 形式，如 512m。")
    pids_limit = cfg.get("pids_limit", 256)
    if not isinstance(pids_limit, int) or isinstance(pids_limit, bool) or not 32 <= pids_limit <= 4096:
        raise HarnessError("CONFIG_INVALID", "pids_limit 必须在 32–4096 之间。")


class Project:
    def __init__(self, root: str | Path, *, require_config=True):
        self.root = Path(root).expanduser().resolve()
        self.config_path = self.root / CONFIG_NAME
        if require_config and not self.config_path.is_file():
            raise HarnessError("PROJECT_NOT_CONFIGURED", "请确认工作目录后调用 tfl_project(action=init)。",
                               project_root=str(self.root), default_paths=PATHS)
        self.config = read_json(self.config_path) if self.config_path.is_file() else copy.deepcopy(DEFAULT)
        if not self.config_path.is_file():
            self.config["study_id"] = self.root.name
        if self.config.get("schema_version") != 1:
            raise HarnessError("CONFIG_VERSION", "不支持的 tfl-project.json 版本。")
        if self.config.get("output_layout") not in (None, LANGUAGE_OUTPUT_LAYOUT):
            raise HarnessError("CONFIG_INVALID", "output_layout 必须为 by_language，旧项目可省略。")
        self.paths = self.configured_paths()
        self.state = self.root / ".tfl"
        if self.state.is_symlink():
            raise HarnessError("UNSAFE_PATH", ".tfl 不能是符号链接。")
        self._check_paths()
        cfg = self.config.get("execution", {})
        _validate_execution(cfg)
        self.tracker_sheet = self.config.get("tracker_sheet")
        if self.tracker_sheet is not None and (not isinstance(self.tracker_sheet, str) or not self.tracker_sheet.strip()):
            raise HarnessError("CONFIG_INVALID", "tracker_sheet 必须是非空工作表名称。")

    def resolve(self, path: str) -> Path:
        p = Path(path).expanduser()
        return (p if p.is_absolute() else self.root / p).resolve()

    def configured_paths(self):
        defaults = PATHS if self.config.get("output_layout") == LANGUAGE_OUTPUT_LAYOUT else LEGACY_PATHS
        configured = self.config.get("paths", {})
        return {key: self.resolve(configured.get(key, value)) for key, value in defaults.items()}

    def output_directory(self, kind: str, language: str) -> Path:
        parent = self.paths[kind]
        if kind in {"pdf", "xpt"}:
            if self.config.get("output_layout") == LANGUAGE_OUTPUT_LAYOUT:
                parent = parent / language.upper()
            elif language == "sas":
                parent = parent / "sas"
        if parent.is_symlink():
            raise HarnessError("UNSAFE_PATH", f"产物目录不能是符号链接：{parent}")
        return parent

    def _check_paths(self):
        work = self.root / "work"
        for directory in (work, work / "R", work / "SAS"):
            if directory.is_symlink():
                raise HarnessError("UNSAFE_PATH", f"草稿目录不能是符号链接：{directory}")
        items = list(self.paths.items()) + [("state", self.state.resolve()), ("work", work)]
        for i, (a, pa) in enumerate(items):
            if pa == self.root or pa == Path(pa.anchor):
                raise HarnessError("UNSAFE_PATH", f"{a} 不能直接使用项目根目录或文件系统根目录。")
            for b, pb in items[i + 1:]:
                # Older studies can already point a report directory at output/.
                # Its publisher touches only named files, so a separate HTML subdirectory is safe.
                if b in {"shell_annotation", "pdf_compare"} and a in {"pdf", "r", "xpt", "sas"} and pa in pb.parents:
                    continue
                if overlaps(pa, pb):
                    raise HarnessError("OVERLAPPING_PATHS", f"路径 {a} 与 {b} 不能相同或相互包含。")
        allow_hardlinks = bool(self.config.get("allow_hardlinked_inputs", False))
        writable_inodes: set[tuple[int, int]] | None = None
        for kind in EXTENSIONS:
            for component in (".agents", ".codex", ".dsh", ".pi", ".workbuddy", CONFIG_NAME, "AGENTS.md"):
                reserved = self.root / component
                if overlaps(self.paths[kind], reserved):
                    raise HarnessError("OVERLAPPING_PATHS", f"输入目录 {kind} 与 {component} 重叠。")
            for source in self.files(kind):
                st = source.stat()
                if st.st_nlink > 1:
                    if not allow_hardlinks:
                        raise HarnessError("UNSAFE_PATH", f"输入文件有硬链接别名，请由研究方提供独立原件：{source}")
                    if writable_inodes is None:
                        writable_inodes = set()
                        for wroot in (work, self.paths["pdf"], self.paths["xpt"], self.paths["r"], self.paths["sas"]):
                            if wroot.exists():
                                for wfile in wroot.rglob("*"):
                                    if wfile.is_file():
                                        wst = wfile.stat()
                                        writable_inodes.add((wst.st_dev, wst.st_ino))
                    if (st.st_dev, st.st_ino) in writable_inodes:
                        raise HarnessError("UNSAFE_PATH", f"输入文件与可写目录共享硬链接：{source}")
        for language in ("r", "sas"):
            for kind in ("pdf", "xpt"):
                self.output_directory(kind, language)

    def files(self, kind: str) -> list[Path]:
        directory = self.paths[kind]
        if not directory.exists():
            return []
        return sorted((p for p in directory.iterdir() if not p.is_symlink() and p.is_file() and p.suffix.lower() in EXTENSIONS[kind]),
                      key=lambda p: p.name.lower())

    def _load_hash_cache(self) -> dict:
        cache_path = self.state / ".hash_cache.json"
        if cache_path.is_file() and not cache_path.is_symlink():
            try:
                data = read_json(cache_path)
                if isinstance(data, dict):
                    return data
            except (OSError, ValueError):
                pass
        return {}

    def _save_hash_cache(self, cache: dict) -> None:
        if not self.state.is_dir():
            return
        try:
            atomic_json(self.state / ".hash_cache.json", cache)
        except OSError:
            pass

    def inventory(self, *, fast: bool = False) -> list[dict]:
        """Compute input inventory. Uses stat-validated cache only for large files (>4 MiB) in read-only checks."""
        cache = self._load_hash_cache() if self.state.is_dir() else {}
        cache_dirty = False
        result = []
        for kind in EXTENSIONS:
            directory = self.paths[kind]
            if directory.exists():
                for entry in sorted(directory.iterdir(), key=lambda p: p.name.lower()):
                    if entry.is_symlink() and entry.suffix.lower() in EXTENSIONS[kind]:
                        raise HarnessError("SYMLINK_INPUT", f"输入文件不能是符号链接：{entry}")
            for p in self.files(kind):
                if p.is_symlink():
                    raise HarnessError("SYMLINK_INPUT", f"输入文件不能是符号链接：{p}")
                st = p.stat()
                key = str(p)
                sig = [st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino]
                cached = cache.get(key)
                if (fast and st.st_size > _FAST_HASH_THRESHOLD_BYTES
                        and isinstance(cached, dict) and cached.get("sig") == sig
                        and isinstance(cached.get("sha256"), str)):
                    sha = cached["sha256"]
                else:
                    sha = file_hash(p)
                    if st.st_size > _FAST_HASH_THRESHOLD_BYTES:
                        cache[key] = {"sig": sig, "sha256": sha}
                        cache_dirty = True
                result.append({"kind": kind, "name": p.name, "size": st.st_size, "sha256": sha})
        if cache_dirty:
            self._save_hash_cache(cache)
        return result

    def summary(self) -> dict:
        return {"project_root": str(self.root), "configured": self.config_path.is_file(),
                "study_id": self.config["study_id"], "config_path": str(self.config_path), "tracker_sheet": self.tracker_sheet,
                "paths": {k: str(v) for k, v in self.paths.items()},
                "output_paths": {lang: {kind: str(self.output_directory(lang if kind == "code" else kind, lang))
                                        for kind in ("pdf", "code", "xpt")}
                                 for lang in ("r", "sas")},
                "materials": {k: [p.name for p in self.files(k)] for k in EXTENSIONS},
                "execution": self.config["execution"], "state_directory": str(self.state),
                "conversation_owner": "agent_host", "next_action": "preprocess"}


def initialize(root: str, paths=None, study_id=None, *, tracker_sheet=..., execution=None) -> dict:
    if Path(root).expanduser().resolve() == HARNESS_ROOT:
        raise HarnessError("PROJECT_DIRECTORY_REQUIRED", "请选择独立的研究目录，Harness 安装目录专用于工具。")
    p = Project(root, require_config=False)
    with ProjectLock(p.state):
        # Reload under the lock in case a concurrent configure changed the defaults.
        p = Project(root, require_config=False)
        config = copy.deepcopy(p.config)
        structural_old = copy.deepcopy({k: v for k, v in p.config.items() if k != "execution"})
        if paths:
            unknown = set(paths) - set(PATHS)
            if unknown:
                raise HarnessError("UNKNOWN_PATH", f"未知路径字段：{sorted(unknown)}")
            config["paths"].update(paths)
        if study_id:
            config["study_id"] = study_id
        if execution is not None:
            if not isinstance(execution, dict):
                raise HarnessError("CONFIG_INVALID", "execution 必须是配置对象。")
            allowed_exec = {"image", "sas_image", "timeout_seconds", "max_attempts", "memory", "cpus", "tmpfs_size", "pids_limit"}
            unknown_exec = set(execution) - allowed_exec
            if unknown_exec:
                raise HarnessError("CONFIG_INVALID", f"未知 execution 配置字段：{sorted(unknown_exec)}")
            locked = sorted(key for key in {"max_attempts", "image", "sas_image"} & execution.keys()
                            if execution[key] != p.config["execution"][key])
            if locked and (p.state / "state.sqlite").exists():
                raise HarnessError("EXECUTION_LOCKED", "项目已生成状态，镜像和基础尝试次数已锁定。按表追加次数须由人类研究方手动执行 scripts/extend_attempts.py（严禁 Agent 自行调用）。",
                                   fields=locked, operator_script=str(HARNESS_ROOT / "scripts/extend_attempts.py"))
            config.setdefault("execution", {}).update(execution)
            _validate_execution(config["execution"])
        # Validate prospective paths before saving or creating input/output directories.
        old_inputs = [p.paths[kind] for kind in EXTENSIONS]
        p.config = config
        p.paths = p.configured_paths()
        p._check_paths()
        for kind in PATHS.keys() - EXTENSIONS.keys():
            if any(overlaps(p.paths[kind], source) for source in old_inputs):
                raise HarnessError("OVERLAPPING_PATHS", f"不能将研究输入目录改作 {kind} 输出。")
        structural_new = {k: v for k, v in config.items() if k != "execution"}
        if structural_new != structural_old and (p.state / "state.sqlite").exists():
            raise HarnessError("PROJECT_ALREADY_USED", "已有执行记录；请新建项目配置其他路径，避免旧记录指向新材料。")
        if tracker_sheet is not ...:
            if tracker_sheet is None:
                config.pop("tracker_sheet", None)
            elif isinstance(tracker_sheet, str) and tracker_sheet.strip():
                config["tracker_sheet"] = tracker_sheet
            else:
                raise HarnessError("CONFIG_INVALID", "tracker_sheet 必须是非空工作表名称。")
        if config.get("tracker_sheet"):
            trackers = p.files("tracker")
            if len(trackers) == 1 and trackers[0].suffix.lower() == ".csv":
                raise HarnessError("CONFIG_INVALID", "CSV Tracker 不支持 tracker_sheet；请清除此设置。")
        for directory in p.paths.values():
            directory.mkdir(parents=True, exist_ok=True)
        for language in ("r", "sas"):
            for kind in ("pdf", "xpt"):
                p.output_directory(kind, language).mkdir(parents=True, exist_ok=True)
            (p.root / "work" / language.upper()).mkdir(parents=True, exist_ok=True)
        atomic_json(p.config_path, config)
    return Project(root).summary()


def doctor(project: Project) -> dict:
    modules = {
        name: importlib.util.find_spec(name) is not None
        for name in ["docx", "pypdf", "pyreadstat", "pandas", "openpyxl", "PIL", "pydantic", "reportlab", "yaml"]
    }
    docker_cli = shutil.which("docker")
    docker_running = False
    docker_runtime: str | None = None
    active_context = resolve_docker_context()
    images: dict[str, bool] = {}
    if docker_cli:
        docker_cmd = docker_command(docker_cli)
        try:
            info = subprocess.run(
                [*docker_cmd, "info", "--format", "{{.OperatingSystem}}|{{.ServerVersion}}"],
                capture_output=True, text=True, timeout=5,
            )
            docker_running = info.returncode == 0
            if docker_running and "|" in info.stdout:
                os_name, ver = info.stdout.strip().split("|", 1)
                docker_runtime = f"{os_name.strip()} {ver.strip()}".strip() or None
        except (OSError, subprocess.TimeoutExpired):
            docker_running = False
        if docker_running and active_context is None:
            try:
                ctx_proc = subprocess.run([docker_cli, "context", "show"], capture_output=True, text=True, timeout=5)
                if ctx_proc.returncode == 0 and ctx_proc.stdout.strip():
                    active_context = ctx_proc.stdout.strip()
            except (OSError, subprocess.TimeoutExpired):
                pass
        if docker_running:
            for key in ("image", "sas_image"):
                img = project.config["execution"].get(key)
                if img:
                    found = False
                    for candidate in [img, *prebuilt_image_candidates(img)]:
                        try:
                            insp = subprocess.run([*docker_cmd, "image", "inspect", candidate], capture_output=True, timeout=5)
                            if insp.returncode == 0:
                                found = True
                                break
                        except (OSError, subprocess.TimeoutExpired):
                            pass
                    images[img] = found
    sas_font_ready = False
    sas_font_error = None
    try:
        from .reused.report_pdf import _fonts
        _fonts(os.getenv("TFL_REPORT_FONT"))
        sas_font_ready = True
    except Exception as exc:
        sas_font_error = str(exc)
    return {
        **project.summary(),
        "dependencies": modules,
        "docker_cli": docker_cli,
        "docker_running": docker_running,
        "docker_context": active_context,
        "docker_runtime": docker_runtime,
        "sandbox_images": images,
        "sas_report_font_ready": sas_font_ready,
        **({"sas_report_font_error": sas_font_error} if sas_font_error else {}),
        "ready_for_preprocess": all(modules.values()),
        "note": "R 和 SAS 程序均在 Docker 内执行，提交前检查对应镜像。",
    }
