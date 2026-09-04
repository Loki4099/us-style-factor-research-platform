import { Outlet } from "react-router-dom";

import { ResearchWorkspaceProvider } from "./ResearchWorkspaceContext";

export default function ResearchWorkspaceRoute() {
  return <ResearchWorkspaceProvider><Outlet /></ResearchWorkspaceProvider>;
}
