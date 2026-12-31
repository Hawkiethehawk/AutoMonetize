import { useEffect, useState } from "react";
import { api, AuditLogRow, ConfigSummary, SystemHealth } from "../api";

export default function SystemPage({ health }: { health: SystemHealth | null }) {
  const [config, setConfig] = useState<ConfigSummary | null>(null);
  const [logs, setLogs] = useState<AuditLogRow[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const load = async () => {
      try {
        const [cfg, logRes] = await Promise.all([api.configSummary(), api.auditLogs(60)]);
        setConfig(cfg);
        setLogs(logRes.logs);
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      }
    };
    void load();
  }, []);

  return (
    <div>
      {error && <div className="banner banner-err">{error}</div>}

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">版本与数据库</div>
          <div className="kpi-value" style={{ fontSize: 18 }}>
            v{health?.version ?? "-"}
          </div>
          <div className="kpi-sub">SQLite 表数量：{health?.table_count ?? 0}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">密钥后端</div>
          <div className="kpi-value" style={{ fontSize: 18 }}>
            {health?.key_backend ?? "-"}
          </div>
          <div className="kpi-sub">AES-256-GCM 信封加密</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">外部写入开关</div>
          <div className="kpi-value" style={{ fontSize: 18 }}>
            {health?.write_enabled ? "已开启" : "只读保护"}
          </div>
          <div className="kpi-sub">由 AUMO_WRITE_ENABLED 控制</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">内置静态控制台</div>
          <div className="kpi-value" style={{ fontSize: 18 }}>
            {health?.static_ui_ready ? "已打包就绪" : "未构建"}
          </div>
          <div className="kpi-sub">终端零 Node.js 依赖运行</div>
        </div>
      </div>

      {config && (
        <div className="card">
          <div className="card-header">
            <h2 className="card-title">当前运行时策略摘要（已脱敏）</h2>
          </div>
          <pre className="json-box">{JSON.stringify(config, null, 2)}</pre>
        </div>
      )}

      <div className="card">
        <div className="card-header">
          <h2 className="card-title">审计日志（最近 {logs.length} 条）</h2>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>时间</th>
                <th>操作者</th>
                <th>动作</th>
                <th>目标</th>
                <th>状态</th>
                <th>脱敏详情</th>
              </tr>
            </thead>
            <tbody>
              {logs.length === 0 ? (
                <tr><td colSpan={6} className="empty-state">暂无审计记录。</td></tr>
              ) : logs.map((l) => (
                <tr key={l.id}>
                  <td className="mono muted">{l.created_at}</td>
                  <td className="mono">{l.actor}</td>
                  <td className="mono">{l.action}</td>
                  <td className="mono">{l.target_type}:{l.target_id}</td>
                  <td><span className="badge badge-ok">{l.status}</span></td>
                  <td className="mono muted">{JSON.stringify(l.detail)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
