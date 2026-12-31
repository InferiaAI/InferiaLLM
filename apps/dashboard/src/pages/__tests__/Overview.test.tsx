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
    expect(screen.queryByText("12,482")).toBeNull();
    expect(screen.getByText("Loading performance…")).toBeInTheDocument();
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
    expect(await screen.findByRole("alert")).toHaveTextContent("Usage is unavailable");
    expect(screen.queryByText("0%")).toBeNull();
  });
  it("does not request protected data without permission", () => {
    can.mockReturnValue(false);
    mount();
    expect(performanceReport).not.toHaveBeenCalled();
    expect(get).not.toHaveBeenCalled();
    expect(screen.queryByText("New deployment")).toBeNull();
  });
});
