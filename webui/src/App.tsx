import { useCallback, useEffect, useRef, useState } from "react";
import { api, SystemHealth, getStoredToken, setStoredToken } from "./api";
import {
  BrandLogoIcon,
  Drawer,
  MoonIcon,
  RefreshIcon,
  StatusPill,
  SunIcon,
} from "./components/Ui";
import AccountsPage from "./pages/AccountsPage";
import TemplatesPage from "./pages/TemplatesPage";
import AppsPage from "./pages/AppsPage";
import SystemPage from "./pages/SystemPage";
import SetupPage from "./pages/SetupPage";

type PageKey = "accounts" | "templates" | "apps" | "setup" | "system";
type ThemeMode = "light" | "dark";

const PRIMARY_NAV: { key: PageKey; label: string }[] = [
  { key: "accounts", label: "账号管理" },
  { key: "templates", label: "模板管理中心" },
];

const SECONDARY_NAV: { key: PageKey; label: string }[] = [
  { key: "apps", label: "应用资产台账" },
  { key: "setup", label: "部署向导" },
  { key: "system", label: "系统与审计" },
];

const PAGE_META: Record<Exclude<PageKey, "accounts">, { title: string; subtitle: string }> = {
  templates: {
    title: "模板管理中心",
    subtitle: "L1 账号组 · L2 广告位 · L3 Tools 场景 · L4 广告源（含 TopOn 专属流量分组）· 组合蓝图",
  },
  apps: {
    title: "应用资产台账",
    subtitle: "只读查看 L1/L2/L3 资产与一键复制 ID · 支持标记 Google Play 下架",
  },
  setup: {
    title: "首次部署向导",
    subtitle: "五步最小部署检查 · 非敏感核心配置编辑 · 一键导入示例模板",
  },
  system: {
    title: "系统状态与脱敏审计日志",
    subtitle: "运行健康度 · 策略摘要 · 全操作脱敏追溯",
  },
};

function readInitialTheme(): ThemeMode {
  try {
    const saved = window.localStorage.getItem("aumo_theme");
    if (saved === "dark" || saved === "light") return saved;
    if (window.matchMedia?.("(prefers-color-scheme: dark)").matches) return "dark";
  } catch {
    // Ignore storage errors in restricted frames.
  }
  return "light";
}

export default function App() {
  const [page, setPage] = useState<PageKey>("accounts");
  const [theme, setTheme] = useState<ThemeMode>(readInitialTheme);
  const [health, setHealth] = useState<SystemHealth | null>(null);
  const [tokenInput, setTokenInput] = useState<string>(getStoredToken());
  const [showTokenDrawer, setShowTokenDrawer] = useState(false);
  const autoRoutedRef = useRef(false);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    try {
      window.localStorage.setItem("aumo_theme", theme);
    } catch {
      // Ignore storage errors.
    }
  }, [theme]);

  const loadHealth = useCallback(async () => {
    try {
      const h = await api.health();
      setHealth(h);
      if (h.auth_required && !getStoredToken()) {
        setShowTokenDrawer(true);
        return;
      }
      if (!autoRoutedRef.current) {
        autoRoutedRef.current = true;
        try {
          const setup = await api.setupStatus();
          if (setup.needs_initial_setup) {
            setPage("setup");
          }
        } catch {
          // Ignore setup probe failure during initial render.
        }
      }
    } catch {
      setHealth(null);
    }
  }, []);

  useEffect(() => {
    void loadHealth();
  }, [loadHealth]);

  const saveToken = () => {
    setStoredToken(tokenInput);
    setShowTokenDrawer(false);
    void loadHealth();
  };

  const toggleTheme = () => setTheme((prev) => (prev === "light" ? "dark" : "light"));

  return (
    <div className="shell-col">
      <header className="global-header">
        <div className="global-header-left">
          <button
            className="header-brand"
            onClick={() => setPage("accounts")}
            type="button"
            aria-label="AutoMonetize 首页"
          >
            <span className="brand-mark">
              <BrandLogoIcon size={18} />
            </span>
            <span className="brand-title">AutoMonetize</span>
          </button>

          <nav className="top-nav" aria-label="主导航">
            {PRIMARY_NAV.map((item) => (
              <button
                key={item.key}
                className={`top-nav-btn ${page === item.key ? "active" : ""}`}
                onClick={() => setPage(item.key)}
                type="button"
              >
                {item.label}
              </button>
            ))}
            <span className="top-nav-divider" aria-hidden="true" />
            {SECONDARY_NAV.map((item) => (
              <button
                key={item.key}
                className={`top-nav-btn ${page === item.key ? "active" : ""}`}
                onClick={() => setPage(item.key)}
                type="button"
              >
                {item.label}
              </button>
            ))}
          </nav>
        </div>

        <div className="top-meta">
          {health ? (
            <>
              <StatusPill tone={health.write_enabled ? "warn" : "active"} dot>
                {health.write_enabled ? "外部写入已开" : "只读保护"}
              </StatusPill>
              <StatusPill tone="ok" dot>
                服务在线
              </StatusPill>
              {health.auth_required && (
                <button
                  className="btn btn-sm"
                  onClick={() => setShowTokenDrawer(true)}
                  type="button"
                >
                  访问令牌
                </button>
              )}
            </>
          ) : (
            <StatusPill tone="err" dot>
              API 未连接
            </StatusPill>
          )}

          <button
            className="icon-btn"
            onClick={() => void loadHealth()}
            title="刷新健康状态"
            aria-label="刷新健康状态"
            type="button"
          >
            <RefreshIcon size={16} />
          </button>
          <button
            className="icon-btn"
            onClick={toggleTheme}
            title={theme === "light" ? "切换深色模式" : "切换浅色模式"}
            aria-label={theme === "light" ? "切换深色模式" : "切换浅色模式"}
            type="button"
          >
            {theme === "light" ? <MoonIcon size={16} /> : <SunIcon size={16} />}
          </button>
        </div>
      </header>

      <main className="shell-body">
        {page === "accounts" ? (
          <AccountsPage onOpenL1Profiles={() => setPage("templates")} />
        ) : (
          <div className="content">
            <div className="page-head">
              <h1>{PAGE_META[page].title}</h1>
              <div className="page-head-sub">{PAGE_META[page].subtitle}</div>
            </div>
            {page === "templates" && <TemplatesPage />}
            {page === "apps" && <AppsPage />}
            {page === "setup" && <SetupPage onNavigate={setPage} />}
            {page === "system" && <SystemPage health={health} />}
          </div>
        )}
      </main>

      <Drawer
        open={showTokenDrawer}
        title="共享服务访问令牌"
        subtitle="令牌仅保存于当前浏览器会话，不会写入持久化存储。"
        onClose={() => setShowTokenDrawer(false)}
        footer={
          <>
            <button className="btn" onClick={() => setShowTokenDrawer(false)} type="button">
              取消
            </button>
            <button className="btn btn-primary" onClick={saveToken} type="button">
              保存并重试
            </button>
          </>
        }
      >
        <div className="field">
          <label>Bearer Token</label>
          <input
            type="password"
            placeholder="输入访问令牌"
            value={tokenInput}
            onChange={(e) => setTokenInput(e.target.value)}
          />
        </div>
      </Drawer>
    </div>
  );
}
