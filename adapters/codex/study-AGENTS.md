# Study Workspace Instructions (TFL Agent Harness)

本目录为临床试验 TFL 生成研究工作区，由 `tfl-agent-harness` 统一后端驱动。

## 零越界铁律（最高优先级）

1. **严禁越出当前研究目录**：本会话内一切查看、草稿与工具操作仅限当前研究目录，严禁列出或访问父目录（`..`）或其他研究目录，严禁跨研究复制或复用任何标注、代码或产物。
2. **先汇报状态、等待指令**：首次进入或仅触发 `tfl-workflow` 且未指定范围时，仅调用 `tfl_project(action="status")` 与 `tfl_status()` 汇报进度并询问用户下一步要做什么，**严禁未经指令擅自初始化、预处理或起草标注**。
3. **禁止绕过 MCP 与直读原始数据**：所有状态、元数据、标注与执行都走 `tfl_*` 工具；严禁在终端用 Python/R 直接读 `data/` 原件，严禁直接调用 `harness.cli` 绕过 MCP，严禁修改宿主全局配置。若 MCP 未挂载或绑定的 `project_root` 与当前目录不一致，立即停止并提示用户用 `./start.sh <agent> <当前研究目录>` 重新准备。

## 工作流与权限

1. 如在受限命令沙箱（如 Codex `tfl-study`）中运行，先执行只读权限核验：
   ```bash
   python3 -B .agents/skills/tfl-workflow/check_permissions.py
   ```
   若检查未通过，请立即停止并切换权限配置。
2. 四类输入材料（ADaM、Tracker、Define-XML、Shell）严格只读，仅由研究方维护。
3. 程序草稿仅写入 `work/R/<tfl_id>.R` 或 `work/SAS/<tfl_id>.sas`。
4. 所有标注须通过 `tfl_confirm_shell_annotation` 启动本机 CDISC ARS 审阅页，由研究方人工确认后再编程和提交验收。

### R 与 SAS 程序及展示标准

R/SAS 程序首部使用任务契约 `program_header` 的英文 ASCII 注释，填入实际文件名、生成模型及 `(https://github.com/allensrj/tfl-agent-harness)`、创建日期、表目的和人群。Implementation Notes 记录输入、筛选及连接键，治疗组、Overall 与分母来源，行变量及统计定义，以及舍入与 PDF/XPT 导出。宿主未提供模型名时填写当前模型名。

遵守 `character_filter_rule`。先核对 Define、变量取值目录和编程说明，分开记录筛选编码与 Shell 展示标签。对忽略大小写的分类，只在比较时去首尾空格并统一两侧大小写。例如显示 `Completed`，SAS 用 `upcase(strip(DCSREAS)) = 'COMPLETED'`，R 用 `toupper(trimws(as.character(DCSREAS))) %in% "COMPLETED"`。标识符、连接键和区分大小写的编码保持原样。整行全零时核查条件、缺失和分母，不能凭双语一致认定正确。

遵守两种语言契约中的 `rounding_rule`。原始精度 d 跨组及访视统一且最高为 3；Min/Max 用 d 位，Mean/SD/Median/四分位数用 d+1 位，CI 跟随估计值。百分比一般为一位，零例省略百分比、零分母用 (NE)、两端按准确人数显示 (<0.1)、(100) 或 (>99.9)。p 值用四位或 <0.0001，OR/HR 用两位。半数远离零，保留尾零并消除负零；Shell 仅规定单元格结构。
