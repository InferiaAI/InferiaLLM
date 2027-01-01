import { useEffect, useRef, useState } from "react";
import { SandboxError, sandboxPost } from "@/lib/sandboxGateway";
import { getToken } from "@/lib/tokenStore";

type Session = { post: ReturnType<typeof sandboxPost>; token: string; signal: AbortSignal };

// A response belongs to the deployment and tool that started it. Switching
// either unmounts that tool, including any pending file read or video poll.
export function useSandboxTask<T>() {
  const current = useRef<AbortController | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<T>();

  function abort() {
    current.current?.abort();
    current.current = null;
  }
  useEffect(() => abort, []);

  function cancel() {
    abort();
    setPending(false);
  }

  function reset() {
    cancel();
    setError("");
    setResult(undefined);
  }

  async function run(task: (session: Session) => Promise<T>) {
    if (current.current) return;
    const controller = new AbortController();
    current.current = controller;
    const { signal } = controller;
    const timeout = setTimeout(() => {
      cancel();
      setError("The request timed out. Check the deployment before retrying.");
    }, 180_000);
    signal.addEventListener("abort", () => clearTimeout(timeout), { once: true });
    setPending(true);
    setResult(undefined);
    setError("");
    try {
      const token = getToken();
      if (!token) throw new SandboxError("Sign in again to test this deployment.");
      const data = await task({ post: sandboxPost(token, signal), token, signal });
      if (!signal.aborted) setResult(data);
    } catch (cause) {
      if (!signal.aborted) setError(cause instanceof SandboxError ? cause.message : "Could not read a valid response from the gateway.");
    } finally {
      if (current.current === controller) cancel();
    }
  }

  return { pending, error, result, run, cancel, reset };
}
