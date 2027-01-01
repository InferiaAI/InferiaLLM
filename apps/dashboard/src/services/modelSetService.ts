import { useQuery } from "@tanstack/react-query";
import { managementApi } from "@/lib/api";
import type { Config } from "@/lib/modelSets";
import type { Deployment } from "@/hooks/useReadyDeployments";

export type SavedSet = Config & { id: string; version: number };
type Kind = "inference" | "audio_generation";
type Option = Pick<Deployment, "id" | "name" | "model_type" | "status" | "engine">;
const path = "/model-sets";
export const pageSize = 25;

export async function listSets(offset: number, signal: AbortSignal) {
  const { data } = await managementApi.get<{items: SavedSet[]; total: number}>(path, {
    params: { limit: pageSize, offset }, signal,
  });
  return data;
}

export async function saveSet(config: Config, saved?: SavedSet) {
  const response = saved
    ? await managementApi.put<SavedSet>(path + "/" + saved.id, config, { params: { version: saved.version } })
    : await managementApi.post<SavedSet>(path, config);
  return response.data;
}

export async function removeSet(saved: SavedSet) {
  await managementApi.delete(path + "/" + saved.id, { params: { version: saved.version } });
}

export function useOptions(org: string, kind: Kind, selectedIds: (string | null)[], q: string, enabled = true) {
  const selected = [...new Set(selectedIds.filter((id): id is string => Boolean(id)))];
  return useQuery<{ items: Deployment[]; more: boolean }>({
    queryKey: ["model-options", org, kind, selected, q],
    enabled: enabled && !!org,
    // Picking one stage refreshes its selected IDs. Keep the other stage usable.
    placeholderData: (data, previous) => {
      const key = previous?.queryKey;
      return key && key[1] === org && key[2] === kind && key[4] === q ? data : undefined;
    },
    retry: false,
    queryFn: async ({ signal }) => {
      const params = new URLSearchParams({ kind, q });
      selected.forEach(id => params.append("selected", id));
      const { data } = await managementApi.get<{ items: Option[]; more: boolean }>("/deployment-options", {
        params, signal,
      });
      const items: Deployment[] = data.items.map(d => ({ ...d, modelName: d.name, endpointUrl: "" }));
      return { items, more: data.more };
    },
  });
}
