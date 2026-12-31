import { useState } from "react";
import type { AxiosError } from "axios";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ArrowUpRight, ChevronDown } from "lucide-react";
import { useAuth } from "@/context/AuthContext";
import api from "@/lib/api";
import { isExternalAuthMode } from "@/lib/authMode";
import { startExternalLogin } from "@/services/authService";
import { AuthButton, AuthField, AuthHeading, VerificationCode } from "./Auth/Fields";

function LocalCredentialForm({ recovery = false }: { recovery?: boolean }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [totpCode, setTotpCode] = useState("");
  const [requiresTwoFactor, setRequiresTwoFactor] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const { login } = useAuth();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (loading || (requiresTwoFactor && totpCode.length !== 6)) return;
    setLoading(true);
    setError("");
    try {
      const { data } = await api.post("/auth/login", {
        username: email,
        password,
        ...(requiresTwoFactor && { totp_code: totpCode }),
      });
      await login(data.access_token, data.refresh_token, data.organizations);
      const rawReturn = searchParams.get("returnUrl");
      const returnUrl =
        rawReturn && /^\/[^/\\]/.test(rawReturn) ? rawReturn : "/dashboard";
      navigate(returnUrl, { replace: true });
    } catch (cause: unknown) {
      const { response } = cause as AxiosError<{ detail?: unknown }>;
      const detail = response?.data?.detail;
      if (response?.status === 403 && detail === "TOTP_REQUIRED") {
        setRequiresTwoFactor(true);
      } else {
        setError(typeof detail === "string" ? detail : "Could not sign in. Please try again.");
      }
    } finally {
      setLoading(false);
    }
  };

  const instructions = requiresTwoFactor
    ? "Enter the six-digit code from your authenticator app."
    : "Use the local administrator account for this installation.";

  return (
    <>
      {recovery ? (
        <p className="text-sm text-muted-foreground">{instructions}</p>
      ) : (
        <AuthHeading title={requiresTwoFactor ? "Verify your sign-in" : "Sign in"}>
          {requiresTwoFactor ? instructions : "On your first sign-in, you’ll connect an authenticator app."}
        </AuthHeading>
      )}
      <form onSubmit={handleSubmit} className="space-y-5">
        {requiresTwoFactor ? (
          <VerificationCode value={totpCode} onChange={setTotpCode} disabled={loading} autoFocus />
        ) : (
          <>
            <AuthField
              id="email"
              label="Work email"
              type="email"
              autoComplete="username"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              disabled={loading}
            />
            <AuthField
              id="password"
              label="Password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              disabled={loading}
            />
          </>
        )}
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        <AuthButton type="submit" busy={loading} disabled={requiresTwoFactor && totpCode.length !== 6}>
          {requiresTwoFactor ? "Verify and sign in" : "Sign in"}
        </AuthButton>
        {requiresTwoFactor && (
          <button
            type="button"
            disabled={loading}
            onClick={() => {
              setRequiresTwoFactor(false);
              setTotpCode("");
              setPassword("");
              setError("");
            }}
            className="w-full text-sm text-muted-foreground hover:text-foreground"
          >
            Back to email and password
          </button>
        )}
      </form>
      {!recovery && !requiresTwoFactor && (
        <p className="text-center text-sm text-muted-foreground">
          Need access?{" "}
          <Link to="/auth/register" className="text-foreground underline-offset-4 hover:underline">
            How to join
          </Link>
        </p>
      )}
    </>
  );
}

export default function Login() {
  if (!isExternalAuthMode()) return <LocalCredentialForm />;

  return (
    <>
      <AuthHeading title="Sign in">
        Continue with your organization’s identity provider.
      </AuthHeading>
      <AuthButton onClick={startExternalLogin}>
        Continue with single sign-on
        <ArrowUpRight className="size-4" aria-hidden />
      </AuthButton>
      <details className="group border-t border-border pt-5">
        <summary className="flex cursor-pointer list-none items-center justify-between text-sm text-muted-foreground hover:text-foreground [&::-webkit-details-marker]:hidden">
          Administrator sign in
          <ChevronDown className="size-4 group-open:rotate-180" aria-hidden />
        </summary>
        <div className="mt-4 space-y-5">
          <LocalCredentialForm recovery />
        </div>
      </details>
    </>
  );
}
