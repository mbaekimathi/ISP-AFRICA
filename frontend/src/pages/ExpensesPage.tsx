import * as Dialog from "@radix-ui/react-dialog";
import {
  CircleAlert,
  ListOrdered,
  Package,
  ReceiptText,
  Wallet,
} from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { PageHeader } from "@/components/ui/DetailGrid";
import { FormField } from "@/components/ui/FormField";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { usePageMeta } from "@/hooks/usePageMeta";
import { apiRequest } from "@/lib/api";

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
  stock: string;
  owed: string;
};

type EntryKind = "expense" | "stock";

type EntryStatus = "paid" | "unpaid";

const emptyDraft = { detail: "", quantity: "", supplier: "", supplierPhone: "", amount: "", status: "paid" as EntryStatus, reference: "" };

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

type SupplierMatch = { name: string; phone: string };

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

export function ExpensesPage() {
  usePageMeta("Expenses — ISP CENTRIC", "Money going out — expenses and stock purchases.");

  const [searchParams, setSearchParams] = useSearchParams();
  const [report, setReport] = useState<ExpenseReport | null>(null);
  const [message, setMessage] = useState("");
  const [notice, setNotice] = useState("");
  const [dialog, setDialog] = useState<EntryKind | null>(null);
  const [draft, setDraft] = useState(emptyDraft);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState("");
  const wantsStock = searchParams.get("stock") === "1";
  const wantsExpense = searchParams.get("expense") === "1";
  const entryKind: EntryKind | null = dialog ?? (wantsStock ? "stock" : wantsExpense ? "expense" : null);
  const [supplierMatches, setSupplierMatches] = useState<SupplierMatch[]>([]);
  const [supplierFocus, setSupplierFocus] = useState(false);

  useEffect(() => {
    if (entryKind === null || !supplierFocus) {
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
  }, [draft.supplier, entryKind, supplierFocus]);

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

  const expenses = report?.expenses ?? [];

  function openDialog(kind: EntryKind) {
    setDraft(emptyDraft);
    setFormError("");
    setDialog(kind);
  }

  function closeDialog() {
    setDialog(null);
    if (wantsExpense || wantsStock) {
      const next = new URLSearchParams(searchParams);
      next.delete("expense");
      next.delete("stock");
      setSearchParams(next, { replace: true });
    }
  }

  async function submitEntry(event: React.FormEvent) {
    event.preventDefault();
    if (!entryKind || saving) return;
    setSaving(true);
    setFormError("");
    try {
      await apiRequest("/api/accounts/expenses", {
        method: "POST",
        body: JSON.stringify({ kind: entryKind, ...draft }),
      });
      setNotice(entryKind === "stock" ? "Stock purchase saved." : "Expense saved.");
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
      <div className="flex flex-wrap items-start justify-between gap-3">
        <PageHeader
          title="Expenses"
          description="Money going out — expenses and stock purchases, plus what is still owed to suppliers."
        />
        <div className="flex items-center gap-2">
          <SecondaryButton type="button" onClick={() => openDialog("expense")}>
            <ReceiptText className="h-4 w-4" aria-hidden="true" />
            Register expense
          </SecondaryButton>
          <SecondaryButton type="button" onClick={() => openDialog("stock")}>
            <Package className="h-4 w-4" aria-hidden="true" />
            Buy stock
          </SecondaryButton>
        </div>
      </div>
      {message ? (
        <p className="notice mt-4" role="alert">
          {message}
        </p>
      ) : null}
      {notice ? (
        <p className="notice mt-4" role="status">
          {notice}
        </p>
      ) : null}

      <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard
          icon={<ReceiptText className="h-4 w-4" />}
          label="Expenses"
          value={report ? money(report.spent) : "…"}
          hint="Money spent on running costs"
        />
        <StatCard
          icon={<Package className="h-4 w-4" />}
          label="Stock"
          value={report ? money(report.stock) : "…"}
          hint="Money spent on stock purchases"
        />
        <StatCard
          icon={<CircleAlert className="h-4 w-4" />}
          label="Unpaid"
          value={report ? money(report.owed) : "…"}
          hint="Still owed to suppliers"
        />
        <StatCard
          icon={<ListOrdered className="h-4 w-4" />}
          label="Entries"
          value={report ? String(expenses.length) : "…"}
          hint="Expenses and purchases recorded"
        />
      </div>

      <section className="card mt-4 overflow-hidden">
        <header className="flex flex-wrap items-center gap-2.5 border-b border-border px-5 py-4">
          <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-primary/10 text-primary">
            <Wallet className="h-4 w-4" />
          </span>
          <h2 className="text-sm font-semibold">Expenses &amp; stock</h2>
          {report ? (
            <p className="ml-auto text-xs text-muted-foreground">
              Expenses {money(report.spent)} · Stock {money(report.stock)} · Unpaid {money(report.owed)}
            </p>
          ) : null}
        </header>
        <div className="overflow-x-auto">
          <table className="data-table min-w-[40rem]">
            <thead>
              <tr>
                <th className="px-5 py-3 font-medium">When</th>
                <th className="px-5 py-3 font-medium">Entry</th>
                <th className="px-5 py-3 font-medium">Detail</th>
                <th className="px-5 py-3 font-medium">Reference</th>
                <th className="px-5 py-3 text-right font-medium">Amount</th>
              </tr>
            </thead>
            <tbody>
              {report === null && !message ? <LoadingRow cols={5} /> : null}
              {report !== null && expenses.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-5 py-10 text-center text-muted-foreground">
                    No expenses or stock purchases yet.
                  </td>
                </tr>
              ) : null}
              {expenses.map((row) => (
                <tr key={row.id}>
                  <td className="whitespace-nowrap px-5 py-3 tabular">{row.createdAt}</td>
                  <td className="px-5 py-3">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <StatusBadge tone={row.kind === "stock" ? "pending" : "neutral"}>
                        {row.kind === "stock" ? "Stock" : "Expense"}
                      </StatusBadge>
                      <StatusBadge tone={row.status === "unpaid" ? "due" : "active"}>
                        {row.status === "unpaid" ? "Not paid" : "Paid"}
                      </StatusBadge>
                    </div>
                  </td>
                  <td className="px-5 py-3">
                    <p className="font-medium">{row.detail}</p>
                    {[row.quantity, row.supplier, row.supplierPhone && `+${row.supplierPhone}`].filter(Boolean).length > 0 ? (
                      <p className="text-[11px] text-muted-foreground">
                        {[row.quantity, row.supplier, row.supplierPhone && `+${row.supplierPhone}`].filter(Boolean).join(" · ")}
                      </p>
                    ) : null}
                  </td>
                  <td className="px-5 py-3 font-mono text-xs">{row.reference || "—"}</td>
                  <td className="px-5 py-3 text-right font-semibold tabular">{money(row.amount)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <Dialog.Root open={entryKind !== null} onOpenChange={(next) => { if (!next && !saving) closeDialog(); }}>
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content className="dialog-content max-w-2xl">
            <Dialog.Title className="text-base font-semibold tracking-tight text-foreground">
              {entryKind === "stock" ? "Buy stock" : "Register expense"}
            </Dialog.Title>
            <Dialog.Description className="mt-1 text-sm leading-6 text-muted-foreground">
              {entryKind === "stock"
                ? "Record money spent on stock — routers, cables, or other materials."
                : "Record money going out that is not a client payment."}
            </Dialog.Description>
            <form className="grid gap-4" onSubmit={submitEntry} noValidate>
              <FormField
                id="acc-detail"
                label={entryKind === "stock" ? "Item" : "Expense"}
                hint={entryKind === "stock" ? "What was bought" : "What the money was for"}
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
                  <input
                    id="acc-amount"
                    className="field"
                    inputMode="decimal"
                    value={draft.amount}
                    onChange={(event) => setDraft((current) => ({ ...current, amount: event.target.value.toUpperCase() }))}
                    required
                  />
                </FormField>
                {entryKind === "stock" ? (
                  <FormField id="acc-quantity" label="Quantity" hint="Optional">
                    <input
                      id="acc-quantity"
                      className="field"
                      value={draft.quantity}
                      onChange={(event) => setDraft((current) => ({ ...current, quantity: event.target.value.toUpperCase() }))}
                    />
                  </FormField>
                ) : null}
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
                  { id: "paid", label: "Paid" },
                  { id: "unpaid", label: "Not paid" },
                ] as const).map((option) => (
                  <button
                    key={option.id}
                    type="button"
                    onClick={() => setDraft((current) => ({ ...current, status: option.id }))}
                    className={`rounded-lg border px-3 py-2.5 text-sm font-semibold transition ${
                      draft.status === option.id
                        ? "border-primary bg-primary/10 text-primary"
                        : "border-border bg-surface text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    {option.label}
                  </button>
                ))}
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
                  {saving ? "Saving…" : entryKind === "stock" ? "Save purchase" : "Save expense"}
                </PrimaryButton>
              </div>
            </form>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  );
}
