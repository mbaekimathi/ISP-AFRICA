import { CheckCircle2, Download, FileSpreadsheet, LifeBuoy, Wallet } from "lucide-react";
import { jsPDF } from "jspdf";
import autoTable from "jspdf-autotable";
import type { CSSProperties } from "react";
import { useEffect, useState } from "react";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { StatusBadge, type StatusTone } from "@/components/ui/StatusBadge";
import { CustomerCareMobileNav, SalesMobileNav, TechnicianMobileNav } from "@/components/staff/TechnicianNav";
import { usePageMeta } from "@/hooks/usePageMeta";
import { clientPage } from "@/lib/accounts";
import { apiRequest } from "@/lib/api";
import { useAuth } from "@/providers/AuthProvider";

type ReportRow = {
  id: string;
  kind: string;
  status: string;
  client: string;
  phone: string;
  email: string;
  location: string;
  package: string;
  employee: string;
  employeeRole: string;
  filedBy: string;
  gadgets: string;
  payments: number;
  paidTotal: string;
  paymentMethod: string;
  paymentRef: string;
  paidAt: string;
  createdAt: string;
  completedAt: string;
  faultDetails: string;
  returnReason: string;
  closeReason: string;
  pendingApproval: boolean;
};

const reportHead = ["Client", "Ticket", "Payment", "Location & gadgets", "Sales agent", "Technician"];

function badgeLabel(status: string) {
  return status === "new"
    ? "New"
    : status === "onboarding"
      ? "Onboarding"
      : status === "pending_activation"
        ? "Pending activation"
        : status === "cancelled"
          ? "Cancelled"
          : "Completed";
}

function badgeTone(status: string): StatusTone {
  return status === "completed" ? "active" : status === "cancelled" ? "error" : status === "onboarding" ? "pending" : "due";
}

type CellLines = { client: string[]; ticket: string[]; payment: string[]; place: string[]; agent: string[]; tech: string[] };

function reportLines(row: ReportRow): CellLines {
  const paymentMeta = [row.paymentMethod, row.paymentRef].filter(Boolean).join(" · ");
  return {
    client: [row.client, row.phone].filter(Boolean),
    ticket: [
      [row.kind === "fault" ? "Fault" : "Onboarding", row.package].filter(Boolean).join(" · "),
      badgeLabel(row.status) + (row.pendingApproval ? " · awaiting approval" : ""),
      ...(row.closeReason ? [`Failed: ${row.closeReason}`] : []),
    ],
    payment: row.paidTotal
      ? [`KSh ${row.paidTotal}`, paymentMeta || "—", row.paidAt].filter(Boolean)
      : ["—"],
    place: [row.location, row.gadgets].filter(Boolean),
    agent: [row.filedBy || "—", `Filed ${row.createdAt}`],
    tech: [
      row.employee || "—",
      row.completedAt ? `${row.status === "cancelled" ? "Closed" : "Completed"} ${row.completedAt}` : "In progress",
    ],
  };
}

function reportCells(row: ReportRow): string[] {
  const lines = reportLines(row);
  return [lines.client, lines.ticket, lines.payment, lines.place, lines.agent, lines.tech].map((cell) =>
    cell.filter((line) => line !== "—").join(" · ") || "—",
  );
}

function collectedTotal(rows: ReportRow[]) {
  return rows.reduce((sum, row) => sum + (Number(row.paidTotal) || 0), 0);
}

function money(value: number) {
  return value.toLocaleString("en-KE", { minimumFractionDigits: 0, maximumFractionDigits: 2 });
}

function downloadReportPdf(rows: ReportRow[]) {
  const doc = new jsPDF({ orientation: "landscape", unit: "pt" });
  const width = doc.internal.pageSize.getWidth();
  const accent: [number, number, number] = [79, 70, 229];

  doc.setFillColor(...accent);
  doc.rect(0, 0, width, 6, "F");
  doc.setFont("helvetica", "bold");
  doc.setFontSize(18);
  doc.setTextColor(24, 32, 48);
  doc.text("Ticket report", 40, 44);
  doc.setFont("helvetica", "normal");
  doc.setFontSize(9.5);
  doc.setTextColor(110);
  doc.text(
    `Generated ${new Date().toLocaleString()} · ${rows.length} ticket${rows.length === 1 ? "" : "s"} · KSh ${money(collectedTotal(rows))} collected`,
    40,
    60,
  );

  autoTable(doc, {
    startY: 74,
    head: [reportHead],
    body: rows.map((row) => {
      const lines = reportLines(row);
      return [lines.client, lines.ticket, lines.payment, lines.place, lines.agent, lines.tech].map((cell) =>
        cell.join("\n"),
      );
    }),
    styles: { fontSize: 8, cellPadding: { top: 5, bottom: 5, left: 7, right: 7 }, textColor: [40, 48, 64], valign: "top", lineColor: [226, 230, 238], lineWidth: 0.5 },
    headStyles: { fillColor: accent, textColor: [255, 255, 255], fontSize: 8, fontStyle: "bold", cellPadding: { top: 6, bottom: 6, left: 7, right: 7 } },
    alternateRowStyles: { fillColor: [247, 248, 252] },
    columnStyles: {
      0: { cellWidth: 130 },
      1: { cellWidth: 120 },
      2: { cellWidth: 120 },
      4: { cellWidth: 120 },
      5: { cellWidth: 120 },
    },
    margin: { left: 40, right: 40 },
    didDrawPage: () => {
      const page = `Page ${doc.getNumberOfPages()}`;
      doc.setFontSize(8);
      doc.setTextColor(150);
      doc.text(page, width - 40 - doc.getTextWidth(page), doc.internal.pageSize.getHeight() - 20);
    },
  });
  doc.save(`ticket-report-${new Date().toISOString().slice(0, 10)}.pdf`);
}

function downloadReportCsv(rows: ReportRow[]) {
  const escape = (value: string) => `"${value.replace(/"/g, '""')}"`;
  const lines = [reportHead.map(escape).join(","), ...rows.map((row) => reportCells(row).map(escape).join(","))];
  const blob = new Blob([`﻿${lines.join("\r\n")}`], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `ticket-report-${new Date().toISOString().slice(0, 10)}.csv`;
  link.click();
  URL.revokeObjectURL(url);
}

export function ClientTicketReportPage() {
  usePageMeta("Ticket report — ISP CENTRIC", "Every ticket with the client, the employee involved, payments, gadgets used, and location.");
  const { user } = useAuth();
  const [reportRows, setReportRows] = useState<ReportRow[] | null>(null);
  const [reportError, setReportError] = useState("");

  useEffect(() => {
    let stopped = false;
    apiRequest<{ report: ReportRow[] }>("/api/client/onboardings/report")
      .then((body) => {
        if (!stopped) setReportRows(body.report);
      })
      .catch((cause: unknown) => {
        if (!stopped) setReportError(cause instanceof Error ? cause.message : "The report could not be loaded.");
      });
    return () => {
      stopped = true;
    };
  }, []);

  const completed = reportRows?.filter((row) => row.status === "completed").length ?? 0;

  return (
    <div className="page-shell py-6 sm:py-8">
      <div className="page-header">
        <div className="page-header-text">
          <p className="text-xs font-semibold uppercase tracking-[0.16em] text-accent">Tickets</p>
          <h1 className="mt-1 text-xl font-bold tracking-tight sm:text-2xl">Ticket report</h1>
          <p className="mt-1 text-sm leading-6 text-muted-foreground">
            Every ticket with the client, who filed it, who handled it, payments, and gadgets used.
          </p>
        </div>
        <div className="page-header-actions">
          <SecondaryButton to={user ? clientPage(user, "/tickets") : "/tickets"}>All tickets</SecondaryButton>
          <SecondaryButton
            type="button"
            disabled={!reportRows || reportRows.length === 0}
            onClick={() => reportRows && downloadReportCsv(reportRows)}
          >
            <FileSpreadsheet className="h-4 w-4" aria-hidden="true" />
            Excel (CSV)
          </SecondaryButton>
          <PrimaryButton
            type="button"
            disabled={!reportRows || reportRows.length === 0}
            onClick={() => reportRows && downloadReportPdf(reportRows)}
          >
            <Download className="h-4 w-4" aria-hidden="true" />
            Download PDF
          </PrimaryButton>
        </div>
      </div>
      {user?.delegate?.kind === "isp-employee" && user.delegate.role === "isp-technician" ? (
        <TechnicianMobileNav />
      ) : null}
      {user?.delegate?.kind === "isp-employee" && user.delegate.role === "isp-customercare" ? (
        <CustomerCareMobileNav />
      ) : null}
      {user?.delegate?.kind === "isp-employee" && user.delegate.role === "isp-sales" ? (
        <SalesMobileNav />
      ) : null}
      {reportError ? <p className="notice mt-4" role="alert">{reportError}</p> : null}
      {reportRows && reportRows.length > 0 ? (
        <div className="mt-5 grid grid-cols-2 gap-3 sm:grid-cols-3">
          {[
            { label: "Tickets", value: String(reportRows.length), icon: LifeBuoy, tile: "icon-tile-primary" },
            { label: "Completed", value: String(completed), icon: CheckCircle2, tile: "icon-tile-success" },
            { label: "Collected", value: `KSh ${money(collectedTotal(reportRows))}`, icon: Wallet, tile: "icon-tile-accent" },
          ].map((stat, index) => (
            <div
              key={stat.label}
              className="stat-tile animate-rise max-sm:last:col-span-2"
              style={{ "--rise-delay": `${index * 50}ms` } as CSSProperties}
            >
              <span className={`icon-tile h-10 w-10 ${stat.tile}`} aria-hidden="true">
                <stat.icon className="h-5 w-5" />
              </span>
              <span className="min-w-0">
                <span className="block text-xl font-bold tracking-tight tabular">{stat.value}</span>
                <span className="block truncate text-caption font-semibold uppercase tracking-wide text-muted-foreground">
                  {stat.label}
                </span>
              </span>
            </div>
          ))}
        </div>
      ) : null}
      <div className="table-wrap mt-4">
        <table className="data-table min-w-[46rem]">
          <thead>
            <tr>
              {reportHead.map((head) => (
                <th key={head} className="whitespace-nowrap px-4 py-3 font-medium">
                  {head}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {reportRows === null ? (
              <tr>
                <td colSpan={reportHead.length} className="px-4 py-6">
                  <div className="grid gap-2.5" aria-hidden="true">
                    <div className="skeleton h-4 w-1/3" />
                    <div className="skeleton h-4 w-3/5" />
                    <div className="skeleton h-4 w-2/5" />
                  </div>
                </td>
              </tr>
            ) : reportRows.length === 0 ? (
              <tr>
                <td colSpan={reportHead.length} className="px-4 py-10 text-center text-muted-foreground">
                  No tickets to report yet.
                </td>
              </tr>
            ) : (
              reportRows.map((row) => (
                <tr key={row.id}>
                  <td className="px-4 py-3.5 align-top">
                    <p className="font-semibold text-foreground">{row.client}</p>
                    {row.phone ? <p className="mt-0.5 text-xs text-muted-foreground">{row.phone}</p> : null}
                  </td>
                  <td className="px-4 py-3.5 align-top">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <StatusBadge tone={row.kind === "fault" ? "error" : "neutral"}>
                        {row.kind === "fault" ? "Fault" : "Onboarding"}
                      </StatusBadge>
                      <StatusBadge tone={badgeTone(row.status)}>{badgeLabel(row.status)}</StatusBadge>
                      {row.pendingApproval ? <StatusBadge tone="due">Awaiting approval</StatusBadge> : null}
                    </div>
                    {row.package ? <p className="mt-1.5 text-xs text-muted-foreground">{row.package}</p> : null}
                    {row.closeReason ? (
                      <p className="mt-1 text-xs font-medium text-destructive">Failed: {row.closeReason}</p>
                    ) : null}
                  </td>
                  <td className="px-4 py-3.5 align-top">
                    {row.paidTotal ? (
                      <>
                        <p className="font-semibold text-foreground">KSh {row.paidTotal}</p>
                        {[row.paymentMethod, row.paymentRef].some(Boolean) ? (
                          <p className="mt-0.5 text-xs text-muted-foreground">
                            {[row.paymentMethod, row.paymentRef].filter(Boolean).join(" · ")}
                          </p>
                        ) : null}
                        {row.paidAt ? <p className="mt-0.5 text-xs text-muted-foreground">{row.paidAt}</p> : null}
                      </>
                    ) : (
                      <span className="text-muted-foreground">—</span>
                    )}
                  </td>
                  <td className="max-w-64 px-4 py-3.5 align-top">
                    <p className="text-foreground">{row.location || "—"}</p>
                    {row.gadgets ? <p className="mt-0.5 text-xs text-muted-foreground">{row.gadgets}</p> : null}
                  </td>
                  <td className="px-4 py-3.5 align-top">
                    <p className="font-semibold text-foreground">{row.filedBy || "—"}</p>
                    <p className="mt-0.5 text-xs text-muted-foreground">Filed {row.createdAt}</p>
                  </td>
                  <td className="px-4 py-3.5 align-top">
                    <p className="font-semibold text-foreground">{row.employee || "—"}</p>
                    <p className="mt-0.5 text-xs text-muted-foreground">
                      {row.completedAt
                        ? `${row.status === "cancelled" ? "Closed" : "Completed"} ${row.completedAt}`
                        : "In progress"}
                    </p>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
