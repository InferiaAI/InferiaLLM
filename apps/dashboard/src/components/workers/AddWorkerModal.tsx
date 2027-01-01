import { useState } from "react";
import { Copy, Download, X } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  mintBootstrapToken,
  type MintBootstrapTokenResponse,
} from "@/services/workerService";

interface Props {
  poolId: string;
  poolName?: string;
  onClose: () => void;
}

function SetupFile({ name, contents }: { name: string; contents: string }) {
  const [visible, setVisible] = useState(false);
  const download = () => {
    const link = document.createElement("a");
    const url = URL.createObjectURL(new Blob([contents], { type: "text/plain" }));
    link.href = url;
    link.download = name;
    link.click();
    setTimeout(URL.revokeObjectURL.bind(URL, url), 1000);
  };
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(contents);
      toast.success(`${name} copied to clipboard`);
    } catch {
      setVisible(true);
      toast.error("Clipboard unavailable. Select and copy the file contents manually.");
    }
  };
  return (
    <div className="border-b py-3">
      <div className="flex flex-wrap items-center gap-4">
        <button type="button" aria-expanded={visible} className="mr-auto text-left font-mono"
          onClick={() => setVisible(!visible)}>{name} <span className="text-xs text-muted-foreground">{visible ? "Hide" : "Show"}</span></button>
        <button type="button" onClick={copy} aria-label={`Copy ${name}`}
          className="inline-flex items-center gap-1.5 hover:underline">
          <Copy size={14} /> Copy
        </button>
        <button type="button" onClick={download} aria-label={`Download ${name}`}
          className="inline-flex items-center gap-1.5 hover:underline">
          <Download size={14} /> Download
        </button>
      </div>
      {visible && <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-all border p-3 text-xs">{contents}</pre>}
    </div>
  );
}

function issueError(status?: number) {
  switch (status) {
    case 401: return "Sign in again, then generate a new token.";
    case 403: return "Ask an administrator for permission to create deployments.";
    case 404: return "Pool not found. Return to Compute pools and check your organization.";
    case 409: return "This pool cannot accept workers. Check that the pool is running and supports registration.";
    case 422: return "Enter a whole number of hours from 1 to 24.";
    case 429: return "Too many requests. Wait a minute before trying again.";
    default: return "Could not generate the setup files. Check the control plane connection and try again.";
  }
}

type Setup = MintBootstrapTokenResponse & { compose_snippet: string; worker_image: string };

export default function AddWorkerModal({ poolId, poolName, onClose }: Props) {
  const [hours, setHours] = useState("1");
  const [sameHost, setSameHost] = useState(false);
  const [result, setResult] = useState<Setup>();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const valid = /^([1-9]|1[0-9]|2[0-4])$/.test(hours);

  async function generate() {
    if (!valid || loading) return;
    setLoading(true);
    setError("");
    try {
      const data = await mintBootstrapToken({
        pool_id: poolId, ttl_hours: Number(hours), ...(sameHost && { same_host: true }),
      });
      const { compose_snippet, worker_image } = data;
      if (Boolean(data.same_host) !== sameHost || data.pool_id !== poolId || !compose_snippet?.trim() || !worker_image?.trim() ||
          !data.env_snippet?.trim() || !Number.isFinite(data.expires_at)) {
        setError("Incomplete setup files. Check the gateway and controller versions, then try again.");
        return;
      }
      setResult({ ...data, compose_snippet, worker_image });
    } catch (e) {
      setError(issueError((e as { response?: { status?: number } })?.response?.status));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4" onKeyDown={e => {
      if (e.key === "Escape") onClose();
    }}>
      <div role="dialog" aria-modal="true" aria-labelledby="add-worker-title"
        className="max-h-[90dvh] w-full max-w-xl space-y-5 overflow-y-auto break-words border bg-background p-5 text-sm sm:p-6">
        <header className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <h2 id="add-worker-title" className="text-lg font-semibold">Add worker</h2>
            {poolName && <p className="break-all text-muted-foreground">{poolName}</p>}
          </div>
          <button type="button" aria-label="Close" className="p-1" onClick={onClose}><X size={18} /></button>
        </header>
        <p>Use a dedicated, trusted host running Linux and Docker Compose. The worker controls Docker through its socket.</p>
        {!result ? (
          <form className="space-y-5" onSubmit={event => { event.preventDefault(); void generate(); }}>
            <p>The template reserves all NVIDIA GPUs. Install the driver and NVIDIA Container Toolkit. Verify the devices with <code>nvidia-smi -L</code> and check <code>docker compose version</code>.</p>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={sameHost} disabled={loading} onChange={event => setSameHost(event.target.checked)} />
              This GPU host also runs InferiaLLM with Docker Compose
            </label>
            <div>
              <label htmlFor="worker-token-ttl" className="font-medium">Token lifetime (hours)</label>
              <input id="worker-token-ttl" type="number" min={1} max={24} step={1} required autoFocus
                aria-invalid={!valid} aria-describedby="worker-hours" value={hours} disabled={loading}
                onChange={event => { setHours(event.target.value); setError(""); }}
                className="my-2 block h-10 w-24 border bg-background px-3" />
              <p id="worker-hours" className="text-muted-foreground">
                {valid ? "One token registers one host. You’ll receive .env and compose.yaml." : issueError(422)}
              </p>
            </div>
            {error && <p role="alert">{error}</p>}
            <div className="flex flex-wrap justify-end gap-2">
              <Button type="button" variant="outline" onClick={onClose}>Cancel</Button>
              <Button type="submit" disabled={loading || !valid}>{loading ? "Generating…" : "Generate token"}</Button>
            </div>
          </form>
        ) : (
          <>
            <p role="status">Register one host before {new Date(result.expires_at * 1000).toLocaleString()}.</p>
            <div className="border-t">
              <SetupFile name=".env" contents={result.env_snippet} />
              <SetupFile name="compose.yaml" contents={result.compose_snippet} />
            </div>
            <ol className="list-decimal space-y-3 pl-5 leading-relaxed">
              <li>Save both files together in a private directory on the host. Run <code>chmod 600 .env</code>. Keep <code>INFERENCE_TOKEN</code> private. Delete temporary copies.</li>
              <li>{result.worker_image === "inferia-worker:local"
                ? <>On that host, build from the InferiaLLM repository root with <code>docker build -t inferia-worker:local apps/worker</code>. Return to the setup directory.</>
                : <>Make sure <code className="break-all">{result.worker_image}</code> is available locally or the host can access its registry.</>}</li>
              <li>Verify each GPU name and memory size before registering.
                <pre className="mt-2 overflow-auto border p-3 text-xs">{`docker run --rm --network none --gpus all ${result.worker_image} check-gpu`}</pre>
              </li>
              <li>In <code>.env</code>, replace <code>NODE_NAME</code> with a unique host name. {result.same_host
                ? <>Keep the two internal addresses. Check <code>WORKER_NETWORK</code> against the platform network in <code>docker network ls</code>. No host port is published.</>
                : <>Set <code>CONTROL_PLANE_URL</code> to the gateway reachable from the worker, usually ending in <code>/api</code>.
                  Set <code>WORKER_ADVERTISE_URL</code> to the host address reachable from the gateway on <code>INFERENCE_PORT</code> (default 8080). Use a routable address instead of localhost. Restrict this port to trusted networks.</>}</li>
              <li>From the setup directory, verify Compose and start the worker.
                <pre className="mt-2 overflow-auto border p-3 text-xs">{`docker compose config --quiet
docker compose up -d
docker compose logs --tail=60 worker`}</pre>
              </li>
              <li>Check that the host is online and reports the expected GPUs in Workers. Keep the <code>worker-state</code> volume across restarts.</li>
            </ol>
            <details className="text-muted-foreground">
              <summary className="cursor-pointer">Registration failed?</summary>
              <p className="mt-2">Check both addresses, the pool’s node limit and the logs. If the token expired or was already used, generate another, replace <code>BOOTSTRAP_TOKEN</code> in the same file and run <code>docker compose up -d</code> again.</p>
            </details>
            <div className="flex flex-wrap justify-end gap-2">
              <Button variant="outline" onClick={() => setResult(undefined)}>Generate another</Button>
              <Button onClick={onClose}>Check workers</Button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
