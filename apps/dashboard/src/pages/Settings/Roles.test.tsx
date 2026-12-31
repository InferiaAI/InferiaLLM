import { render, screen, fireEvent } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { rbacService } from "@/services/rbacService";
import { ConfigService } from "@/services/configService";
import Roles from "./Roles";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() }));
vi.mock("@/lib/api", () => ({ default: api, computeApi: {} }));
vi.mock("@/context/AuthContext", () => ({
  useAuth: () => ({ isSuperadmin: true, hasPermission: () => true }),
}));

beforeEach(() => {
  vi.resetAllMocks();
  api.get.mockResolvedValue({ data: [] });
  api.post.mockResolvedValue({ data: {} });
  api.delete.mockResolvedValue({ data: {} });
  api.put.mockResolvedValue({ data: {} });
});

it("rejects invalid role names before submitting and trims new roles", async () => {
  render(<Roles />);
  fireEvent.click(await screen.findByRole("button", { name: "Create Role" }));
  const field = screen.getByLabelText("Role Name");
  const save = screen.getByRole("button", { name: "Save" });
  for (const value of ["  ", "..", " . ", "a/b", "a\\b"]) {
    fireEvent.change(field, { target: { value } });
    expect(save).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent("slashes");
    fireEvent.submit(field.closest("form")!);
  }
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.change(field, { target: { value: "  Team #1?  " } });
  fireEvent.click(save);
  expect(api.post).toHaveBeenCalledWith("/admin/roles", expect.objectContaining({ name: "Team #1?" }));
});

it("encodes role and token names once on update and delete", async () => {
  const name = " Déploiement 50%? #2 ";
  const segment = "%20D%C3%A9ploiement%2050%25%3F%20%232%20";
  await rbacService.updateRole(name, { permissions: [] });
  await rbacService.deleteRole(name);
  expect(api.put).toHaveBeenCalledWith("/admin/roles/" + segment, { permissions: [] });
  expect(api.delete).toHaveBeenCalledWith("/admin/roles/" + segment);
  await ConfigService.updateProviderCredential("huggingface", name, { is_active: false });
  await ConfigService.deleteHfToken(name);
  const path = "/management/config/providers/huggingface/credentials/" + segment;
  expect(api.put).toHaveBeenCalledWith(path, { is_active: false });
  expect(api.delete).toHaveBeenCalledWith(path);
});

it("does not send an update or delete to a normalized parent path", async () => {
  await expect(rbacService.updateRole("..", {})).rejects.toThrow();
  await expect(rbacService.deleteRole(".")).rejects.toThrow();
  await expect(ConfigService.deleteHfToken("..")).rejects.toThrow();
  expect(api.put).not.toHaveBeenCalled();
  expect(api.delete).not.toHaveBeenCalled();
});
