"""Close a requested draft scope under the same study lock as merge and compare."""
from collections import Counter
from pathlib import Path

from .annotation_archive import current_archive
from .common import HarnessError, atomic_json, file_hash, now, read_json
from .comparison import compare_pdf_deliverables, compare_tasks
from .materials import current_manifest
from .publication import finalization_path, unchanged


def validation_coverage(report):
    """Expose evidence, including empty checks. One checked cell is not whole-table QC."""
    output = report.get("output_check", {})
    metrics = list(output.get("reports", {}).values()) or [output]
    counts = {key: sum(item.get(key, 0) for item in metrics)
              for key in ("statistical_relationships_checked", "summary_blocks_checked")}
    paired = [item.get("paired_count_checks") or {} for item in metrics]
    counts.update(paired_checked=sum(x.get("checked", 0) for x in paired),
                  paired_unverified=sum(x.get("unverified", 0) for x in paired))
    evidence = {key: output.get(key, {}).get("status", "not_configured")
                for key in ("statistical_acceptance", "approved_rule_checks")}
    qc = output.get("approved_rule_checks", {})
    independent = output.get("statistical_acceptance", {})
    verified = (independent.get("status") == "passed" and (independent.get("cells") or independent.get("headers"))
                or qc.get("status") == "passed" and
                (qc.get("cells_checked") or qc.get("levels_checked") or qc.get("records_checked")))
    return {"execution": "passed", "artifacts": "passed",
            "relationships": "passed" if any(counts[k] for k in counts if k != "paired_unverified") else "not_checked",
            "source_checks": "passed" if verified else "not_checked", **evidence, **counts}


def finalize(project, store, payload):
    from .service import (LANGUAGES, VALIDATOR_VERSION, attempts_for, language_status, merge,
                          select_tasks, validation_state)

    languages = payload.get("target_languages", list(LANGUAGES))
    if (not isinstance(languages, list) or not languages or any(l not in LANGUAGES for l in languages)
            or len(languages) != len(set(languages))):
        raise HarnessError("LANGUAGE_INVALID", "请指定 r、sas 或两者，不得重复。")
    visual = payload.get("compare_pdf", False)
    if not isinstance(visual, bool) or (visual and len(languages) != 2):
        raise HarnessError("INVALID_REQUEST", "compare_pdf 仅限双语任务，须明确授权。")
    manifest = current_manifest(project)
    tasks = select_tasks([store.task(x["id"]) for x in manifest["tasks"]], payload.get("tfl_ids"))
    if not tasks:
        raise HarnessError("NO_TASKS", "没有可收尾的任务。")
    ready = {l: {} for l in languages}
    pending, risks, bundles = [], [], {}
    for task in tasks:
        tid = task["id"]
        archive = current_archive(project, task, store)
        if archive and archive["integrity"] == "modified":
            risks.append({"tfl_id": tid, "code": "ANNOTATION_ARCHIVE_MODIFIED"})
        attempts = store.attempts(tid)
        states = language_status(project, store, attempts, task)
        for lang in languages:
            history = attempts_for(attempts, task, lang)
            accepted, _, stale = validation_state(project, tid, lang, history)
            state = states[lang]
            remaining = state["remaining_attempts"]
            if not task.get("approved_at"):
                reason, action = "APPROVAL_REQUIRED", "review_annotation"
            elif (stale or not accepted) and history and history[-1].get("failure_stage") in {
                    "approved_rules", "infrastructure"}:
                reason = history[-1]["failure_stage"]
                action = "review_approved_rules" if reason == "approved_rules" else "check_environment"
            elif stale:
                reason, action = stale, "tfl_revalidate"
                if stale == "REVALIDATION_FAILED":
                    action = "tfl_task:repair" if remaining else "stop_and_report"
                elif stale == "ACCEPTANCE_INVALID":
                    action = "review_acceptance"
            elif accepted:
                if (not {"pdf", "xpt", lang} <= accepted["artifacts"].keys()
                        or not all(unchanged(a) for a in accepted["artifacts"].values())):
                    reason, action = "ARTIFACT_CHANGED", "tfl_revalidate"
                else:
                    ready[lang][tid] = accepted["attempt_id"]
                    if accepted["attempt_id"] != state["latest_attempt"]:
                        risks.append({"tfl_id": tid, "language": lang, "code": "USING_PREVIOUS_PASS"})
                    continue
            elif not remaining:
                reason, action = "ATTEMPT_BUDGET_EXHAUSTED", "stop_and_report"
            elif not history:
                reason, action = "NOT_ATTEMPTED", "tfl_submit_" + lang
            else:
                reason, action = history[-1].get("failure_stage") or "UNVALIDATED", "tfl_task:repair"
            pending.append(dict(tfl_id=tid, language=lang, reason=reason, next_action=action,
                                latest_attempt=state["latest_attempt"],
                                remaining_attempts=remaining))
    for lang, versions in ready.items():
        if not versions:
            continue
        bundle = merge(project, store, list(versions), language=lang)
        path = Path(bundle["path"])
        index = path.with_suffix(".manifest.json")
        entries = bundle["entries"]
        if ([(e["tfl_id"], e["attempt_id"]) for e in entries] != list(versions.items())
                or file_hash(path) != bundle["sha256"] or read_json(index) != bundle):
            raise HarnessError("FINALIZATION_MISMATCH", f"{lang} 合并稿与本轮有效版本不一致。")
        bundles[lang] = {"path": str(path), "manifest": str(index), "sha256": bundle["sha256"],
                         "included": len(entries), "versions": versions,
                         "review_pending": bundle["review_pending"],
                         "checks": {e["tfl_id"]: e["checks"] for e in entries}}
    comparison = {"status": "not_applicable"}
    if len(languages) == 2:
        result = (compare_pdf_deliverables if visual else compare_tasks)(project, store, tasks)
        comparison = {key: result[key] for key in ("summary", "summary_json", "bundle_pdf", "bundle_sha256")
                      if key in result}
        comparison["status"] = "matched" if result["summary"].get("matched") == len(tasks) else "review_required"
        comparison["review"] = [{k: item[k] for k in ("tfl_id", "status", "counts", "code", "missing", "reasons", "alignment")
                                 if k in item} for item in result["tables"] if item["status"] != "matched"]
        if visual and result["bundle_pdf"] and file_hash(Path(result["bundle_pdf"])) != result["bundle_sha256"]:
            raise HarnessError("FINALIZATION_MISMATCH", "对比稿哈希校验失败。")
    for lang, bundle in bundles.items():
        for field in ("execution_warnings", "statistical_warnings", "placeholders"):
            for tid in bundle["review_pending"][field]:
                risks.append({"language": lang, "tfl_id": tid, "code": field.upper()})
    status = "INCOMPLETE" if pending else (
        "REVIEW_REQUIRED" if comparison["status"] == "review_required" or risks else "DRAFT_COMPLETE")
    resumable = [p for p in pending if p["next_action"] in
                 {"tfl_submit_r", "tfl_submit_sas", "tfl_task:repair", "tfl_revalidate"}]
    resume = {lang: [p["tfl_id"] for p in resumable if p["language"] == lang] for lang in languages}
    if resumable:
        next_action = "按 pending 的 next_action 继续可执行项，跳过额度耗尽项，完成后按原范围再次收尾。"
    elif pending:
        next_action = "无可自动续做的缺项。报告额度耗尽、待审批或需人工处理项，不自行扩额。"
    elif status == "REVIEW_REQUIRED":
        next_action = "核对 comparison.review 和 risks，修复后按原范围再次收尾。"
    else:
        next_action = "审阅稿已收齐，按 checks 确认独立核验覆盖范围。"
    target = finalization_path(project)
    summary = {"status": status, "next_action": next_action, "resume": resume,
               "resume_count": len(resumable), "generated_at": now(), "validator_version": VALIDATOR_VERSION,
               "snapshot": manifest["snapshot"], "target_languages": languages,
               "tasks": [t["id"] for t in tasks], "bundles": bundles, "comparison": comparison,
               "pending": pending, "pending_by_reason": dict(Counter(x["reason"] for x in pending)),
               "risks": risks, "report": str(target),
               "note": "本次审阅稿快照。通过仅覆盖列明的检查，独立复核范围见各合并清单。"}
    atomic_json(target, summary)
    return summary
