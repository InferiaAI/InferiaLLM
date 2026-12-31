import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { computeApi } from "@/lib/api";
import TrainingLogs from "./TrainingLogs";

vi.mock("@/lib/api", () => ({ computeApi: { get: vi.fn() } }));

function renderLogs() {
    render(<QueryClientProvider client={new QueryClient()}><TrainingLogs deploymentId="job" /></QueryClientProvider>);
}

describe("Training logs", () => {
    it("loads standard logs immediately and refreshes on request", async () => {
        vi.mocked(computeApi.get)
            .mockResolvedValueOnce({ data: { logs: ["10%\r90%"] } })
            .mockResolvedValueOnce({ data: { logs: ["done"] } });
        renderLogs();
        expect(await screen.findByText("90%")).toBeInTheDocument();
        fireEvent.click(screen.getByLabelText("Refresh logs"));
        expect(await screen.findByText("done")).toBeInTheDocument();
    });

    it("uses the saved snapshot when a provider has no logs", async () => {
        vi.mocked(computeApi.get)
            .mockResolvedValueOnce({ data: { source: "none" } })
            .mockResolvedValueOnce({ data: { logs: ["Job finished"] } });
        renderLogs();
        expect(await screen.findByText("Job finished")).toBeInTheDocument();
        expect(computeApi.get).toHaveBeenLastCalledWith("/deployment/logs/job/persisted");
    });
});
