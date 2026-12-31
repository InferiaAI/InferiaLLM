import { useEffect, useRef, useState } from "react";
import type { AxiosError } from "axios";
import { Link, Navigate, useNavigate } from "react-router-dom";
import { toast } from "sonner";
import api from "@/lib/api";
import { isExternalAuthMode } from "@/lib/authMode";
import { useAuth } from "@/context/AuthContext";
import { logout as authServiceLogout } from "@/services/authService";
import { AuthButton, AuthHeading, VerificationCode } from "./Fields";

interface TOTPSetupResponse {
  secret: string;
  qr_code: string;
}

function errorMessage(error: unknown, fallback: string) {
  const { response } = error as AxiosError<{ detail?: string | { msg?: string }[] }>;
  const detail = response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((item) => item?.msg).filter(Boolean).join(", ") || fallback;
  return fallback;
}

function Enrollment() {
  const navigate = useNavigate();
  const { logout, refreshUser } = useAuth();
  const [setup, setSetup] = useState<TOTPSetupResponse | null>(null);
  const [code, setCode] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const started = useRef(false);

  async function startSetup() {
    try {
      const { data } = await api.post<TOTPSetupResponse>("/auth/totp/setup");
      setSetup(data);
    } catch (cause: unknown) {
      setError(errorMessage(cause, "Could not start setup. Please try again."));
    }
  }

  useEffect(() => {
    // Issuing a second request replaces the pending secret, invalidating the
    // first QR code. Replaying this effect must not start a second enrollment.
    if (started.current) return;
    started.current = true;
    void startSetup();
  }, []);

  async function verify(event: React.FormEvent) {
    event.preventDefault();
    if (code.length !== 6 || submitting) return;
    setSubmitting(true);
    setError("");
    try {
      await api.post("/auth/totp/verify", { totp_code: code });
      await refreshUser();
      toast.success("Two-factor authentication enabled");
      navigate("/dashboard", { replace: true });
    } catch (cause: unknown) {
      setError(errorMessage(cause, "Could not verify the code. Try a new code."));
      setCode("");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <>
      <AuthHeading title="Set up two-factor authentication">
        Scan this QR code with your authenticator app. Then enter the six-digit code it generates.
      </AuthHeading>
      {!setup ? (
        error ? (
          <div className="space-y-4">
            <p className="text-sm text-destructive" role="alert">{error}</p>
            <AuthButton onClick={() => { setError(""); void startSetup(); }}>Retry setup</AuthButton>
          </div>
        ) : (
          <p className="text-sm text-muted-foreground" role="status">Preparing QR code…</p>
        )
      ) : (
        <>
          <div className="space-y-3 text-center">
            {setup.qr_code.startsWith("data:image/png;base64,") && (
              <img
                src={setup.qr_code}
                alt="Authenticator setup QR code"
                className="mx-auto size-48 rounded-md border border-border"
              />
            )}
            <details>
              <summary className="cursor-pointer text-sm text-muted-foreground hover:text-foreground">
                Enter a setup key instead
              </summary>
              <code className="mt-3 block select-all break-all rounded-md bg-muted px-3 py-2 text-sm">
                {setup.secret}
              </code>
              <p className="mt-2 text-xs text-muted-foreground">Keep this key private.</p>
            </details>
          </div>
          <form onSubmit={verify} className="space-y-5">
            <VerificationCode value={code} onChange={setCode} disabled={submitting} />
            {error && <p className="text-sm text-destructive" role="alert">{error}</p>}
            <AuthButton type="submit" busy={submitting} disabled={code.length !== 6}>
              Verify and continue
            </AuthButton>
          </form>
        </>
      )}
      <button
        type="button"
        disabled={submitting}
        onClick={() => { logout(); void authServiceLogout(); }}
        className="w-full text-sm text-muted-foreground hover:text-foreground"
      >
        Sign out
      </button>
    </>
  );
}

export default function Setup2FA() {
  const { user, isLoading, isAuthenticated } = useAuth();
  if (isLoading) return <p role="status">Checking your account…</p>;
  if (!isAuthenticated || !user) return <Navigate to="/auth/login" replace />;
  if (isExternalAuthMode()) {
    return (
      <>
        <AuthHeading title="Two-factor authentication">
          Your organization manages verification through its identity provider.
        </AuthHeading>
        <Link to="/dashboard" className="block text-sm underline underline-offset-4">Back to dashboard</Link>
      </>
    );
  }
  if (user.totp_enabled) return <Navigate to="/dashboard" replace />;
  return <Enrollment key={user.user_id} />;
}
