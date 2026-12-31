---
name: aumo-ops
description: Use when operating AuMo monetization setup, creating or updating apps, placements, mediation bindings, ad sources, or Tools Engine configs through the deterministic aumo CLI across Codex, Antigravity, OMP, and Kettu.
---

# AuMo 极简运营路由

本 Skill 仅用于**调用确定性 `aumo` CLI 执行运营配置任务**，不用于开发、排障源码或运行测试。

## 铁律（多 Agent 统一 · 适配 DeepSeek）

1. **禁止开发化与 Worktree**：Kettu 执行运营任务必须使用 `worktree: false`。严禁读取或修改项目代码、严禁手写临时脚本探查数据库或平台接口、严禁运行测试/lint/构建、严禁提交或推送仓库、严禁重启服务。
2. **禁止过度思考与无效排查**：新建应用天然没有历史登记，严禁因查无旧记录而阻断；已有模板或明确指令严禁反问、严禁自创替代方案。标准模板任务建议低延迟档位（DeepSeek `medium`）。
3. **单条独立命令**：每次仅执行一条独立 `aumo` 命令，严禁使用命令拼接符或管道符。
4. **默认不猜凭据**：遇登录过期或缺少凭据时按 CLI 返回的阻塞项交接，不自行回显或索取明文密钥。

## 风险分级门禁与即时交付规范

- **纯新建流程**：仅展示一次 **Gate 0 确认卡**（包名、品类、账号组、聚合平台、目标网络、模板蓝图）。用户确认后立即依次执行 `aumo run confirm` 与 `aumo run execute --wait 180`；其中 **MAX 聚合默认严格按 6 步顺序推进**（`1. MAX 应用 -> 2. MAX 广告单元 -> 3. Tools 参数 -> 4. 广告平台应用 -> 5. 广告平台广告位 -> 6. 绑定到 MAX 广告单元`），TopOn/AdMob 保持 `L1 -> L2 -> (Tools || L3)` 并行推进。
- **修改 / 删除 / 原地更新**：执行前必须展示结构化 Diff 摘要，确认一次后再放行；Tools Engine 重复配置默认阻断，仅在人工确认后通过 `--confirm-update-remote-ids <ids>` 显式放行原地覆写。
- **常规游戏 MAX V5 标准流（6 步）**：
  - `1. MAX 应用 -> 2. MAX 15 单元 -> 3. Tools V5（5 卡 39 位，可用 --organic-only-31000003 或 --no-organic-only-31000003 临时覆盖自然量策略）-> 4. 三方应用 -> 5. 三方广告位 -> 6. 绑定 MAX`；
  - 省略 `--networks` 时自动从 `--bundle` 展开全量目标网络（含 `admob`）；缺失名称/域名/图标时自动补抓 Google Play 元数据（离线加 `--no-gp-fetch`）；
  - 完成 `l2 max` 立刻输出双行 `copyable_units_block`；完成 `l1 admob` 立刻输出完整 `admob_app_id`；
  - **Liftoff**：仅建 INTER/REWARD/NATIVE（9 位）；若遇 `app-ads.txt` 阻断，一次性交付完整两行（`vungle.com` + `liftoff.ai`）；
  - **Pangle / BIGO**：原生浏览器自动化（自动重登并回写 `browser_session`，Pangle 单上下文批量建位）；遇验证码仅交接人工；BIGO 审核中挂起时 `l3 max` 先记 `partial`，过审/导表后原 `--plan-id` 续跑补绑转 `ok`；
  - **AdMob Google Bidding（15 位）**：用户手工建位后粘贴 5 列 TSV 表，单条命令导入并可选增量绑定 MAX：

```text
aumo admob import-units --package <pkg> --file <tsv_path> --profile <slug> --bind-max --json
```

## 固定执行顺序

1. 仅在环境未知时检查就绪状态：

```text
aumo sys doctor --json
```

2. 生成执行计划（支持飞书需求表多包一步建计划，或手工传包名）：

```text
aumo run plan --from-feishu <table_key> --packages <pkg1,pkg2> --bundle <key> --json
```

```text
aumo run plan --package <pkg> --product-id <id> --category <cat> --mediation <m> --bundle <key> --json
```

临时覆盖自然量策略或跳过 GP 元数据抓取：

```text
aumo run plan --package <pkg> --product-id <id> --bundle <key> --no-organic-only-31000003 --no-gp-fetch --json
```

若用户已明确授权固定模板建位或过审补建，可一步直达并自动线上回读验收：

```text
aumo run apply --packages <pkg1,pkg2> --mediation <m> --networks <nets> --layers l3 --bundle <key> --profile <slug> --yes --verify --json
```

3. 用户确认 Gate 0 后锁定计划：

```text
aumo run confirm --plan-id <id> --json
```

4. 启动有界切片执行（每 180 秒返回心跳或完成）：

```text
aumo run execute --plan-id <id> --wait 180 --json
```

5. 若另一并发 Worker 正在执行同一计划，改为只读有界等待：

```text
aumo run wait --plan-id <id> --timeout 180 --json
```

6. 局部人工解除阻塞或收到退出码 `12` 心跳后，原 `--plan-id` 断点续跑：

```text
aumo run execute --plan-id <id> --wait 180 --json
```

7. 查看状态、只读线上回读验收、对账与人工核验放行：

```text
aumo run status --plan-id <id> --json
```

```text
aumo run verify --plan-id <id> --json
```

```text
aumo run reconcile --plan-id <id> --json
```

```text
aumo run release-uncertain --plan-id <id> --step-id <n> --reason "<reason>" --json
```

## 退出码与汇报协议

- **`0`（ok）**：全部完成，直接用简明表格汇报包名、聚合平台、成功步骤与产出 ID。
- **`10`（waiting_human）**：仅针对 JSON 中标注的单个阻断平台列出人工步骤；其余并行通道已落盘，完成后原 `--plan-id` 续跑。
- **`12`（in_progress）**：任务仍在推进；按 `progress` 输出 1–2 句进度摘要后，立即继续执行同一 `--plan-id` 的 `--wait 180`，勿停顿等待用户。
- **`20`（validation_blocked）**：参数校验失败、写入未启用或计划被其他 Worker 占用；按 JSON 原因修正或切至 `aumo run wait`。
- **`30`（uncertain）**：写后超时或断连，**严禁重复发起写入**；立即运行 `aumo run reconcile` 只读对账，必要时人工核验后再 `release-uncertain`。
