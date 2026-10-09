import { DataFreshness } from "./DataFreshness";
import { useFactorCapabilities } from "../research/OwnedFactorCatalog";
import { FRAMEWORK_SESSION_KEY } from "../research/frameworkState";
import { readCurrentExperimentTaskId } from "../experiment/session";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { setLanguage, type SupportedLanguage } from "../i18n";
import fledglingLogo from "../assets/fledgling-logo.svg";

import { useCurrentRuntimeStatus } from "../runtime/useCurrentRuntimeStatus";

function workspaceNavigation() {
  const researchItems = [
    ["nav.assets", "/research-context"],
    ["nav.strategies", "/strategy-configuration"],
    ["nav.signalSources", "/signal-sources"],
    ["nav.factors", "/factors"],
    ["nav.aggregation", "/aggregation"],
  ] as const;
  return [
    {
      label: "nav.research",
      items: researchItems,
    },
    {
      label: "nav.execution",
      items: [
        ["nav.experiments", "/experiments"],
        ["nav.products", "/products"],
      ],
    },
    {
      label: "nav.system",
      items: [["nav.api", "/api"]],
    },
  ] as const;
}

const neutralNavigation = [
  {
    label: "nav.execution",
    items: [["nav.experiments", "/experiments"]],
  },
  {
    label: "nav.system",
    items: [["nav.api", "/api"]],
  },
] as const;

export function buildNavigationSearch(
  locationSearch: string,
  language: SupportedLanguage,
  frequency: "weekly" | "monthly",
  destination: string,
  contract = "v0.24",
) {
  const params = new URLSearchParams({
    lang: language,
    frequency,
    contract,
  });
  if (destination === "/experiments") {
    const routeTaskId = new URLSearchParams(locationSearch).get("experiment_task");
    const taskId = routeTaskId ?? (!sessionStorage.getItem(FRAMEWORK_SESSION_KEY) ? readCurrentExperimentTaskId() : null);
    if (taskId) params.set("experiment_task", taskId);
  }
  return `?${params.toString()}`;
}

export function AppShell() {
  const { t, i18n } = useTranslation();
  const location = useLocation();
  const runtime = useCurrentRuntimeStatus();
  const factorCapabilities = useFactorCapabilities();
  const version = runtime.data?.context?.system_version ? `v${runtime.data.context.system_version.split(".").slice(0, 2).join(".")}` : "—";
  const neutralMode = runtime.isLoading || runtime.isError || runtime.data?.maintenance_read_only === true;
  const language = (i18n.resolvedLanguage ?? "zh-CN") as SupportedLanguage;
  const requestedFrequency = new URLSearchParams(location.search).get("frequency");
  const frequency = requestedFrequency === "monthly" ? "monthly" : "weekly";
  const navigation = neutralMode
    ? neutralNavigation
    : workspaceNavigation().map(section => ({...section, items: section.items.filter(item => !factorCapabilities.data?.enabled || item[1] !== "/signal-sources")}));
  const [navigationOpen, setNavigationOpen] = useState(false);

  return (
    <div className="app-shell">
      <a className="skip-link" href="#main-content">{t("common.skipToContent")}</a>
      <aside className={`sidebar${navigationOpen ? " nav-open" : ""}`}>
        <div className="brand-lockup">
          <img className="brand-mark" src={fledglingLogo} alt="" aria-hidden="true" />
          <div><strong>{t("brand.name")}</strong><small>{language === "zh-CN" ? `研究工作台 · ${version}` : `Research workspace · ${version}`}</small></div>
        </div>
        <button
          className="mobile-nav-toggle"
          type="button"
          aria-expanded={navigationOpen}
          aria-controls="primary-navigation"
          onClick={() => setNavigationOpen((open) => !open)}
        >{navigationOpen ? (language === "zh-CN" ? "关闭导航" : "Close menu") : (language === "zh-CN" ? "打开导航" : "Open menu")}</button>
        <nav id="primary-navigation" aria-label={t("common.primaryNavigation")}>
          {navigation.map((group) => (
            <section className="nav-group" key={group.label}>
              <p>{t(group.label)}</p>
              {group.items.map(([label, path]) => (
                <NavLink key={path} to={{
                  pathname: path,
                  search: buildNavigationSearch(location.search, language, frequency, path, version),
                }} onClick={() => setNavigationOpen(false)}>
                  {t(label)}
                </NavLink>
              ))}
            </section>
          ))}
        </nav>
        <div className="sidebar-footer">
          <span className="read-only-dot" /> {runtime.data?.maintenance_read_only
            ? t("common.readOnly")
            : (language === "zh-CN" ? "当前系统 · 可编辑" : "Current system · editable")}
        </div>
      </aside>
      <div className="workspace">
        <header className="topbar">
          <span className="topbar-context">MIGRATORY BIRD LAB · {version}</span>
          <div className="language-switch" aria-label={t("common.language")}>
            {(["zh-CN", "en"] as const).map((item) => (
              <button
                className={language === item ? "active" : ""}
                key={item}
                onClick={() => void setLanguage(item)}
                aria-pressed={language === item}
                type="button"
              >
                {item === "zh-CN" ? "中文" : "EN"}
              </button>
            ))}
          </div>
        </header>
        <main id="main-content" tabIndex={-1}><DataFreshness /><Outlet /></main>
      </div>
    </div>
  );
}
