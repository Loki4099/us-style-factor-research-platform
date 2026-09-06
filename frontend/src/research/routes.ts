export type ResearchWorkspaceView = "context" | "factors" | "model" | "strategy" | "launch";

export const RESEARCH_WORKSPACE_ROUTES: ReadonlyArray<{
  path: string;
  view: ResearchWorkspaceView;
  label: string;
}> = [
  { path: "/research-context", view: "context", label: "1 · Asset Pool" },
  { path: "/factors", view: "factors", label: "2 · Factors" },
  { path: "/aggregation", view: "model", label: "3 · Model" },
  { path: "/strategy-configuration", view: "strategy", label: "4 · Strategy" },
  { path: "/experiment-launch", view: "launch", label: "5 · Launch" },
];
