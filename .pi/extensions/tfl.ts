/** Pi 1.4 adapter. All domain logic lives in the host-neutral Python JSON service. */
import { spawn } from "node:child_process";
import { existsSync, lstatSync, readFileSync, realpathSync, statSync } from "node:fs";
import { dirname, join, resolve, sep } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { Text } from "@earendil-works/pi-tui";
import { Type } from "@earendil-works/pi-ai";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { draftBatch, MAX_DRAFTS, registerDraftWorker, sasAdditionalReports, sasReportParameters } from "../support/tfl-drafts.ts";
import { shellPictureContent } from "../support/tfl-shell-picture.ts";
import { submitBatch } from "../support/tfl-submit-batch.ts";

type DraftMode = "serial" | "subagents";
const DRAFT_MODE_ENTRY = "tfl-draft-mode";
const DRAFT_MODE_LABELS = { serial: "主 Agent 逐表编写", subagents: "子 Agent 并行生成草稿" };
const isDraftMode = (value: unknown): value is DraftMode => value === "serial" || value === "subagents";

const EXTENSION_PATH = fileURLToPath(import.meta.url);
const HARNESS_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const SKILL = join(HARNESS_ROOT, ".pi/skills/tfl-workflow/SKILL.md");
const CONFIG = "tfl-project.json";
const textResult = (data: any, isError = false, compact = false) => ({
  content: [{ type: "text" as const, text: JSON.stringify(data, null, compact ? undefined : 2) }], details: data, isError,
});

function discover(cwd: string) {
  let candidate = resolve(cwd);
  while (true) {
    if (existsSync(join(candidate, CONFIG))) return candidate;
    const parent = dirname(candidate);
    if (parent === candidate) return resolve(cwd);
    candidate = parent;
  }
}

function backendPython() {
  return process.env.TFL_HARNESS_PYTHON ||
    (existsSync(join(HARNESS_ROOT, ".venv/bin/python")) ? join(HARNESS_ROOT, ".venv/bin/python") :
      existsSync(join(HARNESS_ROOT, ".venv/Scripts/python.exe")) ? join(HARNESS_ROOT, ".venv/Scripts/python.exe") : "python3");
}

function savedDraftMode(ctx: ExtensionContext, projectRoot: string): DraftMode | "unset" {
  let mode: DraftMode | "unset" = "unset";
  for (const entry of ctx.sessionManager.getBranch()) {
    if (entry.type !== "custom" || entry.customType !== DRAFT_MODE_ENTRY) continue;
    const data = entry.data as { project_root?: string; mode?: unknown } | undefined;
    if (data?.project_root === projectRoot && isDraftMode(data.mode)) mode = data.mode;
  }
  return mode;
}

function explicitDraftModeReply(ctx: ExtensionContext, projectRoot: string): DraftMode | undefined {
  const entry = ctx.sessionManager.getBranch().findLast(item => {
    if (item.type === "custom" && item.customType === DRAFT_MODE_ENTRY) {
      return (item.data as { project_root?: string } | undefined)?.project_root === projectRoot;
    }
    return item.type === "message" && item.message.role === "user";
  });
  if (entry?.type !== "message" || entry.message.role !== "user") return;
  const { content } = entry.message;
  const parts = typeof content === "string" ? undefined : content.filter(part => part.type === "text");
  const text = typeof content === "string" ? content
    : parts?.length === content.length ? parts.map(part => part.text).join(" ") : "";
  // Recognize clear user draft-mode choices (both standalone replies and unambiguous sentences).
  const answer = text.normalize("NFKC").toLowerCase().replace(/\s+/g, "").replace(/[.!。！,，]+$/g, "");
  const wantsSerial = /^(?:serial|串行|主agent(?:逐表编写)?|(?:不|别)(?:使用|用|开)子agent)$/.test(answer)
    || (/(?:主agent|串行|逐表编写|(?:不|别)(?:使用|用|开)子agent)/.test(answer)
        && !/(?:用|使用|开启?|选|改用|走)子agent|并行/.test(answer));
  const wantsSubagents = /^(?:subagents|子agent|并行|(?:使用|用|开)子agent(?:并行)?|子agent并行生成草稿)$/.test(answer)
    || (/(?:(?:请|改|选|使)?(?:用|开)子agent|子agent并行|并行生成草稿)/.test(answer)
        && !/(?:不|别)(?:使用|用|开)子agent|串行|主agent/.test(answer));
  if (wantsSerial && !wantsSubagents) return "serial";
  if (wantsSubagents && !wantsSerial) return "subagents";
}

export function callBackend(operation: string, projectRoot: string, payload: unknown = {}, signal?: AbortSignal): Promise<any> {
  return new Promise((resolvePromise, reject) => {
    if (signal?.aborted) return reject(new Error("操作已取消。"));
    const child = spawn(backendPython(), ["-m", "harness.cli", "rpc"], {
      cwd: HARNESS_ROOT, stdio: ["pipe", "pipe", "pipe"],
      env: { ...process.env, PYTHONUTF8: "1", PYTHONDONTWRITEBYTECODE: "1" },
    });
    let stdout = "", stderr = "";
    let oversized = false;
    let responseBytes = 0;
    let killTimer: ReturnType<typeof setTimeout> | undefined;
    const abort = () => {
      child.kill("SIGTERM");
      killTimer = setTimeout(() => child.kill("SIGKILL"), 20_000);
    };
    const timeout = setTimeout(abort, 660_000);
    signal?.addEventListener("abort", abort, { once: true });
    child.stdout.setEncoding("utf8");
    child.stderr.setEncoding("utf8");
    child.stdout.on("data", (chunk) => {
      if (oversized) return;
      responseBytes += Buffer.byteLength(chunk);
      if (responseBytes > 8 * 1024 * 1024) {
        oversized = true;
        abort();
      } else stdout += chunk;
    });
    child.stderr.on("data", (chunk) => { stderr = (stderr + chunk).slice(-4000); });
    child.stdin.on("error", () => { /* child exit is handled below */ });
    const cleanup = () => {
      clearTimeout(timeout);
      if (killTimer) clearTimeout(killTimer);
      signal?.removeEventListener("abort", abort);
    };
    child.on("error", (error) => { cleanup(); reject(new Error(`无法启动 TFL 后端：${error.message}。请运行 scripts/setup.sh（Windows CMD 请运行 scripts\\setup.bat）。`)); });
    child.on("close", () => {
      cleanup();
      if (oversized) return resolvePromise({ ok: false, error: { code: "RESPONSE_TOO_LARGE",
        message: "响应超过 8 MiB。使用 tfl_status 分页查看尝试，按 attempt_id、report_id 读取报告。" } });
      try { resolvePromise(JSON.parse(stdout)); }
      catch { reject(new Error(signal?.aborted ? "TFL 操作已取消。" : `后端没有返回 JSON；请检查 Python 环境。${stderr.slice(-1000)}`)); }
    });
    child.stdin.end(JSON.stringify({ project_root: projectRoot, terminology: "shell_annotation", operation, payload }));
  });
}

type ReviewResponse = {
  ok: boolean;
  result?: { state: string; message: string; review_url?: string };
  error?: { code: string; message: string };
};

function startReview(projectRoot: string, payload: { tfl_id?: string; shell_annotation_hash?: string }) {
  const child = spawn(backendPython(), ["-u", "-m", "harness.review"], {
    cwd: HARNESS_ROOT, stdio: ["pipe", "pipe", "pipe"],
    env: { ...process.env, PYTHONUTF8: "1" },
  });
  let stderr = "";
  let exited = false;
  child.stderr.setEncoding("utf8").on("data", chunk => { stderr = (stderr + chunk).slice(-2000); });
  const lines = createInterface({ input: child.stdout });
  const stop = () => {
    lines.close();
    try { child.stdin.end(); } catch { /* already closed */ }
    if (exited || child.killed) return;
    const termTimer = setTimeout(() => {
      if (exited) return;
      try { child.kill("SIGTERM"); } catch { /* ignore */ }
      const killTimer = setTimeout(() => {
        if (!exited) {
          try { child.kill("SIGKILL"); } catch { /* ignore */ }
        }
      }, 2_000);
      killTimer.unref();
    }, 3_000);
    termTimer.unref();
  };
  const ready = new Promise<ReviewResponse>((resolvePromise, reject) => {
    const timeout = setTimeout(() => {
      stop();
      reject(new Error("localhost 审阅页启动超时。"));
    }, 15_000);
    child.once("error", error => { exited = true; clearTimeout(timeout); lines.close(); reject(error); });
    child.once("close", () => {
      exited = true;
      clearTimeout(timeout);
      lines.close();
      const detail = stderr.trim() ? `：${stderr.trim().slice(-400)}` : "。";
      reject(new Error(`localhost 审阅服务已退出${detail}`));
    });
    lines.once("line", line => {
      clearTimeout(timeout);
      try { resolvePromise(JSON.parse(line)); }
      catch (error) { reject(error); }
    });
  });
  child.stdin.on("error", () => { /* startup/exit is handled by ready */ });
  child.stdin.write(JSON.stringify({ project_root: projectRoot, payload }) + "\n");
  return { child, ready, stop };
}

function openReviewBrowser(url: string) {
  // Interactive hosts open the browser; headless clients can use the returned URL.
  const launch = process.platform === "darwin" ? ["open", url] :
    process.platform === "win32" ? ["rundll32.exe", "url.dll,FileProtocolHandler", url] : ["xdg-open", url];
  const browser = spawn(launch[0], launch.slice(1), { stdio: "ignore" });
  browser.on("error", () => { /* the tool and notification also show the URL */ });
  browser.unref();
}

interface StartupTask {
  id: string;
  requires_revalidation?: string[];
  state: string;
  approved_at?: string;
  shell_annotation_hash?: string;
  languages: Record<string, { validated_attempt?: string; files_present?: boolean; landscape_checked?: boolean; statistical_acceptance?: string }>;
}

interface StartupStatus {
  study_id: string;
  configured: boolean;
  materials: Record<string, string[]>;
  inputs_current?: boolean;
  input_status?: { code: string; message: string };
  tasks: StartupTask[];
  target_languages?: string[];
}

function startupPanel(root: string, status: StartupStatus): string[] {
  const lines = [`TFL 研究状态 · ${status.configured ? status.study_id : "项目未配置"}`, root, ""];
  const materials = ["shell", "tracker", "data", "define"];
  const present = materials.filter(kind => status.materials[kind]?.length).length;
  lines.push(`输入材料  ${present === 4 ? "四类已到位" : `${present}/4 类已到位`}`);
  for (const kind of materials) {
    const files = status.materials[kind] || [];
    const ambiguous = (kind === "tracker" || kind === "define") && files.length > 1;
    const mark = !files.length ? "×" : ambiguous ? "!" : "✓";
    const detail = !files.length ? "缺少" : ambiguous ? `${files.length} 份，待选择` : `已有 ${files.length} 份`;
    lines.push(`  ${mark} ${kind.padEnd(8)}${detail}`);
  }
  const tasks = status.tasks;
  const count = tasks.length;
  const stale = status.input_status?.code === "INPUT_CHANGED";
  let preprocessing = "未预处理";
  if (!status.configured) preprocessing = "未配置研究目录";
  else if (status.inputs_current) preprocessing = `已完成 · ${count} 张表`;
  else if (stale) preprocessing = "材料或工作表已变更，需重新预处理";
  else if (status.input_status && status.input_status.code !== "PREPROCESS_REQUIRED")
    preprocessing = status.input_status.message;
  lines.push("", `预处理           ${preprocessing}`);
  if (!status.inputs_current) {
    const waiting = stale ? "旧快照待更新" : "待预处理";
    lines.push(`shell_annotation  ${waiting}`, `出表             ${waiting}`);
    return lines;
  }
  const approved = tasks.filter(t => t.approved_at).length;
  const written = tasks.filter(t => t.shell_annotation_hash).length;
  const revise = tasks.filter(t => t.state === "SHELL_ANNOTATION_CHANGES_REQUESTED").length;
  lines.push(`shell_annotation  已标注 ${written}/${count} 张`,
    `  未标注 ${count-written} · 待审阅 ${written-approved-revise} · 退回修改 ${revise} · 已确认 ${approved}`);
  const published = (task: StartupTask, lang: string) => task.languages[lang]?.files_present === true && !task.requires_revalidation?.includes(lang);
  const outdated = tasks.filter(t => t.requires_revalidation?.length);
  if (outdated.length) lines.push(`  ! ${outdated.length} 张表需按当前验收规则或独立清单复验`);
  const targets = status.target_languages ?? ["r"];
  const remaining = tasks.filter(t => !targets.every(lang => published(t, lang)));
  lines.push(`出表             已出 ${count-remaining.length}/${count} 张 · 未出 ${remaining.length} 张`,
    `  已验收且 PDF/XPT 齐备：R ${tasks.filter(t => published(t,"r")).length} 张 · SAS ${tasks.filter(t => published(t,"sas")).length} 张`);
  const prior = tasks.filter(t => Object.values(t.languages).some(v => v.files_present && !v.landscape_checked));
  if (prior.length) lines.push(`  ! ${prior.length} 张表有旧验收产物，合并前会核查每页横版`);
  const independentQc = (["r", "sas"] as const).flatMap(language => {
    const withOutputs = tasks.filter(task => published(task, language));
    if (!withOutputs.length) return [];
    const passed = withOutputs.filter(task => task.languages[language]?.statistical_acceptance === "passed").length;
    return [`${language.toUpperCase()} ${passed}/${withOutputs.length} 张`];
  });
  if (independentQc.length) lines.push(`  独立数值清单通过：${independentQc.join(" · ")}`);
  const incomplete = tasks.filter(t => Object.values(t.languages).some(v => v.validated_attempt && !v.files_present));
  if (incomplete.length) lines.push(`  ! ${incomplete.length} 张表有验收记录但产物缺失`);
  if (remaining.length) lines.push(`  未出表：${remaining.slice(0,3).map(t => t.id).join("、")}${remaining.length > 3 ? " 等" : ""}`);
  return lines;
}

export default function (pi: ExtensionAPI) {
  if (registerDraftWorker(pi, callBackend)) return;

  let startupSummary = "";
  let startupSummaryFresh = false;
  let projectSummary: Record<string, unknown> | undefined;
  let chosenRoot: string | undefined;
  let review: ReturnType<typeof startReview> | undefined;
  const draftDirCheckCache = new Map<string, { mtimeMs: number; ok: boolean }>();
  const root = (ctx: ExtensionContext) => chosenRoot || discover(ctx.cwd);
  const chooseDraftMode = async (ctx: ExtensionContext, options: {
    requested?: DraftMode; change?: boolean; signal?: AbortSignal;
  } = {}) => {
    const projectRoot = root(ctx);
    const prior = savedDraftMode(ctx, projectRoot);
    let selected = options.requested ?? (options.change ? undefined : explicitDraftModeReply(ctx, projectRoot));
    if (prior !== "unset" && !options.change && (!selected || selected === prior))
      return { ok: true, result: { mode: prior, project_root: projectRoot } };
    const state = await callBackend("tasks", projectRoot, {}, options.signal);
    if (!state.ok) return state;
    if (!Array.isArray(state.result?.tasks) || !state.result.tasks.some((task: StartupTask) => task.approved_at)) {
      return { ok: false, error: { code: "DRAFT_MODE_APPROVAL_REQUIRED", message: "请先在审阅页确认 shell_annotation，再选择草稿生成方式。" } };
    }
    if (!selected && ctx.hasUI) {
      const choice = await ctx.ui.select(
        "当前研究已批准的表用哪种方式编写？子 Agent 会使用当前模型发起额外请求。",
        Object.values(DRAFT_MODE_LABELS), { signal: options.signal },
      );
      if (choice === DRAFT_MODE_LABELS.serial) selected = "serial";
      if (choice === DRAFT_MODE_LABELS.subagents) selected = "subagents";
    }
    if (options.signal?.aborted)
      return { ok: false, error: { code: "CANCELLED", message: "已取消草稿方式选择。" } };
    if (!selected)
      return { ok: true, result: { mode: prior, project_root: projectRoot, choice_required: prior === "unset",
        message: prior === "unset" ? "请用户回复「串行」或「用子 Agent」，再读取选择。" : undefined } };
    pi.appendEntry(DRAFT_MODE_ENTRY, { project_root: projectRoot, mode: selected });
    return { ok: true, result: { mode: selected, project_root: projectRoot } };
  };
  const openReview = async (payload: { tfl_id?: string; shell_annotation_hash?: string }, ctx: ExtensionContext, signal?: AbortSignal) => {
    if (signal?.aborted) throw new Error("操作已取消。");
    review?.stop();
    const worker = startReview(root(ctx), payload);
    review = worker;
    const abort = () => worker.stop();
    signal?.addEventListener("abort", abort, { once: true });
    try {
      const response = await worker.ready;
      if (signal?.aborted || review !== worker) throw new Error("操作已取消。");
      const url = response.result?.review_url;
      if (url && ctx.hasUI) openReviewBrowser(url);
      return response;
    } finally {
      signal?.removeEventListener("abort", abort);
    }
  };
  const invoke = async (operation: string, payload: any, ctx: ExtensionContext, signal?: AbortSignal) => {
    try {
      const projectRoot = root(ctx);
      const { include_image, ...request } = payload;
      const response = await callBackend(operation, projectRoot, { ...request, compact: true }, signal);
      const result = textResult(response, !response.ok, response.result?.task_detail === "summary" || response.result?.task_detail === "annotation");
      if (operation !== "get-task" || !response.ok || signal?.aborted || response.result?.task_detail === "repair") return result;
      const picture = await shellPictureContent(projectRoot, response.result, ctx.model, include_image);
      return { ...result, content: [...result.content, ...picture] };
    } catch (e) {
      return textResult({ ok: false, error: { code: "ADAPTER_ERROR", message: String(e) } }, true);
    }
  };

  pi.on("session_start", async (_event, ctx) => {
    chosenRoot = undefined;
    startupSummary = "";
    startupSummaryFresh = false;
    projectSummary = undefined;
    draftDirCheckCache.clear();
    for (const entry of ctx.sessionManager.getBranch()) {
      if (entry.type === "custom" && entry.customType === "tfl-project" && typeof (entry.data as any)?.root === "string")
        chosenRoot = (entry.data as any).root;
    }
    if (process.env.TFL_LAUNCH_PROJECT) chosenRoot = resolve(process.env.TFL_LAUNCH_PROJECT);
    ctx.ui.setStatus("tfl", `TFL · ${root(ctx)}`);
    const projectRoot = root(ctx);
    if (projectRoot === HARNESS_ROOT) {
      startupSummary = "请运行 ./start.sh pi <研究目录> 并选择研究目录。";
      startupSummaryFresh = true;
      ctx.ui.notify(startupSummary, "info");
      return;
    }
    try {
      const state = await callBackend("status", projectRoot, { startup: true });
      if (state.ok) {
        const { project_root, configured, paths, output_paths } = state.result;
        projectSummary = { project_root, configured, paths, output_paths };
      }
      const lines = state.ok ? startupPanel(projectRoot, state.result)
        : [projectRoot, state.error?.message || "无法读取项目状态"];
      const draftMode = savedDraftMode(ctx, projectRoot);
      if (draftMode !== "unset") lines.push(`草稿方式         ${DRAFT_MODE_LABELS[draftMode]}`);
      startupSummary = lines.join("\n");
      startupSummaryFresh = true;
      lines.push("", "本次希望我做什么？");
      // Pi caps string-array widgets before rendering. Its Text component wraps at terminal width.
      if (ctx.hasUI) ctx.ui.setWidget("tfl-startup", () => new Text(lines.join("\n"), 1, 0));
      else ctx.ui.notify(lines.join("\n"), state.ok ? "info" : "warning");
    } catch (error) {
      ctx.ui.notify(`读取项目状态失败：${String(error)}。本次希望我从哪个研究目录开始？`, "warning");
    }
  });

  pi.on("session_shutdown", async () => {
    review?.stop();
    review = undefined;
  });

  pi.on("before_agent_start", async (event, ctx) => {
    if (ctx.hasUI) ctx.ui.setWidget("tfl-startup", undefined);
    const projectRoot = root(ctx);
    const draftMode = savedDraftMode(ctx, projectRoot);
    const summary = projectSummary?.project_root === projectRoot
      ? projectSummary : { project_root: projectRoot, configured: existsSync(join(projectRoot, CONFIG)) };
    const startupLine = startupSummaryFresh && startupSummary
      ? `Startup observation (initial snapshot; call tfl_status for live progress): ${startupSummary}.\n`
      : `Call tfl_status or tfl_project(action="status") for live progress.\n`;
    startupSummaryFresh = false;
    return { systemPrompt: event.systemPrompt + `\n\n[TFL Harness]\n` +
      `You are the TFL coding and repair agent. Read ${SKILL} before TFL work.\n` +
      `Data, Tracker, Shell and Define are read-only. STRICT SINGLE-STUDY CONFINEMENT: operate ONLY inside the active project_root; NEVER list or read parent/sibling study directories, and NEVER copy annotations or code from another study. ` +
      `If the user has not yet specified a stage or table scope, report status and STOP to ask what they want to do next. ` +
      `Record corrections in a reviewable annotation or wait for a researcher-supplied source revision.\n` +
      startupLine +
      `Project context: ${JSON.stringify(summary)}\n` +
      `Use tfl_project to inspect paths/materials. If paths or materials are unknown, ask the user. Before annotating a table, call tfl_task get and use the shell picture when provided to verify layout, alongside the structured shell. ` +
      `Preprocess → prepare shell_annotation → open one localhost review page for the user → choose draft mode → write R (default) or SAS (on request) → submit with the corresponding TFL tool → repair from feedback → merge draft. ` +
      `Follow the user's requested stage and table scope. A preprocessing-only request ends with the task inventory. ` +
      `Within an authorized batch, continue approved runnable tables when one is blocked. Use tfl_status to count table IDs per language. Each Tracker row publishes exactly one PDF and one XPT per language, with any required methods and parameters as sections. ` +
      `Draft mode for this study in the current Pi session: ${draftMode}. Before writing any requested table with an approved shell annotation, if unset or the user changes their choice call tfl_draft_mode(action="select"). ` +
      `Run tfl_draft_batch only when that choice is subagents. If no selection is recorded, ask for the choice before drafting. For serial, draft in the main Agent. Queue completed drafts through tfl_submit_batch or individual submission tools. ` +
      `Subagents draft only; you handle blocked tables, the review boundary, submissions and the final merge. ` +
      `Do not ask for another Continue solely due to anticipated context usage; focus on the current table and fetch full details only when needed. ` +
      `You own the repair loop; the Python tools never call a model. Use the host's existing session. ` +
      `Do not run R, OpenSAS or Docker through bash, modify .tfl state/snapshots/checkers, self-approve annotations, or claim statistical QC from AUTO_VALIDATED.` };
  });

  pi.registerCommand("tfl", {
    description: "开始/继续当前项目的 TFL 工作流（可附任务要求）",
    handler: async (args, _ctx) => {
      pi.sendUserMessage(`使用 TFL Harness：先读取 tfl-workflow Skill，检查工作路径、材料和已有任务，再继续。${args ? `\n本次要求：${args}` : ""}`);
    },
  });

  pi.registerCommand("tfl-review", {
    description: "打开 localhost shell_annotation 审阅页，可附上单表任务 ID",
    handler: async (args, ctx) => {
      try {
        const tflId = args.trim();
        const response = await openReview(tflId ? { tfl_id: tflId } : {}, ctx);
        const url = response.result?.review_url;
        ctx.ui.notify(url ? `shell_annotation 审阅页：${url}` :
          response.result?.message || response.error?.message || "无法打开审阅页。",
        response.ok ? "info" : "error");
      } catch (error) {
        ctx.ui.notify(String(error), "error");
      }
    },
  });

  pi.registerCommand("tfl-draft-mode", {
    description: "人工确认标注后选择本会话当前研究的草稿方式，可传 serial 或 subagents",
    handler: async (args, ctx) => {
      const mode = args.trim().toLowerCase();
      if (mode && !isDraftMode(mode)) {
        ctx.ui.notify("用法：/tfl-draft-mode [serial|subagents]", "warning");
        return;
      }
      try {
        const response = await chooseDraftMode(ctx, { requested: isDraftMode(mode) ? mode : undefined, change: true });
        if (!response.ok) ctx.ui.notify(response.error?.message || "无法选择草稿方式。", "warning");
        else if (isDraftMode(response.result?.mode)) ctx.ui.notify(`当前研究草稿方式 · ${DRAFT_MODE_LABELS[response.result.mode]}`, "info");
        else ctx.ui.notify("尚未选择草稿方式。", "info");
      } catch (error) {
        ctx.ui.notify(String(error), "warning");
      }
    },
  });

  pi.registerTool({
    name: "tfl_project", label: "TFL 项目路径与材料",
    description: "查看或配置研究输入、发布目录与沙箱执行配额。output_paths 给出 R 与 SAS 的 PDF、程序和 XPT 路径，paths.shell_annotation 给出审批 HTML 目录。研究输入只读。",
    parameters: Type.Object({
      action: Type.Union([Type.Literal("status"), Type.Literal("init"), Type.Literal("configure"), Type.Literal("doctor")]),
      project_root: Type.Optional(Type.String({ description: "用户指定的绝对工作目录；省略时使用启动目录或本 Pi Session 已选择的项目" })),
      paths: Type.Optional(Type.Record(Type.String(), Type.String())),
      study_id: Type.Optional(Type.String()),
      tracker_sheet: Type.Optional(Type.Union([Type.String(), Type.Null()])),
      execution: Type.Optional(Type.Object({
        image: Type.Optional(Type.String()),
        sas_image: Type.Optional(Type.String()),
        timeout_seconds: Type.Optional(Type.Integer({ minimum: 1, maximum: 600 })),
        max_attempts: Type.Optional(Type.Integer({ minimum: 1, maximum: 20 })),
        memory: Type.Optional(Type.String()),
        cpus: Type.Optional(Type.Number({ minimum: 0.25, maximum: 8 })),
        tmpfs_size: Type.Optional(Type.String()),
        pids_limit: Type.Optional(Type.Integer({ minimum: 32, maximum: 4096 })),
      })),
    }),
    async execute(_id, params, signal, _update, ctx) {
      const selected = params.project_root ? resolve(ctx.cwd, params.project_root) : root(ctx);
      if (process.env.TFL_LAUNCH_PROJECT && selected !== resolve(process.env.TFL_LAUNCH_PROJECT))
        return textResult({ ok: false, error: { code: "PROJECT_SCOPE", message: "请从目标研究目录重新启动工作流。" } }, true);
      try {
        const response = await callBackend(params.action === "configure" ? "init" : params.action, selected, params, signal);
        if (response.ok) {
          chosenRoot = response.result.project_root || selected;
          if (response.result.paths) {
            const { configured, paths, output_paths } = response.result;
            projectSummary = { project_root: chosenRoot, configured, paths, output_paths };
          }
          pi.appendEntry("tfl-project", { root: chosenRoot });
          ctx.ui.setStatus("tfl", `TFL · ${chosenRoot}`);
        }
        return textResult(response, !response.ok);
      } catch (e) { return textResult({ ok: false, error: { code: "ADAPTER_ERROR", message: String(e) } }, true); }
    },
  });

  pi.registerTool({
    name: "tfl_preprocess", label: "TFL 材料预处理",
    description: "冻结当前材料快照，解析 Tracker、Shell DOCX、Define-XML 和 ADaM，生成逐表任务、表壳 JSON 和表壳截图。材料变化后重新调用；不调用模型。",
    parameters: Type.Object({ accepted_input_revision: Type.Optional(Type.String()) }),
    execute: (_id, params, signal, _update, ctx) => invoke("preprocess", { ...params, require_revision: true }, ctx, signal),
  });

  pi.registerTool({
    name: "tfl_task", label: "TFL 任务与标注",
    description: "list 列出任务。get 默认读取单表精简任务包（支持 detail=annotation|repair|summary|full，annotation 可传 variables 按需展开 Define 细节，repair 可传 language=r|sas，支持图像的模型会附表壳截图，重复读取传 include_image=false）。update_rows 凭 row_draft_token 分批写行定义。save_shell_annotation 保存完整标注（传 row_draft_token 时省略 row_definitions，自动合并行草稿）。ars 导出 CDISC ARS v1.0 JSON。",
    parameters: Type.Object({
      action: Type.Union([
        Type.Literal("list"),
        Type.Literal("get"),
        Type.Literal("update_rows"),
        Type.Literal("save_shell_annotation"),
        Type.Literal("ars"),
      ]),
      tfl_id: Type.Optional(Type.String()),
      detail: Type.Optional(Type.Union([Type.Literal("annotation"), Type.Literal("repair"), Type.Literal("summary"), Type.Literal("full")])),
      variables: Type.Optional(Type.Array(Type.String())),
      target_languages: Type.Optional(Type.Array(Type.String())),
      language: Type.Optional(Type.Union([Type.Literal("r"), Type.Literal("sas")])),
      include_image: Type.Optional(Type.Boolean()),
      row_draft_token: Type.Optional(Type.String()),
      rows: Type.Optional(Type.Unknown()),
      shell_annotation: Type.Optional(Type.Record(Type.String(), Type.Unknown())),
    }),
    execute: (_id, params, signal, _update, ctx) => {
      const op = params.action === "list" ? "tasks"
        : params.action === "get" ? "get-task"
        : params.action === "update_rows" ? "update-rows"
        : params.action === "ars" ? "ars"
        : "save-shell-annotation";
      return invoke(op, params, ctx, signal);
    },
  });

  pi.registerTool({
    name: "tfl_confirm_shell_annotation", label: "打开 shell_annotation 审阅页",
    description: "mode=review（默认）在 localhost 打开 CDISC ARS 批注式表壳审阅页，省略参数可在一页集中审阅待确认表。mode=approved 查询已批准表的离线 HTML 存档路径。收到 WAITING_HUMAN 后给出链接，请用户确认或退回，再回 Pi 输入「继续」。",
    parameters: Type.Object({
      mode: Type.Optional(Type.Union([Type.Literal("review"), Type.Literal("approved")])),
      tfl_id: Type.Optional(Type.String()),
      shell_annotation_hash: Type.Optional(Type.String()),
    }),
    async execute(_id, params, signal, _update, ctx) {
      if (params.mode === "approved") {
        return invoke("approved-archives", { tfl_id: params.tfl_id }, ctx, signal);
      }
      try {
        const response = await openReview(params, ctx, signal);
        if (!response.ok || !response.result) return textResult(response, true);
        const { state, message, review_url: url } = response.result;
        return {
          content: [{ type: "text" as const, text: url ? `${message}\n${url}\n状态 ${state}` : message }],
          details: response,
          isError: false,
        };
      } catch (error) {
        return textResult({ ok: false, error: { code: "REVIEW_UNAVAILABLE", message: String(error) } }, true);
      }
    },
  });

  pi.registerTool({
    name: "tfl_reference", label: "TFL 编程参考",
    description: "读取 R 编程参考（支持 common/demography/safety/efficacy 或传 tfl_id 自动匹配），或指定 language=sas 读取 OpenSAS 兼容性和模板。",
    parameters: Type.Object({ language: Type.Optional(Type.Union([Type.Literal("r"), Type.Literal("sas")])),
      tfl_id: Type.Optional(Type.String()),
      family: Type.Optional(Type.Union([Type.Literal("common"), Type.Literal("demography"), Type.Literal("safety"), Type.Literal("efficacy")])) }),
    execute: (_id, params, signal, _update, ctx) => invoke("reference", params, ctx, signal),
  });

  pi.registerTool({
    name: "tfl_submit_r", label: "提交 R 并验收",
    description: "提交 R 程序，执行静态预检、隔离 Docker 运行与 PDF/XPT 验收。可选提供 report_spec（及 additional_reports）由统一确定性渲染器直接从 XPT 渲染 PDF。",
    parameters: Type.Object({ tfl_id: Type.String(), shell_annotation_hash: Type.String(),
      code: Type.Optional(Type.String({ description: "完整原始 R 源码；与 program_path 二选一" })),
      program_path: Type.Optional(Type.String({ description: "项目内的 .R 草稿路径；与 code 二选一" })),
      preflight_only: Type.Optional(Type.Boolean()),
      report_spec: Type.Optional(sasReportParameters),
      additional_reports: Type.Optional(sasAdditionalReports),
    }),
    async execute(_id, params, signal, onUpdate, ctx) {
      onUpdate?.(textResult({ status: "RUNNING", message: "正在执行静态检查、Docker R 和产物验收；修复循环由 Pi 负责。" }));
      return invoke("submit", { ...params, host_context: { host: "pi", adapter_version: "0.2.0",
        host_session_id: ctx.sessionManager.getSessionId?.(), model: ctx.model?.id, provider: ctx.model?.provider } }, ctx, signal);
    },
  });

  pi.registerTool({
    name: "tfl_draft_mode", label: "选择草稿生成方式",
    description: "status 读取当前会话和研究的草稿方式。select 在已有人工批准的表后询问用户用主 Agent 还是子 Agent，保存用户选择。未选择时不能启动子 Agent。",
    executionMode: "sequential",
    parameters: Type.Object({ action: Type.Union([Type.Literal("status"), Type.Literal("select")]) }),
    async execute(_id, params, signal, _update, ctx) {
      try {
        if (params.action === "status") {
          const projectRoot = root(ctx);
          return textResult({ ok: true, result: { mode: savedDraftMode(ctx, projectRoot), project_root: projectRoot } });
        }
        const result = await chooseDraftMode(ctx, { signal });
        return textResult(result, !result.ok);
      } catch (error) {
        return textResult({ ok: false, error: { code: signal?.aborted ? "CANCELLED" : "DRAFT_MODE_ERROR", message: String(error) } }, true);
      }
    },
  });

  pi.registerTool({
    name: "tfl_draft_batch", label: "子 Agent 并行生成草稿",
    executionMode: "sequential",
    description: "仅当用户选择子 Agent 模式时，给已授权出表且标注已人工批准的表生成草稿。返回 DRAFT_READY 时将 submission 原样交给 tfl_submit_batch。默认并行 2 个，每个子 Agent 只看一张表。未确认或失败的表单独返回。",
    parameters: Type.Object({
      tfl_ids: Type.Array(Type.String(), { minItems: 1, maxItems: MAX_DRAFTS }),
      language: Type.Union([Type.Literal("r"), Type.Literal("sas")]),
      concurrency: Type.Optional(Type.Integer({ minimum: 1, maximum: 4 })),
    }),
    async execute(_id, params, signal, onUpdate, ctx) {
      const projectRoot = root(ctx);
      if (savedDraftMode(ctx, projectRoot) !== "subagents") {
        return textResult({ ok: false, error: { code: "SUBAGENTS_NOT_SELECTED",
          message: "当前会话在此研究尚未启用子 Agent。由用户选择草稿方式后，再按选定方式编写。" } }, true);
      }
      const { model } = ctx;
      if (!model) return textResult({ ok: false, error: { code: "NO_ACTIVE_MODEL", message: "请先在 Pi 选择本次子 Agent 使用的模型。" } }, true);
      try {
        const result = await draftBatch({
          projectRoot, tflIds: params.tfl_ids, language: params.language, concurrency: params.concurrency ?? 2,
          model: { provider: model.provider, id: model.id, thinking: pi.getThinkingLevel() },
          extensionPath: EXTENSION_PATH, backend: callBackend, signal,
          onProgress: (completed, total) => onUpdate?.(textResult({ completed, total })),
        });
        return textResult({ ok: true, result }, false, true);
      } catch (error) {
        return textResult({ ok: false, error: { code: signal?.aborted ? "CANCELLED" : "DRAFT_BATCH_ERROR", message: String(error) } }, true);
      }
    },
  });

  pi.registerTool({
    name: "tfl_submit_batch", label: "主 Agent 批量提交草稿",
    executionMode: "sequential",
    description: "接收同一语言的主 Agent 草稿或 DRAFT_READY.submission 数组，按顺序逐表调用标准沙箱和验收流程。单表失败仍处理后续表。每表返回简要状态和 attempt_id，有详细问题用 tfl_status 查询。",
    parameters: Type.Object({
      language: Type.Union([Type.Literal("r"), Type.Literal("sas")]),
      submissions: Type.Array(Type.Record(Type.String(), Type.Unknown()), { minItems: 1, maxItems: MAX_DRAFTS }),
    }),
    async execute(_id, params, signal, onUpdate, ctx) {
      const projectRoot = root(ctx);
      let completed = 0;
      try {
        const result = await submitBatch(params.submissions, params.language, async submission => {
          try {
            return await callBackend("submit", projectRoot, { ...submission, language: params.language, compact: true,
              host_context: { host: "pi", adapter_version: "0.2.0", host_session_id: ctx.sessionManager.getSessionId?.(),
                model: ctx.model?.id, provider: ctx.model?.provider },
            }, signal);
          } finally {
            onUpdate?.(textResult({ completed: ++completed, total: params.submissions.length }));
          }
        }, signal);
        return textResult({ ok: true, result }, false, true);
      } catch (error) {
        return textResult({ ok: false, error: { code: signal?.aborted ? "CANCELLED" : "SUBMIT_BATCH_ERROR", message: String(error) } }, true);
      }
    },
  });

  pi.registerTool({
    name: "tfl_submit_sas", label: "提交 SAS 并验收",
    description: "提交 SAS 程序及 report_spec，总是从 final.xpt 渲染主报告。可用 additional_reports 声明表内分节，验收后发布一份 PDF 和一份 XPT。Pi 根据结构化反馈修改程序或报告配置。",
    parameters: Type.Object({ tfl_id: Type.String(), shell_annotation_hash: Type.String(),
      code: Type.Optional(Type.String({ description: "完整 SAS 源码，与 program_path 二选一" })),
      program_path: Type.Optional(Type.String({ description: "项目内 .sas 草稿路径，与 code 二选一" })),
      preflight_only: Type.Optional(Type.Boolean()),
      report_spec: sasReportParameters,
      additional_reports: Type.Optional(sasAdditionalReports),
    }),
    async execute(_id, params, signal, onUpdate, ctx) {
      onUpdate?.(textResult({ status: "RUNNING", message: "正在执行 OpenSAS 和逐份 XPT/PDF 验收。" }));
      return invoke("submit", { ...params, language: "sas", host_context: { host: "pi", adapter_version: "0.2.0",
        host_session_id: ctx.sessionManager.getSessionId?.(), model: ctx.model?.id, provider: ctx.model?.provider } }, ctx, signal);
    },
  });

  pi.registerTool({
    name: "tfl_revalidate", label: "复验最近通过的 TFL",
    description: "使用指定语言最近通过的程序和报告配置，在新沙箱重新执行并验收。可用于重新生成产物或应用更新后的独立统计验收清单。",
    parameters: Type.Object({ tfl_id: Type.String(),
      language: Type.Optional(Type.Union([Type.Literal("r"), Type.Literal("sas")])) }),
    execute: (_id, params, signal, _update, ctx) => invoke("revalidate", { ...params, host_context: {
      host: "pi", adapter_version: "0.2.0", host_session_id: ctx.sessionManager.getSessionId?.(),
    } }, ctx, signal),
  });

  pi.registerTool({
    name: "tfl_status", label: "TFL 进度与失败记录",
    description: "读取项目持久任务状态；提供 tfl_id 时查看历次 Attempt 的结构化反馈。恢复 Pi Session 后可据此继续。",
    parameters: Type.Object({ target_languages: Type.Optional(Type.Array(Type.String())), tfl_id: Type.Optional(Type.String()), attempt_id: Type.Optional(Type.String()),
      report_id: Type.Optional(Type.String()), limit: Type.Optional(Type.Integer({minimum: 1, maximum: 100})),
      offset: Type.Optional(Type.Integer({minimum: 0})) }),
    execute: (_id, params, signal, _update, ctx) => invoke(params.tfl_id ? "attempts" : "status",
      params.tfl_id ? { limit: 10, ...params } : params, ctx, signal),
  });

  pi.registerTool({
    name: "tfl_compare", label: "双语言对账",
    description: "只读核对当前有效的 R/SAS 分节顺序、方法、参数、标题、表头与展示 XPT。",
    parameters: Type.Object({ tfl_ids: Type.Optional(Type.Array(Type.String())) }),
    execute: (_id, params, signal, _update, ctx) => invoke("compare", params, ctx, signal),
  });

  pi.registerTool({
    name: "tfl_compare_pdf", label: "双语言可视化对比 PDF",
    description: "依据展示 XPT、报告配置和 Shell 重排 R/SAS 差异，跳过待复验表。以本次选择替换 output/pdf_compare/ 中的对比稿、目录和清单。不检查原 PDF 分页、裁切或版式。",
    parameters: Type.Object({ tfl_ids: Type.Optional(Type.Array(Type.String())) }),
    execute: (_id, params, signal, _update, ctx) => invoke("compare-pdf", params, ctx, signal),
  });

  pi.registerTool({
    name: "tfl_finalize", label: "TFL 自动收尾",
    description: "合并全部有效审阅稿，核对版本与缺表，双语自动对账。用户授权生成对比稿时传 compare_pdf=true。",
    parameters: Type.Object({ tfl_ids: Type.Optional(Type.Array(Type.String())),
      target_languages: Type.Optional(Type.Array(Type.String())), compare_pdf: Type.Optional(Type.Boolean()) }),
    execute: (_id, params, signal, _update, ctx) => invoke("finalize", params, ctx, signal),
  });

  pi.registerTool({
    name: "tfl_merge_pdf", label: "合并 TFL 审阅稿",
    description: "按 Tracker 顺序合并自动验收通过的单表 PDF，自动生成首页 TOC 与书签，检查 Spec/产物 Hash。默认合并所有任务；输出为审阅稿，不代表独立统计 QC。",
    parameters: Type.Object({ tfl_ids: Type.Optional(Type.Array(Type.String())), require_match: Type.Optional(Type.Boolean()),
      language: Type.Optional(Type.Union([Type.Literal("r"), Type.Literal("sas")])) }),
    execute: (_id, params, signal, _update, ctx) => invoke("merge", params, ctx, signal),
  });

  const tflTools = new Set([
    "tfl_project", "tfl_preprocess", "tfl_task", "tfl_reference",
    "tfl_confirm_shell_annotation", "tfl_draft_mode", "tfl_draft_batch", "tfl_submit_batch",
    "tfl_submit_r", "tfl_submit_sas", "tfl_revalidate", "tfl_status", "tfl_finalize", "tfl_merge_pdf", "tfl_compare", "tfl_compare_pdf",
  ]);
  const readOnlyBuiltins = new Set(["read", "grep", "find", "ls"]);
  const safeRealpath = (p: string) => {
    try { return realpathSync(p); } catch { return resolve(p); }
  };
  const isInside = (target: string, parent: string) => target === parent || target.startsWith(parent + sep);

  pi.on("tool_call", async (event, ctx) => {
    if (tflTools.has(event.toolName)) return;
    const input = event.input as { path?: unknown };
    const project = safeRealpath(root(ctx));
    if (readOnlyBuiltins.has(event.toolName)) {
      const rawPath = typeof input.path === "string" && input.path.trim() ? input.path : ".";
      const target = safeRealpath(resolve(ctx.cwd, rawPath));
      const allowedHarnessSkill = safeRealpath(dirname(SKILL));
      const allowedHarnessRefs = safeRealpath(join(HARNESS_ROOT, "references"));
      const insideProject = isInside(target, project);
      const insideAllowedHarness = isInside(target, allowedHarnessSkill) || isInside(target, allowedHarnessRefs);
      if (!insideProject && !insideAllowedHarness) {
        return { block: true, reason: "严格单研究隔离：禁止读取当前研究目录之外的路径（包括父目录与兄弟研究目录）。" };
      }
      if (insideProject) {
        const protectedReadDirs = [join(project, "data"), join(project, ".tfl")];
        try {
          const config = join(project, CONFIG);
          const raw = existsSync(config) && JSON.parse(readFileSync(config, "utf8")).paths?.data;
          if (raw) protectedReadDirs.push(safeRealpath(resolve(project, raw)));
        } catch {
          return { block: true, reason: "无法核实研究输入目录，请先检查项目配置。" };
        }
        const stat = lstatSync(target, { throwIfNoEntry: false });
        const recursive = ["find", "grep"].includes(event.toolName);
        if ((stat?.isFile() && stat.nlink > 1) || protectedReadDirs.some(dir =>
            isInside(target, dir) || (recursive && isInside(dir, target)))) {
          return { block: true, reason: "禁止直接读取原始数据集目录（data/）或内部状态目录（.tfl/）；请使用 tfl_task 与 tfl_status 获取合规元数据。" };
        }
      }
      return;
    }
    if (["write", "edit"].includes(event.toolName) && typeof input.path === "string") {
      const resolvedCwd = safeRealpath(ctx.cwd);
      const target = resolve(resolvedCwd, input.path);
      const dirs = ["R", "SAS"].map(language => join(project, "work", language));
      if (dirs.some(dir => target.startsWith(dir + sep))) {
        const configPath = join(project, CONFIG);
        const mtimeMs = existsSync(configPath) ? statSync(configPath).mtimeMs : -1;
        const cached = draftDirCheckCache.get(project);
        let ok = cached && cached.mtimeMs === mtimeMs ? cached.ok : undefined;
        if (ok === undefined) {
          const layout = await callBackend("check-draft-directory", project).catch(() => undefined);
          ok = Boolean(layout?.ok);
          draftDirCheckCache.set(project, { mtimeMs, ok });
        }
        if (!ok) return { block: true, reason: "请先核对研究路径，草稿和输入目录必须分开。" };
        // Reject links even when a component is dangling or the file has a hard-linked alias.
        let current = target;
        while (current !== project && current !== dirname(current)) {
          const stat = lstatSync(current, { throwIfNoEntry: false });
          if (stat?.isSymbolicLink() || (stat?.isFile() && stat.nlink > 1))
            return { block: true, reason: "草稿路径含链接，请使用独立的普通文件。" };
          current = dirname(current);
        }
        return;
      }
    }
    return { block: true, reason: "研究输入只读。草稿仅限 work/R 与 work/SAS；配置、审阅、执行及发布使用 TFL 工具。" };
  });
}
