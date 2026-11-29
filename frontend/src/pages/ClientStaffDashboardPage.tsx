import { LifeBuoy, UserRound } from "lucide-react";
import type { ReactNode } from "react";
import { useEffect, useState } from "react";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { CustomerCareMobileNav, TechnicianMobileNav } from "@/components/staff/TechnicianNav";
import { usePageMeta } from "@/hooks/usePageMeta";
import { clientPage } from "@/lib/accounts";
import { apiRequest } from "@/lib/api";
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

function TicketCard({ row, action }: { row: Ticket; action?: ReactNode }) {
  return (
    <article className="panel flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:gap-4">
      <span
        className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-primary/10 text-sm font-semibold text-primary"
        aria-hidden="true"
      >
        {`${row.firstName[0] ?? ""}${row.lastName[0] ?? ""}`.toUpperCase()}
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <p className="truncate text-base font-semibold">
            {row.kind === "fault" ? row.faultClient : `${row.firstName} ${row.lastName}`}
          </p>
          <StatusBadge tone={row.kind === "fault" ? "error" : "neutral"}>
            {row.kind === "fault" ? "Fault" : "Onboarding"}
          </StatusBadge>
          <StatusBadge tone={badgeTone(row.status)}>{badgeLabel(row.status)}</StatusBadge>
        </div>
        <p className="truncate text-sm text-muted-foreground">
          {row.kind === "fault" ? row.faultDetails : `${row.phone} · ${row.email}`}
        </p>
        <p className="truncate text-caption text-muted-foreground">
          {row.kind === "fault"
            ? `Fault ticket · ${row.createdAt}`
            : `${[row.buildingName, row.houseNumber].filter(Boolean).join(" · ") || "No address"}${row.packageName ? ` · ${row.packageName}` : ""} · ${row.createdAt}`}
        </p>
        {row.returnReason && row.status === "onboarding" ? (
          <p className="truncate text-caption font-medium text-warning">Returned: {row.returnReason}</p>
        ) : null}
      </div>
      {action}
    </article>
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

  return (
    <div className="page-shell py-8">
      <div className="panel flex flex-col gap-4 p-6 sm:flex-row sm:items-center">
        <span
          className="flex h-14 w-14 shrink-0 items-center justify-center rounded-full bg-primary/10 text-primary"
          aria-hidden="true"
        >
          <UserRound className="h-7 w-7" />
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-xs font-semibold uppercase tracking-[0.16em] text-accent">
            {delegate?.title ?? "ISP employee"}
          </p>
          <h1 className="mt-1 text-xl font-semibold tracking-tight">
            Welcome{firstName ? `, ${firstName}` : ""}
          </h1>
          <p className="mt-1 text-sm text-muted-foreground">
            {isTechnician
              ? mine.length
                ? `You have ${mine.length} ticket${mine.length === 1 ? "" : "s"} allocated to you.`
                : "No tickets are allocated to you yet — pick one from the new queue below."
              : `${counts.new} new · ${counts.onboarding} onboarding · ${counts.pending} pending activation · ${counts.completed} completed`}
          </p>
        </div>
        <SecondaryButton to={clientPage(user ?? { dashboardCode: null }, "/tickets")}>
          <LifeBuoy className="h-4 w-4" aria-hidden="true" />
          Open tickets
        </SecondaryButton>
      </div>

      {notice ? <p className="mt-4 notice" role="alert">{notice}</p> : null}
      {listError ? <p className="mt-4 notice" role="alert">{listError}</p> : null}

      {isTechnician ? (
        <>
          <h2 className="mt-8 text-sm font-semibold uppercase tracking-[0.14em] text-muted-foreground">
            Allocated to me
          </h2>
          {rows === null ? (
            <div className="mt-3 grid gap-3">
              <div className="panel h-20 animate-pulse" />
              <div className="panel h-20 animate-pulse" />
            </div>
          ) : mine.length === 0 ? (
            <div className="panel mt-3 p-6 text-sm text-muted-foreground">
              Nothing allocated to you right now.
            </div>
          ) : (
            <div className="mt-3 grid gap-3">
              {mine.map((row) => (
                <TicketCard
                  key={row.id}
                  row={row}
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

          <h2 className="mt-8 text-sm font-semibold uppercase tracking-[0.14em] text-muted-foreground">
            New tickets
          </h2>
          {rows === null ? null : pickup.length === 0 ? (
            <div className="panel mt-3 p-6 text-sm text-muted-foreground">No new tickets waiting.</div>
          ) : (
            <div className="mt-3 grid gap-3">
              {pickup.map((row) => (
                <TicketCard
                  key={row.id}
                  row={row}
                  action={
                    <SecondaryButton type="button" disabled={busyId === row.id} onClick={() => void claim(row)}>
                      {busyId === row.id ? "Picking…" : "Select ticket"}
                    </SecondaryButton>
                  }
                />
              ))}
            </div>
          )}
        </>
      ) : (
        <>
          <h2 className="mt-8 text-sm font-semibold uppercase tracking-[0.14em] text-muted-foreground">
            Latest tickets
          </h2>
          {rows === null ? (
            <div className="mt-3 grid gap-3">
              <div className="panel h-20 animate-pulse" />
              <div className="panel h-20 animate-pulse" />
            </div>
          ) : tickets.length === 0 ? (
            <div className="panel mt-3 p-6 text-sm text-muted-foreground">No tickets yet.</div>
          ) : (
            <div className="mt-3 grid gap-3">
              {tickets.slice(0, 5).map((row) => (
                <TicketCard
                  key={row.id}
                  row={row}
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
    </div>
  );
}
