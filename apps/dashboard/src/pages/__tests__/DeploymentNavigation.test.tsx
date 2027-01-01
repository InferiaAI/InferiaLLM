import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setToken } from "@/lib/tokenStore";
import DashboardLayout from "@/layouts/DashboardLayout";
import DeploymentDetail from "../DeploymentDetail";
import Sandbox from "../Sandbox";

const get = vi.hoisted(() => vi.fn());
let isSuperadmin = false;
let canUpdate = false;
let identity = { user_id: "operator", org_id: "org" };
vi.mock("@/lib/api", () => ({
  computeApi: { get }, managementApi: { get }, api: { get }, INFERENCE_URL: "/inf",
}));
vi.mock("@/context/AuthContext", () => ({
  useAuth: () => ({
    user: { ...identity, email: "operator@example.org", totp_enabled: true },
    isSuperadmin,
    hasPermission: (permission: string) => ["deployment:list", "model:list"].includes(permission) ||
      (permission === "deployment:update" && canUpdate),
  }),
}));
vi.mock("@/hooks/useExtensionPages", () => ({ useExtensionPages: () => ({ pages: [] }) }));
vi.mock("@/hooks/useTheme", () => ({ useTheme: () => ({ theme: "light" }) }));
vi.mock("@/components/sandbox/ChatInterface", () => ({
  ChatInterface: ({ deployment }: { deployment: { id: string } }) => <div>Chat for {deployment.id}</div>,
}));

const deployment = {
  deployment_id: "second", state: "READY", pool_provider: "managed", engine: "vllm",
  model_name: "Customer support", replicas: 4, inference_model: "internal/model-7b",
};
const first = { ...deployment, deployment_id: "first", model_name: "First model" };

function renderRoute(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/dashboard" element={<DashboardLayout />} />
          <Route path="/dashboard/deployments/:id" element={<DeploymentDetail />} />
          <Route path="/dashboard/sandbox" element={<Sandbox />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  setToken(null);
  vi.unstubAllGlobals();
});

beforeEach(() => {
  isSuperadmin = false;
  canUpdate = false;
  identity = { user_id: "operator", org_id: "org" };
  sessionStorage.clear();
  setToken("sandbox-token");
  get.mockReset().mockImplementation(async (path: string) => {
    if (path === "/deployment/deployments") return { data: { deployments: [first, deployment] } };
    if (path === "/deployment/pool/pool") return { data: { pool_name: "Managed pool" } };
    if (path === "/deployment/status/first") return { data: first };
    if (path === "/deployment/status/second") return { data: deployment };
    if (path === "/inventory/providers") return { data: { providers: { managed: {
      display_name: "Managed endpoints", description: "Attach a service", adapter_type: "cloud",
      credential_mode: "operator", pool_mode: "direct", capabilities: { supports_log_streaming: false },
    } } } };
    throw new Error("Unexpected request " + path);
  });
});

describe("deployment navigation", () => {
  it("keeps build tools out of Monitor when the user cannot see Overview", () => {
    renderRoute("/dashboard");
    const build = within(screen.getByRole("navigation", { name: "Build navigation" }));
    expect(build.getByRole("link", { name: "Sandbox" })).toHaveAttribute("href", "/dashboard/sandbox");
    const monitor = within(screen.getByRole("navigation", { name: "Primary navigation" }));
    expect(monitor.queryByRole("link", { name: "Overview" })).not.toBeInTheDocument();
    expect(monitor.queryByRole("link", { name: "Sandbox" })).not.toBeInTheDocument();
  });

  it("hides the shared model cache from regular users with model list permission", () => {
    renderRoute("/dashboard");
    expect(screen.queryByRole("link", { name: /model cache/i })).not.toBeInTheDocument();
  });

  it("puts setup and distribution first and internal tools last for a superadmin", () => {
    isSuperadmin = true;
    renderRoute("/dashboard");
    const internal = screen.getByRole("navigation", { name: "Internal navigation" });
    expect(screen.getAllByRole("navigation").at(-1)).toBe(internal);
    expect(within(internal).getByRole("link", { name: "Model cache" })).toHaveAttribute("href", "/dashboard/models");
    expect(within(internal).getByRole("link", { name: "Capacity planner" })).toHaveAttribute("href", "/dashboard/capacity");
    const workspace = within(screen.getByRole("navigation", { name: "Primary navigation" }));
    expect(workspace.getAllByRole("link").map(link => link.textContent)).toEqual(["Compute pools", "Deployments", "Usage", "Distribution"]);
    expect(workspace.queryByRole("link", { name: /models|cache/i })).not.toBeInTheDocument();
  });

  it("keeps the menu accessible on small screens and closes it with Escape", () => {
    renderRoute("/dashboard");
    const button = screen.getByRole("button", { name: "Open navigation menu" });
    expect(button).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(button);
    expect(button).toHaveAttribute("aria-expanded", "true");
    fireEvent.keyDown(window, { key: "Escape" });
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("link", { name: "Distribution" })).not.toBeInTheDocument();
  });

  it("retries a status failure without falling back to partial deployment rows", async () => {
    get.mockRejectedValueOnce({ response: { status: 503 } });
    renderRoute("/dashboard/deployments/second");
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load deployment status");
    expect(get).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("Configuration")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("heading", { name: "Customer support" })).toBeInTheDocument();
  });

  it("reports a missing deployment only on 404", async () => {
    get.mockRejectedValueOnce({ response: { status: 404 } });
    renderRoute("/dashboard/deployments/second");
    expect(await screen.findByRole("alert")).toHaveTextContent("Deployment not found");
    expect(get).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("Retry")).not.toBeInTheDocument();
  });

  it("rejects an unexpected deployment ID in a status response", async () => {
    get.mockResolvedValueOnce({ data: first });
    renderRoute("/dashboard/deployments/second");
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load deployment status");
    expect(screen.queryByText("First model")).not.toBeInTheDocument();
  });

  it.each(["terminal", "config", "metrics"])("keeps external endpoints out of the worker %s tab even on a deep link", async (tab) => {
    get.mockResolvedValueOnce({ data: {
      ...deployment, pool_provider: null, pool_id: "", engine: "openai", configuration: { workload_type: "external" },
    } });
    renderRoute("/dashboard/deployments/second?tab=" + tab);
    expect(await screen.findByText("External endpoint")).toBeInTheDocument();
    expect(screen.getByText("Enabled")).toBeInTheDocument();
    expect(screen.getByText(/server owner manages GPUs and scaling/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open in Sandbox" })).toBeInTheDocument();
    expect(screen.queryByText(/^(Replicas|Engine|READY|Running|Metrics|Configuration|Disable)$/i)).not.toBeInTheDocument();
    expect(screen.queryByText("Terminal Logs")).not.toBeInTheDocument();
    expect(get).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["RUNNING", "Enabled", "Disable", /server keeps running and charges may continue/],
    ["STOPPED", "Disabled", "Enable", /forward requests to the external server again/],
  ] as const)("describes endpoint access for %s", async (state, label, action, explanation) => {
    canUpdate = true;
    get.mockResolvedValueOnce({ data: {
      ...deployment, state, pool_provider: null, configuration: { workload_type: "external" },
    } });
    renderRoute("/dashboard/deployments/second");
    expect(await screen.findByText(label)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: action }));
    expect(screen.getByText(explanation)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByText(explanation)).not.toBeInTheDocument();
  });

  it("keeps terminal logs available for worker deployments", async () => {
    get.mockImplementation(async (path: string) => {
      if (path === "/deployment/status/second") return { data: { ...deployment, pool_id: "pool", pool_provider: "on_prem" } };
      if (path === "/deployment/pool/pool") return { data: { pool_name: "Workers" } };
      if (path === "/inventory/providers") return { data: { providers: { worker: {
        display_name: "Worker", description: "Registered host", adapter_type: "on_prem",
        credential_mode: "none", pool_mode: "worker", capabilities: { supports_log_streaming: true },
      } } } };
      throw new Error("Unexpected request " + path);
    });
    renderRoute("/dashboard/deployments/second");
    expect(await screen.findByRole("button", { name: "Terminal Logs" })).toBeInTheDocument();
  });

  it("does not present the saved replica count as the live count for autoscaled deployments", async () => {
    get.mockResolvedValueOnce({ data: { ...deployment, replicas: 1, auto_replica_enabled: true } });
    renderRoute("/dashboard/deployments/second");
    expect(await screen.findByText("Autoscaled")).toBeInTheDocument();
    expect(screen.queryByText("1")).not.toBeInTheDocument();
  });

  it("renders the registered provider and replica count, then opens that deployment in Sandbox", async () => {
    get.mockResolvedValueOnce({ data: { ...deployment, pool_id: "pool" } });
    renderRoute("/dashboard/deployments/second");
    expect(await screen.findByText("Managed endpoints")).toBeInTheDocument();
    expect(screen.getByText("4")).toBeInTheDocument();
    expect(screen.getByText("internal/model-7b")).toBeInTheDocument();
    expect(screen.queryByText("RollingUpdate")).not.toBeInTheDocument();
    expect(screen.queryByText("Terminal Logs")).not.toBeInTheDocument();
    expect(screen.getByText(location.origin + "/inf/v1/chat/completions")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: "Open in Sandbox" }));
    expect(await screen.findByText("Chat for second")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Completions" })).not.toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Deployment" })).toHaveValue("second");
  });

  it("exposes OCR for vision-compatible chat engines but keeps reranking in its own tool", async () => {
    const vision = { ...first, model_type: "inference", engine: "openai" };
    const rerank = { ...deployment, model_type: "rerank", engine: "vllm" };
    get.mockResolvedValueOnce({ data: { deployments: [vision, rerank] } })
      .mockResolvedValueOnce({ data: vision }).mockResolvedValueOnce({ data: rerank });
    renderRoute("/dashboard/sandbox");
    fireEvent.click(await screen.findByRole("button", { name: "Read text" }));
    expect(screen.getByLabelText("Image to read")).toBeInTheDocument();
    fireEvent.change(screen.getByRole("combobox", { name: "Deployment" }), { target: { value: "second" } });
    expect(await screen.findByRole("button", { name: "Rank documents" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Read text" })).toBeNull();
    expect(screen.queryByText("Chat for second")).toBeNull();
  });

  it("offers audio through Multi-model and keeps other Sandbox selections usable", async () => {
    const audio = { ...first, model_type: "audio_generation", engine: "speaches" };
    get.mockResolvedValueOnce({ data: { deployments: [audio, deployment] } })
      .mockResolvedValueOnce({ data: audio });
    renderRoute("/dashboard/sandbox?deployment=first");
    expect(await screen.findByRole("link", { name: "Open Multi-model" })).toHaveAttribute("href", "/dashboard/multi-model");
    expect(screen.queryByText("Chat for first")).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole("combobox", { name: "Deployment" }), { target: { value: "second" } });
    expect(await screen.findByText("Chat for second")).toBeInTheDocument();
  });

  it.each([
    ["image_generation", "images/generations"],
    ["inference", "chat/completions"],
  ])("uses the matching gateway route for an Omni %s deployment", async (type, route) => {
    const omni = { ...first, model_type: type, engine: "vllm-omni", deployment_id: "omni-" + type };
    get.mockResolvedValueOnce({ data: { deployments: [omni] } })
      .mockResolvedValueOnce({ data: omni });
    const request = vi.fn().mockResolvedValue(Response.json({
      data: [{ b64_json: "YQ==" }], choices: [{ message: { content: "Done" } }],
    }));
    vi.stubGlobal("fetch", request);
    renderRoute("/dashboard/sandbox");
    fireEvent.change(await screen.findByLabelText("Image prompt"), { target: { value: "sunrise" } });
    fireEvent.click(screen.getByRole("button", { name: "Generate" }));
    expect(request.mock.calls[0][0]).toBe("/inf/v1/" + route);
    const body = JSON.parse(request.mock.calls[0][1].body);
    if (type === "image_generation") {
      expect(body).toMatchObject({ prompt: "sunrise", size: "1024x1024", num_inference_steps: 50, true_cfg_scale: 4 });
      expect(body).not.toHaveProperty("height");
      expect(body).not.toHaveProperty("width");
      expect(await screen.findByRole("img", { name: "Generated" })).toBeInTheDocument();
    } else {
      expect(body.messages).toEqual([{ role: "user", content: "sunrise" }]);
      expect(await screen.findByText("Done")).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "Chat" }));
      expect(await screen.findByText("Chat for omni-inference")).toBeInTheDocument();
    }
  });

  it("rejects malformed embedding vectors without breaking the page", async () => {
    const model = { ...first, model_type: "embedding" };
    get.mockResolvedValueOnce({ data: { deployments: [model] } }).mockResolvedValueOnce({ data: model });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({ data: [{ embedding: ["invalid"] }] })));
    renderRoute("/dashboard/sandbox");
    fireEvent.change(await screen.findByLabelText("Text to embed"), { target: { value: "test" } });
    fireEvent.click(screen.getByRole("button", { name: "Compute embeddings" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("no valid embedding");
    expect(screen.queryByText("Embedding Vector")).toBeNull();
  });

  it("opens the exact linked embedding model beyond the first page", async () => {
    const id = "0bfc8e2b-eae7-45b3-8f22-d9e48b918dba";
    get.mockResolvedValueOnce({ data: { deployments: [first], total: 501 } })
      .mockResolvedValueOnce({ data: { ...deployment, deployment_id: id, engine: "openai", model_type: "embedding" } });
    renderRoute("/dashboard/sandbox?deployment=" + id);
    expect(await screen.findByRole("textbox", { name: "Text to embed" })).toBeInTheDocument();
    expect(get).toHaveBeenCalledWith("/deployment/status/" + id);
    expect(screen.getByRole("combobox", { name: "Deployment" })).toHaveValue(id);
    expect(screen.queryByText("Chat for first")).not.toBeInTheDocument();
  });

  it("isolates the same deployment's history across operators and organizations", async () => {
    const omni = { ...first, engine: "vllm-omni" };
    get.mockImplementation(async path => ({
      data: path === "/deployment/deployments" ? { deployments: [omni] } : omni,
    }));
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({ choices: [{ message: { content: "Done" } }] })));
    const page = renderRoute("/dashboard/sandbox");
    fireEvent.change(await screen.findByLabelText("Image prompt"), { target: { value: "Private text" } });
    fireEvent.click(screen.getByRole("button", { name: "Generate" }));
    await screen.findByText("Done");
    page.unmount();
    for (const account of [{ user_id: "other", org_id: "org" }, { user_id: "operator", org_id: "other" }]) {
      identity = account;
      const other = renderRoute("/dashboard/sandbox");
      await screen.findByLabelText("Image prompt");
      expect(screen.queryByText("Private text")).not.toBeInTheDocument();
      other.unmount();
    }
    identity = { user_id: "operator", org_id: "org" };
    renderRoute("/dashboard/sandbox");
    expect(await screen.findByText("Private text")).toBeInTheDocument();
  });

  it.each([
    ["embedding", "Text to embed", "Compute embeddings"],
    ["image_generation", "Image prompt", "Generate"],
  ])("cancels a pending %s request when leaving the deployment", async (model_type, field, action) => {
    const model = { ...first, model_type, engine: "vllm-omni" };
    get.mockResolvedValueOnce({ data: { deployments: [model, deployment] } }).mockResolvedValueOnce({ data: model });
    const request = vi.fn((_url: string, init: RequestInit) => new Promise<Response>((_, reject) => {
      init.signal?.addEventListener("abort", () => reject(init.signal?.reason));
    }));
    vi.stubGlobal("fetch", request);
    renderRoute("/dashboard/sandbox");
    fireEvent.change(await screen.findByLabelText(field), { target: { value: "test" } });
    fireEvent.click(screen.getByRole("button", { name: action }));
    const signal = request.mock.calls[0][1].signal;
    expect(signal?.aborted).toBe(false);
    fireEvent.change(screen.getByRole("combobox", { name: "Deployment" }), { target: { value: "second" } });
    await screen.findByText("Chat for second");
    expect(signal?.aborted).toBe(true);
  });

  it("never uses another deployment for a stopped link", async () => {
    const id = "bb246564-bf69-4387-ba48-d48aa64705d9";
    get.mockResolvedValueOnce({ data: { deployments: [first] } })
      .mockResolvedValueOnce({ data: { ...deployment, deployment_id: id, state: "STOPPED" } });
    renderRoute("/dashboard/sandbox?deployment=" + id);
    expect(await screen.findByText("This deployment is unavailable")).toBeInTheDocument();
    expect(screen.queryByText(/Chat for/)).not.toBeInTheDocument();
  });

  it("loads details for the first selection and waits for an explicit choice if a linked deployment disappeared", async () => {
    const page = renderRoute("/dashboard/sandbox");
    expect(await screen.findByText("Chat for first")).toBeInTheDocument();
    expect(get).toHaveBeenCalledWith("/deployment/status/first");
    page.unmount();
    renderRoute("/dashboard/sandbox?deployment=removed");
    expect(await screen.findByText("This deployment is unavailable")).toBeInTheDocument();
    expect(screen.queryByText("Chat for first")).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole("combobox", { name: "Deployment" }), { target: { value: "second" } });
    expect(await screen.findByText("Chat for second")).toBeInTheDocument();
  });

  it("offers a route to deployments instead of an impossible selection in an empty sandbox", async () => {
    get.mockResolvedValueOnce({ data: { deployments: [] } });
    renderRoute("/dashboard/sandbox");
    expect(await screen.findByRole("link", { name: "View deployments" })).toHaveAttribute("href", "/dashboard/deployments");
    expect(screen.queryByText("Model Info")).not.toBeInTheDocument();
  });
});
