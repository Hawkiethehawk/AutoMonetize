import { useCallback, useEffect, useState } from "react";
import { api, DiffEntry, TemplateAtom, TemplateBundle } from "../api";

const LAYERS: { key: string; label: string; sample: string }[] = [
  {
    key: "l1_account_profile",
    label: "L1 账号组",
    sample: '{"profile_slug":"example","category":"regular_game","default_mediation":"max","platform_bindings":{}}',
  },
  {
    key: "l2_placement",
    label: "L2 广告位与 MAX 角色",
    sample: '{"aggregator":"max","units":[{"role":"rv_main","name_template":"{code}_rv","ad_format":"rewarded","wave":1}]}',
  },
  {
    key: "l3_traffic_group",
    label: "L3 流量分组（9+扩展）",
    sample: '{"kind":"base","groups":[{"name":"base-global","priority":1,"countries":[],"exclude_countries":false}]}',
  },
  {
    key: "l4_source_floor",
    label: "L4 广告源与底价（含 mix_format）",
    sample: '{"aggregator":"topon","sources":[{"placement_role":"rv_main","network_platform":"mintegral","bidding":true,"mix_format":"none","count":1,"floors_usd":[null]}]}',
  },
  {
    key: "l5_tools_space",
    label: "L5 Tools Space 卡片",
    sample: '{"config_version":5,"cha":"demo","organic_splash_only_31000003":true,"cards":[]}',
  },
];

export default function TemplatesPage() {
  const [layer, setLayer] = useState(LAYERS[0].key);
  const [atoms, setAtoms] = useState<TemplateAtom[]>([]);
  const [bundles, setBundles] = useState<TemplateBundle[]>([]);
  const [msg, setMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  const [atomKey, setAtomKey] = useState("");
  const [atomName, setAtomName] = useState("");
  const [atomPlatform, setAtomPlatform] = useState("");
  const [atomVersion, setAtomVersion] = useState(1);
  const [atomSpecText, setAtomSpecText] = useState(LAYERS[0].sample);

  const [diffBefore, setDiffBefore] = useState("{}");
  const [diffAfter, setDiffAfter] = useState("{}");
  const [diffResult, setDiffResult] = useState<DiffEntry[] | null>(null);

  const [composeResult, setComposeResult] = useState<Record<string, unknown> | null>(null);

  const refresh = useCallback(async () => {
    try {
      const [atomRes, bundleRes] = await Promise.all([api.listAtoms(layer), api.listBundles()]);
      setAtoms(atomRes.atoms);
      setBundles(bundleRes.bundles);
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  }, [layer]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const handleSelectLayer = (nextKey: string) => {
    setLayer(nextKey);
    const meta = LAYERS.find((x) => x.key === nextKey);
    if (meta) setAtomSpecText(meta.sample);
  };

  const handleSaveAtom = async () => {
    setMsg(null);
    try {
      const spec = JSON.parse(atomSpecText) as Record<string, unknown>;
      await api.saveAtom({
        atom_key: atomKey,
        layer,
        name: atomName || atomKey,
        platform: atomPlatform,
        version: atomVersion,
        spec,
      });
      setMsg({ kind: "ok", text: `原子模板 ${atomKey}@${atomVersion} 已通过 Schema 校验并保存。` });
      await refresh();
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

  const handleCompose = async (bundleKey: string, version: number) => {
    setMsg(null);
    try {
      const res = await api.composeBundle(bundleKey, version);
      setComposeResult(res.resolved);
      setMsg({ kind: "ok", text: `蓝图 ${bundleKey}@${version} 已实时组合展开。` });
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    }
  };

  return (
    <div>
      {msg && <div className={`banner ${msg.kind === "ok" ? "banner-ok" : "banner-err"}`}>{msg.text}</div>}

      <div className="tabs">
        {LAYERS.map((l) => (
          <button
            key={l.key}
            className={`tab-btn ${layer === l.key ? "active" : ""}`}
            onClick={() => handleSelectLayer(l.key)}
            type="button"
          >
            {l.label}
          </button>
        ))}
      </div>

      <div className="split-2">
        <div className="card">
          <div className="card-header">
            <h2 className="card-title">新增 / 更新原子模板（{layer}）</h2>
          </div>
          <div className="form-grid">
            <div className="field">
              <label>Atom Key</label>
              <input value={atomKey} onChange={(e) => setAtomKey(e.target.value)} placeholder="base-9-groups" />
            </div>
            <div className="field">
              <label>名称</label>
              <input value={atomName} onChange={(e) => setAtomName(e.target.value)} placeholder="可选" />
            </div>
            <div className="field">
              <label>平台</label>
              <input value={atomPlatform} onChange={(e) => setAtomPlatform(e.target.value)} placeholder="topon/max/admob" />
            </div>
            <div className="field">
              <label>版本</label>
              <input
                type="number"
                min={1}
                value={atomVersion}
                onChange={(e) => setAtomVersion(Number(e.target.value) || 1)}
              />
            </div>
          </div>
          <textarea className="code" value={atomSpecText} onChange={(e) => setAtomSpecText(e.target.value)} />
          <div className="row-actions" style={{ marginTop: 10 }}>
            <button
              className="btn btn-primary"
              disabled={!atomKey.trim()}
              onClick={() => void handleSaveAtom()}
              type="button"
            >
              校验并保存原子
            </button>
          </div>
        </div>

        <div className="card">
          <div className="card-header">
            <h2 className="card-title">本层原子列表（{atoms.length}）</h2>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Key / 版本</th>
                  <th>名称</th>
                  <th>平台</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {atoms.length === 0 ? (
                  <tr><td colSpan={4} className="empty-state">本层暂无原子模板。</td></tr>
                ) : atoms.map((a) => (
                  <tr key={`${a.atom_key}@${a.version}`}>
                    <td className="mono">{a.atom_key}@{a.version}</td>
                    <td>{a.name}</td>
                    <td className="mono muted">{a.platform || "-"}</td>
                    <td>
                      <button
                        className="btn btn-sm"
                        onClick={() => {
                          setAtomKey(a.atom_key);
                          setAtomName(a.name);
                          setAtomPlatform(a.platform);
                          setAtomVersion(a.version);
                          setAtomSpecText(JSON.stringify(a.spec, null, 2));
                        }}
                        type="button"
                      >
                        载入编辑
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <h2 className="card-title">组合蓝图（Bundles，{bundles.length}）</h2>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Bundle Key</th>
                <th>名称</th>
                <th>品类</th>
                <th>聚合平台</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {bundles.length === 0 ? (
                <tr><td colSpan={5} className="empty-state">暂无组合蓝图。</td></tr>
              ) : bundles.map((b) => (
                <tr key={`${b.bundle_key}@${b.version}`}>
                  <td className="mono">{b.bundle_key}@{b.version}</td>
                  <td>{b.name}</td>
                  <td><span className="badge badge-info">{b.category || "-"}</span></td>
                  <td className="mono">{b.mediation_platforms.join(", ") || "-"}</td>
                  <td>
                    <button
                      className="btn btn-sm btn-primary"
                      onClick={() => void handleCompose(b.bundle_key, b.version)}
                      type="button"
                    >
                      实时组合预览
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {composeResult && (
          <div style={{ marginTop: 12 }}>
            <pre className="json-box">{JSON.stringify(composeResult, null, 2)}</pre>
          </div>
        )}
      </div>

      <div className="card">
        <div className="card-header">
          <h2 className="card-title">结构化 Diff 预览（修改 / 删除门禁参考）</h2>
          <button className="btn btn-primary btn-sm" onClick={() => void handleDiff()} type="button">
            计算差异
          </button>
        </div>
        <div className="split-2">
          <div className="field">
            <label>变更前 JSON</label>
            <textarea className="code" value={diffBefore} onChange={(e) => setDiffBefore(e.target.value)} />
          </div>
          <div className="field">
            <label>变更后 JSON</label>
            <textarea className="code" value={diffAfter} onChange={(e) => setDiffAfter(e.target.value)} />
          </div>
        </div>
        {diffResult && (
          <pre className="json-box" style={{ marginTop: 10 }}>
            {JSON.stringify(diffResult, null, 2)}
          </pre>
        )}
      </div>
    </div>
  );
}
