import { useCallback, useEffect, useMemo, useState } from "react";
import {
  api,
  AccountItem,
  DiffEntry,
  ProfileItem,
  TemplateAtom,
  TemplateBundle,
} from "../api";
import {
  CATEGORY_OPTIONS,
  MEDIATION_OPTIONS,
  PLATFORM_LABELS,
} from "../components/platformSchemas";
import {
  L2PlacementEditor,
  L2SpecState,
  L3SpecState,
  L3TrafficGroupEditor,
  L4SourceFloorEditor,
  L4SpecState,
  L5SpecState,
  L5ToolsSpaceEditor,
} from "../components/TemplateEditors";
import {
  Banner,
  CopyButton,
  DiffIcon,
  Drawer,
  EditIcon,
  EyeIcon,
  PlusIcon,
  RefreshIcon,
  StatusPill,
  TrashIcon,
} from "../components/Ui";

type CenterTab =
  | "l1_profile"
  | "l2_placement"
  | "l3_tools"
  | "l4_sources"
  | "bundles";

type L4SubTab = "sources" | "topon_groups";

const MEDIATION_PLATFORMS = ["topon", "admob", "max"] as const;
const AD_NETWORK_PLATFORMS = [
  "max",
  "admob",
  "mintegral",
  "pangle",
  "bigo",
  "liftoff",
  "bidmachine",
  "dt_exchange",
  "unity",
  "kwai",
] as const;

const CENTER_TABS: { key: CenterTab; label: string }[] = [
  { key: "l1_profile", label: "L1 账号组" },
  { key: "l2_placement", label: "L2 广告位" },
  { key: "l3_tools", label: "L3 Tools 场景" },
  { key: "l4_sources", label: "L4 广告源" },
  { key: "bundles", label: "组合蓝图" },
];

const DB_LAYER_LABELS: Record<string, string> = {
  l2_placement: "L2 广告位",
  l5_tools_space: "L3 Tools 场景",
  l4_source_floor: "L4 普通广告源与底价",
  l3_traffic_group: "L4 TopOn 流量分组",
};

function hasVisualStructure(layer: string, spec: Record<string, unknown>): boolean {
  if (layer === "l2_placement") return Array.isArray(spec?.units);
  if (layer === "l3_traffic_group") return Array.isArray(spec?.groups);
  if (layer === "l4_source_floor") return Array.isArray(spec?.sources);
  if (layer === "l5_tools_space") return Array.isArray(spec?.cards);
  return false;
}

const DEFAULT_ATOM_SPECS: Record<string, Record<string, unknown>> = {
  l2_placement: { aggregator: "max", units: [] },
  l3_traffic_group: { kind: "base", groups: [] },
  l4_source_floor: { aggregator: "max", sources: [] },
  l5_tools_space: {
    config_version: 5,
    cha: "google",
    organic_splash_only_31000003: true,
    organic_only_31000003: false,
    cards: [],
  },
};

function summarizeAtomSpec(spec: Record<string, unknown>): string {
  if (Array.isArray(spec.units)) return `${spec.units.length} 个广告位角色`;
  if (Array.isArray(spec.groups)) return `${spec.kind === "extension" ? "扩展" : "基础"} · ${spec.groups.length} 个分组`;
  if (Array.isArray(spec.sources)) return `${spec.sources.length} 条广告源`;
  if (Array.isArray(spec.cards)) {
    const spaces = spec.cards.reduce((sum: number, c: unknown) => {
      if (c && typeof c === "object" && Array.isArray((c as { space_ids?: unknown[] }).space_ids)) {
        return sum + ((c as { space_ids: unknown[] }).space_ids.length || 0);
      }
      return sum;
    }, 0);
    return `V${String(spec.config_version ?? 5)} · ${spec.cards.length} 张卡 / ${spaces} 位`;
  }
  return `${Object.keys(spec).length} 字段`;
}

function cleanL5Cards(spec: L5SpecState): Record<string, unknown> {
  return {
    config_version: spec.config_version,
    cha: spec.cha,
    organic_splash_only_31000003: !!spec.organic_splash_only_31000003,
    organic_only_31000003: !!spec.organic_only_31000003,
    cards: (spec.cards || []).map((c) => ({
      primary_space_id: c.primary_space_id,
      space_ids: c.space_ids,
      ad_type: c.ad_type,
      rid_roles: (c.rid_roles || []).map((r) => {
        const out: Record<string, unknown> = { role: r.role };
        if (r.audience) out.audience = r.audience;
        if (r.organic === false) out.organic = false;
        if (r.ad_type) out.ad_type = r.ad_type;
        return out;
      }),
    })),
  };
}

export default function TemplatesPage() {
  const [tab, setTab] = useState<CenterTab>("l1_profile");
  const [l4SubTab, setL4SubTab] = useState<L4SubTab>("sources");
  const [profiles, setProfiles] = useState<ProfileItem[]>([]);
  const [accounts, setAccounts] = useState<AccountItem[]>([]);
  const [allAtoms, setAllAtoms] = useState<TemplateAtom[]>([]);
  const [bundles, setBundles] = useState<TemplateBundle[]>([]);
  const [msg, setMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  // L1 Profile Drawer (zero JSON!)
  const [profileDrawerOpen, setProfileDrawerOpen] = useState(false);
  const [editingProfileSlug, setEditingProfileSlug] = useState<string | null>(null);
  const [profileForm, setProfileForm] = useState({
    slug: "",
    display_name: "",
    category: "regular_game",
    default_mediation: "max",
    description: "",
    is_default: false,
    bindings: {} as Record<string, number>,
  });
  const [confirmDeleteProfile, setConfirmDeleteProfile] = useState<string | null>(null);

  // L2-L5 Atom Visual Editor Drawer
  const [atomDrawerOpen, setAtomDrawerOpen] = useState(false);
  const [atomEditorMode, setAtomEditorMode] = useState<"visual" | "json">("visual");
  const [atomLayer, setAtomLayer] = useState<string>("l2_placement");
  const [atomKey, setAtomKey] = useState("");
  const [editingAtomOrigin, setEditingAtomOrigin] = useState<{
    atom_key: string;
    version: number;
  } | null>(null);
  const [atomLegacyNotice, setAtomLegacyNotice] = useState<string | null>(null);
  const [atomName, setAtomName] = useState("");
  const [atomPlatform, setAtomPlatform] = useState("");
  const [atomVersion, setAtomVersion] = useState(1);
  const [atomSpec, setAtomSpec] = useState<Record<string, unknown>>({});
  const [atomJsonText, setAtomJsonText] = useState("{}");
  const [confirmDeleteAtom, setConfirmDeleteAtom] = useState<string | null>(null);

  // Bundle Visual Builder Drawer (zero JSON!)
  const [bundleDrawerOpen, setBundleDrawerOpen] = useState(false);
  const [bundleForm, setBundleForm] = useState({
    bundle_key: "",
    name: "",
    category: "regular_game",
    version: 1,
    mediation_platforms: ["max"] as string[],
    l1_profile_ref: "",
    l2_placement_refs: [] as string[],
    l3_traffic_group_refs: [] as string[],
    l4_source_floor_refs: [] as string[],
    l5_tools_space_refs: [] as string[],
  });
  const [confirmDeleteBundle, setConfirmDeleteBundle] = useState<string | null>(null);

  // Compose preview & Diff
  const [composeTarget, setComposeTarget] = useState<string | null>(null);
  const [composeResult, setComposeResult] = useState<Record<string, unknown> | null>(null);
  const [diffDrawerOpen, setDiffDrawerOpen] = useState(false);
  const [diffBefore, setDiffBefore] = useState("{}");
  const [diffAfter, setDiffAfter] = useState("{}");
  const [diffResult, setDiffResult] = useState<DiffEntry[] | null>(null);

  const refresh = useCallback(async () => {
    try {
      const [profRes, accRes, atomRes, bundleRes] = await Promise.all([
        api.listProfiles(),
        api.listAccounts(),
        api.listAtoms(),
        api.listBundles(),
      ]);
      setProfiles(profRes.profiles);
      setAccounts(accRes.accounts);
      setAllAtoms(atomRes.atoms);
      setBundles(bundleRes.bundles);
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const accountsByPlatform = useMemo(() => {
    const map: Record<string, AccountItem[]> = {};
    for (const acc of accounts) {
      (map[acc.platform] ??= []).push(acc);
    }
    return map;
  }, [accounts]);

  const atomsByLayer = useMemo(() => {
    const map: Record<string, TemplateAtom[]> = {};
    for (const a of allAtoms) {
      (map[a.layer] ??= []).push(a);
    }
    return map;
  }, [allAtoms]);

  /* -------- L1 Profile Handlers -------- */
  const openCreateProfile = () => {
    setEditingProfileSlug(null);
    setProfileForm({
      slug: "",
      display_name: "",
      category: "regular_game",
      default_mediation: "max",
      description: "",
      is_default: false,
      bindings: {},
    });
    setProfileDrawerOpen(true);
  };

  const openEditProfile = (p: ProfileItem) => {
    setEditingProfileSlug(p.slug);
    const bindings: Record<string, number> = {};
    for (const [plat, b] of Object.entries(p.bindings)) {
      bindings[plat] = b.account_id;
    }
    setProfileForm({
      slug: p.slug,
      display_name: p.display_name,
      category: p.category,
      default_mediation: p.default_mediation,
      description: p.description,
      is_default: p.is_default,
      bindings,
    });
    setProfileDrawerOpen(true);
  };

  const handleMediationChange = (nextMediation: string) => {
    setProfileForm((prev) => {
      const nextBindings = { ...prev.bindings };
      if (nextMediation !== "topon") {
        delete nextBindings.topon;
      }
      return {
        ...prev,
        default_mediation: nextMediation,
        bindings: nextBindings,
      };
    });
  };

  const handleSaveProfile = async () => {
    setMsg(null);
    try {
      const sanitizedBindings: Record<string, number> = { ...profileForm.bindings };
      if (profileForm.default_mediation !== "topon") {
        delete sanitizedBindings.topon;
      }
      await api.upsertProfile({
        ...profileForm,
        bindings: sanitizedBindings,
      });
      setProfileDrawerOpen(false);
      setMsg({ kind: "ok", text: `L1 账号组「${profileForm.display_name}」已保存。` });
      await refresh();
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleDeleteProfile = async (slug: string) => {
    setMsg(null);
    try {
      await api.deleteProfile(slug);
      setConfirmDeleteProfile(null);
      setMsg({ kind: "ok", text: `已删除 L1 账号组「${slug}」。` });
      await refresh();
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  };

  /* -------- L2-L5 Atom Handlers -------- */
  const openCreateAtom = (layer: string) => {
    const base = structuredClone(DEFAULT_ATOM_SPECS[layer] ?? {});
    setAtomLayer(layer);
    setAtomEditorMode("visual");
    setEditingAtomOrigin(null);
    setAtomLegacyNotice(null);
    setAtomKey("");
    setAtomName("");
    setAtomPlatform(layer === "l3_traffic_group" ? "topon" : "max");
    setAtomVersion(1);
    setAtomSpec(base);
    setAtomJsonText(JSON.stringify(base, null, 2));
    setAtomDrawerOpen(true);
  };

  const openEditAtom = (a: TemplateAtom) => {
    const copy = structuredClone(a.spec);
    const visualOk = hasVisualStructure(a.layer, copy);
    setAtomLayer(a.layer);
    setAtomEditorMode(visualOk ? "visual" : "json");
    setEditingAtomOrigin({ atom_key: a.atom_key, version: a.version });
    setAtomLegacyNotice(
      visualOk
        ? null
        : "该模板为历史兼容格式，已自动切至 JSON 源码查看；如需可视化表格编辑，建议新建标准模板。",
    );
    setAtomKey(a.atom_key);
    setAtomName(a.name);
    setAtomPlatform(a.platform);
    setAtomVersion(a.version);
    setAtomSpec(copy);
    setAtomJsonText(JSON.stringify(copy, null, 2));
    setAtomDrawerOpen(true);
  };

  const switchAtomMode = (nextMode: "visual" | "json") => {
    if (nextMode === "json") {
      const normalized =
        atomLayer === "l5_tools_space"
          ? cleanL5Cards(atomSpec as unknown as L5SpecState)
          : atomSpec;
      setAtomJsonText(JSON.stringify(normalized, null, 2));
      setAtomEditorMode("json");
    } else {
      try {
        const parsed = JSON.parse(atomJsonText) as Record<string, unknown>;
        setAtomSpec(parsed);
        setAtomEditorMode("visual");
      } catch (err) {
        setMsg({
          kind: "err",
          text: `JSON 格式有误，无法切回可视化表单：${err instanceof Error ? err.message : String(err)}`,
        });
      }
    }
  };

  const handleSaveAtom = async () => {
    setMsg(null);
    try {
      const specToSave =
        atomEditorMode === "json"
          ? (JSON.parse(atomJsonText) as Record<string, unknown>)
          : atomLayer === "l5_tools_space"
            ? cleanL5Cards(atomSpec as unknown as L5SpecState)
            : atomSpec;
      await api.saveAtom({
        atom_key: atomKey.trim(),
        layer: atomLayer,
        name: atomName.trim() || atomKey.trim(),
        platform: atomPlatform.trim(),
        version: atomVersion,
        spec: specToSave,
        original_atom_key: editingAtomOrigin?.atom_key,
        original_version: editingAtomOrigin?.version,
      });
      setAtomDrawerOpen(false);
      setEditingAtomOrigin(null);
      setAtomLegacyNotice(null);
      setMsg({ kind: "ok", text: `模板 ${atomKey}@${atomVersion} 已通过校验并保存。` });
      await refresh();
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleDeleteAtom = async (key: string, version: number) => {
    setMsg(null);
    try {
      await api.deleteAtom(key, version);
      setConfirmDeleteAtom(null);
      setMsg({ kind: "ok", text: `已删除模板 ${key}@${version}。` });
      await refresh();
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  };

  /* -------- Bundle Handlers -------- */
  const openCreateBundle = () => {
    setBundleForm({
      bundle_key: "",
      name: "",
      category: "regular_game",
      version: 1,
      mediation_platforms: ["max"],
      l1_profile_ref: profiles[0]?.slug ?? "",
      l2_placement_refs: [],
      l3_traffic_group_refs: [],
      l4_source_floor_refs: [],
      l5_tools_space_refs: [],
    });
    setBundleDrawerOpen(true);
  };

  const openEditBundle = (b: TemplateBundle) => {
    const refs = (b.atom_refs || {}) as Record<string, unknown>;
    setBundleForm({
      bundle_key: b.bundle_key,
      name: b.name,
      category: b.category || "regular_game",
      version: b.version,
      mediation_platforms: [...(b.mediation_platforms || [])],
      l1_profile_ref: String(refs.l1_profile_ref || ""),
      l2_placement_refs: Array.isArray(refs.l2_placement_refs) ? refs.l2_placement_refs.map(String) : [],
      l3_traffic_group_refs: Array.isArray(refs.l3_traffic_group_refs) ? refs.l3_traffic_group_refs.map(String) : [],
      l4_source_floor_refs: Array.isArray(refs.l4_source_floor_refs) ? refs.l4_source_floor_refs.map(String) : [],
      l5_tools_space_refs: Array.isArray(refs.l5_tools_space_refs) ? refs.l5_tools_space_refs.map(String) : [],
    });
    setBundleDrawerOpen(true);
  };

  const toggleBundleListRef = (
    field: "l2_placement_refs" | "l3_traffic_group_refs" | "l4_source_floor_refs" | "l5_tools_space_refs",
    ref: string,
  ) => {
    setBundleForm((prev) => {
      const exists = prev[field].includes(ref);
      return {
        ...prev,
        [field]: exists ? prev[field].filter((x) => x !== ref) : [...prev[field], ref],
      };
    });
  };

  const handleSaveBundle = async () => {
    setMsg(null);
    try {
      await api.saveBundle({
        bundle_key: bundleForm.bundle_key.trim(),
        name: bundleForm.name.trim() || bundleForm.bundle_key.trim(),
        category: bundleForm.category,
        version: bundleForm.version,
        mediation_platforms: bundleForm.mediation_platforms,
        atom_refs: {
          l1_profile_ref: bundleForm.l1_profile_ref,
          l2_placement_refs: bundleForm.l2_placement_refs,
          l3_traffic_group_refs: bundleForm.l3_traffic_group_refs,
          l4_source_floor_refs: bundleForm.l4_source_floor_refs,
          l5_tools_space_refs: bundleForm.l5_tools_space_refs,
        },
      });
      setBundleDrawerOpen(false);
      setMsg({ kind: "ok", text: `组合蓝图 ${bundleForm.bundle_key}@${bundleForm.version} 已保存。` });
      await refresh();
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleDeleteBundle = async (bundleKey: string, version: number) => {
    setMsg(null);
    try {
      await api.deleteBundle(bundleKey, version);
      setConfirmDeleteBundle(null);
      setMsg({ kind: "ok", text: `已删除组合蓝图 ${bundleKey}@${version}。` });
      await refresh();
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleCompose = async (bundleKey: string, version: number) => {
    setMsg(null);
    try {
      const res = await api.composeBundle(bundleKey, version);
      setComposeTarget(`${bundleKey}@${version}`);
      setComposeResult(res.resolved);
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleDiff = async () => {
    setMsg(null);
    try {
      const b = JSON.parse(diffBefore) as Record<string, unknown>;
      const a = JSON.parse(diffAfter) as Record<string, unknown>;
      const res = await api.diffSpecs(b, a);
      setDiffResult(res.diffs);
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  };

  const activeDbLayer =
    tab === "l2_placement"
      ? "l2_placement"
      : tab === "l3_tools"
        ? "l5_tools_space"
        : tab === "l4_sources"
          ? l4SubTab === "topon_groups"
            ? "l3_traffic_group"
            : "l4_source_floor"
          : null;
  const currentAtoms = activeDbLayer ? (atomsByLayer[activeDbLayer] ?? []) : [];
  const l4SourceCount = (atomsByLayer["l4_source_floor"] ?? []).length;
  const l4ToponGroupCount = (atomsByLayer["l3_traffic_group"] ?? []).length;

  return (
    <div>
      {msg && <Banner kind={msg.kind} text={msg.text} onClose={() => setMsg(null)} />}

      <div className="toolbar">
        <div className="tabs">
          {CENTER_TABS.map((t) => (
            <button
              key={t.key}
              className={`tab-btn ${tab === t.key ? "active" : ""}`}
              onClick={() => setTab(t.key)}
              type="button"
            >
              {t.label}
            </button>
          ))}
        </div>

        <div className="toolbar-group">
          <button className="btn btn-sm" onClick={() => setDiffDrawerOpen(true)} type="button">
            <DiffIcon size={14} />
            Diff 对比
          </button>
          <button className="btn btn-sm" onClick={() => void refresh()} type="button">
            <RefreshIcon size={14} />
            刷新
          </button>
          {tab === "l1_profile" ? (
            <button className="btn btn-primary btn-sm" onClick={openCreateProfile} type="button">
              <PlusIcon size={14} />
              新建 L1 账号组
            </button>
          ) : tab === "bundles" ? (
            <button className="btn btn-primary btn-sm" onClick={openCreateBundle} type="button">
              <PlusIcon size={14} />
              新建组合蓝图
            </button>
          ) : activeDbLayer ? (
            <button
              className="btn btn-primary btn-sm"
              onClick={() => openCreateAtom(activeDbLayer)}
              type="button"
            >
              <PlusIcon size={16} />
              新建模板
            </button>
          ) : null}
        </div>
      </div>

      {/* -------- L1 账号组（已与原品类账号组合一） -------- */}
      {tab === "l1_profile" && (
        <div className="card card-flush">
          <div className="card-header">
            <div className="card-title-group">
              <h2 className="card-title">L1 账号组（品类 → 多主体账号映射）</h2>
              <div className="card-desc">
                统一管理各品类默认选用的聚合与广告平台账号，点击「编辑」即可用下拉菜单逐平台选择 · 共 {profiles.length} 组
              </div>
            </div>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Slug</th>
                  <th>显示名称</th>
                  <th>品类</th>
                  <th>聚合平台</th>
                  <th>广告平台</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {profiles.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="empty-state">
                      暂无 L1 账号组，点击右上角「新建 L1 账号组」配置。
                    </td>
                  </tr>
                ) : (
                  profiles.map((p) => {
                    const medBinding = p.bindings[p.default_mediation];
                    const adBindings = AD_NETWORK_PLATFORMS.filter(
                      (plat) => Boolean(p.bindings[plat]),
                    );
                    return (
                    <tr key={p.id}>
                      <td className="mono">
                        <span className="cell-id">
                          {p.slug}
                          {p.is_default && <StatusPill tone="active">默认</StatusPill>}
                        </span>
                      </td>
                      <td style={{ fontWeight: 550 }}>{p.display_name}</td>
                      <td>
                        <StatusPill tone="info">
                          {CATEGORY_OPTIONS.find((c) => c.value === p.category)?.label ?? p.category}
                        </StatusPill>
                      </td>
                      <td>
                        <div className="pill-group">
                          <StatusPill tone={medBinding ? "active" : "warn"}>
                            {PLATFORM_LABELS[p.default_mediation] || p.default_mediation}:{" "}
                            {medBinding ? medBinding.account_label : "未绑定账号"}
                          </StatusPill>
                        </div>
                      </td>
                      <td>
                        {adBindings.length === 0 ? (
                          <span className="muted">未绑定</span>
                        ) : (
                          <div className="pill-group">
                            {adBindings.map((plat) => {
                              const b = p.bindings[plat];
                              const isSameAsMed =
                                (p.default_mediation === "max" && plat === "max") ||
                                (p.default_mediation === "admob" && plat === "admob");
                              return (
                                <StatusPill key={plat} tone={isSameAsMed ? "active" : "neutral"}>
                                  {plat}: {b.account_label}
                                  {isSameAsMed ? "（同聚合）" : ""}
                                </StatusPill>
                              );
                            })}
                          </div>
                        )}
                      </td>
                      <td>
                        <div className="row-actions">
                          <button className="btn btn-sm" onClick={() => openEditProfile(p)} type="button">
                            <EditIcon />
                            编辑
                          </button>
                          {confirmDeleteProfile === p.slug ? (
                            <>
                              <button
                                className="btn btn-sm btn-danger-solid"
                                onClick={() => void handleDeleteProfile(p.slug)}
                                type="button"
                              >
                                确认删除
                              </button>
                              <button
                                className="btn btn-sm btn-ghost"
                                onClick={() => setConfirmDeleteProfile(null)}
                                type="button"
                              >
                                取消
                              </button>
                            </>
                          ) : (
                            <button
                              className="btn btn-sm btn-danger"
                              onClick={() => setConfirmDeleteProfile(p.slug)}
                              type="button"
                              aria-label="删除账号组"
                            >
                              <TrashIcon />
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
      )}

      {/* -------- L2 / L3 Tools / L4 广告源（含 TopOn 专属流量分组） -------- */}
      {activeDbLayer && (
        <div className="card card-flush">
          <div className="card-header">
            <div className="card-title-group">
              <h2 className="card-title">
                {DB_LAYER_LABELS[activeDbLayer] ?? activeDbLayer} · 模板列表
              </h2>
              <div className="card-desc">
                {activeDbLayer === "l3_traffic_group"
                  ? "流量分组为 TopOn 聚合专属设置，与普通广告源独立维护；新建模板默认绑定 TopOn 平台。"
                  : "点击「编辑」即可打开可视化表单/表格编辑器（同时保留可选 JSON 源码模式）"}{" "}
                · 共 {currentAtoms.length} 条
              </div>
            </div>

            {tab === "l4_sources" && (
              <div className="segmented" role="tablist" aria-label="L4 广告源分类">
                <button
                  className={`seg-btn ${l4SubTab === "sources" ? "active" : ""}`}
                  onClick={() => setL4SubTab("sources")}
                  type="button"
                >
                  普通广告源与底价（{l4SourceCount}）
                </button>
                <button
                  className={`seg-btn ${l4SubTab === "topon_groups" ? "active" : ""}`}
                  onClick={() => setL4SubTab("topon_groups")}
                  type="button"
                >
                  TopOn 流量分组（{l4ToponGroupCount}）
                </button>
              </div>
            )}
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Key / 版本</th>
                  <th>名称</th>
                  <th>平台</th>
                  <th>内容摘要</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {currentAtoms.length === 0 ? (
                  <tr>
                    <td colSpan={5} className="empty-state">
                      本层暂无模板，点击右上角「新建模板」添加。
                    </td>
                  </tr>
                ) : (
                  currentAtoms.map((a) => {
                    const idTag = `${a.atom_key}@${a.version}`;
                    return (
                      <tr key={idTag}>
                        <td className="mono">
                          <span className="cell-id">
                            {idTag}
                            <CopyButton text={idTag} />
                          </span>
                        </td>
                        <td style={{ fontWeight: 550 }}>{a.name}</td>
                        <td>
                          {a.platform ? (
                            <StatusPill tone="info">{a.platform}</StatusPill>
                          ) : (
                            <span className="muted">通用</span>
                          )}
                        </td>
                        <td className="secondary">{summarizeAtomSpec(a.spec)}</td>
                        <td>
                          <div className="row-actions">
                            <button className="btn btn-sm btn-primary" onClick={() => openEditAtom(a)} type="button">
                              <EditIcon />
                              编辑
                            </button>
                            {confirmDeleteAtom === idTag ? (
                              <>
                                <button
                                  className="btn btn-sm btn-danger-solid"
                                  onClick={() => void handleDeleteAtom(a.atom_key, a.version)}
                                  type="button"
                                >
                                  确认删除
                                </button>
                                <button
                                  className="btn btn-sm btn-ghost"
                                  onClick={() => setConfirmDeleteAtom(null)}
                                  type="button"
                                >
                                  取消
                                </button>
                              </>
                            ) : (
                              <button
                                className="btn btn-sm btn-danger"
                                onClick={() => setConfirmDeleteAtom(idTag)}
                                type="button"
                                aria-label="删除模板"
                              >
                                <TrashIcon />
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
      )}

      {/* -------- 组合蓝图（5 层可视化拼接器） -------- */}
      {tab === "bundles" && (
        <div className="card card-flush">
          <div className="card-header">
            <div className="card-title-group">
              <h2 className="card-title">组合蓝图</h2>
              <div className="card-desc">
                按工作流顺序拼装 L1 账号组、L2 广告位、L3 Tools 场景与 L4 广告源 · 共 {bundles.length} 个
              </div>
            </div>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Bundle Key / 版本</th>
                  <th>名称</th>
                  <th>品类</th>
                  <th>聚合平台</th>
                  <th>已引用层</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {bundles.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="empty-state">
                      暂无组合蓝图，点击右上角「新建组合蓝图」拼接。
                    </td>
                  </tr>
                ) : (
                  bundles.map((b) => {
                    const idTag = `${b.bundle_key}@${b.version}`;
                    const refs = (b.atom_refs || {}) as Record<string, unknown>;
                    const countOf = (k: string) => (Array.isArray(refs[k]) ? refs[k].length : 0);
                    return (
                      <tr key={idTag}>
                        <td className="mono">{idTag}</td>
                        <td style={{ fontWeight: 550 }}>{b.name}</td>
                        <td>
                          <StatusPill tone="info">
                            {CATEGORY_OPTIONS.find((c) => c.value === b.category)?.label ?? (b.category || "-")}
                          </StatusPill>
                        </td>
                        <td>
                          <div className="pill-group">
                            {b.mediation_platforms.map((mp) => (
                              <StatusPill key={mp} tone="active">{mp}</StatusPill>
                            ))}
                          </div>
                        </td>
                        <td className="mono secondary" style={{ fontSize: 12 }}>
                          L1:{refs.l1_profile_ref ? 1 : 0} · L2:{countOf("l2_placement_refs")} · L3 Tools:{countOf("l5_tools_space_refs")} · L4 源:{countOf("l4_source_floor_refs")} · TopOn分组:{countOf("l3_traffic_group_refs")}
                        </td>
                        <td>
                          <div className="row-actions">
                            <button className="btn btn-sm" onClick={() => openEditBundle(b)} type="button">
                              <EditIcon />
                              编辑
                            </button>
                            <button
                              className="btn btn-sm btn-primary"
                              onClick={() => void handleCompose(b.bundle_key, b.version)}
                              type="button"
                            >
                              <EyeIcon />
                              展开预览
                            </button>
                            {confirmDeleteBundle === idTag ? (
                              <>
                                <button
                                  className="btn btn-sm btn-danger-solid"
                                  onClick={() => void handleDeleteBundle(b.bundle_key, b.version)}
                                  type="button"
                                >
                                  确认删除
                                </button>
                                <button
                                  className="btn btn-sm btn-ghost"
                                  onClick={() => setConfirmDeleteBundle(null)}
                                  type="button"
                                >
                                  取消
                                </button>
                              </>
                            ) : (
                              <button
                                className="btn btn-sm btn-danger"
                                onClick={() => setConfirmDeleteBundle(idTag)}
                                type="button"
                                aria-label="删除蓝图"
                              >
                                <TrashIcon />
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
      )}

      {/* ==================== L1 账号组可视化编辑抽屉 ==================== */}
      <Drawer
        open={profileDrawerOpen}
        title={editingProfileSlug ? `编辑 L1 账号组 · ${editingProfileSlug}` : "新建 L1 账号组"}
        subtitle="通过下拉框为每个平台指定默认账号，无需手写 JSON。"
        wide
        onClose={() => setProfileDrawerOpen(false)}
        footer={
          <>
            <button className="btn" onClick={() => setProfileDrawerOpen(false)} type="button">
              取消
            </button>
            <button
              className="btn btn-primary"
              disabled={!profileForm.slug.trim() || !profileForm.display_name.trim()}
              onClick={() => void handleSaveProfile()}
              type="button"
            >
              保存 L1 账号组
            </button>
          </>
        }
      >
        <div className="form-stack">
          <div className="form-grid">
            <div className="field">
              <label>唯一标识</label>
              <input
                className="mono"
                value={profileForm.slug}
                onChange={(e) => setProfileForm({ ...profileForm, slug: e.target.value })}
                placeholder="例如 regular-game-alpha"
              />
            </div>
            <div className="field">
              <label>显示名称</label>
              <input
                value={profileForm.display_name}
                onChange={(e) => setProfileForm({ ...profileForm, display_name: e.target.value })}
                placeholder="例如 常规游戏主力组"
              />
            </div>
            <div className="field">
              <label>品类</label>
              <select
                value={profileForm.category}
                onChange={(e) => setProfileForm({ ...profileForm, category: e.target.value })}
              >
                {CATEGORY_OPTIONS.map((c) => (
                  <option key={c.value} value={c.value}>{c.label}</option>
                ))}
              </select>
            </div>
            <div className="field">
              <label>备注说明（可选）</label>
              <input
                value={profileForm.description}
                onChange={(e) => setProfileForm({ ...profileForm, description: e.target.value })}
              />
            </div>
          </div>

          <div className="field">
            <label className="check-pill" style={{ width: "fit-content" }}>
              <input
                type="checkbox"
                checked={profileForm.is_default}
                onChange={(e) => setProfileForm({ ...profileForm, is_default: e.target.checked })}
              />
              设为该品类默认 L1 账号组
            </label>
          </div>

          {/* Section 1: 聚合平台（3 选 1） */}
          <div className="sub-card">
            <div className="sub-card-head">
              <span className="sub-card-title">1. 聚合平台（3 选 1）</span>
            </div>
            <div className="mediation-row">
              <div className="field">
                <label>选择聚合平台</label>
                <div className="mediation-picker" role="radiogroup" aria-label="选择聚合平台">
                  {MEDIATION_PLATFORMS.map((plat) => (
                    <button
                      key={plat}
                      type="button"
                      role="radio"
                      aria-checked={profileForm.default_mediation === plat}
                      className={`mediation-option ${
                        profileForm.default_mediation === plat ? "active" : ""
                      }`}
                      onClick={() => handleMediationChange(plat)}
                    >
                      {PLATFORM_LABELS[plat] || plat}
                    </button>
                  ))}
                </div>
              </div>
              <div className="field">
                <label>聚合平台账号</label>
                <select
                  value={profileForm.bindings[profileForm.default_mediation] ?? ""}
                  onChange={(e) => {
                    const raw = e.target.value;
                    const med = profileForm.default_mediation;
                    setProfileForm((prev) => {
                      const next = { ...prev.bindings };
                      if (!raw) delete next[med];
                      else next[med] = Number(raw);
                      return { ...prev, bindings: next };
                    });
                  }}
                >
                  <option value="">— 请选择聚合账号 —</option>
                  {(accountsByPlatform[profileForm.default_mediation] ?? []).map((acc) => (
                    <option key={acc.id} value={acc.id}>
                      {acc.label} (#{acc.id})
                    </option>
                  ))}
                </select>
              </div>
            </div>
            {(profileForm.default_mediation === "max" ||
              profileForm.default_mediation === "admob") && (
              <span className="field-hint">
                当前聚合平台为 {PLATFORM_LABELS[profileForm.default_mediation]}，下方广告平台中的对应项已自动锁定为此账号。
              </span>
            )}
          </div>

          {/* Section 2: 广告平台账号绑定 */}
          <div className="sub-card">
            <div className="sub-card-head">
              <span className="sub-card-title">2. 广告平台账号绑定</span>
            </div>
            <div className="binding-grid">
              {AD_NETWORK_PLATFORMS.map((plat) => {
                const options = accountsByPlatform[plat] ?? [];
                const isLocked =
                  (profileForm.default_mediation === "max" && plat === "max") ||
                  (profileForm.default_mediation === "admob" && plat === "admob");
                const selectedId = profileForm.bindings[plat] ?? "";
                return (
                  <div className="field" key={plat}>
                    <label className={isLocked ? "locked-field-label" : undefined}>
                      <span>{PLATFORM_LABELS[plat]}</span>
                      {isLocked && <StatusPill tone="active">已锁定 · 跟随聚合</StatusPill>}
                    </label>
                    <select
                      value={selectedId}
                      disabled={isLocked}
                      className={isLocked ? "locked-select" : undefined}
                      onChange={(e) => {
                        const raw = e.target.value;
                        setProfileForm((prev) => {
                          const next = { ...prev.bindings };
                          if (!raw) delete next[plat];
                          else next[plat] = Number(raw);
                          return { ...prev, bindings: next };
                        });
                      }}
                    >
                      <option value="">
                        {isLocked ? "— 请先在上方选择聚合账号 —" : "— 不绑定 —"}
                      </option>
                      {options.map((acc) => (
                        <option key={acc.id} value={acc.id}>
                          {acc.label} (#{acc.id})
                        </option>
                      ))}
                    </select>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      </Drawer>

      {/* ==================== L2–L5 可视化模板编辑抽屉 ==================== */}
      <Drawer
        open={atomDrawerOpen}
        title={
          editingAtomOrigin
            ? `编辑模板 · ${editingAtomOrigin.atom_key}@${editingAtomOrigin.version}`
            : `新建模板 · ${DB_LAYER_LABELS[atomLayer] ?? atomLayer}`
        }
        subtitle="支持可视化表单/表格编辑，保存前自动执行后端校验。"
        wide
        onClose={() => setAtomDrawerOpen(false)}
        footer={
          <>
            <button className="btn" onClick={() => setAtomDrawerOpen(false)} type="button">
              取消
            </button>
            <button
              className="btn btn-primary"
              disabled={!atomKey.trim()}
              onClick={() => void handleSaveAtom()}
              type="button"
            >
              校验并保存
            </button>
          </>
        }
      >
        <div className="form-stack">
          <div className="drawer-top-bar">
            <div className="segmented">
              <button
                className={`seg-btn ${atomEditorMode === "visual" ? "active" : ""}`}
                onClick={() => switchAtomMode("visual")}
                type="button"
              >
                可视化表单
              </button>
              <button
                className={`seg-btn ${atomEditorMode === "json" ? "active" : ""}`}
                onClick={() => switchAtomMode("json")}
                type="button"
              >
                JSON 源码
              </button>
            </div>
            <StatusPill tone="info">{DB_LAYER_LABELS[atomLayer] ?? atomLayer}</StatusPill>
          </div>

          {atomLegacyNotice && (
            <Banner kind="err" text={atomLegacyNotice} onClose={() => setAtomLegacyNotice(null)} />
          )}

          <div className="form-grid">
            <div className="field">
              <label>模板 Key</label>
              <input
                className="mono"
                value={atomKey}
                onChange={(e) => setAtomKey(e.target.value)}
                placeholder="例如 max-v5-15roles"
              />
              {editingAtomOrigin && (
                <span className="field-hint">
                  支持修改 Key，保存后自动同步引用该模板的组合蓝图
                </span>
              )}
            </div>
            <div className="field">
              <label>显示名称</label>
              <input
                value={atomName}
                onChange={(e) => setAtomName(e.target.value)}
                placeholder="中文描述"
              />
            </div>
            <div className="field">
              <label>适用平台</label>
              <select value={atomPlatform} onChange={(e) => setAtomPlatform(e.target.value)}>
                <option value="">通用</option>
                {MEDIATION_OPTIONS.map((m) => (
                  <option key={m.value} value={m.value}>{m.label}</option>
                ))}
              </select>
            </div>
            <div className="field">
              <label>版本号</label>
              <input
                type="number"
                min={1}
                value={atomVersion}
                onChange={(e) => setAtomVersion(Number(e.target.value) || 1)}
              />
            </div>
          </div>

          {atomEditorMode === "json" ? (
            <div className="field">
              <label>JSON 源码</label>
              <textarea
                className="code"
                style={{ minHeight: 380 }}
                value={atomJsonText}
                onChange={(e) => setAtomJsonText(e.target.value)}
              />
            </div>
          ) : atomLayer === "l2_placement" ? (
            <L2PlacementEditor
              value={atomSpec as unknown as L2SpecState}
              onChange={(next) => setAtomSpec(next as unknown as Record<string, unknown>)}
            />
          ) : atomLayer === "l3_traffic_group" ? (
            <L3TrafficGroupEditor
              value={atomSpec as unknown as L3SpecState}
              onChange={(next) => setAtomSpec(next as unknown as Record<string, unknown>)}
            />
          ) : atomLayer === "l4_source_floor" ? (
            <L4SourceFloorEditor
              value={atomSpec as unknown as L4SpecState}
              onChange={(next) => setAtomSpec(next as unknown as Record<string, unknown>)}
            />
          ) : atomLayer === "l5_tools_space" ? (
            <L5ToolsSpaceEditor
              value={atomSpec as unknown as L5SpecState}
              onChange={(next) => setAtomSpec(next as unknown as Record<string, unknown>)}
            />
          ) : null}
        </div>
      </Drawer>

      {/* ==================== 组合蓝图可视化拼接抽屉 ==================== */}
      <Drawer
        open={bundleDrawerOpen}
        title={bundleForm.bundle_key ? `编辑组合蓝图 · ${bundleForm.bundle_key}` : "新建组合蓝图"}
        subtitle="勾选 L1–L5 模块拼装成可直接执行的聚合配置蓝图。"
        wide
        onClose={() => setBundleDrawerOpen(false)}
        footer={
          <>
            <button className="btn" onClick={() => setBundleDrawerOpen(false)} type="button">
              取消
            </button>
            <button
              className="btn btn-primary"
              disabled={!bundleForm.bundle_key.trim()}
              onClick={() => void handleSaveBundle()}
              type="button"
            >
              保存蓝图
            </button>
          </>
        }
      >
        <div className="form-stack">
          <div className="form-grid">
            <div className="field">
              <label>Bundle Key</label>
              <input
                className="mono"
                value={bundleForm.bundle_key}
                onChange={(e) => setBundleForm({ ...bundleForm, bundle_key: e.target.value })}
                placeholder="例如 max-v5-regular-game"
              />
            </div>
            <div className="field">
              <label>显示名称</label>
              <input
                value={bundleForm.name}
                onChange={(e) => setBundleForm({ ...bundleForm, name: e.target.value })}
              />
            </div>
            <div className="field">
              <label>品类</label>
              <select
                value={bundleForm.category}
                onChange={(e) => setBundleForm({ ...bundleForm, category: e.target.value })}
              >
                {CATEGORY_OPTIONS.map((c) => (
                  <option key={c.value} value={c.value}>{c.label}</option>
                ))}
              </select>
            </div>
            <div className="field">
              <label>版本号</label>
              <input
                type="number"
                min={1}
                value={bundleForm.version}
                onChange={(e) => setBundleForm({ ...bundleForm, version: Number(e.target.value) || 1 })}
              />
            </div>
          </div>

          <div className="field">
            <label>目标聚合平台</label>
            <div className="chip-row">
              {MEDIATION_OPTIONS.map((m) => {
                const active = bundleForm.mediation_platforms.includes(m.value);
                return (
                  <button
                    key={m.value}
                    className={`chip-btn ${active ? "active" : ""}`}
                    type="button"
                    onClick={() =>
                      setBundleForm((prev) => ({
                        ...prev,
                        mediation_platforms: active
                          ? prev.mediation_platforms.filter((x) => x !== m.value)
                          : [...prev.mediation_platforms, m.value],
                      }))
                    }
                  >
                    {m.label}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="sub-card">
            <div className="field">
              <label>L1 账号组</label>
              <select
                value={bundleForm.l1_profile_ref}
                onChange={(e) => setBundleForm({ ...bundleForm, l1_profile_ref: e.target.value })}
              >
                <option value="">— 不指定 —</option>
                {profiles.map((p) => (
                  <option key={p.slug} value={p.slug}>
                    {p.display_name} ({p.slug})
                  </option>
                ))}
              </select>
            </div>

            {(
              [
                ["l2_placement", "l2_placement_refs", "L2 广告位模板"],
                ["l5_tools_space", "l5_tools_space_refs", "L3 Tools 场景模板"],
                ["l4_source_floor", "l4_source_floor_refs", "L4 普通广告源与底价模板"],
                ["l3_traffic_group", "l3_traffic_group_refs", "L4 TopOn 流量分组模板（仅 TopOn 聚合需选）"],
              ] as const
            ).map(([layerKey, refField, title]) => {
              const list = atomsByLayer[layerKey] ?? [];
              return (
                <div className="field" key={layerKey}>
                  <label>{title}</label>
                  {list.length === 0 ? (
                    <span className="muted" style={{ fontSize: 14 }}>该层暂无可用模板</span>
                  ) : (
                    <div className="chip-row">
                      {list.map((a) => {
                        const ref = `${a.atom_key}@${a.version}`;
                        const active = bundleForm[refField].includes(ref);
                        return (
                          <button
                            key={ref}
                            className={`chip-btn ${active ? "active" : ""}`}
                            type="button"
                            onClick={() => toggleBundleListRef(refField, ref)}
                          >
                            {a.name} ({ref})
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      </Drawer>

      {/* ==================== 蓝图展开预览抽屉 ==================== */}
      <Drawer
        open={composeResult !== null}
        title={composeTarget ? `蓝图展开预览 · ${composeTarget}` : "蓝图展开预览"}
        subtitle="实时组合 L1–L5 模板得到的完整执行快照。"
        wide
        onClose={() => {
          setComposeResult(null);
          setComposeTarget(null);
        }}
        footer={
          <>
            {composeResult && (
              <CopyButton text={JSON.stringify(composeResult, null, 2)} label="复制 JSON" />
            )}
            <button
              className="btn btn-primary"
              onClick={() => {
                setComposeResult(null);
                setComposeTarget(null);
              }}
              type="button"
            >
              完成
            </button>
          </>
        }
      >
        {composeResult && (
          <pre className="json-box" style={{ maxHeight: "72vh" }}>
            {JSON.stringify(composeResult, null, 2)}
          </pre>
        )}
      </Drawer>

      {/* ==================== JSON Diff 抽屉 ==================== */}
      <Drawer
        open={diffDrawerOpen}
        title="结构化 JSON Diff 对比"
        subtitle="用于在修改或删除模板前确认精准字段差异。"
        wide
        onClose={() => setDiffDrawerOpen(false)}
        footer={
          <>
            <button className="btn" onClick={() => setDiffDrawerOpen(false)} type="button">
              关闭
            </button>
            <button className="btn btn-primary" onClick={() => void handleDiff()} type="button">
              计算差异
            </button>
          </>
        }
      >
        <div className="form-stack">
          <div className="split-2">
            <div className="field">
              <label>变更前 JSON</label>
              <textarea
                className="code"
                style={{ minHeight: 220 }}
                value={diffBefore}
                onChange={(e) => setDiffBefore(e.target.value)}
              />
            </div>
            <div className="field">
              <label>变更后 JSON</label>
              <textarea
                className="code"
                style={{ minHeight: 220 }}
                value={diffAfter}
                onChange={(e) => setDiffAfter(e.target.value)}
              />
            </div>
          </div>

          {diffResult && (
            <div>
              <div style={{ marginBottom: 8, fontWeight: 600 }}>
                差异结果（{diffResult.length} 处）
              </div>
              <pre className="json-box" style={{ maxHeight: 280 }}>
                {JSON.stringify(diffResult, null, 2)}
              </pre>
            </div>
          )}
        </div>
      </Drawer>
    </div>
  );
}
