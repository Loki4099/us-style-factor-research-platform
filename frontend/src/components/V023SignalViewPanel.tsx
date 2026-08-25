import { useMemo, useState } from "react";

import type { SavedV023FeatureSelection } from "./V023FactorSelectionPanel";

export interface SavedV023SignalView {
  signal_view_id: string;
  source_definition_id: string;
  transform_document: Array<Record<string, unknown>>;
  signal_fingerprint: string;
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
  const initial = saved[0];
  const [definitionId, setDefinitionId] = useState(
    initial?.source_definition_id ?? selection.ordered_definition_ids[0] ?? "",
  );
  const initialStep = initial?.transform_document[0];
  const [transform, setTransform] = useState(
    initialStep?.transform === "cs_zscore" ? "cs_zscore" : "cs_rank",
  );
  const [direction, setDirection] = useState(
    initialStep?.direction === -1 ? -1 : 1,
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const selectedCount = saved.length;
  const transformDocument = useMemo<Array<Record<string, unknown>>>(() => (
    transform === "cs_rank"
      ? [{ transform: "cs_rank", direction }]
      : [{ transform: "cs_zscore" }, { transform: "signed_view", direction }]
  ), [direction, transform]);
  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      const ok = await onSave([{ definitionId, transforms: transformDocument }]);
      if (!ok) setError(chinese ? "后端未保存信号视图。" : "The server did not save the Signal View.");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  };

  return <section className="v023-factor-selection" aria-label={chinese ? "v0.23 信号视图" : "v0.23 Signal View"}>
    <header>
      <div>
        <p className="eyebrow">V0.23 SIGNAL VIEW / ECONOMIC DIRECTION</p>
        <h2>{chinese ? "把因子测量转换为可聚合信号" : "Convert a Factor measurement into an aggregatable Signal"}</h2>
        <p>{chinese
          ? "确定性聚合使用显式方向与截面变换；原始因子值不会被不同量纲直接平均。监督聚合仍读取上方完整有序特征集合。"
          : "Deterministic aggregation uses an explicit direction and cross-sectional transform. Raw measurements with different units are never averaged directly."}</p>
      </div>
      <div className="v023-factor-summary"><span>{chinese ? "已保存" : "Saved"}</span><strong>{selectedCount}</strong></div>
    </header>
    <div className="v023-factor-controls">
      <label><span>{chinese ? "来源因子" : "Source Factor"}</span><select value={definitionId} disabled={disabled || busy} onChange={(event) => setDefinitionId(event.target.value)}>
        {selection.ordered_definition_ids.map((key) => <option key={key} value={key}>{key}</option>)}
      </select></label>
      <label><span>{chinese ? "截面变换" : "Cross-sectional transform"}</span><select value={transform} disabled={disabled || busy} onChange={(event) => setTransform(event.target.value)}>
        <option value="cs_rank">CS Rank</option><option value="cs_zscore">CS Z-Score</option>
      </select></label>
      <label><span>{chinese ? "经济方向" : "Economic direction"}</span><select value={direction} disabled={disabled || busy} onChange={(event) => setDirection(Number(event.target.value) as -1 | 1)}>
        <option value={1}>{chinese ? "正向 / 延续" : "Positive / continuation"}</option><option value={-1}>{chinese ? "反向 / 反转" : "Negative / reversal"}</option>
      </select></label>
    </div>
    <footer className="v023-factor-actions">
      <button type="button" disabled={disabled || busy || !definitionId} onClick={() => void save()}>{busy ? "…" : (chinese ? "保存信号视图" : "Save Signal View")}</button>
      <button type="button" disabled={disabled || busy || !saved.length} onClick={() => void onClear()}>{chinese ? "清除信号视图" : "Clear Signal View"}</button>
      {saved[0] ? <code>{saved[0].signal_fingerprint.slice(0, 12)}</code> : null}
    </footer>
    {error ? <div className="graph-message error" role="alert"><span>{error}</span></div> : null}
  </section>;
}
