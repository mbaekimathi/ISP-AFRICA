import {
  ArrowDownLeft,
  Banknote,
  CircleAlert,
  FileText,
  Landmark,
  ListOrdered,
  Smartphone,
  Wallet,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { PageHeader } from "@/components/ui/DetailGrid";
import { usePageMeta } from "@/hooks/usePageMeta";
import { apiRequest } from "@/lib/api";

type Transaction = {
  id: string;
  kind: "payment" | "invoice" | "stk" | "purchase" | "gateway";
  method?: string;
  service: "pppoe" | "hotspot";
  customer: string;
  contact: string;
  detail: string;
  reference: string;
  amount: string;
  status: string;
  createdAt: string;
};

type TransactionReport = {
  transactions: Transaction[];
  total: number;
  collected: string;
  outstanding: string;
};

type MoneyAccount = {
  key: string;
  label: string;
  icon: LucideIcon;
};

const MPESA: MoneyAccount = { key: "mpesa", label: "M-Pesa", icon: Smartphone };
const GATEWAY: MoneyAccount = { key: "gateway", label: "Company gateway", icon: Landmark };
const CASH: MoneyAccount = { key: "cash", label: "Cash", icon: Banknote };
const BANK: MoneyAccount = { key: "bank", label: "Bank", icon: Landmark };
const MANUAL: MoneyAccount = { key: "manual", label: "Manual", icon: Wallet };
const INVOICES: MoneyAccount = { key: "invoices", label: "Invoices", icon: FileText };
const OTHER: MoneyAccount = { key: "other", label: "Other payments", icon: ArrowDownLeft };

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

function StatCard({ icon, label, value, hint }: { icon: ReactNode; label: string; value: ReactNode; hint?: string }) {
  return (
    <div className="rounded-2xl border border-border bg-surface p-4 shadow-card">
      <div className="flex items-center justify-between gap-2">
        <p className="truncate text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{label}</p>
        <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary" aria-hidden="true">
          {icon}
        </span>
      </div>
      <div className="mt-2 flex min-w-0 items-center gap-1.5 text-lg font-semibold tracking-tight">{value}</div>
      {hint ? <p className="mt-0.5 truncate text-xs text-muted-foreground">{hint}</p> : null}
    </div>
  );
}

function LoadingRow({ cols }: { cols: number }) {
  return (
    <tr>
      <td colSpan={cols} className="px-5 py-6">
        <div className="grid gap-2.5" aria-hidden="true">
          <div className="skeleton h-4 w-1/3" />
          <div className="skeleton h-4 w-3/5" />
          <div className="skeleton h-4 w-2/5" />
        </div>
      </td>
    </tr>
  );
}

export function AccountsPage() {
  usePageMeta("Accounts — ISP CENTRIC", "Where the money sits — collections grouped by payment account.");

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

  return (
    <div className="page-shell py-6 sm:py-8">
      <PageHeader
        title="Accounts"
        description="Where the money sits — collections grouped by payment account, plus what is still owed."
      />
      {message ? (
        <p className="notice mt-4" role="alert">
          {message}
        </p>
      ) : null}

      <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard
          icon={<Wallet className="h-4 w-4" />}
          label="Collected"
          value={report ? money(report.collected) : "…"}
          hint="Payments received across every account"
        />
        <StatCard
          icon={<CircleAlert className="h-4 w-4" />}
          label="Outstanding"
          value={report ? money(report.outstanding) : "…"}
          hint="Still owed on open invoices"
        />
        <StatCard
          icon={<ListOrdered className="h-4 w-4" />}
          label="Entries"
          value={report ? String(report.total) : "…"}
          hint="Transactions on this account"
        />
        <StatCard
          icon={<Landmark className="h-4 w-4" />}
          label="Accounts"
          value={report ? String(rows.length) : "…"}
          hint="Payment accounts with activity"
        />
      </div>

      <section className="card mt-4 overflow-hidden">
        <header className="flex flex-wrap items-center gap-2.5 border-b border-border px-5 py-4">
          <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-primary/10 text-primary">
            <Landmark className="h-4 w-4" />
          </span>
          <h2 className="text-sm font-semibold">Money accounts</h2>
        </header>
        <div className="overflow-x-auto">
          <table className="data-table min-w-[40rem]">
            <thead>
              <tr>
                <th className="px-5 py-3 font-medium">Account</th>
                <th className="px-5 py-3 text-right font-medium">Entries</th>
                <th className="px-5 py-3 text-right font-medium">Billed</th>
                <th className="px-5 py-3 text-right font-medium">Collected</th>
                <th className="px-5 py-3 font-medium">Share</th>
              </tr>
            </thead>
            <tbody>
              {report === null && !message ? <LoadingRow cols={5} /> : null}
              {report !== null && rows.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-5 py-10 text-center text-muted-foreground">
                    No transactions yet — accounts appear once money moves.
                  </td>
                </tr>
              ) : null}
              {rows.map((row) => {
                const Icon = row.account.icon;
                const share = totalCollected > 0 ? row.collected / totalCollected : 0;
                const serviceHint = [
                  row.pppoe > 0 ? `PPPoE ${money(row.pppoe)}` : "",
                  row.hotspot > 0 ? `Hotspot ${money(row.hotspot)}` : "",
                ]
                  .filter(Boolean)
                  .join(" · ");
                return (
                  <tr key={row.account.key}>
                    <td className="px-5 py-3">
                      <div className="flex items-center gap-2.5">
                        <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-primary/10 text-primary" aria-hidden="true">
                          <Icon className="h-4 w-4" />
                        </span>
                        <div className="min-w-0">
                          <p className="truncate font-medium">{row.account.label}</p>
                          {serviceHint ? <p className="truncate text-[11px] text-muted-foreground">{serviceHint}</p> : null}
                        </div>
                      </div>
                    </td>
                    <td className="px-5 py-3 text-right tabular">{row.entries}</td>
                    <td className="px-5 py-3 text-right tabular">{row.billed > 0 ? money(row.billed) : "—"}</td>
                    <td className="px-5 py-3 text-right font-semibold tabular">{row.collected > 0 ? money(row.collected) : "—"}</td>
                    <td className="px-5 py-3">
                      {row.collected > 0 ? (
                        <div className="flex items-center gap-2">
                          <div className="h-1.5 w-20 overflow-hidden rounded-full bg-surface-muted" aria-hidden="true">
                            <div className="h-full rounded-full bg-primary" style={{ width: `${Math.max(share * 100, 2)}%` }} />
                          </div>
                          <span className="text-xs text-muted-foreground tabular">{Math.round(share * 100)}%</span>
                        </div>
                      ) : (
                        <span className="text-xs text-muted-foreground">—</span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
