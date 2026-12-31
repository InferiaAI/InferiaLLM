import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Models from "@/pages/Models";
import { deleteModel, listModels, type CachedModel } from "@/services/modelService";

vi.mock("@/services/modelService", () => ({ listModels: vi.fn(), deleteModel: vi.fn() }));

let isSuperadmin = true;
let permissions: string[];
vi.mock("@/context/AuthContext", () => ({
  useAuth: () => ({ isSuperadmin, hasPermission: (key: string) => permissions.includes(key) }),
}));

const cached: CachedModel = {
  id: "m1", source: "hf", model_id: "team/language", revision: "abc1234",
  status: "cached", bytes_total: 2 ** 30, bytes_done: 2 ** 30, engine_hint: "vllm",
};
const download: CachedModel = {
  ...cached, id: "m2", model_id: "team/embedding", status: "downloading", bytes_done: 2 ** 29,
};

function openCache() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/dashboard/models"]}>
        <Routes>
          <Route path="/dashboard" element={<p>Dashboard</p>} />
          <Route path="/dashboard/models" element={<Models />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(listModels).mockResolvedValue([cached, download]);
  vi.mocked(deleteModel).mockResolvedValue(undefined);
  isSuperadmin = true;
  permissions = ["model:list", "model:delete", "model:add"];
});

afterEach(() => { vi.restoreAllMocks(); });

describe("Model cache", () => {
  it("shows local files and progress with no model browser", async () => {
    openCache();
    expect(screen.getByRole("heading", { name: "Model cache" })).toBeInTheDocument();
    expect(await screen.findByText(cached.model_id)).toBeInTheDocument();
    expect(screen.getByText("cached")).toBeInTheDocument();
    expect(screen.getByText("1.0 GiB on disk")).toBeInTheDocument();
    expect(screen.getByText("downloading")).toBeInTheDocument();
    expect(screen.getByText("512.0 MiB / 1.0 GiB")).toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: /team\/embedding/ })).toHaveValue(50);
    expect(screen.queryByText(/add model|import model/i)).not.toBeInTheDocument();
  });

  it("withholds percentages when the download size is unknown", async () => {
    vi.mocked(listModels).mockResolvedValue([{ ...download, bytes_total: 0 }]);
    openCache();
    await screen.findByText(download.model_id);
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
    expect(screen.queryByText("0%")).not.toBeInTheDocument();
  });

  it("displays a failed transfer's reason", async () => {
    vi.mocked(listModels).mockResolvedValue([{ ...download, status: "error", error: "Download failed" }]);
    openCache();
    expect(await screen.findByText("Download failed")).toBeInTheDocument();
  });

  it("can refresh an empty cache after a deployment starts", async () => {
    vi.mocked(listModels).mockResolvedValueOnce([]);
    openCache();
    await screen.findByText("No cached models yet.");
    await userEvent.click(screen.getByRole("button", { name: "Refresh cache" }));
    expect(await screen.findByText(download.model_id)).toBeInTheDocument();
  });

  it("does not show an empty state while loading", () => {
    vi.mocked(listModels).mockReturnValue(new Promise(() => {}));
    openCache();
    expect(screen.getByRole("status")).toHaveTextContent("Loading model cache");
    expect(screen.queryByText("No cached models yet.")).not.toBeInTheDocument();
  });

  it("lets the operator retry after a failed read", async () => {
    vi.mocked(listModels).mockRejectedValueOnce(new Error("Offline"));
    openCache();
    await screen.findByRole("alert");
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText(cached.model_id)).toBeInTheDocument();
  });

  it("redirects an organization admin without fetching the shared cache", async () => {
    isSuperadmin = false;
    openCache();
    expect(await screen.findByText("Dashboard")).toBeInTheDocument();
    expect(listModels).not.toHaveBeenCalled();
  });

  it("requires list permission even for a superadmin", async () => {
    permissions = ["model:delete"];
    openCache();
    expect(await screen.findByText("Dashboard")).toBeInTheDocument();
    expect(listModels).not.toHaveBeenCalled();
  });

  it("keeps the cache read-only without delete permission", async () => {
    permissions = ["model:list"];
    openCache();
    await screen.findByText(cached.model_id);
    expect(screen.queryByRole("button", { name: /delete/i })).not.toBeInTheDocument();
  });

  it("names the model in a shared-cache warning before removing the confirmed copy", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    openCache();
    await userEvent.click(await screen.findByRole("button", { name: /Delete team\/language/ }));
    expect(confirm).toHaveBeenCalledWith(expect.stringMatching(/team\/language.*all organizations/));
    await waitFor(() => expect(deleteModel).toHaveBeenCalledWith(cached.id));
    await waitFor(() => expect(listModels).toHaveBeenCalledTimes(2));
  });

  it("honors cancellation", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(false);
    openCache();
    await userEvent.click(await screen.findByRole("button", { name: /Delete team\/language/ }));
    expect(deleteModel).not.toHaveBeenCalled();
  });
});
