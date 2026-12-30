import {
  CheckCircle2,
  Clock3,
  Inbox,
  LifeBuoy,
  MapPin,
  MessageSquare,
  Phone,
  UserCheck,
  Wrench,
} from "lucide-react";
import type { CSSProperties, ReactNode } from "react";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { EmptyState } from "@/components/ui/EmptyState";
import { StatusBadge } from "@/components/ui/StatusBadge";

import { usePageMeta } from "@/hooks/usePageMeta";
import { clientPage } from "@/lib/accounts";
import { apiRequest } from "@/lib/api";
import { cn } from "@/lib/cn";
import { useAuth } from "@/providers/AuthProvider";

type Ticket = {
  id: string;
  firstName: string;
  lastName: string;
  phone: string;
  email: string;
  buildingName: string;
  houseNumber: string;
  packageName: string;
  wifiName: string;
  status: string;
  assignedTo: string | null;
  assignedName: string;
  smsStatus: string;
  smsSubject: string;
  smsReason: string;
  smsAt: string;
  kind: string;
  faultClient: string;
  faultDetails: string;
  returnReason: string;
  pendingApproval: boolean;
  createdAt: string;
};

function badgeTone(status: string): "active" | "pending" | "due" {
  return status === "completed" ? "active" : status === "onboarding" ? "pending" : "due";
}

function badgeLabel(status: string) {
  return status === "new"
    ? "New"
    : status === "onboarding"
      ? "Onboarding"
      : status === "pending_activation"
        ? "Pending activation"
        : "Completed";
}

function ticketName(row: Ticket) {
  return row.kind === "fault" ? row.faultClient : `${row.firstName} ${row.lastName}`;
}

function ticketInitials(row: Ticket) {
  return (
    ticketName(row)
      .split(/\s+/)
      .map((part) => part[0] ?? "")
      .join("")
      .slice(0, 2)
      .toUpperCase() || "?"
  );
}

function TicketCard({ row, action, index }: { row: Ticket; action?: ReactNode; index: number }) {
  const fault = row.kind === "fault";
  return (
    <article
      className="panel hover-lift animate-rise flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:gap-4"
      style={{ "--rise-delay": `${index * 45}ms` } as CSSProperties}
    >
      <span
        className={cn(
          "icon-tile h-12 w-12 rounded-2xl text-sm font-bold",
          fault ? "icon-tile-danger" : "icon-tile-primary",
        )}
        aria-hidden="true"
      >
        {fault ? <Wrench className="h-5 w-5" /> : ticketInitials(row)}
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <p className="truncate text-base font-semibold tracking-tight">{ticketName(row)}</p>
          <StatusBadge tone={fault ? "error" : "neutral"}>{fault ? "Fault" : "Onboarding"}</StatusBadge>
          <StatusBadge tone={badgeTone(row.status)}>{badgeLabel(row.status)}</StatusBadge>
          {row.pendingApproval ? <StatusBadge tone="due">Awaiting approval</StatusBadge> : null}
        </div>
        <p className="mt-1 flex min-w-0 items-center gap-1.5 truncate text-sm text-muted-foreground">
          {fault ? (
            <Wrench className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          ) : (
            <Phone className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          )}
          <span className="truncate">{fault ? row.faultDetails : [row.phone, row.email].filter(Boolean).join(" · ")}</span>
        </p>
        <p className="mt-0.5 flex min-w-0 items-center gap-1.5 truncate text-caption text-muted-foreground">
          <MapPin className="h-3 w-3 shrink-0" aria-hidden="true" />
          <span className="truncate">
            {fault
              ? `Fault ticket · ${row.createdAt}`
              : `${[row.buildingName, row.houseNumber].filter(Boolean).join(" · ") || "No address"}${row.packageName ? ` · ${row.packageName}` : ""} · ${row.createdAt}`}
          </span>
        </p>
        {row.returnReason && row.status === "onboarding" ? (
          <p className="mt-1 truncate text-caption font-medium text-warning">Returned: {row.returnReason}</p>
        ) : null}
      </div>
      {action ? <div className="flex shrink-0 items-center gap-2 max-sm:justify-end">{action}</div> : null}
    </article>
  );
}

function TicketMessageLine({ row }: { row: Ticket }) {
  return (
    <p className="flex flex-wrap items-center gap-2 text-caption text-muted-foreground">
      <MessageSquare className="h-3.5 w-3.5" aria-hidden="true" />
      {row.smsStatus ? (
        <>
          <StatusBadge tone={row.smsStatus === "sent" ? "active" : "error"}>
            {row.smsStatus === "sent" ? "Sent" : "Failed"}
          </StatusBadge>
          <span>{[row.smsSubject || "Message", row.smsAt].filter(Boolean).join(" · ")}</span>
          {row.smsStatus === "failed" && row.smsReason ? (
            <span className="text-destructive">{row.smsReason}</span>
          ) : null}
        </>
      ) : (
        <span>No message sent yet</span>
      )}
    </p>
  );
}

function LatestTicketsTable({ tickets }: { tickets: Ticket[] }) {
  return (
    <div className="table-wrap mt-3 animate-rise">
      <table className="data-table min-w-[64rem]">
        <thead>
          <tr>
            <th className="px-5 py-3 font-medium">Ticket</th>
            <th className="px-5 py-3 font-medium">Client details</th>
            <th className="px-5 py-3 font-medium">Assigned to</th>
            <th className="px-5 py-3 font-medium">Status</th>
          </tr>
        </thead>
        {tickets.map((row) => {
          const fault = row.kind === "fault";
          const location = [row.buildingName, row.houseNumber].filter(Boolean).join(" · ");
          return (
            <tbody key={row.id}>
              <tr>
                <td className="px-5 py-3 align-top">
                  <div className="flex items-center gap-3">
                    <span
                      className={cn(
                        "icon-tile h-10 w-10 rounded-xl text-xs font-bold",
                        fault ? "icon-tile-danger" : "icon-tile-primary",
                      )}
                      aria-hidden="true"
                    >
                      {fault ? <Wrench className="h-4 w-4" /> : ticketInitials(row)}
                    </span>
                    <div className="min-w-0">
                      <p className="truncate font-semibold">{ticketName(row)}</p>
                      <div className="mt-0.5">
                        <StatusBadge tone={fault ? "error" : "neutral"}>
                          {fault ? "Fault" : "Onboarding"}
                        </StatusBadge>
                      </div>
                    </div>
                  </div>
                </td>
                <td className="max-w-72 px-5 py-3 align-top">
                  <p className="truncate">
                    {fault
                      ? row.faultDetails || "—"
                      : [row.phone, row.email].filter(Boolean).join(" · ") || "—"}
                  </p>
                  <p className="mt-0.5 truncate text-xs text-muted-foreground">
                    {(fault ? [row.phone, location] : [location, row.packageName])
                      .filter(Boolean)
                      .join(" · ") || "—"}
                  </p>
                  <p className="mt-0.5 text-xs text-muted-foreground">Filed {row.createdAt}</p>
                </td>
                <td className="px-5 py-3 align-top">
                  <p className="font-semibold">
                    {row.assignedName || (row.assignedTo ? "—" : "Unassigned")}
                  </p>
                  {row.returnReason && row.status === "onboarding" ? (
                    <p className="mt-0.5 text-xs font-medium text-warning">
                      Returned: {row.returnReason}
                    </p>
                  ) : null}
                </td>
                <td className="px-5 py-3 align-top">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <StatusBadge tone={badgeTone(row.status)}>{badgeLabel(row.status)}</StatusBadge>
                    {row.pendingApproval ? <StatusBadge tone="due">Awaiting approval</StatusBadge> : null}
                  </div>
                </td>
              </tr>
              <tr style={{ borderTop: "none" }}>
                <td colSpan={5} className="px-5 pb-3.5 pt-0">
                  <TicketMessageLine row={row} />
                </td>
              </tr>
            </tbody>
          );
        })}
      </table>
    </div>
  );
}

function TicketSkeleton() {
  return (
    <div className="panel flex items-center gap-4 p-4" aria-hidden="true">
      <div className="skeleton h-12 w-12 rounded-2xl" />
      <div className="grid flex-1 gap-2">
        <div className="skeleton h-4 w-2/5" />
        <div className="skeleton h-3.5 w-3/5" />
      </div>
    </div>
  );
}

export function ClientStaffDashboardPage() {
  usePageMeta("Staff portal — ISP CENTRIC", "ISP employee portal.");
  const { user } = useAuth();
  const navigate = useNavigate();
  const delegate = user?.delegate;
  const firstName = delegate?.name.split(" ")[0];
  const isTechnician = delegate?.role === "isp-technician";
  const [rows, setRows] = useState<Ticket[] | null>(null);
  const [listError, setListError] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [notice, setNotice] = useState("");

  useEffect(() => {
    let stopped = false;
    apiRequest<{ onboardings: Ticket[] }>("/api/client/onboardings")
      .then((body) => {
        if (!stopped) setRows(body.onboardings);
      })
      .catch((error) => {
        if (!stopped) setListError(error instanceof Error ? error.message : "Could not load tickets.");
      });
    return () => {
      stopped = true;
    };
  }, []);

  async function claim(row: Ticket) {
    setBusyId(row.id);
    setNotice("");
    try {
      const body = await apiRequest<{ onboarding: Ticket }>(`/api/client/onboardings/${row.id}/claim`, {
        method: "POST",
        body: "{}",
      });
      setRows((current) => (current ?? []).map((item) => (item.id === row.id ? body.onboarding : item)));
      setNotice("Ticket allocated to you — open Tickets to start work.");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not pick up that ticket.");
    } finally {
      setBusyId(null);
    }
  }

  async function resolve(row: Ticket) {
    setBusyId(row.id);
    setNotice("");
    try {
      const body = await apiRequest<{ onboarding: Ticket }>(`/api/client/onboardings/${row.id}/onboard`, {
        method: "POST",
        body: "{}",
      });
      setRows((current) => (current ?? []).map((item) => (item.id === row.id ? body.onboarding : item)));
      setNotice("Fault ticket marked resolved.");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not resolve that ticket.");
    } finally {
      setBusyId(null);
    }
  }

  const tickets = rows ?? [];
  const mine = tickets.filter(
    (row) => row.assignedTo === delegate?.id && row.status !== "completed" && row.status !== "cancelled",
  );
  const pickup = tickets.filter((row) => row.status === "new" && !row.assignedTo);
  const counts = {
    new: tickets.filter((row) => row.status === "new").length,
    onboarding: tickets.filter((row) => row.status === "onboarding").length,
    pending: tickets.filter((row) => row.status === "pending_activation").length,
    completed: tickets.filter((row) => row.status === "completed").length,
  };

  const stats = isTechnician
    ? [
        { label: "Allocated to me", value: mine.length, icon: UserCheck, tile: "icon-tile-primary" },
        { label: "New queue", value: pickup.length, icon: Inbox, tile: "icon-tile-warning" },
        { label: "Pending activation", value: counts.pending, icon: Clock3, tile: "icon-tile-info" },
        { label: "Completed", value: counts.completed, icon: CheckCircle2, tile: "icon-tile-success" },
      ]
    : [
        { label: "New", value: counts.new, icon: Inbox, tile: "icon-tile-warning" },
        { label: "Onboarding", value: counts.onboarding, icon: Wrench, tile: "icon-tile-info" },
        { label: "Pending activation", value: counts.pending, icon: Clock3, tile: "icon-tile-primary" },
        { label: "Completed", value: counts.completed, icon: CheckCircle2, tile: "icon-tile-success" },
      ];

  return (
    <div className="page-shell py-6 sm:py-8">
      {/* ---- greeting hero + queue stats in one card ---- */}
      <section className="hero-panel animate-rise p-4 sm:p-7">
        <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:gap-6">
          <span
            className="icon-tile icon-tile-primary h-12 w-12 rounded-2xl text-lg font-bold ring-1 ring-inset ring-primary/20 sm:h-14 sm:w-14 sm:text-xl"
            aria-hidden="true"
          >
            {(delegate?.name || user?.firstName || "?")
              .split(/\s+/)
              .map((part) => part[0] ?? "")
              .join("")
              .slice(0, 2)
              .toUpperCase()}
          </span>
          <div className="min-w-0 flex-1">
            <p className="text-[10px] font-semibold uppercase tracking-[0.16em] text-accent sm:text-xs">
              {delegate?.title ?? "ISP employee"}
            </p>
            <h1 className="mt-0.5 text-xl font-bold tracking-tight sm:mt-1 sm:text-3xl">
              Welcome back{firstName ? `, ${firstName}` : ""}
            </h1>
            <p className="mt-1 max-w-xl text-xs leading-5 text-muted-foreground sm:mt-1.5 sm:text-sm sm:leading-6">
              {isTechnician
                ? mine.length
                  ? `You have ${mine.length} ticket${mine.length === 1 ? "" : "s"} allocated to you.`
                  : "No tickets are allocated to you yet — pick one from the new queue below."
                : "Track every ticket across the team and keep activations moving."}
            </p>
          </div>
        </div>

        {/* ---- queue stats ---- */}
        <div
          className="mt-4 grid grid-cols-2 gap-1.5 border-t border-border/70 pt-4 sm:mt-5 sm:gap-3 sm:pt-5 lg:grid-cols-4"
          role="group"
          aria-label="Ticket summary"
        >
          {stats.map((stat) => (
            <div key={stat.label} className="stat-item">
              <span className={cn("icon-tile h-8 w-8 sm:h-10 sm:w-10", stat.tile)} aria-hidden="true">
                <stat.icon className="h-4 w-4 sm:h-5 sm:w-5" />
              </span>
              <span className="min-w-0">
                <span className="block text-lg font-bold tracking-tight tabular sm:text-xl">
                  {rows === null ? "—" : stat.value}
                </span>
                <span className="block truncate text-[10px] font-semibold uppercase tracking-wide text-muted-foreground sm:text-caption">
                  {stat.label}
                </span>
              </span>
            </div>
          ))}
        </div>
      </section>

      {notice ? <p className="mt-4 notice" role="alert">{notice}</p> : null}
      {listError ? <p className="mt-4 notice" role="alert">{listError}</p> : null}

      {isTechnician ? (
        <>
          <div className="section-heading mt-9">
            <h2>Allocated to me</h2>
            <span className="section-count">{mine.length}</span>
          </div>
          {rows === null ? (
            <div className="mt-3 grid gap-3">
              <TicketSkeleton />
              <TicketSkeleton />
            </div>
          ) : mine.length === 0 ? (
            <div className="mt-3">
              <EmptyState
                icon={<UserCheck />}
                title="Nothing allocated to you right now"
                description="Pick a ticket from the new queue below to get started."
              />
            </div>
          ) : (
            <div className="mt-3 grid gap-3">
              {mine.map((row, index) => (
                <TicketCard
                  key={row.id}
                  row={row}
                  index={index}
                  action={
                    row.status === "pending_activation" ? (
                      <StatusBadge tone="due">Waiting for activation</StatusBadge>
                    ) : row.status === "onboarding" && row.kind === "fault" ? (
                      <PrimaryButton type="button" disabled={busyId === row.id} onClick={() => void resolve(row)}>
                        {busyId === row.id ? "Resolving…" : "Mark resolved"}
                      </PrimaryButton>
                    ) : row.status === "onboarding" ? (
                      <PrimaryButton
                        type="button"
                        onClick={() =>
                          user &&
                          navigate(clientPage(user, `/tickets?tab=onboarding&onboard=${row.id}`))
                        }
                      >
                        Onboard
                      </PrimaryButton>
                    ) : undefined
                  }
                />
              ))}
            </div>
          )}

          <div className="section-heading mt-9">
            <h2>New tickets</h2>
            <span className="section-count">{pickup.length}</span>
          </div>
          {rows === null ? null : pickup.length === 0 ? (
            <div className="mt-3">
              <EmptyState
                icon={<Inbox />}
                title="No new tickets waiting"
                description="New client and fault tickets appear here as they come in."
              />
            </div>
          ) : (
            <div className="mt-3 grid gap-3">
              {pickup.map((row, index) => (
                <TicketCard
                  key={row.id}
                  row={row}
                  index={index}
                  action={
                    row.pendingApproval ? (
                      <StatusBadge tone="due">Awaiting approval</StatusBadge>
                    ) : (
                      <SecondaryButton type="button" disabled={busyId === row.id} onClick={() => void claim(row)}>
                        {busyId === row.id ? "Picking…" : "Select ticket"}
                      </SecondaryButton>
                    )
                  }
                />
              ))}
            </div>
          )}
        </>
      ) : (
        <>
          <div className="section-heading mt-9">
            <h2>Latest tickets</h2>
            <span className="section-count">{tickets.length}</span>
          </div>
          {rows === null ? (
            <div className="mt-3 grid gap-3">
              <TicketSkeleton />
              <TicketSkeleton />
            </div>
          ) : tickets.length === 0 ? (
            <div className="mt-3">
              <EmptyState
                icon={<LifeBuoy />}
                title="No tickets yet"
                description="Tickets filed by the team will appear here."
              />
            </div>
          ) : (
            <LatestTicketsTable tickets={tickets.slice(0, 5)} />
          )}
        </>
      )}

    </div>
  );
}
