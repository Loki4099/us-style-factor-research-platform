import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { api } from "../api/client";
import { FrameworkProductPromotion } from "../product/FrameworkProductPromotion";

afterEach(() => {vi.restoreAllMocks(); sessionStorage.clear();});
test("promotion requires confirmation and preserves the selected result identity", async () => {
  const save = vi.spyOn(api, "promoteFramework").mockResolvedValue({product_key: "fixture", version_number: 1, product_definition_id: "d", product_version_id: "v", product_research_evidence_id: "e", product_version_fingerprint: "a".repeat(64), evidence_fingerprint: "b".repeat(64), reused: false, warning_codes: []});
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><FrameworkProductPromotion taskId="task" resultId="result" zh frequencyLabel="月 / 日"/></MemoryRouter></QueryClientProvider>);
  const submit = screen.getByRole("button", {name: "晋级产品"});
  expect(submit).toBeDisabled();
  fireEvent.change(screen.getByLabelText("产品标识"), {target: {value: "fixture"}});
  fireEvent.change(screen.getByLabelText("产品名称"), {target: {value: "产品"}});
  fireEvent.change(screen.getByLabelText("因子替代说明（如适用）"), {target: {value: "RSP/SPY63 → SPY60日波动率；不同研究结果"}});
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(submit);
  await waitFor(() => expect(save).toHaveBeenCalledWith("task", expect.objectContaining({source_result_id: "result", user_confirmation: true, substitution_note: "RSP/SPY63 → SPY60日波动率；不同研究结果"})));
  expect(await screen.findByRole("link", {name: "查看产品"})).toHaveAttribute("href", "/products/fixture");
  expect(submit).toBeDisabled();
});
