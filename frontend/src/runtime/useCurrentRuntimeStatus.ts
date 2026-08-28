import { useQuery } from "@tanstack/react-query";

import { api } from "../api/client";

export const CURRENT_RUNTIME_STATUS_QUERY_KEY = ["current-runtime-status"] as const;

export function useCurrentRuntimeStatus() {
  return useQuery({
    queryKey: CURRENT_RUNTIME_STATUS_QUERY_KEY,
    queryFn: api.runtimeStatus,
    retry: false,
    staleTime: 0,
    refetchInterval: 5_000,
    refetchOnWindowFocus: true,
  });
}

