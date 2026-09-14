import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";

import { api } from "../api/client";

function percent(value: string | number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  return `${(Number(value) * 100).toFixed(2)}%`;
}

export function ProductTimingPanel({ productKey, versionId, canRun, labels, activationChannel }: {
  productKey: string; versionId: string; canRun: boolean; labels: Record<string, string>; activationChannel?: string;
}) {
  const { t } = useTranslation();
  const client = useQueryClient();
  const queryKey = ["product-timing", productKey, versionId];
  const current = useQuery({ queryKey, queryFn: () => api.productTiming(productKey) });
  const run = useMutation({
    onMutate: async () => { await client.cancelQueries({ queryKey }); },
    mutationFn: () => api.runProductTiming(productKey, versionId),
    onSuccess: async (data) => {
      client.setQueryData(queryKey, data);
      await client.invalidateQueries({ queryKey: ["product", productKey] });
    },
  });
  const assets = useQuery({
    queryKey: ["timing-asset-labels", activationChannel],
    queryFn: () => api.assetPoolAssets(activationChannel!, "production_current"),
    enabled: Boolean(activationChannel),
  });
  const assetLabels = { ...Object.fromEntries((assets.data?.items ?? [])
    .map(item => [item.security_sid, item.name === item.symbol ? item.symbol : `${item.symbol} · ${item.name}`])), ...labels };
  const data = current.data;
  const versionMismatch = Boolean(data?.product_version_id && data.product_version_id !== versionId);
  const visible = versionMismatch ? undefined : data;

  return <section className="product-section recommendation-panel" aria-label={t("timing.title")}>
    <header>
      <div><p className="eyebrow">DAILY TIMING</p><h2>{t("timing.title")}</h2></div>
      <div className="product-actions"><button className="primary" disabled={!canRun || run.isPending || versionMismatch}
        onClick={() => run.mutate()}>{run.isPending ? t("timing.running") : t("timing.run")}</button></div>
    </header>
    {current.isPending && <p role="status">{t("common.loading")}</p>}
    {(current.isError || run.isError) && <div role="alert" className="product-warning error">
      {t("timing.failed")}
    </div>}
    {versionMismatch && <p role="alert">{t("timing.versionChanged")}</p>}
    {!canRun && <p>{t("timing.readOnly")}</p>}
    {visible && !visible.decision_session && <p>{t("timing.empty")}</p>}
    {visible?.decision_session && <>
      <div className="product-facts">
        <div><span>{t("timing.state")}</span><strong>{!visible.ready ? t("timing.warming")
          : t(visible.state === "defensive" ? "timing.defensive" : "timing.neutral")}</strong></div>
        <div><span>{t("timing.exposure")}</span><strong>{percent(visible.risk_scalar)}</strong></div>
        <div><span>{t("timing.cash")}</span><strong>{percent(visible.cash_weight)}</strong></div>
        <div><span>{t("timing.percentile")}</span><strong>{percent(visible.percentile)}</strong></div>
      </div>
      <p>{t("timing.decision")}: {visible.decision_session} → {visible.effective_session}</p>
      <p>{t("timing.parent")}: {visible.parent_decision_session}</p>
      <p>{t(visible.emit_target ? "timing.changed" : "timing.unchanged")}</p>
      {run.data?.reused && <p role="status">{t("timing.reused")}</p>}
      <div className="allocation-grid">
        {visible.weights.filter(item => Number(item.target_weight) > 0).map(item =>
          <article key={item.security_sid}><span>{t("product.asset")}</span>
            <strong>{assetLabels[item.security_sid] ?? t("timing.unresolvedAsset")}</strong>
            <b>{percent(item.target_weight)}</b></article>)}
        <article><span>{t("timing.cash")}</span><b>{percent(visible.cash_weight)}</b></article>
      </div>
    </>}
  </section>;
}
