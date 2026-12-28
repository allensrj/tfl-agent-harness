"""Material snapshot and deterministic parsing. No model calls."""
from __future__ import annotations

import math
import re
import tempfile
from collections import defaultdict
from pathlib import Path

from .common import HarnessError, atomic_json, atomic_text, digest, file_hash, read_json, safe_id
from .input_dependencies import can_retain_approval, changed_variables
from .input_quality import inspect_dataset, key_columns, quality_report, render_report
from .snapshots import freeze_inputs, snapshot_root
from .project import Project
from .reused.tracker_reader import header_key
from .shell_artifacts import write_shell_artifacts
from .store import Store

PROFILE_COLUMNS = {
    "SEX", "RACE", "ETHNIC", "AGEGR1", "AGEGR1N", "DURDSGR1",
    "SAFFL", "ITTFL", "FASFL", "EFFFL", "PPROTFL", "RANDFL", "COMPLFL",
    "COMP8FL", "COMP16FL", "COMP24FL",
    "ARM", "ACTARM", "ARMCD", "ACTARMCD",
    "TRT01A", "TRT01P", "TRT01AN", "TRT01PN", "TRT02A", "TRT02P",
    "TRTA", "TRTP", "TRTAN", "TRTPN",
    "EOSSTT", "EOTSTT", "SCRFREA", "DCT19REL", "DCS19REL",
    "PARAMCD", "PARAM", "AVISIT", "AVISITN", "DTYPE", "BASETYPE", "SEVERITY",
    "DVCAT", "DVSCAT", "ACAT1", "LBCAT", "EGCAT", "RELGR1",
    "ANL01FL", "ANL02FL", "ANL03FL", "ANL30FL", "ANL60FL", "ANL61FL", "ANL62FL",
    "ABLFL", "TRTEMFL", "WORS01FL",
    "CRIT1FL", "CRIT2FL", "CRIT3FL", "CRIT4FL", "MCRIT1ML",
    "AOCCFL", "AOCCSFL", "AOCCPFL", "AOCC01FL",
    "ASEV", "AESEV", "AESER", "AESI", "AEREL", "AEOUT", "AEACN",
    "AESDTH", "AESHOSP", "AESLIFE", "AESDISAB", "AETOXGR",
    "ANRIND", "BNRIND", "LBNRIND", "BCLSIG", "ACLSIG", "SHIFT1", "ATOXGR", "BTOXGR",
    "AVALCAT1", "BASECAT1", "CHGCAT1", "CQ01NAM", "CQ02NAM",
}

# Privacy guard: never profile subject identifiers, sites, dates, or free-text narrative columns.
_PRIVACY_EXCLUDED_EXACT = {
    "USUBJID", "SUBJID", "STUDYID", "SITEID", "SITEGR1", "INVID", "INVNAM",
    "DOMAIN", "AETERM", "AEDECOD", "AEBODSYS", "AEHLT", "AEHLGT", "AELLT", "AESOC",
    "CMTRT", "CMDECOD", "MHTERM", "MHDECOD", "DSTERM", "DSDECOD",
}
_PRIVACY_EXCLUDED_RE = re.compile(
    r"(?:SUBJ|SITE|INV|PAT|ID$|(?:DT|DTC|TM|DTM|DY)$|TERM$|DECOD$|COMM|SPEC$|TEXT$|TXT$|DESC$|NOTE$|NAM$)"
)
_SAFE_CATEGORICAL_RE = re.compile(
    r"^(?:.*FL|.*GR\d+N?|.*CAT\d*N?|.*19REL|.*CLSIG|TRT(?:\d{1,2})?[AP]N?|(?:ACT)?ARM(?:CD)?|CQ\d+NAM|SMQ\d+NAM|"
    r"SHIFT\d*|.*NRIND|.*TOXGR|DTYPE|BASETYPE|SEVERITY|EOSSTT|EOTSTT|"
    r"AE(?:SEV|SER|SI|REL|OUT|ACN|DTH|HOSP|LIFE|DISAB|TOXGR)|ASEV|AREL|ANL\d+FL|AOCC\w*FL)$"
)
_CODED_QUERY_NAME_RE = re.compile(r"(?:CQ|SMQ)\d+NAM")

CATALOG_FIELDS = {"parameters": ("PARAMCD", "PARAM"), "visits": ("AVISITN", "AVISIT"),
                  "timepoints": ("ATPTN", "ATPT"), "imputation_types": ("DTYPE",),
                  "parameter_visit_imputation": ("PARAMCD", "AVISITN", "AVISIT", "DTYPE"),
                  "parameter_visit_timepoint": ("PARAMCD", "AVISITN", "AVISIT", "ATPTN", "ATPT"),
                  "parameter_criteria_flags": ("PARAMCD", "CRIT1FL")}
_PARAM_CAT_VALUE_COLS = ("AVALC", "BASEC")
_PROFILE_VERSION = 4
# Bump for semantic changes to source/row parsing. SHELL_LAYOUT_VERSION is layout-only.
_PARSER_VERSION = "pi-tfl-v5"
_NARRATIVE_PARAMETER_RE = re.compile(r"(?:NOTE|COMM|SPEC|TEXT|DESC|REAS|FREE|NARR|OTHER|VERBATIM|TERM)", re.I)
_IDENTIFYING_VALUE_RE = re.compile(
    r"\d{2,}(?:[-/.:]\d+)+|\b[A-Z0-9]+(?:[-_][A-Z0-9]+){2,}\b|\b[A-Z_-]*\d+[A-Z0-9_-]*\b", re.I,
)
_CLINICAL_CATEGORY_RE = re.compile(
    r"(?:normal|(?:ab\.?|abnormal)(?:(?:\s*,\s*|\s+)(?:ncs|cs))?|low|high|positive|negative|"
    r"yes|no|mild|moderate|severe|ncs|cs|not done|missing|unknown|grade\s+[0-5])", re.I,
)


def check_hidden_columns(data, display_cols):
    """Disallow sensitive source columns, while allowing ordinary sort and denominator fields."""
    visible = {c.upper() for c in display_cols}
    hidden = [c for c in data if c.upper() not in visible and (
        c.upper() in _PRIVACY_EXCLUDED_EXACT or
        re.search(r"^SUBJ|SUBJID|SITEID|PATID|INVEST|(?:DT|DTC|DTM|TERM|DECOD|TEXT|TXT|NOTE|REAS|COMM)$", c, re.I))]
    if hidden:
        raise ValueError("最终展示 XPT 夹带未声明展示的原始标识列或敏感列：" + ", ".join(sorted(hidden)) +
                         "。请只保留展示列、实算分母及必要排序字段。")


def _codelists(define):
    return {
        dataset["name"].upper(): {v["name"].upper(): set(v["codelist_values"])
                                  for v in dataset.get("variables", []) if v.get("codelist_values")}
        for dataset in define.get("datasets", []) if dataset.get("name")
    }


def _should_profile_column(name: str, codelist_vars=None) -> bool:
    upper = name.upper()
    if upper in _PRIVACY_EXCLUDED_EXACT or upper in _PARAM_CAT_VALUE_COLS:
        return False
    if _CODED_QUERY_NAME_RE.fullmatch(upper):
        return True
    if _PRIVACY_EXCLUDED_RE.search(upper):
        return False
    if upper.endswith("REAS"):
        return isinstance(codelist_vars, dict) and bool(codelist_vars.get(upper))
    return upper in PROFILE_COLUMNS or bool(_SAFE_CATEGORICAL_RE.fullmatch(upper) or upper in (codelist_vars or ()))


def _profile(name, values, coded):
    levels = {"<MISSING>" if _is_missing_value(v) else str(v) for v in values}
    omitted = len(levels) > 30
    if name.upper().endswith("REAS"):
        # A Define list is not proof that every observed value is a controlled code.
        omitted |= not (levels - {"<MISSING>"}) <= coded[name.upper()]
    return {"distinct_count": len(levels), "levels": [] if omitted else sorted(levels),
            "values_omitted": omitted}


def _is_missing_value(value) -> bool:
    if value is None:
        return True
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, str):
        return value.strip() == ""
    return False


def _parameter_categories(parameters, values, *, allowed):
    by_parameter = defaultdict(set)
    for parameter, value in zip(parameters, values):
        if _is_missing_value(parameter) or _is_missing_value(value):
            continue
        parameter, value = str(parameter).strip(), str(value).strip()
        if not _NARRATIVE_PARAMETER_RE.search(parameter):
            by_parameter[parameter].add(value)

    for parameter, levels in by_parameter.items():
        if len(levels) > 20:
            continue
        controlled = {
            value for value in levels
            if len(value) <= 48 and len(value.split()) <= 6
            and (_CLINICAL_CATEGORY_RE.fullmatch(value) or not _IDENTIFYING_VALUE_RE.search(value))
        }
        if len(controlled) != len(levels):
            continue
        for value in levels:
            if (value in allowed if allowed is not None else _CLINICAL_CATEGORY_RE.fullmatch(value)):
                yield parameter, value


def analysis_catalog(data, *, codelist_vars: set[str] | dict[str, set[str]] | None = None):
    upper = {name.upper(): values for name, values in data.items()}
    catalog = {}
    for section, fields in CATALOG_FIELDS.items():
        present = [name for name in fields if name in upper]
        if not present or (section.startswith("parameter_") and not set((fields[0], fields[-1])) <= set(present)):
            continue
        distinct = set()
        for values in zip(*(upper[name] for name in present)):
            normalized = tuple(None if isinstance(value, float) and not math.isfinite(value) else value for value in values)
            distinct.add(normalized)
            if len(distinct) > 500:
                break
        omitted = len(distinct) > 500
        catalog[section] = {"values": [] if omitted else [dict(zip(present, v)) for v in sorted(distinct, key=repr)],
                            "values_omitted": omitted}
    if "PARAMCD" in upper:
        for val_col in _PARAM_CAT_VALUE_COLS:
            if val_col in upper:
                allowed = codelist_vars.get(val_col) if isinstance(codelist_vars, dict) else None
                pairs = list(_parameter_categories(upper["PARAMCD"], upper[val_col], allowed=allowed))
                if pairs:
                    catalog[f"parameter_{val_col.lower()}"] = {
                        "values": [{"PARAMCD": p, val_col: v} for p, v in sorted(pairs)] if len(pairs) <= 300 else [],
                        "values_omitted": len(pairs) > 300,
                    }
    return catalog


def dataset_reader(path):
    import pyreadstat
    from .common import read_xport
    return pyreadstat.read_sas7bdat if path.suffix.lower() == ".sas7bdat" else read_xport


def dataset_schema(path: Path, source_sha256: str, *, definition=None, codelist_vars: set[str] | dict[str, set[str]] | None = None) -> dict:
    reader = dataset_reader(path)
    _, meta = reader(str(path), metadataonly=True, output_format="dict")
    columns = meta.column_names
    catalog_columns = set().union(*CATALOG_FIELDS.values()) | set(_PARAM_CAT_VALUE_COLS)
    profile_targets = {c.upper() for c in columns if _should_profile_column(c, codelist_vars)}
    quality_columns = set(key_columns(path.stem.upper(), definition or {}))
    if isinstance(codelist_vars, dict):
        quality_columns.update(codelist_vars)
    selected = [c for c in columns if c.upper() in profile_targets | catalog_columns | quality_columns]
    data = {}
    profiles = {}
    catalog = {}
    if selected:
        data, _ = reader(str(path), usecols=selected, output_format="dict", disable_datetime_conversion=True)
        catalog = analysis_catalog(data, codelist_vars=codelist_vars)
        for column, values in data.items():
            if column.upper() not in profile_targets:
                continue
            profiles[column] = _profile(column, values, codelist_vars)
    rows = len(next(iter(data.values()))) if data else meta.number_rows
    schema = {"dataset": path.stem.upper(), "file": path.name, "row_count": rows,
            "sas_member": meta.table_name or path.stem.upper(), "source_sha256": source_sha256,
            "analysis_catalog": catalog, "profile_version": _PROFILE_VERSION,
            "variables": [{"name": c, "label": (meta.column_names_to_labels or {}).get(c),
                           "type": (meta.readstat_variable_types or {}).get(c),
                           "format": (meta.original_variable_types or {}).get(c),
                           **({"profile": profiles[c]} if c in profiles else {})} for c in columns],
            "privacy": "No row samples; identifier and free-text values are omitted."}
    schema["input_quality"] = inspect_dataset(schema, definition or {}, data, _is_missing_value)
    return schema


def load_legacy_flag_profiles(project, task):
    """Enrich the in-memory task from verified frozen files without revising approvals."""
    catalog_columns = set().union(*CATALOG_FIELDS.values()) | set(_PARAM_CAT_VALUE_COLS)
    payload = task["payload"]
    codelists = _codelists(payload.get("define") or {})
    for name, schema in payload["schemas"].items():
        if schema.get("profile_version") == _PROFILE_VERSION:
            continue
        coded = codelists.get(name)
        var_names_upper = {str(v["name"]).upper(): v["name"] for v in schema["variables"]}
        for field in schema["variables"]:
            if field["name"].upper().endswith("REAS") or not _should_profile_column(field["name"], coded):
                field.pop("profile", None)
        missing_fields = [
            v for v in schema["variables"]
            if _should_profile_column(v["name"], coded) and "profile" not in v
        ]
        existing_catalog = schema.get("analysis_catalog")
        if not isinstance(existing_catalog, dict):
            existing_catalog = {}
        for column in _PARAM_CAT_VALUE_COLS:
            existing_catalog.pop(f"parameter_{column.lower()}", None)
        schema["analysis_catalog"] = existing_catalog
        needs_pvt = (
            "parameter_visit_timepoint" not in existing_catalog
            and "PARAMCD" in var_names_upper
            and "ATPT" in var_names_upper
        )
        needs_pcat = (
            "PARAMCD" in var_names_upper
            and any(
                c in var_names_upper and f"parameter_{c.lower()}" not in existing_catalog
                for c in _PARAM_CAT_VALUE_COLS
            )
        )
        if not missing_fields and not needs_pvt and not needs_pcat:
            continue
        snapshot = project.state / "snapshots" / task["snapshot"]
        name = schema["file"]
        path = snapshot / "data" / name
        expected = next(i["sha256"] for i in read_json(snapshot / "manifest.json")["inputs"]
                        if i["kind"] == "data" and i["name"] == name)
        if path.is_symlink() or file_hash(path) != expected:
            raise HarnessError("SNAPSHOT_CHANGED", f"冻结数据的哈希校验失败：{name}")
        usecol_set = {f["name"] for f in missing_fields}
        if needs_pvt or needs_pcat:
            for col_u, orig_name in var_names_upper.items():
                if col_u in catalog_columns:
                    usecol_set.add(orig_name)
        data, _ = dataset_reader(path)(str(path), usecols=sorted(usecol_set), output_format="dict", disable_datetime_conversion=True)
        for field in missing_fields:
            field["profile"] = _profile(field["name"], data.get(field["name"], ()), coded)
        if needs_pvt or needs_pcat:
            enriched = analysis_catalog(data, codelist_vars=coded)
            for key in ("parameter_visit_timepoint", "parameter_avalc", "parameter_basec"):
                if key in enriched and key not in existing_catalog:
                    existing_catalog[key] = enriched[key]
            schema["analysis_catalog"] = existing_catalog


def normalize_number(value):
    value = re.sub(r"^(?:Table|Figure|Listing)\s*", "", str(value or "").strip(), flags=re.I)
    return value


def _extract_tracker_datasets(source_text: str, known_datasets: set[str] | None = None) -> list[str]:
    from .reused.shell_parser import extract_dataset_names
    return extract_dataset_names(source_text, known_datasets=known_datasets)


def tracker_footnotes(tracker_row: dict | None) -> list[str]:
    """Extract and clean SAS RTF/escape footnote lines (e.g. '^n', '\\line') from a tracker row."""
    if not isinstance(tracker_row, dict):
        return []
    orig = tracker_row.get("original") if isinstance(tracker_row.get("original"), dict) else tracker_row
    lower = {header_key(str(k)): v for k, v in orig.items() if k is not None}
    raw = lower.get("footnotes") or lower.get("footnote") or ""
    if not raw or not str(raw).strip():
        return []
    text = re.sub(r"\^n|\\line\b", "\n", str(raw))
    return [re.sub(r"\s+", " ", line).strip() for line in text.splitlines() if line.strip()]


def tracker_rows(path: Path, sheet: str | None = None, *, known_datasets: set[str] | None = None) -> list[dict]:
    from .reused.tracker_reader import read_tracker

    if sheet is not None and path.suffix.lower() == ".csv":
        raise HarnessError("TRACKER_INVALID", "CSV Tracker 不支持 tracker_sheet；请清除此设置。")
    try:
        rows = read_tracker(path, sheet, number_columns=("table number", "tfl id", "number")).rows
    except ValueError as e:
        raise HarnessError("TRACKER_INVALID", str(e)) from e
    result = []
    for row in rows:
        row = {str(k).strip(): str(v or "").strip() for k, v in row.items() if k is not None}
        lower = {header_key(k): v for k, v in row.items()}
        number = normalize_number(lower.get("table number") or lower.get("tfl id") or lower.get("number"))
        if number:
            src_raw = lower.get("source") or lower.get("source data") or lower.get("datasets", "")
            result.append({"number": number, "title": lower.get("table title", lower.get("title", "")),
                           "datasets": _extract_tracker_datasets(src_raw, known_datasets=known_datasets),
                           "category": lower.get("category", "custom"), "original": row})
    if not result:
        raise HarnessError("TRACKER_EMPTY", "Tracker 缺少有效记录。支持列：Table Number、Table Title、Source、category。")
    numbers = [r["number"] for r in result]
    if len(set(numbers)) != len(numbers):
        raise HarnessError("TRACKER_DUPLICATES", "Tracker 的 TFL 编号重复，请确认研究清单。")
    return result


def input_changes(previous, current):
    before, after = ({(i["kind"], i["name"]): i["sha256"] for i in items} for items in (previous, current))
    return [{"kind": kind, "name": name, "previous_sha256": before.get((kind, name)),
             "current_sha256": after.get((kind, name))}
            for kind, name in sorted(before.keys() | after.keys())
            if before.get((kind, name)) != after.get((kind, name))]


def manifest_input_changes(manifest, inputs, tracker_sheet):
    changes = input_changes(manifest["inputs"], inputs)
    previous_sheet = manifest.get("tracker_sheet")
    if previous_sheet != tracker_sheet:
        changes.append({"kind": "tracker", "name": "tracker_sheet",
                        "previous_sheet": previous_sheet, "current_sheet": tracker_sheet})
    return changes


def current_manifest(project: Project, *, check_inputs=True, fast_hash=False):
    path = project.state / "current.json"
    if not path.is_file():
        raise HarnessError("PREPROCESS_REQUIRED", "先调用 tfl_preprocess 解析并冻结材料。")
    current = read_json(path)
    manifest = read_json(project.state / "snapshots" / current["snapshot"] / "manifest.json")
    if check_inputs:
        changes = manifest_input_changes(manifest, project.inventory(fast=fast_hash), project.tracker_sheet)
        if changes:
            raise HarnessError("INPUT_CHANGED", "请向研究方核对变更文件及来源；确认版本后重新预处理。",
                               previous_snapshot=manifest["snapshot"], changed_inputs=changes)
    return manifest


def parse_shell_sources(directory, inputs, *, known_datasets: set[str] | None = None):
    from .reused.shell_parser import parse_shell_docx, record_to_dict

    shells = {}
    for item in inputs:
        if item["kind"] != "shell":
            continue
        docx = directory / "shell" / item["name"]
        if docx.is_symlink() or not docx.is_file() or file_hash(docx) != item["sha256"]:
            raise HarnessError("SNAPSHOT_CHANGED", f"冻结的 Shell 已变化，请恢复原件：{docx.name}")
        for record in parse_shell_docx(docx, known_datasets=known_datasets):
            if record.table_number in shells:
                raise HarnessError("DUPLICATE_SHELL", f"Shell 中编号 {record.table_number} 重复。")
            payload = record_to_dict(record)
            payload["source_document"] = docx.name
            shells[record.table_number] = payload
    return shells


def _shell_semantics(shell):
    return (shell.get("source"), shell.get("programming_note"), shell.get("footnotes"),
            [(row.get("is_header"), row.get("cells")) for row in shell["table"]["rows"]])


def _task_id_for(index: int, number: str) -> str:
    sanitized = re.sub(r"[^A-Za-z0-9_.-]+", "_", number.replace(".", "_")).strip("_")
    return safe_id(f"{index:02d}_{sanitized}")


def _table_fingerprint(shell: dict, tracker_row: dict, names: list[str], data_hashes: dict, schemas: dict, define_datasets: list[dict]) -> str:
    return digest({
        "shell": shell,
        "tracker": tracker_row,
        "datasets": {n: data_hashes[schemas[n]["file"]] for n in names},
        "define_datasets": define_datasets,
    })


def preprocess(project: Project, *, on_invalidate=None, require_revision=False, accepted_input_revision=None) -> dict:
    from .reused.shell_parser import SHELL_LAYOUT_VERSION
    from .reused.define_parser import parse_define
    inputs = project.inventory()
    missing = [k for k in ("data", "tracker", "define", "shell") if not any(x["kind"] == k for x in inputs)]
    if missing:
        raise HarnessError("MATERIALS_MISSING", "缺少材料，请告诉用户具体目录，或询问实际路径。", missing=missing,
                           paths={k: str(project.paths[k]) for k in missing})
    for kind in ("tracker", "define"):
        if len(project.files(kind)) != 1:
            raise HarnessError("AMBIGUOUS_INPUT", f"{kind} 目录需要明确的一份文件，请让用户选择并整理版本。")
    # Keep frozen and approved specifications when an existing input set is unchanged.
    existing = current_manifest(project, check_inputs=False) if (project.state / "current.json").is_file() else None
    changes = manifest_input_changes(existing, inputs, project.tracker_sheet) if existing else []
    sheet_changed = existing is not None and existing.get("tracker_sheet") != project.tracker_sheet
    if changes and (require_revision or sheet_changed):
        revision = digest({"previous": existing["snapshot"], "changes": changes})
        if accepted_input_revision != revision:
            raise HarnessError("INPUT_REVISION_REQUIRED", "请向研究方核对文件变更，确认新版后传入 accepted_input_revision。",
                               previous_snapshot=existing["snapshot"], changed_inputs=changes, input_revision=revision)
    snapshot = digest({
        "inputs": inputs, "parser_version": _PARSER_VERSION, "tracker_sheet": project.tracker_sheet,
    })
    root = snapshot_root(project)
    destination = root / snapshot
    if destination.is_symlink():
        raise HarnessError("UNSAFE_PATH", "快照不能是符号链接。")
    artifacts = None
    shared = 0
    if not (destination / "manifest.json").exists():
        root.mkdir(mode=0o700, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root, prefix=".building-") as temp:
            stage = Path(temp)
            shared = freeze_inputs(project, stage, inputs, existing)
            define_file = next((stage / "define").iterdir())
            define = parse_define(define_file)
            define["define_file"] = str(destination / "define" / define_file.name)
            codelist_vars_by_ds = _codelists(define)
            definitions = {d["name"].upper(): d for d in define["datasets"] if d.get("name")}
            data_hashes = {item["name"]: item["sha256"] for item in inputs if item["kind"] == "data"}
            schemas = {}
            for path in sorted((stage / "data").iterdir()):
                name = path.stem.upper()
                if name in schemas:
                    raise HarnessError("DUPLICATE_DATASET", f"数据集 {name} 有多个版本/格式，请选择一个。")
                schemas[name] = dataset_schema(path, data_hashes[path.name], definition=definitions.get(name),
                                               codelist_vars=codelist_vars_by_ds.get(name))
            defined = set(definitions)
            known_datasets = set(schemas) | defined
            warnings = list(define.get("warnings", []))
            if set(schemas) - defined:
                warnings.append("Define 未包含数据集：" + ", ".join(sorted(set(schemas) - defined)))
            rows = tracker_rows(next((stage / "tracker").iterdir()), project.tracker_sheet, known_datasets=known_datasets)
            shells = parse_shell_sources(stage, inputs, known_datasets=known_datasets)
            tasks = []
            for i, row in enumerate(rows, start=1):
                shell = shells.get(row["number"])
                if not shell:
                    raise HarnessError("SHELL_NOT_FOUND", f"Tracker 编号 {row['number']} 未在 Shell 中找到。")
                names = list(dict.fromkeys(shell["source"]["datasets"] + row["datasets"]))
                if not names:
                    raise HarnessError("DATASET_UNSPECIFIED", f"{row['number']} 未声明 Source 数据集，请补充 Tracker。")
                absent = set(names) - set(schemas)
                if absent:
                    raise HarnessError("DATASET_NOT_FOUND", f"{row['number']} 缺少数据集 {sorted(absent)}。")
                task_id = _task_id_for(i, row["number"])
                task_define_datasets = [d for d in define["datasets"] if d["name"].upper() in names]
                fp = _table_fingerprint(shell, row, names, data_hashes, schemas, task_define_datasets)
                tasks.append({"id": task_id, "position": i, "number": row["number"], "category": row["category"],
                              "datasets": names, "table_fingerprint": fp, "shell": shell, "tracker": row,
                              "schemas": {n: schemas[n] for n in names},
                              "define": {**define, "datasets": task_define_datasets}})
            manifest = {"snapshot": snapshot, "parser_version": _PARSER_VERSION, "inputs": inputs,
                        "tracker_sheet": project.tracker_sheet, "shell_layout_version": SHELL_LAYOUT_VERSION,
                        "warnings": warnings,
                        "tasks": tasks, "dataset_files": {n: s["file"] for n, s in schemas.items()},
                        "untracked_shells": sorted(set(shells) - {r["number"] for r in rows})}
            quality = quality_report(snapshot, schemas, definitions, manifest["untracked_shells"])
            manifest["input_quality"] = quality["summary"]
            atomic_json(stage / "input_quality.json", quality)
            atomic_text(stage / "input_quality.html", render_report(quality))
            artifacts = write_shell_artifacts(stage, tasks)
            atomic_json(stage / "manifest.json", manifest)
            if destination.exists():
                raise HarnessError("SNAPSHOT_CHANGED", "目标快照缺少清单，已停止覆盖。")
            stage.replace(destination)
    manifest = read_json(destination / "manifest.json")
    if manifest.get("shell_layout_version") != SHELL_LAYOUT_VERSION:
        # Same frozen documents and approval hashes. Only rederive the Shell contract.
        known_datasets = set(manifest.get("dataset_files", {}))
        data_hashes = {i["name"]: i["sha256"] for i in manifest["inputs"] if i["kind"] == "data"}
        shells = parse_shell_sources(destination, manifest["inputs"], known_datasets=known_datasets)
        for task in manifest["tasks"]:
            if task["number"] not in shells:
                raise HarnessError("SHELL_NOT_FOUND", f"冻结 Shell 缺少已登记表 {task['number']}。")
            refreshed = shells[task["number"]]
            if _shell_semantics(task["shell"]) != _shell_semantics(refreshed):
                raise HarnessError("SHELL_SEMANTICS_CHANGED", "布局更新改变了来源或行内容，请升级 parser_version 后重新预处理。")
            task["shell"] = refreshed
            task["table_fingerprint"] = _table_fingerprint(
                refreshed, task["tracker"], task["datasets"], data_hashes, task["schemas"],
                (task.get("define") or {}).get("datasets", []),
            )
        manifest["shell_layout_version"] = SHELL_LAYOUT_VERSION
        artifacts = write_shell_artifacts(destination, manifest["tasks"])
        atomic_json(destination / "manifest.json", manifest)
    if artifacts is None:
        artifacts = write_shell_artifacts(destination, manifest["tasks"])
    with_store = Store(project.state)
    preserved_ids: list[str] = []
    invalidated_ids: list[str] = []
    changed_dependencies: dict[str, list[str]] = {}
    removed_ids: list[str] = []
    retained_approvals, variable_changes, comparison_cache = {}, {}, {}
    try:
        with_store.recover()
        new_by_id = {t["id"]: t for t in manifest["tasks"]}
        for old_task in with_store.tasks():
            if old_task["state"] == "REMOVED" or old_task["snapshot"] == snapshot:
                continue
            incoming = new_by_id.get(old_task["id"])
            old_fp = (old_task.get("payload") or {}).get("table_fingerprint")
            new_fp = incoming.get("table_fingerprint") if incoming else None
            if incoming and old_fp and new_fp and old_fp == new_fp:
                preserved_ids.append(old_task["id"])
            else:
                invalidated_ids.append(old_task["id"])
                if incoming is None:
                    removed_ids.append(old_task["id"])
                    changed_dependencies[old_task["id"]] = ["removed"]
                else:
                    changed_dependencies[old_task["id"]] = Store._diff_components(old_task.get("payload") or {}, incoming)
                    if "datasets" in changed_dependencies[old_task["id"]]:
                        delta = changed_variables(project, old_task, incoming, snapshot, comparison_cache)
                        variable_changes[old_task["id"]] = delta
                        if can_retain_approval(old_task, incoming, changed_dependencies[old_task["id"]], delta):
                            retained_approvals[old_task["id"]] = delta
        if on_invalidate:
            for task_id in invalidated_ids:
                on_invalidate(task_id)
        with_store.replace_tasks(snapshot, manifest["tasks"], retained_approvals=retained_approvals)
    finally:
        with_store.close()
    atomic_json(project.state / "current.json", {"snapshot": snapshot})
    return {"snapshot": snapshot, "previous_snapshot": existing["snapshot"] if existing else None,
            "input_quality": {**manifest["input_quality"], "report": str(destination / "input_quality.json"),
                              "html": str(destination / "input_quality.html")},
            "shared_input_bytes": shared,
            "warnings": manifest.get("warnings", []), "changed_inputs": changes,
            "changed_dependencies": changed_dependencies, "changed_variables": variable_changes,
            "retained_approvals_requiring_rerun": list(retained_approvals),
            "preserved_tasks": preserved_ids, "invalidated_tasks": invalidated_ids,
            **({"removed_tasks": removed_ids} if removed_ids else {}),
            "tasks": [{k: t[k] for k in ("id", "number", "category", "datasets")} for t in manifest["tasks"]],
            "untracked_shells": manifest["untracked_shells"], "shell_artifacts": artifacts, "next_action": "tfl_task(action=get) → prepare shell_annotation → user confirmation → write R/SAS → submit"}
