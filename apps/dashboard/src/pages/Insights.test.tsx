import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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

describe("Stream measurements", () => {
  it("keeps model filters visible across reports and excludes them after switching tasks", async () => {
    service.getFilters.mockResolvedValue({ models: ["qwen/test", "other"], deployments: [] });
    renderPage("/dashboard/insights?model=qwen%2Ftest&timePreset=15m&deploymentType=all");
    await screen.findByTitle(REQUEST_ID);
    expect(screen.getByLabelText("Model")).toHaveValue("qwen/test");
    const params = service.getSummary.mock.calls[0][0];
    expect(params.model).toBe("qwen/test");
    expect(params.deployment_type).toBe("all");
    expect(service.getTopModels).not.toHaveBeenCalled();
    expect(Date.parse(params.end_time) - Date.parse(params.start_time)).toBe(900_000);
    fireEvent.change(screen.getByLabelText("Model"), { target: { value: "other" } });
    await waitFor(() => expect(service.getLogs).toHaveBeenLastCalledWith(expect.objectContaining({ model: "other", offset: 0 }), expect.any(AbortSignal)));
    expect(screen.getByTestId("search")).toHaveTextContent("model=other");
    fireEvent.click(screen.getByRole("button", { name: "Embeddings" }));
    await waitFor(() => expect(service.getSummary).toHaveBeenLastCalledWith(expect.objectContaining({ model: undefined, deployment_type: "embedding" }), expect.any(AbortSignal)));
    expect(screen.getByTestId("search")).not.toHaveTextContent("model=");
  });

  it("bases each model share on all recorded requests and keeps a rare failure visible", async () => {
    const current = await insightsService.getSummary({ start_time: "", end_time: "" });
    service.getSummary.mockResolvedValueOnce({
      ...current, totals: { ...current.totals, requests: 1_000_000, successful_requests: 999_999, failed_requests: 1 },
    });
    service.getTopModels.mockResolvedValueOnce({
      items: [{ model: "test-model", requests: 123_456, total_tokens: 999_999, success_rate: 99 }],
    });
    renderPage();
    const row = (await screen.findByText("test-model")).closest("tr")!;
    expect(within(row).getByText("12.346%")).toBeInTheDocument();
    expect(screen.getByText(">99.999%")).toBeInTheDocument();
  });

  it("rejects invalid custom ranges without falling back to another time period", async () => {
    renderPage("/dashboard/insights?timePreset=custom&customStart=2026-06-01&customEnd=2026-01-01");
    expect(await screen.findByRole("alert")).toHaveTextContent("Choose a start before the end");
    expect(service.getFilters).not.toHaveBeenCalled();
    expect(service.getLogs).not.toHaveBeenCalled();
    expect(service.getSummary).not.toHaveBeenCalled();
  });

  it("shows coverage, p95 timings, output rate and recorded failures together", async () => {
    const current = await insightsService.getSummary({ start_time: "", end_time: "" });
    service.getSummary.mockResolvedValueOnce({
      ...current, ttft_ms: { avg: 20, samples: 2, p95: 35 },
      totals: { ...current.totals, requests: 5, failed_requests: 3, streaming_requests: 4, rate_limited_requests: 2, server_errors: 1 },
      throughput: { ...current.throughput, avg_decode_tokens_per_second: 40, decode_samples: 1, p95_tpot_ms: 25, tokens_per_second: 0.002 },
    });
    renderPage();
    await screen.findByTitle(REQUEST_ID);
    expect(screen.getByText("First token · p95 35 ms")).toBeInTheDocument();
    expect(screen.getByText("Time per output token · p95 25 ms")).toBeInTheDocument();
    expect(screen.getByText("Average over 2 of 4 streams")).toBeInTheDocument();
    expect(screen.getByText(/<0.01 output tokens\/s overall/)).toBeInTheDocument();
    expect(screen.getByText("3 failed · 2 rate limited · 1 server error")).toBeInTheDocument();
  });
  it("separates time to first token, estimated output speed and the full request rate", async () => {
    const current = await insightsService.getSummary({ start_time: "", end_time: "" });
    service.getSummary.mockResolvedValueOnce({
      ...current, ttft_ms: { avg: 20, samples: 2 },
      throughput: { ...current.throughput, avg_tokens_per_second: 41.67, avg_decode_tokens_per_second: 40, decode_samples: 1 },
    });
    const stream = { ...log(REQUEST_ID), is_streaming: true, ttft_ms: 20, tokens_per_second: 41.67 };
    service.getLogs.mockResolvedValueOnce({ items: [stream], pagination: { limit: 20, offset: 0, total: 1 } });
    renderPage();
    const row = (await screen.findByTitle(REQUEST_ID)).closest("tr")!;
    expect(screen.getByRole("region", { name: "Time to first token" })).toHaveTextContent("20 msAverage over 2 streams");
    expect(screen.getByRole("region", { name: "Output speed" })).toHaveTextContent("40 tokens/sEstimated average over 1 stream");
    expect(screen.getByText("Full request · 41.67 tokens/s")).toBeInTheDocument();
    expect(within(row).getByText("20 ms")).toBeInTheDocument();
    expect(within(row).getByText("40 tokens/s")).toBeInTheDocument();
    expect(within(row).getByText("120 ms")).toBeInTheDocument();
    const csv = await exportCSV();
    expect(csv).toContain("Time to first token (ms),Estimated output speed (tokens/s),Full request rate (tokens/s),Total duration (ms)");
    expect(csv).toContain(",20,40,41.67,120,200");
  });

  it("keeps each exported request in one row and treats model names as text", async () => {
    const item = { ...log(REQUEST_ID), model: '=SUM(1,2)"' };
    service.getLogs.mockResolvedValueOnce({ items: [item], pagination: { limit: 20, offset: 0, total: 1 } });
    renderPage();
    await screen.findByTitle(REQUEST_ID);
    expect(await exportCSV()).toContain(`,"'=SUM(1,2)""",10,5,15,,,,120,200`);
  });

  it("keeps unmeasured, failed, single-token and invalid streams out of output speed", async () => {
    const stream = { ...log(REQUEST_ID), is_streaming: true, ttft_ms: 20 };
    const items = [
      stream, { ...stream, ttft_ms: null }, { ...stream, status_code: 500 }, { ...stream, completion_tokens: 1 },
      { ...stream, ttft_ms: 120 }, { ...stream, ttft_ms: -1 }, { ...stream, is_streaming: false },
    ].map((item, index) => ({ ...item, id: String(index), request_id: String(index) }));
    service.getLogs.mockResolvedValueOnce({ items, pagination: { limit: 20, offset: 0, total: items.length } });
    renderPage();
    await screen.findByTitle("0");
    expect(screen.getByRole("region", { name: "Output speed" })).toHaveTextContent("No measured streams");
    const csv = await exportCSV();
    const [, ...rows] = csv.split("\n");
    expect(rows.map(row => row.split(",")[8])).toEqual(["40", "", "", "", "", "", ""]);
  });

  it.each([["Images", "image_generation"], ["Video", "video_generation"], ["Audio", "audio_generation"], ["Reranking", "rerank"]])(
    "measures %s requests without token fields in tables or CSV", async (label, type) => {
      renderPage("/dashboard/insights?deploymentType=" + type);
      await screen.findByTitle(REQUEST_ID);
      expect(screen.getByRole("button", { name: label })).toHaveAttribute("aria-pressed", "true");
      expect(service.getSummary).toHaveBeenCalledWith(expect.objectContaining({ deployment_type: type }), expect.any(AbortSignal));
      expect(screen.queryByText(/token/i)).toBeNull();
      expect(screen.getByRole("columnheader", { name: "Total duration" })).toBeInTheDocument();
      if (type === "video_generation") expect(screen.getByText(/Queued jobs can finish later/)).toBeInTheDocument();
      expect(await exportCSV()).not.toMatch(/token/i);
    },
  );

  it("omits stream speed on OCR-only requests and retains measured text tokens", async () => {
    const current = await insightsService.getSummary({ start_time: "", end_time: "" });
    service.getSummary.mockResolvedValue({ ...current, totals: { ...current.totals, streaming_requests: 0 } });
    renderPage("/dashboard/insights?deploymentType=inference");
    await screen.findByTitle(REQUEST_ID);
    expect(screen.getByRole("button", { name: "Chat and OCR" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("region", { name: "Time to first token" })).toBeNull();
    expect(screen.getByRole("columnheader", { name: "Tokens (In/Out)" })).toBeInTheDocument();
    expect(await exportCSV()).not.toMatch(/tokens\/s|first token/i);
  });

  it("keeps generation metrics out of embedding reports", async () => {
    renderPage("/dashboard/insights?deploymentType=embedding");
    await screen.findByTitle(REQUEST_ID);
    expect(screen.queryByText("Output speed")).toBeNull();
    expect(screen.queryByText("First token")).toBeNull();
    expect(screen.getByRole("columnheader", { name: "Total duration" })).toBeInTheDocument();
    expect(await exportCSV()).not.toMatch(/tokens\/s|first token/i);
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
