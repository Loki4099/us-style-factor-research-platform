import {
  createContext,
  type ReactNode,
  useContext,
  useMemo,
  useState,
} from "react";

const STORAGE_KEY = "MigratoryBird-v0.24:research-workspace";

export type ScheduleKey = "weekly" | "monthly";

export interface ResearchWorkspaceState {
  schemaVersion: 1;
  activationChannel: string;
  selectedFactorIds: string[];
  modelFamilyKey: string;
  targetKey: string | null;
  trainingPresetKey: string | null;
  strategyVariantKey: string;
  strategyPresetKey: string;
  schedules: ScheduleKey[];
  defenseVariantKey: "none" | "rsp_spy63_relative_strength_defense";
}

interface ResearchWorkspaceContextValue {
  state: ResearchWorkspaceState;
  update: (patch: Partial<Omit<ResearchWorkspaceState, "schemaVersion">>) => void;
  reset: () => void;
}

const DEFAULT_STATE: ResearchWorkspaceState = {
  schemaVersion: 1,
  activationChannel: "research_us_stock_sp500_historical",
  selectedFactorIds: ["core.total_return.w20"],
  modelFamilyKey: "ridge_cross_sectional_regression",
  targetKey: "forward_rank_h21",
  trainingPresetKey: "expanding_daily_ridge_alpha1_standardized_v2",
  strategyVariantKey: "cross_section_rank_top_k_large_cap",
  strategyPresetKey: "k10",
  schedules: ["weekly", "monthly"],
  defenseVariantKey: "none",
};

const Context = createContext<ResearchWorkspaceContextValue | null>(null);

function readState(): ResearchWorkspaceState {
  try {
    const raw = window.sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return DEFAULT_STATE;
    const value = JSON.parse(raw) as Partial<ResearchWorkspaceState>;
    if (
      value.schemaVersion !== 1
      || typeof value.activationChannel !== "string"
      || !Array.isArray(value.selectedFactorIds)
      || typeof value.modelFamilyKey !== "string"
      || typeof value.strategyVariantKey !== "string"
      || typeof value.strategyPresetKey !== "string"
      || !Array.isArray(value.schedules)
    ) {
      window.sessionStorage.removeItem(STORAGE_KEY);
      return DEFAULT_STATE;
    }
    return value as ResearchWorkspaceState;
  } catch {
    window.sessionStorage.removeItem(STORAGE_KEY);
    return DEFAULT_STATE;
  }
}

export function ResearchWorkspaceProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<ResearchWorkspaceState>(readState);
  const value = useMemo<ResearchWorkspaceContextValue>(() => ({
    state,
    update: (patch) => setState((current) => {
      const next = { ...current, ...patch };
      window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(next));
      return next;
    }),
    reset: () => {
      window.sessionStorage.removeItem(STORAGE_KEY);
      setState(DEFAULT_STATE);
    },
  }), [state]);
  return <Context.Provider value={value}>{children}</Context.Provider>;
}

export function useResearchWorkspace(): ResearchWorkspaceContextValue {
  const value = useContext(Context);
  if (!value) throw new Error("useResearchWorkspace requires ResearchWorkspaceProvider");
  return value;
}

export function selectedAssetType(activationChannel: string): "stock" | "etf" {
  return activationChannel.includes("etf") ? "etf" : "stock";
}

export { STORAGE_KEY as RESEARCH_WORKSPACE_STORAGE_KEY };
