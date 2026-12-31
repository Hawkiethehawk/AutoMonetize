import { useMemo, useState } from "react";
import {
  AD_FORMAT_OPTIONS,
  MEDIATION_OPTIONS,
  MIX_FORMAT_OPTIONS,
  PLATFORM_LIST,
  TOOLS_AD_TYPE_OPTIONS,
} from "./platformSchemas";
import { PlusIcon, TrashIcon } from "./Ui";

/* ---------------- L2 Placement Editor ---------------- */

export interface L2UnitRow {
  role: string;
  name_template: string;
  ad_format: string;
  is_shared: boolean;
  template_size: string;
  wave: number;
}

export interface L2SpecState {
  aggregator: string;
  units: L2UnitRow[];
}

export function L2PlacementEditor({
  value,
  onChange,
}: {
  value: L2SpecState;
  onChange: (next: L2SpecState) => void;
}) {
  const units = Array.isArray(value?.units) ? value.units : [];
  const aggregator = value?.aggregator || "max";

  const updateRow = (idx: number, patch: Partial<L2UnitRow>) => {
    const nextUnits = units.map((u, i) => (i === idx ? { ...u, ...patch } : u));
    onChange({ ...value, aggregator, units: nextUnits });
  };

  const addRow = () => {
    onChange({
      ...value,
      aggregator,
      units: [
        ...units,
        {
          role: "",
          name_template: "GP_applovin_{product_id}_new_0",
          ad_format: "interstitial",
          is_shared: false,
          template_size: "custom_template_1",
          wave: 1,
        },
      ],
    });
  };

  const removeRow = (idx: number) => {
    onChange({ ...value, aggregator, units: units.filter((_, i) => i !== idx) });
  };

  return (
    <div className="form-stack">
      <div className="toolbar" style={{ marginBottom: 0 }}>
        <div className="field" style={{ minWidth: 200 }}>
          <label>所属聚合平台</label>
          <select
            value={aggregator}
            onChange={(e) => onChange({ ...value, aggregator: e.target.value, units })}
          >
            {MEDIATION_OPTIONS.map((m) => (
              <option key={m.value} value={m.value}>{m.label}</option>
            ))}
          </select>
        </div>
        <button className="btn btn-primary btn-sm" onClick={addRow} type="button" style={{ alignSelf: "flex-end" }}>
          <PlusIcon size={14} />
          添加广告位
        </button>
      </div>

      <div className="editor-table">
        <table>
          <thead>
            <tr>
              <th>广告位角色</th>
              <th>名称模板</th>
              <th>广告格式</th>
              <th style={{ width: 80 }}>波次</th>
              <th style={{ width: 64, textAlign: "center" }}>共享</th>
              <th style={{ width: 52 }} />
            </tr>
          </thead>
          <tbody>
            {units.length === 0 ? (
              <tr><td colSpan={6} className="empty-state">暂无广告位，点击右上角「添加广告位」。</td></tr>
            ) : (
              units.map((u, idx) => (
                <tr key={idx}>
                  <td>
                    <input
                      className="mono"
                      value={u.role}
                      placeholder="例如 inter_old"
                      onChange={(e) => updateRow(idx, { role: e.target.value })}
                    />
                  </td>
                  <td>
                    <input
                      className="mono"
                      value={u.name_template}
                      placeholder="{code}_{role}"
                      onChange={(e) => updateRow(idx, { name_template: e.target.value })}
                    />
                  </td>
                  <td>
                    <select
                      value={u.ad_format}
                      onChange={(e) => updateRow(idx, { ad_format: e.target.value })}
                    >
                      {AD_FORMAT_OPTIONS.map((opt) => (
                        <option key={opt.value} value={opt.value}>{opt.label}</option>
                      ))}
                    </select>
                  </td>
                  <td>
                    <input
                      type="number"
                      min={1}
                      value={u.wave}
                      onChange={(e) => updateRow(idx, { wave: Number(e.target.value) || 1 })}
                    />
                  </td>
                  <td style={{ textAlign: "center" }}>
                    <input
                      type="checkbox"
                      checked={!!u.is_shared}
                      onChange={(e) => updateRow(idx, { is_shared: e.target.checked })}
                    />
                  </td>
                  <td>
                    <button
                      className="btn btn-sm btn-danger"
                      onClick={() => removeRow(idx)}
                      type="button"
                      aria-label="删除行"
                    >
                      <TrashIcon />
                    </button>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/* ---------------- L3 Traffic Group Editor ---------------- */

export interface L3GroupRow {
  name: string;
  priority: number;
  countries: string[];
  exclude_countries: boolean;
  install_age_op: number | null;
  install_age_hours: number | null;
}

export interface L3SpecState {
  kind: string;
  groups: L3GroupRow[];
}

export function L3TrafficGroupEditor({
  value,
  onChange,
}: {
  value: L3SpecState;
  onChange: (next: L3SpecState) => void;
}) {
  const groups = Array.isArray(value?.groups) ? value.groups : [];
  const kind = value?.kind || "base";

  const updateRow = (idx: number, patch: Partial<L3GroupRow>) => {
    const nextGroups = groups.map((g, i) => (i === idx ? { ...g, ...patch } : g));
    onChange({ ...value, kind, groups: nextGroups });
  };

  const addRow = () => {
    onChange({
      ...value,
      kind,
      groups: [
        ...groups,
        {
          name: "",
          priority: groups.length + 1,
          countries: [],
          exclude_countries: false,
          install_age_op: null,
          install_age_hours: null,
        },
      ],
    });
  };

  const removeRow = (idx: number) => {
    onChange({ ...value, kind, groups: groups.filter((_, i) => i !== idx) });
  };

  return (
    <div className="form-stack">
      <div className="toolbar" style={{ marginBottom: 0 }}>
        <div className="field" style={{ minWidth: 200 }}>
          <label>分组类型</label>
          <select value={kind} onChange={(e) => onChange({ ...value, kind: e.target.value, groups })}>
            <option value="base">基础分组</option>
            <option value="extension">扩展分组</option>
          </select>
        </div>
        <button className="btn btn-primary btn-sm" onClick={addRow} type="button" style={{ alignSelf: "flex-end" }}>
          <PlusIcon size={14} />
          添加分组
        </button>
      </div>

      <div className="editor-table">
        <table>
          <thead>
            <tr>
              <th>分组名称</th>
              <th style={{ width: 80 }}>优先级</th>
              <th>国家代码（逗号分隔，空=全球）</th>
              <th style={{ width: 64, textAlign: "center" }}>排除</th>
              <th style={{ width: 120 }}>新老用户</th>
              <th style={{ width: 84 }}>小时数</th>
              <th style={{ width: 52 }} />
            </tr>
          </thead>
          <tbody>
            {groups.length === 0 ? (
              <tr><td colSpan={7} className="empty-state">暂无流量分组，点击右上角「添加分组」。</td></tr>
            ) : (
              groups.map((g, idx) => (
                <tr key={idx}>
                  <td>
                    <input
                      value={g.name}
                      placeholder="例如 us-new"
                      onChange={(e) => updateRow(idx, { name: e.target.value })}
                    />
                  </td>
                  <td>
                    <input
                      type="number"
                      min={0}
                      value={g.priority}
                      onChange={(e) => updateRow(idx, { priority: Number(e.target.value) || 0 })}
                    />
                  </td>
                  <td>
                    <input
                      className="mono"
                      value={(g.countries || []).join(", ")}
                      placeholder="US, CA, GB"
                      onChange={(e) =>
                        updateRow(idx, {
                          countries: e.target.value
                            .split(",")
                            .map((s) => s.trim().toUpperCase())
                            .filter(Boolean),
                        })
                      }
                    />
                  </td>
                  <td style={{ textAlign: "center" }}>
                    <input
                      type="checkbox"
                      checked={!!g.exclude_countries}
                      onChange={(e) => updateRow(idx, { exclude_countries: e.target.checked })}
                    />
                  </td>
                  <td>
                    <select
                      value={g.install_age_op ?? ""}
                      onChange={(e) =>
                        updateRow(idx, {
                          install_age_op: e.target.value === "" ? null : Number(e.target.value),
                        })
                      }
                    >
                      <option value="">不限</option>
                      <option value="8">新用户 (8)</option>
                      <option value="7">老用户 (7)</option>
                    </select>
                  </td>
                  <td>
                    <input
                      type="number"
                      min={0}
                      value={g.install_age_hours ?? ""}
                      placeholder="-"
                      disabled={g.install_age_op === null}
                      onChange={(e) =>
                        updateRow(idx, {
                          install_age_hours: e.target.value === "" ? null : Number(e.target.value),
                        })
                      }
                    />
                  </td>
                  <td>
                    <button
                      className="btn btn-sm btn-danger"
                      onClick={() => removeRow(idx)}
                      type="button"
                      aria-label="删除分组"
                    >
                      <TrashIcon />
                    </button>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/* ---------------- L4 Source & Floor Editor ---------------- */

export interface L4SourceRow {
  placement_role: string;
  network_platform: string;
  traffic_group?: string;
  nw_firm_id?: number | null;
  bidding: boolean;
  mix_format: string;
  count: number;
  floors_usd: (number | null)[];
  setup_sw: number;
}

export interface L4SpecState {
  aggregator: string;
  sources: L4SourceRow[];
}

export function L4SourceFloorEditor({
  value,
  onChange,
}: {
  value: L4SpecState;
  onChange: (next: L4SpecState) => void;
}) {
  const [roleFilter, setRoleFilter] = useState("");
  const [groupFilter, setGroupFilter] = useState("");
  const [netFilter, setNetFilter] = useState("");
  const [quickRole, setQuickRole] = useState("");
  const [quickNet, setQuickNet] = useState("mintegral");

  const sources = useMemo(
    () => (Array.isArray(value?.sources) ? value.sources : []),
    [value?.sources],
  );
  const aggregator = value?.aggregator || "max";

  const roles = useMemo(
    () => Array.from(new Set(sources.map((s) => s.placement_role).filter(Boolean))).sort(),
    [sources],
  );
  const groups = useMemo(
    () => Array.from(new Set(sources.map((s) => s.traffic_group || "").filter(Boolean))).sort(),
    [sources],
  );
  const showGroupCol = aggregator === "topon" || groups.length > 0;
  const nets = useMemo(
    () => Array.from(new Set(sources.map((s) => s.network_platform).filter(Boolean))).sort(),
    [sources],
  );

  const visibleIndices = useMemo(() => {
    const idxs: number[] = [];
    sources.forEach((s, i) => {
      if (roleFilter && s.placement_role !== roleFilter) return;
      if (groupFilter === "__all__" && (s.traffic_group || "")) return;
      if (groupFilter && groupFilter !== "__all__" && (s.traffic_group || "") !== groupFilter) {
        return;
      }
      if (netFilter && s.network_platform !== netFilter) return;
      idxs.push(i);
    });
    return idxs;
  }, [sources, roleFilter, groupFilter, netFilter]);

  const updateRow = (idx: number, patch: Partial<L4SourceRow>) => {
    const nextSources = sources.map((s, i) => (i === idx ? { ...s, ...patch } : s));
    onChange({ ...value, aggregator, sources: nextSources });
  };

  const addSingle = () => {
    onChange({
      ...value,
      aggregator,
      sources: [
        ...sources,
        {
          placement_role: quickRole.trim() || roleFilter || "inter_old",
          network_platform: quickNet,
          traffic_group: groupFilter && groupFilter !== "__all__" ? groupFilter : "",
          bidding: true,
          mix_format: "none",
          count: 1,
          floors_usd: [],
          setup_sw: 1,
        },
      ],
    });
  };

  const addForAllRoles = () => {
    const targetRoles = roles.length > 0 ? roles : ["inter_old"];
    const targetGroup = groupFilter && groupFilter !== "__all__" ? groupFilter : "";
    const existing = new Set(
      sources.map((s) => `${s.placement_role}::${s.traffic_group || ""}::${s.network_platform}`),
    );
    const additions: L4SourceRow[] = [];
    for (const r of targetRoles) {
      if (!existing.has(`${r}::${targetGroup}::${quickNet}`)) {
        additions.push({
          placement_role: r,
          network_platform: quickNet,
          traffic_group: targetGroup,
          bidding: true,
          mix_format: "none",
          count: 1,
          floors_usd: [],
          setup_sw: 1,
        });
      }
    }
    if (additions.length > 0) {
      onChange({ ...value, aggregator, sources: [...sources, ...additions] });
    }
  };

  const removeRow = (idx: number) => {
    onChange({ ...value, aggregator, sources: sources.filter((_, i) => i !== idx) });
  };

  const networkOptions = PLATFORM_LIST.filter((p) => p.role !== "aggregator" || p.key === "admob");

  return (
    <div className="form-stack">
      <div className="toolbar" style={{ marginBottom: 0 }}>
        <div className="toolbar-group">
          <div className="field" style={{ minWidth: 140 }}>
            <label>所属聚合</label>
            <select
              value={aggregator}
              onChange={(e) => onChange({ ...value, aggregator: e.target.value, sources })}
            >
              {MEDIATION_OPTIONS.map((m) => (
                <option key={m.value} value={m.value}>{m.label}</option>
              ))}
            </select>
          </div>
          <div className="field" style={{ minWidth: 150 }}>
            <label>筛选角色</label>
            <select value={roleFilter} onChange={(e) => setRoleFilter(e.target.value)}>
              <option value="">全部角色 ({roles.length})</option>
              {roles.map((r) => (
                <option key={r} value={r}>{r}</option>
              ))}
            </select>
          </div>
          {showGroupCol && (
            <div className="field" style={{ minWidth: 150 }}>
              <label>筛选流量分组</label>
              <select value={groupFilter} onChange={(e) => setGroupFilter(e.target.value)}>
                <option value="">全部分组 ({groups.length})</option>
                <option value="__all__">通用（全分组）</option>
                {groups.map((g) => (
                  <option key={g} value={g}>{g}</option>
                ))}
              </select>
            </div>
          )}
          <div className="field" style={{ minWidth: 150 }}>
            <label>筛选广告平台</label>
            <select value={netFilter} onChange={(e) => setNetFilter(e.target.value)}>
              <option value="">全部平台 ({nets.length})</option>
              {nets.map((n) => (
                <option key={n} value={n}>{n}</option>
              ))}
            </select>
          </div>
        </div>
        <span className="muted" style={{ alignSelf: "flex-end", fontSize: 14 }}>
          显示 {visibleIndices.length} / {sources.length} 条
        </span>
      </div>

      <div className="quick-add-bar">
        <span className="muted" style={{ fontSize: 14, fontWeight: 600 }}>快捷添加：</span>
        <input
          className="mono"
          style={{ width: 150, padding: "5px 8px" }}
          value={quickRole}
          onChange={(e) => setQuickRole(e.target.value)}
          placeholder="广告位角色"
        />
        <select
          style={{ padding: "5px 8px" }}
          value={quickNet}
          onChange={(e) => setQuickNet(e.target.value)}
        >
          {networkOptions.map((n) => (
            <option key={n.key} value={n.key}>{n.label}</option>
          ))}
        </select>
        <button className="btn btn-sm btn-primary" onClick={addSingle} type="button">
          <PlusIcon size={13} />
          添加单条
        </button>
        <button className="btn btn-sm" onClick={addForAllRoles} type="button">
          + 批量铺满全部已有角色
        </button>
      </div>

      <div className="editor-table" style={{ maxHeight: 420, overflowY: "auto" }}>
        <table>
          <thead>
            <tr>
              <th>广告位角色</th>
              {showGroupCol && <th>流量分组</th>}
              <th>广告平台</th>
              <th style={{ width: 64, textAlign: "center" }}>Bidding</th>
              <th style={{ width: 130 }}>混出模式</th>
              <th style={{ width: 68 }}>条数</th>
              <th>底价 USD（逗号分隔）</th>
              <th style={{ width: 58, textAlign: "center" }}>启用</th>
              <th style={{ width: 50 }} />
            </tr>
          </thead>
          <tbody>
            {visibleIndices.length === 0 ? (
              <tr><td colSpan={showGroupCol ? 9 : 8} className="empty-state">当前筛选下无广告源配置。</td></tr>
            ) : (
              visibleIndices.map((idx) => {
                const s = sources[idx];
                return (
                  <tr key={idx}>
                    <td>
                      <input
                        className="mono"
                        value={s.placement_role}
                        onChange={(e) => updateRow(idx, { placement_role: e.target.value })}
                      />
                    </td>
                    {showGroupCol && (
                      <td>
                        <input
                          value={s.traffic_group || ""}
                          placeholder="全分组"
                          onChange={(e) => updateRow(idx, { traffic_group: e.target.value })}
                        />
                      </td>
                    )}
                    <td>
                      <select
                        value={s.network_platform}
                        onChange={(e) => updateRow(idx, { network_platform: e.target.value })}
                      >
                        {networkOptions.map((n) => (
                          <option key={n.key} value={n.key}>{n.key}</option>
                        ))}
                      </select>
                    </td>
                    <td style={{ textAlign: "center" }}>
                      <input
                        type="checkbox"
                        checked={!!s.bidding}
                        onChange={(e) => updateRow(idx, { bidding: e.target.checked })}
                      />
                    </td>
                    <td>
                      <select
                        value={s.mix_format || "none"}
                        onChange={(e) => updateRow(idx, { mix_format: e.target.value })}
                      >
                        {MIX_FORMAT_OPTIONS.map((opt) => (
                          <option key={opt.value} value={opt.value}>{opt.label}</option>
                        ))}
                      </select>
                    </td>
                    <td>
                      <input
                        type="number"
                        min={1}
                        value={s.count ?? 1}
                        onChange={(e) => updateRow(idx, { count: Number(e.target.value) || 1 })}
                      />
                    </td>
                    <td>
                      <input
                        className="mono"
                        value={(s.floors_usd || []).map((x) => (x === null ? "" : String(x))).join(", ")}
                        placeholder="留空=自动"
                        onChange={(e) => {
                          const raw = e.target.value.trim();
                          const floors = raw
                            ? raw.split(",").map((part) => {
                                const t = part.trim();
                                if (!t) return null;
                                const num = Number(t);
                                return Number.isFinite(num) ? num : null;
                              })
                            : [];
                          updateRow(idx, { floors_usd: floors });
                        }}
                      />
                    </td>
                    <td style={{ textAlign: "center" }}>
                      <input
                        type="checkbox"
                        checked={s.setup_sw !== 0}
                        onChange={(e) => updateRow(idx, { setup_sw: e.target.checked ? 1 : 0 })}
                      />
                    </td>
                    <td>
                      <button
                        className="btn btn-sm btn-danger"
                        onClick={() => removeRow(idx)}
                        type="button"
                        aria-label="删除广告源"
                      >
                        <TrashIcon />
                      </button>
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/* ---------------- L5 Tools Space Card Editor ---------------- */

interface ToolsRidRole {
  role: string;
  audience?: string;
  organic?: boolean;
  ad_type?: string;
}

interface ToolsCard {
  primary_space_id: string;
  space_ids: string[];
  ad_type: string;
  rid_roles: ToolsRidRole[];
}

export interface L5SpecState {
  config_version: number;
  cha: string;
  organic_splash_only_31000003: boolean;
  organic_only_31000003: boolean;
  cards: ToolsCard[];
}

export function L5ToolsSpaceEditor({
  value,
  onChange,
}: {
  value: L5SpecState;
  onChange: (next: L5SpecState) => void;
}) {
  const cards = Array.isArray(value?.cards) ? value.cards : [];

  const updateCard = (idx: number, patch: Partial<ToolsCard>) => {
    const nextCards = cards.map((c, i) => (i === idx ? { ...c, ...patch } : c));
    onChange({ ...value, cards: nextCards });
  };

  const addCard = () => {
    onChange({
      ...value,
      cards: [
        ...cards,
        {
          primary_space_id: "",
          space_ids: [],
          ad_type: "plaque",
          rid_roles: [{ role: "" }],
        },
      ],
    });
  };

  const removeCard = (idx: number) => {
    onChange({ ...value, cards: cards.filter((_, i) => i !== idx) });
  };

  const updateRole = (cardIdx: number, roleIdx: number, patch: Partial<ToolsRidRole>) => {
    const card = cards[cardIdx];
    const nextRoles = (card.rid_roles || []).map((r, i) =>
      i === roleIdx ? { ...r, ...patch } : r,
    );
    updateCard(cardIdx, { rid_roles: nextRoles });
  };

  const addRole = (cardIdx: number) => {
    const card = cards[cardIdx];
    updateCard(cardIdx, { rid_roles: [...(card.rid_roles || []), { role: "" }] });
  };

  const removeRole = (cardIdx: number, roleIdx: number) => {
    const card = cards[cardIdx];
    updateCard(cardIdx, {
      rid_roles: (card.rid_roles || []).filter((_, i) => i !== roleIdx),
    });
  };

  return (
    <div className="form-stack">
      <div className="form-grid">
        <div className="field">
          <label>Tools Engine 版本</label>
          <select
            value={value.config_version}
            onChange={(e) => onChange({ ...value, config_version: Number(e.target.value) || 5 })}
          >
            <option value={5}>V5</option>
            <option value={4}>V4</option>
            <option value={3}>V3</option>
          </select>
        </div>
        <div className="field">
          <label>默认渠道</label>
          <input
            className="mono"
            value={value.cha || ""}
            placeholder="例如 google"
            onChange={(e) => onChange({ ...value, cha: e.target.value })}
          />
        </div>
      </div>

      <div className="toolbar-group">
        <label className="check-pill">
          <input
            type="checkbox"
            checked={!!value.organic_only_31000003}
            onChange={(e) => onChange({ ...value, organic_only_31000003: e.target.checked })}
          />
          自然量仅保留 31000003（可选开关）
        </label>
        <label className="check-pill">
          <input
            type="checkbox"
            checked={!!value.organic_splash_only_31000003}
            onChange={(e) => onChange({ ...value, organic_splash_only_31000003: e.target.checked })}
          />
          自然量开屏仅 31000003
        </label>
      </div>

      <div className="toolbar" style={{ marginBottom: 0 }}>
        <span className="section-label" style={{ margin: 0 }}>
          场景卡片（{cards.length} 张）
        </span>
        <button className="btn btn-primary btn-sm" onClick={addCard} type="button">
          <PlusIcon size={14} />
          新增场景卡片
        </button>
      </div>

      {cards.length === 0 ? (
        <div className="sub-card">
          <div className="empty-state" style={{ padding: 16 }}>
            暂无 Tools 场景卡片，点击「新增场景卡片」开始配置。
          </div>
        </div>
      ) : (
        cards.map((card, cIdx) => (
          <div className="sub-card" key={cIdx}>
            <div className="sub-card-head">
              <span className="sub-card-title">
                卡片 #{cIdx + 1} · {card.primary_space_id || "未命名 Space"}（{card.space_ids?.length ?? 0} 位）
              </span>
              <button className="btn btn-sm btn-danger" onClick={() => removeCard(cIdx)} type="button">
                <TrashIcon />
                删除卡片
              </button>
            </div>

            <div className="form-grid">
              <div className="field">
                <label>主 Space ID</label>
                <input
                  className="mono"
                  value={card.primary_space_id || ""}
                  placeholder="例如 29000001"
                  onChange={(e) => updateCard(cIdx, { primary_space_id: e.target.value })}
                />
              </div>
              <div className="field">
                <label>广告类型</label>
                <select
                  value={card.ad_type || "plaque"}
                  onChange={(e) => updateCard(cIdx, { ad_type: e.target.value })}
                >
                  {TOOLS_AD_TYPE_OPTIONS.map((t) => (
                    <option key={t.value} value={t.value}>{t.label}</option>
                  ))}
                </select>
              </div>
            </div>

            <div className="field">
              <label>Space ID 列表（逗号分隔）</label>
              <input
                className="mono"
                value={(card.space_ids || []).join(", ")}
                placeholder="29000001, 29000097, 29000098"
                onChange={(e) =>
                  updateCard(cIdx, {
                    space_ids: e.target.value
                      .split(",")
                      .map((s) => s.trim())
                      .filter(Boolean),
                  })
                }
              />
            </div>

            <div className="editor-table" style={{ background: "var(--surface)" }}>
              <table>
                <thead>
                  <tr>
                    <th>绑定角色</th>
                    <th style={{ width: 115 }}>受众</th>
                    <th style={{ width: 105 }}>自然量</th>
                    <th style={{ width: 130 }}>覆盖类型</th>
                    <th style={{ width: 48 }} />
                  </tr>
                </thead>
                <tbody>
                  {(card.rid_roles || []).map((r, rIdx) => (
                    <tr key={rIdx}>
                      <td>
                        <input
                          className="mono"
                          value={r.role || ""}
                          placeholder="例如 inter_new"
                          onChange={(e) => updateRole(cIdx, rIdx, { role: e.target.value })}
                        />
                      </td>
                      <td>
                        <select
                          value={r.audience || ""}
                          onChange={(e) =>
                            updateRole(cIdx, rIdx, {
                              audience: e.target.value || undefined,
                            })
                          }
                        >
                          <option value="">通用</option>
                          <option value="new">新用户</option>
                          <option value="old">老用户</option>
                        </select>
                      </td>
                      <td>
                        <select
                          value={r.organic === false ? "false" : "include"}
                          onChange={(e) =>
                            updateRole(cIdx, rIdx, {
                              organic: e.target.value === "false" ? false : undefined,
                            })
                          }
                        >
                          <option value="include">包含</option>
                          <option value="false">排除</option>
                        </select>
                      </td>
                      <td>
                        <select
                          value={r.ad_type || ""}
                          onChange={(e) =>
                            updateRole(cIdx, rIdx, {
                              ad_type: e.target.value || undefined,
                            })
                          }
                        >
                          <option value="">默认</option>
                          {TOOLS_AD_TYPE_OPTIONS.map((t) => (
                            <option key={t.value} value={t.value}>{t.label}</option>
                          ))}
                        </select>
                      </td>
                      <td>
                        <button
                          className="btn btn-sm btn-danger"
                          onClick={() => removeRole(cIdx, rIdx)}
                          type="button"
                          aria-label="删除角色"
                        >
                          <TrashIcon />
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div>
              <button className="btn btn-sm" onClick={() => addRole(cIdx)} type="button">
                <PlusIcon size={13} />
                添加角色绑定
              </button>
            </div>
          </div>
        ))
      )}
    </div>
  );
}
