import { useCallback, useEffect, useState } from "react";
import { api, AppAsset, AppRecord } from "../api";

export default function AppsPage() {
  const [apps, setApps] = useState<AppRecord[]>([]);
  const [includeDelisted, setIncludeDelisted] = useState(true);
  const [selectedPkg, setSelectedPkg] = useState<string | null>(null);
  const [assets, setAssets] = useState<AppAsset[]>([]);
  const [msg, setMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  const load = useCallback(async () => {
    try {
      const res = await api.listApps(includeDelisted);
      setApps(res.apps);
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  }, [includeDelisted]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleToggle = async (app: AppRecord) => {
    setMsg(null);
    try {
      await api.toggleDelisted(app.package_name, !app.is_delisted);
      setMsg({
        kind: "ok",
        text: `已将 ${app.package_name} 标记为${!app.is_delisted ? "下架" : "恢复上架"}。`,
      });
      await load();
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  };

  const inspectAssets = async (pkg: string) => {
    setSelectedPkg(pkg);
    try {
      const res = await api.appAssets(pkg);
      setAssets(res.assets);
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  };

  return (
    <div>
      {msg && <div className={`banner ${msg.kind === "ok" ? "banner-ok" : "banner-err"}`}>{msg.text}</div>}

      <div className="card">
        <div className="card-header">
          <h2 className="card-title">已登记应用台账（{apps.length}）</h2>
          <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 13 }}>
            <input
              type="checkbox"
              checked={includeDelisted}
              onChange={(e) => setIncludeDelisted(e.target.checked)}
            />
            显示已下架应用
          </label>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>包名</th>
                <th>产品 ID</th>
                <th>内部代号</th>
                <th>名称</th>
                <th>品类</th>
                <th>资产数</th>
                <th>状态</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {apps.length === 0 ? (
                <tr><td colSpan={8} className="empty-state">暂无应用记录（新建运行会自动 upsert，无需手工预登记）。</td></tr>
              ) : apps.map((a) => (
                <tr key={a.id}>
                  <td className="mono">{a.package_name}</td>
                  <td className="mono">{a.product_id || "-"}</td>
                  <td className="mono">{a.internal_code || "-"}</td>
                  <td>{a.app_name || "-"}</td>
                  <td><span className="badge badge-info">{a.category || "-"}</span></td>
                  <td className="mono">{a.asset_count ?? 0}</td>
                  <td>
                    <span className={`badge ${a.is_delisted ? "badge-muted" : "badge-ok"}`}>
                      {a.is_delisted ? "已下架" : "正常"}
                    </span>
                  </td>
                  <td>
                    <div className="row-actions">
                      <button className="btn btn-sm" onClick={() => void inspectAssets(a.package_name)} type="button">
                        查看资产
                      </button>
                      <button className="btn btn-sm" onClick={() => void handleToggle(a)} type="button">
                        {a.is_delisted ? "恢复上架" : "标记下架"}
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {selectedPkg && (
        <div className="card">
          <div className="card-header">
            <h2 className="card-title">{selectedPkg} · 平台资产（{assets.length}）</h2>
            <button className="btn btn-sm" onClick={() => setSelectedPkg(null)} type="button">
              关闭
            </button>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>层级</th>
                  <th>平台</th>
                  <th>角色</th>
                  <th>外部 ID</th>
                  <th>广告格式</th>
                  <th>Mix Format</th>
                  <th>状态</th>
                </tr>
              </thead>
              <tbody>
                {assets.length === 0 ? (
                  <tr><td colSpan={7} className="empty-state">暂无 L1/L2/L3 资产。</td></tr>
                ) : assets.map((x) => (
                  <tr key={x.id}>
                    <td className="mono">{x.asset_layer}</td>
                    <td className="mono">{x.platform}</td>
                    <td className="mono">{x.asset_role || "-"}</td>
                    <td className="mono">{x.external_id}</td>
                    <td className="mono">{x.ad_format || "-"}</td>
                    <td className="mono">{x.mix_format}</td>
                    <td><span className="badge badge-muted">{x.status}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
