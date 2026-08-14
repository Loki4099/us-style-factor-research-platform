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
