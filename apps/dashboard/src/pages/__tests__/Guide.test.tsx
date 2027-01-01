import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import Guide from "../Guide";

const permissions = new Set<string>();
let external = false;
let isSuperadmin = false;
vi.mock("@/context/AuthContext", () => ({
  useAuth: () => ({ isSuperadmin, hasPermission: (permission: string) => permissions.has(permission) }),
}));
vi.mock("@/lib/authMode", () => ({ isExternalAuthMode: () => external }));

function showGuide() {
  render(<MemoryRouter><Guide /></MemoryRouter>);
}

beforeEach(() => {
  permissions.clear();
  external = false;
  isSuperadmin = false;
});

describe("setup guide", () => {
  it("separates worker registration, a cluster, and connecting a live service", () => {
    permissions.add("deployment:create").add("deployment:list");
    isSuperadmin = true;
    showGuide();
    expect(screen.getByText(/The pool starts empty/)).toHaveTextContent("Workers → Add worker");
    expect(screen.getByRole("link", { name: /Use a cluster/ })).toHaveAttribute("href", "/dashboard/compute/pools");
    expect(screen.getByRole("link", { name: /Connect an existing model/ })).toHaveAttribute("href", "/dashboard/deployments/new?source=endpoint");
    expect(screen.getByRole("link", { name: /Customers and distributors/ })).toHaveAttribute("href", "/dashboard/distribution");
  });

  it("keeps setup and public administration out of an externally managed read-only account", () => {
    permissions.add("deployment:list").add("member:list").add("api_key:create");
    external = true;
    isSuperadmin = true;
    showGuide();
    expect(screen.getByText(/sign-in service/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Check service targets/ })).toHaveAttribute("href", "/dashboard/insights");
    expect(screen.queryByRole("link", { name: /Customers|team members|Internal applications|Deploy a recipe/ })).toBeNull();
  });
});
