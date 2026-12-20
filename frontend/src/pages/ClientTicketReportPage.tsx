import { Download, FileSpreadsheet } from "lucide-react";
import { jsPDF } from "jspdf";
import autoTable from "jspdf-autotable";
import { useEffect, useState } from "react";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { CustomerCareMobileNav, TechnicianMobileNav } from "@/components/staff/TechnicianNav";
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
};

const reportHead = [
  "Client",
  "Phone",
  "Type",
  "Status",
  "Employee",
  "Filed by",
  "Location",
  "Package",
  "Gadgets",
  "Paid (KSh)",
  "Method",
  "Reference",
  "Paid at",
  "Created",
  "Completed",
];

function badgeLabel(status: string) {
  return status === "new" ? "New" : status === "onboarding" ? "Onboarding" : status === "pending_activation" ? "Pending activation" : "Completed";
}

function reportCells(row: ReportRow) {
  return [
    row.client,
    row.phone,
    row.kind === "fault" ? "Fault" : "Onboarding",
    badgeLabel(row.status),
    row.employee || "—",
    row.filedBy || "—",
    row.location || "—",
    row.package || "—",
    row.gadgets || "—",
    row.paidTotal || "—",
    row.paymentMethod || "—",
    row.paymentRef || "—",
    row.paidAt || "—",
    row.createdAt,
    row.completedAt || "—",
  ];
}

function downloadReportPdf(rows: ReportRow[]) {
  const doc = new jsPDF({ orientation: "landscape", unit: "pt" });
  doc.setFontSize(14);
  doc.text("Ticket report", 40, 36);
  doc.setFontSize(9);
  doc.setTextColor(110);
  doc.text(`Generated ${new Date().toLocaleString()} · ${rows.length} ticket${rows.length === 1 ? "" : "s"}`, 40, 50);
  autoTable(doc, {
    startY: 60,
    head: [reportHead],
    body: rows.map(reportCells),
    styles: { fontSize: 7.5, cellPadding: 4 },
    headStyles: { fillColor: [24, 32, 48], fontSize: 7.5 },
    alternateRowStyles: { fillColor: [245, 247, 250] },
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

  return (
    <div className="page-shell py-6 sm:py-8">
      <div className="page-header">
        <div className="page-header-text">
          <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">Ticket report</h1>
          <p className="mt-1 text-sm leading-6 text-muted-foreground">
            Every ticket with the client, the employee involved, payments, gadgets used, and location.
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
      {reportError ? <p className="notice mt-4" role="alert">{reportError}</p> : null}
      <div className="table-wrap mt-4">
        <table className="data-table min-w-[110rem]">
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
                  {reportCells(row).map((cell, index) => (
                    <td key={index} className="whitespace-nowrap px-4 py-3">
                      {cell}
                    </td>
                  ))}
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
