"""Parse a Define-XML (2.0 / 2.1) file into prompt-ready dataset metadata.

提取内容（比 dataset_schema 多出的部分）：
- 变量标签之外的 Origin（来源类型：Collected/Derived/Predecessor/Assigned）；
- ItemRef.MethodOID 指向的 MethodDef 推导规则（如 ANL01FL/ABLFL 的精确逻辑）；
- CodeList 受控术语取值与 Decode 译文；
- def:ValueListDef / def:WhereClauseDef 参数级元数据（BDS 类数据集核心规则）；
- def:CommentOID 指向的 CommentDef 注释。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

DEFAULT_ODM_NS = "http://www.cdisc.org/ns/odm/v1.3"
DEF_NAMESPACES = (
    "http://www.cdisc.org/ns/def/v2.1",
    "http://www.cdisc.org/ns/def/v2.0",
)


def _split_tag(tag: str) -> tuple[str, str]:
    if tag.startswith("{") and "}" in tag:
        uri, local = tag[1:].split("}", 1)
        return uri, local
    return "", tag


def _detect_namespaces(xml_path: Path, root: ET.Element) -> tuple[str, str]:
    """Detect the actual ODM and Define-XML namespaces (compatible with Define 2.0 / 2.1)."""
    odm_ns, _ = _split_tag(root.tag)
    if not odm_ns:
        odm_ns = DEFAULT_ODM_NS

    seen_uris: set[str] = set()
    try:
        for _event, (_prefix, uri) in ET.iterparse(xml_path, events=("start-ns",)):
            if uri:
                seen_uris.add(uri)
    except ET.ParseError:
        pass

    # Also inspect parsed element tags and attributes in case start-ns wasn't available.
    for elem in root.iter():
        uri, _ = _split_tag(elem.tag)
        if uri:
            seen_uris.add(uri)
        for attr_name in elem.attrib:
            attr_uri, _ = _split_tag(attr_name)
            if attr_uri:
                seen_uris.add(attr_uri)

    for candidate in DEF_NAMESPACES:
        if candidate in seen_uris:
            return odm_ns, candidate
    for uri in sorted(seen_uris):
        if "/ns/def/" in uri:
            return odm_ns, uri
    return odm_ns, DEF_NAMESPACES[0]


def _detect_def_ns(root: ET.Element) -> str:
    """Detect the def namespace from an already-parsed root element."""
    seen_uris: set[str] = set()
    for elem in root.iter():
        uri, _ = _split_tag(elem.tag)
        if uri:
            seen_uris.add(uri)
        for attr_name in elem.attrib:
            attr_uri, _ = _split_tag(attr_name)
            if attr_uri:
                seen_uris.add(attr_uri)
    for candidate in DEF_NAMESPACES:
        if candidate in seen_uris:
            return candidate
    for uri in sorted(seen_uris):
        if "/ns/def/" in uri:
            return uri
    return DEF_NAMESPACES[0]


def _translated_text(element: ET.Element | None, odm_ns: str = DEFAULT_ODM_NS) -> str:
    """Extract Description/TranslatedText or Decode/TranslatedText."""
    if element is None:
        return ""
    ns = lambda tag: f"{{{odm_ns}}}{tag}"
    node = element.find(f"{ns('Description')}/{ns('TranslatedText')}")
    if node is None:
        node = element.find(f"{ns('Decode')}/{ns('TranslatedText')}")
    if node is None or node.text is None:
        return ""
    return " ".join(node.text.split())


def _parse_origin(item: ET.Element, def_ns: str, odm_ns: str) -> dict[str, str]:
    origin_node = item.find(f"{{{def_ns}}}Origin")
    if origin_node is None:
        return {}
    origin = {
        "type": origin_node.get("Type", ""),
        "source": origin_node.get("Source", ""),
    }
    origin_text = _translated_text(origin_node, odm_ns)
    if origin_text:
        origin["text"] = origin_text
    return origin


def _parse_where_clauses(
    metadata: ET.Element,
    def_ns: str,
    odm_ns: str,
    item_names_by_oid: dict[str, str],
) -> dict[str, list[dict[str, Any]]]:
    """Parse def:WhereClauseDef into human- and agent-readable predicate lists."""
    ns = lambda tag: f"{{{odm_ns}}}{tag}"
    D = lambda tag: f"{{{def_ns}}}{tag}"
    clauses: dict[str, list[dict[str, Any]]] = {}
    for wc in metadata.findall(D("WhereClauseDef")):
        oid = wc.get("OID", "")
        checks: list[dict[str, Any]] = []
        for rc in wc.findall(ns("RangeCheck")):
            item_oid = rc.get(D("ItemOID"), "") or rc.get("ItemOID", "")
            comparator = rc.get("Comparator", "")
            values = [
                " ".join((cv.text or "").split())
                for cv in rc.findall(ns("CheckValue"))
            ]
            checks.append(
                {
                    "item_oid": item_oid,
                    "variable": item_names_by_oid.get(item_oid, item_oid),
                    "comparator": comparator,
                    "values": values,
                }
            )
        if oid:
            clauses[oid] = checks
    return clauses


def parse_define(xml_path: str | Path) -> dict[str, Any]:
    """Parse define.xml (2.0 / 2.1), including CodeList Decodes and ValueListDef."""
    path = Path(xml_path).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"define.xml 不存在：{path}")

    tree = ET.parse(path)
    root = tree.getroot()
    if not root.tag.endswith("ODM"):
        raise ValueError(f"{path} 不是 Define-XML（根元素应为 ODM）：{root.tag}")
    odm_ns, def_ns = _detect_namespaces(path, root)

    def N(tag: str) -> str:  # noqa: N802
        return f"{{{odm_ns}}}{tag}"

    def D(tag: str) -> str:  # noqa: N802
        return f"{{{def_ns}}}{tag}"

    versions = root.findall(f".//{N('MetaDataVersion')}")
    metadata = versions[0] if versions else None
    if metadata is None:
        raise ValueError(f"{path} 中缺少 MetaDataVersion")

    warnings = []
    if len(versions) > 1:
        warnings.append(f"Define 有 {len(versions)} 个 MetaDataVersion，当前使用首个 {metadata.get('OID', '')}。")
    # ---- CodeList：OID → coded values & decode pairs ----
    codelists: dict[str, list[str]] = {}
    codelist_items: dict[str, list[dict[str, str]]] = {}
    for codelist in metadata.findall(N("CodeList")):
        oid = codelist.get("OID", "")
        values: list[str] = []
        items: list[dict[str, str]] = []
        for item in list(codelist):
            local = _split_tag(item.tag)[1]
            if local in {"CodeListItem", "EnumeratedItem"}:
                code = item.get("CodedValue", "")
                values.append(code)
                decode = _translated_text(item, odm_ns) if local == "CodeListItem" else ""
                entry = {"code": code}
                if decode and decode != code:
                    entry["decode"] = decode
                items.append(entry)
        codelists[oid] = values
        codelist_items[oid] = items

    # ---- MethodDef / CommentDef：OID → 文本 ----
    methods = {
        m.get("OID", ""): _translated_text(m, odm_ns)
        for m in metadata.findall(N("MethodDef"))
    }
    comments = {
        c.get("OID", ""): _translated_text(c, odm_ns)
        for c in metadata.findall(D("CommentDef"))
    }

    # ---- ItemDef：OID → 变量定义 ----
    item_defs: dict[str, dict[str, Any]] = {}
    item_names_by_oid: dict[str, str] = {}
    item_value_list_refs: dict[str, str] = {}
    for item in metadata.findall(N("ItemDef")):
        oid = item.get("OID", "")
        name = item.get("Name", "")
        item_names_by_oid[oid] = name
        origin = _parse_origin(item, def_ns, odm_ns)
        codelist_ref = item.find(N("CodeListRef"))
        codelist_oid = codelist_ref.get("CodeListOID", "") if codelist_ref is not None else ""
        vl_ref = item.find(D("ValueListRef"))
        if vl_ref is not None and vl_ref.get("ValueListOID"):
            item_value_list_refs[oid] = vl_ref.get("ValueListOID", "")
        comment_oid = item.get(D("CommentOID"))
        definition: dict[str, Any] = {
            "name": name,
            "label": _translated_text(item, odm_ns),
            "data_type": item.get("DataType", ""),
            "length": item.get("Length", ""),
            "significant_digits": item.get("SignificantDigits", ""),
            "origin": origin,
            "codelist_values": codelists.get(codelist_oid, []),
            "comment": comments.get(comment_oid, "") if comment_oid else "",
        }
        decoded_items = codelist_items.get(codelist_oid, [])
        if any("decode" in entry for entry in decoded_items):
            definition["codelist_items"] = decoded_items
        item_defs[oid] = definition

    # ---- WhereClauseDef & ValueListDef（参数级元数据）----
    where_clauses = _parse_where_clauses(metadata, def_ns, odm_ns, item_names_by_oid)
    value_lists: dict[str, list[dict[str, Any]]] = {}
    for vl in metadata.findall(D("ValueListDef")):
        vl_oid = vl.get("OID", "")
        entries: list[dict[str, Any]] = []
        for item_ref in vl.findall(N("ItemRef")):
            ref_oid = item_ref.get("ItemOID", "")
            base = item_defs.get(ref_oid, {})
            wc_oids = [
                wc_ref.get("WhereClauseOID", "")
                for wc_ref in item_ref.findall(D("WhereClauseRef"))
                if wc_ref.get("WhereClauseOID")
            ]
            where_checks: list[dict[str, Any]] = []
            for wc_oid in wc_oids:
                where_checks.extend(where_clauses.get(wc_oid, []))
            method_oid = item_ref.get("MethodOID")
            entry: dict[str, Any] = {
                "oid": ref_oid,
                "where": where_checks,
            }
            if base.get("name"):
                entry["name"] = base["name"]
            if base.get("label"):
                entry["label"] = base["label"]
            if base.get("data_type"):
                entry["data_type"] = base["data_type"]
            if base.get("significant_digits"):
                entry["significant_digits"] = base["significant_digits"]
            if base.get("origin"):
                entry["origin"] = base["origin"]
            if base.get("codelist_values"):
                entry["codelist_values"] = base["codelist_values"]
            if base.get("codelist_items"):
                entry["codelist_items"] = base["codelist_items"]
            if method_oid and methods.get(method_oid):
                entry["derivation"] = methods[method_oid]
            if base.get("comment"):
                entry["comment"] = base["comment"]
            entries.append(entry)
        if vl_oid:
            value_lists[vl_oid] = entries

    # ---- ItemGroupDef（数据集）----
    datasets: list[dict[str, Any]] = []
    for group in metadata.findall(N("ItemGroupDef")):
        comment_oid = group.get(D("CommentOID"))
        class_node = group.find(D("Class"))
        variables = []
        for item_ref in group.findall(N("ItemRef")):
            item_oid = item_ref.get("ItemOID", "")
            definition = dict(item_defs.get(item_oid, {"name": item_oid}))
            definition["oid"] = item_oid
            definition["mandatory"] = item_ref.get("Mandatory", "")
            if item_ref.get("KeySequence"):
                definition["key_sequence"] = item_ref.get("KeySequence")
            method_oid = item_ref.get("MethodOID")
            if method_oid and methods.get(method_oid):
                definition["derivation"] = methods[method_oid]
            vl_oid = item_value_list_refs.get(item_oid)
            if vl_oid and value_lists.get(vl_oid):
                definition["value_level_metadata"] = value_lists[vl_oid]
            variables.append(definition)
        datasets.append(
            {
                "oid": group.get("OID", ""),
                "name": group.get("Name", ""),
                "label": _translated_text(group, odm_ns),
                "purpose": group.get("Purpose", ""),
                "structure": group.get(D("Structure"), ""),
                "class": class_node.get("Name", "") if class_node is not None else group.get(D("Class"), ""),
                "comment": comments.get(comment_oid, "") if comment_oid else "",
                "variables": variables,
            }
        )

    for attribute, registry in (("ItemOID", item_defs), ("MethodOID", methods), ("CodeListOID", codelists),
                                ("WhereClauseOID", where_clauses), ("ValueListOID", value_lists)):
        refs = (node.get(attribute) or node.get(D(attribute)) for node in metadata.iter())
        missing = sorted({ref for ref in refs if ref and ref not in registry})
        if missing:
            warnings.append(f"Define 中 {len(missing)} 个 {attribute} 引用未解析：" + ", ".join(missing[:10]))

    return {
        **({"warnings": warnings} if warnings else {}),
        "define_file": str(path),
        "define_namespace": def_ns,
        "metadata_version_oid": metadata.get("OID", ""),
        "creation_date_time": root.get("CreationDateTime", ""),
        "dataset_count": len(datasets),
        "datasets": datasets,
    }
