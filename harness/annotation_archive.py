"""Publish offline review records tied to a confirmed annotation version."""
from __future__ import annotations

from base64 import b64encode
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import re

from .common import HarnessError, atomic_json, atomic_text, file_hash, now, safe_id
from .materials import load_legacy_flag_profiles
from .specs import flag_coding_errors
from .publication import begin_file_change, output_paths, recover_file_change
from .review_page import render_approval_archive
from .row_definitions import clear_row_draft
from .shell_artifacts import read_shell_picture, shell_artifacts
from .treatment import validate_treatment_selection


def archive_path(project, task):
    task_id = safe_id(task["id"])
    spec_hash = task["spec_hash"]
    if not isinstance(spec_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", spec_hash):
        raise HarnessError("ANNOTATION_ARCHIVE_INVALID", "已确认标注的 SHA-256 无效。")
    try:
        stamp = datetime.fromisoformat(task["approved_at"]).strftime("%Y%m%dT%H%M%S%f")
    except (TypeError, ValueError) as e:
        raise HarnessError("ANNOTATION_ARCHIVE_INVALID", "标注确认时间无效。") from e
    return project.paths["shell_annotation"] / f"{task_id}--{stamp}Z--{spec_hash[:12]}.html"


def current_archive(project, task, store=None):
    if not task["approved_at"]:
        return None
    try:
        target = archive_path(project, task)
    except HarnessError:
        return None
    recorded = store.approval_record(task).get("archive_sha256") if store is not None else None
    current = None
    try:
        if not target.is_symlink() and target.is_file():
            current = file_hash(target)
    except OSError:
        pass
    if current is None:
        integrity = "missing"
    elif recorded is None:
        integrity = "unrecorded"
    else:
        integrity = "verified" if recorded == current else "modified"
    return {"path": str(target), "sha256": current, "current_sha256": current,
            "recorded_sha256": recorded, "integrity": integrity}


def archive_html(project, task, actor):
    metadata = shell_artifacts(project, task)["picture"]
    data = read_shell_picture(project, task, metadata)
    picture = (
        {"url": "data:image/png;base64," + b64encode(data).decode("ascii"), "inline": True}
        if data else {"reason": metadata.get("reason") or "冻结的表壳截图缺失或未通过校验。"}
    )
    return render_approval_archive(project.config["study_id"], task, picture, actor)


def prepare_target(target):
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise OSError("Invalid archive destination")
    except OSError as e:
        raise HarnessError("ANNOTATION_ARCHIVE_WRITE_FAILED", f"无法写入标注存档目录：{target.parent}") from e


def write_archive(target, html):
    try:
        atomic_text(target, html)
    except OSError as e:
        raise HarnessError("ANNOTATION_ARCHIVE_WRITE_FAILED", f"无法保存已确认标注的 HTML：{target}") from e
    return {"path": str(target), "sha256": sha256(html.encode("utf-8")).hexdigest()}


def _write_existing_approval(project, store, task, target):
    record = store.approval_record(task)
    prepare_target(target)
    return write_archive(target, archive_html(project, {**task, "approval_feedback": record.get("comment")}, record.get("actor")))


def _revision_paths(project, task, revision):
    spec_path = project.state / "shell_annotations" / f"{task['id']}.{revision['spec_hash']}.json"
    obsolete = sorted({path for lang in ("r", "sas") for path in output_paths(project, task["id"], lang)
                       if path.exists() or path.is_symlink()})
    return spec_path, obsolete


def _write_revision(spec_path, obsolete, revision):
    atomic_json(spec_path, revision["spec"])
    for path in obsolete:
        path.unlink()


def approve_with_archive(project, store, task, spec_hash, actor, *, comment="", revision=None):
    if task["spec_hash"] != spec_hash or not task["spec"]:
        raise HarnessError("SPEC_CHANGED", "规格已变化，请重新读取并确认当前版本。")
    if task["approved_at"]:
        existing = current_archive(project, task, store)
        if existing and (existing["integrity"] != "missing" or existing["recorded_sha256"]):
            return existing
        target = archive_path(project, task)
        _write_existing_approval(project, store, task, target)
        return current_archive(project, task, store)
    review = prepare_review(project, store, task, "approve", comment, revision)
    return publish_reviews(project, store, [review], actor)[0]["shell_annotation_archive"]


@dataclass
class Review:
    task: dict
    comment: str
    revision: dict | None
    confirmed: dict | None = None


def prepare_review(project, store, task, decision, comment, revision):
    if decision == "request_changes":
        return Review(task, comment, revision)
    load_legacy_flag_profiles(project, task)
    confirmed = {**task, "approved_at": now(), "state": "SPEC_APPROVED", "approval_feedback": comment}
    if revision:
        confirmed.update(spec=revision["spec"], spec_hash=revision["spec_hash"])
    from .rule_checks import rules_for
    rules_for(confirmed["spec"], confirmed["payload"])
    validate_treatment_selection(confirmed["spec"], confirmed["payload"],
                                 prior_spec=store.last_approved_spec(task, project.state))
    issues = flag_coding_errors(confirmed["spec"], confirmed["payload"]["schemas"])
    if issues:
        raise HarnessError("ANNOTATION_CODING_CONFLICT", "请先核对标注中的筛选编码。", errors=issues)
    prepare_target(archive_path(project, confirmed))
    return Review(task, comment, revision, confirmed)


def publish_reviews(project, store, reviews, actor):
    """Commit all reviewed tables under one project lock, file journal and DB transaction."""
    paths, revisions, invalidated = [], {}, set()
    checkpoint = None
    for review in reviews:
        task_id = review.task["id"]
        if review.revision:
            spec_path, obsolete = _revision_paths(project, review.task, review.revision)
            # Edited tables can invalidate the same study-wide bundles.
            obsolete = [path for path in obsolete if path not in invalidated]
            invalidated.update(obsolete)
            revisions[task_id] = spec_path, obsolete
            paths.extend([spec_path, *obsolete])
            checkpoint = dict(task_id=task_id, spec_hash=review.revision["spec_hash"])
        if review.confirmed:
            paths.append(archive_path(project, review.confirmed))
            checkpoint = dict(task_id=task_id, spec_hash=review.confirmed["spec_hash"],
                              approved_at=review.confirmed["approved_at"])
    # Every changed hash or approval timestamp becomes visible at the same SQLite commit.
    # One such transition therefore identifies the outcome of the entire journal on restart.
    if paths:
        begin_file_change(project, paths, **checkpoint)
    results = []
    try:
        with store.db:
            store.db.execute("BEGIN")
            for review in reviews:
                task_id, base_hash = review.task["id"], review.task["spec_hash"]
                revision, confirmed = review.revision, review.confirmed
                result = {"tfl_id": task_id, "spec_hash": revision["spec_hash"] if revision else base_hash}
                if revision:
                    _write_revision(*revisions[task_id], revision)
                if confirmed:
                    artifact = write_archive(archive_path(project, confirmed), archive_html(project, confirmed, actor))
                    store.approve(task_id, base_hash, actor, approved_at=confirmed["approved_at"],
                                  archive_sha256=artifact["sha256"], comment=review.comment, revision=revision,
                                  base_max_attempts=project.config["execution"]["max_attempts"])
                    result["shell_annotation_archive"] = current_archive(project, confirmed, store)
                else:
                    store.request_spec_changes(task_id, base_hash, review.comment, revision=revision)
                results.append({**result, "state": store.task(task_id)["state"]})
    except HarnessError as error:
        error.details["tfl_id"] = task_id
        raise
    finally:
        if paths:
            recover_file_change(project, store)
    for review in reviews:
        clear_row_draft(project, review.task["id"])
    return results


def backfill_approval_archives(project, store, snapshot):
    exported, errors = 0, []
    for task in store.tasks():
        if not task["approved_at"] or task["snapshot"] != snapshot or task["state"] == "REMOVED":
            continue
        try:
            target = archive_path(project, task)
            if (not target.is_symlink() and target.is_file()) or store.approval_record(task).get("archive_sha256"):
                continue
            _write_existing_approval(project, store, task, target)
        except HarnessError as exc:
            errors.append({"tfl_id": task["id"], "code": exc.code, "message": exc.message})
        else:
            exported += 1
    return {"directory": str(project.paths["shell_annotation"]), "exported": exported, "errors": errors}
