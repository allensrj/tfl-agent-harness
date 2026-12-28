"""Small, non-executable statistical contract. No input rows or keys are returned."""
import re
from collections import Counter, defaultdict
from decimal import Decimal
from graphlib import CycleError, TopologicalSorter
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .common import HarnessError, canonical
from .materials import dataset_reader
from .row_definitions import shell_rows_with_ids
from .reused.row_labels import clean_label, normalize_row_label
from .reused.statistical_checks import SUBJECT_PERCENT, as_count, check_percentage


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Cohort(StrictModel):
    dataset: str
    within: str | None = None
    event_key: list[str] = Field(default_factory=list, max_length=8)
    population_scope: Literal["table", "subset", "independent"] = "table"
    treatment_scope: Literal["table", "independent"] = "table"
    # Filters are conjunctive. Treatment is a union across columns and doses.
    filters: dict[str, list[str | int | float]] = Field(default_factory=dict)
    case_insensitive_filters: list[str] = Field(default_factory=list)
    nonmissing: list[str] = Field(default_factory=list)
    treatment_variables: list[str] = Field(default_factory=list)
    treatment_values: list[str | int | float] = Field(default_factory=list)

    @model_validator(mode="after")
    def complete(self):
        if len(set(self.event_key)) != len(self.event_key) or any(not k.strip() for k in self.event_key):
            raise ValueError("event_key 需要不重复的非空字段名。")
        if bool(self.treatment_variables) != bool(self.treatment_values) or not all(self.filters.values()):
            raise ValueError("治疗变量和值须同时指定，filters 不允许空列表。")
        for key in self.case_insensitive_filters:
            if key not in self.filters or not all(isinstance(v, str) for v in self.filters[key]):
                raise ValueError("case_insensitive_filters 只能列出 filters 中取值为字符串的字段。")
        return self


class Cell(StrictModel):
    section: str = "primary"
    column: int = Field(ge=1)
    # No row_id means a displayed header.
    row_id: str | None = None
    preceding_labels: list[str] = Field(default_factory=list, max_length=8)
    format: Literal["header_n", "blank", "count_only", "event_count", "n_pct", "n_pct_events"]
    numerator: str | None = None
    denominator_ref: str | None = None

    @model_validator(mode="after")
    def complete(self):
        if self.format == "header_n":
            ok = self.row_id is None and not self.preceding_labels and self.denominator_ref and self.numerator is None
        elif self.format == "blank":
            ok = self.row_id and self.numerator is None and self.denominator_ref is None
        else:
            ok = self.row_id and self.numerator and ((self.format in {"count_only", "event_count"}) == (self.denominator_ref is None))
        if not ok or any(not label.strip() for label in self.preceding_labels):
            raise ValueError("请核对单元格类型、row_id、numerator 和 denominator_ref。")
        return self


class Category(StrictModel):
    """Every eligible nonblank category must occur in the indicated stub."""
    section: str = "primary"
    cohort: str
    variable: str
    stub: int = Field(default=1, ge=1)
    column: int | None = Field(default=None, ge=1)
    min_percent: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    denominator_ref: str | None = None
    # Match a composite heading such as "Analyte / unit" from declared columns.
    label_variables: list[str] = Field(default_factory=list, max_length=5)
    separator: str = " / "
    # Optional mapping from raw source code -> displayed stub label (e.g. {"F": "Female"}).
    label_map: dict[str, str] = Field(default_factory=dict, max_length=256)


class Records(StrictModel):
    """Exact multiset of source projections. Columns are absolute and one-based."""
    section: str = "primary"
    cohort: str
    variables: list[str] = Field(min_length=1, max_length=32)
    columns: list[int] = Field(min_length=1, max_length=32)
    carry: list[int] = Field(default_factory=list)
    detail_column: int | None = Field(default=None, ge=1)
    distinct: bool = False

    @model_validator(mode="after")
    def complete(self):
        if (len(self.variables) != len(self.columns) or min(self.columns) < 1
                or len(set(self.columns)) != len(self.columns) or set(self.carry) - set(self.columns)
                or self.detail_column in self.carry):
            raise ValueError("记录核验须逐一对应源变量和展示列，续行列不得作为明细判据。")
        return self


class RuleSet(StrictModel):
    cohorts: dict[str, Cohort] = Field(default_factory=dict, max_length=128)
    cells: list[Cell] = Field(default_factory=list, max_length=2000)
    records: list[Records] = Field(default_factory=list, max_length=32)
    categories: list[Category] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def dependencies(self):
        # Serialization sorts JSON keys. Cohort semantics must not depend on insertion order.
        if any(r.cohort not in self.cohorts for r in self.records):
            raise ValueError("记录核验须引用有效人群。")
        if not self.cells and not self.categories and not self.records:
            raise ValueError("独立核验至少需要一个单元格、动态分类或记录投影。")
        for category in self.categories:
            if (category.cohort not in self.cohorts or not category.variable.strip()
                    or (category.min_percent is None) != (category.denominator_ref is None)
                    or category.denominator_ref is not None and category.denominator_ref not in self.cohorts):
                raise ValueError("动态分类须引用有效人群，min_percent 与 denominator_ref 须成对指定。")
        graph = {}
        for name, cohort in self.cohorts.items():
            if not name.strip() or cohort.within is not None and cohort.within not in self.cohorts:
                raise ValueError(f"人群 {name} 的名称或 within 引用无效。")
            graph[name] = () if cohort.within is None else (cohort.within,)
        try:
            order = list(TopologicalSorter(graph).static_order())
        except CycleError as exc:
            raise ValueError("独立核验人群不能循环引用。") from exc
        self.cohorts = {k: self.cohorts[k] for k in order}
        return self


def check_review_dependencies(before, after):
    rules = before["analysis"].get("qc_rules")
    if not rules:
        return

    def binding(spec):
        analysis = spec["analysis"]
        pop, trt = analysis["population"], analysis["treatment"]
        # Some multi-row edits cannot be projected unambiguously onto the single
        # analysis field. Include the actual source conditions but ignore prose.
        return {"population": (pop["dataset"], pop.get("variable"),
                               frozenset(map(canonical, pop.get("values") or []))),
                "treatment": (trt["dataset"], trt["variable"]), "subject_key": analysis["subject_key"],
                "row_definitions": [(r.get("row_id"), r.get("row_kind"), r.get("variables"), r.get("condition"))
                                    for r in spec.get("row_definitions", [])],
                **{k: analysis.get(k) for k in ("count_unit", "denominator", "total_rule", "datasets")},
                "filter_variables": [(r["dataset"], r["variable"], r.get("condition"))
                                     for r in spec.get("filter_variables", [])],
                "column_variables": [(r["dataset"], r["variable"]) for r in spec.get("column_variables", [])]}

    old, new = binding(before), binding(after)
    changed = [key for key in old if old[key] != new[key]]
    if changed and rules.get("cohorts"):
        raise HarnessError("QC_RULE_CONFLICT", f"修改 {', '.join(changed)} 后须退回更新独立核验规则，"
                           f"重新送审。请核对人群 {', '.join(rules['cohorts'])}。")


def _validate_population(rules, population):
    variable = population.get("variable")
    if not variable:
        return
    allowed = {_scalar(v) for v in population["values"]}
    bound = set()
    for name, cohort in rules.cohorts.items():
        if cohort.population_scope == "independent":
            continue
        direct = cohort.dataset == population["dataset"] and variable in cohort.filters
        if direct:
            values = {_scalar(v) for v in cohort.filters[variable]}
            complies = values <= allowed if cohort.population_scope == "subset" else values == allowed
        else:
            complies = cohort.within in bound
        if not complies:
            raise HarnessError("QC_RULE_CONFLICT", f"独立核验人群 {name} 与表级人群 {variable} 不一致。"
                               "请同步 filters 或通过 within 继承。另有口径时显式声明 population_scope。")
        bound.add(name)


def _define_codelist_pairs(payload, dataset, variable):
    """Return (code, decode) pairs where decode differs from code from Define or schema metadata."""
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    define = payload.get("define") or {}
    for ds in define.get("datasets", ()) if isinstance(define, dict) else ():
        if str(ds.get("name") or "").upper() != dataset.upper():
            continue
        for var in ds.get("variables", ()):
            if str(var.get("name") or "").upper() != variable.upper():
                continue
            for item in var.get("codelist_items", ()):
                code = str(item.get("code") or "").strip()
                decode = str(item.get("decode") or "").strip()
                if code and decode and normalize_row_label(code) != normalize_row_label(decode):
                    pair = (code, decode)
                    if pair not in seen:
                        seen.add(pair)
                        pairs.append(pair)
    schema = (payload.get("schemas") or {}).get(dataset) or {}
    for var in schema.get("variables", ()):
        if str(var.get("name") or "").upper() != variable.upper():
            continue
        for item in var.get("codelist_items", ()):
            code = str(item.get("code") or "").strip()
            decode = str(item.get("decode") or "").strip()
            if code and decode and normalize_row_label(code) != normalize_row_label(decode):
                pair = (code, decode)
                if pair not in seen:
                    seen.add(pair)
                    pairs.append(pair)
    return pairs


def _header_n_span_keys(table, stubs, width):
    """Map 1-based data column index -> spanning N= header key when colspan > 1."""
    spans = table.get("header_spans") or []
    mapping: dict[int, tuple[int, int, int]] = {}
    for col in range(1, width + 1):
        abs_col = stubs + col - 1
        candidates = []
        for span in spans:
            sc = int(span.get("col", 0))
            cs = int(span.get("colspan", 1))
            if cs <= 1 or not (sc <= abs_col < sc + cs):
                continue
            sr = int(span.get("row", 0))
            text = str(span.get("text") or "")
            if re.search(r"\bN\s*=", text, re.I):
                candidates.append((sr, sc, cs))
        if candidates:
            mapping[col] = max(candidates, key=lambda item: (item[0], -item[2]))
    return mapping


def rules_for(spec, payload):
    raw = spec["analysis"].get("qc_rules")
    if raw is None:
        return None
    try:
        rules = RuleSet.model_validate(raw)
    except ValidationError as e:
        raise HarnessError("QC_RULE_INVALID", "独立核验规则格式错误。", errors=e.errors(
            include_input=False, include_context=False, include_url=False)) from e
    analysis = spec["analysis"]
    from .treatment import classify_treatment_variable
    _validate_population(rules, analysis.get("population", {}))
    treatment = analysis.get("treatment", {})
    known = set(rules.cohorts)
    for name, cohort in rules.cohorts.items():
        if cohort.dataset not in analysis["datasets"]:
            raise HarnessError("QC_RULE_INVALID", f"{name} 必须引用已声明的数据集。")
        if cohort.treatment_scope == "table" and cohort.dataset == treatment.get("dataset"):
            fields = set(cohort.treatment_variables) | {k for k in cohort.filters if classify_treatment_variable(k)}
            if fields and treatment["variable"] not in fields:
                raise HarnessError("QC_RULE_CONFLICT", f"{name} 的治疗字段与表级治疗变量 {treatment['variable']} 不一致。"
                                   "请同步规则，独立口径请声明 treatment_scope。")
        variables = {v["name"]: v for v in payload["schemas"][cohort.dataset]["variables"]}
        if cohort.event_key == [analysis["subject_key"]]:
            raise HarnessError("QC_RULE_INVALID", f"{name} 的 event_key 仅含受试者键，须指定事件区分字段。")
        missing = {analysis["subject_key"], *cohort.filters, *cohort.nonmissing,
                   *cohort.treatment_variables, *cohort.event_key} - variables.keys()
        if missing:
            raise HarnessError("QC_RULE_INVALID", f"{name} 缺少变量 {sorted(missing)}。")
        for key in cohort.case_insensitive_filters:
            if (key == analysis["subject_key"] or key in cohort.event_key
                    or variables[key].get("type") not in (None, "string", "character", "char", "str", "text")):
                raise HarnessError("QC_RULE_INVALID", f"{name} 的 {key} 必须是非键字符型筛选字段。")
    table = payload["shell"]["table"]
    stubs = int(table.get("row_label_columns") or 1)
    width = table["column_count"] - stubs
    shell_rows = shell_rows_with_ids(payload["shell"])
    rows = {r["row_id"] for r in shell_rows}
    template_preceding = [
        " / ".join(filter(None, (normalize_row_label(x) for x in r["raw_row_labels"])))
        for r in shell_rows
    ]
    n_span_keys = _header_n_span_keys(table, stubs, width)
    seen = set()
    row_numerators: dict[tuple[str, str, tuple[str, ...], str], int] = {}
    header_denoms: dict[tuple[str, str], tuple[int, tuple[int, int, int] | None]] = {}
    for cell in rules.cells:
        norm_prefix = tuple(map(normalize_row_label, cell.preceding_labels))
        key = cell.section, cell.row_id, cell.column, norm_prefix
        refs = {cell.numerator, cell.denominator_ref} - {None}
        if (key in seen or cell.column > width or refs - known or
                cell.row_id is not None and cell.row_id not in rows):
            raise HarnessError("QC_RULE_INVALID", f"无效或重复的独立核验位置或人群 {key}。")
        seen.add(key)
        if cell.format == "header_n":
            denom_key = (cell.section, cell.denominator_ref)
            span_key = n_span_keys.get(cell.column)
            prev = header_denoms.get(denom_key)
            if prev is not None:
                prev_col, prev_span = prev
                if prev_col != cell.column and (span_key is None or span_key != prev_span):
                    raise HarnessError(
                        "QC_RULE_INVALID",
                        f"独立核验 {cell.section} 表头第 {prev_col} 与 {cell.column} 列是非跨列分母，"
                        f"不能共用 denominator_ref='{cell.denominator_ref}'；请为各治疗列分别声明人群。",
                    )
            else:
                header_denoms[denom_key] = (cell.column, span_key)
        elif cell.format != "blank" and cell.row_id is not None and cell.numerator:
            num_key = (cell.section, cell.row_id, norm_prefix, cell.numerator)
            prev_col = row_numerators.get(num_key)
            if prev_col is not None and prev_col != cell.column:
                raise HarnessError(
                    "QC_RULE_INVALID",
                    f"独立核验 {cell.section} {cell.row_id} 第 {prev_col} 与 {cell.column} 列不能共用同一 numerator='{cell.numerator}'；"
                    "qc_rules 不会自动按列切片，请为不同治疗列分别声明对应人群。",
                )
            row_numerators[num_key] = cell.column
        if norm_prefix:
            prefix_list = list(norm_prefix)
            matches = sum(
                1 for i in range(len(prefix_list), len(template_preceding) + 1)
                if template_preceding[i - len(prefix_list):i] == prefix_list
            )
            if matches > 1:
                raise HarnessError(
                    "QC_RULE_INVALID",
                    f"独立核验 {cell.section} {cell.row_id or '表头'} 的 preceding_labels={list(cell.preceding_labels)} "
                    f"在 Shell 模板中重复出现 {matches} 次，无法唯一定位；请提供更长且唯一的前置标签链。",
                )
    for category in rules.categories:
        dataset = rules.cohorts[category.cohort].dataset
        var_map = {v["name"]: v for v in payload["schemas"][dataset]["variables"]}
        variables = set(var_map)
        if (category.variable not in variables or category.variable == analysis["subject_key"]
                or set(category.label_variables) - variables or analysis["subject_key"] in category.label_variables
                or category.stub > stubs
                or (category.column or 0) > width):
            raise HarnessError("QC_RULE_INVALID", f"{dataset} 动态分类变量或列位置无效，请核对 variable、stub 和 column。")
        if not category.label_map and not category.label_variables:
            pairs = _define_codelist_pairs(payload, dataset, category.variable)
            if pairs:
                paired_non_cd = None
                if category.variable.upper().endswith("CD"):
                    base_upper = category.variable[:-2].upper()
                    paired_non_cd = next((name for name in variables if name.upper() == base_upper), None)
                if paired_non_cd:
                    raise HarnessError(
                        "QC_RULE_INVALID",
                        f"{dataset}.{category.variable} 是编码变量且存在对应描述变量 {paired_non_cd}，但未配置 label_map；"
                        f"请改用 {paired_non_cd}、填写 label_map（源编码 -> 展示标签），或改用 cells 核验。",
                    )
                stub_labels = {
                    normalize_row_label(r["raw_row_labels"][category.stub - 1])
                    for r in shell_rows
                    if category.stub - 1 < len(r["raw_row_labels"]) and normalize_row_label(r["raw_row_labels"][category.stub - 1])
                }
                decode_hits = sum(1 for _, dec in pairs if normalize_row_label(dec) in stub_labels)
                code_hits = sum(1 for code, _ in pairs if normalize_row_label(code) in stub_labels)
                if decode_hits >= 2 and code_hits == 0:
                    raise HarnessError(
                        "QC_RULE_INVALID",
                        f"{dataset}.{category.variable} 的取值是编码，但 Shell 标签列使用展示文本（命中 {decode_hits} 个译文、0 个原始编码）；"
                        "请为 categories 配置 label_map（源编码 -> 展示标签），改用描述变量，或改用 cells 核验。",
                    )
    for record in rules.records:
        dataset = rules.cohorts[record.cohort].dataset
        variables = {v["name"] for v in payload["schemas"][dataset]["variables"]}
        if set(record.variables) - variables or max(*record.columns, record.detail_column or 0) > table["column_count"]:
            raise HarnessError("QC_RULE_INVALID", f"{dataset} 记录核验变量或展示列无效。")
    return rules


def _scalar(value):
    if value is None or value != value:
        return None
    return value.strip() if isinstance(value, str) else value


def _filter_key(value, ignore_case):
    value = _scalar(value)
    return value.upper() if ignore_case and isinstance(value, str) else value


def _text(value):
    value = _scalar(value)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return "" if value is None else str(value)


def compute(rules, subject, paths):
    """Read only declared variables in the verified attempt copy, before running agent code."""
    subjects, records = {}, {}
    required = {}
    for rule in rules.cohorts.values():
        required.setdefault(rule.dataset, {subject}).update(
            rule.filters, rule.nonmissing, rule.treatment_variables, rule.event_key)
    groups = {}
    projections = {}
    for idx, record in enumerate(rules.records):
        required[rules.cohorts[record.cohort].dataset].update(record.variables)
        projections["records", idx] = Counter()
    for idx, category in enumerate(rules.categories):
        required[rules.cohorts[category.cohort].dataset].update([category.variable, *category.label_variables])
        groups[idx] = defaultdict(set)
    loaded = None
    for name, rule in rules.cohorts.items():
        # Share one projection for consecutive cohorts without retaining multiple large datasets.
        if loaded != rule.dataset:
            loaded = rule.dataset
            path = paths[loaded]
            fields = required[loaded]
            data, _ = dataset_reader(path)(str(path), usecols=sorted(fields), output_format="dict",
                                           disable_datetime_conversion=True)
            if not fields <= data.keys():
                raise ValueError(f"独立核验 {name} 的数据集缺少必要变量。")
        categories = [(c, groups[j]) for j, c in enumerate(rules.categories) if c.cohort == name]
        records_here = [(r, projections["records", j]) for j, r in enumerate(rules.records) if r.cohort == name]
        ids = set()
        events = 0
        distinct_events = set()
        insensitive = set(rule.case_insensitive_filters)
        filters = {k: {_filter_key(v, k in insensitive) for v in values}
                   for k, values in rule.filters.items()}
        treatment_values = {_scalar(v) for v in rule.treatment_values}
        for i, value in enumerate(data[subject]):
            key = _scalar(value)
            if rule.within and key not in subjects[rule.within]:
                continue
            if any(_filter_key(data[k][i], k in insensitive) not in allowed for k, allowed in filters.items()):
                continue
            if any(_scalar(data[k][i]) in (None, "") for k in rule.nonmissing):
                continue
            if rule.treatment_variables and not any(_scalar(data[k][i]) in treatment_values
                                                    for k in rule.treatment_variables):
                continue
            if key in (None, ""):
                raise ValueError(f"独立核验 {name} 命中的记录存在空受试者键。")
            for record, counter in records_here:
                projection = tuple(_text(data[v][i]) for v in record.variables)
                counter[projection] = 1 if record.distinct else counter[projection] + 1
            for category, levels in categories:
                values = [_text(data[v][i]) for v in [category.variable, *category.label_variables]]
                if values[0] and category.label_map:
                    mapped = category.label_map.get(values[0])
                    if mapped is not None:
                        values[0] = mapped
                label = clean_label(category.separator.join(values)) if values[0] else ""
                if label:
                    levels[label].add(key)
            ids.add(key)
            if rule.event_key:
                seq = tuple(_scalar(data[v][i]) for v in rule.event_key)
                if any(v in (None, "") for v in seq):
                    raise ValueError(f"独立核验 {name} 命中空事件键，请核对 event_key 和 nonmissing。")
                distinct_events.add((key, *seq))
            else:
                events += 1
        subjects[name], records[name] = ids, len(distinct_events) if rule.event_key else events
    for cell in rules.cells:
        if cell.numerator and cell.denominator_ref and not subjects[cell.numerator] <= subjects[cell.denominator_ref]:
            raise ValueError(f"{cell.row_id} 分子人群不属于指定分母。")
    counts = {k: (len(v), records[k]) for k, v in subjects.items()}
    for idx, category in enumerate(rules.categories):
        levels = groups[idx]
        cutoff = Decimal(0)
        if category.denominator_ref is not None:
            denom = subjects[category.denominator_ref]
            if not denom or not subjects[category.cohort] <= denom:
                raise ValueError("动态分类阈值的分母为空或未覆盖分子人群。")
            cutoff = Decimal(str(category.min_percent)) * len(denom)
        # Tuple keys cannot collide with approved cohort names. Do not persist source labels or IDs.
        counts["categories", idx] = {k: len(v) for k, v in levels.items() if len(v)*100 >= cutoff}
    counts.update(projections)
    return counts


def _positions(rules, section, data, columns, shell):
    stubs = int(shell["table"].get("row_label_columns") or 1)
    rows = shell_rows_with_ids(shell)
    # Identical joined text in different columns must not redirect a QC rule.
    labels = [tuple(map(normalize_row_label, r["raw_row_labels"])) for r in rows]
    output = [tuple(map(normalize_row_label, row))
              for row in zip(*(data[c] for c in columns[:stubs]))]
    preceding = [" / ".join(filter(None, row)) for row in output]
    actual, expected = Counter(output), Counter(labels)
    resolved = {}
    for rule in rules.cells:
        if rule.section != section:
            continue
        column = columns[stubs+rule.column-1]
        location = f"{section} {rule.row_id or '表头'} / {column}"
        row = None
        if rule.row_id is not None:
            index = next(i for i, r in enumerate(rows) if r["row_id"] == rule.row_id)
            label = labels[index]
            candidates = [i for i, x in enumerate(output) if x == label]
            prefix = [normalize_row_label(v) for v in rule.preceding_labels]
            if actual[label] == expected[label]:
                row = candidates[labels[:index].count(label)]
                if prefix and (row < len(prefix) or preceding[row-len(prefix):row] != prefix):
                    raise ValueError(f"{location} 前置标签与冻结行位置不符。")
            else:
                hits = [i for i in candidates if prefix and i >= len(prefix) and preceding[i-len(prefix):i] == prefix]
                if not prefix:
                    raise ValueError(
                        f"{location} 无法唯一定位展开行：当前展开行出现 {len(candidates)} 次，"
                        "但未提供 preceding_labels 前置标签链。"
                    )
                if len(hits) == 0:
                    raise ValueError(
                        f"{location} 无法唯一定位展开行：前置标签链 {list(rule.preceding_labels)} "
                        f"在 {len(candidates)} 个同名候选行前未匹配到（0 命中），请核对前置标签。"
                    )
                if len(hits) > 1:
                    raise ValueError(
                        f"{location} 无法唯一定位展开行：前置标签链 {list(rule.preceding_labels)} "
                        f"命中了 {len(hits)} 处（行号 {[h + 1 for h in hits[:5]]}），请加长 preceding_labels 直到唯一。"
                    )
                row = hits[0]
        if (row, column) in resolved:
            raise ValueError(f"{location} 重复指向同一展示位置。")
        resolved[row, column] = (rule, location)
    return resolved


def _verify_cell(rule, location, counts, data, limits, row, column):
    denom = counts[rule.denominator_ref][0] if rule.denominator_ref else None
    if rule.format == "header_n":
        if limits.get(column) != denom:
            raise ValueError(f"{location} 独立核验分母应为 {denom}，请核查分组去重。")
        return
    raw = data[column][row]
    value = "" if raw is None else str(raw).strip()
    if rule.format == "blank":
        if value:
            raise ValueError(f"{location} 应为空白。")
        return
    n, events = counts[rule.numerator]
    if rule.format == "event_count":
        if "(" in value or "[" in value or as_count(raw) != events:
            raise ValueError(f"{location} 应仅显示事件数 {events}。请按获批事件键计数，不能仅按受试者去重。")
        return
    if rule.format == "count_only":
        if "(" in value or "[" in value or as_count(raw) != n:
            raise ValueError(f"{location} 应仅显示去重人数 {n}。")
        return
    match = SUBJECT_PERCENT.fullmatch(value)
    if not match or int(match[1]) != n or ((match[3] is not None) != (rule.format == "n_pct_events")):
        raise ValueError(f"{location} 与获批格式或去重人数 {n} 不符。")
    if match[3] is not None and (int(match[3]) != events or (n == 0 and events != 0)):
        raise ValueError(f"{location} 事件数与独立核验不符。")
    check_percentage(n, denom, match[2], location)


def verify(rules, counts, section, data, columns, limits, shell, *, progress=None):
    resolved = _positions(rules, section, data, columns, shell)
    if progress is None:
        progress = Counter()
    for (row, column), (rule, location) in resolved.items():
        try:
            _verify_cell(rule, location, counts, data, limits, row, column)
        except (ValueError, KeyError, IndexError):
            progress["failed"] += 1
            raise
        progress["passed"] += 1
    for idx, category in enumerate(rules.categories):
        if category.section != section:
            continue
        expected = counts["categories", idx]
        positions = defaultdict(list)
        for i, value in enumerate(data[columns[category.stub-1]]):
            positions[clean_label(value)].append(i)
        missing = len(expected.keys() - positions.keys())
        location = f"{section} {category.variable} 标签列 {category.stub}"
        if missing:
            extra = (
                " 全部预期分类均未匹配到展示标签，疑似使用了编码变量（如 SEX/PARAMCD）而未配置 label_map 或改用描述变量。"
                if missing == len(expected) > 0 else ""
            )
            raise ValueError(f"{location} 应覆盖 {len(expected)} 个非空分类，缺少 {missing} 个。"
                             f"核对筛选、未舍入阈值及完整分组，不要截取 Shell 示例数或合并到末项。{extra}")
        if category.column:
            col = columns[int(shell["table"].get("row_label_columns") or 1)+category.column-1]
            for label, n in expected.items():
                indices = positions[label]
                if len(indices) != 1:
                    raise ValueError(f"{location} 不能唯一定位分类计数，请核对层级或取消逐类人数检查。")
                row = indices[0]
                actual = as_count(data[col][row])
                if actual != n:
                    raise ValueError(f"{location} 第 {row+1} 行 {col} 去重人数应为 {n}，实为 {actual}。"
                                     "请检查是否用其他分类的并集替代本项。")
        progress["categories"] += 1
        progress["levels"] += len(expected)
    for idx, rule in enumerate(rules.records):
        if rule.section != section:
            continue
        expected = counts["records", idx]
        actual = Counter()
        previous = {}
        for i in range(len(data[columns[0]])):
            values = []
            for col in rule.columns:
                value = _text(data[columns[col-1]][i])
                if col in rule.carry:
                    if value:
                        previous[col] = value
                    value = previous.get(col, "")
                values.append(value)
            if rule.detail_column and not _text(data[columns[rule.detail_column-1]][i]):
                continue
            actual[tuple(values)] += 1
        if expected != actual:
            # Never include the projected keys in reports or MCP messages.
            missing = sum((expected - actual).values())
            extra = sum((actual - expected).values())
            raise ValueError(f"{section} 记录核验第 {idx+1} 项缺少 {missing} 行，多出 {extra} 行。"
                             "核对人群、去重粒度、关联键、字段内容与组首续行。")
        progress["records"] += 1
        progress["rows"] += sum(actual.values())
    return len(resolved)


def audit(rules, counts, sections, shell, result):
    """Aggregate-only diagnostics. A missing section or unresolvable row fails closed."""
    if not rules:
        result["approved_rule_checks"] = {"status": "not_configured"}
        return
    coverage = {"cells_requested": len(rules.cells),
                "requested_by_format": dict(Counter(cell.format for cell in rules.cells))}
    if rules.categories:
        coverage.update(categories_requested=len(rules.categories), categories_checked=0, levels_checked=0)
    if rules.records:
        coverage.update(records_requested=len(rules.records), records_checked=0, rows_checked=0)
    if result["status"] == "fail":
        result["approved_rule_checks"] = {**coverage, "status": "not_run", "cells_checked": 0,
                                          "cells_failed": 0, "cells_not_run": len(rules.cells)}
        return
    from .common import read_xport
    from .reused.sas_reports import _report_headers, align_spec_columns
    import re

    progress = Counter()
    try:
        for name, path, report_spec in sections:
            data, _ = read_xport(str(path), output_format="dict", disable_datetime_conversion=True)
            if report_spec:
                report_spec = align_spec_columns(data, report_spec)
                columns = [c.name for c in report_spec.columns]
                headers = _report_headers(data, report_spec)
            else:
                columns = list(data)[-shell["table"]["column_count"]:]
                headers = result.get("column_headers", [])
            limits = {col: int(m[1]) for col, header in zip(columns, headers)
                      if (m := re.search(r"\bN\s*=\s*(\d+)", header, re.I))}
            verify(rules, counts, name, data, columns, limits, shell, progress=progress)
        if (progress["passed"] != len(rules.cells) or progress["categories"] != len(rules.categories)
                or progress["records"] != len(rules.records)):
            raise ValueError("有获批核验项未执行，请检查分节。")
    except (ValueError, KeyError, IndexError) as exc:
        result["status"] = "fail"
        result["issues"].append({"check": "approved_rule_checks", "severity": "error", "message": str(exc),
                                 "code": "SOURCE_CHECK_MISMATCH", "repair_target": "program",
                                 "possible_causes": ["筛选条件不一致", "去重粒度错误", "展示列映射不符"]})
    if rules.records:
        coverage.update(records_checked=progress["records"], rows_checked=progress["rows"])
    if rules.categories:
        coverage.update(categories_checked=progress["categories"], levels_checked=progress["levels"])
    result["approved_rule_checks"] = {"status": "failed" if result["status"] == "fail" else "passed",
                                      "cells_checked": progress["passed"], "cells_failed": progress["failed"],
                                      "cells_not_run": len(rules.cells) - progress["passed"] - progress["failed"],
                                      **coverage}
