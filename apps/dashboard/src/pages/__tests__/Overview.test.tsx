import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import Overview from "../Overview";

const { summary, get, can } = vi.hoisted(() => ({ summary: vi.fn(), get: vi.fn(), can: vi.fn() }));
vi.mock("@/services/insightsService", () => ({ insightsService: { getSummary: summary } }));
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
  summary.mockReset().mockResolvedValue({
    totals: { requests: 12482, success_rate: 99.85, prompt_tokens: 23140, completion_tokens: 3421, total_tokens: 26561 },
    latency_ms: { samples: 100, avg: 72.4 }, ttft_ms: { samples: 0, avg: 0 },
    recent_latency_ms: [60, 72, 80],
  });
});

describe("operator overview", () => {
  it("keeps the period totals independent of the chart sample and opens the right deployment", async () => {
    mount();
    expect(await screen.findByText("12,482")).toBeInTheDocument();
    expect(screen.getByText("Last 3 responses")).toBeInTheDocument();
    expect(screen.getByText("99.85%")).toBeInTheDocument();
    expect(screen.getByText("—")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Try model" })).toHaveAttribute("href", "/dashboard/sandbox?deployment=abc");
    expect(get).toHaveBeenCalledWith("/deployment/deployments", { params: { limit: 5, offset: 0 } });
    fireEvent.change(screen.getByLabelText("Activity period"), { target: { value: "15" } });
    await waitFor(() => expect(summary).toHaveBeenCalledTimes(2));
    const params = summary.mock.calls[1][0];
    expect(Date.parse(params.end_time) - Date.parse(params.start_time)).toBe(900000);
    expect(params.include_samples).toBe(true);
  });
  it("offers onboarding only when the directory is empty and never shows errors as zeros", async () => {
    get.mockResolvedValue({ data: { total: 0, deployments: [] } });
    summary.mockRejectedValue(new Error("unavailable"));
    mount();
    expect(await screen.findByText("Deploy your first model")).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent("Usage is unavailable");
    expect(screen.queryByText("0%")).toBeNull();
  });
  it("does not request protected data without permission", () => {
    can.mockReturnValue(false);
    mount();
    expect(summary).not.toHaveBeenCalled();
    expect(get).not.toHaveBeenCalled();
    expect(screen.queryByText("New deployment")).toBeNull();
  });
});
