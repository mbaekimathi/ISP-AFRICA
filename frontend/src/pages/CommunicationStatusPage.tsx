import { useCallback, useEffect, useState, type CSSProperties } from "react";
import { Navigate } from "react-router-dom";
import {
  CalendarClock,
  CheckCircle2,
  Mail,
  MessageCircle,
  MessageSquareText,
  PenSquare,
  RadioTower,
  RefreshCw,
  Send,
  TriangleAlert,
  type LucideIcon,
} from "lucide-react";
import type { Channel, CommunicationRecord } from "@/components/communication/CommunicationFields";
import { ComposeMessageDialog } from "@/components/communication/ComposeMessageDialog";
import { LinkButton, SecondaryButton } from "@/components/ui/Buttons";
import { EmptyState } from "@/components/ui/EmptyState";
import { StatusBadge, type StatusTone } from "@/components/ui/StatusBadge";
import { LiveLoad } from "@/components/ui/LiveLoad";
import { PageHeader } from "@/components/ui/DetailGrid";
import { usePageMeta } from "@/hooks/usePageMeta";
import { ApiRequestError, apiRequest } from "@/lib/api";
import { cn } from "@/lib/cn";
import { useAuth } from "@/providers/AuthProvider";

type Source = "own" | "company";

type ChannelSettings = {
  mode: Source;
  own: CommunicationRecord | null;
  company: CommunicationRecord | null;
};

type Dispatch = {
  id: string;
  channel: Channel;
  source: Source;
  recipient: string;
  recipientName: string;
  recipientKind: string;
  recipientDetail: string;
  employee: string;
  client: string;
  subject: string;
  detail: string;
  ok: boolean;
  reason: string;
  at: string | null;
};

type ScheduledMessage = {
  id: string;
  channel: Channel;
  service: "pppoe" | "hotspot";
  subject: string;
  message: string;
  recipients: number;
  at: string | null;
  sending: boolean;
};

type StatusPayload = {
  channels: Record<Channel, ChannelSettings>;
  dispatches: Dispatch[];
  scheduled?: ScheduledMessage[];
};

const channels: { channel: Channel; label: string; icon: LucideIcon; tile: string }[] = [
  { channel: "sms", label: "SMS", icon: MessageSquareText, tile: "icon-tile-success" },
  { channel: "whatsapp", label: "WhatsApp", icon: MessageCircle, tile: "icon-tile-info" },
  { channel: "email", label: "Email", icon: Mail, tile: "icon-tile-accent" },
];

type Filter = "all" | Channel | "failed";

const filters: { filter: Filter; label: string }[] = [
  { filter: "all", label: "All" },
  { filter: "sms", label: "SMS" },
  { filter: "whatsapp", label: "WhatsApp" },
  { filter: "email", label: "Email" },
  { filter: "failed", label: "Failed" },
];

const recipientKinds: Record<string, { label: string; tone: StatusTone }> = {
  employee: { label: "Employee", tone: "pending" },
  client: { label: "Client", tone: "neutral" },
  owner: { label: "Owner", tone: "due" },
};

function recipientCaption(item: Dispatch): string {
  const parts = [
    item.recipientName,
    item.recipientDetail,
    item.recipientName ? item.recipient : "",
  ].filter(Boolean);
  return parts.length ? parts.join(" · ") : item.recipient || "unknown recipient";
}

/** Mirror of the server's load_active_channel — which record would actually send. */
function activeChannel(settings: ChannelSettings | undefined): CommunicationRecord | null {
  if (!settings) return null;
  if (settings.mode === "company") return settings.company;
  return settings.own ?? settings.company;
}

export function CommunicationStatusPage() {
  const { user, ready } = useAuth();
  usePageMeta("COMMUNICATION STATUS — ISP CENTRIC", "Delivery status for the SMS, WhatsApp, and email APIs.");
  const [payload, setPayload] = useState<StatusPayload | null>(null);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [filter, setFilter] = useState<Filter>("all");
  const [resending, setResending] = useState<Record<string, boolean>>({});
  const [resendNotes, setResendNotes] = useState<Record<string, string>>({});
  const [composeOpen, setComposeOpen] = useState(false);
  const [cancelling, setCancelling] = useState<Record<string, boolean>>({});

  const load = useCallback(() => {
    apiRequest<StatusPayload>("/api/communications/status")
      .then((body) => {
        setPayload(body);
        setLoaded(true);
        setError("");
      })
      .catch((cause: unknown) => {
        setLoaded(true);
        setError(
          cause instanceof Error ? cause.message : "The communication status could not be loaded.",
        );
      })
      .finally(() => setRefreshing(false));
  }, []);

  const resend = useCallback(
    (item: Dispatch) => {
      setResending((current) => ({ ...current, [item.id]: true }));
      setResendNotes((current) => ({ ...current, [item.id]: "" }));
      apiRequest<{ resend: { ok: boolean; reason: string } }>("/api/communications/resend", {
        method: "POST",
        body: JSON.stringify({ id: item.id }),
      })
        .then((body) => {
          setResendNotes((current) => ({
            ...current,
            [item.id]: body.resend.reason || (body.resend.ok ? "Resent." : "Resend failed."),
          }));
          load();
        })
        .catch((cause: unknown) => {
          setResendNotes((current) => ({
            ...current,
            [item.id]:
              cause instanceof ApiRequestError
                ? cause.message
                : "The resend could not be completed.",
          }));
        })
        .finally(() => setResending((current) => ({ ...current, [item.id]: false })));
    },
    [load],
  );

  const cancelScheduled = useCallback(
    (item: ScheduledMessage) => {
      setCancelling((current) => ({ ...current, [item.id]: true }));
      apiRequest("/api/notifications/message/cancel", {
        method: "POST",
        body: JSON.stringify({ id: item.id }),
      })
        .then(() => load())
        .catch((cause: unknown) => {
          setError(
            cause instanceof ApiRequestError
              ? cause.message
              : "The scheduled message could not be cancelled.",
          );
        })
        .finally(() => setCancelling((current) => ({ ...current, [item.id]: false })));
    },
    [load],
  );

  useEffect(() => {
    if (!user || user.status !== "approved") return;
    load();
  }, [load, user]);

  if (!ready) {
    return <LiveLoad label="Loading account" />;
  }

  if (!user) {
    return <Navigate to="/login" replace />;
  }

  if (user.status !== "approved") {
    return <Navigate to="/account" replace />;
  }

  const dispatches = payload?.dispatches ?? [];
  const scheduled = payload?.scheduled ?? [];
  const visible = dispatches.filter((item) =>
    filter === "all" ? true : filter === "failed" ? !item.ok : item.channel === filter,
  );
  const sentCount = dispatches.filter((item) => item.ok).length;
  const failedCount = dispatches.length - sentCount;
  const readyCount = channels.filter(
    (item) => activeChannel(payload?.channels[item.channel])?.enabled !== false
      && activeChannel(payload?.channels[item.channel]) !== null,
  ).length;

  const summary = [
    {
      label: "Channels ready",
      value: loaded ? `${readyCount} / ${channels.length}` : "—",
      icon: RadioTower,
      tile: "icon-tile-primary",
    },
    {
      label: "Delivered",
      value: loaded ? sentCount : "—",
      icon: CheckCircle2,
      tile: "icon-tile-success",
    },
    {
      label: "Failed",
      value: loaded ? failedCount : "—",
      icon: TriangleAlert,
      tile: failedCount ? "icon-tile-danger" : "icon-tile-muted",
    },
  ];

  return (
    <div className="page-shell py-6 sm:py-8">
      <PageHeader title="Communication status" />
      <div className="page-header">
        <div className="page-header-text">
          <p className="text-xs font-semibold uppercase tracking-[0.16em] text-accent">
            Settings · Communications
          </p>
          <h1 className="mt-1 text-xl font-bold tracking-tight sm:text-2xl">Communication status</h1>
          <p className="mt-1 text-sm leading-6 text-muted-foreground">
            Every notification the active APIs were asked to deliver. A channel that is not configured
            and on never sends.
          </p>
        </div>
        <div className="page-header-actions">
          <LinkButton type="button" onClick={() => setComposeOpen(true)}>
            <PenSquare className="h-4 w-4" aria-hidden="true" />
            Compose message
          </LinkButton>
          <SecondaryButton
            type="button"
            disabled={refreshing}
            aria-busy={refreshing}
            onClick={() => {
              setRefreshing(true);
              load();
            }}
          >
            <RefreshCw className="h-4 w-4" aria-hidden="true" />
            {refreshing ? "Refreshing" : "Refresh"}
          </SecondaryButton>
        </div>
      </div>
      {error ? (
        <p className="notice mt-4" role="alert">
          {error}
        </p>
      ) : null}

      <section className="mt-5 grid grid-cols-3 gap-2.5 sm:gap-3" aria-label="Communication summary">
        {summary.map((stat, index) => (
          <div
            key={stat.label}
            className="stat-tile animate-rise"
            style={{ "--rise-delay": `${index * 50}ms` } as CSSProperties}
          >
            <span className={cn("icon-tile h-10 w-10", stat.tile)} aria-hidden="true">
              <stat.icon className="h-5 w-5" />
            </span>
            <span className="min-w-0">
              <span className="block text-lg font-bold tracking-tight tabular sm:text-xl">
                {stat.value}
              </span>
              <span className="block truncate text-caption font-semibold uppercase tracking-wide text-muted-foreground">
                {stat.label}
              </span>
            </span>
          </div>
        ))}
      </section>

      {scheduled.length ? (
        <>
          <div className="section-heading mt-8">
            <h2>Scheduled</h2>
            <span className="section-count">{scheduled.length}</span>
          </div>
          <div className="mt-3 grid gap-3">
            {scheduled.map((item, index) => {
              const meta = channels.find((entry) => entry.channel === item.channel);
              const Icon = meta?.icon ?? CalendarClock;
              return (
                <article
                  key={item.id}
                  className="panel animate-rise flex flex-col gap-2.5 p-3.5 sm:flex-row sm:items-center sm:gap-4"
                  style={{ "--rise-delay": `${Math.min(index, 12) * 30}ms` } as CSSProperties}
                >
                  <span
                    className={cn("icon-tile h-9 w-9 shrink-0", meta?.tile ?? "icon-tile-muted")}
                    aria-hidden="true"
                  >
                    <Icon className="h-4 w-4" />
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                      <p className="truncate text-sm font-semibold tracking-tight">
                        {item.subject || "Scheduled message"}
                      </p>
                      <span className="rounded-full border border-info-border bg-info-soft/60 px-2 py-0.5 text-[0.7rem] font-semibold uppercase tracking-[0.08em] text-info">
                        {item.sending ? "Sending" : "Scheduled"}
                      </span>
                    </div>
                    <p className="mt-0.5 truncate text-caption text-muted-foreground">
                      {meta?.label ?? item.channel} · {item.recipients} recipient
                      {item.recipients === 1 ? "" : "s"} · {item.service === "hotspot" ? "Hotspot" : "PPPoE"} ·{" "}
                      {item.at ?? ""}
                    </p>
                    <p className="mt-1 truncate text-xs leading-5 text-muted-foreground">
                      {item.message}
                    </p>
                  </div>
                  <div className="flex items-center gap-3 pl-12 sm:shrink-0 sm:items-end sm:pl-0">
                    <button
                      type="button"
                      disabled={item.sending || cancelling[item.id]}
                      onClick={() => cancelScheduled(item)}
                      className="text-sm font-medium text-destructive hover:underline disabled:opacity-60"
                    >
                      {cancelling[item.id] ? "Cancelling…" : "Cancel"}
                    </button>
                  </div>
                </article>
              );
            })}
          </div>
        </>
      ) : null}

      <div className="section-heading mt-8">
        <h2>Delivery log</h2>
        <span className="section-count">{dispatches.length}</span>
      </div>
      <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
        <div
          className="inline-flex max-w-full flex-wrap items-center gap-1 rounded-xl border border-border bg-surface-muted p-1"
          role="tablist"
          aria-label="Filter notifications"
        >
          {filters.map((item) => (
            <button
              key={item.filter}
              type="button"
              role="tab"
              aria-selected={filter === item.filter}
              onClick={() => setFilter(item.filter)}
              className={cn(
                "rounded-lg px-3 py-1.5 text-xs font-semibold transition duration-fast ease-out",
                filter === item.filter
                  ? "bg-surface text-foreground shadow-sm"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              {item.label}
            </button>
          ))}
        </div>
        {failedCount ? (
          <p className="text-xs font-semibold uppercase tracking-[0.08em] text-destructive">
            {failedCount} failed
          </p>
        ) : null}
      </div>
      {!loaded ? (
        <div className="mt-3 grid gap-3">
          {[0, 1, 2].map((index) => (
            <div key={index} className="panel flex items-center gap-4 p-4" aria-hidden="true">
              <div className="skeleton h-10 w-10 rounded-xl" />
              <div className="grid flex-1 gap-2">
                <div className="skeleton h-4 w-2/5" />
                <div className="skeleton h-3.5 w-3/5" />
              </div>
            </div>
          ))}
        </div>
      ) : visible.length === 0 ? (
        <div className="mt-3">
          <EmptyState
            icon={<Send />}
            title={filter === "all" ? "No notifications sent yet" : "Nothing matches this filter"}
            description={
              filter === "all"
                ? "SMS, WhatsApp, and email notifications sent through the active API show up here."
                : "Try another filter to see more notifications."
            }
          />
        </div>
      ) : (
        <>
          {/* ---- mobile & tablet: card list ---- */}
          <div className="mt-3 grid gap-3 lg:hidden">
            {visible.map((item, index) => {
              const meta = channels.find((entry) => entry.channel === item.channel);
              const Icon = meta?.icon ?? Send;
              const kind = recipientKinds[item.recipientKind];
              return (
                <article
                  key={item.id}
                  className="panel animate-rise flex flex-col gap-2.5 p-3.5 sm:flex-row sm:items-center sm:gap-4"
                  style={{ "--rise-delay": `${Math.min(index, 12) * 30}ms` } as CSSProperties}
                >
                  <span
                    className={cn("icon-tile h-9 w-9 shrink-0", meta?.tile ?? "icon-tile-muted")}
                    aria-hidden="true"
                  >
                    <Icon className="h-4 w-4" />
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                      <p className="truncate text-sm font-semibold tracking-tight">
                        {item.subject || "Notification"}
                      </p>
                      <StatusBadge tone={item.ok ? "active" : "error"}>
                        {item.ok ? "Sent" : "Failed"}
                      </StatusBadge>
                      {kind ? <StatusBadge tone={kind.tone}>{kind.label}</StatusBadge> : null}
                      {item.source === "company" ? (
                        <StatusBadge tone="neutral">Company API</StatusBadge>
                      ) : null}
                    </div>
                    <p className="mt-0.5 truncate text-caption text-muted-foreground">
                      {meta?.label ?? item.channel} → {recipientCaption(item)}
                    </p>
                    {item.employee || item.client ? (
                      <p className="mt-0.5 truncate text-caption text-muted-foreground">
                        {[
                          item.employee ? `Employee: ${item.employee}` : "",
                          item.client ? `Client: ${item.client}` : "",
                        ]
                          .filter(Boolean)
                          .join(" · ")}
                      </p>
                    ) : null}
                    {item.reason ? (
                      <p
                        className={cn(
                          "mt-1 text-xs leading-5",
                          item.ok ? "text-muted-foreground" : "text-destructive",
                        )}
                      >
                        {item.reason}
                      </p>
                    ) : null}
                    {resendNotes[item.id] ? (
                      <p className="mt-1 text-xs leading-5 text-muted-foreground">
                        {resendNotes[item.id]}
                      </p>
                    ) : null}
                  </div>
                  <div className="flex items-center gap-3 pl-12 sm:shrink-0 sm:flex-col sm:items-end sm:gap-1 sm:pl-0">
                    {!item.ok ? (
                      <button
                        type="button"
                        disabled={resending[item.id]}
                        onClick={() => resend(item)}
                        className="text-sm font-medium text-primary hover:underline disabled:opacity-60"
                      >
                        {resending[item.id] ? "Resending…" : "Resend"}
                      </button>
                    ) : null}
                    <span className="ml-auto text-xs tabular text-muted-foreground sm:ml-0">
                      {item.at ?? ""}
                    </span>
                  </div>
                </article>
              );
            })}
          </div>

          {/* ---- desktop: rows & columns ---- */}
          <div className="table-wrap mt-3 hidden lg:block">
            <table className="data-table min-w-[72rem]">
              <thead>
                <tr>
                  <th className="px-4 py-3 font-medium">Message</th>
                  <th className="px-4 py-3 font-medium">Recipient</th>
                  <th className="px-4 py-3 font-medium">Employee</th>
                  <th className="px-4 py-3 font-medium">Client</th>
                  <th className="px-4 py-3 font-medium">Status</th>
                  <th className="px-4 py-3 font-medium">Sent</th>
                  <th className="px-4 py-3 text-right font-medium">Actions</th>
                </tr>
              </thead>
              <tbody>
                {visible.map((item) => {
                  const meta = channels.find((entry) => entry.channel === item.channel);
                  const Icon = meta?.icon ?? Send;
                  const kind = recipientKinds[item.recipientKind];
                  return (
                    <tr key={item.id}>
                      <td className="px-4 py-3.5 align-top">
                        <div className="flex items-center gap-3">
                          <span
                            className={cn(
                              "icon-tile h-9 w-9 shrink-0",
                              meta?.tile ?? "icon-tile-muted",
                            )}
                            aria-hidden="true"
                          >
                            <Icon className="h-4 w-4" />
                          </span>
                          <div className="min-w-0">
                            <p className="truncate font-semibold text-foreground">
                              {item.subject || "Notification"}
                            </p>
                            <p className="mt-0.5 text-xs text-muted-foreground">
                              {meta?.label ?? item.channel}
                            </p>
                          </div>
                        </div>
                      </td>
                      <td className="px-4 py-3.5 align-top">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <p className="font-semibold text-foreground">
                            {item.recipientName || item.recipient || "Unknown recipient"}
                          </p>
                          {kind ? <StatusBadge tone={kind.tone}>{kind.label}</StatusBadge> : null}
                        </div>
                        {[item.recipientDetail, item.recipientName ? item.recipient : ""].some(
                          Boolean,
                        ) ? (
                          <p className="mt-0.5 text-xs text-muted-foreground">
                            {[item.recipientDetail, item.recipientName ? item.recipient : ""]
                              .filter(Boolean)
                              .join(" · ")}
                          </p>
                        ) : null}
                      </td>
                      <td className="px-4 py-3.5 align-top">
                        {item.employee ? (
                          <p className="font-medium text-foreground">{item.employee}</p>
                        ) : (
                          <span className="text-muted-foreground">—</span>
                        )}
                      </td>
                      <td className="px-4 py-3.5 align-top">
                        {item.client ? (
                          <p className="font-medium text-foreground">{item.client}</p>
                        ) : (
                          <span className="text-muted-foreground">—</span>
                        )}
                      </td>
                      <td className="px-4 py-3.5 align-top">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <StatusBadge tone={item.ok ? "active" : "error"}>
                            {item.ok ? "Sent" : "Failed"}
                          </StatusBadge>
                          {item.source === "company" ? (
                            <StatusBadge tone="neutral">Company API</StatusBadge>
                          ) : null}
                        </div>
                        {item.reason ? (
                          <p
                            className={cn(
                              "mt-1 max-w-72 text-xs leading-5",
                              item.ok ? "text-muted-foreground" : "text-destructive",
                            )}
                          >
                            {item.reason}
                          </p>
                        ) : null}
                        {resendNotes[item.id] ? (
                          <p className="mt-1 max-w-72 text-xs leading-5 text-muted-foreground">
                            {resendNotes[item.id]}
                          </p>
                        ) : null}
                      </td>
                      <td className="whitespace-nowrap px-4 py-3.5 align-top text-xs tabular text-muted-foreground">
                        {item.at ?? ""}
                      </td>
                      <td className="px-4 py-3.5 text-right align-top">
                        {!item.ok ? (
                          <button
                            type="button"
                            disabled={resending[item.id]}
                            onClick={() => resend(item)}
                            className="text-sm font-medium text-primary hover:underline disabled:opacity-60"
                          >
                            {resending[item.id] ? "Resending…" : "Resend"}
                          </button>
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
        </>
      )}
      <ComposeMessageDialog
        open={composeOpen}
        onClose={() => setComposeOpen(false)}
        onDone={load}
      />
    </div>
  );
}
