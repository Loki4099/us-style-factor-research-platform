import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, test, vi } from "vitest";

import { api } from "../api/client";
import i18n from "../i18n";
import { ExperimentsPage } from "../pages/ExperimentsPage";

vi.mock("../components/V022IdentityPanel", () => ({
  V022IdentityPanel: () => <div data-testid="identity-panel" />,
}));

beforeEach(async () => {
  vi.restoreAllMocks();
  await i18n.changeLanguage("en");
});

test("experiment history exposes the exact current compile launch action", async () => {
  vi.spyOn(api, "graphDraftByKey").mockResolvedValue({
    graph_draft_id: "11111111-1111-4111-8111-111111111111",
    revision: 7,
  } as never);
  vi.spyOn(api, "currentGraphDraftCompile").mockResolvedValue({
    graph_draft_id: "11111111-1111-4111-8111-111111111111",
    graph_draft_revision: 7,
    graph_fingerprint: "a".repeat(64),
  } as never);
  vi.spyOn(api, "graphSuites").mockResolvedValue({
    context: { api_version: "v2", system_version: "0.22.0", read_only: false },
    quality: { state: "ok", codes: [] },
    contract_version: "v0.22.0",
    items: [],
    total_count: 0,
    limit: 50,
    offset: 0,
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/experiments"]}>
        <ExperimentsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  const launch = await screen.findByRole("link", {
    name: /Review and start experiment/,
  });
  expect(launch).toHaveAttribute("href", "/experiment-launch");
  expect(screen.getByText("a".repeat(64))).toBeInTheDocument();
});

test("a submitted Suite with no work yet remains a waiting runtime state", async () => {
  const suiteId = "22222222-2222-4222-8222-222222222222";
  vi.spyOn(api, "graphSuiteStatus").mockResolvedValue({
    context: { api_version: "v2", system_version: "0.22.0", read_only: false },
    quality: { state: "ok", codes: [] },
    contract_version: "v0.22.0",
    research_suite_id: suiteId,
    compiled_research_graph_id: "33333333-3333-4333-8333-333333333333",
    status: "not_started",
    total: 0,
    terminal: 0,
    complete: false,
    status_counts: {},
    suite_mode: "exploratory",
  });
  const results = vi.spyOn(api, "graphSuiteResults");
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/experiments?graph_suite=${suiteId}`]}>
        <ExperimentsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  expect(await screen.findByText(
    "Experiment submitted; waiting for its runtime plan",
  )).toBeInTheDocument();
  expect(screen.getByText(/Closing the browser does not interrupt/)).toBeInTheDocument();
  expect(results).not.toHaveBeenCalled();
});
