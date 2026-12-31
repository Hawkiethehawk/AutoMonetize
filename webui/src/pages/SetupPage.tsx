import { useCallback, useEffect, useState } from "react";
import { api, DemandTableEntry, SetupEditableConfig, SetupStatus } from "../api";
import {
  Banner,
  CheckIcon,
  CopyButton,
  KpiCard,
  LayersIcon,
  PlusIcon,
  RefreshIcon,
  ShieldIcon,
  StatusPill,
  TrashIcon,
} from "../components/Ui";

interface SetupPageProps {
  onNavigate: (page: "accounts" | "templates" | "system") => void;
}

interface TableRowState {
  key: string;
  app_token: string;
  table_id: string;
  view_id: string;
}

const CLI_SNIPPETS: { title: string; command: string }[] = [
  {
    title: "环境只读体检",
    command: ".\\.venv\\Scripts\\aumo.exe sys doctor --json",
  },
  {
    title: "查询账号与模板",
    command: ".\\.venv\\Scripts\\aumo.exe template list --json",
  },
  {
    title: "安装或校验技能（可选）",
    command: "Copy-Item -Recurse .\\skills\\aumo-ops $HOME\\.codex\\skills\\",
  },
  {
    title: "从飞书需求表生成执行计划",
    command:
      ".\\.venv\\Scripts\\aumo.exe run plan --from-feishu game --packages com.example.app --bundle max-v5-regular-game --json",
  },
  {
    title: "确认后执行并实时回读校验",
    command:
      ".\\.venv\\Scripts\\aumo.exe run execute --plan-id <plan_id> --wait 180 --verify --json",
  },
  {
    title: "启动或重启后台控制台",
    command: ".\\.venv\\Scripts\\aumo.exe restart",
  },
];

function rowsFromRecord(tables: Record<string, DemandTableEntry>): TableRowState[] {
  return Object.entries(tables).map(([key, val]) => ({
    key,
    app_token: val.app_token ?? "",
    table_id: val.table_id ?? "",
    view_id: val.view_id ?? "",
  }));
}

function recordFromRows(rows: TableRowState[]): Record<string, DemandTableEntry> {
  const out: Record<string, DemandTableEntry> = {};
  for (const row of rows) {
    const key = row.key.trim();
    if (!key) continue;
    out[key] = {
      app_token: row.app_token.trim(),
      table_id: row.table_id.trim(),
      view_id: row.view_id.trim(),
    };
  }
  return out;
}

export default function SetupPage({ onNavigate }: SetupPageProps) {
  const [status, setStatus] = useState<SetupStatus | null>(null);
  const [form, setForm] = useState<SetupEditableConfig | null>(null);
  const [tableRows, setTableRows] = useState<TableRowState[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [importing, setImporting] = useState(false);
  const [notice, setNotice] = useState<{ tone: "ok" | "err"; text: string } | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setNotice(null);
    try {
      const data = await api.setupStatus();
      setStatus(data);
      setForm(data.editable_config);
      setTableRows(rowsFromRecord(data.editable_config.feishu_demand_tables));
    } catch (err) {
      setNotice({ tone: "err", text: err instanceof Error ? err.message : String(err) });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const handleSaveConfig = async () => {
    if (!form) return;
    setSaving(true);
    setNotice(null);
    try {
      await api.saveSetupConfig({
        ...form,
        feishu_demand_tables: recordFromRows(tableRows),
      });
      const updated = await api.setupStatus();
      setStatus(updated);
      setForm(updated.editable_config);
      setTableRows(rowsFromRecord(updated.editable_config.feishu_demand_tables));
      setNotice({ tone: "ok", text: `已保存核心配置到 ${updated.config_path}。` });
    } catch (err) {
      setNotice({ tone: "err", text: err instanceof Error ? err.message : String(err) });
    } finally {
      setSaving(false);
    }
  };

  const handleImportExamples = async () => {
    setImporting(true);
    setNotice(null);
    try {
      const res = await api.importExampleTemplates();
      const updated = await api.setupStatus();
      setStatus(updated);
      setNotice({
        tone: "ok",
        text: `已导入 ${res.imported_atoms_count} 个原子模板与 ${res.imported_bundles_count} 套组合蓝图。`,
      });
    } catch (err) {
      setNotice({ tone: "err", text: err instanceof Error ? err.message : String(err) });
    } finally {
      setImporting(false);
    }
  };

  const addTableRow = () => {
    setTableRows((prev) => [...prev, { key: "", app_token: "", table_id: "", view_id: "" }]);
  };

  const updateTableRow = (index: number, field: keyof TableRowState, value: string) => {
    setTableRows((prev) =>
      prev.map((row, i) => (i === index ? { ...row, [field]: value } : row)),
    );
  };

  const removeTableRow = (index: number) => {
    setTableRows((prev) => prev.filter((_, i) => i !== index));
  };

  const completedRequired = status
    ? status.steps.filter((s) => s.required && s.status === "ok").length
    : 0;
  const totalRequired = status ? status.steps.filter((s) => s.required).length : 4;

  if (loading && !status) {
    return (
      <div className="card">
        <div className="muted">正在检测本地部署状态…</div>
      </div>
    );
  }

  return (
    <div>
      {notice && (
        <Banner kind={notice.tone} text={notice.text} onClose={() => setNotice(null)} />
      )}

      {status && (
        <div className="kpi-grid">
          <KpiCard
            label="部署就绪状态"
            value={status.ready_for_production ? "可投入使用" : `${completedRequired} / ${totalRequired}`}
            sub={status.ready_for_production ? "4 项核心配置均已完成" : "尚有必选部署项待补齐"}
            tone={status.ready_for_production ? "ok" : "warn"}
            icon={<ShieldIcon size={16} />}
            compact
          />
          <KpiCard
            label="外部写入开关"
            value={status.write_enabled ? "已开启" : "只读保护"}
            sub="仅由 .env 中写入策略变量控制"
            tone={status.write_enabled ? "warn" : "active"}
            icon={<ShieldIcon size={16} />}
            compact
          />
          <KpiCard
            label="账号与凭据"
            value={`${status.counts.accounts_with_secrets} / ${status.counts.accounts}`}
            sub={`已存凭据账号 / 总账号 · 应用 ${status.counts.apps} 个`}
            tone={status.counts.accounts_with_secrets > 0 ? "ok" : "warn"}
            icon={<LayersIcon size={16} />}
            compact
          />
          <KpiCard
            label="账号组与模板"
            value={`${status.counts.profiles} / ${status.counts.atoms}`}
            sub={`L1 账号组 / 原子模板 · 蓝图 ${status.counts.bundles} 套`}
            tone={status.counts.profiles > 0 && status.counts.atoms > 0 ? "ok" : "warn"}
            icon={<LayersIcon size={16} />}
            compact
          />
        </div>
      )}

      {status && (
        <div className="card card-flush">
          <div className="card-header">
            <div className="card-title-group">
              <h2 className="card-title">五步最小部署清单</h2>
              <div className="card-desc">从拉取仓库到正式投入使用，至少需要完成以下 4 项必选配置与 1 项可选联动。</div>
            </div>
            <button className="btn btn-sm" onClick={() => void load()} type="button">
              <RefreshIcon size={14} />
              <span>重新检测</span>
            </button>
          </div>
          <div className="setup-steps">
            {status.steps.map((step) => (
              <div className="setup-step-row" key={step.key}>
                <div className={`setup-step-index tone-${step.status}`}>
                  {step.status === "ok" ? <CheckIcon size={14} /> : step.index}
                </div>
                <div className="setup-step-body">
                  <div className="setup-step-head">
                    <span className="setup-step-title">{step.title}</span>
                    <StatusPill
                      tone={step.status === "ok" ? "ok" : step.required ? "warn" : "neutral"}
                      dot
                    >
                      {step.status === "ok"
                        ? "已就绪"
                        : step.required
                          ? "待配置"
                          : "可选"}
                    </StatusPill>
                  </div>
                  <div className="setup-step-summary">{step.summary}</div>
                  <div className="setup-step-detail">{step.detail}</div>
                </div>
                <div className="setup-step-actions">
                  {step.key === "accounts" && (
                    <button
                      className="btn btn-sm btn-primary"
                      onClick={() => onNavigate("accounts")}
                      type="button"
                    >
                      前往账号管理
                    </button>
                  )}
                  {step.key === "templates" && (
                    <>
                      {status.example_templates.length > 0 && (
                        <button
                          className="btn btn-sm btn-primary"
                          onClick={() => void handleImportExamples()}
                          disabled={importing}
                          type="button"
                        >
                          {importing ? "导入中…" : "一键导入示例模板"}
                        </button>
                      )}
                      <button
                        className="btn btn-sm"
                        onClick={() => onNavigate("templates")}
                        type="button"
                      >
                        前往模板中心
                      </button>
                    </>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {form && status && (
        <div className="card">
          <div className="card-header">
            <div className="card-title-group">
              <h2 className="card-title">核心配置编辑</h2>
              <div className="card-desc">
                仅编辑非敏感项并原子写回 {status.config_path}；凭据与外部写入开关请通过「账号管理」与 .env 维护。
              </div>
            </div>
            <button
              className="btn btn-primary"
              onClick={() => void handleSaveConfig()}
              disabled={saving}
              type="button"
            >
              {saving ? "保存中…" : "保存核心配置"}
            </button>
          </div>

          <div className="setup-form-grid">
            <div className="field">
              <label>实例名称</label>
              <input
                type="text"
                value={form.instance_name}
                onChange={(e) => setForm({ ...form, instance_name: e.target.value })}
                placeholder="例如：company-aumo"
              />
            </div>
            <div className="field">
              <label>常规游戏默认账号组标识</label>
              <input
                type="text"
                value={form.default_regular_game_profile}
                onChange={(e) =>
                  setForm({ ...form, default_regular_game_profile: e.target.value })
                }
                placeholder="例如：regular-game-default"
              />
            </div>
            <div className="field">
              <label>Tools Engine API 地址</label>
              <input
                type="text"
                value={form.tools_api_base_url}
                onChange={(e) => setForm({ ...form, tools_api_base_url: e.target.value })}
                placeholder="https://tools-api.example.com"
              />
            </div>
            <div className="field">
              <label>Tools Engine 配置地址</label>
              <input
                type="text"
                value={form.tools_config_base_url}
                onChange={(e) => setForm({ ...form, tools_config_base_url: e.target.value })}
                placeholder="https://tools-config.example.com"
              />
            </div>
            <div className="field">
              <label>Tools Engine 校验地址（可选）</label>
              <input
                type="text"
                value={form.tools_verify_base_url}
                onChange={(e) => setForm({ ...form, tools_verify_base_url: e.target.value })}
                placeholder="https://tools-verify.example.com"
              />
            </div>
            <div className="field">
              <label>飞书开放平台地址（可选）</label>
              <input
                type="text"
                value={form.feishu_base_url}
                onChange={(e) => setForm({ ...form, feishu_base_url: e.target.value })}
                placeholder="https://open.feishu.cn"
              />
            </div>
          </div>

          <div className="setup-subsection">
            <div className="setup-subhead">
              <div>
                <div className="setup-subtitle">飞书只读需求表（支持多品类多表）</div>
                <div className="muted">键名如 game、tool，供命令行按表名只读拉取待创建应用清单。</div>
              </div>
              <button className="btn btn-sm" onClick={addTableRow} type="button">
                <PlusIcon size={14} />
                <span>添加需求表</span>
              </button>
            </div>
            {tableRows.length === 0 ? (
              <div className="setup-empty">暂未配置需求表，可点击右上角「添加需求表」。</div>
            ) : (
              <div className="setup-table-list">
                {tableRows.map((row, index) => (
                  <div className="setup-table-row" key={`feishu-row-${index}`}>
                    <input
                      type="text"
                      value={row.key}
                      onChange={(e) => updateTableRow(index, "key", e.target.value)}
                      placeholder="别名，如 game"
                    />
                    <input
                      type="text"
                      value={row.app_token}
                      onChange={(e) => updateTableRow(index, "app_token", e.target.value)}
                      placeholder="app_token"
                    />
                    <input
                      type="text"
                      value={row.table_id}
                      onChange={(e) => updateTableRow(index, "table_id", e.target.value)}
                      placeholder="table_id"
                    />
                    <input
                      type="text"
                      value={row.view_id}
                      onChange={(e) => updateTableRow(index, "view_id", e.target.value)}
                      placeholder="view_id（可选）"
                    />
                    <button
                      className="btn btn-sm btn-danger"
                      onClick={() => removeTableRow(index)}
                      type="button"
                      title="移除此需求表"
                      aria-label="移除此需求表"
                    >
                      <TrashIcon size={14} />
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="setup-subsection">
            <div className="setup-subtitle">平台通道策略</div>
            <div className="setup-policy-row">
              <label className="setup-check">
                <input
                  type="checkbox"
                  checked={form.admob_allow_browser}
                  onChange={(e) => setForm({ ...form, admob_allow_browser: e.target.checked })}
                />
                <span>允许 AdMob 浏览器回退（默认关闭，仅走 API）</span>
              </label>
              <label className="setup-check">
                <input
                  type="checkbox"
                  checked={form.bigo_allow_api_app_create}
                  onChange={(e) =>
                    setForm({ ...form, bigo_allow_api_app_create: e.target.checked })
                  }
                />
                <span>允许 BIGO API 建应用（默认关闭，强制门户 GP 导入）</span>
              </label>
              <div className="setup-inline-select">
                <span>Pangle 广告位模式</span>
                <select
                  value={form.pangle_l2_mode}
                  onChange={(e) =>
                    setForm({
                      ...form,
                      pangle_l2_mode: e.target.value === "api" ? "api" : "browser",
                    })
                  }
                >
                  <option value="browser">浏览器自动化</option>
                  <option value="api">API 接口</option>
                </select>
              </div>
            </div>
          </div>
        </div>
      )}

      {status && (
        <div className="setup-two-col">
          <div className="card">
            <div className="card-header">
              <div className="card-title-group">
                <h2 className="card-title">本地联动与技能检测</h2>
                <div className="card-desc">只读检查 Tools 会话、飞书 CLI 与代理技能安装状态。</div>
              </div>
            </div>
            <div className="setup-status-list">
              <div className="setup-status-item">
                <span>环境变量文件 .env</span>
                <StatusPill tone={status.env_file_exists ? "ok" : "warn"} dot>
                  {status.env_file_exists ? "已存在" : "未创建"}
                </StatusPill>
              </div>
              <div className="setup-status-item">
                <span>Tools Engine 登录会话</span>
                <StatusPill tone={status.tools_engine.session_exists ? "ok" : "neutral"} dot>
                  {status.tools_engine.session_exists ? "已保存" : "待登录"}
                </StatusPill>
              </div>
              <div className="setup-status-item">
                <span>本机 lark-cli 只读兜底</span>
                <StatusPill tone={status.feishu.lark_cli_available ? "ok" : "neutral"} dot>
                  {status.feishu.lark_cli_available ? "已检测到" : "未安装"}
                </StatusPill>
              </div>
              <div className="setup-status-item">
                <span>技能 aumo-ops</span>
                <StatusPill tone={status.skills.aumo_ops_installed ? "ok" : "neutral"} dot>
                  {status.skills.aumo_ops_installed ? "已安装" : "未检测到"}
                </StatusPill>
              </div>
              <div className="setup-status-item">
                <span>技能 aumo-monitor</span>
                <StatusPill tone={status.skills.aumo_monitor_installed ? "ok" : "neutral"} dot>
                  {status.skills.aumo_monitor_installed ? "已安装" : "未检测到"}
                </StatusPill>
              </div>
            </div>
            <div className="setup-footer-links">
              <button className="btn btn-sm" onClick={() => onNavigate("system")} type="button">
                查看系统与审计日志
              </button>
            </div>
          </div>

          <div className="card">
            <div className="card-header">
              <div className="card-title-group">
                <h2 className="card-title">常用命令行速查</h2>
                <div className="card-desc">复制后在项目根目录终端执行。</div>
              </div>
            </div>
            <div className="setup-cmd-list">
              {CLI_SNIPPETS.map((item) => (
                <div className="setup-cmd-item" key={item.title}>
                  <div className="setup-cmd-head">
                    <span>{item.title}</span>
                    <CopyButton text={item.command} label="复制" />
                  </div>
                  <code className="setup-cmd-code">{item.command}</code>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
