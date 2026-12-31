import { useCallback, useEffect, useState } from "react";
import { api, ChangeBatch, ChangeItem, MonetyOverview, MonitorProfile } from "../api";

export default function MonetizationPage() {
  const [mode, setMode] = useState<"public_redacted" | "internal">("public_redacted");
  const [overview, setOverview] = useState<MonetyOverview | null>(null);
  const [monitors, setMonitors] = useState<MonitorProfile[]>([]);
  const [batches, setBatches] = useState<ChangeBatch[]>([]);
  const [medFilter, setMedFilter] = useState("");
  const [adxScope, setAdxScope] = useState<"include_all" | "exclude_adx" | "adx_only">("exclude_adx");
  const [selectedBatch, setSelectedBatch] = useState<number | null>(null);
  const [items, setItems] = useState<ChangeItem[]>([]);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [ov, mon, ch] = await Promise.all([
        api.monetyOverview(mode),
        api.monetyMonitors(mode, medFilter),
        api.monetyChanges(mode, "", 40),
      ]);
      setOverview(ov);
      setMonitors(mon.monitors);
      setBatches(ch.batches);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [mode, medFilter]);

  useEffect(() => {
    void load();
  }, [load]);

  const openBatch = async (batchId: number) => {
    setSelectedBatch(batchId);
    try {
      const res = await api.monetyChangeItems(batchId, mode, adxScope);
      setItems(res.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div>
      {error && <div className="banner banner-err">{error}</div>}

      <div className="card" style={{ padding: "12px 16px" }}>
        <div className="row-actions" style={{ alignItems: "center", justifyContent: "space-between" }}>
          <div className="row-actions" style={{ alignItems: "center" }}>
            <span className="muted">输出模式：</span>
            <button
              className={`tab-btn ${mode === "public_redacted" ? "active" : ""}`}
              onClick={() => setMode("public_redacted")}
              type="button"
            >
              公开脱敏（public_redacted）
            </button>
            <button
              className={`tab-btn ${mode === "internal" ? "active" : ""}`}
              onClick={() => setMode("internal")}
              type="button"
            >
              内部明细（internal）
            </button>
          </div>
          <div className="row-actions" style={{ alignItems: "center" }}>
            <span className="muted">ADX 66 口径：</span>
            <select
              value={adxScope}
              onChange={(e) => setAdxScope(e.target.value as "include_all" | "exclude_adx" | "adx_only")}
            >
              <option value="exclude_adx">exclude_adx（日常监控默认）</option>
              <option value="include_all">include_all（全量分析）</option>
              <option value="adx_only">adx_only（仅 ADX 66）</option>
            </select>
          </div>
        </div>
      </div>

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">活跃监控配置</div>
          <div className="kpi-value">{overview?.monitor_count ?? 0}</div>
          <div className="kpi-sub">
            {overview && Object.entries(overview.by_mediation).map(([k, v]) => `${k}:${v}`).join(" · ") || "无"}
          </div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">变更归因批次</div>
          <div className="kpi-value">{overview?.ledger.batch_count ?? 0}</div>
          <div className="kpi-sub">覆盖 {overview?.ledger.distinct_apps ?? 0} 个应用</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">变更明细条目</div>
          <div className="kpi-value">{overview?.ledger.item_count ?? 0}</div>
          <div className="kpi-sub">只读链接 analytics.db</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">最近变更日期</div>
          <div className="kpi-value" style={{ fontSize: 18 }}>
            {overview?.ledger.latest_change_date_utc || "-"}
          </div>
          <div className="kpi-sub">模式：{overview?.output_mode ?? mode}</div>
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <h2 className="card-title">监控配置列表（{monitors.length}）</h2>
          <select value={medFilter} onChange={(e) => setMedFilter(e.target.value)}>
            <option value="">全部聚合</option>
            <option value="topon">TopOn</option>
            <option value="max">MAX</option>
            <option value="admob">AdMob</option>
          </select>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Slug</th>
                <th>应用</th>
                <th>聚合</th>
                <th>主要地区</th>
                <th>就绪状态</th>
                <th>时区 / 币种</th>
              </tr>
            </thead>
            <tbody>
              {monitors.length === 0 ? (
                <tr><td colSpan={6} className="empty-state">未检测到活跃监控 JSON（在 config/aumo.yaml 中配置 monety.monitors_dir）。</td></tr>
              ) : monitors.map((m) => (
                <tr key={m.slug}>
                  <td className="mono">{m.slug}</td>
                  <td>{m.app_name || m.package_name || "-"}</td>
                  <td><span className="badge badge-info">{m.mediation || "-"}</span></td>
                  <td className="mono muted">{m.main_regions.slice(0, 6).join(", ") || "-"}</td>
                  <td><span className="badge badge-muted">{m.readiness_status || "-"}</span></td>
                  <td className="mono muted">{m.timezone || "-"} / {m.currency || "-"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <h2 className="card-title">变更归因账本（最近 {batches.length} 批）</h2>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>批次</th>
                <th>日期（UTC）</th>
                <th>应用</th>
                <th>类别 / 渠道</th>
                <th>标题</th>
                <th>条目</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {batches.length === 0 ? (
                <tr><td colSpan={7} className="empty-state">暂无变更归因记录。</td></tr>
              ) : batches.map((b) => (
                <tr key={b.batch_id}>
                  <td className="mono">#{b.batch_id}</td>
                  <td className="mono">{b.change_date_utc || "-"}</td>
                  <td className="mono">{b.internal_code || b.package_name || "-"}</td>
                  <td>
                    <span className="badge badge-muted">{b.category || "-"}</span>{" "}
                    <span className="muted">{b.channel || ""}</span>
                  </td>
                  <td>{b.title || "-"}</td>
                  <td className="mono">{b.item_count}</td>
                  <td>
                    <button className="btn btn-sm" onClick={() => void openBatch(b.batch_id)} type="button">
                      查看明细
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {selectedBatch !== null && (
          <div style={{ marginTop: 14 }}>
            <div className="card-header">
              <h3 className="card-title">批次 #{selectedBatch} 明细（{items.length} 条 · {adxScope}）</h3>
              <button className="btn btn-sm" onClick={() => setSelectedBatch(null)} type="button">
                收起
              </button>
            </div>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>层级</th>
                    <th>广告位</th>
                    <th>网络</th>
                    <th>动作 / 字段</th>
                    <th>旧值 → 新值</th>
                  </tr>
                </thead>
                <tbody>
                  {items.slice(0, 100).map((it) => (
                    <tr key={it.item_id}>
                      <td className="mono">{it.scope_level || "-"}</td>
                      <td className="mono">{it.placement_name || "-"}</td>
                      <td>{it.network_name || "-"} {it.network_firm_id ? `(${it.network_firm_id})` : ""}</td>
                      <td className="mono">{it.action_type} · {it.field_name}</td>
                      <td className="mono muted">
                        {JSON.stringify(it.old_value)} → {JSON.stringify(it.new_value)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
