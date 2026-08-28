import { useTranslation } from "react-i18next";
import { Outlet } from "react-router-dom";

import { GraphWorkspacePage } from "../pages/GraphWorkspacePage";
import { useCurrentRuntimeStatus } from "../runtime/useCurrentRuntimeStatus";
import { DEFAULT_WORKSPACE_EPOCH, GraphDraftProvider } from "./GraphDraftContext";

export type GraphWorkspaceRouteView = "context" | 1 | 2 | 3 | "aggregation" | "strategy" | "launch";

export default function GraphWorkspaceRoute() {
  const { i18n } = useTranslation();
  const chinese = (i18n.resolvedLanguage ?? "zh-CN") === "zh-CN";
  const runtime = useCurrentRuntimeStatus();
  if (runtime.isLoading) return <p role="status">{chinese ? "正在检查当前系统状态…" : "Checking current system status…"}</p>;
  if (runtime.error || runtime.data?.research_editing_allowed !== true) {
    const explanation = runtime.error
      ? (chinese ? "无法验证当前系统状态，因此研究编辑按失败关闭处理。" : "The current runtime status could not be verified, so research editing is fail-closed.")
      : (chinese ? "系统处于维护只读状态；历史读取保留，但所有新研究写入均被禁止。" : "The system is in maintenance read-only mode. Historical reads remain available, but all new research mutations are blocked.");
    return <div className="page graph-workspace-page">
      <header className="page-heading"><div>
        <p className="eyebrow">CURRENT RUNTIME / v0.23</p>
        <h1>{runtime.error
          ? (chinese ? "无法验证当前系统状态" : "Current system status unavailable")
          : (chinese ? "系统处于维护只读状态" : "System is in maintenance read-only mode")}</h1>
        <p>{explanation}</p>
      </div></header>
      <section className="workspace-release-gate">
        <strong>{runtime.data?.mode ?? "unavailable"}</strong>
        <span>{chinese ? "未创建 Graph Draft。" : "No Graph Draft was created."}</span>
      </section>
    </div>;
  }
  return <GraphDraftProvider
    workspaceEpoch={runtime.data.workspace_compatibility_epoch ?? DEFAULT_WORKSPACE_EPOCH}
  ><Outlet /></GraphDraftProvider>;
}

export function GraphWorkspaceViewRoute({ view }: { view: GraphWorkspaceRouteView }) {
  return <GraphWorkspacePage view={view} />;
}
