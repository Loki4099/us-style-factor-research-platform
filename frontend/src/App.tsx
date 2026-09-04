import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router-dom";

import { AppShell } from "./components/AppShell";
import { ApiPage } from "./pages/ApiPage";
import { ExperimentsPage } from "./pages/ExperimentsPage";
import { PlannedPage } from "./pages/PlannedPage";
import { ResearchWorkspacePage } from "./pages/ResearchWorkspacePage";
import ResearchWorkspaceRoute from "./research/ResearchWorkspaceRoute";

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
        <Route path="research-context" element={<ResearchWorkspacePage view="context" />} />
        <Route path="factors" element={<ResearchWorkspacePage view="factors" />} />
        <Route path="aggregation" element={<ResearchWorkspacePage view="model" />} />
        <Route path="strategy-configuration" element={<ResearchWorkspacePage view="strategy" />} />
        <Route path="experiment-launch" element={<ResearchWorkspacePage view="launch" />} />
      </Route>
      <Route path="experiments" element={<ExperimentsPage />} />
      <Route path="products" element={<PlannedPage titleKey="nav.products" milestone="Post-WP4" />} />
      <Route path="api" element={<ApiPage />} />
      <Route path="*" element={<PlannedPage titleKey="nav.dashboard" milestone="v0.24" />} />
    </Route>
  </Routes>;
}

export default function App() {
  return <QueryClientProvider client={queryClient}><BrowserRouter><AppRoutes /></BrowserRouter></QueryClientProvider>;
}
