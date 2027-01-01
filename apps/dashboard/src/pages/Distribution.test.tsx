import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import Distribution from "./Distribution";

const api = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn(), post: vi.fn() }));
vi.mock("@/lib/api", () => ({ default: api }));

const account = {
  account_id: "id-1", email: "partner@example.com", kind: "distributor", active: true, key_prefix: "ihk_prefix",
  available_micros: "33000000", total_spent_micros: "12340000", total_requests: "23", model_ids: null, pending_limit: null,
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
    expect(screen.getByLabelText("partner-model")).not.toBeChecked();
    fireEvent.change(screen.getByLabelText("Distributor email"), { target: { value: account.email } });
    expect(screen.getByText("Issue key")).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Model access"), { target: { value: "all" } });
    expect(screen.getByText("Includes future models published for distributors.")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Issue key"));
    expect(api.post).toHaveBeenCalledWith("/hosted/admin/distributors", { email: account.email });
    await screen.findByText("one-time-key");
    expect(screen.getByText("All current and future distributor models")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Done"));
    expect(screen.queryByText("one-time-key")).toBeNull();
  });

  it("can restrict a key to published distributor models without granting empty or customer-only access", async () => {
    api.get.mockResolvedValueOnce({ data: { ...report, models: [
      ...report.models,
      { id: "shared", distributor: true, public: true },
      { id: "private-sale", distributor: false, public: true },
    ] } });
    api.post.mockResolvedValueOnce({ data: { ...account, model_ids: ["shared"], api_key: "limited" } });
    render(<Distribution />);
    fireEvent.click(await screen.findByText("Distributors"));
    fireEvent.change(screen.getByLabelText("Distributor email"), { target: { value: account.email } });
    expect(screen.getByLabelText("Model access")).toHaveValue("selected");
    expect(screen.queryByLabelText("private-sale")).toBeNull();
    expect(screen.getByText("Issue key")).toBeDisabled();
    fireEvent.click(screen.getByRole("checkbox", { name: "partner-model" }));
    fireEvent.click(screen.getByLabelText("shared"));
    fireEvent.click(screen.getByRole("checkbox", { name: "partner-model" }));
    fireEvent.click(screen.getByText("Issue key"));
    expect(api.post).toHaveBeenCalledWith("/hosted/admin/distributors", { email: account.email, model_ids: ["shared"] });
    await screen.findByText("limited");
    expect(screen.getByText("shared")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Done"));
    expect(screen.getByLabelText("Model access")).toHaveValue("selected");
    expect(screen.getByLabelText("shared")).not.toBeChecked();
    expect(screen.getByLabelText("Distributor email")).toHaveValue("");
  });

  it("does not retry with full access when the catalog changes before issuance", async () => {
    api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: "private" } } });
    render(<Distribution />);
    fireEvent.click(await screen.findByText("Distributors"));
    fireEvent.change(screen.getByLabelText("Distributor email"), { target: { value: account.email } });
    fireEvent.click(screen.getByRole("checkbox", { name: "partner-model" }));
    fireEvent.click(screen.getByText("Issue key"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Check the email and selected models");
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("checkbox", { name: "partner-model" })).toBeChecked();
  });

  it("updates access on an existing key and shows the result after refreshing", async () => {
    await manage();
    fireEvent.click(screen.getByText("Edit access"));
    expect(screen.getByText("Save access")).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Change model access"), { target: { value: "selected" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "partner-model" }));
    const updated = { ...account, model_ids: ["partner-model"] };
    api.put.mockResolvedValueOnce({ data: updated });
    api.get.mockResolvedValueOnce({ data: { accounts: [updated], total: 1 } });
    fireEvent.click(screen.getByText("Save access"));
    expect(api.put).toHaveBeenCalledWith("/hosted/admin/distributors/id-1/models", { model_ids: ["partner-model"] });
    await screen.findByText("Model access updated for partner@example.com.");
    fireEvent.click(await screen.findByText("Manage"));
    fireEvent.click(screen.getByText("Edit access"));
    expect(screen.getByRole("checkbox", { name: "partner-model" })).toBeChecked();
    expect(screen.getByText("Save access")).toBeDisabled();
    fireEvent.click(screen.getByText("Cancel"));
    expect(api.put).toHaveBeenCalledTimes(1);
  });

  it("requires explicit removal of unavailable models and confirms access to future listings", async () => {
    api.get.mockImplementation(path => path.includes("kind=distributor")
      ? Promise.resolve({ data: { accounts: [{ ...account, model_ids: ["retired"] }], total: 1 } }) : get(path));
    await manage();
    fireEvent.click(screen.getByText("Edit access"));
    expect(screen.getByLabelText("retired (unavailable)")).toBeChecked();
    fireEvent.click(screen.getByRole("checkbox", { name: "partner-model" }));
    expect(screen.getByText("Save access")).toBeDisabled();
    fireEvent.click(screen.getByLabelText("retired (unavailable)"));
    expect(screen.getByText("Save access")).toBeEnabled();
    fireEvent.change(screen.getByLabelText("Change model access"), { target: { value: "all" } });
    vi.mocked(window.confirm).mockReturnValueOnce(false);
    fireEvent.click(screen.getByText("Save access"));
    expect(api.put).not.toHaveBeenCalled();
    api.put.mockResolvedValueOnce({ data: { ...account, model_ids: null } });
    fireEvent.click(screen.getByText("Save access"));
    expect(api.put).toHaveBeenCalledWith("/hosted/admin/distributors/id-1/models", { model_ids: null });
    await screen.findByText("Model access updated for partner@example.com.");
  });

  it("keeps selected models when filtering a large list and enforces the 256 model limit", async () => {
    const models = Array.from({ length: 257 }, (_, i) => ({ id: "chat-" + i, distributor: true, public: false }));
    const model_ids = models.slice(0, 256).map(model => model.id);
    api.get.mockResolvedValueOnce({ data: { ...report, models } }).mockImplementation(path => path.includes("kind=distributor")
      ? Promise.resolve({ data: { accounts: [{ ...account, model_ids }], total: 1 } }) : get(path));
    await manage();
    fireEvent.click(screen.getByText("Edit access"));
    const filter = screen.getByRole("searchbox", { name: "Filter models" });
    fireEvent.change(filter, { target: { value: "CHAT-256" } });
    expect(screen.getByRole("checkbox", { name: "chat-256" })).toBeDisabled();
    fireEvent.change(filter, { target: { value: "chat-255" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "chat-255" }));
    fireEvent.change(filter, { target: { value: "chat-256" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "chat-256" }));
    api.put.mockResolvedValueOnce({});
    fireEvent.click(screen.getByText("Save access"));
    expect(api.put).toHaveBeenCalledWith("/hosted/admin/distributors/id-1/models",
      { model_ids: [...model_ids.slice(0, 255), "chat-256"] });
    await screen.findByText("Model access updated for partner@example.com.");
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

  it("sets a distributor limit only for positive whole numbers up to 100,000", async () => {
    await manage();
    fireEvent.click(screen.getByText("Open request limit · None"));
    expect(screen.queryByText("Remove limit")).toBeNull();
    const input = screen.getByLabelText("Maximum open requests");
    for (const value of ["0", "-3", "1.5", "1e2", "100001", "1000000", ""]) {
      fireEvent.change(input, { target: { value } });
      expect(screen.getByText("Save limit")).toBeDisabled();
    }
    fireEvent.change(input, { target: { value: "100000" } });
    api.put.mockResolvedValueOnce({});
    fireEvent.click(screen.getByText("Save limit"));
    expect(api.put).toHaveBeenCalledWith("/hosted/admin/accounts/id-1/limit", { pending_limit: 100000 });
    await screen.findByText("Limit updated for partner@example.com.");
  });

  it("only removes a customer limit after explicit confirmation", async () => {
    const customer = { ...account, kind: "customer", account_id: "customer", email: "user@example.com", pending_limit: 1 };
    api.get.mockImplementation(path => path.includes("kind=customer")
      ? Promise.resolve({ data: { accounts: [customer], total: 1 } }) : get(path));
    render(<Distribution />);
    fireEvent.click(await screen.findByText("Manage"));
    expect(screen.queryByText("Edit access")).toBeNull();
    fireEvent.click(screen.getByText("Open request limit · 1"));
    expect(screen.getByLabelText("Maximum open requests")).toHaveValue("1");
    expect(screen.getByText("Save limit")).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Maximum open requests"), { target: { value: "" } });
    expect(screen.getByText("Save limit")).toBeDisabled();
    vi.mocked(window.confirm).mockReturnValueOnce(false);
    fireEvent.click(screen.getByText("Remove limit"));
    expect(api.put).not.toHaveBeenCalled();
    api.put.mockResolvedValueOnce({});
    fireEvent.click(screen.getByText("Remove limit"));
    expect(api.put).toHaveBeenCalledWith("/hosted/admin/accounts/customer/limit", { pending_limit: null });
    await screen.findByText("Limit removed for user@example.com.");
  });

  it("reports a stale account without claiming the limit was applied", async () => {
    api.put.mockRejectedValueOnce({ response: { status: 404 } });
    await manage();
    fireEvent.click(screen.getByText("Open request limit · None"));
    fireEvent.change(screen.getByLabelText("Maximum open requests"), { target: { value: "1" } });
    fireEvent.click(screen.getByText("Save limit"));
    expect(await screen.findByRole("alert")).toHaveTextContent("inactive or unavailable");
    expect(screen.getByLabelText("Maximum open requests")).toHaveValue("1");
  });

  it("requires confirmation for suspension and rotation", async () => {
    api.post.mockResolvedValueOnce({ data: { api_key: "new-key", model_ids: ["rotated-model"] } });
    await manage();
    vi.mocked(window.confirm).mockReturnValueOnce(false).mockReturnValueOnce(false);
    fireEvent.click(screen.getByText("Suspend account"));
    fireEvent.click(screen.getByText("Rotate key"));
    expect(api.post).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Rotate key"));
    expect(api.post).toHaveBeenCalledWith("/hosted/admin/distributors/id-1/keys/rotate");
    await screen.findByText("new-key");
    expect(screen.getByText("rotated-model")).toBeInTheDocument();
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
