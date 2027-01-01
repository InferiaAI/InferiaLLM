import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import NewDeployment from "../NewDeployment";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("@/context/AuthContext", () => ({ useAuth: () => ({ user: { org_id: "demo", user_id: "person" } }) }));
vi.mock("@/lib/api", () => ({ computeApi: api }));
vi.mock("sonner", () => ({ toast: { error: vi.fn(), success: vi.fn() } }));

const pool = { pool_id: "one", pool_name: "North", is_active: true, lifecycle_state: "running" };
const recipe = {
  id: "assistant", digest: "a".repeat(64), name: "Support assistant", model: "org/text", model_type: "inference",
  engine: "vllm", revision: "release-2026", replicas: 1, gpu_per_replica: 2, evidence: "Test report 106",
  settings: { max_model_len: 8192, gpu_memory_utilization: 0.8, enable_prefix_caching: true, autoscale_max_replicas: 4 },
};

function renderPage(query = "") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/dashboard/deployments/new" + query]}>
        <Routes>
          <Route path="/dashboard/deployments/new" element={<NewDeployment />} />
          <Route path="/dashboard/deployments" element={<p>Deployment list</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return client;
}

function enter(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

const button = (name: string) => screen.getByRole("button", { name });
const key = "API key (optional)";

beforeEach(() => {
  vi.resetAllMocks();
  api.get.mockImplementation(async (path, { params }) => {
    if (path === "/deployment/listPools/demo") return { data: {
      pools: params.offset ? [{ ...pool, pool_id: "two", pool_name: "South" }] : [
        pool, { ...pool, pool_id: "old", pool_name: "Inactive", is_active: false },
        { ...pool, pool_id: "failed", pool_name: "Broken", lifecycle_state: "failed" },
        { ...pool, pool_id: "disabled", pool_name: "Disabled provider", provider_enabled: false },
        { ...pool, pool_id: "stopped", pool_name: "Stopped", lifecycle_state: "STOPPED" },
      ],
      total: 51,
    } };
    if (path === "/deployment/recipes") return { data: { recipes: params.pool_id === "one" ? [recipe] : [] } };
    throw new Error("Unexpected request");
  });
  api.post.mockResolvedValue({ data: {} });
});

afterEach(() => vi.unstubAllGlobals());

async function selectRecipe() {
  await screen.findByText("North");
  enter("Compute pool", "one");
  await screen.findByText("Support assistant");
  enter("Approved recipe", "assistant");
}

describe("Approved pool recipes", () => {
  it("shows the approved configuration read-only and submits only identifiers and a valid slug", async () => {
    renderPage();
    await selectRecipe();
    expect(screen.queryByText("Inactive")).toBeNull();
    expect(screen.queryByText("Broken")).toBeNull();
    expect(screen.queryByText("Disabled provider")).toBeNull();
    expect(screen.queryByText("Stopped")).toBeNull();
    expect(api.get).toHaveBeenCalledTimes(2);
    expect(api.get).toHaveBeenLastCalledWith("/deployment/recipes", expect.objectContaining({ params: { pool_id: "one" } }));
    for (const value of ["org/text", "release-2026", "vllm", "GPUs per replica", "2", "Context length (tokens)",
      "8192", "80%", "Prefix caching", "On", "Maximum replicas", "4", "Test report 106"]) {
      expect(screen.getByText(value)).toBeInTheDocument();
    }
    expect(screen.getAllByRole("textbox")).toHaveLength(1);
    for (const name of ["", "Capital", "with spaces", "a_b", "-bad", "end-", "x".repeat(64)]) {
      enter("Deployment name", name);
      expect(button("Deploy")).toBeDisabled();
    }
    const name = "x".repeat(63);
    enter("Deployment name", name);
    fireEvent.click(button("Deploy"));
    await screen.findByText("Deployment list");
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(api.post).toHaveBeenCalledWith("/deployment/deploy-recipe", {
      pool_id: "one", recipe_id: "assistant", digest: recipe.digest, model_name: name,
    });
  });

  it("prevents duplicate writes and requires explicit review after a conflict", async () => {
    let fail!: () => void;
    api.post.mockReturnValueOnce(new Promise((_, reject) => { fail = () => reject({ response: { status: 409 } }); }));
    renderPage();
    await selectRecipe();
    enter("Deployment name", "chat");
    const form = button("Deploy").closest("form")!;
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(button("Connect endpoint")).toBeDisabled();
    expect(screen.getByLabelText("Compute pool")).toBeDisabled();
    api.get.mockResolvedValueOnce({ data: { recipes: [{ ...recipe, digest: "b".repeat(64), evidence: null }] } });
    fail();
    await screen.findByText(/Review the latest recipe/);
    await waitFor(() => expect(screen.getByLabelText("Approved recipe")).toBeEnabled());
    expect(screen.getByLabelText("Approved recipe")).toHaveValue("");
    expect(screen.queryByRole("button", { name: "Deploy" })).toBeNull();
    enter("Approved recipe", "assistant");
    expect(screen.getByText("No measurements supplied.")).toBeInTheDocument();
    fireEvent.click(button("Deploy"));
    await screen.findByText("Deployment list");
    expect(api.post).toHaveBeenLastCalledWith("/deployment/deploy-recipe", expect.objectContaining({ digest: "b".repeat(64) }));
  });

  it("drops prior selections on page changes and offers a copyable pool ID for approvals", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
    renderPage();
    await selectRecipe();
    fireEvent.click(button("Next pools"));
    await screen.findByText("South");
    expect(screen.queryByText("Test report 106")).toBeNull();
    expect(api.get).toHaveBeenLastCalledWith("/deployment/listPools/demo", expect.objectContaining({
      params: { limit: 50, offset: 50, q: "" },
    }));
    enter("Compute pool", "two");
    await screen.findByText(/Ask your infrastructure team to approve/);
    fireEvent.click(button("Copy pool ID"));
    expect(writeText).toHaveBeenCalledWith("two");
    fireEvent.click(button("Previous pools"));
    await screen.findByText("North");
    expect(screen.getByLabelText("Compute pool")).toHaveValue("");
    expect(api.post).not.toHaveBeenCalled();
  });

  it("keeps failed reads and malformed recipes separate from empty catalogs", async () => {
    api.get.mockRejectedValueOnce(new Error("offline"));
    renderPage();
    await screen.findByText(/Could not load compute pools/);
    fireEvent.click(button("Retry"));
    await screen.findByText("North");
    api.get.mockResolvedValueOnce({ data: { recipes: [{ ...recipe, digest: "" }] } });
    enter("Compute pool", "one");
    await screen.findByText(/Could not load approved recipes/);
    expect(screen.queryByText("No approved recipes")).toBeNull();
    fireEvent.click(button("Retry"));
    await screen.findByText("Support assistant");
    expect(api.post).not.toHaveBeenCalled();
  });

  it("describes existing services without suggesting a GPU allocation", async () => {
    renderPage();
    await screen.findByText("North");
    api.get.mockResolvedValueOnce({ data: { recipes: [{ ...recipe, source: "endpoint", settings: {} }] } });
    await selectRecipe();
    expect(screen.getByText("Existing service")).toBeInTheDocument();
    expect(screen.queryByText("GPUs per replica")).toBeNull();
    expect(screen.queryByText("Replicas")).toBeNull();
  });
});

describe("Existing endpoints", () => {
  it("opens the setup guide link without attempting to provision compute", () => {
    renderPage("?source=endpoint");
    expect(button("Connect endpoint")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByLabelText("Model type")).toHaveValue("inference");
    expect(api.get).not.toHaveBeenCalled();
    expect(api.post).not.toHaveBeenCalled();
  });

  it.each([
    ["inference", "/ocr"],
    ["rerank", "/rerank"],
    ["image_generation", "/images/generations"],
    ["video_generation", "/videos"],
  ])("registers %s using the base URL and upstream model ID", async (task, path) => {
    renderPage("?source=endpoint");
    enter("Model type", task);
    enter("Model ID", "org/source");
    enter("Deployment name", "studio");
    enter("Endpoint URL", "https://media.example/v1" + path);
    expect(button("Register endpoint")).toBeDisabled();
    enter("Endpoint URL", "https://media.example/v1");
    fireEvent.click(button("Register endpoint"));
    await screen.findByText("Deployment list");
    expect(api.post).toHaveBeenCalledWith("/deployment/deploy", expect.objectContaining({
      engine: "openai", model_type: task, workload_type: "external", endpoint: "https://media.example/v1",
      model_name: "studio", configuration: { provider: "openai", model: "org/source" },
    }), expect.any(Object));
  });

  it("opens audio directly, rejects unsafe and operation URLs and registers only the base URL", async () => {
    renderPage("?type=audio");
    expect(screen.getByLabelText("Model type")).toHaveValue("audio");
    enter("Model ID", "org/speech");
    enter("Deployment name", "speech");
    for (const url of ["ftp://host", "https://a:b@voice.org", "https://host?key=secret", "https://host/#secret",
      "https://voice.org/v1/audio/speech", "https://voice.org/v1/audio/transcriptions/", "https://host/v1/chat/completions"]) {
      enter("Endpoint URL", url);
      expect(button("Register endpoint")).toBeDisabled();
    }
    enter("Endpoint URL", "http://speech.local:8000/v1/");
    expect(screen.getByLabelText(key)).toBeDisabled();
    fireEvent.click(button("Register endpoint"));
    await screen.findByText("Deployment list");
    expect(api.get).not.toHaveBeenCalled();
    expect(api.post).toHaveBeenCalledWith("/deployment/deploy", expect.objectContaining({
      engine: "speaches", model_type: "audio_generation", workload_type: "external", endpoint: "http://speech.local:8000/v1",
      model_name: "speech", configuration: { provider: "speaches", model: "org/speech" },
    }), expect.any(Object));
  });

  it("clears credentials when changing destinations, on submission and on failure", async () => {
    const client = renderPage();
    fireEvent.click(button("Connect endpoint"));
    enter("Endpoint URL", "https://first.example");
    enter(key, "prior-secret");
    enter("Endpoint URL", "https://second.example");
    expect(screen.getByLabelText(key)).toHaveValue("");
    enter(key, "prior-secret");
    enter("Model type", "embedding");
    expect(screen.getByLabelText(key)).toHaveValue("");
    expect(screen.getByLabelText("Endpoint URL")).toHaveValue("");
    enter("Endpoint URL", "https://search.example/v1/");
    enter("Model ID", "org/embed");
    enter("Deployment name", "search");
    enter(key, "new-secret");
    api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: "new-secret" } } });
    fireEvent.click(button("Register endpoint"));
    await screen.findByText(/Could not connect the endpoint/);
    expect(screen.getByLabelText(key)).toHaveValue("");
    expect(document.body.innerHTML).not.toContain("new-secret");
    expect(client.getMutationCache().getAll()).toHaveLength(0);
    expect(api.post).toHaveBeenCalledWith("/deployment/deploy", expect.objectContaining({
      model_type: "embedding", engine: "openai", endpoint: "https://search.example/v1",
      configuration: { model: "org/embed", provider: "openai", api_key: "new-secret" },
    }), expect.any(Object));
    expect(api.post.mock.calls[0][2].transformResponse("new-secret")).toBeNull();
  });
});

it.each([
  [0, 0, "Set up a worker"],
  [1, 0, "Check workers"],
  [1, undefined, "Check workers"],
])("routes worker pool with %s registered, %s connected to setup", async (registered, connected, action) => {
  api.get.mockResolvedValueOnce({ data: { pools: [{
    ...pool, uses_worker_registration: true, worker_count: registered, connected_workers: connected,
  }], total: 1 } });
  renderPage();
  await screen.findByText("North");
  enter("Compute pool", "one");
  expect(screen.getByRole("link", { name: String(action) })).toHaveAttribute("href", "/dashboard/compute/pools/one/workers");
  expect(screen.queryByText("Deploy")).toBeNull();
  expect(api.get).toHaveBeenCalledTimes(1);
});
