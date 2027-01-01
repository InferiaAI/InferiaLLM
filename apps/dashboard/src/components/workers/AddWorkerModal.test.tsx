import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import AddWorkerModal from "./AddWorkerModal";
import { mintBootstrapToken } from "@/services/workerService";

vi.mock("@/services/workerService", () => ({ mintBootstrapToken: vi.fn() }));

const issued = {
  bootstrap_token: "single-use",
  expires_at: 1893456000,
  pool_id: "pool-1",
  control_plane_url: "https://control.example/api",
  inference_token: "secret",
  env_snippet: "INFERIA_WORKER_IMAGE=mirror.local/worker:stable\nBOOTSTRAP_TOKEN=single-use",
  compose_snippet: "services:\n  worker:\n    image: ${INFERIA_WORKER_IMAGE}",
  worker_image: "mirror.local/worker:stable",
};

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("worker setup", () => {
  it("only offers private network setup when the controller confirms same-host mode", async () => {
    vi.mocked(mintBootstrapToken)
      .mockResolvedValueOnce(issued)
      .mockResolvedValueOnce({ ...issued, same_host: true });
    render(<AddWorkerModal poolId="pool-1" onClose={vi.fn()} />);
    fireEvent.click(screen.getByLabelText(/also runs InferiaLLM/));
    fireEvent.click(screen.getByText("Generate token"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Incomplete setup files");
    expect(screen.queryByLabelText("Download .env")).toBeNull();
    fireEvent.click(screen.getByText("Generate token"));
    expect(await screen.findByText("WORKER_NETWORK")).toBeInTheDocument();
    expect(screen.queryByText("INFERENCE_PORT")).toBeNull();
    expect(mintBootstrapToken).toHaveBeenCalledWith({ pool_id: "pool-1", ttl_hours: 1, same_host: true });
  });

  it("explains the local worker build, host addresses, validation and connection check", async () => {
    vi.mocked(mintBootstrapToken).mockResolvedValueOnce({ ...issued, worker_image: "inferia-worker:local" });
    const close = vi.fn();
    render(<AddWorkerModal poolId="pool-1" onClose={close} />);
    expect(screen.getByText("nvidia-smi -L")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Generate token"));
    expect(await screen.findByText("docker build -t inferia-worker:local apps/worker")).toBeInTheDocument();
    expect(screen.getByText("docker run --rm --network none --gpus all inferia-worker:local check-gpu")).toBeInTheDocument();
    expect(screen.getByText("WORKER_ADVERTISE_URL")).toBeInTheDocument();
    expect(screen.getByText("CONTROL_PLANE_URL")).toBeInTheDocument();
    expect(screen.getByText(/docker compose config --quiet/)).toBeInTheDocument();
    expect(screen.queryByText(/BOOTSTRAP_TOKEN=single-use/)).toBeNull();
    fireEvent.click(screen.getByText("Check workers"));
    expect(close).toHaveBeenCalled();
  });

  it("never directs the operator to pull a custom local image", async () => {
    const image = "worker:local-build";
    vi.mocked(mintBootstrapToken).mockResolvedValueOnce({
      ...issued, worker_image: image, env_snippet: issued.env_snippet.replace(issued.worker_image, image),
    });
    render(<AddWorkerModal poolId="pool-1" onClose={vi.fn()} />);
    fireEvent.click(screen.getByText("Generate token"));
    expect(await screen.findByText(image)).toBeInTheDocument();
    expect(screen.getByText(/available locally/)).toBeInTheDocument();
    expect(screen.queryByText(/docker compose pull/)).toBeNull();
  });

  it("provides actionable errors and never displays partial or mismatched files", async () => {
    vi.mocked(mintBootstrapToken)
      .mockRejectedValueOnce({ response: { status: 403, data: { detail: "sensitive content" } } })
      .mockResolvedValueOnce({ ...issued, pool_id: "other" });
    render(<AddWorkerModal poolId="pool-1" onClose={vi.fn()} />);
    fireEvent.click(screen.getByText("Generate token"));
    expect(await screen.findByRole("alert")).toHaveTextContent(/permission/);
    expect(screen.queryByText(/sensitive content/)).toBeNull();
    fireEvent.click(screen.getByText("Generate token"));
    await screen.findByText(/Incomplete setup files/);
    expect(screen.queryByLabelText("Download .env")).toBeNull();
  });

  it("uses the operator's worker image and Compose files for a single host", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    vi.mocked(mintBootstrapToken).mockResolvedValueOnce(issued);
    render(<AddWorkerModal poolId="pool-1" onClose={vi.fn()} />);
    const ttl = screen.getByLabelText("Token lifetime (hours)");
    const submit = screen.getByRole("button", { name: "Generate token" });
    fireEvent.change(ttl, { target: { value: "1.5" } });
    expect(submit).toBeDisabled();
    fireEvent.change(ttl, { target: { value: "2" } });
    fireEvent.click(submit);
    expect(await screen.findByText(issued.worker_image)).toBeInTheDocument();
    expect(mintBootstrapToken).toHaveBeenCalledWith({ pool_id: "pool-1", ttl_hours: 2 });
    expect(screen.getByText(/dedicated, trusted host/)).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Copy .env"));
    fireEvent.click(screen.getByLabelText("Copy compose.yaml"));
    expect(writeText.mock.calls).toEqual([[issued.env_snippet], [issued.compose_snippet]]);
    const downloads: string[] = [];
    const createObjectURL = vi.fn().mockReturnValue("blob:test");
    vi.stubGlobal("URL", { createObjectURL, revokeObjectURL: vi.fn() });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      downloads.push(this.download);
    });
    fireEvent.click(screen.getByLabelText("Download .env"));
    fireEvent.click(screen.getByLabelText("Download compose.yaml"));
    expect(downloads).toEqual([".env", "compose.yaml"]);
    expect(createObjectURL.mock.calls.map(([blob]) => blob.size)).toEqual([
      issued.env_snippet.length, issued.compose_snippet.length,
    ]);
    fireEvent.click(screen.getByText("Generate another"));
    expect(screen.queryByText(/single-use$/)).not.toBeInTheDocument();
  });
});
