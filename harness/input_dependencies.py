"""Compare verified frozen columns locally, retaining no values or per-column hashes."""
from __future__ import annotations

from itertools import zip_longest
import re

from .common import HarnessError, canonical, file_hash
from .snapshots import snapshot_root


def dependency_errors(spec, schemas):
    analysis = spec.get("analysis", {})
    if "input_variables" not in analysis:
        return []
    mapping = analysis["input_variables"]
    names = analysis.get("datasets")
    if (not isinstance(mapping, dict) or not isinstance(names, list)
            or not all(isinstance(n, str) for n in names) or set(mapping) != set(names)):
        return ["analysis.input_variables 必须逐个列明 analysis.datasets 的全部依赖变量。"]
    # Also cover join/filter variables in QC rules, nested conditions and free-form methods.
    # If shared names are ambiguous, require coverage in each relevant dataset.
    body = {**spec, "analysis": {k: v for k, v in analysis.items() if k != "input_variables"}}
    tokens = set(re.findall(r"[A-Za-z_]\w*", canonical(body).upper()))
    errors = []
    for name, fields in mapping.items():
        known = {f["name"] for f in schemas.get(name, {}).get("variables", [])}
        if (not isinstance(fields, list) or not fields or not all(isinstance(f, str) and f in known for f in fields)
                or len(set(fields)) != len(fields)):
            errors.append(f"{name} 依赖必须是实际变量名组成的非空、不重复数组。")
            continue
        missing = sorted(f for f in known if f.upper() in tokens and f not in fields)
        if missing:
            errors.append(f"{name} 依赖未覆盖标注引用的变量：" + ", ".join(missing))
    return errors


def _compare_columns(project, before, after, old, new):
    import pyreadstat
    from .materials import dataset_reader

    def chunks(snapshot, schema):
        path = snapshot_root(project) / snapshot / "data" / schema["file"]
        if (path.resolve() != path or not path.is_file()
                or file_hash(path) != schema["source_sha256"]):
            raise HarnessError("SNAPSHOT_CHANGED", "变量比较所需的冻结数据已变化。")
        return pyreadstat.read_file_in_chunks(dataset_reader(path), str(path), chunksize=20000,
                                              output_format="pandas", disable_datetime_conversion=True)

    def structure(dataset):
        return [(f["name"], f.get("label"), f.get("format"), f.get("type")) for f in dataset["variables"]]

    if (structure(old) != structure(new) or old["file"] != new["file"]
            or old.get("sas_member") != new.get("sas_member") or old["row_count"] != new["row_count"]):
        return None
    changed, count = set(), 0
    for left, right in zip_longest(chunks(before, old), chunks(after, new)):
        if left is None or right is None:
            return None
        a, b = left[0], right[0]
        if (a.empty or a.shape != b.shape or list(a) != list(b)
                or set(a) != {v["name"] for v in old["variables"]}):
            return None
        count += len(a)
        changed.update(k for k in a if k not in changed and not a[k].equals(b[k]))
    if (new["row_count"] is not None and count != new["row_count"]) or not count:
        return None
    return sorted(changed)


def changed_variables(project, task, incoming, snapshot, cache):
    result = {}
    for name, new in incoming["schemas"].items():
        old = task["payload"]["schemas"].get(name)
        if not old or old["source_sha256"] == new["source_sha256"]:
            continue
        key = (task["snapshot"], name)
        if key not in cache:
            cache[key] = _compare_columns(project, task["snapshot"], snapshot, old, new)
        result[name] = cache[key]
    return result


def can_retain_approval(task, incoming, components, changed):
    if components != ["datasets"] or not task.get("approved_at") or not changed:
        return False
    spec = task["spec"]
    mapping = spec["analysis"].get("input_variables")
    if not mapping or dependency_errors(spec, incoming["schemas"]):
        return False
    # An incomplete comparison always falls back to full review.
    return all(fields is not None and not set(fields).intersection(mapping.get(name, ()))
               for name, fields in changed.items())
