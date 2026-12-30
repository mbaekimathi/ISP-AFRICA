import { useCallback, useEffect, useState } from "react";
import { Navigate } from "react-router-dom";
import { Bell, Search, Send, UserCog, Users, Wifi, WifiOff, type LucideIcon } from "lucide-react";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { SoundAlertsCard } from "@/components/ui/SoundAlertsCard";
import { LiveLoad } from "@/components/ui/LiveLoad";
import { PageHeader } from "@/components/ui/DetailGrid";
import { FormField, FormPicker } from "@/components/ui/FormField";
import { NotificationEventList } from "@/components/notifications/NotificationEventList";
import { usePageMeta } from "@/hooks/usePageMeta";
import { ApiRequestError, apiRequest } from "@/lib/api";
import { cn } from "@/lib/cn";
import {
  clientNotificationEvents,
  employeeNotificationEvents,
  hotspotNotificationEvents,
  meNotificationEvents,
  type IspClientNotificationKey,
  type IspEmployeeNotificationKey,
  type IspHotspotNotificationKey,
  type IspMeNotificationKey,
} from "@/lib/notificationMessages";
import { SMS_PROVIDER_LABELS, type SmsProvider } from "@/components/communication/CommunicationFields";
import { clientStaffRoles, type ClientStaffRole } from "@/lib/clientStaff";
import { useAuth } from "@/providers/AuthProvider";

type NotificationSettings = Record<IspMeNotificationKey, boolean>;
type ClientNotificationSettings = Record<IspClientNotificationKey, boolean>;
type HotspotNotificationSettings = Record<IspHotspotNotificationKey, boolean>;
type EmployeeRoleSettings = Record<IspEmployeeNotificationKey, boolean>;
type EmployeeNotificationSettings = Record<ClientStaffRole, EmployeeRoleSettings>;
type Audience = "me" | "client" | "hotspot" | "employee" | "custom";
type MessageMap<T extends string> = Partial<Record<T, string>>;

type MessageClient = { id: string; name: string; phone: string };
type MessageRouter = { id: string; name: string; clients: MessageClient[] };
type MessageRecipients = {
  pppoe?: { routers: MessageRouter[] };
  routers?: MessageRouter[];
  sms: { ready: boolean; mode: string; provider: string; sender: string };
};

type NotificationsPayload = {
  notifications: NotificationSettings;
  clientNotifications?: ClientNotificationSettings;
  hotspotNotifications?: HotspotNotificationSettings;
  employeeNotifications?: EmployeeNotificationSettings;
  notificationMessages?: MessageMap<IspMeNotificationKey>;
  clientNotificationMessages?: MessageMap<IspClientNotificationKey>;
  hotspotNotificationMessages?: MessageMap<IspHotspotNotificationKey>;
  employeeNotificationMessages?: MessageMap<IspEmployeeNotificationKey>;
  notificationOptions?: {
    massDisconnect?: { count?: number; windowMinutes?: number };
  };
};

const meDefaults: NotificationSettings = {
  mikrotikOnboarded: true,
  mikrotikUnreachable: true,
  mikrotikNoInternet: true,
  clientCannotSurf: true,
  clientsMoved: true,
  massDisconnect: true,
  uplinkRenewalNear: true,
  usageLimitHit: true,
  subscriptionEnding: true,
  communicationsFailed: true,
  paymentsFailed: true,
  serverUnreachable: true,
};

const clientDefaults: ClientNotificationSettings = {
  accountCreated: true,
  ticketReceived: true,
  technicianAssigned: true,
  ticketUpdated: true,
  ticketResolved: true,
  ticketFailed: true,
  subscriptionEnding: true,
  subscriptionExpired: true,
  paymentReceived: true,
  accountActivated: true,
  accountPaused: true,
  accessAdjusted: true,
  maintenance: true,
};

const hotspotDefaults: HotspotNotificationSettings = {
  sessionEnding: true,
  sessionExpired: true,
  paymentReceived: true,
  voucherActivated: true,
  maintenance: true,
};

const employeeRoleDefaults: EmployeeRoleSettings = {
  employeeWelcome: true,
  ticketAssigned: true,
  ticketUpdated: true,
  clientOnline: true,
  clientCannotSurf: true,
  clientExpired: true,
};

const employeeDefaults: EmployeeNotificationSettings = Object.fromEntries(
  clientStaffRoles.map((role) => [role.value, { ...employeeRoleDefaults }]),
) as EmployeeNotificationSettings;

const audiences: { id: Audience; label: string; caption: string; title: string; icon: LucideIcon }[] = [
  { id: "me", label: "My alerts", caption: "Push · in-app feed", title: "Notify me when", icon: Bell },
  { id: "client", label: "PPPoE clients", caption: "Automatic SMS", title: "Notify clients when", icon: Users },
  { id: "hotspot", label: "Hotspot clients", caption: "Automatic SMS", title: "Notify hotspot clients when", icon: Wifi },
  { id: "employee", label: "Employees", caption: "SMS · per role", title: "Notify employees when", icon: UserCog },
  { id: "custom", label: "Custom message", caption: "One-off SMS", title: "Send a custom message", icon: Send },
];

function enabledCount(values: Record<string, boolean>) {
  return Object.values(values).filter(Boolean).length;
}

function CustomMessagePanel() {
  const [recipients, setRecipients] = useState<MessageRecipients | null>(null);
  const [selected, setSelected] = useState<Record<string, boolean>>({});
  const [message, setMessage] = useState("");
  const [filter, setFilter] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [pending, setPending] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [openRouters, setOpenRouters] = useState<Record<string, boolean>>({});

  useEffect(() => {
    let stopped = false;
    apiRequest<MessageRecipients>("/api/notifications/message-recipients")
      .then((body) => {
        if (stopped) return;
        setRecipients(body);
        const routers = body.pppoe?.routers ?? body.routers ?? [];
        setOpenRouters(Object.fromEntries(routers.map((router) => [router.id, true])));
        setLoaded(true);
      })
      .catch((cause: unknown) => {
        if (!stopped) {
          setLoaded(true);
          setError(cause instanceof Error ? cause.message : "Clients could not be loaded.");
        }
      });
    return () => {
      stopped = true;
    };
  }, []);

  const routers = recipients?.pppoe?.routers ?? recipients?.routers ?? [];
  const query = filter.trim().toLowerCase();
  const visibleRouters = query
    ? routers
        .map((router) => ({
          ...router,
          clients: router.clients.filter(
            (client) =>
              client.name.toLowerCase().includes(query) || client.phone.toLowerCase().includes(query),
          ),
        }))
        .filter((router) => router.clients.length > 0)
    : routers;
  const selectedIds = Object.entries(selected)
    .filter(([, on]) => on)
    .map(([id]) => id);
  const totalClients = routers.reduce((sum, router) => sum + router.clients.length, 0);

  function toggleClient(id: string, on: boolean) {
    setSelected((current) => ({ ...current, [id]: on }));
  }

  function toggleRouter(router: MessageRouter, on: boolean) {
    setSelected((current) => {
      const next = { ...current };
      for (const client of router.clients) next[client.id] = on;
      return next;
    });
  }

  function routerState(router: MessageRouter) {
    const count = router.clients.filter((client) => selected[client.id]).length;
    return {
      count,
      all: router.clients.length > 0 && count === router.clients.length,
      some: count > 0 && count < router.clients.length,
    };
  }

  const provider = (recipients?.sms.provider || "custom") as SmsProvider;

  return (
    <div className="grid gap-5">
      <p className="text-sm leading-6 text-muted-foreground">
        Type a custom SMS and choose PPPoE clients by MikroTik. Messages use the SMS gateway set
        under Communications
        {recipients?.sms.ready
          ? ` (${SMS_PROVIDER_LABELS[provider] || "SMS"}${recipients.sms.sender ? ` · ${recipients.sms.sender}` : ""}, ${
              recipients.sms.mode === "company" ? "company API" : "your API"
            })`
          : ""}
        .
      </p>
      {!recipients?.sms.ready && loaded ? (
        <p className="notice" role="status">
          Set up and enable an SMS gateway under Communications before sending.
        </p>
      ) : null}
      {error ? (
        <p className="notice" role="alert">
          {error}
        </p>
      ) : null}
      {notice ? (
        <p className="notice border-success-border bg-success-soft/60" role="status">
          {notice}
        </p>
      ) : null}

      <FormField id="custom-message" label="Message" hint={`${message.length}/640 characters`}>
        <textarea
          id="custom-message"
          className="field min-h-28 resize-y"
          maxLength={640}
          value={message}
          placeholder="Write the SMS clients should receive…"
          onChange={(event) => setMessage(event.target.value)}
        />
      </FormField>

      <div className="grid gap-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-sm font-semibold text-foreground">
            Recipients
            <span className="ml-2 rounded-full border border-border bg-surface-muted px-2 py-0.5 text-caption font-semibold text-muted-foreground">
              {selectedIds.length} of {totalClients} selected
            </span>
          </p>
          <div className="flex flex-wrap gap-2">
            <SecondaryButton
              type="button"
              disabled={!routers.length}
              onClick={() => {
                const next: Record<string, boolean> = {};
                for (const router of routers) {
                  for (const client of router.clients) next[client.id] = true;
                }
                setSelected(next);
              }}
            >
              Select all
            </SecondaryButton>
            <SecondaryButton type="button" disabled={!selectedIds.length} onClick={() => setSelected({})}>
              Clear
            </SecondaryButton>
          </div>
        </div>
        {routers.length ? (
          <div className="relative">
            <Search
              className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"
              aria-hidden="true"
            />
            <input
              type="search"
              className="field pl-9"
              placeholder="Filter clients by name or phone…"
              value={filter}
              onChange={(event) => setFilter(event.target.value)}
            />
          </div>
        ) : null}
      </div>

      <div className="grid max-h-[28rem] gap-3 overflow-y-auto pr-1">
        {!loaded ? <LiveLoad label="Loading clients" /> : null}
        {loaded && !routers.length ? (
          <p className="text-sm text-muted-foreground">No PPPoE clients with phone numbers yet.</p>
        ) : null}
        {loaded && routers.length > 0 && !visibleRouters.length ? (
          <p className="text-sm text-muted-foreground">No clients match “{filter.trim()}”.</p>
        ) : null}
        {visibleRouters.map((router) => {
          const state = routerState(router);
          const open = openRouters[router.id] ?? true;
          return (
            <section key={router.id} className="overflow-hidden rounded-xl border border-border">
              <div className="flex items-center gap-3 border-b border-border/70 bg-surface-muted/40 px-3 py-2">
                <input
                  type="checkbox"
                  className="h-4 w-4"
                  checked={state.all}
                  ref={(node) => {
                    if (node) node.indeterminate = state.some;
                  }}
                  onChange={(event) => toggleRouter(router, event.target.checked)}
                  aria-label={`Select all on ${router.name}`}
                />
                <button
                  type="button"
                  className="flex min-w-0 flex-1 items-center justify-between gap-2 text-left"
                  onClick={() => setOpenRouters((current) => ({ ...current, [router.id]: !open }))}
                >
                  <span className="truncate text-sm font-semibold text-foreground">{router.name}</span>
                  <span className="shrink-0 text-caption text-muted-foreground">
                    {state.count}/{router.clients.length}
                  </span>
                </button>
              </div>
              {open ? (
                <ul className="divide-y divide-border/60">
                  {router.clients.map((client) => (
                    <li key={client.id}>
                      <label className="flex cursor-pointer items-center gap-3 px-3 py-2 transition-colors duration-fast ease-out hover:bg-surface-muted/30">
                        <input
                          type="checkbox"
                          className="h-4 w-4"
                          checked={Boolean(selected[client.id])}
                          onChange={(event) => toggleClient(client.id, event.target.checked)}
                        />
                        <span className="min-w-0 flex-1">
                          <span className="block truncate text-sm font-medium text-foreground">{client.name}</span>
                          <span className="block truncate text-caption text-muted-foreground">{client.phone}</span>
                        </span>
                      </label>
                    </li>
                  ))}
                </ul>
              ) : null}
            </section>
          );
        })}
      </div>

      <div>
        <PrimaryButton
          type="button"
          disabled={pending || !loaded || !recipients?.sms.ready || !message.trim() || !selectedIds.length}
          onClick={() => {
            setError("");
            setNotice("");
            setPending(true);
            apiRequest<{ sent: number; failed: number }>("/api/notifications/message", {
              method: "POST",
              body: JSON.stringify({
                message: message.trim(),
                service: "pppoe",
                subscriberIds: selectedIds,
              }),
            })
              .then((body) => {
                setNotice(
                  body.failed
                    ? `Sent to ${body.sent} client${body.sent === 1 ? "" : "s"}; ${body.failed} failed.`
                    : `Sent to ${body.sent} client${body.sent === 1 ? "" : "s"}.`,
                );
              })
              .catch((cause: unknown) => {
                setError(
                  cause instanceof ApiRequestError
                    ? cause.message
                    : cause instanceof Error
                      ? cause.message
                      : "The message could not be sent.",
                );
              })
              .finally(() => setPending(false));
          }}
        >
          <Send className="h-4 w-4" aria-hidden="true" />
          {pending ? "Sending…" : `Send SMS${selectedIds.length ? ` (${selectedIds.length})` : ""}`}
        </PrimaryButton>
      </div>
    </div>
  );
}

export function IspNotificationSettingsPage() {
  const { user, ready } = useAuth();
  usePageMeta(
    "ISP NOTIFICATION SETTINGS — ISP CENTRIC",
    "Choose which events should notify this account and its clients.",
  );
  const [audience, setAudience] = useState<Audience>("me");
  const [toggles, setToggles] = useState<NotificationSettings>(meDefaults);
  const [clientToggles, setClientToggles] = useState<ClientNotificationSettings>(clientDefaults);
  const [hotspotToggles, setHotspotToggles] = useState<HotspotNotificationSettings>(hotspotDefaults);
  const [employeeToggles, setEmployeeToggles] = useState<EmployeeNotificationSettings>(employeeDefaults);
  const [employeeRole, setEmployeeRole] = useState<ClientStaffRole>("isp-technician");
  const [messages, setMessages] = useState<MessageMap<IspMeNotificationKey>>({});
  const [clientMessages, setClientMessages] = useState<MessageMap<IspClientNotificationKey>>({});
  const [hotspotMessages, setHotspotMessages] = useState<MessageMap<IspHotspotNotificationKey>>({});
  const [employeeMessages, setEmployeeMessages] = useState<MessageMap<IspEmployeeNotificationKey>>({});
  const [savingMessageKey, setSavingMessageKey] = useState<string | null>(null);
  const [disconnectAlert, setDisconnectAlert] = useState({ count: "5", windowMinutes: "5" });
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [pending, setPending] = useState(false);
  const [loaded, setLoaded] = useState(false);

  const apply = useCallback((body: NotificationsPayload) => {
    setToggles({ ...meDefaults, ...body.notifications });
    setClientToggles({ ...clientDefaults, ...(body.clientNotifications ?? {}) });
    setHotspotToggles({ ...hotspotDefaults, ...(body.hotspotNotifications ?? {}) });
    setEmployeeToggles(
      Object.fromEntries(
        clientStaffRoles.map((role) => [
          role.value,
          { ...employeeRoleDefaults, ...(body.employeeNotifications?.[role.value] ?? {}) },
        ]),
      ) as EmployeeNotificationSettings,
    );
    setMessages(body.notificationMessages ?? {});
    setClientMessages(body.clientNotificationMessages ?? {});
    setHotspotMessages(body.hotspotNotificationMessages ?? {});
    setEmployeeMessages(body.employeeNotificationMessages ?? {});
    const mass = body.notificationOptions?.massDisconnect;
    setDisconnectAlert({
      count: String(mass?.count ?? 5),
      windowMinutes: String(mass?.windowMinutes ?? 5),
    });
    setLoaded(true);
  }, []);

  useEffect(() => {
    if (!user || user.status !== "approved") return;
    let stopped = false;
    apiRequest<NotificationsPayload>("/api/notifications")
      .then((body) => {
        if (!stopped) apply(body);
      })
      .catch((cause: unknown) => {
        if (!stopped) {
          setLoaded(true);
          setError(cause instanceof Error ? cause.message : "Notification settings could not be loaded.");
        }
      });
    return () => {
      stopped = true;
    };
  }, [apply, user]);

  async function saveMessage(
    scope: "me" | "client" | "hotspot" | "employee",
    key: string,
    message: string | null,
  ) {
    setSavingMessageKey(key);
    try {
      const body = await apiRequest<NotificationsPayload>("/api/notifications/messages", {
        method: "POST",
        body: JSON.stringify({ audience: scope, key, message }),
      });
      apply(body);
      setNotice("Notification message saved.");
    } finally {
      setSavingMessageKey(null);
    }
  }

  if (!ready) {
    return <LiveLoad label="Loading account" />;
  }

  if (!user) {
    return <Navigate to="/login" replace />;
  }

  if (user.status !== "approved") {
    return <Navigate to="/account" replace />;
  }

  const audienceCounts: Record<Exclude<Audience, "custom">, { on: number; total: number }> = {
    me: { on: enabledCount(toggles), total: meNotificationEvents.length },
    client: { on: enabledCount(clientToggles), total: clientNotificationEvents.length },
    hotspot: { on: enabledCount(hotspotToggles), total: hotspotNotificationEvents.length },
    employee: {
      on: enabledCount(employeeToggles[employeeRole] ?? employeeRoleDefaults),
      total: employeeNotificationEvents.length,
    },
  };
  const totalSwitches =
    meNotificationEvents.length +
    clientNotificationEvents.length +
    hotspotNotificationEvents.length +
    clientStaffRoles.length * employeeNotificationEvents.length;
  const enabledTotal =
    enabledCount(toggles) +
    enabledCount(clientToggles) +
    enabledCount(hotspotToggles) +
    clientStaffRoles.reduce(
      (sum, role) => sum + enabledCount(employeeToggles[role.value] ?? employeeRoleDefaults),
      0,
    );

  const active = audiences.find((item) => item.id === audience) ?? audiences[0];
  const ActiveIcon = active.icon;
  const saveLabel =
    audience === "hotspot"
      ? "Save hotspot notifications"
      : audience === "client"
        ? "Save client notifications"
        : audience === "employee"
          ? "Save employee notifications"
          : "Save notification settings";

  function saveSettings() {
    setError("");
    setNotice("");
    setPending(true);
    apiRequest<NotificationsPayload>("/api/notifications", {
      method: "POST",
      body: JSON.stringify({
        notifications: toggles,
        clientNotifications: clientToggles,
        hotspotNotifications: hotspotToggles,
        employeeNotifications: employeeToggles,
        notificationOptions: {
          massDisconnect: {
            count: Number(disconnectAlert.count) || 0,
            windowMinutes: Number(disconnectAlert.windowMinutes) || 0,
          },
        },
      }),
    })
      .then((body) => {
        apply(body);
        setNotice(
          audience === "hotspot"
            ? "Hotspot notification settings saved."
            : audience === "client"
              ? "Client notification settings saved."
              : audience === "employee"
                ? "Employee notification settings saved."
                : "Notification settings saved.",
        );
      })
      .catch((cause: unknown) => {
        setError(cause instanceof Error ? cause.message : "Notification settings could not be saved.");
      })
      .finally(() => setPending(false));
  }

  const cardHeader = (
    <header className="flex items-center gap-3 border-b border-border/70 bg-surface-muted/40 px-5 py-4">
      <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-primary/10 text-primary">
        <ActiveIcon className="h-5 w-5" aria-hidden="true" />
      </span>
      <div className="min-w-0 flex-1">
        <h2 className="text-base font-semibold leading-6 text-foreground">{active.title}</h2>
        <p className="text-caption text-muted-foreground">{active.caption}</p>
      </div>
      {audience !== "custom" ? (
        <span className="shrink-0 rounded-full border border-border bg-surface px-2 py-0.5 text-caption font-semibold text-muted-foreground">
          {audienceCounts[audience].on} of {audienceCounts[audience].total} on
        </span>
      ) : null}
    </header>
  );

  const cardBody = (
    <div className="grid gap-5 p-5">
      {audience !== "custom" && error ? (
        <p className="notice" role="alert">
          {error}
        </p>
      ) : null}
      {audience !== "custom" && notice ? (
        <p className="notice border-success-border bg-success-soft/60" role="status">
          {notice}
        </p>
      ) : null}

      {audience === "me" ? (
        <>
          <NotificationEventList
            items={meNotificationEvents}
            values={toggles}
            messages={messages}
            savingKey={savingMessageKey as IspMeNotificationKey | null}
            onToggle={(key, enabled) => setToggles((current) => ({ ...current, [key]: enabled }))}
            onSaveMessage={(key, message) => saveMessage("me", key, message)}
            intro="Alerts for this ISP account — shown in the notifications feed and optional push sound. Use view to preview, then add or edit the message."
          />
          <div
            className={cn(
              "grid gap-3 rounded-xl border px-4 py-4 sm:grid-cols-[auto_minmax(0,1fr)] sm:items-start",
              toggles.massDisconnect
                ? "border-primary/40 bg-primary/[0.05]"
                : "border-border bg-surface-muted/30",
            )}
          >
            <span
              className={cn(
                "flex h-9 w-9 items-center justify-center rounded-lg border",
                toggles.massDisconnect
                  ? "border-primary/30 bg-surface text-primary"
                  : "border-border bg-surface text-muted-foreground",
              )}
            >
              <WifiOff className="h-4 w-4" aria-hidden="true" />
            </span>
            <div className="grid gap-3">
              <div>
                <p className="text-sm font-semibold text-foreground">Mass disconnect threshold</p>
                <p className="mt-0.5 text-sm leading-5 text-muted-foreground">
                  How many client routers must drop together before the “Many client routers drop
                  at once” alert fires. One client going offline — or drops spread over time —
                  stays silent.
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2 text-sm text-foreground">
                <label htmlFor="mass-disconnect-count">Alert me when</label>
                <input
                  id="mass-disconnect-count"
                  type="number"
                  min={2}
                  max={500}
                  required
                  className="field w-20 text-center"
                  value={disconnectAlert.count}
                  onChange={(event) =>
                    setDisconnectAlert((current) => ({ ...current, count: event.target.value }))
                  }
                />
                <label htmlFor="mass-disconnect-minutes">or more clients disconnect within</label>
                <input
                  id="mass-disconnect-minutes"
                  type="number"
                  min={1}
                  max={60}
                  required
                  className="field w-20 text-center"
                  value={disconnectAlert.windowMinutes}
                  onChange={(event) =>
                    setDisconnectAlert((current) => ({
                      ...current,
                      windowMinutes: event.target.value,
                    }))
                  }
                />
                <span>minutes.</span>
              </div>
            </div>
          </div>
        </>
      ) : null}
      {audience === "client" ? (
        <NotificationEventList
          items={clientNotificationEvents}
          values={clientToggles}
          messages={clientMessages}
          savingKey={savingMessageKey as IspClientNotificationKey | null}
          onToggle={(key, enabled) => setClientToggles((current) => ({ ...current, [key]: enabled }))}
          onSaveMessage={(key, message) => saveMessage("client", key, message)}
          intro="Automatic SMS to PPPoE subscribers through the communication API in use for this account. Toggle each event, preview the SMS, then add or edit the wording."
        />
      ) : null}
      {audience === "hotspot" ? (
        <NotificationEventList
          items={hotspotNotificationEvents}
          values={hotspotToggles}
          messages={hotspotMessages}
          savingKey={savingMessageKey as IspHotspotNotificationKey | null}
          onToggle={(key, enabled) => setHotspotToggles((current) => ({ ...current, [key]: enabled }))}
          onSaveMessage={(key, message) => saveMessage("hotspot", key, message)}
          intro="Automatic SMS to hotspot guests through the communication API in use for this account. Toggle each event, preview the SMS, then add or edit the wording."
        />
      ) : null}
      {audience === "employee" ? (
        <>
          <div className="grid gap-2 rounded-xl border border-border bg-surface-muted/30 px-4 py-3.5">
            <p className="text-sm font-semibold text-foreground">Employee role</p>
            <FormPicker
              label="Employee role"
              value={employeeRole}
              onChange={(id) => setEmployeeRole(id as ClientStaffRole)}
              options={clientStaffRoles.map((role) => ({ id: role.value, label: role.label }))}
            />
            <p className="text-caption leading-5 text-muted-foreground">
              Each role keeps its own switches — a technician's alerts stay off for managers unless
              you enable them there too. Staff without a role get every alert.
            </p>
          </div>
          <NotificationEventList
            key={employeeRole}
            items={employeeNotificationEvents}
            values={employeeToggles[employeeRole] ?? employeeRoleDefaults}
            messages={employeeMessages}
            savingKey={savingMessageKey as IspEmployeeNotificationKey | null}
            onToggle={(key, enabled) =>
              setEmployeeToggles((current) => ({
                ...current,
                [employeeRole]: { ...current[employeeRole], [key]: enabled },
              }))
            }
            onSaveMessage={(key, message) => saveMessage("employee", key, message)}
            intro="Automatic SMS to staff phone numbers through the communication API in use for this account. A client belongs to the staff member who onboarded them. Toggle each event, preview the SMS, then add or edit the wording."
          />
        </>
      ) : null}
      {audience === "custom" ? <CustomMessagePanel /> : null}
    </div>
  );

  const cardFooter =
    audience === "custom" ? null : (
      <footer className="flex flex-wrap items-center justify-between gap-3 border-t border-border/70 bg-surface-muted/30 px-5 py-4">
        <p className="text-caption text-muted-foreground">
          {pending ? "Saving…" : "One save updates every audience."}
        </p>
        <PrimaryButton type="submit" disabled={pending || !loaded}>
          {saveLabel}
        </PrimaryButton>
      </footer>
    );

  return (
    <div className="page-shell py-8">
      <PageHeader
        title="Notification settings"
        description="Enable or disable each alert, preview the message that will be sent, and add or edit the wording."
      />
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div className="max-w-2xl">
          <p className="text-[0.7rem] font-semibold uppercase tracking-[0.16em] text-primary">
            Notifications
          </p>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight text-foreground">
            Notification settings
          </h1>
          <p className="mt-1.5 text-sm leading-6 text-muted-foreground">
            Choose the events that alert you, your clients, and your staff — preview each message
            and edit the wording.
          </p>
        </div>
        <span className="inline-flex items-center gap-1.5 rounded-full border border-primary/30 bg-primary/10 px-3 py-1.5 text-caption font-semibold text-primary">
          <Bell className="h-3.5 w-3.5" aria-hidden="true" />
          {enabledTotal} of {totalSwitches} alerts on
        </span>
      </header>

      <div className="mt-6 grid items-start gap-6 lg:grid-cols-[17.5rem_minmax(0,1fr)]">
        <aside className="grid content-start gap-5">
          <nav
            className="card flex gap-1 overflow-x-auto p-2 lg:grid"
            aria-label="Notification audience"
          >
            {audiences.map((item) => {
              const selected = audience === item.id;
              const Icon = item.icon;
              const count = item.id === "custom" ? null : audienceCounts[item.id];
              return (
                <button
                  key={item.id}
                  type="button"
                  aria-pressed={selected}
                  className={cn(
                    "flex min-w-44 items-center gap-3 rounded-lg px-3 py-2.5 text-left transition duration-fast ease-out lg:min-w-0",
                    selected
                      ? "bg-primary/10 ring-1 ring-inset ring-primary/40"
                      : "hover:bg-surface-muted",
                  )}
                  onClick={() => {
                    setAudience(item.id);
                    setNotice("");
                    setError("");
                  }}
                >
                  <span
                    className={cn(
                      "flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border",
                      selected
                        ? "border-primary/30 bg-surface text-primary"
                        : "border-border bg-surface-muted/60 text-muted-foreground",
                    )}
                  >
                    <Icon className="h-4 w-4" aria-hidden="true" />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-semibold text-foreground">
                      {item.label}
                    </span>
                    <span className="block truncate text-caption text-muted-foreground">
                      {item.caption}
                    </span>
                  </span>
                  {count ? (
                    <span
                      className={cn(
                        "shrink-0 rounded-full px-1.5 py-0.5 text-[0.65rem] font-semibold tabular",
                        selected
                          ? "bg-primary/15 text-primary"
                          : "border border-border bg-surface-muted text-muted-foreground",
                      )}
                    >
                      {count.on}/{count.total}
                    </span>
                  ) : null}
                </button>
              );
            })}
          </nav>
          <SoundAlertsCard apiBase="/api/notifications" scope="client" className="max-w-none" />
        </aside>

        {audience === "custom" ? (
          <section className="card overflow-hidden">
            {cardHeader}
            {cardBody}
          </section>
        ) : (
          <form
            className="contents"
            onSubmit={(event) => {
              event.preventDefault();
              saveSettings();
            }}
          >
            <section className="card overflow-hidden">
              {cardHeader}
              {cardBody}
              {cardFooter}
            </section>
          </form>
        )}
      </div>
    </div>
  );
}
