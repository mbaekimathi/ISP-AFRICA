import {
  ArrowDownLeft,
  Banknote,
  CircleAlert,
  CircleCheck,
  FileText,
  Landmark,
  ListOrdered,
  Smartphone,
  TrendingUp,
  Wallet,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import {
  ClientMonthReport,
  creditMonthTotals,
  monthLabel,
  shortMonthLabel,
  trailingMonths,
  type BillingTransaction as Transaction,
  type BillingTransactionReport as TransactionReport,
} from "@/components/analysis/ClientMonthReport";
import { EmptyState } from "@/components/ui/EmptyState";
import { usePageMeta } from "@/hooks/usePageMeta";
import { apiRequest } from "@/lib/api";
import { cn } from "@/lib/cn";
import { useAuth } from "@/providers/AuthProvider";

type MoneyAccount = {
  key: string;
  label: string;
  icon: LucideIcon;
  rgb: string;
};

const MPESA: MoneyAccount = { key: "mpesa", label: "M-Pesa", icon: Smartphone, rgb: "var(--success-rgb)" };
const GATEWAY: MoneyAccount = { key: "gateway", label: "Company gateway", icon: Landmark, rgb: "var(--primary-rgb)" };
const CASH: MoneyAccount = { key: "cash", label: "Cash", icon: Banknote, rgb: "var(--warning-rgb)" };
const BANK: MoneyAccount = { key: "bank", label: "Bank", icon: Landmark, rgb: "var(--info-rgb)" };
const MANUAL: MoneyAccount = { key: "manual", label: "Manual", icon: Wallet, rgb: "var(--chart-4-rgb)" };
const INVOICES: MoneyAccount = { key: "invoices", label: "Invoices", icon: FileText, rgb: "var(--chart-1-rgb)" };
const OTHER: MoneyAccount = { key: "other", label: "Other payments", icon: ArrowDownLeft, rgb: "var(--chart-6-rgb)" };

function accountOf(item: Transaction): MoneyAccount {
  const method = String(item.method || "").trim().toLowerCase();
  if (item.kind === "invoice") return INVOICES;
  if (item.kind === "gateway") return GATEWAY;
  if (item.kind === "stk" || item.kind === "purchase" || method === "stk" || method === "mpesa") return MPESA;
  if (method === "cash") return CASH;
  if (method === "bank") return BANK;
  if (method === "manual") return MANUAL;
  return OTHER;
}

function isCredit(item: Transaction) {
  if (item.status === "failed" || item.status === "void") return false;
  if (item.kind === "invoice") return false;
  return item.status === "paid" || item.kind === "payment" || item.kind === "stk" || item.kind === "purchase" || item.kind === "gateway";
}

function isBilled(item: Transaction) {
  return item.kind === "invoice" && item.status !== "failed" && item.status !== "void";
}

function money(value: string | number) {
  const amount = Number(value);
  if (!Number.isFinite(amount)) return String(value);
  return new Intl.NumberFormat("en-KE", { style: "currency", currency: "KES", minimumFractionDigits: 0 }).format(amount);
}

type AccountBucket = {
  account: MoneyAccount;
  entries: number;
  billed: number;
  collected: number;
  pppoe: number;
  hotspot: number;
};

function HeroStat({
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
    <div className="min-w-0 border-l border-white/10 pl-2.5">
      <p className="flex items-center gap-1 truncate text-[9px] font-semibold uppercase tracking-[0.14em] text-white/50">
        <Icon className="h-3 w-3 shrink-0" aria-hidden="true" />
        <span className="truncate">{label}</span>
      </p>
      <p
        className={cn(
          "mt-0.5 truncate text-sm font-semibold tabular tracking-tight",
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

function MonthBars({
  months,
  totals,
  currentKey,
}: {
  months: string[];
  totals: Map<string, number>;
  currentKey: string;
}) {
  const max = Math.max(0, ...months.map((key) => totals.get(key) ?? 0));
  return (
    <div className="flex items-end gap-1.5 sm:gap-2" role="img" aria-label="Collections per month">
      {months.map((key) => {
        const value = totals.get(key) ?? 0;
        const height = max > 0 && value > 0 ? Math.max((value / max) * 100, 7) : 3;
        const isNow = key === currentKey;
        return (
          <div key={key} className="flex min-w-0 flex-1 flex-col items-center gap-1">
            <div className="flex h-12 w-full items-end sm:h-14">
              <div
                className={cn("w-full rounded-t-md transition-[height] duration-slow ease-out", !value && "bg-white/10")}
                style={{
                  height: `${height}%`,
                  background: value
                    ? isNow
                      ? "linear-gradient(180deg, rgb(var(--chart-3-rgb) / 1), rgb(var(--accent-rgb) / 0.85))"
                      : "linear-gradient(180deg, rgb(var(--chart-3-rgb) / 0.7), rgb(var(--accent-rgb) / 0.45))"
                    : undefined,
                  boxShadow: isNow && value ? "0 0 14px rgb(var(--chart-3-rgb) / 0.4)" : undefined,
                }}
                title={`${monthLabel(key)} — ${money(value)}`}
              />
            </div>
            <span
              className={cn(
                "text-[9px] font-semibold uppercase tracking-[0.08em]",
                isNow ? "text-white" : "text-white/45",
              )}
            >
              {shortMonthLabel(key)}
            </span>
          </div>
        );
      })}
    </div>
  );
}

function AccountCard({ bucket, share, index }: { bucket: AccountBucket; share: number; index: number }) {
  const Icon = bucket.account.icon;
  const rgb = bucket.account.rgb;
  const serviceHint = [
    bucket.pppoe > 0 ? `PPPoE ${money(bucket.pppoe)}` : "",
    bucket.hotspot > 0 ? `Hotspot ${money(bucket.hotspot)}` : "",
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <article
      className="card group relative overflow-hidden p-4 transition duration-base ease-out hover:-translate-y-0.5 hover:shadow-lift"
      style={{ animation: `port-rise 420ms var(--ease-out) ${40 + index * 45}ms both` }}
    >
      <div
        className="absolute inset-x-0 top-0 h-0.5"
        style={{ background: `linear-gradient(90deg, rgb(${rgb} / 0.9), rgb(${rgb} / 0.15))` }}
        aria-hidden="true"
      />
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2.5">
          <span
            className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl"
            style={{ background: `rgb(${rgb} / 0.14)`, color: `rgb(${rgb})` }}
            aria-hidden="true"
          >
            <Icon className="h-4 w-4" />
          </span>
          <div className="min-w-0">
            <h3 className="truncate text-sm font-semibold tracking-tight">{bucket.account.label}</h3>
            <p className="text-[11px] text-muted-foreground">
              {bucket.entries} entr{bucket.entries === 1 ? "y" : "ies"}
            </p>
          </div>
        </div>
        <span
          className="shrink-0 rounded-full px-2 py-0.5 text-[10px] font-bold tabular"
          style={{ background: `rgb(${rgb} / 0.12)`, color: `rgb(${rgb})` }}
        >
          {Math.round(share * 100)}%
        </span>
      </div>

      <p className="mt-3 truncate text-xl font-semibold tabular tracking-tight">
        {bucket.collected > 0 ? money(bucket.collected) : "—"}
      </p>
      <p className="mt-0.5 truncate text-[11px] text-muted-foreground">
        {bucket.billed > 0 ? `${money(bucket.billed)} billed` : "Collected"}
        {serviceHint ? ` · ${serviceHint}` : ""}
      </p>

      <div className="mt-3 h-1.5 overflow-hidden rounded-full bg-surface-muted" aria-hidden="true">
        <div
          className="h-full rounded-full transition-[width] duration-slow ease-out"
          style={{
            width: `${Math.max(share * 100, bucket.collected > 0 ? 3 : 0)}%`,
            background: `linear-gradient(90deg, rgb(${rgb} / 0.55), rgb(${rgb}))`,
          }}
        />
      </div>
      <p className="mt-1.5 text-[10px] font-medium uppercase tracking-[0.08em] text-muted-foreground">
        Share of collections
      </p>
    </article>
  );
}

export function AccountsPage() {
  const { user } = useAuth();
  usePageMeta("Accounts — ISP CENTRIC", "Client collections by month and where the money sits.");
  const accountNumber = user?.clientCode ?? "";

  const [report, setReport] = useState<TransactionReport | null>(null);
  const [message, setMessage] = useState("");

  useEffect(() => {
    apiRequest<TransactionReport>("/api/billings/transactions?service=all")
      .then((body) => {
        setReport(body);
        setMessage("");
      })
      .catch((error: unknown) => {
        setMessage(error instanceof Error ? error.message : "Accounts could not be loaded.");
      });
  }, []);

  const reportMonths = useMemo(() => trailingMonths(6), []);
  const currentMonthKey = reportMonths[reportMonths.length - 1] ?? "";

  const monthTotals = useMemo(
    () => creditMonthTotals(report?.transactions ?? [], reportMonths),
    [report, reportMonths],
  );
  const windowTotal = useMemo(
    () => reportMonths.reduce((sum, key) => sum + (monthTotals.get(key) ?? 0), 0),
    [reportMonths, monthTotals],
  );
  const best = useMemo(
    () =>
      reportMonths
        .map((key) => ({ key, total: monthTotals.get(key) ?? 0 }))
        .sort((a, b) => b.total - a.total)[0],
    [reportMonths, monthTotals],
  );

  const rows = useMemo(() => {
    const buckets = new Map<string, AccountBucket>();
    for (const item of report?.transactions ?? []) {
      const account = accountOf(item);
      let bucket = buckets.get(account.key);
      if (!bucket) {
        bucket = { account, entries: 0, billed: 0, collected: 0, pppoe: 0, hotspot: 0 };
        buckets.set(account.key, bucket);
      }
      bucket.entries += 1;
      const amount = Number(item.amount);
      if (!Number.isFinite(amount)) continue;
      if (isCredit(item)) {
        bucket.collected += amount;
        if (item.service === "pppoe") bucket.pppoe += amount;
        else if (item.service === "hotspot") bucket.hotspot += amount;
      } else if (isBilled(item)) {
        bucket.billed += amount;
      }
    }
    return [...buckets.values()].sort((a, b) => b.collected - a.collected || b.billed - a.billed);
  }, [report]);

  const totalCollected = rows.reduce((sum, row) => sum + row.collected, 0);
  const collectedTotal = report ? Number(report.collected) : 0;
  const outstandingTotal = report ? Number(report.outstanding) : 0;
  const outstandingDue = outstandingTotal > 0;
  const collectedShare =
    report && collectedTotal + outstandingTotal > 0 ? collectedTotal / (collectedTotal + outstandingTotal) : null;

  return (
    <div className="page-shell py-6 sm:py-8">
      {message ? (
        <p className="notice mt-4" role="alert">
          {message}
        </p>
      ) : null}

      <section
        className="relative mt-4 overflow-hidden rounded-2xl border border-border shadow-lift sm:rounded-3xl"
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
        <div className="relative grid gap-3 p-4 text-white sm:gap-4 sm:p-5">
          <div className="grid gap-4 lg:grid-cols-[minmax(0,0.95fr)_minmax(0,1.05fr)] lg:items-center lg:gap-8">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <p className="inline-flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-[0.18em] text-white/50">
                  <Wallet className="h-3 w-3" aria-hidden="true" />
                  Collected · all time
                </p>
                {accountNumber ? (
                  <span className="rounded-full border border-white/10 bg-black/20 px-2 py-px font-mono text-[10px] tracking-[0.16em] text-white/60">
                    {accountNumber}
                  </span>
                ) : null}
                {report ? (
                  <span
                    className={cn(
                      "inline-flex items-center gap-1 rounded-full border px-2 py-px text-[10px] font-semibold",
                      outstandingDue
                        ? "border-rose-400/30 bg-rose-500/15 text-rose-200"
                        : "border-emerald-400/30 bg-emerald-500/15 text-emerald-200",
                    )}
                  >
                    <span
                      className={cn("h-1.5 w-1.5 rounded-full", outstandingDue ? "bg-rose-300" : "bg-emerald-300")}
                      aria-hidden="true"
                    />
                    {outstandingDue ? "Balance due" : "Settled"}
                  </span>
                ) : null}
              </div>
              <p className="mt-1 text-2xl font-semibold tracking-tight tabular sm:text-3xl">
                {report ? money(report.collected) : "…"}
              </p>
              <p className="mt-0.5 text-[11px] leading-5 text-white/55 sm:text-xs">
                {report
                  ? outstandingDue
                    ? `${money(report.outstanding)} still owed on open invoices.`
                    : "Every invoice on this account is settled."
                  : "Loading the latest collections…"}
              </p>
              {report && collectedShare !== null ? (
                <div className="mt-2 flex max-w-56 items-center gap-2">
                  <div
                    className="h-1 flex-1 overflow-hidden rounded-full bg-white/10"
                    role="img"
                    aria-label={`${Math.round(collectedShare * 100)}% of billed amount collected`}
                  >
                    <div
                      className="h-full rounded-full bg-gradient-to-r from-emerald-400 to-emerald-300 transition-[width] duration-slow ease-out"
                      style={{ width: `${Math.max(collectedShare * 100, 2)}%` }}
                    />
                  </div>
                  <span className="shrink-0 text-[10px] font-medium tabular text-white/55">
                    {Math.round(collectedShare * 100)}%
                  </span>
                </div>
              ) : null}
            </div>

            <div className="grid min-w-0 gap-1.5">
              <div className="flex items-baseline justify-between gap-3">
                <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-white/50">
                  Monthly collections
                </p>
                <p className="text-xs font-semibold tabular text-emerald-300">{report ? money(windowTotal) : "…"}</p>
              </div>
              <MonthBars months={reportMonths} totals={monthTotals} currentKey={currentMonthKey} />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-x-4 gap-y-2 border-t border-white/10 pt-3 sm:grid-cols-4">
            <HeroStat
              icon={outstandingDue ? CircleAlert : CircleCheck}
              label="Outstanding"
              value={report ? money(report.outstanding) : "…"}
              tone={report ? (outstandingDue ? "danger" : "success") : "neutral"}
            />
            <HeroStat
              icon={ListOrdered}
              label="Entries"
              value={report ? String(report.total) : "…"}
            />
            <HeroStat
              icon={Landmark}
              label="Accounts"
              value={report ? String(rows.length) : "…"}
            />
            <HeroStat
              icon={TrendingUp}
              label="Best month"
              value={report && best && best.total > 0 ? `${shortMonthLabel(best.key)} · ${money(best.total)}` : "—"}
            />
          </div>
        </div>
      </section>

      <div className="mt-4" style={{ animation: "port-rise 420ms var(--ease-out) 40ms both" }}>
        <ClientMonthReport
          report={report}
          months={reportMonths}
          accountCode={accountNumber}
          loading={!report && !message}
        />
      </div>

      <section className="mt-4" style={{ animation: "port-rise 480ms var(--ease-out) 80ms both" }}>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 px-1 pb-3">
          <span
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-white shadow-glow-sm"
            style={{ background: "var(--gradient-brand)" }}
            aria-hidden="true"
          >
            <Landmark className="h-4 w-4" />
          </span>
          <div className="min-w-0">
            <h2 className="text-sm font-semibold">Money accounts</h2>
            <p className="text-[11px] text-muted-foreground">
              Collections grouped by payment channel
              {report ? ` · ${rows.length} account${rows.length === 1 ? "" : "s"}` : ""}
            </p>
          </div>
        </div>

        {report === null && !message ? (
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {Array.from({ length: 3 }, (_, index) => (
              <div key={index} className="card p-4" aria-hidden="true">
                <div className="flex items-center gap-2.5">
                  <div className="skeleton h-9 w-9 rounded-xl" />
                  <div className="grid flex-1 gap-1.5">
                    <div className="skeleton h-3.5 w-24" />
                    <div className="skeleton h-3 w-14" />
                  </div>
                </div>
                <div className="skeleton mt-4 h-5 w-28" />
                <div className="skeleton mt-2 h-3 w-40" />
                <div className="skeleton mt-4 h-1.5 w-full rounded-full" />
              </div>
            ))}
          </div>
        ) : report !== null && rows.length === 0 ? (
          <EmptyState
            icon={<Landmark className="h-5 w-5" />}
            title="No accounts yet"
            description="Payment accounts appear here once money moves on this account."
          />
        ) : (
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {rows.map((row, index) => (
              <AccountCard
                key={row.account.key}
                bucket={row}
                share={totalCollected > 0 ? row.collected / totalCollected : 0}
                index={index}
              />
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
