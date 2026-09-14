export type ResearchWorkspaceView = "context" | "sources" | "factors" | "model" | "strategy" | "launch";

export const RESEARCH_WORKSPACE_ROUTES: ReadonlyArray<{
  path: string;
  view: ResearchWorkspaceView;
  label: string;
}> = [
  { path: "/research-context", view: "context", label: "1 · 投资资产 / Investments" },
  { path: "/strategy-configuration", view: "strategy", label: "2 · 策略框架 / Frameworks" },
  { path: "/signal-sources", view: "sources", label: "3 · 信号来源 / Sources" },
  { path: "/factors", view: "factors", label: "4 · 因子 / Factors" },
  { path: "/aggregation", view: "model", label: "5 · 聚合模型 / Model" },
  { path: "/experiment-launch", view: "launch", label: "6 · 实验 / Launch" },
];
