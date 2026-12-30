import { Check, Landmark, Loader2, Plus, Send, Timer, Trash2, XCircle } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { SettingsVerificationGate } from "@/components/auth/SettingsVerificationGate";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { PageHeader } from "@/components/ui/DetailGrid";
import { FormField } from "@/components/ui/FormField";
import { usePageMeta } from "@/hooks/usePageMeta";
import { apiRequest } from "@/lib/api";
import { cn } from "@/lib/cn";

type SettlementMode = "immediate" | "delayed" | "transactions" | "scheduled";

type PayoutSettings = {
  gateway_mode: string;
  settlement_mode: SettlementMode;
  hold_hours: number;
  settle_every_n_tx: number | null;
  settle_schedule: { day: string; time: string }[] | null;
  destination_type: "phone" | "paybill" | "till" | null;
  destination_value: string;
  account_reference: string;
  min_payout_override: string | null;
  pending_change: string | null;
  pending_change_effective_at: string | null;
  pending_change_expires_at: string | null;
};

function pendingDestinationLabel(raw: string | null | undefined) {
  if (!raw) return "";
  try {
    const change = JSON.parse(raw) as { destination_type?: string; destination_value?: string; account_reference?: string };
    const label = `${change.destination_type || "?"} ${change.destination_value || ""}`.trim();
    return change.account_reference ? `${label} · ref ${change.account_reference}` : label;
  } catch {
    return "";
  }
}

type GatewayFees = {
  configured: boolean;
  minPayout?: string;
};

const SCHEDULE_DAYS = [
  { id: "daily", label: "Every day" },
  { id: "monday", label: "Monday" },
  { id: "tuesday", label: "Tuesday" },
  { id: "wednesday", label: "Wednesday" },
  { id: "thursday", label: "Thursday" },
  { id: "friday", label: "Friday" },
  { id: "saturday", label: "Saturday" },
  { id: "sunday", label: "Sunday" },
] as const;

function money(value: string | number | null | undefined) {
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  return new Intl.NumberFormat("en-KE", { style: "currency", currency: "KES", minimumFractionDigits: 0 }).format(amount);
}

export function GatewaySettingsPage() {
  usePageMeta("Gateway settings — ISP CENTRIC", "Choose where gateway payouts go and how often collected money is sent to you.");
  const [settings, setSettings] = useState<PayoutSettings | null>(null);
  const [readOnly, setReadOnly] = useState(false);
  const [destType, setDestType] = useState<"phone" | "paybill" | "till">("phone");
  const [destinationValue, setDestinationValue] = useState("");
  const [accountRef, setAccountRef] = useState("");
  const [password, setPassword] = useState("");
  const [unlocked, setUnlocked] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [pending, setPending] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [fees, setFees] = useState<GatewayFees | null>(null);
  const [settleMode, setSettleMode] = useState<SettlementMode>("immediate");
  const [holdHours, setHoldHours] = useState("");
  const [everyNTx, setEveryNTx] = useState("");
  const [periods, setPeriods] = useState<{ day: string; time: string }[]>([]);
  const [minPayout, setMinPayout] = useState("");
  const [checkState, setCheckState] = useState<"idle" | "checking" | "ok" | "failed">("idle");
  const [checks, setChecks] = useState<{ key: string; ok: boolean; detail: string }[]>([]);

  const apply = useCallback((body: { settings: PayoutSettings; readOnly: boolean }) => {
    setSettings(body.settings);
    setReadOnly(body.readOnly);
    if (body.readOnly) setUnlocked(true);
    setSettleMode(body.settings?.settlement_mode ?? "immediate");
    setHoldHours(body.settings?.hold_hours ? String(body.settings.hold_hours) : "");
    setEveryNTx(body.settings?.settle_every_n_tx ? String(body.settings.settle_every_n_tx) : "");
    setPeriods(body.settings?.settle_schedule ?? []);
    setMinPayout(body.settings?.min_payout_override ?? "");
    setDestType(body.settings?.destination_type ?? "phone");
    setAccountRef(body.settings?.account_reference ?? "");
    setLoaded(true);
  }, []);

  useEffect(() => {
    apiRequest<{ settings: PayoutSettings; readOnly: boolean }>("/api/gateway/settings")
      .then(apply)
      .catch((cause: unknown) => {
        setLoaded(true);
        setError(cause instanceof Error ? cause.message : "Gateway settings could not be loaded.");
      });
    apiRequest<GatewayFees>("/api/gateway/fees")
      .then(setFees)
      .catch(() => undefined);
  }, [apply]);

  function save(body: Record<string, unknown>) {
    setError("");
    setNotice("");
    setPending(true);
    apiRequest<{ outcome: string; settings: PayoutSettings }>("/api/gateway/settings", {
      method: "POST",
      body: JSON.stringify({ ...body, password }),
    })
      .then((result) => {
        if (result.settings) {
          setSettings((current) => (current ? { ...current, ...result.settings } : result.settings));
          setSettleMode(result.settings.settlement_mode ?? "immediate");
          setHoldHours(result.settings.hold_hours ? String(result.settings.hold_hours) : "");
          setEveryNTx(result.settings.settle_every_n_tx ? String(result.settings.settle_every_n_tx) : "");
          setPeriods(result.settings.settle_schedule ?? []);
          setMinPayout(result.settings.min_payout_override ?? "");
          setDestType(result.settings.destination_type ?? "phone");
          setAccountRef(result.settings.account_reference ?? "");
        }
        setDestinationValue("");
        setNotice(
          result.outcome === "destination-pending"
            ? "Saved — check your email to approve the new payout destination."
            : result.outcome === "destination-set"
              ? "Saved — the payout destination is set."
              : "Saved.",
        );
      })
      .catch((cause: unknown) =>
        setError(cause instanceof Error ? cause.message : "Gateway settings could not be saved."))
      .finally(() => setPending(false));
  }

  function runCheck(thenOptIn: boolean) {
    setError("");
    setCheckState("checking");
    apiRequest<{ ok: boolean; checks: { key: string; ok: boolean; detail: string }[] }>(
      "/api/gateway/settings/check",
    )
      .then((body) => {
        setChecks(body.checks);
        setCheckState(body.ok ? "ok" : "failed");
        if (body.ok && thenOptIn) save({ gatewayMode: "company_gateway" });
      })
      .catch((cause: unknown) => {
        setCheckState("failed");
        setError(cause instanceof Error ? cause.message : "The gateway check could not be completed.");
      });
  }

  const destinationDigits = destinationValue.replace(/\D/g, "");
  const destinationValid =
    !destinationValue.trim() ||
    (destType === "phone"
      ? /^(?:254[17]\d{8}|0[17]\d{8}|[17]\d{8})$/.test(destinationDigits)
      : /^\d{4,10}$/.test(destinationDigits));
  const completePeriods = periods.filter((period) => period.day && period.time);
  const needsEveryNTx = settleMode === "transactions" && !(Number(everyNTx) >= 1);
  const needsPeriod = settleMode === "scheduled" && !completePeriods.length;
  const pooled = settings?.gateway_mode === "company_gateway";

  return (
    <div className="page-shell py-6 sm:py-8">
      <PageHeader
        title="Gateway settings"
        description="Choose where payouts go and how often money collected by the company is sent to you."
      />
      {!loaded ? (
        <section className="card mt-4 px-5 py-8 text-sm text-muted-foreground">
          Loading gateway settings…
        </section>
      ) : (
        <section className="form-card mt-4 max-w-2xl">
          <div className="flex items-center gap-3">
            <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-primary/10 text-primary" aria-hidden="true">
              <Timer className="h-5 w-5" />
            </span>
            <div className="grid gap-0.5">
              <h2 className="text-lg font-semibold">Gateway settings</h2>
              <p className="text-sm text-muted-foreground">
                Choose where payouts go and how often money collected by the company is sent to you.
              </p>
            </div>
          </div>

          {readOnly ? (
            <p className="notice mt-4" role="status">
              Staff view — only the account owner can change payout settings.
            </p>
          ) : null}
          {error ? (
            <p className="notice mt-4" role="alert">
              {error}
            </p>
          ) : null}
          {notice ? (
            <p className="notice mt-4 border-success-border bg-success-soft/60" role="status">
              {notice}
            </p>
          ) : null}

          {!unlocked ? (
            <SettingsVerificationGate<PayoutSettings>
              description="Enter your account password, then the 6-digit verification code we send to your email or phone, to view and change payout destination or frequency."
              onUnlocked={(confirmedPassword, result) => {
                setPassword(confirmedPassword);
                if (result.settings) {
                  setSettings((current) =>
                    current ? { ...current, ...result.settings } : (result.settings ?? null),
                  );
                }
                setUnlocked(true);
              }}
            />
          ) : (
            <div className="mt-4 grid gap-4">
              <div className="grid gap-4 border-t border-border pt-4 first:border-0 first:pt-0">
                <div className="flex items-center gap-2.5">
                  <span
                    className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary"
                    aria-hidden="true"
                  >
                    <Landmark className="h-4 w-4" />
                  </span>
                  <div className="grid gap-0.5">
                    <h3 className="text-sm font-semibold text-foreground">How you collect</h3>
                    <p className="text-sm text-muted-foreground">
                      {pooled
                        ? "Payments pool through the company shortcode and settle to the destination below."
                        : "Payments go through your own Daraja API — opt in to have the company collect for you instead."}
                    </p>
                  </div>
                </div>
                <div
                  className={cn(
                    "grid gap-3 rounded-xl border p-4",
                    pooled
                      ? "border-success-border/60 bg-success-soft/50"
                      : "border-border bg-surface-muted/40",
                  )}
                >
                  {pooled ? (
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <p className="text-sm font-medium text-foreground">
                        Collections are pooled through the company shortcode.
                      </p>
                      <div className="flex flex-wrap items-center gap-2">
                        <SecondaryButton
                          type="button"
                          disabled={readOnly || pending || checkState === "checking"}
                          onClick={() => runCheck(false)}
                        >
                          {checkState === "checking" ? "Checking…" : "Test connection"}
                        </SecondaryButton>
                        <SecondaryButton
                          type="button"
                          disabled={readOnly || pending || !password}
                          onClick={() => save({ gatewayMode: "own_daraja" })}
                        >
                          Switch back to my Daraja
                        </SecondaryButton>
                      </div>
                    </div>
                  ) : (
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <p className="text-sm text-muted-foreground">
                        Check the connection — if everything is set up you're opted in automatically
                        and subscribers start paying the company shortcode.
                      </p>
                      <PrimaryButton
                        type="button"
                        disabled={readOnly || pending || !password || checkState === "checking"}
                        onClick={() => runCheck(true)}
                      >
                        {checkState === "checking" ? (
                          <span className="inline-flex items-center gap-2">
                            <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                            Checking…
                          </span>
                        ) : (
                          "Check connection & opt in"
                        )}
                      </PrimaryButton>
                    </div>
                  )}
                  {checks.length ? (
                    <ul className="grid gap-1.5">
                      {checks.map((check) => (
                        <li key={check.key} className="flex items-start gap-2 text-sm">
                          {check.ok ? (
                            <Check className="mt-0.5 h-4 w-4 shrink-0 text-success" aria-hidden="true" />
                          ) : (
                            <XCircle
                              className="mt-0.5 h-4 w-4 shrink-0 text-destructive"
                              aria-hidden="true"
                            />
                          )}
                          <span className={check.ok ? "text-foreground" : "text-destructive"}>
                            {check.detail}
                          </span>
                        </li>
                      ))}
                    </ul>
                  ) : null}
                </div>
              </div>

              <div className="grid gap-4 border-t border-border pt-4 first:border-0 first:pt-0">
                <div className="flex items-center gap-2.5">
                  <span
                    className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary"
                    aria-hidden="true"
                  >
                    <Send className="h-4 w-4" />
                  </span>
                  <div className="grid gap-0.5">
                    <h3 className="text-sm font-semibold text-foreground">Where to send your money</h3>
                    {settings?.destination_type ? (
                      <p className="text-sm text-muted-foreground">
                        Currently sent to {settings.destination_type} {settings.destination_value}
                        {settings.account_reference ? ` · ref ${settings.account_reference}` : ""}.
                      </p>
                    ) : null}
                    {settings?.pending_change ? (
                      <p className="text-sm text-warning">
                        Change to {pendingDestinationLabel(settings.pending_change)} waiting for your email approval
                        {settings.pending_change_expires_at ? ` — link expires ${settings.pending_change_expires_at}` : ""}.
                      </p>
                    ) : null}
                  </div>
                </div>
                <FormField id="gw-ledger-dest-type" label="Send payouts to">
                  <select
                    id="gw-ledger-dest-type"
                    className="field"
                    value={destType}
                    disabled={readOnly || pending}
                    onChange={(event) =>
                      setDestType(event.target.value as "phone" | "paybill" | "till")
                    }
                  >
                    <option value="phone">M-Pesa phone number</option>
                    <option value="paybill">Paybill</option>
                    <option value="till">Buy Goods till</option>
                  </select>
                </FormField>
                <FormField
                  id="gw-ledger-destination"
                  label={
                    destType === "phone"
                      ? "M-Pesa phone number"
                      : destType === "paybill"
                        ? "Paybill number"
                        : "Buy Goods till number"
                  }
                  hint={
                    !destinationValid
                      ? destType === "phone"
                        ? "Enter a valid Kenyan mobile number (07… or 2547…)."
                        : "Enter the shortcode digits only."
                      : "Payouts go there automatically. Leave empty to keep the current destination."
                  }
                >
                  <input
                    id="gw-ledger-destination"
                    className="field"
                    inputMode="tel"
                    placeholder={
                      destType === "phone"
                        ? "e.g. 0712 345 678"
                        : destType === "paybill"
                          ? "e.g. 400200"
                          : "e.g. 6543210"
                    }
                    value={destinationValue}
                    disabled={readOnly || pending}
                    onChange={(event) => setDestinationValue(event.target.value)}
                  />
                </FormField>
                {destType === "paybill" ? (
                  <FormField
                    id="gw-ledger-account-ref"
                    label="Account reference"
                    hint="The account number the payout is marked against on the paybill. Leave empty to use your ISP account code."
                  >
                    <input
                      id="gw-ledger-account-ref"
                      className="field"
                      placeholder="e.g. your account number on the paybill"
                      maxLength={13}
                      value={accountRef}
                      disabled={readOnly || pending}
                      onChange={(event) => setAccountRef(event.target.value)}
                    />
                  </FormField>
                ) : null}
              </div>

              <div className="grid gap-4 border-t border-border pt-4">
                <div className="flex items-center gap-2.5">
                  <span
                    className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary"
                    aria-hidden="true"
                  >
                    <Timer className="h-4 w-4" />
                  </span>
                  <div className="grid gap-0.5">
                    <h3 className="text-sm font-semibold text-foreground">How often you're paid</h3>
                    <p className="text-sm text-muted-foreground">
                      Choose when money collected by the company is sent to your destination.
                    </p>
                  </div>
                </div>
                <div className="grid gap-4 sm:grid-cols-2">
                  <FormField id="gw-ledger-settle-mode" label="Payout frequency">
                    <select
                      id="gw-ledger-settle-mode"
                      className="field"
                      value={settleMode}
                      disabled={readOnly || pending}
                      onChange={(event) => setSettleMode(event.target.value as SettlementMode)}
                    >
                      <option value="immediate">As soon as money arrives</option>
                      <option value="delayed">After a holding period</option>
                      <option value="transactions">After a number of payments</option>
                      <option value="scheduled">On a set schedule</option>
                    </select>
                  </FormField>
                  {settleMode === "delayed" ? (
                    <FormField
                      id="gw-ledger-hold-hours"
                      label="Hold collections for"
                      hint="Each payment becomes payable this many hours after it confirms (1–720)."
                    >
                      <div className="flex items-center gap-2">
                        <input
                          id="gw-ledger-hold-hours"
                          className="field"
                          inputMode="numeric"
                          value={holdHours}
                          disabled={readOnly || pending}
                          onChange={(event) =>
                            setHoldHours(event.target.value.replace(/\D/g, "").slice(0, 3))
                          }
                        />
                        <span className="shrink-0 text-sm text-muted-foreground">hours</span>
                      </div>
                    </FormField>
                  ) : null}
                  {settleMode === "transactions" ? (
                    <FormField
                      id="gw-ledger-every-n"
                      label="Pay out after every"
                      hint="A payout runs once this many payments have been collected (1–10,000)."
                    >
                      <div className="flex items-center gap-2">
                        <input
                          id="gw-ledger-every-n"
                          className="field"
                          inputMode="numeric"
                          value={everyNTx}
                          disabled={readOnly || pending}
                          onChange={(event) =>
                            setEveryNTx(event.target.value.replace(/\D/g, "").slice(0, 5))
                          }
                        />
                        <span className="shrink-0 text-sm text-muted-foreground">payments</span>
                      </div>
                    </FormField>
                  ) : null}
                  <FormField
                    id="gw-ledger-min-payout"
                    label="Minimum payout amount"
                    hint="Optional — wait until at least this much is due. Leave empty for the company minimum."
                  >
                    <input
                      id="gw-ledger-min-payout"
                      className="field"
                      inputMode="decimal"
                      placeholder={
                        fees?.minPayout && Number(fees.minPayout) > 0
                          ? `Company minimum ${money(fees.minPayout)}`
                          : "e.g. 500"
                      }
                      value={minPayout}
                      disabled={readOnly || pending}
                      onChange={(event) =>
                        setMinPayout(event.target.value.replace(/[^\d.]/g, "").slice(0, 12))
                      }
                    />
                  </FormField>
                </div>
                {settleMode === "scheduled" ? (
                  <div className="grid gap-2">
                    <p className="text-sm font-medium text-foreground">Payout times</p>
                    {periods.map((period, index) => (
                      <div key={index} className="flex items-center gap-2">
                        <select
                          className="field flex-1"
                          value={period.day}
                          disabled={readOnly || pending}
                          aria-label={`Payout day ${index + 1}`}
                          onChange={(event) =>
                            setPeriods((current) =>
                              current.map((entry, i) =>
                                i === index ? { ...entry, day: event.target.value } : entry,
                              ),
                            )
                          }
                        >
                          {SCHEDULE_DAYS.map((day) => (
                            <option key={day.id} value={day.id}>
                              {day.label}
                            </option>
                          ))}
                        </select>
                        <input
                          type="time"
                          className="field w-32"
                          value={period.time}
                          disabled={readOnly || pending}
                          aria-label={`Payout time ${index + 1}`}
                          onChange={(event) =>
                            setPeriods((current) =>
                              current.map((entry, i) =>
                                i === index ? { ...entry, time: event.target.value } : entry,
                              ),
                            )
                          }
                        />
                        <button
                          type="button"
                          className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg text-muted-foreground transition hover:bg-surface-muted hover:text-destructive disabled:opacity-60"
                          aria-label={`Remove payout time ${index + 1}`}
                          disabled={readOnly || pending}
                          onClick={() =>
                            setPeriods((current) => current.filter((_, i) => i !== index))
                          }
                        >
                          <Trash2 className="h-4 w-4" aria-hidden="true" />
                        </button>
                      </div>
                    ))}
                    <div>
                      <SecondaryButton
                        type="button"
                        disabled={readOnly || pending || periods.length >= 24}
                        onClick={() =>
                          setPeriods((current) => [...current, { day: "daily", time: "09:00" }])
                        }
                      >
                        <Plus className="h-4 w-4" aria-hidden="true" />
                        Add a payout time
                      </SecondaryButton>
                    </div>
                    <p className="text-caption text-muted-foreground">
                      Money is sent at each listed time — for example every day at 09:00, or Fridays
                      at 17:00.
                    </p>
                  </div>
                ) : null}
              </div>

              {!readOnly ? (
                <div className="sticky bottom-3 flex flex-wrap items-center gap-3 rounded-xl border border-border bg-surface/90 px-4 py-3 shadow-card backdrop-blur-md">
                  <PrimaryButton
                    type="button"
                    disabled={
                      pending ||
                      !password ||
                      !destinationValid ||
                      needsEveryNTx ||
                      needsPeriod
                    }
                    onClick={() => {
                      const body: Record<string, unknown> = {
                        settlementMode: settleMode,
                        minPayoutOverride: minPayout.trim(),
                      };
                      if (settleMode === "delayed" && holdHours.trim()) {
                        body.holdHours = holdHours.trim();
                      }
                      if (settleMode === "transactions") {
                        body.settleEveryNTx = everyNTx.trim();
                      }
                      if (settleMode === "scheduled") {
                        body.settleSchedule = completePeriods;
                      }
                      if (destinationValue.trim()) {
                        body.destination = {
                          type: destType,
                          value: destinationValue.trim(),
                          accountReference:
                            destType === "paybill" ? accountRef.trim() : "",
                        };
                      }
                      save(body);
                    }}
                  >
                    Save gateway settings
                  </PrimaryButton>
                </div>
              ) : null}
            </div>
          )}
        </section>
      )}
    </div>
  );
}
