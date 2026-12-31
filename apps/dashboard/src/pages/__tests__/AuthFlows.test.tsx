import { StrictMode } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import AuthLayout from "@/layouts/AuthLayout";
import Login from "@/pages/Login";
import Setup2FA from "@/pages/Auth/Setup2FA";
import AcceptInvite from "@/pages/AcceptInvite";
import Register from "@/pages/Register";

const { auth, api, service } = vi.hoisted(() => ({
  auth: {
    isAuthenticated: false, isLoading: false,
    user: { email: "user@example.test", user_id: "id", totp_enabled: false },
    login: vi.fn(), logout: vi.fn(), refreshUser: vi.fn(),
  },
  api: { post: vi.fn() },
  service: {
    getInviteInfo: vi.fn(), acceptInvite: vi.fn(), registerInvite: vi.fn(), logout: vi.fn(),
  },
}));

vi.mock("@/context/AuthContext", () => ({ useAuth: () => auth }));
vi.mock("@/lib/api", () => ({ default: api }));
vi.mock("@/services/authService", () => ({
  authService: service, logout: service.logout, startExternalLogin: vi.fn(),
}));

const session = { access_token: "access", refresh_token: "refresh", organizations: [] };
const invite = { role: "reviewer", email: "user@example.test", expires_at: "2027-02-21T10:00:00Z" };
const setup = { secret: "test-secret", qr_code: "data:image/png;base64,AA==" };

beforeEach(() => {
  vi.stubEnv("VITE_AUTH_PROVIDER", "local");
  auth.isAuthenticated = false;
  auth.user.totp_enabled = false;
  service.getInviteInfo.mockResolvedValue(invite);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.resetAllMocks();
});

function visit(path: string) {
  render(
    <StrictMode>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/auth" element={<AuthLayout />}>
            <Route path="login" element={<Login />} />
            <Route path="register" element={<Register />} />
            <Route path="setup-2fa" element={<Setup2FA />} />
            <Route path="accept-invite" element={<AcceptInvite />} />
          </Route>
          <Route path="/dashboard" element={<p>Dashboard</p>} />
        </Routes>
      </MemoryRouter>
    </StrictMode>,
  );
  return userEvent.setup();
}

it("finishes a challenged login only after the six-digit code", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 403, data: { detail: "TOTP_REQUIRED" } } })
    .mockResolvedValueOnce({ data: session });
  const user = visit("/auth/login?returnUrl=%2F%2Fexample.test");
  await user.type(screen.getByLabelText("Work email"), invite.email);
  await user.type(screen.getByLabelText("Password"), "original");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  expect(api.post).toHaveBeenCalledWith("/auth/login", { username: invite.email, password: "original" });
  expect(auth.login).not.toHaveBeenCalled();
  expect(screen.queryByLabelText("Password")).not.toBeInTheDocument();
  const submit = screen.getByRole("button", { name: "Verify and sign in" });
  expect(submit).toBeDisabled();
  await user.type(screen.getByLabelText("Verification code"), "0-12 345");
  await user.click(submit);
  expect(api.post).toHaveBeenLastCalledWith("/auth/login", {
    username: invite.email, password: "original", totp_code: "012345",
  });
  expect(auth.login).toHaveBeenCalledWith("access", "refresh", []);
  expect(await screen.findByText("Dashboard")).toBeVisible();
});

it("keeps one QR code across repeated effects and allows a corrected verification", async () => {
  auth.isAuthenticated = true;
  api.post.mockResolvedValueOnce({ data: setup })
    .mockRejectedValueOnce({ response: { data: { detail: "Invalid code" } } })
    .mockResolvedValueOnce({});
  const user = visit("/auth/setup-2fa");
  expect(await screen.findByRole("img", { name: /QR code/i })).toHaveAttribute("src", setup.qr_code);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(screen.getByText(setup.secret)).not.toBeVisible();
  await user.click(screen.getByText("Enter a setup key instead"));
  expect(screen.getByText(setup.secret)).toBeVisible();
  const code = screen.getByLabelText("Verification code");
  await user.type(code, "654321{Enter}");
  expect(await screen.findByRole("alert")).toHaveTextContent("Invalid code");
  expect(auth.refreshUser).not.toHaveBeenCalled();
  expect(code).toHaveValue("");
  await user.type(code, "123456{Enter}");
  expect(api.post).toHaveBeenLastCalledWith("/auth/totp/verify", { totp_code: "123456" });
  expect(auth.refreshUser).toHaveBeenCalledOnce();
  expect(await screen.findByText("Dashboard")).toBeVisible();
});

it("offers retry after a failed enrollment and clears both sessions on sign out", async () => {
  auth.isAuthenticated = true;
  api.post.mockRejectedValueOnce(new Error()).mockResolvedValueOnce({ data: setup });
  const user = visit("/auth/setup-2fa");
  await user.click(await screen.findByRole("button", { name: "Retry setup" }));
  expect(await screen.findByLabelText("Verification code")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Sign out" }));
  expect(auth.logout).toHaveBeenCalledOnce();
  expect(service.logout).toHaveBeenCalledOnce();
});

it.each(["setup-2fa", "accept-invite?token=valid", "register"])(
  "leaves %s to the identity provider when SSO is configured",
  (route) => {
    auth.isAuthenticated = true;
    vi.stubEnv("VITE_AUTH_PROVIDER", "oidc");
    visit("/auth/" + route);
    expect(screen.getByText(/identity provider/i)).toBeVisible();
    expect(service.getInviteInfo).not.toHaveBeenCalled();
    expect(api.post).not.toHaveBeenCalled();
  },
);

it("redirects unauthenticated enrollment without generating a secret", () => {
  visit("/auth/setup-2fa");
  expect(screen.getByLabelText("Password")).toBeVisible();
  expect(api.post).not.toHaveBeenCalled();
});

it("prevents invite acceptance for a different signed-in account", async () => {
  auth.isAuthenticated = true;
  service.getInviteInfo.mockResolvedValue({ ...invite, email: "another@example.test" });
  visit("/auth/accept-invite?token=example");
  expect(await screen.findByText("Switch accounts")).toBeVisible();
  expect(screen.queryByRole("button", { name: /join organization/i })).toBeNull();
  expect(service.acceptInvite).not.toHaveBeenCalled();
});

it("shows the assigned role to a returning user before joining", async () => {
  auth.isAuthenticated = true;
  service.acceptInvite.mockResolvedValue(session);
  const user = visit("/auth/accept-invite?token=abc-123");
  expect(await screen.findByText("reviewer")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Join organization" }));
  expect(service.acceptInvite).toHaveBeenCalledWith("abc-123");
  await waitFor(() => expect(auth.login).toHaveBeenCalledWith("access", "refresh", []));
});

it("requires matching passwords to join from a new account", async () => {
  service.registerInvite.mockResolvedValue(session);
  const user = visit("/auth/accept-invite?token=abc-123");
  await user.type(await screen.findByLabelText("Create password"), "password1");
  const confirm = screen.getByLabelText("Confirm password");
  await user.type(confirm, "password");
  const submit = screen.getByRole("button", { name: "Create account and join" });
  await user.click(submit);
  expect(service.registerInvite).not.toHaveBeenCalled();
  expect(screen.getByRole("alert")).toHaveTextContent("Passwords do not match");
  await user.type(confirm, "1");
  await user.click(submit);
  expect(service.registerInvite).toHaveBeenCalledWith({ token: "abc-123", password: "password1" });
  expect(await screen.findByText("Dashboard")).toBeVisible();
});
