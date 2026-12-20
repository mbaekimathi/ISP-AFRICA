import { useCallback, useEffect, useState } from "react";
import { Navigate } from "react-router-dom";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { SoundAlertsCard } from "@/components/ui/SoundAlertsCard";
import { LiveLoad } from "@/components/ui/LiveLoad";
import { PageHeader } from "@/components/ui/DetailGrid";
import { FormField, FormPicker } from "@/components/ui/FormField";
import { NotificationEventList } from "@/components/notifications/NotificationEventList";
import { usePageMeta } from "@/hooks/usePageMeta";
import { ApiRequestError, apiRequest } from "@/lib/api";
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
  technicianAssigned: true,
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
  ticketAssigned: true,
  ticketUpdated: true,
  clientOnline: true,
  clientCannotSurf: true,
  clientExpired: true,
};

const employeeDefaults: EmployeeNotificationSettings = Object.fromEntries(
  clientStaffRoles.map((role) => [role.value, { ...employeeRoleDefaults }]),
) as EmployeeNotificationSettings;

function CustomMessagePanel() {
  const [recipients, setRecipients] = useState<MessageRecipients | null>(null);
  const [selected, setSelected] = useState<Record<string, boolean>>({});
  const [message, setMessage] = useState("");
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
      <p className="text-sm text-muted-foreground">
        Type a custom SMS and choose PPPoE clients by MikroTik. Messages use the SMS gateway set under
        Communications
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

      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm font-medium text-foreground">
          Selected {selectedIds.length} of {totalClients} PPPoE clients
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

      <div className="grid max-h-[28rem] gap-3 overflow-y-auto pr-1">
        {!loaded ? <LiveLoad label="Loading clients" /> : null}
        {loaded && !routers.length ? (
          <p className="text-sm text-muted-foreground">No PPPoE clients with phone numbers yet.</p>
        ) : null}
        {routers.map((router) => {
          const state = routerState(router);
          const open = openRouters[router.id] ?? true;
          return (
            <section key={router.id} className="rounded-lg border border-border">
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
                  <span className="truncate font-semibold text-foreground">{router.name}</span>
                  <span className="shrink-0 text-caption text-muted-foreground">
                    {state.count}/{router.clients.length}
                  </span>
                </button>
              </div>
              {open ? (
                <ul className="divide-y divide-border/60">
                  {router.clients.map((client) => (
                    <li key={client.id}>
                      <label className="flex cursor-pointer items-center gap-3 px-3 py-2 hover:bg-surface-muted/30">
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

  return (
    <div className="page-shell py-8">
      <PageHeader
        title="Notification settings"
        description="Enable or disable each alert, preview the message that will be sent, and add or edit the wording."
      />
      <div className="mt-6">
        <SoundAlertsCard apiBase="/api/notifications" scope="client" className="max-w-3xl" />
      </div>
      {error && audience !== "custom" ? (
        <p className="mt-4 notice" role="alert">
          {error}
        </p>
      ) : null}
      {notice && audience !== "custom" ? (
        <p className="notice mt-4 border-success-border bg-success-soft/60" role="status">
          {notice}
        </p>
      ) : null}
      <div className="form-card mt-6 max-w-3xl">
        <FormPicker
          label="Notification audience"
          value={audience}
          onChange={(id) => {
            setAudience(id as Audience);
            setNotice("");
            setError("");
          }}
          options={[
            { id: "me", label: "Notify me when" },
            { id: "client", label: "Notify client when" },
            { id: "hotspot", label: "Notify hotspot clients when" },
            { id: "employee", label: "Notify employees when" },
            { id: "custom", label: "Custom message" },
          ]}
        />

        {audience === "custom" ? (
          <CustomMessagePanel />
        ) : (
          <form
            className="grid gap-5"
            onSubmit={(event) => {
              event.preventDefault();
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
            }}
          >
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
                  className={
                    toggles.massDisconnect
                      ? "grid gap-2 rounded-lg border border-primary bg-primary/5 px-3 py-2.5"
                      : "grid gap-2 rounded-lg border border-border px-3 py-2.5"
                  }
                >
                  <p className="font-semibold text-foreground">Mass disconnect threshold</p>
                  <p className="text-sm text-muted-foreground">
                    How many client routers must drop together before the “Many client routers drop
                    at once” alert fires. One client going offline — or drops spread over time —
                    stays silent.
                  </p>
                  <div className="flex flex-wrap items-center gap-2 text-sm text-foreground">
                    <label htmlFor="mass-disconnect-count">Alert me when</label>
                    <input
                      id="mass-disconnect-count"
                      type="number"
                      min={2}
                      max={500}
                      required
                      className="field w-20"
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
                      className="field w-20"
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
                <div className="rounded-lg border border-border bg-surface-muted/30 px-3 py-2.5">
                  <FormPicker
                    label="Employee role"
                    value={employeeRole}
                    onChange={(id) => setEmployeeRole(id as ClientStaffRole)}
                    options={clientStaffRoles.map((role) => ({ id: role.value, label: role.label }))}
                  />
                  <p className="mt-1.5 text-caption text-muted-foreground">
                    Each role has its own switches — a technician's alerts stay off for managers unless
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
            <div>
              <PrimaryButton type="submit" disabled={pending || !loaded}>
                {audience === "hotspot"
                  ? "Save hotspot notifications"
                  : audience === "client"
                    ? "Save client notifications"
                    : audience === "employee"
                      ? "Save employee notifications"
                      : "Save notification settings"}
              </PrimaryButton>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
