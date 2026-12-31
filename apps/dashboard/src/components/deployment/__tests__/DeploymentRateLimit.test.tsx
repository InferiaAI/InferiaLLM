import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import DeploymentRateLimit from "../DeploymentRateLimit";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("@/lib/api", () => ({ default: api }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

function mount() {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <DeploymentRateLimit deploymentId="demo" />
    </QueryClientProvider>,
  );
}

beforeEach(() => vi.resetAllMocks());

it("keeps the editor unavailable while a read is pending or failed", async () => {
  api.get.mockRejectedValueOnce(new Error("Temporary outage"))
    .mockResolvedValueOnce({ data: { config_json: { rpm: 40 } } });
  mount();
  expect(screen.queryByRole("checkbox")).toBeNull();
  const retry = await screen.findByRole("button", { name: "Retry" });
  expect(screen.queryByRole("checkbox")).toBeNull();
  fireEvent.click(retry);
  expect(await screen.findByRole("spinbutton")).toHaveValue(40);
  expect(api.post).not.toHaveBeenCalled();
});

it("requires a valid rate and keeps edits on failed saves", async () => {
  api.get.mockResolvedValue({ data: { config_json: { enabled: false } } });
  api.post.mockRejectedValueOnce(new Error("Temporary outage")).mockResolvedValueOnce({});
  mount();
  fireEvent.click(await screen.findByRole("checkbox"));
  const input = screen.getByRole("spinbutton");
  const save = screen.getByRole("button", { name: "Save Changes" });
  for (const value of ["0", "-2", "1.5", ""]) {
    fireEvent.change(input, { target: { value } });
    expect(save).toBeDisabled();
  }
  fireEvent.change(input, { target: { value: "75" } });
  fireEvent.click(save);
  expect(save).toBeDisabled();
  await waitFor(() => expect(save).toBeEnabled());
  expect(input).toHaveValue(75);
  fireEvent.click(save);
  await waitFor(() => expect(input).toBeEnabled());
  expect(save).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.post).toHaveBeenLastCalledWith("/management/config", {
    policy_type: "rate_limit", deployment_id: "demo", config_json: { enabled: true, rpm: 75 },
  });
});
