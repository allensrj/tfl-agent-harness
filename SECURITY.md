# Security & Privacy Policy

## Security & Isolation Model

`tfl-agent-harness` is designed as a deterministic local boundary around untrusted LLM-generated R/SAS code and sensitive clinical study data:

1. **Zero Raw Patient Rows in LLM / MCP Context**: Metadata extraction, `input_quality`, `qc_rules`, and diagnostics only expose schema-level metadata, aggregate counts, and value-free error codes. Identifiers and raw subject rows are omitted from MCP responses and reports.
2. **Read-Only Inputs & SHA-256 Snapshot Freeze**: Study source materials (`data/`, `tracker/`, `define/`, `shell/`) are treated as read-only inputs. Preprocessing freezes read-only snapshots verified by SHA-256 hashes.
3. **Single-Study Directory Lock & Host Guards**:
   - The MCP server supports `--study <dir>` lock mode, rejecting requests targeting any foreign `project_root`.
   - Host adapters configure `PreToolUse` / `BeforeTool` guards (`harness/host_guard.py`), Seatbelt filesystem policies (Codex), or permission rules (OpenCode, Claude Code, Kimi, Cursor, VS Code Copilot, Gemini CLI, WorkBuddy, CodeBuddy, Antigravity) to restrict writes to `work/R/` and `work/SAS/` and deny direct reads of `data/` and `.tfl/`.
   - `--isolate-host` wraps CLI hosts in OS-level sandboxing (`sandbox-exec` on macOS, `bubblewrap` on Linux).
4. **Network-Isolated Execution Sandboxes**:
   - All generated R and SAS programs run inside ephemeral Docker containers with `--network=none`, read-only root filesystems, non-root users (`uid=1000`), memory/CPU/PID limits, log size caps (16 MiB), and no host credentials or environment variables passed in.
5. **Human Approval Gate**:
   - Specifications (`shell_annotation`) can only be approved through the local CDISC ARS review web UI (`127.0.0.1`), protected by a per-session nonce token and SHA-256 hash binding.
6. **Regulatory Boundary**:
   - This software is **not** a 21 CFR Part 11 or GxP-validated computerized system. See the disclaimer in `README.md`.

## Reporting a Vulnerability

If you discover a security vulnerability, sandbox escape, privacy leak (e.g. raw patient data echoed into logs/MCP responses), or host-guard bypass:

1. **Do not** open a public issue containing real clinical data, exploit payloads, or credentials.
2. Report it privately via GitHub **Security Advisories** (*Security → Report a vulnerability*) on the repository.
3. Include a minimal reproduction using synthetic data only (never real study records), the commit SHA, host agent/version, and OS/Docker version.

We aim to acknowledge reports within 3 business days and coordinate a fix before public disclosure.
