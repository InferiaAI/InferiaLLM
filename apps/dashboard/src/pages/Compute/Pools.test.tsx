import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import Pools from "./Pools";
import { listPools } from "@/services/poolService";

const get = vi.hoisted(() => vi.fn());
const deployments = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({
  computeApi: {
    get: (path: string, options?: unknown) => path === "/deployment/deployments"
      ? deployments(options) : options ? get(path, options) : get(path),
  },
}));

const auth = vi.hoisted(() => ({ canCreate: true }));
vi.mock("@/context/AuthContext", () => ({
  useAuth: () => ({
    hasPermission: () => auth.canCreate,
    user: { org_id: "org-1", user_id: "u1", username: "test", permissions: [] },
    organizations: [],
  }),
}));

const MOCK_POOLS = [
  {
    pool_id: "pool-abc-123",
    pool_name: "my-gpu-pool",
    provider: "managed",
    provider_name: "Existing service",
    deployment_count: 4,
    uses_worker_registration: false,
    worker_count: null,
    connected_workers: null,
    pool_type: "gpu",
    gpu_count: 1,
    allowed_gpu_types: ["A10G"],
    lifecycle_state: "active",
    is_active: true,
    owner_type: "user",
    owner_id: "org-1",
    max_cost_per_hour: 1.5,
    is_dedicated: false,
    scheduling_policy_json: "{}",
    provider_pool_id: "service-1",
    provider_credential_name: "default",
    cluster_id: "",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  },
];

function renderPools() {
  const client = new QueryClient();
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <Pools />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Pools", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    auth.canCreate = true;
    get.mockReset().mockResolvedValue({ data: { pools: MOCK_POOLS, total: 1 } });
    deployments.mockReset().mockResolvedValue({ data: { deployments: [], total: 0 } });
  });

  it("shows a direct connection separately without claiming GPU capacity or exposing its address", async () => {
    get.mockResolvedValue({ data: { pools: [], total: 0 } });
    deployments.mockResolvedValue({ data: { deployments: [
      { deployment_id: "one", model_name: "Chat", pool_id: "", endpoint: "https://private.example", state: "RUNNING" },
      { deployment_id: "two", model_name: "Pooled", pool_id: "pool", endpoint: "https://private.example" },
      { deployment_id: "three", model_name: "Pending", is_external: false, pool_id: "", endpoint: "https://private.example" },
    ], total: 3 } });
    renderPools();
    expect(await screen.findByRole("link", { name: "Chat Enabled" })).toHaveAttribute("href", "/dashboard/deployments/one");
    expect(screen.getByText("No pools yet")).toBeInTheDocument();
    expect(screen.queryByText(/Pooled|Pending|private.example|Running/)).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
    expect(deployments).toHaveBeenCalledWith(expect.objectContaining({
      params: { org_id: "org-1", external_only: true, offset: 0, limit: 5 },
    }));
  });

  it("keeps read-only endpoint pages separate from pool counts and recovers from a failed refresh", async () => {
    auth.canCreate = false;
    deployments.mockRejectedValueOnce(new Error("offline")).mockImplementation(async ({ params }) => ({
      data: { deployments: Array.from({ length: params.offset ? 1 : 5 }, (_, i) => ({
        deployment_id: String(params.offset + i), model_name: "Service " + (params.offset + i),
        state: "STOPPED", is_external: true,
      })), total: 6 },
    }));
    renderPools();
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load external endpoints");
    expect(screen.getByText("1 pool")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("link", { name: "Service 0 Disabled" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByRole("link", { name: "Service 5 Disabled" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    expect(screen.queryByRole("link", { name: "New pool" })).toBeNull();
    expect(get).toHaveBeenCalledTimes(1);
  });

  it("shows the provider and total deployments without inferring GPU capacity or service health", async () => {
    renderPools();
    expect(await screen.findByRole("link", { name: "my-gpu-pool" })).toHaveAttribute("href", "/dashboard/compute/pools/pool-abc-123");
    expect(screen.getByText("Existing service")).toBeInTheDocument();
    expect(screen.getByText("Configured")).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Deployments" })).toBeInTheDocument();
    expect(screen.getByText("4")).toBeInTheDocument();
    expect(screen.queryByText(/GPUs|GPU types|A10G/)).toBeNull();
    expect(get).toHaveBeenCalledWith("/deployment/listPools/org-1", expect.objectContaining({
      params: { limit: 25, offset: 0, q: "" },
    }));
  });

  it("keeps disabled provider pools visible for inspection without offering worker registration", async () => {
    const pool = {
      ...MOCK_POOLS[0], provider_enabled: false, uses_worker_registration: true, worker_count: 0, connected_workers: 0,
    };
    get.mockResolvedValue({ data: { pools: [pool], total: 1 } });
    renderPools();
    expect(await screen.findByText("Provider unavailable")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: pool.pool_name })).toHaveAttribute("href", "/dashboard/compute/pools/pool-abc-123");
  });

  it.each([true, false])("links to worker setup only when permitted (create permission %s)", async canCreate => {
    auth.canCreate = canCreate;
    const pool = {
      ...MOCK_POOLS[0], provider: "cluster-test", provider_name: "Self-hosted",
      uses_worker_registration: true, worker_count: 0, connected_workers: 0, deployment_count: 0,
    };
    get.mockResolvedValue({ data: { pools: [pool], total: 1 } });
    renderPools();
    expect(await screen.findByText("Awaiting worker")).toBeInTheDocument();
    expect(screen.getByText("0")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: pool.pool_name })).toHaveAttribute(
      "href", "/dashboard/compute/pools/pool-abc-123" + (canCreate ? "/workers" : ""),
    );
  });

  it.each([
    [2, 0, "Disconnected"],
    [2, 1, "1 of 2 connected"],
    [2, 2, "2 of 2 connected"],
    [2, null, "Connection unknown"],
    [null, null, "Connection unknown"],
    [1, 2, "Connection unknown"],
  ])("reports registered %s and connected %s accurately", async (worker_count, connected_workers, label) => {
    const pool = {
      ...MOCK_POOLS[0], provider: "cluster-test", provider_name: "Self-hosted",
      uses_worker_registration: true, worker_count, connected_workers, deployment_count: null,
    };
    get.mockResolvedValue({ data: { pools: [pool], total: 1 } });
    renderPools();
    expect(await screen.findByText(label)).toBeInTheDocument();
    expect(screen.getByText("Unavailable")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: pool.pool_name })).toHaveAttribute("href", "/dashboard/compute/pools/pool-abc-123");
  });

  it.each([
    ["running", false, "Inactive"],
    ["stopped", true, "Stopped"],
    ["FAILED", false, "Failed"],
    ["terminating", true, "Stopping"],
  ])("prioritizes lifecycle %s and active %s over new worker setup", async (lifecycle_state, is_active, label) => {
    const pool = {
      ...MOCK_POOLS[0], uses_worker_registration: true, worker_count: 0, connected_workers: 0,
      lifecycle_state, is_active,
    };
    get.mockResolvedValue({ data: { pools: [pool], total: 1 } });
    renderPools();
    expect(await screen.findByText(label)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: pool.pool_name })).toHaveAttribute("href", "/dashboard/compute/pools/pool-abc-123");
  });

  it("links to creation when an operator has no pools", async () => {
    get.mockResolvedValue({ data: { pools: [], total: 0 } });
    renderPools();
    expect(await screen.findByText("Create your first pool")).toHaveAttribute("href", "/dashboard/compute/pools/new");
  });

  it("hides all creation links for a read-only operator", async () => {
    auth.canCreate = false;
    get.mockResolvedValue({ data: { pools: [], total: 0 } });
    renderPools();
    expect(await screen.findByText("No pools yet")).toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("can recover from a failed load without suggesting a new pool", async () => {
    get.mockRejectedValueOnce(new Error("offline"));
    renderPools();
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load pools.");
    expect(screen.queryByText("Create your first pool")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("my-gpu-pool")).toBeInTheDocument();
  });

  it("searches across pages by GPU type and clears an empty result", async () => {
    get.mockImplementation(async (_, { params }) => ({
      data: params.q === "a10gx" ? { pools: [], total: 0 } : { pools: MOCK_POOLS, total: 1 },
    }));
    renderPools();
    const input = await screen.findByRole("searchbox", { name: "Search pools" });
    await userEvent.type(input, "a10g");
    await waitFor(() => expect(get).toHaveBeenLastCalledWith("/deployment/listPools/org-1", expect.objectContaining({
      params: { limit: 25, offset: 0, q: "a10g" },
    })));
    expect(await screen.findByText("my-gpu-pool")).toBeInTheDocument();
    await userEvent.type(input, "x");
    expect(await screen.findByText("No matching pools")).toBeInTheDocument();
    expect(screen.queryByText("Create your first pool")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Clear search" }));
    expect(await screen.findByText("my-gpu-pool")).toBeInTheDocument();
  });

  it("pages past 100 without loading the whole inventory and resets on search", async () => {
    const inventory = Array.from({ length: 101 }, (_, i) => ({
      ...MOCK_POOLS[0], pool_id: String(i), pool_name: "rack-" + i,
    }));
    get.mockImplementation(async (_, { params: { q, offset, limit } }) => {
      const rows = inventory.filter(row => row.pool_name.includes(q));
      return { data: { pools: rows.slice(offset, offset + limit), total: rows.length } };
    });
    renderPools();
    expect(await screen.findByText("1–25 of 101")).toBeInTheDocument();
    expect(get).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
    for (const offset of [25, 50, 75, 100]) {
      await userEvent.click(screen.getByRole("button", { name: "Next" }));
      expect(await screen.findByText("rack-" + offset)).toBeInTheDocument();
      expect(get).toHaveBeenLastCalledWith("/deployment/listPools/org-1", expect.objectContaining({
        params: { limit: 25, offset, q: "" },
      }));
    }
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Previous" }));
    expect(await screen.findByText("76–100 of 101")).toBeInTheDocument();
    await userEvent.type(screen.getByRole("searchbox"), "rack-100");
    expect(await screen.findByRole("link", { name: "rack-100" })).toBeInTheDocument();
    expect(get).toHaveBeenLastCalledWith("/deployment/listPools/org-1", expect.objectContaining({
      params: { limit: 25, offset: 0, q: "rack-100" },
    }));
    expect(screen.queryByRole("navigation", { name: "Pool pages" })).toBeNull();
  });

  it("handles a deleted last page without suggesting the inventory is empty", async () => {
    get.mockResolvedValueOnce({ data: { pools: MOCK_POOLS, total: 26 } })
      .mockResolvedValueOnce({ data: { pools: [], total: 25 } });
    renderPools();
    await userEvent.click(await screen.findByRole("button", { name: "Next" }));
    await userEvent.click(await screen.findByRole("button", { name: "Return to first page" }));
    expect(await screen.findByText("my-gpu-pool")).toBeInTheDocument();
  });

  it("keeps the original selector service compatible with wrapped and legacy arrays", async () => {
    expect(await listPools("org-1")).toEqual(MOCK_POOLS);
    get.mockResolvedValueOnce({ data: MOCK_POOLS });
    expect(await listPools("org-1")).toEqual(MOCK_POOLS);
    expect(get).toHaveBeenLastCalledWith("/deployment/listPools/org-1");
  });
});
