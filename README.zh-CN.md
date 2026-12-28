# tfl-agent-harness

**面向临床试验 TFL（图表清单）生成与 R/SAS 双语验证的确定性多 Agent 工程底座。**

[English](README.md) | **简体中文** | [Agent 使用手册](AGENT_README.md) | [llms.txt](llms.txt) | [验收契约细则](docs/VALIDATION_CONTRACT.md)

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](https://www.python.org/downloads/)
[![R Sandbox](https://img.shields.io/badge/R_Sandbox-4.5.2-276DC3.svg)](sandbox/Dockerfile)
[![OpenSAS](https://img.shields.io/badge/OpenSAS-0.9.1-006699.svg)](sandbox/sas/Dockerfile)
[![CDISC ARS](https://img.shields.io/badge/CDISC_ARS-v1.0-2E7D32.svg)](#工作原理)
[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/allensrj/tfl-agent-harness?quickstart=1)

> [!IMPORTANT]
> **合规与使用声明**：`tfl-agent-harness` 是用于自动化生成草稿 TFL 与执行结构化预检的开源工程工具，**并非**经过 21 CFR Part 11 或 GxP 验证的计算机化系统。`AUTO_VALIDATED`、`DRAFT_COMPLETE` 及双语一致仅代表通过自动结构、版式与已声明规则核验，**不等同于**独立统计 QC、医学/统计审阅或监管申报批准。

---

## 工作原理

**不内置 LLM API，不绑定任何模型厂商。** 临床理解、歧义澄清、`shell_annotation` 起草、R/SAS 编程与失败修复均由你当前使用的 **Coding Agent 宿主**完成；本仓库的 **Python 核心（`harness/`）** 提供确定性输入冻结、CDISC ARS 审阅闸门、无网 Docker 沙箱与自动化双语验收。

```text
任意 Coding Agent（OpenCode / Codex / Pi / Cursor / Copilot / Gemini / Kimi / ...）
  │  统一 SOP:       skills/tfl-workflow/SKILL.md  （Agent 入门见 AGENT_README.md）
  │  统一协议:       进程内零依赖 stdio MCP Server（15 工具） / JSON CLI
  ▼
确定性 TFL 核心（harness/）
  ├── 输入与快照 (阶段 1):          ADaM + Define-XML 2.0/2.1 + Tracker + Shell DOCX/PNG（SHA-256 冻结）
  ├── 标注与审阅 (阶段 2–3，仅 Python): 稳定 row_id + CDISC ARS v1.0 + 本机浏览器审阅页 + 离线 HTML 存档
  ├── 隔离沙箱执行 (阶段 4，需 Docker): --network=none 沙箱（R 4.5.2 & OpenSAS 0.9.1，非 root，只读根文件系统）
  └── 验收与对账 (阶段 5):            静态护栏 + 版式/统计/qc_rules 核验 + R vs SAS 可视化对比 PDF
```

---

## 效果展示（公开数据集 `CDISCPILOT01`）

以下截图直接来自公开 **CDISC Pilot 01** 完整实跑产物（**R 21/21 `AUTO_VALIDATED`、SAS 21/21 `AUTO_VALIDATED`、双语 Compare `21 / 21 MATCHED`，0 差异**）。

| 1. 本机 CDISC ARS 批注式表壳审阅存档 | 2. 统一确定性横版 TFL PDF（表 14.1.2） |
| :---: | :---: |
| ![批注式表壳与 CDISC ARS 审阅存档](docs/assets/review-workbench.png) | ![横版渲染的 Table 14.1.2 人口学与基线特征 PDF](docs/assets/tfl-pdf-sample.png) |

| 3. 双语 Compare 汇总目录页（21/21 全匹配） | 4. 单表 R vs SAS 可视化对比页 |
| :---: | :---: |
| ![R vs SAS 双语对比汇总目录页](docs/assets/compare-summary-sample.png) | ![Table 14.1.2 R vs SAS 对比 0 差异](docs/assets/compare-table-sample.png) |

### 完整实跑案例归档（GitHub Releases）

可通过 GitHub Releases 下载完整端到端实跑产物归档：**[`cases-20261222.zip`](https://github.com/allensrj/tfl-agent-harness/releases/download/cases-20261222/cases-20261222.zip)**（`122.18 MiB`，854 个文件 · [Release 页面](https://github.com/allensrj/tfl-agent-harness/releases/tag/cases-20261222) · SHA-256：`857cb58794286bff3f14948166e7b7c39a1c332557889c819a9c4ed95eb6c40c`）。每个案例均保留 `data/`、`define/`、`shell/`、`tracker/`、`output/`（含 R/SAS 代码、PDF 审阅稿、XPT、离线批注表壳 HTML 存档与双语对比 PDF）：

| 案例目录 | 研究数据集 | R vs SAS 双语对比摘要 |
| :--- | :--- | :--- |
| `project-cdiscpilot01-20261222-oc-r1-deepseek-v4.1-flash-1214-high` | `CDISCPILOT01`（21 张表） | `21/21` 全匹配 |
| `project-cdiscpilot01-20261222-oc-r1-qwen4-35b-a3b-high` | `CDISCPILOT01`（21 张表） | `16/21` 匹配（`4` 差异、`1` 未完成） |
| `project-Rpilot07-kn189-20261222-oc-r1-deepseek-v4.1-flash-1214-high` | `KN189 Synthetic`（26 张表） | `26/26` 全匹配 |
| `project-Rpilot07-kn189-20261222-oc-r1-qwen4-35b-a3b-high` | `KN189 Synthetic`（26 张表） | `20/26` 匹配（`5` 差异、`1` 未完成） |

---

## 前置条件

开始前先确认本地只需准备下表中的宿主工具：

- **无需在本地安装 R 或购买商业 SAS**：R 4.5.2 与 [OpenSAS](https://github.com/kirha-ai/opensas) 0.9.1 运行在预构建 Docker 沙箱中，执行一键配环境脚本时会自动拉取。
- **阶段 1–3 仅需 Python（无需 Docker）**：只有阶段 4–5（执行 R/SAS 代码与双语对比）才需要启动 Docker。
- **想零安装直接试玩？** 可跳过本地配置，直接跳转 **[GitHub Codespaces](#方式-3云端零安装试玩github-codespaces)**。

| 工具 | 是否必需 | 下载 / 官方指引 | 说明 |
| :--- | :---: | :--- | :--- |
| **Git** | **必需** | [git-scm.com/downloads](https://git-scm.com/downloads)（Windows：[Git for Windows](https://git-scm.com/downloads/win)） | 用于克隆仓库 |
| **`uv` 或 Python 3.11+** | **必需，二选一** | **`uv`**（推荐）：[docs.astral.sh/uv](https://docs.astral.sh/uv/getting-started/installation/)<br>**Python 3.11+**：[python.org/downloads](https://www.python.org/downloads/) | 推荐装 `uv`：会自动下载 Python 3.11+ 并按 `uv.lock` 创建 `.venv`（无需另装 Python）。改用 Python 3.11+ 时，Windows 安装请勾选 **Add python.exe to PATH**，脚本会自动回退到 `venv + pip` |
| **Docker Desktop / Engine** | 阶段 4–5 必需 | [docs.docker.com/get-docker](https://docs.docker.com/get-docker/) | 用于在 `--network=none` 只读沙箱中运行 R / OpenSAS。**Windows 请使用 Docker Desktop（WSL 2 后端）**，拉取镜像前请先启动并等待状态变为 **Engine running**；其他兼容 Docker Engine API 的轻量运行时（如 OrbStack、Colima、Kiri）也可通过 `docker context` 或 `--docker-context` 使用 |
| **Coding Agent 宿主** | **必需** | 任选下方 [11+ 款支持宿主](#支持的-coding-agent-宿主) | 本仓库不内置 LLM API；需自备宿主并登录你的模型账号 |
| **Node.js 20+** | 可选 | [nodejs.org](https://nodejs.org/) | 仅 Pi 1.4+ 原生扩展与 JS 冒烟测试需要 |

> [!NOTE]
> **沙箱镜像无需手动下载**：R 沙箱（`tfl-r-sandbox`，拉取自 `ghcr.io/allensrj/tfl-r-sandbox:4.5.2`）和 OpenSAS 沙箱（`tfl-sas-sandbox:0.9.1`，拉取自 `ghcr.io/allensrj/tfl-sas-sandbox:0.9.1`）均为多架构预构建镜像（`amd64`/`arm64`），在下方「一键配环境」中加 `--pull-images` 即可自动拉取并打标签。

---

## 一键配环境

一键脚本会自动完成 3 件事：
1. 创建 `.venv` 并安装锁定版本的 Python 依赖（优先 `uv sync --frozen`，无 `uv` 时自动回退到 `venv + pip`）；
2. 传入 `--pull-images` 时，自动拉取并标记预构建 R 4.5.2 与 OpenSAS 0.9.1 Docker 沙箱镜像；
3. 自动运行 `scripts/sandboxes.py doctor`，分别报告 **阶段 1–3** 与 **阶段 4–5** 的就绪状态。

### 方式 1：macOS / Linux

*可选：如未安装 `uv`，先执行 `curl -LsSf https://astral.sh/uv/install.sh | sh` 安装（跳过也可以，脚本会自动回退到系统 `python3` + `pip`）。*

```bash
git clone https://github.com/allensrj/tfl-agent-harness.git
cd tfl-agent-harness

# 完整配置（推荐）：创建 .venv + 拉取预构建 R/OpenSAS 沙箱镜像 + doctor 诊断
./scripts/setup.sh --pull-images

# 国内网络：自动使用清华 PyPI 与 npmmirror Python 镜像
./scripts/setup.sh --mirror cn --pull-images

# 暂不装 Docker：仅配 Python 环境（可先跑通阶段 1–3）
./scripts/setup.sh
```

后续随时可单独拉取镜像或检查环境：

```bash
.venv/bin/python scripts/sandboxes.py pull
.venv/bin/python scripts/sandboxes.py doctor
```

### 方式 2：Windows（命令提示符 CMD）

1. **打开命令提示符（CMD）**：按 `Win + R`，输入 `cmd`，回车。
2. **准备 `uv` 或 Python 3.11+（二选一）**：
   - **推荐（`uv`）**：在 CMD 中执行 `winget install --id=astral-sh.uv -e`，安装完成后**关闭并重新打开 CMD**（无需另装 Python）。
   - **备选（Python 3.11+）**：确保 `py -3` 或 `python` 已在 `PATH` 中且版本 ≥ 3.11（`setup.bat` 会自动回退到 `venv + pip`）。
3. **如需执行阶段 4–5（R/SAS 运行与双语对比）**：先启动 **Docker Desktop**，等待左下角/状态栏显示 **Engine running**。若提示缺少 WSL 2，请在**管理员 CMD** 中运行 `wsl --install` 并重启电脑，再打开 Docker Desktop。

```bat
git clone https://github.com/allensrj/tfl-agent-harness.git
cd tfl-agent-harness

:: 完整配置（推荐）：创建 .venv + 拉取预构建 R/OpenSAS 沙箱镜像 + doctor 诊断
scripts\setup.bat --pull-images

:: 国内网络：自动使用清华 PyPI 与 npmmirror Python 镜像
scripts\setup.bat --mirror cn --pull-images

:: 暂不装 Docker：仅配 Python 环境（可先跑通阶段 1–3）
scripts\setup.bat
```

后续随时可在 CMD 中单独拉取镜像或检查环境：

```bat
.venv\Scripts\python.exe scripts\sandboxes.py pull
.venv\Scripts\python.exe scripts\sandboxes.py doctor
```

### 方式 3：云端零安装试玩（GitHub Codespaces）

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/allensrj/tfl-agent-harness?quickstart=1)

点击徽章即可在浏览器中直接启动环境（GitHub 个人账号每月免费 60 小时），通过 [`.devcontainer/`](.devcontainer/) 自动备齐 **Python 3.13、`uv`、Docker-in-Docker、Node.js 22 及双语沙箱镜像**。无需折腾本地 WSL 2 或 Docker，本机 CDISC ARS 审阅页也可通过自动端口转发直接打开。

<details>
<summary><b>进阶镜像选项（自定义镜像源 / 拉取失败兜底构建 / 离线 <code>.tar</code> 导入 / 本地 <code>docker build</code>）</b></summary>

**macOS / Linux**

```bash
# 指定 Docker context（如 orbstack / colima / kiri），不影响全局默认上下文
./scripts/setup.sh --docker-context <context> --pull-images
DOCKER_CONTEXT=<context> ./start.sh opencode examples/demo1 --prepare-only

# 指定自定义镜像仓库前缀（如阿里云 ACR / 企业私有 Harbor，也可设置环境变量 TFL_IMAGE_REGISTRY）
./scripts/setup.sh --pull-images --registry <mirror-prefix>

# 拉取失败时自动回退到本地 docker build
./scripts/setup.sh --pull-images --fallback-build

# 在网络良好的机器导出离线镜像包（便于网盘/内网分发）
.venv/bin/python scripts/sandboxes.py save tfl-sandboxes.tar

# 在离线/受限机器一键导入并自动打上 tfl-r-sandbox / tfl-sas-sandbox:0.9.1 标签
.venv/bin/python scripts/sandboxes.py load tfl-sandboxes.tar

# 兜底：从 Dockerfile 本地构建（仅定制 R/SAS 包时需要）
.venv/bin/python scripts/sandboxes.py build
# 等价原始命令：
# docker build -t tfl-r-sandbox sandbox/
# docker build -t tfl-sas-sandbox:0.9.1 sandbox/sas/
```

**Windows（CMD）**

```bat
:: 指定 Docker context（如 kiri），不影响全局默认上下文
scripts\setup.bat --docker-context <context> --pull-images

:: 指定自定义镜像仓库前缀（也可 set TFL_IMAGE_REGISTRY=<mirror-prefix>）
scripts\setup.bat --pull-images --registry <mirror-prefix>

:: 拉取失败时自动回退到本地 docker build
scripts\setup.bat --pull-images --fallback-build

:: 导出 / 导入离线镜像包
.venv\Scripts\python.exe scripts\sandboxes.py save tfl-sandboxes.tar
.venv\Scripts\python.exe scripts\sandboxes.py load tfl-sandboxes.tar

:: 兜底：从 Dockerfile 本地构建
.venv\Scripts\python.exe scripts\sandboxes.py build
```

</details>

<details>
<summary><b>不使用一键脚本，手动原生 <code>pip</code> 安装</b></summary>

**macOS / Linux**

```bash
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e ".[dev]"
```

**Windows（CMD）**

```bat
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

</details>

<details>
<summary><b>查看已安装依赖清单（<code>.venv</code> Python 包与沙箱依赖）</b></summary>

所有 Python 依赖均已在 [`pyproject.toml`](pyproject.toml) 声明并在 [`uv.lock`](uv.lock) 锁定（执行 `./scripts/setup.sh` 或 Windows CMD 下的 `scripts\setup.bat` 即可一次装齐，无需逐个安装）：

| 包名 | 版本约束 | 用途说明 |
| :--- | :--- | :--- |
| `python-docx` | `>=1.1,<2` | 解析 TFL Shell DOCX 表头、合并单元格、缩进与脚注 |
| `pypdf` | `>=6,<7` | PDF 校验、目录书签生成与审阅稿合并 |
| `pyreadstat` | `>=1.3,<2` | 读写 SAS XPORT（`.xpt`/`.xport`）与 `.sas7bdat` 结构及展示表 |
| `pandas` | `>=2.2` | 输入质量审计、双语对齐与统计校验数据处理 |
| `openpyxl` | `>=3.1,<4` | 解析 Excel（`.xlsx`/`.xlsm`）TFL Tracker |
| `pillow` | `>=10.1` | 渲染与核验 Shell PNG 快照 |
| `reportlab` | `>=4,<5` | 确定性横版 PDF 渲染、目录与可视化对比 PDF |
| `pydantic` | `>=2,<3` | `shell_annotation`、`report_spec`、`qc_rules` 严格契约校验 |
| `pyyaml` | `>=6,<7` | 读取编程模板目录与适配器 YAML 配置 |
| `pytest` *(开发)* | `>=8,<10` | Python 单元、MCP、适配器与 Docker 集成测试 |

**沙箱容器预装依赖**：

- **R 沙箱（`sandbox/Dockerfile`，`rocker/r-ver:4.5.2`，P3M 快照 `2026-01-26`）**：`reporter`、`haven`、`dplyr`、`tidyr`、`tibble`、`stringr`、`purrr`、`forcats`、`lubridate`、`survival`、`emmeans`、`broom`、`ggplot2`，运行期自动预加载 `R/tfl_io.R`。
- **OpenSAS 沙箱（`sandbox/sas/Dockerfile`，`v0.9.1`）**：构建时自动下载并 SHA-256 校验官方二进制（`amd64`/`arm64`），运行期自动预加载 `SAS/tfl_macros.sas`（`%tfl_fmt_*`、`%tfl_stats`、`%tfl_freq`、`%tfl_final`、`%tfl_export`）。

</details>

---

## 5 分钟快速上手（`examples/demo1/`）

可将下方命令中的 `opencode` 替换为 `codex`、`pi`、`cursor`、`gemini-cli` 等任意支持的宿主。

**macOS / Linux**

```bash
# 为你的 Coding Agent 准备自带的公开样例研究
./start.sh opencode examples/demo1 --prepare-only

# 运行测试确认环境正常
.venv/bin/python -m pytest -q
```

**Windows（CMD）**

```bat
:: 为你的 Coding Agent 准备自带的公开样例研究
start.bat opencode examples\demo1 --prepare-only

:: 运行测试确认环境正常
.venv\Scripts\python.exe -m pytest -q
```

随后在你的 Coding Agent 中打开 `examples/demo1`，直接发送：

> 「请阅读 `tfl-workflow` skill（或 `AGENT_README.md`），先查看当前研究状态。」

> [!TIP]
> **阶段 1–3 仅需 Python（无需 Docker）**：你可以立刻跑通 `examples/demo1` 的预处理、起草 `shell_annotation` 和本机浏览器 CDISC ARS 审阅页；仅阶段 4–5 执行 R/SAS 代码时需要启动 Docker。

完整闭环分为 5 个确定性阶段：
1. **初始化与预处理**（`tfl_project`、`tfl_preprocess`）：SHA-256 冻结 `data/`、`tracker/`、`define/`、`shell/`，生成 `input_quality.html`。
2. **起草 `shell_annotation`**（`tfl_task`）：基于稳定 `row_id` 分批填写行定义、治疗变量候选与可选 `qc_rules`。
3. **本机人工审批闸门**（`tfl_confirm_shell_annotation`）：启动本机 CDISC ARS 批注式审阅页（`127.0.0.1`），支持一键批准或逐表退回修改。
4. **Docker 沙箱编程与修复**（`tfl_submit_r`、`tfl_submit_sas`、`tfl_submit_batch`）：无网只读容器执行 + 静态护栏 + 版式/舍入/统计核验 + `detail="repair"` 精简反馈。
5. **自动收尾与双语对账**（`tfl_finalize`）：合并带目录书签的 PDF 审阅稿、比对 R/SAS 展示 XPT，输出 `output/pdf_compare/tfl_compare_bundle.pdf` 与 `output/pdf_output/tfl_finalization.json`。

---

## 支持的 Coding Agent 宿主

所有宿主共用完全一致的启动参数与确定性核心——macOS/Linux 使用 `./start.sh <agent> <研究目录> [选项]`，Windows（CMD）使用 `start.bat <agent> <研究目录> [选项]`：

| Coding Agent | 统一启动命令 | MCP 配置与硬护栏亮点 |
| :--- | :--- | :--- |
| **Pi 1.4+** | `./start.sh pi <研究目录> [-- --resume]` | 原生扩展 RPC、`tool_call` 拦截、子 Agent 并行草稿 |
| **Codex Desktop / CLI** | `./start.sh codex <研究目录> [--prepare-only]` | `.codex/config.toml` + Seatbelt 文件隔离（仅 `work/{R,SAS}` 可写） |
| **OpenCode** | `./start.sh opencode <研究目录> [--prepare-only]` | `opencode.json`（`timeout: 660000`）+ 细粒度读写权限（放行 `tool-output/**`） |
| **DeepSeek Harness (`dsh`)** | `./start.sh dsh <研究目录> [--dsh-profile web]` | Cordis `--patch` YAML + 锁定 `--study` MCP + 本地受管 Skill |
| **Kimi Code** | `./start.sh kimi <研究目录> [--prepare-only]` | `.kimi/mcp.json` + 受管 `PreToolUse` Hook |
| **Antigravity (`agy`)** | `./start.sh antigravity <研究目录> [--prepare-only]` | 原生插件 `.agents/plugins/tfl-agent-harness/` + `hooks.json` `PreToolUse` 硬护栏 |
| **WorkBuddy** | `./start.sh workbuddy <研究目录> [--prepare-only]` | `${CODEBUDDY_PROJECT_DIR}` 全局模板 + `PreToolUse` 硬护栏 |
| **CodeBuddy** | `./start.sh codebuddy <研究目录> [--prepare-only]` | `.codebuddy/mcp.json` + `PreToolUse` 硬护栏 + `CODEBUDDY.md` |
| **Cursor** | `./start.sh cursor <研究目录> [--prepare-only]` | `.cursor/mcp.json` + `failClosed: true` `hooks.json` + `.cursor/rules/tfl-study.mdc` |
| **VS Code Copilot** | `./start.sh vscode-copilot <研究目录> [--prepare-only]` | `.vscode/mcp.json` + `.github/hooks/tfl-study-guard.json` |
| **Gemini CLI** | `./start.sh gemini-cli <研究目录> [--prepare-only]` | `.gemini/settings.json` + `BeforeTool` 硬护栏 + `GEMINI.md` |
| **Generic MCP** | `./start.sh generic <研究目录> [--prepare-only]` | `.mcp.json`（锁定 `--study` stdio）+ `.agents/skills/` + `AGENTS.md` |

> **Windows 说明**：在 Windows 命令提示符（CMD）中，将上表中的 `./start.sh` 替换为 `start.bat` 即可。`--isolate-host` 依赖 macOS `sandbox-exec` 或 Linux `bubblewrap`，Windows 上不可用；在 Windows 上仍由 MCP `--study` 锁定、宿主 `PreToolUse` 硬护栏与 `--network=none` Docker 沙箱提供隔离保障。

详细说明：[Pi](adapters/pi/README.md) · [Codex](adapters/codex/README.md) · [DSH](adapters/dsh/README.md) · [WorkBuddy & CodeBuddy](adapters/workbuddy/README.md) · [通用 MCP](adapters/universal-mcp/README.md)

---

## 统一 MCP 工具集

进程内零依赖 MCP 服务（`harness/mcp_server.py` / `tfl-mcp`）提供全部 15 个工具，并声明标准 MCP `ToolAnnotations`（`destructiveHint: false`、`openWorldHint: false`）：

| 工具 | 核心职责 |
| :--- | :--- |
| `tfl_project` | 研究路径、配额与环境检查（`status` / `init` / `configure` / `doctor`） |
| `tfl_status` | 研究级进度、逐语言覆盖率、Attempt 历史与分节诊断 |
| `tfl_preprocess` | SHA-256 冻结四类输入、执行 `input_quality`、生成 Shell JSON/PNG |
| `tfl_task` | `list` / `get`（`annotation`\|`repair`\|`summary`\|`full` + Shell PNG）/ `update_rows` / `save_shell_annotation` |
| `tfl_confirm_shell_annotation` | 启动本机 CDISC ARS 批注式审阅页，或查询离线批准归档 HTML |
| `tfl_ars` | 导出研究级或单表标准 CDISC ARS v1.0 JSON |
| `tfl_reference` | 获取 R / OpenSAS 0.9.1 编程规范与按表匹配模板 |
| `tfl_submit_r` | R 静态检查 + Docker 执行 + PDF/XPT 验收（支持可选 `report_spec`） |
| `tfl_submit_sas` | OpenSAS 静态检查 + Docker 执行 + 分节合并 PDF/XPT 验收 |
| `tfl_submit_batch` | 同语言批量串行提交（1–100 张表） |
| `tfl_revalidate` | 用最近通过的程序在当前验收规则下免费复验 |
| `tfl_compare` | 只读核对分节顺序、表头、标题及 R/SAS 展示 XPT 差异 |
| `tfl_compare_pdf` | 生成标黄差异对比 PDF、目录汇总稿与对比清单 |
| `tfl_merge_pdf` | 按 Tracker 顺序合并审阅稿（含可点击目录 TOC 与 PDF 书签） |
| `tfl_finalize` | 合并审阅稿、核对哈希、双语对账并生成 `tfl_finalization.json` |

---

## 仓库目录结构

| 路径 | 用途 |
| :--- | :--- |
| `harness/` | 统一核心领域引擎（材料解析、行草稿、治疗变量发现、ARS 投影、审阅页、沙箱执行、护栏、MCP 服务、CLI） |
| `skills/tfl-workflow/` | 宿主无关通用临床工作流 SOP（`SKILL.md`、`check_permissions.py`） |
| `adapters/` & `.pi/` | 11+ 款 Coding Agent 宿主的薄适配器 |
| `R/` & `SAS/` | 自动预加载的沙箱辅助库（`R/tfl_io.R`、`SAS/tfl_macros.sas`、`SAS/bootstrap.sas`） |
| `sandbox/` | 可复现 R（`tfl-r-sandbox`）与 OpenSAS（`tfl-sas-sandbox:0.9.1`）Dockerfile |
| `references/` | R 与 OpenSAS 0.9.1 编程规范与表型模板 |
| `.devcontainer/` | GitHub Codespaces / DevContainer 配置（零安装云端试玩） |
| `start.sh` & `start.bat` | 跨平台统一研究启动器（macOS / Linux / Windows CMD） |
| `scripts/` | `setup.sh`、`setup.bat`、`sandboxes.py`、`create_demo.py`、`manage_snapshots.py`、`extend_attempts.py`、`smoke_*.py` |
| `examples/demo1/` | 公开 CDISC Pilot 01 样例研究 |
| `docs/` | 详细验收契约（`VALIDATION_CONTRACT.md`）、迁移说明（`MIGRATION.md`）与展示截图（`assets/`） |
| `tests/` | Python 单元/MCP/适配器/Docker 测试（`620 passed`）与 Node.js Pi 冒烟测试 |

---

## 测试与验证

```bash
# 完整 Python 测试集
.venv/bin/python -m pytest -q

# Node.js Pi 扩展冒烟测试
node tests/pi-submit-batch-smoke.mjs

# 真实 Docker R + OpenSAS 集成测试（需先构建镜像）
TFL_TEST_DOCKER=1 .venv/bin/python -m pytest -q tests/test_qc_docker.py

# 可选 Docker 端到端冒烟脚本
.venv/bin/python scripts/smoke_test.py /tmp/tfl-r-smoke
.venv/bin/python scripts/smoke_sas.py /tmp/tfl-sas-smoke
```

<details>
<summary><b>Windows（CMD）</b></summary>

```bat
:: 完整 Python 测试集
.venv\Scripts\python.exe -m pytest -q

:: Node.js Pi 扩展冒烟测试
node tests\pi-submit-batch-smoke.mjs

:: 真实 Docker R + OpenSAS 集成测试（需先拉取或构建镜像）
set TFL_TEST_DOCKER=1
.venv\Scripts\python.exe -m pytest -q tests\test_qc_docker.py
set TFL_TEST_DOCKER=

:: 可选 Docker 端到端冒烟脚本
.venv\Scripts\python.exe scripts\smoke_test.py %TEMP%\tfl-r-smoke
.venv\Scripts\python.exe scripts\smoke_sas.py %TEMP%\tfl-sas-smoke
```

</details>

完整验收规则、`analysis.qc_rules` 独立复算、字符筛选、舍入标准、快照清理与对比细则见 [docs/VALIDATION_CONTRACT.md](docs/VALIDATION_CONTRACT.md)；最新实测记录见 [VALIDATION.md](VALIDATION.md)。

---

## 文档导航

- **给人类用户**：[English README](README.md) · [简体中文 README](README.zh-CN.md) · [VALIDATION.md](VALIDATION.md) · [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [SECURITY.md](SECURITY.md)
- **给 Coding Agent**：[AGENT_README.md](AGENT_README.md) · [llms.txt](llms.txt) · [AGENTS.md](AGENTS.md) · [`skills/tfl-workflow/SKILL.md`](skills/tfl-workflow/SKILL.md)

---

## 贡献者名单

感谢所有通过提交 Issue、排障诊断与代码改进共同打磨 `tfl-agent-harness` 的同行与贡献者（完整列表见 [CONTRIBUTORS.md](CONTRIBUTORS.md)）：

- **[@bbg512](https://github.com/bbg512)** — 反馈并提供了高质量的 R/SAS 对照排障清单，帮助精准定位并修复了 Windows 宿主机下 OpenSAS 产出 XPT 在校验阶段触发 `[Errno 22] Invalid argument` 的跨平台缺陷（[#1](https://github.com/allensrj/tfl-agent-harness/issues/1)）。

---

## 开源协议与第三方致谢

本项目采用 **Apache License, Version 2.0** 开源，详见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)（含 CDISC Pilot 01 公开数据、`define2-1-0.xsl`、`rocker/r-ver` 及 OpenSAS `v0.9.1` 第三方声明）。

---

## 关注公众号

欢迎关注我的公众号「**药企SP程序员Allen**」：

<img src="docs/assets/wechat-official-account.png" alt="微信公众号：药企SP程序员Allen" width="480">
