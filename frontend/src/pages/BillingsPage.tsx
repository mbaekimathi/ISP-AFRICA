import {
  ArrowDownLeft,
  ArrowUpRight,
  Banknote,
  CalendarRange,
  ChevronDown,
  CircleAlert,
  CircleCheck,
  Eraser,
  FileText,
  Filter,
  Inbox,
  Landmark,
  Layers,
  ListChecks,
  ListOrdered,
  MailCheck,
  ReceiptText,
  Settings,
  Smartphone,
  TriangleAlert,
  Wallet,
  Wifi,
  X,
  type LucideIcon,
} from "lucide-react";
import * as Dialog from "@radix-ui/react-dialog";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { DestructiveButton, GhostButton, PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { EmptyState } from "@/components/ui/EmptyState";
import { StatusBadge, type StatusTone } from "@/components/ui/StatusBadge";
import { usePageMeta } from "@/hooks/usePageMeta";
import { apiRequest } from "@/lib/api";
import { cn } from "@/lib/cn";
import { useAuth } from "@/providers/AuthProvider";

type ServiceFilter = "all" | "pppoe" | "hotspot";
type PeriodMode = "all" | "day" | "month" | "year" | "period";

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

type PendingReset = {
  mode: "all" | "selected";
  count: number;
  email: string;
  requester: string;
  expiresAt: string | null;
  requestedAt: string | null;
};

type ResetResponse = {
  pending: boolean;
  mode: "all" | "selected";
  count: number;
  email: string;
  expiresAt: string;
  message: string;
};

const serviceFilters: Array<{ value: ServiceFilter; label: string }> = [
  { value: "all", label: "All" },
  { value: "pppoe", label: "PPPoE" },
  { value: "hotspot", label: "Hotspot" },
];

const periodFilters: Array<{ value: PeriodMode; label: string }> = [
  { value: "all", label: "All time" },
  { value: "day", label: "Day" },
  { value: "month", label: "Month" },
  { value: "year", label: "Year" },
  { value: "period", label: "Custom" },
];

function paymentMode(item: Transaction): string {
  const method = String(item.method || "").trim().toLowerCase();
  if (item.kind === "stk" || item.kind === "purchase" || item.kind === "gateway" || method === "stk" || method === "mpesa") {
    return "M-Pesa";
  }
  if (item.kind === "invoice") return "Invoice";
  if (method === "manual") return "Manual";
  if (method === "cash") return "Cash";
  if (method === "bank") return "Bank";
  if (method) return method.charAt(0).toUpperCase() + method.slice(1);
  return "Payment";
}

function money(value: string | number) {
  const amount = Number(value);
  if (!Number.isFinite(amount)) return String(value);
  return new Intl.NumberFormat("en-KE", { style: "currency", currency: "KES", minimumFractionDigits: 0 }).format(amount);
}

function localDay(value = new Date()) {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${value.getFullYear()}-${pad(value.getMonth() + 1)}-${pad(value.getDate())}`;
}

function monthRange(value: string) {
  const [year, month] = value.split("-").map(Number);
  if (!year || !month) return null;
  const last = String(new Date(year, month, 0).getDate()).padStart(2, "0");
  return { from: `${value}-01`, to: `${value}-${last}` };
}

function isCredit(item: Transaction) {
  if (item.status === "failed" || item.status === "void") return false;
  if (item.kind === "invoice") return false;
  return item.status === "paid" || item.kind === "payment" || item.kind === "stk" || item.kind === "purchase" || item.kind === "gateway";
}

function statusTone(status: string): StatusTone {
  if (status === "paid") return "active";
  if (status === "failed" || status === "void") return "critical";
  if (status === "pending" || status === "due") return "due";
  return "pending";
}

function statusLabel(status: string) {
  if (!status) return "Open";
  return status.charAt(0).toUpperCase() + status.slice(1);
}

function kindIcon(item: Transaction) {
  if (item.kind === "invoice") return FileText;
  if (item.kind === "stk") return Smartphone;
  if (item.kind === "purchase") return Wifi;
  if (item.kind === "gateway") return Landmark;
  if (item.kind === "payment") return item.method === "cash" || item.method === "bank" || item.method === "manual" ? Banknote : ArrowDownLeft;
  return ArrowUpRight;
}

function timeOf(createdAt: string) {
  const match = createdAt.match(/(?:^|\s)(\d{2}):(\d{2})/);
  return match ? `${match[1]}:${match[2]}` : "";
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

function monthKey(createdAt: string) {
  return dayKey(createdAt).slice(0, 7);
}

function monthLabel(key: string) {
  const parsed = new Date(`${key}-15T12:00:00`);
  if (Number.isNaN(parsed.getTime())) return key;
  return parsed.toLocaleDateString("en-KE", { month: "short", year: "numeric" });
}

function eachMonth(fromKey: string, toKey: string) {
  const months: string[] = [];
  let [year, month] = fromKey.split("-").map(Number);
  const [endYear, endMonth] = toKey.split("-").map(Number);
  if (!year || !month || !endYear || !endMonth) return months;
  while (year < endYear || (year === endYear && month <= endMonth)) {
    months.push(`${year}-${String(month).padStart(2, "0")}`);
    month += 1;
    if (month > 12) {
      month = 1;
      year += 1;
    }
    if (months.length >= 240) break;
  }
  return months;
}

type ClientMonthCell = {
  amount: number;
  methods: string[];
  count: number;
};

type ClientReportRow = {
  key: string;
  customer: string;
  contact: string;
  cells: Map<string, ClientMonthCell>;
  total: number;
};

function MetricChip({
  icon: Icon,
  label,
  value,
  tone = "neutral",
}: {
  icon: typeof Wallet;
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

function FilterSelect<T extends string>({
  id,
  label,
  icon: Icon,
  value,
  options,
  onChange,
}: {
  id: string;
  label: string;
  icon?: LucideIcon;
  value: T;
  options: Array<{ value: T; label: string }>;
  onChange: (value: T) => void;
}) {
  return (
    <div className="grid gap-1.5">
      <label htmlFor={id} className="text-xs font-medium text-muted-foreground">
        {label}
      </label>
      <div className="relative">
        {Icon ? (
          <Icon
            className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"
            aria-hidden="true"
          />
        ) : null}
        <select
          id={id}
          className={cn(
            "field h-10 min-h-10 w-full appearance-none py-0 pr-9 text-sm",
            Icon ? "pl-9" : "pl-3",
          )}
          value={value}
          onChange={(event) => onChange(event.target.value as T)}
        >
          {options.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
        <ChevronDown
          className="pointer-events-none absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"
          aria-hidden="true"
        />
      </div>
    </div>
  );
}

function TransactionRow({
  item,
  selecting,
  checked,
  onToggle,
}: {
  item: Transaction;
  selecting: boolean;
  checked: boolean;
  onToggle: (id: string, next: boolean) => void;
}) {
  const credit = isCredit(item);
  const dead = item.status === "failed" || item.status === "void";
  const Icon = kindIcon(item);
  const time = timeOf(item.createdAt);

  return (
    <tr className={cn(checked && "bg-primary/[0.06] hover:bg-primary/[0.08]")}>
      {selecting ? (
        <td className="w-10 px-4 py-3">
          {item.kind === "gateway" ? (
            <span
              className="flex h-4 w-4 items-center justify-center text-[10px] text-muted-foreground"
              title="Pooled collections are company settlement records — they can't be cleared here."
            >
              —
            </span>
          ) : (
            <input
              type="checkbox"
              className="h-4 w-4 accent-[rgb(var(--primary-rgb))]"
              checked={checked}
              onChange={(event) => onToggle(item.id, event.target.checked)}
              aria-label={`Select ${item.customer || paymentMode(item)} ${item.createdAt}`}
            />
          )}
        </td>
      ) : null}
      <td className="whitespace-nowrap px-5 py-3">
        <p className="font-medium">{dayHeading(dayKey(item.createdAt))}</p>
        <p className="mt-0.5 text-xs tabular text-muted-foreground" title={item.createdAt}>
          {time || item.createdAt}
        </p>
      </td>
      <td className="max-w-56 px-5 py-3">
        <p className="truncate font-semibold tracking-tight">{item.customer || paymentMode(item)}</p>
        {item.detail ? (
          <p className="mt-0.5 truncate text-xs text-muted-foreground" title={item.detail}>
            {item.detail}
          </p>
        ) : null}
      </td>
      <td className="whitespace-nowrap px-5 py-3">
        <span className="inline-flex items-center gap-1.5 text-muted-foreground">
          <Icon
            className={cn("h-3.5 w-3.5", dead ? "text-destructive" : credit ? "text-success" : "text-warning")}
            aria-hidden="true"
          />
          <span className="text-foreground">{paymentMode(item)}</span>
        </span>
      </td>
      <td className="whitespace-nowrap px-5 py-3">
        <MetaChip>{item.service}</MetaChip>
      </td>
      <td className="max-w-40 px-5 py-3">
        {item.reference ? (
          <span
            className="inline-flex max-w-full items-center truncate rounded-md border border-dashed border-border px-1.5 py-0.5 font-mono text-[10px] text-foreground/75"
            title={item.reference}
          >
            {item.reference}
          </span>
        ) : (
          <span className="text-muted-foreground">—</span>
        )}
      </td>
      <td className="whitespace-nowrap px-5 py-3">
        <StatusBadge tone={statusTone(item.status)}>{statusLabel(item.status)}</StatusBadge>
      </td>
      <td className="whitespace-nowrap px-5 py-3 text-right">
        <span
          className={cn(
            "font-semibold tabular tracking-tight",
            dead ? "text-destructive line-through decoration-destructive/40" : credit ? "text-success" : "text-warning",
          )}
        >
          {credit ? "+" : "−"}
          {money(item.amount)}
        </span>
      </td>
    </tr>
  );
}

function TransactionSkeletonRows() {
  return (
    <>
      {Array.from({ length: 6 }, (_, index) => (
        <tr key={index} aria-hidden="true">
          <td className="px-5 py-3.5">
            <div className="skeleton h-4 w-24" />
            <div className="skeleton mt-1.5 h-3 w-10" />
          </td>
          <td className="px-5 py-3.5">
            <div className="skeleton h-4 w-36" />
            <div className="skeleton mt-1.5 h-3 w-24" />
          </td>
          <td className="px-5 py-3.5">
            <div className="skeleton h-4 w-16" />
          </td>
          <td className="px-5 py-3.5">
            <div className="skeleton h-4 w-14 rounded-md" />
          </td>
          <td className="px-5 py-3.5">
            <div className="skeleton h-4 w-24 rounded-md" />
          </td>
          <td className="px-5 py-3.5">
            <div className="skeleton h-5 w-16 rounded-full" />
          </td>
          <td className="px-5 py-3.5 text-right">
            <div className="skeleton ml-auto h-4 w-16" />
          </td>
        </tr>
      ))}
    </>
  );
}

export function BillingsPage() {
  const { user } = useAuth();
  usePageMeta("Billings — ISP CENTRIC", "Every transaction on this account, filtered by service and date.");
  const accountNumber = user?.clientCode ?? "";

  const [report, setReport] = useState<TransactionReport | null>(null);
  const [message, setMessage] = useState("");
  const [notice, setNotice] = useState("");
  const [service, setService] = useState<ServiceFilter>("all");
  const [mode, setMode] = useState<PeriodMode>("all");
  const [day, setDay] = useState(localDay());
  const [month, setMonth] = useState(localDay().slice(0, 7));
  const [year, setYear] = useState(String(new Date().getFullYear()));
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [selecting, setSelecting] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [resetPanel, setResetPanel] = useState<"all" | "selected" | null>(null);
  const [pendingReset, setPendingReset] = useState<PendingReset | null>(null);
  const [resetBusy, setResetBusy] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [minStk, setMinStk] = useState("0");
  const [settingsBusy, setSettingsBusy] = useState(false);
  const [settingsError, setSettingsError] = useState("");

  const range = useMemo(() => {
    if (mode === "day") return day ? { from: day, to: day } : { from: "", to: "" };
    if (mode === "month") return monthRange(month) ?? { from: "", to: "" };
    if (mode === "year") return /^\d{4}$/.test(year) ? { from: `${year}-01-01`, to: `${year}-12-31` } : { from: "", to: "" };
    if (mode === "period") return { from, to };
    return { from: "", to: "" };
  }, [mode, day, month, year, from, to]);

  function load() {
    const params = new URLSearchParams();
    params.set("service", service);
    if (range.from) params.set("from", range.from);
    if (range.to) params.set("to", range.to);
    apiRequest<TransactionReport>(`/api/billings/transactions?${params.toString()}`)
      .then((body) => {
        setReport(body);
        setMessage("");
      })
      .catch((error: unknown) => {
        setMessage(error instanceof Error ? error.message : "Transactions could not be loaded.");
      });
  }

  function loadPendingReset() {
    apiRequest<{ reset: PendingReset | null }>("/api/billings/reset")
      .then((body) => setPendingReset(body.reset))
      .catch(() => {});
  }

  useEffect(() => {
    loadPendingReset();
  }, []);

  useEffect(() => {
    load();
    setSelected(new Set());
  }, [service, range]);

  function toggleSelected(id: string, next: boolean) {
    setSelected((current) => {
      const copy = new Set(current);
      if (next) copy.add(id);
      else copy.delete(id);
      return copy;
    });
  }

  function setAllFiltered(next: boolean) {
    setSelected(next ? new Set(transactions.map((item) => item.id)) : new Set());
  }

  function stopSelecting() {
    setSelecting(false);
    setSelected(new Set());
  }

  async function requestReset(scope: "all" | "selected") {
    if (resetBusy) return;
    setResetBusy(true);
    setMessage("");
    setNotice("");
    try {
      const body = await apiRequest<ResetResponse>("/api/billings/reset", {
        method: "POST",
        body: JSON.stringify(
          scope === "all" ? { mode: "all" } : { mode: "selected", ids: Array.from(selected) },
        ),
      });
      setPendingReset({
        mode: body.mode,
        count: body.count,
        email: body.email,
        requester: "",
        expiresAt: body.expiresAt,
        requestedAt: null,
      });
      setResetPanel(null);
      setNotice(body.message);
      stopSelecting();
      load();
    } catch (cause) {
      setMessage(cause instanceof Error ? cause.message : "The reset request could not be sent.");
    } finally {
      setResetBusy(false);
    }
  }

  function openClientSettings() {
    setSettingsOpen(true);
    setSettingsError("");
    apiRequest<{ settings: { minStkAmount: string } }>("/api/billings/client-settings")
      .then((body) => setMinStk(body.settings?.minStkAmount ?? "0"))
      .catch((error: unknown) => {
        setSettingsError(error instanceof Error ? error.message : "Client settings could not be loaded.");
      });
  }

  async function saveClientSettings() {
    if (settingsBusy) return;
    setSettingsBusy(true);
    setSettingsError("");
    try {
      const body = await apiRequest<{ settings: { minStkAmount: string } }>("/api/billings/client-settings", {
        method: "POST",
        body: JSON.stringify({ minStkAmount: minStk }),
      });
      setMinStk(body.settings?.minStkAmount ?? "0");
      setSettingsOpen(false);
      const floor = Number(body.settings?.minStkAmount ?? 0);
      setNotice(
        floor > 0
          ? `Client payments through the pay link and recharge page now start at ${money(floor)}.`
          : "Client payments no longer have a minimum amount.",
      );
    } catch (cause) {
      setSettingsError(cause instanceof Error ? cause.message : "The setting could not be saved.");
    } finally {
      setSettingsBusy(false);
    }
  }

  async function cancelReset() {
    if (resetBusy) return;
    setResetBusy(true);
    setMessage("");
    try {
      await apiRequest("/api/billings/reset/cancel", { method: "POST", body: "{}" });
      setPendingReset(null);
      setNotice("The pending reset was cancelled — no transactions were deleted.");
    } catch (cause) {
      setMessage(cause instanceof Error ? cause.message : "The reset could not be cancelled.");
    } finally {
      setResetBusy(false);
    }
  }

  const transactions = report?.transactions ?? [];
  const outstandingDue = report ? Number(report.outstanding) > 0 : false;
  const accountClear = report ? Number(report.outstanding) <= 0 : false;

  const reportMonths = useMemo(() => {
    const endKey = range.to ? range.to.slice(0, 7) : localDay().slice(0, 7);
    let startKey = range.from ? range.from.slice(0, 7) : "";
    if (!startKey) {
      const dataKeys = transactions
        .map((item) => monthKey(item.createdAt))
        .filter((key) => /^\d{4}-\d{2}$/.test(key))
        .sort();
      startKey = dataKeys[0] ?? "";
    }
    if (!startKey || !/^\d{4}-\d{2}$/.test(endKey)) return [];
    return eachMonth(startKey, endKey).slice(-6);
  }, [range, transactions]);

  const clientReport = useMemo(() => {
    const visible = new Set(reportMonths);
    const rows = new Map<string, ClientReportRow>();
    for (const item of transactions) {
      if (!isCredit(item)) continue;
      const key2 = monthKey(item.createdAt);
      if (!visible.has(key2)) continue;
      const customer = item.customer || paymentMode(item);
      const contact = item.contact || "";
      const key = `${customer}|${contact}`;
      let row = rows.get(key);
      if (!row) {
        row = { key, customer, contact, cells: new Map(), total: 0 };
        rows.set(key, row);
      }
      let cell = row.cells.get(key2);
      if (!cell) {
        cell = { amount: 0, methods: [], count: 0 };
        row.cells.set(key2, cell);
      }
      const amount = Number(item.amount);
      if (Number.isFinite(amount)) {
        cell.amount += amount;
        row.total += amount;
      }
      const method = paymentMode(item);
      if (!cell.methods.includes(method)) cell.methods.push(method);
      cell.count += 1;
    }
    return Array.from(rows.values()).sort(
      (a, b) => a.customer.localeCompare(b.customer) || a.contact.localeCompare(b.contact),
    );
  }, [transactions, reportMonths]);

  const monthTotals = useMemo(() => {
    const totals = new Map<string, number>();
    for (const row of clientReport) {
      for (const [key, cell] of row.cells) {
        totals.set(key, (totals.get(key) ?? 0) + cell.amount);
      }
    }
    return totals;
  }, [clientReport]);

  const reportTotal = useMemo(() => clientReport.reduce((sum, row) => sum + row.total, 0), [clientReport]);

  const periodLabel = useMemo(() => {
    if (mode === "day") return day || "Day";
    if (mode === "month") return month || "Month";
    if (mode === "year") return year || "Year";
    if (mode === "period") {
      if (from && to) return `${from} → ${to}`;
      if (from) return `From ${from}`;
      if (to) return `Until ${to}`;
      return "Custom period";
    }
    return "All time";
  }, [mode, day, month, year, from, to]);

  const collectedTotal = report ? Number(report.collected) : 0;
  const outstandingTotal = report ? Number(report.outstanding) : 0;
  const collectedShare =
    report && collectedTotal + outstandingTotal > 0 ? collectedTotal / (collectedTotal + outstandingTotal) : null;

  return (
    <div className="page-shell py-6 sm:py-8">
      <div className="page-header">
        <div className="page-header-text">
          <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">Billings</h1>
          <p className="mt-1 text-sm leading-6 text-muted-foreground">
            Account statement for payments, invoices, and hotspot sales.
          </p>
        </div>
        <div className="page-header-actions">
          <SecondaryButton type="button" onClick={openClientSettings}>
            <Settings className="h-4 w-4" aria-hidden="true" />
            Client settings
          </SecondaryButton>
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

      {pendingReset ? (
        <div className="notice mt-4 flex flex-wrap items-center gap-3" role="status">
          <MailCheck className="h-4 w-4 shrink-0 text-warning" aria-hidden="true" />
          <p className="min-w-0 flex-1 text-sm leading-6">
            Reset pending — a confirmation email was sent to <strong>{pendingReset.email}</strong>
            {pendingReset.mode === "all"
              ? " to erase every transaction"
              : ` to erase ${pendingReset.count} selected transaction${pendingReset.count === 1 ? "" : "s"}`}
            {pendingReset.expiresAt ? `, expiring ${pendingReset.expiresAt}` : ""}. Nothing is deleted until the
            link in that email is confirmed.
          </p>
          <GhostButton
            className="min-h-9 px-3 text-xs"
            disabled={resetBusy}
            aria-busy={resetBusy}
            onClick={() => void cancelReset()}
          >
            Cancel request
          </GhostButton>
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
                <Wallet className="h-3.5 w-3.5" aria-hidden="true" />
                Account balance
              </span>
              <span className="inline-flex items-center gap-1.5 rounded-full border border-white/10 bg-black/20 px-2.5 py-1 text-[11px] font-medium text-white/70">
                <CalendarRange className="h-3.5 w-3.5" aria-hidden="true" />
                {periodLabel}
              </span>
              {accountNumber ? (
                <span className="rounded-full border border-white/10 bg-black/20 px-2.5 py-1 font-mono text-[11px] tracking-[0.16em] text-white/70">
                  {accountNumber}
                </span>
              ) : null}
              {report ? (
                <span
                  className={cn(
                    "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-semibold",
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

            <p className="mt-5 text-xs font-semibold uppercase tracking-[0.18em] text-white/50">Outstanding</p>
            <p className="mt-1.5 text-4xl font-semibold tracking-tight tabular sm:text-5xl">
              {report ? money(report.outstanding) : "…"}
            </p>
            <p className="mt-2 max-w-md text-sm leading-6 text-white/60">
              {report
                ? outstandingDue
                  ? "Amount still awaiting payment on this account."
                  : "Nothing owed for the selected period."
                : "Loading the latest account position…"}
            </p>

            {report && collectedShare !== null ? (
              <div className="mt-5 max-w-md">
                <div className="flex items-center justify-between text-[11px] font-medium text-white/55">
                  <span>{money(report.collected)} collected</span>
                  <span>{Math.round(collectedShare * 100)}%</span>
                </div>
                <div
                  className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-white/10"
                  role="img"
                  aria-label={`${Math.round(collectedShare * 100)}% of billed amount collected`}
                >
                  <div
                    className="h-full rounded-full bg-gradient-to-r from-emerald-400 to-emerald-300 transition-[width] duration-slow ease-out"
                    style={{ width: `${Math.max(collectedShare * 100, 2)}%` }}
                  />
                </div>
              </div>
            ) : null}
          </div>

          <div className="grid grid-cols-3 gap-2 sm:gap-3">
            <MetricChip icon={Banknote} label="Collected" value={report ? money(report.collected) : "…"} tone="success" />
            <MetricChip icon={ListOrdered} label="Activity" value={report ? String(report.total) : "…"} />
            <MetricChip
              icon={accountClear ? CircleCheck : CircleAlert}
              label="Status"
              value={report ? (accountClear ? "Clear" : "Due") : "…"}
              tone={report ? (accountClear ? "success" : "danger") : "neutral"}
            />
          </div>
        </div>
      </section>

      <section className="card mt-4 overflow-hidden" style={{ animation: "port-rise 420ms var(--ease-out) both" }}>
        <div className="flex flex-wrap items-center gap-2.5 border-b border-border bg-surface-muted/40 px-4 py-3 sm:px-5">
          <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary" aria-hidden="true">
            <Filter className="h-3.5 w-3.5" />
          </span>
          <h2 className="text-sm font-semibold">Statement filters</h2>
          <p className="ml-auto inline-flex items-center gap-1.5 text-xs text-muted-foreground">
            <CalendarRange className="h-3.5 w-3.5" aria-hidden="true" />
            <span className="tabular">{periodLabel}</span>
            {service !== "all" ? <span className="uppercase">· {service}</span> : null}
          </p>
        </div>
        <form
          className="grid grid-cols-1 gap-x-5 gap-y-4 px-4 py-4 sm:grid-cols-2 sm:px-5 lg:grid-cols-4 lg:items-end"
          onSubmit={(event) => event.preventDefault()}
        >
          <FilterSelect
            id="billing-service"
            label="Service"
            icon={Layers}
            value={service}
            options={serviceFilters}
            onChange={setService}
          />
          <FilterSelect
            id="billing-period"
            label="Period"
            icon={CalendarRange}
            value={mode}
            options={periodFilters}
            onChange={setMode}
          />

          {mode === "day" ? (
            <label className="grid gap-1.5 text-xs font-medium text-muted-foreground">
              Day
              <input
                type="date"
                className="field h-10 min-h-10 w-full py-0 text-sm"
                value={day}
                onChange={(event) => setDay(event.target.value)}
              />
            </label>
          ) : null}
          {mode === "month" ? (
            <label className="grid gap-1.5 text-xs font-medium text-muted-foreground">
              Month
              <input
                type="month"
                className="field h-10 min-h-10 w-full py-0 text-sm"
                value={month}
                onChange={(event) => setMonth(event.target.value)}
              />
            </label>
          ) : null}
          {mode === "year" ? (
            <label className="grid gap-1.5 text-xs font-medium text-muted-foreground">
              Year
              <input
                type="number"
                className="field h-10 min-h-10 w-full py-0 text-sm"
                min={2000}
                max={2100}
                inputMode="numeric"
                value={year}
                onChange={(event) => setYear(event.target.value)}
              />
            </label>
          ) : null}
          {mode === "period" ? (
            <>
              <label className="grid gap-1.5 text-xs font-medium text-muted-foreground">
                From
                <input
                  type="date"
                  className="field h-10 min-h-10 w-full py-0 text-sm"
                  value={from}
                  onChange={(event) => setFrom(event.target.value)}
                />
              </label>
              <label className="grid gap-1.5 text-xs font-medium text-muted-foreground">
                To
                <input
                  type="date"
                  className="field h-10 min-h-10 w-full py-0 text-sm"
                  value={to}
                  onChange={(event) => setTo(event.target.value)}
                />
              </label>
            </>
          ) : null}
        </form>
      </section>

      <section
        className="card mt-4 overflow-hidden"
        style={{ animation: "port-rise 480ms var(--ease-out) 40ms both" }}
      >
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-border bg-surface-muted/40 px-4 py-3 sm:px-5">
          <span
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary"
            aria-hidden="true"
          >
            <CalendarRange className="h-4 w-4" />
          </span>
          <div className="min-w-0">
            <h2 className="text-sm font-semibold">Client report by month</h2>
            <p className="text-[11px] text-muted-foreground">
              Payments collected per client over the last 6 months
              {report ? ` · ${clientReport.length} client${clientReport.length === 1 ? "" : "s"}` : ""}
            </p>
          </div>
          <p className="ml-auto inline-flex items-center gap-1.5 text-xs text-muted-foreground">
            <Banknote className="h-3.5 w-3.5" aria-hidden="true" />
            <span className="tabular">{report ? money(reportTotal) : "…"}</span>
          </p>
        </div>

        {report && clientReport.length === 0 ? (
          <div className="p-4 sm:p-5">
            <EmptyState
              icon={<Inbox className="h-5 w-5" />}
              title="No payments"
              description="No client payments match these filters. Try a different service or period."
            />
          </div>
        ) : !report && !message ? (
          <div className="overflow-x-auto">
            <table className="data-table min-w-[40rem]">
              <thead>
                <tr>
                  <th className="px-5 py-3 font-medium">Client</th>
                  <th className="px-5 py-3 text-right font-medium">Month</th>
                  <th className="px-5 py-3 text-right font-medium">Total</th>
                </tr>
              </thead>
              <tbody>
                {Array.from({ length: 5 }, (_, index) => (
                  <tr key={index} aria-hidden="true">
                    <td className="px-5 py-3.5">
                      <div className="skeleton h-4 w-36" />
                      <div className="skeleton mt-1.5 h-3 w-24" />
                    </td>
                    <td className="px-5 py-3.5 text-right">
                      <div className="skeleton ml-auto h-4 w-16" />
                    </td>
                    <td className="px-5 py-3.5 text-right">
                      <div className="skeleton ml-auto h-4 w-16" />
                    </td>
                  </tr>
                ))}
                <tr className="sr-only">
                  <td colSpan={3}>Loading the client report…</td>
                </tr>
              </tbody>
            </table>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="data-table">
              <thead>
                <tr>
                  <th className="sticky left-0 z-10 min-w-44 bg-surface px-5 py-3 font-medium">Client</th>
                  {reportMonths.map((key) => (
                    <th key={key} className="whitespace-nowrap px-5 py-3 text-right font-medium">
                      {monthLabel(key)}
                    </th>
                  ))}
                  <th className="whitespace-nowrap px-5 py-3 text-right font-medium">Total</th>
                </tr>
              </thead>
              <tbody>
                {clientReport.map((row) => (
                  <tr key={row.key}>
                    <td className="sticky left-0 z-10 max-w-56 bg-surface px-5 py-3">
                      <p className="truncate font-semibold tracking-tight" title={row.customer}>
                        {row.customer}
                      </p>
                      {row.contact ? (
                        <p className="mt-0.5 truncate text-xs text-muted-foreground" title={row.contact}>
                          {row.contact}
                        </p>
                      ) : null}
                    </td>
                    {reportMonths.map((key) => {
                      const cell = row.cells.get(key);
                      return (
                        <td key={key} className="whitespace-nowrap px-5 py-3 text-right align-top">
                          {cell ? (
                            <div title={`${cell.count} payment${cell.count === 1 ? "" : "s"}`}>
                              <p className="font-semibold tabular tracking-tight text-success">
                                {money(cell.amount)}
                              </p>
                              <p className="mt-0.5 text-[10px] font-semibold uppercase tracking-[0.08em] text-muted-foreground">
                                {cell.methods.join(" · ")}
                              </p>
                            </div>
                          ) : (
                            <span className="text-muted-foreground">—</span>
                          )}
                        </td>
                      );
                    })}
                    <td className="whitespace-nowrap px-5 py-3 text-right align-top">
                      <span className="font-semibold tabular tracking-tight">{money(row.total)}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
              <tfoot>
                <tr>
                  <td className="sticky left-0 z-10 bg-surface px-5 py-3 text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground">
                    Total collected
                  </td>
                  {reportMonths.map((key) => (
                    <td key={key} className="whitespace-nowrap px-5 py-3 text-right font-semibold tabular">
                      {monthTotals.get(key) ? money(monthTotals.get(key) as number) : "—"}
                    </td>
                  ))}
                  <td className="whitespace-nowrap px-5 py-3 text-right font-semibold tabular">
                    {money(reportTotal)}
                  </td>
                </tr>
              </tfoot>
            </table>
          </div>
        )}
      </section>

      <section className="mt-6" style={{ animation: "port-rise 480ms var(--ease-out) 60ms both" }}>
        {resetPanel ? (
          <div className="panel mb-3 border-destructive-border/60 p-4 sm:p-5" role="alertdialog" aria-label="Reset transactions">
            <div className="flex items-start gap-3">
              <span
                className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-destructive/10 text-destructive"
                aria-hidden="true"
              >
                <TriangleAlert className="h-5 w-5" />
              </span>
              <div className="min-w-0 flex-1">
                <h3 className="text-sm font-semibold">
                  {resetPanel === "all"
                    ? "Reset every transaction"
                    : `Reset ${selected.size} selected transaction${selected.size === 1 ? "" : "s"}`}
                </h3>
                <p className="mt-1 text-xs leading-5 text-muted-foreground">
                  {resetPanel === "all"
                    ? "Every payment, invoice, M-Pesa request, and hotspot sale on this account is permanently deleted. Pooled gateway collections are kept — they are company settlement records."
                    : "The selected records are permanently deleted — a payment linked to an invoice removes both. Pooled gateway collections are kept — they are company settlement records."}{" "}
                  A confirmation link is emailed to the ISP account email. Nothing is deleted until that link is
                  confirmed.
                </p>
                <div className="mt-3 flex flex-wrap gap-2">
                  <DestructiveButton
                    disabled={resetBusy}
                    aria-busy={resetBusy}
                    onClick={() => void requestReset(resetPanel)}
                  >
                    {resetBusy ? "Sending…" : "Send confirmation email"}
                  </DestructiveButton>
                  <SecondaryButton disabled={resetBusy} onClick={() => setResetPanel(null)}>
                    Keep records
                  </SecondaryButton>
                </div>
              </div>
            </div>
          </div>
        ) : null}

        <div className="card overflow-hidden">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-border bg-surface-muted/40 px-4 py-3 sm:px-5">
            <span
              className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary"
              aria-hidden="true"
            >
              <ReceiptText className="h-4 w-4" />
            </span>
            <div className="min-w-0">
              <h2 className="text-sm font-semibold">Activity</h2>
              <p className="text-[11px] text-muted-foreground">
                Newest first
                {report ? ` · ${report.total} transaction${report.total === 1 ? "" : "s"}` : ""}
              </p>
            </div>
            <div className="ml-auto flex flex-wrap items-center gap-1.5">
              {!selecting ? (
                <>
                  <GhostButton
                    className="min-h-8 px-2.5 text-xs"
                    disabled={!transactions.length}
                    onClick={() => setSelecting(true)}
                  >
                    <ListChecks className="h-3.5 w-3.5" aria-hidden="true" />
                    Select
                  </GhostButton>
                  <DestructiveButton
                    className="min-h-8 px-2.5 text-xs"
                    disabled={!transactions.length || Boolean(pendingReset)}
                    onClick={() => setResetPanel("all")}
                  >
                    <Eraser className="h-3.5 w-3.5" aria-hidden="true" />
                    Reset all…
                  </DestructiveButton>
                </>
              ) : (
                <>
                  <span className="mr-1 text-xs font-semibold tabular-nums text-muted-foreground">
                    {selected.size} selected
                  </span>
                  <GhostButton className="min-h-8 px-2.5 text-xs" onClick={() => setAllFiltered(true)}>
                    All
                  </GhostButton>
                  <GhostButton className="min-h-8 px-2.5 text-xs" onClick={() => setAllFiltered(false)}>
                    None
                  </GhostButton>
                  <DestructiveButton
                    className="min-h-8 px-2.5 text-xs"
                    disabled={!selected.size || Boolean(pendingReset)}
                    onClick={() => setResetPanel("selected")}
                  >
                    <Eraser className="h-3.5 w-3.5" aria-hidden="true" />
                    Reset…
                  </DestructiveButton>
                  <SecondaryButton className="min-h-8 px-2.5 text-xs" onClick={stopSelecting}>
                    <X className="h-3.5 w-3.5" aria-hidden="true" />
                    Done
                  </SecondaryButton>
                </>
              )}
            </div>
          </div>

          {report && transactions.length === 0 ? (
            <div className="p-4 sm:p-5">
              <EmptyState
                icon={<Inbox className="h-5 w-5" />}
                title="No transactions"
                description="No transactions match these filters. Try a different service or period."
              />
            </div>
          ) : !report && !message ? (
            <div className="overflow-x-auto">
              <table className="data-table min-w-[62rem]">
                <thead>
                  <tr>
                    {selecting ? <th className="w-10 px-4 py-3" aria-label="Select" /> : null}
                    <th className="px-5 py-3 font-medium">Date</th>
                    <th className="px-5 py-3 font-medium">Customer</th>
                    <th className="px-5 py-3 font-medium">Method</th>
                    <th className="px-5 py-3 font-medium">Service</th>
                    <th className="px-5 py-3 font-medium">Reference</th>
                    <th className="px-5 py-3 font-medium">Status</th>
                    <th className="px-5 py-3 text-right font-medium">Amount</th>
                  </tr>
                </thead>
                <tbody>
                  <TransactionSkeletonRows />
                  <tr className="sr-only">
                    <td colSpan={selecting ? 8 : 7}>Loading transactions…</td>
                  </tr>
                </tbody>
              </table>
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="data-table min-w-[62rem]">
                <thead>
                  <tr>
                    {selecting ? <th className="w-10 px-4 py-3" aria-label="Select" /> : null}
                    <th className="px-5 py-3 font-medium">Date</th>
                    <th className="px-5 py-3 font-medium">Customer</th>
                    <th className="px-5 py-3 font-medium">Method</th>
                    <th className="px-5 py-3 font-medium">Service</th>
                    <th className="px-5 py-3 font-medium">Reference</th>
                    <th className="px-5 py-3 font-medium">Status</th>
                    <th className="px-5 py-3 text-right font-medium">Amount</th>
                  </tr>
                </thead>
                <tbody>
                  {transactions.map((item) => (
                    <TransactionRow
                      key={item.id}
                      item={item}
                      selecting={selecting}
                      checked={selected.has(item.id)}
                      onToggle={toggleSelected}
                    />
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>

      {outstandingDue ? (
        <p className="mt-4 flex items-start gap-2 text-xs text-muted-foreground" role="status">
          <CircleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warning" aria-hidden="true" />
          Outstanding balances stay visible until matching payments clear them on this statement.
        </p>
      ) : null}

      <Dialog.Root open={settingsOpen} onOpenChange={(next) => { if (!next && !settingsBusy) setSettingsOpen(false); }}>
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content className="dialog-content">
            <div className="flex items-start gap-3.5">
              <span
                className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-primary/10 text-primary"
                aria-hidden="true"
              >
                <Settings className="h-5 w-5" />
              </span>
              <div className="min-w-0">
                <Dialog.Title className="text-base font-semibold tracking-tight text-foreground">
                  Client settings
                </Dialog.Title>
                <Dialog.Description className="mt-1 text-sm leading-6 text-muted-foreground">
                  Rules for the payment page clients open from their pay link and the Wi-Fi recharge page.
                </Dialog.Description>
              </div>
            </div>
            <form
              className="grid gap-4"
              onSubmit={(event) => {
                event.preventDefault();
                void saveClientSettings();
              }}
              noValidate
            >
              <label className="grid gap-1.5 text-sm font-medium">
                Minimum M-Pesa payment (KSh)
                <input
                  type="number"
                  className="field"
                  min={0}
                  step="0.01"
                  inputMode="decimal"
                  value={minStk}
                  onChange={(event) => setMinStk(event.target.value)}
                />
                <span className="text-xs font-normal text-muted-foreground">
                  Clients cannot send an STK push below this amount on their payment page. Set 0 for no minimum.
                </span>
              </label>
              {settingsError ? (
                <p className="notice" role="alert">
                  {settingsError}
                </p>
              ) : null}
              <div className="flex items-center justify-end gap-2">
                <GhostButton
                  type="button"
                  disabled={settingsBusy}
                  onClick={() => setSettingsOpen(false)}
                >
                  Cancel
                </GhostButton>
                <PrimaryButton type="submit" disabled={settingsBusy} aria-busy={settingsBusy}>
                  Save settings
                </PrimaryButton>
              </div>
            </form>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  );
}
