import { beforeEach, expect, it, vi } from "vitest";
import { insightsService } from "./insightsService";

const get = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ default: { get } }));
const range = { start_time: "2026-12-24T00:00:00Z", end_time: "2026-12-31T00:00:00Z" };

beforeEach(() => get.mockReset());

it("keeps a full dashboard refresh within one reporting slot", async () => {
    let active = 0;
    let peak = 0;
    get.mockImplementation(async () => {
        peak = Math.max(peak, ++active);
        await Promise.resolve();
        active--;
        return { data: {} };
    });

    await Promise.all([
        insightsService.getSummary(range),
        insightsService.getTimeseries({ ...range, granularity: "day" }),
        insightsService.getTopIps(range),
        insightsService.getTopModels(range),
        insightsService.getLogs(range),
    ]);
    expect(peak).toBe(1);
    expect(get).toHaveBeenCalledTimes(5);
});

it("skips obsolete reads and releases the slot when a report fails", async () => {
    const old = new AbortController();
    get.mockRejectedValueOnce(new Error("unavailable")).mockResolvedValueOnce({ data: { items: [] } });
    const summary = insightsService.getSummary(range);
    const stale = insightsService.getTopIps(range, old.signal);
    const history = insightsService.getLogs(range);
    old.abort();
    await expect(summary).rejects.toThrow("unavailable");
    await expect(stale).rejects.toMatchObject({ name: "AbortError" });
    await expect(history).resolves.toEqual({ items: [] });
    expect(get.mock.calls.map(([url]) => url)).toEqual([
        "/management/insights/summary", "/management/insights/logs",
    ]);
});
