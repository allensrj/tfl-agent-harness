"""Publish verified copies while keeping each run's original artifacts intact."""

import os
import shutil
import uuid
from pathlib import Path

from .common import HarnessError, atomic_json, file_hash, read_json, safe_id


def finalization_path(project):
    return project.paths["pdf"] / "tfl_finalization.json"


def bundle_path(project, language):
    return project.output_directory("pdf", language) / "tfl_draft_bundle.pdf"


def comparison_paths(project, task_id=None):
    """Resolve only harness-owned names, never paths supplied by a manifest."""
    folder = project.paths["pdf_compare"]
    if folder.is_symlink():
        raise HarnessError("UNSAFE_PATH", "对比输出目录不能是符号链接。")
    manifest = folder / "comparison_summary.json"
    bundle = folder / "tfl_compare_bundle.pdf"
    paths = {manifest, bundle}
    if manifest.is_file() and not manifest.is_symlink():
        try:
            tables = read_json(manifest)["tables"]
            ids = {safe_id(item["tfl_id"]) for item in tables}
        except (KeyError, TypeError, ValueError, HarnessError, OSError):
            ids = set()
        if task_id and ids and task_id not in ids:
            orphan = folder / f"{safe_id(task_id)}_compare.pdf"
            return {orphan} if (orphan.exists() or orphan.is_symlink()) else set()
        paths.update(folder / f"{tid}_compare.pdf" for tid in ids)
    if task_id:
        paths.add(folder / f"{safe_id(task_id)}_compare.pdf")
    return {path for path in paths if path.exists() or path.is_symlink()}


def output_paths(project, task_id, language):
    pdf = project.output_directory("pdf", language)
    xpt = project.output_directory("xpt", language)
    program = project.output_directory(language, language)
    suffix = ".sas" if language == "sas" else ".R"
    paths = [program / f"{task_id}{suffix}", pdf / f"{task_id}.pdf", xpt / f"{task_id}.xpt"]
    if language == "sas":
        paths += sorted(pdf.glob(f"{task_id}--*.pdf"))
        paths += sorted(xpt.glob(f"{task_id}--*.xpt"))
    bundle = bundle_path(project, language)
    return [*paths, finalization_path(project), bundle, bundle.with_suffix(".manifest.json"), *sorted(comparison_paths(project, task_id))]


def supersede(project, task_id, language):
    destination = project.state / "superseded" / uuid.uuid4().hex / language
    for path in output_paths(project, task_id, language):
        if path.is_file() or path.is_symlink():
            folder = destination / path.parent.name / path.suffix.lstrip(".")
            folder.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), folder / path.name)


def describe(path):
    return {"path": str(path), "sha256": file_hash(path)}


def unchanged(artifact):
    path = Path(artifact["path"])
    return not path.is_symlink() and path.is_file() and file_hash(path) == artifact["sha256"]


def restore_publication(directory):
    journal = directory / "publication.json"
    if not journal.is_file():
        return
    for entry in read_json(journal):
        target = Path(entry["target"])
        staged = Path(entry["staged"])
        staged.unlink(missing_ok=True)
        if entry["backup"]:
            staged.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(entry["backup"], staged, follow_symlinks=False)
            staged.replace(target)
        else:
            target.unlink(missing_ok=True)
    journal.unlink()


def publish(project, task_id, language, directory, sources):
    """Keep a recovery journal before changing any visible name."""
    versions = {key: describe(source) for key, source in sources.items()}
    targets = {}
    for key, source in sources.items():
        kind, _, variant = key.partition(":")
        stem = f"{task_id}--{variant}" if variant else task_id
        targets[project.output_directory(kind, language) / f"{stem}{source.suffix}"] = key
    previous = set(output_paths(project, task_id, language))
    destination = project.state / "superseded" / directory.name / language
    entries = []
    for index, target in enumerate(sorted(previous | targets.keys())):
        backup = destination / f"{index:03d}" / target.name
        if target.is_file() or target.is_symlink():
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, backup, follow_symlinks=False)
        elif target.exists():
            raise HarnessError("OUTPUT_PATH_INVALID", f"产物路径已被目录占用：{target}")
        else:
            backup = None
        stage = target.with_name(f".{target.name}.{directory.name}.part")
        entries.append({"target": str(target), "backup": str(backup) if backup else None,
                        "staged": str(stage), "key": targets.get(target)})
    atomic_json(directory / "publication.json", entries)
    try:
        for entry in entries:
            if entry["key"]:
                stage = Path(entry["staged"])
                stage.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sources[entry["key"]], stage)
        for entry in entries:
            target = Path(entry["target"])
            if entry["key"]:
                os.replace(entry["staged"], target)
            else:
                target.unlink(missing_ok=True)
        artifacts = {key: {"path": str(path), "sha256": versions[key]["sha256"]}
                     for path, key in targets.items()}
        return artifacts, versions
    except BaseException:
        restore_publication(directory)
        raise


def begin_file_change(project, paths, *, task_id=None, spec_hash=None, approved_at=None):
    """Back up every visible name before modifying any, under the project lock."""
    directory = project.state / "superseded" / uuid.uuid4().hex
    entries = []
    for index, target in enumerate(paths):
        backup = None
        if target.exists() or target.is_symlink():
            backup = directory / str(index) / target.name
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, backup, follow_symlinks=False)
        entries.append({"target": str(target), "backup": str(backup) if backup else None,
                        "staged": str(target.with_name(f".{target.name}.{directory.name}.restore"))})
    atomic_json(directory / "publication.json", entries)
    atomic_json(project.state / "file-change.json", {"directory": str(directory),
                "task_id": task_id, "spec_hash": spec_hash, "approved_at": approved_at})


def recover_file_change(project, store):
    marker = project.state / "file-change.json"
    if marker.is_file():
        change = read_json(marker)
        task = store.task(change["task_id"]) if change["task_id"] else None
        committed = task and task["spec_hash"] == change["spec_hash"]
        if change.get("approved_at") is not None:
            committed = committed and task["approved_at"] == change["approved_at"]
        if not committed:
            restore_publication(Path(change["directory"]))
        marker.unlink()
