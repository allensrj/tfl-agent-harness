/** Verifies Pi-side P0/P1/P2 fixes: subagent runtime feedback, non-stale startup summary, data/.tfl read guard, NL draft mode. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createServer } from "node:http";
import { once } from "node:events";
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const piBin = process.env.PI_TEST_BIN || execFileSync("which", ["pi"], { encoding: "utf8" }).trim();
let packageRoot = dirname(realpathSync(piBin));
while (!existsSync(join(packageRoot, "package.json"))) packageRoot = dirname(packageRoot);
const { loadExtensions } = await import(pathToFileURL(join(packageRoot, "dist/core/extensions/loader.js")));
const extensionPath = join(root, ".pi/extensions/tfl.ts");
const temporary = realpathSync(mkdtempSync(join(tmpdir(), "pi-tfl-remediation-")));
const study = join(temporary, "study");
const config = join(temporary, "agent");

let seenRunErrors;
const server = createServer(async (request, response) => {
  const buffers = [];
  for await (const chunk of request) buffers.push(chunk);
  const body = JSON.parse(Buffer.concat(buffers));
  const toolMsgs = body.messages.filter(m => m.role === "tool");
  for (const msg of toolMsgs) {
    const parsed = JSON.parse(msg.content);
    if (parsed.previous_attempt?.run?.errors) {
      seenRunErrors = parsed.previous_attempt.run.errors;
    }
  }
  const nextCall = toolMsgs.length === 0
    ? ["tfl_draft_context", {}]
    : toolMsgs.length === 1
      ? ["tfl_return_draft", { status: "ready", code: "print('fixed')" }]
      : undefined;
  const delta = nextCall
    ? { role: "assistant", tool_calls: [{ index: 0, id: "c1", type: "function", function: { name: nextCall[0], arguments: JSON.stringify(nextCall[1]) } }] }
    : { role: "assistant", content: "Done." };
  response.writeHead(200, { "Content-Type": "text/event-stream" });
  response.write(`data: ${JSON.stringify({ id: "1", object: "chat.completion.chunk", created: 1, model: "fixture", choices: [{ index: 0, delta, finish_reason: null }] })}\n\n`);
  response.write(`data: ${JSON.stringify({ id: "1", object: "chat.completion.chunk", created: 1, model: "fixture", choices: [{ index: 0, delta: {}, finish_reason: nextCall ? "tool_calls" : "stop" }] })}\n\n`);
  response.end("data: [DONE]\n\n");
});
server.listen(0, "127.0.0.1");
await once(server, "listening");

const prevAgent = process.env.PI_CODING_AGENT_DIR;
const prevLaunch = process.env.TFL_LAUNCH_PROJECT;
try {
  const python = join(root, ".venv/bin/python");
  execFileSync(python, [join(root, "scripts/create_demo.py"), study], { cwd: root });
  const backend = (op, payload = {}) => JSON.parse(execFileSync(python, ["-m", "harness.cli",
    op, "--project", study, "--payload", JSON.stringify(payload)], { cwd: root, encoding: "utf8" })).result;
  backend("preprocess");
  const spec = JSON.parse(readFileSync(join(study, "demo-shell_annotation.json"), "utf8"));
  const saved = backend("save-spec", { tfl_id: spec.tfl_id, spec });
  backend("approve-spec", { tfl_id: spec.tfl_id, spec_hash: saved.spec_hash, actor: "fixture" });

  // Inject a failed r_execution attempt with run.errors into SQLite so subagent must see run.errors!
  execFileSync(python, ["-c", `
import json, sys
from pathlib import Path
from harness.store import Store
study = Path(sys.argv[1])
spec_hash = sys.argv[2]
store = Store(study / ".tfl")
task = store.task("01_14_1_1")
d = study / ".tfl/attempts/01_14_1_1/a_1111222233334444"
d.mkdir(parents=True)
(d / "program.R").write_text("stop('Column FOO missing')")
report = {
    "tfl_id": "01_14_1_1", "attempt_id": "a_1111222233334444", "spec_hash": spec_hash,
    "snapshot": task["snapshot"], "table_fingerprint": task["payload"]["table_fingerprint"],
    "status": "AUTO_CHECK_FAILED", "failure_stage": "r_execution", "language": "r",
    "remaining_attempts": 4, "static": {"counts": {"error": 0}, "issues": []},
    "run": {"status": "failed", "returncode": 1, "timeout": False, "warning_count": 0,
            "errors": ["Error in mutate(): ! Column FOO does not exist"], "warnings": []},
}
store.begin_attempt("a_1111222233334444", "01_14_1_1", "fp", "ch", d, report)
store.finish_attempt("a_1111222233334444", "01_14_1_1", report)
store.close()
`, study, saved.spec_hash], { cwd: root });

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
  const ext = loaded.extensions[0];
  const entries = [];
  loaded.runtime.appendEntry = (customType, data) => entries.push({ type: "custom", customType, data });
  const ctx = { cwd: study, model: { provider: "tfltest", id: "fixture" }, hasUI: false,
    sessionManager: { getBranch: () => entries }, ui: { setStatus() {}, notify() {}, setWidget() {} } };

  // 1. session_start -> before_agent_start injects startup summary ONCE, not on turn 2!
  for (const h of ext.handlers.get("session_start")) await h({}, ctx);
  const turn1 = await ext.handlers.get("before_agent_start")[0]({ systemPrompt: "base" }, ctx);
  const turn2 = await ext.handlers.get("before_agent_start")[0]({ systemPrompt: "base" }, ctx);
  assert(turn1.systemPrompt.includes("Startup observation"));
  assert(!turn2.systemPrompt.includes("Startup observation"));

  // 2. tool_call blocks read/grep/ls on data/, .tfl/, parent dir, and sibling study dirs
  const guard = ext.handlers.get("tool_call")[0];
  assert((await guard({ toolName: "read", input: { path: join(study, "data/adsl.xpt") } }, ctx)).block);
  assert((await guard({ toolName: "grep", input: { path: join(study, ".tfl/state.sqlite") } }, ctx)).block);
  assert((await guard({ toolName: "ls", input: { path: ".." } }, ctx)).block);
  assert((await guard({ toolName: "read", input: { path: join(temporary, "other-study/secret.json") } }, ctx)).block);
  assert.equal(await guard({ toolName: "read", input: { path: join(study, "work/R/a.R") } }, ctx), undefined);
  assert.equal(await guard({ toolName: "read", input: { path: join(root, ".pi/skills/tfl-workflow/SKILL.md") } }, ctx), undefined);

  // 3. Natural sentence draft mode choice works!
  entries.push({ type: "message", message: { role: "user", content: "好的，请用子 Agent 并行生成草稿。" } });
  const modeRes = await ext.tools.get("tfl_draft_mode").definition.execute("t", { action: "select" }, undefined, undefined, ctx);
  assert.equal(modeRes.details.result.mode, "subagents");

  // 4. Subagent receives previous_attempt.run.errors, supports large batches, AND writes filtered .tfl/draft_runs jsonl log!
  const maxDrafts = ext.tools.get("tfl_draft_batch").definition.parameters.properties.tfl_ids.maxItems;
  assert(maxDrafts >= 50, `Expected maxItems >= 50, got ${maxDrafts}`);
  const batchRes = await ext.tools.get("tfl_draft_batch").definition.execute("t", {
    tfl_ids: ["01_14_1_1"], language: "r", concurrency: 1,
  }, undefined, undefined, ctx);
  assert.equal(batchRes.details.result.drafts[0].status, "DRAFT_READY");
  assert.deepEqual(seenRunErrors, ["Error in mutate(): ! Column FOO does not exist"]);
  const runsRoot = join(study, ".tfl/draft_runs");
  assert(existsSync(runsRoot));
  const batchDirs = readdirSync(runsRoot);
  assert(batchDirs.length >= 1);
  const logFile = join(runsRoot, batchDirs[0], "01_14_1_1.jsonl");
  assert(existsSync(logFile));
  const logLines = readFileSync(logFile, "utf8").trim().split("\n").filter(Boolean).map(l => JSON.parse(l));
  assert(logLines.length > 0 && !logLines.some(e => e.type === "message_update"));

  console.log("Pi P0/P1/P2 remediation smoke assertions passed.");
} finally {
  if (prevAgent === undefined) delete process.env.PI_CODING_AGENT_DIR;
  else process.env.PI_CODING_AGENT_DIR = prevAgent;
  if (prevLaunch === undefined) delete process.env.TFL_LAUNCH_PROJECT;
  else process.env.TFL_LAUNCH_PROJECT = prevLaunch;
  server.closeAllConnections();
  server.close();
  rmSync(temporary, { recursive: true, force: true });
}
