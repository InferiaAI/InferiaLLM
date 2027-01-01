import { computeApi, toWsUrl } from "@/lib/api";

export interface NodeView {
  id: string;
  pool_id: string | null;
  node_name: string | null;
  agent_kind: string | null;
  provider: string | null;
  state: string;
  // True while an async EC2 destroy is in flight. The backend also reports
  // state="terminating" in this window (the SQL enum has no such member).
  terminating?: boolean;
  labels: Record<string, string>;
  advertise_url: string | null;
  expose_url: string | null;
  gpu_total: number | null;
  gpu_allocated: number | null;
  vcpu_total: number | null;
  vcpu_allocated: number | null;
  ram_gb_total: number | null;
  ram_gb_allocated: number | null;
  last_heartbeat: string | null;
  provider_instance_id: string | null;
}

export async function listNodes(poolId: string, signal: AbortSignal): Promise<NodeView[]> {
  const { data } = await computeApi.get<{ nodes: NodeView[] }>("/nodes/", {
    params: { pool_id: poolId },
    signal,
  });
  if (!Array.isArray(data?.nodes)) throw new Error("Invalid node inventory");
  // Older controllers may ignore pool_id during a rolling upgrade.
  return data.nodes.filter(node => node.pool_id === poolId);
}

export async function getNode(nodeId: string): Promise<NodeView> {
  const res = await computeApi.get<NodeView>(`/nodes/${nodeId}`);
  return res.data;
}

export interface DeleteNodeResult {
  /** True when the backend kicked off an asynchronous EC2 destroy (202). */
  terminating: boolean;
  /** New row state when terminating=true. Always "terminating" today. */
  state?: string;
  /** node_id echoed by the backend on 202. */
  nodeId?: string;
}

export async function deleteNode(nodeId: string): Promise<DeleteNodeResult> {
  // The orchestration service returns 202 with a JSON body for AWS nodes
  // (background EC2 destroy is in flight) and 204 No Content for every
  // other provider. Both are success; we discriminate on the status to
  // tell the UI whether to start polling for terminal state.
  const res = await computeApi.delete(`/nodes/${nodeId}`);
  if (res.status === 202 && res.data) {
    return {
      terminating: true,
      state: res.data.state,
      nodeId: res.data.node_id,
    };
  }
  return { terminating: false };
}

/** Stream descriptor supplied by a provider through the gateway. */
export interface NodeLogStream {
  ws_url?: string;
  provider?: string;
  subscription?: Record<string, unknown>;
  error?: string;
  message?: string;
  supported?: boolean;
  streaming_supported?: boolean;
}

export function logStreamUrl(stream: NodeLogStream): string {
  if (stream.supported === false || stream.streaming_supported === false) {
    throw new Error(stream.message || "This provider does not support live logs.");
  }
  if (stream.error) throw new Error(stream.error);
  const path = stream.ws_url;
  if (!path) throw new Error("No live log stream is available.");
  if (/^(?:http|ws)s?:\/\//.test(path)) return path.replace(/^http/, "ws");

  // A path can already contain the gateway mount. Resolve it against the
  // configured gateway host, including for a split dashboard and API.
  const gateway = new URL(toWsUrl("/"));
  if (path.startsWith(gateway.pathname)) return gateway.origin + path;
  return toWsUrl(path.startsWith("/") ? path : "/" + path);
}

export async function getNodeLogStream(nodeId: string): Promise<NodeLogStream> {
  const res = await computeApi.get<NodeLogStream>(`/nodes/${nodeId}/log-stream`);
  return res.data;
}
