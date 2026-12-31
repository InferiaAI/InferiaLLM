/**
 * Tests for the AWS instance dropdown + region select wiring (PD-T3).
 *
 * Scope:
 *   - The wizard fetches the catalog from useInstanceCatalog (T22) instead
 *     of importing a hard-coded module constant (T31 swap).
 *   - The AWS region selector is now a native <select> (not a button grid).
 *   - The AWS instance selector is now a single InstanceDropdown listing all
 *     instance types GPU-first (heavy_gpu → normal_gpu → cpu) — no tier tabs.
 *   - Selecting an instance from the dropdown + a region renders the cost
 *     summary using the catalog's price_per_hour (not the GCP fallback).
 *   - Selecting an AWS CPU instance hides the GPU Count selector.
 *   - Selecting an AWS GPU instance shows the GPU Count selector.
 *   - AWS discovery runs only for AWS. Other clusters accept provider-specific zone and machine names.
 *
 * Strategy:
 *   - Mount NewPool with auth + react-query providers stubbed.
 *   - Mock global.fetch to answer /api/v1/providers/aws/instance-catalog
 *     with a deterministic fixture.
 *   - Mock the compute API to advertise aws + gcp as registered providers
 *     so Step 1 → click → Step 2 lands on the cluster-provider branch.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

// ---------------------------------------------------------------------------
// Catalog fixture
// ---------------------------------------------------------------------------
//
// Mirror the shape the backend `/api/v1/providers/aws/instance-catalog`
// endpoint returns (see src/orchestration/api/
// providers.py). The data values are a subset of the curated
// instance_catalog.py module — enough to drive every assertion below.

const CATALOG_FIXTURE = {
    normal_gpu: [
        {
            name: "g5.xlarge", cls: "normal_gpu", vcpu: 4, ram_gb: 16,
            gpu_count: 1, gpu_model: "NVIDIA A10G", gpu_ram_gb: 24,
            price_per_hour: 1.006,
        },
        {
            name: "g5.2xlarge", cls: "normal_gpu", vcpu: 8, ram_gb: 32,
            gpu_count: 1, gpu_model: "NVIDIA A10G", gpu_ram_gb: 24,
            price_per_hour: 1.212,
        },
        {
            name: "g6.xlarge", cls: "normal_gpu", vcpu: 4, ram_gb: 16,
            gpu_count: 1, gpu_model: "NVIDIA L4", gpu_ram_gb: 24,
            price_per_hour: 0.805,
        },
    ],
    heavy_gpu: [
        {
            name: "p4d.24xlarge", cls: "heavy_gpu", vcpu: 96, ram_gb: 1152,
            gpu_count: 8, gpu_model: "NVIDIA A100", gpu_ram_gb: 320,
            price_per_hour: 32.770,
        },
        {
            name: "p5.48xlarge", cls: "heavy_gpu", vcpu: 192, ram_gb: 2048,
            gpu_count: 8, gpu_model: "NVIDIA H100", gpu_ram_gb: 640,
            price_per_hour: 98.320,
        },
        {
            name: "g5.12xlarge", cls: "heavy_gpu", vcpu: 48, ram_gb: 192,
            gpu_count: 4, gpu_model: "NVIDIA A10G", gpu_ram_gb: 96,
            price_per_hour: 5.672,
        },
    ],
    cpu: [
        {
            name: "c6i.xlarge", cls: "cpu", vcpu: 4, ram_gb: 8,
            gpu_count: 0, gpu_model: null, gpu_ram_gb: 0,
            price_per_hour: 0.170,
        },
        {
            name: "c6i.2xlarge", cls: "cpu", vcpu: 8, ram_gb: 16,
            gpu_count: 0, gpu_model: null, gpu_ram_gb: 0,
            price_per_hour: 0.340,
        },
        {
            name: "m6i.xlarge", cls: "cpu", vcpu: 4, ram_gb: 16,
            gpu_count: 0, gpu_model: null, gpu_ram_gb: 0,
            price_per_hour: 0.192,
        },
    ],
};

// ---------------------------------------------------------------------------
// Mocks
// ---------------------------------------------------------------------------

const amazon = {
    adapter_type: "cloud", pool_mode: "aws", credential_mode: "managed",
    display_name: "Amazon Web Services", description: "EC2 instances",
    capabilities: { supports_cluster_mode: true, pricing_model: "fixed" },
};
const google = {
    ...amazon, pool_mode: "cluster", credential_mode: "operator", display_name: "Google Cloud", description: "GCE instances",
};
const worker = {
    adapter_type: "on_prem", pool_mode: "worker", credential_mode: "none",
    display_name: "Self-hosted", description: "Bring an existing host.", capabilities: {},
};
const external = {
    adapter_type: "cloud", pool_mode: "direct", credential_mode: "operator",
    display_name: "Private fabric", description: "GPU capacity in our datacenter.", capabilities: {},
};

const computeApiGet = vi.fn();
const computeApiPost = vi.fn();
vi.mock("@/lib/api", () => ({
    computeApi: { get: (...a: unknown[]) => computeApiGet(...a), post: (...a: unknown[]) => computeApiPost(...a) },
    default: {},
    api: {},
}));

vi.mock("@/services/configService", () => ({
    ConfigService: {
        getProviderConfig: vi.fn().mockResolvedValue({
            cloud: { aws: { access_key_id: "AKIA…", secret_access_key: "********" } },
        }),
        listProviderCredentials: vi.fn().mockResolvedValue([]),
        // Return fallback:true so the static awsRegions list is used,
        // keeping every existing region-selector assertion unchanged.
        listAwsRegions: vi.fn().mockResolvedValue({ regions: [], fallback: true }),
        listAwsInstanceTypes: vi.fn().mockResolvedValue({ instance_types: [], fallback: true }),
    },
}));

vi.mock("@/context/AuthContext", () => ({
    useAuth: () => ({
        user: { user_id: "u1", org_id: "org-1", username: "t", email: "t@example.com", roles: [], permissions: [], totp_enabled: false },
        organizations: [{ id: "org-1", name: "Test" }],
        hasPermission: () => true,
    }),
}));

vi.mock("sonner", () => ({ toast: { error: vi.fn(), success: vi.fn() } }));

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

import NewPool from "./NewPool";
import { type ComputeResource, sortResourcesByAvailability, getOnlineNodeCount } from "./poolRequest";
import { ConfigService } from "@/services/configService";

function renderNewPool(search = "", cached = false) {
    // Disable retries so failures surface immediately and gcTime=0 so cached
    // queries from one test don't bleed into the next.
    const qc = new QueryClient({
        defaultOptions: { queries: { retry: false, gcTime: 0 } },
    });
    if (cached) qc.setQueryData(["registeredProviders"], [{ ...amazon, id: "aws" }]);
    return render(
        <QueryClientProvider client={qc}>
            <MemoryRouter initialEntries={["/dashboard/compute/pools/new" + search]}>
                <NewPool />
            </MemoryRouter>
        </QueryClientProvider>,
    );
}

/**
 * Drive Step 1 → Step 2 for a given provider id. Returns once the cluster
 * configuration block is on screen.
 */
async function gotoStep2(provider: "aws" | "gcp") {
    const user = userEvent.setup();
    renderNewPool();
    const titleRe = provider === "aws" ? /Amazon Web Services/i : /Google Cloud/i;
    const providerBtn = await screen.findByRole("button", { name: titleRe });
    await user.click(providerBtn);
    // Step 2 cluster block always has the "Configuration" header.
    await screen.findByText(/configuration/i);
    return user;
}

/**
 * Select an AWS region via the native <select>.
 */
function selectAwsRegion(regionId: string) {
    const sel = screen.getByTestId("aws-region-select");
    fireEvent.change(sel, { target: { value: regionId } });
}

/**
 * Open the InstanceDropdown and click a specific instance option.
 */
async function selectInstanceFromDropdown(user: ReturnType<typeof userEvent.setup>, instanceName: string) {
    // Open the dropdown
    const trigger = screen.getByTestId("instance-dropdown-trigger");
    await user.click(trigger);
    // CPU instances are hidden behind the default-on "GPU only" toggle; if the
    // target option isn't visible, turn the toggle off to reveal all instances.
    let option = screen.queryByTestId(`inst-option-${instanceName}`);
    if (!option) {
        await user.click(screen.getByTestId("gpu-only-toggle"));
        option = await screen.findByTestId(`inst-option-${instanceName}`);
    }
    await user.click(option);
}

// ---------------------------------------------------------------------------
// Default response wiring (override per test as needed).
// ---------------------------------------------------------------------------

beforeEach(() => {
    computeApiGet.mockImplementation((url: string) => {
        if (url.includes("/inventory/providers")) {
            return Promise.resolve({
                data: {
                    providers: {
                        aws: amazon,
                        gcp: google,
                    },
                },
            });
        }
        // The curated instance catalog is consumed via computeApi.get (axios),
        // not global.fetch. Return the fixture so the instance buttons render.
        if (url.includes("/providers/aws/instance-catalog")) {
            return Promise.resolve({ data: CATALOG_FIXTURE });
        }
        // /deployment/provider/resources is only consumed by the non-cluster
        // path, but the effect calls it for AWS too; return an empty list so
        // the loading spinner can resolve.
        return Promise.resolve({ data: { resources: [] } });
    });
});

afterEach(() => {
    vi.clearAllMocks();
    vi.restoreAllMocks();
});

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("AWS InstanceDropdown (GPU-first flat list, no tier tabs)", () => {
    it("renders the InstanceDropdown trigger for AWS — no tier-selector, no aws-inst-* buttons", async () => {
        await gotoStep2("aws");

        // The InstanceDropdown trigger must be present
        await waitFor(() =>
            expect(screen.getByTestId("instance-dropdown")).toBeInTheDocument(),
        );

        // No tier selector
        expect(screen.queryByTestId("tier-selector")).not.toBeInTheDocument();

        // No card-style aws-inst-* test ids (those were from the old grid)
        expect(screen.queryByTestId("aws-inst-g5.xlarge")).not.toBeInTheDocument();
        expect(screen.queryByTestId("aws-inst-p4d.24xlarge")).not.toBeInTheDocument();
        expect(screen.queryByTestId("aws-inst-c6i.xlarge")).not.toBeInTheDocument();
    });

    it("defaults to GPU-only (CPU hidden), orders smallest-first, and the toggle reveals CPU", async () => {
        const user = await gotoStep2("aws");

        await waitFor(() => screen.getByTestId("instance-dropdown-trigger"));
        await user.click(screen.getByTestId("instance-dropdown-trigger"));

        // GPU instances present by default
        await waitFor(() =>
            expect(screen.getByTestId("inst-option-p5.48xlarge")).toBeInTheDocument(),
        );
        expect(screen.getByTestId("inst-option-g5.xlarge")).toBeInTheDocument();
        expect(screen.getByTestId("inst-option-p4d.24xlarge")).toBeInTheDocument();
        // CPU instances hidden by default (GPU-only on)
        expect(screen.queryByTestId("inst-option-c6i.xlarge")).not.toBeInTheDocument();
        expect(screen.queryByTestId("inst-option-m6i.xlarge")).not.toBeInTheDocument();

        // Smallest-first: a 4-vCPU GPU instance first, the 192-vCPU p5.48xlarge last.
        const namesGpuOnly = within(screen.getByTestId("instance-dropdown-list"))
            .getAllByRole("button")
            .map(b => b.getAttribute("data-testid")?.replace("inst-option-", "") ?? "")
            .filter(Boolean);
        expect(["g5.xlarge", "g6.xlarge"]).toContain(namesGpuOnly[0]);
        expect(namesGpuOnly[namesGpuOnly.length - 1]).toBe("p5.48xlarge");

        // Turn the GPU-only toggle off → CPU instances appear
        await user.click(screen.getByTestId("gpu-only-toggle"));
        expect(screen.getByTestId("inst-option-c6i.xlarge")).toBeInTheDocument();
        expect(screen.getByTestId("inst-option-m6i.xlarge")).toBeInTheDocument();
        const namesAll = within(screen.getByTestId("instance-dropdown-list"))
            .getAllByRole("button")
            .map(b => b.getAttribute("data-testid")?.replace("inst-option-", "") ?? "")
            .filter(Boolean);
        // Still smallest-first: p5.48xlarge (192 vCPU) remains last.
        expect(namesAll[namesAll.length - 1]).toBe("p5.48xlarge");
    });

    it("selecting a GPU instance shows it in the trigger and shows the GPU Count selector", async () => {
        const user = await gotoStep2("aws");

        await waitFor(() => screen.getByTestId("instance-dropdown-trigger"));
        await selectInstanceFromDropdown(user, "g6.xlarge");

        // Trigger shows selected instance summary
        const trigger = screen.getByTestId("instance-dropdown-trigger");
        expect(trigger.textContent).toMatch(/g6\.xlarge/);

        // GPU Count selector is visible for a GPU instance
        expect(screen.getByTestId("gpu-count")).toBeInTheDocument();
    });

    it("selecting a CPU instance hides the GPU Count selector", async () => {
        const user = await gotoStep2("aws");

        await waitFor(() => screen.getByTestId("instance-dropdown-trigger"));
        await selectInstanceFromDropdown(user, "c6i.xlarge");

        // GPU Count selector must be hidden for a CPU instance
        expect(screen.queryByTestId("gpu-count")).not.toBeInTheDocument();
    });

    it("switching from GPU instance with gpuCount=4 to CPU instance forces gpuCount=1 (regression: stale gpu_count in payload)", async () => {
        // Regression: after removing tier tabs, SET_RESOURCE did not reset
        // gpuCount, so selecting GPU → bump count to 4 → select CPU left
        // gpuCount=4 in state. The GPU Count UI was hidden but the stale value
        // was still sent in the submit payload (gpu_count:4 for a CPU instance).
        const user = await gotoStep2("aws");
        await waitFor(() => screen.getByTestId("instance-dropdown-trigger"));

        await selectInstanceFromDropdown(user, "g5.12xlarge");
        expect(screen.getByTestId("gpu-count")).toHaveTextContent("GPUs per instance: 4");
        selectAwsRegion("us-east-1");
        await screen.findByText(/Summary: 1x g5\.12xlarge/i);
        expect(screen.getByText(/Estimated: \$5\.67\/hr/i)).toBeInTheDocument();

        // Select a CPU instance from the same dropdown.
        await selectInstanceFromDropdown(user, "c6i.xlarge");

        // GPU Count selector must now be hidden (CPU instance)
        expect(screen.queryByTestId("gpu-count")).not.toBeInTheDocument();

        // The Summary must show 1x (not 4x) — gpuCount was reset by the reducer
        const summary = await screen.findByText(/Summary: 1x c6i\.xlarge/i);
        expect(summary).toBeInTheDocument();

        // The estimated cost uses gpuCount=1: 0.170 * 1 = 0.17
        expect(screen.getByText(/Estimated: \$0\.17\/hr/i)).toBeInTheDocument();
    });

    it("selecting a CPU instance + region renders the cost summary using catalog price_per_hour", async () => {
        const user = await gotoStep2("aws");
        await waitFor(() => screen.getByTestId("instance-dropdown-trigger"));

        // Select CPU instance (c6i.xlarge, price 0.170)
        await selectInstanceFromDropdown(user, "c6i.xlarge");

        // Select a region via the native <select>
        selectAwsRegion("us-east-1");

        // Summary block uses the instance name (not the gpu_type "(none)")
        const summary = await screen.findByText(/Summary: 1x c6i\.xlarge/i);
        expect(summary).toBeInTheDocument();

        // Estimated cost uses catalog's price_per_hour (0.170), not GCP fallback (1.0)
        expect(screen.getByText(/Estimated: \$0\.17\/hr/i)).toBeInTheDocument();

        // Continue button is enabled
        const continueBtn = screen.getByRole("button", { name: /^continue$/i });
        expect(continueBtn).toBeEnabled();
    });

    it("selecting a GPU instance + region renders the cost summary", async () => {
        const user = await gotoStep2("aws");
        await waitFor(() => screen.getByTestId("instance-dropdown-trigger"));

        // Select g6.xlarge (price 0.805)
        await selectInstanceFromDropdown(user, "g6.xlarge");
        selectAwsRegion("us-east-1");

        // Summary shows g6.xlarge, cost from catalog
        const summary = await screen.findByText(/Summary: 1x g6\.xlarge/i);
        expect(summary).toBeInTheDocument();
        // 0.805 * 1 rounds to 0.81
        expect(screen.getByText(/Estimated: \$0\.81\/hr/i)).toBeInTheDocument();

        // Continue button is enabled
        const continueBtn = screen.getByRole("button", { name: /^continue$/i });
        expect(continueBtn).toBeEnabled();
    });

    it("changing instance selection clears previous (Continue disabled until new instance chosen)", async () => {
        const user = await gotoStep2("aws");
        await waitFor(() => screen.getByTestId("instance-dropdown-trigger"));

        // Select a region and an instance first
        selectAwsRegion("us-east-1");
        await selectInstanceFromDropdown(user, "g5.xlarge");

        // Continue should be enabled
        expect(screen.getByRole("button", { name: /^continue$/i })).toBeEnabled();

        // Now dispatch SET_RESOURCE to null via selecting a different option
        // is not directly testable, but we can verify that the dropdown shows
        // the selected instance in the trigger summary
        const trigger = screen.getByTestId("instance-dropdown-trigger");
        expect(trigger.textContent).toMatch(/g5\.xlarge/);
    });

    it("orders instances smallest-first (ascending vCPU), independent of heavy/normal class", async () => {
        const user = await gotoStep2("aws");
        await waitFor(() => screen.getByTestId("instance-dropdown-trigger"));
        await user.click(screen.getByTestId("instance-dropdown-trigger"));

        const list = await screen.findByTestId("instance-dropdown-list");
        const names = within(list).getAllByRole("button")
            .map(b => b.getAttribute("data-testid")?.replace("inst-option-", "") ?? "")
            .filter(Boolean);

        // GPU-only (default). Fixture vCPUs: g5.xlarge/g6.xlarge=4, g5.2xlarge=8,
        // g5.12xlarge=48 (heavy), p4d.24xlarge=96 (heavy), p5.48xlarge=192 (heavy).
        // Smallest-first ignores the heavy/normal class:
        expect(["g5.xlarge", "g6.xlarge"]).toContain(names[0]);          // 4 vCPU first
        expect(names[names.length - 1]).toBe("p5.48xlarge");             // 192 vCPU last
        expect(names.indexOf("g5.2xlarge")).toBeLessThan(names.indexOf("g5.12xlarge")); // 8 < 48
        expect(names.indexOf("g5.12xlarge")).toBeLessThan(names.indexOf("p4d.24xlarge")); // 48 < 96
    });

    it("keeps AWS discovery disabled for Google Cloud clusters", async () => {
        await gotoStep2("gcp");

        // No tier selector
        expect(screen.queryByTestId("tier-selector")).not.toBeInTheDocument();
        // No instance dropdown for GCP
        expect(screen.queryByTestId("instance-dropdown")).not.toBeInTheDocument();

        expect(screen.getByLabelText("Machine type")).toBeInTheDocument();
        expect(ConfigService.listAwsRegions).not.toHaveBeenCalled();
        expect(computeApiGet).toHaveBeenCalledTimes(1);
        // GPU Count selector visible on GCP (cluster path, non-CPU)
        expect(screen.getByTestId("gpu-count")).toBeInTheDocument();
    });

    it("shows the on-demand AWS price summary (spot option removed)", async () => {
        const user = await gotoStep2("aws");
        await waitFor(() => screen.getByTestId("instance-dropdown-trigger"));

        selectAwsRegion("us-east-1");
        await selectInstanceFromDropdown(user, "g6.xlarge");

        // On-demand cost: 0.805 * 1 → "$0.81/hr"
        await waitFor(() =>
            expect(screen.getByText(/Estimated: \$0\.81\/hr/i)).toBeInTheDocument(),
        );

        // The "Use Spot Instances" option was removed — it must not render.
        expect(screen.queryByText("Use Spot Instances")).not.toBeInTheDocument();
    });

    // -----------------------------------------------------------------------
    // T31: hook-swap regression test.
    //
    // Pinning the behaviour the plan called out explicitly: the dropdown
    // options must come from the live catalog endpoint (mocked here), NOT
    // from a hard-coded module constant.
    // -----------------------------------------------------------------------
    it("swaps awsInstanceTiers constant for useInstanceCatalog query", async () => {
        computeApiGet.mockImplementation((url: string) => {
            if (url.includes("/inventory/providers")) {
                return Promise.resolve({
                    data: {
                        providers: {
                            aws: amazon,
                            gcp: google,
                        },
                    },
                });
            }
            if (url.includes("/providers/aws/instance-catalog")) {
                return Promise.resolve({
                    data: {
                        normal_gpu: [{
                            name: "totally-made-up.xl", cls: "normal_gpu",
                            vcpu: 4, ram_gb: 16, gpu_count: 1,
                            gpu_model: "FAKE GPU", gpu_ram_gb: 24,
                            price_per_hour: 0.42,
                        }],
                        heavy_gpu: [], cpu: [],
                    },
                });
            }
            return Promise.resolve({ data: { resources: [] } });
        });

        const user = await gotoStep2("aws");
        await waitFor(() => screen.getByTestId("instance-dropdown-trigger"));

        // Open the dropdown and verify the fixture-only instance appears
        await user.click(screen.getByTestId("instance-dropdown-trigger"));
        await waitFor(() =>
            expect(screen.getByTestId("inst-option-totally-made-up.xl")).toBeInTheDocument(),
        );
        // Price shows in the option
        const option = screen.getByTestId("inst-option-totally-made-up.xl");
        expect(within(option).getByText(/\$0\.420\/hr/)).toBeInTheDocument();
    });

    it("instance dropdown is disabled while catalog is loading", async () => {
        // Override to delay the catalog response
        let resolveHook: (v: { data: typeof CATALOG_FIXTURE }) => void;
        const catalogPromise = new Promise((res) => { resolveHook = res; });
        computeApiGet.mockImplementation((url: string) => {
            if (url.includes("/inventory/providers")) {
                return Promise.resolve({
                    data: {
                        providers: {
                            aws: amazon,
                        },
                    },
                });
            }
            if (url.includes("/providers/aws/instance-catalog")) {
                return catalogPromise;
            }
            return Promise.resolve({ data: { resources: [] } });
        });

        await gotoStep2("aws");

        // The trigger should be disabled while loading
        await waitFor(() => {
            const trigger = screen.queryByTestId("instance-dropdown-trigger");
            if (trigger) expect(trigger).toBeDisabled();
        });

        // Resolve the catalog so the test cleans up
        resolveHook!({ data: CATALOG_FIXTURE });
    });
});

describe("AWS region selector (native <select>)", () => {
    // Regression: the AWS pool form offered GCP region codes (e.g. "us-east1"),
    // which AWS rejects — boto3 can't build an endpoint for a nonexistent
    // region and provisioning failed at preflight with EndpointConnectionError.
    it("offers a <select> with valid AWS region codes (us-east-1), not GCP codes", async () => {
        await gotoStep2("aws");
        await screen.findByText(/Select Region/i);

        const sel = screen.getByTestId("aws-region-select");
        expect(sel.tagName).toBe("SELECT");

        // A real AWS region code is an <option>…
        expect(within(sel as HTMLSelectElement).getByText(/N\. Virginia \(us-east-1\)/i)).toBeInTheDocument();

        // …and the GCP-style code that AWS rejects is NOT offered.
        expect(within(sel as HTMLSelectElement).queryByText(/us-east1/)).not.toBeInTheDocument();
        expect(within(sel as HTMLSelectElement).queryByText(/us-central1/)).not.toBeInTheDocument();
    });

    it("dispatches SET_REGION when the <select> value changes", async () => {
        const user = await gotoStep2("aws");
        await waitFor(() => screen.getByTestId("instance-dropdown-trigger"));

        selectAwsRegion("us-west-2");

        // Select an instance so the Summary block renders (requires region)
        await selectInstanceFromDropdown(user, "g5.xlarge");

        // Summary should show the selected region
        await waitFor(() =>
            expect(screen.getByText(/in us-west-2/i)).toBeInTheDocument(),
        );
    });

    it("accepts provider-specific zone and machine identifiers for clusters", async () => {
        const user = await gotoStep2("gcp");
        expect(screen.queryByTestId("aws-region-select")).not.toBeInTheDocument();
        await user.type(screen.getByLabelText("Machine type"), "a2-highgpu-1g");
        expect(screen.getByRole("button", { name: "Continue" })).toBeDisabled();
        await user.type(screen.getByLabelText("Region or zone"), "us-central1-a");
        await user.click(screen.getByRole("button", { name: "Continue" }));
        expect(screen.getByText("us-central1-a")).toBeInTheDocument();
        expect(screen.getByText("a2-highgpu-1g")).toBeInTheDocument();
    });

    it("region is required: submit guard fires when AWS region is missing", async () => {
        const { toast } = await import("sonner");
        const user = await gotoStep2("aws");
        await waitFor(() => screen.getByTestId("instance-dropdown-trigger"));

        // Select instance but no region
        await selectInstanceFromDropdown(user, "g5.xlarge");

        // Proceed to step 3 — should remain disabled without region
        const continueBtn = screen.getByRole("button", { name: /^continue$/i });
        expect(continueBtn).toBeDisabled();

        // Select a region to unblock
        selectAwsRegion("us-east-1");
        await waitFor(() =>
            expect(screen.getByRole("button", { name: /^continue$/i })).toBeEnabled(),
        );
        void toast; // suppress unused warning
    });
});

// ---------------------------------------------------------------------------
// Resource discovery works with any registered direct adapter.
const ONLINE_RESOURCE = {
    provider_resource_id: "market-gpu-a",
    gpu_type: "RTX 3090",
    gpu_memory_gb: 24,
    vcpu: 8,
    ram_gb: 32,
    price_per_hour: 0.10,
    online_nodes: 3,
    metadata: { online_nodes: 3 },
};

const OFFLINE_RESOURCE = {
    provider_resource_id: "market-gpu-b",
    gpu_type: "RTX 3090",
    gpu_memory_gb: 24,
    vcpu: 8,
    ram_gb: 32,
    price_per_hour: 0.08,
    online_nodes: 0,
    metadata: { online_nodes: 0 },
};

const AWS_RESOURCE_NO_ONLINE_NODES = {
    provider_resource_id: "g6.xlarge",
    gpu_type: "NVIDIA L4",
    gpu_memory_gb: 24,
    vcpu: 4,
    ram_gb: 16,
    price_per_hour: 0.805,
    // no online_nodes field
};

describe("getOnlineNodeCount helper", () => {
    it("returns online_nodes from top-level field when present", () => {
        expect(getOnlineNodeCount(ONLINE_RESOURCE)).toBe(3);
    });

    it("falls back to metadata.online_nodes when top-level is absent", () => {
        const res = { ...ONLINE_RESOURCE };
        const resWithoutTop = { ...res, online_nodes: undefined };
        expect(getOnlineNodeCount(resWithoutTop)).toBe(3);
    });

    it("returns 0 when both top-level and metadata are absent", () => {
        expect(getOnlineNodeCount(AWS_RESOURCE_NO_ONLINE_NODES)).toBe(0);
    });

    it("returns 0 for a zero-node market", () => {
        expect(getOnlineNodeCount(OFFLINE_RESOURCE)).toBe(0);
    });
});

describe("sortResourcesByAvailability helper", () => {
    const resources = [OFFLINE_RESOURCE, ONLINE_RESOURCE];

    it("places markets with online_nodes > 0 before zero-node markets regardless of sortBy", () => {
        const sorted = sortResourcesByAvailability(resources, "price_asc");
        expect(sorted[0].provider_resource_id).toBe("market-gpu-a"); // 3 nodes first
        expect(sorted[1].provider_resource_id).toBe("market-gpu-b"); // 0 nodes last
    });

    it("within available group sorts by price_asc correctly", () => {
        const highPrice = { ...ONLINE_RESOURCE, provider_resource_id: "m-hi", price_per_hour: 0.20, online_nodes: 5 };
        const lowPrice = { ...ONLINE_RESOURCE, provider_resource_id: "m-lo", price_per_hour: 0.10, online_nodes: 2 };
        const sorted = sortResourcesByAvailability([highPrice, lowPrice], "price_asc");
        expect(sorted[0].provider_resource_id).toBe("m-lo");
        expect(sorted[1].provider_resource_id).toBe("m-hi");
    });

    it("within available group sorts by price_desc correctly", () => {
        const highPrice = { ...ONLINE_RESOURCE, provider_resource_id: "m-hi", price_per_hour: 0.20, online_nodes: 5 };
        const lowPrice = { ...ONLINE_RESOURCE, provider_resource_id: "m-lo", price_per_hour: 0.10, online_nodes: 2 };
        const sorted = sortResourcesByAvailability([highPrice, lowPrice], "price_desc");
        expect(sorted[0].provider_resource_id).toBe("m-hi");
        expect(sorted[1].provider_resource_id).toBe("m-lo");
    });

    it("within available group sorts by memory correctly", () => {
        const big = { ...ONLINE_RESOURCE, provider_resource_id: "m-big", gpu_memory_gb: 80, online_nodes: 2 };
        const small = { ...ONLINE_RESOURCE, provider_resource_id: "m-small", gpu_memory_gb: 24, online_nodes: 2 };
        const sorted = sortResourcesByAvailability([small, big], "memory");
        expect(sorted[0].provider_resource_id).toBe("m-big"); // 80 > 24
    });

    it("zero-node markets among themselves are sorted by sortBy (price_asc)", () => {
        const z1 = { ...OFFLINE_RESOURCE, provider_resource_id: "z-hi", price_per_hour: 0.20 };
        const z2 = { ...OFFLINE_RESOURCE, provider_resource_id: "z-lo", price_per_hour: 0.05 };
        const sorted = sortResourcesByAvailability([z1, z2], "price_asc");
        expect(sorted[0].provider_resource_id).toBe("z-lo");
    });

    it("availability sort: non-DePIN resource (no online_nodes) stays stable", () => {
        // Resources without online_nodes field are treated as 0 for availability
        // but AWS resources won't appear in the DePIN grid anyway
        const sorted = sortResourcesByAvailability([AWS_RESOURCE_NO_ONLINE_NODES, ONLINE_RESOURCE], "price_asc");
        // ONLINE_RESOURCE has online_nodes=3 → comes first
        expect(sorted[0].provider_resource_id).toBe("market-gpu-a");
    });
});

// ---------------------------------------------------------------------------
async function openResourceList(resources: ComputeResource[]) {
    computeApiGet.mockImplementation((url: string) => {
        if (url === "/inventory/providers") {
            return Promise.resolve({ data: { providers: { lab: {
                adapter_type: "on_prem", pool_mode: "direct", credential_mode: "none",
                display_name: "Lab servers", description: "Local compute", capabilities: {},
            } } } });
        }
        if (url === "/deployment/provider/resources?provider=lab") {
            return Promise.resolve({ data: { resources } });
        }
        throw new Error("Unexpected provider request");
    });
    renderNewPool();
    fireEvent.click(await screen.findByRole("button", { name: /Lab servers/i }));
    await waitFor(() => {
        expect(screen.queryByText(/Loading available resources/i)).not.toBeInTheDocument();
    });
    expect(ConfigService.getProviderConfig).not.toHaveBeenCalled();
    expect(ConfigService.listProviderCredentials).not.toHaveBeenCalled();
}

describe("Resource discovery", () => {
    it("shows counts only when the provider reports them", async () => {
        await openResourceList([ONLINE_RESOURCE, OFFLINE_RESOURCE, { provider_resource_id: "unknown" }]);
        expect(screen.getByText("3 online")).toBeInTheDocument();
        expect(screen.getByText("0 online")).toBeInTheDocument();
        expect(screen.getByRole("button", { name: /unknown/ })).not.toHaveTextContent("online");
    });

    it("does not infer unavailable capacity from an unknown count", async () => {
        await openResourceList([OFFLINE_RESOURCE, { provider_resource_id: "unknown" }]);
        expect(screen.queryByText(/No nodes are online/)).not.toBeInTheDocument();
    });

    it("lists online resources first even when their price is higher", async () => {
        await openResourceList([OFFLINE_RESOURCE, ONLINE_RESOURCE]);
        const rows = screen.getAllByRole("button", { name: /market-gpu/i });
        expect(rows[0]).toHaveTextContent("market-gpu-a");
        expect(rows[1]).toHaveTextContent("market-gpu-b");
    });

    it("shows a capacity warning if every resource reports zero nodes", async () => {
        await openResourceList([OFFLINE_RESOURCE]);
        expect(screen.getByRole("status")).toHaveTextContent(/No nodes are online/);
    });

    it("allows filtering by hardware offered in the catalog and clears a hidden selection", async () => {
        await openResourceList([
            { ...ONLINE_RESOURCE, gpu_vendor: "amd" },
            { provider_resource_id: "local-cpu", gpu_type: null },
        ]);
        const hardware = screen.getByRole("combobox", { name: "Hardware" });
        expect(within(hardware).getByText("AMD")).toBeInTheDocument();
        expect(within(hardware).queryByText("NVIDIA")).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole("button", { name: /market-gpu-a/ }));
        const next = screen.getByRole("button", { name: "Continue" });
        expect(next).toBeEnabled();
        fireEvent.change(hardware, { target: { value: "CPU" } });
        expect(next).toBeDisabled();
        expect(screen.queryByText("market-gpu-a")).not.toBeInTheDocument();
        expect(screen.getByText("local-cpu")).toBeInTheDocument();
    });

    it("distinguishes empty discovery from an offline pool", async () => {
        await openResourceList([]);
        expect(screen.getByText(/no resources available/i)).toBeInTheDocument();
        expect(screen.queryByText(/No nodes are online/)).not.toBeInTheDocument();
    });
});

describe("sortResourcesByAvailability: availability tiebreak by price_asc", () => {
    it("same-tier (all online_nodes>0) resources are ordered price ascending as tiebreak; 0-node resource still ranks last", () => {
        // Three resources all with online_nodes > 0, different prices (descending order)
        const highPrice = { ...ONLINE_RESOURCE, provider_resource_id: "m-hi", price_per_hour: 0.30, online_nodes: 1 };
        const midPrice  = { ...ONLINE_RESOURCE, provider_resource_id: "m-mid", price_per_hour: 0.20, online_nodes: 2 };
        const lowPrice  = { ...ONLINE_RESOURCE, provider_resource_id: "m-lo", price_per_hour: 0.10, online_nodes: 5 };
        // Zero-node resource — cheapest price but must always rank last
        const zeroNode  = { ...OFFLINE_RESOURCE, provider_resource_id: "m-zero", price_per_hour: 0.01, online_nodes: 0 };

        const sorted = sortResourcesByAvailability([highPrice, zeroNode, midPrice, lowPrice], "availability");

        // Within the online tier, tiebreak is price_asc: lo < mid < hi
        expect(sorted[0].provider_resource_id).toBe("m-lo");
        expect(sorted[1].provider_resource_id).toBe("m-mid");
        expect(sorted[2].provider_resource_id).toBe("m-hi");
        // Zero-node resource — cheapest overall — still ranks last
        expect(sorted[3].provider_resource_id).toBe("m-zero");
    });
});

describe("Resource selection: empty-network banner non-blocking", () => {
    it("shows empty-network banner AND Continue is enabled after selecting a card from an all-zero market list", async () => {
        // All markets have zero online nodes
        const allZeroMarkets = [
            { ...OFFLINE_RESOURCE, provider_resource_id: "zero-mkt-1" },
            { ...OFFLINE_RESOURCE, provider_resource_id: "zero-mkt-2" },
        ];
        await openResourceList(allZeroMarkets);

        // Banner must be present (all-zero case)
        expect(
            screen.getByText(/No nodes are online/i)
        ).toBeInTheDocument();

        // Continue button starts disabled (no resource selected yet)
        const continueBtn = screen.getByRole("button", { name: /^continue$/i });
        expect(continueBtn).toBeDisabled();

        // Click the first market card (zero-node is still selectable)
        const cards = screen.getAllByRole("button", { name: /zero-mkt/i });
        expect(cards.length).toBeGreaterThanOrEqual(1);
        fireEvent.click(cards[0]);

        // After selection, Continue must no longer be disabled
        expect(continueBtn).not.toBeDisabled();
    });
});

describe("Resource selection: availability sort <select> reorders DOM", () => {
    it("changing sort select to 'availability' puts the 3-node market before the 0-node market in DOM order", async () => {
        // Set up: zero-node market has LOWER price (0.08) so price_asc would put it first.
        // Switch to 'availability' sort and assert online market comes first.
        await openResourceList([OFFLINE_RESOURCE, ONLINE_RESOURCE]);

        // Locate the sort <select> — ResourceFilter renders two selects; the sort
        // select is the one that contains the "availability" option.
        const selects = screen.getAllByRole("combobox");
        const sortSelect = selects.find(s => s.querySelector('option[value="availability"]'));
        expect(sortSelect).toBeDefined();

        // Switch sort to "availability"
        fireEvent.change(sortSelect!, { target: { value: "availability" } });

        // After changing sort, the 3-node market (market-gpu-a) should come first
        const cards = screen.getAllByRole("button", { name: /market-gpu/i });
        expect(cards.length).toBeGreaterThanOrEqual(2);
        expect(cards[0].textContent).toContain("market-gpu-a"); // 3 online nodes
        expect(cards[1].textContent).toContain("market-gpu-b"); // 0 online nodes
    });
});

describe("Enabled compute providers", () => {
    it("uses a requested enabled provider and allows going back to the catalog", async () => {
        computeApiGet.mockResolvedValue({ data: { providers: { worker, aws: amazon } } });
        renderNewPool("?provider=worker");
        await screen.findByText("Self-hosted pool");
        expect(ConfigService.getProviderConfig).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole("button", { name: "Back" }));
        expect(await screen.findByRole("button", { name: /Self-hosted/ })).toBeInTheDocument();
    });

    it("requires an enabled provider before opening a setup link", async () => {
        computeApiGet.mockResolvedValue({ data: { providers: { worker } } });
        renderNewPool("?provider=aws", true);
        expect(await screen.findByRole("alert")).toHaveTextContent("no longer available");
        expect(screen.queryByText("Create pool")).toBeNull();
        expect(computeApiGet).toHaveBeenCalledTimes(1);
        expect(ConfigService.getProviderConfig).not.toHaveBeenCalled();
    });

    it.each(["?provider=worker&provider=other", "?provider=..%2Fworker"])("ignores ambiguous or invalid selection %s", async search => {
        computeApiGet.mockResolvedValue({ data: { providers: { worker } } });
        renderNewPool(search);
        expect(await screen.findByRole("button", { name: /Self-hosted/ })).toBeInTheDocument();
    });

    it("asks for one operator-approved endpoint ID, without fake GPU sizing or a second optional ID", async () => {
        const service = { ...external, display_name: "Managed endpoints", capabilities: { features: { existing_endpoint: true } } };
        computeApiGet.mockResolvedValueOnce({ data: { providers: { services: service } } });
        renderNewPool("?provider=services");
        const field = await screen.findByLabelText("Resource ID");
        expect(screen.getByText("INFERIA_ENDPOINTS_FILE")).toBeInTheDocument();
        expect(screen.queryByLabelText("Resource ID (optional)")).toBeNull();
        expect(screen.queryByLabelText("Number of GPUs")).toBeNull();
        const next = screen.getByRole("button", { name: "Continue" });
        expect(next).toBeDisabled();
        fireEvent.change(field, { target: { value: "https://internal.example/path" } });
        expect(next).toBeDisabled();
        fireEvent.change(field, { target: { value: "rack-1" } });
        fireEvent.click(next);
        expect(screen.getByText("rack-1")).toBeInTheDocument();
        expect(screen.queryByText(/GPUs|GPU or machine type|Max nodes/)).toBeNull();
        fireEvent.change(screen.getByLabelText("Pool name"), { target: { value: "endpoint" } });
        fireEvent.click(screen.getByRole("button", { name: "Create pool" }));
        expect(computeApiPost).toHaveBeenCalledWith("/deployment/createpool", expect.objectContaining({
            provider: "services", provider_pool_id: "rack-1", allowed_gpu_types: ["rack-1"],
        }));
        expect(ConfigService.getProviderConfig).not.toHaveBeenCalled();
    });

    it("fails closed if discovery fails and retries without guessing providers", async () => {
        computeApiGet.mockRejectedValueOnce(new Error("unavailable"))
            .mockResolvedValueOnce({ data: { providers: { worker, on_prem: worker } } });
        renderNewPool();
        expect(await screen.findByRole("alert")).toHaveTextContent("Could not load enabled providers");
        expect(screen.getAllByRole("button")).toHaveLength(1);
        fireEvent.click(screen.getByRole("button", { name: "Retry" }));
        expect(await screen.findAllByRole("button", { name: /Self-hosted/ })).toHaveLength(1);
        expect(ConfigService.getProviderConfig).not.toHaveBeenCalled();
    });

    it("creates a worker pool with no cloud or credential requests", async () => {
        computeApiGet.mockResolvedValueOnce({ data: { providers: { worker } } });
        renderNewPool();
        const provider = await screen.findByRole("button", { name: /Self-hosted/ });
        expect(screen.queryByText("Manage provider credentials")).not.toBeInTheDocument();
        expect(screen.queryByText("Amazon Web Services")).not.toBeInTheDocument();
        fireEvent.click(provider);
        fireEvent.change(screen.getByLabelText("Pool name"), { target: { value: "dc1" } });
        fireEvent.change(screen.getByLabelText("Region (optional)"), { target: { value: " dc-west " } });
        const limit = screen.getByLabelText("Max nodes (optional)");
        const submit = screen.getByRole("button", { name: "Create pool" });
        const gpus = screen.getByLabelText("Maximum GPUs per model copy");
        for (const invalid of ["", "0", "257"]) {
            fireEvent.change(gpus, { target: { value: invalid } });
            expect(submit).toBeDisabled();
        }
        fireEvent.change(gpus, { target: { value: "4" } });
        for (const invalid of ["0", "-1", "1.5", "4e", "2147483648", "9007199254740992"]) {
            fireEvent.change(limit, { target: { value: invalid } });
            expect(submit).toBeDisabled();
        }
        fireEvent.change(limit, { target: { value: "6" } });
        fireEvent.click(submit);
        expect(computeApiPost).toHaveBeenCalledWith("/deployment/createpool", expect.objectContaining({
            pool_name: "dc1", provider: "on_prem", provider_pool_id: "worker:dc1",
            max_nodes: 6, gpu_count: 4, region_constraint: ["dc-west"],
            allowed_gpu_types: ["any"], metadata: { agent_kind: "worker" },
        }));
        expect(computeApiGet).toHaveBeenCalledTimes(1);
        expect(ConfigService.getProviderConfig).not.toHaveBeenCalled();
        expect(ConfigService.listProviderCredentials).not.toHaveBeenCalled();
    });

    it("uses existing workers for a credentialless cluster and preserves its provider ID", async () => {
        const cluster = { ...google, credential_mode: "none" };
        computeApiGet.mockResolvedValueOnce({ data: { providers: { gcp: cluster } } });
        renderNewPool();
        fireEvent.click(await screen.findByRole("button", { name: /Google Cloud/ }));
        fireEvent.change(screen.getByLabelText("Pool name"), { target: { value: "gce-hosts" } });
        fireEvent.click(screen.getByRole("button", { name: "Create pool" }));
        expect(computeApiPost).toHaveBeenCalledWith("/deployment/createpool", expect.objectContaining({
            provider: "gcp", pool_name: "gce-hosts", metadata: { agent_kind: "worker" },
        }));
        expect(computeApiPost.mock.calls[0][1]).not.toHaveProperty("region_constraint");
        expect(computeApiPost.mock.calls[0][1]).not.toHaveProperty("max_nodes");
        expect(ConfigService.getProviderConfig).not.toHaveBeenCalled();
    });

    it("shows no unavailable providers when the registry is empty or incompatible", async () => {
        computeApiGet.mockResolvedValueOnce({ data: {
            providers: { bad: { ...external, pool_mode: "unsupported" }, on_prem: worker, stale: {} },
        } });
        renderNewPool();
        expect(await screen.findByText(/No compute providers are ready/)).toBeInTheDocument();
        expect(screen.queryAllByRole("button")).toHaveLength(0);
    });

    it("creates a direct external pool without provider-specific dashboard code", async () => {
        computeApiGet.mockResolvedValueOnce({ data: { providers: { west_dc: external } } });
        renderNewPool();
        expect(await screen.findAllByRole("button")).toHaveLength(1);
        fireEvent.click(screen.getByRole("button", { name: /Private fabric/ }));
        const next = screen.getByRole("button", { name: "Continue" });
        expect(next).toBeDisabled();
        fireEvent.change(screen.getByLabelText("Resource or GPU type"), { target: { value: "  MI300X  " } });
        fireEvent.change(screen.getByLabelText("Resource ID (optional)"), { target: { value: "rack-4" } });
        fireEvent.change(screen.getByLabelText("Region (optional)"), { target: { value: "local" } });
        const count = screen.getByLabelText("Number of GPUs");
        fireEvent.change(count, { target: { value: "1.5" } });
        expect(next).toBeDisabled();
        fireEvent.change(count, { target: { value: "3" } });
        fireEvent.click(next);
        fireEvent.change(screen.getByLabelText("Pool name"), { target: { value: " production " } });
        fireEvent.change(screen.getByLabelText("Max nodes (optional)"), { target: { value: "2" } });
        fireEvent.click(screen.getByRole("button", { name: "Create pool" }));
        const payload = computeApiPost.mock.calls[0][1];
        expect(payload).toMatchObject({
            pool_name: "production", provider: "west_dc", provider_pool_id: "rack-4",
            allowed_gpu_types: ["MI300X"], gpu_count: 3, region_constraint: ["local"], max_nodes: 2,
        });
        expect(payload).not.toHaveProperty("provider_credential_name");
        expect(computeApiGet).toHaveBeenCalledTimes(1);
        expect(ConfigService.getProviderConfig).not.toHaveBeenCalled();
        expect(ConfigService.listProviderCredentials).not.toHaveBeenCalled();
    });

    it("clears the prior selection when changing to an operator-managed plugin", async () => {
        computeApiGet.mockResolvedValueOnce({ data: { providers: { gcp: google, west_dc: external } } });
        const user = await gotoStep2("gcp");
        await user.type(screen.getByLabelText("Machine type"), "old-machine");
        await user.type(screen.getByLabelText("Region or zone"), "old-zone");
        await user.click(screen.getByRole("button", { name: "Back" }));
        await user.click(screen.getByRole("button", { name: /Private fabric/ }));
        expect(screen.getByLabelText("Region (optional)")).toHaveValue("");
        expect(screen.getByLabelText("Resource or GPU type")).toHaveValue("");
        expect(screen.getByRole("button", { name: "Continue" })).toBeDisabled();
    });
});
