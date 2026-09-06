import i18n from "i18next";
import { initReactI18next } from "react-i18next";

export const supportedLanguages = ["zh-CN", "en"] as const;
export type SupportedLanguage = (typeof supportedLanguages)[number];

const zh = {
  brand: { name: "候鸟实验室" },
  nav: {
    dashboard: "研究台",
    research: "研究",
    assets: "资产",
    factors: "因子",
    aggregation: "聚合层",
    execution: "实验执行",
    products: "产品",
    strategies: "策略",
    experiments: "实验",
    system: "系统",
    api: "API",
    unavailableRoute: "不可用页面",
  },
  common: {
    loading: "正在读取当前结果…",
    retry: "重新加载",
    noData: "暂无符合条件的数据",
    readOnly: "本地研究环境",
    unavailable: "当前不可用",
    skipToContent: "跳到主要内容",
    primaryNavigation: "主导航",
    language: "界面语言",
  },
  api: {
    title: "Current API",
    subtitle: "OpenAPI 是 v0.24 前后端共享契约，覆盖资产池、因子、研究方法、会话编译与实验运行。",
    docs: "打开交互式 API 文档",
    contract: "下载 OpenAPI JSON",
    ruleTitle: "当前边界",
    ruleBody: "查询与受控写入都通过同一套 current API；维护只读状态会统一拒绝写入。",
  },
  planned: {
    title: "当前版本未提供此界面",
    body: "MigratoryBird v0.24 未开放此功能；当前页面不展示模拟或占位数据。",
  },
  states: {
    ok: "正常",
    partial: "不完整",
    warning: "需注意",
    error: "不可用",
    published: "已发布",
    draft: "草稿",
    retired: "已退役",
    superseded: "已替代",
    tainted: "受污染",
    invalidated: "已失效",
  },
};

const en: typeof zh = {
  brand: { name: "Migratory Bird Lab" },
  nav: {
    dashboard: "Research desk",
    research: "Research",
    assets: "Assets",
    factors: "Factors",
    aggregation: "Aggregation",
    execution: "Experiment execution",
    products: "Products",
    strategies: "Strategies",
    experiments: "Experiments",
    system: "System",
    api: "API",
    unavailableRoute: "Unavailable page",
  },
  common: {
    loading: "Reading current results…",
    retry: "Reload",
    noData: "No matching data",
    readOnly: "Local research environment",
    unavailable: "Currently unavailable",
    skipToContent: "Skip to main content",
    primaryNavigation: "Primary navigation",
    language: "Interface language",
  },
  api: {
    title: "Current API",
    subtitle: "OpenAPI is the shared v0.24 contract for Asset Pools, factors, research methods, session compilation, and experiment execution.",
    docs: "Open interactive API docs",
    contract: "Download OpenAPI JSON",
    ruleTitle: "Current boundary",
    ruleBody: "Queries and controlled mutations use one current API. Maintenance read-only mode blocks mutations consistently.",
  },
  planned: {
    title: "This interface is unavailable in the current release",
    body: "MigratoryBird v0.24 does not expose this capability. No simulated or placeholder data is shown.",
  },
  states: {
    ok: "Healthy",
    partial: "Partial",
    warning: "Attention",
    error: "Unavailable",
    published: "Published",
    draft: "Draft",
    retired: "Retired",
    superseded: "Superseded",
    tainted: "Tainted",
    invalidated: "Invalidated",
  },
};

function initialLanguage(): SupportedLanguage {
  const urlLanguage = new URLSearchParams(window.location.search).get("lang");
  if (urlLanguage === "en" || urlLanguage === "zh-CN") return urlLanguage;
  return window.localStorage.getItem("style-rotation-language") === "en" ? "en" : "zh-CN";
}

const startupLanguage = initialLanguage();
document.documentElement.lang = startupLanguage;

void i18n.use(initReactI18next).init({
  resources: { "zh-CN": { translation: zh }, en: { translation: en } },
  lng: startupLanguage,
  fallbackLng: "en",
  interpolation: { escapeValue: false },
});

export async function setLanguage(language: SupportedLanguage): Promise<void> {
  window.localStorage.setItem("style-rotation-language", language);
  const url = new URL(window.location.href);
  url.searchParams.set("lang", language);
  window.history.replaceState({}, "", `${url.pathname}${url.search}${url.hash}`);
  document.documentElement.lang = language;
  await i18n.changeLanguage(language);
}

export default i18n;
