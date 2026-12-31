import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({
  computeApi: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
}));

const auth = vi.hoisted(() => ({ writable: true }));
vi.mock("@/context/AuthContext", () => ({
  useAuth: () => ({
    user: { org_id: "org-1" },
    organizations: [],
    hasPermission: () => auth.writable,
  }),
}));

import { computeApi } from "@/lib/api";
import Deployments from "./Deployments";

const api = computeApi as unknown as Record<"get" | "post" | "delete", ReturnType<typeof vi.fn>>;

function renderWithState(state: string, route = "/dashboard/deployments") {
  api.get.mockResolvedValue({
    data: { deployments: [{ deployment_id: "dep-1", model_name: "qwen", state }] },
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[route]}>
        <Deployments />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  auth.writable = true;
  api.post.mockResolvedValue({ data: {} });
  vi.spyOn(window, "confirm").mockReturnValue(true);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.clearAllMocks();
});

describe("Deployments actions", () => {
  it("distinguishes access to an external endpoint from running the server", async () => {
    api.get.mockResolvedValueOnce({ data: { deployments: [{
      deployment_id: "dep-1", model_name: "qwen", state: "RUNNING", is_external: true, engine: "openai",
    }] } });
    renderWithState("RUNNING");
    expect(await screen.findByText("External endpoint")).toBeInTheDocument();
    expect(screen.getByText("Enabled")).toBeInTheDocument();
    expect(screen.queryByText("openai")).toBeNull();
    vi.mocked(window.confirm).mockReturnValue(false);
    await userEvent.click(screen.getByRole("button", { name: "Disable" }));
    expect(window.confirm).toHaveBeenCalledWith(expect.stringContaining("server will keep running"));
    expect(api.post).not.toHaveBeenCalled();
  });

  it("offers Stop for a deployment waiting on its node, and stops it", async () => {
    renderWithState("PENDING_NODE");
    const [stop] = await screen.findAllByRole("button", { name: "Stop" });
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();

    await userEvent.click(stop);

    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith("/deployment/terminate", { deployment_id: "dep-1" }));
  });

  it("offers Start and Delete, not Stop, once a deployment has ended", async () => {
    renderWithState("STOPPED");
    await screen.findAllByRole("button", { name: "Start" });
    expect(screen.getAllByRole("button", { name: "Delete" }).length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
  });

  it("links to details and omits write controls for read-only users", async () => {
    auth.writable = false;
    renderWithState("STOPPED");
    expect(await screen.findByRole("link", { name: "qwen" })).toHaveAttribute("href", "/dashboard/deployments/dep-1");
    expect(screen.queryByRole("link", { name: "New deployment" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Start" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
  });

  it("names the deployment in destructive confirmations and respects cancellation", async () => {
    vi.mocked(window.confirm).mockReturnValue(false);
    renderWithState("FAILED");
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }));
    expect(window.confirm).toHaveBeenCalledWith(expect.stringContaining("qwen"));
    expect(api.delete).not.toHaveBeenCalled();
  });

  it("distinguishes an unavailable list from an empty deployment history", async () => {
    api.get.mockRejectedValueOnce(new Error("unavailable"));
    renderWithState("RUNNING");
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load deployments");
    expect(screen.queryByText("No deployments yet")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Running")).toBeInTheDocument();
  });

  it("resets a filtered URL with no matches and retains the deployment action", async () => {
    renderWithState("PENDING_NODE", "/dashboard/deployments?q=other&page=3");
    await userEvent.click(await screen.findByRole("button", { name: "Clear search" }));
    expect(screen.getByRole("searchbox", { name: "Search deployments" })).toHaveValue("");
    expect(screen.getByText("Pending node")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument();
  });

  it("offers the next API batch when a matching model is outside the loaded results", async () => {
    api.get.mockResolvedValueOnce({ data: {
      deployments: [{ deployment_id: "dep-0", model_name: "test", state: "RUNNING" }],
      total: 2,
    } });
    renderWithState("READY", "/dashboard/deployments?q=qwen");
    await userEvent.click(await screen.findByRole("button", { name: /Load more deployments/ }));
    expect(await screen.findByRole("link", { name: "qwen" })).toBeInTheDocument();
    expect(api.get).toHaveBeenLastCalledWith("/deployment/deployments", {
      params: { org_id: "org-1", limit: 500, offset: 1 }, signal: expect.any(AbortSignal),
    });
  });

  it("paginates rows, filters by engine and returns to page one", async () => {
    api.get.mockResolvedValueOnce({ data: {
      deployments: Array.from({ length: 21 }, (_, index) => ({
        deployment_id: String(index), model_name: "member-" + index,
        engine: index === 0 ? "vllm" : "ollama", state: "READY",
      })),
    } });
    renderWithState("READY");
    await userEvent.click(await screen.findByRole("button", { name: "Next" }));
    expect(screen.getByRole("link", { name: "member-20" })).toBeInTheDocument();
    await userEvent.type(screen.getByRole("searchbox"), "vllm");
    expect(screen.getByRole("link", { name: "member-0" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "member-20" })).toBeNull();
  });
});
