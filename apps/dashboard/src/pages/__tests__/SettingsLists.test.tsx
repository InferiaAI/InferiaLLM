import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import ApiKeys from "../ApiKeys";
import AuditLogs from "../Settings/AuditLogs";

const get = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ default: { get } }));
vi.mock("@/context/AuthContext", () => ({ useAuth: () => ({
  user: { org_id: "a", user_id: "viewer" }, hasPermission: () => false,
}) }));

beforeEach(() => vi.resetAllMocks());

it("waits for Filter before changing the audit search", async () => {
  get.mockResolvedValue({ data: [] });
  render(<QueryClientProvider client={new QueryClient()}><AuditLogs /></QueryClientProvider>);
  await screen.findByText("No audit logs found");
  fireEvent.change(screen.getByPlaceholderText(/user.login/), { target: { value: "auth.login" } });
  expect(get).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "Filter" }));
  await screen.findByText("No audit logs found");
  expect(get).toHaveBeenCalledTimes(2);
  expect(get.mock.calls[1][1].params.get("action")).toBe("auth.login");
});

it("distinguishes API key read failures from empty results and supports retry", async () => {
  get.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({ data: [], headers: {} });
  render(<QueryClientProvider client={new QueryClient()}><ApiKeys /></QueryClientProvider>);
  const retry = await screen.findByRole("button", { name: "Retry" });
  expect(screen.queryByText("No API keys yet")).toBeNull();
  fireEvent.click(retry);
  await screen.findByText("No API keys yet");
  expect(get).toHaveBeenCalledWith("/management/api-keys", expect.objectContaining({ params: { skip: 0, limit: 20 } }));
});

it("uses the organization total to browse API keys past the first page", async () => {
  const keys = Array.from({ length: 21 }, (_, i) => ({
    id: String(i), name: "Key " + (i + 1), prefix: "sk-", is_active: true, created_at: "2026-01-01T00:00:00Z",
  }));
  get.mockImplementation(async (_, { params }) => ({
    data: keys.slice(params.skip, params.skip + params.limit), headers: { "x-total-count": "21" },
  }));
  render(<QueryClientProvider client={new QueryClient()}><ApiKeys /></QueryClientProvider>);
  await screen.findByText("Page 1 of 2");
  expect(screen.queryByText("Key 21")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Next page" }));
  await screen.findByText("Key 21");
  expect(screen.getByText("Showing 21-21 of 21 items")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Next page" })).toBeDisabled();
  expect(get).toHaveBeenLastCalledWith("/management/api-keys", expect.objectContaining({ params: { skip: 20, limit: 20 } }));
  fireEvent.click(screen.getByRole("button", { name: "Previous page" }));
  await screen.findByText("Key 1");
});
