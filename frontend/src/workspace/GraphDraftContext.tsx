import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, type ReactNode, useContext, useMemo, useState } from "react";

import {
  api,
  ApiClientError,
  type GraphChangePreviewResponse,
  type GraphDraftCompileResponse,
  type GraphDraftSnapshotResponse,
  type GraphWorkspacePreviewResponse,
} from "../api/client";

const STORAGE_KEY = "style-rotation-v022-graph-draft";
const QUERY_KEY = ["v022-graph-draft", "browser_default_v1"] as const;

export type GraphDerivedView = Omit<GraphWorkspacePreviewResponse, "context" | "quality">;
type StageNo = 0 | 1 | 2 | 3;

interface StoredIdentity {
  graphDraftId?: string;
  createIdempotencyKey: string;
}

interface GraphDraftContextValue {
  snapshot: GraphDraftSnapshotResponse | undefined;
  derived: GraphDerivedView | undefined;
  pendingImpact: GraphChangePreviewResponse | null;
  lastCompile: GraphDraftCompileResponse | null;
  loading: boolean;
  busy: boolean;
  error: string | null;
  toggleFeature: (featureKey: string, stageNo: StageNo, selected: boolean) => Promise<void>;
  toggleAggregation: (familyKey: string, selected: boolean) => Promise<void>;
  setFrequency: (frequency: "weekly" | "monthly") => Promise<void>;
  loadRepresentative: () => Promise<void>;
  cloneRevision: () => Promise<void>;
  previewCatalogRebase: () => Promise<void>;
  confirmImpact: () => Promise<void>;
  cancelImpact: () => void;
  compile: () => Promise<void>;
  reload: () => Promise<void>;
}

const Context = createContext<GraphDraftContextValue | null>(null);

export function GraphDraftProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pendingImpact, setPendingImpact] = useState<GraphChangePreviewResponse | null>(null);
  const [lastCompile, setLastCompile] = useState<GraphDraftCompileResponse | null>(null);
  const query = useQuery({
    queryKey: QUERY_KEY,
    queryFn: restoreOrCreate,
    retry: false,
  });

  const current = () => queryClient.getQueryData<GraphDraftSnapshotResponse>(QUERY_KEY);
  const storeSnapshot = (snapshot: GraphDraftSnapshotResponse) => {
    queryClient.setQueryData(QUERY_KEY, snapshot);
  };
  const reloadAfterConflict = async () => {
    await queryClient.invalidateQueries({ queryKey: QUERY_KEY });
    await queryClient.refetchQueries({ queryKey: QUERY_KEY });
  };
  const applyDirect = async (
    snapshot: GraphDraftSnapshotResponse,
    eventType: string,
    event: Record<string, unknown>,
  ) => {
    try {
      const next = await api.applyGraphDraftEvent(snapshot.graph_draft_id, {
        expectedRevision: snapshot.revision,
        eventType,
        event,
      });
      storeSnapshot(next);
      return next;
    } catch (caught) {
      if (caught instanceof ApiClientError && caught.code === "draft_revision_conflict") {
        await reloadAfterConflict();
      }
      throw caught;
    }
  };
  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  };

  const value = useMemo<GraphDraftContextValue>(() => ({
    snapshot: query.data,
    derived: query.data?.derived_view as GraphDerivedView | undefined,
    pendingImpact,
    lastCompile,
    loading: query.isLoading,
    busy,
    error: error ?? (query.error instanceof Error ? query.error.message : null),
    toggleFeature: (featureKey, stageNo, selected) => run(async () => {
      const snapshot = current();
      if (!snapshot) return;
      try {
        await applyDirect(
          snapshot,
          selected ? "deselect_feature_occurrence" : "select_feature_occurrence",
          { feature_key: featureKey, stage_no: stageNo },
        );
      } catch (caught) {
        if (
          caught instanceof ApiClientError
          && caught.code === "cascade_confirmation_required"
        ) {
          const impact = await api.previewGraphDraftChange(snapshot.graph_draft_id, {
            expectedRevision: snapshot.revision,
            featureKey,
            stageNo,
          });
          setPendingImpact(impact);
          return;
        }
        throw caught;
      }
    }),
    toggleAggregation: (familyKey, selected) => run(async () => {
      const snapshot = current();
      if (!snapshot) return;
      await applyDirect(
        snapshot,
        selected ? "deselect_aggregation_family" : "select_aggregation_family",
        { family_key: familyKey },
      );
    }),
    setFrequency: (frequency) => run(async () => {
      const snapshot = current();
      if (!snapshot || snapshot.intent.frequency === frequency) return;
      await applyDirect(snapshot, "set_frequency", { frequency });
    }),
    loadRepresentative: () => run(async () => {
      let snapshot = current();
      if (!snapshot) return;
      const representative = [
        "return_continuation__w120",
        "price_cross_above_ma__s1_l200",
        "low_illiquidity_quality__w20",
      ];
      for (const featureKey of representative) {
        const explicit = snapshot.intent.explicit_features as Array<{
          feature_key: string;
          stage_no: number;
        }>;
        if (!explicit.some((item) => item.feature_key === featureKey && item.stage_no === 3)) {
          snapshot = await applyDirect(snapshot, "select_feature_occurrence", {
            feature_key: featureKey,
            stage_no: 3,
          });
        }
      }
    }),
    cloneRevision: () => run(async () => {
      const snapshot = current();
      if (!snapshot) return;
      const clone = await api.cloneGraphDraftRevision(snapshot.graph_draft_id, {
        sourceRevision: snapshot.revision,
        draftKey: `browser_clone_${crypto.randomUUID()}`,
        name: `${snapshot.name} / revision ${snapshot.revision} clone`,
      });
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify({
        graphDraftId: clone.graph_draft_id,
        createIdempotencyKey: crypto.randomUUID(),
      }));
      storeSnapshot(clone);
      setPendingImpact(null);
      setLastCompile(null);
    }),
    previewCatalogRebase: () => run(async () => {
      const snapshot = current();
      if (!snapshot) return;
      setPendingImpact(await api.previewGraphCatalogRebase(
        snapshot.graph_draft_id,
        snapshot.revision,
      ));
    }),
    confirmImpact: () => run(async () => {
      const snapshot = current();
      if (!snapshot || !pendingImpact) return;
      const next = await api.confirmGraphDraftChange(
        snapshot.graph_draft_id,
        pendingImpact.impact_token,
        pendingImpact.base_revision,
      );
      storeSnapshot(next);
      setPendingImpact(null);
    }),
    cancelImpact: () => setPendingImpact(null),
    compile: () => run(async () => {
      const snapshot = current();
      if (!snapshot) return;
      setLastCompile(await api.compileGraphDraft(snapshot.graph_draft_id, snapshot.revision));
    }),
    reload: () => run(reloadAfterConflict),
  // Functions intentionally close over the current query-cache helpers.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }), [query.data, query.error, query.isLoading, pendingImpact, lastCompile, busy, error]);

  return <Context.Provider value={value}>{children}</Context.Provider>;
}

export function useGraphDraft() {
  const value = useContext(Context);
  if (!value) throw new Error("useGraphDraft requires GraphDraftProvider");
  return value;
}

async function restoreOrCreate(): Promise<GraphDraftSnapshotResponse> {
  const stored = readIdentity();
  if (stored.graphDraftId) {
    try {
      return await api.graphDraft(stored.graphDraftId);
    } catch (caught) {
      if (!(caught instanceof ApiClientError) || caught.status !== 404) throw caught;
    }
  }
  const identity = {
    createIdempotencyKey: stored.createIdempotencyKey || crypto.randomUUID(),
  };
  window.localStorage.setItem(STORAGE_KEY, JSON.stringify(identity));
  const snapshot = await api.createGraphDraft({
    idempotencyKey: identity.createIdempotencyKey,
  });
  window.localStorage.setItem(STORAGE_KEY, JSON.stringify({
    ...identity,
    graphDraftId: snapshot.graph_draft_id,
  }));
  return snapshot;
}

function readIdentity(): StoredIdentity {
  try {
    const parsed = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? "{}") as Partial<StoredIdentity>;
    return {
      graphDraftId: typeof parsed.graphDraftId === "string" ? parsed.graphDraftId : undefined,
      createIdempotencyKey: typeof parsed.createIdempotencyKey === "string"
        ? parsed.createIdempotencyKey
        : crypto.randomUUID(),
    };
  } catch {
    return { createIdempotencyKey: crypto.randomUUID() };
  }
}
