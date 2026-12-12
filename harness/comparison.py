"""Compare verified display tables and publish one recoverable batch of visual reports."""
from collections import Counter
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import pyreadstat

from .common import HarnessError, atomic_json, file_hash, read_json, safe_id
from .publication import begin_file_change, comparison_paths, recover_file_change, unchanged
from .reused.comparison_plan import table_plan
from .reused.sas_reports import ReportSpec, _report_headers, report_set
from .specs import shell_for_display


def _detailed_sections(task, report, expectations):
    """Extract section specs, rendered headers, and rows for visual R vs SAS PDF rendering."""
    artifact = report["artifacts"]["xpt"]
    if not unchanged(artifact):
        raise HarnessError("ARTIFACT_CHANGED", f"{task['id']} 展示 XPT 已改变，无法生成对比 PDF。")
    data, _ = pyreadstat.read_xport(artifact["path"], output_format="dict", disable_datetime_conversion=True)
    shell = task["payload"]["shell"]
    display = (task.get("spec") or {}).get("display") or {}
    width = int(shell["table"].get("column_count") or len(data))
    names = list(data)[-width:]
    config = {}
    if report.get("report_config_sha256"):
        path = Path(report["attempt_directory"]) / "report-config.json"
        if not unchanged({"path": str(path), "sha256": report["report_config_sha256"]}):
            raise HarnessError("ARTIFACT_CHANGED", "报告配置已改变，无法确定对账列。")
        config = read_json(path)
    specs = {"primary": None}
    if config.get("report_spec"):
        specs = {name: spec for name, _, spec in report_set(
            config["report_spec"], config.get("additional_reports"), task["payload"]["tracker"]["original"],
            expectations, shell=shell, display=display)}
    labels = [str(x).strip() for x in data.get("RPTID", [])]
    if len(specs) > 1 and set(labels) != set(specs):
        raise HarnessError("COMPARE_SECTION_MISMATCH", "合并 XPT 的 RPTID 与报告分节不符。")

    fallback_title = display.get("title") or shell.get("title", {}).get("text") or task["id"]
    fallback_notes = [n for n in (display.get("footnotes") or []) if isinstance(n, str) and n.strip()]
    result = []
    for section, spec in specs.items():
        part = data if len(specs) == 1 else {
            col: [v for v, key in zip(values, labels) if key == section] for col, values in data.items()
        }
        if spec:
            if len(specs) > 1:
                for column in spec.columns:
                    column.name = column.name.upper()
                    if column.header_n:
                        column.header_n.column = column.header_n.column.upper()
                        if column.header_n.where_column:
                            column.header_n.where_column = column.header_n.where_column.upper()
            col_names = [col.name for col in spec.columns]
            headers = _report_headers(part, spec)
        else:
            col_names = names
            headers = list(report["output_check"].get("column_headers") or [
                (shell["table"].get("columns") or [{}])[i].get("header", col_names[i])
                if i < len(shell["table"].get("columns") or []) else col_names[i]
                for i in range(len(col_names))
            ])
            spec = ReportSpec.model_validate({
                "title": fallback_title,
                "columns": [{"name": c[:8], "label": h} for c, h in zip(col_names, headers)],
                "footnotes": fallback_notes,
            })
        rows = list(zip(*(part[col] for col in col_names)))
        result.append({"section": section, "spec": spec, "headers": headers, "rows": rows})
    return result


def compare_sections(left, right, stubs, limit=12):
    """Adapter for callers with only denominator vectors and display rows."""
    def sections(source):
        return [{"section": key, "headers": ["" if n is None else f"N={n}" for n in ns], "rows": rows}
                for key, ns, rows in source]
    return table_plan(sections(left), sections(right), {}, stubs, limit)[0]


def _compare_task(project, store, task, limit):
    from .service import LANGUAGES, attempts_for, validation_state

    tid = safe_id(task["id"])
    attempts = store.attempts(tid)
    history = {lang: attempts_for(attempts, task, lang) for lang in LANGUAGES}
    selected = {lang: validation_state(project, tid, lang, items) for lang, items in history.items()}
    reports = {lang: rep for lang, (rep, _, _) in selected.items()}
    missing = [lang for lang, rep in reports.items() if not rep]
    item = {"tfl_id": tid, "attempts": {k: v["attempt_id"] for k, v in reports.items() if v},
            "latest": {k: {"attempt_id": v[-1]["attempt_id"], "status": v[-1]["status"]}
                       for k, v in history.items() if v}}
    stale = {lang: reason for lang, (_, _, reason) in selected.items() if reason}
    if stale:
        item.update(status="revalidation_required", revalidation_required=True, reasons=stale)
        return item, [], None
    if missing:
        item.update(status="incomplete", missing=missing)
        return item, [], None
    try:
        shell = shell_for_display(task["payload"]["shell"], task["spec"]["display"])
        sections = {}
        for lang, (rep, expectations, _) in selected.items():
            if not all(unchanged(a) for a in rep["artifacts"].values()):
                raise HarnessError("ARTIFACT_CHANGED", "已验收文件缺失或已更改。")
            sections[lang] = _detailed_sections(task, rep, expectations)
        result, plans = table_plan(sections["r"], sections["sas"], shell,
                                   int(shell["table"].get("row_label_columns") or 1), limit)
        return {**item, **result}, plans, shell
    except (HarnessError, ValueError, KeyError, OSError, pyreadstat.ReadstatError) as exc:
        item.update(status="unavailable", code=getattr(exc, "code", "COMPARE_INPUT_INVALID"))
        return item, [], None


def compare_tasks(project, store, tasks, *, limit=12):
    results = [_compare_task(project, store, task, limit)[0] for task in tasks]
    return {"summary": dict(Counter(item["status"] for item in results)), "tables": results,
            "note": "按分节、标题、方法、参数、展示表头与对齐行核对。两种语言一致仍需独立统计复核。"}


def _verify_bundle(path, info, entries):
    from pypdf import PdfReader

    reader = PdfReader(path)
    starts = []
    page = info["toc_pages"] + 1
    for entry in entries:
        starts.append(page)
        page += entry["pages"]
    bookmarks = [reader.get_destination_page_number(dest)+1 for dest in reader.outline
                 if hasattr(dest, "title")]
    links = []
    for toc in reader.pages[:info["toc_pages"]]:
        for annotation in toc.get("/Annots", []):
            dest = annotation.get_object().get("/Dest")
            if dest:
                links.append(reader.get_page_number(dest[0].get_object())+1)
    if (starts != info["entry_start_pages"] or bookmarks != [1, *starts] or sorted(links) != starts
            or len(reader.pages) != page-1 or info["total_pages"] != page-1):
        raise HarnessError("COMPARE_BUNDLE_INVALID", "对比稿的页数、目录链接或书签与清单不一致。")


def _publish_batch(project, store, staged, result):
    manifest = Path(result["summary_json"])
    atomic_json(staged / manifest.name, result)
    hashes = {Path(t["compare_pdf"]): t["sha256"] for t in result["tables"] if t.get("compare_pdf")}
    if result["bundle_pdf"]:
        hashes[Path(result["bundle_pdf"])] = result["bundle_sha256"]
    targets = set(hashes) | {manifest}
    obsolete = comparison_paths(project) - targets
    begin_file_change(project, sorted(targets | obsolete))
    try:
        for path in obsolete:
            path.unlink()
        for path, digest in hashes.items():
            (staged / path.name).replace(path)
            if file_hash(path) != digest:
                raise HarnessError("COMPARE_PUBLISH_FAILED", f"对比文件写入校验失败 {path.name}")
        (staged / manifest.name).replace(manifest)
        (project.state / "file-change.json").unlink()
    except BaseException:
        recover_file_change(project, store)
        raise


def compare_pdf_deliverables(project, store, tasks, *, limit=12):
    """Stage the entire batch before replacing any current deliverable under the project lock."""
    from .reused.bundle_pdf import build_bundle_pdf
    from .reused.compare_pdf import render_table_compare_pdf

    out_dir = project.paths["pdf_compare"]
    if out_dir.is_symlink():
        raise HarnessError("UNSAFE_PATH", f"对比输出目录不能是符号链接：{out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)
    study_id = project.config.get("study_id") or project.root.name
    tables, entries, skipped = [], [], []
    with TemporaryDirectory(dir=out_dir, prefix=".batch-") as folder:
        staged = Path(folder)
        for task in tasks:
            item, sections, shell = _compare_task(project, store, task, limit)
            tid = item["tfl_id"]
            tables.append(item)
            if not sections:
                reason = item.get("code", item["status"].upper())
                if item.get("missing"):
                    reason = "MISSING_" + "_".join(item["missing"]).upper()
                if item.get("reasons"):
                    reason += " " + ", ".join(f"{k}: {v}" for k, v in item["reasons"].items())
                latest = ", ".join(f"{k}: {v['status']}" for k, v in item["latest"].items())
                skipped.append({"tfl_id": tid, "reason": reason, "latest_status": latest})
                continue
            pdf = staged / f"{tid}_compare.pdf"
            info = render_table_compare_pdf(sections=sections, shell=shell, study_id=study_id, output_pdf=pdf)
            if info["counts"] != item["counts"] or info["status"] != item["status"] or not info["pages"]:
                raise HarnessError("COMPARE_RENDER_INVALID", "对比稿与对账结果不一致。")
            item.update(compare_pdf=str(out_dir / pdf.name), sha256=file_hash(pdf), pages=info["pages"])
            title = task["spec"]["display"]["title"]
            tone, badge = "ok", "MATCHED"
            if item.get("last_digit_only"):
                tone, badge = "warn", f"LAST_DIGIT ({item['counts']['last_digit']})"
            elif item["status"] == "different":
                tone, badge = "diff", f"DIFF ({sum(item['counts'].values())})"
            entries.append({"pdf_path": pdf, "tfl_id": tid, "title": title,
                            "table_number": shell.get("table_number") or shell.get("title", {}).get("number") or tid,
                            "population": shell.get("analysis_population") or shell.get("title", {}).get("population") or "",
                            "status": badge, "status_tone": tone, "pages": info["pages"],
                            "bookmark_label": f"{tid} {title} [{badge}]"})
        counts = Counter(t["status"] for t in tables)
        bundle = staged / "tfl_compare_bundle.pdf"
        result = {"status": "COMPARE_PDF_GENERATED" if entries else "NO_SHARED_TABLES",
                  "study_id": study_id, "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                  "output_dir": str(out_dir), "summary_json": str(out_dir / "comparison_summary.json"),
                  "bundle_pdf": None, "bundle_sha256": None, "toc_pages": 0, "total_pages": 0,
                  "shared_count": len(entries), "skipped": skipped, "summary": dict(counts), "tables": tables,
                  "note": "基于展示 XPT、报告配置及 Shell 重排对比，未检查原 PDF 的分页、裁切或版式。"}
        if entries:
            toc = build_bundle_pdf(
                bundle, study_id=study_id, title="R vs SAS Display XPT Comparison — Table of Contents",
                subtitle=f"Compared: {len(entries)} / {len(tasks)}   |   Matched: {counts['matched']}   |   "
                         f"Different: {counts['different']}   |   Yellow: R above SAS",
                entries=entries, excluded=skipped,
                metadata={"/Title": "TFL R vs SAS Display XPT Comparison"},
                footer_note="Re-rendered from display XPT, report configuration and Shell. Original PDF layout is outside scope.")
            _verify_bundle(bundle, toc, entries)
            starts = iter(toc["entry_start_pages"])
            for item in tables:
                if item.get("compare_pdf"):
                    item["start_page"] = next(starts)
            result.update(bundle_pdf=str(out_dir / bundle.name), bundle_sha256=file_hash(bundle),
                          toc_pages=toc["toc_pages"], total_pages=toc["total_pages"])
        _publish_batch(project, store, staged, result)
        return result
