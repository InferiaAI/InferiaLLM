import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import Overview from "../Overview";

const { performanceReport, get, can } = vi.hoisted(() => ({ performanceReport: vi.fn(), get: vi.fn(), can: vi.fn() }));
vi.mock("@/services/insightsService", () => ({ insightsService: { getPerformance: performanceReport } }));
vi.mock("@/lib/api", () => ({ computeApi: { get } }));
vi.mock("@/context/AuthContext", () => ({ useAuth: () => ({ user: { org_id: "org-test" }, hasPermission: can }) }));

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><MemoryRouter><Overview /></MemoryRouter></QueryClientProvider>);
}
beforeEach(() => {
  can.mockReset().mockReturnValue(true);
  get.mockReset().mockResolvedValue({ data: { total: 1, deployments: [
    { deployment_id: "abc", state: "RUNNING", model_name: "Team model", replicas: 2 },
  ] } });
  performanceReport.mockReset().mockResolvedValue({
    start_time: "2026-01-01T00:00:00Z", end_time: "2026-01-01T01:00:00Z", interval_seconds: 60,
    models: ["Qwen", "Small model"],
    targets: { success_pct: 99.9, first_token_ms: 2000, first_token_pct: 95, on_time_streams: 9 },
    buckets: [
      { bucket_start: "2026-01-01T00:00:00Z", requests: 12480, failed_requests: 19, ttft_samples: 10,
        on_time_streams: 9, p95_ttft_ms: 2400, prompt_tokens: 23140, completion_tokens: 3421 },
      { bucket_start: "2026-01-01T00:02:00Z", requests: 2, failed_requests: 0, ttft_samples: 0,
        on_time_streams: 0, p95_ttft_ms: null, prompt_tokens: 12, completion_tokens: 23 },
    ],
  });
});

describe("operator overview", () => {
  it("pairs traffic and measured first tokens with the configured targets", async () => {
    mount();
    expect(await screen.findByText("12,482")).toBeInTheDocument();
    expect(screen.getByText("99.848%")).toBeInTheDocument();
    expect(screen.getByText("Below · Target 99.9%")).toBeInTheDocument();
    expect(screen.getByText("First token within 2 s", { selector: "dt" })).toBeInTheDocument();
    expect(screen.getByText("90%")).toBeInTheDocument();
    expect(screen.getByText("3,444")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Try model" })).toHaveAttribute("href", "/dashboard/sandbox?deployment=abc");
    expect(get).toHaveBeenCalledWith("/deployment/deployments", { params: { limit: 5, offset: 0 } });
    const chart = screen.getByRole("slider");
    fireEvent.keyDown(chart, { key: "Home" });
    expect(chart.getAttribute("aria-valuetext")).toContain("2.4 s · 10 measured, 12,480 requests · 19 failed");
    fireEvent.keyDown(chart, { key: "ArrowRight" });
    expect(chart.getAttribute("aria-valuetext")).toContain("No first token measured, 0 requests");
    fireEvent.keyDown(chart, { key: "ArrowRight" });
    expect(chart.getAttribute("aria-valuetext")).toContain("No first token measured, 2 requests");
  });

  it("filters by model and period without relabeling stale values", async () => {
    mount();
    await screen.findByText("12,482");
    fireEvent.change(screen.getByLabelText("Model"), { target: { value: "Qwen" } });
    await waitFor(() => expect(performanceReport.mock.calls[1][0]).toEqual({ minutes: 60, model: "Qwen" }));
    await screen.findByText("12,482");
    performanceReport.mockReturnValueOnce(new Promise(() => {}));
    fireEvent.change(screen.getByLabelText("Activity period"), { target: { value: "15" } });
    await waitFor(() => expect(performanceReport.mock.calls[2][0]).toEqual({ minutes: 15, model: "Qwen" }));
    expect(screen.getByRole("link", { name: "View usage" })).toHaveAttribute("href",
      "/dashboard/insights?deploymentType=all&timePreset=15m&model=Qwen");
    expect(screen.queryByText("12,482")).toBeNull();
    expect(screen.getByText("Loading performance…")).toBeInTheDocument();
  });

  it("shows the window percentiles and includes quiet intervals in throughput", async () => {
    performanceReport.mockResolvedValueOnce({
      start_time: "2026-01-01T00:00:00Z", end_time: "2026-01-01T01:00:00Z", interval_seconds: 60,
      models: ["Qwen"], targets: { success_pct: 99.9, first_token_ms: 2000, first_token_pct: 95, on_time_streams: 72 },
      p95_ttft_ms: 2300, p95_tpot_ms: 38.5, p50_decode_tokens_per_second: 42.65,
      buckets: [
        { bucket_start: "2026-01-01T00:00:00Z", requests: 120, failed_requests: 6, rate_limited_requests: 3, server_errors: 2,
          streaming_requests: 80, ttft_samples: 70, decode_samples: 60, on_time_streams: 64,
          p95_ttft_ms: 2500, p95_tpot_ms: 40, prompt_tokens: 3000, completion_tokens: 3600 },
        { bucket_start: "2026-01-01T00:02:00Z", requests: 60, failed_requests: 0, rate_limited_requests: 0, server_errors: 0,
          streaming_requests: 8, ttft_samples: 8, decode_samples: 8, on_time_streams: 8,
          p95_ttft_ms: 300, p95_tpot_ms: 10, prompt_tokens: 3000, completion_tokens: 1800 },
      ],
    });
    mount();
    expect(await screen.findByText("2.3 s · 78 of 88 streams measured")).toBeInTheDocument();
    expect(screen.getByText("Median 42.65 tokens/s")).toBeInTheDocument();
    expect(screen.getByText("0.05/s average · 2/s peak")).toBeInTheDocument();
    expect(screen.getByText(/3 rate limited · 2 server errors · 1 other/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Stream timing"), { target: { value: "p95_tpot_ms" } });
    expect(screen.getByText("38.5 ms · 68 of 88 streams measured")).toBeInTheDocument();
    const load = screen.getByLabelText("Traffic per second");
    fireEvent.change(load, { target: { value: "completion_tokens" } });
    expect(screen.getByText("1.5/s average · 60/s peak")).toBeInTheDocument();
    fireEvent.change(load, { target: { value: "on_time_streams" } });
    expect(screen.getByText("0.02/s average · 1.07/s peak")).toBeInTheDocument();
    const chart = screen.getByRole("slider");
    fireEvent.keyDown(chart, { key: "Home" });
    expect(chart.getAttribute("aria-valuetext")).toContain("40 ms · 60 measured, 120 requests · 6 failed · 1.07/s");
    fireEvent.keyDown(chart, { key: "ArrowRight" });
    expect(chart.getAttribute("aria-valuetext")).toContain("No token speed measured, 0 requests");
  });

  it("shows load and success without first-token targets for media-only traffic", async () => {
    performanceReport.mockResolvedValueOnce({
      start_time: "2026-01-01T00:00:00Z", end_time: "2026-01-01T01:00:00Z", interval_seconds: 60,
      models: ["studio"], targets: { success_pct: 99, first_token_ms: 350, first_token_pct: 95, on_time_streams: 0 },
      buckets: [{ bucket_start: "2026-01-01T00:00:00Z", requests: 30, failed_requests: 1, streaming_requests: 0,
        ttft_samples: 0, on_time_streams: 0, p95_ttft_ms: null, prompt_tokens: 0, completion_tokens: 0 }],
    });
    mount();
    await screen.findByText("Requests per second");
    expect(screen.getByText("Success rate", { selector: "dt" })).toBeInTheDocument();
    expect(screen.queryByText(/token/i)).toBeNull();
    const chart = screen.getByRole("slider");
    fireEvent.keyDown(chart, { key: "Home" });
    expect(chart.getAttribute("aria-valuetext")).toContain("30 requests · 1 failed");
    expect(chart.getAttribute("aria-valuetext")).not.toContain("token");
  });

  it("keeps a selected model available in a quiet window and shows no invented rates", async () => {
    mount();
    await screen.findByText("12,482");
    performanceReport.mockResolvedValueOnce({
      start_time: "2026-01-01T00:00:00Z", end_time: "2026-01-01T01:00:00Z", interval_seconds: 60,
      models: [], buckets: [],
      targets: { success_pct: 99, first_token_ms: 350, first_token_pct: 95, on_time_streams: 0 },
    });
    fireEvent.change(screen.getByLabelText("Model"), { target: { value: "Qwen" } });
    expect(await screen.findByText("First token within 350 ms", { selector: "dt" })).toBeInTheDocument();
    expect(screen.getByLabelText("Model")).toHaveValue("Qwen");
    expect(screen.getAllByText("No measurements")).toHaveLength(2);
    expect(screen.queryByText("0%")).toBeNull();
    expect(screen.queryByRole("slider")).toBeNull();
  });

  it("offers onboarding only when the directory is empty and never shows errors as zeros", async () => {
    get.mockResolvedValue({ data: { total: 0, deployments: [] } });
    performanceReport.mockRejectedValue(new Error("unavailable"));
    mount();
    expect(await screen.findByText("Deploy your first model")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Connect endpoint" })).toHaveAttribute("href", "/dashboard/deployments/new?source=endpoint");
    expect(await screen.findByRole("alert")).toHaveTextContent("Usage is unavailable");
    expect(screen.queryByText("0%")).toBeNull();
  });
  it("distinguishes external endpoints, autoscaling and fixed replicas", async () => {
    get.mockResolvedValue({ data: { total: 3, deployments: [
      { deployment_id: "external", state: "RUNNING", is_external: true, model_name: "Existing", replicas: 1, auto_replica_enabled: true },
      { deployment_id: "scaled", state: "READY", pool_id: "k8s", model_name: "Scaled", replicas: 1, auto_replica_enabled: true },
      { deployment_id: "fixed", state: "READY", pool_id: "worker", model_name: "Fixed", replicas: 2, auto_replica_enabled: false },
    ] } });
    mount();
    expect(await screen.findByText("External endpoint")).toBeInTheDocument();
    expect(screen.getByText("Enabled")).toBeInTheDocument();
    expect(screen.getByText("Autoscaled")).toBeInTheDocument();
    expect(screen.getByText("2 replicas")).toBeInTheDocument();
    expect(screen.queryByText(/1 replica|running/i)).not.toBeInTheDocument();
  });
  it("does not request protected data without permission", () => {
    can.mockReturnValue(false);
    mount();
    expect(performanceReport).not.toHaveBeenCalled();
    expect(get).not.toHaveBeenCalled();
    expect(screen.queryByText("New deployment")).toBeNull();
  });
});
