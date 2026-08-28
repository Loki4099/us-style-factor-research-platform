import { useTranslation } from "react-i18next";

export function ApiPage() {
  const { t } = useTranslation();
  return (
    <div className="page api-page">
      <header className="page-heading"><div><p className="eyebrow">SYSTEM / CONTRACT</p><h1>{t("api.title")}</h1><p>{t("api.subtitle")}</p></div></header>
      <section className="api-actions">
        <a className="primary-button" href="/api/v2/docs" target="_blank">{t("api.docs")} ↗</a>
        <a className="secondary-button" href="/api/v2/openapi.json" download>{t("api.contract")}</a>
      </section>
      <section className="rule-card"><span>V2</span><div><h2>{t("api.ruleTitle")}</h2><p>{t("api.ruleBody")}</p></div></section>
      <pre className="endpoint-list"><code>GET  /api/v2/health{"\n"}GET  /api/v2/runtime-status{"\n"}GET  /api/v2/catalog/assets{"\n"}GET  /api/v2/current/factor-library{"\n"}POST /api/v2/workspace/graph-drafts{"\n"}POST /api/v2/workspace/graph-drafts/&#123;id&#125;/compile{"\n"}POST /api/v2/workspace/graph-suite-launch-batches{"\n"}GET  /api/v2/workspace/graph-suites{"\n"}GET  /api/v2/workspace/graph-suites/&#123;id&#125;/results{"\n"}GET  /api/v2/current/experiments{"\n"}GET  /api/v2/current/products{"\n"}GET  /api/v2/current/data-refresh/status{"\n"}GET  /api/v2/artifacts</code></pre>
    </div>
  );
}
