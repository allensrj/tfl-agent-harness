/** Exercises actual Pi child processes against an in-process mock model endpoint. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createServer } from "node:http";
import { once } from "node:events";
import { setTimeout as delay } from "node:timers/promises";
import { existsSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync, mkdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const piBin = process.env.PI_TEST_BIN || execFileSync("which", ["pi"], { encoding: "utf8" }).trim();
let packageRoot = dirname(realpathSync(piBin));
while (!existsSync(join(packageRoot, "package.json"))) packageRoot = dirname(packageRoot);
const { loadExtensions } = await import(pathToFileURL(join(packageRoot, "dist/core/extensions/loader.js")));
const extensionPath = join(root, ".pi/extensions/tfl.ts");
const temporary = realpathSync(mkdtempSync(join(tmpdir(), "pi-tfl-worker-test-")));
const study = join(temporary, "study");
const config = join(temporary, "agent");
const tflId = "01_14_1_1";
const secondId = "02_14_1_2";
const tableIds = [tflId, secondId];
const calls = [];
let serverError;
let stall;
let notifyStarted;
let parallelStart;
const server = createServer(async (request, response) => {
  try {
    const buffers = [];
    for await (const chunk of request) buffers.push(chunk);
    const body = JSON.parse(Buffer.concat(buffers));
    assert.match(request.url, /\/chat\/completions$/);
    assert.deepEqual(body.tools.map(tool => tool.function.name).sort(),
      ["tfl_draft_context", "tfl_draft_previous", "tfl_draft_reference", "tfl_return_draft"].sort());
    const transcript = JSON.stringify(body.messages);
    const assignedId = tableIds.find(id => transcript.includes(`tfl_id=${id}`));
    assert(assignedId);
    assert(!tableIds.some(id => id !== assignedId && transcript.includes(id)));
    assert(!transcript.includes("tfl_submit_r"));
    assert(!transcript.includes("DEMO-001"));
    for (const message of body.messages.filter(message => message.role === "tool")) {
      const content = JSON.parse(message.content);
      if (content.task) {
        assert.equal(content.tfl_id, assignedId);
        assert.equal(content.task_detail, "summary");
        assert.equal(content.shell_annotation.tfl_id, assignedId);
        const images = body.messages.flatMap(message => Array.isArray(message.content) ?
          message.content.filter(part => part.type === "image_url") : []);
        assert.equal(images.length, 1);
        assert.equal(images[0].image_url.url, "data:image/png;base64," +
          readFileSync(content.shell_artifacts.picture.path).toString("base64"));
      }
    }
    if (stall) {
      notifyStarted();
      return;
    }
    const toolCount = body.messages.filter(message => message.role === "tool").length;
    if (parallelStart && toolCount === 0) {
      parallelStart.ids.add(assignedId);
      if (parallelStart.ids.size === 2) parallelStart.release();
      await Promise.race([parallelStart.ready, delay(5000).then(() => { throw new Error("Workers did not start concurrently"); })]);
    }
    const draft = transcript.includes("language=sas")
      ? { status: "ready", code: "data work.demo; run;", report_spec: { title: "Demo", columns: [{ name: "ROW", label: "Statistic" }] } }
      : { status: "ready", code: "print(1)" };
    const nextCall = toolCount === 0 ? ["tfl_draft_context", {}] : toolCount === 1 ? ["tfl_return_draft", draft] : undefined;
    calls.push(nextCall?.[0] ?? "complete");
    const id = `mock-${calls.length}`;
    const delta = nextCall ? { role: "assistant", tool_calls: [{ index: 0, id, type: "function",
      function: { name: nextCall[0], arguments: JSON.stringify(nextCall[1]) } }] }
      : { role: "assistant", content: "Draft returned." };
    const chunk = { id, object: "chat.completion.chunk", created: 1, model: "fixture",
      choices: [{ index: 0, delta, finish_reason: null }] };
    response.writeHead(200, { "Content-Type": "text/event-stream" });
    response.write(`data: ${JSON.stringify(chunk)}\n\n`);
    response.write(`data: ${JSON.stringify({ ...chunk, choices: [{ index: 0, delta: {},
      finish_reason: nextCall ? "tool_calls" : "stop" }] })}\n\n`);
    response.end("data: [DONE]\n\n");
  } catch (error) {
    serverError = error;
    response.writeHead(400).end('{"error":{"message":"mock fixture assertion failed"}}');
  }
});
server.listen(0, "127.0.0.1");
await once(server, "listening");

const previousAgentDir = process.env.PI_CODING_AGENT_DIR;
const previousLaunch = process.env.TFL_LAUNCH_PROJECT;
try {
  const python = join(root, ".venv/bin/python");
  execFileSync(python, [join(root, "scripts/create_demo.py"), study], { cwd: root });
  execFileSync(python, ["-c", `
from copy import deepcopy
from pathlib import Path
import sys
from docx import Document

study = Path(sys.argv[1])
shell = study / "shell/shell.docx"
doc = Document(shell)
for block in list(doc.iter_inner_content()):
    doc.element.body.sectPr.addprevious(deepcopy(block._element))
doc.paragraphs[3].text = "Table 14.1.2 Demographics - Age by treatment"
doc.save(shell)
with (study / "tracker/tracker.csv").open("a") as tracker:
    tracker.write("14.1.2,Demographics - Age by treatment,ADSL,demography\\n")
`, study], { cwd: root });
  const backend = (operation, payload = {}) => JSON.parse(execFileSync(python, ["-m", "harness.cli",
    operation, "--project", study, "--payload", JSON.stringify(payload)], { cwd: root, encoding: "utf8" })).result;
  backend("preprocess");
  const spec = JSON.parse(readFileSync(join(study, "demo-shell_annotation.json"), "utf8"));
  const saved = backend("save-spec", { tfl_id: tflId, spec });
  mkdirSync(config);
  writeFileSync(join(config, "models.json"), JSON.stringify({ providers: {
    tfltest: { baseUrl: `http://127.0.0.1:${server.address().port}/v1`, api: "openai-completions",
      apiKey: "mock-key", models: [{ id: "fixture", input: ["text", "image"], maxTokens: 4096, contextWindow: 64000 }] },
  } }));
  process.env.PI_CODING_AGENT_DIR = config;
  process.env.TFL_LAUNCH_PROJECT = study;
  const loaded = await loadExtensions([extensionPath], root);
  assert.deepEqual(loaded.errors, []);
  loaded.runtime.getThinkingLevel = () => "off";
  const extension = loaded.extensions[0];
  const definition = extension.tools.get("tfl_draft_batch").definition;
  const modeTool = extension.tools.get("tfl_draft_mode").definition;
  const entries = [];
  loaded.runtime.appendEntry = (customType, data) => entries.push({ type: "custom", customType, data });
  let choice;
  let prompts = 0;
  const ctx = { cwd: study, model: { provider: "tfltest", id: "fixture" }, hasUI: true,
    sessionManager: { getBranch: () => entries },
    ui: {
      select(_title, options) {
        assert.equal(options.length, 2);
        prompts++;
        return choice === undefined ? undefined : options[choice];
      },
      notify() {},
    },
  };
  const mode = (action, context = ctx) => modeTool.execute("test", { action }, undefined, undefined, context);
  const reply = (content) => entries.push({ type: "message", message: { role: "user", content } });
  const run = (language, ids, signal, context = ctx) => definition.execute("test", {
    tfl_ids: ids, language, concurrency: 2,
  }, signal, undefined, context);
  const pending = await mode("select");
  assert.equal(pending.details.error.code, "DRAFT_MODE_APPROVAL_REQUIRED");
  assert.equal(prompts, 0);
  assert.equal(calls.length, 0);
  backend("approve-spec", { tfl_id: tflId, spec_hash: saved.spec_hash, actor: "test-fixture" });

  reply("继续");
  assert.equal((await mode("status")).details.result.mode, "unset");
  assert.equal((await run("r", [tflId])).details.error.code, "SUBAGENTS_NOT_SELECTED");
  assert.equal((await mode("select")).details.result.choice_required, true);
  assert.equal(prompts, 1);
  assert.equal(calls.length, 0);

  choice = 0;
  assert.equal((await mode("select")).details.result.mode, "serial");
  assert.equal((await run("r", [tflId])).details.error.code, "SUBAGENTS_NOT_SELECTED");
  assert.equal((await mode("select")).details.result.mode, "serial");
  assert.equal(prompts, 2);
  assert.equal(calls.length, 0);

  reply("用子 Agent。");
  assert.equal((await mode("select")).details.result.mode, "subagents");
  assert.equal(prompts, 2);
  const otherBranch = { ...ctx, sessionManager: { getBranch: () => [] } };
  assert.equal((await mode("status", otherBranch)).details.result.mode, "unset");
  assert.equal((await run("r", [tflId], undefined, otherBranch)).details.error.code, "SUBAGENTS_NOT_SELECTED");
  const otherStudy = { ...ctx, cwd: temporary };
  assert.equal((await mode("status", otherStudy)).details.result.mode, "unset");

  for (const language of ["r", "sas"]) {
    const result = await run(language, [tflId, "99_14_1_99"]);
    assert.ifError(serverError);
    assert.equal(result.details.ok, true, JSON.stringify(result.details));
    const [ready, unknown] = result.details.result.drafts;
    assert.equal(ready.status, "DRAFT_READY", JSON.stringify(ready));
    assert.equal(unknown.status, "UNKNOWN_TASK");
    assert.equal(ready.submission.shell_annotation_hash, saved.spec_hash);
    assert.equal(readFileSync(ready.submission.program_path, "utf8"),
      language === "r" ? "print(1)" : "data work.demo; run;");
    assert(ready.submission.program_path.startsWith(join(study, "work", language === "r" ? "R" : "SAS", "subagents") + "/"));
    assert(!result.content[0].text.includes("print(1)") && !result.content[0].text.includes("work.demo"));
    assert.equal(Boolean(ready.submission.report_spec), language === "sas");
    assert.deepEqual(backend("attempts", { tfl_id: tflId }).attempts, []);
  }
  assert.deepEqual(calls, ["tfl_draft_context", "tfl_return_draft", "complete",
    "tfl_draft_context", "tfl_return_draft", "complete"]);

  const second = backend("save-spec", { tfl_id: secondId, spec: { ...spec, tfl_id: secondId } });
  backend("approve-spec", { tfl_id: secondId, spec_hash: second.spec_hash, actor: "test-fixture" });
  parallelStart = { ids: new Set() };
  parallelStart.ready = new Promise(resolvePromise => { parallelStart.release = resolvePromise; });
  const parallel = await run("r", tableIds);
  assert.ifError(serverError);
  assert.deepEqual([...parallelStart.ids].sort(), tableIds);
  assert.deepEqual(parallel.details.result.drafts.map(item => [item.tfl_id, item.status]),
    tableIds.map(id => [id, "DRAFT_READY"]));
  parallelStart = undefined;

  stall = true;
  const requestStarted = new Promise(resolvePromise => { notifyStarted = resolvePromise; });
  const controller = new AbortController();
  const cancelled = run("r", [tflId], controller.signal);
  await Promise.race([requestStarted, cancelled]);
  controller.abort();
  const result = await cancelled;
  assert.ifError(serverError);
  assert.equal(result.details.result.drafts[0].status, "CANCELLED");
  await extension.commands.get("tfl-draft-mode").handler("serial", ctx);
  assert.equal((await mode("status")).details.result.mode, "serial");
  assert.equal((await run("r", [tflId])).details.error.code, "SUBAGENTS_NOT_SELECTED");
  console.log("Pi drafting opt-in, scoped child tools, human approval, overlapping R/SAS drafts and cancellation passed.");
} finally {
  if (previousAgentDir === undefined) delete process.env.PI_CODING_AGENT_DIR;
  else process.env.PI_CODING_AGENT_DIR = previousAgentDir;
  if (previousLaunch === undefined) delete process.env.TFL_LAUNCH_PROJECT;
  else process.env.TFL_LAUNCH_PROJECT = previousLaunch;
  server.closeAllConnections();
  server.close();
  rmSync(temporary, { recursive: true, force: true });
}
