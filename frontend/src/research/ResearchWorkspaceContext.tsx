import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useReducer,
} from "react";

import {
  readResearchWorkspaceState,
  storeResearchWorkspaceState,
} from "../experiment/session";
import {
  applyResearchWorkspaceAction,
  DEFAULT_RESEARCH_WORKSPACE_STATE,
  reconcileResearchWorkspace,
  transitionResearchWorkspace,
  type ResearchWorkspaceAction,
  type ResearchWorkspaceCatalog,
  type ResearchWorkspaceChange,
  type ResearchWorkspaceState,
} from "./workspaceState";

interface ResearchWorkspaceContextValue {
  state: ResearchWorkspaceState;
  notices: ResearchWorkspaceChange[];
  pendingReconciliation: boolean;
  transition: (
    action: ResearchWorkspaceAction,
    catalog?: ResearchWorkspaceCatalog,
  ) => void;
  reconcile: (catalog: ResearchWorkspaceCatalog) => void;
  dismissNotices: () => void;
  reset: () => void;
}

interface ResearchWorkspaceStore {
  state: ResearchWorkspaceState;
  notices: ResearchWorkspaceChange[];
  pendingReconciliation: boolean;
}

type StoreAction =
  | {
    type: "transition";
    action: ResearchWorkspaceAction;
    catalog?: ResearchWorkspaceCatalog;
  }
  | { type: "reconcile"; catalog: ResearchWorkspaceCatalog }
  | { type: "dismiss_notices" }
  | { type: "reset" };

const Context = createContext<ResearchWorkspaceContextValue | null>(null);

function reducer(
  store: ResearchWorkspaceStore,
  action: StoreAction,
): ResearchWorkspaceStore {
  if (action.type === "dismiss_notices") return { ...store, notices: [] };
  if (action.type === "reset") return {
    state: DEFAULT_RESEARCH_WORKSPACE_STATE,
    notices: [],
    pendingReconciliation: false,
  };
  if (action.type === "transition") {
    if (action.catalog) {
      const result = transitionResearchWorkspace(store.state, action.action, action.catalog);
      return {
        state: result.state,
        notices: result.changes,
        pendingReconciliation: false,
      };
    }
    return {
      state: applyResearchWorkspaceAction(store.state, action.action),
      notices: [{ code: "catalog_revalidation_pending", field: "activationChannel" }],
      pendingReconciliation: true,
    };
  }
  const result = reconcileResearchWorkspace(store.state, action.catalog);
  if (!result.changes.length && !store.pendingReconciliation) return store;
  return {
    state: result.state,
    notices: result.changes,
    pendingReconciliation: false,
  };
}

export function ResearchWorkspaceProvider({ children }: { children: ReactNode }) {
  const [store, dispatch] = useReducer(reducer, undefined, () => ({
    state: readResearchWorkspaceState(DEFAULT_RESEARCH_WORKSPACE_STATE),
    notices: [],
    pendingReconciliation: false,
  }));
  useEffect(() => {
    storeResearchWorkspaceState(store.state);
  }, [store.state]);
  const transition = useCallback((
    action: ResearchWorkspaceAction,
    catalog?: ResearchWorkspaceCatalog,
  ) => dispatch({ type: "transition", action, catalog }), []);
  const reconcile = useCallback(
    (catalog: ResearchWorkspaceCatalog) => dispatch({ type: "reconcile", catalog }),
    [],
  );
  const dismissNotices = useCallback(() => dispatch({ type: "dismiss_notices" }), []);
  const reset = useCallback(() => dispatch({ type: "reset" }), []);
  const value = useMemo<ResearchWorkspaceContextValue>(() => ({
    state: store.state,
    notices: store.notices,
    pendingReconciliation: store.pendingReconciliation,
    transition,
    reconcile,
    dismissNotices,
    reset,
  }), [dismissNotices, reconcile, reset, store, transition]);
  return <Context.Provider value={value}>{children}</Context.Provider>;
}

export function useResearchWorkspace(): ResearchWorkspaceContextValue {
  const value = useContext(Context);
  if (!value) throw new Error("useResearchWorkspace requires ResearchWorkspaceProvider");
  return value;
}

export type { ResearchWorkspaceState, ScheduleKey } from "./workspaceState";
export { assetTypeFromInstrumentFamilies } from "./workspaceState";
