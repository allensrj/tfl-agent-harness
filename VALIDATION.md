# Verification Record

> English summary & latest automated test results for `tfl-agent-harness` (`v1.0.0` + post-release hardening).  
> Back to [README](README.md) | [简体中文](README.zh-CN.md) | [Validation Contract](docs/VALIDATION_CONTRACT.md)

## Latest Automated Verification (`d6ef59e`)

Environment: macOS, Python 3.13, Docker Desktop, OpenSAS `0.9.1`, Node.js `22`.

| Scope | Command | Result |
|---|---|---|
| Python unit, Core, MCP, adapters & guards | `.venv/bin/python -m pytest -q` | **620 passed, 4 skipped** (~47s) |
| Live OpenSAS 0.9.1 Docker diagnostics & macros | `TFL_TEST_DOCKER=1 .venv/bin/python -m pytest -q tests/test_qc_docker.py -k test_sas_diagnostics_and_helpers` | **1 passed** (4.4s) |
| Node.js Pi batch submission smoke test | `node tests/pi-submit-batch-smoke.mjs` | **Passed** |
| Shell script syntax | `bash -n start.sh scripts/setup.sh` | **Passed** |

### Key Verified Invariants

- **XPORT Handling for OpenSAS**: OpenSAS 0.9.1 rejects `.xport` filenames directly; temporary SAS copies use `.xpt` automatically while R retains original `.xport` filenames.
- **Categorized Value-Free Diagnostics**: `TFL_INVALID_COUNT` and `TFL_INVALID_EVENT_COUNT` report `out=<col>` and categorized `reason=...` tags without printing numeric or patient values; `_ERROR_=1` surfaces only whitelisted ASCII engine `NOTE:` causes (e.g. `Invalid argument to function INPUT`).
- **SAS Static Guards**: Catches `$1` `RETAIN` empty-string truncation, many-to-many `MERGE` by `[STUDYID] USUBJID`, dead constant assignments after explicit `OUTPUT`, and unsupported `SET ... POINT=`. Tested against 112 passing SAS outputs with **0 false positives**.
- **Anti-Truncation & Header Parsing**: Multi-line same-cell treatment group headers stay intact (`SHELL_LAYOUT_VERSION = 6`). `validate_programming_note_parameters()` rejects dummy empty parameter headers (tested against 94 passing R/SAS XPTs with **0 false positives**).

## End-to-End Public Benchmark Sample (`CDISCPILOT01`)

- Study: Public **CDISC Pilot 01** (`21` TFL outputs: tables & listings) executed via OpenCode (`opencode-go/deepseek-v4.1-flash#high`) with browser-approved `shell_annotation`.
- Result: **R 21/21 `AUTO_VALIDATED`**, **SAS 21/21 `AUTO_VALIDATED`**, **`tfl_finalization.json`: `DRAFT_COMPLETE`**, **Dual-Language Compare: `21 / 21 MATCHED` (0 differences)**.
- Representative renders are included in [`docs/assets/`](docs/assets/).

> [!NOTE]
> `AUTO_VALIDATED` and R/SAS agreement verify deterministic structure, formatting, and declared statistical relationships only. They do **not** constitute independent statistical QC, 21 CFR Part 11 validation, or formal regulatory approval.
