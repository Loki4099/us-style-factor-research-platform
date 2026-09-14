import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, test, vi } from "vitest";

import { api, type ProductTimingView } from "../api/client";
import i18n from "../i18n";
import { ProductTimingPanel } from "../pages/ProductTimingPanel";

const versionId = "11111111-1111-4111-8111-111111111111";
const view: ProductTimingView = {
  schema_version: "product_timing_view.v1", product_key: "rotation", product_version_id: versionId,
  decision_session: "2026-09-10", effective_session: "2026-09-11", known_at: "2026-09-10T07:00:00Z",
  parent_decision_session: "2026-08-31", state: "defensive", ready: true, raw_value: 0.04,
  percentile: 0.85, risk_scalar: "0.5", cash_weight: "0.5", emit_target: false,
  target_identity: "target-one", weights: [{ security_sid: "asset-one", target_weight: "0.5" }],
  published_sessions: [], reused: false,
};

beforeEach(async () => { await i18n.changeLanguage("zh-CN"); });

function mount(canRun = true) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>
    <ProductTimingPanel productKey="rotation" versionId={versionId} canRun={canRun}
      labels={{ "asset-one": "沪深300 ETF" }} />
  </QueryClientProvider>);
}

test("timing view uses target exposure and the retained parent date", async () => {
  vi.spyOn(api, "productTiming").mockResolvedValue(view);
  const run = vi.spyOn(api, "runProductTiming").mockResolvedValue({ ...view, reused: true });
  mount();
  expect(await screen.findByText("防御配置")).toBeInTheDocument();
  expect(screen.getByText(/2026-08-31/)).toBeInTheDocument();
  expect(screen.getByText("沪深300 ETF")).toBeInTheDocument();
  expect(screen.getByText("85.00%")).toBeInTheDocument();
  expect(screen.getByText(/未触发调仓/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "更新择时推荐" }));
  await waitFor(() => expect(run).toHaveBeenCalledWith("rotation", versionId));
  expect(await screen.findByText(/当天已完成更新/)).toBeInTheDocument();
});

test("a failed update preserves the last successful recommendation", async () => {
  vi.spyOn(api, "productTiming").mockResolvedValue(view);
  vi.spyOn(api, "runProductTiming").mockRejectedValue(new Error("source changed"));
  mount();
  await screen.findByText("防御配置");
  fireEvent.click(screen.getByRole("button", { name: "更新择时推荐" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("上一次成功");
  expect(screen.getByText("沪深300 ETF")).toBeInTheDocument();
  expect(screen.getByText("85.00%")).toBeInTheDocument();
});

test("read-only timing can be viewed but not run", async () => {
  vi.spyOn(api, "productTiming").mockResolvedValue(view);
  const run = vi.spyOn(api, "runProductTiming");
  mount(false);
  await screen.findByText("防御配置");
  expect(screen.getByRole("button", { name: "更新择时推荐" })).toBeDisabled();
  expect(run).not.toHaveBeenCalled();
});

test("a different bound version cannot appear as the selected version's allocation", async () => {
  vi.spyOn(api, "productTiming").mockResolvedValue({ ...view, product_version_id: "another-version" });
  mount();
  expect(await screen.findByRole("alert")).toHaveTextContent("版本不同");
  expect(screen.queryByText("沪深300 ETF")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "更新择时推荐" })).toBeDisabled();
});

test("missing percentile is readiness, not a zero-percentile signal", async () => {
  vi.spyOn(api, "productTiming").mockResolvedValue({ ...view, ready: false, percentile: null });
  mount();
  expect(await screen.findByText("历史样本积累中")).toBeInTheDocument();
  expect(screen.queryByText("0.00%")).not.toBeInTheDocument();
});
