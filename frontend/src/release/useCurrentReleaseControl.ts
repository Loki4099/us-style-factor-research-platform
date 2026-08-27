import { useQuery } from "@tanstack/react-query";

import { api } from "../api/client";

export const Current_RELEASE_CONTROL_QUERY_KEY = ["current-release-control"] as const;

export function useCurrentReleaseControl() {
  return useQuery({
    queryKey: Current_RELEASE_CONTROL_QUERY_KEY,
    queryFn: api.releaseControl,
    retry: false,
    staleTime: 0,
    refetchInterval: 5_000,
    refetchOnWindowFocus: true,
  });
}
