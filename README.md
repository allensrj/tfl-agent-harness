# tfl-agent-harness

**A deterministic, multi-agent harness for clinical trial TFL (Tables, Figures, and Listings) generation and dual-language R/SAS verification.**

**English** | [简体中文](README.zh-CN.md) | [Agent Guide](AGENT_README.md) | [llms.txt](llms.txt) | [Validation Contract](docs/VALIDATION_CONTRACT.md)

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](https://www.python.org/downloads/)
[![R Sandbox](https://img.shields.io/badge/R_Sandbox-4.5.2-276DC3.svg)](sandbox/Dockerfile)
[![OpenSAS](https://img.shields.io/badge/OpenSAS-0.9.1-006699.svg)](sandbox/sas/Dockerfile)
[![CDISC ARS](https://img.shields.io/badge/CDISC_ARS-v1.0-2E7D32.svg)](#how-it-works)

> [!IMPORTANT]
> **Regulatory & Intended-Use Disclaimer**: `tfl-agent-harness` is an open-source engineering harness for automated draft TFL programming and structured pre-checks. It is **not** a 21 CFR Part 11 or GxP-validated computerized system. `AUTO_VALIDATED`, `DRAFT_COMPLETE`, and R/SAS agreement verify deterministic structure, formatting, and declared rules only — they do **not** replace independent statistical QC, medical/statistical review, or formal regulatory approval.

---

## How It Works

**No built-in LLM API. Zero vendor lock-in.** Your existing Coding Agent performs clinical reasoning, ambiguity resolution, `shell_annotation` drafting, R/SAS programming, and failure repair. This repository supplies the **deterministic local engine (`harness/`)** that enforces inputs, human approval, sandboxed execution, and automated verification.

```text
Any Coding Agent (OpenCode / Claude Code / Codex / Pi / Cursor / Copilot / Gemini / Kimi / ...)
  │  Shared SOP:       skills/tfl-workflow/SKILL.md  (or AGENT_README.md)
  │  Shared Protocol:  In-process stdio MCP Server (15 tools) / JSON CLI
  ▼
Deterministic TFL Core (harness/)
  ├── Inputs & Snapshots:   ADaM + Define-XML 2.0/2.1 + Tracker + Shell DOCX/PNG (SHA-256 frozen)
  ├── Annotation & Review:  Stable row_id + CDISC ARS v1.0 + Local Browser Review UI + HTML Archives
  ├── Isolated Execution:   --network=none Docker Sandboxes (R 4.5.2 & OpenSAS 0.9.1, non-root, RO rootfs)
  └── Verification & Diff:  Static Guards + Layout/Statistical/qc_rules Checks + R vs SAS Compare PDF
```

---

## Visual Showcase (`CDISCPILOT01` Public Study)

All screenshots below are rendered directly from a completed public **CDISC Pilot 01** run (`21/21 R AUTO_VALIDATED`, `21/21 SAS AUTO_VALIDATED`, `21/21 MATCHED` with 0 differences).

| 1. Local CDISC ARS Review Archive (Annotated Shell) | 2. Deterministic Landscape TFL PDF (Table 14.1.2) |
| :---: | :---: |
| ![Annotated Shell and CDISC ARS review archive](docs/assets/review-workbench.png) | ![Rendered landscape Table 14.1.2 Demographics PDF](docs/assets/tfl-pdf-sample.png) |

| 3. Dual-Language Compare Bundle TOC (21/21 Matched) | 4. Single-Table R vs SAS Visual Comparison |
| :---: | :---: |
| ![Dual-language R vs SAS comparison table of contents](docs/assets/compare-summary-sample.png) | ![Table 14.1.2 R vs SAS comparison showing 0 differences](docs/assets/compare-table-sample.png) |

---

## Prerequisites & Downloads

Install the required host tools before setting up the repository. **You do not need to install R or commercial SAS locally** — both run inside reproducible Docker containers built in one command.

| Component | Required? | Download / Official Guide | Role |
| :--- | :---: | :--- | :--- |
| **Python 3.11+** | **Yes** | [python.org/downloads](https://www.python.org/downloads/) | Runs the deterministic Core, MCP server, and CLI |
| **`uv`** (recommended) | Recommended | [docs.astral.sh/uv](https://docs.astral.sh/uv/getting-started/installation/) | Fast, lockfile-pinned `.venv` setup via `uv.lock` (`setup.sh` / `setup.bat` fall back to `pip` if absent) |
| **Docker Desktop / Engine** | **Yes** (for execution) | [docs.docker.com/get-docker](https://docs.docker.com/get-docker/) | Runs untrusted R & SAS code in `--network=none` sandboxes (on Windows, use Docker Desktop with the WSL 2 backend) |
| **R Sandbox Image** (`tfl-r-sandbox`) | For R | Built locally via `docker build -t tfl-r-sandbox sandbox/` | `rocker/r-ver:4.5.2` + pinned P3M CRAN snapshot (`2026-01-26`) |
| **OpenSAS Sandbox Image** (`tfl-sas-sandbox:0.9.1`) | For SAS | Built locally via `docker build -t tfl-sas-sandbox:0.9.1 sandbox/sas/` | Downloads & SHA-256 verifies [`kirha-ai/opensas v0.9.1`](https://github.com/kirha-ai/opensas/releases/tag/v0.9.1) (`amd64`/`arm64`) |
| **Node.js 20+** | Optional | [nodejs.org](https://nodejs.org/) | Only needed for Pi 1.4+ extension & JS smoke tests |
| **Coding Agent Host** | **Yes** | Any of the [12+ supported hosts](#supported-coding-agents) | Provides LLM reasoning, coding, and iterative repair |

### One-Click Environment Bootstrap

```bash
# 1. Install uv (optional but recommended for exact lockfile reproducibility)
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. Clone the repository & create .venv with all Python packages
git clone https://github.com/allensrj/tfl-agent-harness.git
cd tfl-agent-harness
./scripts/setup.sh

# 3. Build the R and OpenSAS Docker sandboxes (requires Docker running)
docker build -t tfl-r-sandbox sandbox/
docker build -t tfl-sas-sandbox:0.9.1 sandbox/sas/
```

<details>
<summary><b>Windows (CMD / PowerShell)</b></summary>

Ensure **Python 3.11+** (`py -3` or `python` on `PATH`) and **Docker Desktop** (with the WSL 2 backend) are installed and running. Git Bash users can also run `./scripts/setup.sh` and `./start.sh` directly.

**Command Prompt (CMD)**

```bat
:: 1. Clone and create .venv (uses uv if installed, otherwise falls back to pip)
git clone https://github.com/allensrj/tfl-agent-harness.git
cd tfl-agent-harness
scripts\setup.bat

:: 2. Build the R and OpenSAS Docker sandboxes (requires Docker Desktop running)
docker build -t tfl-r-sandbox sandbox/
docker build -t tfl-sas-sandbox:0.9.1 sandbox/sas/

:: 3. Prepare the example study
start.bat opencode examples\demo1 --prepare-only

:: 4. Run tests
.venv\Scripts\python.exe -m pytest -q
```

**PowerShell**

```powershell
# 1. (Optional) Install uv for exact lockfile reproducibility
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"

# 2. Clone and create .venv (uses uv if installed, otherwise falls back to pip)
git clone https://github.com/allensrj/tfl-agent-harness.git
cd tfl-agent-harness
.\scripts\setup.bat

# 3. Build the R and OpenSAS Docker sandboxes (requires Docker Desktop running)
docker build -t tfl-r-sandbox sandbox/
docker build -t tfl-sas-sandbox:0.9.1 sandbox/sas/

# 4. Prepare the example study
.\start.bat opencode examples\demo1 --prepare-only

# 5. Run tests
.\.venv\Scripts\python.exe -m pytest -q
```

</details>

<details>
<summary><b>Plain <code>pip</code> installation (without <code>uv</code>)</b></summary>

`./scripts/setup.sh` (and `scripts\setup.bat` on Windows) automatically fall back to `pip` when `uv` is not installed. You can also run it directly:

**macOS / Linux**

```bash
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e ".[dev]"
```

**Windows (CMD / PowerShell)**

```bat
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

</details>

### Python Packages Installed in `.venv`

All Python dependencies are declared in [`pyproject.toml`](pyproject.toml) and pinned in [`uv.lock`](uv.lock) (no manual per-package installs needed):

| Package | Version Constraint | Purpose |
| :--- | :--- | :--- |
| `python-docx` | `>=1.1,<2` | Parses Table Shell DOCX structure, spans, and footnotes |
| `pypdf` | `>=6,<7` | PDF inspection, bookmarking, and draft bundle merging |
| `pyreadstat` | `>=1.3,<2` | Reads/writes SAS XPORT (`.xpt`/`.xport`) and `.sas7bdat` schemas & display tables |
| `pandas` | `>=2.2` | Tabular processing for validation, alignment, and input quality audits |
| `openpyxl` | `>=3.1,<4` | Parses Excel (`.xlsx`/`.xlsm`) TFL Trackers |
| `pillow` | `>=10.1` | Renders and verifies Shell PNG snapshots |
| `reportlab` | `>=4,<5` | Deterministic landscape PDF rendering, TOCs, and visual comparison PDFs |
| `pydantic` | `>=2,<3` | Strict schema validation for `shell_annotation`, `report_spec`, and `qc_rules` |
| `pyyaml` | `>=6,<7` | Reads programming reference catalogs and adapter YAML configs |
| `pytest` *(dev)* | `>=8,<10` | Runs the automated unit, MCP, adapter, and Docker integration test suites |

### Preinstalled Sandbox Packages

- **R Sandbox (`sandbox/Dockerfile`, `rocker/r-ver:4.5.2`, P3M snapshot `2026-01-26`)**: `reporter`, `haven`, `dplyr`, `tidyr`, `tibble`, `stringr`, `purrr`, `forcats`, `lubridate`, `survival`, `emmeans`, `broom`, `ggplot2` — plus auto-preloaded `R/tfl_io.R`.
- **OpenSAS Sandbox (`sandbox/sas/Dockerfile`, `v0.9.1`)**: SHA-256 verified upstream binary (`amd64` / `arm64`) — plus auto-preloaded `SAS/tfl_macros.sas` (`%tfl_fmt_*`, `%tfl_stats`, `%tfl_freq`, `%tfl_final`, `%tfl_export`).

---

## 5-Minute Quickstart (`examples/demo1/`)

```bash
# Prepare the included public CDISC Pilot 01 example study for your agent
# Replace <agent> with opencode, claude-code, codex, pi, cursor, gemini-cli, etc.
# On Windows CMD: start.bat opencode examples\demo1 --prepare-only
# On Windows PowerShell: .\start.bat opencode examples\demo1 --prepare-only
./start.sh opencode examples/demo1 --prepare-only

# Verify the test suite passes
# On Windows (CMD / PowerShell): .venv\Scripts\python.exe -m pytest -q
.venv/bin/python -m pytest -q
```

Then open `examples/demo1` in your Coding Agent and prompt:

> *"Read `tfl-workflow` skill (or `AGENT_README.md`) and check the current study status."*

A typical study follows 5 deterministic stages:
1. **Init & Preprocess** (`tfl_project`, `tfl_preprocess`) — freezes `data/`, `tracker/`, `define/`, `shell/` with SHA-256 hashes and generates `input_quality.html`.
2. **Draft `shell_annotation`** (`tfl_task`) — drafts per-row specs with stable `row_id`, treatment candidates, and optional `qc_rules`.
3. **Human Approval Gate** (`tfl_confirm_shell_annotation`) — opens a local CDISC ARS Annotated Shell review UI (`127.0.0.1`) for one-click approval or targeted feedback.
4. **Sandboxed R/SAS Programming** (`tfl_submit_r`, `tfl_submit_sas`, `tfl_submit_batch`) — runs inside `--network=none` Docker sandboxes with static guards, rounding/header checks, and `detail="repair"` feedback loops.
5. **Finalize & Dual-Language Compare** (`tfl_finalize`) — merges bookmarked PDF bundles, compares R vs SAS display XPTs, and outputs `output/pdf_compare/tfl_compare_bundle.pdf` + `output/pdf_output/tfl_finalization.json`.

---

## Supported Coding Agents

All hosts share the exact same launcher options and deterministic Core — use `./start.sh <agent> <study_dir> [options]` on macOS/Linux/Git Bash, `start.bat <agent> <study_dir> [options]` in Windows CMD, or `.\start.bat <agent> <study_dir> [options]` in Windows PowerShell:

| Coding Agent | Launch Command | MCP Config & Guard Highlights |
| :--- | :--- | :--- |
| **Pi 1.4+** | `./start.sh pi <study_dir> [-- --resume]` | Native extension RPC, `tool_call` hook, parallel sub-agent drafting |
| **Codex Desktop / CLI** | `./start.sh codex <study_dir> [--prepare-only]` | `.codex/config.toml` + Seatbelt filesystem isolation (`work/{R,SAS}` writable only) |
| **OpenCode** | `./start.sh opencode <study_dir> [--prepare-only]` | `opencode.json` (`timeout: 660000`) + scoped deny/allow permissions (`tool-output/**` allowed) |
| **Claude Code** | `./start.sh claude-code <study_dir> [--prepare-only]` | `.mcp.json` + `.claude/settings.json` `PreToolUse` hard guard (`harness/host_guard.py`) |
| **DeepSeek Harness (`dsh`)** | `./start.sh dsh <study_dir> [--dsh-profile web]` | Cordis `--patch` YAML + locked `--study` MCP + managed skill copy |
| **Kimi Code** | `./start.sh kimi <study_dir> [--prepare-only]` | `.kimi/mcp.json` + managed `PreToolUse` hook |
| **Antigravity (`agy`)** | `./start.sh antigravity <study_dir> [--prepare-only]` | Native plugin `.agents/plugins/tfl-agent-harness/` + `hooks.json` `PreToolUse` guard |
| **WorkBuddy** | `./start.sh workbuddy <study_dir> [--prepare-only]` | Global `${CODEBUDDY_PROJECT_DIR}` MCP template + `PreToolUse` guard |
| **CodeBuddy** | `./start.sh codebuddy <study_dir> [--prepare-only]` | `.codebuddy/mcp.json` + `PreToolUse` guard + `CODEBUDDY.md` |
| **Cursor** | `./start.sh cursor <study_dir> [--prepare-only]` | `.cursor/mcp.json` + fail-closed `hooks.json` + `.cursor/rules/tfl-study.mdc` |
| **VS Code Copilot** | `./start.sh vscode-copilot <study_dir> [--prepare-only]` | `.vscode/mcp.json` + `.github/hooks/tfl-study-guard.json` |
| **Gemini CLI** | `./start.sh gemini-cli <study_dir> [--prepare-only]` | `.gemini/settings.json` + `BeforeTool` guard + `GEMINI.md` |
| **Generic MCP** | `./start.sh generic <study_dir> [--prepare-only]` | `.mcp.json` (locked `--study` stdio) + `.agents/skills/` + `AGENTS.md` |

> **Windows note**: Replace `./start.sh` in the table above with `start.bat` (CMD) or `.\start.bat` (PowerShell), or run `./start.sh` inside Git Bash. `--isolate-host` relies on macOS `sandbox-exec` or Linux `bubblewrap` and is not available on Windows; on Windows, study isolation still relies on the locked MCP `--study` server, host `PreToolUse` guards, and `--network=none` Docker sandboxes.

Detailed adapter guides: [Pi](adapters/pi/README.md) · [Codex](adapters/codex/README.md) · [DSH](adapters/dsh/README.md) · [WorkBuddy & CodeBuddy](adapters/workbuddy/README.md) · [Universal MCP](adapters/universal-mcp/README.md)

---

## Unified MCP Toolset

The in-process zero-dependency MCP server (`harness/mcp_server.py` / `tfl-mcp`) exposes 15 tools with standard MCP `ToolAnnotations` (`destructiveHint: false`, `openWorldHint: false`):

| Tool | Responsibility |
| :--- | :--- |
| `tfl_project` | Study configuration, paths, budgets, and environment doctor (`status`/`init`/`configure`/`doctor`) |
| `tfl_status` | Study-level progress, per-language coverage, attempt history, and section diagnostics |
| `tfl_preprocess` | Freezes 4 inputs with SHA-256, runs `input_quality`, renders Shell JSON/PNG |
| `tfl_task` | `list` / `get` (`annotation`\|`repair`\|`summary`\|`full` + Shell PNG) / `update_rows` / `save_shell_annotation` |
| `tfl_confirm_shell_annotation` | Launches local CDISC ARS Annotated Shell review UI or queries approved HTML archives |
| `tfl_ars` | Exports study-level or single-table CDISC ARS v1.0 JSON |
| `tfl_reference` | Fetches R / OpenSAS 0.9.1 programming standards and matched table templates |
| `tfl_submit_r` | R static checks + Docker R execution + PDF/XPT validation (optional `report_spec`) |
| `tfl_submit_sas` | OpenSAS static checks + Docker OpenSAS execution + multi-section PDF/XPT validation |
| `tfl_submit_batch` | Serial same-language batch submission (1–100 tables) |
| `tfl_revalidate` | Re-runs last passing program under updated validator/acceptance rules |
| `tfl_compare` | Read-only structural, header, order, and cell-level R vs SAS comparison |
| `tfl_compare_pdf` | Generates visual yellow-highlighted R vs SAS comparison PDFs and TOC bundle |
| `tfl_merge_pdf` | Merges validated PDFs in Tracker order with clickable TOC and PDF bookmarks |
| `tfl_finalize` | Merges bundles, reconciles hashes, compares R/SAS, and writes `tfl_finalization.json` |

---

## Repository Layout

| Path | Description |
| :--- | :--- |
| `harness/` | Core deterministic engine (materials, row drafts, treatment discovery, ARS projection, review UI, runner, guards, MCP server, CLI) |
| `skills/tfl-workflow/` | Shared host-agnostic clinical SOP (`SKILL.md`, `check_permissions.py`) |
| `adapters/` & `.pi/` | Thin adapters for 12+ Coding Agent hosts |
| `R/` & `SAS/` | Auto-preloaded sandbox helper libraries (`R/tfl_io.R`, `SAS/tfl_macros.sas`, `SAS/bootstrap.sas`) |
| `sandbox/` | Reproducible Dockerfiles for R (`tfl-r-sandbox`) and OpenSAS (`tfl-sas-sandbox:0.9.1`) |
| `references/` | R and OpenSAS 0.9.1 programming guides and table templates |
| `start.sh` & `start.bat` | Unified cross-platform study launcher (macOS / Linux / Windows CMD, PowerShell, and Git Bash) |
| `scripts/` | `setup.sh`, `setup.bat`, `create_demo.py`, `manage_snapshots.py`, `extend_attempts.py`, `smoke_*.py` |
| `examples/demo1/` | Public CDISC Pilot 01 starter study |
| `docs/` | Detailed validation contract (`VALIDATION_CONTRACT.md`), migration notes (`MIGRATION.md`), and showcase assets (`assets/`) |
| `tests/` | Python unit/MCP/adapter/Docker tests (`620 passed`) and Node.js Pi smoke tests |

---

## Testing & Verification

```bash
# Full Python test suite (unit, Core, MCP, adapters, guards)
.venv/bin/python -m pytest -q

# Node.js Pi extension smoke test
node tests/pi-submit-batch-smoke.mjs

# Live Docker R + OpenSAS integration tests (requires built sandbox images)
TFL_TEST_DOCKER=1 .venv/bin/python -m pytest -q tests/test_qc_docker.py

# Optional end-to-end Docker smoke scripts
.venv/bin/python scripts/smoke_test.py /tmp/tfl-r-smoke
.venv/bin/python scripts/smoke_sas.py /tmp/tfl-sas-smoke
```

<details>
<summary><b>Windows (CMD / PowerShell)</b></summary>

**Command Prompt (CMD)**

```bat
:: Full Python test suite
.venv\Scripts\python.exe -m pytest -q

:: Node.js Pi extension smoke test
node tests\pi-submit-batch-smoke.mjs

:: Live Docker R + OpenSAS integration tests (requires built sandbox images)
set TFL_TEST_DOCKER=1
.venv\Scripts\python.exe -m pytest -q tests\test_qc_docker.py
set TFL_TEST_DOCKER=

:: Optional end-to-end Docker smoke scripts
.venv\Scripts\python.exe scripts\smoke_test.py %TEMP%\tfl-r-smoke
.venv\Scripts\python.exe scripts\smoke_sas.py %TEMP%\tfl-sas-smoke
```

**PowerShell**

```powershell
# Full Python test suite
.\.venv\Scripts\python.exe -m pytest -q

# Node.js Pi extension smoke test
node tests\pi-submit-batch-smoke.mjs

# Live Docker R + OpenSAS integration tests (requires built sandbox images)
$env:TFL_TEST_DOCKER = "1"
.\.venv\Scripts\python.exe -m pytest -q tests\test_qc_docker.py
Remove-Item Env:TFL_TEST_DOCKER

# Optional end-to-end Docker smoke scripts
.\.venv\Scripts\python.exe scripts\smoke_test.py "$env:TEMP\tfl-r-smoke"
.\.venv\Scripts\python.exe scripts\smoke_sas.py "$env:TEMP\tfl-sas-smoke"
```

</details>

See [VALIDATION.md](VALIDATION.md) for latest test results and [docs/VALIDATION_CONTRACT.md](docs/VALIDATION_CONTRACT.md) for the complete validation, `qc_rules`, character filtering, rounding, and snapshot-cleanup contract.

---

## Documentation

- **For Humans**: [README.md](README.md) · [简体中文 README](README.zh-CN.md) · [VALIDATION.md](VALIDATION.md) · [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [SECURITY.md](SECURITY.md)
- **For Coding Agents**: [AGENT_README.md](AGENT_README.md) · [llms.txt](llms.txt) · [AGENTS.md](AGENTS.md) · [`skills/tfl-workflow/SKILL.md`](skills/tfl-workflow/SKILL.md)

---

## License & Third-Party Notices

Licensed under the **Apache License, Version 2.0** — see [LICENSE](LICENSE) and [NOTICE](NOTICE) for copyright and third-party attributions (including CDISC Pilot 01 sample data, `define2-1-0.xsl`, `rocker/r-ver`, and OpenSAS `v0.9.1`).
