import {
  CheckCircle2,
  ClipboardList,
  Clock3,
  Inbox,
  LifeBuoy,
  MapPin,
  Phone,
  UserCheck,
  Wrench,
} from "lucide-react";
import type { CSSProperties, ReactNode } from "react";
import { useEffect, useState } from "react";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { EmptyState } from "@/components/ui/EmptyState";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { CustomerCareMobileNav, SalesMobileNav, TechnicianMobileNav } from "@/components/staff/TechnicianNav";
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

  const tickets = rows ?? [];
  const mine = tickets.filter((row) => row.assignedTo === delegate?.id && row.status !== "completed");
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
      {/* ---- greeting hero ---- */}
      <section className="hero-panel animate-rise p-5 sm:p-7">
        <div className="flex flex-col gap-5 sm:flex-row sm:items-center sm:gap-6">
          <span
            className="icon-tile icon-tile-primary h-14 w-14 rounded-2xl text-xl font-bold ring-1 ring-inset ring-primary/20"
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
            <p className="text-xs font-semibold uppercase tracking-[0.16em] text-accent">
              {delegate?.title ?? "ISP employee"}
            </p>
            <h1 className="mt-1 text-2xl font-bold tracking-tight sm:text-3xl">
              Welcome back{firstName ? `, ${firstName}` : ""}
            </h1>
            <p className="mt-1.5 max-w-xl text-sm leading-6 text-muted-foreground">
              {isTechnician
                ? mine.length
                  ? `You have ${mine.length} ticket${mine.length === 1 ? "" : "s"} allocated to you.`
                  : "No tickets are allocated to you yet — pick one from the new queue below."
                : "Track every ticket across the team and keep activations moving."}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <SecondaryButton to={clientPage(user ?? { dashboardCode: null }, "/tickets/report")}>
              <ClipboardList className="h-4 w-4" aria-hidden="true" />
              Report
            </SecondaryButton>
            <PrimaryButton to={clientPage(user ?? { dashboardCode: null }, "/tickets")}>
              <LifeBuoy className="h-4 w-4" aria-hidden="true" />
              Open tickets
            </PrimaryButton>
          </div>
        </div>
      </section>

      {/* ---- queue stats ---- */}
      <section className="mt-5 grid grid-cols-2 gap-3 lg:grid-cols-4" aria-label="Ticket summary">
        {stats.map((stat, index) => (
          <div
            key={stat.label}
            className="stat-tile animate-rise"
            style={{ "--rise-delay": `${60 + index * 50}ms` } as CSSProperties}
          >
            <span className={cn("icon-tile h-10 w-10", stat.tile)} aria-hidden="true">
              <stat.icon className="h-5 w-5" />
            </span>
            <span className="min-w-0">
              <span className="block text-xl font-bold tracking-tight tabular">{rows === null ? "—" : stat.value}</span>
              <span className="block truncate text-caption font-semibold uppercase tracking-wide text-muted-foreground">
                {stat.label}
              </span>
            </span>
          </div>
        ))}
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
                    <PrimaryButton
                      to={clientPage(user ?? { dashboardCode: null }, "/tickets?tab=onboarding")}
                    >
                      {row.status === "pending_activation" ? "Waiting for activation" : "Continue work"}
                    </PrimaryButton>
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
            <div className="mt-3 grid gap-3">
              {tickets.slice(0, 5).map((row, index) => (
                <TicketCard
                  key={row.id}
                  row={row}
                  index={index}
                  action={
                    <SecondaryButton to={clientPage(user ?? { dashboardCode: null }, "/tickets")}>
                      Open
                    </SecondaryButton>
                  }
                />
              ))}
            </div>
          )}
        </>
      )}

      {delegate?.role === "isp-technician" ? <TechnicianMobileNav /> : null}
      {delegate?.role === "isp-customercare" ? <CustomerCareMobileNav /> : null}
      {delegate?.role === "isp-sales" ? <SalesMobileNav /> : null}
    </div>
  );
}
