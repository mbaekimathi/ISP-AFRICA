import * as Dialog from "@radix-ui/react-dialog";
import {
  CalendarRange,
  CircleAlert,
  CircleCheck,
  ListOrdered,
  Plus,
  ReceiptText,
  Store,
  TrendingDown,
  Wallet,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import {
  monthLabel,
  shortMonthLabel,
  trailingMonths,
} from "@/components/analysis/ClientMonthReport";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { EmptyState } from "@/components/ui/EmptyState";
import { FormField } from "@/components/ui/FormField";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { usePageMeta } from "@/hooks/usePageMeta";
import { apiRequest } from "@/lib/api";
import { cn } from "@/lib/cn";

type Expense = {
  id: string;
  kind: "expense" | "stock";
  detail: string;
  quantity: string;
  supplier: string;
  supplierPhone: string;
  amount: string;
  status: string;
  reference: string;
  createdAt: string;
};

type ExpenseReport = {
  expenses: Expense[];
  spent: string;
};

type EntryStatus = "paid" | "unpaid";

const emptyDraft = { detail: "", supplier: "", supplierPhone: "", amount: "", status: "paid" as EntryStatus, reference: "" };

function to254(value: string) {
  const digits = value.replace(/\D/g, "");
  if (digits.startsWith("254") && digits.length === 12) return digits;
  if (digits.startsWith("0") && digits.length === 10) return `254${digits.slice(1)}`;
  if (digits.length === 9 && (digits[0] === "1" || digits[0] === "7")) return `254${digits}`;
  return digits;
}

function money(value: string | number) {
  const amount = Number(value);
  if (!Number.isFinite(amount)) return String(value);
  return new Intl.NumberFormat("en-KE", { style: "currency", currency: "KES", minimumFractionDigits: 0 }).format(amount);
}

function splitStamp(stamp: string) {
  const [date, ...rest] = String(stamp || "").split(" ");
  return { date: date || "—", time: rest.join(" ") };
}

type SupplierMatch = { name: string; phone: string };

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

function SpendBars({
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
    <div className="flex items-end gap-1.5 sm:gap-2" role="img" aria-label="Spending per month">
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
                      ? "linear-gradient(180deg, rgb(var(--chart-5-rgb) / 1), rgb(var(--destructive-rgb) / 0.85))"
                      : "linear-gradient(180deg, rgb(var(--chart-5-rgb) / 0.7), rgb(var(--destructive-rgb) / 0.45))"
                    : undefined,
                  boxShadow: isNow && value ? "0 0 14px rgb(var(--chart-5-rgb) / 0.4)" : undefined,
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

export function ExpensesPage() {
  usePageMeta("Expenses — ISP CENTRIC", "Money going out — business expenses.");

  const [searchParams, setSearchParams] = useSearchParams();
  const [report, setReport] = useState<ExpenseReport | null>(null);
  const [message, setMessage] = useState("");
  const [notice, setNotice] = useState("");
  const [dialog, setDialog] = useState(false);
  const [draft, setDraft] = useState(emptyDraft);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState("");
  const wantsExpense = searchParams.get("expense") === "1";
  const entryOpen = dialog || wantsExpense;
  const [supplierMatches, setSupplierMatches] = useState<SupplierMatch[]>([]);
  const [supplierFocus, setSupplierFocus] = useState(false);

  useEffect(() => {
    if (!entryOpen || !supplierFocus) {
      setSupplierMatches([]);
      return;
    }
    const handle = window.setTimeout(() => {
      const term = draft.supplier.trim();
      apiRequest<{ suppliers: SupplierMatch[] }>(`/api/accounts/suppliers?q=${encodeURIComponent(term)}`)
        .then((body) => setSupplierMatches(body.suppliers ?? []))
        .catch(() => setSupplierMatches([]));
    }, 250);
    return () => window.clearTimeout(handle);
  }, [draft.supplier, entryOpen, supplierFocus]);

  function loadExpenses() {
    apiRequest<ExpenseReport>("/api/accounts/expenses")
      .then((body) => {
        setReport(body);
        setMessage("");
      })
      .catch((error: unknown) => {
        setMessage(error instanceof Error ? error.message : "Expenses could not be loaded.");
      });
  }

  useEffect(() => {
    loadExpenses();
  }, []);

  const expenses = (report?.expenses ?? []).filter((row) => row.kind === "expense");
  const spentTotal = report ? Number(report.spent) : 0;
  const owed = expenses.reduce((total, row) => (row.status === "unpaid" ? total + Number(row.amount) : total), 0);
  const owedDue = owed > 0;
  const paidShare = report && spentTotal > 0 ? (spentTotal - owed) / spentTotal : null;
  const supplierCount = useMemo(
    () => new Set(expenses.map((row) => row.supplier).filter(Boolean)).size,
    [expenses],
  );

  const reportMonths = useMemo(() => trailingMonths(6), []);
  const currentMonthKey = reportMonths[reportMonths.length - 1] ?? "";
  const monthTotals = useMemo(() => {
    const visible = new Set(reportMonths);
    const totals = new Map<string, number>();
    for (const row of expenses) {
      const key = String(row.createdAt || "").slice(0, 7);
      if (!visible.has(key)) continue;
      const amount = Number(row.amount);
      if (Number.isFinite(amount)) totals.set(key, (totals.get(key) ?? 0) + amount);
    }
    return totals;
  }, [expenses, reportMonths]);
  const windowTotal = useMemo(
    () => reportMonths.reduce((sum, key) => sum + (monthTotals.get(key) ?? 0), 0),
    [reportMonths, monthTotals],
  );

  function openDialog() {
    setDraft(emptyDraft);
    setFormError("");
    setDialog(true);
  }

  function closeDialog() {
    setDialog(false);
    if (wantsExpense) {
      const next = new URLSearchParams(searchParams);
      next.delete("expense");
      setSearchParams(next, { replace: true });
    }
  }

  async function submitEntry(event: React.FormEvent) {
    event.preventDefault();
    if (saving) return;
    setSaving(true);
    setFormError("");
    try {
      await apiRequest("/api/accounts/expenses", {
        method: "POST",
        body: JSON.stringify({ kind: "expense", ...draft }),
      });
      setNotice("Expense saved.");
      closeDialog();
      loadExpenses();
    } catch (error) {
      setFormError(error instanceof Error ? error.message : "The entry could not be saved.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="page-shell py-6 sm:py-8">
      <div className="page-header">
        <div className="page-header-text">
          <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">Expenses</h1>
          <p className="mt-1 text-sm leading-6 text-muted-foreground">
            Money going out — running costs and what is still owed to suppliers.
          </p>
        </div>
        <div className="page-header-actions">
          <PrimaryButton type="button" onClick={openDialog}>
            <Plus className="h-4 w-4" aria-hidden="true" />
            Register expense
          </PrimaryButton>
        </div>
      </div>
      {message ? (
        <p className="notice mt-4" role="alert">
          {message}
        </p>
      ) : null}
      {notice ? (
        <p className="notice notice-info mt-4" role="status">
          {notice}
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
                  <TrendingDown className="h-3 w-3" aria-hidden="true" />
                  Total spent · all time
                </p>
                {report ? (
                  <span
                    className={cn(
                      "inline-flex items-center gap-1 rounded-full border px-2 py-px text-[10px] font-semibold",
                      owedDue
                        ? "border-rose-400/30 bg-rose-500/15 text-rose-200"
                        : "border-emerald-400/30 bg-emerald-500/15 text-emerald-200",
                    )}
                  >
                    <span
                      className={cn("h-1.5 w-1.5 rounded-full", owedDue ? "bg-rose-300" : "bg-emerald-300")}
                      aria-hidden="true"
                    />
                    {owedDue ? "Suppliers owed" : "Settled"}
                  </span>
                ) : null}
              </div>
              <p className="mt-1 text-2xl font-semibold tracking-tight tabular sm:text-3xl">
                {report ? money(report.spent) : "…"}
              </p>
              <p className="mt-0.5 text-[11px] leading-5 text-white/55 sm:text-xs">
                {report
                  ? owedDue
                    ? `${money(owed)} still owed to suppliers.`
                    : "Every recorded expense is settled."
                  : "Loading the latest expenses…"}
              </p>
              {report && paidShare !== null ? (
                <div className="mt-2 flex max-w-56 items-center gap-2">
                  <div
                    className="h-1 flex-1 overflow-hidden rounded-full bg-white/10"
                    role="img"
                    aria-label={`${Math.round(paidShare * 100)}% of spend already paid`}
                  >
                    <div
                      className="h-full rounded-full bg-gradient-to-r from-emerald-400 to-emerald-300 transition-[width] duration-slow ease-out"
                      style={{ width: `${Math.max(paidShare * 100, 2)}%` }}
                    />
                  </div>
                  <span className="shrink-0 text-[10px] font-medium tabular text-white/55">
                    {Math.round(paidShare * 100)}%
                  </span>
                </div>
              ) : null}
            </div>

            <div className="grid min-w-0 gap-1.5">
              <div className="flex items-baseline justify-between gap-3">
                <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-white/50">
                  Monthly spending
                </p>
                <p className="text-xs font-semibold tabular text-rose-300">{report ? money(windowTotal) : "…"}</p>
              </div>
              <SpendBars months={reportMonths} totals={monthTotals} currentKey={currentMonthKey} />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-x-4 gap-y-2 border-t border-white/10 pt-3 sm:grid-cols-4">
            <HeroStat
              icon={owedDue ? CircleAlert : CircleCheck}
              label="Unpaid"
              value={report ? money(owed) : "…"}
              tone={report ? (owedDue ? "danger" : "success") : "neutral"}
            />
            <HeroStat
              icon={ListOrdered}
              label="Entries"
              value={report ? String(expenses.length) : "…"}
            />
            <HeroStat
              icon={Store}
              label="Suppliers"
              value={report ? String(supplierCount) : "…"}
            />
            <HeroStat
              icon={CalendarRange}
              label="This month"
              value={report ? money(monthTotals.get(currentMonthKey) ?? 0) : "…"}
            />
          </div>
        </div>
      </section>

      <section className="mt-4" style={{ animation: "port-rise 480ms var(--ease-out) 80ms both" }}>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 px-1 pb-3">
          <span
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-white shadow-glow-sm"
            style={{ background: "var(--gradient-brand)" }}
            aria-hidden="true"
          >
            <Wallet className="h-4 w-4" />
          </span>
          <div className="min-w-0">
            <h2 className="text-sm font-semibold">Expense entries</h2>
            <p className="text-[11px] text-muted-foreground">
              Every running cost recorded
              {report ? ` · ${expenses.length} entr${expenses.length === 1 ? "y" : "ies"}` : ""}
            </p>
          </div>
          {report ? (
            <div className="ml-auto flex flex-wrap items-center gap-1.5">
              <span className="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface px-2.5 py-1 text-[11px] font-semibold text-muted-foreground">
                Spent <span className="text-foreground tabular">{money(report.spent)}</span>
              </span>
              <span
                className={cn(
                  "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-semibold",
                  owedDue
                    ? "border-warning-border/60 bg-warning-soft/70 text-warning"
                    : "border-border bg-surface text-muted-foreground",
                )}
              >
                Unpaid <span className="tabular">{money(owed)}</span>
              </span>
            </div>
          ) : null}
        </div>

        {report === null && !message ? (
          <div className="card overflow-hidden">
            <div className="h-1 w-full" style={{ background: "var(--gradient-brand)" }} aria-hidden="true" />
            <div className="overflow-x-auto">
              <table className="data-table min-w-[40rem]">
                <tbody>
                  <LoadingRow cols={5} />
                </tbody>
              </table>
            </div>
          </div>
        ) : expenses.length === 0 ? (
          <EmptyState
            icon={<ReceiptText className="h-5 w-5" />}
            title="No expenses yet"
            description="Register the first expense to start tracking money going out."
            action={
              <SecondaryButton type="button" onClick={openDialog}>
                <Plus className="h-4 w-4" aria-hidden="true" />
                Register expense
              </SecondaryButton>
            }
          />
        ) : (
          <div className="card overflow-hidden">
            <div className="h-1 w-full" style={{ background: "var(--gradient-brand)" }} aria-hidden="true" />
            <div className="overflow-x-auto">
              <table className="data-table min-w-[40rem]">
                <thead>
                  <tr>
                    <th className="px-5 py-3 font-medium">When</th>
                    <th className="px-5 py-3 font-medium">Status</th>
                    <th className="px-5 py-3 font-medium">Detail</th>
                    <th className="hidden px-5 py-3 font-medium md:table-cell">Reference</th>
                    <th className="px-5 py-3 text-right font-medium">Amount</th>
                  </tr>
                </thead>
                <tbody>
                  {expenses.map((row) => {
                    const when = splitStamp(row.createdAt);
                    const meta = [row.quantity, row.supplier, row.supplierPhone && `+${row.supplierPhone}`]
                      .filter(Boolean)
                      .join(" · ");
                    return (
                      <tr key={row.id}>
                        <td className="whitespace-nowrap px-5 py-3">
                          <p className="font-medium tabular">{when.date}</p>
                          {when.time ? <p className="text-[11px] text-muted-foreground tabular">{when.time}</p> : null}
                        </td>
                        <td className="px-5 py-3">
                          <StatusBadge tone={row.status === "unpaid" ? "due" : "active"}>
                            {row.status === "unpaid" ? "Not paid" : "Paid"}
                          </StatusBadge>
                        </td>
                        <td className="px-5 py-3">
                          <p className="font-medium">{row.detail}</p>
                          {meta ? <p className="text-[11px] text-muted-foreground">{meta}</p> : null}
                        </td>
                        <td className="hidden px-5 py-3 md:table-cell">
                          {row.reference ? (
                            <span className="inline-flex rounded-md border border-border bg-surface-muted/60 px-1.5 py-0.5 font-mono text-[11px]">
                              {row.reference}
                            </span>
                          ) : (
                            <span className="text-muted-foreground">—</span>
                          )}
                        </td>
                        <td className="px-5 py-3 text-right font-semibold tabular">{money(row.amount)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </section>

      <Dialog.Root open={entryOpen} onOpenChange={(next) => { if (!next && !saving) closeDialog(); }}>
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content className="dialog-content max-w-2xl">
            <div className="flex items-start gap-3">
              <span
                className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl text-white shadow-glow-sm"
                style={{ background: "var(--gradient-brand)" }}
                aria-hidden="true"
              >
                <ReceiptText className="h-5 w-5" />
              </span>
              <div className="min-w-0">
                <Dialog.Title className="text-base font-semibold tracking-tight text-foreground">
                  Register expense
                </Dialog.Title>
                <Dialog.Description className="mt-1 text-sm leading-6 text-muted-foreground">
                  Record money going out that is not a client payment.
                </Dialog.Description>
              </div>
            </div>
            <form className="grid gap-4" onSubmit={submitEntry} noValidate>
              <FormField
                id="acc-detail"
                label="Expense"
                hint="What the money was for"
              >
                <input
                  id="acc-detail"
                  className="field"
                  value={draft.detail}
                  onChange={(event) => setDraft((current) => ({ ...current, detail: event.target.value.toUpperCase() }))}
                  required
                />
              </FormField>
              <div className="grid gap-4 sm:grid-cols-2">
                <FormField id="acc-amount" label="Amount (KES)">
                  <div className="relative">
                    <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-xs font-semibold text-muted-foreground">
                      KES
                    </span>
                    <input
                      id="acc-amount"
                      className="field pl-12"
                      inputMode="decimal"
                      value={draft.amount}
                      onChange={(event) => setDraft((current) => ({ ...current, amount: event.target.value.toUpperCase() }))}
                      required
                    />
                  </div>
                </FormField>
                <FormField id="acc-supplier" label="Supplier name" hint="Optional">
                  <div className="relative">
                    <input
                      id="acc-supplier"
                      className="field"
                      autoComplete="off"
                      placeholder="Search or type a supplier…"
                      value={draft.supplier}
                      onFocus={() => setSupplierFocus(true)}
                      onBlur={() => window.setTimeout(() => setSupplierFocus(false), 150)}
                      onChange={(event) => setDraft((current) => ({ ...current, supplier: event.target.value.toUpperCase() }))}
                    />
                    {supplierFocus && supplierMatches.length > 0 ? (
                      <ul
                        className="absolute left-0 right-0 z-20 mt-1 max-h-56 overflow-auto rounded-lg border border-border bg-surface-raised py-1 shadow-lift"
                        role="listbox"
                      >
                        {supplierMatches.map((item) => (
                          <li key={`${item.name}|${item.phone}`} role="option" aria-selected={false}>
                            <button
                              type="button"
                              className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-sm transition hover:bg-surface-muted"
                              onMouseDown={(event) => {
                                event.preventDefault();
                                setDraft((current) => ({ ...current, supplier: item.name, supplierPhone: item.phone }));
                                setSupplierFocus(false);
                                setSupplierMatches([]);
                              }}
                            >
                              <span className="truncate">{item.name}</span>
                              <span className="shrink-0 text-xs text-muted-foreground">{item.phone ? `+${item.phone}` : ""}</span>
                            </button>
                          </li>
                        ))}
                      </ul>
                    ) : null}
                  </div>
                </FormField>
                <FormField id="acc-supplier-phone" label="Supplier phone" hint="With country code, e.g. +254712345678 — optional">
                  <input
                    id="acc-supplier-phone"
                    className="field"
                    inputMode="tel"
                    value={draft.supplierPhone}
                    onBlur={() => setDraft((current) => ({ ...current, supplierPhone: to254(current.supplierPhone) }))}
                    onChange={(event) => setDraft((current) => ({ ...current, supplierPhone: event.target.value.toUpperCase() }))}
                  />
                </FormField>
                <FormField id="acc-reference" label="Reference" hint="Receipt or payment reference — optional">
                  <input
                    id="acc-reference"
                    className="field"
                    value={draft.reference}
                    onChange={(event) => setDraft((current) => ({ ...current, reference: event.target.value.toUpperCase() }))}
                  />
                </FormField>
              </div>
              <div className="grid grid-cols-2 gap-2">
                {([
                  { id: "paid", label: "Paid", icon: CircleCheck },
                  { id: "unpaid", label: "Not paid", icon: CircleAlert },
                ] as const).map((option) => {
                  const OptionIcon = option.icon;
                  const selected = draft.status === option.id;
                  return (
                    <button
                      key={option.id}
                      type="button"
                      onClick={() => setDraft((current) => ({ ...current, status: option.id }))}
                      aria-pressed={selected}
                      className={cn(
                        "flex items-center justify-center gap-2 rounded-xl border px-3 py-2.5 text-sm font-semibold transition",
                        selected && option.id === "paid" && "border-success-border bg-success-soft/60 text-success",
                        selected && option.id === "unpaid" && "border-warning-border bg-warning-soft/60 text-warning",
                        !selected && "border-border bg-surface text-muted-foreground hover:text-foreground",
                      )}
                    >
                      <OptionIcon className="h-4 w-4" aria-hidden="true" />
                      {option.label}
                    </button>
                  );
                })}
              </div>
              {formError ? (
                <p className="notice" role="alert">
                  {formError}
                </p>
              ) : null}
              <div className="flex items-center justify-end gap-2">
                <SecondaryButton type="button" onClick={closeDialog} disabled={saving}>
                  Cancel
                </SecondaryButton>
                <PrimaryButton type="submit" disabled={saving} aria-busy={saving}>
                  {saving ? "Saving…" : "Save expense"}
                </PrimaryButton>
              </div>
            </form>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  );
}
