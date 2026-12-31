import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const user = vi.hoisted(() => ({ org_id: "org-a", user_id: "viewer" }));
vi.mock("@/context/AuthContext", () => ({ useAuth: () => ({ user }) }));
vi.mock("@/services/insightsService", () => ({
  insightsService: {
    getSummary: vi.fn(),
    getTimeseries: vi.fn(),
    getLogs: vi.fn(),
    getFilters: vi.fn(),
    getTopIps: vi.fn(),
    getTopModels: vi.fn(),
  },
}));

// The charts are lazy and need a real layout; they are not under test here.
vi.mock("@/components/insights/InsightsCharts", () => ({
  RequestVolumeChart: () => null,
  TokenUsageChart: () => null,
  ModelDistributionChart: () => null,
  TrafficByIpChart: () => null,
}));

import { insightsService } from "@/services/insightsService";
import Insights from "./Insights";

const service = insightsService as unknown as Record<string, ReturnType<typeof vi.fn>>;
const REQUEST_ID = "3f9a1c0e-7b2d-4a6f-8e1c-3b5a7d9f0e2c";

function log(requestId: string | null) {
  return {
    id: `log-${requestId}`, deployment_id: "dep-12345678", user_id: "apikey:k1", model: "qwen",
    ip_address: "10.0.0.1", request_id: requestId, request_payload: null, latency_ms: 120,
    ttft_ms: null, tokens_per_second: null, prompt_tokens: 10, completion_tokens: 5,
    total_tokens: 15, status_code: 200, error_message: null, is_streaming: false,
    applied_policies: null, created_at: "2026-10-26T10:00:00Z",
  };
}

function Search() {
  return <output data-testid="search">{useLocation().search}</output>;
}

function renderPage(url = "/dashboard/insights", client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[url]}>
        <Search />
        <Insights />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  globalThis.ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} } as never;
  const totals = { requests: 2, successful_requests: 2, failed_requests: 0, success_rate: 100,
    prompt_tokens: 20, completion_tokens: 10, total_tokens: 30 };
  service.getSummary.mockResolvedValue({ totals, latency_ms: { avg: 120, samples: 2 },
    ttft_ms: { avg: 0, samples: 0 }, throughput: { requests_per_minute: 1, tokens_per_second: 1, avg_tokens_per_second: 1 } });
  service.getTimeseries.mockResolvedValue({ granularity: "day", buckets: [] });
  service.getFilters.mockResolvedValue({ deployments: [], models: [], ip_addresses: [], status_options: [], deployment_types: [] });
  service.getTopIps.mockResolvedValue({ items: [] });
  service.getTopModels.mockResolvedValue({ items: [] });
  service.getLogs.mockResolvedValue({ items: [log(REQUEST_ID), log(null)], pagination: { limit: 25, offset: 0, total: 2 } });
});

afterEach(() => {
  vi.clearAllMocks();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("Insights request ID", () => {
  it("shows each log's request ID, shortened, with the full ID on hover", async () => {
    renderPage();
    const cell = await screen.findByTitle(REQUEST_ID);
    expect(cell).toHaveTextContent("3f9a1c0e-7b2…");
    expect(screen.getByRole("columnheader", { name: "Request ID" })).toBeInTheDocument();
  });

  it("searches the logs by request ID, and only the logs", async () => {
    renderPage();
    await screen.findByTitle(REQUEST_ID);
    await userEvent.type(screen.getByLabelText("Find a request by its ID"), "trace-42");
    await waitFor(() =>
      expect(service.getLogs).toHaveBeenLastCalledWith(expect.objectContaining({ request_id: "trace-42", offset: 0 }), expect.any(AbortSignal)));
    for (const call of service.getSummary.mock.calls) expect(call[0]).not.toHaveProperty("request_id");
  });

  it("opens with the search from the link, and says when nothing matches", async () => {
    service.getLogs.mockResolvedValue({ items: [], pagination: { limit: 25, offset: 0, total: 0 } });
    renderPage("/dashboard/insights?requestId=trace-404");
    expect(await screen.findByText("No log with this request ID in the selected time range.")).toBeInTheDocument();
    expect(screen.getByLabelText("Find a request by its ID")).toHaveValue("trace-404");
    expect(service.getLogs).toHaveBeenCalledWith(expect.objectContaining({ request_id: "trace-404" }), expect.any(AbortSignal));
  });
});

const withIps = { client_ip_logging: true, ip_addresses: ["10.0.0.1"], deployments: [] };

async function exportCSV() {
  let download!: Blob;
  vi.stubGlobal("URL", class extends URL {
    static createObjectURL(blob: Blob) { download = blob; return "blob:csv"; }
    static revokeObjectURL() {}
  });
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  fireEvent.click(screen.getByRole("button", { name: "Export CSV" }));
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(download);
  });
}

describe("Insights IP privacy", () => {
  it("ignores a cached opt-in until the current gateway has confirmed it", async () => {
    let finish!: () => void;
    service.getFilters.mockReturnValueOnce(new Promise(resolve => {
      finish = () => resolve({ ...withIps, client_ip_logging: false });
    }));
    const client = new QueryClient();
    client.setQueryDefaults(["insights", "filters"], { initialData: withIps });
    renderPage("/dashboard/insights?ipAddress=10.0.0.1", client);
    await waitFor(() => expect(service.getFilters).toHaveBeenCalled());
    expect(screen.queryByLabelText("IP Address")).toBeNull();
    expect(service.getTopIps).not.toHaveBeenCalled();
    finish();
    await screen.findByTitle(REQUEST_ID);
    expect(screen.queryByLabelText("IP Address")).toBeNull();
    expect(service.getTopIps).not.toHaveBeenCalled();
  });

  it.each([false, undefined, "true"])("hides IPs when client_ip_logging is %s", async (setting) => {
    service.getFilters.mockResolvedValue({ ...withIps, client_ip_logging: setting });
    const client = new QueryClient();
    renderPage("/dashboard/insights?ipAddress=10.0.0.1&ip_address=10.0.0.2&requestId=trace", client);
    await screen.findByTitle(REQUEST_ID);
    expect(screen.getByTestId("search").textContent).toBe("?requestId=trace");
    expect(screen.queryByLabelText("IP Address")).toBeNull();
    expect(screen.queryByRole("columnheader", { name: "IP" })).toBeNull();
    expect(screen.queryByText("Top IPs by Traffic")).toBeNull();
    expect(screen.queryByText("10.0.0.1")).toBeNull();
    expect(service.getTopIps).not.toHaveBeenCalled();
    for (const method of [service.getFilters, service.getLogs, service.getSummary, service.getTimeseries, service.getTopModels]) {
      expect(method).toHaveBeenCalled();
      for (const [params] of method.mock.calls) expect(params).not.toHaveProperty("ip_address");
    }
    expect(JSON.stringify(client.getQueriesData({ queryKey: ["insights"] }))).not.toContain("10.0.0.1");
    const csv = await exportCSV();
    expect(csv).toContain(REQUEST_ID);
    expect(csv).not.toMatch(/IP Address|10\.0\.0\.1/);
  });

  it("allows local filtering, traffic and CSV addresses only after explicit opt-in", async () => {
    service.getFilters.mockResolvedValue(withIps);
    renderPage();
    const field = await screen.findByLabelText("IP Address");
    fireEvent.change(field, { target: { value: "10.0.0.1" } });
    await waitFor(() => expect(service.getTopIps).toHaveBeenLastCalledWith(expect.objectContaining({ ip_address: "10.0.0.1" }), expect.any(AbortSignal)));
    await screen.findByTitle(REQUEST_ID);
    expect(screen.getByTestId("search")).toBeEmptyDOMElement();
    expect(screen.getByText("Top IPs by Traffic")).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "IP" })).toBeInTheDocument();
    expect(screen.getAllByText("10.0.0.1")).toHaveLength(2);
    const csv = await exportCSV();
    expect(csv).toContain("IP Address");
    expect(csv).toContain("10.0.0.1");
  });

  it.each(["disabled", "error"])("discards the search and stale addresses after a %s refresh", async (result) => {
    const client = new QueryClient();
    service.getFilters.mockResolvedValue(withIps);
    renderPage("/dashboard/insights", client);
    fireEvent.change(await screen.findByLabelText("IP Address"), { target: { value: "10.0.0.1" } });
    await waitFor(() => expect(service.getLogs).toHaveBeenCalledWith(expect.objectContaining({ ip_address: "10.0.0.1" }), expect.any(AbortSignal)));
    await screen.findByTitle(REQUEST_ID);
    service.getTopIps.mockClear();
    service.getLogs.mockClear();
    if (result === "error") service.getFilters.mockRejectedValueOnce(new Error("Failed"));
    else service.getFilters.mockResolvedValueOnce({ ...withIps, client_ip_logging: false });
    const refresh = () => client.invalidateQueries({ queryKey: ["insights", "filters"] });
    await act(async () => { await refresh(); });
    await waitFor(() => expect(screen.queryByLabelText("IP Address")).toBeNull());
    await screen.findByTitle(REQUEST_ID);
    expect(service.getTopIps).not.toHaveBeenCalled();
    expect(screen.queryByText("10.0.0.1")).toBeNull();
    expect(await exportCSV()).not.toMatch(/IP Address|10\.0\.0\.1/);
    await waitFor(() => expect(JSON.stringify(client.getQueriesData({ queryKey: ["insights"] }))).not.toContain("10.0.0.1"));
    await act(async () => { await refresh(); });
    expect(await screen.findByLabelText("IP Address")).toHaveValue("");
    for (const [params] of service.getLogs.mock.calls) expect(params).not.toHaveProperty("ip_address");
  });
});

describe("Operational targets", () => {
  it("evaluates actual measured streams rather than comparing an average with a percentile", async () => {
    const current = await insightsService.getSummary({ start_time: "", end_time: "" });
    service.getSummary.mockResolvedValueOnce({
      ...current, ttft_ms: { avg: 1000, samples: 2 },
      targets: { success_pct: 99.9, first_token_ms: 2000, first_token_pct: 95, on_time_streams: 1 },
    });
    renderPage();
    expect(await screen.findByText("Below target")).toBeInTheDocument();
    expect(screen.getByText("Met")).toBeInTheDocument();
    expect(screen.getByText(/First token within 2 s/)).toBeInTheDocument();
  });

  it("keeps request history independent and retries failed report queries", async () => {
    service.getSummary.mockRejectedValueOnce(new Error("unavailable"));
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent("Usage report unavailable");
    expect(screen.queryByText("Success rate")).not.toBeInTheDocument();
    await screen.findByTitle(REQUEST_ID);
    fireEvent.click(screen.getByText("Retry report"));
    expect(await screen.findByText("Success rate")).toBeInTheDocument();
  });

  it("does not present a failed history read as an empty log", async () => {
    service.getLogs.mockRejectedValueOnce(new Error("unavailable"));
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent("Request history unavailable");
    expect(screen.queryByText(/No logs found/)).not.toBeInTheDocument();
    expect(screen.queryByText("Export CSV")).not.toBeInTheDocument();
    fireEvent.click(screen.getByText("Retry history"));
    await screen.findByTitle(REQUEST_ID);
  });
});
