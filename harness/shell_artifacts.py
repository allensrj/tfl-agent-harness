"""Persist and resolve visual and structured shell artifacts for a frozen snapshot."""
from __future__ import annotations

import re
import tempfile
from hashlib import sha256
from pathlib import Path

from .common import atomic_json, digest, file_hash, read_json, safe_id
from .reused.shell_parser import ShellTable

MAX_PICTURE_BYTES = 4 * 1024 * 1024
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
INDEX = "shell_artifacts.json"


def unavailable(code: str, reason: str) -> dict:
    return {"status": "unavailable", "code": code, "reason": reason}


def files(snapshot_dir: Path, task_id: str) -> tuple[Path, Path]:
    stem = safe_id(task_id)
    return snapshot_dir / "shell_json" / f"{stem}.json", snapshot_dir / "shell_picture" / f"{stem}.png"


def index(snapshot_dir: Path) -> dict:
    path = snapshot_dir / INDEX
    try:
        if path.resolve() == path and path.is_file():
            value = read_json(path)
            if isinstance(value, dict):
                return {key: entry for key, entry in value.items()
                        if isinstance(entry, dict) and isinstance(entry.get("picture"), dict)}
    except (OSError, RuntimeError, ValueError):
        pass
    return {}


def picture_info(path: Path, picture: dict) -> bool:
    size = picture.get("bytes")
    checksum = picture.get("sha256")
    try:
        return (
            picture.get("status") == "available"
            and isinstance(size, int) and 0 < size <= MAX_PICTURE_BYTES
            and isinstance(checksum, str) and bool(re.fullmatch(r"[a-f0-9]{64}", checksum))
            and path.resolve() == path and path.is_file() and path.stat().st_size == size
        )
    except (OSError, RuntimeError):
        return False


def write_picture(shell: dict, path: Path) -> dict:
    try:
        from .reused.shell_picture import render_record
    except ImportError:
        return unavailable("RENDERER_UNAVAILABLE", "截图组件不可用。安装 Harness 依赖后可重新预处理，结构化 Shell 仍可审阅。")

    table = shell["table"]
    title = shell["title"]
    record = ShellTable(
        sequence=shell["sequence"], table_number=shell["table_number"], raw_title=shell["raw_title"],
        title_text=title["text"], part=title["part"], population=title["population"],
        matrix=table["matrix"], source_raw=shell["source"]["raw"], footnotes=shell["footnotes"],
        programming_note=shell["programming_note"], header_rows=table["header_rows"],
        row_label_columns=table["row_label_columns"], page_orientation=shell["page_orientation"],
        tfl_type=shell.get("tfl_type", "Table"),
        header_spans=list(table.get("header_spans") or []),
    )
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix=f".{path.name}.", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
        width, height = render_record(record, temporary)
        size = temporary.stat().st_size
        if size > MAX_PICTURE_BYTES:
            raise ValueError("表壳截图超过 4 MiB。")
        checksum = file_hash(temporary)
        temporary.replace(path)
        return {"status": "available", "sha256": checksum, "bytes": size, "width": width, "height": height,
                "mime_type": "image/png", "renderer": "pil_redrawn"}
    except (OSError, ValueError) as exc:
        reason = str(exc) if type(exc) is ValueError else "无法生成表壳截图。"
        return unavailable("RENDER_FAILED", reason + " 可继续使用结构化 Shell。")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_shell_artifacts(snapshot_dir: Path, tasks: list[dict]) -> dict:
    """Create missing derived files without replacing the frozen input manifest."""
    stored = index(snapshot_dir)
    entries = {}
    for task in tasks:
        task_id = task["id"]
        json_path, picture_path = files(snapshot_dir, task_id)
        previous = stored.get(task_id, {})
        shell = {**task["shell"], "file_name": json_path.name}
        shell_digest = digest(shell)
        shell_changed = shell_digest != previous.get("shell_digest")
        if json_path.parent.is_symlink() or picture_path.parent.is_symlink():
            raise ValueError("表壳产物目录不能指向符号链接。")
        if shell_changed or json_path.is_symlink() or not json_path.is_file() or file_hash(json_path) != previous.get("json_sha256"):
            atomic_json(json_path, shell)
        picture = previous.get("picture", {})
        if shell_changed or not picture_info(picture_path, picture) or file_hash(picture_path) != picture.get("sha256"):
            picture = write_picture(shell, picture_path)
        entries[task_id] = {"json_sha256": file_hash(json_path), "shell_digest": shell_digest, "picture": picture}
    if entries != stored:
        atomic_json(snapshot_dir / INDEX, entries)
    problems = [{"tfl_id": task_id, **entry["picture"]} for task_id, entry in entries.items()
                if entry["picture"]["status"] != "available"]
    return {"json_files": len(entries), "picture_files": len(entries) - len(problems), "unavailable_pictures": problems}


def shell_artifacts(project, task: dict) -> dict:
    """Return snapshot-local paths as metadata, leaving binary data out of JSON RPC."""
    snapshot = task["snapshot"]
    if not isinstance(snapshot, str) or re.fullmatch(r"[a-f0-9]{64}", snapshot) is None:
        raise ValueError("表壳快照标识无效。")
    directory = project.state / "snapshots" / snapshot
    json_path, picture_path = files(directory, task["id"])
    entry = index(directory).get(task["id"], {})
    default = unavailable("PREPROCESS_REQUIRED", "当前快照尚未生成表壳文件，可重新预处理补齐。")
    json_artifact = default
    if entry.get("json_sha256") and json_path.resolve() == json_path and json_path.is_file():
        json_artifact = {"path": str(json_path), "sha256": entry["json_sha256"]}
    picture = entry.get("picture", default)
    if picture_info(picture_path, picture):
        picture = {**picture, "path": str(picture_path)}
    elif picture.get("status") == "available":
        picture = unavailable("PICTURE_MISSING", "冻结的表壳截图缺失或已变化，可重新预处理恢复。")
    return {"json": json_artifact, "picture": picture}


def read_shell_picture(project, task: dict, metadata: dict | None = None) -> bytes | None:
    """Read only the current task's bounded, checksum-matching PNG."""
    picture = shell_artifacts(project, task)["picture"]
    if picture.get("status") != "available":
        return None
    if metadata is not None and metadata != picture:
        return None
    try:
        with Path(picture["path"]).open("rb") as source:
            data = source.read(MAX_PICTURE_BYTES + 1)
    except OSError:
        return None
    if len(data) == picture["bytes"] and data.startswith(PNG_MAGIC) and sha256(data).hexdigest() == picture["sha256"]:
        return data
    return None
