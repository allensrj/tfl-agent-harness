"""SAS table references shared by model prompts and standalone examples."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import yaml

from ..project import HARNESS_ROOT
from .tracker_reader import header_key, programming_note

TEMPLATE_ROOT = HARNESS_ROOT / "references/sas"
CATEGORY_ALIASES = {"demographic": "demography", "demography": "demography", "baseline": "demography",
                    "efficacy": "efficacy", "safety": "safety"}


def _reference_file(relative: str) -> tuple[str, dict]:
    if not isinstance(relative, str) or Path(relative).is_absolute() or ".." in Path(relative).parts:
        raise ValueError(f"SAS 参考路径必须位于参考库内：{relative}")
    path = TEMPLATE_ROOT / relative
    if not path.resolve().is_relative_to(TEMPLATE_ROOT.resolve()):
        raise ValueError(f"SAS 参考路径超出参考库：{relative}")
    try:
        source = path.read_bytes()
        text = source.decode("utf-8")
    except OSError as exc:
        raise ValueError(f"缺少 SAS table 参考文件：{relative}") from exc
    if not text.strip():
        raise ValueError(f"SAS table 参考文件为空：{relative}")
    return text, {"path": "references/sas/" + relative,
                  "sha256": hashlib.sha256(source).hexdigest()}


def load_reference_catalog() -> tuple[dict, dict]:
    source, metadata = _reference_file("catalog.yaml")
    try:
        catalog = yaml.safe_load(source)
        if not isinstance(catalog, dict) or catalog.get("version") != 1:
            raise ValueError("version 必须为 1")
        if not isinstance(catalog.get("common"), list) or not catalog["common"]:
            raise ValueError("common 必须为非空路径列表")
        paths = [catalog["compatibility"], *catalog["common"]]
        if not isinstance(catalog.get("templates"), dict) or not catalog["templates"]:
            raise ValueError("templates 必须为非空模板字典")
        for name, entry in catalog["templates"].items():
            if not isinstance(entry, dict) or not isinstance(entry.get("file"), str):
                raise ValueError(f"模板 {name} 缺少 file")
            if not isinstance(entry.get("includes", []), list):
                raise ValueError(f"模板 {name} 的 includes 必须为路径列表")
            paths += [entry["file"], *entry.get("includes", [])]
        routes = catalog["routing"]
        route_ids = [routes["demography"], routes["efficacy"],
                     *[routes["safety"][name] for name in ["ae_summary", "ae_terms", "continuous"]]]
        if any(value is not None and value not in catalog["templates"] for value in route_ids):
            raise ValueError("routing 引用了不存在的模板 ID")
        for algorithm in catalog.get("algorithms", []):
            re.compile(algorithm["match_note"], re.I)
            if not isinstance(algorithm["guidance"], str):
                raise ValueError("算法 guidance 必须为文字")
            paths.append(algorithm["file"])
        if any(not isinstance(path, str) or not path for path in paths):
            raise ValueError("所有参考文件路径必须为非空字符串")
    except (yaml.YAMLError, KeyError, TypeError, AttributeError, re.error, ValueError) as exc:
        raise ValueError(f"SAS 参考清单 catalog.yaml 无效：{exc}") from exc
    return catalog, metadata


def list_table_templates() -> dict[str, str]:
    catalog, _ = load_reference_catalog()
    return {name: entry["file"] for name, entry in catalog["templates"].items()}


def load_compatibility_reference() -> tuple[str, dict]:
    catalog, _ = load_reference_catalog()
    return _reference_file(catalog["compatibility"])


def select_table_template(context: dict, catalog: dict | None = None) -> tuple[str | None, str | None]:
    """Use the Tracker category first, with table sources as a fallback."""
    catalog = catalog if catalog is not None else load_reference_catalog()[0]
    routes = catalog["routing"]
    tracker = {header_key(k): v for k, v in (context.get("tracker") or {}).items()}
    category = CATEGORY_ALIASES.get(str(tracker.get("category") or context.get("category")).strip().lower())
    source = str(tracker.get("source") or tracker.get("source data") or tracker.get("datasets") or "")
    if not source:
        source = " ".join(str(dataset.get("path") or dataset.get("schema", {}).get("file") or "") for dataset in context.get("datasets", []))
    domains = set(re.findall(r"\bAD[A-Z0-9_]+\b", source.upper())) - {"ADAM"}
    shell = context.get("shell") or {}
    description = json.dumps({"title": shell.get("title"), "table": shell.get("table"),
                              "summary": (context.get("annotation") or {}).get("table_summary"),
                              "tracker": tracker}, ensure_ascii=False)
    if category is None:
        if domains & {"ADAE", "ADLB", "ADVS", "ADEG", "ADEX", "ADEXSUM", "ADFT"}:
            category = "safety"
        elif domains & {"ADADAS", "ADQS", "ADRS", "ADTTE"}:
            category = "efficacy"
        elif domains == {"ADSL"}:
            category = "demography"
    if "ADTTE" in domains or re.search(r"\bTTDE\b|Kaplan.?Meier", description, re.I):
        return category, None  # Survival analysis is not ordinary quantile analysis.
    if category == "demography":
        return category, routes["demography"]
    if category == "safety":
        if "ADAE" in domains or re.search(r"\bTEAE\b|adverse events", description, re.I):
            hierarchy = re.search(r"preferred term|system organ class|\bSOC\b|\bPT\b", description, re.I)
            return category, routes["safety"]["ae_terms" if hierarchy else "ae_summary"]
        if domains & {"ADLB", "ADVS", "ADEG", "ADFT", "ADRS"} or re.search(r"Mean\s*\(SD\)|change from baseline", description, re.I):
            return category, routes["safety"]["continuous"]
    if category == "efficacy" and not re.search(r"\bMMRM\b|\bANCOVA\b|\bCMH\b|MIANALYZE", description, re.I):
        return category, routes["efficacy"]
    return category, None


def validate_table_template_assets() -> dict:
    catalog, _ = load_reference_catalog()
    paths = {"catalog.yaml", catalog["compatibility"], *catalog["common"]}
    for entry in catalog["templates"].values():
        paths.update([entry["file"], *entry.get("includes", [])])
    paths.update(entry["file"] for entry in catalog.get("algorithms", []))
    for relative in paths:
        _reference_file(relative)
    return {"source": "builtin", "templates": len(catalog["templates"]), "files": len(paths)}


def load_table_reference(context: dict) -> tuple[str, dict]:
    catalog, catalog_metadata = load_reference_catalog()
    category, template = select_table_template(context, catalog)
    paths = list(catalog["common"])
    if template:
        entry = catalog["templates"][template]
        paths += [*entry.get("includes", []), entry["file"]]
    sections, files = [], [catalog_metadata]
    for relative in dict.fromkeys(paths):
        text, metadata = _reference_file(relative)
        for marker in ["/*__COMMON_MACROS__*/", "/*__LONGITUDINAL_MACROS__*/"]:
            text = text.replace(marker, "/* Inline the required macro definitions shown above. */")
        sections.append(f"### {relative}\n" + (f"```sas\n{text}\n```" if Path(relative).suffix.lower() == ".sas" else text))
        files.append(metadata)
    text = "<sas_table_reference>\n" + "\n\n".join(sections) + "\n</sas_table_reference>"
    note = programming_note(context.get("tracker"))
    for algorithm in catalog.get("algorithms", []):
        if re.search(algorithm["match_note"], note, re.I):
            source, metadata = _reference_file(algorithm["file"])
            text += f"\n<verified_algorithm_reference>\n{algorithm['guidance']}\n{source}\n</verified_algorithm_reference>"
            files.append({**metadata, "role": "algorithm_only"})
    return text, {"source": "builtin", "category": category or "common", "template": template, "files": files}
