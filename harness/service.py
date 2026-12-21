"""Host-neutral workflow gates. Hosts decide when/how to repair code."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import uuid
from pathlib import Path

from .annotation_archive import approve_with_archive, backfill_approval_archives, current_archive, prepare_review, publish_reviews
from .common import HarnessError, ProjectLock, atomic_json, atomic_text, canonical, digest, file_hash, now, read_json, safe_id
from .materials import analysis_catalog, current_manifest, dataset_reader, load_legacy_flag_profiles, preprocess
from .publication import (
    begin_file_change, bundle_path, comparison_paths, finalization_path, output_paths, publish, recover_file_change,
    restore_publication, supersede, unchanged,
)
from .project import HARNESS_ROOT, Project, doctor, initialize
from .reused.character_filters import filter_contract
from .reused.program_header import program_header_contract
from .reused.rounding_rules import ROUNDING_RULE_SPEC
from .row_definitions import clear_row_draft, materialize_row_draft, update_row_draft
from .shell_annotation import review_revision, validate_review_fields
from .shell_artifacts import shell_artifacts
from .specs import PDF_ORIENTATION, annotation_warnings, flag_coding_errors, shell_for_display, template, validate_spec
from .store import Store
from .work_context import VALID_DETAILS, project_task_package


LANGUAGES = ("r", "sas")
# Bump when the deterministic output rules change. Missing versions require revalidation.
VALIDATOR_VERSION = "2.9"
_UI_ONLY_FILES = frozenset({"review.py", "review_page.py", "annotation_archive.py", "mcp_server.py", "launcher.py"})


def require_language(language):
    if language not in LANGUAGES:
        raise HarnessError("LANGUAGE_INVALID", "language 必须为 r 或 sas。")


def attempts_for(attempts, task, language):
    if not task.get("approved_at"):
        return []
    task_fp = (task.get("payload") or {}).get("table_fingerprint")
    result = []
    since = max(task["approved_at"], (task.get("payload") or {}).get("rerun_after", ""))
    for a in attempts:
        if a["started_at"] < since:
            continue
        report = a["report"]
        if not report or report.get("language", "r") != language:
            continue
        if report.get("spec_hash") != task["spec_hash"]:
            continue
        same_snapshot = report.get("snapshot") == task["snapshot"]
        same_fp = bool(task_fp and report.get("table_fingerprint") == task_fp)
        if same_snapshot or same_fp:
            result.append(report)
    return result


def accepted(reports):
    return next((report for report in reversed(reports) if report["status"] == "AUTO_VALIDATED"), None)


def attempt_limit(project, store, task, language):
    return store.approved_attempt_limit(task, language, project.config["execution"]["max_attempts"])


def charged_attempt(report):
    return not (report.get("source_run_id") or report.get("render_source") or report.get("config_only")
                or report.get("failure_stage") in {"infrastructure", "approved_rules"})


def budget_usage(store, attempts, task, language):
    """Keep validation version-specific but charge across approvals of the same inputs."""
    start = store.budget_start(task["id"])
    fp = task.get("payload", {}).get("table_fingerprint")
    return sum(1 for attempt in attempts if attempt["started_at"] >= start
               and (r := attempt.get("report")) and r.get("language", "r") == language
               and (r.get("snapshot") == task["snapshot"] or (fp and r.get("table_fingerprint") == fp))
               and charged_attempt(r))


def language_status(project, store, attempts, task, *, check_files=False):
    result = {}
    for language in LANGUAGES:
        reports = attempts_for(attempts, task, language)
        limit = attempt_limit(project, store, task, language)
        used = budget_usage(store, attempts, task, language)
        passed = accepted(reports)
        result[language] = {"latest_attempt": reports[-1]["attempt_id"] if reports else None,
                            "latest_status": reports[-1]["status"] if reports else None,
                            "validated_attempt": passed["attempt_id"] if passed else None}
        result[language]["remaining_attempts"] = max(0, limit - used)
        if passed:
            checks = passed.get("output_check", {}).get("statistical_acceptance", {})
            result[language]["statistical_acceptance"] = checks.get("status", "not_configured")
            if checks.get("status") == "passed":
                result[language]["acceptance_coverage"] = {k: checks.get(k, 0) for k in ("cells", "headers")}
            result[language]["approved_rule_checks"] = passed.get("output_check", {}).get(
                "approved_rule_checks", {"status": "not_configured"})
            result[language]["landscape_checked"] = passed.get("pdf_orientation") == PDF_ORIENTATION
        if check_files and passed:
            artifacts = passed.get("artifacts", {})
            result[language]["files_present"] = {"pdf", "xpt", language} <= artifacts.keys() and all(
                Path(item["path"]).is_file() for key, item in artifacts.items()
                if key.partition(":")[0] in {"pdf", "xpt", language})
    return result


_UNSET = object()


def failed_revalidation(history, report, *, validator_version=None, acceptance_sha256=_UNSET):
    for item in history:
        if item.get("source_run_id") != report["attempt_id"] or item["status"] != "AUTO_CHECK_FAILED":
            continue
        if validator_version is not None and item.get("validator_version") not in (None, validator_version):
            continue
        if (acceptance_sha256 is not _UNSET and "acceptance_sha256" in item
                and item.get("acceptance_sha256") != acceptance_sha256):
            continue
        return True
    return False


def validation_state(project, task_id, language, history):
    """Select the latest accepted attempt and check it against today's contract."""
    from .sas_workflow import load_acceptance

    report = accepted(history)
    if not report:
        return None, None, None
    try:
        expectations, current = load_acceptance(project, task_id, language=language)
    except (HarnessError, OSError):
        return report, None, "ACCEPTANCE_INVALID"
    # A failed replay under today's contract needs repair, even when the
    # retained last pass still has the old validator/acceptance fingerprint.
    if any(item.get("source_run_id") == report["attempt_id"] and item["status"] == "AUTO_CHECK_FAILED"
           and item.get("validator_version") == VALIDATOR_VERSION and item.get("acceptance_sha256") == current
           for item in history):
        return report, None, "REVALIDATION_FAILED"
    if report.get("validator_version") != VALIDATOR_VERSION:
        return report, None, "VALIDATOR_CHANGED"
    if current != report.get("acceptance_sha256"):
        return report, None, "ACCEPTANCE_CHANGED"
    if failed_revalidation(history, report, validator_version=VALIDATOR_VERSION, acceptance_sha256=current):
        return report, None, "REVALIDATION_FAILED"
    return report, expectations, None


def stale_languages(project, attempts, task):
    return [lang for lang in LANGUAGES
            if validation_state(project, task["id"], lang, attempts_for(attempts, task, lang))[2]]


def list_tasks(project, store, *, check_files=False):
    result = []
    for task in store.tasks():
        if task["state"] == "REMOVED":
            continue
        attempts = store.attempts(task["id"])
        stale = stale_languages(project, attempts, task)
        budget = {}
        for lang in LANGUAGES:
            limit = attempt_limit(project, store, task, lang)
            budget[lang] = {"limit": limit, "charged": budget_usage(store, attempts, task, lang),
                            "current_version": sum(map(charged_attempt, attempts_for(attempts, task, lang)))}
        result.append({"budget": budget, "requires_revalidation": stale, **{k: task[k] for k in ("id", "position", "state", "annotation_state", "snapshot", "spec_hash", "approved_at", "latest_attempt")},
                       "languages": language_status(project, store, attempts, task, check_files=check_files)})
    return result


def active_task(project, store, task_id, *, fast_hash=False):
    return _manifest_task(project, store, task_id, current_manifest(project, fast_hash=fast_hash))


def _manifest_task(project, store, task_id, manifest):
    task = store.task(safe_id(task_id))
    if task["snapshot"] != manifest["snapshot"] or task["state"] == "REMOVED":
        raise HarnessError("STALE_TASK", "任务已不属于当前研究清单，请重新读取当前任务。")
    load_legacy_flag_profiles(project, task)
    return task


def summarize_progress(tasks, targets=None):
    if targets is None:
        targets = [lang for lang in LANGUAGES if any(t["languages"][lang]["latest_attempt"] for t in tasks)] or ["r"]
    if not isinstance(targets, list) or not targets or any(lang not in LANGUAGES for lang in targets):
        raise HarnessError("LANGUAGE_INVALID", "target_languages 须为 r、sas 或两者的数组。")
    coverage = {}
    for lang in dict.fromkeys(targets):
        missing = [t["id"] for t in tasks if not t["languages"][lang]["validated_attempt"]
                   or lang in t.get("requires_revalidation", []) or t["languages"][lang].get("files_present") is False]
        coverage[lang] = {"expected": len(tasks), "validated": len(tasks)-len(missing), "missing": missing}
    for t in tasks:
        ready = sum(t["id"] not in c["missing"] for c in coverage.values())
        if ready and ready < len(coverage):
            t["last_attempt_state"] = t["state"]
            t["state"] = "PARTIALLY_VALIDATED"
        elif not ready and t["state"] == "AUTO_VALIDATED":
            t["last_attempt_state"] = t["state"]
            t["state"] = "REVALIDATION_REQUIRED" if set(coverage).intersection(t.get("requires_revalidation", ())) else "INCOMPLETE"
    complete = bool(tasks) and not any(c["missing"] for c in coverage.values())
    return {"coverage": coverage, "target_languages": list(coverage), "complete": complete,
            "next_action": "merge" if complete else "get-task: continue an unfinished task"}


def status(project, *, startup=False, targets=None):
    result = project.summary()
    if not (project.state / "state.sqlite").exists():
        return {**result, "tasks": [], **summarize_progress([], targets), "next_action": "preprocess"}
    store = Store(project.state)
    try:
        result["tasks"] = list_tasks(project, store, check_files=True)
        result["budget_used"] = {lang: sum(t["budget"][lang]["charged"] for t in result["tasks"])
                                 for lang in LANGUAGES}
        try:
            manifest = current_manifest(project, fast_hash=True)
            if manifest.get("input_quality"):
                result["input_quality"] = manifest["input_quality"]
            result["inputs_current"] = True
            result.update(summarize_progress(result["tasks"], targets))
        except HarnessError as e:
            if e.code == "LANGUAGE_INVALID":
                raise
            result["inputs_current"] = False
            result["complete"] = False
            result["next_action"] = "confirm_input_revision" if e.code == "INPUT_CHANGED" else "preprocess"
            result["input_status"] = {"code": e.code, "message": e.message, **e.details}
        return result
    finally:
        store.close()


def check_approved_flags(task):
    errors = flag_coding_errors(task["spec"], task["payload"]["schemas"])
    if errors:
        raise HarnessError("ANNOTATION_CODING_CONFLICT", f"{task['id']} 需要修订标注并重新审阅。", errors=errors)


def feedback_summary(report):
    if not report:
        return None
    check = report.get("output_check", {})
    from .finalization import validation_coverage
    coverage = {"checks": validation_coverage(report)} if report.get("status") == "AUTO_VALIDATED" else {}
    return {**report, **coverage, "output_check": {key: value for key, value in check.items() if key != "reports"},
            "report_ids": list(check.get("reports", {}))}


def _build_task_package(project, store, task_id, targets=None, host_context=None):
    from .sas_workflow import acceptance_path, load_acceptance, xport_inputs

    task = active_task(project, store, task_id, fast_hash=True)
    attempts = store.attempts(task_id)
    feedback = next((a["report"] for a in reversed(attempts) if a["id"] == task["latest_attempt"]), None)
    payload = task["payload"]
    def missing_catalog_columns(schema):
        columns = {item["name"].upper() for item in schema["variables"]}
        catalog = schema.get("analysis_catalog", {})
        missing = set()
        if {"PARAMCD", "DTYPE"} <= columns and "parameter_visit_imputation" not in catalog:
            missing |= {"PARAMCD", "AVISIT", "AVISITN", "DTYPE"} & columns
        if {"PARAMCD", "CRIT1FL"} <= columns and "parameter_criteria_flags" not in catalog:
            missing |= {"PARAMCD", "CRIT1FL"}
        return [v["name"] for v in schema["variables"] if v["name"].upper() in missing]

    add_metadata = [(schema, missing_catalog_columns(schema)) for schema in payload["schemas"].values()]
    if any("sas_member" not in schema or columns for schema, columns in add_metadata):
        # Read only bounded metadata summaries from verified frozen inputs.
        snapshot = project.state / "snapshots" / task["snapshot"]
        hashes = {item["name"]: item["sha256"] for item in read_json(snapshot / "manifest.json")["inputs"] if item["kind"] == "data"}
        for schema, columns in add_metadata:
            if "sas_member" in schema and not columns:
                continue
            frozen = snapshot / "data" / schema["file"]
            if frozen.is_symlink() or not frozen.is_file() or file_hash(frozen) != hashes[frozen.name]:
                raise HarnessError("SNAPSHOT_CHANGED", "冻结的数据文件有变化，请恢复原件。")
            reader = dataset_reader(frozen)
            if "sas_member" not in schema:
                _, meta = reader(str(frozen), metadataonly=True, output_format="dict")
                schema.update(sas_member=meta.table_name or frozen.stem.upper(), source_sha256=hashes[frozen.name])
            if columns:
                data, _ = reader(str(frozen), usecols=columns, output_format="dict", disable_datetime_conversion=True)
                additional = {key: value for key, value in analysis_catalog(data).items()
                              if key in {"parameter_visit_imputation", "parameter_criteria_flags"}}
                schema.setdefault("analysis_catalog", {}).update(additional)
    try:
        expectations, _ = load_acceptance(project, task_id)
        acceptance = {"path": str(acceptance_path(project, task_id)), "required_reports": {
            key: item.model_dump(include={"analysis_method", "parameter"}, exclude_unset=True)
            for key, item in expectations.reports.items()
        } if expectations else {}}
    except HarnessError as e:
        acceptance = {"error": e.message}
    next_action = {"NEEDS_SPEC": "Read materials/reference, resolve questions with user, save shell_annotation",
                   "SPEC_READY": "tfl_confirm_shell_annotation: open the localhost annotation review page",
                   "SPEC_CHANGES_REQUESTED": "Read shell_annotation_review_feedback and revise the shell_annotation before requesting review again",
                   "SPEC_APPROVED": "Write and self-review the requested language, then submit",
                   "AUTO_CHECK_FAILED": "Read the requested language's feedback and repair the draft",
                   "CANCELLED": "Continue only if the user requests it",
                   "ESCALATED": "Check the requested language's remaining attempts",
                   "AUTO_VALIDATED": "See per-language status, then continue or merge draft"}.get(task["state"], "Inspect state and latest feedback")
    result = {"tfl_id": task_id, "state": task["state"], "annotation_state": task["annotation_state"],
              "snapshot": task["snapshot"], "pdf_orientation": PDF_ORIENTATION,
              "task": payload, "shell_artifacts": shell_artifacts(project, task),
              "shell_annotation_archive": current_archive(project, task, store),
              "spec": task["spec"], "spec_hash": task["spec_hash"],
              "spec_review_feedback": store.spec_review_feedback(task),
              "spec_approval_feedback": store.spec_approval_feedback(task),
              "latest_feedback": feedback_summary(feedback),
              "languages": language_status(project, store, attempts, task, check_files=True),
              "feedback_by_language": {lang: feedback_summary(reports[-1]) for lang in LANGUAGES if (reports := attempts_for(attempts, task, lang))},
              "spec_template": template(payload),
              "draft_program_path": str(project.root / "work" / "R" / f"{task_id}.R"),
              "draft_sas_program_path": str(project.root / "work" / "SAS" / f"{task_id}.sas"),
              "r_contract": {"data": "tfl_read_adam('ADSL')", "pdf": "默认提交 report_spec；直接用 reporter 时写入 tfl_pdf_path()。",
                             "xpt": "tfl_export_xpt(final_display_df)",
                             "section_xpt": "tfl_export_section_xpt(section_df, filename)，文件名匹配 additional_reports[].xpt。",
                             "xpt_column_rule": "展示列放最后并与 Shell 列顺序一致。",
                             "statistical_acceptance_path": str(acceptance_path(project, task_id, language="r")),
                             "helpers": ["tfl_read_adam", "tfl_export_xpt", "tfl_export_section_xpt",
                                         "tfl_n_subjects", "tfl_round_display", "tfl_infer_precision",
                                         "tfl_fmt_num", "tfl_fmt_pct", "tfl_fmt_npct",
                                         "tfl_fmt_pvalue", "tfl_fmt_ratio", "tfl_fmt_ci", "tfl_fmt_date"],
                             "note": "Runner 自动加载 R/tfl_io.R；不要 source、安装包或自行调用 Rscript。格式化 ADaM 日期列请直接用 tfl_fmt_date(x)（haven 已解码为 R Date，严禁 as.Date(as.numeric(x), origin='1960-01-01')）。"},
              "sas_contract": {"engine": "OpenSAS 0.9.1", "data": "/work/input_file/Dataset",
                               "xport_inputs": xport_inputs(payload, task["spec"]),
                               "xpt": "/work/output/data/final.xpt", "statistical_acceptance": acceptance,
                               "reference_tool": "tfl_reference(language=sas, tfl_id=...)",
                               "helpers": ["%tfl_population", "%tfl_header", "%tfl_precision",
                                           "%tfl_freq", "%tfl_stats", "%tfl_final", "%tfl_export",
                                           "%tfl_fmt_num", "%tfl_fmt_pct", "%tfl_fmt_npct",
                                           "%tfl_fmt_npct_e", "%tfl_fmt_ratio_npct",
                                           "%tfl_fmt_meansd", "%tfl_fmt_minmax",
                                           "%tfl_fmt_pval", "%tfl_fmt_ratio"],
                               "note": "Runner 自动预加载 SAS/tfl_macros.sas（不要 %include，也无需手写舍入/格式化宏）；DATA 步输出列请先声明 LENGTH ... $200;，直接调用 %tfl_fmt_meansd / %tfl_fmt_minmax / %tfl_fmt_num / %tfl_fmt_npct / %tfl_fmt_ratio_npct 或整表宏 %tfl_stats / %tfl_freq / %tfl_final。"},
              "annotation_coding_issues": flag_coding_errors(task["spec"], payload["schemas"]) if task["spec"] else [],
              "annotation_warnings": annotation_warnings(task["spec"], payload["schemas"], payload) if task["spec"] else [],
              "next_action": next_action}
    shell = payload["shell"]
    title = shell.get("title") or {}
    for language in LANGUAGES:
        result[f"{language}_contract"].update(
            program_header=program_header_contract(
                task_id, language, title=(task.get("spec") or {}).get("display", {}).get("title") or title.get("text"),
                population=shell.get("analysis_population") or title.get("population"), host_context=host_context,
            ),
            rounding_rule=ROUNDING_RULE_SPEC,
            character_filter_rule=filter_contract(language),
        )
    progress = {"id": task_id, "state": task["state"], "languages": result["languages"],
                "requires_revalidation": stale_languages(project, attempts, task)}
    result["target_languages"] = summarize_progress([progress], targets)["target_languages"]
    result.update({k: v for k, v in progress.items() if k not in ("id", "languages")})
    if set(progress["requires_revalidation"]) & set(result["target_languages"]):
        result["next_action"] = "验收版本或独立清单有变化。核对清单后使用 tfl_revalidate 按语言复验。"
    elif progress["state"] in {"PARTIALLY_VALIDATED", "INCOMPLETE"}:
        result["next_action"] = "查看各语言反馈，继续未通过的语言。"
    if task.get("prior_spec") is not None:
        result["previous_shell_annotation"] = task["prior_spec"]
    supplemental = store.supplemental_evidence(task)
    if supplemental:
        result["supplemental_evidence"] = supplemental
    return result, task


def task_package(project, store, task_id):
    package, _ = _build_task_package(project, store, task_id)
    return package


def summarize_task_package(package):
    """Keep task semantics in context, removing repeated views and audit metadata."""
    task = package["task"]
    shell = task["shell"]
    table = shell["table"]
    shell_summary = {key: value for key, value in shell.items() if key != "footnote_text"}
    shell_summary["table"] = {
        key: value for key, value in table.items()
        if key not in {"matrix", "rows", "value_examples"}
    }
    shell_summary["table"]["rows"] = [
        {key: row[key] for key in ("index", "is_header", "cells")} for row in table["rows"]
    ]
    define = task["define"]
    define_summary = dict(define)
    define_summary["datasets"] = []
    for dataset in define["datasets"]:
        dataset_summary = dict(dataset)
        # Preserve Define-specific derivation, comments, origin, precision, codes and value_level_metadata.
        dataset_summary["variables"] = [
            {key: value for key, value in variable.items()
             if key == "name" or (value not in (None, "", [], {}) and key not in {"oid", "mandatory"})}
            for variable in dataset["variables"]
        ]
        define_summary["datasets"].append(dataset_summary)
    package["task"] = {**task, "shell": shell_summary, "define": define_summary}
    package["task_detail"] = "summary"
    package["detail_available"] = (
        "摘要保留 Shell 每行单元格、全部变量及分析目录和 Define 业务字段（含参数级 ValueListDef 与 CodeList 译文），"
        "省去重复矩阵、行拆分和示例、空 Define 字段及变量 OID/mandatory。"
        "需原结构时用 tfl_task(action=\"get\", detail=\"full\", tfl_id=当前表号)。"
    )
    if package["spec"]:
        package.pop("spec_template")
        package["detail_available"] += " 已有标注时，空白标注模板也可用 detail=full 取得。"
    if package["latest_feedback"]:
        feedback = package["latest_feedback"]
        package["latest_feedback"] = {key: feedback.get(key) for key in ("attempt_id", "language", "status")}
    return package


def supersede_outputs(project, task_id):
    for language in LANGUAGES:
        supersede(project, task_id, language)


def update_rows(project, store, task_id, *, row_draft_token, rows):
    from .reused.annotation_schema import coerce_json_value, sanitize_row_entry

    task = active_task(project, store, task_id)
    rows = coerce_json_value(rows, list)
    if isinstance(rows, list):
        rows = [sanitize_row_entry(item) for item in rows]
    return update_row_draft(project, task, expected_token=row_draft_token, rows=rows)


def save_spec(project, store, task_id, spec, *, row_draft_token=None, validate_review=False):
    from .reused.annotation_schema import sanitize_annotation_payload

    task = active_task(project, store, task_id)
    spec = sanitize_annotation_payload(spec)
    spec = materialize_row_draft(project, task, spec, row_draft_token=row_draft_token)
    if validate_review or row_draft_token:
        validate_review_fields(spec)
    if validate_review:
        # Preserve a historical approval when only source evidence is being appended.
        old = task.get("spec") or {}
        evidence_only = (task.get("approved_at") and
                         {k: v for k, v in old.items() if k != "sources"} ==
                         {k: v for k, v in spec.items() if k != "sources"} and
                         all(s in (spec.get("sources") or []) for s in (old.get("sources") or [])))
        if not evidence_only:
            from .row_definitions import bind_new_rows
            spec = bind_new_rows(spec, task["payload"])
    prior_spec = store.last_approved_spec(task, project.state)
    validate_spec(spec, task["payload"], prior_spec=prior_spec, strict_row_coverage=bool(row_draft_token))
    if task["approved_at"] and isinstance(task.get("spec"), dict):
        old_core = {k: v for k, v in task["spec"].items() if k != "sources"}
        new_core = {k: v for k, v in spec.items() if k != "sources"}
        old_sources = task["spec"].get("sources") or []
        new_sources = spec.get("sources") or []
        if canonical(old_core) == canonical(new_core) and all(s in new_sources for s in old_sources):
            known_sources = [*old_sources, *store.supplemental_evidence(task)]
            added = [s for s in new_sources if s not in known_sources]
            if added:
                store.record_supplemental_evidence(task_id, task["spec_hash"], added)
            clear_row_draft(project, task_id)
            return {
                "tfl_id": task_id,
                "spec_hash": task["spec_hash"],
                "state": task["state"],
                "approved_at": task["approved_at"],
                "approval_preserved": True,
                "unchanged": not added,
                "supplemental_evidence_added": added,
            }
    spec_hash = digest({"snapshot": task["snapshot"], "spec": spec})
    if spec_hash == task["spec_hash"]:
        clear_row_draft(project, task_id)
        return {"tfl_id": task_id, "spec_hash": spec_hash, "state": task["state"], "unchanged": True}
    path = project.state / "shell_annotations" / f"{task_id}.{spec_hash}.json"
    atomic_json(path, spec)
    paths = sorted({p for lang in LANGUAGES for p in output_paths(project, task_id, lang) if p.exists() or p.is_symlink()})
    begin_file_change(project, paths, task_id=task_id, spec_hash=spec_hash)
    try:
        for target in paths:
            target.unlink()
        store.save_spec(task_id, spec, spec_hash)
    finally:
        recover_file_change(project, store)
    clear_row_draft(project, task_id)
    warnings = annotation_warnings(spec, task["payload"]["schemas"], task["payload"])
    return {"tfl_id": task_id, "spec_hash": spec_hash, "state": "SPEC_READY", "spec_path": str(path),
            **({"warnings": warnings} if warnings else {}),
            "next_action": "用 tfl_confirm_shell_annotation 打开 localhost 审阅页，等用户审阅后再继续。"}


def implementation_hash():
    """Hash execution- and validation-relevant harness files, excluding UI-only files and missing lockfiles."""
    files = sorted(
        p for p in [*HARNESS_ROOT.joinpath("harness").rglob("*.py"), *HARNESS_ROOT.joinpath("R").glob("*.R")]
        if p.name not in _UI_ONLY_FILES
    )
    uv_lock = HARNESS_ROOT / "uv.lock"
    if uv_lock.is_file():
        files.append(uv_lock)
    return digest({str(p.relative_to(HARNESS_ROOT)): file_hash(p) for p in files})


def _render_inputs(directory, language, reports):
    base = directory / "outputs"
    if language == "sas":
        base /= "data"
    primary = "final.xpt" if language == "sas" else "output.xpt"
    return [base / (primary if section == "primary" else name) for section, name, _ in reports]


def _cacheable(path, directory):
    return (path.resolve().parent == path.parent and directory in path.parents and
            not path.is_symlink() and path.is_file() and path.stat().st_size <= 256 * 1024 * 1024)


def _previous_execution(reports, key, task_dir, language, sections):
    for report in reversed(reports):
        if (report.get("execution_key") != key or not report.get("render_inputs")
                or report.get("failure_stage") not in (None, "outputs") or report.get("render_source")):
            continue
        directory = task_dir / safe_id(report["attempt_id"])
        paths = _render_inputs(directory, language, sections)
        if paths and all(_cacheable(p, directory) and report["render_inputs"].get(p.name) == file_hash(p)
                         for p in paths):
            return report, paths
    return None, []


def submit(project, store, task_id, spec_hash, code=None, program_path=None, host_context=None, *,
           language="r", report_spec=None, additional_reports=..., source_run_id=None, preflight_only=False, source_model=None):
    from pydantic import ValidationError

    from .reused.r_static import run_static_r_checks
    from .reused.sas_reports import (ADDITIONAL_REPORTS, ReportSpec, approved_identity,
                                     extract_required_continuation_sections, requires_oc_locf, title_methods)
    from .reused.tracker_reader import programming_note
    from .runner import check_outputs, execute, execute_r, image_info
    from . import sas_workflow

    require_language(language)
    manifest = current_manifest(project)
    task = _manifest_task(project, store, task_id, manifest)
    if not task["approved_at"]:
        raise HarnessError("SPEC_NOT_CONFIRMED", "当前 Spec 尚未经用户确认；请先保存并完成人工审阅批准后再提交。")
    if task["spec_hash"] != spec_hash:
        raise HarnessError(
            "SPEC_NOT_CONFIRMED",
            f"当前 Spec 已获批，但传入的 spec_hash ({spec_hash}) 与已批准哈希 ({task['spec_hash']}) 不匹配；"
            "请调用 tfl_task(action='get') 复制完整的最新 spec_hash 后重试。",
        )
    check_approved_flags(task)
    use_report_spec = language == "sas" or report_spec is not None
    additional_reports = [] if additional_reports is ... else additional_reports
    errors = []
    validators = {"additional_reports": (list, ADDITIONAL_REPORTS.validate_python, additional_reports)}
    if use_report_spec:
        validators["report_spec"] = (dict, ReportSpec.model_validate, report_spec)
    for field, (expected_type, validate, value) in validators.items():
        if not isinstance(value, expected_type):
            errors.append({"loc": (field,), "type": f"{expected_type.__name__}_type",
                           "msg": f"{field} 必须为 JSON {'数组' if expected_type is list else '对象'}。"})
            continue
        try:
            validate(value, strict=True)
        except ValidationError as exc:
            errors.extend({**item, "loc": (field, *item["loc"])}
                          for item in exc.errors(include_input=False, include_context=False, include_url=False))
    if errors:
        raise HarnessError("INVALID_REPORT_CONFIG", "报告配置结构无效，请核对字段名称与数据类型。", errors=errors)
    if (code is None) == (program_path is None):
        raise HarnessError("INVALID_PROGRAM", "code 和 program_path 必须且只能提供一个。")
    suffix = ".sas" if language == "sas" else ".R"
    if program_path is not None:
        path = project.resolve(program_path)
        drafts = project.root / "work" / language.upper()
        raw = Path(program_path).expanduser()
        raw = raw if raw.is_absolute() else project.root / raw
        if (drafts not in path.parents or raw != path or path.suffix.lower() != suffix.lower()
                or not path.is_file() or path.stat().st_nlink != 1):
            raise HarnessError("INVALID_PROGRAM_PATH", f"程序必须是 work/{language.upper()}/ 内独立的 {suffix} 草稿。")
        if path.stat().st_size > 1024 * 1024:
            raise HarnessError("INVALID_PROGRAM", "程序文件不得超过 1 MiB。")
        code = path.read_text(encoding="utf-8")
    if not isinstance(code, str) or len(code.encode()) > 1024 * 1024:
        raise HarnessError("INVALID_PROGRAM", "程序必须为不超过 1 MiB 的文本。")

    expectations, acceptance_hash = sas_workflow.load_acceptance(project, task_id, language=language)
    config = {"report_spec": report_spec, "additional_reports": additional_reports} if use_report_spec else {}
    if len(canonical(config).encode()) > 1024 * 1024:
        raise HarnessError("INVALID_REPORT_CONFIG", "报告配置不得超过 1 MiB。", errors=["report_spec / additional_reports 超限"])
    expected_model = source_model if source_run_id else (host_context or {}).get("model")
    sas_reports = []
    if language == "sas":
        static, sas_reports = sas_workflow.prepare(
            code, config, task, expectations, require_header=True, expected_model=expected_model,
        )
    elif use_report_spec:
        static = run_static_r_checks(
            code, task_id=task_id, require_header=True, expected_model=expected_model,
            expected_orientation=PDF_ORIENTATION, report_spec_mode=True, task_payload=task["payload"],
        )
        spec_errors, sas_reports = sas_workflow.prepare_report_spec(config, task, expectations)
        if spec_errors:
            static["issues"].extend(
                {"check": "r_report_spec", "severity": "error", "message": msg} for msg in spec_errors
            )
            static["counts"]["error"] += len(spec_errors)
            static["status"] = "error"
    else:
        static = run_static_r_checks(
            code, task_id=task_id, require_header=True, expected_model=expected_model,
            expected_orientation=PDF_ORIENTATION, task_payload=task["payload"],
        )
        primary = expectations.reports["primary"] if expectations else None
        needs_variants = expectations and (
            set(expectations.reports) != {"primary"} or primary.analysis_method or primary.parameter
        )
        display = task["spec"]["display"]
        if (needs_variants or additional_reports or any(approved_identity(display)) or title_methods(display["title"])
                or requires_oc_locf(programming_note(task["payload"]["tracker"]["original"]))
                or extract_required_continuation_sections(task["payload"]["shell"].get("programming_note"))):
            static["issues"].append({
                "check": "r_report_spec", "severity": "error",
                "message": "表内分节、获批标注或验收清单指定分析方法/参数时须提供 report_spec；有续表时还须提供 additional_reports 并导出各分节 XPT。",
            })
            static["counts"]["error"] += 1
            static["status"] = "error"
    from . import rule_checks
    rules = rule_checks.rules_for(task["spec"], task["payload"])
    if rules and not static["counts"]["error"]:
        provided = {name for name, _, _ in sas_reports} if use_report_spec else {"primary"}
        missing = {rule.section for rule in [*rules.cells, *rules.categories, *rules.records]} - provided
        if missing:
            raise HarnessError("INVALID_REPORT_CONFIG", f"缺少获批核验分节 {sorted(missing)}。")
    if preflight_only:
        return {"tfl_id": task_id, "language": language, "preflight_only": True, "static": static,
                "status": "PREFLIGHT_FAILED" if static["counts"]["error"] else "PREFLIGHT_PASSED",
                "next_action": "修复预检错误后再提交。" if static["counts"]["error"] else "尚未执行沙箱，需正式提交。"}
    config_only = bool(static["counts"]["error"]) and all(
        x.get("check") in ("r_report_spec", "sas_report_spec") for x in static["issues"] if x.get("severity") == "error")
    environment = {"id": "not-executed"}
    if static["counts"]["error"] == 0:
        environment = image_info(project, language="sas") if language == "sas" else image_info(project)
    implementation = implementation_hash()
    fingerprint = digest({"snapshot": task["snapshot"], "spec_hash": spec_hash, "language": language,
                          "execution": project.config["execution"], "environment": environment,
                          "implementation": implementation, "report_config": config, "author_model": expected_model,
                          "acceptance_sha256": acceptance_hash})
    code_hash = digest(code)
    history = store.attempts(task_id)
    reports = attempts_for(history, task, language)
    last_pass = accepted(reports)
    used = budget_usage(store, history, task, language)
    limit = attempt_limit(project, store, task, language)
    if not source_run_id:
        for previous in reversed(reports):
            if previous["fingerprint"] != fingerprint or previous["code_hash"] != code_hash:
                continue
            if previous["status"] in {"RUNNING", "INTERRUPTED", "CANCELLED"} or previous.get("failure_stage") in {"infrastructure", "approved_rules"}:
                continue
            if previous["status"] == "AUTO_VALIDATED":
                if (previous != last_pass
                        or failed_revalidation(reports, previous, validator_version=VALIDATOR_VERSION,
                                               acceptance_sha256=acceptance_hash)
                        or not all(unchanged(a) for a in previous["artifacts"].values())):
                    continue
            return {**previous, "deduplicated": True, "remaining_attempts": max(0, limit - used),
                    "validated_attempt": last_pass["attempt_id"] if last_pass else None,
                    "next_action": "同一程序及配置已检查。根据反馈修改后再提交，或主动发起复验。"}
    execution_key = digest([task["snapshot"], spec_hash, language, code_hash, implementation,
                            environment, project.config["execution"]])
    reuse, paths = None, []
    if (use_report_spec and not source_run_id and not static["counts"]["error"]
            and not (last_pass and failed_revalidation(reports, last_pass, validator_version=VALIDATOR_VERSION,
                                                       acceptance_sha256=acceptance_hash))):
        reuse, paths = _previous_execution(reports, execution_key, project.state / "attempts" / task_id,
                                           language, sas_reports)
    if not (source_run_id or reuse or config_only) and used >= limit:
        with store.db:
            store.db.execute("UPDATE task SET state='ESCALATED',updated_at=? WHERE id=?", (now(), task_id))
        raise HarnessError("ATTEMPT_BUDGET_EXHAUSTED",
                           f"{language.upper()} 本版规格已用完 {limit} 次尝试，请立即停止提交并向研究方汇报；"
                           "以下 operator_script 仅供人类研究方在终端手动追加额度，严禁 Agent 自行执行。",
                           operator_script=str(HARNESS_ROOT / "scripts/extend_attempts.py"),
                           operator_args=[str(project.root), task_id, language, spec_hash],
                           limit=limit, used=used, language=language, validated_attempt=last_pass["attempt_id"] if last_pass else None)
    attempt_id = "a_" + uuid.uuid4().hex[:16]
    directory = project.state / "attempts" / task_id / attempt_id
    directory.mkdir(parents=True)
    program = directory / f"program{suffix}"
    atomic_text(program, code)
    spec_path = directory / "spec.json"
    atomic_json(spec_path, task["spec"])
    report = {"validator_version": VALIDATOR_VERSION, "tfl_id": task_id, "attempt_id": attempt_id, "spec_hash": spec_hash, "code_hash": code_hash,
              "snapshot": task["snapshot"], "table_fingerprint": task["payload"].get("table_fingerprint"),
              "status": "AUTO_CHECK_FAILED", "fingerprint": fingerprint,
              "language": language, "static": static, "environment": environment, "attempt_directory": str(directory),
              "host_context": host_context or {"host": "local-cli"}, "source_run_id": source_run_id,
              "author_model": expected_model,
              "validated_attempt": last_pass["attempt_id"] if last_pass else None,
              "execution_key": execution_key, "config_only": config_only,
              "render_source": reuse["attempt_id"] if reuse else None,
              "remaining_attempts": max(0, limit - used - (0 if source_run_id or reuse or config_only else 1)),
              "acceptance_sha256": acceptance_hash}
    if use_report_spec:
        config_path = directory / "report-config.json"
        atomic_json(config_path, config)
        report.update(report_config_sha256=file_hash(config_path),
                      report_order=["primary"], section_order=[name for name, _, _ in sas_reports])
    if expectations:
        atomic_json(directory / "analysis-acceptance.json", expectations.model_dump(exclude_unset=True))
    store.begin_attempt(attempt_id, task_id, fingerprint, code_hash, directory, report)
    data_dir = directory / "data"
    try:
        if static["counts"]["error"]:
            report["failure_stage"] = "static"
        else:
            data_dir.mkdir()
            data_hashes = {i["name"]: i["sha256"] for i in manifest["inputs"] if i["kind"] == "data"}
            inputs = {}
            for name in task["spec"]["analysis"]["datasets"]:
                filename = manifest["dataset_files"][name]
                source = project.state / "snapshots" / manifest["snapshot"] / "data" / filename
                if source.is_symlink() or not source.is_file() or file_hash(source) != data_hashes[filename]:
                    raise HarnessError("SNAPSHOT_CHANGED", "冻结的输入已被修改，请恢复原件。")
                inputs[name] = data_dir / (sas_workflow.mounted_filename(filename) if language == "sas" else filename)
                shutil.copy2(source, inputs[name])
            counts = None
            if rules:
                analysis = task["spec"]["analysis"]
                try:
                    counts = rule_checks.compute(rules, analysis["subject_key"], inputs)
                except ValueError as exc:
                    raise HarnessError("QC_RULE_CONFLICT", str(exc)) from exc
            if reuse:
                for src, dest in zip(paths, _render_inputs(directory, language, sas_reports)):
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, dest)
                    if file_hash(dest) != reuse["render_inputs"][src.name]:
                        raise HarnessError("ARTIFACT_CHANGED", "复用的展示 XPT 已发生变化。")
                run = {**reuse["run"], "reused": True}
            else:
                run = (execute(project, directory, environment, data_dir, spec_path, language=language) if language == "sas"
                       else execute_r(project, directory, environment, data_dir, spec_path))
            report["run"] = run
            if run.get("container_cleanup_failed") and not reuse:
                store.event(task_id, "container_cleanup_failed", {"attempt_id": attempt_id})
            if run["status"] != "passed":
                report["failure_stage"] = "infrastructure" if run["returncode"] in {125, 126, 127} else f"{language}_execution"
            elif language == "r" and run.get("warning_count"):
                report["failure_stage"] = "r_warning"
            elif language == "sas" and run.get("critical_warnings"):
                report["failure_stage"] = "sas_warning"
            else:
                if use_report_spec:
                    report["render_inputs"] = {p.name: file_hash(p) for p in _render_inputs(directory, language, sas_reports)
                                               if _cacheable(p, directory)}
                if language == "sas":
                    check, sources = sas_workflow.check(
                        directory, task, sas_reports, expectations,
                        study_id=project.config.get("study_id", ""),
                        language="sas",
                    )
                elif use_report_spec:
                    check, sources = sas_workflow.check(
                        directory, task, sas_reports, expectations,
                        study_id=project.config.get("study_id", ""),
                        xpt_dir=directory / "outputs",
                        primary_xpt="output.xpt",
                        language="r",
                    )
                else:
                    check = check_outputs(directory, task["payload"], task["spec"], acceptance=expectations)
                    sources = {"pdf": directory / "outputs/output.pdf", "xpt": directory / "outputs/output.xpt"}
                sections = [(name, path, spec) for (name, _, spec), path in zip(
                    sas_reports, _render_inputs(directory, language, sas_reports))] if use_report_spec else [
                    ("primary", sources["xpt"], None)]
                rule_checks.audit(rules, counts, sections,
                                  shell_for_display(task["payload"]["shell"], task["spec"]["display"]), check)
                report["output_check"] = check
                if check["status"] == "fail":
                    report["failure_stage"] = "outputs"
                else:
                    current_manifest(project)
                    artifacts, versions = publish(project, task_id, language, directory, {language: program, **sources})
                    report.update(status="AUTO_VALIDATED", artifacts=artifacts, version_artifacts=versions,
                                  pdf_orientation=PDF_ORIENTATION,
                                  validated_attempt=attempt_id, next_action="本轮自动验收通过，可继续工作或合并审阅稿。")
        if report["status"] != "AUTO_VALIDATED":
            if report["failure_stage"] == "infrastructure":
                report["next_action"] = "检查执行环境后再试。"
            elif report["failure_stage"] == "sas_execution" and report["remaining_attempts"] and any(
                    issue["severity"] == "error" for issue in report["run"].get("diagnostics", [])):
                report["next_action"] = next(issue["message"] for issue in report["run"]["diagnostics"]
                                             if issue["severity"] == "error")
            elif report["failure_stage"] == "sas_warning":
                report["next_action"] = "修复 run.critical_warnings 所列的 SAS 数据问题后重新提交。"
            elif source_run_id:
                report["next_action"] = "复验失败，查看结构化反馈。上次通过的产物仍可查看。"
            else:
                report["next_action"] = ("根据结构化反馈修改程序或报告配置后，再提交同一种语言。" if report["remaining_attempts"]
                                         else "本语言执行额度已用完，停止改写并报告该项，继续其他可执行任务。可对原执行结果修正报告配置。")
    except (KeyboardInterrupt, SystemExit):
        report.update(status="CANCELLED", failure_stage="cancelled", next_action="用户取消，可在同一项目继续。")
        raise
    except Exception as e:
        code = getattr(e, "code", "EXECUTION_ERROR")
        conflict = code == "QC_RULE_CONFLICT"
        report.update(failure_stage="approved_rules" if conflict else "infrastructure",
                      error={"code": code, "message": str(e)},
                      next_action="请核对获批核验规则及人群定义，变更规则须重新送审。" if conflict else "检查执行环境后再试。")
    finally:
        # Remove transient per-attempt dataset copies; immutable originals remain verified in the snapshot.
        if data_dir.exists():
            try:
                shutil.rmtree(data_dir)
            except OSError as exc:
                store.event(task_id, "attempt_data_cleanup_failed", {
                    "attempt_id": attempt_id, "error": type(exc).__name__, "errno": exc.errno,
                })
        if report["status"] != "AUTO_VALIDATED":
            restore_publication(directory)
            if report.get("failure_stage") in {"infrastructure", "approved_rules"}:
                report["remaining_attempts"] = max(0, limit - used)
        try:
            atomic_json(directory / "report.json", report)
        except BaseException:
            restore_publication(directory)
            raise
        store.finish_attempt(attempt_id, task_id, report)
        if source_run_id and report["status"] == "AUTO_CHECK_FAILED":
            stale = comparison_paths(project, task_id)
            bundle = bundle_path(project, language)
            index = bundle.with_suffix(".manifest.json")
            if index.is_file() and not index.is_symlink():
                try:
                    affected = any(e["tfl_id"] == task_id and e["attempt_id"] == source_run_id
                                   for e in read_json(index)["entries"])
                except (OSError, ValueError, KeyError, TypeError, HarnessError):
                    affected = False  # A malformed index cannot establish ownership of this selection.
                if affected:
                    stale.update(p for p in (bundle, index) if p.is_file())
            if finalization_path(project).is_file():
                stale.add(finalization_path(project))
            if stale:
                begin_file_change(project, sorted(stale))
                try:
                    for path in stale:
                        path.unlink()
                    (project.state / "file-change.json").unlink()
                except BaseException:
                    recover_file_change(project, store)
                    raise
    return report


def revalidate(project, store, task_id, language, host_context):
    require_language(language)
    task = active_task(project, store, task_id)
    report = accepted(attempts_for(store.attempts(task_id), task, language))
    if not report:
        raise HarnessError("REVALIDATE_BLOCKED", "当前规格没有该语言的已验收版本。")
    directory = Path(report["attempt_directory"])
    program = directory / ("program.sas" if language == "sas" else "program.R")
    code = program.read_text(encoding="utf-8") if program.is_file() and not program.is_symlink() else None
    if code is None or digest(code) != report["code_hash"]:
        raise HarnessError("ARTIFACT_CHANGED", "已验收版本的程序有变化，请恢复原件。")
    config = {}
    if report.get("report_config_sha256"):
        path = directory / "report-config.json"
        if not unchanged({"path": str(path), "sha256": report["report_config_sha256"]}):
            raise HarnessError("ARTIFACT_CHANGED", "已验收版本的报告配置有变化，请恢复原件。")
        config = read_json(path)
        # Orientation is a publication rule. Retain the approved statistical
        # annotation and the original attempt while updating report layouts.
        if isinstance(config.get("report_spec"), dict):
            config["report_spec"]["orientation"] = PDF_ORIENTATION
        for item in config.get("additional_reports") or []:
            if item.get("report_spec") is not None:
                item["report_spec"]["orientation"] = PDF_ORIENTATION
    return submit(project, store, task_id, task["spec_hash"], code=code, language=language,
                  host_context=host_context, source_run_id=report["attempt_id"],
                  source_model=report.get("author_model", (report.get("host_context") or {}).get("model")), **config)


def select_tasks(tasks, ids):
    if ids is None:
        return tasks
    if (not isinstance(ids, list) or not ids or any(not isinstance(x, str) for x in ids)
            or len(set(ids)) != len(ids) or set(ids) - {t["id"] for t in tasks}):
        raise HarnessError("INVALID_BUNDLE_TASKS", "清单为空或有重复、未知 TFL ID。")
    return [t for t in tasks if t["id"] in ids]


def merge(project, store, task_ids=None, *, language="r", require_match=False):
    from .finalization import validation_coverage
    import re
    from pypdf import PdfReader
    from .reused.bundle_pdf import build_bundle_pdf
    from .reused.pdf_checks import non_landscape_pages, repeated_table_headings, text_outside_page
    from .sas_workflow import load_acceptance

    require_language(language)
    manifest = current_manifest(project)
    all_tasks = [store.task(item["id"]) for item in manifest["tasks"]]
    if any(t["state"] == "REMOVED" or t["snapshot"] != manifest["snapshot"] for t in all_tasks):
        raise HarnessError("STALE_TASK", "任务状态与当前清单不符，请重新预处理后再合并。")
    selected = select_tasks(all_tasks, task_ids)
    if not selected:
        raise HarnessError("NO_TASKS", "没有可合并的任务。")
    excluded = []
    for t in all_tasks:
        if t not in selected:
            state = language_status(project, store, store.attempts(t["id"]), t)[language]
            reason = "ATTEMPT_BUDGET_EXHAUSTED" if not state["remaining_attempts"] and not state["validated_attempt"] else "NOT_SELECTED"
            excluded.append({"tfl_id": t["id"], "reason": reason, "latest_status": state["latest_status"]})
    coverage = {"expected": len(all_tasks), "included": len(selected), "complete": not excluded}
    from .comparison import compare_tasks
    comparison = compare_tasks(project, store, selected, limit=2)
    if require_match and any(x["status"] != "matched" or x.get("revalidation_required") for x in comparison["tables"]):
        raise HarnessError("BUNDLE_COMPARISON_FAILED", "所选表双语言验收未完成或有差异。", comparison=comparison)
    entries = []
    bundle_entries = []
    unvalidated: list[str] = []
    validated_ids: list[str] = []
    accepted_reports: dict[str, tuple[list[dict], dict]] = {}
    for task in selected:
        reports = attempts_for(store.attempts(task["id"]), task, language)
        report = accepted(reports)
        if not report:
            unvalidated.append(task["id"])
        else:
            validated_ids.append(task["id"])
            accepted_reports[task["id"]] = (reports, report)
    if unvalidated:
        hint = f"若只需合并已通过的表，可显式传入 tfl_ids={validated_ids}。" if validated_ids else ""
        summary = "、".join(unvalidated[:10]) + (" 等" if len(unvalidated) > 10 else "")
        raise HarnessError(
            "BUNDLE_BLOCKED",
            f"{summary} 的 {language.upper()} 尚未自动验收通过，不能合并。{hint}",
            blocked_tfl_ids=unvalidated,
            validated_tfl_ids=validated_ids,
        )
    for task in selected:
        reports, report = accepted_reports[task["id"]]
        load_legacy_flag_profiles(project, task)
        check_approved_flags(task)
        _, expected_qc = load_acceptance(project, task["id"], language=language)
        if expected_qc != report.get("acceptance_sha256"):
            raise HarnessError("BUNDLE_QC_CHANGED", f"{task['id']} 的独立数值清单已更新，请先复验再合并。")
        for artifact in report["artifacts"].values():
            if not unchanged(artifact):
                raise HarnessError("ARTIFACT_CHANGED", f"已验收产物被修改：{artifact['path']}；请复验后再合并。")
        if report.get("report_order", ["primary"]) != ["primary"]:
            raise HarnessError("BUNDLE_LEGACY_VARIANTS", f"{task['id']} 有旧版分节文件，须重新运行并整合为单对 PDF/XPT 后再合并。")
        if report.get("validator_version") != VALIDATOR_VERSION:
            raise HarnessError("REVALIDATION_REQUIRED", f"{task['id']} 验收规则已升级，请用 tfl_revalidate 复验 {language}。")
        if failed_revalidation(reports, report):
            raise HarnessError("REVALIDATION_REQUIRED", f"{task['id']} 最近复验失败，请修正后重新验收。")
        artifact = report["artifacts"]["pdf"]
        pdf = Path(artifact["path"])
        source_pages = PdfReader(pdf).pages
        mismatch = non_landscape_pages(source_pages)
        if not source_pages or mismatch:
            raise HarnessError("BUNDLE_ORIENTATION", f"{task['id']} 含非横版页面，请重新生成或复验后再合并。",
                               pages=mismatch[:20])
        if outside := text_outside_page(source_pages):
            pages = [item["page"] for item in outside[:20]]
            raise HarnessError("BUNDLE_PDF_TEXT_OUTSIDE_PAGE",
                               f"{task['id']} 的 {language.upper()} PDF 第 {pages} 页有文字落在可见页框外，请修正后再合并。",
                               pages=pages)
        if language == "r" and (repeated := repeated_table_headings(
                (page.extract_text(extraction_mode="layout") or "" for page in source_pages),
                task["payload"]["shell"].get("table_number"))):
            pages = [item["page"] for item in repeated[:20]]
            raise HarnessError("BUNDLE_REPEATED_TABLE_HEADING",
                               f"{task['id']} 的 R PDF 页码 {pages} 内有重复题头，请修正分页后再合并。",
                               pages=pages)
        shell_info = task["payload"]["shell"]
        title_text = ((task.get("spec") or {}).get("display") or {}).get("title") or shell_info["title"]["text"]
        table_number = str(shell_info.get("table_number") or shell_info.get("title", {}).get("number") or task["id"]).strip()
        population = str(shell_info.get("analysis_population") or shell_info.get("title", {}).get("population") or "").strip()
        label = f"{task['id']} {shell_info['title']['text']}"
        placeholders = set()
        for page in source_pages:
            text = page.extract_text() or ""
            if re.search(r"\bxxxx[-/]xx[-/]xx\b", text, re.I):
                placeholders.add("cutoff_date")
            if re.search(r"(?:MedDRA|WHO\s*(?:DD|Drug)).{0,24}\bx+(?:\.x+)+", text, re.I):
                placeholders.add("dictionary_version")
        bundle_entries.append({
            "pdf_path": pdf,
            "tfl_id": task["id"],
            "table_number": table_number,
            "title": title_text,
            "population": population,
            "status": "AUTO_VALIDATED",
            "status_tone": "ok",
            "bookmark_label": label,
            "pages": len(source_pages),
        })
        entries.append({"tfl_id": task["id"], "attempt_id": report["attempt_id"], "report_id": "primary",
                        "checks": validation_coverage(report),
                        "execution_warnings": report.get("run", {}).get("warnings", []),
                        "unresolved_placeholders": sorted(placeholders),
                        "statistical_warnings": [i["message"] for stage in ("static", "output_check")
                                                 for i in report.get(stage, {}).get("issues", [])
                                                 if i.get("severity") == "warning" and
                                                 (i.get("check") or i.get("category")) in
                                                 {"statistical_review", "sas_format", "character_filter"}] +
                            [w["message"] for section in report["output_check"].get("reports", {}).values()
                             for w in section.get("pdf_warnings", [])],
                        "latest_attempt": reports[-1]["attempt_id"], "latest_status": reports[-1]["status"],
                        "approved_rule_checks": report["output_check"].get("approved_rule_checks", {"status": "not_configured"}),
                        "pdf_sha256": artifact["sha256"], "pages": len(source_pages),
                        "acceptance_sha256": report.get("acceptance_sha256"),
                        "acceptance_coverage": {k: report["output_check"].get("statistical_acceptance", {}).get(k, 0)
                                                for k in ("cells", "headers")},
                        "statistical_acceptance": report.get("output_check", {}).get("statistical_acceptance", {}).get("status", "not_configured")})
    target = bundle_path(project, language)
    fd, name = tempfile.mkstemp(prefix=".tfl-bundle-", suffix=".pdf", dir=target.parent)
    os.close(fd)
    tmp = Path(name)
    try:
        total_table_pages = sum(e["pages"] for e in entries)
        toc_title = (
            f"Table of Contents — PARTIAL DRAFT ({len(selected)} / {len(all_tasks)} tables)"
            if excluded else "Table of Contents"
        )
        toc_subtitle = f"Language: {language.upper()}   |   Tables Included: {len(selected)} / {len(all_tasks)}   |   Table Pages: {total_table_pages}"
        toc_info = build_bundle_pdf(
            tmp,
            study_id=project.config.get("study_id") or project.root.name,
            title=toc_title,
            subtitle=toc_subtitle,
            entries=bundle_entries,
            excluded=excluded,
            metadata={"/Title": f"TFL Draft Bundle ({language.upper()})", "/Subject": "Independent QC and release review pending"},
        )
        cover_pages = toc_info["toc_pages"]
        for entry, start_page in zip(entries, toc_info["entry_start_pages"]):
            entry["start_page"] = start_page
        if len(PdfReader(tmp).pages) != cover_pages + total_table_pages:
            raise HarnessError("MERGE_VALIDATION_FAILED", "合并后页数不匹配。")
        manifest = target.with_suffix(".manifest.json")
        bundle = {"status": "DRAFT_BUNDLE", "language": language, "path": str(target), "sha256": file_hash(tmp),
                  "entries": entries, "coverage": coverage, "excluded": excluded,
                  "cover_pages": cover_pages, "toc_pages": cover_pages,
                  "comparison": comparison, "validator_version": VALIDATOR_VERSION, "note": "正式发布前仍需审阅。"}
        bundle["review_pending"] = {
            "execution_warnings": [e["tfl_id"] for e in entries if e["execution_warnings"]],
            "statistical_warnings": [e["tfl_id"] for e in entries if e["statistical_warnings"]],
            "placeholders": [e["tfl_id"] for e in entries if e["unresolved_placeholders"]],
            "independent_qc": [e["tfl_id"] for e in entries if e["statistical_acceptance"] != "passed"],
            "rule_checks": [e["tfl_id"] for e in entries if e["approved_rule_checks"]["status"] != "passed"],
        }
        summary = finalization_path(project)
        begin_file_change(project, [target, manifest, summary])
        try:
            summary.unlink(missing_ok=True)
            tmp.replace(target)
            atomic_json(manifest, bundle)
            (project.state / "file-change.json").unlink()
        except BaseException:
            recover_file_change(project, store)
            raise
    finally:
        tmp.unlink(missing_ok=True)
    return bundle


def _load_r_reference(project, payload):
    import yaml
    from .reused.sas_reports import extract_required_continuation_sections
    from .reused.sas_templates import select_table_template

    r_root = HARNESS_ROOT / "references/r"
    catalog = yaml.safe_load((r_root / "catalog.yaml").read_text(encoding="utf-8"))
    common_path = r_root / catalog["common"][0]
    common_text = common_path.read_text(encoding="utf-8")
    family = payload.get("family")
    tfl_id = payload.get("tfl_id")

    if family == "common":
        return {"language": "r", "family": "common", "path": str(common_path), "content": common_text,
                "templates": {k: v["file"] for k, v in catalog["templates"].items()},
                "r_io_helper": str(HARNESS_ROOT / "R/tfl_io.R")}

    template_key = None
    category = family
    if tfl_id and not family:
        store = Store(project.state)
        try:
            task = active_task(project, store, tfl_id, fast_hash=True)["payload"]
        finally:
            store.close()
        context = {**task, "tracker": task["tracker"]["original"], "datasets": [
            {"path": schema["file"]} for schema in task["schemas"].values()
        ]}
        category, template_key = select_table_template(context, catalog)
        shell = task["shell"]
        if (category == "safety" and "aesi" in shell.get("raw_title", "").casefold()
                and extract_required_continuation_sections(shell.get("programming_note"))):
            template_key = catalog["routing"]["safety"]["aesi_multisection"]
    else:
        effective = family or "demography"
        if effective == "demography":
            template_key = catalog["routing"]["demography"]
        elif effective == "efficacy":
            template_key = catalog["routing"]["efficacy"]
        elif effective == "safety":
            template_key = catalog["routing"]["safety"]["ae_summary"]
        else:
            raise HarnessError("REFERENCE_NOT_FOUND", "R 参考支持 common、demography、safety、efficacy。")

    if template_key and template_key in catalog["templates"]:
        rel = catalog["templates"][template_key]["file"]
        path = r_root / rel
        code = path.read_text(encoding="utf-8")
        content = code if family else (common_text + f"\n\n### {rel}\n```r\n{code}\n```")
        return {"language": "r", "family": category or family or "demography", "template": template_key,
                "path": str(path), "content": content, "r_io_helper": str(HARNESS_ROOT / "R/tfl_io.R")}
    return {"language": "r", "family": category or "common", "path": str(common_path), "content": common_text,
            "templates": {k: v["file"] for k, v in catalog["templates"].items()},
            "r_io_helper": str(HARNESS_ROOT / "R/tfl_io.R")}


def reference(project, payload):
    language = payload.get("language", "r")
    require_language(language)
    if language == "sas":
        from .reused.sas_templates import list_table_templates, load_compatibility_reference, load_table_reference
        compatibility, metadata = load_compatibility_reference()
        if not payload.get("tfl_id"):
            return {"language": "sas", "content": compatibility, "file": metadata, "templates": list_table_templates()}
        store = Store(project.state)
        try:
            task = active_task(project, store, payload["tfl_id"], fast_hash=True)["payload"]
        finally:
            store.close()
        context = {**task, "tracker": task["tracker"]["original"], "datasets": [
            {"path": schema["file"]} for schema in task["schemas"].values()
        ]}
        content, files = load_table_reference(context)
        return {"language": "sas", "content": compatibility + "\n\n" + content,
                "reference": {**files, "files": [metadata, *files["files"]]}}
    return _load_r_reference(project, payload)


def _needs_exclusive_recovery(project: Project) -> bool:
    if (project.state / "file-change.json").exists():
        return True
    if not (project.state / "state.sqlite").exists():
        return False
    store = Store(project.state)
    try:
        return store.has_pending_recovery()
    finally:
        store.close()


def _handle_read_operation(project: Project, store: Store, operation: str, payload: dict) -> dict:
    if operation == "tasks":
        current_manifest(project, fast_hash=True)
        tasks = list_tasks(project, store, check_files=True)
        return {"tasks": tasks, **summarize_progress(tasks, payload.get("target_languages"))}
    if operation == "compare":
        from .comparison import compare_tasks
        tasks = [store.task(t["id"]) for t in current_manifest(project)["tasks"]]
        return compare_tasks(project, store, select_tasks(tasks, payload.get("tfl_ids")))
    if operation == "get-task":
        detail = payload.get("detail", "summary" if payload.get("compact") else "full")
        if detail not in VALID_DETAILS:
            raise HarnessError("DETAIL_INVALID", f"get-task 的 detail 必须为 {' / '.join(VALID_DETAILS)}。")
        package, task_record = _build_task_package(project, store, payload["tfl_id"], payload.get("target_languages"),
                                                   payload.get("host_context"))
        return project_task_package(
            package,
            detail,
            project=project,
            task_record=task_record,
            variables=payload.get("variables"),
            language=payload.get("language"),
            summarize_fn=summarize_task_package,
        )
    if operation == "attempts":
        task_id = safe_id(payload["tfl_id"])
        if "attempt_id" in payload:
            row = store.db.execute("SELECT report FROM attempt WHERE task_id=? AND id=?",
                                   (task_id, payload["attempt_id"])).fetchone()
            if not row:
                raise HarnessError("ATTEMPT_NOT_FOUND", "找不到此尝试。")
            report = json.loads(row["report"]) if row["report"] else {}
            if "report_id" in payload:
                reports = report.get("output_check", {}).get("reports", {})
                if payload["report_id"] not in reports:
                    raise HarnessError("REPORT_NOT_FOUND", "找不到此报告。")
                return {"report": reports[payload["report_id"]]}
            return {"report": feedback_summary(report)}
        if "limit" in payload or "offset" in payload:
            limit, offset = payload.get("limit", 10), payload.get("offset", 0)
            if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 100 or offset < 0:
                raise HarnessError("PAGE_INVALID", "limit 须为 1–100，offset 须为非负整数。")
            rows = store.db.execute("""SELECT id,state,started_at,finished_at,
                COALESCE(json_extract(report,'$.language'),'r') AS language,
                json_extract(report,'$.failure_stage') AS failure_stage
                FROM attempt WHERE task_id=? ORDER BY started_at DESC,rowid DESC LIMIT ? OFFSET ?""",
                (task_id, limit + 1, offset)).fetchall()
            return {"attempts": [dict(row) for row in rows[:limit]],
                    "next_offset": offset + limit if len(rows) > limit else None}
        return {"attempts": store.attempts(task_id)}
    if operation == "approved-archives":
        manifest = current_manifest(project, check_inputs=False)
        snapshot = manifest["snapshot"]
        tfl_id = payload.get("tfl_id")
        tasks = [
            t for t in store.tasks()
            if t["snapshot"] == snapshot and t["state"] != "REMOVED" and t.get("approved_at")
            and (tfl_id is None or t["id"] == safe_id(tfl_id))
        ]
        archives = [
            {
                "tfl_id": t["id"],
                "state": t["state"],
                "approved_at": t["approved_at"],
                "spec_hash": t["spec_hash"],
                "shell_annotation_archive": current_archive(project, t, store),
            }
            for t in tasks
        ]
        return {
            "state": "APPROVED_ARCHIVES" if archives else "NO_APPROVED_SHELL_ANNOTATIONS",
            "archives": archives,
            "message": f"共找到 {len(archives)} 份已批准标注离线存档。" if archives else "当前快照下暂无已批准的标注存档。",
        }
    if operation == "ars":
        from .ars_view import build_study_ars_bundle
        manifest = current_manifest(project, check_inputs=False)
        snapshot = manifest["snapshot"]
        annotated = [
            t for t in store.tasks()
            if t.get("spec") and t["snapshot"] == snapshot and t["state"] != "REMOVED"
        ]
        study_id = project.config.get("study_id") or project.root.name
        bundle = build_study_ars_bundle(study_id, annotated)
        tfl_id = payload.get("tfl_id")
        if tfl_id:
            if tfl_id not in bundle["per_table_ars"]:
                raise HarnessError("ARS_TASK_NOT_FOUND", f"当前快照中未找到已标注的表 {tfl_id}。")
            return {
                "study_id": study_id,
                "tfl_id": tfl_id,
                "ars_version": bundle["study_summary"]["ars_version"],
                "reporting_event": bundle["per_table_ars"][tfl_id],
            }
        return {
            "study_id": study_id,
            "ars_version": bundle["study_summary"]["ars_version"],
            "study_summary": bundle["study_summary"],
            "reporting_event": bundle["reporting_event"],
        }
    raise HarnessError("UNKNOWN_OPERATION", f"未知操作 {operation}。")


def _validate_review_form(project, store, payload, manifest):
    task = _manifest_task(project, store, payload["tfl_id"], manifest)
    if task["spec_hash"] != payload["spec_hash"]:
        raise HarnessError("SPEC_CHANGED", "规格已更新。请打开新版审阅页。")
    if task["state"] != "SPEC_READY":
        raise HarnessError("SPEC_REVIEW_CLOSED", "这版规格已处理，请刷新页面查看状态。")
    decision = payload["decision"]
    if decision not in ("approve", "request_changes"):
        raise HarnessError("INVALID_DECISION", "请在页面选择确认或退回修改。")
    comment = payload.get("comment", "")
    if not isinstance(comment, str) or len(comment) > 4000:
        raise HarnessError("COMMENT_INVALID", "审阅意见必须为文本，最多 4000 字。")
    comment = comment.strip()
    if decision == "request_changes" and not comment:
        raise HarnessError("COMMENT_REQUIRED", "请填写修改意见，最多 4000 字。")
    revision = review_revision(task, payload.get("edits", {}))
    if revision is not None:
        if decision == "approve":
            from .rule_checks import check_review_dependencies
            check_review_dependencies(task["spec"], revision["spec"])
        validate_spec(revision["spec"], task["payload"], prior_spec=store.last_approved_spec(task, project.state),
                      returning_draft=decision == "request_changes")
    return prepare_review(project, store, task, decision, comment, revision)


def dispatch(root: str, operation: str, payload: dict) -> dict:
    if operation == "init":
        return initialize(
            root, payload.get("paths"), payload.get("study_id"),
            tracker_sheet=payload.get("tracker_sheet", ...),
            execution=payload.get("execution"),
        )
    startup = operation == "status" and payload.get("startup") is True
    project = Project(root, require_config=not startup)
    if startup and not project.config_path.is_file():
        return {**project.summary(), "tasks": []}
    if operation == "status" and not (project.state / "file-change.json").exists():
        return status(project, startup=startup, targets=payload.get("target_languages"))
    if operation == "check-draft-directory":
        return {"project_root": str(project.root)}
    if operation == "doctor":
        return doctor(project)
    if operation == "import":
        raise HarnessError("INPUT_READ_ONLY", "四类原件由研究方放置或更新。可用 paths 指向已有输入目录。")
    if operation == "reference":
        return reference(project, payload)
    # Read-only operations use a shared lock unless crash recovery is pending, preventing
    # concurrent drafting subagents from colliding with PROJECT_BUSY.
    if operation in {"tasks", "get-task", "attempts", "ars", "approved-archives", "compare"} and not _needs_exclusive_recovery(project):
        with ProjectLock(project.state, shared=True, wait_seconds=2.0):
            store = Store(project.state)
            try:
                return _handle_read_operation(project, store, operation, payload)
            finally:
                store.close()
    with ProjectLock(project.state):
        project = Project(project.root, require_config=not startup)
        store = Store(project.state)
        try:
            recover_file_change(project, store)
            store.recover()
            if operation == "status":
                return status(project, startup=startup, targets=payload.get("target_languages"))
            if operation in {"tasks", "get-task", "attempts", "ars", "approved-archives", "compare"}:
                return _handle_read_operation(project, store, operation, payload)
            if operation == "preprocess":
                revision = {"require_revision": payload.get("require_revision", False),
                            "accepted_input_revision": payload.get("accepted_input_revision")}
                result = preprocess(project, **revision, on_invalidate=lambda task_id: supersede_outputs(project, task_id))
                result["shell_annotation_archives"] = backfill_approval_archives(project, store, result["snapshot"])
                return result
            if operation == "update-rows":
                return update_rows(project, store, payload["tfl_id"],
                                   row_draft_token=payload.get("row_draft_token"), rows=payload.get("rows"))
            if operation == "save-spec":
                return save_spec(project, store, payload["tfl_id"], payload["spec"],
                                 row_draft_token=payload.get("row_draft_token"),
                                 validate_review=bool(payload.get("validate_review", False)))
            if operation == "approve-spec":
                task = active_task(project, store, payload["tfl_id"])
                archive = approve_with_archive(project, store, task, payload["spec_hash"], payload.get("actor", "local-user-cli"))
                return {"tfl_id": task["id"], "spec_hash": task["spec_hash"], "state": store.task(task["id"])["state"],
                        "shell_annotation_archive": archive}
            if operation == "review-spec":
                items = payload.get("reviews", [payload])
                if not items or len({item["tfl_id"] for item in items}) != len(items):
                    raise HarnessError("REVIEW_FORM_INVALID", "请选择待审表，每表只能提交一次。")
                manifest = current_manifest(project)
                reviews = []
                for item in items:
                    try:
                        reviews.append(_validate_review_form(project, store, item, manifest))
                    except HarnessError as error:
                        error.details["tfl_id"] = item["tfl_id"]
                        raise
                results = publish_reviews(project, store, reviews, "localhost-review")
                return {"reviews": results} if "reviews" in payload else results[0]
            if operation == "submit":
                report = submit(project, store, payload["tfl_id"], payload["spec_hash"], payload.get("code"), payload.get("program_path"), payload.get("host_context"), language=payload.get("language", "r"),
                              report_spec=payload.get("report_spec"), additional_reports=payload.get("additional_reports", ...),
                              preflight_only=payload.get("preflight_only", False))
                return feedback_summary(report) if payload.get("compact") else report
            if operation == "finalize":
                from .finalization import finalize
                return finalize(project, store, payload)
            if operation == "merge":
                return merge(project, store, payload.get("tfl_ids"), language=payload.get("language", "r"), require_match=payload.get("require_match", False))
            if operation == "compare-pdf":
                from .comparison import compare_pdf_deliverables
                tasks = [store.task(t["id"]) for t in current_manifest(project)["tasks"]]
                return compare_pdf_deliverables(project, store, select_tasks(tasks, payload.get("tfl_ids")))
            if operation == "revalidate":
                report = revalidate(project, store, payload["tfl_id"], payload.get("language", "r"), payload.get("host_context"))
                return feedback_summary(report) if payload.get("compact") else report
            raise HarnessError("UNKNOWN_OPERATION", f"未知操作 {operation}。")
        finally:
            store.close()
