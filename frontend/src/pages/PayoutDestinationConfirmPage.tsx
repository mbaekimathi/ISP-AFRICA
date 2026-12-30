import { useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { AlertTriangle, CheckCircle2, Send } from "lucide-react";
import { Logo } from "@/components/brand/Logo";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { LiveLoad } from "@/components/ui/LiveLoad";
import { usePageMeta } from "@/hooks/usePageMeta";
import { apiRequest } from "@/lib/api";

type Destination = {
  destination_type: string | null;
  destination_value: string;
  account_reference: string;
};

type ChangeSummary = {
  status: "pending" | "expired";
  current: Destination;
  next: Destination;
  expiresAt: string | null;
};

type ConfirmResult = {
  ok: boolean;
  message: string;
  destination: Destination;
};

function destinationLabel(destination: Destination | undefined) {
  if (!destination) return "—";
  const label = `${destination.destination_type || "?"} ${destination.destination_value || ""}`.trim();
  return destination.account_reference ? `${label} · ref ${destination.account_reference}` : label;
}

export function PayoutDestinationConfirmPage() {
  const navigate = useNavigate();
  usePageMeta("Confirm payout destination — ISP CENTRIC", "Approve a payout destination change from email.");
  const { token = "" } = useParams();
  const [summary, setSummary] = useState<ChangeSummary | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [confirming, setConfirming] = useState(false);
  const [result, setResult] = useState<ConfirmResult | null>(null);

  useEffect(() => {
    if (!token) {
      setError("That confirmation link is incomplete.");
      setLoading(false);
      return;
    }
    let stopped = false;
    apiRequest<ChangeSummary>(`/api/public/destination-change/${encodeURIComponent(token)}`)
      .then((body) => {
        if (stopped) return;
        setSummary(body);
        setError("");
      })
      .catch((cause: unknown) => {
        if (stopped) return;
        setError(cause instanceof Error ? cause.message : "That confirmation link could not be opened.");
      })
      .finally(() => {
        if (!stopped) setLoading(false);
      });
    return () => {
      stopped = true;
    };
  }, [token]);

  async function confirm() {
    if (!token || confirming) return;
    setConfirming(true);
    setError("");
    try {
      const body = await apiRequest<ConfirmResult>(`/api/public/destination-change/${encodeURIComponent(token)}/confirm`, {
        method: "POST",
        body: "{}",
      });
      setResult(body);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "That confirmation could not be completed.");
    } finally {
      setConfirming(false);
    }
  }

  if (loading) {
    return <LiveLoad label="Opening confirmation" />;
  }

  const done = Boolean(result);
  const expired = summary?.status === "expired";

  return (
    <div className="min-h-screen bg-surface-muted px-4 py-10">
      <div className="mx-auto grid w-full max-w-lg gap-6">
        <div className="flex justify-center">
          <Logo className="h-8" />
        </div>
        <section className="rounded-2xl border border-border bg-surface p-6 shadow-card">
          <div className="flex items-start gap-3">
            <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl bg-primary/10 text-primary" aria-hidden="true">
              {done ? <CheckCircle2 className="h-5 w-5" /> : <Send className="h-5 w-5" />}
            </span>
            <div className="min-w-0">
              <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-muted-foreground">Payout security</p>
              <h1 className="mt-1 text-xl font-semibold tracking-tight">
                {done ? "Destination approved" : "Confirm payout destination"}
              </h1>
              <p className="mt-1 text-sm text-muted-foreground">
                {done
                  ? result?.message
                  : expired
                    ? "This confirmation link expired. Save the destination change again to get a fresh email."
                    : "Approving switches your payout destination immediately. Ignore this page if you did not request the change."}
              </p>
            </div>
          </div>

          {error ? (
            <p className="notice mt-5" role="alert">
              {error}
            </p>
          ) : null}

          {summary ? (
            <dl className="mt-5 grid gap-0 text-sm">
              {[
                ["Current destination", destinationLabel(summary.current)],
                ["New destination", destinationLabel(summary.next)],
                ["Link expires", summary.expiresAt || "—"],
              ].map(([label, value]) => (
                <div key={label} className="flex flex-wrap items-center justify-between gap-2 border-t border-border py-3">
                  <dt className="text-muted-foreground">{label}</dt>
                  <dd className="font-medium">{value}</dd>
                </div>
              ))}
            </dl>
          ) : null}

          {!done && !expired && summary?.status === "pending" ? (
            <div className="mt-5 grid gap-3">
              <p className="inline-flex items-start gap-2 rounded-xl border border-warning-border/60 bg-warning-soft/70 px-3 py-2 text-xs text-warning">
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                Only approve if you requested this change — payouts go to the new destination as soon as you confirm.
              </p>
              <PrimaryButton type="button" disabled={confirming} onClick={() => void confirm()}>
                {confirming ? "Approving…" : "Approve new destination"}
              </PrimaryButton>
            </div>
          ) : null}

          <div className="mt-6">
            <SecondaryButton type="button" onClick={() => navigate("/login")}>Back to sign in</SecondaryButton>
          </div>
        </section>
      </div>
    </div>
  );
}
