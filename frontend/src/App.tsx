import { reconcileFrameworkEpoch } from "./research/frameworkPreparation";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState } from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router-dom";

import { AssetDetailPage } from "./pages/AssetDetailPage";
import { AppShell } from "./components/AppShell";
import { ApiPage } from "./pages/ApiPage";
import { ExperimentsPage } from "./pages/ExperimentsPage";
import { PlannedPage } from "./pages/PlannedPage";
import { ProductsPage } from "./pages/ProductsPage";
import { ResearchWorkspacePage } from "./pages/ResearchWorkspacePage";
import ResearchWorkspaceRoute from "./research/ResearchWorkspaceRoute";
import { RESEARCH_WORKSPACE_ROUTES } from "./research/routes";
import { reconcileCurrentBrowserSessionEpoch } from "./experiment/session";
import { useCurrentRuntimeStatus } from "./runtime/useCurrentRuntimeStatus";

function RedirectWithSearch({ pathname }: { pathname: string }) {
  const location = useLocation();
  return <Navigate replace to={{ pathname, search: location.search }} />;
}

export const queryClient = new QueryClient({
  defaultOptions: { queries: { staleTime: 30_000, retry: 1, refetchOnWindowFocus: false } },
});

export function AppRoutes() {
  return <Routes>
    <Route element={<AppShell />}>
      <Route index element={<RedirectWithSearch pathname="/research-context" />} />
      <Route element={<ResearchWorkspaceRoute />}>
        {RESEARCH_WORKSPACE_ROUTES.filter(route => route.view !== "launch").map((route) => <Route
          key={route.path}
          path={route.path.slice(1)}
          element={<ResearchWorkspacePage view={route.view} />}
        />)}
      </Route>
      <Route path="asset-details" element={<AssetDetailPage />} />
      <Route path="experiment-launch" element={<RedirectWithSearch pathname="/experiments" />} />
      <Route path="experiments" element={<ExperimentsPage />} />
      <Route path="products" element={<ProductsPage />} />
      <Route path="products/:productKey" element={<ProductsPage />} />
      <Route path="api" element={<ApiPage />} />
      <Route path="*" element={<PlannedPage titleKey="nav.unavailableRoute" statusLabel="v0.24" />} />
    </Route>
  </Routes>;
}

function EpochBoundRoutes({ epoch }: { epoch: string }) {
  const [acceptedEpoch] = useState(() => {
    reconcileCurrentBrowserSessionEpoch(epoch);
    reconcileFrameworkEpoch(epoch);
    return epoch;
  });
  return <AppRoutes key={acceptedEpoch} />;
}

function RuntimeBoundRoutes() {
  const runtime = useCurrentRuntimeStatus();
  if (runtime.isLoading) {
    return <div className="page" role="status">Validating browser session…</div>;
  }
  if (runtime.data?.workspace_compatibility_epoch) {
    return <EpochBoundRoutes
      key={runtime.data.workspace_compatibility_epoch}
      epoch={runtime.data.workspace_compatibility_epoch}
    />;
  }
  return <AppRoutes />;
}

export default function App() {
  return <QueryClientProvider client={queryClient}>
    <BrowserRouter><RuntimeBoundRoutes /></BrowserRouter>
  </QueryClientProvider>;
}
