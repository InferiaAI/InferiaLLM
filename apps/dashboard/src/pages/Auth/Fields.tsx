import type { ComponentProps, ReactNode } from "react";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

export function AuthHeading({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="space-y-2">
      <h1 className="text-3xl font-semibold tracking-tight">{title}</h1>
      {children && <p className="text-sm leading-relaxed text-muted-foreground">{children}</p>}
    </div>
  );
}

type FieldProps = ComponentProps<"input"> & { id: string; label: string };

export function AuthField({ id, label, className, ...input }: FieldProps) {
  return (
    <div className="space-y-2">
      <label htmlFor={id} className="block text-sm font-medium">{label}</label>
      <Input
        id={id}
        required
        className={cn("h-11", className)}
        {...input}
      />
    </div>
  );
}

export function VerificationCode({
  value, onChange, disabled, autoFocus,
}: {
  value: string;
  onChange: (code: string) => void;
  disabled: boolean;
  autoFocus?: boolean;
}) {
  return (
    <AuthField
      id="verification-code"
      label="Verification code"
      inputMode="numeric"
      autoComplete="one-time-code"
      autoFocus={autoFocus}
      value={value}
      onChange={(event) => onChange(event.target.value.replace(/\D/g, "").slice(0, 6))}
      pattern="[0-9]{6}"
      className="text-center font-mono tracking-[0.42em] sm:text-lg"
      disabled={disabled}
    />
  );
}

export function AuthButton({
  busy, children, disabled, type = "button", ...button
}: ComponentProps<"button"> & { busy?: boolean }) {
  return (
    <Button
      type={type}
      disabled={busy || disabled}
      aria-busy={busy}
      size="lg" className="w-full"
      {...button}
    >
      {busy && <Loader2 className="size-4 motion-safe:animate-spin" aria-hidden />}
      {children}
    </Button>
  );
}
