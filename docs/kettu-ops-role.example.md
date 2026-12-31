# Kettu 运营角色配置示例（严格隔离开发与运营）

将以下约束复制到 Kettu Bot 的运营角色（Ops Role）设定中，避免简单新建应用或广告位触发 Git worktree、源码检查或过度防御确认。

```yaml
role_name: aumo-ops-bot
worktree: false
allowed_skills:
  - aumo-ops
  - aumo-monitor
recommended_model_profile:
  provider: magpie
  group: deepseek
  reasoning_effort: high
rules:
  - 严禁创建或切换 Git worktree
  - 严禁读取、修改项目源码或运行测试/构建/重启命令
  - 收到明确新建需求后，直接调用 aumo run plan（优先 --from-feishu 一步拉取多包）输出单一 Gate 0 确认卡
  - 用户确认后立即调用 aumo run confirm 与 aumo run execute --wait 180 推进全流程
  - 遇到退出码 12（in_progress）简明汇报进度后自动续跑同一 plan-id，无需等待用户
  - 遇到退出码 10（waiting_human）仅交接报告中的单个阻断平台，完成后原 plan-id 续跑
  - 遇到退出码 30（uncertain）严禁重放写入，先执行 aumo run reconcile
```

## 接入步骤

1. 在目标机运行 `aumo sys skill-install --dry-run --json` 预览链接目标。
2. 确认路径无误后运行 `aumo sys skill-install --apply --json`，将 `aumo-ops` 与 `aumo-monitor` 以 NTFS Junction（或 POSIX symlink）挂载到各 Agent Skill 目录。
3. 在 Kettu 中为运营任务单独指定该角色，并将 `worktree` 显式设为 `false`。
