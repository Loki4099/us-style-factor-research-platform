import { useEffect, useMemo, useRef, useState } from "react";

import type { SavedV023FeatureSelection } from "./V023FactorSelectionPanel";

export interface SavedV023SignalView {
  signal_view_id: string;
  source_definition_id: string;
  transform_document: Array<Record<string, unknown>>;
  signal_fingerprint: string;
}

interface SignalViewDraft {
  key: string;
  definitionId: string;
  normalization: "cs_rank" | "cs_zscore";
  direction: 1 | -1;
}

export function V023SignalViewPanel({
  selection,
  saved,
  disabled,
  chinese,
  onSave,
  onClear,
}: {
  selection: SavedV023FeatureSelection;
  saved: SavedV023SignalView[];
  disabled: boolean;
  chinese: boolean;
  onSave: (items: Array<{
    definitionId: string;
    transforms: Array<Record<string, unknown>>;
  }>) => Promise<boolean>;
  onClear: () => Promise<boolean>;
}) {
  const contextIds = useMemo(() => new Set(
    selection.context_broadcast_policy?.ordered_definition_ids ?? [],
  ), [selection.context_broadcast_policy?.ordered_definition_ids]);
  const factorIds = useMemo(() => selection.ordered_definition_ids.filter((definitionId) => (
    !contextIds.has(definitionId) && !definitionId.startsWith("context.")
  )), [contextIds, selection.ordered_definition_ids]);
  const [drafts, setDrafts] = useState<SignalViewDraft[]>(() => initialDrafts(saved, factorIds));
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const hydrated = useRef("");
  const savedKey = saved.map((item) => item.signal_fingerprint).join(":") || "none";
  const hydrationKey = `${savedKey}:${factorIds.join(":")}`;
  useEffect(() => {
    if (hydrated.current === hydrationKey) return;
    hydrated.current = hydrationKey;
    setDrafts(initialDrafts(saved, factorIds));
    setMessage(null);
  }, [factorIds, hydrationKey, saved]);
  const duplicateViews = new Set(drafts.map((item) => (
    `${item.definitionId}:${item.normalization}:${item.direction}`
  ))).size !== drafts.length;
  const invalid = drafts.some((item) => !factorIds.includes(item.definitionId));

  const addDraft = () => setDrafts((current) => [...current, {
    key: crypto.randomUUID(),
    definitionId: factorIds[0] ?? "",
    normalization: "cs_rank",
    direction: 1,
  }]);
  const save = async () => {
    setBusy(true);
    setMessage(null);
    try {
      const ok = await onSave(drafts.map((item) => ({
        definitionId: item.definitionId,
        transforms: [
          item.normalization === "cs_rank"
            ? { transform: "cs_rank", direction: 1 }
            : { transform: "cs_zscore" },
          { transform: "signed_view", direction: item.direction },
        ],
      })));
      setMessage(ok
        ? (chinese ? "确定性聚合视图已经保存。" : "Deterministic aggregation views saved.")
        : (chinese ? "后端没有保存聚合视图。" : "The server did not save the views."));
    } catch (caught) {
      setMessage(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  };
  const clear = async () => {
    setBusy(true);
    setMessage(null);
    try {
      if (await onClear()) setDrafts([]);
    } finally {
      setBusy(false);
    }
  };

  return <section className="aggregation-view-builder" aria-label={chinese ? "确定性聚合视图" : "Deterministic aggregation views"}>
    <header>
      <div>
        <p className="eyebrow">DETERMINISTIC AGGREGATION INPUT VIEW</p>
        <h3>{chinese ? "把终端因子转换为可比较的聚合输入" : "Convert terminal Factors into comparable aggregation inputs"}</h3>
        <p>{chinese
          ? "这里只服务确定性聚合。每个视图固定来源、横截面尺度和经济方向；监督模型始终直接读取上方 Factor Schema。"
          : "This section only serves deterministic aggregation. Every view freezes its source, cross-sectional scale and economic direction; supervised models read the Factor Schema directly."}</p>
      </div>
      <button type="button" disabled={disabled || busy || !factorIds.length} onClick={addDraft}>{chinese ? "添加输入视图" : "Add input view"}</button>
    </header>
    <div className="aggregation-view-flow" aria-hidden="true">
      <span>Factor</span><b>→</b><span>CSRank / CSZScore</span><b>→</b><span>{chinese ? "经济方向" : "Direction"}</span><b>→</b><span>{chinese ? "确定性聚合" : "Deterministic aggregation"}</span>
    </div>
    {drafts.map((item, index) => <div className="signal-view-row" key={item.key}>
      <span>{index + 1}</span>
      <label><span>{chinese ? "来源因子" : "Source Factor"}</span><select value={item.definitionId} disabled={disabled || busy} onChange={(event) => setDrafts((current) => current.map((entry) => entry.key === item.key ? { ...entry, definitionId: event.target.value } : entry))}>{factorIds.map((key) => <option value={key} key={key}>{key}</option>)}</select></label>
      <label><span>{chinese ? "横截面尺度" : "Cross-sectional scale"}</span><select value={item.normalization} disabled={disabled || busy} onChange={(event) => setDrafts((current) => current.map((entry) => entry.key === item.key ? { ...entry, normalization: event.target.value as SignalViewDraft["normalization"] } : entry))}><option value="cs_rank">CSRank</option><option value="cs_zscore">CSZScore</option></select></label>
      <label><span>{chinese ? "经济方向" : "Economic direction"}</span><select value={item.direction} disabled={disabled || busy} onChange={(event) => setDrafts((current) => current.map((entry) => entry.key === item.key ? { ...entry, direction: Number(event.target.value) as 1 | -1 } : entry))}><option value={1}>{chinese ? "越高越强" : "Higher is stronger"}</option><option value={-1}>{chinese ? "越低越强" : "Lower is stronger"}</option></select></label>
      <button type="button" disabled={disabled || busy} onClick={() => setDrafts((current) => current.filter((entry) => entry.key !== item.key))}>{chinese ? "删除" : "Remove"}</button>
    </div>)}
    {!drafts.length ? <p className="signal-empty">{chinese ? "尚未配置。只有选择确定性聚合器时才需要添加；监督模型无需此步骤。" : "Not configured. Add views only for deterministic aggregation; supervised models do not need this step."}</p> : null}
    {duplicateViews ? <p role="alert">{chinese ? "存在重复视图，请调整来源、尺度或方向。" : "Duplicate views must be changed before saving."}</p> : null}
    {invalid ? <p role="alert">{chinese ? "部分视图引用了已从 Factor Schema 移除的因子，请删除或重新选择。" : "Some views reference Factors no longer in the schema."}</p> : null}
    <footer>
      <button type="button" disabled={disabled || busy || !drafts.length || duplicateViews || invalid} onClick={() => void save()}>{busy ? "…" : (chinese ? "保存确定性聚合视图" : "Save deterministic views")}</button>
      <button type="button" disabled={disabled || busy || !saved.length} onClick={() => void clear()}>{chinese ? "清除已保存视图" : "Clear saved views"}</button>
      {message ? <span role="status">{message}</span> : null}
    </footer>
  </section>;
}

function fromSaved(saved: SavedV023SignalView[]): SignalViewDraft[] {
  return saved.map((item) => {
    const rankDirection = item.transform_document.find((step) => step.transform === "cs_rank")?.direction === -1 ? -1 : 1;
    const signedDirection = item.transform_document
      .filter((step) => step.transform === "signed_view")
      .reduce<1 | -1>((value, step) => (step.direction === -1 ? (value * -1) as 1 | -1 : value), 1);
    return {
      key: item.signal_view_id,
      definitionId: item.source_definition_id,
      normalization: item.transform_document.some((step) => step.transform === "cs_zscore") ? "cs_zscore" : "cs_rank",
      direction: (rankDirection * signedDirection) as 1 | -1,
    };
  });
}

function initialDrafts(
  saved: SavedV023SignalView[],
  factorIds: string[],
): SignalViewDraft[] {
  const persisted = fromSaved(saved);
  if (persisted.length || factorIds.length !== 1) return persisted;
  return [{
    key: crypto.randomUUID(),
    definitionId: factorIds[0],
    normalization: "cs_rank",
    direction: 1,
  }];
}
