import {
  Banknote,
  CalendarRange,
  FileDown,
  Inbox,
  ReceiptText,
  Share2,
} from "lucide-react";
import * as Dialog from "@radix-ui/react-dialog";
import { jsPDF } from "jspdf";
import autoTable from "jspdf-autotable";
import { useMemo, useState } from "react";
import { GhostButton, SecondaryButton } from "@/components/ui/Buttons";
import { EmptyState } from "@/components/ui/EmptyState";
import { StatusBadge, type StatusTone } from "@/components/ui/StatusBadge";
import { cn } from "@/lib/cn";

export type BillingTransaction = {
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
  coversFrom?: string | null;
  coversTo?: string | null;
};

export type BillingTransactionReport = {
  transactions: BillingTransaction[];
  total: number;
  collected: string;
  outstanding: string;
};

type ClientMonthCell = {
  amount: number;
  methods: string[];
  count: number;
  items: BillingTransaction[];
};

type ClientReportRow = {
  key: string;
  customer: string;
  contact: string;
  cells: Map<string, ClientMonthCell>;
  total: number;
};

function paymentMode(item: BillingTransaction): string {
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

function isCredit(item: BillingTransaction) {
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

function monthKey(createdAt: string) {
  return dayKey(createdAt).slice(0, 7);
}

export function monthLabel(key: string) {
  const parsed = new Date(`${key}-15T12:00:00`);
  if (Number.isNaN(parsed.getTime())) return key;
  return parsed.toLocaleDateString("en-KE", { month: "short", year: "numeric" });
}

export function shortMonthLabel(key: string) {
  const parsed = new Date(`${key}-15T12:00:00`);
  if (Number.isNaN(parsed.getTime())) return key;
  return parsed.toLocaleDateString("en-KE", { month: "short" });
}

/** Credit totals per month key for the given visible window. */
export function creditMonthTotals(transactions: BillingTransaction[], months: string[]) {
  const visible = new Set(months);
  const totals = new Map<string, number>();
  for (const item of transactions) {
    if (!isCredit(item)) continue;
    const key = monthKey(item.createdAt);
    if (!visible.has(key)) continue;
    const amount = Number(item.amount);
    if (Number.isFinite(amount)) totals.set(key, (totals.get(key) ?? 0) + amount);
  }
  return totals;
}

function monthRange(value: string) {
  const [year, month] = value.split("-").map(Number);
  if (!year || !month) return null;
  const last = String(new Date(year, month, 0).getDate()).padStart(2, "0");
  return { from: `${value}-01`, to: `${value}-${last}` };
}

function shortDay(value: string) {
  const day = value.slice(0, 10);
  const parsed = new Date(`${day}T12:00:00`);
  if (Number.isNaN(parsed.getTime())) return day;
  return parsed.toLocaleDateString("en-KE", { day: "numeric", month: "short", year: "numeric" });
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

/** The `count` calendar months ending at the current month, oldest first. */
export function trailingMonths(count: number) {
  const endKey = localDay().slice(0, 7);
  const [year, month] = endKey.split("-").map(Number);
  const start = new Date(year, month - count, 1);
  const startKey = `${start.getFullYear()}-${String(start.getMonth() + 1).padStart(2, "0")}`;
  return eachMonth(startKey, endKey);
}

const pdfBrand: [number, number, number] = [79, 70, 229];
const pdfInk: [number, number, number] = [30, 27, 75];
const pdfMuted: [number, number, number] = [100, 116, 139];

function clientReportFileName(months: string[]) {
  if (!months.length) return "client-payments.pdf";
  return `client-payments-${months[0]}-to-${months[months.length - 1]}.pdf`;
}

function buildClientReportPdf({
  accountCode,
  service,
  period,
  months,
  rows,
  totals,
  grandTotal,
}: {
  accountCode: string;
  service: string;
  period: string;
  months: string[];
  rows: ClientReportRow[];
  totals: Map<string, number>;
  grandTotal: number;
}) {
  const doc = new jsPDF({ orientation: "landscape", unit: "pt", format: "a4" });
  const pageW = doc.internal.pageSize.getWidth();
  const pageH = doc.internal.pageSize.getHeight();
  const margin = 36;

  /* header band */
  doc.setFillColor(...pdfInk);
  doc.rect(0, 0, pageW, 92, "F");
  doc.setFillColor(...pdfBrand);
  doc.rect(0, 92, pageW, 3, "F");

  doc.setFont("helvetica", "bold");
  doc.setFontSize(19);
  doc.setTextColor(255, 255, 255);
  doc.text("ISP CENTRIC", margin, 38);
  doc.setFont("helvetica", "normal");
  doc.setFontSize(9.5);
  doc.setTextColor(199, 218, 254);
  doc.text("Client payments report · last 6 months", margin, 55);
  doc.text(`${service} service · ${period}`, margin, 69);

  doc.setFontSize(9);
  if (accountCode) {
    doc.setTextColor(255, 255, 255);
    doc.setFont("helvetica", "bold");
    doc.text(`Account ${accountCode}`, pageW - margin, 38, { align: "right" });
    doc.setFont("helvetica", "normal");
  }
  doc.setTextColor(199, 218, 254);
  doc.text(`Generated ${new Date().toLocaleString("en-KE")}`, pageW - margin, 54, { align: "right" });

  /* summary cards */
  const paymentCount = rows.reduce(
    (sum, row) => sum + Array.from(row.cells.values()).reduce((n, cell) => n + cell.count, 0),
    0,
  );
  const best = months.map((key) => ({ key, total: totals.get(key) ?? 0 })).sort((a, b) => b.total - a.total)[0];
  const stats = [
    { label: "Total collected", value: money(grandTotal) },
    { label: "Clients paid", value: String(rows.length) },
    { label: "Payments", value: String(paymentCount) },
    { label: "Best month", value: best && best.total > 0 ? `${monthLabel(best.key)} · ${money(best.total)}` : "—" },
  ];
  const gap = 10;
  const cardW = (pageW - margin * 2 - gap * (stats.length - 1)) / stats.length;
  const cardY = 110;
  const cardH = 50;
  stats.forEach((stat, index) => {
    const x = margin + index * (cardW + gap);
    doc.setFillColor(245, 247, 255);
    doc.setDrawColor(224, 231, 255);
    doc.roundedRect(x, cardY, cardW, cardH, 6, 6, "FD");
    doc.setFont("helvetica", "normal");
    doc.setFontSize(7.5);
    doc.setTextColor(...pdfMuted);
    doc.text(stat.label.toUpperCase(), x + 10, cardY + 15);
    doc.setFont("helvetica", "bold");
    doc.setFontSize(13);
    doc.setTextColor(...pdfInk);
    doc.text(stat.value, x + 10, cardY + 33, { maxWidth: cardW - 16 });
  });

  /* matrix */
  autoTable(doc, {
    startY: cardY + cardH + 18,
    head: [["Client", ...months.map(monthLabel), "Total"]],
    body: rows.map((row) => [
      row.customer + (row.contact ? `\n${row.contact}` : ""),
      ...months.map((key) => {
        const cell = row.cells.get(key);
        return cell ? money(cell.amount) : "—";
      }),
      money(row.total),
    ]),
    foot: [
      [
        "Total collected",
        ...months.map((key) => {
          const total = totals.get(key);
          return total ? money(total) : "—";
        }),
        money(grandTotal),
      ],
    ],
    styles: {
      font: "helvetica",
      fontSize: 8.5,
      cellPadding: 5,
      textColor: [30, 32, 48],
      lineColor: [226, 232, 240],
      lineWidth: 0.5,
      overflow: "linebreak",
    },
    headStyles: {
      fillColor: pdfBrand,
      textColor: [255, 255, 255],
      fontStyle: "bold",
      fontSize: 8.5,
    },
    footStyles: {
      fillColor: [238, 244, 255],
      textColor: pdfInk,
      fontStyle: "bold",
    },
    alternateRowStyles: { fillColor: [248, 250, 252] },
    columnStyles: {
      0: { cellWidth: 150 },
      [months.length + 1]: { halign: "right", fontStyle: "bold" },
    },
    didParseCell: (hook) => {
      if (hook.column.index > 0) hook.cell.styles.halign = "right";
      if (hook.section === "head" || hook.section === "foot") return;
      if (hook.cell.raw === "—") hook.cell.styles.textColor = [148, 163, 184];
    },
  });

  /* footer */
  const pages = doc.getNumberOfPages();
  for (let page = 1; page <= pages; page += 1) {
    doc.setPage(page);
    doc.setFont("helvetica", "normal");
    doc.setFontSize(8);
    doc.setTextColor(...pdfMuted);
    doc.text("ISP CENTRIC — client payments report", margin, pageH - 18);
    doc.text(`Page ${page} of ${pages}`, pageW - margin, pageH - 18, { align: "right" });
  }
  return doc;
}

export function ClientMonthReport({
  report,
  months,
  accountCode = "",
  service = "All",
  period = "Last 6 months",
  loading = false,
}: {
  report: BillingTransactionReport | null;
  months: string[];
  accountCode?: string;
  service?: string;
  period?: string;
  loading?: boolean;
}) {
  const [cellView, setCellView] = useState<{ row: ClientReportRow; month: string } | null>(null);
  const [shareNote, setShareNote] = useState("");

  const currentMonthKey = localDay().slice(0, 7);

  const clientReport = useMemo(() => {
    const visible = new Set(months);
    const rows = new Map<string, ClientReportRow>();
    for (const item of report?.transactions ?? []) {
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
        cell = { amount: 0, methods: [], count: 0, items: [] };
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
      cell.items.push(item);
    }
    return Array.from(rows.values()).sort(
      (a, b) => a.customer.localeCompare(b.customer) || a.contact.localeCompare(b.contact),
    );
  }, [report, months]);

  const monthTotals = useMemo(
    () => creditMonthTotals(report?.transactions ?? [], months),
    [report, months],
  );

  const reportTotal = useMemo(() => clientReport.reduce((sum, row) => sum + row.total, 0), [clientReport]);

  const maxCell = useMemo(() => {
    let max = 0;
    for (const row of clientReport) {
      for (const cell of row.cells.values()) {
        if (cell.amount > max) max = cell.amount;
      }
    }
    return max;
  }, [clientReport]);

  function buildReport() {
    return buildClientReportPdf({
      accountCode,
      service,
      period,
      months,
      rows: clientReport,
      totals: monthTotals,
      grandTotal: reportTotal,
    });
  }

  function downloadClientReport() {
    buildReport().save(clientReportFileName(months));
  }

  async function shareClientReport() {
    setShareNote("");
    const file = new File([buildReport().output("blob")], clientReportFileName(months), {
      type: "application/pdf",
    });
    const title = "Client payments report";
    const text = `Client payments by month · ${service} service · ${period}`;
    try {
      if (navigator.canShare?.({ files: [file] })) {
        await navigator.share({ files: [file], title, text });
        return;
      }
      if (navigator.share) {
        await navigator.share({ title, text, url: window.location.href });
        return;
      }
      await navigator.clipboard.writeText(window.location.href);
      setShareNote("Report link copied to the clipboard — share it anywhere.");
    } catch (error) {
      if ((error as Error)?.name !== "AbortError") {
        setShareNote("The report could not be shared.");
      }
    }
  }

  return (
    <section className="card overflow-hidden">
      <div className="h-1 w-full" style={{ background: "var(--gradient-brand)" }} aria-hidden="true" />
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-border bg-surface-muted/40 px-4 py-3 sm:px-5">
        <span
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-white shadow-glow-sm"
          style={{ background: "var(--gradient-brand)" }}
          aria-hidden="true"
        >
          <CalendarRange className="h-4 w-4" />
        </span>
        <div className="min-w-0">
          <h2 className="text-sm font-semibold">Client report by month</h2>
          <p className="text-[11px] text-muted-foreground">
            Payments collected per client over the last {months.length || 6} months
            {report ? ` · ${clientReport.length} client${clientReport.length === 1 ? "" : "s"}` : ""}
          </p>
        </div>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <p className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
            <Banknote className="h-3.5 w-3.5" aria-hidden="true" />
            <span className="tabular">{report ? money(reportTotal) : "…"}</span>
          </p>
          <GhostButton
            type="button"
            className="min-h-8 px-2.5 text-xs"
            disabled={!report}
            onClick={() => void shareClientReport()}
          >
            <Share2 className="h-3.5 w-3.5" aria-hidden="true" />
            Share
          </GhostButton>
          <SecondaryButton
            type="button"
            className="min-h-8 px-2.5 text-xs"
            disabled={!report}
            onClick={downloadClientReport}
          >
            <FileDown className="h-3.5 w-3.5" aria-hidden="true" />
            PDF
          </SecondaryButton>
        </div>
      </div>

      {shareNote ? (
        <p className="border-b border-border bg-surface-muted/30 px-4 py-2 text-xs text-muted-foreground sm:px-5" role="status">
          {shareNote}
        </p>
      ) : null}

      {report && clientReport.length === 0 ? (
        <div className="p-4 sm:p-5">
          <EmptyState
            icon={<Inbox className="h-5 w-5" />}
            title="No payments"
            description="No client payments in this period yet — rows appear as payments come in."
          />
        </div>
      ) : loading ? (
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
      ) : report ? (
        <div className="overflow-x-auto">
          <table className="data-table">
            <thead>
              <tr>
                <th className="sticky left-0 z-10 min-w-32 bg-surface px-2.5 py-3 font-medium sm:min-w-44 sm:px-5">
                  Client
                </th>
                {months.map((key) => {
                  const isNow = key === currentMonthKey;
                  return (
                    <th
                      key={key}
                      className={cn(
                        "whitespace-nowrap px-2.5 py-3 text-right font-medium sm:px-5",
                        isNow && "bg-primary/[0.05]",
                      )}
                    >
                      {monthLabel(key)}
                      {isNow ? (
                        <span className="ml-1.5 rounded bg-primary/10 px-1 py-px align-middle text-[9px] font-bold uppercase tracking-[0.08em] text-primary">
                          Now
                        </span>
                      ) : null}
                    </th>
                  );
                })}
                <th className="sticky right-0 z-10 whitespace-nowrap border-l border-border bg-surface px-2.5 py-3 text-right font-medium sm:px-5">
                  Total
                </th>
              </tr>
            </thead>
            <tbody>
              {clientReport.map((row) => (
                <tr key={row.key}>
                  <td className="sticky left-0 z-10 max-w-32 bg-surface px-2.5 py-3 sm:max-w-56 sm:px-5">
                    <p className="truncate text-xs font-semibold tracking-tight sm:text-sm" title={row.customer}>
                      {row.customer}
                    </p>
                    {row.contact ? (
                      <p className="mt-0.5 truncate text-[10px] text-muted-foreground sm:text-xs" title={row.contact}>
                        {row.contact}
                      </p>
                    ) : null}
                  </td>
                  {months.map((key) => {
                    const cell = row.cells.get(key);
                    const isNow = key === currentMonthKey;
                    const heat = cell && maxCell > 0 ? Math.min(cell.amount / maxCell, 1) : 0;
                    return (
                      <td
                        key={key}
                        className={cn(
                          "whitespace-nowrap px-2.5 py-3 text-right align-top sm:px-5",
                          isNow && "bg-primary/[0.05]",
                        )}
                        style={
                          cell
                            ? {
                                background: `rgb(var(--${isNow ? "primary" : "success"}-rgb) / ${(0.045 + heat * 0.12).toFixed(3)})`,
                              }
                            : undefined
                        }
                      >
                        {cell ? (
                          <button
                            type="button"
                            className="block w-full cursor-pointer rounded-md text-right transition duration-fast ease-out hover:bg-primary/[0.06] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                            title={`${cell.count} payment${cell.count === 1 ? "" : "s"} — view receipts`}
                            onClick={() => setCellView({ row, month: key })}
                          >
                            <p className="font-semibold tabular tracking-tight text-success underline decoration-success/30 underline-offset-4">
                              {money(cell.amount)}
                            </p>
                            <p className="mt-1 flex flex-wrap items-center justify-end gap-1">
                              {cell.methods.map((method) => (
                                <span
                                  key={method}
                                  className="rounded bg-surface-muted px-1 py-px text-[9px] font-bold uppercase tracking-[0.08em] text-muted-foreground"
                                >
                                  {method}
                                </span>
                              ))}
                              {cell.count > 1 ? (
                                <span className="rounded bg-primary/10 px-1 py-px text-[9px] font-bold text-primary">
                                  ×{cell.count}
                                </span>
                              ) : null}
                            </p>
                          </button>
                        ) : (
                          <span className="text-muted-foreground/60">—</span>
                        )}
                      </td>
                    );
                  })}
                  <td className="sticky right-0 z-10 whitespace-nowrap border-l border-border bg-surface px-2.5 py-3 text-right align-top sm:px-5">
                    <span className="font-semibold tabular tracking-tight">{money(row.total)}</span>
                  </td>
                </tr>
              ))}
            </tbody>
            <tfoot>
              <tr className="border-t-2 border-border">
                <td className="sticky left-0 z-10 bg-surface px-2.5 py-3 text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground sm:px-5">
                  Total collected
                </td>
                {months.map((key) => (
                  <td
                    key={key}
                    className={cn(
                      "whitespace-nowrap px-2.5 py-3 text-right font-semibold tabular sm:px-5",
                      key === currentMonthKey && "bg-primary/[0.05]",
                    )}
                  >
                    {monthTotals.get(key) ? money(monthTotals.get(key) as number) : "—"}
                  </td>
                ))}
                <td className="sticky right-0 z-10 whitespace-nowrap border-l border-border bg-surface px-2.5 py-3 text-right font-semibold tabular sm:px-5">
                  {money(reportTotal)}
                </td>
              </tr>
            </tfoot>
          </table>
        </div>
      ) : null}

      <Dialog.Root open={cellView !== null} onOpenChange={(next) => { if (!next) setCellView(null); }}>
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content className="dialog-content">
            {cellView ? (
              <>
                <div className="flex items-start gap-3.5">
                  <span
                    className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-success/10 text-success"
                    aria-hidden="true"
                  >
                    <ReceiptText className="h-5 w-5" />
                  </span>
                  <div className="min-w-0">
                    <Dialog.Title className="truncate text-base font-semibold tracking-tight text-foreground">
                      {cellView.row.customer}
                    </Dialog.Title>
                    <Dialog.Description className="mt-1 text-sm leading-6 text-muted-foreground">
                      {monthLabel(cellView.month)}
                      {(() => {
                        const span = monthRange(cellView.month);
                        return span ? ` · ${shortDay(span.from)} → ${shortDay(span.to)}` : "";
                      })()}
                      {cellView.row.contact ? ` · ${cellView.row.contact}` : ""}
                    </Dialog.Description>
                  </div>
                </div>
                <ul className="grid max-h-[46dvh] gap-2 overflow-y-auto">
                  {(cellView.row.cells.get(cellView.month)?.items ?? []).map((item) => (
                    <li
                      key={item.id}
                      className="grid gap-1.5 rounded-xl border border-border bg-surface px-3.5 py-3"
                    >
                      <div className="flex items-center justify-between gap-3">
                        <p className="min-w-0 truncate font-mono text-xs font-semibold text-foreground">
                          {item.reference || paymentMode(item)}
                        </p>
                        <StatusBadge tone={statusTone(item.status)}>{statusLabel(item.status)}</StatusBadge>
                      </div>
                      <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-muted-foreground">
                        <span>{item.createdAt}</span>
                        <span aria-hidden="true">·</span>
                        <span>{paymentMode(item)}</span>
                        {item.detail ? (
                          <>
                            <span aria-hidden="true">·</span>
                            <span className="min-w-0 truncate">{item.detail}</span>
                          </>
                        ) : null}
                      </div>
                      {item.coversFrom && item.coversTo ? (
                        <p className="flex items-center gap-1.5 text-[11px] font-medium text-primary">
                          <CalendarRange className="h-3 w-3 shrink-0" aria-hidden="true" />
                          Covers {shortDay(item.coversFrom)} → {shortDay(item.coversTo)}
                        </p>
                      ) : null}
                      <p className="text-right text-sm font-semibold tabular text-foreground">{money(item.amount)}</p>
                    </li>
                  ))}
                </ul>
                <div className="flex items-center justify-between border-t border-border pt-3 text-sm">
                  <p className="text-muted-foreground">
                    {(cellView.row.cells.get(cellView.month)?.count ?? 0)} payment
                    {(cellView.row.cells.get(cellView.month)?.count ?? 0) === 1 ? "" : "s"}
                  </p>
                  <p className="font-semibold tabular text-foreground">
                    {money(cellView.row.cells.get(cellView.month)?.amount ?? 0)}
                  </p>
                </div>
                <div className="flex items-center justify-end">
                  <SecondaryButton type="button" onClick={() => setCellView(null)}>
                    Close
                  </SecondaryButton>
                </div>
              </>
            ) : null}
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </section>
  );
}
