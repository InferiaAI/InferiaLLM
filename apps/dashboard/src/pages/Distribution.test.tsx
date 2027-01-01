import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import Distribution from "./Distribution";

const api = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn(), post: vi.fn() }));
vi.mock("@/lib/api", () => ({ default: api }));

const account = {
  account_id: "id-1", email: "partner@example.com", kind: "distributor", active: true, key_prefix: "ihk_prefix",
  available_micros: "33000000", total_spent_micros: "12340000", total_requests: "23",
};
const report = {
  days: 7, public_origin: "https://serve.example.com",
  models: [{ id: "partner-model", public: false, distributor: true }],
  channels: [{ kind: "customer", requests: 9, settled: 6, pending: 1, refunded: 2,
    prompt_tokens: 1500, completion_tokens: 120, amount_micros: "9007199254740993" }],
};

function get(path: string) {
  if (path.startsWith("/hosted/admin/report")) return Promise.resolve({ data: { ...report, days: Number(path.split("=")[1]) } });
  if (path === "/hosted/admin/signup") return Promise.resolve({ data: { mode: "invite", pending_invitations: 2 } });
  if (path.includes("kind=distributor")) return Promise.resolve({ data: { accounts: [account], total: 1 } });
  if (path.includes("kind=customer")) return Promise.resolve({ data: { accounts: [], total: 0 } });
  throw Error(path);
}

beforeEach(() => {
  api.get.mockReset().mockImplementation(get);
  api.post.mockReset();
  api.put.mockReset();
  vi.spyOn(window, "confirm").mockReturnValue(true);
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function manage() {
  render(<Distribution />);
  fireEvent.click(await screen.findByText("Distributors"));
  fireEvent.click(await screen.findByText("Manage"));
}

describe("Distribution", () => {
  it("explains how to install the optional server extension on 404", async () => {
    api.get.mockRejectedValueOnce({ response: { status: 404 } });
    render(<Distribution />);
    await screen.findByText("pip install ./plugins/hosted");
    expect(screen.queryByText("Save access")).toBeNull();
  });

  it("handles report errors without inventing totals or exposing response data", async () => {
    api.get.mockRejectedValueOnce({ response: { status: 500, data: { detail: "private" } } });
    render(<Distribution />);
    expect(await screen.findByRole("alert")).not.toHaveTextContent("private");
    expect(screen.queryByText("$0.00")).toBeNull();
    fireEvent.click(screen.getByText("Retry"));
    fireEvent.click(await screen.findByText("Traffic & charges"));
    expect(screen.getByText("$9,007,199,254.740993")).toBeInTheDocument();
    expect(screen.getByText("Released")).toBeInTheDocument();
    expect(screen.getAllByText("Unavailable")).toHaveLength(7);
    fireEvent.change(screen.getByLabelText("Report period"), { target: { value: "30" } });
    await screen.findByText("Released");
    expect(api.get).toHaveBeenCalledWith("/hosted/admin/report?days=30", expect.anything());
  });

  it("uses only a configured public origin for partner URLs", async () => {
    api.get.mockResolvedValueOnce({ data: { ...report, public_origin: null } });
    render(<Distribution />);
    expect(await screen.findByText("Open local portal")).toHaveAttribute("href", "/api/hosted/");
    fireEvent.click(screen.getByText("Distributors"));
    await screen.findByText("INFERIA_HOSTED_PUBLIC_ORIGIN");
    expect(screen.queryByText(/\/v1\/models/)).toBeNull();
  });

  it("confirms opening registration before invalidating unused codes", async () => {
    render(<Distribution />);
    const mode = await screen.findByLabelText("Who can sign up");
    fireEvent.change(mode, { target: { value: "public" } });
    vi.mocked(window.confirm).mockReturnValueOnce(false);
    fireEvent.click(screen.getByText("Save access"));
    expect(api.put).not.toHaveBeenCalled();
    api.put.mockResolvedValueOnce({});
    fireEvent.click(screen.getByText("Save access"));
    expect(api.put).toHaveBeenCalledWith("/hosted/admin/signup", { mode: "public" });
    await screen.findByLabelText("Invitation emails");
  });

  it("imports a quoted CSV, normalizes and deduplicates addresses, then clears codes", async () => {
    api.post.mockResolvedValueOnce({ data: {
      invitations: [{ email: "a@example.com", token: "one-time-token", expires_at: "2027-01-01T00:00:00Z" }],
      skipped: ["b@example.com"],
    } });
    render(<Distribution />);
    const input = await screen.findByLabelText("Import email CSV or text");
    const file = { size: 65, text: async () => 'email\r\n"A@example.com"\r\na@example.com\r\nb@example.com' };
    fireEvent.change(input, { target: { files: [file] } });
    fireEvent.click(await screen.findByText("Generate codes (2)"));
    expect(api.post).toHaveBeenCalledWith("/hosted/admin/invitations", { emails: ["a@example.com", "b@example.com"] });
    await screen.findByText("one-time-token");
    expect(screen.getByText(/Already registered/)).toHaveTextContent("b@example.com");
    fireEvent.click(screen.getByText("Done"));
    expect(screen.queryByText("one-time-token")).toBeNull();
  });

  it("creates one partner key and shows separate listing steps and approved model IDs", async () => {
    api.post.mockResolvedValueOnce({ data: { ...account, api_key: "one-time-key" } });
    render(<Distribution />);
    fireEvent.click(await screen.findByText("Distributors"));
    await screen.findByText("partner@example.com");
    expect(screen.getByText(/fixed-price tasks such as OCR or reranking/)).toHaveTextContent("Append the returned path to /api/hosted");
    expect(screen.getByText("https://serve.example.com/api/hosted/v1/services")).toBeInTheDocument();
    expect(screen.getByText("https://serve.example.com/api/hosted/v1/models")).toBeInTheDocument();
    expect(screen.getByText("https://serve.example.com/api/hosted/v1/chat/completions")).toBeInTheDocument();
    expect(screen.getByText("partner-model")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Distributor email"), { target: { value: account.email } });
    fireEvent.click(screen.getByText("Issue key"));
    expect(api.post).toHaveBeenCalledWith("/hosted/admin/distributors", { email: account.email });
    await screen.findByText("one-time-key");
    fireEvent.click(screen.getByText("Done"));
    expect(screen.queryByText("one-time-key")).toBeNull();
  });

  it("checks amounts, converts exact micros and distinguishes an idempotent replay", async () => {
    api.post.mockResolvedValueOnce({ data: { credited: false } });
    await manage();
    const input = screen.getByLabelText("Amount (USD)");
    fireEvent.change(screen.getByLabelText("Unique reference"), { target: { value: "order:123" } });
    fireEvent.change(input, { target: { value: "1.0000001" } });
    expect(screen.getByText("Add credit")).toBeDisabled();
    fireEvent.change(input, { target: { value: "21.000001" } });
    fireEvent.click(screen.getByText("Add credit"));
    expect(api.post).toHaveBeenCalledWith("/hosted/admin/credits", {
      account_id: "id-1", amount_micros: 21000001, reference: "order:123",
    });
    await screen.findByText(/Already credited/);
  });

  it("requires confirmation for suspension and rotation", async () => {
    api.post.mockResolvedValueOnce({ data: { api_key: "new-key" } });
    await manage();
    vi.mocked(window.confirm).mockReturnValueOnce(false).mockReturnValueOnce(false);
    fireEvent.click(screen.getByText("Suspend account"));
    fireEvent.click(screen.getByText("Rotate key"));
    expect(api.post).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Rotate key"));
    expect(api.post).toHaveBeenCalledWith("/hosted/admin/distributors/id-1/keys/rotate");
    await screen.findByText("new-key");
  });

  it("downloads monthly usage from the selected account", async () => {
    await manage();
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    vi.stubGlobal("URL", { createObjectURL: () => "blob:report", revokeObjectURL: vi.fn() });
    api.get.mockResolvedValueOnce({ data: new Blob(["csv"]) });
    fireEvent.change(screen.getByLabelText("Usage statement (UTC)"), { target: { value: "2025-01" } });
    fireEvent.click(screen.getByText("Download CSV"));
    expect(api.get).toHaveBeenCalledWith("/hosted/admin/distributors/id-1/statement", { params: { month: "2025-01" }, responseType: "blob" });
    await waitFor(() => expect(click).toHaveBeenCalled());
  });
});
