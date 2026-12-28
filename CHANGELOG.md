# Changelog

All notable changes to `tfl-agent-harness` are documented in this file.

## Unreleased (post-`v1.0.0` hardening)

- **Windows OpenSAS XPT Compatibility (`#1`, reported by `@bbg512`)**
  - Added centralized `harness.common.read_xport()` wrapper that recovers from Windows UCRT `OSError: [Errno 22] Invalid argument` caused by pre-1970 XPT v5 header timestamps (e.g. OpenSAS 0.9.1 writing `01JAN60:00:00:00`) by normalizing timestamps in a closed temporary copy without altering the original file.
  - Switched all `read_xport` call sites across `harness/` and `scripts/` to `harness.common.read_xport()`.
  - Classified unexpected non-`ValidationIssue` `OSError`s in `harness.diagnostics.output_issue()` as `OUTPUT_IO_ERROR` with `repair_target="environment"` so agents are not misled into rewriting code.
- **Supported Host Matrix**
  - Removed `claude-code` (`claude`) from the supported Coding Agent hosts across `harness/launcher.py`, `harness/host_guard.py`, `harness/mcp_server.py`, `adapters/universal-mcp/configure_mcp.py`, setup scripts, documentation, and tests (now 11 primary hosts + `generic`).
- **Onboarding & Prebuilt Sandboxes**
  - Added GitHub Actions workflow (`.github/workflows/publish-sandboxes.yml`) to build and publish multi-arch (`linux/amd64`, `linux/arm64`) prebuilt R (`4.5.2`) and OpenSAS (`0.9.1`) sandbox images to GHCR.
  - Added `harness.project.prebuilt_image_candidates()` and local prebuilt-tag fallback in `image_info()` / `doctor()` (zero network calls inside runtime checks).
  - Added cross-platform `scripts/sandboxes.py` CLI (`pull`, `build`, `save`, `load`, `doctor`) supporting custom mirror registries (`--registry` / `TFL_IMAGE_REGISTRY`), offline `.tar` bundles, and Stage 1–3 vs 4–5 diagnostics.
  - Standardized Windows setup on pure-ASCII CRLF CMD script `scripts/setup.bat` alongside `scripts/setup.sh` (`--mirror cn`, `--pull-images`, `--build-images`, `--fallback-build`, `--registry`, `--only`, `--help`, automatic `uv` / Python 3.11+ `pip` fallback, and `doctor` diagnostics).
  - Added `.devcontainer/devcontainer.json` and `.devcontainer/post-create.sh` for zero-install GitHub Codespaces tryouts.
- **Release & Documentation**
  - Added Apache-2.0 `LICENSE`, `NOTICE`, `SECURITY.md`, `CONTRIBUTING.md`, and GitHub Actions CI (`.github/workflows/ci.yml`).
  - Added bilingual flagship READMEs (`README.md` English + `README.zh-CN.md` Chinese), agent-facing guides (`AGENT_README.md` + `llms.txt`), CDISC Pilot 01 showcase screenshots (`docs/assets/`), and modularized validation docs (`docs/VALIDATION_CONTRACT.md`, `docs/MIGRATION.md`).
  - Enhanced `scripts/setup.sh` with automatic `pip` fallback when `uv` is absent.
- **SAS Diagnostics & Static Guards (`d6ef59e`, `c7377c4`, `31e17ab`)**
  - Categorized `TFL_INVALID_COUNT` and `TFL_INVALID_EVENT_COUNT` diagnostics in `SAS/tfl_macros.sas` with `out=<col>` and value-free `reason=...` tags.
  - Surfaced strictly whitelisted value-free engine `NOTE:` causes (`SAS_INVALID_ARGUMENT`, `SAS_DATA_STEP_ERROR`).
  - Added static SAS guards for `$1` `RETAIN` empty-string truncation, many-to-many `MERGE` by `[STUDYID] USUBJID`, dead constant assignments after explicit `OUTPUT` statements, and `SET ... POINT=`.
  - Hardened `validate_programming_note_parameters()` to reject dummy empty parameter header rows.
  - Added `nearby_labels` to `ROW_MISSING` / `ROW_ORDER` diagnostics and actual-value/$1-truncation hints to `check_parameter_digits()`.
- **Shell Parsing, QC Rules, OpenCode & Total Checks (`31e17ab`, `4523f02`)**
  - Bumped `SHELL_LAYOUT_VERSION` to `6`; fixed multi-line same-cell treatment group header parsing (`column_header_row_groups()`).
  - Updated OpenCode permission config to allow reading spilled `tool-output/**` while denying `websearch`/`webfetch`, `data/**`, and `.tfl/**`.
  - Added `Category.label_map` and strengthened `rules_for()` validation (shared numerators, non-spanning header denominators, repeating template `preceding_labels`, unmapped coded variables).
  - Enabled bounded-unassigned arm-vs-Overall `GROUP_TOTAL_MISMATCH` checks when a small number of subjects lack treatment assignment in non-crossover studies.
  - Clarified `SPEC_NOT_CONFIRMED` error messages to distinguish unapproved specs from hash mismatches.

## `v1.0.0` (2026-12-06)

- Unified multi-agent clinical TFL Core (`harness/`) with in-process zero-dependency stdio MCP Server (`harness/mcp_server.py`, 15 tools) and unified `./start.sh <agent> <study_dir>` launcher.
- Full-level support for 11+ Coding Agent hosts: Pi 1.4+, Codex Desktop/CLI, DeepSeek Harness (`dsh`), OpenCode, Kimi Code, Antigravity, WorkBuddy, CodeBuddy, Cursor, VS Code Copilot, Gemini CLI, and Generic MCP.
- CDISC ARS v1.0 metadata projection, local browser Annotated Shell review UI with offline HTML archives, stable `row_id` incremental row drafts (`update_rows`), multi-candidate treatment variable discovery, and task-focused context views (`detail="annotation"|"repair"`).
- Isolated `--network=none` Docker execution sandboxes for R (`tfl-r-sandbox`, `rocker/r-ver:4.5.2`) and OpenSAS (`tfl-sas-sandbox:0.9.1`), preloaded helper libraries (`R/tfl_io.R`, `SAS/tfl_macros.sas`), deterministic landscape PDF rendering, input quality auditing, SHA-256 snapshot freezing, dual-language comparison, and bookmarked PDF bundling (`tfl_finalize`).
