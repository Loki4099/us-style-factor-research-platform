import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { expect, test, vi } from "vitest";
import { ProductFreshness, DataFreshness } from "../components/DataFreshness";
import i18n from "../i18n";

async function show(body: unknown, status = 200, full = false) {
  await i18n.changeLanguage("en");
  vi.stubGlobal("fetch", vi.fn(async () => Response.json(body, { status })));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}>{full ? <DataFreshness/> : <ProductFreshness productKey="p"/>}</QueryClientProvider>);
}

test.each([[true, "Current"], [false, "Update pending"]])("uses shared API freshness %s", async (current, label) => {
  await show({products: [{product_key: "p", expected_signal_session: "2026-10-02", recommendation_session: "2026-10-02", recommendation_current: current}]});
  expect(await screen.findByText(new RegExp(label))).toBeInTheDocument();
});
test("missing entry is unknown", async () => {
  await show({products: []});
  expect(await screen.findByText("Recommendation freshness unknown")).toBeInTheDocument();
});
test("failed query does not imply current", async () => {
  await show({}, 503);
  expect(await screen.findByText("Recommendation freshness unavailable")).toBeInTheDocument();
});
test("empty market list is not latest and blockers are visible", async () => {
  await show({worker_alive: true,lanes: [],products: [],tasks: [{kind:"backtest",subject:"p",state:"blocked",failure_code:"fixture"}]}, 200, true);
  expect(await screen.findByText(/Some data pending/)).toBeInTheDocument();
  expect(screen.getByText(/Blocked pending input/)).toBeInTheDocument();
});

test("publication pending is not mislabeled as input revision", async () => {
  await show({products: [{product_key: "p", expected_signal_session: "2026-10-02", recommendation_session: "2026-10-02", recommendation_current: false, input_readiness: "waiting"}]});
  expect(await screen.findByText(/Inputs are preparing/)).toBeInTheDocument();
  expect(screen.queryByText(/Inputs have changed/)).not.toBeInTheDocument();
});
