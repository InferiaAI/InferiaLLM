import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import PoolDetail from "./PoolDetail";

// Stub NodeDetail so clicking into a node route renders a recognisable marker
// instead of the real NodeDetail (which would need extra service mocks).
vi.mock("./NodeDetail", () => ({
  default: () => <div data-testid="node-detail-stub">NodeDetail</div>,
}));

// ---------------------------------------------------------------------------
// Mocks — factories must not reference top-level variables (hoisting)
// ---------------------------------------------------------------------------

vi.mock("@/hooks/useComputeProviders", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/hooks/useComputeProviders")>(),
  useComputeProviders: () => ({
    data: [
      { id: "worker", pool_mode: "worker" },
      { id: "azure", pool_mode: "cluster" },
      { id: "aws", pool_mode: "aws" },
      { id: "private-api", pool_mode: "direct", capabilities: { features: { existing_endpoint: true } } },
    ],
  }),
}));

vi.mock("@/services/poolService", () => ({
  getPool: vi.fn(),
  deletePool: vi.fn(),
}));

vi.mock("@/services/nodeService", () => ({
  listNodes: vi.fn(),
  deleteNode: vi.fn(),
}));

vi.mock("@/services/workerService", () => ({
  listWorkers: vi.fn(),
  revokeWorker: vi.fn(),
}));

vi.mock("@/components/workers/AddWorkerModal", () => ({
  default: ({ poolId }: { poolId: string }) => (
    <div data-testid="add-worker-modal">{poolId}</div>
  ),
}));

vi.mock("@/lib/api", () => ({
  computeApi: {
    get: vi.fn(),
    delete: vi.fn(),
  },
}));

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock("@/context/AuthContext", () => ({
  useAuth: vi.fn(() => ({
    hasPermission: () => true,
    user: { org_id: "org-1", user_id: "u1", username: "test", permissions: [] },
    organizations: [],
  })),
}));

vi.mock("@/components/nodes/NodeLogs", () => ({
  default: () => <div>NodeLogs</div>,
}));
vi.mock("@/components/nodes/NodeShell", () => ({
  default: () => <div>NodeShell</div>,
}));
vi.mock("@/components/nodes/ProvisioningStatus", () => ({
  default: () => <div>ProvisioningStatus</div>,
}));

// ---------------------------------------------------------------------------
// Fixtures (declared after mocks)
// ---------------------------------------------------------------------------

const MOCK_NODE: import("@/services/nodeService").NodeView = {
  id: "node-abc",
  pool_id: "pool-123",
  node_name: "worker-1",
  agent_kind: "aws",
  provider: "aws",
  state: "provisioning",
  labels: {},
  advertise_url: null,
  expose_url: null,
  gpu_total: 1,
  gpu_allocated: 0,
  vcpu_total: 4,
  vcpu_allocated: 0,
  ram_gb_total: 16,
  ram_gb_allocated: 0,
  last_heartbeat: null,
  provider_instance_id: "i-abc123",
};

const MOCK_POOL = {
  pool_id: "pool-123",
  pool_name: "test-pool",
  provider: "aws",
  pool_type: "gpu",
  gpu_count: 1,
  allowed_gpu_types: ["A10G"],
  lifecycle_state: "running",
  is_active: true,
  owner_type: "user",
  owner_id: "org-1",
  max_cost_per_hour: 2.0,
  max_nodes: 17,
  region_constraint: ["west-a", "west-b"],
  is_dedicated: false,
  scheduling_policy_json: "{}",
  provider_pool_id: "aws/g5.xlarge",
  provider_credential_name: "default",
  cluster_id: "",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

const firstPage = {
  total: 26,
  deployments: Array.from({ length: 25 }, (_, index) => ({
    deployment_id: "id-" + index,
    model_name: "assistant-" + index,
    state: "RUNNING",
  })),
};

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function renderPoolDetail() {
  return renderAt("/dashboard/compute/pools/pool-123");
}

async function waitForPoolLoad() {
  // Pool name appears in both breadcrumb and h1, so use getAllByText
  await waitFor(() => {
    expect(screen.getAllByText("test-pool").length).toBeGreaterThan(0);
  });
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("PoolDetail", () => {
  beforeEach(async () => {
    vi.clearAllMocks();

    // Re-establish the default permissive auth after clearAllMocks wipes it
    const authCtx = await import("@/context/AuthContext");
    (authCtx.useAuth as ReturnType<typeof vi.fn>).mockReturnValue({
      hasPermission: () => true,
      user: { org_id: "org-1", user_id: "u1", username: "test", permissions: [] },
      organizations: [],
    });

    const poolService = await import("@/services/poolService");
    (poolService.getPool as ReturnType<typeof vi.fn>).mockResolvedValue(MOCK_POOL);
    (poolService.deletePool as ReturnType<typeof vi.fn>).mockResolvedValue(undefined);

    const nodeService = await import("@/services/nodeService");
    (nodeService.listNodes as ReturnType<typeof vi.fn>).mockResolvedValue([]);
    (nodeService.deleteNode as ReturnType<typeof vi.fn>).mockResolvedValue({
      terminating: false,
    });

    const workerService = await import("@/services/workerService");
    (workerService.listWorkers as ReturnType<typeof vi.fn>).mockResolvedValue([]);
    (workerService.revokeWorker as ReturnType<typeof vi.fn>).mockResolvedValue(undefined);

    const api = await import("@/lib/api");
    (api.computeApi.get as ReturnType<typeof vi.fn>).mockResolvedValue({ data: { deployments: [], total: 0 } });
  });

  it("renders pool name on load", async () => {
    renderPoolDetail();
    await waitForPoolLoad();
    expect(screen.getAllByText("test-pool").length).toBeGreaterThan(0);
  });

  it("clicking Nodes tab shows the nodes tab content", async () => {
    const user = userEvent.setup();
    renderPoolDetail();
    await waitForPoolLoad();
    await user.click(screen.getByRole("button", { name: "Nodes" }));
    expect(screen.getByText("No nodes in this pool yet.")).toBeInTheDocument();
  });

  it("clicking Deployments tab shows the deployments table", async () => {
    const user = userEvent.setup();
    renderPoolDetail();
    await waitForPoolLoad();
    await user.click(screen.getByRole("button", { name: "Deployments" }));
    expect(
      await screen.findByText("No deployments on this pool."),
    ).toBeInTheDocument();
  });

  it("shows the pool total and moves through the server pages", async () => {
    const { computeApi } = await import("@/lib/api");
    const get = vi.mocked(computeApi.get);
    get.mockResolvedValueOnce({ data: firstPage })
      .mockResolvedValueOnce({ data: { total: 26, deployments: [
        { deployment_id: "id-25", model_name: "assistant-25", state: "RUNNING" },
      ] } })
      .mockResolvedValueOnce({ data: firstPage });
    renderPoolDetail();
    await screen.findByText("26");
    expect(screen.getByText("Configured")).toBeInTheDocument();
    expect(screen.queryByText(/^running$/i)).toBeNull();
    expect(get).toHaveBeenLastCalledWith("/deployment/deployments", expect.objectContaining({
      params: { pool_id: "pool-123", limit: 25, offset: 0 },
    }));
    await userEvent.click(screen.getByRole("button", { name: "Deployments" }));
    expect(screen.getByText("1–25 of 26")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByText("26–26 of 26");
    expect(get).toHaveBeenLastCalledWith("/deployment/deployments", expect.objectContaining({
      params: { pool_id: "pool-123", limit: 25, offset: 25 },
    }));
    expect(screen.getByText("assistant-25")).toBeInTheDocument();
    expect(screen.getByText("RUNNING")).toBeInTheDocument();
    expect(screen.getByText("Configured")).toBeInTheDocument();
    expect(screen.queryByText("assistant-0")).toBeNull();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Previous" }));
    await screen.findByText("assistant-0");
  });

  it("never reports a failed or incomplete deployment count as zero and supports retry", async () => {
    const { computeApi } = await import("@/lib/api");
    vi.mocked(computeApi.get).mockRejectedValueOnce(new Error("Unavailable"))
      .mockResolvedValueOnce({ data: { deployments: [] } })
      .mockResolvedValueOnce({ data: firstPage });
    renderPoolDetail();
    await screen.findByText("Unavailable");
    expect(screen.getByText("Deployments", { selector: "div" }).nextElementSibling).toHaveTextContent("Unavailable");
    await userEvent.click(screen.getByRole("button", { name: "Deployments" }));
    expect(screen.queryByText("No deployments on this pool.")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByText("Unavailable");
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByText("1–25 of 26");
  });

  it("aborts old pages and resets the offset when changing pools", async () => {
    const { computeApi } = await import("@/lib/api");
    const { getPool } = await import("@/services/poolService");
    vi.mocked(getPool).mockImplementation(async id => ({ ...MOCK_POOL, pool_id: id, pool_name: id + " pool" }));
    let finish!: () => void;
    const get = vi.mocked(computeApi.get);
    get.mockResolvedValueOnce({ data: firstPage }).mockImplementationOnce(() => new Promise(resolve => {
      finish = () => resolve({ data: { total: 26, deployments: [{ deployment_id: "stale", model_name: "old model" }] } });
    })).mockResolvedValueOnce({ data: {
      total: 1, deployments: [{ deployment_id: "fresh", model_name: "new model" }],
    } });
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter initialEntries={["/dashboard/compute/pools/pool-123/deployments"]}>
          <Link to="/dashboard/compute/pools/pool-456/deployments">Other pool</Link>
          <Routes><Route path="/dashboard/compute/pools/:id/*" element={<PoolDetail />} /></Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Next" }));
    await screen.findByText("Loading…");
    const signal = get.mock.calls[1][1]?.signal;
    await userEvent.click(screen.getByText("Other pool"));
    await screen.findByText("new model");
    expect(signal?.aborted).toBe(true);
    expect(get).toHaveBeenLastCalledWith("/deployment/deployments", expect.objectContaining({
      params: { pool_id: "pool-456", limit: 25, offset: 0 },
    }));
    await act(async () => { finish(); });
    expect(screen.queryByText("old model")).toBeNull();
    expect(screen.getByText("new model")).toBeInTheDocument();
  });

  it("rejects unfiltered responses from a gateway that ignores the pool ID", async () => {
    const { computeApi } = await import("@/lib/api");
    vi.mocked(computeApi.get).mockResolvedValueOnce({ data: {
      total: 1, deployments: [{ deployment_id: "other", pool_id: "pool-456", model_name: "other model" }],
    } });
    renderAt("/dashboard/compute/pools/pool-123/deployments");
    await screen.findByText("Unavailable");
    expect(screen.queryByText("other model")).toBeNull();
    expect(screen.queryByText("No deployments on this pool.")).toBeNull();
  });

  it("shows resource IDs instead of nominal hardware or prices for existing services", async () => {
    const { getPool } = await import("@/services/poolService");
    vi.mocked(getPool).mockResolvedValue({
      ...MOCK_POOL, provider: "private-api", provider_pool_id: "rack-west", allowed_gpu_types: ["nominal"],
    });
    renderPoolDetail();
    await screen.findByText("Existing service");
    expect(screen.getByText("Resource ID")).toBeInTheDocument();
    expect(screen.getByText("rack-west")).toBeInTheDocument();
    expect(screen.queryByText(/GPU|nominal|Max Cost|\$2\.00/i)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Settings" }));
    expect(screen.queryByText(/\$\/hr cap|\$2\.00/)).toBeNull();
  });

  it("retains hardware counts on providers without the optional endpoint capability", async () => {
    renderPoolDetail();
    await screen.findByText("GPU Free / Total");
    expect(screen.getByText("GPU Count")).toBeInTheDocument();
    expect(screen.getByText("A10G")).toBeInTheDocument();
    expect(screen.getByText("$2.00")).toBeInTheDocument();
  });

  it("clicking Settings tab shows settings and danger zone", async () => {
    const user = userEvent.setup();
    renderPoolDetail();
    await waitForPoolLoad();
    expect(screen.getByText("west-a, west-b")).toBeInTheDocument();
    expect(screen.getByText("17")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Settings" }));
    expect(screen.getByText("west-a, west-b")).toBeInTheDocument();
    expect(screen.getByText("17")).toBeInTheDocument();
    expect(screen.getByText("Delete Pool")).toBeInTheDocument();
  });

  it("node row links navigate to node-detail provisioning route", async () => {
    const user = userEvent.setup();
    const nodeService = await import("@/services/nodeService");
    (nodeService.listNodes as ReturnType<typeof vi.fn>).mockResolvedValue([MOCK_NODE]);

    renderPoolDetail();
    await waitForPoolLoad();

    expect(nodeService.listNodes).toHaveBeenCalledWith("pool-123", expect.any(AbortSignal));
    await user.click(screen.getByRole("button", { name: "Nodes" }));

    // Node name link should be present
    await waitFor(() => {
      expect(screen.getByText("worker-1")).toBeInTheDocument();
    });

    // The node name cell is a Link to the provisioning route
    const nodeLink = screen.getByText("worker-1").closest("a");
    expect(nodeLink).toHaveAttribute(
      "href",
      "/dashboard/compute/pools/pool-123/nodes/node-abc/provisioning",
    );

    // Quick-action "Status" link also points to provisioning
    const statusLink = screen.getByText("Status").closest("a");
    expect(statusLink).toHaveAttribute(
      "href",
      "/dashboard/compute/pools/pool-123/nodes/node-abc/provisioning",
    );
  });

  it("deep-link to node sub-route renders NodeDetail without showing PoolDetail tabs", async () => {
    render(
      <MemoryRouter
        initialEntries={["/dashboard/compute/pools/pool-123/nodes/node-abc/shell"]}
      >
        <Routes>
          <Route
            path="/dashboard/compute/pools/:id/*"
            element={<PoolDetail />}
          />
        </Routes>
      </MemoryRouter>,
    );

    // When the URL is a node sub-route, PoolDetail renders NodeDetail as a
    // takeover — we should see our stub but NOT the pool tab buttons.
    await waitFor(() => {
      expect(screen.getByTestId("node-detail-stub")).toBeInTheDocument();
    });
    expect(screen.queryByRole("button", { name: "Overview" })).not.toBeInTheDocument();
  });

  // ── Per-row Delete: shown when permitted ──────────────────────────────────
  it("shows a per-row Delete action in the Nodes table when permitted", async () => {
    const user = userEvent.setup();
    const nodeService = await import("@/services/nodeService");
    (nodeService.listNodes as ReturnType<typeof vi.fn>).mockResolvedValue([MOCK_NODE]);

    renderPoolDetail();
    await waitForPoolLoad();
    await user.click(screen.getByRole("button", { name: "Nodes" }));

    await waitFor(() => {
      expect(screen.getByTestId("delete-node-node-abc")).toBeInTheDocument();
    });
  });

  // ── Per-row Delete: hidden when user lacks deployment:delete ───────────────
  it("hides the per-row Delete action when user lacks deployment:delete", async () => {
    const authCtx = await import("@/context/AuthContext");
    (authCtx.useAuth as ReturnType<typeof vi.fn>).mockReturnValue({
      hasPermission: () => false,
      user: { org_id: "org-1", user_id: "u1", username: "test", permissions: [] },
      organizations: [],
    });

    const user = userEvent.setup();
    const nodeService = await import("@/services/nodeService");
    (nodeService.listNodes as ReturnType<typeof vi.fn>).mockResolvedValue([MOCK_NODE]);

    renderPoolDetail();
    await waitForPoolLoad();
    await user.click(screen.getByRole("button", { name: "Nodes" }));

    await waitFor(() => {
      expect(screen.getByText("worker-1")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("delete-node-node-abc")).not.toBeInTheDocument();
  });

  // A shell on a worker is a root shell, so only node:shell holders see it.
  it.each([
    [true, true],
    [false, false],
  ])("shows the per-row Shell link only with node:shell (has it: %s)", async (granted, shown) => {
    const authCtx = await import("@/context/AuthContext");
    (authCtx.useAuth as ReturnType<typeof vi.fn>).mockReturnValue({
      hasPermission: (p: string) => (p === "node:shell" ? granted : true),
      user: { org_id: "org-1", user_id: "u1", username: "test", permissions: [] },
      organizations: [],
    });

    const user = userEvent.setup();
    const nodeService = await import("@/services/nodeService");
    (nodeService.listNodes as ReturnType<typeof vi.fn>).mockResolvedValue([MOCK_NODE]);

    renderPoolDetail();
    await waitForPoolLoad();
    await user.click(screen.getByRole("button", { name: "Nodes" }));

    await waitFor(() => {
      expect(screen.getByText("worker-1")).toBeInTheDocument();
    });
    const link = screen.queryByRole("link", { name: /shell/i });
    if (shown) expect(link).toBeInTheDocument();
    else expect(link).not.toBeInTheDocument();
  });

  // ── Per-row Delete: confirm true → deleteNode called + node list refetched ─
  it("calls deleteNode then refetches the node list on a confirmed row delete", async () => {
    const user = userEvent.setup();
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);

    const nodeService = await import("@/services/nodeService");
    const listSpy = nodeService.listNodes as ReturnType<typeof vi.fn>;
    listSpy.mockResolvedValue([MOCK_NODE]);
    const delSpy = nodeService.deleteNode as ReturnType<typeof vi.fn>;
    delSpy.mockResolvedValue({ terminating: true, state: "terminating", nodeId: "node-abc" });

    const { toast } = await import("sonner");

    renderPoolDetail();
    await waitForPoolLoad();
    await user.click(screen.getByRole("button", { name: "Nodes" }));

    await waitFor(() => {
      expect(screen.getByTestId("delete-node-node-abc")).toBeInTheDocument();
    });

    const callsBefore = listSpy.mock.calls.length;
    await user.click(screen.getByTestId("delete-node-node-abc"));

    await waitFor(() => {
      expect(delSpy).toHaveBeenCalledWith("node-abc");
    });
    expect(toast.success).toHaveBeenCalledWith(
      "Termination started — destroying the EC2 instance…",
    );
    // onRefetch (fetchNodes) is invoked after a successful delete
    await waitFor(() => {
      expect(listSpy.mock.calls.length).toBeGreaterThan(callsBefore);
    });
    confirmSpy.mockRestore();
  });

  // ── Per-row Delete: confirm cancelled → no deleteNode call ─────────────────
  it("does not call deleteNode when the row delete confirm is dismissed", async () => {
    const user = userEvent.setup();
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(false);

    const nodeService = await import("@/services/nodeService");
    (nodeService.listNodes as ReturnType<typeof vi.fn>).mockResolvedValue([MOCK_NODE]);
    const delSpy = nodeService.deleteNode as ReturnType<typeof vi.fn>;

    renderPoolDetail();
    await waitForPoolLoad();
    await user.click(screen.getByRole("button", { name: "Nodes" }));

    await waitFor(() => {
      expect(screen.getByTestId("delete-node-node-abc")).toBeInTheDocument();
    });

    await user.click(screen.getByTestId("delete-node-node-abc"));
    expect(delSpy).not.toHaveBeenCalled();
    confirmSpy.mockRestore();
  });

  // ── Per-row Delete: 409 → conflict detail toast ────────────────────────────
  it("shows the 409 conflict detail toast on a failed row delete", async () => {
    const user = userEvent.setup();
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);

    const nodeService = await import("@/services/nodeService");
    (nodeService.listNodes as ReturnType<typeof vi.fn>).mockResolvedValue([MOCK_NODE]);
    (nodeService.deleteNode as ReturnType<typeof vi.fn>).mockRejectedValue({
      response: { status: 409, data: { detail: "node still busy" } },
    });

    const { toast } = await import("sonner");

    renderPoolDetail();
    await waitForPoolLoad();
    await user.click(screen.getByRole("button", { name: "Nodes" }));

    await waitFor(() => {
      expect(screen.getByTestId("delete-node-node-abc")).toBeInTheDocument();
    });

    await user.click(screen.getByTestId("delete-node-node-abc"));
    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith("node still busy");
    });
    confirmSpy.mockRestore();
  });

  // ── Per-row Delete: generic failure → generic error toast ──────────────────
  it("shows a generic error toast on a non-409 row delete failure", async () => {
    const user = userEvent.setup();
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);

    const nodeService = await import("@/services/nodeService");
    (nodeService.listNodes as ReturnType<typeof vi.fn>).mockResolvedValue([MOCK_NODE]);
    (nodeService.deleteNode as ReturnType<typeof vi.fn>).mockRejectedValue({
      response: { status: 500, data: {} },
    });

    const { toast } = await import("sonner");

    renderPoolDetail();
    await waitForPoolLoad();
    await user.click(screen.getByRole("button", { name: "Nodes" }));

    await waitFor(() => {
      expect(screen.getByTestId("delete-node-node-abc")).toBeInTheDocument();
    });

    await user.click(screen.getByTestId("delete-node-node-abc"));
    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith("Failed to delete node");
    });
    confirmSpy.mockRestore();
  });

  // ── fetchNodes error surfacing: toasts once on failure ─────────────────────
  it("toasts 'Failed to load nodes' when the node list fetch fails", async () => {
    const nodeService = await import("@/services/nodeService");
    (nodeService.listNodes as ReturnType<typeof vi.fn>).mockRejectedValue(
      new Error("network down"),
    );

    const { toast } = await import("sonner");

    renderPoolDetail();
    await waitForPoolLoad();

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith("Failed to load nodes");
    });
  });

  // ── fetchNodes error surfacing: empty pool does NOT toast ──────────────────
  it("does not toast on a successful but empty node list", async () => {
    const nodeService = await import("@/services/nodeService");
    (nodeService.listNodes as ReturnType<typeof vi.fn>).mockResolvedValue([]);

    const { toast } = await import("sonner");

    renderPoolDetail();
    await waitForPoolLoad();

    // give the initial fetch a tick to settle
    await new Promise<void>((resolve) => setTimeout(resolve, 20));
    expect(toast.error).not.toHaveBeenCalledWith("Failed to load nodes");
  });
});

// ---------------------------------------------------------------------------
// Workers tab
// ---------------------------------------------------------------------------

const WORKER_POOL = { ...MOCK_POOL, provider: "on_prem", provider_pool_id: "worker:test-pool" };

const MOCK_WORKER: import("@/services/workerService").WorkerView = {
  node_id: "worker-node-1",
  node_name: "gpu-host-1",
  advertise_url: "http://gpu-host-1:8080",
  agent_kind: "worker",
  state: "ready",
  connected: true,
  last_heartbeat: "2026-01-01T00:00:00Z",
  used: {},
  loaded_models: ["qwen3:4b"],
  allocatable: {},
};

function renderAt(path: string) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/dashboard/compute/pools/:id/*" element={<PoolDetail />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

async function useWorkerPool() {
  const poolService = await import("@/services/poolService");
  (poolService.getPool as ReturnType<typeof vi.fn>).mockResolvedValue(WORKER_POOL);
}

describe("PoolDetail — Workers tab", () => {
  // This block has its own setup: a describe does not inherit the beforeEach of
  // its sibling, and leaning on leaked mock state makes the order significant.
  beforeEach(async () => {
    vi.clearAllMocks();

    const authCtx = await import("@/context/AuthContext");
    (authCtx.useAuth as ReturnType<typeof vi.fn>).mockReturnValue({
      hasPermission: () => true,
      user: { org_id: "org-1", user_id: "u1", username: "test", permissions: [] },
      organizations: [],
    });

    const poolService = await import("@/services/poolService");
    (poolService.getPool as ReturnType<typeof vi.fn>).mockResolvedValue(MOCK_POOL);

    const nodeService = await import("@/services/nodeService");
    (nodeService.listNodes as ReturnType<typeof vi.fn>).mockResolvedValue([]);

    const workerService = await import("@/services/workerService");
    (workerService.listWorkers as ReturnType<typeof vi.fn>).mockResolvedValue([]);
    (workerService.revokeWorker as ReturnType<typeof vi.fn>).mockResolvedValue(undefined);

    const api = await import("@/lib/api");
    (api.computeApi.get as ReturnType<typeof vi.fn>).mockResolvedValue({
      data: { deployments: [], total: 0 },
    });
  });

  it("allows worker registration on an operator-owned cluster", async () => {
    const { getPool } = await import("@/services/poolService");
    vi.mocked(getPool).mockResolvedValue({ ...MOCK_POOL, provider: "azure" });
    renderAt("/dashboard/compute/pools/pool-123/workers");
    expect(await screen.findByRole("button", { name: "Add worker" })).toBeInTheDocument();
  });

  it("is hidden on a pool whose provider creates its own nodes", async () => {
    renderPoolDetail();
    await waitForPoolLoad();
    expect(screen.queryByRole("button", { name: "Workers" })).not.toBeInTheDocument();
  });

  it("does not poll the worker endpoint for such a pool", async () => {
    const { listWorkers } = await import("@/services/workerService");

    renderPoolDetail();
    await waitForPoolLoad();
    await new Promise<void>((resolve) => setTimeout(resolve, 20));

    // Polling every pool every 15s also toasts on every failure, so an
    // ungated fetch here is a user-visible bug, not just a wasted request.
    expect(listWorkers).not.toHaveBeenCalled();
  });

  it("appears on a self-hosted pool", async () => {
    await useWorkerPool();
    renderPoolDetail();
    await waitForPoolLoad();
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Workers" })).toBeInTheDocument();
    });
  });

  it("tells you how to get a worker when the pool is empty", async () => {
    await useWorkerPool();
    renderPoolDetail();
    expect(await screen.findByText("Awaiting worker")).toBeInTheDocument();
    expect(screen.queryByText(/^running$/i)).toBeNull();
    expect(screen.getByRole("button", { name: "About Pool status" })).toBeInTheDocument();
    expect(screen.getByText(/Connect a GPU host before deploying/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Set up a worker" }));
    expect(await screen.findByText(/No workers yet/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add worker" })).toBeInTheDocument();
  });

  it.each(["Failed", "Stopping", "Stopped", "Terminating", "Terminated", "Inactive"])("gives %s priority over worker availability", async label => {
    const { getPool } = await import("@/services/poolService");
    vi.mocked(getPool).mockResolvedValue({
      ...WORKER_POOL, is_active: false, lifecycle_state: label === "Inactive" ? "running" : label.toLowerCase(),
    });
    renderPoolDetail();
    expect(await screen.findByText(label)).toBeInTheDocument();
    expect(screen.queryByText("Set up a worker")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Workers" }));
    expect(await screen.findByText("This pool cannot accept new workers.")).toBeInTheDocument();
    expect(screen.queryByText("Add worker")).toBeNull();
  });

  it("distinguishes disconnected workers from an empty pool", async () => {
    await useWorkerPool();
    const { listWorkers } = await import("@/services/workerService");
    vi.mocked(listWorkers).mockResolvedValue([{ ...MOCK_WORKER, connected: false }]);
    renderPoolDetail();
    expect(await screen.findByText("Disconnected")).toBeInTheDocument();
    expect(screen.getByText(/Check the worker logs/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "View workers" }));
    expect(screen.getByText("offline")).toBeInTheDocument();
  });

  it("lists a registered worker", async () => {
    await useWorkerPool();
    const { listWorkers } = await import("@/services/workerService");
    (listWorkers as ReturnType<typeof vi.fn>).mockResolvedValue([MOCK_WORKER]);

    renderPoolDetail();
    expect(await screen.findByText("1 worker connected")).toBeInTheDocument();
    expect(screen.getByText(/No connected worker has reported GPUs/)).toBeInTheDocument();
    expect(screen.queryByText("Deploy a recipe")).toBeNull();
    await userEvent.click(await screen.findByRole("button", { name: "Workers" }));

    expect(await screen.findByText("gpu-host-1")).toBeInTheDocument();
    expect(screen.getByText("online")).toBeInTheDocument();
    expect(screen.getByText("qwen3:4b")).toBeInTheDocument();
  });

  it("links loaded deployment IDs to their names without extra page requests", async () => {
    await useWorkerPool();
    const { listWorkers } = await import("@/services/workerService");
    const { computeApi } = await import("@/lib/api");
    const local = "00000001-0000-4000-8000-000000000000";
    const other = "00000002-0000-4000-8000-000000000000";
    vi.mocked(listWorkers).mockResolvedValue([{ ...MOCK_WORKER, loaded_models: [local, other] }]);
    vi.mocked(computeApi.get).mockResolvedValue({
      data: { total: 26, deployments: [{ deployment_id: local, model_name: "support-chat" }] },
    });
    renderAt("/dashboard/compute/pools/pool-123/workers");
    expect(await screen.findByRole("link", { name: "support-chat" })).toHaveAttribute("href", `/dashboard/deployments/${local}`);
    expect(screen.getByRole("link", { name: "Deployment 00000002" })).toHaveAttribute("href", `/dashboard/deployments/${other}`);
    expect(computeApi.get).toHaveBeenCalledTimes(1);
  });

  it("counts only reported capacity on live hosts and separates system RAM from GPU memory", async () => {
    await useWorkerPool();
    const { listWorkers } = await import("@/services/workerService");
    vi.mocked(listWorkers).mockResolvedValue([
      { ...MOCK_WORKER, allocatable: { gpu: "8", memory_gb: "256" }, used: { gpu: "6" } },
      { ...MOCK_WORKER, node_id: "offline", connected: false, allocatable: { gpu: "4" } },
      { ...MOCK_WORKER, node_id: "revoked", state: "terminated", allocatable: { gpu: "2" } },
    ]);
    renderPoolDetail();
    expect(await screen.findByText("8")).toBeInTheDocument();
    expect(screen.getByText("1 of 2 workers connected")).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "Deploy a recipe" })).toHaveAttribute("href", "/dashboard/deployments/new");
    expect(screen.queryByText(/GPU Free|GPU Count|A10G/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Workers" }));
    expect(screen.getByText("8 GPUs")).toBeInTheDocument();
    expect(screen.getByText("256 GiB host RAM")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Metrics" })).toHaveAttribute("href", "/dashboard/compute/pools/pool-123/nodes/worker-node-1/metrics");
    expect(screen.getByRole("link", { name: "Deploy a recipe" })).toHaveAttribute("href", "/dashboard/deployments/new");
  });

  it("marks an incomplete capacity total and explains missing GPUs", async () => {
    await useWorkerPool();
    const { listWorkers } = await import("@/services/workerService");
    vi.mocked(listWorkers).mockResolvedValue([
      { ...MOCK_WORKER, allocatable: { gpu: "4" } },
      { ...MOCK_WORKER, node_id: "unknown", allocatable: { gpu: "0" } },
    ]);
    renderPoolDetail();
    expect(await screen.findByText("≥ 4")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Workers" }));
    expect(screen.getByText("No GPUs reported")).toBeInTheDocument();
    expect(screen.getByText(/NVIDIA driver/)).toBeInTheDocument();
  });

  it("distinguishes a list error from an empty pool and retries", async () => {
    await useWorkerPool();
    const { listWorkers } = await import("@/services/workerService");
    vi.mocked(listWorkers).mockRejectedValueOnce(new Error("unavailable")).mockResolvedValueOnce([MOCK_WORKER]);
    renderAt("/dashboard/compute/pools/pool-123/workers");
    await screen.findByText("Could not load workers.");
    expect(screen.getByText("Worker status unavailable")).toBeInTheDocument();
    expect(screen.queryByText("Awaiting worker")).toBeNull();
    expect(screen.queryByText(/No workers yet|0 connected/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("gpu-host-1")).toBeInTheDocument();
    expect(screen.getByText(/GPU count unavailable/)).toBeInTheDocument();
  });

  it("does not offer a token to read-only members", async () => {
    await useWorkerPool();
    const auth = await import("@/context/AuthContext");
    (auth.useAuth as ReturnType<typeof vi.fn>).mockReturnValue({ hasPermission: () => false });
    renderAt("/dashboard/compute/pools/pool-123/workers");
    await screen.findByText(/Ask a deployment administrator/);
    expect(screen.queryByRole("button", { name: "Add worker" })).toBeNull();
  });

  it("opens the mint modal from Add worker", async () => {
    await useWorkerPool();
    renderPoolDetail();
    await waitForPoolLoad();

    await userEvent.click(await screen.findByRole("button", { name: "Workers" }));
    await userEvent.click(screen.getByRole("button", { name: "Add worker" }));

    expect(await screen.findByTestId("add-worker-modal")).toHaveTextContent("pool-123");
  });

  it("revokes a worker and refetches", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    await useWorkerPool();
    const { listWorkers, revokeWorker } = await import("@/services/workerService");
    (listWorkers as ReturnType<typeof vi.fn>).mockResolvedValue([MOCK_WORKER]);

    renderPoolDetail();
    await waitForPoolLoad();
    await userEvent.click(await screen.findByRole("button", { name: "Workers" }));
    await userEvent.click(await screen.findByRole("button", { name: "Revoke" }));

    await waitFor(() => expect(revokeWorker).toHaveBeenCalledWith("worker-node-1"));
    expect(confirm).toHaveBeenCalled();
    confirm.mockRestore();
  });

  it("offers no Revoke on an already-revoked worker", async () => {
    await useWorkerPool();
    const { listWorkers } = await import("@/services/workerService");
    (listWorkers as ReturnType<typeof vi.fn>).mockResolvedValue([
      { ...MOCK_WORKER, state: "terminated", connected: false },
    ]);

    renderPoolDetail();
    await waitForPoolLoad();
    await userEvent.click(await screen.findByRole("button", { name: "Workers" }));

    expect(await screen.findByText("gpu-host-1")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Revoke" })).not.toBeInTheDocument();
  });

  it("opens on the Workers tab when linked to directly", async () => {
    // Creating a pool navigates straight here, so the deep link has to select
    // the tab rather than falling back to Overview.
    await useWorkerPool();
    renderAt("/dashboard/compute/pools/pool-123/workers");
    await waitForPoolLoad();

    // The pool load and the worker fetch each re-render the panel, so re-query
    // rather than holding on to an element from an earlier pass.
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Add worker" })).toBeInTheDocument();
      expect(screen.getByText(/No workers yet/)).toBeInTheDocument();
    });
  });
});
