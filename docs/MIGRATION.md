# 本次迁移边界

本实现按用户明确的 Mode A 边界重新组织：

| 原模块 | 本次处理 |
|---|---|
| `workflow/` LangGraph + `generate_r/review_r/fix_r` | 不引入；全部编程、自审与修复由 Pi 承担 |
| 模型 provider/client/completion | 不引入；沿用 Pi 的模型与认证 |
| FastAPI、React、匿名浏览器 Session、过期清理 | 不引入；使用宿主 Session 和本地项目配置 |
| `functions/shell_common.py` | 适配为 `harness/reused/shell_parser.py`，由材料服务显式传入路径 |
| `functions/define_parser.py`、`content_hash.py` | 保留业务解析能力，置于 reused 包 |
| `functions/r_syntax_checker.py` | 保留静态规则，适配输出路径提示 |
| `functions/output_verify.py` | 仅提取纯 PDF 检查器；旧全局路径、刷新/锁入口不引入 |
| `functions/r_runner.py` | 重新封装：逐 Attempt 目录、唯一提交、实际镜像 ID、无宿主回退 |
| `prompts/reference` | 作为旧参考存档；新增符合当前 I/O 契约的简化人口学参考 |
| Sandbox Dockerfile/renv.lock | 从原项目复制，可使用现有 tfl-r-sandbox 镜像 |
| 批量与恢复 | Tracker 顺序 + SQLite 任务事实 + 项目 OS 锁；无后台队列或第二 Agent Loop |

`reused/` 中解析器仍保留原有表型局限。未把原项目的 LLM Annotation 生成复制为新的后端 Agent；Pi 使用统一任务包与 shell_annotation 模板完成这一步。

核心只提供确定性、可审查的操作。`.pi/extensions/tfl.ts` 是第一份宿主适配器；后续其他宿主可复用 CLI JSON 协议，也可另加 MCP 薄适配层。业务状态不能由 Agent 自报“完成”推进。

与上次评估相比，本次不再建设工作台主动启动 Agent 的 Driver；也不保留浏览器 Session。但保留本地任务/工件持久化，使更换宿主对话后仍能核查已有结果。


## 2026-10-29 工作台升级

Pi Harness 0.2 使用该目录的工作树作为来源。OpenSAS 镜像定义和模板取自升级版。程序与报告契约、XPT 及统计校验、PDF 渲染和 Tracker 读取移植到 `harness/reused/`，由宿主无关的 Python 接口调用。

核心继续使用 SQLite、项目锁与单轮 Docker 提交。R/SAS 各自记录最新尝试与最近通过的产物，支持使用冻结标注与程序实跑复验。保留既有研究的材料快照和已批准标注。新材料快照使用扩展后的解析器。

对话、模型与修复循环由 Pi 承担。此次使用本地 Docker 执行 R 和 OpenSAS，后续宿主可复用同一套 JSON 操作。

## 验收器 2.9 升级

- 旧研究先执行 `tfl_preprocess`，核对缺失来源、Define 提示和受影响任务。解析器 `pi-tfl-v4` 会重新解析同一批材料，沿用已有的表指纹保留机制。仅布局变化升级 `SHELL_LAYOUT_VERSION`，来源、行或脚注意义变化升级 `_PARSER_VERSION`。分类目录版本 4 收紧了 AVALC 和 BASEC 的取值公开范围。
- 按 `tfl_status` 列出的语言和任务执行 `tfl_revalidate`，然后重新生成合并稿与对比稿。复验失败会撤下包含相应版本的同语言合并稿。独立 QC 与编辑后的标注冲突时，退回修订后重新审批。
- 旧 SAS 程序若显式传了 `%tfl_freq` 的 `pctdp` 或 `zero`，请删去这两个无效参数。R 和 SAS 人数格式化会拒绝人数超过已知分母的输入。请查明计数或分母来源，禁止通过裁剪人数消除报错。
- Listing 普通校验异常仅在本次尝试目录的 `listing-validation.log` 留下详情。按研究材料保护本地日志，禁止向宿主模型传送原文。

### 后续维护顺序

1. 优先设计稳定任务 ID 迁移。保留旧 ID 到历史审批、尝试与产物的映射，先演练 Tracker 插入、重排和删除后重加。当前任务 ID 仍包含序号。
2. 评估历史副本占用并设计只读空间预览。保留审批、当前引用和恢复所需的文件。
3. 持续校对通用和 Pi 工作流的共用约束，保留各自的宿主操作说明。更新验证记录时分开列出 Python、Docker 和 Pi 的实际执行范围。
