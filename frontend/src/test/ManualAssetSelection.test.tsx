import { render, screen, fireEvent } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { describe, it, expect, vi } from "vitest";
import { AssetDirectory } from "../research/AssetDirectory";
import { api } from "../api/client";

vi.mock("../api/client", () => ({api: {assetPoolAssets: vi.fn()}}));

describe("manual asset admission", () => {
  it("retains historical cards but prevents adding currently unavailable assets", async () => {
    vi.mocked(api.assetPoolAssets).mockResolvedValue({items: [
      {security_sid:"live", security_key:"LIVE", symbol:"LIVE", name:"Live", currently_available:true},
      {security_sid:"old", security_key:"OLD", symbol:"OLD", name:"Old", currently_available:false},
    ]} as Awaited<ReturnType<typeof api.assetPoolAssets>>);
    const onChange=vi.fn();
    render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}>
      <MemoryRouter><AssetDirectory channel="fixture" value={{mode:"subset",subject_keys:[]}} onChange={onChange} zh={false}/></MemoryRouter>
    </QueryClientProvider>);
    expect(await screen.findByRole("checkbox",{name:"Select OLD"})).toBeDisabled();
    expect(screen.getByRole("checkbox",{name:"Select LIVE"})).toBeEnabled();
    fireEvent.click(screen.getByRole("button",{name:"Select all matches"}));
    expect(onChange).toHaveBeenCalledWith({mode:"subset",subject_keys:["LIVE"]});
  });
});
