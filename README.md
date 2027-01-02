# AutoMonetize

面向 **AppLovin MAX**、**TopOn**、**Google AdMob** 三大聚合平台及 9 大主流广告网络的模块化变现自动化引擎。

项目采用单栈 Python 3.12+ 架构，将账号凭据、五层可组合模板、执行状态机与只读监控解耦为独立最小模块；业务配置、域名、账号组与模板全部外置到 `.env` 与 `config/`，代码仓库不包含任何公司内部数据或敏感凭据。

## 核心特性

- **纯 Python 3.12+ 单栈**：基于 FastAPI、Typer、Pydantic、httpx、cryptography、keyring 与 Playwright for Python；前端控制台已预构建于 `src/aumo/api/static/`，普通部署无需安装 Node.js。
- **零硬编码设计**：域名、飞书多维表格标识、账号别名、产品 ID 与业务模板均通过 `.env` 与 `config/` 注入，公开仓库可直接克隆使用。
- **统一 AES-256-GCM 凭据金库**：单机模式默认使用操作系统 Keyring，容器或共享服务器模式支持 `AUMO_MASTER_KEY` 环境变量后端，同时提供口令加密导入导出。
- **12 张规范化主库 + 独立限流库**：主数据库 `data/aumo.db` 存储账号、模板、资产与审计日志；跨进程租约与平台限流独立存放在 `data/runtime_leases.db`。
- **七层单向依赖守护**：`core -> storage -> auth/intake -> platforms/tools_engine -> templates/engine/monety -> cli/api`，通过 AST 静态测试杜绝反向依赖与平台间耦合。
- **高速与弹性执行**：复用 HTTP Keep-Alive 连接池，内置跨进程平台限流、多应用有界并发与 MAX 单元有界并发；支持浏览器会话失效自动重登与加密回写（遇验证码或双重验证立即结构化阻断，绝不绕过），支持延迟过审网络断点续跑（`partial`）。

## 五分钟快速部署（单机）

```powershell
# 1. 创建虚拟环境并安装依赖
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# 2. 从脱敏示例初始化本地环境与配置
Copy-Item .env.example .env
Copy-Item -Recurse config.example config

# 3. 执行只读环境体检
.\.venv\Scripts\aumo.exe sys doctor --json

# 4. 启动本地控制台（Windows 下使用无窗口 pythonw.exe 后台运行）
.\.venv\Scripts\aumo.exe start
.\.venv\Scripts\aumo.exe status
```

如需前台调试运行，可执行：

```powershell
.\.venv\Scripts\aumo.exe sys up --host 127.0.0.1 --port 8000
```

服务启动后访问 `http://127.0.0.1:8000`。**首次部署且库中尚无账号或账号组时，控制台会自动打开「部署向导」页面**，指导完成从拉取代码到可投入生产的全部最小配置。

## 首次部署最小配置清单

| 步骤 | 配置项 | 是否必选 | 说明与完成方式 |
| :---: | :--- | :---: | :--- |
| 1 | 运行环境与加密密钥 | 必选 | 单机默认使用系统 Keyring；容器部署请在 `.env` 设置 `AUMO_KEY_BACKEND=env` 与 `AUMO_MASTER_KEY`。外部写入默认关闭（`AUMO_WRITE_ENABLED=false`），核验就绪后再按需开启。 |
| 2 | 核心配置 `config/aumo.yaml` | 必选 | 在「部署向导」直接填写实例名称、常规游戏默认账号组及通道策略，原子写回本地配置文件。 |
| 3 | 平台账号与加密凭据 | 必选 | 在「账号管理」按平台录入聚合平台与广告网络账号及其 API / OAuth / 网页登录凭据，全部以 AES-256-GCM 密文存储。 |
| 4 | L1 账号组与模板导入 | 必选 | 在「部署向导」一键导入 `config.example/templates/` 脱敏示例模板，再前往「模板管理中心」创建并绑定 L1 账号组。 |
| 5 | Tools Engine 与飞书需求表 | 可选 | 配置 Tools Engine 接口地址与多张飞书 Bitable 只读需求表（支持本机 `lark-cli` 只读兜底）；仅在需要自动录入场景或从表格拉取待建应用时配置。 |

## 控制台页面（5 页精简架构）

控制台聚焦部署引导、账号维护、模板治理与只读台账，不设创建向导、任务看板、SSE 任务流或外部写入表单：

1. **部署向导**：展示五步最小部署就绪状态，支持直接编辑非敏感 `config/aumo.yaml`、一键导入示例模板、检测本地技能与 `lark-cli` 状态并提供常用命令复制。
2. **账号管理**：左侧按聚合平台与广告网络分组，展示账号标识（优先 Publisher ID，其次邮箱）与自定义备注，支持单行小眼睛按需解密、能力标签自动推导与启停切换。
3. **模板管理中心**：按工作流排序（`L1 账号组 -> L2 广告位 -> L3 Tools 场景 -> L4 广告源与 TopOn 流量分组 -> 组合蓝图`），支持原地重命名并自动级联更新蓝图引用。
4. **应用资产台账**：展示内部代号、产品 ID、应用名与包名（均支持一键复制），支持细分品类筛选及 Google Play 在架状态只读核验。
5. **系统与审计**：展示运行健康度、当前策略摘要与本地时区人类可读的脱敏审计日志。

## 核心工作流与 CLI 速查

所有聚合创建与变更操作均通过确定性 `aumo` CLI 执行：

```powershell
# 1. 从飞书只读需求表拉取应用并生成执行计划（自动补齐 GP 元数据与蓝图网络）
.\.venv\Scripts\aumo.exe run plan --from-feishu game --packages com.example.app --bundle max-v5-regular-game --json

# 2. 确认 Gate 0 计划后执行，并在完成后实时回读校验
.\.venv\Scripts\aumo.exe run confirm --plan-id <plan_id> --json
.\.venv\Scripts\aumo.exe run execute --plan-id <plan_id> --wait 180 --verify --json

# 3. 已批准标准模板的一键快速路径（规划 + 确认 + 执行 + 校验）
.\.venv\Scripts\aumo.exe run apply --packages com.example.app --mediation max --networks bigo --layers l3 --bundle max-v5-regular-game --yes --verify --json

# 4. 纯只读实时回读核验（无需开启外部写入开关）
.\.venv\Scripts\aumo.exe run verify --plan-id <plan_id> --json

# 5. 导入人工创建的 AdMob Google Bidding 单元 TSV 并可选绑定到 MAX
.\.venv\Scripts\aumo.exe admob import-units --package com.example.app --file units.tsv --profile <slug> --bind-max --json
```

常用参数说明：

- `--no-gp-fetch`：跳过自动抓取 Google Play 应用信息（适用于离线或无代理环境）。
- `--organic-only-31000003` / `--no-organic-only-31000003`：单次覆盖 Tools 开屏自然量策略，不改动底层模板。
- `--confirm-update-remote-ids <ids>`：审阅 Diff 后显式授权原地更新指定的 Tools 远端配置。
- **MAX 六步固定顺序**：`1. MAX 应用 -> 2. MAX 广告单元 -> 3. Tools 参数 -> 4. 广告平台应用 -> 5. 广告平台广告位 -> 6. 绑定到 MAX 广告单元`。延迟过审网络（如 BIGO 审核中或待导入 AdMob 单元）会标记为 `partial`，就绪后复用同一 `--plan-id` 即可断点补全。
- **TopOn / AdMob 并行流程**：遵循 `L1 -> L2 -> (Tools || L3)`，在创建完成聚合应用与广告位后立即并行推进 Tools 录入与三方网络配置。
- **写后超时零重放**：若遇到 `UncertainStateError`（退出码 `30`），禁止重复发起写入，立即使用 `aumo run reconcile --plan-id <id> --json` 做只读对账。

## 支持平台与通道概览

| 类别 | 平台 | 通道策略 |
| :--- | :--- | :--- |
| 聚合平台 | AppLovin MAX、TopOn、Google AdMob | MAX 纯 API 与波次自动停用；TopOn API 优先 + 门户回退；AdMob 纯 API（禁止浏览器自动化） |
| 广告网络 | Mintegral、Pangle、BIGO Ads、Liftoff、BidMachine、DT Exchange、Unity Ads、Kwai 等 | API 优先，Pangle 与 BIGO 建应用走内置 Playwright 原生浏览器处理器；遇验证码或风控立即阻断 |

## 多代理协作与极简技能

项目提供两套轻量跨代理路由技能（`aumo-ops` 与 `aumo-monitor`），可一键安装到 Antigravity、Codex、Claude Code、OMP 与 Kettu（Windows 下通过 NTFS Junction 链接）：

```powershell
.\.venv\Scripts\aumo.exe sys skill-install --dry-run --json
.\.venv\Scripts\aumo.exe sys skill-install --apply --json
```

运营类任务（尤其是 Kettu 自动化）请配置 `worktree: false`，仅调用单条独立 `aumo` CLI 命令，避免修改源码、运行测试或频繁新建工作树；角色模板见 [docs/kettu-ops-role.example.md](docs/kettu-ops-role.example.md)。

## 团队配置包、首次扫码登录与安全升级

面向团队共享部署与日常维护，CLI 提供以下开箱即用的工具命令：

```powershell
# 导出干净的团队配置包（生成独立共享 AUMO_MASTER_KEY，排除个人会话、日志与审计记录）
.\.venv\Scripts\aumo.exe sys export-team-pack --out .\team-pack.zip --json

# 已部署同事增量同步团队配置包（保留本地 .env、应用台账、审计记录与 write_policy.enabled）
.\.venv\Scripts\aumo.exe sys sync-team-pack --file .\team-pack.zip --json

# 首次扫码登录 Tools Engine 并只读核验加密会话（绝不回显明文 token）
.\.venv\Scripts\aumo.exe tools login --timeout 180 --json
.\.venv\Scripts\aumo.exe tools status --json

# 安全拉取 GitHub 更新（校验工作区干净 -> git pull --ff-only -> 按需更新依赖与表结构 -> 按需重启 WebUI）
.\.venv\Scripts\aumo.exe sys upgrade --json
```

团队配置包包含独立的 `.env`（`AUMO_KEY_BACKEND=env`）、规范化 `config/` 与干净 12 表 `data/aumo.db`，默认关闭外部写入（`--write-enabled` 可按需覆盖），且绝不包含 `data/tools-engine-session.enc`、`data/logs/`、`data/runtime_leases.db` 或 `data/aumo-server.pid`。

## 离线只读迁移（可选）

如需从历史部署迁移账号、加密凭据（严格内存解密后用 AES-256-GCM 重新加密）、已登记应用与模板基线，可使用只读迁移命令：

```powershell
# 预览迁移数量（默认 dry-run，不修改源目录）
.\.venv\Scripts\aumo.exe sys migrate-legacy --legacy-root <legacy-path> --admob-root <admob-path> --topon-private-dir <clixml-path> --dry-run --json

# 执行迁移写入 data/aumo.db
.\.venv\Scripts\aumo.exe sys migrate-legacy --legacy-root <legacy-path> --admob-root <admob-path> --topon-private-dir <clixml-path> --apply --json
```

## 只读变现监控

变现分析与变更归因通过 CLI 与 `aumo-monitor` 技能只读执行，默认排除 ADX（`exclude_adx`）：

```powershell
.\.venv\Scripts\aumo.exe monety status --output-mode public_redacted --json
.\.venv\Scripts\aumo.exe monety monitors --mediation max --output-mode internal --json
.\.venv\Scripts\aumo.exe monety changes --adx-scope exclude_adx --output-mode internal --json
.\.venv\Scripts\aumo.exe monety report --output-mode public_redacted --format markdown
```

## 共享服务器与容器部署

在反向代理或容器环境下运行时，配置以下环境变量即可启用无状态密钥与接口鉴权：

- `AUMO_KEY_BACKEND=env` 与 `AUMO_MASTER_KEY=<base64-32-byte-key>`
- `AUMO_API_TOKEN=<bearer-token>`（启用后保护除 `/api/system/health` 外的所有 `/api/*` 接口）
- `AUMO_CORS_ORIGINS=https://console.example.internal`

## 架构与文档索引

- 架构设计与分层约束：[docs/architecture.md](docs/architecture.md)
- 平台接口参考手册：[references/platforms/README.md](references/platforms/README.md)
- 仓库协作与运行规范：[AGENTS.md](AGENTS.md)
- 变更日志：[CHANGELOG.md](CHANGELOG.md)

## 开发自检命令

```powershell
.\.venv\Scripts\ruff.exe check src tests
.\.venv\Scripts\mypy.exe src
.\.venv\Scripts\pytest.exe tests/ -q
```

如果修改了 `webui/src/`，请在 `webui/` 目录执行 `npm run build`，将最新静态资源输出到 `src/aumo/api/static/`。
