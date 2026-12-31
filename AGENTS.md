# AuMo v2 仓库协作与运行规范

本文件定义 AuMo v2 公开仓库的架构边界、运营/开发隔离红线、平台防坑守卫与提交流程。项目配置与私密凭据均外置管理，严禁在本文件或任何受控文件中写入内部公司名、域名、别名、真实账号、盘符路径或私有链接。

## 1. 架构概览

- **纯 Python 3.12+ 单栈**：整合 FastAPI、Typer、Pydantic v2、httpx、cryptography、keyring 与 Playwright for Python；React/Vite 控制台预构建于 `src/aumo/api/static/`，运行时零 Node.js 依赖。
- **七层单向依赖（AST 静态守护）**：`core -> storage -> auth/intake -> platforms/tools_engine -> templates/engine/monety -> cli/api`。严禁反向依赖，同层平台适配器之间严禁互相导入。
- **数据层分离**：主库 `data/aumo.db` 保持 12 张规范化 SQLite 表；跨进程 TTL 租约与速率限制独立存放在 sidecar `data/runtime_leases.db`。
- **并发执行模型**：**MAX 聚合默认严格按 6 步执行**（`1. MAX 应用 -> 2. MAX 广告单元 -> 3. Tools 参数 -> 4. 广告平台应用 -> 5. 广告平台广告位 -> 6. 绑定到 MAX 广告单元`）；TopOn/AdMob 及双聚合走确定性状态机 `L1 -> L2 -> (Tools || L3)` 真并行推进，均支持有界心跳切片（`--wait`）。

## 2. 运营与开发严格隔离

- **运营角色（Kettu / Ops Agent）**：必须设置 `worktree: false`，仅加载并使用 [skills/aumo-ops/SKILL.md](skills/aumo-ops/SKILL.md) 与 [skills/aumo-monitor/SKILL.md](skills/aumo-monitor/SKILL.md) 调用单条独立 `aumo` CLI 命令。严禁创建/切换 Git worktree、读写源码、运行测试/构建、提交推送或重启服务。
- **开发角色（Dev Agent）**：仅在明确授权的代码开发或重构任务中修改源码与测试，完成后执行第 7 节验证门禁；运营配置需求优先通过参数与 5 层原子模板满足，不为常规新建应用或广告位修改业务代码。

## 3. 核心运行与平台防坑守卫

- **零预登记死锁**：新建应用天然不存在历史登记；执行流程支持自动 upsert `apps` 记录，支持通过 `--from-feishu` 只读拉取多包需求并一步生成计划。
- **风险分级确认门禁**：
  - 纯新建流程：仅展示一次 **Gate 0 确认卡**（包名、品类、账号组、聚合平台、目标网络、模板蓝图），确认后连续推进全流程，禁止中途重复反问。
  - 修改 / 删除 / 原地更新：必须先展示结构化 Diff 摘要，确认一次后再执行。
- **写后超时零重放**：遇 `UncertainStateError`（退出码 `30`）严禁重复发起写入；立即调用 `aumo run reconcile --plan-id <id> --json` 只读对账，必要时人工核验后再 `aumo run release-uncertain`。
- **AdMob**：纯 API 通道，禁止浏览器自动化；完成 `l1 admob` 应用创建后立刻在回执与输出中提供可直接复制的完整 `admob_app_id`（`ca-app-pub-...~...`）；Google Bidding 15 单元由人工创建后通过 `aumo admob import-units` 批量导入 TSV 并可选 `--bind-max` 统一绑定 MAX `ADMOB_BIDDING`（全格式统一 key）。
- **Pangle / BIGO 原生浏览器自动化**：内置 Python Playwright Handler（惰性导入、内存传加密 `browser_session`、零前端 chunk hash 依赖、遇验证码/登录失效立即结构化阻断且绝不绕过）；Pangle L1 固定走浏览器、L2 由 `platform_policies.pangle_l2_mode` 控制；BIGO L1 强制走门户 GP 导入（永久禁用 `/open/app/add`），新应用审核中（`status=1`）挂起 `BIGO_APP_REVIEW`，过审（`status=2`）后由 Inventory API 建位。
- **Liftoff**：常规游戏 MAX V5 仅配置 INTER / REWARD / NATIVE（共 9 位，不做 APPOPEN）；HTTP 400 缺少 `app-ads.txt` 时自动成对补齐输出 `vungle.com` 与 `liftoff.ai` 完整两行。
- **TopOn**：Open API + Portal 回退，禁止 MCP 写入；变现监控默认排除 ADX `66`（`exclude_adx`）；新建或挂载广告源强制 `setup_sw=1` 并回读校验；创建应用使用 Google Play `icon_url`。
- **AppLovin MAX**：使用 Management API 与 `api_auto` 自动化管理/停用单元（按名称幂等复用已有单元并精确对齐角色），三方广告单元命名禁止携带 Product ID；完成 `l2 max` 后立刻按波次顺序输出可直接复制的双行名称/RID 块（`copyable_units_block`）；常规游戏标准模板参考 `config.example/templates/max-v5-regular-game.example.yaml`（MAX 15 + Tools V5 5 卡 39 位 + 8 平台 88 竞价源）。
- **瀑布流底价红线**：禁止在瀑布流中配置 `0 < floor_usd < $0.10` 的亚十美分底价（要么省略底价作为兜底，要么 `>= $0.10`）。
- **Tools Engine（V3/V4/V5）**：
  - HTTP 客户端强制 `follow_redirects=False`，防止 302 跳转泄露 `token` 请求头。
  - 写入禁止覆盖复制来源的 `remote_id`，禁止在写入时携带 `auto_refresh`；同身份元组重复配置默认阻断，仅在显式传入 `--confirm-update-remote-ids` 后放行原地覆写。
  - 自然量场景子集（如仅保留单个开屏场景）属于 L5 模板原子可选开关（`organic_only_31000003` / `organic_splash_only_31000003`），非业务代码硬编码；禁止跨应用共用 TopOn ID。

## 4. 安全与配置默认值

- **默认只读保护**：`AUMO_WRITE_ENABLED=false`（fail-closed），未显式开启时所有写入命令返回退出码 `20`。
- **信封加密**：敏感凭据统一使用 AES-256-GCM 加密存储（支持 OS Keyring 与 `AUMO_MASTER_KEY`），严禁在终端、日志、文档或回复中回显明文密钥、Token、密码或私有 Cookie。
- **受控文件边界**：`.env`、`config/`、`data/`、`.venv/` 与 `webui/node_modules/` 保持 `.gitignore` 忽略；组织私有敏感词规则（`label<TAB>regex`）置于本地 `config/forbidden_patterns.txt`，由 `tests/test_zero_hardcode.py` 自动加载。

## 5. 任务路由速查

| 任务场景 | 首选入口 |
| :--- | :--- |
| 运营新建/变更聚合、广告位与 Tools 参数 | [skills/aumo-ops/SKILL.md](skills/aumo-ops/SKILL.md) |
| 只读变现监控、ADX `66` 口径与变更归因 | [skills/aumo-monitor/SKILL.md](skills/aumo-monitor/SKILL.md) |
| 架构分层、5 层原子模板与并行编排设计 | [docs/architecture-v2.md](docs/architecture-v2.md) |
| Kettu 运营角色与多 Agent 隔离配置 | [docs/kettu-ops-role.example.md](docs/kettu-ops-role.example.md) |
| 聚合平台与广告网络 API 协议参考 | [references/platforms/README.md](references/platforms/README.md) |
| 快速部署、初始化、迁移与本地启动 | [README.md](README.md) |

## 6. CLI 退出码约定

| 退出码 | 状态 | 处理动作 |
| :---: | :--- | :--- |
| `0` | `ok` | 全部完成，汇总包名、聚合平台、成功步骤与产出 ID |
| `10` | `waiting_human` | 仅针对报告中的单个阻断平台交接人工步骤，其余通道已落盘，解除后原 `--plan-id` 续跑 |
| `12` | `in_progress` | 按 `progress` 汇报 1–2 句进度后，自动继续执行同一 `--plan-id` 的 `--wait 180` |
| `20` | `validation_blocked` | 参数校验失败、写入未启用或计划被其他 Worker 占用；按原因修正或转 `aumo run wait` |
| `30` | `uncertain` | 写后超时或断连，**严禁重放写入**；先执行 `aumo run reconcile` 只读对账 |

## 7. 开发验证与提交规范

- **代码门禁**（修改源码或测试后按影响执行）：
  - `pytest tests/ -q`（Windows 建议传独立 `--basetemp` 目录）
  - `ruff check src tests`
  - `mypy src`（开启 `strict = true`）
  - 涉及前端改动时：`webui` 目录下执行 `npm run build`（产物同步至 `src/aumo/api/static/`）
- **提交与推送边界**：
  - 严禁 `git add .`、`git add -A` 与 `--no-verify`，必须按明确文件路径暂存并核对 `git diff --cached --stat`。
  - 每次远端推送须同步更新仓库根 `CHANGELOG.md`（仅记录实际变更与真实验证结果）并创建指向 `HEAD` 的新标签；本文件不定义版本号递增策略，版本规则以团队统一发布规范为准。
  - 提交前须确保 `tests/test_zero_hardcode.py` 与敏感信息扫描零命中。
