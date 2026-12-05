import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Link, useParams } from "react-router-dom";
import {
  ArrowLeft,
  ExternalLink,
  MonitorSmartphone,
  Network,
  Router,
  Timer,
  Wifi,
  WifiOff,
} from "lucide-react";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { FormField } from "@/components/ui/FormField";
import { LiveLoad } from "@/components/ui/LiveLoad";
import { StatusBadge, type StatusTone } from "@/components/ui/StatusBadge";
import { usePageMeta } from "@/hooks/usePageMeta";
import { apiRequest } from "@/lib/api";
import { cn } from "@/lib/cn";
import { clientPage } from "@/lib/accounts";
import { useAuth } from "@/providers/AuthProvider";
import type { RemoteAccessSession, RemoteAccessStatus, Subscriber } from "@/pages/PppoeCustomerPage";

const FALLBACK_USER = "telecomadmin";

type WifiDetails = {
  ssid: string;
  password: string;
  cpeIp: string;
};

type SavedAccess = {
  password: string;
};

function savedAccessKey(subscriberId: string) {
  return `isp.remote-access.${subscriberId}`;
}

function loadSavedPassword(subscriberId: string): string {
  try {
    const raw = window.localStorage.getItem(savedAccessKey(subscriberId));
    if (!raw) return "";
    const saved = JSON.parse(raw) as SavedAccess & { password?: string };
    return typeof saved.password === "string" ? saved.password : "";
  } catch {
    return "";
  }
}

function routerHost(subscriber: Subscriber, status: RemoteAccessStatus | null) {
  if (status?.cpeIp) return status.cpeIp;
  const cpe = (subscriber.devices ?? []).find((device) => device.kind === "router");
  return (subscriber.live.ip || subscriber.staticIp || cpe?.ip || "").trim();
}

function accessTone(status: RemoteAccessStatus | null): StatusTone {
  if (!status) return "neutral";
  if (status.state === "session-open" || status.state === "ready") return "online";
  if (status.state === "client-offline" || status.state === "no-address") return "due";
  if (status.state === "tunnel-down" || status.state === "no-tunnel") return "offline";
  return "neutral";
}

function tunnelTone(status: string): StatusTone {
  if (status === "up") return "online";
  if (status === "down") return "offline";
  return "due";
}

function tunnelLabel(status: string) {
  if (status === "up") return "Tunnel up";
  if (status === "down") return "Tunnel down";
  return "Tunnel unknown";
}

function expiresLabel(expiresAt: number) {
  const seconds = Math.max(0, expiresAt - Math.floor(Date.now() / 1000));
  if (seconds < 60) return `${seconds}s left`;
  const minutes = Math.ceil(seconds / 60);
  return `${minutes}m left`;
}

function StatTile({
  label,
  value,
  hint,
  tone,
  icon,
}: {
  label: string;
  value: ReactNode;
  hint?: ReactNode;
  tone?: string;
  icon: ReactNode;
}) {
  return (
    <div className="rounded-xl border border-border bg-surface p-3 shadow-xs sm:rounded-2xl sm:p-4">
      <div className="flex items-center justify-between gap-2">
        <p className="truncate text-[10px] font-semibold uppercase tracking-wide text-muted-foreground sm:text-[11px]">
          {label}
        </p>
        <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-surface-muted text-muted-foreground" aria-hidden="true">
          {icon}
        </span>
      </div>
      <div className={cn("mt-2 truncate text-base font-semibold tracking-tight sm:text-lg", tone)}>{value}</div>
      {hint != null && hint !== "" ? <p className="mt-0.5 truncate text-[11px] text-muted-foreground sm:text-xs">{hint}</p> : null}
    </div>
  );
}

function InfoRow({ label, mono, children }: { label: string; mono?: boolean; children: ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-3 border-b border-border/60 py-2.5 last:border-b-0">
      <dt className="shrink-0 text-xs font-medium uppercase tracking-wide text-muted-foreground">{label}</dt>
      <dd className={cn("min-w-0 break-words text-right text-sm font-medium", mono && "font-mono tabular")}>{children}</dd>
    </div>
  );
}

export function PppoeRemoteAccessPage() {
  const { subscriberId = "" } = useParams();
  const { user } = useAuth();
  const [subscriber, setSubscriber] = useState<Subscriber | null>(null);
  const [access, setAccess] = useState<RemoteAccessStatus | null>(null);
  const [message, setMessage] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [opened, setOpened] = useState(false);
  const [session, setSession] = useState<RemoteAccessSession | null>(null);
  const [error, setError] = useState("");
  const [wifiBusy, setWifiBusy] = useState(false);
  const [wifi, setWifi] = useState<WifiDetails | null>(null);
  const [wifiError, setWifiError] = useState("");

  usePageMeta("Remote access — ISP CENTRIC", "Open the client's router page remotely.");

  const refreshStatus = useCallback(() => {
    return apiRequest<{ remoteAccess: RemoteAccessStatus }>(`/api/pppoe/subscribers/${subscriberId}/remote-access`)
      .then((body) => {
        setAccess(body.remoteAccess);
        if (body.remoteAccess.session) setSession(body.remoteAccess.session);
        return body.remoteAccess;
      })
      .catch(() => null);
  }, [subscriberId]);

  useEffect(() => {
    apiRequest<{ subscriber: Subscriber }>(`/api/pppoe/subscribers/${subscriberId}`)
      .then((body) => {
        setSubscriber(body.subscriber);
        setPassword(loadSavedPassword(subscriberId));
        setMessage("");
        if (body.subscriber.remoteAccess) setAccess(body.subscriber.remoteAccess);
      })
      .catch((error: unknown) => setMessage(error instanceof Error ? error.message : "That client could not be loaded."));
    refreshStatus();
  }, [subscriberId, refreshStatus]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      refreshStatus();
    }, 15000);
    return () => window.clearInterval(timer);
  }, [refreshStatus]);

  async function connect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setOpened(false);
    setSession(null);
    if (!subscriber) return;

    const host = routerHost(subscriber, access);
    if (!host) {
      setError("This client has no router address yet. Wait until their session is online.");
      return;
    }

    if (password.trim()) {
      try {
        window.localStorage.setItem(savedAccessKey(subscriberId), JSON.stringify({ password } satisfies SavedAccess));
      } catch {
        // Storage unavailable — connecting still works.
      }
    }

    setBusy(true);
    try {
      const body = await apiRequest<{ remoteAccess: RemoteAccessSession }>(
        `/api/pppoe/subscribers/${subscriberId}/remote-access`,
        {
          method: "POST",
          body: JSON.stringify({ password, username: cpeUser }),
        },
      );
      setSession(body.remoteAccess);
      await refreshStatus();
      const tab = window.open(body.remoteAccess.url, "_blank", "noopener,noreferrer");
      if (tab) {
        setOpened(true);
      } else {
        window.location.assign(body.remoteAccess.url);
      }
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Remote access could not be opened.");
      refreshStatus();
    } finally {
      setBusy(false);
    }
  }

  async function fetchWifi() {
    setWifiError("");
    setWifi(null);
    if (!subscriber) return;

    const host = routerHost(subscriber, access);
    if (!host) {
      setWifiError("This client has no router address yet. Wait until their session is online.");
      return;
    }

    if (password.trim()) {
      try {
        window.localStorage.setItem(savedAccessKey(subscriberId), JSON.stringify({ password } satisfies SavedAccess));
      } catch {
        // Storage unavailable — fetching still works.
      }
    }

    setWifiBusy(true);
    try {
      const body = await apiRequest<{ wifiDetails: WifiDetails }>(
        `/api/pppoe/subscribers/${subscriberId}/wifi-details`,
        {
          method: "POST",
          body: JSON.stringify({ password, username: cpeUser }),
        },
      );
      setWifi(body.wifiDetails);
    } catch (err: unknown) {
      setWifiError(err instanceof Error ? err.message : "The WiFi details could not be read.");
    } finally {
      setWifiBusy(false);
    }
  }

  if (!subscriber) {
    if (message) {
      return <div className="page-shell py-8 text-sm text-muted-foreground">{message}</div>;
    }
    return <LiveLoad label="Loading client" />;
  }

  const home = (path: string) => (user ? clientPage(user, path) : path);
  const online = (access?.connection || subscriber.connection) === "online";
  const host = routerHost(subscriber, access);
  const target = host ? `http://${host}` : "";
  const cpeUser = (access?.cpeUser || FALLBACK_USER).trim() || FALLBACK_USER;
  const canOpen = Boolean(host && access?.tunnelStatus === "up");
  const tunnel = access?.tunnelStatus || "unknown";
  const connection = access?.connection || subscriber.connection;
  const connectionDot = online ? "bg-success" : connection === "offline" ? "bg-destructive" : "bg-warning";
  const sessionInfo = access?.session || session;

  return (
    <div className="page-shell py-6 sm:py-8">
      <Link
        to={home(`/pppoe/${subscriberId}`)}
        className="inline-flex items-center gap-1.5 text-sm font-medium text-muted-foreground transition hover:text-foreground"
      >
        <ArrowLeft className="h-4 w-4" />
        Back to customer
      </Link>

      <section className="mt-4 overflow-hidden rounded-2xl bg-gradient-to-br from-primary via-primary/90 to-primary/65 text-primary-foreground shadow-card sm:rounded-3xl">
        <div className="flex flex-col gap-4 px-4 py-5 sm:px-7 sm:py-6 lg:flex-row lg:items-center lg:justify-between">
          <div className="flex min-w-0 items-center gap-3.5 sm:gap-4">
            <div
              className="relative flex h-12 w-12 shrink-0 items-center justify-center rounded-2xl bg-primary-foreground/15 text-primary-foreground ring-1 ring-primary-foreground/20 sm:h-14 sm:w-14"
              aria-hidden="true"
            >
              <MonitorSmartphone className="h-6 w-6" />
              <span className={`absolute -bottom-0.5 -right-0.5 h-3.5 w-3.5 rounded-full border-2 border-primary ${connectionDot}`} />
            </div>
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="truncate text-xl font-semibold tracking-tight sm:text-2xl">
                  Remote access — {subscriber.firstName} {subscriber.lastName}
                </h1>
                <StatusBadge tone={online ? "online" : "offline"}>{online ? "Online" : "Offline"}</StatusBadge>
                <StatusBadge tone={accessTone(access)}>{access?.label || "Checking…"}</StatusBadge>
              </div>
              <p className="mt-1.5 truncate text-sm text-primary-foreground/80">
                {subscriber.phone || "—"}
                <span className="mx-1.5 opacity-50">·</span>
                <code className="font-medium text-primary-foreground">{subscriber.username}</code>
                <span className="mx-1.5 opacity-50">·</span>
                {subscriber.packageName || "No package"}
              </p>
            </div>
          </div>
        </div>
      </section>

      <div className="mt-4 grid grid-cols-2 gap-2 sm:gap-3 lg:grid-cols-4">
        <StatTile
          label="Connection"
          value={online ? "Online" : "Offline"}
          hint={access?.routerName || subscriber.routerName || "—"}
          tone={online ? "text-success" : "text-destructive"}
          icon={online ? <Wifi className="h-3.5 w-3.5" /> : <WifiOff className="h-3.5 w-3.5" />}
        />
        <StatTile
          label="Tunnel"
          value={tunnel === "up" ? "Up" : tunnel === "down" ? "Down" : "Unknown"}
          hint={access?.tunnelIp || "No tunnel address"}
          tone={tunnel === "up" ? "text-success" : tunnel === "down" ? "text-destructive" : "text-warning"}
          icon={<Network className="h-3.5 w-3.5" />}
        />
        <StatTile
          label="Router IP"
          value={<span className="font-mono">{access?.cpeIp || host || "—"}</span>}
          hint="Target host"
          icon={<Router className="h-3.5 w-3.5" />}
        />
        <StatTile
          label="Session"
          value={sessionInfo ? sessionInfo.mode || "proxy" : "None"}
          hint={sessionInfo ? expiresLabel(sessionInfo.expiresAt) : "No open session"}
          icon={<Timer className="h-3.5 w-3.5" />}
        />
      </div>

      <div className="mt-4 grid min-w-0 gap-4 lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
        <section className="card overflow-hidden">
          <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3 sm:px-5">
            <h2 className="text-sm font-semibold">Tunnel status</h2>
            <StatusBadge tone={tunnelTone(tunnel)}>{tunnelLabel(tunnel)}</StatusBadge>
          </header>
          <dl className="px-4 py-1.5 sm:px-5">
            <InfoRow label="MikroTik">{access?.routerName || subscriber.routerName || "—"}</InfoRow>
            <InfoRow label="Management tunnel" mono>{access?.tunnelIp || "—"}</InfoRow>
            <InfoRow label="Client router IP" mono>{access?.cpeIp || host || "—"}</InfoRow>
            <InfoRow label="Remote access">{access?.label || "—"}</InfoRow>
            {access?.session ? (
              <InfoRow label="Open session">
                {access.session.mode || "proxy"} · {expiresLabel(access.session.expiresAt)}
              </InfoRow>
            ) : null}
          </dl>
        </section>

        <section className="card overflow-hidden">
          <header className="flex items-center gap-3 border-b border-border px-4 py-3 sm:px-5">
            <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary" aria-hidden="true">
              <MonitorSmartphone className="h-4 w-4" />
            </span>
            <div className="min-w-0">
              <h2 className="text-sm font-semibold">Open router</h2>
              <p className="truncate text-xs text-muted-foreground">Proxied through the management tunnel</p>
            </div>
          </header>
          <div className="grid gap-4 p-4 sm:p-5">
            <p className="text-sm text-muted-foreground">
              Opens this client's router page through the management tunnel. Enter the router admin password — the
              tunnel, address and web port are checked automatically. Your browser never talks to the private PPPoE
              address — surfing clients and live MikroTik settings stay untouched.
            </p>
            {access?.state === "tunnel-down" || access?.state === "no-tunnel" ? (
              <p className="notice">The management tunnel is not up — remote access cannot reach this client's router yet.</p>
            ) : null}
            {!online ? (
              <p className="notice">The client is offline right now — the router page may not answer until their session is up.</p>
            ) : null}
            {!host ? (
              <p className="notice">No router address is available for this client yet.</p>
            ) : (
              <p className="flex flex-wrap items-center gap-x-2 gap-y-1.5 text-sm text-muted-foreground">
                Target
                <code className="rounded-md bg-surface-muted px-1.5 py-0.5 font-mono text-xs font-semibold text-foreground">
                  {target}
                </code>
                <span className="opacity-50">·</span>
                user
                <code className="rounded-md bg-surface-muted px-1.5 py-0.5 font-mono text-xs font-semibold text-foreground">
                  {cpeUser}
                </code>
              </p>
            )}
            <form className="grid gap-4" onSubmit={connect}>
              <FormField
                id="remote-password"
                label="Router password"
                hint="The router admin password — the web port is detected automatically. Leave blank to use the account's saved router login. Anything typed is remembered on this device."
              >
                <input
                  id="remote-password"
                  type="password"
                  className="field"
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  autoComplete="new-password"
                  autoFocus
                />
              </FormField>
              {error ? (
                <p className="text-sm font-medium text-destructive" role="alert">
                  {error}
                </p>
              ) : null}
              <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
                <PrimaryButton type="submit" className="w-full sm:w-auto" disabled={!canOpen || busy}>
                  <ExternalLink className="h-4 w-4" aria-hidden="true" />
                  {busy ? "Checking & opening…" : "Open router page"}
                </PrimaryButton>
                <SecondaryButton type="button" className="w-full sm:w-auto" disabled={!canOpen || busy || wifiBusy} onClick={fetchWifi}>
                  <Wifi className="h-4 w-4" aria-hidden="true" />
                  {wifiBusy ? "Reading WiFi…" : "Fetch WiFi details"}
                </SecondaryButton>
                {access?.session ? (
                  <SecondaryButton
                    type="button"
                    className="w-full sm:w-auto"
                    onClick={() => window.open(access.session!.url, "_blank", "noopener,noreferrer")}
                  >
                    <ExternalLink className="h-4 w-4" aria-hidden="true" />
                    Reopen session ({expiresLabel(access.session.expiresAt)})
                  </SecondaryButton>
                ) : null}
              </div>
            </form>

            {wifiError ? (
              <p className="text-sm font-medium text-destructive" role="alert">
                {wifiError}
              </p>
            ) : null}
            {wifi ? (
              <div className="rounded-xl border border-border bg-muted/40 p-4">
                <p className="flex items-center gap-2 text-sm font-semibold text-foreground">
                  <Wifi className="h-4 w-4 text-primary" aria-hidden="true" />
                  WiFi on this router
                </p>
                <dl className="mt-2 grid gap-1.5 text-sm">
                  <div className="flex items-baseline justify-between gap-3">
                    <dt className="shrink-0 text-muted-foreground">WiFi name</dt>
                    <dd className="min-w-0 break-words text-right font-medium text-foreground">{wifi.ssid}</dd>
                  </div>
                  <div className="flex items-baseline justify-between gap-3">
                    <dt className="shrink-0 text-muted-foreground">WiFi password</dt>
                    <dd className="min-w-0 break-all text-right font-mono font-medium text-foreground">{wifi.password || "—"}</dd>
                  </div>
                </dl>
                <p className="mt-2 text-caption text-muted-foreground">
                  Saved to this client's record — included in their account WiFi SMS. Only MikroTik client routers answer.
                </p>
              </div>
            ) : null}
          </div>
        </section>
      </div>

      {opened && session ? (
        <p className="notice notice-info mt-4">
          Router page opened through the tunnel toward {session.target}. Session expires automatically after idle use.
        </p>
      ) : null}
      {message ? (
        <p className="notice mt-4" role="alert">
          {message}
        </p>
      ) : null}
    </div>
  );
}
