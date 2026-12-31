# 变更记录

## 2026-12-31 维护更新（MAX 6 步流程固化、原生浏览器 Handler 与 AdMob 能力对齐）

- 目标仓库：`Hawkiethehawk/AutoMonetize`（`main` 分支，**PUBLIC**），维护标签：`patch-20261231-122059`。
- 本次为非版本对象维护推送，不调整任何版本号；按用户要求通过 `[skip ci]` 跳过 GitHub Actions CI。
- **实际变更**：
  - **MAX 6 步默认流水线与即时可复制输出**：将 MAX 聚合编排固化为 `1. MAX App -> 2. MAX Units -> 3. Tools V5 -> 4. Network Apps -> 5. Network Placements -> 6. Bind to MAX`；新增 `format_max_units_copyable_block` 与 `admob_app_id` 即时回执输出、`--confirm-update-remote-ids` 显式原地覆写保护及 L5 可配开关 `organic_only_31000003`（`src/aumo/engine/runner.py`、`src/aumo/engine/wiring.py`、`src/aumo/cli/run_cmd.py`、`src/aumo/platforms/aggregators/max.py`、`src/aumo/templates/models.py`）。
  - **原生 Python Playwright 浏览器处理器与会话迁移**：新增 `src/aumo/platforms/browser_handlers/{__init__.py,pangle.py,bigo.py}` 并接入 `src/aumo/platforms/browser_runtime.py`，补齐 `src/aumo/storage/migrate_legacy.py` 的加密 `browser_session` 迁移支持（`src/aumo/core/errors.py` 新增 `BROWSER_MANUAL_REQUIRED`）。
  - **AdMob Mediation 能力对齐与 TSV 导入 CLI**：补齐 `src/aumo/platforms/aggregators/admob.py` 与 `src/aumo/platforms/admob_common.py` 的 5 项协议修复、分页/查重/适配器/中介组与安全重试边界，支持 `ADMOB_BIDDING` 全格式 MAX 绑定，并新增 `aumo admob import-units`（`src/aumo/cli/admob_cmd.py`、`src/aumo/cli/main.py`）。
  - **线上实测协议对齐**：更新 Tools Engine V5 线格式与 AES-256-GCM 会话读写（`src/aumo/tools_engine/client.py`、`src/aumo/tools_engine/compilers/v5.py`、`src/aumo/tools_engine/session.py`），修复 MAX `ad_network_settings` 数组格式与按名称匹配 L2 回执，对齐 Liftoff 鉴权域名与双行 `app-ads.txt` 提取、Unity 422 回读复用、DT Exchange `appId` 字符串格式、Mintegral `unit_ids` 提取及 BIGO `result` 响应体与审核阻断映射。
  - **常规游戏模板、文档、CI 与忽略规则**：新增脱敏公开示例模板 `config.example/templates/max-v5-regular-game.example.yaml` 与 `.github/workflows/ci.yml`，更新 `skills/aumo-ops/SKILL.md` 与 `AGENTS.md`，并在 `.gitignore` 新增 `output/` 与 `scripts/`（保留本机运维脚本不入公开仓）。
  - **测试覆盖**：新增 `tests/platforms/test_admob_mediation.py`、`tests/test_regular_game_consolidation.py`，同步更新 `tests/platforms/test_aggregators.py`、`tests/platforms/test_networks.py`、`tests/test_api_and_webui.py`、`tests/test_e2e_realistic_flows.py`、`tests/test_kettu_efficiency.py`、`tests/test_templates_and_engine.py`、`tests/test_tools_engine.py`。
- **本次真实验证结果**：
  - `ruff check src tests`：**All checks passed!**
  - `mypy src`（`strict = true`）：**Success: no issues found in 79 source files**
  - `pytest tests/ -q`：**73 passed**（含 `test_admob_mediation.py`、`test_regular_game_consolidation.py`、`test_zero_hardcode.py`）
  - 推送前 `pytest tests/test_zero_hardcode.py -q`：**1 passed in 0.29s**
  - 待暂存 38 文件公开安全扫描（排除本地忽略目录）：**0 真实泄露**（仅命中测试占位符 `pub-1234567890123456`）
  - GitHub Actions CI：按用户要求通过 `[skip ci]` 跳过

## 2026-12-31 维护更新（公开版 `AGENTS.md` 迁移）

- 目标仓库：`Hawkiethehawk/AutoMonetize`（`main` 分支，**PUBLIC**），维护标签：`patch-20261231-093258`。
- 本次为非版本对象文档与静态守卫维护推送，不调整任何版本号。
- **实际变更**：
  - 新增洁净室公开版 [`AGENTS.md`](AGENTS.md)（71 行），固化 AuMo v2 七层单向架构、运营/开发严格隔离（`worktree: false`）、核心平台防坑守卫、默认只读与 AES-256-GCM 安全边界、任务路由表、CLI 退出码约定（`0/10/12/20/30`）及开发验证/提交流程；不含任何内部公司名、域名、别名、盘符路径或私有链接。
  - 更新 [`tests/test_zero_hardcode.py`](tests/test_zero_hardcode.py)：将 `REPO_ROOT / "AGENTS.md"` 纳入 `SCAN_DIRS` 静态零硬编码扫描范围。
- **本次真实验证结果**：
  - `ruff check src tests`：**All checks passed!**
  - `mypy src`（`strict = true`）：**Success: no issues found in 74 source files**
  - 公开安全扫描（覆盖全部 138 份可发布文件，含本地 `config/forbidden_patterns.txt`）：**hits = 0**
  - `pytest tests/ -q`（首轮全量）：**53 passed, 1 failed, 1 warning**（`test_zero_hardcode.py` 通过；`tests/test_kettu_efficiency.py::test_cross_process_leases_and_rate_limiter_keep_12_tables` 出现 Windows 调度抖动 `0.0315s < 0.06s`）；随后单独复跑 `pytest tests/test_kettu_efficiency.py -v`：**3 passed in 2.04s**。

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
