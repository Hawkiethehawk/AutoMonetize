import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, AccountItem, ToolsSessionStatus } from "../api";
import {
  AuthCapability,
  deriveCapabilities,
  deriveDbAuthMode,
  getSecretGroups,
  PLATFORM_LABELS,
  PLATFORM_LIST,
  SecretFieldDef,
} from "../components/platformSchemas";
import {
  Banner,
  CopyButton,
  Drawer,
  EyeIcon,
  PlusIcon,
  RefreshIcon,
  SearchInput,
  StatusPill,
} from "../components/Ui";

const PLATFORM_ORDER = new Map(PLATFORM_LIST.map((p, idx) => [p.key, idx]));
const PLATFORM_ROLE_LABELS: Record<string, string> = {
  aggregator: "聚合平台",
  both: "聚合与网络",
  network: "广告网络",
};

const AGGREGATOR_PLATFORMS = PLATFORM_LIST.filter(
  (p) => p.role === "aggregator" || p.role === "both",
);
const NETWORK_PLATFORMS = PLATFORM_LIST.filter((p) => p.role === "network");

function getPlatformRank(key: string): number {
  return PLATFORM_ORDER.get(key) ?? 999;
}

function getPlatformRoleLabel(key: string): string {
  const meta = PLATFORM_LIST.find((p) => p.key === key);
  return PLATFORM_ROLE_LABELS[meta?.role ?? "network"] ?? "广告网络";
}

function compareByPlatform(a: AccountItem, b: AccountItem): number {
  const rankDiff = getPlatformRank(a.platform) - getPlatformRank(b.platform);
  if (rankDiff !== 0) return rankDiff;
  const platDiff = a.platform.localeCompare(b.platform);
  if (platDiff !== 0) return platDiff;
  const labelDiff = a.label.localeCompare(b.label, "zh-CN");
  if (labelDiff !== 0) return labelDiff;
  return a.id - b.id;
}

function pickFieldValue(payload: Record<string, unknown>, field: SecretFieldDef): string {
  const keys = [field.key, ...(field.aliases ?? [])];
  for (const k of keys) {
    if (k in payload && payload[k] !== undefined && payload[k] !== null) {
      const raw = payload[k];
      return typeof raw === "string" ? raw : JSON.stringify(raw);
    }
  }
  return "";
}

function EyeOffIcon({ size = 16 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.85}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M9.88 9.88a3 3 0 1 0 4.24 4.24" />
      <path d="M10.73 5.08A10.43 10.43 0 0 1 12 5c6.5 0 10 7 10 7a13.16 13.16 0 0 1-1.67 2.68" />
      <path d="M6.61 6.61A13.526 13.526 0 0 0 2 12s3.8 6.5 10 6.5a9.74 9.74 0 0 0 5.39-1.61" />
      <path d="m2 2 20 20" />
    </svg>
  );
}

function CapabilityBadges({ capabilities }: { capabilities: AuthCapability[] }) {
  if (capabilities.length === 0) {
    return <span className="muted">-</span>;
  }
  return (
    <div className="cap-row">
      {capabilities.map((cap) => (
        <span
          key={cap}
          className={`cap-chip ${
            cap === "OAuth" ? "cap-oauth" : cap === "浏览器" ? "cap-browser" : "cap-api"
          }`}
        >
          {cap}
        </span>
      ))}
    </div>
  );
}

export default function AccountsPage({
  onOpenL1Profiles,
}: {
  onOpenL1Profiles: () => void;
}) {
  const [accounts, setAccounts] = useState<AccountItem[]>([]);
  const [profileCount, setProfileCount] = useState(0);
  const [toolsSession, setToolsSession] = useState<ToolsSessionStatus | null>(null);

  // Rail & filter state
  const [selectedPlatform, setSelectedPlatform] = useState("");
  const [filterStatus, setFilterStatus] = useState<"" | "active" | "disabled">("");
  const [filterCapability, setFilterCapability] = useState<"" | AuthCapability>("");
  const [filterSecret, setFilterSecret] = useState<"" | "ready" | "missing">("");
  const [search, setSearch] = useState("");

  const [msg, setMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<number | null>(null);

  // Unified account + credential drawer
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [editingAccount, setEditingAccount] = useState<AccountItem | null>(null);
  const [accForm, setAccForm] = useState({
    platform: "max",
    account_email: "",
    label: "",
    role: "both",
    external_account_id: "",
    auth_mode: "api",
    status: "active",
  });

  const [secretMode, setSecretMode] = useState<"form" | "json">("form");
  const [activeGroupKind, setActiveGroupKind] = useState("api_key");
  const [formValuesByKind, setFormValuesByKind] = useState<Record<string, Record<string, string>>>({});
  const [revealedPayloads, setRevealedPayloads] = useState<Record<string, Record<string, unknown>>>({});
  const [dirtyKinds, setDirtyKinds] = useState<Record<string, boolean>>({});
  const [visibleFields, setVisibleFields] = useState<Record<string, boolean>>({});
  const [revealingKind, setRevealingKind] = useState<string | null>(null);
  const [sessionJsonText, setSessionJsonText] = useState("{}");
  const [rawSecretKind, setRawSecretKind] = useState("api_key");
  const [rawSecretJson, setRawSecretJson] = useState('{\n  "value": ""\n}');
  const [drawerError, setDrawerError] = useState<string | null>(null);
  const attemptedKindsRef = useRef<Set<string>>(new Set());

  const refresh = useCallback(async () => {
    try {
      const [accRes, profRes, sessRes] = await Promise.all([
        api.listAccounts(),
        api.listProfiles(),
        api.toolsSession(),
      ]);
      setAccounts([...accRes.accounts].sort(compareByPlatform));
      setProfileCount(profRes.count);
      setToolsSession(sessRes);
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const countsByPlatform = useMemo(() => {
    const map: Record<string, number> = {};
    for (const a of accounts) {
      map[a.platform] = (map[a.platform] ?? 0) + 1;
    }
    return map;
  }, [accounts]);

  const extraPlatforms = useMemo(
    () =>
      Object.keys(countsByPlatform)
        .filter((k) => !PLATFORM_ORDER.has(k))
        .sort(),
    [countsByPlatform],
  );

  const filteredAccounts = useMemo(() => {
    const q = search.trim().toLowerCase();
    return accounts.filter((a) => {
      if (selectedPlatform && a.platform !== selectedPlatform) return false;
      if (filterStatus === "active" && a.status !== "active") return false;
      if (filterStatus === "disabled" && a.status === "active") return false;
      if (filterCapability) {
        const caps = deriveCapabilities(a.secrets);
        if (!caps.includes(filterCapability)) return false;
      }
      if (filterSecret === "ready" && a.secrets.length === 0) return false;
      if (filterSecret === "missing" && a.secrets.length > 0) return false;
      if (!q) return true;
      return (
        a.label.toLowerCase().includes(q) ||
        (a.account_identifier || "").toLowerCase().includes(q) ||
        a.platform.toLowerCase().includes(q) ||
        (PLATFORM_LABELS[a.platform] || "").toLowerCase().includes(q) ||
        (a.platform === "admob" && (a.external_account_id || "").toLowerCase().includes(q)) ||
        deriveCapabilities(a.secrets).some((c) => c.toLowerCase().includes(q)) ||
        `#${a.id}`.includes(q) ||
        a.secrets.some((s) => s.secret_kind.toLowerCase().includes(q))
      );
    });
  }, [accounts, selectedPlatform, filterStatus, filterCapability, filterSecret, search]);

  const hasFacetFilter = Boolean(
    filterStatus || filterCapability || filterSecret || search.trim(),
  );

  const resetFacetFilters = () => {
    setFilterStatus("");
    setFilterCapability("");
    setFilterSecret("");
    setSearch("");
  };

  const resetDrawerSecretState = () => {
    setFormValuesByKind({});
    setRevealedPayloads({});
    setDirtyKinds({});
    setVisibleFields({});
    setRevealingKind(null);
    setSessionJsonText("{}");
    setRawSecretJson('{\n  "value": ""\n}');
    setDrawerError(null);
    attemptedKindsRef.current = new Set();
  };

  const closeDrawer = () => {
    setDrawerOpen(false);
    setEditingAccount(null);
    resetDrawerSecretState();
  };

  const openCreateAccount = (presetPlatform?: string) => {
    const platform = presetPlatform || selectedPlatform || "max";
    const groups = getSecretGroups(platform);
    setEditingAccount(null);
    setAccForm({
      platform,
      account_email: "",
      label: "",
      role: "both",
      external_account_id: "",
      auth_mode: "api",
      status: "active",
    });
    setSecretMode("form");
    setActiveGroupKind(groups[0]?.secretKind ?? "api_key");
    setRawSecretKind(groups[0]?.secretKind ?? "api_key");
    resetDrawerSecretState();
    setDrawerOpen(true);
  };

  const openConfigureAccount = (acc: AccountItem) => {
    const groups = getSecretGroups(acc.platform);
    const savedKinds = new Set(acc.secrets.map((s) => s.secret_kind));
    const defaultKind =
      groups.find((g) => savedKinds.has(g.secretKind))?.secretKind ??
      groups[0]?.secretKind ??
      "api_key";

    setEditingAccount(acc);
    setAccForm({
      platform: acc.platform,
      account_email:
        acc.platform === "admob"
          ? ""
          : acc.account_identifier_kind === "email"
            ? acc.account_identifier || ""
            : typeof acc.metadata?.account_email === "string"
              ? acc.metadata.account_email
              : "",
      label: acc.label,
      role: acc.role || "both",
      external_account_id: acc.external_account_id || "",
      auth_mode: acc.auth_mode || "api",
      status: acc.status || "active",
    });
    setSecretMode("form");
    setActiveGroupKind(defaultKind);
    setRawSecretKind(defaultKind);
    resetDrawerSecretState();
    setDrawerOpen(true);
  };

  const savedKindsSet = useMemo(
    () => new Set(editingAccount?.secrets.map((s) => s.secret_kind) ?? []),
    [editingAccount],
  );

  const revealKindPayload = useCallback(
    async (kind: string, force = false): Promise<Record<string, unknown> | null> => {
      if (!editingAccount || !savedKindsSet.has(kind)) return null;
      if (!force && revealedPayloads[kind]) return revealedPayloads[kind];

      setRevealingKind(kind);
      setDrawerError(null);
      try {
        const res = await api.revealSecret(editingAccount.id, kind);
        const payload = res.payload || {};
        setRevealedPayloads((prev) => ({ ...prev, [kind]: payload }));

        if (kind === "browser_session") {
          setSessionJsonText((prev) =>
            dirtyKinds["browser_session"] ? prev : JSON.stringify(payload, null, 2),
          );
        } else {
          const group = getSecretGroups(accForm.platform).find((g) => g.secretKind === kind);
          if (group && !dirtyKinds[kind]) {
            const filled: Record<string, string> = {};
            for (const f of group.fields) {
              filled[f.key] = pickFieldValue(payload, f);
            }
            setFormValuesByKind((prev) => ({ ...prev, [kind]: filled }));
          }
          if (!dirtyKinds[`json:${kind}`]) {
            setRawSecretJson(JSON.stringify(payload, null, 2));
          }
        }
        return payload;
      } catch (err) {
        setDrawerError(err instanceof Error ? err.message : String(err));
        return null;
      } finally {
        setRevealingKind((prev) => (prev === kind ? null : prev));
      }
    },
    [editingAccount, savedKindsSet, revealedPayloads, dirtyKinds, accForm.platform],
  );

  const currentKind = secretMode === "json" ? rawSecretKind : activeGroupKind;

  // Auto-load saved secret payload when opening drawer or switching tabs
  useEffect(() => {
    if (!drawerOpen || !editingAccount) return;
    if (!savedKindsSet.has(currentKind)) return;
    if (revealedPayloads[currentKind]) {
      // Sync JSON box if user switched to JSON mode for an already-loaded kind
      if (secretMode === "json" && !dirtyKinds[`json:${currentKind}`]) {
        setRawSecretJson(JSON.stringify(revealedPayloads[currentKind], null, 2));
      }
      return;
    }
    const attemptKey = `${editingAccount.id}:${currentKind}`;
    if (attemptedKindsRef.current.has(attemptKey)) return;
    attemptedKindsRef.current.add(attemptKey);
    void revealKindPayload(currentKind);
  }, [
    drawerOpen,
    editingAccount,
    currentKind,
    savedKindsSet,
    revealedPayloads,
    secretMode,
    dirtyKinds,
    revealKindPayload,
  ]);

  const handleToggleEye = (kind: string, fieldKey: string) => {
    const stateKey = `${kind}:${fieldKey}`;
    setVisibleFields((prev) => ({ ...prev, [stateKey]: !prev[stateKey] }));
  };

  const handleFieldChange = (kind: string, fieldKey: string, val: string) => {
    setFormValuesByKind((prev) => ({
      ...prev,
      [kind]: { ...(prev[kind] ?? {}), [fieldKey]: val },
    }));
    setDirtyKinds((prev) => ({ ...prev, [kind]: true }));
  };

  // Derive capabilities live in the drawer from saved + currently edited kinds
  const drawerSecretKinds = useMemo(() => {
    const kinds = new Set<string>(editingAccount?.secrets.map((s) => s.secret_kind) ?? []);
    for (const [k, isDirty] of Object.entries(dirtyKinds)) {
      if (!isDirty) continue;
      if (k.startsWith("json:")) {
        const real = k.slice(5);
        if (real) kinds.add(real);
      } else if (k === "browser_session") {
        if (sessionJsonText.trim() && sessionJsonText.trim() !== "{}") kinds.add(k);
      } else {
        const vals = formValuesByKind[k] ?? {};
        if (Object.values(vals).some((v) => v.trim().length > 0)) kinds.add(k);
      }
    }
    return kinds;
  }, [editingAccount, dirtyKinds, formValuesByKind, sessionJsonText]);

  const drawerCapabilities = useMemo(
    () => deriveCapabilities(Array.from(drawerSecretKinds, (secret_kind) => ({ secret_kind }))),
    [drawerSecretKinds],
  );

  const handleUnifiedSave = async () => {
    setMsg(null);
    setDrawerError(null);
    try {
      const nextAuthMode =
        drawerSecretKinds.size > 0
          ? deriveDbAuthMode(drawerSecretKinds)
          : accForm.auth_mode || "api";

      const nextMetadata: Record<string, unknown> = { ...(editingAccount?.metadata ?? {}) };
      if (
        accForm.platform !== "admob" &&
        editingAccount?.account_identifier_kind !== "publisher_id"
      ) {
        let resolvedEmail = accForm.account_email.trim();
        if (!resolvedEmail) {
          for (const kind of ["login_password", "api_key"]) {
            const candidate = (formValuesByKind[kind]?.username ?? "").trim();
            if (candidate.includes("@")) {
              resolvedEmail = candidate;
              break;
            }
          }
        }
        if (resolvedEmail) {
          nextMetadata.account_email = resolvedEmail;
        } else {
          delete nextMetadata.account_email;
        }
      }

      const payloadToSave = {
        account_id: editingAccount?.id,
        platform: accForm.platform,
        label: accForm.label.trim(),
        role: editingAccount?.role || accForm.role || "both",
        external_account_id: editingAccount
          ? editingAccount.external_account_id
          : accForm.platform === "admob"
            ? accForm.external_account_id.trim()
            : "",
        auth_mode: nextAuthMode,
        status: accForm.status,
        metadata: nextMetadata,
      };

      const savedAcc = await api.upsertAccount(payloadToSave);
      const accountId = Number(savedAcc.account?.id ?? editingAccount?.id ?? 0);
      if (!accountId) {
        throw new Error("保存账号未返回有效 ID。");
      }

      const savedKinds: string[] = [];
      if (secretMode === "json") {
        if (dirtyKinds[`json:${rawSecretKind}`]) {
          const parsed = JSON.parse(rawSecretJson) as Record<string, unknown>;
          await api.putSecret(accountId, rawSecretKind, parsed);
          savedKinds.push(rawSecretKind);
        }
      } else {
        if (dirtyKinds["browser_session"]) {
          const parsed = JSON.parse(sessionJsonText) as Record<string, unknown>;
          await api.putSecret(accountId, "browser_session", parsed);
          savedKinds.push("browser_session");
        }
        const kindsToSave = Object.keys(dirtyKinds).filter(
          (k) => dirtyKinds[k] && k !== "browser_session" && !k.startsWith("json:"),
        );
        for (const kind of kindsToSave) {
          const base = { ...(revealedPayloads[kind] ?? {}) };
          const edits = formValuesByKind[kind] ?? {};
          for (const [fk, fv] of Object.entries(edits)) {
            const trimmed = fv.trim();
            if (trimmed) {
              if (
                (trimmed.startsWith("{") && trimmed.endsWith("}")) ||
                (trimmed.startsWith("[") && trimmed.endsWith("]"))
              ) {
                try {
                  base[fk] = JSON.parse(trimmed) as unknown;
                } catch {
                  base[fk] = trimmed;
                }
              } else {
                base[fk] = trimmed;
              }
            }
          }
          if (Object.keys(base).length > 0) {
            await api.putSecret(accountId, kind, base);
            savedKinds.push(kind);
          }
        }
      }

      closeDrawer();
      setMsg({
        kind: "ok",
        text:
          savedKinds.length > 0
            ? `账号「${payloadToSave.label}」及加密凭据（${savedKinds.join("、")}）已保存。`
            : `账号「${payloadToSave.label}」基本信息已保存。`,
      });
      await refresh();
    } catch (err) {
      setDrawerError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleDeleteAccount = async (id: number) => {
    setMsg(null);
    try {
      await api.deleteAccount(id);
      setConfirmDeleteId(null);
      setMsg({ kind: "ok", text: `已删除账号 #${id}。` });
      await refresh();
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  };

  const showPlatformCol = selectedPlatform === "";
  const secretGroups = getSecretGroups(accForm.platform);
  const activeGroup = secretGroups.find((g) => g.secretKind === activeGroupKind);
  const activeValues = formValuesByKind[activeGroupKind] ?? {};
  const isActiveKindSaved = savedKindsSet.has(activeGroupKind);
  const isActiveLoading = revealingKind === currentKind;

  return (
    <div className="accounts-workspace">
      {/* Left Platform Directory Rail */}
      <aside className="platform-rail" aria-label="平台目录">
        <div className="rail-scroll">
          <button
            className={`rail-item ${selectedPlatform === "" ? "active" : ""}`}
            onClick={() => setSelectedPlatform("")}
            type="button"
          >
            <span className="rail-item-name">全部平台</span>
            <span className="rail-count">{accounts.length}</span>
          </button>

          <div className="rail-group-label">聚合平台</div>
          {AGGREGATOR_PLATFORMS.map((p) => (
            <button
              key={p.key}
              className={`rail-item ${selectedPlatform === p.key ? "active" : ""}`}
              onClick={() => setSelectedPlatform(p.key)}
              type="button"
            >
              <span className="rail-item-name">{p.label}</span>
              <span className="rail-count">{countsByPlatform[p.key] ?? 0}</span>
            </button>
          ))}

          <div className="rail-group-label">广告网络</div>
          {NETWORK_PLATFORMS.map((p) => (
            <button
              key={p.key}
              className={`rail-item ${selectedPlatform === p.key ? "active" : ""}`}
              onClick={() => setSelectedPlatform(p.key)}
              type="button"
            >
              <span className="rail-item-name">{p.label}</span>
              <span className="rail-count">{countsByPlatform[p.key] ?? 0}</span>
            </button>
          ))}

          {extraPlatforms.length > 0 && (
            <>
              <div className="rail-group-label">其他平台</div>
              {extraPlatforms.map((key) => (
                <button
                  key={key}
                  className={`rail-item ${selectedPlatform === key ? "active" : ""}`}
                  onClick={() => setSelectedPlatform(key)}
                  type="button"
                >
                  <span className="rail-item-name">{PLATFORM_LABELS[key] || key}</span>
                  <span className="rail-count">{countsByPlatform[key] ?? 0}</span>
                </button>
              ))}
            </>
          )}
        </div>

        <div className="rail-footer">
          <div className="rail-session">
            <span
              className={`conn-dot ${toolsSession?.session_exists ? "ok" : "warn"}`}
              aria-hidden="true"
            />
            <span className="rail-session-text">
              Tools 会话：{toolsSession?.session_exists ? "已就绪" : "待授权"}
            </span>
          </div>
          <button className="rail-shortcut" onClick={onOpenL1Profiles} type="button">
            <span>L1 账号组（{profileCount}）</span>
            <span aria-hidden="true">↗</span>
          </button>
        </div>
      </aside>

      {/* Right Account Workspace */}
      <section className="accounts-main">
        {msg && <Banner kind={msg.kind} text={msg.text} onClose={() => setMsg(null)} />}

        <div className="accounts-header">
          <div className="accounts-title-row">
            <h1 className="accounts-title">
              {selectedPlatform
                ? PLATFORM_LABELS[selectedPlatform] || selectedPlatform
                : "全部平台账号"}
            </h1>
            {selectedPlatform && (
              <StatusPill tone="info">{getPlatformRoleLabel(selectedPlatform)}</StatusPill>
            )}
            <span className="accounts-count mono">
              {filteredAccounts.length} / {accounts.length}
            </span>
          </div>

          <div className="toolbar-group">
            <button className="btn btn-sm" onClick={() => void refresh()} type="button">
              <RefreshIcon size={16} />
              刷新
            </button>
            <button
              className="btn btn-primary btn-sm"
              onClick={() => openCreateAccount(selectedPlatform || undefined)}
              type="button"
            >
              <PlusIcon size={16} />
              新增账号
            </button>
          </div>
        </div>

        <div className="accounts-filter-bar">
          <SearchInput
            value={search}
            onChange={setSearch}
            placeholder="搜索账号标识、账号备注、平台或凭据类型…"
          />
          <select
            value={filterStatus}
            onChange={(e) => setFilterStatus(e.target.value as "" | "active" | "disabled")}
            aria-label="按状态筛选"
          >
            <option value="">全部状态</option>
            <option value="active">仅启用</option>
            <option value="disabled">仅停用</option>
          </select>
          <select
            value={filterCapability}
            onChange={(e) => setFilterCapability(e.target.value as "" | AuthCapability)}
            aria-label="按支持方式筛选"
          >
            <option value="">全部方式</option>
            <option value="API">支持 API</option>
            <option value="OAuth">支持 OAuth</option>
            <option value="浏览器">支持浏览器</option>
          </select>
          <select
            value={filterSecret}
            onChange={(e) => setFilterSecret(e.target.value as "" | "ready" | "missing")}
            aria-label="按凭据状态筛选"
          >
            <option value="">全部凭据</option>
            <option value="ready">已录入凭据</option>
            <option value="missing">待补凭据</option>
          </select>
          {hasFacetFilter && (
            <button className="btn btn-sm btn-ghost" onClick={resetFacetFilters} type="button">
              重置
            </button>
          )}
        </div>

        <div className="accounts-table-wrap">
          {filteredAccounts.length === 0 ? (
            <div className="empty-state">
              暂无匹配账号，{hasFacetFilter ? "可清空筛选条件或" : "可"}点击右上角「新增账号」创建。
            </div>
          ) : (
            <table className="accounts-table">
              <colgroup>
                <col style={{ width: 64 }} />
                {showPlatformCol && <col style={{ width: 144 }} />}
                <col />
                <col style={{ width: 132 }} />
                <col style={{ width: 136 }} />
                <col style={{ width: 84 }} />
                <col style={{ width: 152 }} />
                <col style={{ width: 108 }} />
              </colgroup>
              <thead>
                <tr>
                  <th>ID</th>
                  {showPlatformCol && <th>平台</th>}
                  <th>账号标识</th>
                  <th>账号备注</th>
                  <th>支持方式</th>
                  <th>状态</th>
                  <th>已录入凭据</th>
                  <th style={{ textAlign: "right" }}>操作</th>
                </tr>
              </thead>
              <tbody>
                {filteredAccounts.map((a) => {
                  const caps = deriveCapabilities(a.secrets);
                  const identifier = a.account_identifier || "";
                  return (
                    <tr key={a.id}>
                      <td className="mono muted">#{a.id}</td>
                      {showPlatformCol && (
                        <td>
                          <span className="platform-name-cell">
                            {PLATFORM_LABELS[a.platform] || a.platform}
                          </span>
                        </td>
                      )}
                      <td className="mono secondary">
                        {identifier ? (
                          <span className="cell-id">
                            <span className="cell-ellipsis" title={identifier}>
                              {identifier}
                            </span>
                            <CopyButton text={identifier} />
                          </span>
                        ) : (
                          <span className="muted">—</span>
                        )}
                      </td>
                      <td className="label-cell">{a.label}</td>
                      <td>
                        <CapabilityBadges capabilities={caps} />
                      </td>
                      <td>
                        <span className="status-inline">
                          <span
                            className={`status-dot ${a.status === "active" ? "ok" : "off"}`}
                            aria-hidden="true"
                          />
                          <span>{a.status === "active" ? "启用" : "停用"}</span>
                        </span>
                      </td>
                      <td>
                        {a.secrets.length === 0 ? (
                          <span className="cred-missing">待补凭据</span>
                        ) : (
                          <div className="cred-stack">
                            {a.secrets.map((s) => (
                              <span key={s.secret_kind} className="cred-chip">
                                {s.secret_kind}
                              </span>
                            ))}
                          </div>
                        )}
                      </td>
                      <td>
                        <div className="row-actions-end">
                          {confirmDeleteId === a.id ? (
                            <>
                              <button
                                className="action-link action-link-danger"
                                onClick={() => void handleDeleteAccount(a.id)}
                                type="button"
                              >
                                确认
                              </button>
                              <button
                                className="action-link action-link-muted"
                                onClick={() => setConfirmDeleteId(null)}
                                type="button"
                              >
                                取消
                              </button>
                            </>
                          ) : (
                            <>
                              <button
                                className="action-link"
                                onClick={() => openConfigureAccount(a)}
                                type="button"
                              >
                                配置
                              </button>
                              <button
                                className="action-link action-link-danger"
                                onClick={() => setConfirmDeleteId(a.id)}
                                type="button"
                              >
                                删除
                              </button>
                            </>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      </section>

      {/* Unified Account + Encrypted Credential Drawer */}
      <Drawer
        open={drawerOpen}
        title={
          editingAccount
            ? `配置账号 · ${editingAccount.label}`
            : `新增账号 · ${PLATFORM_LABELS[accForm.platform] || accForm.platform}`
        }
        subtitle={
          editingAccount
            ? `${PLATFORM_LABELS[editingAccount.platform] || editingAccount.platform} · #${editingAccount.id} · 非敏感信息直显，密钥与密码逐行独立查看`
            : "录入账号基本信息与凭据，保存后凭据自动使用 AES-256-GCM 加密存储。"
        }
        wide
        onClose={closeDrawer}
        footer={
          <>
            <button className="btn" onClick={closeDrawer} type="button">
              取消
            </button>
            <button
              className="btn btn-primary"
              disabled={!accForm.label.trim()}
              onClick={() => void handleUnifiedSave()}
              type="button"
            >
              保存配置
            </button>
          </>
        }
      >
        <div className="form-stack">
          {drawerError && (
            <Banner kind="err" text={drawerError} onClose={() => setDrawerError(null)} />
          )}

          {/* Section 1: Basic Info */}
          <div className="sub-card">
            <div className="sub-card-head">
              <span className="sub-card-title">1. 基本信息</span>
              <span className="field-hint">支持方式由已录入凭据自动汇总，执行时由 Agent 选用</span>
            </div>
            <div className="form-grid">
              <div className="field">
                <label>平台</label>
                <select
                  value={accForm.platform}
                  onChange={(e) => {
                    const nextPlat = e.target.value;
                    const groups = getSecretGroups(nextPlat);
                    const nextKind = groups[0]?.secretKind ?? "api_key";
                    setAccForm({ ...accForm, platform: nextPlat });
                    setActiveGroupKind(nextKind);
                    setRawSecretKind(nextKind);
                  }}
                >
                  {PLATFORM_LIST.map((p) => (
                    <option key={p.key} value={p.key}>{p.label}</option>
                  ))}
                </select>
              </div>

              <div className="field">
                <label>账号标识</label>
                {accForm.platform === "admob" ? (
                  editingAccount ? (
                    <div className="derived-cap-box readonly-id-box mono">
                      <span className="cell-ellipsis" title={editingAccount.external_account_id}>
                        {editingAccount.external_account_id || "—"}
                      </span>
                      {editingAccount.external_account_id && (
                        <CopyButton text={editingAccount.external_account_id} />
                      )}
                    </div>
                  ) : (
                    <>
                      <input
                        type="text"
                        className="mono"
                        autoComplete="off"
                        spellCheck={false}
                        data-lpignore="true"
                        data-1p-ignore="true"
                        value={accForm.external_account_id}
                        onChange={(e) =>
                          setAccForm({ ...accForm, external_account_id: e.target.value })
                        }
                        placeholder="pub-0000000000000000"
                      />
                      <span className="field-hint">账号固定标识，创建后不可修改</span>
                    </>
                  )
                ) : editingAccount?.account_identifier_kind === "publisher_id" &&
                  editingAccount.account_identifier ? (
                  <>
                    <div className="derived-cap-box readonly-id-box mono">
                      <span className="cell-ellipsis" title={editingAccount.account_identifier}>
                        {editingAccount.account_identifier}
                      </span>
                      <CopyButton text={editingAccount.account_identifier} />
                    </div>
                    <span className="field-hint">默认读取自凭据中的 Publisher ID</span>
                  </>
                ) : (
                  <input
                    type="text"
                    className="mono"
                    autoComplete="off"
                    spellCheck={false}
                    data-lpignore="true"
                    data-1p-ignore="true"
                    value={accForm.account_email}
                    onChange={(e) =>
                      setAccForm({ ...accForm, account_email: e.target.value })
                    }
                    placeholder="account@example.com"
                  />
                )}
              </div>

              <div className="field">
                <label>账号备注</label>
                <input
                  type="text"
                  autoComplete="off"
                  spellCheck={false}
                  data-lpignore="true"
                  data-1p-ignore="true"
                  value={accForm.label}
                  onChange={(e) => setAccForm({ ...accForm, label: e.target.value })}
                  placeholder="例如 主主体、常规游戏"
                />
              </div>

              <div className="field">
                <label>状态</label>
                <div className="status-toggle-group" role="group" aria-label="账号状态">
                  <button
                    type="button"
                    className={`status-toggle-btn ${
                      accForm.status === "active" ? "active-ok" : ""
                    }`}
                    onClick={() => setAccForm({ ...accForm, status: "active" })}
                  >
                    ● 启用
                  </button>
                  <button
                    type="button"
                    className={`status-toggle-btn ${
                      accForm.status !== "active" ? "active-off" : ""
                    }`}
                    onClick={() => setAccForm({ ...accForm, status: "disabled" })}
                  >
                    ○ 停用
                  </button>
                </div>
              </div>

              <div className="field">
                <label>支持方式（自动识别）</label>
                <div className="derived-cap-box">
                  <CapabilityBadges capabilities={drawerCapabilities} />
                </div>
              </div>
            </div>
          </div>

          {/* Section 2: Encrypted Credentials */}
          <div className="sub-card">
            <div className="sub-card-head">
              <div className="toolbar-group">
                <span className="sub-card-title">2. 加密凭据</span>
                <div className="segmented">
                  <button
                    className={`seg-btn ${secretMode === "form" ? "active" : ""}`}
                    onClick={() => setSecretMode("form")}
                    type="button"
                  >
                    表单配置
                  </button>
                  <button
                    className={`seg-btn ${secretMode === "json" ? "active" : ""}`}
                    onClick={() => setSecretMode("json")}
                    type="button"
                  >
                    JSON 模式
                  </button>
                </div>
              </div>

              {isActiveLoading && (
                <span className="field-hint">正在读取已存凭据…</span>
              )}
              {!isActiveLoading && editingAccount && savedKindsSet.has(currentKind) && (
                <button
                  className="action-link action-link-muted"
                  onClick={() => void revealKindPayload(currentKind, true)}
                  type="button"
                >
                  重新读取
                </button>
              )}
            </div>

            {secretMode === "form" ? (
              <>
                <div className="tabs">
                  {secretGroups.map((g) => (
                    <button
                      key={g.secretKind}
                      className={`tab-btn ${activeGroupKind === g.secretKind ? "active" : ""}`}
                      onClick={() => setActiveGroupKind(g.secretKind)}
                      type="button"
                    >
                      {g.title}
                      {savedKindsSet.has(g.secretKind) && (
                        <span className="tab-saved-dot" title="已录入" />
                      )}
                    </button>
                  ))}
                  <button
                    className={`tab-btn ${activeGroupKind === "browser_session" ? "active" : ""}`}
                    onClick={() => setActiveGroupKind("browser_session")}
                    type="button"
                  >
                    浏览器会话
                    {savedKindsSet.has("browser_session") && (
                      <span className="tab-saved-dot" title="已录入" />
                    )}
                  </button>
                </div>

                {activeGroupKind === "browser_session" ? (
                  <div className="field">
                    <label>Playwright storageState JSON</label>
                    <textarea
                      className="code"
                      value={sessionJsonText}
                      onChange={(e) => {
                        setSessionJsonText(e.target.value);
                        setDirtyKinds((prev) => ({ ...prev, browser_session: true }));
                      }}
                      placeholder='{"cookies": [], "origins": []}'
                    />
                  </div>
                ) : activeGroup ? (
                  <div className="form-stack">
                    <div className="secret-group-desc">{activeGroup.description}</div>
                    {activeGroup.fields.map((f) => {
                      const stateKey = `${activeGroupKind}:${f.key}`;
                      const isShown = !!visibleFields[stateKey];
                      const currentVal = activeValues[f.key] ?? "";
                      const isSensitive = Boolean(f.sensitive);
                      const placeholder = isSensitive
                        ? isActiveKindSaved || currentVal
                          ? "••••••••"
                          : f.placeholder
                        : isActiveLoading
                          ? "加载中…"
                          : f.placeholder;

                      return (
                        <div className="field" key={f.key}>
                          <label>{f.label}</label>
                          {isSensitive ? (
                            <div className="pw-wrap">
                              <input
                                type="text"
                                className={isShown ? "mono" : "mono masked-input"}
                                autoComplete="off"
                                spellCheck={false}
                                data-lpignore="true"
                                data-1p-ignore="true"
                                value={currentVal}
                                onChange={(e) =>
                                  handleFieldChange(activeGroupKind, f.key, e.target.value)
                                }
                                placeholder={placeholder}
                              />
                              <div className="pw-actions">
                                {currentVal && <CopyButton text={currentVal} />}
                                <button
                                  className="pw-toggle"
                                  type="button"
                                  title={isShown ? "隐藏该项" : "显示该项"}
                                  aria-label={isShown ? `隐藏 ${f.label}` : `显示 ${f.label}`}
                                  onClick={() => handleToggleEye(activeGroupKind, f.key)}
                                >
                                  {isShown ? <EyeOffIcon size={16} /> : <EyeIcon size={16} />}
                                </button>
                              </div>
                            </div>
                          ) : (
                            <div className="pw-wrap pw-wrap-plain">
                              <input
                                type="text"
                                className="mono"
                                autoComplete="off"
                                spellCheck={false}
                                data-lpignore="true"
                                data-1p-ignore="true"
                                value={currentVal}
                                onChange={(e) =>
                                  handleFieldChange(activeGroupKind, f.key, e.target.value)
                                }
                                placeholder={placeholder}
                              />
                              {currentVal && (
                                <div className="pw-actions">
                                  <CopyButton text={currentVal} />
                                </div>
                              )}
                            </div>
                          )}
                          {f.hint && <span className="field-hint">{f.hint}</span>}
                        </div>
                      );
                    })}
                  </div>
                ) : null}
              </>
            ) : (
              <div className="form-stack">
                <div className="field">
                  <label>Secret Kind</label>
                  <input
                    type="text"
                    className="mono"
                    autoComplete="off"
                    value={rawSecretKind}
                    onChange={(e) => setRawSecretKind(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label>凭据 JSON 载荷</label>
                  <textarea
                    className="code"
                    value={rawSecretJson}
                    onChange={(e) => {
                      setRawSecretJson(e.target.value);
                      setDirtyKinds((prev) => ({ ...prev, [`json:${rawSecretKind}`]: true }));
                    }}
                  />
                </div>
              </div>
            )}
          </div>
        </div>
      </Drawer>
    </div>
  );
}
