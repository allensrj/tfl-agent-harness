"""Deterministic SAS checks for a single Pi submission."""

from hashlib import sha256

from .common import HarnessError, atomic_json
from .diagnostics import output_issue
from .reused.shell_parser import output_kind
from .reused.character_filters import character_filter_issues
from .reused.pdf_checks import non_landscape_pages, text_outside_page, verify_pdf
from .reused.sas_data_steps import formatting_warnings
from .reused.sas_reports import _strip_sas_comments, render_report, report_set, static_sas, validate_report_shell
from .reused.statistical_acceptance import StatisticalAcceptance
from .specs import shell_for_display


def acceptance_path(project, task_id, *, language="sas"):
    root = project.root / "intermediate" / "analysis_acceptance"
    if language == "r":
        root /= "r"
    return root / f"{task_id}.json"


def load_acceptance(project, task_id, *, language="sas"):
    path = acceptance_path(project, task_id, language=language)
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_size > 1024 * 1024)):
        raise HarnessError("ACCEPTANCE_INVALID", f"验收清单必须是小于 1 MiB 的 JSON 文件：{path}")
    if not path.exists():
        return None, None
    source = path.read_bytes()
    try:
        acceptance = StatisticalAcceptance.model_validate_json(source)
        if language == "r" and "primary" not in acceptance.reports:
            raise ValueError("R 独立数值验收清单必须包含 primary 报告。")
        return acceptance, sha256(source).hexdigest()
    except ValueError as e:
        raise HarnessError("ACCEPTANCE_INVALID", f"验收清单无效：{path}\n{e}") from e


def prepare_report_spec(config, task, expectations):
    """Validate report_spec / additional_reports for either SAS or deterministic-PDF R submissions."""
    shell = task["payload"]["shell"]
    errors = []
    reports = []
    try:
        primary = config.get("report_spec")
        additional = config.get("additional_reports", [])
        reports = report_set(primary, additional, task["payload"]["tracker"]["original"], expectations,
                             shell=shell, display=task["spec"]["display"])
        for _, _, spec in reports:
            validate_report_shell(spec, shell)
    except (ValueError, TypeError) as e:
        errors.append(str(e))
    return errors, reports


def mounted_filename(filename):
    # OpenSAS 0.9.1 recognizes XPORT by the .xpt suffix, even with LIBNAME XPORT.
    return filename[:-6] + ".xpt" if filename.lower().endswith(".xport") else filename


def xport_inputs(payload, spec):
    """Offer usable libref/member pairs only for files mounted for this task."""
    import re
    bindings = {}
    for dataset in (spec or {}).get("analysis", {}).get("datasets", []):
        schema = payload.get("schemas", {}).get(dataset, {})
        file = mounted_filename(schema.get("file") or "")
        member = schema.get("sas_member") or dataset
        if (not re.fullmatch(r"[\w .-]+\.xpt", file, re.I)
                or not re.fullmatch(r"[a-zA-Z_]\w{0,31}", member, re.ASCII)):
            continue
        ref = f"src{len(bindings)+1}"
        bindings[dataset] = {"libname": f'libname {ref} xport "/work/input_file/Dataset/{file}";',
                             "member": f"{ref}.{member}"}
    return bindings


def prepare(code, config, task, expectations, *, require_header: bool = True, expected_model=None):
    errors = static_sas(code, require_header=require_header, task_id=task.get("id"), expected_model=expected_model)
    for name in task["spec"]["analysis"]["datasets"]:
        filename = task["payload"]["schemas"][name]["file"]
        if filename.lower().endswith(".sas7bdat"):
            errors.append(f"OpenSAS 的 XPORT 绑定不支持 {name} 的 .sas7bdat，请由研究方提供 XPT 或改用 R。")
    spec_errors, reports = prepare_report_spec(config, task, expectations)
    issues = [{"check": check, "severity": "error", "message": message}
              for check, messages in (("sas_preflight", errors), ("sas_report_spec", spec_errors))
              for message in messages]
    clean = _strip_sas_comments(code)
    issues.extend(character_filter_issues(clean, task["payload"], "sas"))
    warnings = formatting_warnings(clean, task["payload"]["shell"].get("programming_note"))
    issues.extend({"check": "sas_format", "severity": "warning", "message": msg} for msg in warnings)
    counts = {"error": sum(i["severity"] == "error" for i in issues)}
    if len(issues) > counts["error"]:
        counts["warning"] = len(issues) - counts["error"]
    return {"counts": counts, "issues": issues}, reports


def consolidate_sections(render_dir, sections):
    """Publish one PDF and one XPT. Internal sections retain separate QC and page outlines."""
    import pandas as pd
    import pyreadstat
    from pypdf import PdfWriter

    if len(sections) == 1:
        _, pdf, xpt = sections[0]
        return {"pdf": pdf, "xpt": xpt}

    pdf = render_dir / "table.pdf"
    xpt = render_dir / "table.xpt"
    frames = []
    schema = None
    columns = None
    for name, _, source in sections:
        data, meta = pyreadstat.read_xport(str(source), disable_datetime_conversion=True)
        types = {key.upper(): value for key, value in meta.readstat_variable_types.items()}
        if "RPTID" in types or len(types) != len(data.columns):
            raise ValueError("分节 XPT 的 RPTID 为保留列，且列名必须唯一。")
        if schema is None:
            schema = types
            columns = [key.upper() for key in data.columns]
        if types != schema:
            raise ValueError(f"分节 {name} 的 XPT 列名或类型与主节不同；同一张表的分节须共享展示结构。")
        data.columns = data.columns.str.upper()
        data.insert(0, "RPTID", name)
        frames.append(data[["RPTID", *columns]])
    expected = pd.concat(frames, ignore_index=True)
    pyreadstat.write_xport(expected, str(xpt), table_name="FINAL", file_format_version=5)
    actual, _ = pyreadstat.read_xport(str(xpt), disable_datetime_conversion=True)
    if not actual.equals(expected):
        raise ValueError("合并 XPT 回读与原分节不一致，请核对行列、顺序、数据类型及字符截断。")

    with PdfWriter() as writer:
        for name, source, _ in sections:
            writer.append(str(source), outline_item=name)
        writer.write(pdf)
    return {"pdf": pdf, "xpt": xpt}


def check(
    directory, task, reports, expectations, *, study_id="", xpt_dir=None, primary_xpt="final.xpt", language="sas"
):
    output_data = xpt_dir if xpt_dir is not None else (directory / "outputs" / "data")
    render_dir = directory / "rendered"
    metrics = {}
    sections = []
    sources = {}
    issues = []
    section_zero_checks = {}
    inspected = []
    display = task["spec"]["display"]
    shell = shell_for_display(task["payload"]["shell"], display)
    for name, xpt_name, spec in reports:
        inspected.append(name)
        resolved_name = primary_xpt if name == "primary" else xpt_name
        xpt = output_data / resolved_name
        pdf = render_dir / f"{name}.pdf"
        try:
            result = render_report(
                xpt, spec, pdf, shell=shell,
                expected=expectations.reports[name] if expectations else None,
                display=display, study_id=study_id, annotation=task["spec"],
                schemas=task["payload"].get("schemas"),
            )
            from pypdf import PdfReader
            pages = PdfReader(pdf).pages
            if not pages or non_landscape_pages(pages):
                raise ValueError("发布 PDF 的每一页都必须是横版。")
            if outside := text_outside_page(pages):
                numbers = [item["page"] for item in outside[:20]]
                raise ValueError(f"PDF 第 {numbers} 页有文字落在可见页框外，请核对分页和页边距。")
            if not result["rows"]:
                raise ValueError("展示 XPT 没有记录。")
            pdf_check = verify_pdf(pdf, shell, language=language)
            enforced_checks = {"all_zero_table", "all_zero_section", "missing_header_labels", "missing_programming_note_visits"}
            pdf_errors, pdf_warnings = [], []
            for item in pdf_check["issues"]:
                if item["check"] not in enforced_checks:
                    continue
                if item["check"] == "all_zero_table":
                    section_zero_checks[name] = (spec.allow_all_zero, item)
                    continue
                if result["no_data_display"] and item["check"] == "missing_programming_note_visits":
                    continue
                if item["severity"] == "error":
                    pdf_errors.append(item)
                elif item["severity"] == "warning":
                    pdf_warnings.append(item)
            if pdf_errors:
                raise ValueError("；".join(item["message"] for item in pdf_errors))
            spec_path = render_dir / f"{name}.spec.json"
            atomic_json(spec_path, spec.model_dump())
            metrics[name] = {**result, "source_xpt": resolved_name, "spec_path": str(spec_path),
                             "layout_path": str(pdf.with_suffix(".layout.json")),
                             **({"pdf_warnings": pdf_warnings} if pdf_warnings else {})}
            sections.append((name, pdf, xpt))
        except Exception as e:
            issues.append(output_issue(e, directory=directory, report_id=name, listing=output_kind(shell) == "Listing"))
    populated = len(reports) >= 2 and any(result["has_nonzero_values"] for result in metrics.values())
    for name, (section_allowed, item) in section_zero_checks.items():
        if name not in metrics:
            continue
        if display.get("allow_all_zero") or (populated and section_allowed):
            warning = {**item, "severity": "warning", "message": item["message"] + "；该节允许全零展示。"}
            metrics[name].setdefault("pdf_warnings", []).append(warning)
        else:
            issues.append({**item, "report_id": name})
    if not issues:
        try:
            sources = consolidate_sections(render_dir, sections)
        except Exception as e:
            issue = output_issue(e, directory=directory, listing=output_kind(shell) == "Listing")
            issues.append({**issue, "check": "section_schema"})
    statistics = {"status": "not_configured", "section_ids": inspected}
    if expectations:
        totals = {key: sum(m["statistical_checks"][key] for m in metrics.values()) for key in ("cells", "headers")}
        statistics.update(status="failed" if issues else "passed" if any(totals.values()) else "variants_only",
                          reference=expectations.reference, **totals)
    warnings = [{"check": "statistical_review", "severity": "warning", "message": message, "report_id": name}
                for name, metric in metrics.items() for message in metric.get("statistical_warnings", [])]
    return {"status": "fail" if issues else "pass", "issues": issues + warnings, "reports": metrics,
            "statistical_acceptance": statistics}, sources

