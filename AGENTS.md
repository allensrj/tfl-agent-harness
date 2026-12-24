# TFL Agent Harness（统一多 Agent 临床试验 TFL 底座）

> Agent 操作手册见 [AGENT_README.md](AGENT_README.md)；精简文档索引见 [llms.txt](llms.txt)。

这是宿主解耦的临床试验 TFL 生成与验收工作流。任何接入本底座的 Coding Agent（Pi、Codex Desktop/CLI、DeepSeek Harness、WorkBuddy、Claude Code、Antigravity 等）都承担推理、材料澄清、标注提案、R/SAS 编程、自审和修复；Python 核心（`harness/`）负责确定性材料解析、CDISC ARS v1.0 元数据投影与审阅页、持久任务状态、Docker 沙箱执行和 PDF/XPT 自动验收。

开始前读 `skills/tfl-workflow/SKILL.md`（Pi 读 `.pi/skills/tfl-workflow/SKILL.md`）并调用 `tfl_project(action="status")` 与 `tfl_status()`。默认材料目录为 `data/`、`tracker/`、`define/` 和 `shell/`；R 草稿放 `work/R/`，SAS 草稿放 `work/SAS/`。

## 关键规则
- **严格单研究隔离**：本会话内一切操作仅限当前启动的研究目录，严禁访问父目录或兄弟研究目录，严禁跨研究复制或复用标注与代码。
- **未指定范围必停顿**：仅触发工作流且未指定目标阶段或表范围时，汇报状态后立即停下询问用户下一步。
- **四类输入严格只读 & 禁绕过 MCP**：Data、Tracker、Shell、Define 仅由研究方维护；严禁通过终端直读 `data/` 原始数据、直调 `harness.cli` 或修改宿主全局配置。
- **场景化上下文与逐行草稿**：标注时用 `tfl_task(action="get", detail="annotation", variables=[...])`，长表用 `update_rows` 凭 `row_draft_token` 分批填写，修复时用 `detail="repair", language="r"|"sas"`。
- **人工审批门禁**：标注通过 `tfl_confirm_shell_annotation` 打开本机 CDISC ARS 审阅页由研究方确认或退回；批准后携带 `shell_annotation_hash` 提交程序。
- **单表单对产物**：每个 Tracker 行每种语言发布一份 PDF 和一份 XPT（表内分节用 `additional_reports`），所有 PDF 统一横版。

### R 与 SAS 程序及展示标准

R/SAS 程序首部使用任务契约 `program_header` 的英文 ASCII 注释，填入实际文件名、生成模型及 `(https://github.com/allensrj/tfl-agent-harness)`、创建日期、表目的和人群。Implementation Notes 记录输入、筛选及连接键，治疗组、Overall 与分母来源，行变量及统计定义，以及舍入与 PDF/XPT 导出。宿主未提供模型名时填写当前模型名。

遵守两种语言契约中的 `rounding_rule`。原始精度 d 跨组及访视统一且最高为 3；Min/Max 用 d 位，Mean/SD/Median/四分位数用 d+1 位，CI 跟随估计值。百分比一般为一位，零例省略百分比、零分母用 (NE)、两端按准确人数显示 (<0.1)、(100) 或 (>99.9)。p 值用四位或 <0.0001，OR/HR 用两位。半数远离零，保留尾零并消除负零；Shell 仅规定单元格结构。
