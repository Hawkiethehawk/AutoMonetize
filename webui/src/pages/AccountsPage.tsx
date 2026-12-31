import { useCallback, useEffect, useState } from "react";
import { api, AccountItem, ProfileItem, ToolsSessionStatus } from "../api";

const PLATFORM_OPTIONS = [
  "topon",
  "admob",
  "max",
  "mintegral",
  "pangle",
  "bigo",
  "liftoff",
  "bidmachine",
  "kwai",
  "unity",
  "dt_exchange",
  "admob_source",
];

export default function AccountsPage() {
  const [tab, setTab] = useState<"accounts" | "profiles">("accounts");
  const [accounts, setAccounts] = useState<AccountItem[]>([]);
  const [profiles, setProfiles] = useState<ProfileItem[]>([]);
  const [toolsSession, setToolsSession] = useState<ToolsSessionStatus | null>(null);
  const [filterPlatform, setFilterPlatform] = useState("");
  const [msg, setMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  const [newAcc, setNewAcc] = useState({
    platform: "topon",
    label: "",
    role: "both",
    external_account_id: "",
    auth_mode: "api",
    status: "active",
  });
  const [secretTarget, setSecretTarget] = useState<number | null>(null);
  const [secretKind, setSecretKind] = useState("api_credentials");
  const [secretJson, setSecretJson] = useState('{"api_key": ""}');

  const [newProfile, setNewProfile] = useState({
    slug: "",
    display_name: "",
    category: "regular_game",
    default_mediation: "max",
    description: "",
    is_default: false,
    bindingsText: "{}",
  });

  const refresh = useCallback(async () => {
    try {
      const [accRes, profRes, sessRes] = await Promise.all([
        api.listAccounts(filterPlatform),
        api.listProfiles(),
        api.toolsSession(),
      ]);
      setAccounts(accRes.accounts);
      setProfiles(profRes.profiles);
      setToolsSession(sessRes);
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  }, [filterPlatform]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const handleSaveAccount = async () => {
    setMsg(null);
    try {
      await api.upsertAccount(newAcc);
      setNewAcc({ ...newAcc, label: "", external_account_id: "" });
      setMsg({ kind: "ok", text: "账号已保存（未返回任何明文凭据）。" });
      await refresh();
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleSaveSecret = async () => {
    if (secretTarget === null) return;
    setMsg(null);
    try {
      const parsed = JSON.parse(secretJson) as Record<string, unknown>;
      await api.putSecret(secretTarget, secretKind, parsed);
      setSecretTarget(null);
      setSecretJson('{"api_key": ""}');
      setMsg({ kind: "ok", text: "凭据已使用 AES-256-GCM 加密入库。" });
      await refresh();
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleDeleteAccount = async (id: number) => {
    setMsg(null);
    try {
      await api.deleteAccount(id);
      setMsg({ kind: "ok", text: `已删除账号 #${id}。` });
      await refresh();
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleSaveProfile = async () => {
    setMsg(null);
    try {
      const bindings = JSON.parse(newProfile.bindingsText) as Record<string, number>;
      await api.upsertProfile({
        slug: newProfile.slug,
        display_name: newProfile.display_name,
        category: newProfile.category,
        default_mediation: newProfile.default_mediation,
        description: newProfile.description,
        is_default: newProfile.is_default,
        bindings,
      });
      setNewProfile({ ...newProfile, slug: "", display_name: "", bindingsText: "{}" });
      setMsg({ kind: "ok", text: "品类多主体账号组已保存。" });
      await refresh();
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  };

  return (
    <div>
      {msg && <div className={`banner ${msg.kind === "ok" ? "banner-ok" : "banner-err"}`}>{msg.text}</div>}

      <div className="card">
        <div className="card-header">
          <h2 className="card-title">Tools Engine 飞书登录态</h2>
          <span className={`badge ${toolsSession?.session_exists ? "badge-ok" : "badge-warn"}`}>
            {toolsSession?.session_exists ? "会话文件已就绪" : "待飞书扫码授权"}
          </span>
        </div>
        <div className="row-actions" style={{ fontSize: 13 }}>
          <span className="muted">
            API 地址：{toolsSession?.api_base_url_configured ? "已配置" : "未配置"}
          </span>
          <span className="muted">
            配置地址：{toolsSession?.config_base_url_configured ? "已配置" : "未配置"}
          </span>
          <span className="muted">
            验证地址：{toolsSession?.verify_base_url_configured ? "已配置" : "未配置"}
          </span>
          <span className="mono muted">{toolsSession?.session_file}</span>
        </div>
      </div>

      <div className="tabs">
        <button
          className={`tab-btn ${tab === "accounts" ? "active" : ""}`}
          onClick={() => setTab("accounts")}
          type="button"
        >
          平台账号（{accounts.length}）
        </button>
        <button
          className={`tab-btn ${tab === "profiles" ? "active" : ""}`}
          onClick={() => setTab("profiles")}
          type="button"
        >
          品类 → 多主体账号组（{profiles.length}）
        </button>
      </div>

      {tab === "accounts" ? (
        <>
          <div className="card">
            <div className="card-header">
              <h2 className="card-title">新增 / 更新平台账号</h2>
            </div>
            <div className="form-grid">
              <div className="field">
                <label>平台</label>
                <select
                  value={newAcc.platform}
                  onChange={(e) => setNewAcc({ ...newAcc, platform: e.target.value })}
                >
                  {PLATFORM_OPTIONS.map((p) => (
                    <option key={p} value={p}>{p}</option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>账号标识（Label）</label>
                <input
                  value={newAcc.label}
                  onChange={(e) => setNewAcc({ ...newAcc, label: e.target.value })}
                  placeholder="例如 primary-main"
                />
              </div>
              <div className="field">
                <label>外部账号 ID</label>
                <input
                  value={newAcc.external_account_id}
                  onChange={(e) => setNewAcc({ ...newAcc, external_account_id: e.target.value })}
                  placeholder="可选"
                />
              </div>
              <div className="field">
                <label>认证方式</label>
                <select
                  value={newAcc.auth_mode}
                  onChange={(e) => setNewAcc({ ...newAcc, auth_mode: e.target.value })}
                >
                  <option value="api">API Key</option>
                  <option value="oauth">OAuth</option>
                  <option value="browser">Browser</option>
                  <option value="hybrid">Hybrid</option>
                </select>
              </div>
            </div>
            <button
              className="btn btn-primary"
              onClick={() => void handleSaveAccount()}
              disabled={!newAcc.label.trim()}
              type="button"
            >
              保存账号
            </button>
          </div>

          {secretTarget !== null && (
            <div className="card">
              <div className="card-header">
                <h2 className="card-title">录入 / 轮换加密凭据（账号 #{secretTarget}）</h2>
                <button className="btn btn-sm" onClick={() => setSecretTarget(null)} type="button">
                  取消
                </button>
              </div>
              <div className="form-grid">
                <div className="field">
                  <label>Secret Kind</label>
                  <input value={secretKind} onChange={(e) => setSecretKind(e.target.value)} />
                </div>
              </div>
              <textarea
                className="code"
                value={secretJson}
                onChange={(e) => setSecretJson(e.target.value)}
              />
              <div className="row-actions" style={{ marginTop: 10 }}>
                <button className="btn btn-primary" onClick={() => void handleSaveSecret()} type="button">
                  加密保存
                </button>
              </div>
            </div>
          )}

          <div className="card">
            <div className="card-header">
              <h2 className="card-title">统一账号台账</h2>
              <select value={filterPlatform} onChange={(e) => setFilterPlatform(e.target.value)}>
                <option value="">全部平台</option>
                {PLATFORM_OPTIONS.map((p) => (
                  <option key={p} value={p}>{p}</option>
                ))}
              </select>
            </div>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>平台</th>
                    <th>Label</th>
                    <th>外部 ID</th>
                    <th>认证方式</th>
                    <th>状态</th>
                    <th>已加密凭据（仅元数据）</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {accounts.length === 0 ? (
                    <tr><td colSpan={8} className="empty-state">暂无账号记录，可在上方新增或通过 CLI 执行离线迁移。</td></tr>
                  ) : accounts.map((a) => (
                    <tr key={a.id}>
                      <td className="mono">{a.id}</td>
                      <td><span className="badge badge-info">{a.platform}</span></td>
                      <td>{a.label}</td>
                      <td className="mono muted">{a.external_account_id || "-"}</td>
                      <td className="mono">{a.auth_mode}</td>
                      <td><span className={`badge ${a.status === "active" ? "badge-ok" : "badge-muted"}`}>{a.status}</span></td>
                      <td>
                        {a.secrets.length === 0 ? (
                          <span className="muted">无</span>
                        ) : (
                          a.secrets.map((s) => (
                            <span key={s.secret_kind} className="badge badge-muted" style={{ marginRight: 4 }}>
                              {s.secret_kind} · r{s.revision}
                            </span>
                          ))
                        )}
                      </td>
                      <td>
                        <div className="row-actions">
                          <button
                            className="btn btn-sm"
                            onClick={() => setSecretTarget(a.id)}
                            type="button"
                          >
                            录入凭据
                          </button>
                          <button
                            className="btn btn-sm btn-danger"
                            onClick={() => void handleDeleteAccount(a.id)}
                            type="button"
                          >
                            删除
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      ) : (
        <>
          <div className="card">
            <div className="card-header">
              <h2 className="card-title">新增 / 更新品类账号组</h2>
            </div>
            <div className="form-grid">
              <div className="field">
                <label>Slug</label>
                <input
                  value={newProfile.slug}
                  onChange={(e) => setNewProfile({ ...newProfile, slug: e.target.value })}
                  placeholder="例如 regular-game-alpha"
                />
              </div>
              <div className="field">
                <label>显示名称</label>
                <input
                  value={newProfile.display_name}
                  onChange={(e) => setNewProfile({ ...newProfile, display_name: e.target.value })}
                />
              </div>
              <div className="field">
                <label>品类</label>
                <select
                  value={newProfile.category}
                  onChange={(e) => setNewProfile({ ...newProfile, category: e.target.value })}
                >
                  <option value="regular_game">常规游戏</option>
                  <option value="reward_game">激励游戏</option>
                  <option value="utility">工具应用</option>
                </select>
              </div>
              <div className="field">
                <label>默认聚合</label>
                <select
                  value={newProfile.default_mediation}
                  onChange={(e) => setNewProfile({ ...newProfile, default_mediation: e.target.value })}
                >
                  <option value="max">max</option>
                  <option value="topon">topon</option>
                  <option value="admob">admob</option>
                </select>
              </div>
            </div>
            <div className="field" style={{ marginBottom: 10 }}>
              <label>平台绑定 JSON（platform → account_id）</label>
              <textarea
                className="code"
                style={{ minHeight: 80 }}
                value={newProfile.bindingsText}
                onChange={(e) => setNewProfile({ ...newProfile, bindingsText: e.target.value })}
              />
            </div>
            <button
              className="btn btn-primary"
              onClick={() => void handleSaveProfile()}
              disabled={!newProfile.slug.trim() || !newProfile.display_name.trim()}
              type="button"
            >
              保存账号组
            </button>
          </div>

          <div className="card">
            <div className="card-header">
              <h2 className="card-title">已配置品类账号组</h2>
            </div>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Slug</th>
                    <th>名称</th>
                    <th>品类</th>
                    <th>默认聚合</th>
                    <th>平台绑定</th>
                  </tr>
                </thead>
                <tbody>
                  {profiles.length === 0 ? (
                    <tr><td colSpan={5} className="empty-state">暂无品类账号组。</td></tr>
                  ) : profiles.map((p) => (
                    <tr key={p.id}>
                      <td className="mono">{p.slug}</td>
                      <td>{p.display_name}</td>
                      <td><span className="badge badge-info">{p.category}</span></td>
                      <td className="mono">{p.default_mediation}</td>
                      <td>
                        {Object.entries(p.bindings).length === 0 ? (
                          <span className="muted">无绑定</span>
                        ) : (
                          Object.entries(p.bindings).map(([plat, b]) => (
                            <span key={plat} className="badge badge-muted" style={{ marginRight: 4 }}>
                              {plat}: {b.account_label}
                            </span>
                          ))
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
