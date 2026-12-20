import assert from "node:assert/strict";
import { submitBatch } from "../.pi/support/tfl-submit-batch.ts";

const draft = id => ({
  tfl_id: id,
  shell_annotation_hash: "a".repeat(64),
  program_path: `work/R/${id}.R`,
});
const entries = ["first", "blocked", "last"].map(draft);
const started = [];
const validated = {
  ok: true,
  result: {
    status: "AUTO_VALIDATED",
    artifacts: { pdf: { path: "output/pdf_output/R/first.pdf", sha256: "digest" } },
    attempt_id: "a_started",
    run: { stdout: "Do not surface the full run log" },
  },
};

const summary = await submitBatch(entries, "r", async payload => {
  assert.deepEqual(payload, draft(payload.tfl_id));
  started.push(payload.tfl_id);
  if (payload.tfl_id === "blocked") {
    return { ok: false, error: { code: "ATTEMPT_BUDGET_EXHAUSTED", message: "已用完尝试次数" } };
  }
  return validated;
});
assert.deepEqual(started, ["first", "blocked", "last"]);
assert.equal(summary.table_count, 3);
assert.equal(summary.validated_table_count, 2);
assert.equal(summary.tables[1].reason, "ATTEMPT_BUDGET_EXHAUSTED");
assert.equal(summary.tables[0].artifacts.pdf, "output/pdf_output/R/first.pdf");
assert(!JSON.stringify(summary).includes("full run log"));

const aborted = new AbortController();
const cancelResult = await submitBatch(entries, "r", async () => {
  aborted.abort();
  return validated;
}, aborted.signal);
assert.deepEqual(cancelResult.tables.map(item => item.status), ["AUTO_VALIDATED", "NOT_RUN", "NOT_RUN"]);

for (const code of ["INPUT_CHANGED", "INPUT_REVISION_REQUIRED", "SANDBOX_UNAVAILABLE", "PREPROCESS_REQUIRED"]) {
  const changed = await submitBatch(entries, "r", async () => ({
    ok: false, error: { code, message: code },
  }));
  assert.deepEqual(changed.tables.map(item => item.status), ["BLOCKED", "NOT_RUN", "NOT_RUN"]);
}

await assert.rejects(
  submitBatch([draft("duplicate"), draft("duplicate")], "r", async () => assert.fail("Invalid batch started")),
  /重复提交/,
);

const sas = { ...draft("primary"), program_path: "work/SAS/primary.sas", report_spec: { title: "Shell title" },
  additional_reports: [{ id: "locf", xpt: "locf.xpt" }] };
const sasResult = await submitBatch([sas], "sas", async payload => {
  assert.deepEqual(payload, sas);
  return validated;
});
assert.equal(sasResult.validated_table_count, 1);
const rSectioned = {
  ...draft("r_sections"),
  report_spec: { columns: [{ name: "ROW", label: "Statistic" }] },
  additional_reports: [{ id: "orthostasis", xpt: "orthostasis.xpt", title: "Shell title Category: Orthostasis", allow_all_zero: true }],
};
const sectionedResult = await submitBatch([rSectioned], "r", async payload => {
  assert.deepEqual(payload, rSectioned);
  return validated;
});
assert.equal(sectionedResult.validated_table_count, 1);
await assert.rejects(
  submitBatch([{ ...draft("missing_spec"), additional_reports: rSectioned.additional_reports }], "r",
    async () => assert.fail("Missing report_spec reached submission")),
  /report_spec/,
);
const twentyFive = Array.from({ length: 25 }, (_, i) => draft(`table_${i + 1}`));
const largeResult = await submitBatch(twentyFive, "r", async () => validated);
assert.equal(largeResult.table_count, 25);
assert.equal(largeResult.validated_table_count, 25);
console.log("Serial submission, cancellation, blocking conditions and compact results passed.");
