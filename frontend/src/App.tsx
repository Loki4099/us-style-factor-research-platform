import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { lazy, Suspense } from "react";
import { BrowserRouter, Navigate, Outlet, Route, Routes, useLocation } from "react-router-dom";
import { useTranslation } from "react-i18next";

import { AppShell } from "./components/AppShell";
import { ApiPage } from "./pages/ApiPage";
import { AssetsPage } from "./pages/AssetsPage";
import { ArtifactDetailPage } from "./pages/ArtifactDetailPage";
import { ArtifactsPage } from "./pages/ArtifactsPage";
import { FactorsPage } from "./pages/FactorsPage";
import { ExperimentsPage } from "./pages/ExperimentsPage";
import { PlannedPage } from "./pages/PlannedPage";
import { SignalsPage } from "./pages/SignalsPage";
import { ModelsPage } from "./pages/ModelsPage";
import { StrategiesPage } from "./pages/StrategiesPage";
import { WorkspacePage } from "./pages/WorkspacePage";
import { RunsPage } from "./pages/RunsPage";
import { useV022ReleaseControl } from "./release/useV022ReleaseControl";
import { WorkspaceSelectionProvider } from "./workspace/WorkspaceSelectionContext";

const GraphWorkspaceRoute = lazy(() => import("./workspace/GraphWorkspaceRoute"));
const GraphWorkspaceViewRoute = lazy(() => import("./workspace/GraphWorkspaceRoute").then((module) => ({
  default: module.GraphWorkspaceViewRoute,
})));
const ProductsPage = lazy(() => import("./pages/ProductsPage").then((module) => ({
  default: module.ProductsPage,
})));

function lazyRoute(element: React.ReactNode) {
  return <Suspense fallback={<p role="status">Loading page…</p>}>{element}</Suspense>;
}

function RedirectWithSearch({ pathname, hash }: { pathname: string; hash?: string }) {
  const location = useLocation();
  return <Navigate replace to={{ pathname, search: location.search, hash }} />;
}

function LegacyWorkspaceLayout() {
  const release = useV022ReleaseControl();
  const location = useLocation();
  if (release.isLoading) return <p role="status">Loading release contract…</p>;
  if (release.error) return <ReleaseBoundaryPage kind="unavailable" />;
  if (release.data?.v021_research_creation_allowed !== true) {
    if (release.data?.default_contract === "v0.22" && location.pathname === "/") {
      return <Navigate replace to={{ pathname: "/processing-1", search: location.search }} />;
    }
    return <ReleaseBoundaryPage kind={release.data?.maintenance_read_only ? "maintenance" : "legacy_closed"} />;
  }
  return <WorkspaceSelectionProvider><Outlet /></WorkspaceSelectionProvider>;
}

function ReleaseBoundaryPage({ kind }: { kind: "unavailable" | "maintenance" | "legacy_closed" }) {
  const { i18n } = useTranslation();
  const chinese = (i18n.resolvedLanguage ?? "zh-CN") === "zh-CN";
  const copy = kind === "maintenance"
    ? {
        title: chinese ? "系统处于维护只读状态" : "The system is in maintenance read-only mode",
        body: chinese ? "研究创建和修改已经暂停；为保护现有草稿，本页面没有挂载任何可写研究工作区。" : "Research creation and mutation are paused. No writable research workspace was mounted, protecting existing drafts.",
      }
    : kind === "legacy_closed"
    ? {
        title: chinese ? "v0.21 研究编辑已关闭" : "v0.21 research editing is closed",
        body: chinese ? "当前版本已切换至三个加工层和一个聚合层；旧因子、信号和模型页面仅保留为回退代码，不再接受编辑。" : "The active contract now uses three processing layers and one aggregation layer. Legacy Factor, Signal, and Model pages remain only as rollback code.",
      }
    : {
        title: chinese ? "无法验证研究发布状态" : "The research release state could not be verified",
        body: chinese ? "系统按失败关闭处理；为保护现有草稿，本页面没有挂载任何可写研究工作区。" : "The interface failed closed. No writable research workspace was mounted, protecting existing drafts.",
      };
  return <div className="page"><header className="page-heading"><div>
    <p className="eyebrow">RELEASE CONTROL</p>
    <h1>{copy.title}</h1>
    <p>{copy.body}</p>
  </div></header></div>;
}

export const queryClient = new QueryClient({
  defaultOptions: { queries: { staleTime: 30_000, retry: 1, refetchOnWindowFocus: false } },
});

export function AppRoutes() {
  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route element={<LegacyWorkspaceLayout />}>
          <Route index element={<WorkspacePage />} />
          <Route path="assets" element={<AssetsPage />} />
          <Route path="factors" element={<FactorsPage />} />
          <Route path="signals" element={<SignalsPage />} />
          <Route path="models" element={<ModelsPage />} />
          <Route path="strategies" element={<StrategiesPage />} />
          <Route path="data" element={<WorkspacePage />} />
        </Route>
        <Route element={lazyRoute(<GraphWorkspaceRoute />)}>
          <Route path="research-context" element={lazyRoute(<GraphWorkspaceViewRoute view="context" />)} />
          <Route path="processing-1" element={lazyRoute(<GraphWorkspaceViewRoute view={1} />)} />
          <Route path="processing-2" element={lazyRoute(<GraphWorkspaceViewRoute view={2} />)} />
          <Route path="processing-3" element={lazyRoute(<GraphWorkspaceViewRoute view={3} />)} />
          <Route path="aggregation" element={lazyRoute(<GraphWorkspaceViewRoute view="aggregation" />)} />
          <Route path="strategy-configuration" element={lazyRoute(<GraphWorkspaceViewRoute view="strategy" />)} />
          <Route path="research-review" element={<RedirectWithSearch pathname="/strategy-configuration" hash="#configuration-review" />} />
        </Route>
        <Route path="workspace-v022" element={lazyRoute(<GraphWorkspaceRoute />)}>
          <Route index element={<Navigate replace to="processing-1" />} />
          <Route path="context" element={lazyRoute(<GraphWorkspaceViewRoute view="context" />)} />
          <Route path="processing-1" element={lazyRoute(<GraphWorkspaceViewRoute view={1} />)} />
          <Route path="processing-2" element={lazyRoute(<GraphWorkspaceViewRoute view={2} />)} />
          <Route path="processing-3" element={lazyRoute(<GraphWorkspaceViewRoute view={3} />)} />
          <Route path="aggregation" element={lazyRoute(<GraphWorkspaceViewRoute view="aggregation" />)} />
          <Route path="strategy" element={lazyRoute(<GraphWorkspaceViewRoute view="strategy" />)} />
          <Route path="review" element={<RedirectWithSearch pathname="/workspace-v022/strategy" hash="#configuration-review" />} />
        </Route>
        <Route path="experiments" element={<ExperimentsPage />} />
        <Route path="products" element={lazyRoute(<ProductsPage />)} />
        <Route path="products/:enrollmentId" element={lazyRoute(<ProductsPage />)} />
        <Route path="compare" element={lazyRoute(<ProductsPage />)} />
        <Route path="artifacts" element={<ArtifactsPage />} />
        <Route path="artifacts/:artifactId" element={<ArtifactDetailPage />} />
        <Route path="runs" element={<RunsPage />} />
        <Route path="api" element={<ApiPage />} />
        <Route path="*" element={<PlannedPage titleKey="nav.dashboard" milestone="M1D" />} />
      </Route>
    </Routes>
  );
}

export default function App() {
  return <QueryClientProvider client={queryClient}><BrowserRouter><AppRoutes /></BrowserRouter></QueryClientProvider>;
}
