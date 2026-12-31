---
name: aumo-ops
description: Use when operating AuMo v2 monetization setup, creating or updating apps, placements, mediation bindings, ad sources, or Tools Engine configs through the deterministic aumo CLI across Codex, Antigravity, OMP, and Kettu.
---

# AuMo v2 极简运营路由

本 Skill 仅用于**调用确定性 `aumo` CLI 执行运营配置任务**，不用于开发、排障源码或运行测试。

## 铁律（多 Agent 统一 · 适配 DeepSeek）

1. **禁止开发化与 Worktree**：Kettu 执行运营任务必须使用 `worktree: false`。严禁读取或修改项目代码、严禁运行测试/lint/构建、严禁提交或推送仓库、严禁重启服务。
2. **禁止过度思考与无效排查**：新建应用天然没有历史登记，严禁因查无旧记录而阻断；已有模板或明确指令严禁反问、严禁自创替代方案。标准模板任务建议低延迟档位（DeepSeek `medium`）。
3. **单条独立命令**：每次仅执行一条独立 `aumo` 命令，严禁使用命令拼接符或管道符。
4. **默认不猜凭据**：遇登录过期或缺少凭据时按 CLI 返回的阻塞项交接，不自行回显或索取明文密钥。

## 风险分级门禁

- **纯新建流程**：仅展示一次 **Gate 0 确认卡**（包名、品类、账号组、聚合平台、目标网络、模板蓝图）。用户确认后立即依次执行 `aumo run confirm` 与 `aumo run execute --wait 180`，自动完成 `L1 -> L2 -> (Tools || L3)` 并行推进。
- **修改 / 删除 / 原地更新**：执行前必须展示结构化 Diff 摘要，确认一次后再放行。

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
aumo run plan --package <pkg> --product-id <id> --category <cat> --mediation <m> --networks <nets> --bundle <key> --json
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

7. 查看状态、对账与人工核验放行：

```text
aumo run status --plan-id <id> --json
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
