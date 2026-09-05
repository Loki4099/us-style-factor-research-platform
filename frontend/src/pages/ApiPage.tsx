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
      <pre className="endpoint-list"><code>GET  /api/v2/health{"\n"}GET  /api/v2/session{"\n"}GET  /api/v2/runtime-status{"\n"}GET  /api/v2/capabilities{"\n"}GET  /api/v2/current/asset-pools{"\n"}GET  /api/v2/current/research-methods{"\n"}GET  /api/v2/current/factor-library{"\n"}POST /api/v2/current/experiment-window-choices{"\n"}POST /api/v2/current/experiment-compilations{"\n"}POST /api/v2/current/experiment-tasks{"\n"}GET  /api/v2/current/experiment-tasks/&#123;id&#125;{"\n"}GET  /api/v2/current/experiment-tasks/&#123;id&#125;/result{"\n"}POST /api/v2/current/experiment-tasks/&#123;id&#125;/cancel{"\n"}POST /api/v2/current/experiment-tasks/&#123;id&#125;/retry{"\n"}DELETE /api/v2/current/experiment-tasks/&#123;id&#125;</code></pre>
    </div>
  );
}
