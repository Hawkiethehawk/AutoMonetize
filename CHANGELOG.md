# 变更记录

## 2026-12-31 初始公开版发布（AuMo v2 洁净架构重构）

- 目标仓库：`Hawkiethehawk/AutoMonetize`（`main` 分支，**PUBLIC** 公开仓库），维护标签：`patch-20261231-092227`。
- 本次按非版本对象进行首次公开推送，不调整包版本号（`pyproject.toml`、`src/aumo/__init__.py` 与 `webui/package.json` 保持原值）。
- **核心架构与能力**：
  - **纯 Python 3.12+ 单栈**：整合 FastAPI、Typer、Pydantic v2、httpx、cryptography、keyring 与 Playwright for Python；React/Vite 控制台预构建于 `src/aumo/api/static/`，终端运行零 Node.js 依赖。
  - **七层单向依赖架构**：`core -> storage -> auth/intake -> platforms/tools_engine -> templates/engine/monety -> cli/api`，由 AST 静态测试守护，同层平台适配器禁止互相导入。
  - **数据与跨平台加密**：12 张规范化 SQLite 表（`data/aumo.db`）+ 独立 sidecar 跨进程租约与限流表（`data/runtime_leases.db`）；统一 AES-256-GCM 信封加密（支持 OS Keyring、`AUMO_MASTER_KEY` 与口令导出/导入便携包）及离线只读旧库迁移器。
  - **平台适配与参考库**：内置 3 个聚合平台（TopOn、AdMob、AppLovin MAX）与 9 个活跃广告网络适配器及 15 份标准化接口文档（`references/platforms/`）。
  - **Tools Engine 与 5 层原子模板**：可插拔 V3/V4/V5 编译器（内置 18 条防坑守卫）与 5 层原子模板组合/Diff 引擎，支持 `Base 9 + extension` 动态叠加与跨网络 `mix_format`。
  - **并行执行与多 Agent 提效**：`L1 -> L2 -> (Tools || L3)` 真并行状态机、双聚合自动等待、`OrchestratorWiring` 真实接线、只读 `--from-feishu` 多包一步建计划、有界心跳切片（`--wait` / 退出码 `12` / `aumo run wait`）、写后超时零重放与 `reconcile` 只读对账。
  - **变现监控与极简 `3+2` WebUI**：只读兼容 `analytics.db` 变更归因账本与 ADX `66` / `public_redacted` 口径；保留账号管理、5 层模板中心、变现监控、只读应用台账与审计日志 5 个视图，移除新建向导/任务看板/SSE/Tools 写入表单。
  - **跨端薄路由 Skill**：提供 `skills/aumo-ops`（`worktree: false`、≤180 行 / ≤6 KB）与 `skills/aumo-monitor` 及 `aumo sys skill-install` 跨端 Junction 安装器。
- **公开安全与零硬编码**：源码、文档、示例配置、Skill 与前端零硬编码内部业务数据；组织私有敏感词黑名单通过 `.gitignore` 忽略的 `config/forbidden_patterns.txt` 本地加载；`.env`、`config/`、`data/`、`.venv/` 与 `webui/node_modules/` 均未纳入仓库。
- **本次真实验证结果**：
  - 全量测试（`pytest tests/ -q`）：**54 passed, 1 warning**（含 4 场景有状态 E2E 仿真、跨进程租约/限流、`--from-feishu`、有界心跳、AST 单向依赖与零硬编码守卫；1 条为 Starlette 对 `httpx2` 的上游弃用提示）。
  - 复测 `pytest tests/test_intake.py -q`（脱敏示例词后）：**3 passed**。
  - 前端构建（`webui` `npm run build`）：`tsc --noEmit && vite build` 通过。
  - 静态检查：`ruff check src tests` **All checks passed!**；`mypy src`（`strict = true`）**Success: no issues found in 74 source files**。
  - 公开安全扫描（覆盖全部 136 份可发布文件）：**hits = 0**（无盘符路径、无密钥/Token、无真实邮箱、无内部域名/别名/代称、无真实 Publisher ID）。
