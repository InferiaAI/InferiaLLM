import { queryOptions } from "@tanstack/react-query";
import { insightsService, type InsightsQueryParams } from "@/services/insightsService";

// Revalidate the privacy setting before refetching any client-specific data.
export const reportOptions = {
  staleTime: 30_000,
  gcTime: 0,
  refetchOnWindowFocus: false,
  refetchOnReconnect: false,
  retry: false,
};

export function summaryOptions(scope: string, params: InsightsQueryParams, policyVersion: number | null) {
  return queryOptions({
    ...reportOptions,
    queryKey: ["insights", "summary", scope, params, policyVersion],
    queryFn: ({ signal }) => insightsService.getSummary(params, signal),
  });
}
