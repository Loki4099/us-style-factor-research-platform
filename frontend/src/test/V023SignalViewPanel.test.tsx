import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { V023SignalViewPanel } from "../components/V023SignalViewPanel";

describe("V023SignalViewPanel", () => {
  it("saves one explicit ordered signal transform", async () => {
    const onSave = vi.fn().mockResolvedValue(true);
    render(<V023SignalViewPanel
      selection={{
        asset_type: "etf",
        selected_pack_keys: ["core_technical_28"],
        explicit_definition_ids: [],
        ordered_definition_ids: ["core.total_return.w5", "core.realized_volatility.w20"],
        selection_fingerprint: "a".repeat(64),
      }}
      saved={[]}
      disabled={false}
      chinese
      onSave={onSave}
      onClear={vi.fn().mockResolvedValue(true)}
    />);

    fireEvent.click(screen.getByRole("button", { name: "添加输入视图" }));
    fireEvent.change(screen.getByLabelText("来源因子"), {
      target: { value: "core.realized_volatility.w20" },
    });
    fireEvent.change(screen.getByLabelText("经济方向"), {
      target: { value: "-1" },
    });
    fireEvent.click(screen.getByRole("button", { name: "保存确定性聚合视图" }));

    await waitFor(() => expect(onSave).toHaveBeenCalledWith([{
      definitionId: "core.realized_volatility.w20",
      transforms: [
        { transform: "cs_rank", direction: 1 },
        { transform: "signed_view", direction: -1 },
      ],
    }]));
  });
});
