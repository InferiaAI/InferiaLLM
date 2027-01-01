/**
 * Tests for DeploymentOverview.tsx
 *
 * Focus: the displayed public inference endpoint is absolute (http(s)://.../inf/v1/...)
 * even when INFERENCE_URL is a relative path like "/inf".
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

// Pool name lookup for the clickable Pool row (avoids a real network call).
vi.mock("@/services/poolService", () => ({
  getPool: vi.fn(async () => ({ pool_name: "my-pool" })),
}));

// ── Helpers ────────────────────────────────────────────────────────────────────

function setRuntimeConfig(cfg: Record<string, unknown>): void {
  (window as unknown as { __RUNTIME_CONFIG__?: unknown }).__RUNTIME_CONFIG__ = cfg;
}
function clearRuntimeConfig(): void {
  delete (window as unknown as { __RUNTIME_CONFIG__?: unknown }).__RUNTIME_CONFIG__;
}

// Minimal deployment object for a standard chat/inference deployment
const baseDeployment = {
  id: "dep-001",
  model_name: "llama3",
  provider: "aws",
  state: "RUNNING",
  engine: "ollama",
  created_at: "2026-01-01T00:00:00Z",
};

// ── Mock @/lib/api to control INFERENCE_URL ───────────────────────────────────
// The module-level const INFERENCE_URL is captured at import time, so we mock
// the entire module with different values per describe block.

describe("DeploymentOverview — endpoint display with default INFERENCE_URL", () => {
  it.each(["inference", "embedding"])("separates the %s API and private server address", async model_type => {
    const { default: DeploymentOverview } = await import("./DeploymentOverview");
    const upstream = "https://private.example/v1";
    render(
      <QueryClientProvider client={new QueryClient()}>
        <DeploymentOverview deployment={{
          ...baseDeployment, model_type, workload_type: "external", endpoint_url: upstream,
        }} />
      </QueryClientProvider>,
      { wrapper: MemoryRouter },
    );
    expect(screen.getByRole("heading", { name: "Application API" })).toBeInTheDocument();
    expect(screen.getByText(/Use a workspace API key/)).toHaveTextContent("llama3");
    expect(screen.queryByText(upstream)).toBeNull();
    expect(screen.queryByRole("button", { name: "Copy private server address" })).toBeNull();
    const toggle = screen.getByRole("button", { name: "Show private server address" });
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/Direct calls bypass/)).toBeInTheDocument();
    expect(screen.getByText(upstream)).toBeInTheDocument();
    await userEvent.click(toggle);
    expect(screen.queryByText(upstream)).toBeNull();
  });

  it.each([["inference", "ocr"], ["rerank", "rerank"]])(
    "shows the correct document endpoint for %s", async (model_type, path) => {
      const { default: DeploymentOverview } = await import("./DeploymentOverview");
      render(
        <QueryClientProvider client={new QueryClient()}>
          <DeploymentOverview deployment={{ ...baseDeployment, model_type, engine: "vllm" }} />
        </QueryClientProvider>,
        { wrapper: MemoryRouter },
      );
      expect(screen.getByText(location.origin + "/inf/v1/" + path)).toBeInTheDocument();
      if (model_type === "rerank") expect(screen.queryByText(/chat\/completions/)).toBeNull();
    },
  );

  it("links speech models to Multi-model and shows the audio gateway routes", async () => {
    const { default: DeploymentOverview } = await import("./DeploymentOverview");
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <DeploymentOverview deployment={{ ...baseDeployment, model_type: "audio_generation", engine: "speaches" }} />
      </QueryClientProvider>,
      { wrapper: MemoryRouter }
    );
    expect(screen.getByRole("link", { name: "Open in Sandbox" })).toHaveAttribute("href", "/dashboard/sandbox?deployment=dep-001");
    expect(screen.getByRole("link", { name: "Open Multi-model" })).toHaveAttribute("href", "/dashboard/multi-model");
    expect(screen.getByText(location.origin + "/inf/v1/audio/transcriptions")).toBeInTheDocument();
    expect(screen.getByText(location.origin + "/inf/v1/audio/speech")).toBeInTheDocument();
    expect(screen.queryByText(/chat\/completions/)).not.toBeInTheDocument();
  });

  it.each([["image_generation", "images"], ["video_generation", "videos"]])(
    "shows the gateway route and Sandbox for %s", async (model_type, path) => {
      const { default: DeploymentOverview } = await import("./DeploymentOverview");
      render(
        <QueryClientProvider client={new QueryClient()}>
          <DeploymentOverview deployment={{ ...baseDeployment, model_type, engine: "openai", workload_type: "external" }} />
        </QueryClientProvider>,
        { wrapper: MemoryRouter }
      );
      expect(screen.getByText(location.origin + "/inf/v1/" + path + "/generations")).toBeInTheDocument();
      expect(screen.getByRole("link", { name: "Open in Sandbox" })).toHaveAttribute("href", "/dashboard/sandbox?deployment=dep-001");
      expect(screen.queryByText(/chat\/completions/)).not.toBeInTheDocument();
      if (path === "videos") expect(screen.getByText("GET " + location.origin + "/inf/v1/videos/{id}?model=llama3")).toBeInTheDocument();
    },
  );

  it("shows the chat completions endpoint", async () => {
    const { default: DeploymentOverview } = await import("./DeploymentOverview");
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <DeploymentOverview deployment={baseDeployment} />
      </QueryClientProvider>,
      { wrapper: MemoryRouter }
    );
    // The /v1/chat/completions path should be visible somewhere
    expect(screen.getAllByText(/\/v1\/chat\/completions/i).length).toBeGreaterThan(0);
  });
});

describe("DeploymentOverview — absolute endpoint URL with relative INFERENCE_URL (/inf)", () => {
  beforeEach(() => {
    vi.resetModules();
    setRuntimeConfig({ INFERENCE_URL: "/inf" });
  });

  afterEach(() => {
    vi.resetModules();
    clearRuntimeConfig();
  });

  it("displays an absolute http(s):// URL for the inference endpoint", async () => {
    const { default: DeploymentOverview } = await import("./DeploymentOverview");

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <DeploymentOverview deployment={baseDeployment} />
      </QueryClientProvider>,
      { wrapper: MemoryRouter }
    );

    // Find the text containing /v1/chat/completions
    const endpointEl = screen.getByText(/\/v1\/chat\/completions/i);
    const displayedUrl = endpointEl.textContent ?? "";

    // Must start with http:// or https:// — not a bare /inf/... relative path
    expect(displayedUrl).toMatch(/^https?:\/\//);
    // Must include /inf (the INFERENCE_URL base)
    expect(displayedUrl).toContain("/inf");
    // Must include the completions path
    expect(displayedUrl).toContain("/v1/chat/completions");
  });

  it("displays an absolute URL that is copy-pasteable (includes host)", async () => {
    const { default: DeploymentOverview } = await import("./DeploymentOverview");

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <DeploymentOverview deployment={baseDeployment} />
      </QueryClientProvider>,
      { wrapper: MemoryRouter }
    );

    const endpointEl = screen.getByText(/\/v1\/chat\/completions/i);
    const displayedUrl = endpointEl.textContent ?? "";

    // URL must have a host segment (not just a path)
    const parsed = new URL(displayedUrl);
    expect(parsed.host).toBeTruthy();
    expect(parsed.pathname).toContain("/inf/v1/chat/completions");
  });
});

describe("DeploymentOverview — absolute endpoint URL with absolute INFERENCE_URL", () => {
  beforeEach(() => {
    vi.resetModules();
    setRuntimeConfig({ INFERENCE_URL: "http://inf.example.com:8001" });
  });

  afterEach(() => {
    vi.resetModules();
    clearRuntimeConfig();
  });

  it("preserves the absolute host when INFERENCE_URL is already absolute", async () => {
    const { default: DeploymentOverview } = await import("./DeploymentOverview");

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <DeploymentOverview deployment={baseDeployment} />
      </QueryClientProvider>,
      { wrapper: MemoryRouter }
    );

    const endpointEl = screen.getByText(/\/v1\/chat\/completions/i);
    const displayedUrl = endpointEl.textContent ?? "";

    expect(displayedUrl).toContain("inf.example.com:8001");
    expect(displayedUrl).toContain("/v1/chat/completions");
  });
});

describe("DeploymentOverview — embedding endpoint display with relative INFERENCE_URL", () => {
  beforeEach(() => {
    vi.resetModules();
    setRuntimeConfig({ INFERENCE_URL: "/inf" });
  });

  afterEach(() => {
    vi.resetModules();
    clearRuntimeConfig();
  });

  it("shows absolute URL for embedding endpoint when engine=infinity", async () => {
    const { default: DeploymentOverview } = await import("./DeploymentOverview");
    const embeddingDeployment = {
      ...baseDeployment,
      engine: "infinity",
      model_type: "embedding",
    };

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <DeploymentOverview deployment={embeddingDeployment} />
      </QueryClientProvider>,
      { wrapper: MemoryRouter }
    );

    // The embedding completions URL should be absolute
    const endpointEl = screen.getByText(/\/v1\/embeddings/i);
    const displayedUrl = endpointEl.textContent ?? "";
    expect(displayedUrl).toMatch(/^https?:\/\//);
    expect(displayedUrl).toContain("/inf/v1/embeddings");
  });
});

describe("DeploymentOverview — clickable pool & node links", () => {
  it("renders Pool and Node links pointing at the compute pages", async () => {
    const { default: DeploymentOverview } = await import("./DeploymentOverview");
    const dep = {
      ...baseDeployment,
      pool_id: "pool-123",
      node_ids: ["node-abc"],
    };
    render(
      <MemoryRouter>
        <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
          <DeploymentOverview deployment={dep} />
        </QueryClientProvider>
      </MemoryRouter>
    );
    // Pool link (label is the id until the name query resolves; href is stable)
    const poolLink = await screen.findByRole("link", { name: /my-pool|pool-123/ });
    expect(poolLink).toHaveAttribute("href", "/dashboard/compute/pools/pool-123");
    // Node link to the canonical node detail route
    const nodeLink = screen.getByRole("link", { name: "node-abc" });
    expect(nodeLink).toHaveAttribute(
      "href",
      "/dashboard/compute/pools/pool-123/nodes/node-abc"
    );
  });

  it("hides Pool and Node rows for external deployments (no pool_id)", async () => {
    const { default: DeploymentOverview } = await import("./DeploymentOverview");
    render(
      <MemoryRouter>
        <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
          <DeploymentOverview deployment={baseDeployment} />
        </QueryClientProvider>
      </MemoryRouter>
    );
    expect(screen.queryByText("Pool")).toBeNull();
  });
});
