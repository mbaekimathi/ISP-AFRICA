import { Check, Loader2, Mail, MessageSquareText, ShieldCheck } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { LinkButton, PrimaryButton } from "@/components/ui/Buttons";
import { FormField } from "@/components/ui/FormField";
import { PasswordInput } from "@/components/ui/PasswordInput";
import { ApiRequestError, apiRequest } from "@/lib/api";
import { cn } from "@/lib/cn";

export type GateDelivery = {
  resent?: boolean;
  retryAfterSeconds?: number;
  expiresInMinutes?: number;
  sent?: { channel: string; destination: string }[];
};

export type GateResponse<S> = {
  verificationRequired?: boolean;
  delivery?: GateDelivery;
  outcome?: string;
  settings?: S;
};

const RESEND_SECONDS = 45;
const CODE_LENGTH = 6;

function CodeBoxes({
  id,
  value,
  disabled,
  onChange,
}: {
  id: string;
  value: string;
  disabled?: boolean;
  onChange: (value: string) => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  return (
    <div className="relative" onClick={() => inputRef.current?.focus()}>
      <div className="pointer-events-none grid grid-cols-6 gap-1.5 sm:gap-2.5" aria-hidden="true">
        {Array.from({ length: CODE_LENGTH }, (_, index) => {
          const active = index === value.length && !disabled;
          return (
            <span
              key={index}
              className={cn(
                "flex h-12 items-center justify-center rounded-xl border bg-surface text-lg font-semibold transition duration-fast ease-out sm:h-14 sm:text-xl",
                active
                  ? "border-primary shadow-glow-sm ring-2 ring-primary/30"
                  : "border-input",
                value[index] ? "text-foreground" : "text-muted-foreground/40",
              )}
            >
              {value[index] ?? "•"}
            </span>
          );
        })}
      </div>
      <input
        ref={inputRef}
        id={id}
        className="absolute inset-0 h-full w-full cursor-text opacity-0"
        inputMode="numeric"
        autoComplete="one-time-code"
        autoFocus
        maxLength={CODE_LENGTH}
        value={value}
        disabled={disabled}
        aria-label="6-digit verification code"
        onChange={(event) => onChange(event.target.value.replace(/\D/g, "").slice(0, CODE_LENGTH))}
      />
    </div>
  );
}

function deliveryLabel(entry: { channel: string; destination: string }) {
  return entry.channel === "email" ? entry.destination : `SMS ${entry.destination}`;
}

export function SettingsVerificationGate<S = unknown>({
  title = "Confirm it's you",
  description,
  onUnlocked,
}: {
  title?: string;
  description: string;
  onUnlocked: (password: string, result: GateResponse<S>) => void;
}) {
  const [step, setStep] = useState<"password" | "code">("password");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [delivery, setDelivery] = useState<GateDelivery | null>(null);
  const [resendIn, setResendIn] = useState(0);

  useEffect(() => {
    if (resendIn <= 0) return;
    const timer = window.setTimeout(() => setResendIn((value) => Math.max(0, value - 1)), 1000);
    return () => window.clearTimeout(timer);
  }, [resendIn]);

  function failure(cause: unknown, fallback: string) {
    setError(
      cause instanceof ApiRequestError || cause instanceof Error ? cause.message : fallback,
    );
  }

  function requestCode() {
    if (pending || !password) return;
    setError("");
    setPending(true);
    apiRequest<GateResponse<S>>("/api/gateway/settings", {
      method: "POST",
      body: JSON.stringify({ password }),
    })
      .then((body) => {
        if (body.verificationRequired) {
          setDelivery(body.delivery ?? null);
          setCode("");
          setStep("code");
          setResendIn(body.delivery?.retryAfterSeconds ?? RESEND_SECONDS);
          return;
        }
        onUnlocked(password, body);
      })
      .catch((cause: unknown) => failure(cause, "The account password could not be confirmed."))
      .finally(() => setPending(false));
  }

  function verifyCode(next: string) {
    if (pending || next.length !== CODE_LENGTH) return;
    setError("");
    setPending(true);
    apiRequest<GateResponse<S>>("/api/gateway/settings", {
      method: "POST",
      body: JSON.stringify({ password, code: next }),
    })
      .then((body) => onUnlocked(password, body))
      .catch((cause: unknown) => {
        setCode("");
        failure(cause, "That code could not be verified.");
      })
      .finally(() => setPending(false));
  }

  function resend() {
    if (pending || resendIn > 0) return;
    setError("");
    setPending(true);
    apiRequest<GateResponse<S>>("/api/gateway/settings", {
      method: "POST",
      body: JSON.stringify({ password }),
    })
      .then((body) => {
        if (body.verificationRequired) {
          setDelivery(body.delivery ?? null);
          setResendIn(body.delivery?.retryAfterSeconds ?? RESEND_SECONDS);
        }
      })
      .catch((cause: unknown) => failure(cause, "A new code could not be sent."))
      .finally(() => setPending(false));
  }

  const steps = [
    { id: "password", label: "Password" },
    { id: "code", label: "Verification code" },
  ] as const;

  return (
    <div className="relative mt-4 overflow-hidden rounded-2xl border border-border bg-surface shadow-card">
      <div className="h-1 w-full bg-gradient-brand" aria-hidden="true" />
      <div className="grid gap-5 p-5 sm:p-6">
        <div className="flex items-start gap-3.5">
          <span
            className="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl bg-gradient-brand text-primary-foreground shadow-glow-sm"
            aria-hidden="true"
          >
            <ShieldCheck className="h-5 w-5" />
          </span>
          <div className="grid gap-0.5">
            <h3 className="text-base font-semibold text-foreground">{title}</h3>
            <p className="text-sm leading-6 text-muted-foreground">{description}</p>
          </div>
        </div>

        <ol className="flex items-center gap-3" aria-label="Verification steps">
          {steps.map((item, index) => {
            const done = item.id === "password" && step === "code";
            const current = item.id === step;
            return (
              <li key={item.id} className="flex items-center gap-3" style={index ? { flex: 1 } : undefined}>
                {index ? <span className="h-px flex-1 bg-border" aria-hidden="true" /> : null}
                <span
                  className={cn(
                    "flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-caption font-semibold transition duration-fast",
                    done
                      ? "bg-success text-success-foreground"
                      : current
                        ? "bg-primary text-primary-foreground shadow-glow-sm"
                        : "bg-surface-muted text-muted-foreground",
                  )}
                  aria-hidden="true"
                >
                  {done ? <Check className="h-3.5 w-3.5" /> : index + 1}
                </span>
                <span
                  className={cn(
                    "text-caption font-medium",
                    current ? "text-foreground" : "text-muted-foreground",
                  )}
                  aria-current={current ? "step" : undefined}
                >
                  {item.label}
                </span>
              </li>
            );
          })}
        </ol>

        {error ? (
          <p className="notice" role="alert">
            {error}
          </p>
        ) : null}

        {step === "password" ? (
          <form
            className="grid gap-4"
            onSubmit={(event) => {
              event.preventDefault();
              requestCode();
            }}
          >
            <FormField
              id="settings-gate-password"
              label="Account password"
              hint="We'll send a 6-digit verification code to the account's email and phone."
            >
              <PasswordInput
                id="settings-gate-password"
                className="field"
                autoComplete="current-password"
                autoFocus
                value={password}
                disabled={pending}
                onChange={(event) => setPassword(event.target.value)}
              />
            </FormField>
            <div className="flex flex-wrap items-center justify-end gap-3">
              <PrimaryButton type="submit" disabled={pending || !password}>
                {pending ? (
                  <span className="inline-flex items-center gap-2">
                    <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                    Sending code…
                  </span>
                ) : (
                  "Send verification code"
                )}
              </PrimaryButton>
            </div>
          </form>
        ) : (
          <form
            className="grid gap-4"
            onSubmit={(event) => {
              event.preventDefault();
              verifyCode(code);
            }}
          >
            <div className="grid gap-2">
              <p className="text-sm text-muted-foreground">
                Enter the 6-digit code sent to
                {delivery?.expiresInMinutes ? ` — it expires in ${delivery.expiresInMinutes} minutes` : ""}:
              </p>
              {delivery?.sent?.length ? (
                <ul className="flex flex-wrap gap-2">
                  {delivery.sent.map((entry) => (
                    <li
                      key={entry.channel}
                      className="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface-muted/60 px-2.5 py-1 text-caption font-medium text-foreground"
                    >
                      {entry.channel === "email" ? (
                        <Mail className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                      ) : (
                        <MessageSquareText className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                      )}
                      {deliveryLabel(entry)}
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
            <CodeBoxes
              id="settings-gate-code"
              value={code}
              disabled={pending}
              onChange={(next) => {
                setCode(next);
                if (next.length === CODE_LENGTH) verifyCode(next);
              }}
            />
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-4">
                <LinkButton type="button" disabled={pending || resendIn > 0} onClick={resend}>
                  {resendIn > 0 ? `Resend code in ${resendIn}s` : "Resend code"}
                </LinkButton>
                <LinkButton
                  type="button"
                  disabled={pending}
                  onClick={() => {
                    setStep("password");
                    setCode("");
                    setError("");
                  }}
                >
                  Change password
                </LinkButton>
              </div>
              <PrimaryButton type="submit" disabled={pending || code.length !== CODE_LENGTH}>
                {pending ? (
                  <span className="inline-flex items-center gap-2">
                    <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                    Verifying…
                  </span>
                ) : (
                  "Verify & unlock"
                )}
              </PrimaryButton>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
