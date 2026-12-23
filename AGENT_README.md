# AGENT_README — Operating Guide for Coding Agents

> Point any Coding Agent (OpenCode, Claude Code, Codex, Pi, Cursor, VS Code Copilot, Gemini CLI, Kimi Code, Antigravity, DeepSeek Harness, WorkBuddy, CodeBuddy) at this file when you want it to **install, configure, or drive `tfl-agent-harness`**.
> Also see: [llms.txt](llms.txt) | [README.md](README.md) | [README.zh-CN.md](README.zh-CN.md) | [skills/tfl-workflow/SKILL.md](skills/tfl-workflow/SKILL.md)

---

## 1. Architecture & Division of Responsibility

- **You (the Coding Agent)** handle clinical reasoning, ambiguity resolution, `shell_annotation` drafting, R/SAS programming, self-review, and iterative failure repair.
- **This repository (`harness/`)** is a **deterministic local engine** with no built-in LLM APIs or chat history. It provides:
  - Read-only input freezing with SHA-256 hashes (`data/`, `tracker/`, `define/`, `shell/`).
  - CDISC ARS v1.0 metadata projection and a local human-approval review UI (`127.0.0.1`).
  - Network-isolated Docker sandboxes for R (`tfl-r-sandbox`) and OpenSAS (`tfl-sas-sandbox:0.9.1`).
  - Structural, layout, statistical relationship, and independent `qc_rules` verification.
  - Persistent SQLite state, bookmarked PDF bundles, and dual-language R vs SAS visual compare PDFs.

---

## 2. Environment Bootstrap & Preflight Verification

Before running any study, verify prerequisites in order from the repository root:

```bash
# macOS / Linux (one command: installs .venv, pulls prebuilt GHCR sandboxes, runs doctor)
./scripts/setup.sh --pull-images            # add --mirror cn for China PyPI/Python mirrors

# Windows PowerShell (auto-installs uv + Python 3.11+ + .venv + pulls images + runs doctor)
.\scripts\install.ps1                       # add -Mirror cn for China mirrors

# Manual sandbox management & diagnostics (cross-platform)
.venv/bin/python scripts/sandboxes.py pull  # or --registry <mirror-prefix> / load <archive.tar>
.venv/bin/python scripts/sandboxes.py doctor
.venv/bin/python -m pytest -q               # Windows: .venv\Scripts\python.exe -m pytest -q

# Fallback local image build (only needed when customizing R/SAS packages)
.venv/bin/python scripts/sandboxes.py build
# Equivalent: docker build -t tfl-r-sandbox sandbox/ && docker build -t tfl-sas-sandbox:0.9.1 sandbox/sas/
```

Notes:
- `sandbox/Dockerfile` builds `rocker/r-ver:4.5.2` with pinned Posit Package Manager CRAN snapshot (`2026-01-26`).
- `sandbox/sas/Dockerfile` downloads and SHA-256 verifies `kirha-ai/opensas` v0.9.1 (`amd64` / `arm64`).
- Python runtime dependencies in `.venv`: `python-docx`, `pypdf`, `pyreadstat`, `pandas`, `openpyxl`, `pillow`, `reportlab`, `pydantic`, `pyyaml` (plus dev `pytest`).

---

## 3. Binding a Study Directory

Prepare a target study directory containing the 4 read-only input folders (`data/`, `tracker/`, `define/`, `shell/`):

```bash
./start.sh <agent> /absolute/path/to/study --prepare-only
# Windows CMD:        start.bat <agent> C:\path\to\study --prepare-only
# Windows PowerShell: .\start.bat <agent> C:\path\to\study --prepare-only
```

Supported `<agent>` identifiers:
`pi`, `codex`, `dsh`, `opencode`, `claude-code`, `kimi`, `antigravity`, `workbuddy`, `codebuddy`, `cursor`, `vscode-copilot`, `gemini-cli`, `generic`.

Optional useful flags:
- `--no-open-browser`: Do not auto-open host Chrome when starting the local review UI (review server still launches detached and writes `.tfl/review_server.json`).
- `--isolate-host -- <cli-cmd>`: Wrap CLI hosts in OS-level sandboxing (`sandbox-exec` on macOS / `bubblewrap` on Linux).
- `--install-global`: Also copy the managed `tfl-workflow` skill to the host's global skill directory.

After preparing, confirm the MCP tools (`tfl_*` or `mcp__tfl_harness__tfl_*`) are loaded inside the target study workspace. **Verify `tfl_project(action="status").project_root` matches the active workspace before proceeding.**

---

## 4. End-to-End 5-Stage Execution Protocol

Read `skills/tfl-workflow/SKILL.md` for full clinical SOP details. Always execute in order:

### Stage 1 — Initialize & Preprocess
1. Call `tfl_project(action="status")` and `tfl_status()`. If the user has not specified a scope/stage, report status and **stop to ask**.
2. Call `tfl_project(action="init")` (if unconfigured) and `tfl_preprocess()`.
3. Review `input_quality` summary and `shell_artifacts`. If `INPUT_CHANGED` / `INPUT_REVISION_REQUIRED`, present `changed_inputs` (hashes) to the user and pass `accepted_input_revision` only after confirmation.

### Stage 2 — Draft `shell_annotation`
1. Call `tfl_task(action="get", tfl_id=..., detail="annotation")` (add `variables=[...]` to expand Define-XML derivations/codelists; set `include_image=false` on repeated reads).
2. For long tables, batch rows using `tfl_task(action="update_rows", tfl_id=..., row_draft_token=..., rows=...)`.
3. Fill `analysis.population`, `analysis.treatment` (with `selection` if multiple candidates), `subject_key`, `count_unit`, `denominator`, `methods`, `missing_rule`, `total_rule`, `display.orientation="landscape"`, and `display.check_subject_counts=true` where `(N=...)` headers exist.
4. When unambiguous, configure `analysis.qc_rules` (`cohorts`, `cells`, `categories` with optional `label_map`, or `records`). Never reuse the same `numerator` across different treatment columns on one row, never share a non-spanning `header_n` `denominator_ref`, and keep `preceding_labels` unique.
5. Resolve all clinical ambiguities with the user, clear `questions: []`, and call `tfl_task(action="save_shell_annotation", tfl_id=..., shell_annotation=..., row_draft_token=...)` (omit `row_definitions` when passing `row_draft_token`).

### Stage 3 — Human Approval Gate (MANDATORY)
1. Call `tfl_confirm_shell_annotation()` (omit `tfl_id` to group all pending tables on one page).
2. Present the returned `review_url` to the user and **end your turn**. Wait for the user to review, click **Approve All / 一键批准** (or per-table actions), and click **Final Submit / 最终提交** in the browser.
3. Upon resume, re-read each task (`tfl_task(action="get")`) to obtain the approved `shell_annotation_hash` and any review feedback.

### Stage 4 — Generate Code, Execute in Docker & Repair Loop
1. Read language references via `tfl_reference(language="r"|"sas", tfl_id=...)`.
2. Write drafts to `work/R/<tfl_id>.R` or `work/SAS/<tfl_id>.sas` with the required English ASCII `program_header` comment and strict ironclad rounding rules (`d` / `d+1`, half away from zero, retain trailing zeros, suppress `-0.0`).
   - **R**: `R/tfl_io.R` is auto-preloaded. Use `tfl_read_adam()` and `tfl_export_xpt(final_df)` (plus `tfl_export_section_xpt()` for multi-section tables). Pass `report_spec` to use the unified deterministic landscape PDF renderer.
   - **SAS (OpenSAS 0.9.1)**: `SAS/tfl_macros.sas` is auto-preloaded (do **not** `%include`). Declare `length ... $200;` before `RETAIN`/empty-string init. Avoid many-to-many `MERGE` by `[STUDYID] USUBJID`, avoid `SET ... POINT=`, put constant assignments like `ONE=1;` before `OUTPUT;`, and follow `contract.xport_inputs` exactly.
3. Submit via `tfl_submit_r` / `tfl_submit_sas` (or serial `tfl_submit_batch`) with the approved `shell_annotation_hash`. Use `preflight_only=true` for zero-budget static checks.
4. On `AUTO_CHECK_FAILED`, call `tfl_task(action="get", tfl_id=..., detail="repair", language="r"|"sas")`, fix the root cause in code (or return to Stage 2 if statistical semantics must change), and resubmit. Never modify `qc_rules` or bypass guards just to pass.

### Stage 5 — Finalize & Dual-Language Comparison
1. Call `tfl_finalize(target_languages=["r","sas"], compare_pdf=true)` (omit `tfl_ids` for full study scope; set `compare_pdf=false` if user has not requested visual compare PDFs yet).
2. Check `status` (`DRAFT_COMPLETE` / `REVIEW_REQUIRED` / `INCOMPLETE`), `resume_count`, `pending`, `risks`, and `comparison.summary`.
3. Deliver paths to `output/pdf_output/tfl_finalization.json`, `output/pdf_output/{R,SAS}/tfl_draft_bundle.pdf`, `output/pdf_compare/tfl_compare_bundle.pdf`, and `output/pdf_compare/comparison_summary.json`.
4. **Never claim `AUTO_VALIDATED`, `DRAFT_COMPLETE`, or R/SAS agreement equals independent statistical QC or regulatory approval.**

---

## 5. Complete MCP Tool Quick Reference (15 Tools)

| Tool | Read-Only | Key Actions / Arguments | Purpose |
|---|---|---|---|
| `tfl_project` | No | `action`: `status`/`init`/`configure`/`doctor` | Study config, paths, budgets, and environment check |
| `tfl_status` | **Yes** | `tfl_id`, `attempt_id`, `report_id`, `target_languages` | Study progress, per-language coverage, attempt history |
| `tfl_preprocess` | No | `accepted_input_revision` | Freeze 4 inputs, run `input_quality`, render Shell JSON/PNG |
| `tfl_task` | No | `action`: `list`/`get`/`update_rows`/`save_shell_annotation` | Inspect task context (`detail`), edit row drafts, save specs |
| `tfl_confirm_shell_annotation` | No | `tfl_id`, `mode`: `review`/`approved` | Launch local ARS review UI or fetch approved HTML archive |
| `tfl_ars` | **Yes** | `tfl_id` (optional) | Export study-level or single-table CDISC ARS v1.0 JSON |
| `tfl_reference` | **Yes** | `language`: `r`/`sas`, `tfl_id` or `family` | Fetch language rules, OpenSAS compatibility, and templates |
| `tfl_submit_r` | No | `tfl_id`, `shell_annotation_hash`, `code`/`program_path`, `report_spec`, `preflight_only` | Static checks + Docker R run + PDF/XPT validation |
| `tfl_submit_sas` | No | `tfl_id`, `shell_annotation_hash`, `code`/`program_path`, `report_spec`, `additional_reports`, `preflight_only` | Static checks + Docker OpenSAS run + PDF/XPT validation |
| `tfl_submit_batch` | No | `language`, `submissions` (1–100) | Serial batch submission within one study |
| `tfl_revalidate` | No | `tfl_id`, `language` | Re-run last passing program under updated validator/manifest |
| `tfl_compare` | **Yes** | `tfl_ids` | Read-only R vs SAS structural and cell comparison |
| `tfl_compare_pdf` | No | `tfl_ids` | Render visual yellow-highlighted R vs SAS compare PDF bundle |
| `tfl_merge_pdf` | No | `language`, `require_match`, `tfl_ids` | Build bookmarked TOC PDF draft bundle |
| `tfl_finalize` | No | `target_languages`, `tfl_ids`, `compare_pdf` | Merge bundles, reconcile hashes, compare R/SAS, write report |

---

## 6. Hard Safety, Privacy & Non-Bypass Rules

1. **Single-Study Isolation**: Never access `..`, sibling study directories, harness internals, or host config files outside the bound study root.
2. **Never Read Raw Data Directly**: Never run `python`/`pandas`/`pyreadstat`/`Rscript` against `data/*` in shell. Use `tfl_task` metadata only.
3. **Never Bypass MCP or Approval**: Never call `harness.cli`, `harness.service`, `curl` the review server, or edit `.tfl/state.sqlite` directly.
4. **Never Extend Budgets Yourself**: Do not run `scripts/extend_attempts.py`. On `ATTEMPT_BUDGET_EXHAUSTED`, report the exact table, language, hash, error reason, and `operator_script`/`operator_args` to the human operator, then continue remaining tables.
5. **Read-Only Originals**: Never create, edit, move, or delete files inside `data/`, `tracker/`, `define/`, or `shell/`.

---

## 7. Error Code Recovery Matrix

| Error Code | Meaning | Required Agent Action |
|---|---|---|
| `PROJECT_SCOPE` | Tool call targeted a different study directory | Stop immediately and ask user to re-run `./start.sh <agent> <target_study>` |
| `INPUT_CHANGED` / `INPUT_REVISION_REQUIRED` | Source files changed SHA-256 | Show `changed_inputs` to user; pass `accepted_input_revision` only after confirmation |
| `ROW_DRAFT_CHANGED` | Stale `row_draft_token` | Re-read `tfl_task(action="get", detail="annotation")` to get latest token |
| `SPEC_NOT_CONFIRMED` | Spec unapproved or `spec_hash` mismatch | Re-read `tfl_task(action="get")`; approve in browser if unapproved, or copy exact latest `spec_hash` |
| `QC_RULE_INVALID` / `QC_RULE_CONFLICT` | Invalid or mismatched `analysis.qc_rules` | Fix cohort filters/columns/`label_map`/`preceding_labels`, save, and re-submit for review (budget preserved) |
| `AUTO_CHECK_FAILED` | Static, sandbox execution, or output validation failed | Inspect `tfl_task(action="get", detail="repair", language=...)`, fix code, resubmit with same approved hash |
| `SAS_INVALID_ARGUMENT` / `SAS_DATA_STEP_ERROR` | Engine `NOTE:` error during OpenSAS run | Read the sanitized `causes` / `message` (e.g. `Invalid argument to function INPUT`) and fix types/`strip()` |
| `TFL_INVALID_COUNT` / `TFL_INVALID_EVENT_COUNT` | Invalid count passed to `%tfl_fmt_npct*` | Check `out=<col>` and `reason=<tag>` (`missing_n`, `negative_or_nonint_n`, `nonint_dn`, `n_exceeds_dn`, etc.) |
| `ATTEMPT_BUDGET_EXHAUSTED` | Max attempts reached for `(tfl_id, language)` | Stop submitting that pair, report `operator_script`/`operator_args` to human, continue other tables |
| `SANDBOX_UNAVAILABLE` | Docker daemon or image missing | Ask user to start Docker and run `python scripts/sandboxes.py pull` (fallback: `docker build -t tfl-r-sandbox sandbox/` or `sandbox/sas/`) |
