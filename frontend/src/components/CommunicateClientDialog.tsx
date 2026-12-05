import * as Dialog from "@radix-ui/react-dialog";
import { useEffect, useState } from "react";
import { Loader2, Mail, MessageCircle, Phone, X, type LucideIcon } from "lucide-react";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { FormField } from "@/components/ui/FormField";
import { ApiRequestError, apiRequest } from "@/lib/api";
import { cn } from "@/lib/cn";
import { clientNotificationEvents, type IspClientNotificationKey } from "@/lib/notificationMessages";

export type CommunicateChannel = "sms" | "whatsapp" | "email";

export type CommunicateTarget = {
  id: string;
  firstName: string;
  lastName: string;
  phone: string;
  email: string;
  username: string;
  packageName: string;
  billing: { expiry: string | null; price: string };
};

type ChannelInfo = { ready: boolean; mode: string; sender: string; provider?: string };

type RecipientsPayload = {
  channels?: Partial<Record<CommunicateChannel, ChannelInfo>>;
};

type NotificationsPayload = {
  clientNotificationMessages?: Partial<Record<IspClientNotificationKey, string>>;
};

const CHANNEL_META: Record<CommunicateChannel, { label: string; icon: LucideIcon }> = {
  sms: { label: "SMS", icon: Phone },
  whatsapp: { label: "WhatsApp", icon: MessageCircle },
  email: { label: "Email", icon: Mail },
};

const CHANNEL_ORDER: CommunicateChannel[] = ["sms", "whatsapp", "email"];

export function CommunicateClientDialog({
  open,
  onClose,
  subscriber,
}: {
  open: boolean;
  onClose: () => void;
  subscriber: CommunicateTarget;
}) {
  const [channels, setChannels] = useState<Partial<Record<CommunicateChannel, ChannelInfo>>>({});
  const [drafts, setDrafts] = useState<{ key: string; label: string; text: string }[]>([]);
  const [channel, setChannel] = useState<CommunicateChannel>("sms");
  const [draftKey, setDraftKey] = useState("");
  const [subject, setSubject] = useState("A message from your ISP");
  const [message, setMessage] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    if (!open) return;
    let stopped = false;
    setLoaded(false);
    setError("");
    setNotice("");
    setMessage("");
    setDraftKey("");
    setSubject("A message from your ISP");
    Promise.all([
      apiRequest<RecipientsPayload>("/api/notifications/message-recipients"),
      apiRequest<NotificationsPayload>("/api/notifications"),
    ])
      .then(([recipients, notifications]) => {
        if (stopped) return;
        const map = recipients.channels ?? {};
        setChannels(map);
        const overrides = notifications.clientNotificationMessages ?? {};
        setDrafts(
          clientNotificationEvents.map((event) => ({
            key: event.key,
            label: event.label,
            text: overrides[event.key] || event.defaultMessage || "",
          })),
        );
        const phone = subscriber.phone.trim();
        const email = subscriber.email.trim();
        const usable = (key: CommunicateChannel) =>
          Boolean(map[key]?.ready) && (key === "email" ? Boolean(email) : Boolean(phone));
        setChannel(
          usable("sms") ? "sms" : usable("whatsapp") ? "whatsapp" : usable("email") ? "email" : "sms",
        );
        setLoaded(true);
      })
      .catch((cause: unknown) => {
        if (!stopped) {
          setLoaded(true);
          setError(
            cause instanceof Error ? cause.message : "The communication channels could not be loaded.",
          );
        }
      });
    return () => {
      stopped = true;
    };
  }, [open, subscriber.id, subscriber.phone, subscriber.email]);

  function contactMissing(key: CommunicateChannel) {
    if (key === "email") return !subscriber.email.trim();
    return !subscriber.phone.trim();
  }

  function channelUsable(key: CommunicateChannel) {
    return Boolean(channels[key]?.ready) && !contactMissing(key);
  }

  function channelHint(key: CommunicateChannel) {
    if (contactMissing(key)) {
      return key === "email" ? "No email on file" : "No phone number";
    }
    if (!loaded) return "Checking…";
    if (!channels[key]?.ready) return "Not set up";
    const info = channels[key];
    return info?.mode === "company" ? "Company API" : "Ready";
  }

  function fillDraft(template: string) {
    const values: Record<string, string> = {
      name: `${subscriber.firstName} ${subscriber.lastName}`.trim() || "customer",
      package: subscriber.packageName || "internet package",
      expiry: subscriber.billing.expiry || "soon",
      amount: subscriber.billing.price || "",
      username: subscriber.username,
      phone: subscriber.phone,
    };
    return template.replace(
      /\{(name|package|expiry|amount|username|phone)\}/g,
      (match, key: string) => values[key] || match,
    );
  }

  function pickDraft(key: string) {
    setDraftKey(key);
    const draft = drafts.find((item) => item.key === key);
    if (draft) {
      setMessage(fillDraft(draft.text));
      setSubject(draft.label);
    }
  }

  const canSend = loaded && channelUsable(channel) && message.trim().length > 0 && !pending;

  function send() {
    setError("");
    setNotice("");
    setPending(true);
    apiRequest<{ sent: number; failed: number; results?: { name: string; ok: boolean; reason: string }[] }>(
      "/api/notifications/message",
      {
        method: "POST",
        body: JSON.stringify({
          message: message.trim(),
          channel,
          subject: subject.trim() || "A message from your ISP",
          service: "pppoe",
          subscriberIds: [subscriber.id],
        }),
      },
    )
      .then((body) => {
        if (body.sent > 0) {
          setNotice(`${CHANNEL_META[channel].label} sent to ${subscriber.firstName} ${subscriber.lastName}.`.trim());
        } else {
          setError(body.results?.[0]?.reason || "The message could not be sent.");
        }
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
        <Dialog.Content className="dialog-content">
          <div className="flex items-start justify-between gap-3">
            <div>
              <Dialog.Title className="text-base font-semibold text-foreground">
                Communicate to client
              </Dialog.Title>
              <Dialog.Description className="mt-2 text-sm text-muted-foreground">
                Send a message to {subscriber.firstName} {subscriber.lastName}
                {subscriber.phone ? ` · ${subscriber.phone}` : ""}
                {subscriber.email ? ` · ${subscriber.email}` : ""}
              </Dialog.Description>
            </div>
            <Dialog.Close className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition hover:bg-surface-muted hover:text-foreground" aria-label="Close">
              <X className="h-4 w-4" />
            </Dialog.Close>
          </div>

          <div className="grid gap-1.5">
            <span className="text-sm font-medium text-foreground">Send through</span>
            <div className="grid grid-cols-3 gap-2" role="group" aria-label="Send through">
              {CHANNEL_ORDER.map((key) => {
                const meta = CHANNEL_META[key];
                const Icon = meta.icon;
                const usable = channelUsable(key);
                const selected = channel === key;
                return (
                  <button
                    key={key}
                    type="button"
                    disabled={!usable}
                    aria-pressed={selected}
                    className={cn(
                      "grid gap-0.5 rounded-lg border px-3 py-2 text-left transition",
                      selected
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
          </div>

          <FormField id="communicate-draft" label="Draft (optional)" hint="Pick a ready-made message, then edit it. Placeholders like {link} are filled in for this client.">
            <select
              id="communicate-draft"
              className="field"
              value={draftKey}
              onChange={(event) => pickDraft(event.target.value)}
            >
              <option value="">Write your own message</option>
              {drafts.map((draft) => (
                <option key={draft.key} value={draft.key}>
                  {draft.label}
                </option>
              ))}
            </select>
          </FormField>

          {channel === "email" ? (
            <FormField id="communicate-subject" label="Subject">
              <input
                id="communicate-subject"
                className="field"
                value={subject}
                maxLength={120}
                onChange={(event) => setSubject(event.target.value)}
              />
            </FormField>
          ) : null}

          <FormField id="communicate-message" label="Message" hint={`${message.length}/640 characters`}>
            <textarea
              id="communicate-message"
              className="field min-h-28 resize-y"
              maxLength={640}
              value={message}
              placeholder={
                channel === "email"
                  ? "Write the email the client should receive…"
                  : "Write the message the client should receive…"
              }
              onChange={(event) => setMessage(event.target.value)}
            />
          </FormField>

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

          <div className="flex flex-wrap justify-end gap-2">
            <SecondaryButton type="button" onClick={onClose} disabled={pending}>
              Close
            </SecondaryButton>
            <PrimaryButton type="button" disabled={!canSend} onClick={send}>
              {pending ? (
                <span className="inline-flex items-center gap-2">
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                  Sending…
                </span>
              ) : (
                `Send ${CHANNEL_META[channel].label}`
              )}
            </PrimaryButton>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
