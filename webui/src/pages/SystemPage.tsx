import { useCallback, useEffect, useMemo, useState } from "react";
import { AccountItem, api, AuditLogRow, ConfigSummary, SystemHealth } from "../api";
import { CATEGORY_OPTIONS, PLATFORM_LABELS } from "../components/platformSchemas";
import {
  Banner,
  CopyButton,
  Drawer,
  EyeIcon,
  KeyIcon,
  KpiCard,
  LayersIcon,
  PillTone,
  RefreshIcon,
  SearchInput,
  ShieldIcon,
  StatusPill,
} from "../components/Ui";

const ACTOR_LABELS: Record<string, string> = {
  webui: "网页控制台",
  cli: "命令行",
  runner: "自动化引擎",
  engine: "自动化引擎",
  migrator: "数据迁移",
};

const ACTION_LABELS: Record<string, string> = {
  "account.upsert": "保存平台账号",
  "account.delete": "删除平台账号",
  "account.secret.upsert": "更新加密凭据",
  "account.secret.reveal": "查看加密凭据",
  "profile.upsert": "保存 L1 账号组",
  "profile.delete": "删除 L1 账号组",
  "template.atom.save": "保存原子模板",
  "template.atom.delete": "删除原子模板",
  "template.bundle.save": "保存组合蓝图",
  "template.bundle.delete": "删除组合蓝图",
  "app.delisted.toggle": "变更上架状态",
  "app.category.update": "更新应用品类",
  "app.gp_status.sync": "核验 GP 在架状态",
  execute_plan: "执行聚合计划",
  release_uncertain: "解除不确定状态",
  migrate_legacy: "迁移历史数据",
};

const SECRET_KIND_LABELS: Record<string, string> = {
  api_key: "API 凭据",
  api_credentials: "API 凭据",
  sdk_key: "SDK Key",
  report_key: "Report Key",
  app_key: "App Key",
  oauth_token: "OAuth 凭据",
  login_password: "网页登录账号密码",
  browser_session: "浏览器会话",
};

const AUTH_MODE_LABELS: Record<string, string> = {
  api: "API",
  oauth: "OAuth",
  browser: "浏览器",
  hybrid: "混合方式",
};

const CATEGORY_LABELS = Object.fromEntries(
  CATEGORY_OPTIONS.map((c) => [c.value, c.label]),
);

function pad2(n: number): string {
  return String(n).padStart(2, "0");
}

function getSystemTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "本地时区";
  } catch {
    return "本地时区";
  }
}

function formatLocalDateTime(iso: string): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}

function formatStatus(raw: string): { label: string; tone: PillTone } {
  const s = (raw || "").toLowerCase();
  if (s === "ok" || s === "success") return { label: "成功", tone: "ok" };
  if (s === "error" || s === "failed") return { label: "失败", tone: "err" };
  if (s === "blocked" || s === "waiting_human") return { label: "需人工处理", tone: "warn" };
  return { label: raw || "未知", tone: "neutral" };
}

function formatActor(actor: string): string {
  return ACTOR_LABELS[actor] ?? actor;
}

function formatAction(action: string): string {
  return ACTION_LABELS[action] ?? action;
}

function formatTarget(
  log: AuditLogRow,
  accountById: Map<number, AccountItem>,
): string {
  const type = log.target_type;
  const id = log.target_id;
  const detail = log.detail || {};

  if (type === "account") {
    const numId = Number(id);
    const acc = Number.isFinite(numId) ? accountById.get(numId) : undefined;
    if (acc) {
      const plat = PLATFORM_LABELS[acc.platform] || acc.platform;
      return `${plat} · ${acc.label} #${acc.id}`;
    }
    const platKey = typeof detail.platform === "string" ? detail.platform : "";
    const label = typeof detail.label === "string" ? detail.label : "";
    if (platKey && label) {
      return `${PLATFORM_LABELS[platKey] || platKey} · ${label} #${id}`;
    }
    return `账号 #${id}`;
  }
  if (type === "profile") return `L1 账号组 · ${id}`;
  if (type === "template_atom" || type === "atom") return `模板 · ${id}`;
  if (type === "template_bundle" || type === "bundle") return `组合蓝图 · ${id}`;
  if (type === "app") return `应用 · ${id}`;
  if (type === "apps") return "全部登记应用";
  return id ? `${type} · ${id}` : type || "—";
}

function formatSecretKind(kind: unknown): string {
  const key = typeof kind === "string" ? kind : "";
  return SECRET_KIND_LABELS[key] ?? (key || "未知凭据");
}

function formatAuditSummary(log: AuditLogRow): string {
  const d = log.detail || {};
  switch (log.action) {
    case "account.secret.reveal": {
      const kind = formatSecretKind(d.secret_kind);
      if (d.found === false) return `尝试读取「${kind}」，但库中未找到已存记录`;
      return `解密查看了「${kind}」`;
    }
    case "account.secret.upsert": {
      const kind = formatSecretKind(d.secret_kind);
      const rev = d.revision !== undefined ? `，已更新至第 ${String(d.revision)} 次修订` : "";
      return `写入或覆盖「${kind}」${rev}`;
    }
    case "account.upsert": {
      const plat = typeof d.platform === "string" ? PLATFORM_LABELS[d.platform] || d.platform : "";
      const label = typeof d.label === "string" ? d.label : "";
      const auth =
        typeof d.auth_mode === "string" ? AUTH_MODE_LABELS[d.auth_mode] || d.auth_mode : "";
      const parts = [
        plat ? `平台：${plat}` : "",
        label ? `备注：${label}` : "",
        auth ? `方式：${auth}` : "",
      ].filter(Boolean);
      return parts.join(" · ") || "保存了账号信息";
    }
    case "account.delete":
      return "已删除该平台账号及关联凭据";
    case "profile.upsert": {
      const cat =
        typeof d.category === "string" ? CATEGORY_LABELS[d.category] || d.category : "";
      const count = d.bindings_count !== undefined ? `已绑定 ${String(d.bindings_count)} 个平台` : "";
      return [cat ? `品类：${cat}` : "", count].filter(Boolean).join(" · ") || "保存了 L1 账号组";
    }
    case "profile.delete":
      return "已删除该 L1 账号组";
    case "app.delisted.toggle":
      return d.is_delisted ? "标记为 GP 已下架" : "恢复为正常上架";
    case "app.category.update": {
      const cat =
        typeof d.category === "string" ? CATEGORY_LABELS[d.category] || "未分类" : "未分类";
      return `品类调整为「${cat}」`;
    }
    case "app.gp_status.sync": {
      const checked = d.checked ?? 0;
      const live = d.live ?? 0;
      const delisted = d.delisted ?? 0;
      const review = d.needs_review_count ?? 0;
      return `共核验 ${String(checked)} 个应用：正常上架 ${String(live)}、GP 已下架 ${String(delisted)}、待复核 ${String(review)}`;
    }
    case "template.atom.save":
      return "已校验并保存原子模板";
    case "template.atom.delete":
      return "已删除原子模板";
    case "template.bundle.save":
      return "已保存组合蓝图";
    case "template.bundle.delete":
      return "已删除组合蓝图";
    default: {
      const entries = Object.entries(d);
      if (entries.length === 0) return "—";
      return entries
        .map(([k, v]) => `${k}：${typeof v === "string" ? v : JSON.stringify(v)}`)
        .join(" · ");
    }
  }
}

export default function SystemPage({ health }: { health: SystemHealth | null }) {
  const [config, setConfig] = useState<ConfigSummary | null>(null);
  const [logs, setLogs] = useState<AuditLogRow[]>([]);
  const [accounts, setAccounts] = useState<AccountItem[]>([]);
  const [search, setSearch] = useState("");
  const [rawOpen, setRawOpen] = useState(false);
  const [selectedLog, setSelectedLog] = useState<AuditLogRow | null>(null);
  const [error, setError] = useState<string | null>(null);

  const timeZone = useMemo(() => getSystemTimeZone(), []);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [cfg, logRes, accRes] = await Promise.all([
        api.configSummary(),
        api.auditLogs(80),
        api.listAccounts(),
      ]);
      setConfig(cfg);
      setLogs(logRes.logs);
      setAccounts(accRes.accounts);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const accountById = useMemo(() => {
    const map = new Map<number, AccountItem>();
    for (const a of accounts) map.set(a.id, a);
    return map;
  }, [accounts]);

  const decoratedLogs = useMemo(
    () =>
      logs.map((log) => ({
        log,
        timeText: formatLocalDateTime(log.created_at),
        actorText: formatActor(log.actor),
        actionText: formatAction(log.action),
        targetText: formatTarget(log, accountById),
        statusMeta: formatStatus(log.status),
        summaryText: formatAuditSummary(log),
      })),
    [logs, accountById],
  );

  const filteredLogs = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return decoratedLogs;
    return decoratedLogs.filter(
      (item) =>
        item.actorText.toLowerCase().includes(q) ||
        item.actionText.toLowerCase().includes(q) ||
        item.targetText.toLowerCase().includes(q) ||
        item.summaryText.toLowerCase().includes(q) ||
        item.timeText.toLowerCase().includes(q) ||
        item.log.action.toLowerCase().includes(q) ||
        item.log.target_id.toLowerCase().includes(q),
    );
  }, [decoratedLogs, search]);

  const writePolicySummary = useMemo(() => {
    const wp = config?.write_policy;
    if (!wp) return "—";
    const enabled = Boolean(wp.enabled);
    const maxApps = wp.max_apps_per_batch;
    const parts = [enabled ? "允许外部写入" : "默认只读保护"];
    if (maxApps !== undefined) parts.push(`单批上限 ${String(maxApps)} 个应用`);
    return parts.join(" · ");
  }, [config]);

  const toolsEngineSummary = useMemo(() => {
    const te = config?.tools_engine;
    if (!te) return "—";
    const apiOk = Boolean(te.api_base_url || te.api_base_url_configured);
    const cfgOk = Boolean(te.config_base_url || te.config_base_url_configured);
    const verifyOk = Boolean(te.verify_base_url || te.verify_base_url_configured);
    if (!apiOk && !cfgOk && !verifyOk) return "未配置接口地址";
    return `接口 ${apiOk ? "已配置" : "缺失"} · 配置 ${cfgOk ? "已配置" : "缺失"} · 验签 ${verifyOk ? "已配置" : "缺失"}`;
  }, [config]);

  const platformPolicyCount = useMemo(
    () => Object.keys(config?.platform_policies ?? {}).length,
    [config],
  );

  return (
    <div>
      {error && <Banner kind="err" text={error} onClose={() => setError(null)} />}

      <div className="kpi-grid">
        <KpiCard
          label="版本与数据库"
          value={`v${health?.version ?? "—"}`}
          compact
          sub={`SQLite 表数量：${health?.table_count ?? 0}`}
          icon={<LayersIcon size={16} />}
          tone="info"
        />
        <KpiCard
          label="密钥后端"
          value={health?.key_backend ?? "—"}
          compact
          sub="AES-256-GCM 信封加密"
          icon={<KeyIcon size={16} />}
          tone="ok"
        />
        <KpiCard
          label="外部写入开关"
          value={health?.write_enabled ? "已开启" : "只读保护"}
          compact
          sub="默认只读，执行期按需临时开启"
          icon={<ShieldIcon size={16} />}
          tone={health?.write_enabled ? "warn" : "active"}
        />
        <KpiCard
          label="内置静态控制台"
          value={health?.static_ui_ready ? "已打包就绪" : "未构建"}
          compact
          sub="运行时零 Node.js 依赖"
          icon={<ShieldIcon size={16} />}
          tone={health?.static_ui_ready ? "ok" : "warn"}
        />
      </div>

      {config && (
        <div className="card">
          <div className="card-header">
            <div className="card-title-group">
              <h2 className="card-title">当前运行时策略摘要</h2>
              <div className="card-desc">只读展示本地实例与外部模块策略 · 敏感字段已脱敏</div>
            </div>
            <button className="btn btn-sm" onClick={() => setRawOpen(true)} type="button">
              <EyeIcon size={16} />
              查看原始配置
            </button>
          </div>
          <div className="kv-grid">
            <div className="kv-item">
              <span className="kv-key">实例名称</span>
              <span className="kv-val mono">{config.instance_name || "—"}</span>
            </div>
            <div className="kv-item">
              <span className="kv-key">默认常规游戏账号组</span>
              <span className="kv-val mono">{config.default_regular_game_profile || "—"}</span>
            </div>
            <div className="kv-item">
              <span className="kv-key">写入保护策略</span>
              <span className="kv-val">{writePolicySummary}</span>
            </div>
            <div className="kv-item">
              <span className="kv-key">Tools Engine 接口状态</span>
              <span className="kv-val">{toolsEngineSummary}</span>
            </div>
            <div className="kv-item">
              <span className="kv-key">已配置平台默认策略</span>
              <span className="kv-val">{platformPolicyCount} 个平台</span>
            </div>
            <div className="kv-item">
              <span className="kv-key">需求表来源</span>
              <span className="kv-val">{config.feishu_demand_tables.length} 张</span>
            </div>
          </div>
        </div>
      )}

      <div className="card card-flush">
        <div className="card-header">
          <div className="card-title-group">
            <h2 className="card-title">审计日志（{filteredLogs.length} 条）</h2>
            <div className="card-desc">
              按当前系统时区显示 · {timeZone} · 敏感字段自动脱敏
            </div>
          </div>
          <div className="toolbar-group">
            <SearchInput
              value={search}
              onChange={setSearch}
              placeholder="搜索来源、操作、对象或详情…"
            />
            <button className="btn btn-sm" onClick={() => void load()} type="button">
              <RefreshIcon size={16} />
              刷新
            </button>
          </div>
        </div>
        <div className="table-wrap">
          <table className="audit-table">
            <thead>
              <tr>
                <th style={{ width: 184 }}>时间</th>
                <th style={{ width: 112 }}>操作来源</th>
                <th style={{ width: 152 }}>操作</th>
                <th style={{ width: 224 }}>操作对象</th>
                <th style={{ width: 96 }}>状态</th>
                <th>操作说明</th>
                <th style={{ width: 96, textAlign: "right" }}>详情</th>
              </tr>
            </thead>
            <tbody>
              {filteredLogs.length === 0 ? (
                <tr>
                  <td colSpan={7} className="empty-state">
                    暂无审计记录。
                  </td>
                </tr>
              ) : (
                filteredLogs.map((item) => (
                  <tr key={item.log.id}>
                    <td className="mono muted audit-time">{item.timeText}</td>
                    <td>{item.actorText}</td>
                    <td style={{ fontWeight: 600 }}>{item.actionText}</td>
                    <td className="secondary">{item.targetText}</td>
                    <td>
                      <StatusPill tone={item.statusMeta.tone} dot>
                        {item.statusMeta.label}
                      </StatusPill>
                    </td>
                    <td className="audit-summary">{item.summaryText}</td>
                    <td style={{ textAlign: "right" }}>
                      <button
                        className="action-link action-link-muted"
                        onClick={() => setSelectedLog(item.log)}
                        type="button"
                      >
                        查看原始
                      </button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      <Drawer
        open={rawOpen}
        title="运行时策略原始配置"
        subtitle="已脱敏展示，仅用于只读核对。"
        wide
        onClose={() => setRawOpen(false)}
        footer={
          <>
            {config && <CopyButton text={JSON.stringify(config, null, 2)} label="复制 JSON" />}
            <button className="btn btn-primary" onClick={() => setRawOpen(false)} type="button">
              关闭
            </button>
          </>
        }
      >
        {config && (
          <pre className="json-box" style={{ maxHeight: "74vh" }}>
            {JSON.stringify(config, null, 2)}
          </pre>
        )}
      </Drawer>

      <Drawer
        open={selectedLog !== null}
        title={selectedLog ? `审计记录 #${selectedLog.id} · ${formatAction(selectedLog.action)}` : "审计记录详情"}
        subtitle={
          selectedLog
            ? `${formatLocalDateTime(selectedLog.created_at)} · ${timeZone} · ${formatActor(selectedLog.actor)}`
            : undefined
        }
        onClose={() => setSelectedLog(null)}
        footer={
          <>
            {selectedLog && (
              <CopyButton text={JSON.stringify(selectedLog, null, 2)} label="复制 JSON" />
            )}
            <button className="btn btn-primary" onClick={() => setSelectedLog(null)} type="button">
              关闭
            </button>
          </>
        }
      >
        {selectedLog && (
          <div className="form-stack">
            <div className="kv-grid">
              <div className="kv-item">
                <span className="kv-key">操作对象</span>
                <span className="kv-val">{formatTarget(selectedLog, accountById)}</span>
              </div>
              <div className="kv-item">
                <span className="kv-key">执行状态</span>
                <span className="kv-val">
                  <StatusPill tone={formatStatus(selectedLog.status).tone} dot>
                    {formatStatus(selectedLog.status).label}
                  </StatusPill>
                </span>
              </div>
            </div>
            <div className="sub-card">
              <div className="sub-card-title">操作说明</div>
              <div>{formatAuditSummary(selectedLog)}</div>
            </div>
            <div className="field">
              <label>原始脱敏记录</label>
              <pre className="json-box">{JSON.stringify(selectedLog.detail, null, 2)}</pre>
            </div>
          </div>
        )}
      </Drawer>
    </div>
  );
}
