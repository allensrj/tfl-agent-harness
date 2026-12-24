# Pi 1.4+ Adapter

Pi 适配器保留在仓库根目录（`.pi/extensions/tfl.ts`、`.pi/support/*.ts`、`.pi/skills/tfl-workflow/`、`start-pi.sh`、`package.json`），确保 `pi` 包自动发现和 `./start-pi.sh` 开箱即用。

## 快速使用

```bash
./scripts/setup.sh --pull-images
# Windows CMD: scripts\setup.bat --pull-images
./start.sh pi /path/to/your-study
# Windows CMD: start.bat pi C:\path\to\your-study
```

## 增强特性（基于统一 Core）

- 原生支持 Pi 的 `tool_call` 拦截器（阻止直接读写 `data/`、`.tfl/`、`output/` 及调用本地 `Rscript`/`docker`）；
- 支持 `tfl_draft_mode` + `tfl_draft_batch` 子 Agent 并行起草 + `tfl_submit_batch`（上限 100 张表）；
- 已接入统一 Core 的新能力：`tfl_task(action="get", detail="annotation"|"repair", variables=[...], language=...)`、`tfl_task(action="update_rows")`、`tfl_task(action="ars")`、`tfl_confirm_shell_annotation(mode="review"|"approved")`。
