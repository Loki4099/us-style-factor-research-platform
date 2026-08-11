import { GraphWorkspacePage } from "../pages/GraphWorkspacePage";
import { GraphDraftProvider } from "./GraphDraftContext";

export default function GraphWorkspaceRoute() {
  return <GraphDraftProvider><GraphWorkspacePage /></GraphDraftProvider>;
}
