# 变更记录

## 2027-01-02 维护更新（团队共享配置包、Tools Engine 扫码登录与一键升级）

- 目标仓库：`Hawkiethehawk/AutoMonetize`（`main` 分支，**PUBLIC**），维护标签：`patch-20270102-124837`。
- 本次为非版本对象维护推送，不调整包版本号（`pyproject.toml`、`src/aumo/__init__.py`、`webui/package.json` 保持不变）。
- **实际变更**：
  - **团队共享配置包导出与安全增量同步**（`src/aumo/storage/team_pack.py`、`src/aumo/cli/sys_cmd.py`）：新增 `export_team_pack` 与 `aumo sys export-team-pack`，在内存中解密并以全新共享 `AUMO_MASTER_KEY` 重加密账号密文，导出单文件 `DELETE` 模式 12 表 SQLite、`config/` 与导入说明 `README-IMPORT.txt`，严格排除个人会话（`tools-engine-session.enc`）、运行日志、限流租约库、PID 文件与历史参考目录；新增 `sync_team_pack` 与 `aumo sys sync-team-pack`，仅增量同步共享账号/密文（重加密至本机密钥）、账号组绑定重映射、模板与非敏感配置，完整保留本地 `.env`、`apps`、`app_platform_assets`、`runs`、`tools_configs`、`audit_logs` 与个人会话。
  - **Tools Engine 交互扫码登录与只读状态检查**（`src/aumo/tools_engine/auth.py`、`src/aumo/cli/domain_cmds.py`）：新增 `AuthRequiredError`、`ToolsAuthConfig` 与 `interactive_login_tools_engine`（支持代理与 Chromium 回退、登录完成即加密原子写盘、仅返回脱敏摘要），配套 `aumo tools login` 与 `aumo tools status` CLI。
  - **GitHub 安全一键升级**（`src/aumo/cli/sys_cmd.py`）：新增 `aumo sys upgrade`，检测脏工作区即以退出码 `20` 阻断，支持 `--ff-only` 拉取、可选依赖同步与运行中服务自动重启。
  - **文档与测试**（`README.md`、`tests/test_team_pack_and_tools_login.py`）：补充上述 5 个命令的简体中文说明；新增测试覆盖重加密导出与沙箱启动、排除项控制、增量同步保留本地数据、Tools Engine 状态/超时处理与 `aumo sys upgrade` 阻断及正常升级流程。
- **本次真实验证结果**：
  - `ruff check src tests`：**All checks passed!**
  - `mypy src`（`strict = true`）：**Success: no issues found in 85 source files**
  - `pytest`（全量分批）：**113 passed, 1 warning, 0 failed**（批次 1 `78 passed, 1 warning in 46.28s` + 批次 2 `35 passed in 104.72s`）
  - 公开安全扫描（`secret_scan.py`，覆盖全部改动及新增文件，含本地 `config/forbidden_patterns.txt`）：**0 命中**（`SCANNED=6 HITS=0`；`README.md` 与本次新增/修改文件 `\bv2\b` 命中 **0**）。

## 2026-12-31 维护更新（WebUI 部署向导、中文脱敏 README 与版本字样清理）

- 目标仓库：`Hawkiethehawk/AutoMonetize`（`main` 分支，**PUBLIC**），维护标签：`patch-20261231-182904`。
- 本次为非版本对象维护推送，不调整包版本号（`pyproject.toml`、`src/aumo/__init__.py`、`webui/package.json` 保持不变）。
- **实际变更**：
  - **WebUI 首次部署向导（Setup Wizard）**：后端新增 `GET /api/system/setup-status`、`POST /api/system/setup-config`（仅编辑非敏感项并原子写回 `config/aumo.yaml`，严禁改动 `write_policy`）与 `POST /api/system/import-example-templates`（幂等校验并导入 `config.example/templates/*.yaml`）；前端新增 `webui/src/pages/SetupPage.tsx` 并接入顶部导航「部署向导」（空账号或空账号组时首次访问自动引导），展示五步最小部署就绪状态、可编辑配置表单、多飞书需求表入口、本机 `lark-cli`/技能检测与常用 CLI 命令复制；重新构建静态产物至 `src/aumo/api/static/`。
  - **中文脱敏 `README.md` 重写**：全量改为简体中文并完成脱敏，补充完整项目介绍、五分钟快速部署、首次部署五项最小配置清单、五页控制台说明、核心工作流与 CLI 速查、支持平台矩阵、多代理技能与容器模式说明。
  - **清理残留 `v2` 表述**：将 `README.md`、`AGENTS.md`、`docs/architecture.md` 中的 `Pydantic v2` 统一调整为 `Pydantic`。
  - **测试补强**：在 `tests/test_api_and_webui.py` 新增 `test_setup_status_save_config_and_import_examples`，覆盖首次未配置检测、非法参数拦截、原子配置保存（保持 `write_enabled=false`）、示例模板幂等导入及就绪状态切换。
- **本次真实验证结果**：
  - `npm run build`（`webui/`）：**构建通过**（`tsc --noEmit && vite build`，产出 `index-Dt5nU15N.js` / `index-nF72Ki0t.css`）
  - `ruff check src tests`：**All checks passed!**
  - `mypy src`（`strict = true`）：**Success: no issues found in 84 source files**
  - `pytest`（全量分批）：**108 passed, 1 warning, 0 failed**（批次 1 `73 passed, 1 warning` + 批次 2 `35 passed`）
  - 公开安全扫描（覆盖待提交 12 份文本文件，含本地 `config/forbidden_patterns.txt`）：**0 处真实命中**（仅命中 UI 占位示例 `pub-0000000000000000`）。

## 2026-12-31 维护更新（WebUI 重构、引擎提速、全链路自动化闭环与后台托管）

- 目标仓库：`Hawkiethehawk/AutoMonetize`（`main` 分支，**PUBLIC**），维护标签：`patch-20261231-181548`。
- 本次为非版本对象维护推送，不调整包版本号（`pyproject.toml`、`src/aumo/__init__.py`、`webui/package.json` 保持不变）。
- **实际变更**：
  - **WebUI 双栏工作台重构**：统一设计令牌（浅/深双主题、偶数 px 字体且 `>=12px`、移除中英文冗余括号混用）；精简为 4 个视图（账号管理、模板管理中心、应用资产台账、系统与审计日志），移除独立变现监控页面（保留 `aumo monety` 只读 CLI）；账号管理改为「账号标识（Publisher ID 优先、邮箱回退）→ 账号备注」，支持逐行独立解密显隐与复制、多认证方式自动推导及启用/停用按钮；模板中心按工作流重排为 `L1 账号组 -> L2 广告位 -> L3 Tools 场景 -> L4 广告源与 TopOn 流量分组 -> 组合蓝图`，支持原子 key 原地重命名并级联更新组合蓝图；应用资产台账调整列序（内部代号 / 产品 ID / 应用名 / 包名均支持复制），细分品类并新增只读 Google Play 下架巡检接口；审计日志中文化并按系统本地时区展示。
  - **后台无弹窗服务托管**：新增 `src/aumo/cli/service_ctl.py` 与 `aumo start` / `stop` / `restart` / `status` 命令，Windows 下使用 `pythonw.exe` 无弹窗守护并修复无控制台 stdout/stderr 保护（附 `tests/test_service_ctl.py`）。
  - **引擎提速与运营快捷命令**：新增共享 HTTP Keep-Alive 连接池、`CrossProcessRateLimiter` 按平台独立限流、`ExecutionRunner` 多包有界并发（`max_parallel_apps=4`）、`MaxAdapter` 单元级有界并发绑定（`max_concurrency=3`）与批量只读 `get_units_details`、`BigoAdapter.list_slots` 只读分页、三方建位成功后自动将 `l1_app` 从 `pending_review` 升级为 `active`；新增 `src/aumo/engine/verify.py` 及 `aumo run verify`（纯只读线上全量回读）、`aumo run apply --yes [--verify]`（一步直达并修正 `--networks` 透传误过滤 `l3_agg` 的问题）。
  - **全链路自动化闭环与断点续跑**：`aumo run plan/apply` 接入 `GooglePlayFetcher` 自动补全缺失元数据（支持 `--no-gp-fetch`）；`ExecutionPlanner` 支持从 `--bundle` 的 L4 原子自动展开去重网络（含 `admob`）；新增 `--organic-only-31000003 / --no-organic-only-31000003` 单次临时覆盖开关；上游网络未就绪时 `l3_agg` 标为 `partial`，过审/导表后同 `--plan-id` 续跑自动补绑转 `ok`。
  - **浏览器自动重登、会话回写与批量建位**：注册 12 个原生 Python Playwright 句柄（`bigo` / `pangle` / `topon` / `liftoff`），支持 `login_password` 自动重登（遇 CAPTCHA/2FA/Okta MFA 立即 fail-closed），通过 `AdapterContext.on_session_refreshed` 加密回写 `browser_session`（BIGO 剥离 `ACCOUNT_KEY` cookie）；新增 `PangleAdapter.create_placements_batch` 单上下文复用 `csrf_token` 批量建位，中途失败先落盘已建资产再抛错。
  - **Tools Engine 可靠性与飞书只读兜底**：`ToolsEngineClient.save_or_update` 补齐全形态 ID 解析并在空响应时执行单次只读 `/page` 反查回填 `remote_config_id` 与 `verify_url`（写路径严禁 `auto_refresh`、超时/5xx 抛 `UncertainStateError` 不重放）；新增 `src/aumo/tools_engine/auth.py` 读路径静默续登辅助；`src/aumo/intake/feishu.py` 新增本地 `lark-cli` 只读兜底通道、真实中文列名映射（含备注提取聚合标识与 `WZB-*` 归类 `reward_game`）。
  - **文档与忽略规则**：更新 `README.md`、`docs/architecture.md`、`skills/aumo-ops/SKILL.md` 等说明，并在 `.gitignore` 新增 `local-docs/` 隔离本地内部文档与自检清单；补齐 `tests/test_perf_and_fastpath.py`、`tests/test_full_migration_and_resilience.py` 并脱敏公开测试占位词。
- **本次真实验证结果**：
  - `ruff check src tests`：**All checks passed!**
  - `mypy src`（`strict = true`）：**Success: no issues found in 84 source files**
  - `pytest`（全量分批）：**107 passed, 1 warning, 0 failed**（批次 1 `72 passed, 1 warning` + 批次 2 `35 passed`；脱敏后复跑 `test_full_migration_and_resilience.py` + `test_zero_hardcode.py` 通过）
  - 公开安全扫描（覆盖全部 74 份待提交文本文件，含本地 `config/forbidden_patterns.txt`）：**0 命中**（脱敏前拦截 1 处测试别名词并已替换）。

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
