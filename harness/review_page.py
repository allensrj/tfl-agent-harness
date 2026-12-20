"""HTML review UI powered by CDISC ARS v1.0 metadata projection & Annotated Shell (Plan A)."""
from __future__ import annotations

import json
from base64 import b64encode
from hashlib import sha256
from html import escape

from .ars_view import build_study_ars_bundle, human_condition
from .reused.shell_parser import output_kind
from .common import safe_id
from .shell_annotation import review_fields


STATES = {
    "SPEC_READY": "待审阅",
    "SPEC_CHANGES_REQUESTED": "已退回修改",
    "SPEC_CHANGED": "标注已更新",
}
LABELS = {
    "datasets": "分析数据集", "population": "分析人群", "treatment": "治疗分组",
    "subject_key": "受试者标识", "count_unit": "计数单位", "denominator": "分母",
    "methods": "统计方法", "missing_rule": "缺失值处理", "total_rule": "合计规则",
    "title": "输出标题", "orientation": "页面方向", "required_row_labels": "必需展示行（依次出现）",
    "row_label_overrides": "获批的展示行标签替换",
    "check_subject_counts": "受试者人数上限检查（n ≤ N）",
    "check_group_totals": "互斥治疗组计数相加校验",
    "footnotes": "脚注",
    "allow_all_zero": "允许全零结果", "dataset": "数据集", "variable": "变量",
    "values": "纳入值", "description": "说明",
}
VALUES = {
    "landscape": "横向", "portrait": "纵向", "distinct_subject": "按受试者去重",
    "SYNTHETIC_DEMO_SPEC": "合成研究标注", "USER": "用户说明",
}
COUNT_LABELS = {
    "subject_key": "去重计数键",
    "numerator": "分子（n）",
    "denominator": "分母（N）与百分比",
    "overall": "Overall / 合计列",
}
EDIT_GROUPS = (
    ("source_datasets", "源数据集", (("sas_member", "SAS 成员名"), ("file_name", "文件名"), ("role", "角色"))),
    ("column_variables", "列（治疗组）变量定义", (("variable", "变量"), ("dataset", "数据集"), ("label", "Label"), ("usage", "用途"))),
    ("row_definitions", "行定义（表格骨架）", (("row_label", "行标签"), ("row_kind", "行类型"), ("condition", "纳入条件"), ("variables", "涉及变量"))),
    ("filter_variables", "表级筛选条件", (("variable", "变量"), ("dataset", "数据集"), ("condition", "条件"), ("reason", "理由"))),
)
EDIT_SCRIPT = r"""document.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.isComposing && event.target.matches(".annotation-editor input[type=text]")) {
    event.preventDefault();
  }
});
document.addEventListener("click", (event) => {
  const button = event.target.closest("button[data-add-row],button[data-remove-row]");
  if (!button) return;
  const editor = button.closest(".collection-editor");
  const body = editor.querySelector("tbody");
  if (button.hasAttribute("data-add-row")) {
    const row = editor.querySelector("template").content.firstElementChild.cloneNode(true);
    const index = Number(editor.dataset.nextIndex);
    for (const input of row.querySelectorAll("[name]")) {
      input.name = input.name.replace(".new.", `.${index}.`);
      input.id = input.id.replace(".new.", `.${index}.`);
    }
    editor.dataset.nextIndex = index + 1;
    body.append(row);
    row.querySelector("[name]").focus();
  } else {
    const row = button.closest("tr");
    const next = row.nextElementSibling || row.previousElementSibling;
    row.remove();
    (next?.querySelector("[name]") || editor.querySelector("[data-add-row]")).focus();
  }
  const badge = editor.closest("details")?.querySelector("summary small");
  if (badge) badge.textContent = body.rows.length;
  editor.dispatchEvent(new Event("input", {bubbles: true}));
});

function startReview(bar) {
  const bulk = bar.querySelector("[data-approve-all]");
  const reset = bar.querySelector("[data-clear]");
  const submit = bar.querySelector("[data-finalize]");
  const summary = bar.querySelector("output");
  const error = bar.querySelector("[role=alert]");
  const workspace = document.querySelector(".workspace");
  // Long local reviews can exceed the detached server's idle limit before the first POST.
  let lastActivity = Date.now();
  function keepActive() {
    if (Date.now() - lastActivity < 60000) return;
    lastActivity = Date.now();
    fetch(location.pathname, {method: "HEAD", cache: "no-store"}).catch(() => {});
  }
  for (const event of ["click", "input", "scroll"]) {
    document.addEventListener(event, keepActive, {passive: true});
  }
  const rows = Array.from(workspace.querySelectorAll("article form"), form => {
    const card = form.closest("article");
    const link = workspace.querySelector('nav a[href="#' + card.id + '"]');
    const row = {form, card, link, choice: "", edited: false};
    form.addEventListener("submit", event => event.preventDefault());
    card.addEventListener("input", event => {
      if (event.target.name !== "comment") row.edited = true;
    });
    card.querySelectorAll("[data-choice]").forEach(button => {
      button.addEventListener("click", () => {
        row.choice = button.dataset.choice;
        update();
        if (row.choice === "request_changes" && !form.elements.comment.value.trim()) {
          form.elements.comment.focus();
        }
      });
    });
    return row;
  });

  function update() {
    let approvals = 0, returns = 0;
    for (const {card, link, choice} of rows) {
      if (choice === "approve") approvals++;
      if (choice === "request_changes") returns++;
      const label = choice === "approve" ? "暂选批准" : choice ? "暂选退回" : "待审阅";
      link.dataset.choice = card.dataset.choice = choice;
      link.querySelector("small span").textContent = card.querySelector(".title-meta .pill").textContent = label;
      for (const button of card.querySelectorAll("[data-choice]")) {
        if (button.dataset.choice) button.setAttribute("aria-pressed", button.dataset.choice === choice);
        else button.disabled = !choice;
      }
    }
    const remaining = rows.length - approvals - returns;
    summary.textContent = "暂选批准 " + approvals + "  ·  暂选退回 " + returns + "  ·  未选择 " + remaining;
    bulk.disabled = !remaining;
    submit.disabled = reset.disabled = !(approvals + returns);
    error.hidden = true;
  }

  bulk.onclick = () => {
    for (const row of rows) if (!row.choice) row.choice = "approve";
    update();
  };
  reset.onclick = () => {
    for (const row of rows) row.choice = "";
    update();
  };
  function hasEdits(row) {
    return row.edited || row.form.elements.comment.value !== row.form.elements.comment.defaultValue;
  }
  function warnOnLeave(event) {
    if (rows.some(row => row.choice || hasEdits(row))) {
      event.preventDefault();
      event.returnValue = true;
    }
  }
  window.addEventListener("beforeunload", warnOnLeave);
  function showError(message, row) {
    error.textContent = (row ? row.link.querySelector(".nav-num").textContent + " · " : "") + message;
    error.hidden = false;
    if (row) {
      location.hash = row.card.id;
      row.card.scrollIntoView();
    }
  }

  submit.onclick = async () => {
    const selected = rows.filter(row => row.choice);
    const missing = selected.find(row => row.choice === "request_changes" && !row.form.elements.comment.value.trim());
    if (missing) {
      showError("请填写退回修改意见。", missing);
      missing.form.elements.comment.focus();
      return;
    }
    const skipped = rows.filter(row => !row.choice && hasEdits(row));
    const warning = skipped.length ? "\n有 " + skipped.length + " 张未选择的表包含编辑，继续将丢弃这些编辑。" : "";
    if (!confirm(summary.textContent + warning + "\n仅提交已选择的表，提交后无法撤销。确认最终提交？")) return;
    const forms = selected.map(({form, choice, edited}) => {
      const {task_id, edit_version, comment} = form.elements;
      const values = edited ? Object.fromEntries(new FormData(form)) :
        {task_id: task_id.value, edit_version: edit_version.value, comment: comment.value};
      return {...values, decision: choice};
    });
    bar.inert = workspace.inert = true;
    submit.textContent = "提交中…";
    error.hidden = true;
    let submitted = false;
    try {
      const response = await fetch(location.pathname, {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(forms)
      });
      if (response.status === 413) {
        showError("本次编辑内容过大，请分批提交。");
        return;
      }
      if (!(response.headers.get("content-type") || "").includes("application/json")) {
        showError("提交失败（HTTP " + response.status + "），请刷新审阅页核实状态后再重试。");
        return;
      }
      const result = await response.json();
      if (!result.ok) {
        const row = rows.find(row => row.card.id === result.task_id);
        showError([result.message, ...(result.errors || [])].join(" "), row);
        return;
      }
      submitted = true;
      window.removeEventListener("beforeunload", warnOnLeave);
      const next = rows.find(row => !row.choice);
      if (next) history.replaceState(null, "", "#" + next.card.id);
      location.reload();
    } catch {
      showError("未收到提交结果。请检查本机审阅服务，核实状态后再重试。");
    } finally {
      if (!submitted) {
        bar.inert = workspace.inert = false;
        submit.textContent = "最终提交";
      }
    }
  };
  update();
}
const reviewBar = document.querySelector(".review-bar");
if (reviewBar) startReview(reviewBar);"""
EDIT_SCRIPT_CSP = "'sha256-" + b64encode(sha256(EDIT_SCRIPT.encode()).digest()).decode() + "'"

CSS = """
:root{font-family:"PingFang SC",-apple-system,"Segoe UI",sans-serif;color:#102a43;background:#f4f6f9;color-scheme:light}
*{box-sizing:border-box}body{margin:0}main{max-width:1520px;margin:auto;padding:22px 24px}
header.topbar{display:flex;justify-content:space-between;align-items:flex-end;gap:16px;flex-wrap:wrap;margin-bottom:14px}
h1{font-size:22px;line-height:1.25;margin:4px 0 6px;color:#102a43}
h2,h3,p{margin-top:0}h2{font-size:17px;margin:4px 0 0;color:#102a43}h3{font-size:.95rem;margin:0 0 10px;color:#243b53}
p,dd,td,li{line-height:1.58;overflow-wrap:anywhere}.muted{color:#486581}.mono{font:.82rem ui-monospace,monospace;color:#486581}
.top-actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.btn-export{display:inline-flex;align-items:center;gap:6px;padding:7px 12px;border-radius:8px;border:1px solid #bcccdc;background:white;color:#1d4ed8;font-size:13px;font-weight:600;text-decoration:none}
.btn-export:hover{background:#eff6ff;border-color:#93c5fd}
.btn-export.subtle{color:#334e68;font-weight:550;font-size:12px;padding:5px 10px}
.stats{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:14px}
.pill{display:inline-flex;align-items:center;gap:4px;background:#e6edf5;color:#243b53;border-radius:999px;padding:4px 11px;font-size:.82rem;white-space:nowrap;font-weight:550}
.pill.done{background:#dcfce7;color:#166534}.pill.waiting{background:#fef3c7;color:#92400e}.pill.ars{background:#eef2ff;color:#3730a3}
.study-ars{background:white;border:1px solid #d9e2ec;border-radius:12px;margin-bottom:16px;box-shadow:0 2px 10px #0f3c7808;overflow:hidden}
.study-ars>summary{padding:11px 16px;font-size:14px;font-weight:650;color:#102a43;cursor:pointer;display:flex;justify-content:space-between;align-items:center;gap:10px;background:#f8fafc}
.study-ars[open]>summary{border-bottom:1px solid #e4ebf2}
.ars-overview-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;padding:14px 16px}
.ars-group-card{border:1px solid #e4ebf2;border-radius:10px;padding:12px 14px;background:#fbfdff}
.ars-group-card h3{font-size:13px;text-transform:none;letter-spacing:0;color:#334e68;margin:0 0 8px;display:flex;justify-content:space-between;align-items:center}
.ars-item{padding:7px 0;border-top:1px dashed #e4ebf2;font-size:12.5px}.ars-item:first-of-type{border-top:0;padding-top:0}
.ars-item-title{font-weight:600;color:#102a43}.ars-item-rule{color:#486581;margin-top:2px}
.ars-ref-links{display:flex;flex-wrap:wrap;gap:4px;margin-top:5px}
.ref-chip{display:inline-block;padding:1px 7px;border-radius:999px;background:#eef2f7;color:#1d4ed8;font-size:11.5px;text-decoration:none;font-weight:550}
.ref-chip:hover{background:#dbeafe}
.workspace{display:grid;grid-template-columns:255px minmax(0,1fr);gap:16px;align-items:start}
nav,article,.message{background:white;border:1px solid #d9e2ec;border-radius:12px;box-shadow:0 4px 14px #0f3c780a}
article,.message{margin-bottom:18px}
nav{position:sticky;top:var(--review-offset,14px);padding:12px;max-height:calc(100dvh - var(--review-offset,14px) - 14px);overflow:auto}
.review-bar{position:sticky;top:0;z-index:5;padding:12px 16px;background:white;border:1px solid #bcccdc;border-radius:12px;box-shadow:0 4px 12px #102a4310;margin-bottom:14px}
.review-bar+.workspace{--review-offset:100px}.review-list article{scroll-margin-top:var(--review-offset,14px)}
.review-bar .actions{justify-content:space-between;gap:8px}.review-bar output{font-size:14px;font-weight:650;white-space:pre-wrap}
.review-bar small{display:block;margin-top:5px;font-size:12px;color:#486581}
.review-bar [role=alert]{padding:8px;margin-top:8px;font-size:13px;max-height:18vh;overflow:auto;overflow-wrap:anywhere}
button:disabled{opacity:.48;cursor:default}
.review-link[data-choice=approve],article[data-choice=approve] .title-meta .pill{background:#e0f2fe;color:#075985}
.review-link[data-choice=request_changes],article[data-choice=request_changes] .title-meta .pill{background:#ffedd5;color:#9a3412}
button[data-choice=approve][aria-pressed=true]{background:#075985;color:white;border-color:#075985}
button[data-choice=request_changes][aria-pressed=true]{background:#9a3412;color:white;border-color:#9a3412}
@media(max-width:960px){.review-bar+.workspace{--review-offset:152px}.review-bar button{padding:8px;font-size:13px}.review-bar{padding:10px}}
@media(max-height:480px){.review-bar{position:static}.review-bar+.workspace{--review-offset:14px}}
nav strong{display:block;font-size:13px;color:#334e68;margin:0 0 8px 4px}
.review-link{display:block;padding:9px 10px;margin:3px 0;border-radius:8px;font-size:13px;color:#102a43;text-decoration:none;overflow-wrap:anywhere;border:1px solid transparent}
.review-link:hover{background:#f0f6ff;border-color:#d0e2ff}
.review-link.done{background:#ecfdf3;color:#14532d}.review-link.done:hover{background:#dcfce7}
.review-link .nav-num{font-weight:650;color:#1d4ed8}.review-link.done .nav-num{color:#166534}
.review-link small{display:block;color:#627d98;font-size:11.5px;margin-top:3px}.review-link.done small{color:#166534}
.review-list article{display:none}.review-list article.initial,.review-list article:target{display:block}
.review-list:has(article:target) article.initial:not(:target){display:none}
article>section,article>footer,.message{padding:18px 22px}
.table-title{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap;border-bottom:1px solid #e4ebf2}
.title-meta{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.panels{background:#f8fafc}
.ars-strip{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin-bottom:14px}
.ars-card{background:white;border:1px solid #d9e2ec;border-radius:10px;padding:12px 14px}
.ars-card-head{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:6px;font-size:12px;font-weight:650;color:#486581}
.ars-card-body{font-size:13px;color:#102a43;line-height:1.55}
.chip-row{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px}
.chip{display:inline-flex;align-items:center;gap:4px;padding:2px 8px;border-radius:6px;font-size:11.5px;font-weight:550;background:#f0f4f8;color:#243b53}
.chip.ok{background:#dcfce7;color:#166534}.chip.off{background:#f1f5f9;color:#64748b}
.chip.op{background:#eef2ff;color:#3730a3;font-family:ui-monospace,monospace}
.chip.ds{background:#e0f2fe;color:#075985}
.hero-shell{background:white;border:1px solid #cfdbe8;border-radius:12px;margin-bottom:14px;overflow:hidden;box-shadow:0 2px 8px #0f3c7808}
.hero-shell-head{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;padding:11px 16px;background:#f0f4f8;border-bottom:1px solid #d9e2ec}
.hero-shell-head strong{font-size:14px;color:#102a43}.legend{display:flex;flex-wrap:wrap;gap:6px;font-size:11.5px}
.shell-table-wrap{overflow:auto;max-height:560px;padding:12px 14px 4px}
table.annotated-shell{width:100%;border-collapse:collapse;font-size:12.5px;border-top:2px solid #1e293b;border-bottom:2px solid #1e293b}
table.annotated-shell thead tr.shell-hdr th{background:#f8fafc;color:#102a43;font-weight:650;border-bottom:1px solid #cbd5e1;padding:7px 9px;text-align:left;vertical-align:bottom;white-space:pre-wrap}
table.annotated-shell thead tr.shell-hdr th.spanned-hdr{text-align:center;border-bottom:1.5px solid #94a3b8}
table.annotated-shell thead tr.shell-hdr th.col-hdr-center{text-align:center}
table.annotated-shell thead tr.shell-hdr:last-of-type th{border-bottom:1.5px solid #334155}
table.annotated-shell thead tr.ars-col-row th{background:#eef6ff;color:#1e3a8a;font-weight:500;font-size:11.5px;padding:6px 9px;border-bottom:1.5px solid #93c5fd;vertical-align:top;white-space:normal}
.col-var-tag{display:inline-block;font-family:ui-monospace,monospace;font-size:11px;background:white;border:1px solid #bfdbfe;color:#1d4ed8;padding:1px 5px;border-radius:4px;margin-bottom:2px}
table.annotated-shell tbody td{padding:6px 9px;border-bottom:1px solid #edf2f7;vertical-align:top;white-space:pre-wrap}
table.annotated-shell tbody td.stub-cell.indent-1{padding-left:25px}
table.annotated-shell tbody td.stub-cell.indent-2{padding-left:41px}
table.annotated-shell tbody td.stub-cell.indent-3{padding-left:57px}
table.annotated-shell tbody td.stub-cell.indent-4{padding-left:73px}
table.annotated-shell tbody tr.row-spacer td{padding:3px 9px;background:#fafcff;border-bottom:1px solid #f1f5f9}
table.annotated-shell tbody tr.row-header td.stub-cell{font-weight:650;color:#102a43}
table.annotated-shell tbody tr.row-total td{background:#f8fbff;font-weight:600}
table.annotated-shell tbody tr.row-dynamic td{background:#fafaff}
table.annotated-shell tbody tr.row-cond td{background:#fffdf2}
table.annotated-shell td.shell-val{color:#64748b;font-family:ui-monospace,monospace;font-size:11.5px;white-space:nowrap}
table.annotated-shell td.rule-cell{min-width:270px;background:#fcfdff;border-left:1px solid #e2e8f0;white-space:normal}
.rbadge{display:inline-block;padding:1px 6px;border-radius:4px;font-size:11px;font-weight:600;margin-right:5px;vertical-align:middle}
.rbadge.dynamic{background:#e0e7ff;color:#3730a3}.rbadge.cond{background:#fef3c7;color:#92400e}
.rbadge.total{background:#e0f2fe;color:#075985}.rbadge.stat{background:#cffafe;color:#155e75}
.rbadge.fixed{background:#e2e8f0;color:#334155}.rbadge.header{background:#f1f5f9;color:#64748b}
.rbadge.note{background:#fce7f3;color:#9d174d}.rbadge.req{background:#dcfce7;color:#166534}
.var-mini{display:inline-block;font-family:ui-monospace,monospace;font-size:11px;color:#1d4ed8;background:#eff6ff;padding:0 5px;border-radius:4px;margin-left:4px}
.rule-text{color:#1e293b;font-size:12.5px}
.extra-rows{margin:8px 14px 10px;padding:10px 12px;border:1px dashed #c7d2fe;border-radius:8px;background:#f8faff;font-size:12.5px}
.extra-rows strong{display:block;font-size:12px;color:#3730a3;margin-bottom:6px}
.extra-rows ul{margin:0;padding-left:18px}.extra-rows li{margin:3px 0}
.shell-foot{padding:10px 16px 14px;background:#fcfdff;border-top:1px solid #e4ebf2;font-size:12.5px;color:#334e68}
.shell-foot p{margin:3px 0}.prog-note{margin-top:7px;padding:7px 10px;background:#fffbeb;border-left:3px solid #f59e0b;border-radius:4px;color:#78350f}
.count-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;padding:12px 16px}
.count-item{background:#f8fafc;border:1px solid #e4ebf2;border-radius:8px;padding:9px 12px;font-size:12.5px}
.count-item dt{font-weight:650;color:#334e68;font-size:12px;margin-bottom:3px}.count-item dd{margin:0;color:#102a43;white-space:pre-wrap}
dl{margin:0}.pair{border-top:1px solid #edf1f6;padding:8px 0;display:grid;grid-template-columns:minmax(110px,200px) 1fr;gap:10px}
dt{font-size:.86rem;font-weight:600}dd{margin:0;white-space:pre-wrap}
table{width:100%;border-collapse:collapse;font-size:.86rem}th,td{text-align:left;padding:7px 9px;border-bottom:1px solid #e6ecf3;white-space:pre-wrap}
th{background:#edf2f8;color:#334960}ul{padding-left:20px}
details{margin-top:10px}summary{cursor:pointer;font-weight:600;color:#243b53}
.block{margin:0 0 11px;border:1px solid #d9e2ec;border-radius:10px;background:white;overflow:hidden}
.block>summary{padding:10px 15px;font-size:13.5px;color:#102a43;font-weight:600}.block[open]>summary{border-bottom:1px solid #e6eaf0}
.block.edit-drawer>summary{background:#f8fafc;color:#1d4ed8}
.block small,.sources span{background:#eef2f7;border-radius:6px;padding:2px 7px;font-size:12px}.block small{color:#486581;margin-left:6px}
.block>p,.block dl,.sources,pre{padding:10px 15px;margin:0;font-size:12.5px}.sources{display:flex;gap:8px;flex-wrap:wrap}
code{color:#1d4ed8}.scroll,pre{overflow:auto}pre{max-height:420px;background:#0f172a;color:#e2e8f0;font-size:12px;line-height:1.5}
.shell-picture{margin:0;padding:12px 16px;background:#f8fafc}.shell-picture a{display:block;color:#1d4ed8;font-size:13px}
.shell-picture img{display:block;width:auto;max-width:100%;height:auto;margin:0 auto 8px;border:1px solid #d9e2ec;border-radius:8px;background:white}
.alert{padding:11px 14px;background:#fffbeb;border:1px solid #fcd34d;border-radius:10px;margin-bottom:12px;font-size:13px;color:#78350f}
.alert ul{margin:6px 0 0}
.error{background:#fef2f2;border-color:#fca5a5;color:#991b1b}
.form-errors{margin:0 0 12px;padding:12px 16px;border:1px solid #fca5a5;border-radius:10px;font-size:13px}.form-errors ul{margin:6px 0 0}
article>footer{border-top:1px solid #d9e2ec;background:#f8fafc;border-radius:0 0 12px 12px}
.actions{display:flex;align-items:center;flex-wrap:wrap;gap:12px}
button{font:inherit;font-weight:650;font-size:14px;border-radius:8px;padding:9px 16px;cursor:pointer;border:1px solid #bcccdc;background:white;color:#102a43}
button.primary{background:#1d4ed8;color:#fff;border-color:#1d4ed8}button:hover{filter:brightness(.95)}
.next-link{display:inline-flex;align-items:center;gap:4px;padding:8px 14px;border-radius:8px;background:#dcfce7;color:#166534;font-weight:600;text-decoration:none;font-size:13.5px}
.next-link:hover{background:#bbf7d0}
.comment{white-space:pre-wrap}
.feedback-editor{margin-bottom:12px}.feedback-editor label{display:block;margin:0 0 6px;font-size:13px;font-weight:650;color:#102a43}
.feedback-editor textarea{display:block;width:100%;padding:9px 11px;border:1px solid #9fb3c8;border-radius:8px;margin-bottom:6px;font:inherit;font-size:13.5px;resize:vertical}
.annotation-editor{padding:12px 15px}.annotation-editor label{display:block;margin:0 0 5px;font-size:12.5px;font-weight:600;color:#243b53}
.annotation-editor input,.annotation-editor textarea,.annotation-editor select{display:block;width:100%;max-width:none;margin:0;padding:7px 8px;border:1px solid #9fb3c8;border-radius:6px;background:white;color:inherit;font:inherit;font-size:12.5px}
.annotation-editor textarea{resize:vertical}
.annotation-editor input:focus-visible,.annotation-editor textarea:focus-visible,.annotation-editor select:focus-visible,.feedback-editor textarea:focus-visible{outline:2px solid #2563eb;outline-offset:1px}
.collection-editor .scroll table{table-layout:auto}.collection-editor th{min-width:110px}.collection-editor .wide{min-width:200px}.collection-editor .remove-cell{min-width:68px;width:68px}
.collection-editor tbody td{vertical-align:top}.collection-editor button{font-size:12px;padding:5px 8px;white-space:nowrap}.collection-editor .scroll{margin:0 0 8px}
.field-help{margin:0 0 8px;font-size:12px;color:#486581}.counts-editor{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.ars-bar{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;padding:10px 15px;background:#f8fafc;border-bottom:1px solid #e4ebf2;font-size:12.5px}
@media(max-width:960px){.workspace{grid-template-columns:minmax(0,1fr)}nav{position:static;max-height:42dvh}.ars-overview-grid,.ars-strip,.count-grid{grid-template-columns:1fr}main{padding:12px}}
@media(max-width:540px){.counts-editor{grid-template-columns:1fr}}
"""


def value_text(value):
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, list):
        return "、".join(value_text(item) for item in value) or "—"
    if isinstance(value, dict):
        return " · ".join(
            f"{LABELS.get(key, key)} {value_text(item)}" for key, item in value.items() if item is not None
        ) or "—"
    return VALUES.get(str(value), str(value))


def definition_rows(values, order=()):
    keys = dict.fromkeys((*order, *values))
    return "".join(
        f'<div class="pair"><dt>{escape(LABELS.get(key, key))}</dt><dd>{escape(value_text(values[key]))}</dd></div>'
        for key in keys if key in values
    )


def review_state(task):
    if task.get("approved_at"):
        return "已确认", "done"
    state = task["state"]
    return STATES.get(state, state), "waiting" if state == "SPEC_READY" else ""


def condition_text(node):
    return human_condition(node) or value_text(node)


def section(title, content, count=None, opened=True, extra_class=""):
    badge = f"<small>{count}</small>" if count is not None else ""
    cls = f"block {extra_class}".strip()
    return f'<details class="{cls}" {"open" if opened else ""}><summary>{title}{badge}</summary>{content}</details>'


def render_shell_picture(picture):
    url = picture.get("url")
    if not url:
        return f'<p class="muted">{escape(picture.get("reason") or "当前快照尚无表壳截图。请直接查看上方批注式表壳。")}</p>'
    url = escape(url, quote=True)
    if picture.get("inline"):
        return f'<figure class="shell-picture"><img src="{url}" alt="表壳截图"></figure>'
    return (f'<figure class="shell-picture"><a href="{url}" target="_blank" rel="noopener noreferrer">'
            f'<img src="{url}" alt="表壳截图" loading="lazy">在新标签页查看原尺寸</a></figure>')


def approval_note(task):
    comment = task.get("approval_feedback")
    return f'<p class="comment"><strong>确认备注</strong><br>{escape(comment)}</p>' if comment else ""


def review_actions(task, form_id, values=None, *, next_pending=None):
    if form_id:
        comment = escape((values or {}).get("comment", ""))
        return f"""
          <div class="feedback-editor">
            <label for="{form_id}-comment">审阅批注 / 退回修改意见（确认时可选；如需大幅修改逻辑可直接用人话说明并退回 Agent）</label>
            <textarea id="{form_id}-comment" name="comment" form="{form_id}" rows="3" maxlength="4000" placeholder="例如：确认无误；或退回意见：请在表级筛选补充 SEVERITY='IPD'，并将 Met Eligibility Criteria 归入 Other...">
{comment}</textarea>
            <p class="field-help">退回时请填写修改意见。最终提交前可改选、撤销选择或继续编辑，提交以最新内容为准。</p>
          </div>
          <div class="actions">
            <button type="button" data-choice="approve" aria-pressed="false">批准此表</button>
            <button type="button" data-choice="request_changes" aria-pressed="false">退回给 Agent 修改</button>
            <button type="button" data-choice="" disabled>撤销选择</button>
          </div>"""
    if task.get("approved_at"):
        next_btn = (
            f' <a class="next-link" href="#{escape(next_pending["id"], quote=True)}">'
            f'前往下一张待审表：{escape(next_pending["number"])} →</a>'
            if next_pending else ""
        )
        return (f'<div class="actions"><p style="margin:0">标注已确认。全部审完后回到 Agent 输入「继续」即可开始编程。</p>{next_btn}</div>'
                + approval_note(task))
    feedback = task.get("review_feedback")
    if feedback:
        return f'<p class="comment"><strong>修改意见</strong><br>{escape(feedback)}</p>'
    return "<p>请回到 Agent 打开当前版本的审阅页。</p>"


def edit_control(form_id, name, label, value, *, multiline=False, role=False, row_kind=False, boolean=False):
    value = str(value)
    attributes = f'id="{form_id}-{name}" form="{form_id}" name="{name}" aria-label="{escape(label)}"'
    if role:
        roles = {"": "未指定", "analysis": "分析", "supplementary": "补充"}
        if value not in roles:
            roles[value] = value
        options = "".join(f'<option value="{escape(key)}"{" selected" if key == value else ""}>{escape(text)}</option>'
                          for key, text in roles.items())
        return f"<select {attributes}>{options}</select>"
    if row_kind:
        kinds = {"": "默认（数据行）", "stat": "统计行", "category": "分类行", "total": "合计行", "header": "纯标题行", "note": "注释行"}
        if value not in kinds:
            kinds[value] = value
        options = "".join(f'<option value="{escape(key)}"{" selected" if key == value else ""}>{escape(text)}</option>'
                          for key, text in kinds.items())
        return f"<select {attributes}>{options}</select>"
    if boolean:
        normalized = "true" if value.lower() == "true" else "false"
        options = "".join(
            f'<option value="{key}"{" selected" if key == normalized else ""}>{text}</option>'
            for key, text in (("false", "否"), ("true", "是"))
        )
        return f"<select {attributes}>{options}</select>"
    if multiline:
        return f'<textarea {attributes} rows="2">\n{escape(value)}</textarea>'
    return f'<input type="text" {attributes} value="{escape(value)}">'


def edit_collection(form_id, name, rows, fields, values):
    keys = tuple(key for key, _ in fields)
    form_keys = (*keys, "row_id") if name == "row_definitions" else keys
    multiline_keys = {"usage", "condition", "reason", "variables"}
    prefix = f"edit.{name}."
    if values is None:
        indexed = list(enumerate(rows))
    else:
        indexes = set()
        for field in values:
            if field.startswith(prefix):
                index, _, key = field.removeprefix(prefix).partition(".")
                if index.isascii() and index.isdigit() and len(index) <= 6 and key in form_keys:
                    indexes.add(int(index))
        indexed = [(index, {key: values.get(f"{prefix}{index}.{key}", "") for key in form_keys})
                   for index in sorted(indexes)]

    fixed_row_ids = (name == "row_definitions" and any(isinstance(row, dict) and row.get("row_id") for _, row in indexed))

    def edit_row(index, entry):
        cells = []
        for key, label in fields:
            value = entry.get(key)
            if value is None:
                value = ""
            elif key == "variables" and isinstance(value, list):
                value = ", ".join(value)
            elif key == "condition" and not isinstance(value, str):
                value = json.dumps(value, ensure_ascii=False)
            control = edit_control(form_id, f"{prefix}{index}.{key}", label, value,
                                   multiline=key in multiline_keys, role=key == "role", row_kind=key == "row_kind")
            cells.append(f"<td>{control}</td>")
        row_id = entry.get("row_id") if name == "row_definitions" else None
        identity = (f'<input type="hidden" name="{prefix}{index}.row_id" form="{form_id}" value="{escape(row_id)}">'
                    if row_id else "")
        if fixed_row_ids:
            if cells and identity:
                cells[-1] = cells[-1][:-5] + identity + "</td>"
            return "<tr>" + "".join(cells) + "</tr>"
        return ("<tr>" + "".join(cells) + f'<td>{identity}'
                '<button type="button" data-remove-row aria-label="删除此行">删除</button></td></tr>')

    head = "".join(f'<th scope="col"{" class=wide" if key in multiline_keys else ""}>{label}</th>' for key, label in fields)
    body = "".join(edit_row(index, row) for index, row in indexed)
    help_texts = []
    if "condition" in keys:
        help_texts.append("条件支持自然语言或 JSON；复杂逻辑推荐直接填退回意见让 Agent 重写。")
    if "variables" in keys:
        help_texts.append("多个变量用逗号或换行分隔。")
    if fixed_row_ids:
        help_texts.append("冻结表壳行不可增删。")
    hint = f'<p class="field-help">{"".join(help_texts)}</p>' if help_texts else ""
    next_index = 1 + max((index for index, _ in indexed), default=-1)
    if fixed_row_ids:
        return (f'<div class="annotation-editor collection-editor" data-next-index="{next_index}">{hint}'
                f'<div class="scroll"><table><thead><tr>{head}</tr></thead>'
                f'<tbody>{body}</tbody></table></div></div>'), len(indexed)
    return (f'<div class="annotation-editor collection-editor" data-next-index="{next_index}">{hint}'
            f'<div class="scroll"><table><thead><tr>{head}<th class="remove-cell" scope="col">操作</th></tr></thead>'
            f'<tbody>{body}</tbody></table></div><button type="button" data-add-row>添加一行</button>'
            f'<template>{edit_row("new", {})}</template></div>'), len(indexed)


def render_edit_drawers(data, form_id, values, *, opened=False):
    """Collapsible light-edit drawer + secondary advanced table editor (keeps exact POST contract)."""
    summary = (values or {}).get("edit.table_summary", data["table_summary"])
    analysis = data.get("analysis") or {}
    display = data.get("display") or {}

    light_items = [
        f'<div><label for="{form_id}-edit.table_summary">表格概要（人话简述）</label>'
        f'{edit_control(form_id, "edit.table_summary", "表格概要", summary, multiline=True)}</div>',
        f'<div><label for="{form_id}-edit.display_rules.title">输出标题</label>'
        f'{edit_control(form_id, "edit.display_rules.title", "输出标题", (values or {}).get("edit.display_rules.title", display.get("title") or ""))}</div>',
    ]
    for key, label in COUNT_LABELS.items():
        name = f"edit.counting_method.{key}"
        val = (values or {}).get(name, data["counting_method"].get(key) or "")
        light_items.append(f'<div><label for="{form_id}-{name}">{label}</label>{edit_control(form_id, name, label, val, multiline=True)}</div>')
    for key, label in (("methods", "统计方法说明"), ("missing_rule", "缺失值处理规则")):
        name = f"edit.analysis_rules.{key}"
        val = (values or {}).get(name, analysis.get(key) or "")
        light_items.append(f'<div><label for="{form_id}-{name}">{label}</label>{edit_control(form_id, name, label, val, multiline=True)}</div>')
    req_name = "edit.display_rules.required_row_labels"
    req_default = "\n".join(display.get("required_row_labels") or [])
    req_val = (values or {}).get(req_name, req_default)
    light_items.append(
        f'<div><label for="{form_id}-{req_name}">必需展示行（每行一个）</label>'
        f'{edit_control(form_id, req_name, "必需展示行", req_val, multiline=True)}</div>'
    )
    for key, label in (
        ("check_subject_counts", "受试者人数上限检查（n ≤ N）"),
        ("check_group_totals", "互斥治疗组计数相加校验"),
        ("allow_all_zero", "允许全零结果"),
    ):
        name = f"edit.display_rules.{key}"
        val = (values or {}).get(name, "true" if display.get(key) else "false")
        light_items.append(f'<div><label for="{form_id}-{name}">{label}</label>{edit_control(form_id, name, label, val, boolean=True)}</div>')

    yield section(
        "微调常用口径（轻编辑：概要 / 计数与分母 / 缺失规则 / 验收防线开关）",
        '<div class="annotation-editor counts-editor">' + "".join(light_items) + "</div>",
        opened=opened,
        extra_class="edit-drawer",
    )

    adv_sections = []
    for name, title, fields in EDIT_GROUPS:
        controls, size = edit_collection(form_id, name, data.get(name) or [], fields, values)
        adv_sections.append(section(title, controls, size, opened=opened))
    yield section(
        "高级明细编辑（逐行/逐列/条件 JSON 表格——复杂改动建议直接退回 Agent 修改）",
        '<div class="annotation-editor">' + "".join(adv_sections) + "</div>",
        opened=opened,
        extra_class="edit-drawer",
    )


def _infer_header_spans_from_rows(header_rows: list[list[str]], col_count: int, stub_count: int) -> list[dict]:
    """Fallback header span inference for legacy snapshots without explicit ``header_spans``."""
    padded_rows = [list(hr) + [""] * max(0, col_count - len(hr)) for hr in header_rows]
    spans: list[dict] = []
    n_rows = len(padded_rows)
    for r_idx, row in enumerate(padded_rows):
        col = 0
        while col < col_count:
            text = str(row[col])
            clean = " ".join(text.split())
            colspan = 1
            if col >= stub_count and clean and r_idx < n_rows - 1:
                end = col + 1
                while (
                    end < col_count
                    and " ".join(str(row[end]).split()) == clean
                    and all(
                        " ".join(str(padded_rows[p][col]).split()) == " ".join(str(padded_rows[p][end]).split())
                        for p in range(r_idx)
                    )
                ):
                    end += 1
                lower = {
                    tuple(" ".join(str(padded_rows[lr][j]).split()) for lr in range(r_idx + 1, n_rows))
                    for j in range(col, end)
                }
                if end - col > 1 and len(lower) > 1:
                    colspan = end - col
            spans.append({"row": r_idx, "col": col, "colspan": colspan, "rowspan": 1, "text": text})
            col += colspan
    return spans


def render_annotated_shell(shell: dict, view: dict) -> str:
    """Plan A hero component: clinical Mock Shell table enriched inline with ARS column & row annotations."""
    table = shell.get("table") or {}
    rows = table.get("rows") or []
    stub_count = max(1, int(table.get("row_label_columns") or 1))
    header_rows = [r.get("cells") or [] for r in rows if r.get("is_header")]
    col_count = int(table.get("column_count") or (len(rows[0]["cells"]) if rows else stub_count))

    explicit_spans = table.get("header_spans")
    if isinstance(explicit_spans, list) and explicit_spans and header_rows:
        span_list = [s for s in explicit_spans if int(s.get("row", 0)) < len(header_rows) and int(s.get("col", 0)) < col_count]
    else:
        span_list = _infer_header_spans_from_rows(header_rows, col_count, stub_count)

    spans_by_row: dict[int, list[dict]] = {}
    for entry in span_list:
        spans_by_row.setdefault(int(entry["row"]), []).append(entry)

    thead_parts = []
    n_hdr = len(header_rows)
    for hr_idx in range(n_hdr):
        row_spans = sorted(spans_by_row.get(hr_idx, []), key=lambda s: int(s["col"]))
        cell_parts: list[str] = []
        for s in row_spans:
            col = int(s["col"])
            cs = max(1, min(int(s.get("colspan") or 1), col_count - col))
            rs = max(1, min(int(s.get("rowspan") or 1), n_hdr - hr_idx))
            attrs: list[str] = []
            if cs > 1:
                attrs.append(f'colspan="{cs}"')
            if rs > 1:
                attrs.append(f'rowspan="{rs}"')
            classes: list[str] = []
            if cs > 1:
                classes.append("spanned-hdr")
            elif col >= stub_count:
                classes.append("col-hdr-center")
            if classes:
                attrs.append(f'class="{" ".join(classes)}"')
            attr_str = (" " + " ".join(attrs)) if attrs else ""
            cell_parts.append(f"<th{attr_str}>{escape(str(s.get('text', '')))}</th>")
        rule_hdr = f'<th rowspan="{n_hdr}">ARS 行口径与计算规则（人话）</th>' if hr_idx == 0 else ""
        thead_parts.append(f'<tr class="shell-hdr">{"".join(cell_parts)}{rule_hdr}</tr>')

    # Inline ARS column grouping annotation row aligned 1-to-1 with Shell columns
    col_ann_cells = ['<th><span class="col-var-tag">列口径（ARS Grouping）</span><br>行标签骨架</th>']
    for _ in range(1, stub_count):
        col_ann_cells.append("<th></th>")
    for col in view["annotated_columns"]:
        tag = f'<span class="col-var-tag">{escape(col["var_ref"])}</span><br>' if col["var_ref"] else ""
        summary = escape(col["summary"]) if col["summary"] != col["var_ref"] else ""
        col_ann_cells.append(f"<th>{tag}{summary}</th>")
    col_ann_cells.append(f'<th><span class="col-var-tag">{escape(view["method"]["badge"])}</span></th>')
    thead_parts.append(f'<tr class="ars-col-row">{"".join(col_ann_cells)}</tr>')

    tbody_parts = []
    for ar in view["annotated_rows"]:
        cells = list(ar["cells"]) + [""] * max(0, col_count - len(ar["cells"]))
        if ar["kind"] == "spacer":
            tbody_parts.append(f'<tr class="row-spacer"><td colspan="{col_count + 1}"></td></tr>')
            continue
        indent_lvl = int(ar.get("indent_level") or 0)
        cell_tds = []
        for c_i, cell in enumerate(cells[:col_count]):
            text = str(cell)
            if c_i < stub_count:
                cls = "stub-cell"
                if c_i == stub_count - 1 and indent_lvl > 0:
                    cls += f" indent-{min(4, indent_lvl)}"
                    text = "\n".join(line.lstrip(" ") for line in text.splitlines())
            else:
                cls = "shell-val"
            cell_tds.append(f'<td class="{cls}">{escape(text)}</td>')
        badges = f'<span class="rbadge {ar["css"]}">{escape(ar["badge"])}</span>' if ar["badge"] else ""
        if ar["is_required"]:
            badges += '<span class="rbadge req">必填</span>'
        vars_html = "".join(f'<span class="var-mini">{escape(v)}</span>' for v in ar["variables"][:4])
        rule_html = f'{badges}<span class="rule-text">{escape(ar["explanation"])}</span>{vars_html}'
        tbody_parts.append(f'<tr class="row-{ar["css"]}">{"".join(cell_tds)}<td class="rule-cell">{rule_html}</td></tr>')

    extras_html = ""
    if view["extra_row_definitions"]:
        items = []
        for ex in view["extra_row_definitions"]:
            req_tag = '<span class="rbadge req">必填</span>' if ex["is_required"] else ""
            vars_tag = "".join(f'<span class="var-mini">{escape(v)}</span>' for v in ex["variables"][:4])
            items.append(f'<li><strong>{escape(ex["label"])}</strong> {req_tag}：{escape(ex["explanation"])}{vars_tag}</li>')
        extras_html = (
            '<div class="extra-rows"><strong>动态展开 / 获批补充行定义（替换 Shell 占位行后的实际展示行）</strong>'
            f'<ul>{"".join(items)}</ul></div>'
        )

    fn_html = "".join(f"<p>{escape(str(fn))}</p>" for fn in view["footnotes"])
    if view["programming_note"]:
        fn_html += f'<div class="prog-note"><strong>Shell 编程备注（Programming Note）</strong>：{escape(view["programming_note"])}</div>'

    source_doc = escape(str(shell.get("source_document") or ""))
    legend = (
        '<div class="legend">'
        '<span class="rbadge fixed">固定分类</span>'
        '<span class="rbadge dynamic">动态展开 (dataDriven)</span>'
        '<span class="rbadge cond">条件显示</span>'
        '<span class="rbadge total">汇总/合计</span>'
        '<span class="rbadge stat">统计指标</span>'
        '<span class="rbadge req">必填</span>'
        "</div>"
    )
    return (
        f'<div class="hero-shell">'
        f'<div class="hero-shell-head"><strong>批注式表壳对照（Annotated Shell · {source_doc}）</strong>{legend}</div>'
        f'<div class="shell-table-wrap" tabindex="0">'
        f'<table class="annotated-shell"><thead>{"".join(thead_parts)}</thead><tbody>{"".join(tbody_parts)}</tbody></table>'
        f"</div>{extras_html}"
        f'<div class="shell-foot">{fn_html or "<p class=muted>无脚注</p>"}</div>'
        f"</div>"
    )


def render_ars_summary_strip(view: dict) -> str:
    pop = view["population"]
    shared_note = f'（全研究 {pop["shared_count"]} 张表共用）' if pop["shared_count"] > 1 else ""
    subsets_html = (
        "".join(f'<div style="margin-bottom:4px"><span class="chip ds">{escape(s["id"])}</span> {escape(s["rule"])}</div>'
                for s in view["subsets"])
        if view["subsets"] else '<span class="muted">无额外表级数据过滤（直接使用分析人群）</span>'
    )
    ops_html = "".join(f'<span class="chip op">{escape(op)}</span>' for op in view["method"]["operations"])
    g = view["guardrails"]
    guard_chips = "".join([
        f'<span class="chip {"ok" if g["check_subject_counts"] else "off"}">{"✓" if g["check_subject_counts"] else "○"} 受试者上限 n ≤ N</span>',
        f'<span class="chip {"ok" if g["check_group_totals"] else "off"}">{"✓" if g["check_group_totals"] else "○"} 互斥组相加校验</span>',
        f'<span class="chip {"ok" if g["allow_all_zero"] else "off"}">{"允许全零" if g["allow_all_zero"] else "禁止全零表"}</span>',
        f'<span class="chip">{escape(VALUES.get(g["orientation"], g["orientation"]))} PDF</span>',
    ])
    ds_chips = "".join(
        f'<span class="chip ds"><code>{escape(d["name"])}</code> {escape(d["file"])}</span>'
        for d in view["datasets"] if d["name"]
    )
    return f"""<div class="ars-strip">
      <div class="ars-card">
        <div class="ars-card-head"><span>1. 分析人群（ARS AnalysisSet）</span><span class="mono">{escape(pop["id"])}</span></div>
        <div class="ars-card-body"><strong>{escape(pop["name"])}</strong>{escape(shared_note)}<div class="muted" style="margin-top:3px">条件：<code>{escape(pop["rule"])}</code></div></div>
      </div>
      <div class="ars-card">
        <div class="ars-card-head"><span>2. 表级数据筛选（ARS DataSubset）</span><span class="mono">{len(view["subsets"])} 项</span></div>
        <div class="ars-card-body">{subsets_html}</div>
      </div>
      <div class="ars-card">
        <div class="ars-card-head"><span>3. 统计方法（ARS AnalysisMethod）</span><span class="mono">{escape(view["method"]["id"])}</span></div>
        <div class="ars-card-body"><strong>{escape(view["method"]["badge"])}</strong><div class="chip-row">{ops_html}</div>
          <div class="muted" style="margin-top:6px;font-size:12.5px">{escape(view["method"]["detail"] or view["method"]["summary"])}</div>
        </div>
      </div>
      <div class="ars-card">
        <div class="ars-card-head"><span>4. 源数据集与自动验收防线</span></div>
        <div class="ars-card-body"><div class="chip-row" style="margin-top:0">{ds_chips or '<span class="muted">—</span>'}</div>
          <div class="chip-row" style="margin-top:8px">{guard_chips}</div>
        </div>
      </div>
    </div>"""


def render_rule_checks(analysis, shell):
    """Show the exact frozen scope without running the rule or exposing subject records."""
    from .row_definitions import shell_rows_with_ids

    rules = analysis.get("qc_rules")
    title = "获批后独立执行的统计核验规则"
    if not rules:
        return section(title, '<p class="muted">未配置结构化统计核验规则。自动验收不会独立复算此表人群和事件数。</p>')
    labels = {r["row_id"]: r["row_label"] for r in shell_rows_with_ids(shell)}
    table = shell["table"]
    stubs = int(table.get("row_label_columns") or 1)
    headers = (table.get("columns") or [])[stubs:]
    kinds = {"header_n": "表头人数", "blank": "留空", "count_only": "去重人数", "event_count": "事件数",
             "n_pct": "人数及百分比", "n_pct_events": "人数、百分比及事件数"}
    def values(items):
        return "、".join(map(str, items))
    cohorts = []
    for name, cohort in rules.get("cohorts", {}).items():
        scope = {"table": "表级人群", "subset": "表级子集", "independent": "独立口径"}
        conditions = [cohort["dataset"], scope.get(cohort.get("population_scope", "table"), "口径待确认")]
        if cohort.get("treatment_scope") == "independent":
            conditions.append("独立治疗分组")
        if cohort.get("within"):
            conditions.append(f'限定于 {cohort["within"]} 的受试者')
        for key, allowed in cohort.get("filters", {}).items():
            mode = "（去首尾空格、忽略大小写）" if key in cohort.get("case_insensitive_filters", []) else ""
            conditions.append(f"{key}{mode} 取 {values(allowed)}")
        if cohort.get("event_key"):
            conditions.append("按受试者及 " + values(cohort["event_key"]) + " 去重计事件")
        elif any(cell.get("numerator") == name and cell.get("format") in {"event_count", "n_pct_events"}
                 for cell in rules.get("cells", [])):
            conditions.append("每条符合条件的记录计一次事件")
        if cohort.get("nonmissing"):
            conditions.append(values(cohort["nonmissing"]) + " 均非缺失")
        if cohort.get("treatment_variables"):
            conditions.append(values(cohort["treatment_variables"]) + " 任一命中 " + values(cohort["treatment_values"]))
        cohorts.append(f'<dl class="count-item"><dt>{escape(name)}</dt><dd>{escape("，".join(conditions))}</dd></dl>')
    rows = []
    for rule in rules.get("records", []):
        mode = "去重投影" if rule.get("distinct") else "保留重复次数"
        parts = [rule.get("section", "primary"), values(rule["variables"]),
                 "绝对列 " + values(rule["columns"]), f"源记录核验（{mode}）",
                 rule["cohort"], "—"]
        rows.append("<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in parts) + "</tr>")
    for category in rules.get("categories", []):
        threshold = (f"（未舍入发生率 ≥ {category['min_percent']}%）"
                     if category.get("min_percent") is not None else "")
        column = f"第 {category['column']} 列去重人数" if category.get("column") else "仅核对覆盖"
        category_label = category.get("separator", " / ").join([category["variable"], *category.get("label_variables", [])])
        parts = [category.get("section", "primary"), f"标签列 {category.get('stub', 1)}",
                 column, f"{category_label} 非空分类覆盖{threshold}",
                 category["cohort"], category.get("denominator_ref") or "—"]
        rows.append("<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in parts) + "</tr>")
    for cell in rules.get("cells", []):
        col = cell["column"]
        hdr = headers[col-1].get("header", "") if 0 < col <= len(headers) else ""
        rid = cell.get("row_id")
        label = f"{rid} {labels.get(rid, '')}" if rid else "表头"
        path = [*cell.get("preceding_labels", []), label]
        parts = [cell.get("section", "primary"), " → ".join(path), f"第 {col} 列 {hdr}",
                 kinds.get(cell["format"], cell["format"]), cell.get("numerator") or "—",
                 cell.get("denominator_ref") or "—"]
        rows.append("<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in parts) + "</tr>")
    key = escape(analysis["subject_key"])
    body = (f"<p>只核验下列 {len(rows)} 个位置。人数按 {key} 去重，事件按命中记录计数。绝对列从首个展示列起算，其余列号从首个数据列起算。修改人群、治疗变量或受试者键时，请退回更新核验规则后再送审。</p>"
            + '<div class="count-grid">' + "".join(cohorts) + "</div>"
            + '<div style="overflow:auto;max-height:420px"><table><thead><tr>'
            + "".join(f"<th>{v}</th>" for v in ("分节", "行", "数据列", "检查项", "分子", "分母"))
            + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
            + section("查看核验规则 JSON", "<pre>" + escape(json.dumps(rules, ensure_ascii=False, indent=2)) + "</pre>", opened=False))
    return section(title, body, count=len(rows))


def render_counting_card(view: dict) -> str:
    c = view["counting"]
    items = [
        ("去重计数键", c["subject_key"]),
        ("分子（n）", c["numerator"] or "—"),
        ("分母（N）与百分比", c["denominator"] or "—"),
        ("Overall / 缺失处理", "\n".join(x for x in (c["overall"], f"缺失：{c['missing_rule']}" if c["missing_rule"] else "") if x) or "—"),
    ]
    cards = "".join(f'<dl class="count-item"><dt>{escape(k)}</dt><dd>{escape(v)}</dd></dl>' for k, v in items)
    return section("计数方法（分母与缺失处理规则 · 人话摘要）", f'<div class="count-grid">{cards}</div>', opened=True)


def render_study_ars_overview(study_summary: dict, *, review_path: str | None = None, total_tasks: int = 0) -> str:
    if not study_summary or not study_summary.get("table_count"):
        return ""

    def ref_chips(tables):
        return "".join(
            f'<a class="ref-chip" href="#{escape(t["id"], quote=True)}" title="{escape(t["title"])}">{escape(t["number"])}</a>'
            for t in tables
        )

    as_html = "".join(
        f'<div class="ars-item"><div class="ars-item-title">{escape(a["name"])} <span class="mono">({escape(a["id"])})</span></div>'
        f'<div class="ars-item-rule"><code>{escape(a["rule"])}</code></div>'
        f'<div class="ars-ref-links">{ref_chips(a["tables"])}</div></div>'
        for a in study_summary["analysis_sets"]
    )
    ds_html = "".join(
        f'<div class="ars-item"><div class="ars-item-title">{escape(d["name"])} <span class="mono">({escape(d["id"])})</span></div>'
        f'<div class="ars-item-rule"><code>{escape(d["rule"])}</code></div>'
        f'<div class="ars-ref-links">{ref_chips(d["tables"])}</div></div>'
        for d in study_summary["data_subsets"]
    ) or '<p class="muted" style="margin:0;font-size:12.5px">当前所有表未定义额外的表级 DataSubset。</p>'
    gf_html = "".join(
        f'<div class="ars-item"><div class="ars-item-title">{escape(g["summary"])} <span class="mono">({escape(g["id"])})</span></div>'
        f'<div class="ars-ref-links">{ref_chips(g["tables"])}</div></div>'
        for g in study_summary["column_groupings"]
    )
    m_html = "".join(
        f'<div class="ars-item"><div class="ars-item-title">{escape(m["badge"])} <span class="mono">({escape(m["id"])})</span></div>'
        f'<div class="ars-item-rule">{escape(m["summary"])}</div>'
        f'<div class="ars-ref-links">{ref_chips(m["tables"])}</div></div>'
        for m in study_summary["methods"]
    )
    opened = " open" if total_tasks >= 2 else ""
    summary_stats = (
        f'分析人群 {len(study_summary["analysis_sets"])} · 数据子集 {len(study_summary["data_subsets"])} · '
        f'列分组 {len(study_summary["column_groupings"])} · 统计方法 {len(study_summary["methods"])}'
    )
    return (
        f'<details class="study-ars"{opened}>'
        f'<summary><span>研究级公共口径总览（CDISC ARS v1.0 跨表聚合 · 一眼查一致性）</span>'
        f'<span class="pill ars">{summary_stats}</span></summary>'
        f'<div class="ars-overview-grid">'
        f'<div class="ars-group-card"><h3>分析人群 AnalysisSet <span>{len(study_summary["analysis_sets"])}</span></h3>{as_html}</div>'
        f'<div class="ars-group-card"><h3>表级数据子集 DataSubset <span>{len(study_summary["data_subsets"])}</span></h3>{ds_html}</div>'
        f'<div class="ars-group-card"><h3>列分组方案 GroupingFactor <span>{len(study_summary["column_groupings"])}</span></h3>{gf_html}</div>'
        f'<div class="ars-group-card"><h3>统计方法模板 AnalysisMethod <span>{len(study_summary["methods"])}</span></h3>{m_html}</div>'
        f"</div></details>"
    )


def render_task(
    task, picture, *, initial=False, archive=False, form_values=None, form_errors=(),
    ars_view=None, ars_json=None, review_path=None, next_pending=None,
):
    task_id = escape(task["id"], quote=True)
    initial_class = ' class="initial"' if initial else ""
    status, style = review_state(task)
    if task["state"] == "SPEC_CHANGED":
        return f'<article id="{task_id}"{initial_class}><section>标注已更新，请回到 Agent 打开新版审阅页。</section></article>'
    annotation = task["spec"]
    payload = task["payload"]
    data = {**review_fields(annotation, payload), **annotation}
    if ars_view is None or ars_json is None:
        bundle = build_study_ars_bundle(payload.get("number") or task["id"], [task])
        ars_view = bundle["table_views"][task["id"]]
        ars_json = bundle["per_table_ars"][task["id"]]

    form_id = f"review-{task_id}" if not archive and task["state"] == "SPEC_READY" and not task.get("approved_at") else None
    edit_version = escape(task.get("review_edit_token", ""))
    form = (f'<form method="post" id="{form_id}"><input type="hidden" name="task_id" value="{task_id}">'
            '<input type="hidden" name="edit_fields" value="1">'
            f'<input type="hidden" name="edit_version" value="{edit_version}"></form>') if form_id else ""

    parts = []
    if form_errors:
        parts.append('<div class="form-errors error" role="alert"><strong>请检查以下填写项</strong><ul>'
                     + "".join(f"<li>{escape(item)}</li>" for item in form_errors) + "</ul></div>")
    if data["uncertainties"]:
        parts.append('<aside class="alert"><b>模型标记的不确定点——请重点复核</b><ul>' + "".join(
            f"<li>{escape(x)}</li>" for x in data["uncertainties"]) + "</ul></aside>")
    warnings = task.get("annotation_warnings") or []
    if warnings:
        parts.append('<aside class="alert"><b>自动校验提示——请审阅确认</b><ul>' + "".join(
            f"<li>{escape(x)}</li>" for x in warnings) + "</ul></aside>")

    if "table_summary" not in annotation:
        parts.append('<p class="muted">历史标注按已有口径展示，未记录的行条件和变量以空项显示。</p>')
    elif data.get("table_summary"):
        parts.append(f'<p class="muted" style="margin:0 0 12px;font-size:13.5px"><strong>表格概要：</strong>{escape(data["table_summary"])}</p>')

    # Plan A primary review content: ARS human strip + Annotated Shell + Counting summary
    parts.append(render_ars_summary_strip(ars_view))
    parts.append(render_annotated_shell(payload["shell"], ars_view))
    parts.append(render_counting_card(ars_view))
    from .specs import shell_for_display
    parts.append(render_rule_checks(annotation.get("analysis", {}),
                                    shell_for_display(payload["shell"], annotation.get("display", {}))))

    display = annotation.get("display", {})
    for field, label in [("exhaustive_row_blocks", "互斥且穷尽的父行"), ("required_listing_columns", "Listing 不可全空的展示列")]:
        if display.get(field):
            parts.append(section(label, f'<p class="muted" style="margin:0">{escape("、".join(map(str, display[field])))}</p>'))

    # Light-edit & Advanced edit drawers (collapsed by default; auto-opened on 422 validation retry)
    if form_id:
        parts.extend(render_edit_drawers(data, form_id, form_values, opened=bool(form_errors)))

    # Reference & ARS JSON traceability drawers (collapsed at bottom)
    parts.append(section("表壳截图对照", render_shell_picture(picture), opened=False))

    ars_bar = ""
    if not archive and review_path:
        raw_tid = safe_id(task["id"])
        dl_url = escape(f"{review_path}/ars/{raw_tid}.json?download=1", quote=True)
        view_url = escape(f"{review_path}/ars/{raw_tid}.json", quote=True)
        ars_bar = (
            f'<div class="ars-bar"><span>CDISC ARS v1.0 ReportingEvent（本表独立 ARM 子集，可用于后续探索与 QC 基准）</span>'
            f'<span><a class="btn-export subtle" href="{dl_url}">下载本表 ARS JSON</a> '
            f'<a class="btn-export subtle" href="{view_url}" target="_blank" rel="noopener noreferrer">新标签查看</a></span></div>'
        )
    parts.append(section(
        "CDISC ARS v1.0 元数据（ARM JSON）",
        ars_bar + "<pre>" + escape(json.dumps(ars_json, ensure_ascii=False, indent=2)) + "</pre>",
        opened=False,
    ))
    parts.append(section(
        "统计口径及依据",
        "<dl>" + definition_rows(annotation["analysis"]) + definition_rows(annotation["display"])
        + definition_rows({"依据": annotation["sources"]}) + "</dl>",
        opened=False,
    ))
    parts.append(section("标注 JSON", "<pre>" + escape(json.dumps(annotation, ensure_ascii=False, indent=2)) + "</pre>", opened=False))

    footer_content = approval_note(task) if archive else review_actions(task, form_id, form_values, next_pending=next_pending)
    footer = f"<footer>{footer_content}</footer>" if footer_content else ""

    export_btn = ""
    if not archive and review_path:
        raw_tid = safe_id(task["id"])
        export_btn = f'<a class="btn-export subtle" href="{escape(f"{review_path}/ars/{raw_tid}.json?download=1", quote=True)}">导出本表 ARS JSON</a>'

    return f"""<article id="{task_id}"{initial_class}><section class="table-title">
      <div><div class="mono">{output_kind(payload.get("shell"))} {escape(payload["number"])} · {escape(ars_view["ars_ids"]["analysis_id"])}</div>
      <h2>{escape(payload["number"])} · {escape(annotation["display"]["title"])}</h2></div>
      <div class="title-meta">{export_btn}<span class="pill {style}">{escape(status)}</span></div>
      </section>{form}<section class="panels">{"".join(parts)}</section>
      {footer}</article>"""


def render_approval_archive(study_id, task, picture, actor):
    metadata = {"任务 ID": task["id"], "标注 SHA-256": task["spec_hash"],
                "输入快照 SHA-256": task["snapshot"], "确认时间（UTC）": task["approved_at"],
                "确认入口": actor}
    bundle = build_study_ars_bundle(study_id, [task])
    ars_view = bundle["table_views"].get(task["id"])
    ars_json = bundle["per_table_ars"].get(task["id"])
    return f"""<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'">
<title>TFL · 已确认标注存档</title><style>{CSS}</style></head>
<body><main><header class="message"><div class="mono">{escape(study_id)} · CDISC ARS v1.0</div>
<h1>已确认的 shell_annotation（批注式表壳与 ARS 存档）</h1><dl>{definition_rows(metadata)}</dl></header>
{render_task(task, picture, archive=True, ars_view=ars_view, ars_json=ars_json)}
</main></body></html>"""


def render_page(study_id, tasks, *, pictures=None, error=None, form_task_id=None, form_values=None, form_errors=(), review_path=None):
    pending_tasks = [
        {"id": safe_id(t["id"]), "number": str((t.get("payload") or {}).get("number") or t["id"])}
        for t in tasks if t["state"] == "SPEC_READY" and not t.get("approved_at")
    ]
    pending = len(pending_tasks)
    approved = sum(bool(task.get("approved_at")) for task in tasks)
    changes = sum(task["state"] == "SPEC_CHANGES_REQUESTED" for task in tasks)
    banner = f'<p class="message error" role="alert">{escape(error)}</p>' if error else ""
    review_bar = """
  <noscript>请启用 JavaScript 后重新打开页面，才能选择和提交审阅结果。</noscript>
  <section class="review-bar" aria-label="审阅操作">
    <div class="actions">
      <div><output aria-live="polite"></output>
        <small>一键批准仅勾选未选择的表，保留退回意见。刷新或关闭会丢失未提交的内容。</small></div>
      <div class="top-actions">
        <button type="button" data-approve-all disabled>一键批准</button>
        <button type="button" data-clear disabled>清空选择</button>
        <button type="button" class="primary" data-finalize disabled>最终提交</button>
      </div>
    </div>
    <div class="error" role="alert" hidden></div>
  </section>""" if pending else ""
    pictures = pictures or {}

    annotated_tasks = [t for t in tasks if t.get("state") != "SPEC_CHANGED" and t.get("spec")]
    ars_bundle = build_study_ars_bundle(study_id, annotated_tasks)

    initial = (next((task for task in tasks if task["id"] == form_task_id), None)
               or next((task for task in tasks if task["state"] == "SPEC_READY"), tasks[0] if tasks else None))
    cards, links = [], []
    selected = [".workspace:not(:has(article:target)) .review-link.initial"]
    for task in tasks:
        task_id = safe_id(task["id"])
        status, style = review_state(task)
        initial_class = " initial" if task is initial else ""
        number = escape(task.get("payload", {}).get("number", task_id))
        title = escape(task.get("spec", {}).get("display", {}).get("title", ""))
        retry = task_id == form_task_id
        view = ars_bundle["table_views"].get(task["id"])
        t_ars = ars_bundle["per_table_ars"].get(task["id"])
        next_pending = next((p for p in pending_tasks if p["id"] != task_id), None)
        cards.append(render_task(
            task, pictures.get(task_id, {}), initial=task is initial,
            form_values=form_values if retry else None,
            form_errors=form_errors if retry else (),
            ars_view=view, ars_json=t_ars, review_path=review_path, next_pending=next_pending,
        ))
        hint = f' · {view["population"]["name"][:18]}' if view else ""
        links.append(
            f'<a class="review-link {style}{initial_class}" href="#{task_id}">'
            f'<span class="nav-num">{number}</span>{" · " + title if title else ""}'
            f'<small><span>{escape(status)}</span>{escape(hint)}</small></a>'
        )
        selected.append(f'.workspace:has(article[id="{task_id}"]:target) .review-link[href="#{task_id}"]')
    selection_style = ",".join(selected) + "{outline:2px solid #2563eb;outline-offset:-2px;font-weight:600}"

    top_export = ""
    if review_path and annotated_tasks:
        dl_all = escape(f"{review_path}/ars.json?download=1", quote=True)
        view_all = escape(f"{review_path}/ars.json", quote=True)
        top_export = (
            f'<div class="top-actions">'
            f'<a class="btn-export" href="{dl_all}">导出研究级 CDISC ARS v1.0 JSON</a>'
            f'<a class="btn-export subtle" href="{view_all}" target="_blank" rel="noopener noreferrer">在线预览 ARS</a>'
            f"</div>"
        )
    study_overview = render_study_ars_overview(
        ars_bundle["study_summary"], review_path=review_path, total_tasks=len(annotated_tasks),
    )

    return f"""<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>TFL · shell_annotation 人工复核（ARS 视图）</title><style>{CSS}{selection_style}</style></head>
<body><main>
  <header class="topbar">
    <div><div class="mono">{escape(study_id)} · CDISC ARS v1.0 Driven Review</div>
    <h1>TFL 统计口径人工复核（批注式表壳）</h1>
    <p class="muted" style="margin:0">底层由 CDISC ARS v1.0 元数据驱动，界面以批注式表壳与人话规则呈现。审完回到 Agent 输入「继续」。</p></div>
    {top_export}
  </header>
  <div class="stats"><span class="pill waiting">待审阅 {pending}</span>
  <span class="pill done">已确认 {approved}</span><span class="pill">待修改 {changes}</span>
  <span class="pill ars">ARS 覆盖 {len(annotated_tasks)} 表</span></div>
  {banner}{study_overview}{review_bar}
  <div class="workspace"><nav aria-label="表格列表"><strong>表格列表（{len(tasks)}）</strong>{"".join(links)}</nav><div class="review-list">{"".join(cards)}</div></div>
</main><script>{EDIT_SCRIPT}</script></body></html>"""
