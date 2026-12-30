import { useEffect, useRef, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import * as Dialog from "@radix-ui/react-dialog";
import { ArrowLeft, CalendarClock, Wallet } from "lucide-react";
import { DestructiveButton, PrimaryButton, SecondaryButton, SuccessButton, WarningButton } from "@/components/ui/Buttons";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { FormField, FormPicker } from "@/components/ui/FormField";
import { LiveLoad } from "@/components/ui/LiveLoad";
import { StkPaymentStatus, type StkPhase } from "@/components/ui/StkPaymentStatus";
import { usePageMeta } from "@/hooks/usePageMeta";
import { apiRequest } from "@/lib/api";
import { clientPage } from "@/lib/accounts";
import { useAuth } from "@/providers/AuthProvider";
import { billingLabelFor, invoiceTone, type Subscriber } from "@/pages/PppoeCustomerPage";

function shiftDay(day: string, days: number) {
  const value = new Date(`${day}T00:00:00`);
  value.setDate(value.getDate() + days);
  const month = `${value.getMonth() + 1}`.padStart(2, "0");
  const date = `${value.getDate()}`.padStart(2, "0");
  return `${value.getFullYear()}-${month}-${date}`;
}

function cycleDaysFromAnchor(cycle: string, customDays: number, anchor: string) {
  if (cycle === "weekly") return 7;
  if (cycle === "custom") return Math.max(1, customDays);
  const months = cycle === "quarterly" ? 3 : 1;
  const start = new Date(`${anchor}T00:00:00`);
  const end = new Date(start.getFullYear(), start.getMonth() + months, start.getDate());
  if (end.getDate() !== start.getDate()) end.setDate(0);
  return Math.max(1, Math.round((end.getTime() - start.getTime()) / 86400000));
}

export function PppoeCustomerTransactionsPage() {
  const navigate = useNavigate();
  const { subscriberId = "" } = useParams();
  const [search] = useSearchParams();
  const { user } = useAuth();
  const [subscriber, setSubscriber] = useState<Subscriber | null>(null);
  const [message, setMessage] = useState("");
  const [amount, setAmount] = useState("");
  const [reference, setReference] = useState("");
  const [startDate, setStartDate] = useState("");
  const [payOpen, setPayOpen] = useState(search.get("pay") === "1");
  const [payTab, setPayTab] = useState<"recharge" | "adjust">("recharge");
  const [payMethod, setPayMethod] = useState<"cash" | "mpesa" | "unpaid">("cash");
  const [adjustDays, setAdjustDays] = useState("");
  const [payError, setPayError] = useState("");
  const [stkPhase, setStkPhase] = useState<StkPhase | "idle">("idle");
  const [stkInfo, setStkInfo] = useState<{ checkoutId: string; phone: string; amount: string } | null>(null);
  const [stkReason, setStkReason] = useState("");
  const [stkReceipt, setStkReceipt] = useState("");
  const [stkNote, setStkNote] = useState("");
  const [stkElapsed, setStkElapsed] = useState(0);
  const amountRef = useRef<HTMLInputElement>(null);

  usePageMeta("Customer transactions — ISP CENTRIC", "Payments and invoices for one PPPoE client.");

  function primePaymentForm(target: Subscriber) {
    const today = new Date().toISOString().slice(0, 10);
    const pending = target.status === "pending_activation" || target.billing.billingStatus === "pending";
    setStartDate(pending && target.startDate ? target.startDate : today);
    const price = Number(target.billing.price);
    setAmount(price > 0 ? String(price) : "");
  }

  function load() {
    apiRequest<{ subscriber: Subscriber }>(`/api/pppoe/subscribers/${subscriberId}`)
      .then((body) => {
        setSubscriber(body.subscriber);
        if (search.get("pay") === "1") primePaymentForm(body.subscriber);
        setMessage("");
      })
      .catch((error: unknown) => setMessage(error instanceof Error ? error.message : "That client could not be loaded."));
  }

  useEffect(() => {
    load();
  }, [subscriberId]);

  async function post(action: string, body: Record<string, unknown>) {
    setMessage("");
    try {
      const response = await apiRequest<{ subscriber?: Subscriber }>(`/api/pppoe/subscribers/${subscriberId}/${action}`, {
        method: "POST",
        body: JSON.stringify(body),
      });
      if (response.subscriber) setSubscriber(response.subscriber);
      else load();
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "That action could not be completed.");
    }
  }

  async function sendStk(target: Subscriber) {
    setPayError("");
    setStkReason("");
    setStkReceipt("");
    setStkNote("");
    setStkPhase("sending");
    setStkElapsed(0);
    try {
      const response = await apiRequest<{
        subscriber?: Subscriber & { stk?: { checkoutId?: string; phone?: string; amount?: string } };
      }>(`/api/pppoe/subscribers/${subscriberId}/payment`, {
        method: "POST",
        body: JSON.stringify({ amount, method: "stk" }),
      });
      const started = response.subscriber?.stk;
      if (response.subscriber) setSubscriber(response.subscriber);
      if (!started?.checkoutId) throw new Error("M-Pesa did not return a payment reference.");
      setStkInfo({
        checkoutId: started.checkoutId,
        phone: started.phone || target.phone,
        amount: started.amount || amount,
      });
      setStkPhase("waiting");
    } catch (error) {
      setStkPhase("idle");
      setPayError(error instanceof Error ? error.message : "The M-Pesa prompt could not be sent.");
    }
  }

  useEffect(() => {
    if (stkPhase !== "waiting" || !stkInfo) return;
    let stopped = false;
    let timer = 0;
    let misses = 0;
    const tick = async () => {
      try {
        const body = await apiRequest<{ state?: string; reason?: string; receipt?: string }>(
          `/api/pppoe/subscribers/${subscriberId}/payment-status?id=${encodeURIComponent(stkInfo.checkoutId)}`,
        );
        if (stopped) return;
        misses = 0;
        setStkNote("");
        if (body.state === "paid") {
          setStkReceipt(body.receipt || "");
          setStkPhase("paid");
          load();
          return;
        }
        if (body.state === "failed") {
          setStkReason(body.reason || "The payment was not completed.");
          setStkPhase("failed");
          return;
        }
      } catch {
        // Transient errors keep waiting — the next tick retries — but don't
        // leave the watcher blind if the status service is unreachable.
        misses += 1;
        if (misses >= 4) {
          setStkNote("The status check is not responding — still watching. Check M-Pesa messages if this keeps up.");
        }
      }
      timer = window.setTimeout(tick, 2500);
    };
    timer = window.setTimeout(tick, 2000);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [stkPhase, stkInfo, subscriberId]);

  useEffect(() => {
    if (stkPhase !== "sending" && stkPhase !== "waiting") return;
    const startedAt = Date.now() - stkElapsed * 1000;
    const interval = window.setInterval(() => {
      setStkElapsed(Math.floor((Date.now() - startedAt) / 1000));
    }, 1000);
    return () => window.clearInterval(interval);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stkPhase]);

  async function applyAdjust() {
    setPayError("");
    try {
      const response = await apiRequest<{ subscriber?: Subscriber }>(`/api/pppoe/subscribers/${subscriberId}/adjust`, {
        method: "POST",
        body: JSON.stringify({ days: adjustDays.trim() }),
      });
      if (response.subscriber) setSubscriber(response.subscriber);
      else load();
      changePayOpen(false);
    } catch (error) {
      setPayError(error instanceof Error ? error.message : "The date adjustment could not be saved.");
    }
  }

  function changePayOpen(open: boolean) {
    setPayOpen(open);
    if (!open) {
      setStkPhase("idle");
      setStkInfo(null);
      setStkReason("");
      setStkReceipt("");
      setStkNote("");
      setPayError("");
      setPayTab("recharge");
      setPayMethod("cash");
      setAdjustDays("");
    }
  }

  if (!subscriber) {
    if (message) {
      return <div className="page-shell py-8 text-sm text-muted-foreground">{message}</div>;
    }
    return <LiveLoad label="Loading transactions" />;
  }

  const home = (path: string) => (user ? clientPage(user, path) : path);
  const billing = billingLabelFor(subscriber.billingStatus);
  const outstandingDue = Number(subscriber.billing.outstanding) > 0;
  const today = new Date().toISOString().slice(0, 10);
  const firstCyclePending =
    subscriber.status === "pending_activation" || subscriber.billing.billingStatus === "pending";
  // Ended or expired service can't stack on the old due date — the payment
  // restarts access from a chosen start day.
  const serviceEnded = ["expired", "disconnected", "cancelled"].includes(subscriber.status);
  const paidUp = Boolean(
    !firstCyclePending && !serviceEnded && subscriber.billing.nextDueDate && subscriber.billing.nextDueDate >= today,
  );
  const paidAmount = Number(amount);
  const packagePrice = Number(subscriber.billing.price);
  const anchorDay = paidUp ? (subscriber.billing.nextDueDate as string) : startDate || today;
  const periodDays = cycleDaysFromAnchor(subscriber.billing.billingCycle, subscriber.billing.cycleDays, anchorDay);
  const purchasedDays =
    packagePrice > 0 && paidAmount > 0 ? Math.max(1, Math.ceil((paidAmount * periodDays) / packagePrice)) : 0;
  const dueDate = purchasedDays > 0 ? shiftDay(anchorDay, purchasedDays) : null;
  const newExpiry = dueDate ? shiftDay(dueDate, subscriber.billing.graceDays) : null;
  const adjustDelta = Number.parseInt(adjustDays, 10);
  const adjustDue = adjustDelta && subscriber.billing.nextDueDate ? shiftDay(subscriber.billing.nextDueDate, adjustDelta) : null;
  const adjustExpiry = adjustDelta && subscriber.billing.expiry ? shiftDay(subscriber.billing.expiry, adjustDelta) : null;

  const ledger = [
    ...subscriber.billing.invoices.map((invoice) => ({
      id: `inv-${invoice.id}`,
      createdAt: invoice.createdAt,
      label: invoice.purpose ? invoice.purpose.charAt(0).toUpperCase() + invoice.purpose.slice(1) : "Invoice",
      labelClass: invoice.status === "pending" ? "text-destructive" : "",
      amount: `KSh ${invoice.amount}`,
      badge: <StatusBadge tone={invoiceTone(invoice.status)}>{invoice.status}</StatusBadge>,
      payment: false,
      reference: invoice.reference,
    })),
    ...subscriber.billing.payments.map((payment) => ({
      id: `pay-${payment.id}`,
      createdAt: payment.createdAt,
      label: `Payment · ${payment.method}`,
      labelClass: payment.method === "mpesa" || payment.method === "stk" ? "text-success" : "text-warning",
      amount: `KSh ${payment.amount}`,
      badge: null,
      payment: true,
      reference: payment.reference,
    })),
  ].sort((a, b) => b.createdAt.localeCompare(a.createdAt));

  return (
    <div className="page-shell py-8">
      <SecondaryButton type="button" onClick={() => navigate(home(`/pppoe/${subscriberId}`))}>
        <ArrowLeft className="h-4 w-4" />
        Back to customer
      </SecondaryButton>

      <section className="mt-4 rounded-2xl border border-border bg-surface shadow-card">
        <div className="bg-gradient-to-r from-primary/10 via-primary/5 to-transparent px-5 py-5 sm:px-6">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="min-w-0">
              <h1 className="truncate text-xl font-semibold tracking-tight text-foreground">
                {subscriber.firstName} {subscriber.lastName}
              </h1>
              <p className="mt-0.5 truncate text-sm text-muted-foreground">
                {subscriber.phone} · {subscriber.username} · {subscriber.packageName}
              </p>
            </div>
            <PrimaryButton
              type="button"
              onClick={() => {
                primePaymentForm(subscriber);
                setPayOpen(true);
                window.setTimeout(() => amountRef.current?.focus(), 50);
              }}
            >
              Record payment
            </PrimaryButton>
          </div>
          <div className="mt-4 flex flex-wrap items-center gap-x-3 gap-y-2">
            <StatusBadge tone={billing.tone}>{billing.label}</StatusBadge>
            <span className="flex items-center gap-1.5 text-sm text-muted-foreground">
              <Wallet className="h-3.5 w-3.5" aria-hidden="true" />
              {outstandingDue ? `KSh ${subscriber.billing.outstanding} outstanding` : "Nothing outstanding"}
            </span>
            <span className="flex items-center gap-1.5 text-sm text-muted-foreground">
              <CalendarClock className="h-3.5 w-3.5" aria-hidden="true" />
              Access expires {subscriber.billing.expiry ?? "—"}
            </span>
          </div>
        </div>
      </section>

      <section className="mt-4 rounded-2xl border border-border bg-surface p-5 shadow-card sm:px-6">
        <h2 className="text-sm font-semibold">Transactions</h2>
        {ledger.length === 0 ? (
          <p className="mt-3 text-sm text-muted-foreground">No invoices or payments yet.</p>
        ) : (
          <ul className="mt-3 grid gap-2 text-sm">
            {ledger.map((entry) => (
              <li key={entry.id} className="flex flex-wrap items-center justify-between gap-2 border-b border-border py-2">
                <span>
                  <span className={`block font-medium ${entry.labelClass}`}>{entry.label}</span>
                  <span className="block text-xs text-muted-foreground">
                    {entry.createdAt}
                    {entry.reference ? ` · Ref ${entry.reference}` : ""}
                  </span>
                </span>
                <span className="flex items-center gap-2">
                  <span className={entry.payment ? "font-medium text-success" : "font-medium"}>{entry.amount}</span>
                  {entry.badge}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>

      {message ? <p className="mt-4 notice" role="alert">{message}</p> : null}

      <Dialog.Root open={payOpen} onOpenChange={changePayOpen}>
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content className="dialog-content">
            <div>
              <Dialog.Title className="text-base font-semibold text-foreground">
                {stkPhase !== "idle" ? "M-Pesa payment" : payTab === "adjust" ? "Adjust dates" : "Record payment"}
              </Dialog.Title>
              <Dialog.Description className="mt-2 text-sm text-muted-foreground">
                {stkPhase !== "idle"
                  ? `Live status for ${subscriber.firstName} ${subscriber.lastName} — keep this window open.`
                  : payTab === "adjust"
                    ? `Add or remove days on ${subscriber.firstName} ${subscriber.lastName}'s access — no payment is recorded and they get an SMS with the change.`
                    : `Extend access for ${subscriber.firstName} ${subscriber.lastName} — record a cash or M-Pesa payment, send an STK prompt, or recharge without payment.`}
              </Dialog.Description>
            </div>
            {stkPhase === "idle" ? (
              <>
                <FormPicker
                  label="Payment action"
                  value={payTab}
                  onChange={(id) => {
                    setPayTab(id as "recharge" | "adjust");
                    setPayError("");
                  }}
                  options={[
                    { id: "recharge", label: "Recharge" },
                    { id: "adjust", label: "Adjust dates" },
                  ]}
                />
                {payTab === "adjust" ? (
                  <form
                    className="grid gap-3"
                    onSubmit={(event) => {
                      event.preventDefault();
                      void applyAdjust();
                    }}
                  >
                    <FormField id="adjust-days" label="Days to add or remove" hint="Use a negative number to take days away, e.g. -3.">
                      <input
                        id="adjust-days"
                        type="number"
                        step={1}
                        className="field"
                        value={adjustDays}
                        onChange={(event) => setAdjustDays(event.target.value)}
                        placeholder="e.g. 5 or -3"
                      />
                    </FormField>
                    {adjustDelta ? (
                      <p className="text-xs text-muted-foreground">
                        {adjustDue ? `Due date moves to ${adjustDue}` : "No due date set"}
                        {adjustExpiry ? ` · access until ${adjustExpiry}` : ""}
                      </p>
                    ) : null}
                    {payError ? <p className="notice" role="alert">{payError}</p> : null}
                    <div className="flex flex-wrap justify-end gap-2">
                      <SecondaryButton type="button" onClick={() => changePayOpen(false)}>Cancel</SecondaryButton>
                      <PrimaryButton type="submit" disabled={!adjustDelta}>Apply adjustment</PrimaryButton>
                    </div>
                  </form>
                ) : (
              <form
                className="grid gap-3"
                onSubmit={(event) => {
                  event.preventDefault();
                  void post("renew", {
                    amount,
                    method: payMethod,
                    mpesaReference: reference,
                    ...(!paidUp && startDate ? { startDate } : {}),
                  }).then(() => changePayOpen(false));
                }}
              >
                <FormPicker
                  label="Payment method"
                  value={payMethod}
                  onChange={(id) => {
                    setPayMethod(id as "cash" | "mpesa" | "unpaid");
                    setPayError("");
                  }}
                  options={[
                    { id: "cash", label: "Cash", tone: "warning" },
                    { id: "mpesa", label: "M-Pesa", tone: "success" },
                    { id: "unpaid", label: "Not paid", tone: "danger" },
                  ]}
                />
                {paidUp ? null : (
                  <FormField id="payment-start" label="Start date">
                    <input id="payment-start" type="date" className="field" value={startDate} onChange={(event) => setStartDate(event.target.value)} />
                  </FormField>
                )}
                <FormField id="payment-amount" label="Amount (KSh)">
                  <input id="payment-amount" ref={amountRef} className="field" value={amount} onChange={(event) => setAmount(event.target.value)} />
                </FormField>
                {paidAmount > 0 && packagePrice > 0 && newExpiry ? (
                  <p className="text-xs text-muted-foreground">
                    ≈ {purchasedDays} {purchasedDays === 1 ? "day" : "days"} of internet from {anchorDay} · access until {newExpiry}
                  </p>
                ) : null}
                {payMethod === "unpaid" ? (
                  <p className="text-xs text-muted-foreground">
                    Access extends without a payment — the amount stays on the account as an unpaid invoice.
                  </p>
                ) : (
                  <FormField
                    id="payment-reference"
                    label={payMethod === "mpesa" ? "M-Pesa reference (optional)" : "Reference (optional)"}
                  >
                    <input id="payment-reference" className="field" value={reference} onChange={(event) => setReference(event.target.value)} />
                  </FormField>
                )}
                {payError ? <p className="notice" role="alert">{payError}</p> : null}
                <div className="flex flex-wrap justify-end gap-2">
                  <SecondaryButton type="button" onClick={() => changePayOpen(false)}>Cancel</SecondaryButton>
                  {payMethod === "mpesa" ? (
                    <>
                      <SuccessButton type="button" onClick={() => void sendStk(subscriber)}>Send STK push</SuccessButton>
                      <SuccessButton type="submit">Record M-Pesa payment</SuccessButton>
                    </>
                  ) : payMethod === "unpaid" ? (
                    <DestructiveButton type="submit">Recharge without payment</DestructiveButton>
                  ) : (
                    <WarningButton type="submit">Record payment</WarningButton>
                  )}
                </div>
              </form>
                )}
              </>
            ) : (
              <>
                <StkPaymentStatus
                  phase={stkPhase}
                  phone={stkInfo?.phone || subscriber.phone}
                  amount={stkInfo?.amount || amount}
                  elapsed={stkElapsed}
                  reason={stkReason}
                  receipt={stkReceipt}
                  name={subscriber.firstName}
                  note={stkNote}
                />
                <div className="flex flex-wrap justify-end gap-2">
                  {stkPhase === "paid" ? (
                    <PrimaryButton type="button" onClick={() => changePayOpen(false)}>Done</PrimaryButton>
                  ) : stkPhase === "failed" ? (
                    <>
                      <SecondaryButton type="button" onClick={() => changePayOpen(false)}>Close</SecondaryButton>
                      <PrimaryButton type="button" onClick={() => setStkPhase("idle")}>Try again</PrimaryButton>
                    </>
                  ) : (
                    <SecondaryButton type="button" onClick={() => changePayOpen(false)}>Cancel</SecondaryButton>
                  )}
                </div>
              </>
            )}
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  );
}
