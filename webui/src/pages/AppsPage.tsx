import { useCallback, useEffect, useMemo, useState } from "react";
import { api, AppAsset, AppRecord } from "../api";
import {
  AppsIcon,
  Banner,
  CopyButton,
  Drawer,
  EyeIcon,
  KpiCard,
  LayersIcon,
  PillTone,
  RefreshIcon,
  SearchInput,
  ShieldIcon,
  StatusPill,
} from "../components/Ui";

const LAYER_FILTERS = [
  { key: "", label: "全部层级" },
  { key: "l1_app", label: "L1 应用" },
  { key: "l2_unit", label: "L2 聚合单元" },
  { key: "l3_source", label: "L3 三方广告位" },
];

const CATEGORY_META: Record<string, { label: string; tone: PillTone; desc: string }> = {
  regular_game: {
    label: "常规游戏",
    tone: "info",
    desc: "NGB-H5",
  },
  reward_game: {
    label: "网赚游戏",
    tone: "warn",
    desc: "WZB",
  },
  pdf: {
    label: "PDF",
    tone: "active",
    desc: "NGB-PDF",
  },
  qr: {
    label: "QR",
    tone: "active",
    desc: "NGB-QR",
  },
  wallpaper: {
    label: "壁纸",
    tone: "active",
    desc: "NGB-Wallpaper",
  },
  download: {
    label: "下载",
    tone: "active",
    desc: "NGB-download",
  },
  utility: {
    label: "通用工具",
    tone: "neutral",
    desc: "其他工具",
  },
};

const LEGEND_CATEGORIES = [
  "regular_game",
  "reward_game",
  "pdf",
  "qr",
  "wallpaper",
  "download",
] as const;

export default function AppsPage() {
  const [apps, setApps] = useState<AppRecord[]>([]);
  const [includeDelisted, setIncludeDelisted] = useState(true);
  const [filterCategory, setFilterCategory] = useState("");
  const [search, setSearch] = useState("");
  const [checkingGp, setCheckingGp] = useState(false);
  const [selectedApp, setSelectedApp] = useState<AppRecord | null>(null);
  const [assets, setAssets] = useState<AppAsset[]>([]);
  const [assetLayer, setAssetLayer] = useState("");
  const [assetPlatform, setAssetPlatform] = useState("");
  const [assetSearch, setAssetSearch] = useState("");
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
        text: `已将 ${app.package_name} 标记为${!app.is_delisted ? "GP 已下架" : "正常上架"}。`,
      });
      await load();
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleCheckGp = async () => {
    setMsg(null);
    setCheckingGp(true);
    try {
      const res = await api.checkGpStatus();
      setMsg({
        kind: "ok",
        text: `已核验 ${res.checked} 个应用：正常上架 ${res.live} 个、GP 已下架 ${res.delisted} 个、待复核 ${res.needs_review.length} 个。`,
      });
      await load();
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    } finally {
      setCheckingGp(false);
    }
  };

  const inspectAssets = async (app: AppRecord) => {
    setSelectedApp(app);
    setAssetLayer("");
    setAssetPlatform("");
    setAssetSearch("");
    try {
      const res = await api.appAssets(app.package_name);
      setAssets(res.assets);
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  };

  const filteredApps = useMemo(() => {
    const q = search.trim().toLowerCase();
    return apps.filter((a) => {
      if (filterCategory === "__empty__" && a.category) return false;
      if (filterCategory && filterCategory !== "__empty__" && a.category !== filterCategory) {
        return false;
      }
      if (!q) return true;
      const catLabel = CATEGORY_META[a.category]?.label ?? "";
      return (
        (a.internal_code || "").toLowerCase().includes(q) ||
        (a.product_id || "").toLowerCase().includes(q) ||
        (a.app_name || "").toLowerCase().includes(q) ||
        a.package_name.toLowerCase().includes(q) ||
        catLabel.toLowerCase().includes(q)
      );
    });
  }, [apps, filterCategory, search]);

  const activeCount = useMemo(() => apps.filter((a) => !a.is_delisted).length, [apps]);
  const delistedCount = apps.length - activeCount;
  const totalAssets = useMemo(() => apps.reduce((sum, a) => sum + (a.asset_count ?? 0), 0), [apps]);

  const assetPlatforms = useMemo(
    () => Array.from(new Set(assets.map((x) => x.platform))).sort(),
    [assets],
  );

  const filteredAssets = useMemo(() => {
    const q = assetSearch.trim().toLowerCase();
    return assets.filter((x) => {
      if (assetLayer && x.asset_layer !== assetLayer) return false;
      if (assetPlatform && x.platform !== assetPlatform) return false;
      if (!q) return true;
      return (
        x.external_id.toLowerCase().includes(q) ||
        (x.asset_role || "").toLowerCase().includes(q) ||
        x.platform.toLowerCase().includes(q)
      );
    });
  }, [assets, assetLayer, assetPlatform, assetSearch]);

  return (
    <div>
      {msg && <Banner kind={msg.kind} text={msg.text} onClose={() => setMsg(null)} />}

      <div className="kpi-grid">
        <KpiCard
          label="总登记应用"
          value={apps.length}
          sub="运行自动同步维护"
          icon={<AppsIcon size={16} />}
          tone="info"
        />
        <KpiCard
          label="正常上架"
          value={activeCount}
          sub="可正常执行聚合配置"
          icon={<ShieldIcon size={16} />}
          tone="ok"
        />
        <KpiCard
          label="GP 已下架"
          value={delistedCount}
          sub="保留历史资产供只读追溯"
          icon={<ShieldIcon size={16} />}
          tone={delistedCount > 0 ? "warn" : undefined}
        />
        <KpiCard
          label="总平台资产数"
          value={totalAssets.toLocaleString()}
          sub="涵盖 L1 / L2 / L3 全层级"
          icon={<LayersIcon size={16} />}
          tone="active"
        />
      </div>

      <div className="card card-flush">
        <div className="card-header">
          <div className="toolbar-group">
            <SearchInput
              value={search}
              onChange={setSearch}
              placeholder="搜索内部代号、产品 ID、应用名或包名…"
            />
            <select
              value={filterCategory}
              onChange={(e) => setFilterCategory(e.target.value)}
              aria-label="按品类筛选"
            >
              <option value="">全部品类</option>
              <option value="regular_game">常规游戏</option>
              <option value="reward_game">网赚游戏</option>
              <option value="pdf">PDF</option>
              <option value="qr">QR</option>
              <option value="wallpaper">壁纸</option>
              <option value="download">下载</option>
              <option value="__empty__">未分类</option>
            </select>
            <label className="check-pill">
              <input
                type="checkbox"
                checked={includeDelisted}
                onChange={(e) => setIncludeDelisted(e.target.checked)}
              />
              显示已下架应用
            </label>
          </div>
          <div className="toolbar-group">
            <button
              className="btn btn-sm"
              disabled={checkingGp}
              onClick={() => void handleCheckGp()}
              type="button"
            >
              <ShieldIcon size={16} />
              {checkingGp ? "核验中…" : "核验 GP 状态"}
            </button>
            <button className="btn btn-sm" onClick={() => void load()} type="button">
              <RefreshIcon size={16} />
              刷新
            </button>
          </div>
        </div>

        <div className="category-legend" aria-label="品类说明">
          <span className="category-legend-title">品类说明：</span>
          {LEGEND_CATEGORIES.map((key) => {
            const meta = CATEGORY_META[key];
            return (
              <span key={key} className="category-legend-item">
                <StatusPill tone={meta.tone}>{meta.label}</StatusPill>
                <span className="muted">{meta.desc}</span>
              </span>
            );
          })}
        </div>

        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>内部代号</th>
                <th>产品 ID</th>
                <th>应用名</th>
                <th>包名</th>
                <th>品类</th>
                <th>资产数</th>
                <th>状态</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {filteredApps.length === 0 ? (
                <tr>
                  <td colSpan={8} className="empty-state">
                    暂无匹配应用记录（执行配置时会自动同步登记）。
                  </td>
                </tr>
              ) : (
                filteredApps.map((a) => {
                  const cat = CATEGORY_META[a.category];
                  return (
                    <tr key={a.id}>
                      <td className="mono secondary">
                        {a.internal_code ? (
                          <span className="cell-id">
                            <span className="cell-ellipsis" title={a.internal_code}>
                              {a.internal_code}
                            </span>
                            <CopyButton text={a.internal_code} />
                          </span>
                        ) : (
                          <span className="muted">—</span>
                        )}
                      </td>
                      <td className="mono">
                        {a.product_id ? (
                          <span className="cell-id">
                            {a.product_id}
                            <CopyButton text={a.product_id} />
                          </span>
                        ) : (
                          <span className="muted">—</span>
                        )}
                      </td>
                      <td style={{ fontWeight: 550 }}>
                        {a.app_name ? (
                          <span className="cell-id">
                            <span className="cell-ellipsis" title={a.app_name}>
                              {a.app_name}
                            </span>
                            <CopyButton text={a.app_name} />
                          </span>
                        ) : (
                          <span className="muted">—</span>
                        )}
                      </td>
                      <td className="mono">
                        <span className="cell-id">
                          <span className="cell-ellipsis" title={a.package_name}>
                            {a.package_name}
                          </span>
                          <CopyButton text={a.package_name} />
                        </span>
                      </td>
                      <td>
                        <StatusPill tone={cat?.tone ?? "neutral"}>
                          {cat?.label ?? "未分类"}
                        </StatusPill>
                      </td>
                      <td className="mono">{a.asset_count ?? 0}</td>
                      <td>
                        <StatusPill tone={a.is_delisted ? "err" : "ok"} dot>
                          {a.is_delisted ? "GP 已下架" : "正常上架"}
                        </StatusPill>
                      </td>
                      <td>
                        <div className="row-actions">
                          <button className="btn btn-sm" onClick={() => void inspectAssets(a)} type="button">
                            <EyeIcon size={16} />
                            查看资产
                          </button>
                          {!a.is_delisted && (
                            <button className="btn btn-sm" onClick={() => void handleToggle(a)} type="button">
                              标记下架
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      <Drawer
        open={selectedApp !== null}
        title={selectedApp ? `${selectedApp.app_name || selectedApp.package_name} · 平台资产` : "平台资产"}
        subtitle={
          selectedApp
            ? `${selectedApp.package_name} · 产品 ID ${selectedApp.product_id || "—"} · 共 ${assets.length} 项`
            : undefined
        }
        wide
        onClose={() => setSelectedApp(null)}
        footer={
          <button className="btn btn-primary" onClick={() => setSelectedApp(null)} type="button">
            关闭
          </button>
        }
      >
        <div className="form-stack">
          <div className="toolbar" style={{ marginBottom: 0 }}>
            <div className="tabs">
              {LAYER_FILTERS.map((lf) => (
                <button
                  key={lf.key}
                  className={`tab-btn ${assetLayer === lf.key ? "active" : ""}`}
                  onClick={() => setAssetLayer(lf.key)}
                  type="button"
                >
                  {lf.label}
                </button>
              ))}
            </div>

            <div className="toolbar-group">
              <select value={assetPlatform} onChange={(e) => setAssetPlatform(e.target.value)}>
                <option value="">全部平台</option>
                {assetPlatforms.map((p) => (
                  <option key={p} value={p}>{p}</option>
                ))}
              </select>
              <SearchInput value={assetSearch} onChange={setAssetSearch} placeholder="搜索角色或 ID…" />
            </div>
          </div>

          <div className="table-wrap" style={{ border: "1px solid var(--border-subtle)", borderRadius: "var(--radius-sm)" }}>
            <table>
              <thead>
                <tr>
                  <th>层级</th>
                  <th>平台</th>
                  <th>角色</th>
                  <th>外部 ID</th>
                  <th>广告格式</th>
                  <th>状态</th>
                </tr>
              </thead>
              <tbody>
                {filteredAssets.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="empty-state">当前筛选条件下暂无资产。</td>
                  </tr>
                ) : (
                  filteredAssets.map((x) => (
                    <tr key={x.id}>
                      <td className="mono">{x.asset_layer}</td>
                      <td>
                        <StatusPill tone="info">{x.platform}</StatusPill>
                      </td>
                      <td className="mono">{x.asset_role || "—"}</td>
                      <td className="mono">
                        <span className="cell-id">
                          <span className="cell-ellipsis" title={x.external_id}>{x.external_id}</span>
                          <CopyButton text={x.external_id} />
                        </span>
                      </td>
                      <td className="mono secondary">{x.ad_format || "—"}</td>
                      <td>
                        <StatusPill tone={x.status === "active" || x.status === "created" ? "ok" : "neutral"} dot>
                          {x.status}
                        </StatusPill>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      </Drawer>
    </div>
  );
}
