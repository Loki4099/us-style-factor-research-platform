import { useTranslation } from "react-i18next";

export function PlannedPage({ titleKey, statusLabel }: { titleKey: string; statusLabel: string }) {
  const { t } = useTranslation();
  return (
    <div className="page planned-page">
      <p className="eyebrow">{statusLabel} / {t("common.unavailable")}</p>
      <h1>{t(titleKey)}</h1>
      <div className="planned-illustration"><div className="egg"><span /></div><i /></div>
      <h2>{t("planned.title")}</h2>
      <p>{t("planned.body")}</p>
    </div>
  );
}
