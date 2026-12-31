---
name: aumo-monitor
description: Use when checking AuMo v2 monetization status, active monitor profiles, change-attribution batches, ADX 66 scoped items, or exporting redacted monitoring reports via the read-only aumo monety CLI.
---

# AuMo v2 变现监控与变更归因路由

本 Skill 仅调用只读 `aumo monety` CLI 查询监控状态、变更账本与导出脱敏报告。

## 规则

1. **严格只读**：本流程不修改任何平台配置或数据库，也不读取或改动项目源码。
2. **单条独立命令**：每次仅执行一条独立 `aumo monety` 命令，不使用命令拼接符或管道符。
3. **ADX 66 口径**：日常监控默认使用 `exclude_adx`（排除 TopOn ADX 66），专项全量分析再显式传入 `include_all`。
4. **公开脱敏**：对外展示或分享报告时，必须使用 `--output-mode public_redacted`。

## 常用单条命令

总览当前监控配置与变更账本统计：

```text
aumo monety status --output-mode public_redacted --json
```

列出活跃监控配置（自动跳过停用目录与历史运行快照）：

```text
aumo monety monitors --mediation max --output-mode internal --json
```

按应用筛选变更归因批次：

```text
aumo monety changes --app <keyword> --limit 30 --output-mode internal --json
```

下钻查看单个批次明细（按 ADX 66 口径过滤）：

```text
aumo monety changes --batch-id <id> --adx-scope exclude_adx --output-mode internal --json
```

导出公开脱敏 Markdown 摘要报告：

```text
aumo monety report --output-mode public_redacted --limit 30 --format markdown
```

## 汇报要点

- 标明当前口径（`output_mode` 与 `adx_scope`）。
- 汇总活跃监控数、聚合分布、变更批次数与最近变更日期（UTC）。
- 若 `db_exists` 为 `false`，直接提示检查外部配置中的 `analytics_db_path`，不要猜测路径。
