/** Queue draft submissions without keeping programs or attempt logs in Pi's context. */
type RecordValue = Record<string, unknown>;
type Language = "r" | "sas";

function record(value: unknown): RecordValue {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as RecordValue : {};
}

function message(value: unknown) {
  if (typeof value !== "string") return undefined;
  return value.length > 420 ? value.slice(0, 417) + "..." : value;
}

const PROJECT_BLOCKERS = new Set([
  "INPUT_REVISION_REQUIRED", "SANDBOX_UNAVAILABLE", "CANCELLED",
  "PROJECT_BUSY", "PROJECT_NOT_CONFIGURED", "INPUT_CHANGED", "PREPROCESS_REQUIRED", "SNAPSHOT_CHANGED",
]);

export async function submitBatch(
  submissions: unknown,
  language: Language,
  submitOne: (submission: RecordValue) => Promise<unknown>,
  signal?: AbortSignal,
) {
  if (!Array.isArray(submissions) || submissions.length < 1 || submissions.length > 100) {
    throw new TypeError("一次提交需要 1–100 张同语言的表。");
  }

  const ids = new Set<string>();
  const entries = submissions.map((entry, index) => {
    const draft = record(entry);
    const { tfl_id: id, shell_annotation_hash: hash, program_path: program } = draft;
    if (typeof id !== "string" || !/^[A-Za-z0-9][A-Za-z0-9_.-]{0,100}$/.test(id) || id.includes("..") ||
        typeof hash !== "string" || !/^[a-f0-9]{64}$/i.test(hash) ||
        typeof program !== "string" || !program.trim() || "code" in draft) {
      throw new TypeError(`第 ${index + 1} 项须提供表号、批准标注哈希和草稿路径。`);
    }
    if (ids.has(id)) throw new TypeError(`同一批次不能重复提交 ${id}。`);
    ids.add(id);
    const submission: RecordValue = { tfl_id: id, shell_annotation_hash: hash, program_path: program };
    if (language === "sas" || draft.report_spec !== undefined || draft.additional_reports !== undefined) {
      if (!Object.keys(record(draft.report_spec)).length) {
        throw new TypeError(`${id} 需要 report_spec 报告配置。`);
      }
      if (draft.additional_reports !== undefined && !Array.isArray(draft.additional_reports)) {
        throw new TypeError(`${id} 的 additional_reports 必须是数组。`);
      }
      submission.report_spec = draft.report_spec;
      if (draft.additional_reports !== undefined) submission.additional_reports = draft.additional_reports;
    }
    return { id, submission };
  });

  const tables = [];
  let blockedBy: string | undefined;
  for (const { id, submission } of entries) {
    if (signal?.aborted || blockedBy) {
      tables.push({ tfl_id: id, status: "NOT_RUN", reason: signal?.aborted ? "CANCELLED" : blockedBy });
      continue;
    }

    try {
      const response = record(await submitOne(submission));
      const attempt = record(response.result);
      const err = record(response.error);
      if (response.ok !== true || typeof attempt.status !== "string") {
        const code = typeof err.code === "string" ? err.code : "INVALID_BACKEND_RESPONSE";
        if (PROJECT_BLOCKERS.has(code) || code === "INVALID_BACKEND_RESPONSE") blockedBy = code;
        tables.push({ tfl_id: id, status: code === "CANCELLED" ? "CANCELLED" : "BLOCKED",
          reason: code, message: message(err.message) });
        continue;
      }

      const output = record(attempt.output_check);
      const stage = attempt.failure_stage;
      const run = record(attempt.run);
      const primaryCheck = stage === "outputs" ? output : stage === "static" ? record(attempt.static) : {};
      const issues = Array.isArray(primaryCheck.issues) ? primaryCheck.issues : [];
      const firstIssue = issues.find(item => record(item).severity === "error");
      const log = stage === "sas_warning" ? run.critical_warnings : stage === "r_warning" ? run.warnings : run.errors;
      const diagnostic = Array.isArray(log) ? log.find(line => typeof line === "string" && line.trim()) : undefined;
      const error = record(attempt.error);
      if (typeof error.code === "string" && PROJECT_BLOCKERS.has(error.code)) blockedBy = error.code;
      const artifacts = Object.fromEntries(Object.entries(record(attempt.artifacts))
        .filter(([, item]) => typeof record(item).path === "string")
        .map(([kind, item]) => [kind, record(item).path]));
      tables.push({ tfl_id: id, status: attempt.status, attempt_id: attempt.attempt_id,
        validated_attempt: attempt.validated_attempt, remaining_attempts: attempt.remaining_attempts,
        failure_stage: attempt.failure_stage, deduplicated: attempt.deduplicated,
        message: message(record(firstIssue).message ?? error.message ?? (stage && diagnostic) ?? attempt.next_action),
        issues, diagnostics: run.diagnostics,
        statistical_acceptance: record(output.statistical_acceptance).status,
        artifacts: Object.keys(artifacts).length ? artifacts : undefined });
    } catch (err) {
      const reason = signal?.aborted ? "CANCELLED" : "ADAPTER_ERROR";
      if (!signal?.aborted) blockedBy = reason;
      tables.push({ tfl_id: id, status: "INTERRUPTED", reason,
        message: message(err instanceof Error ? err.message : String(err)) });
    }
  }

  return { language, table_count: tables.length,
    validated_table_count: tables.filter(table => table.status === "AUTO_VALIDATED").length,
    tables, detail: "按表号和 attempt_id 用 tfl_status 查询失败细节。合并时按表号选择可用版本。" };
}
