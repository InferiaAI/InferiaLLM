import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import Organization from "./Organization";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), patch: vi.fn(), canEdit: true }));
vi.mock("@/lib/api", () => ({ default: api }));
vi.mock("@/context/AuthContext", () => ({
  useAuth: () => ({ user: { org_id: "a" }, hasPermission: () => api.canEdit }),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const quota = "/management/config/quota";
const me = "/management/organizations/me";
const org = { id: "a", name: "Example", log_payloads: false, api_key: "never-cache" };
const limits = { request_limit: 12, token_limit: 1000 };
const rows = Array.from({ length: 26 }, (_, i) => ({
  key_name: "Key " + (i + 1), key_prefix: "shared", requests: i, tokens: i * 100,
}));

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<QueryClientProvider client={client}><Organization /></QueryClientProvider>);
  return client;
}

function serve(settings: object = limits, fail = "") {
  api.get.mockImplementation(async (url: string, options) => {
    if (url === fail) throw new Error("Offline");
    if (url === me) return { data: org };
    if (url === quota) return { data: { policy_type: "quota", config_json: settings } };
    const { offset, limit } = options.params;
    return { data: rows.slice(offset, offset + limit) };
  });
}

const requests = () => screen.getByRole("spinbutton", { name: "Requests" });
const logging = () => screen.getByRole("checkbox", { name: "Save request content" });
const save = () => screen.getByRole("button", { name: "Save limits" });
async function ready() {
  await waitFor(() => expect(requests()).toBeEnabled());
}

describe("Organization", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    api.canEdit = true;
    serve();
  });

  it("shows no invented limits during loading or a failed read and supports retry", async () => {
    serve(limits, quota);
    const client = mount();
    expect(screen.queryByRole("spinbutton")).toBeNull();
    const retry = await screen.findByRole("button", { name: "Try again" });
    expect(screen.queryByRole("checkbox")).toBeNull();
    serve();
    fireEvent.click(retry);
    await ready();
    expect(requests()).toHaveValue(12);
    expect(JSON.stringify(client.getQueryData(["organization-settings", "a"]))).not.toContain("never-cache");
  });

  it("blocks edits on a usage error until a successful retry", async () => {
    serve(limits, quota + "/usage");
    mount();
    const retry = await screen.findByRole("button", { name: "Retry usage" });
    expect(requests()).toBeDisabled();
    expect(logging()).toBeDisabled();
    serve();
    fireEvent.click(retry);
    await ready();
  });

  it("requires both positive whole limits for an unset policy", async () => {
    serve({ enabled: false });
    mount();
    await ready();
    expect(requests()).toHaveValue(null);
    fireEvent.change(requests(), { target: { value: "15" } });
    expect(save()).toBeDisabled();
    for (const value of ["0", "1.5", "-2", "9007199254740992"]) {
      fireEvent.change(screen.getByRole("spinbutton", { name: "Tokens" }), { target: { value } });
      expect(save()).toBeDisabled();
    }
  });

  it("prevents duplicate submissions and concurrent logging updates", async () => {
    let finish!: () => void;
    api.post.mockReturnValue(new Promise<void>(resolve => { finish = resolve; }));
    mount();
    await ready();
    expect(save()).toBeDisabled();
    fireEvent.change(requests(), { target: { value: "45" } });
    const form = requests().closest("form")!;
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(api.post).toHaveBeenCalledWith("/management/config", {
      policy_type: "quota", config_json: { request_limit: 45, token_limit: 1000 },
    });
    expect(logging()).toBeDisabled();
    finish();
    await ready();
    expect(requests()).toHaveValue(45);
    expect(save()).toBeDisabled();
  });

  it("keeps unsaved limits available for retry after a failed write", async () => {
    api.post.mockRejectedValueOnce(new Error("Failed")).mockResolvedValueOnce({ data: { status: "success" } });
    mount();
    await ready();
    fireEvent.change(requests(), { target: { value: "35" } });
    fireEvent.click(save());
    await ready();
    expect(requests()).toHaveValue(35);
    expect(save()).toBeEnabled();
    fireEvent.click(save());
    await ready();
    expect(save()).toBeDisabled();
    expect(api.post).toHaveBeenCalledTimes(2);
  });

  it("retains the previous logging preference until the server confirms the change", async () => {
    api.patch.mockRejectedValueOnce(new Error("Failed")).mockResolvedValueOnce({ data: { ...org, log_payloads: true } });
    mount();
    await ready();
    fireEvent.click(logging());
    expect(logging()).toBeDisabled();
    await ready();
    expect(logging()).not.toBeChecked();
    fireEvent.click(logging());
    await waitFor(() => expect(logging()).toBeChecked());
    expect(api.patch).toHaveBeenLastCalledWith(me, { log_payloads: true });
  });

  it("shows 25 keys per page and only uses the extra key for pagination", async () => {
    mount();
    await screen.findByText("Key 25");
    expect(screen.queryByText("Key 26")).toBeNull();
    expect(api.get).toHaveBeenCalledWith(quota + "/usage", { params: { limit: 26, offset: 0 } });
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByText("Key 26");
    expect(api.get).toHaveBeenCalledWith(quota + "/usage", { params: { limit: 26, offset: 25 } });
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Previous" }));
    await screen.findByText("Key 1");
  });

  it("keeps viewers read-only", async () => {
    api.canEdit = false;
    mount();
    await screen.findByText("Key 1");
    expect(requests()).toBeDisabled();
    expect(logging()).toBeDisabled();
    fireEvent.submit(requests().closest("form")!);
    expect(api.post).not.toHaveBeenCalled();
  });
});
