import { useCallback, useEffect, useState } from "react";
import { Navigate, useNavigate } from "react-router-dom";
import { Mail, MessageCircle, MessageSquareText, Send, type LucideIcon } from "lucide-react";
import {
  type Channel,
  type CommunicationRecord,
} from "@/components/communication/CommunicationFields";
import { SecondaryButton } from "@/components/ui/Buttons";
import { EmptyState } from "@/components/ui/EmptyState";
import { LiveLoad } from "@/components/ui/LiveLoad";
import { PageHeader } from "@/components/ui/DetailGrid";
import { usePageMeta } from "@/hooks/usePageMeta";
import { ApiRequestError, apiRequest } from "@/lib/api";
import { employeePage } from "@/lib/employees";
import { cn } from "@/lib/cn";
import { useEmployeeAuth } from "@/providers/EmployeeAuthProvider";

type Dispatch = {
  id: string;
  channel: Channel;
  source: string;
  recipient: string;
  subject: string;
  detail: string;
  ok: boolean;
  reason: string;
  at: string | null;
  client: string;
};

type StatusPayload = {
  channels: Record<Channel, CommunicationRecord | null>;
  dispatches: Dispatch[];
};

type ConnectionCheck = { state: "idle" | "checking" | "ok" | "failed"; reason: string };

const idleCheck: ConnectionCheck = { state: "idle", reason: "" };

const channels: { channel: Channel; label: string; icon: LucideIcon }[] = [
  { channel: "sms", label: "SMS", icon: MessageSquareText },
  { channel: "whatsapp", label: "WhatsApp", icon: MessageCircle },
  { channel: "email", label: "Email", icon: Mail },
];

const channelChips: Record<Channel, string> = {
  sms: "bg-emerald-500/10 text-emerald-500",
  whatsapp: "bg-sky-500/10 text-sky-500",
  email: "bg-violet-500/10 text-violet-500",
};

type Filter = "all" | Channel | "failed";

const filters: { filter: Filter; label: string }[] = [
  { filter: "all", label: "All" },
  { filter: "sms", label: "SMS" },
  { filter: "whatsapp", label: "WhatsApp" },
  { filter: "email", label: "Email" },
  { filter: "failed", label: "Failed" },
];

export function CompanyCommunicationStatusPage() {
  const navigate = useNavigate();
  const { employee, ready } = useEmployeeAuth();
  usePageMeta(
    "COMPANY COMMUNICATION STATUS — ISP CENTRIC",
    "Delivery status for the company SMS, WhatsApp, and email gateways.",
  );
  const [payload, setPayload] = useState<StatusPayload | null>(null);
  const [checks, setChecks] = useState<Record<Channel, ConnectionCheck>>({
    sms: idleCheck,
    whatsapp: idleCheck,
    email: idleCheck,
  });
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [filter, setFilter] = useState<Filter>("all");
  const [resending, setResending] = useState<Record<string, boolean>>({});
  const [resendNotes, setResendNotes] = useState<Record<string, string>>({});

  const testConnection = useCallback((channel: Channel) => {
    setChecks((current) => ({ ...current, [channel]: { state: "checking", reason: "" } }));
    apiRequest<{ test: { connected: boolean; reason: string } }>(
      "/api/employee/company/communications/test",
      { method: "POST", body: JSON.stringify({ channel }) },
    )
      .then((body) => {
        setChecks((current) => ({
          ...current,
          [channel]: body.test.connected
            ? { state: "ok", reason: body.test.reason }
            : { state: "failed", reason: body.test.reason },
        }));
      })
      .catch((cause: unknown) => {
        setChecks((current) => ({
          ...current,
          [channel]: {
            state: "failed",
            reason:
              cause instanceof ApiRequestError
                ? cause.message
                : "The connection test could not be completed.",
          },
        }));
      });
  }, []);

  const load = useCallback(() => {
    apiRequest<StatusPayload>("/api/employee/company/communications/status")
      .then((body) => {
        setPayload(body);
        setLoaded(true);
        setError("");
        for (const item of channels) {
          if (body.channels[item.channel]) {
            testConnection(item.channel);
          } else {
            setChecks((current) => ({ ...current, [item.channel]: idleCheck }));
          }
        }
      })
      .catch((cause: unknown) => {
        setLoaded(true);
        setError(
          cause instanceof Error ? cause.message : "The communication status could not be loaded.",
        );
      })
      .finally(() => setRefreshing(false));
  }, [testConnection]);

  const resend = useCallback(
    (item: Dispatch) => {
      setResending((current) => ({ ...current, [item.id]: true }));
      setResendNotes((current) => ({ ...current, [item.id]: "" }));
      apiRequest<{ resend: { ok: boolean; reason: string } }>(
        "/api/employee/company/communications/resend",
        { method: "POST", body: JSON.stringify({ id: item.id }) },
      )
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

  useEffect(() => {
    if (!employee || employee.status !== "approved") return;
    load();
  }, [load, employee]);

  if (!ready) {
    return <LiveLoad label="Loading account" />;
  }

  if (!employee) {
    return <Navigate to="/employee/login" replace />;
  }

  if (employee.status !== "approved") {
    return <Navigate to="/employee/account" replace />;
  }

  const dispatches = payload?.dispatches ?? [];
  const visible = dispatches.filter((item) =>
    filter === "all" ? true : filter === "failed" ? !item.ok : item.channel === filter,
  );
  const failedCount = dispatches.filter((item) => !item.ok).length;

  return (
    <div className="page-shell py-8">
      <PageHeader title="Communication status" />
      <div className="mb-6 flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="text-[0.7rem] font-semibold uppercase tracking-[0.16em] text-muted-foreground">
            Settings · Communication settings
          </p>
          <h2 className="mt-2 text-2xl font-semibold tracking-tight text-foreground">
            Communication status
          </h2>
          <p className="mt-1 text-sm text-muted-foreground">
            The company gateways and every notification ISP accounts asked them to deliver.
          </p>
        </div>
        <SecondaryButton
          type="button"
          disabled={refreshing}
          onClick={() => {
            setRefreshing(true);
            load();
          }}
        >
          {refreshing ? "Refreshing…" : "Refresh"}
        </SecondaryButton>
      </div>
      {error ? (
        <p className="notice" role="alert">
          {error}
        </p>
      ) : null}

      <div className="grid gap-4 md:grid-cols-3">
        {channels.map((item) => {
          const record = payload?.channels[item.channel] ?? null;
          const check = checks[item.channel];
          const Icon = item.icon;
          const off = record ? record.enabled === false : false;
          return (
            <div key={item.channel} className="form-card grid content-start gap-3">
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-2 font-semibold text-foreground">
                  <Icon className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
                  {item.label} gateway
                </span>
                {record ? (
                  <span className="rounded-full bg-surface-muted px-2.5 py-0.5 text-[0.7rem] font-semibold uppercase tracking-[0.08em] text-muted-foreground">
                    Company API
                  </span>
                ) : null}
              </div>
              <div className="flex flex-wrap items-center gap-2" role="status">
                {!record ? (
                  <span className="rounded-full bg-surface-muted px-2.5 py-0.5 text-[0.7rem] font-semibold uppercase tracking-[0.08em] text-muted-foreground">
                    Not set up
                  </span>
                ) : off ? (
                  <span className="rounded-full bg-surface-muted px-2.5 py-0.5 text-[0.7rem] font-semibold uppercase tracking-[0.08em] text-muted-foreground">
                    Turned off
                  </span>
                ) : check.state === "ok" ? (
                  <span className="rounded-full border border-success-border bg-success-soft/70 px-2.5 py-0.5 text-[0.7rem] font-semibold uppercase tracking-[0.08em] text-success">
                    Connected
                  </span>
                ) : check.state === "failed" ? (
                  <span className="rounded-full border border-destructive/30 bg-destructive/10 px-2.5 py-0.5 text-[0.7rem] font-semibold uppercase tracking-[0.08em] text-destructive">
                    Not connected
                  </span>
                ) : check.state === "checking" ? (
                  <span className="rounded-full bg-surface-muted px-2.5 py-0.5 text-[0.7rem] font-semibold uppercase tracking-[0.08em] text-muted-foreground">
                    Checking
                  </span>
                ) : null}
                <span
                  className={cn(
                    "text-sm",
                    check.state === "failed" && !off ? "text-destructive" : "text-muted-foreground",
                  )}
                >
                  {!record
                    ? `Set up the company ${item.label} gateway to start sending.`
                    : off
                      ? `The ${item.label} channel is turned off.`
                      : check.state === "ok"
                        ? check.reason || "The API endpoint answered."
                        : check.state === "failed"
                          ? check.reason
                          : check.state === "checking"
                            ? "Checking the connection…"
                            : "Connection not tested yet."}
                </span>
              </div>
              <button
                type="button"
                onClick={() => navigate(employeePage(employee, `/company-settings/communications/${item.channel}`))}
                className="text-sm font-medium text-primary hover:underline"
              >
                Open {item.label} settings →
              </button>
            </div>
          );
        })}
      </div>

      <div className="mt-8">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
          <h3 className="text-lg font-semibold tracking-tight text-foreground">
            Notifications
            {failedCount ? (
              <span className="ml-2 rounded-full border border-destructive/30 bg-destructive/10 px-2 py-0.5 text-[0.7rem] font-semibold uppercase tracking-[0.08em] text-destructive">
                {failedCount} failed
              </span>
            ) : null}
          </h3>
          <div className="flex flex-wrap gap-1.5" role="tablist" aria-label="Filter notifications">
            {filters.map((item) => (
              <button
                key={item.filter}
                type="button"
                role="tab"
                aria-selected={filter === item.filter}
                onClick={() => setFilter(item.filter)}
                className={cn(
                  "rounded-full border px-3 py-1 text-xs font-semibold transition duration-fast ease-out",
                  filter === item.filter
                    ? "border-primary bg-primary/10 text-primary"
                    : "border-border text-muted-foreground hover:border-input hover:text-foreground",
                )}
              >
                {item.label}
              </button>
            ))}
          </div>
        </div>
        {!loaded ? (
          <LiveLoad label="Loading notifications" />
        ) : visible.length === 0 ? (
          <EmptyState
            icon={<Send />}
            title={filter === "all" ? "No notifications sent yet" : "Nothing matches this filter"}
            description={
              filter === "all"
                ? "Notifications sent through the company gateways show up here."
                : "Try another filter to see more notifications."
            }
          />
        ) : (
          <ul className="grid gap-2">
            {visible.map((item) => {
              const label = channels.find((entry) => entry.channel === item.channel)?.label ?? item.channel;
              return (
                <li
                  key={item.id}
                  className="rounded-xl border border-border bg-surface px-4 py-3"
                >
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
                    <span
                      className={cn(
                        "rounded-full px-2 py-0.5 text-[0.7rem] font-semibold uppercase tracking-[0.08em]",
                        channelChips[item.channel] ?? "bg-surface-muted text-muted-foreground",
                      )}
                    >
                      {label}
                    </span>
                    {item.ok ? (
                      <span className="rounded-full border border-success-border bg-success-soft/70 px-2 py-0.5 text-[0.7rem] font-semibold uppercase tracking-[0.08em] text-success">
                        Sent
                      </span>
                    ) : (
                      <span className="rounded-full border border-destructive/30 bg-destructive/10 px-2 py-0.5 text-[0.7rem] font-semibold uppercase tracking-[0.08em] text-destructive">
                        Failed
                      </span>
                    )}
                    <span className="font-medium text-foreground">{item.subject || "Notification"}</span>
                    <span className="text-sm text-muted-foreground">
                      → {item.recipient || "unknown recipient"}
                    </span>
                    {item.client ? (
                      <span className="rounded-full bg-surface-muted px-2 py-0.5 text-[0.7rem] font-semibold uppercase tracking-[0.08em] text-muted-foreground">
                        {item.client}
                      </span>
                    ) : null}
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
                    <span className="ml-auto text-xs tabular text-muted-foreground">{item.at ?? ""}</span>
                  </div>
                  {item.reason ? (
                    <p className={cn("mt-1.5 text-sm", item.ok ? "text-muted-foreground" : "text-destructive")}>
                      {item.reason}
                    </p>
                  ) : null}
                  {resendNotes[item.id] ? (
                    <p className="mt-1 text-sm text-muted-foreground">{resendNotes[item.id]}</p>
                  ) : null}
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}
