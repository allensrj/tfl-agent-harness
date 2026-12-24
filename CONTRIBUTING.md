# Contributing to tfl-agent-harness

Thank you for considering contributing to **tfl-agent-harness**! By submitting a pull request, you agree that your contribution will be licensed under the **Apache License, Version 2.0** (see [LICENSE](LICENSE)).

## Development Setup

```bash
# 1. Install Python dependencies and pull prebuilt sandboxes (uv recommended)
./scripts/setup.sh --pull-images
# Windows CMD: scripts\setup.bat --pull-images

# 2. Optional: build execution sandboxes locally (when modifying sandbox/ Dockerfiles)
.venv/bin/python scripts/sandboxes.py build
# Or: docker build -t tfl-r-sandbox sandbox/ && docker build -t tfl-sas-sandbox:0.9.1 sandbox/sas/
```

## Running Tests

```bash
# Full Python test suite (unit, Core, MCP, adapters, validation guards)
.venv/bin/python -m pytest -q

# Node.js Pi adapter smoke test
node tests/pi-submit-batch-smoke.mjs

# Docker R + OpenSAS integration tests (requires built sandbox images)
TFL_TEST_DOCKER=1 .venv/bin/python -m pytest -q tests/test_qc_docker.py
```

## Contribution Guidelines

1. **Synthetic Data Only**: Never commit proprietary study data, patient records, sponsor identifiers, API keys, or local machine paths (`/Users/...`, `/home/...`).
2. **Preserve Privacy Invariants**: Diagnostics, static guards, and MCP responses must never echo raw data values, quoted row text, or PDV dumps.
3. **Keep Host & Core Decoupled**: Domain logic, validation, and state transitions belong in `harness/`; thin host-specific config/hooks belong in `adapters/` or `harness/launcher.py`.
4. **Update Docs & Tests Together**:
   - If you add, remove, or rename an MCP tool in `harness/mcp_server.py`, update the tool tables in **both** `README.md` (`## Unified MCP Toolset`) and `README.zh-CN.md` (`## 统一 MCP 工具集`) — verified automatically by `tests/test_mcp_server.py`.
   - Include focused regression tests for every bug fix or new validation guard.
5. **Shell Scripts & Formatting**: Validate shell edits with `bash -n start.sh scripts/setup.sh .devcontainer/post-create.sh`.

## Pull Request Checklist

- [ ] `.venv/bin/python -m pytest -q` passes with zero failures.
- [ ] `node tests/pi-submit-batch-smoke.mjs` passes (if touching Pi adapter or MCP submission contracts).
- [ ] `TFL_TEST_DOCKER=1 .venv/bin/python -m pytest -q tests/test_qc_docker.py` passes (if touching `SAS/`, `R/`, `sandbox/`, or `harness/runner.py`).
- [ ] No real study data, secrets, or local paths introduced.
- [ ] `README.md` / `README.zh-CN.md` / `AGENT_README.md` updated if CLI flags, prerequisites, or MCP tools changed.
