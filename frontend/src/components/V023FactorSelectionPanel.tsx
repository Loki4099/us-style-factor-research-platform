import { useQuery } from "@tanstack/react-query";
import { useDeferredValue, useMemo, useState } from "react";

import {
  api,
  type V023CompiledFeatureSelection,
} from "../api/client";

type AssetType = "stock" | "etf";
type Namespace = "all" | "core" | "qlib_alpha158_no_vwap_v0_9_7" | "xs" | "context";

export interface SavedV023FeatureSelection {
  asset_type: AssetType;
  selected_pack_keys: string[];
  explicit_definition_ids: string[];
  ordered_definition_ids: string[];
  selection_fingerprint: string;
  context_broadcast_policy?: {
    ordered_definition_ids?: string[];
  } | null;
}

export function V023FactorSelectionPanel({
  assetType,
  saved,
  disabled,
  chinese,
  onSave,
  onClear,
}: {
  assetType: AssetType;
  saved: SavedV023FeatureSelection | null;
  disabled: boolean;
  chinese: boolean;
  onSave: (input: {
    assetType: AssetType;
    packKeys: string[];
    explicitDefinitionIds: string[];
    broadcastContext: boolean;
  }) => Promise<boolean>;
  onClear: () => Promise<boolean>;
}) {
  const [namespace, setNamespace] = useState<Namespace>("core");
  const [family, setFamily] = useState("all");
  const [search, setSearch] = useState("");
  const deferredSearch = useDeferredValue(search.trim().toLocaleLowerCase());
  const [packKeys, setPackKeys] = useState<string[]>(saved?.selected_pack_keys ?? []);
  const [explicitIds, setExplicitIds] = useState<string[]>(saved?.explicit_definition_ids ?? []);
  const [broadcastContext, setBroadcastContext] = useState(Boolean(saved?.context_broadcast_policy));
  const [preview, setPreview] = useState<V023CompiledFeatureSelection | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const library = useQuery({
    queryKey: ["v023", "factor-library", assetType],
    queryFn: () => api.v023FactorLibrary({ assetType, limit: 200 }),
    retry: false,
  });
  const packs = useQuery({
    queryKey: ["v023", "feature-packs", assetType],
    queryFn: () => api.v023FeaturePacks(assetType),
    retry: false,
  });
  const familyOptions = useMemo(() => [...new Set((library.data?.items ?? [])
    .filter((item) => namespace === "all" || item.namespace === namespace)
    .map((item) => item.family_key))].sort(), [library.data?.items, namespace]);
  const visible = useMemo(() => (library.data?.items ?? []).filter((item) => {
    if (namespace !== "all" && item.namespace !== namespace) return false;
    if (family !== "all" && item.family_key !== family) return false;
    if (!deferredSearch) return true;
    return [item.definition_id, item.display_name, item.family_key]
      .some((value) => value.toLocaleLowerCase().includes(deferredSearch));
  }), [deferredSearch, family, library.data?.items, namespace]);
  const groupedVisible = useMemo(() => {
    const groups = new Map<string, typeof visible>();
    visible.forEach((item) => groups.set(
      item.family_key,
      [...(groups.get(item.family_key) ?? []), item],
    ));
    return [...groups.entries()];
  }, [visible]);
  const hasContext = useMemo(() => {
    const definitions = new Map((library.data?.items ?? []).map((item) => [item.definition_id, item]));
    const packDefinitions = (packs.data?.packs ?? [])
      .filter((pack) => packKeys.includes(pack.pack_key))
      .flatMap((pack) => pack.ordered_definition_ids);
    return [...explicitIds, ...packDefinitions]
      .some((definitionId) => definitions.get(definitionId)?.namespace === "context");
  }, [explicitIds, library.data?.items, packKeys, packs.data?.packs]);
  const changed = saved?.asset_type !== assetType
    || JSON.stringify(saved?.selected_pack_keys ?? []) !== JSON.stringify(packKeys)
    || JSON.stringify(saved?.explicit_definition_ids ?? []) !== JSON.stringify(explicitIds)
    || Boolean(saved?.context_broadcast_policy) !== broadcastContext;
  const canCompile = Boolean(packKeys.length || explicitIds.length) && (!hasContext || broadcastContext);
  const updateSelection = (update: () => void) => {
    update();
    setPreview(null);
    setActionError(null);
  };
  const compilePreview = async () => {
    setBusy(true);
    setActionError(null);
    try {
      setPreview(await api.v023CompileFeatureSelection({
        assetType,
        packKeys,
        explicitDefinitionIds: explicitIds,
        broadcastContext,
      }));
    } catch (error) {
      setPreview(null);
      setActionError(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  };
  const save = async () => {
    setBusy(true);
    setActionError(null);
    try {
      const didSave = await onSave({
        assetType,
        packKeys,
        explicitDefinitionIds: explicitIds,
        broadcastContext,
      });
      if (!didSave) setActionError(chinese ? "后端未保存当前因子选择。" : "The server did not save this selection.");
    } catch (error) {
      setActionError(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  };

  return <section className="v023-factor-selection" aria-label={chinese ? "v0.23 因子选择" : "v0.23 Factor selection"}>
    <header>
      <div>
        <p className="eyebrow">V0.23 FACTOR LIBRARY / ORDERED SELECTION</p>
        <h2>{chinese ? "从统一因子库选择因子或 Pack" : "Choose Factors or Packs from the unified library"}</h2>
        <p>{chinese
          ? `目录已按当前${assetType === "etf" ? " ETF / ETP" : "股票 / ADR"}资产池过滤。Pack 是有序选择宏，保存后仍保留每条因子的完整 lineage。`
          : `The catalog is filtered for the saved ${assetType} universe. Packs expand to an ordered selection without hiding Factor lineage.`}</p>
      </div>
      <div className="v023-factor-summary">
        <span>{chinese ? "已保存" : "Saved"}</span>
        <strong>{saved?.ordered_definition_ids.length ?? 0}</strong>
        <code>{saved?.selection_fingerprint.slice(0, 12) ?? "not-saved"}</code>
      </div>
    </header>

    <div className="v023-pack-grid">
      {(packs.data?.packs ?? []).map((pack) => {
        const checked = packKeys.includes(pack.pack_key);
        return <label className={checked ? "selected" : ""} key={pack.pack_key}>
          <input type="checkbox" checked={checked} disabled={disabled || busy} onChange={() => updateSelection(() => {
            setPackKeys((current) => checked
              ? current.filter((key) => key !== pack.pack_key)
              : [...current, pack.pack_key]);
          })} />
          <span><strong>{pack.name}</strong><small>{pack.ordered_definition_ids.length} Factors</small><code>{pack.pack_key}</code></span>
        </label>;
      })}
    </div>

    <div className="v023-factor-controls">
      <label><span>{chinese ? "命名空间" : "Namespace"}</span><select value={namespace} onChange={(event) => {
        setNamespace(event.target.value as Namespace);
        setFamily("all");
      }}>
        <option value="all">{chinese ? "全部" : "All"}</option>
        <option value="core">Core 28</option>
        <option value="qlib_alpha158_no_vwap_v0_9_7">Qlib Alpha157</option>
        {assetType === "stock" ? <option value="xs">XS 11</option> : null}
        <option value="context">Context 19</option>
      </select></label>
      <label><span>{chinese ? "因子家族" : "Factor family"}</span><select value={family} onChange={(event) => setFamily(event.target.value)}>
        <option value="all">{chinese ? "全部家族" : "All families"}</option>
        {familyOptions.map((key) => <option value={key} key={key}>{key}</option>)}
      </select></label>
      <label><span>{chinese ? "搜索" : "Search"}</span><input type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder={chinese ? "因子 ID、名称或家族" : "Factor ID, name or family"} /></label>
      <span>{visible.length} / {library.data?.total_count ?? 0}</span>
    </div>

    {hasContext ? <label className="v023-context-broadcast"><input type="checkbox" checked={broadcastContext} disabled={disabled || busy} onChange={(event) => updateSelection(() => setBroadcastContext(event.target.checked))} /><span>{chinese ? "显式启用 Context → Asset Panel 广播（不跨交易日前填）" : "Enable explicit Context → Asset Panel broadcast (no cross-session fill)"}</span></label> : null}

    {library.isLoading || packs.isLoading ? <p role="status">{chinese ? "正在载入 v0.23 因子目录…" : "Loading the v0.23 Factor Library…"}</p> : null}
    {library.error || packs.error ? <div className="graph-message error"><span>{String((library.error ?? packs.error) instanceof Error ? (library.error ?? packs.error as Error)?.message : library.error ?? packs.error)}</span></div> : null}
    {!library.isLoading && !library.error ? <div className="v023-family-groups">
      {groupedVisible.map(([familyKey, definitions]) => <details
        className="v023-family-group"
        open={Boolean(deferredSearch) || family !== "all" || namespace === "core"}
        key={familyKey}
      >
        <summary><strong>{familyKey}</strong><span>{definitions.length} Factors</span></summary>
        <div className="v023-definition-grid">{definitions.map((item) => {
          const checked = explicitIds.includes(item.definition_id);
          return <label className={checked ? "selected" : ""} key={item.definition_id}>
            <input type="checkbox" checked={checked} disabled={disabled || busy} onChange={() => updateSelection(() => {
              setExplicitIds((current) => checked
                ? current.filter((key) => key !== item.definition_id)
                : [...current, item.definition_id]);
            })} />
            <span><strong>{item.display_name}</strong><small>{item.namespace} · warm-up {item.required_history_sessions}</small><code>{item.definition_id}</code></span>
          </label>;
        })}</div>
      </details>)}
    </div> : null}

    <footer className="v023-factor-actions">
      <button type="button" disabled={disabled || busy || !canCompile} onClick={() => void compilePreview()}>{busy ? (chinese ? "处理中…" : "Working…") : (chinese ? "预编译有序选择" : "Compile ordered selection")}</button>
      <button type="button" disabled={disabled || busy || !changed || !preview} onClick={() => void save()}>{chinese ? "保存到当前研究" : "Save to current research"}</button>
      <button type="button" disabled={disabled || busy || !saved} onClick={() => void onClear()}>{chinese ? "清除已保存选择" : "Clear saved selection"}</button>
      {preview ? <span role="status">{chinese ? "预编译通过" : "Preview accepted"} · {preview.ordered_definition_ids.length} Factors · <code>{preview.selection_fingerprint.slice(0, 12)}</code></span> : null}
    </footer>
    {!canCompile && hasContext && !broadcastContext ? <div className="graph-message warning"><span>{chinese ? "Context 因子需要显式广播策略后才能编译。" : "Context Factors require an explicit broadcast policy."}</span></div> : null}
    {actionError ? <div className="graph-message error" role="alert"><span>{actionError}</span></div> : null}
  </section>;
}
