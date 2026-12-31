import { useEffect, useState } from "react";
import type { AxiosError } from "axios";
import { Link, useSearchParams, useNavigate } from "react-router-dom";
import { authService, type InviteInfo } from "@/services/authService";
import { useAuth } from "@/context/AuthContext";
import { isExternalAuthMode } from "@/lib/authMode";
import { AuthButton, AuthField, AuthHeading } from "./Auth/Fields";
import Register from "./Register";

function InvitationIssue({ children }: { children: string }) {
  return (
    <>
      <AuthHeading title="Unable to join">{children}</AuthHeading>
      <Link to="/auth/login" className="block text-sm underline underline-offset-4">Back to sign in</Link>
    </>
  );
}

function Invitation({ token }: { token: string }) {
  const navigate = useNavigate();
  const { isAuthenticated, isLoading, user, login } = useAuth();
  const [invite, setInvite] = useState<InviteInfo | null>(null);
  const [invalid, setInvalid] = useState(false);
  const [processing, setProcessing] = useState(false);
  const [error, setError] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");

  useEffect(() => {
    let active = true;
    authService.getInviteInfo(token).then(
      (info) => { if (active) setInvite(info); },
      () => { if (active) setInvalid(true); },
    );
    return () => { active = false; };
  }, [token]);

  if (invalid) {
    return (
      <InvitationIssue>
        We couldn’t verify this invitation. Check the link or ask your administrator for a new one.
      </InvitationIssue>
    );
  }
  if (!invite || isLoading) {
    return <p role="status" className="text-sm text-muted-foreground">Checking your invitation…</p>;
  }

  const returnUrl = new URLSearchParams({ returnUrl: `/auth/accept-invite?token=${token}` });
  const signIn = `/auth/login?${returnUrl}`;
  if (isAuthenticated && user?.email.toLowerCase() !== invite.email.toLowerCase()) {
    return (
      <>
        <AuthHeading title="Switch accounts">
          This invitation is for <span className="break-all">{invite.email}</span>.
        </AuthHeading>
        <Link to={signIn} className="block text-sm underline underline-offset-4">
          Sign in with the invited email
        </Link>
      </>
    );
  }

  async function join(event: React.FormEvent) {
    event.preventDefault();
    if (processing) return;
    if (!isAuthenticated && password !== confirmPassword) {
      setError("Passwords do not match.");
      return;
    }
    setProcessing(true);
    setError("");
    try {
      const response = isAuthenticated
        ? await authService.acceptInvite(token)
        : await authService.registerInvite({ token, password });
      if (response.access_token) {
        await login(response.access_token, response.refresh_token, response.organizations);
      }
      navigate("/dashboard", { replace: true });
    } catch (cause: unknown) {
      const { response } = cause as AxiosError<{ detail?: unknown }>;
      const detail = response?.data?.detail;
      setError(typeof detail === "string" ? detail : "Could not accept the invitation. Please try again.");
    } finally {
      setProcessing(false);
    }
  }

  return (
    <>
      <AuthHeading title={isAuthenticated ? "Accept invitation" : "Join your organization"}>
        {isAuthenticated ? "Check your account and role before joining." : "Set a password for your new account."}
      </AuthHeading>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 border-y border-border py-4 text-sm">
        <dt className="text-muted-foreground">Email</dt>
        <dd className="break-all text-right">{invite.email}</dd>
        <dt className="text-muted-foreground">Role</dt>
        <dd className="break-words text-right">{invite.role}</dd>
        <dt className="text-muted-foreground">Expires</dt>
        <dd className="text-right">{new Date(invite.expires_at).toLocaleString()}</dd>
      </dl>
      <form onSubmit={join} className="space-y-5">
        {!isAuthenticated && (
          <>
            <AuthField
              id="password"
              label="Create password"
              type="password"
              autoComplete="new-password"
              minLength={6}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              disabled={processing}
            />
            <AuthField
              id="confirm-password"
              label="Confirm password"
              type="password"
              autoComplete="new-password"
              minLength={6}
              value={confirmPassword}
              onChange={(event) => setConfirmPassword(event.target.value)}
              disabled={processing}
            />
          </>
        )}
        {error && <p className="text-sm text-destructive" role="alert">{error}</p>}
        <AuthButton type="submit" busy={processing}>
          {isAuthenticated ? "Join organization" : "Create account and join"}
        </AuthButton>
      </form>
      <div className="text-center text-sm text-muted-foreground">
        {isAuthenticated ? (
          <Link to="/dashboard" className="hover:text-foreground">Cancel</Link>
        ) : (
          <>Already have an account?{" "}
            <Link to={signIn} className="text-foreground underline-offset-4 hover:underline">Sign in</Link>
          </>
        )}
      </div>
    </>
  );
}

export default function AcceptInvite() {
  const [searchParams] = useSearchParams();
  const token = searchParams.get("token");
  if (isExternalAuthMode()) return <Register />;
  if (!token || !/^[a-zA-Z0-9_-]+$/.test(token)) {
    return <InvitationIssue>Open the full invitation link from your email.</InvitationIssue>;
  }
  return <Invitation key={token} token={token} />;
}
