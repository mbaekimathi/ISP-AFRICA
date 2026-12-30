import {
  ArrowLeftRight,
  ArrowUpFromLine,
  BellRing,
  CalendarClock,
  ChevronDown,
  Clock,
  Hourglass,
  Inbox,
  Landmark,
  Lock,
  ScrollText,
  Settings,
  Timer,
  TriangleAlert,
  Wallet,
  type LucideIcon,
} from "lucide-react";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { GhostButton, SecondaryButton } from "@/components/ui/Buttons";
import { EmptyState } from "@/components/ui/EmptyState";
import { StatusBadge, type StatusTone } from "@/components/ui/StatusBadge";
import { usePageMeta } from "@/hooks/usePageMeta";
import { apiRequest } from "@/lib/api";
import { clientPage } from "@/lib/accounts";
import { cn } from "@/lib/cn";
import { useAuth } from "@/providers/AuthProvider";

type Summary = {
  mode: string | null;
  balance: string;
  unbatchedPayments: number;
  hold: { code: string; message: string } | null;
  settlement: {
    mode: string | null;
    holdHours: number | null;
    minPayoutOverride: string | null;
    settleEveryNTx: number | null;
    settleSchedule: { day: string; time: string }[] | null;
    lastSettledAt: string | null;
  };
  destination: { type: string | null; value: string | null; accountReference: string | null };
  pendingChange: string | null;
  pendingChangeEffectiveAt: string | null;
};

function settlementText(settlement: Summary["settlement"]) {
  if (settlement.mode === "delayed") return `After ${settlement.holdHours}h`;
  if (settlement.mode === "transactions") {
    return `Every ${settlement.settleEveryNTx ?? "?"} payments`;
  }
  if (settlement.mode === "scheduled") {
    const periods = settlement.settleSchedule?.length ?? 0;
    return periods === 1 ? "1 scheduled time" : `${periods} scheduled times`;
  }
  return "Immediate";
}

type PaymentRow = {
  id: string;
  source: string;
  channel: string;
  msisdn: string;
  amount: string;
  mpesa_receipt: string | null;
  status: string;
  custody: string;
  batch_id: string | null;
  transfers_total: number;
  transfers_confirmed: number;
  transfer_receipt: string | null;
  created_at: string;
};

type PayoutRow = {
  id: string;
  destination_type: string;
  destination_value: string;
  account_reference: string;
  amount: string;
  status: string;
  mpesa_receipt: string | null;
  last_error: string;
  batch_status: string | null;
  created_at: string;
};

type LedgerRow = {
  id: string;
  type: string;
  amount: string;
  balance_after: string;
  payment_id: string | null;
  payout_id: string | null;
  mpesa_receipt: string | null;
  created_at: string;
};

type NoticeRow = { id: string; kind: string; subject: string; detail: string; created_at: string };

type Tab = "payments" | "payouts" | "ledger" | "notices";

const custodyTone: Record<string, StatusTone> = {
  delivered: "active",
  in_transit: "pending",
  scheduled: "pending",
  held: "due",
  awaiting: "paused",
  under_review: "overdue",
  unmatched: "critical",
  failed: "critical",
};

const payoutTone: Record<string, StatusTone> = {
  confirmed: "active",
  submitted: "pending",
  submitting: "pending",
  queued: "neutral",
  timed_out: "overdue",
  needs_review: "overdue",
  failed: "critical",
};

const holdTone: Record<string, StatusTone> = {
  eligible: "pending",
  queued: "pending",
  kill_switch: "critical",
  suspended: "critical",
  unconfigured: "critical",
  no_destination: "overdue",
  residual: "due",
  hold: "due",
  threshold: "due",
  schedule: "due",
  minimum: "due",
};

const custodyLabel: Record<string, string> = {
  awaiting: "Not confirmed",
  held: "Held — not transferred",
  scheduled: "Queued to transfer",
  in_transit: "Transferring",
  delivered: "Transferred",
  under_review: "Transfer under review",
  unmatched: "Unmatched",
  failed: "Failed",
};

const ledgerLabel: Record<string, string> = {
  collection: "Collection",
  payout: "Payout sent",
  commission: "Company commission",
  payout_fee: "Payout fee",
  reversal: "Reversal",
  adjustment: "Adjustment",
};

function money(value: string | number | null | undefined) {
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  return new Intl.NumberFormat("en-KE", { style: "currency", currency: "KES", minimumFractionDigits: 0 }).format(amount);
}

function signedMoney(value: string) {
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  const formatted = money(Math.abs(amount));
  return amount < 0 ? `−${formatted}` : `+${formatted}`;
}

function localDay(value = new Date()) {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${value.getFullYear()}-${pad(value.getMonth() + 1)}-${pad(value.getDate())}`;
}

function dayKey(createdAt: string) {
  const match = createdAt.match(/^(\d{4}-\d{2}-\d{2})/);
  if (match) return match[1];
  const parsed = new Date(createdAt);
  if (Number.isNaN(parsed.getTime())) return createdAt;
  return localDay(parsed);
}

function dayHeading(key: string) {
  const today = localDay();
  const yesterdayDate = new Date();
  yesterdayDate.setDate(yesterdayDate.getDate() - 1);
  const yesterday = localDay(yesterdayDate);
  if (key === today) return "Today";
  if (key === yesterday) return "Yesterday";
  const parsed = new Date(`${key}T12:00:00`);
  if (Number.isNaN(parsed.getTime())) return key;
  return parsed.toLocaleDateString("en-KE", { weekday: "short", day: "numeric", month: "short", year: "numeric" });
}

function timeOf(createdAt: string) {
  const match = createdAt.match(/(?:^|\s)(\d{2}):(\d{2})/);
  return match ? `${match[1]}:${match[2]}` : "";
}

function WhenCell({ createdAt }: { createdAt: string }) {
  const time = timeOf(createdAt);
  return (
    <td className="whitespace-nowrap px-5 py-3">
      <p className="font-medium">{dayHeading(dayKey(createdAt))}</p>
      <p className="mt-0.5 text-xs tabular text-muted-foreground" title={createdAt}>
        {time || createdAt}
      </p>
    </td>
  );
}

function MetaChip({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-md bg-surface-muted px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-[0.08em] text-muted-foreground",
        className,
      )}
    >
      {children}
    </span>
  );
}

function ReceiptChip({ value }: { value: string | null }) {
  if (!value) return <span className="text-muted-foreground">—</span>;
  return (
    <span
      className="inline-flex max-w-full items-center truncate rounded-md border border-dashed border-border px-1.5 py-0.5 font-mono text-[10px] text-foreground/75"
      title={value}
    >
      {value}
    </span>
  );
}

function MetricChip({
  icon: Icon,
  label,
  value,
  tone = "neutral",
}: {
  icon: LucideIcon;
  label: string;
  value: ReactNode;
  tone?: "neutral" | "success" | "danger";
}) {
  return (
    <div className="min-w-0 rounded-xl border border-white/10 bg-white/5 px-3.5 py-3 backdrop-blur-sm">
      <p className="flex items-center gap-1.5 truncate text-[10px] font-semibold uppercase tracking-[0.14em] text-white/55">
        <Icon className="h-3 w-3 shrink-0" aria-hidden="true" />
        <span className="truncate">{label}</span>
      </p>
      <p
        className={cn(
          "mt-1.5 truncate text-sm font-semibold tabular tracking-tight sm:text-base",
          tone === "success" && "text-emerald-300",
          tone === "danger" && "text-rose-300",
          tone === "neutral" && "text-white",
        )}
      >
        {value}
      </p>
    </div>
  );
}

function PanelHeader({
  icon: Icon,
  title,
  subtitle,
  aside,
}: {
  icon: LucideIcon;
  title: string;
  subtitle?: string;
  aside?: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-border bg-surface-muted/40 px-4 py-3 sm:px-5">
      <span
        className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary"
        aria-hidden="true"
      >
        <Icon className="h-4 w-4" />
      </span>
      <div className="min-w-0">
        <h2 className="text-sm font-semibold">{title}</h2>
        {subtitle ? <p className="text-[11px] text-muted-foreground">{subtitle}</p> : null}
      </div>
      {aside ? <div className="ml-auto flex flex-wrap items-center gap-1.5">{aside}</div> : null}
    </div>
  );
}

function SkeletonRows({ cols }: { cols: number }) {
  const widths = ["w-24", "w-32", "w-20", "w-28", "w-16", "w-36"];
  return (
    <>
      {Array.from({ length: 5 }, (_, row) => (
        <tr key={row} aria-hidden="true">
          {Array.from({ length: cols }, (_, col) => (
            <td key={col} className="px-5 py-3.5">
              <div className={cn("skeleton h-4", widths[(row + col) % widths.length])} />
            </td>
          ))}
        </tr>
      ))}
      <tr className="sr-only">
        <td colSpan={cols}>Loading…</td>
      </tr>
    </>
  );
}

function EmptyCell({ cols, children }: { cols: number; children: ReactNode }) {
  return (
    <tr>
      <td colSpan={cols} className="px-5 py-6">
        {children}
      </td>
    </tr>
  );
}

function pendingChangeText(raw: string | null) {
  if (!raw) return "";
  try {
    const change = JSON.parse(raw) as { destination_type?: string; destination_value?: string };
    return `${change.destination_type ?? "?"} destination`;
  } catch {
    return "a new payout destination";
  }
}

const viewTabs: { id: Tab; label: string; icon: LucideIcon }[] = [
  { id: "payments", label: "Payments", icon: ArrowLeftRight },
  { id: "payouts", label: "Payouts", icon: ArrowUpFromLine },
  { id: "ledger", label: "Ledger", icon: ScrollText },
  { id: "notices", label: "Notices", icon: BellRing },
];

export function GatewayLedgerPage() {
  const { user } = useAuth();
  usePageMeta("Gateway billings — ISP CENTRIC", "Money collected through the company gateway and its settlement status.");
  const paymentsSettingsTo = user ? clientPage(user, "/account/settings/isp-payments") : "/account/settings/isp-payments";
  const gatewaySettingsTo = user ? clientPage(user, "/billings/gateway/settings") : "/billings/gateway/settings";

  const [summary, setSummary] = useState<Summary | null>(null);
  const [tab, setTab] = useState<Tab>("payments");
  const [paymentStatus, setPaymentStatus] = useState("all");
  const [paymentsOffset, setPaymentsOffset] = useState(0);
  const [paymentsMore, setPaymentsMore] = useState(false);
  const [payments, setPayments] = useState<PaymentRow[] | null>(null);
  const [payouts, setPayouts] = useState<PayoutRow[] | null>(null);
  const [entries, setEntries] = useState<LedgerRow[] | null>(null);
  const [notices, setNotices] = useState<NoticeRow[] | null>(null);
  const [message, setMessage] = useState("");

  const refreshSummary = useCallback(() => {
    apiRequest<Summary>("/api/gateway/summary")
      .then(setSummary)
      .catch((cause: unknown) => setMessage(cause instanceof Error ? cause.message : "Gateway summary could not be loaded."));
  }, []);

  useEffect(() => {
    refreshSummary();
  }, [refreshSummary]);

  useEffect(() => {
    if (summary?.mode !== "company_gateway") return;
    const fail = (cause: unknown) =>
      setMessage(cause instanceof Error ? cause.message : "That view could not be loaded.");
    if (tab === "payments") {
      if (paymentsOffset === 0) setPayments(null);
      const params = new URLSearchParams({ limit: "500", offset: String(paymentsOffset) });
      if (paymentStatus !== "all") params.set("status", paymentStatus);
      apiRequest<{ payments?: PaymentRow[] }>(`/api/gateway/payments?${params}`)
        .then((b) => {
          const batch = b.payments ?? [];
          setPayments((rows) => (paymentsOffset === 0 ? batch : [...(rows ?? []), ...batch]));
          setPaymentsMore(batch.length >= 500);
        })
        .catch(fail);
    }
    if (tab === "payouts") apiRequest<{ payouts?: PayoutRow[] }>("/api/gateway/payouts").then((b) => setPayouts(b.payouts ?? [])).catch(fail);
    if (tab === "ledger") apiRequest<{ entries?: LedgerRow[] }>("/api/gateway/ledger").then((b) => setEntries(b.entries ?? [])).catch(fail);
    if (tab === "notices") apiRequest<{ notifications?: NoticeRow[] }>("/api/gateway/notifications").then((b) => setNotices(b.notifications ?? [])).catch(fail);
  }, [tab, paymentStatus, paymentsOffset, summary]);

  const pooled = summary?.mode === "company_gateway";
  const holdCritical = summary?.hold
    ? (holdTone[summary.hold.code] ?? "neutral") === "critical" || (holdTone[summary.hold.code] ?? "neutral") === "overdue"
    : false;

  return (
    <div className="page-shell py-6 sm:py-8">
      <div className="page-header">
        <div className="page-header-text">
          <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">Gateway billings</h1>
          <p className="mt-1 text-sm leading-6 text-muted-foreground">
            Payments collected through the company M-Pesa gateway, held safely, then settled to your payout
            destination.
          </p>
        </div>
        {pooled ? (
          <div className="page-header-actions">
            <SecondaryButton to={gatewaySettingsTo}>
              <Settings className="h-4 w-4" aria-hidden="true" />
              Gateway settings
            </SecondaryButton>
          </div>
        ) : null}
      </div>

      {message ? (
        <p className="notice mt-4" role="alert">
          {message}
        </p>
      ) : null}

      {summary && !pooled ? (
        <section className="card mt-5">
          <div className="p-4 sm:p-5">
            <EmptyState
              icon={<Lock className="h-5 w-5" />}
              title="Gateway billings is locked"
              description={`Collections use ${
                summary.mode === "own_daraja" ? "your own Daraja API" : "no payment source yet"
              }. Enable the company gateway from payment settings to unlock this page.`}
              action={<SecondaryButton to={paymentsSettingsTo}>Open payment settings</SecondaryButton>}
            />
          </div>
        </section>
      ) : null}

      {summary && pooled ? (
        <>
          {summary.pendingChange ? (
            <div className="notice mt-4 flex flex-wrap items-center gap-3" role="status">
              <CalendarClock className="h-4 w-4 shrink-0 text-warning" aria-hidden="true" />
              <p className="min-w-0 flex-1 text-sm leading-6">
                A payout destination change ({pendingChangeText(summary.pendingChange)}) applies at{" "}
                <strong>{summary.pendingChangeEffectiveAt}</strong>. Contact the company before then to stop it.
              </p>
            </div>
          ) : null}

          {summary.hold ? (
            <div className="notice mt-4 flex flex-wrap items-center gap-3" role="status">
              <TriangleAlert className="h-4 w-4 shrink-0 text-warning" aria-hidden="true" />
              <StatusBadge tone={holdTone[summary.hold.code] ?? "neutral"}>{summary.hold.code}</StatusBadge>
              <p className="min-w-0 flex-1 text-sm leading-6">{summary.hold.message}</p>
            </div>
          ) : null}

          <section
            className="relative mt-5 overflow-hidden rounded-2xl border border-border shadow-lift sm:rounded-3xl"
            style={{
              background:
                "radial-gradient(ellipse 80% 70% at 12% 0%, rgb(var(--accent-rgb) / 0.28), transparent 55%), radial-gradient(ellipse 60% 50% at 100% 100%, rgb(var(--primary-rgb) / 0.35), transparent 50%), linear-gradient(145deg, #0e1322 0%, #151b2e 48%, #1a2340 100%)",
            }}
          >
            <div
              className="pointer-events-none absolute inset-0 opacity-[0.12]"
              style={{
                backgroundImage:
                  "linear-gradient(rgb(255 255 255 / 0.06) 1px, transparent 1px), linear-gradient(90deg, rgb(255 255 255 / 0.06) 1px, transparent 1px)",
                backgroundSize: "28px 28px",
              }}
              aria-hidden="true"
            />
            <div className="relative grid gap-6 p-5 text-white sm:p-7 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)] lg:items-end lg:gap-8">
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="inline-flex items-center gap-1.5 rounded-full border border-white/15 bg-white/10 px-2.5 py-1 text-[11px] font-semibold tracking-wide text-white/85">
                    <Landmark className="h-3.5 w-3.5" aria-hidden="true" />
                    Company gateway
                  </span>
                  <span className="inline-flex items-center gap-1.5 rounded-full border border-white/10 bg-black/20 px-2.5 py-1 text-[11px] font-medium text-white/70">
                    <Timer className="h-3.5 w-3.5" aria-hidden="true" />
                    {settlementText(summary.settlement)}
                  </span>
                  {summary.destination.type ? (
                    <span className="inline-flex max-w-full items-center gap-1.5 truncate rounded-full border border-white/10 bg-black/20 px-2.5 py-1 text-[11px] font-medium text-white/70">
                      <Wallet className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                      <span className="truncate">
                        {summary.destination.type} · {summary.destination.value ?? "—"}
                      </span>
                    </span>
                  ) : null}
                  {summary.hold ? (
                    <span
                      className={cn(
                        "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-semibold",
                        holdCritical
                          ? "border-rose-400/30 bg-rose-500/15 text-rose-200"
                          : "border-amber-400/30 bg-amber-500/15 text-amber-200",
                      )}
                    >
                      <span
                        className={cn("h-1.5 w-1.5 rounded-full", holdCritical ? "bg-rose-300" : "bg-amber-300")}
                        aria-hidden="true"
                      />
                      {summary.hold.code}
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-400/30 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-200">
                      <span className="h-1.5 w-1.5 rounded-full bg-emerald-300" aria-hidden="true" />
                      Settling normally
                    </span>
                  )}
                </div>

                <p className="mt-5 text-xs font-semibold uppercase tracking-[0.18em] text-white/50">Held balance</p>
                <p className="mt-1.5 text-4xl font-semibold tracking-tight tabular sm:text-5xl">
                  {money(summary.balance)}
                </p>
                <p className="mt-2 max-w-md text-sm leading-6 text-white/60">
                  {summary.hold
                    ? summary.hold.message
                    : `${summary.unbatchedPayments} payment${summary.unbatchedPayments === 1 ? "" : "s"} waiting in the pool for the next settlement run.`}
                </p>
              </div>

              <div className="grid grid-cols-3 gap-2 sm:gap-3">
                <MetricChip icon={Hourglass} label="Queued" value={String(summary.unbatchedPayments)} />
                <MetricChip icon={Timer} label="Settlement" value={settlementText(summary.settlement)} />
                <MetricChip
                  icon={Clock}
                  label="Last settled"
                  value={
                    summary.settlement.lastSettledAt
                      ? `${dayHeading(dayKey(summary.settlement.lastSettledAt))} ${timeOf(summary.settlement.lastSettledAt)}`.trim()
                      : "Never"
                  }
                />
              </div>
            </div>
          </section>

          <div
            className="mt-6 flex gap-1 overflow-x-auto rounded-xl border border-border bg-surface-muted p-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
            role="tablist"
            aria-label="Gateway views"
            style={{ animation: "port-rise 420ms var(--ease-out) both" }}
          >
            {viewTabs.map((view) => {
              const selected = tab === view.id;
              const Icon = view.icon;
              return (
                <button
                  key={view.id}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  className={cn(
                    "flex min-h-9 flex-1 shrink-0 items-center justify-center gap-1.5 whitespace-nowrap rounded-md px-3 text-sm font-medium transition duration-fast ease-out",
                    selected
                      ? "bg-surface text-foreground shadow-xs ring-1 ring-inset ring-border"
                      : "text-muted-foreground hover:bg-surface/60 hover:text-foreground",
                  )}
                  onClick={() => {
                    setTab(view.id);
                    setPaymentsOffset(0);
                  }}
                >
                  <Icon className="h-3.5 w-3.5" aria-hidden="true" />
                  {view.label}
                </button>
              );
            })}
          </div>

          {tab === "payments" ? (
            <section
              className="card mt-4 overflow-hidden"
              style={{ animation: "port-rise 480ms var(--ease-out) 60ms both" }}
            >
              <PanelHeader
                icon={ArrowLeftRight}
                title="All gateway transactions"
                subtitle={`Newest first${payments ? ` · ${payments.length} shown` : ""}`}
                aside={
                  <div className="relative">
                    <select
                      className="field h-9 min-h-9 w-auto appearance-none py-0 pl-3 pr-8 text-xs"
                      value={paymentStatus}
                      onChange={(event) => {
                        setPaymentStatus(event.target.value);
                        setPaymentsOffset(0);
                      }}
                      aria-label="Filter by status"
                    >
                      <option value="all">All statuses</option>
                      <option value="initiated">Initiated</option>
                      <option value="confirmed">Confirmed</option>
                      <option value="unmatched">Unmatched</option>
                      <option value="failed">Failed</option>
                      <option value="cancelled">Cancelled</option>
                    </select>
                    <ChevronDown
                      className="pointer-events-none absolute right-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground"
                      aria-hidden="true"
                    />
                  </div>
                }
              />
              <div className="overflow-x-auto">
                <table className="data-table min-w-[48rem]">
                  <thead>
                    <tr>
                      <th className="px-5 py-3 font-medium">When</th>
                      <th className="px-5 py-3 font-medium">Channel</th>
                      <th className="px-5 py-3 font-medium">From</th>
                      <th className="px-5 py-3 font-medium">Receipt</th>
                      <th className="px-5 py-3 text-right font-medium">Amount</th>
                      <th className="px-5 py-3 font-medium">Transfer status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {payments === null ? <SkeletonRows cols={6} /> : null}
                    {payments !== null && payments.length === 0 ? (
                      <EmptyCell cols={6}>
                        <EmptyState
                          icon={<Inbox className="h-5 w-5" />}
                          title="No transactions"
                          description="No transactions through the gateway match this filter yet."
                        />
                      </EmptyCell>
                    ) : null}
                    {(payments ?? []).map((row) => (
                      <tr key={row.id}>
                        <WhenCell createdAt={row.created_at} />
                        <td className="px-5 py-3">
                          <MetaChip>{row.channel}</MetaChip>
                          <p className="mt-1 text-xs text-muted-foreground">{row.source}</p>
                        </td>
                        <td className="px-5 py-3 tabular">{row.msisdn || "—"}</td>
                        <td className="max-w-36 px-5 py-3">
                          <ReceiptChip value={row.mpesa_receipt} />
                        </td>
                        <td className="px-5 py-3 text-right">
                          <span className="font-semibold tabular tracking-tight text-success">
                            +{money(row.amount)}
                          </span>
                        </td>
                        <td className="px-5 py-3">
                          <StatusBadge tone={custodyTone[row.custody] ?? "neutral"}>
                            {custodyLabel[row.custody] ?? row.custody}
                          </StatusBadge>
                          {row.transfers_total ? (
                            <div className="mt-0.5 text-[11px] text-muted-foreground">
                              {row.transfers_confirmed}/{row.transfers_total} payout{row.transfers_total === 1 ? "" : "s"}
                              {row.transfer_receipt ? (
                                <>
                                  {" "}
                                  · <span className="font-mono">{row.transfer_receipt}</span>
                                </>
                              ) : null}
                            </div>
                          ) : null}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {paymentsMore ? (
                <div className="border-t border-border px-5 py-3 text-center">
                  <GhostButton className="min-h-8 px-3 text-xs" onClick={() => setPaymentsOffset((n) => n + 500)}>
                    Show older transactions
                  </GhostButton>
                </div>
              ) : null}
            </section>
          ) : null}

          {tab === "payouts" ? (
            <section
              className="card mt-4 overflow-hidden"
              style={{ animation: "port-rise 480ms var(--ease-out) 60ms both" }}
            >
              <PanelHeader
                icon={ArrowUpFromLine}
                title="Settlement payouts"
                subtitle={`Money released to your payout destination${payouts ? ` · ${payouts.length} payout${payouts.length === 1 ? "" : "s"}` : ""}`}
              />
              <div className="overflow-x-auto">
                <table className="data-table min-w-[48rem]">
                  <thead>
                    <tr>
                      <th className="px-5 py-3 font-medium">When</th>
                      <th className="px-5 py-3 font-medium">Destination</th>
                      <th className="px-5 py-3 text-right font-medium">Amount</th>
                      <th className="px-5 py-3 font-medium">Status</th>
                      <th className="px-5 py-3 font-medium">Receipt</th>
                      <th className="px-5 py-3 font-medium">Note</th>
                    </tr>
                  </thead>
                  <tbody>
                    {payouts === null ? <SkeletonRows cols={6} /> : null}
                    {payouts !== null && payouts.length === 0 ? (
                      <EmptyCell cols={6}>
                        <EmptyState
                          icon={<ArrowUpFromLine className="h-5 w-5" />}
                          title="No payouts yet"
                          description="Money settles to your destination once the minimum is reached."
                        />
                      </EmptyCell>
                    ) : null}
                    {(payouts ?? []).map((row) => (
                      <tr key={row.id}>
                        <WhenCell createdAt={row.created_at} />
                        <td className="px-5 py-3">
                          <div className="tabular font-medium">
                            {row.destination_type} {row.destination_value}
                          </div>
                          {row.account_reference ? (
                            <div className="mt-0.5 text-xs text-muted-foreground">ref {row.account_reference}</div>
                          ) : null}
                        </td>
                        <td className="px-5 py-3 text-right">
                          <span className="font-semibold tabular tracking-tight">{money(row.amount)}</span>
                        </td>
                        <td className="px-5 py-3">
                          <StatusBadge tone={payoutTone[row.status] ?? "neutral"}>{row.status}</StatusBadge>
                        </td>
                        <td className="max-w-36 px-5 py-3">
                          <ReceiptChip value={row.mpesa_receipt} />
                        </td>
                        <td
                          className="max-w-48 truncate px-5 py-3 text-xs text-muted-foreground"
                          title={row.last_error}
                        >
                          {row.last_error || "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          ) : null}

          {tab === "ledger" ? (
            <section
              className="card mt-4 overflow-hidden"
              style={{ animation: "port-rise 480ms var(--ease-out) 60ms both" }}
            >
              <PanelHeader
                icon={ScrollText}
                title="Pool ledger"
                subtitle="Append-only — corrections appear as new entries"
              />
              <div className="overflow-x-auto">
                <table className="data-table min-w-[40rem]">
                  <thead>
                    <tr>
                      <th className="px-5 py-3 font-medium">When</th>
                      <th className="px-5 py-3 font-medium">Entry</th>
                      <th className="px-5 py-3 text-right font-medium">Amount</th>
                      <th className="px-5 py-3 text-right font-medium">Balance</th>
                    </tr>
                  </thead>
                  <tbody>
                    {entries === null ? <SkeletonRows cols={4} /> : null}
                    {entries !== null && entries.length === 0 ? (
                      <EmptyCell cols={4}>
                        <EmptyState
                          icon={<ScrollText className="h-5 w-5" />}
                          title="Ledger is empty"
                          description="Entries appear here as payments confirm into the pool."
                        />
                      </EmptyCell>
                    ) : null}
                    {(entries ?? []).map((row) => (
                      <tr key={row.id}>
                        <WhenCell createdAt={row.created_at} />
                        <td className="px-5 py-3">
                          <p className="font-medium">{ledgerLabel[row.type] ?? row.type}</p>
                          {row.mpesa_receipt ? (
                            <p className="mt-0.5 font-mono text-xs text-muted-foreground">{row.mpesa_receipt}</p>
                          ) : null}
                        </td>
                        <td
                          className={cn(
                            "px-5 py-3 text-right font-semibold tabular tracking-tight",
                            Number(row.amount) < 0 ? "text-destructive" : "text-success",
                          )}
                        >
                          {signedMoney(row.amount)}
                        </td>
                        <td className="px-5 py-3 text-right tabular">{money(row.balance_after)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          ) : null}

          {tab === "notices" ? (
            <section
              className="card mt-4 overflow-hidden"
              style={{ animation: "port-rise 480ms var(--ease-out) 60ms both" }}
            >
              <PanelHeader
                icon={BellRing}
                title="Gateway notices"
                subtitle="Settlement alerts and gateway messages"
              />
              <div className="overflow-x-auto">
                <table className="data-table min-w-[44rem]">
                  <thead>
                    <tr>
                      <th className="px-5 py-3 font-medium">When</th>
                      <th className="px-5 py-3 font-medium">Kind</th>
                      <th className="px-5 py-3 font-medium">Notice</th>
                    </tr>
                  </thead>
                  <tbody>
                    {notices === null ? <SkeletonRows cols={3} /> : null}
                    {notices !== null && notices.length === 0 ? (
                      <EmptyCell cols={3}>
                        <EmptyState
                          icon={<BellRing className="h-5 w-5" />}
                          title="No notices"
                          description="Gateway notices about your collections and settlements appear here."
                        />
                      </EmptyCell>
                    ) : null}
                    {(notices ?? []).map((row) => (
                      <tr key={row.id}>
                        <WhenCell createdAt={row.created_at} />
                        <td className="whitespace-nowrap px-5 py-3">
                          <MetaChip>{row.kind}</MetaChip>
                        </td>
                        <td className="px-5 py-3">
                          <p className="font-medium">{row.subject}</p>
                          {row.detail ? (
                            <p className="mt-0.5 text-xs text-muted-foreground">{row.detail}</p>
                          ) : null}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          ) : null}
        </>
      ) : null}

      {!summary && !message ? (
        <div className="card mt-5 overflow-hidden">
          <div className="grid gap-3 px-5 py-6" aria-hidden="true">
            <div className="skeleton h-5 w-1/3" />
            <div className="skeleton h-10 w-2/5" />
            <div className="skeleton h-4 w-3/5" />
          </div>
        </div>
      ) : null}
    </div>
  );
}
