import { useEffect, useState } from "react";
import { api, SystemHealth, getStoredToken, setStoredToken } from "./api";
import AccountsPage from "./pages/AccountsPage";
import TemplatesPage from "./pages/TemplatesPage";
import MonetizationPage from "./pages/MonetizationPage";
import AppsPage from "./pages/AppsPage";
import SystemPage from "./pages/SystemPage";

type PageKey = "accounts" | "templates" | "monety" | "apps" | "system";

const PRIMARY_NAV: { key: PageKey; label: string; icon: string }[] = [
  { key: "accounts", label: "账号管理", icon: "🔑" },
  { key: "templates", label: "最小粒度模板中心", icon: "🧩" },
  { key: "monety", label: "变现监控", icon: "📊" },
];

const SECONDARY_NAV: { key: PageKey; label: string; icon: string }[] = [
  { key: "apps", label: "应用资产台账", icon: "📦" },
  { key: "system", label: "系统与审计日志", icon: "🛡" },
];

const PAGE_TITLES: Record<PageKey, string> = {
  accounts: "账号管理与多主体映射",
  templates: "5 层最小粒度模板中心",
  monety: "变现监控与变更归因",
  apps: "应用资产台账（只读 + 下架标记）",
  system: "系统状态与脱敏审计日志",
};

export default function App() {
  const [page, setPage] = useState<PageKey>("accounts");
  const [health, setHealth] = useState<SystemHealth | null>(null);
  const [tokenInput, setTokenInput] = useState<string>(getStoredToken());
  const [showTokenPrompt, setShowTokenPrompt] = useState(false);

  const loadHealth = async () => {
    try {
      const h = await api.health();
      setHealth(h);
      if (h.auth_required && !getStoredToken()) {
        setShowTokenPrompt(true);
      }
    } catch {
      setHealth(null);
    }
  };

  useEffect(() => {
    void loadHealth();
  }, []);

  const saveToken = () => {
    setStoredToken(tokenInput);
    setShowTokenPrompt(false);
    void loadHealth();
  };

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark">A2</div>
          <div>
            <div className="brand-title">AuMo v2</div>
            <div className="brand-sub">3+2 极简控制台</div>
          </div>
        </div>

        <div className="nav-section-label">核心控制台</div>
        {PRIMARY_NAV.map((item) => (
          <button
            key={item.key}
            className={`nav-btn ${page === item.key ? "active" : ""}`}
            onClick={() => setPage(item.key)}
            type="button"
          >
            <span>{item.icon}</span>
            <span>{item.label}</span>
          </button>
        ))}

        <div className="sidebar-footer">
          <div className="nav-section-label">辅助视图</div>
          {SECONDARY_NAV.map((item) => (
            <button
              key={item.key}
              className={`nav-btn ${page === item.key ? "active" : ""}`}
              onClick={() => setPage(item.key)}
              type="button"
            >
              <span>{item.icon}</span>
              <span>{item.label}</span>
            </button>
          ))}
        </div>
      </aside>

      <div className="main-area">
        <header className="topbar">
          <h1>{PAGE_TITLES[page]}</h1>
          <div className="topbar-meta">
            {health ? (
              <>
                <span className="badge badge-ok">
                  v{health.version} · {health.table_count} 表就绪
                </span>
                <span className={`badge ${health.write_enabled ? "badge-warn" : "badge-info"}`}>
                  {health.write_enabled ? "外部写入已开" : "只读保护"}
                </span>
                {health.auth_required && (
                  <button
                    className="btn btn-sm"
                    onClick={() => setShowTokenPrompt((v) => !v)}
                    type="button"
                  >
                    访问令牌
                  </button>
                )}
              </>
            ) : (
              <span className="badge badge-err">API 未连接</span>
            )}
          </div>
        </header>

        <main className="content">
          {showTokenPrompt && (
            <div className="card">
              <div className="card-header">
                <h2 className="card-title">共享服务访问令牌</h2>
              </div>
              <div className="row-actions">
                <input
                  type="password"
                  placeholder="输入 Bearer Token（仅存当前会话）"
                  value={tokenInput}
                  onChange={(e) => setTokenInput(e.target.value)}
                  style={{ minWidth: 280 }}
                />
                <button className="btn btn-primary" onClick={saveToken} type="button">
                  保存
                </button>
              </div>
            </div>
          )}

          {page === "accounts" && <AccountsPage />}
          {page === "templates" && <TemplatesPage />}
          {page === "monety" && <MonetizationPage />}
          {page === "apps" && <AppsPage />}
          {page === "system" && <SystemPage health={health} />}
        </main>
      </div>
    </div>
  );
}
