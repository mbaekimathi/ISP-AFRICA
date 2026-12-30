import type { FormEvent } from "react";
import { useEffect, useRef, useState } from "react";
import { Navigate, useNavigate } from "react-router-dom";
import { Logo } from "@/components/brand/Logo";
import { FormField } from "@/components/ui/FormField";
import { PasswordInput } from "@/components/ui/PasswordInput";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { LiveLoad } from "@/components/ui/LiveLoad";
import { usePageMeta } from "@/hooks/usePageMeta";
import { checkLoginCode, fileToProfilePhoto } from "@/lib/accounts";
import { useAuth } from "@/providers/AuthProvider";

type SignUpValues = {
  firstName: string;
  lastName: string;
  username: string;
  email: string;
  phone: string;
  loginCode: string;
  password: string;
  confirmPassword: string;
};

type SignUpErrors = Partial<Record<keyof SignUpValues | "photo" | "form", string>>;

const emptyValues: SignUpValues = {
  firstName: "",
  lastName: "",
  username: "",
  email: "",
  phone: "",
  loginCode: "",
  password: "",
  confirmPassword: "",
};

const codePattern = /^\d{6}$/;
const passwordPattern = /^\d{6,64}$/;

function validate(values: SignUpValues) {
  const errors: SignUpErrors = {};
  if (values.firstName.trim().length < 2) errors.firstName = "Enter your first name.";
  if (values.lastName.trim().length < 2) errors.lastName = "Enter your last name.";
  if (!/^[A-Za-z0-9_]{3,24}$/.test(values.username.trim())) {
    errors.username = "Use 3 to 24 letters, numbers, or underscores.";
  }
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(values.email.trim())) {
    errors.email = "Enter a valid email address.";
  }
  const digits = values.phone.replace(/\D/g, "");
  if (digits.length < 10 || digits.length > 15) {
    errors.phone = "Enter a phone number with 10 to 15 digits.";
  }
  if (!codePattern.test(values.loginCode)) errors.loginCode = "Enter a 6-digit login code.";
  if (!passwordPattern.test(values.password)) errors.password = "Use numbers only — at least 6 digits.";
  if (values.confirmPassword !== values.password) errors.confirmPassword = "Passwords do not match.";
  return errors;
}

export function SignUpPage() {
  usePageMeta("Sign up — ISP CENTRIC", "Create an ISP CENTRIC account with a 6-digit login code and a numeric password.");
  const { user, ready, register } = useAuth();
  const navigate = useNavigate();
  const [values, setValues] = useState<SignUpValues>(emptyValues);
  const [photo, setPhoto] = useState("");
  const [errors, setErrors] = useState<SignUpErrors>({});
  const [pending, setPending] = useState(false);
  const [step, setStep] = useState(0);
  const [codeStatus, setCodeStatus] = useState<"idle" | "checking" | "available" | "taken">("idle");
  const [codeReason, setCodeReason] = useState("");
  const codeRequest = useRef(0);

  useEffect(() => {
    const code = values.loginCode;
    if (!codePattern.test(code)) {
      setCodeStatus("idle");
      setCodeReason("");
      return;
    }
    setCodeStatus("checking");
    const request = ++codeRequest.current;
    const timer = window.setTimeout(() => {
      checkLoginCode(code, "client")
        .then((result) => {
          if (request !== codeRequest.current) return;
          setCodeStatus(result.available ? "available" : "taken");
          setCodeReason(result.reason);
        })
        .catch(() => {
          if (request !== codeRequest.current) return;
          setCodeStatus("idle");
          setCodeReason("");
        });
    }, 350);
    return () => window.clearTimeout(timer);
  }, [values.loginCode]);

  if (!ready) {
    return <LiveLoad label="Loading account" />;
  }

  if (user) {
    return <Navigate to="/account" replace />;
  }

  function update(field: keyof SignUpValues, value: string) {
    setValues((current) => ({ ...current, [field]: value }));
  }

  async function onPhoto(file: File | undefined) {
    if (!file) return;
    try {
      const dataUrl = await fileToProfilePhoto(file);
      setPhoto(dataUrl);
      setErrors((current) => ({ ...current, photo: undefined }));
    } catch (error) {
      setPhoto("");
      setErrors((current) => ({
        ...current,
        photo: error instanceof Error ? error.message : "Could not use that photo.",
      }));
    }
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const nextErrors = validate(values);
    if (codeStatus === "taken") {
      nextErrors.loginCode = codeReason || "That login code is already in use.";
    }
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length > 0) {
      const profileError = Boolean(
        nextErrors.firstName || nextErrors.lastName || nextErrors.username || nextErrors.email || nextErrors.phone,
      );
      setStep(profileError ? 0 : 1);
      return;
    }

    setPending(true);
    try {
      await register({ ...values, photoDataUrl: photo });
      navigate("/login", { replace: true, state: { registered: true } });
    } catch (error) {
      setErrors({ form: error instanceof Error ? error.message : "Could not create the account." });
    } finally {
      setPending(false);
    }
  }

  const codeFieldError =
    errors.loginCode || (codeStatus === "taken" ? codeReason || "That login code is already in use." : undefined);
  const codeHint =
    codeStatus === "checking"
      ? "Checking that code…"
      : codeStatus === "available"
        ? "That login code is available."
        : "You will use this code to sign in.";

  return (
    <div className="page-shell py-14">
      <div className="form-card">
        <Logo />
        <h1 className="mt-6 text-2xl font-semibold tracking-tight sm:text-3xl">Sign up</h1>
        <p className="mt-2 text-sm leading-6 text-muted-foreground">
          Create an account with your 6-digit login code and a password of at least 6 digits (numbers only). It is saved in ISP-DB as pending. The username, email, phone number, and login code only need to be unique among ISP client accounts — an employee account may reuse them. The account opens only after approval.
        </p>
        <form className="mt-2 grid gap-4" onSubmit={onSubmit} noValidate>
          <p className="text-xs font-medium text-muted-foreground">Step {step + 1} of 2 · {step === 0 ? "Your details" : "Sign in"}</p>
          <div className="grid gap-4" hidden={step !== 0}>
          <FormField id="first-name" label="First name" error={errors.firstName}>
            <input
              id="first-name"
              name="given-name"
              className="field"
              autoComplete="given-name"
              value={values.firstName}
              aria-invalid={Boolean(errors.firstName)}
              aria-describedby={errors.firstName ? "first-name-error" : undefined}
              onChange={(event) => update("firstName", event.target.value)}
            />
          </FormField>
          <FormField id="last-name" label="Last name" error={errors.lastName}>
            <input
              id="last-name"
              name="family-name"
              className="field"
              autoComplete="family-name"
              value={values.lastName}
              aria-invalid={Boolean(errors.lastName)}
              aria-describedby={errors.lastName ? "last-name-error" : undefined}
              onChange={(event) => update("lastName", event.target.value)}
            />
          </FormField>
            <FormField id="username" label="Username" error={errors.username}>
              <input
                id="username"
                name="username"
                className="field"
                autoComplete="username"
                value={values.username}
                aria-invalid={Boolean(errors.username)}
                aria-describedby={errors.username ? "username-error" : undefined}
                onChange={(event) => update("username", event.target.value)}
              />
            </FormField>
            <FormField id="email" label="Email" error={errors.email}>
              <input
                id="email"
                name="email"
                type="email"
                className="field"
                autoComplete="email"
                value={values.email}
                aria-invalid={Boolean(errors.email)}
                aria-describedby={errors.email ? "email-error" : undefined}
                onChange={(event) => update("email", event.target.value)}
              />
            </FormField>
            <FormField id="phone" label="Phone number" error={errors.phone}>
              <input
                id="phone"
                name="tel"
                type="tel"
                className="field"
                autoComplete="tel"
                inputMode="tel"
                value={values.phone}
                aria-invalid={Boolean(errors.phone)}
                aria-describedby={errors.phone ? "phone-error" : undefined}
                onChange={(event) => update("phone", event.target.value)}
              />
            </FormField>
          </div>
          <div className="grid gap-4" hidden={step !== 1}>
            <FormField id="signup-code" label="6-digit login code" error={codeFieldError} hint={codeHint}>
              <input
                id="signup-code"
                name="loginCode"
                className="field tracking-[0.3em]"
                inputMode="numeric"
                autoComplete="off"
                maxLength={6}
                value={values.loginCode}
                aria-invalid={Boolean(codeFieldError)}
                data-valid={codeStatus === "available" || undefined}
                aria-describedby={codeFieldError ? "signup-code-error" : "signup-code-hint"}
                onChange={(event) => update("loginCode", event.target.value.replace(/\D/g, "").slice(0, 6))}
              />
            </FormField>
          <FormField id="signup-password" label="Password" error={errors.password} hint="Numbers only — minimum 6 digits.">
            <PasswordInput
              id="signup-password"
              name="new-password"
              className="field tracking-[0.3em]"
              inputMode="numeric"
              autoComplete="new-password"
              maxLength={64}
              value={values.password}
              aria-invalid={Boolean(errors.password)}
              aria-describedby={errors.password ? "signup-password-error" : "signup-password-hint"}
              onChange={(event) => update("password", event.target.value.replace(/\D/g, "").slice(0, 64))}
            />
          </FormField>
          <FormField id="confirm-password" label="Confirm password" error={errors.confirmPassword}>
            <PasswordInput
              id="confirm-password"
              name="confirm-password"
              className="field tracking-[0.3em]"
              inputMode="numeric"
              autoComplete="new-password"
              maxLength={64}
              value={values.confirmPassword}
              aria-invalid={Boolean(errors.confirmPassword)}
              aria-describedby={errors.confirmPassword ? "confirm-password-error" : undefined}
              onChange={(event) => update("confirmPassword", event.target.value.replace(/\D/g, "").slice(0, 64))}
            />
          </FormField>
          </div>
          <div className="grid gap-4" hidden={step !== 0}>
            <FormField id="profile-photo" label="Profile photo (optional)" error={errors.photo} hint="You can add one later from your account.">
              <div className="flex flex-col items-start gap-4 sm:flex-row sm:items-center">
                {photo ? (
                  <img src={photo} alt="Selected profile photo" className="h-20 w-20 rounded-full object-cover" />
                ) : (
                  <span className="flex h-20 w-20 items-center justify-center rounded-full border border-dashed border-border bg-surface-muted text-xs text-muted-foreground">
                    Photo
                  </span>
                )}
                <input
                  id="profile-photo"
                  name="photo"
                  type="file"
                  accept="image/*"
                  className="field py-2"
                  aria-invalid={Boolean(errors.photo)}
                  aria-describedby={errors.photo ? "profile-photo-error" : "profile-photo-hint"}
                  onChange={(event) => void onPhoto(event.target.files?.[0])}
                />
              </div>
            </FormField>
          </div>
          {errors.form ? (
            <p className="text-sm text-destructive" role="alert">
              {errors.form}
            </p>
          ) : null}
          <div className="flex flex-wrap gap-2">
            {step === 1 ? (
              <SecondaryButton type="button" onClick={() => setStep(0)}>
                Back
              </SecondaryButton>
            ) : null}
            {step === 0 ? (
              <PrimaryButton type="button" onClick={() => setStep(1)}>
                Continue
              </PrimaryButton>
            ) : (
              <PrimaryButton type="submit" disabled={pending}>
                {pending ? "Creating account…" : "Create account"}
              </PrimaryButton>
            )}
          </div>
        </form>
        <p className="mt-6 text-sm text-muted-foreground">
          Already registered?{" "}
          <button type="button" onClick={() => navigate("/login")} className="font-semibold text-primary">
            Login
          </button>
        </p>
      </div>
    </div>
  );
}
