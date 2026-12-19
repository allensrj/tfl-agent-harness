/** Uses the installed Pi loader/API; no LLM request and no access to credentials. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, realpathSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { pathToFileURL, fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const piBin = process.env.PI_TEST_BIN || execFileSync("which", ["pi"], { encoding: "utf8" }).trim();
let packageRoot = dirname(realpathSync(piBin));
while (!existsSync(join(packageRoot, "package.json"))) packageRoot = dirname(packageRoot);
const { loadExtensions } = await import(pathToFileURL(join(packageRoot, "dist/core/extensions/loader.js")));
const loaded = await loadExtensions([join(root, ".pi/extensions/tfl.ts")], root);
assert.deepEqual(loaded.errors, []);
// Exercise project auto-discovery plus the explicit launcher paths (must deduplicate).
const { DefaultResourceLoader } = await import(pathToFileURL(join(packageRoot, "dist/core/resource-loader.js")));
const { SettingsManager } = await import(pathToFileURL(join(packageRoot, "dist/core/settings-manager.js")));
const loader = new DefaultResourceLoader({
  cwd: root, agentDir: mkdtempSync(join(tmpdir(), "pi-tfl-host-")), settingsManager: SettingsManager.inMemory(),
  additionalExtensionPaths: [join(root, ".pi/extensions/tfl.ts")],
  additionalSkillPaths: [join(root, ".pi/skills/tfl-workflow")], noPromptTemplates: true, noThemes: true,
});
await loader.reload({ resolveProjectTrust: async () => true });
assert.deepEqual(loader.getExtensions().errors, []);
assert.equal(loader.getExtensions().extensions.filter(e => e.resolvedPath === join(root, ".pi/extensions/tfl.ts")).length, 1);
assert.equal(loader.getSkills().skills.filter(s => s.name === "tfl-workflow").length, 1);
const extension = loaded.extensions[0];
assert.equal(extension.tools.size, 16);
assert(extension.tools.has("tfl_compare"));
assert(extension.tools.has("tfl_compare_pdf"));
assert(extension.tools.has("tfl_finalize"));
assert(extension.tools.has("tfl_draft_mode"));
assert(extension.tools.has("tfl_draft_batch"));
assert(extension.tools.has("tfl_submit_batch"));
assert(extension.tools.has("tfl_submit_sas"));
assert(extension.tools.has("tfl_revalidate"));
assert(extension.commands.has("tfl"));
assert(extension.commands.has("tfl-review"));
assert(extension.commands.has("tfl-draft-mode"));
const entries = [];
loaded.runtime.appendEntry = (customType, data) => entries.push({ type: "custom", customType, data });
const widgets = new Map();
const ui = { setStatus() {}, notify() {}, setWidget(key, value) { widgets.set(key, value); } };
const studyRoot = realpathSync(mkdtempSync(join(tmpdir(), "pi-tfl-start-")));
execFileSync(join(root, ".venv/bin/python"), ["-m", "harness.cli", "init", "--project", studyRoot], { cwd: root });
const ctx = { cwd: studyRoot, hasUI: false, ui, sessionManager: { getBranch: () => entries } };
for (const handler of extension.handlers.get("session_start")) await handler({}, { ...ctx, hasUI: true });
function renderedStartup(width = 80) {
  const factory = widgets.get("tfl-startup");
  assert.equal(typeof factory, "function", "Pi truncates string-array widgets");
  return factory().render(width).join("\n");
}
assert(renderedStartup().includes("本次希望我做什么"));
const before = await extension.handlers.get("before_agent_start")[0]({ systemPrompt: "base" }, ctx);
assert(before.systemPrompt.includes(join(studyRoot, "data")));
assert(before.systemPrompt.includes("You own the repair loop"));
const call = (name, payload) => extension.tools.get(name).definition.execute("test", payload, undefined, undefined, ctx);
const status = await call("tfl_project", { action: "status" });
assert.equal(status.details.ok, true);
assert.equal(status.details.result.project_root, studyRoot);
const directory = realpathSync(mkdtempSync(join(tmpdir(), "pi-tfl-extension-")));
const init = await call("tfl_project", { action: "init", project_root: directory });
assert.equal(init.details.ok, true);
assert.equal(entries.at(-1).data.root, directory);
const missing = await call("tfl_preprocess", {});
assert.equal(missing.details.error.code, "MATERIALS_MISSING");
assert.equal(missing.isError, true);
// Restarting the Pi extension reconstructs the selected project from Pi's own session metadata.
for (const handler of extension.handlers.get("session_start")) await handler({}, ctx);
const startupText = async () => {
  for (const handler of extension.handlers.get("session_start")) await handler({}, { ...ctx, hasUI: true });
  return renderedStartup();
};
const emptyPanel = await startupText();
for (const kind of ["shell", "tracker", "data", "define"]) assert(emptyPanel.includes("× " + kind));
assert(emptyPanel.includes("未预处理"));
const restored = await call("tfl_status", {});
assert.equal(restored.details.result.project_root, directory);
const guard = extension.handlers.get("tool_call")[0];
assert((await guard({ toolName: "write", input: { path: join(directory, ".tfl/state.sqlite") } }, ctx)).block);
assert((await guard({ toolName: "write", input: { path: join(directory, "output/shell_annotation/mock.html") } }, ctx)).block);
assert((await guard({ toolName: "bash", input: { command: "Rscript work.R" } }, ctx)).block);
for (const kind of ["data", "define", "tracker", "shell"]) {
  for (const toolName of ["write", "edit"])
    assert((await guard({ toolName, input: { path: join(directory, kind, "original") } }, ctx)).block);
}
assert((await guard({ toolName: "bash", input: { command: "python3 fix_shell.py" } }, ctx)).block);
assert.equal(await guard({ toolName: "write", input: { path: join(directory, "work/R/test.R") } }, ctx), undefined);
const demo = join(directory, "synthetic-study");
execFileSync(join(root, ".venv/bin/python"), [join(root, "scripts/create_demo.py"), demo], { cwd: root });
execFileSync(join(root, ".venv/bin/python"), ["-c", `
from copy import deepcopy
from pathlib import Path
import sys
from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph

study = Path(sys.argv[1])
shell = study / "shell/shell.docx"
doc = Document(shell)
blocks = [deepcopy(block._element) for block in doc.iter_inner_content() if isinstance(block, (Paragraph, Table))]
for block in blocks:
    doc.element.body.sectPr.addprevious(block)
doc.paragraphs[3].text = "Table 14.1.2 Demographics - Age by treatment"
doc.save(shell)
with (study / "tracker/tracker.csv").open("a") as tracker:
    tracker.write("14.1.2,Demographics - Age by treatment,ADSL,demography\\n")
`, demo], { cwd: root });
assert.equal((await call("tfl_project", { action: "status", project_root: demo })).details.ok, true);
assert.equal((await call("tfl_preprocess", {})).details.ok, true);
const spec = JSON.parse(readFileSync(join(demo, "demo-shell_annotation.json"), "utf8"));
const getShell = (input, include_image) => extension.tools.get("tfl_task").definition.execute(
  "test", { action: "get", tfl_id: spec.tfl_id, include_image }, undefined, undefined,
  { ...ctx, model: { id: "fixture", input } });
const withPicture = await getShell(["text", "image"]);
assert.equal(withPicture.details.ok, true);
const artifacts = withPicture.details.result.shell_artifacts;
assert.equal(artifacts.picture.status, "available");
assert(JSON.parse(readFileSync(artifacts.json.path, "utf8")).table);
assert.deepEqual(withPicture.content.map(part => part.type), ["text", "image"]);
assert.equal(withPicture.content[1].mimeType, "image/png");
assert.deepEqual(Buffer.from(withPicture.content[1].data, "base64"), readFileSync(artifacts.picture.path));
assert.deepEqual((await getShell(["text"])).content.map(part => part.type), ["text"]);
assert.deepEqual((await getShell(["text", "image"], false)).content.map(part => part.type), ["text"]);
const saved = await call("tfl_task", { action: "save_shell_annotation", tfl_id: spec.tfl_id, shell_annotation: spec });
assert.equal(saved.details.ok, true);
const secondId = "02_14_1_2";
const secondSpec = { ...spec, tfl_id: secondId, display: { ...spec.display, title: "Demographics - Age by treatment" } };
assert.equal((await call("tfl_task", { action: "save_shell_annotation", tfl_id: secondId, shell_annotation: secondSpec })).details.ok, true);
const pendingPanel = await startupText();
for (const width of [40, 80, 120]) {
  const panel = renderedStartup(width);
  for (const label of ["shell_annotation", "出表", "本次希望我做什么？"]) assert(panel.includes(label), panel);
  assert(!panel.includes("widget truncated"));
}
for (const label of ["四类已到位", "已完成 · 2 张表", "已标注 2/2 张", "待审阅 2", "已出 0/2 张"])
  assert(pendingPanel.includes(label), pendingPanel);
const getTask = async () => (await call("tfl_task", { action: "get", tfl_id: spec.tfl_id })).details.result;
const saveSpec = async () => (await call("tfl_task", { action: "save_shell_annotation", tfl_id: spec.tfl_id, shell_annotation: spec })).details.result;
const shutdown = async () => {
  for (const handler of extension.handlers.get("session_shutdown")) await handler({}, ctx);
};
const post = (url, fields, origin = new URL(url).origin) => fetch(url, {
  method: "POST", headers: { Origin: origin }, body: new URLSearchParams({ task_id: spec.tfl_id, ...fields }),
  redirect: "manual",
});

try {
  const sasRef = await call("tfl_reference", { language: "sas", tfl_id: spec.tfl_id });
  assert.equal(sasRef.details.result.reference.template, "demography_baseline");
  const review = await call("tfl_confirm_shell_annotation", {});
  assert.equal(review.details.result.state, "WAITING_HUMAN");
  assert.deepEqual(review.details.result.tfl_ids, [spec.tfl_id, secondId]);
  const url = review.details.result.review_url;
  assert.equal(new URL(url).hostname, "127.0.0.1");
  assert.equal((await getTask()).state, "SHELL_ANNOTATION_READY");
  const html = await (await fetch(url)).text();
  assert(html.includes("shell_annotation 人工复核") && html.includes("表壳对照") && html.includes("TRT01A"));
  assert(html.includes("表壳截图对照"));
  assert(html.includes(`class="review-link waiting initial" href="#${spec.tfl_id}"`));
  assert(html.includes("Demographics - Age by treatment"));
  for (const heading of ["表格概要","源数据集","列（治疗组）变量定义","行定义（表格骨架）","表级筛选条件","计数方法"]) assert(html.includes(heading));
  assert(!html.includes(saved.details.result.shell_annotation_hash));
  assert.equal((await post(url, { decision: "approve" }, "https://example.invalid")).status, 403);
  assert.equal((await post(url, { decision: "request_changes" })).status, 422);
  assert.equal((await post(url, { decision: "request_changes", comment: "请补充说明 <review-note>" })).status, 303);
  const returned = await getTask();
  assert.equal(returned.state, "SHELL_ANNOTATION_CHANGES_REQUESTED");
  assert.equal(returned.shell_annotation_review_feedback, "请补充说明 <review-note>");
  const returnedHtml = await (await fetch(url)).text();
  assert(returnedHtml.includes("&lt;review-note&gt;"));

  spec.analysis.methods += " Verify sample SD.";
  await saveSpec();
  assert.equal((await post(url, { decision: "approve" })).status, 409);
  assert.equal((await getTask()).state, "SHELL_ANNOTATION_READY");
  const reopened = await call("tfl_confirm_shell_annotation", { tfl_id: spec.tfl_id });
  const revisedUrl = reopened.details.result.review_url;
  assert.equal((await post(revisedUrl, { decision: "approve" })).status, 303);
  assert.equal((await getTask()).state, "SHELL_ANNOTATION_APPROVED");
  const approvedHtml = await (await fetch(revisedUrl)).text();
  assert(approvedHtml.includes("标注已确认"));
  assert(approvedHtml.includes(`class="review-link done initial" href="#${spec.tfl_id}"`));

  const remainingReview = await call("tfl_confirm_shell_annotation", {});
  const remainingUrl = remainingReview.details.result.review_url;
  const remainingHtml = await (await fetch(remainingUrl)).text();
  assert(remainingHtml.includes(`class="review-link done" href="#${spec.tfl_id}"`));
  assert(remainingHtml.includes(`class="review-link waiting initial" href="#${secondId}"`));
  const lastApproval = await post(remainingUrl, { task_id: secondId, decision: "approve" });
  assert.equal(lastApproval.status, 303);
  assert(lastApproval.headers.get("Location").endsWith(`#${secondId}`));
  const allApprovedHtml = await (await fetch(remainingUrl)).text();
  assert(allApprovedHtml.includes(`class="review-link done" href="#${secondId}"`));
  assert.equal((await call("tfl_confirm_shell_annotation", {})).details.result.state, "NO_PENDING_SHELL_ANNOTATIONS");
  console.log("Pi extension loaded. Local browser review, feedback, stale revision, approved sidebar on refresh, and resume passed.");
} finally {
  await shutdown();
}
