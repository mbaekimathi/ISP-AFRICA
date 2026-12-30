import * as Dialog from "@radix-ui/react-dialog";
import { useEffect, useState } from "react";
import {
  CalendarClock,
  Loader2,
  Mail,
  MessageCircle,
  Network,
  PenSquare,
  Phone,
  Search,
  Send,
  Wifi,
  X,
  type LucideIcon,
} from "lucide-react";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { DialogHeader, FormSection } from "@/components/ui/DialogHeader";
import { FormField } from "@/components/ui/FormField";
import { ApiRequestError, apiRequest } from "@/lib/api";
import { cn } from "@/lib/cn";

export type ComposeChannel = "sms" | "whatsapp" | "email";
type Service = "pppoe" | "hotspot";
type Trigger = "now" | "schedule";

type MessageClient = { id: string; name: string; phone: string };
type MessageRouter = { id: string; name: string; clients: MessageClient[] };
type ChannelInfo = { ready: boolean; mode: string; sender: string };

type RecipientsPayload = {
  pppoe?: { routers: MessageRouter[] };
  hotspot?: { routers: MessageRouter[] };
  channels?: Partial<Record<ComposeChannel, ChannelInfo>>;
};

type SendResult = {
  sent?: number;
  failed?: number;
  scheduled?: { at: string; recipients: number };
};

const CHANNEL_META: Record<ComposeChannel, { label: string; icon: LucideIcon }> = {
  sms: { label: "SMS", icon: Phone },
  whatsapp: { label: "WhatsApp", icon: MessageCircle },
  email: { label: "Email", icon: Mail },
};

const CHANNEL_ORDER: ComposeChannel[] = ["sms", "whatsapp", "email"];

const SERVICES: { id: Service; label: string; icon: LucideIcon }[] = [
  { id: "pppoe", label: "PPPoE clients", icon: Network },
  { id: "hotspot", label: "Hotspot clients", icon: Wifi },
];

const TRIGGERS: { id: Trigger; label: string; icon: LucideIcon }[] = [
  { id: "now", label: "Send now", icon: Send },
  { id: "schedule", label: "Schedule", icon: CalendarClock },
];

function localIsoMinute(date: Date) {
  const pad = (value: number) => String(value).padStart(2, "0");
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}`
  );
}

export function ComposeMessageDialog({
  open,
  onClose,
  onDone,
}: {
  open: boolean;
  onClose: () => void;
  onDone: () => void;
}) {
  const [recipients, setRecipients] = useState<RecipientsPayload | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [channel, setChannel] = useState<ComposeChannel>("sms");
  const [service, setService] = useState<Service>("pppoe");
  const [trigger, setTrigger] = useState<Trigger>("now");
  const [scheduledAt, setScheduledAt] = useState("");
  const [subject, setSubject] = useState("A message from your ISP");
  const [message, setMessage] = useState("");
  const [selected, setSelected] = useState<Record<string, boolean>>({});
  const [filter, setFilter] = useState("");
  const [openRouters, setOpenRouters] = useState<Record<string, boolean>>({});
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");

  const minSchedule = localIsoMinute(new Date());

  useEffect(() => {
    if (!open) return;
    let stopped = false;
    setLoaded(false);
    setError("");
    setChannel("sms");
    setService("pppoe");
    setTrigger("now");
    setScheduledAt(localIsoMinute(new Date(Date.now() + 60 * 60 * 1000)));
    setSubject("A message from your ISP");
    setMessage("");
    setSelected({});
    setFilter("");
    apiRequest<RecipientsPayload>("/api/notifications/message-recipients")
      .then((body) => {
        if (stopped) return;
        setRecipients(body);
        const routers = body.pppoe?.routers ?? [];
        setOpenRouters(Object.fromEntries(routers.map((router) => [router.id, true])));
        const map = body.channels ?? {};
        setChannel(map.sms?.ready ? "sms" : map.whatsapp?.ready ? "whatsapp" : map.email?.ready ? "email" : "sms");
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
  }, [open]);

  useEffect(() => {
    const groups = service === "hotspot" ? recipients?.hotspot?.routers : recipients?.pppoe?.routers;
    setOpenRouters(Object.fromEntries((groups ?? []).map((router) => [router.id, true])));
  }, [service, recipients]);

  useEffect(() => {
    if (channel === "email" && service === "hotspot") setService("pppoe");
  }, [channel, service]);

  const channels = recipients?.channels ?? {};
  const routers = (service === "hotspot" ? recipients?.hotspot : recipients?.pppoe)?.routers ?? [];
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

  function channelHint(key: ComposeChannel) {
    if (!loaded) return "Checking…";
    if (!channels[key]?.ready) return "Not set up";
    return channels[key]?.mode === "company" ? "Company API" : "Ready";
  }

  const scheduling = trigger === "schedule";
  const scheduleValid = !scheduling || (scheduledAt.length >= 16 && scheduledAt > minSchedule);
  const canSubmit =
    loaded &&
    !pending &&
    Boolean(channels[channel]?.ready) &&
    message.trim().length > 0 &&
    selectedIds.length > 0 &&
    scheduleValid;

  function submit() {
    setError("");
    setPending(true);
    apiRequest<SendResult>("/api/notifications/message", {
      method: "POST",
      body: JSON.stringify({
        message: message.trim(),
        channel,
        service,
        subject: subject.trim() || "A message from your ISP",
        subscriberIds: selectedIds,
        ...(scheduling ? { scheduledAt } : {}),
      }),
    })
      .then(() => {
        onDone();
        onClose();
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
  }

  return (
    <Dialog.Root open={open} onOpenChange={(next) => { if (!next && !pending) onClose(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="dialog-overlay" />
        <Dialog.Content className="dialog-content max-w-2xl">
          <div className="flex items-start justify-between gap-3">
            <DialogHeader
              icon={<PenSquare className="h-5 w-5" />}
              tone="accent"
              title="Compose message"
              description="Draft one message, pick when it goes out, and choose the clients it reaches."
            />
            <Dialog.Close
              className="icon-tile icon-tile-muted h-8 w-8 shrink-0 transition duration-fast ease-out hover:text-foreground"
              aria-label="Close"
            >
              <X className="h-4 w-4" />
            </Dialog.Close>
          </div>

          <div className="grid gap-4">
            <FormSection title="Send through">
              <div className="mt-3 grid grid-cols-3 gap-2" role="group" aria-label="Send through">
                {CHANNEL_ORDER.map((key) => {
                  const meta = CHANNEL_META[key];
                  const Icon = meta.icon;
                  const usable = Boolean(channels[key]?.ready);
                  const selectedChannel = channel === key;
                  return (
                    <button
                      key={key}
                      type="button"
                      disabled={!usable}
                      aria-pressed={selectedChannel}
                      className={cn(
                        "grid gap-0.5 rounded-lg border px-3 py-2 text-left transition duration-fast ease-out",
                        selectedChannel
                          ? "border-primary bg-primary/10 ring-1 ring-inset ring-primary/40"
                          : "border-border bg-surface",
                        usable ? "hover:border-primary/60" : "cursor-not-allowed opacity-50",
                      )}
                      onClick={() => setChannel(key)}
                    >
                      <span className="flex items-center gap-1.5 text-sm font-medium text-foreground">
                        <Icon className="h-3.5 w-3.5 text-muted-foreground" aria-hidden="true" />
                        {meta.label}
                      </span>
                      <span className="text-[11px] text-muted-foreground">{channelHint(key)}</span>
                    </button>
                  );
                })}
              </div>
              {loaded && !CHANNEL_ORDER.some((key) => channels[key]?.ready) ? (
                <p className="notice mt-3" role="status">
                  Set up and enable an SMS, WhatsApp, or email gateway under Communications before
                  sending.
                </p>
              ) : null}
            </FormSection>

            <FormSection title="Recipients from">
              <div
                className="mt-3 grid grid-cols-2 gap-1 rounded-xl border border-border bg-surface-muted p-1"
                role="group"
                aria-label="Recipients from"
              >
                {SERVICES.map((item) => {
                  const Icon = item.icon;
                  const disabled = channel === "email" && item.id === "hotspot";
                  return (
                    <button
                      key={item.id}
                      type="button"
                      disabled={disabled}
                      aria-pressed={service === item.id}
                      title={disabled ? "Hotspot clients cannot receive email" : undefined}
                      className={cn(
                        "flex min-h-10 items-center justify-center gap-2 rounded-lg px-3 text-sm font-semibold transition duration-fast ease-out",
                        service === item.id
                          ? "bg-primary text-primary-foreground shadow-sm"
                          : "text-muted-foreground hover:bg-surface/60 hover:text-foreground",
                        disabled && "cursor-not-allowed opacity-50",
                      )}
                      onClick={() => setService(item.id)}
                    >
                      <Icon className="h-4 w-4" aria-hidden="true" />
                      {item.label}
                    </button>
                  );
                })}
              </div>
            </FormSection>

            <FormSection title="When">
              <div
                className="mt-3 grid grid-cols-2 gap-1 rounded-xl border border-border bg-surface-muted p-1"
                role="group"
                aria-label="When to send"
              >
                {TRIGGERS.map((item) => {
                  const Icon = item.icon;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      aria-pressed={trigger === item.id}
                      className={cn(
                        "flex min-h-10 items-center justify-center gap-2 rounded-lg px-3 text-sm font-semibold transition duration-fast ease-out",
                        trigger === item.id
                          ? "bg-primary text-primary-foreground shadow-sm"
                          : "text-muted-foreground hover:bg-surface/60 hover:text-foreground",
                      )}
                      onClick={() => setTrigger(item.id)}
                    >
                      <Icon className="h-4 w-4" aria-hidden="true" />
                      {item.label}
                    </button>
                  );
                })}
              </div>
              {scheduling ? (
                <div className="mt-3">
                  <FormField
                    id="compose-when"
                    label="Send at"
                    hint="The message goes out when the scheduled minute arrives."
                  >
                    <input
                      id="compose-when"
                      type="datetime-local"
                      className="field"
                      min={minSchedule}
                      value={scheduledAt}
                      onChange={(event) => setScheduledAt(event.target.value)}
                    />
                  </FormField>
                </div>
              ) : null}
            </FormSection>

            <FormSection title="Message">
              <div className="mt-3 grid gap-3">
                {channel === "email" ? (
                  <FormField id="compose-subject" label="Subject">
                    <input
                      id="compose-subject"
                      className="field"
                      maxLength={120}
                      value={subject}
                      onChange={(event) => setSubject(event.target.value)}
                    />
                  </FormField>
                ) : null}
                <FormField
                  id="compose-message"
                  label="Message"
                  hint={`${message.length}/640 characters · {name}, {package}, {expiry}, {amount}, {username}, {phone}, {link} are filled per client`}
                >
                  <textarea
                    id="compose-message"
                    className="field min-h-24 resize-y"
                    maxLength={640}
                    value={message}
                    placeholder={
                      channel === "email"
                        ? "Write the email clients should receive…"
                        : "Write the message clients should receive…"
                    }
                    onChange={(event) => setMessage(event.target.value)}
                  />
                </FormField>
              </div>
            </FormSection>

            <FormSection title="Recipients">
              <div className="mt-3 grid gap-3">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <span className="rounded-full border border-border bg-surface-muted px-2 py-0.5 text-caption font-semibold text-muted-foreground">
                    {selectedIds.length} of {totalClients} selected
                  </span>
                  <span className="flex gap-3">
                    <button
                      type="button"
                      className="text-xs font-medium text-primary hover:underline disabled:opacity-60"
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
                    </button>
                    <button
                      type="button"
                      className="text-xs font-medium text-primary hover:underline disabled:opacity-60"
                      disabled={!selectedIds.length}
                      onClick={() => setSelected({})}
                    >
                      Clear
                    </button>
                  </span>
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
                <div className="grid max-h-64 gap-2.5 overflow-y-auto pr-1">
                  {!loaded ? (
                    <p className="text-sm text-muted-foreground">Loading clients…</p>
                  ) : null}
                  {loaded && !routers.length ? (
                    <p className="text-sm text-muted-foreground">
                      No {service === "hotspot" ? "hotspot" : "PPPoE"} clients with phone numbers
                      yet.
                    </p>
                  ) : null}
                  {loaded && routers.length > 0 && !visibleRouters.length ? (
                    <p className="text-sm text-muted-foreground">
                      No clients match “{filter.trim()}”.
                    </p>
                  ) : null}
                  {visibleRouters.map((router) => {
                    const count = router.clients.filter((client) => selected[client.id]).length;
                    const all = router.clients.length > 0 && count === router.clients.length;
                    const some = count > 0 && count < router.clients.length;
                    const openRouter = openRouters[router.id] ?? true;
                    return (
                      <section
                        key={router.id}
                        className="overflow-hidden rounded-xl border border-border"
                      >
                        <div className="flex items-center gap-3 border-b border-border/70 bg-surface-muted/40 px-3 py-2">
                          <input
                            type="checkbox"
                            className="h-4 w-4"
                            checked={all}
                            ref={(node) => {
                              if (node) node.indeterminate = some;
                            }}
                            onChange={(event) => toggleRouter(router, event.target.checked)}
                            aria-label={`Select all on ${router.name}`}
                          />
                          <button
                            type="button"
                            className="flex min-w-0 flex-1 items-center justify-between gap-2 text-left"
                            onClick={() =>
                              setOpenRouters((current) => ({ ...current, [router.id]: !openRouter }))
                            }
                          >
                            <span className="truncate text-sm font-semibold text-foreground">
                              {router.name}
                            </span>
                            <span className="shrink-0 text-caption text-muted-foreground">
                              {count}/{router.clients.length}
                            </span>
                          </button>
                        </div>
                        {openRouter ? (
                          <ul className="divide-y divide-border/60">
                            {router.clients.map((client) => (
                              <li key={client.id}>
                                <label className="flex cursor-pointer items-center gap-3 px-3 py-2 transition-colors duration-fast ease-out hover:bg-surface-muted/30">
                                  <input
                                    type="checkbox"
                                    className="h-4 w-4"
                                    checked={Boolean(selected[client.id])}
                                    onChange={(event) =>
                                      toggleClient(client.id, event.target.checked)
                                    }
                                  />
                                  <span className="min-w-0 flex-1">
                                    <span className="block truncate text-sm font-medium text-foreground">
                                      {client.name}
                                    </span>
                                    <span className="block truncate text-caption text-muted-foreground">
                                      {client.phone}
                                    </span>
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
              </div>
            </FormSection>
          </div>

          {error ? (
            <p className="notice" role="alert">
              {error}
            </p>
          ) : null}

          <div className="flex flex-wrap justify-end gap-2">
            <SecondaryButton type="button" onClick={onClose} disabled={pending}>
              Cancel
            </SecondaryButton>
            <PrimaryButton type="button" disabled={!canSubmit} onClick={submit}>
              {pending ? (
                <span className="inline-flex items-center gap-2">
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                  {scheduling ? "Scheduling…" : "Sending…"}
                </span>
              ) : scheduling ? (
                `Schedule${selectedIds.length ? ` (${selectedIds.length})` : ""}`
              ) : (
                `Send ${CHANNEL_META[channel].label}${selectedIds.length ? ` (${selectedIds.length})` : ""}`
              )}
            </PrimaryButton>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
