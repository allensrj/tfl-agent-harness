"""Read-only comparison of published, hash-verified display tables in Shell column order."""
from collections import Counter
from decimal import Decimal
from pathlib import Path
import re

import pyreadstat

from .common import HarnessError, read_json
from .publication import unchanged
from .reused.sas_reports import ReportSpec, _normalize_row_label, _report_headers


def _sections(task, report):
    artifact = report["artifacts"]["xpt"]
    if not unchanged(artifact):
        raise HarnessError("ARTIFACT_CHANGED", f"{task['id']} 展示 XPT 已改变，无法对账。")
    data, _ = pyreadstat.read_xport(artifact["path"], output_format="dict", disable_datetime_conversion=True)
    width = task["payload"]["shell"]["table"]["column_count"]
    names = list(data)[-width:]
    config = {}
    if report.get("report_config_sha256"):
        path = Path(report["attempt_directory"]) / "report-config.json"
        if not unchanged({"path": str(path), "sha256": report["report_config_sha256"]}):
            raise HarnessError("ARTIFACT_CHANGED", "报告配置已改变，无法确定对账列。")
        config = read_json(path)
    specs = {"primary": config.get("report_spec")}
    for extra in config.get("additional_reports", []):
        specs[extra["id"]] = extra.get("report_spec") or specs["primary"]
    labels = [str(x).strip() for x in data.get("RPTID", [])]
    if len(specs) > 1 and set(labels) != set(specs):
        raise HarnessError("COMPARE_SECTION_MISMATCH", "合并 XPT 的 RPTID 与报告分节不符。")
    for section, raw in specs.items():
        part = data if len(specs) == 1 else {
            col: [v for v, key in zip(values, labels) if key == section] for col, values in data.items()}
        if raw:
            spec = ReportSpec.model_validate(raw)
            if len(specs) > 1:
                # consolidate_sections canonicalizes member names to uppercase.
                for column in spec.columns:
                    column.name = column.name.upper()
                    if column.header_n:
                        column.header_n.column = column.header_n.column.upper()
                        if column.header_n.where_column:
                            column.header_n.where_column = column.header_n.where_column.upper()
            names = [col.name for col in spec.columns]
            headers = _report_headers(part, spec)
        else:
            headers = report["output_check"].get("column_headers", [""]*width)
        limits = [int(m[1]) if (m := re.search(r"\bN\s*=\s*(\d+)", h, re.I)) else None for h in headers]
        yield section, limits, list(zip(*(part[col] for col in names)))


def _text(value):
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return " ".join(str(value if value is not None else "").translate(
        str.maketrans("‘’–—−", "''---")).split())


def _difference(left, right):
    # A rounding candidate is still a difference and requires disposition.
    pattern = r"[-+]?\d+(?:\.\d+)?"
    a, b = re.findall(pattern, left), re.findall(pattern, right)
    if not a or len(a) != len(b) or re.sub(pattern, "#", left) != re.sub(pattern, "#", right):
        return "value"
    for x, y in zip(a, b):
        if x == y:
            continue
        if "." not in x or "." not in y or len(x.split(".")[1]) != len(y.split(".")[1]):
            return "value"
        if abs(Decimal(x)-Decimal(y)) > Decimal(1).scaleb(Decimal(x).as_tuple().exponent):
            return "value"
    return "last_digit"


def compare_sections(left, right, stubs, limit=12):
    counts, examples = Counter(), []
    def note(kind, section, row, col, a, b):
        counts[kind] += 1
        if len(examples) < limit:
            examples.append(dict(kind=kind, section=section, row=row, column=col,
                                 r=str(a)[:120], sas=str(b)[:120]))

    if [s[0] for s in left] != [s[0] for s in right]:
        note("sections", "", None, None, [s[0] for s in left], [s[0] for s in right])
    for (section, ns, rows), (other, refs, expected) in zip(left, right):
        if section != other:
            continue
        for j, (a, b) in enumerate(zip(ns, refs), 1):
            if a != b:
                note("denominator", section, None, j, a, b)
        if len(rows) != len(expected) or len(ns) != len(refs):
            note("shape", section, None, None, (len(rows), len(ns)), (len(expected), len(refs)))
        for i, (row, ref) in enumerate(zip(rows, expected), 1):
            if len(row) != len(ref):
                note("shape", section, i, None, len(row), len(ref))
                continue
            for j, (x, y) in enumerate(zip(row, ref), 1):
                a, b = _text(x), _text(y)
                if j <= stubs:
                    if _normalize_row_label(a) != _normalize_row_label(b):
                        note("row_label", section, i, j, a, b)
                elif a != b:
                    note(_difference(a, b), section, i, j, a, b)
    return {"status": "different" if counts else "matched", "counts": dict(counts), "examples": examples}


def compare_tasks(project, store, tasks, *, limit=12):
    from .sas_workflow import load_acceptance
    from .service import accepted, attempts_for, LANGUAGES, VALIDATOR_VERSION
    results = []
    for task in tasks:
        attempts = store.attempts(task["id"])
        reports = {lang: accepted(attempts_for(attempts, task, lang)) for lang in LANGUAGES}
        missing = [lang for lang, rep in reports.items() if not rep]
        item = {"tfl_id": task["id"], "attempts": {k: v["attempt_id"] for k, v in reports.items() if v}}
        if missing:
            item.update(status="incomplete", missing=missing)
        else:
            try:
                table = task["payload"]["shell"]["table"]
                for lang, rep in reports.items():
                    if (rep.get("validator_version") != VALIDATOR_VERSION or
                            load_acceptance(project, task["id"], language=lang)[1] != rep.get("acceptance_sha256")):
                        item["revalidation_required"] = True
                    if not all(unchanged(a) for a in rep["artifacts"].values()):
                        raise HarnessError("ARTIFACT_CHANGED", "已验收文件缺失或已更改。")
                item.update(compare_sections(list(_sections(task, reports["r"])), list(_sections(task, reports["sas"])),
                                             int(table.get("row_label_columns") or 1), limit))
            except (HarnessError, ValueError, KeyError, OSError, pyreadstat.ReadstatError) as exc:
                item.update(status="unavailable", code=getattr(exc, "code", "COMPARE_INPUT_INVALID"))
        results.append(item)
    return {"summary": dict(Counter(item["status"] for item in results)), "tables": results,
            "note": "按分节、行序和展示列对账。两种语言一致仍需独立统计复核。"}


def _detailed_sections(task, report):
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
    primary_raw = config.get("report_spec")
    specs: dict[str, dict | None] = {"primary": primary_raw}
    for extra in config.get("additional_reports", []):
        if extra.get("report_spec"):
            specs[extra["id"]] = extra["report_spec"]
        elif primary_raw:
            merged = dict(primary_raw)
            for key in ("title", "analysis_method", "parameter", "allow_all_zero"):
                if extra.get(key) is not None:
                    merged[key] = extra[key]
            specs[extra["id"]] = merged
        else:
            specs[extra["id"]] = None
    labels = [str(x).strip() for x in data.get("RPTID", [])]
    if len(specs) > 1 and set(labels) != set(specs):
        raise HarnessError("COMPARE_SECTION_MISMATCH", "合并 XPT 的 RPTID 与报告分节不符。")

    fallback_title = display.get("title") or shell.get("title", {}).get("text") or task["id"]
    fallback_notes = [n for n in (display.get("footnotes") or []) if isinstance(n, str) and n.strip()]
    result = []
    for section, raw in specs.items():
        part = data if len(specs) == 1 else {
            col: [v for v, key in zip(values, labels) if key == section] for col, values in data.items()
        }
        if raw:
            spec = ReportSpec.model_validate(raw)
            if not spec.title:
                spec = spec.model_copy(update={"title": fallback_title})
            if not spec.footnotes and fallback_notes:
                spec = spec.model_copy(update={"footnotes": fallback_notes})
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


def compare_pdf_deliverables(project, store, tasks, *, limit=12):
    """Compare all shared R/SAS tables and write visual diff PDFs + TOC bundle into output/pdf_compare/."""
    from datetime import datetime
    from .common import atomic_json, file_hash, safe_id
    from .reused.bundle_pdf import build_bundle_pdf
    from .reused.compare_pdf import render_table_compare_pdf
    from .service import LANGUAGES, accepted, attempts_for
    from .specs import shell_for_display

    out_dir = project.paths["pdf_compare"]
    if out_dir.is_symlink():
        raise HarnessError("UNSAFE_PATH", f"对比输出目录不能是符号链接：{out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)
    study_id = project.config.get("study_id") or project.root.name

    table_results = []
    bundle_entries = []
    skipped = []
    summary_counts: Counter[str] = Counter()

    for task in tasks:
        tid = safe_id(task["id"])
        attempts = store.attempts(tid)
        reports = {lang: accepted(attempts_for(attempts, task, lang)) for lang in LANGUAGES}
        missing = [lang for lang, rep in reports.items() if not rep]
        if missing:
            skipped.append({"tfl_id": tid, "reason": f"MISSING_{'_'.join(m.upper() for m in missing)}",
                            "latest_status": ", ".join(f"{l.upper()}=missing" for l in missing)})
            summary_counts["incomplete"] += 1
            table_results.append({"tfl_id": tid, "status": "incomplete", "missing": missing})
            continue

        for lang, rep in reports.items():
            if not all(unchanged(a) for a in rep["artifacts"].values()):
                raise HarnessError("ARTIFACT_CHANGED", f"{tid} 的 {lang.upper()} 已验收产物缺失或已修改。")

        r_secs = _detailed_sections(task, reports["r"])
        s_secs = _detailed_sections(task, reports["sas"])
        r_by_id = {s["section"]: s for s in r_secs}
        s_by_id = {s["section"]: s for s in s_secs}
        ordered_ids = list(dict.fromkeys([*(s["section"] for s in r_secs), *(s["section"] for s in s_secs)]))

        paired_sections = []
        for sec_id in ordered_ids:
            r_sec = r_by_id.get(sec_id)
            s_sec = s_by_id.get(sec_id)
            ref_sec = r_sec or s_sec
            paired_sections.append({
                "section": sec_id,
                "spec": ref_sec["spec"],
                "r_headers": r_sec["headers"] if r_sec else s_sec["headers"],
                "sas_headers": s_sec["headers"] if s_sec else r_sec["headers"],
                "r_rows": r_sec["rows"] if r_sec else [],
                "sas_rows": s_sec["rows"] if s_sec else [],
            })

        shell = shell_for_display(task["payload"]["shell"], (task.get("spec") or {}).get("display") or {})
        target_pdf = out_dir / f"{tid}_compare.pdf"
        tmp_pdf = out_dir / f".{tid}_compare.tmp.pdf"
        try:
            render_info = render_table_compare_pdf(
                sections=paired_sections,
                shell=shell,
                study_id=study_id,
                diff_classifier=_difference,
                output_pdf=tmp_pdf,
            )
            tmp_pdf.replace(target_pdf)
        finally:
            tmp_pdf.unlink(missing_ok=True)

        # Also run structured diff check for rich examples in manifest
        structured = compare_sections(
            list(_sections(task, reports["r"])),
            list(_sections(task, reports["sas"])),
            int(task["payload"]["shell"]["table"].get("row_label_columns") or 1),
            limit,
        )
        counts = render_info["counts"]
        if not counts:
            cmp_status = "matched"
            toc_badge = "MATCHED"
            toc_tone = "ok"
            summary_counts["matched"] += 1
        elif set(counts.keys()) == {"last_digit"}:
            cmp_status = "last_digit_only"
            toc_badge = f"LAST_DIGIT ({counts['last_digit']})"
            toc_tone = "warn"
            summary_counts["last_digit_only"] += 1
        else:
            cmp_status = "different"
            val_cnt = counts.get("value", 0) + counts.get("header", 0) + counts.get("row_label", 0) + counts.get("r_only_row", 0) + counts.get("sas_only_row", 0)
            toc_badge = f"DIFF ({val_cnt} val" + (f", {counts['last_digit']} rnd)" if counts.get("last_digit") else ")")
            toc_tone = "diff"
            summary_counts["different"] += 1

        shell_info = task["payload"]["shell"]
        title_text = ((task.get("spec") or {}).get("display") or {}).get("title") or shell_info["title"]["text"]
        table_number = str(shell_info.get("table_number") or shell_info.get("title", {}).get("number") or tid).strip()
        population = str(shell_info.get("analysis_population") or shell_info.get("title", {}).get("population") or "").strip()
        bundle_entries.append({
            "pdf_path": target_pdf,
            "tfl_id": tid,
            "table_number": table_number,
            "title": title_text,
            "population": population,
            "status": toc_badge,
            "status_tone": toc_tone,
            "bookmark_label": f"{tid} {title_text} [{toc_badge}]",
            "pages": render_info["pages"],
        })
        table_results.append({
            "tfl_id": tid,
            "status": cmp_status,
            "compare_pdf": str(target_pdf),
            "sha256": file_hash(target_pdf),
            "pages": render_info["pages"],
            "counts": counts,
            "examples": structured.get("examples", []),
            "attempts": {lang: rep["attempt_id"] for lang, rep in reports.items()},
        })

    bundle_pdf_path = out_dir / "tfl_compare_bundle.pdf"
    bundle_sha = None
    toc_pages = 0
    total_pages = 0
    if bundle_entries:
        tmp_bundle = out_dir / ".tfl_compare_bundle.tmp.pdf"
        try:
            shared_n = len(bundle_entries)
            total_table_pages = sum(e["pages"] for e in bundle_entries)
            subtitle = (
                f"Shared Tables: {shared_n} / {len(tasks)}   |   "
                f"Matched: {summary_counts['matched']}   |   "
                f"Last-digit Only: {summary_counts['last_digit_only']}   |   "
                f"Value Diff: {summary_counts['different']}   |   "
                f"Yellow = Difference (Top: R, Bottom: SAS)"
            )
            toc_info = build_bundle_pdf(
                tmp_bundle,
                study_id=study_id,
                title="R vs SAS Visual Comparison — Table of Contents",
                subtitle=subtitle,
                entries=bundle_entries,
                excluded=skipped,
                metadata={
                    "/Title": "TFL R vs SAS Visual Comparison Bundle",
                    "/Subject": "Yellow highlighted cells show R (top) vs SAS (bottom) differences",
                },
                footer_note="Identical cells keep original layout; differing cells are highlighted in yellow (Line 1: R, Line 2: SAS).",
            )
            toc_pages = toc_info["toc_pages"]
            total_pages = toc_info["total_pages"]
            shared_iter = iter(toc_info["entry_start_pages"])
            for entry in table_results:
                if entry.get("compare_pdf"):
                    entry["start_page"] = next(shared_iter)
            tmp_bundle.replace(bundle_pdf_path)
            bundle_sha = file_hash(bundle_pdf_path)
        finally:
            tmp_bundle.unlink(missing_ok=True)

    summary_json_path = out_dir / "comparison_summary.json"
    result = {
        "status": "COMPARE_PDF_GENERATED" if bundle_entries else "NO_SHARED_TABLES",
        "study_id": study_id,
        "generated_at": datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S"),
        "output_dir": str(out_dir),
        "bundle_pdf": str(bundle_pdf_path) if bundle_entries else None,
        "bundle_sha256": bundle_sha,
        "summary_json": str(summary_json_path),
        "toc_pages": toc_pages,
        "total_pages": total_pages,
        "shared_count": len(bundle_entries),
        "skipped": skipped,
        "summary": dict(summary_counts),
        "tables": table_results,
        "note": "共有表格已逐表生成 R vs SAS 可视化对比 PDF 至 output/pdf_compare/（一致部分保持原样，差异部分标黄并以两行展示 R 与 SAS 结果）。",
    }
    atomic_json(summary_json_path, result)
    return result
