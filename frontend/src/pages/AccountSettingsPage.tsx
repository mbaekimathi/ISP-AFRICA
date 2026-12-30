import { Activity, AlertTriangle, ArrowDownToLine, ArrowUpFromLine, Clock, Cpu, Database, Gauge, HardDrive, MemoryStick, Router, Users, Wifi } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { formatBytes, formatDuration, latencyTone, MetricCard, openDropFor, percentTone, Sparkline, type HealthDrop, type MetricTone } from "@/components/performance/MetricCard";
import { PageHeader } from "@/components/ui/DetailGrid";
import { StatusBadge, type StatusTone } from "@/components/ui/StatusBadge";
import { usePageMeta } from "@/hooks/usePageMeta";
import { useSavedQuery } from "@/hooks/useSavedQuery";
import { apiRequest } from "@/lib/api";
import { clientPage } from "@/lib/accounts";
import { cn } from "@/lib/cn";
import { useAuth } from "@/providers/AuthProvider";

type ClientSystemHealth = {
  at: string;
  cpu: { cores: number; load1: number | null; load5: number | null; load15: number | null; percent: number | null };
  memory: { total: number; used: number; percent: number } | null;
  disk: { total: number; used: number; free: number; percent: number };
  database: { status: string; latencyMs: number; threads: number; uptimeSeconds: number };
  sessions: { sessions: number; staff: number; subscribers: number | null };
  api: { avgMs: number | null; maxMs: number | null; requestsPerMinute: number; tracked: number };
  host: { uptimeSeconds: number };
  uplink: { status: string; latencyMs: number | null };
  drops?: HealthDrop[];
};

type Device = {
  id: string;
  name: string;
  site: string;
  status: string;
  tunnelStatus: "up" | "down" | "unknown" | string;
  healthPercent?: number;
  routerosVersion?: string;
  role?: string;
  apiReady?: boolean;
};

type DevicePage = {
  devices: Device[];
  total: number;
  limit: number;
  offset: number;
  generatedAt?: string;
};

type UsageState = {
  downloadBytes: number;
  uploadBytes: number;
  totalBytes: number;
  dayDownloadBytes: number;
  dayUploadBytes: number;
  monthDownloadBytes: number;
  monthUploadBytes: number;
};

type LiveInterface = {
  name: string;
  type: string;
  running: boolean;
  disabled: boolean;
  comment: string;
  rxByte: string;
  txByte: string;
};

type RouterHealthDrop = {
  subject: string;
  reason: string;
  startedAt: string;
  endedAt: string | null;
  duration: string;
  open: boolean;
};

type RouterLive = {
  reachable: boolean;
  apiReady: boolean;
  name?: string;
  message: string;
  checkedAt: string;
  sample?: boolean;
  identity?: string;
  board?: string;
  version?: string;
  uptime?: string;
  cpuLoad?: string;
  cpu?: string;
  architecture?: string;
  freeMemory?: string | null;
  totalMemory?: string | null;
  interfaces?: LiveInterface[];
  interfaceCount?: number;
  hotspotActive?: number | null;
  pppoeActive?: number | null;
  usage?: UsageState;
  health?: { drops?: RouterHealthDrop[]; trend?: TrendPoint[] };
};

type RouterSample = {
  at: number;
  cpu: number | null;
  memory: number | null;
  sessions: number | null;
};

type RouterRate = { down: number | null; up: number | null };

type TrendPoint = { label: string; date: string; minutes: number; drops: number };

const HISTORY_LIMIT = 60;
const POLL_MS = 8000;
const ROUTER_TICK_MS = 5000;
const ROUTER_REFRESH_MS = 25000;
const ROUTER_BATCH = 3;
const ROUTER_HISTORY = 40;
const ROUTER_STALE_MS = ROUTER_REFRESH_MS * 3;
const TREND_REFRESH_MS = 5 * 60 * 1000;
const CLOCK_MS = 5000;

function parseLoad(value?: string | null) {
  const amount = Number(String(value ?? "").replace(/[^\d.]/g, ""));
  return Number.isFinite(amount) && String(value ?? "").trim() !== "" ? amount : null;
}

function amountOf(value?: string | null) {
  const amount = Number(String(value ?? "").replace(/[^\d.]/g, ""));
  return Number.isFinite(amount) ? amount : 0;
}

function memoryPercent(live: RouterLive | undefined) {
  if (!live) return null;
  const free = amountOf(live.freeMemory);
  const total = amountOf(live.totalMemory);
  if (!total) return null;
  return Math.max(0, Math.min(100, Math.round(((total - free) / total) * 100)));
}

function connectionTone(tunnelStatus: Device["tunnelStatus"]): { label: string; tone: StatusTone } {
  if (tunnelStatus === "up") return { label: "Online", tone: "online" };
  if (tunnelStatus === "down") return { label: "Offline", tone: "critical" };
  return { label: "Unknown", tone: "pending" };
}

function formatAge(ms: number) {
  const seconds = Math.max(0, Math.round(ms / 1000));
  if (seconds < 5) return "just now";
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  return `${Math.floor(minutes / 60)}h ago`;
}

function formatRate(mbps?: number | null) {
  if (mbps == null || !Number.isFinite(mbps)) return "—";
  if (mbps >= 100) return `${Math.round(mbps)} Mbps`;
  if (mbps >= 1) return `${mbps.toFixed(1)} Mbps`;
  if (mbps <= 0) return "0 Mbps";
  return `${Math.max(1, Math.round(mbps * 1000))} Kbps`;
}

function meterTone(percent: number | null): "ok" | "warn" | "crit" | undefined {
  if (percent == null) return undefined;
  if (percent >= 90) return "crit";
  if (percent >= 75) return "warn";
  return "ok";
}

function PulseDot({ critical }: { critical?: boolean }) {
  const color = critical ? "bg-destructive" : "bg-warning";
  return (
    <span className="relative flex h-2.5 w-2.5 shrink-0" aria-hidden="true">
      <span className={cn("animate-badge-ping absolute inline-flex h-full w-full rounded-full opacity-60", color)} />
      <span className={cn("relative inline-flex h-2.5 w-2.5 rounded-full", color)} />
    </span>
  );
}

function SummaryPill({
  icon,
  label,
  value,
  tone = "default",
}: {
  icon: ReactNode;
  label: string;
  value: ReactNode;
  tone?: "default" | "ok" | "warn" | "crit";
}) {
  const iconTone =
    tone === "ok"
      ? "bg-success-soft text-success"
      : tone === "warn"
        ? "bg-warning-soft text-warning"
        : tone === "crit"
          ? "bg-destructive-soft text-destructive"
          : "bg-primary/10 text-primary";
  return (
    <div className="flex items-center gap-2 rounded-full border border-border bg-surface-muted/70 py-1.5 pl-2 pr-3">
      <span className={cn("flex h-6 w-6 shrink-0 items-center justify-center rounded-full [&>svg]:h-3.5 [&>svg]:w-3.5", iconTone)} aria-hidden="true">
        {icon}
      </span>
      <span className="leading-tight">
        <span className="block text-[0.6rem] font-semibold uppercase tracking-wide text-muted-foreground">{label}</span>
        <span className="block text-xs font-semibold tabular">{value}</span>
      </span>
    </div>
  );
}

function StatusTimeline({ points }: { points: TrendPoint[] }) {
  return (
    <div className="flex h-5 items-stretch gap-[3px]" role="img" aria-label="Router health over the last hour, in five-minute steps">
      {points.map((point) => (
        <span
          key={point.date}
          title={`${point.date}${point.minutes > 0 ? ` — ${point.minutes} min down` : " — up"}`}
          className={cn("min-w-[2px] flex-1 rounded-full transition-colors", point.minutes > 0 ? "bg-destructive/70" : "bg-success/45")}
        />
      ))}
    </div>
  );
}

function DowntimeBars({ points }: { points: TrendPoint[] }) {
  const max = Math.max(10, ...points.map((point) => point.minutes), 1);
  return (
    <div>
      <div className="flex h-14 items-end gap-1" role="img" aria-label="Downtime minutes over the last 7 days">
        {points.map((point) => {
          const height = point.minutes > 0 ? Math.max(8, (point.minutes / max) * 100) : 4;
          return (
            <div key={point.date} className="flex min-w-0 flex-1 flex-col items-center justify-end gap-1" title={`${point.date}: ${point.minutes} min down · ${point.drops} drop${point.drops === 1 ? "" : "s"}`}>
              <span
                className={cn("w-full max-w-7 rounded-t", point.minutes > 0 ? "bg-destructive/60" : "bg-success/30")}
                style={{ height: `${height}%` }}
                aria-hidden="true"
              />
            </div>
          );
        })}
      </div>
      <div className="mt-1 flex gap-1 text-[0.6rem] font-medium uppercase tracking-wide text-muted-foreground">
        {points.map((point) => (
          <span key={point.date} className="min-w-0 flex-1 truncate text-center">
            {point.label}
          </span>
        ))}
      </div>
    </div>
  );
}

export function AccountSettingsPage() {
  usePageMeta("System performance — ISP CENTRIC", "Live analytics for the platform host, your account, and your MikroTik routers.");
  const { user } = useAuth();
  const [history, setHistory] = useState<ClientSystemHealth[]>([]);
  const [drops, setDrops] = useState<HealthDrop[]>([]);
  const [selectedSubject, setSelectedSubject] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [syncedAt, setSyncedAt] = useState(0);
  const [now, setNow] = useState(() => Date.now());

  const saved = useSavedQuery<DevicePage>("/api/mikrotiks?limit=50");
  const devices = useMemo(() => saved.data?.devices ?? [], [saved.data]);
  const [lives, setLives] = useState<Record<string, RouterLive>>({});
  const [samples, setSamples] = useState<Record<string, RouterSample[]>>({});
  const [rates, setRates] = useState<Record<string, RouterRate>>({});
  const [readAts, setReadAts] = useState<Record<string, number>>({});
  const [trends, setTrends] = useState<Record<string, TrendPoint[]>>({});
  const targetsRef = useRef<Device[]>([]);
  const fetchedAtRef = useRef<Record<string, number>>({});
  const trendAtRef = useRef<Record<string, number>>({});
  const usagePrevRef = useRef<Record<string, { at: number; rx: number; tx: number }>>({});
  const inflightRef = useRef<Set<string>>(new Set());

  const ordered = useMemo(
    () =>
      [...devices].sort((a, b) => {
        const aDown = a.tunnelStatus === "down" ? 0 : 1;
        const bDown = b.tunnelStatus === "down" ? 0 : 1;
        if (aDown !== bDown) return aDown - bDown;
        const healthDelta = (a.healthPercent ?? 100) - (b.healthPercent ?? 100);
        if (healthDelta !== 0) return healthDelta;
        return a.name.localeCompare(b.name);
      }),
    [devices],
  );
  const routerTargets = useMemo(() => devices.filter((device) => device.apiReady !== false && device.status !== "suspended"), [devices]);
  targetsRef.current = routerTargets;

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), CLOCK_MS);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    let cancelled = false;
    const load = () => {
      apiRequest<{ system: ClientSystemHealth }>("/api/client/system")
        .then((body) => {
          if (cancelled) return;
          setHistory((items) => [...items.slice(-(HISTORY_LIMIT - 1)), body.system]);
          setDrops(Array.isArray(body.system.drops) ? body.system.drops : []);
          setSyncedAt(Date.now());
          setMessage("");
        })
        .catch((error: unknown) => {
          if (!cancelled) setMessage(error instanceof Error ? error.message : "Could not load system performance.");
        })
        .finally(() => {
          if (!cancelled) setLoaded(true);
        });
    };
    const beat = () => {
      if (!document.hidden) load();
    };
    load();
    const timer = window.setInterval(beat, POLL_MS);
    document.addEventListener("visibilitychange", beat);
    window.addEventListener("focus", beat);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", beat);
      window.removeEventListener("focus", beat);
    };
  }, []);

  useEffect(() => {
    let mounted = true;
    const tick = () => {
      if (document.hidden) return;
      const nowTs = Date.now();
      const due = targetsRef.current
        .filter((device) => !inflightRef.current.has(device.id) && nowTs - (fetchedAtRef.current[device.id] ?? 0) >= ROUTER_REFRESH_MS)
        .sort((a, b) => (fetchedAtRef.current[a.id] ?? 0) - (fetchedAtRef.current[b.id] ?? 0))
        .slice(0, ROUTER_BATCH);
      for (const device of due) {
        inflightRef.current.add(device.id);
        apiRequest<{ live: RouterLive }>(`/api/mikrotiks/${device.id}/live`)
          .then((body) => {
            if (!mounted) return;
            const at = Date.now();
            setLives((current) => ({ ...current, [device.id]: body.live }));
            setReadAts((current) => ({ ...current, [device.id]: at }));
            if (body.live.reachable) {
              const usage = body.live.usage;
              const previous = usagePrevRef.current[device.id];
              if (usage) {
                usagePrevRef.current[device.id] = { at, rx: usage.downloadBytes, tx: usage.uploadBytes };
                if (previous && at > previous.at) {
                  const seconds = (at - previous.at) / 1000;
                  const downDelta = usage.downloadBytes - previous.rx;
                  const upDelta = usage.uploadBytes - previous.tx;
                  setRates((current) => ({
                    ...current,
                    [device.id]: {
                      down: downDelta >= 0 ? (downDelta * 8) / seconds / 1_000_000 : null,
                      up: upDelta >= 0 ? (upDelta * 8) / seconds / 1_000_000 : null,
                    },
                  }));
                }
              }
              const sample: RouterSample = {
                at,
                cpu: parseLoad(body.live.cpuLoad),
                memory: memoryPercent(body.live),
                sessions:
                  body.live.pppoeActive == null && body.live.hotspotActive == null
                    ? null
                    : (body.live.pppoeActive ?? 0) + (body.live.hotspotActive ?? 0),
              };
              setSamples((current) => ({
                ...current,
                [device.id]: [...(current[device.id] ?? []).slice(-(ROUTER_HISTORY - 1)), sample],
              }));
            }
          })
          .catch(() => undefined)
          .finally(() => {
            inflightRef.current.delete(device.id);
            fetchedAtRef.current[device.id] = Date.now();
          });
        if (nowTs - (trendAtRef.current[device.id] ?? 0) >= TREND_REFRESH_MS) {
          trendAtRef.current[device.id] = nowTs;
          apiRequest<{ trend: TrendPoint[] }>(`/api/mikrotiks/${device.id}/health?range=days`)
            .then((body) => {
              if (mounted) setTrends((current) => ({ ...current, [device.id]: body.trend }));
            })
            .catch(() => undefined);
        }
      }
    };
    const wake = () => {
      if (!document.hidden) tick();
    };
    tick();
    const timer = window.setInterval(tick, ROUTER_TICK_MS);
    document.addEventListener("visibilitychange", wake);
    return () => {
      mounted = false;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", wake);
    };
  }, []);

  const latest = history[history.length - 1];
  const trend = (pick: (sample: ClientSystemHealth) => number | null) => history.map(pick);
  const openDrops = drops.filter((drop) => drop.open);
  const visibleDrops = selectedSubject ? drops.filter((drop) => drop.subject === selectedSubject) : drops;
  const toggleSubject = (subject: string) => {
    setSelectedSubject((current) => (current === subject ? null : subject));
  };
  const online = devices.filter((device) => device.tunnelStatus === "up").length;
  const down = devices.filter((device) => device.tunnelStatus === "down").length;
  const syncAge = syncedAt ? now - syncedAt : null;
  const syncStale = syncAge != null && syncAge > POLL_MS * 3;
  const hasCritical = openDrops.some((drop) => drop.severity === "critical");

  return (
    <div className="page-shell py-8">
      <PageHeader
        title="System performance"
        description="Live analytics for the platform host and every MikroTik router on this account. Open a poor metric to see how long it dropped and what caused it."
      />
      {message ? (
        <p className="notice mt-4" role="alert">
          {message}
        </p>
      ) : null}
      {!latest ? (
        loaded ? null : (
          <div className="mt-6 grid gap-4 sm:grid-cols-2 xl:grid-cols-4" aria-hidden="true">
            {[0, 1, 2, 3].map((index) => (
              <div key={index} className="card p-5">
                <div className="skeleton h-4 w-1/3" />
                <div className="skeleton mt-3 h-8 w-1/2" />
                <div className="skeleton mt-4 h-12 w-full" />
              </div>
            ))}
            <span className="sr-only">Loading system performance…</span>
          </div>
        )
      ) : (
        <>
          <section className="card mt-2 flex flex-wrap items-center justify-between gap-x-6 gap-y-3 px-5 py-4" aria-label="Status summary">
            <div className="flex min-w-0 items-center gap-3">
              {openDrops.length === 0 && !syncStale ? (
                <span className="live-dot" aria-hidden="true" />
              ) : (
                <PulseDot critical={hasCritical || (down > 0 && online === 0)} />
              )}
              <div className="min-w-0">
                <p className="text-base font-semibold tracking-tight sm:text-lg">
                  {syncStale
                    ? "Connection to the monitor is stale"
                    : openDrops.length === 0
                      ? "All systems normal"
                      : `${openDrops.length} check${openDrops.length === 1 ? "" : "s"} need${openDrops.length === 1 ? "s" : ""} attention`}
                </p>
                <p className="mt-0.5 text-xs text-muted-foreground">
                  {syncStale
                    ? `Last update ${formatAge(syncAge ?? 0)} — retrying every ${POLL_MS / 1000}s`
                    : `Live host & router analytics · updated ${formatAge(syncAge ?? 0)}`}
                </p>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <SummaryPill
                icon={<Router />}
                label="Routers"
                value={devices.length ? `${online}/${devices.length} online` : "none"}
                tone={devices.length === 0 ? "default" : down > 0 ? (online === 0 ? "crit" : "warn") : "ok"}
              />
              <SummaryPill
                icon={<Wifi />}
                label="Subscribers"
                value={latest.sessions.subscribers == null ? "—" : `${latest.sessions.subscribers} live`}
              />
              <SummaryPill icon={<Users />} label="Sign-ins" value={latest.sessions.sessions} />
              <SummaryPill
                icon={<Gauge />}
                label="API"
                value={latest.api.avgMs == null ? "—" : `${latest.api.avgMs} ms`}
                tone={latest.api.avgMs == null ? "default" : latencyTone(latest.api.avgMs, 400, 1000) === "critical" ? "crit" : latencyTone(latest.api.avgMs, 400, 1000) === "warning" ? "warn" : "ok"}
              />
            </div>
          </section>

          {openDrops.length > 0 ? (
            <div className="notice notice-destructive mt-4" role="status">
              {openDrops.length === 1
                ? `${openDrops[0].subject} is ${openDrops[0].severity} — ${openDrops[0].reason} Ongoing for ${openDrops[0].duration}.`
                : `${openDrops.length} checks need attention. Select a metric card for cause and duration.`}
            </div>
          ) : null}
          <div className="mt-4 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <MetricCard
              title="CPU"
              icon={<Cpu className="h-4 w-4" aria-hidden="true" />}
              value={latest.cpu.percent == null ? "n/a" : `${latest.cpu.percent}%`}
              detail={
                latest.cpu.load1 == null
                  ? `${latest.cpu.cores} cores`
                  : `${latest.cpu.cores} cores · load ${latest.cpu.load1} / ${latest.cpu.load5} / ${latest.cpu.load15}`
              }
              points={trend((sample) => sample.cpu.percent)}
              meter={latest.cpu.percent}
              tone={percentTone(latest.cpu.percent)}
              issue={openDropFor(drops, "CPU")}
              selected={selectedSubject === "CPU"}
              onSelect={() => toggleSubject("CPU")}
            />
            <MetricCard
              title="Memory"
              icon={<MemoryStick className="h-4 w-4" aria-hidden="true" />}
              value={latest.memory ? `${latest.memory.percent}%` : "n/a"}
              detail={latest.memory ? `${formatBytes(latest.memory.used)} of ${formatBytes(latest.memory.total)}` : "Not reported on this host"}
              points={trend((sample) => sample.memory?.percent ?? null)}
              meter={latest.memory?.percent ?? null}
              tone={percentTone(latest.memory?.percent ?? null)}
              issue={openDropFor(drops, "Memory")}
              selected={selectedSubject === "Memory"}
              onSelect={() => toggleSubject("Memory")}
            />
            <MetricCard
              title="Disk space"
              icon={<HardDrive className="h-4 w-4" aria-hidden="true" />}
              value={`${latest.disk.percent}%`}
              detail={`${formatBytes(latest.disk.free)} free of ${formatBytes(latest.disk.total)}`}
              points={trend((sample) => sample.disk.percent)}
              meter={latest.disk.percent}
              tone={percentTone(latest.disk.percent)}
              issue={openDropFor(drops, "Disk space")}
              selected={selectedSubject === "Disk space"}
              onSelect={() => toggleSubject("Disk space")}
            />
            <MetricCard
              title="Database"
              icon={<Database className="h-4 w-4" aria-hidden="true" />}
              value={`${latest.database.latencyMs} ms`}
              detail={`${latest.database.threads} connections · up ${formatDuration(latest.database.uptimeSeconds)}`}
              points={trend((sample) => sample.database.latencyMs)}
              tone={latencyTone(latest.database.latencyMs, 500, 2000)}
              issue={openDropFor(drops, "Database")}
              selected={selectedSubject === "Database"}
              onSelect={() => toggleSubject("Database")}
            />
            <MetricCard
              title="System performance"
              icon={<Gauge className="h-4 w-4" aria-hidden="true" />}
              value={latest.api.avgMs == null ? "n/a" : `${latest.api.avgMs} ms`}
              detail={`avg API response · ${latest.api.requestsPerMinute} req/min`}
              points={trend((sample) => sample.api.avgMs)}
              tone={latencyTone(latest.api.avgMs, 400, 1000)}
              issue={openDropFor(drops, "System performance")}
              selected={selectedSubject === "System performance"}
              onSelect={() => toggleSubject("System performance")}
            />
            <MetricCard
              title="VPS connection"
              icon={<Wifi className="h-4 w-4" aria-hidden="true" />}
              value={
                <span className="flex items-center gap-2">
                  <StatusBadge tone={latest.uplink.status === "ok" ? "online" : "offline"}>
                    {latest.uplink.status === "ok" ? "Online" : "Down"}
                  </StatusBadge>
                  {latest.uplink.latencyMs != null ? `${latest.uplink.latencyMs} ms` : ""}
                </span>
              }
              detail="Outbound internet reachability from the server"
              points={trend((sample) => sample.uplink.latencyMs)}
              tone={latest.uplink.status === "ok" ? "primary" : "critical"}
              issue={openDropFor(drops, "VPS connection")}
              selected={selectedSubject === "VPS connection"}
              onSelect={() => toggleSubject("VPS connection")}
            />
            <MetricCard
              title="Account activity"
              icon={<Users className="h-4 w-4" aria-hidden="true" />}
              value={latest.sessions.sessions}
              detail={
                `${latest.sessions.sessions === 1 ? "1 sign-in" : `${latest.sessions.sessions} sign-ins`} on this account` +
                (latest.sessions.staff ? ` · ${latest.sessions.staff} by staff` : "") +
                (latest.sessions.subscribers == null ? "" : ` · ${latest.sessions.subscribers} subscribers live`)
              }
              points={trend((sample) => sample.sessions.sessions + (sample.sessions.subscribers ?? 0))}
              selected={selectedSubject === "Account activity"}
              onSelect={() => toggleSubject("Account activity")}
            />
            <MetricCard
              title="Host uptime"
              icon={<Clock className="h-4 w-4" aria-hidden="true" />}
              value={formatDuration(latest.host.uptimeSeconds)}
              detail={`Last checked ${latest.at.replace("T", " ")}`}
            />
          </div>

          <section className="card mt-6 overflow-hidden">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-5 py-4">
              <div>
                <h2 className="text-sm font-semibold tracking-tight">Connection & performance drops</h2>
                <p className="mt-1 text-xs text-muted-foreground">
                  {selectedSubject
                    ? `Showing recorded drops for ${selectedSubject}. Select the card again to clear the filter.`
                    : "When health is poor, each drop records the cause, when it started, and how long it lasted."}
                </p>
              </div>
              <p className="text-caption tabular text-muted-foreground">
                {visibleDrops.length} drop{visibleDrops.length === 1 ? "" : "s"}
                {selectedSubject ? ` · ${selectedSubject}` : ""}
              </p>
            </div>
            <div className="overflow-x-auto">
              <table className="data-table min-w-[44rem]">
                <thead className="text-xs text-muted-foreground">
                  <tr>
                    <th className="px-5 py-2.5 font-medium">Where</th>
                    <th className="px-5 py-2.5 font-medium">Cause</th>
                    <th className="px-5 py-2.5 font-medium">Started</th>
                    <th className="px-5 py-2.5 font-medium">Duration</th>
                    <th className="px-5 py-2.5 font-medium">Health</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleDrops.length === 0 ? (
                    <tr>
                      <td className="px-5 py-4 text-muted-foreground" colSpan={5}>
                        {selectedSubject
                          ? `No drops are recorded for ${selectedSubject} yet.`
                          : "No connection or performance drops are recorded yet."}
                      </td>
                    </tr>
                  ) : (
                    visibleDrops.map((drop) => (
                      <tr key={`${drop.subject}-${drop.startedAt}`} className="border-t border-border">
                        <td className="px-5 py-3 font-medium">{drop.subject}</td>
                        <td className="px-5 py-3 max-w-md">{drop.reason}</td>
                        <td className="px-5 py-3 tabular-nums whitespace-nowrap">{drop.startedAt}</td>
                        <td className="px-5 py-3 tabular-nums whitespace-nowrap">
                          {drop.open ? `${drop.duration} and ongoing` : drop.duration}
                        </td>
                        <td className="px-5 py-3">
                          <StatusBadge tone={drop.severity === "critical" ? "critical" : "due"}>
                            {drop.open ? (drop.severity === "critical" ? "Critical" : "Warning") : "Recovered"}
                          </StatusBadge>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}

      <section className="mt-8">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h2 className="flex items-center gap-2 text-base font-semibold tracking-tight">
              <Router className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
              Router performance
            </h2>
            <p className="mt-1 text-xs text-muted-foreground">
              {devices.length
                ? `${devices.length} router${devices.length === 1 ? "" : "s"} · ${online} online${down ? ` · ${down} offline` : ""} — live CPU, memory, throughput, and downtime per device.`
                : "No routers are saved on this account yet."}
            </p>
          </div>
          {devices.length ? (
            <Link
              to={user ? clientPage(user, "/mikrotiks") : "/mikrotiks"}
              className="text-xs font-semibold text-primary hover:underline"
            >
              Manage routers
            </Link>
          ) : null}
        </div>
        {saved.error ? (
          <p className="notice mt-4" role="alert">
            {saved.error}
          </p>
        ) : null}
        {!saved.data && !saved.error ? (
          <div className="mt-4 grid gap-4 sm:grid-cols-2 xl:grid-cols-3" aria-hidden="true">
            {[0, 1, 2].map((index) => (
              <div key={index} className="card p-5">
                <div className="skeleton h-4 w-1/2" />
                <div className="skeleton mt-3 h-6 w-2/3" />
                <div className="skeleton mt-4 h-14 w-full" />
              </div>
            ))}
            <span className="sr-only">Loading routers…</span>
          </div>
        ) : null}
        {ordered.length > 0 ? (
          <ul className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
            {ordered.map((device) => (
              <RouterCard
                key={device.id}
                device={device}
                live={lives[device.id]}
                points={samples[device.id] ?? []}
                rate={rates[device.id]}
                readAt={readAts[device.id]}
                trend={trends[device.id]}
                now={now}
                href={user ? clientPage(user, `/mikrotiks/${device.id}`) : `/mikrotiks/${device.id}`}
              />
            ))}
          </ul>
        ) : null}
      </section>

      <p className="mt-4 flex items-center gap-1.5 text-xs text-muted-foreground">
        <Activity className="h-3.5 w-3.5" aria-hidden="true" />
        Host metrics refresh every {POLL_MS / 1000} seconds — trends cover the last {Math.round((HISTORY_LIMIT * POLL_MS) / 60000)} minutes of this view. Each router is read about every {Math.round(ROUTER_REFRESH_MS / 1000)} seconds.
      </p>
    </div>
  );
}

function MeterTile({
  label,
  percent,
  caption,
}: {
  label: string;
  percent: number | null;
  caption?: string;
}) {
  const tone = meterTone(percent);
  return (
    <div className="rounded-lg bg-surface-muted px-2.5 py-2">
      <p className="text-[0.6rem] font-semibold uppercase tracking-wide text-muted-foreground">{label}</p>
      <p
        className={cn(
          "mt-0.5 text-sm font-semibold tabular",
          tone === "crit" ? "text-destructive" : tone === "warn" ? "text-warning" : "",
        )}
      >
        {percent == null ? (caption ?? "—") : `${percent}%`}
      </p>
      <div className="live-meter mt-1.5" data-tone={tone}>
        <span style={{ ["--meter" as string]: `${Math.min(100, Math.max(0, percent ?? 0))}%` }} />
      </div>
    </div>
  );
}

function RouterCard({
  device,
  live,
  points,
  rate,
  readAt,
  trend,
  now,
  href,
}: {
  device: Device;
  live?: RouterLive;
  points: RouterSample[];
  rate?: RouterRate;
  readAt?: number;
  trend?: TrendPoint[];
  now: number;
  href: string;
}) {
  const connection = connectionTone(device.tunnelStatus);
  const cpu = live?.reachable ? parseLoad(live.cpuLoad) : null;
  const memory = live?.reachable ? memoryPercent(live) : null;
  const sessions = live?.reachable && (live.pppoeActive != null || live.hotspotActive != null)
    ? (live.pppoeActive ?? 0) + (live.hotspotActive ?? 0)
    : null;
  const health = typeof device.healthPercent === "number" ? device.healthPercent : 100;
  const healthTone: MetricTone = device.tunnelStatus === "down" || health < 70 ? "critical" : health < 90 ? "warning" : "primary";
  const todayDown = live?.usage?.dayDownloadBytes;
  const todayUp = live?.usage?.dayUploadBytes;
  const openIssue = live?.health?.drops?.find((drop) => drop.open) ?? null;
  const liveTrend = live?.health?.trend;
  const interfaces = live?.interfaces ?? [];
  const linksUp = interfaces.filter((item) => item.running && !item.disabled).length;
  const linksDown = interfaces.filter((item) => !item.running && !item.disabled).length;
  const stale = readAt != null && now - readAt > ROUTER_STALE_MS;
  const totalWeekDown = trend ? trend.reduce((sum, point) => sum + point.minutes, 0) : null;
  const meta = [
    device.site,
    live?.board || "",
    live?.version || device.routerosVersion ? `RouterOS ${live?.version || device.routerosVersion}` : "",
  ].filter(Boolean).join(" · ");

  return (
    <li className="min-w-0">
      <article className="card flex h-full flex-col p-5">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="truncate text-base font-semibold">{device.name}</h3>
              <StatusBadge tone={connection.tone}>{connection.label}</StatusBadge>
              {device.status === "suspended" ? <StatusBadge tone="suspended">Suspended</StatusBadge> : null}
              {live?.sample ? <StatusBadge tone="pending">Sample</StatusBadge> : null}
              {stale ? <StatusBadge tone="due">Stale</StatusBadge> : null}
            </div>
            <p className="mt-0.5 truncate text-xs text-muted-foreground">
              {meta || "MikroTik router"}
            </p>
          </div>
          <span className={cn("shrink-0 text-right", healthTone === "critical" ? "text-destructive" : healthTone === "warning" ? "text-warning" : "text-success")}>
            <span className="block text-lg font-semibold tabular leading-none">{health}%</span>
            <span className="mt-1 block text-[0.6rem] font-semibold uppercase tracking-wide text-muted-foreground">24h uptime</span>
          </span>
        </div>

        {!device.apiReady ? (
          <p className="mt-4 rounded-lg border border-border bg-surface-muted px-3 py-2 text-xs text-muted-foreground">
            Save the API password on this router's page to read its performance.
          </p>
        ) : (
          <>
            {liveTrend && liveTrend.length > 0 ? (
              <div className="mt-4">
                <div className="mb-1.5 flex items-center justify-between gap-2">
                  <p className="text-[0.6rem] font-semibold uppercase tracking-wide text-muted-foreground">Status · last hour</p>
                  {openIssue ? (
                    <span className="truncate text-[0.65rem] font-medium text-destructive">{openIssue.subject} down</span>
                  ) : null}
                </div>
                <StatusTimeline points={liveTrend} />
              </div>
            ) : null}

            <div className="mt-4 grid grid-cols-3 gap-2">
              <MeterTile label="CPU" percent={cpu} />
              <MeterTile label="Memory" percent={memory} />
              <div className="rounded-lg bg-surface-muted px-2.5 py-2">
                <p className="text-[0.6rem] font-semibold uppercase tracking-wide text-muted-foreground">Sessions</p>
                <p className="mt-0.5 text-sm font-semibold tabular">{sessions == null ? "—" : sessions}</p>
                <p className="mt-1.5 truncate text-[0.62rem] text-muted-foreground">
                  {live?.reachable ? `${live.pppoeActive ?? 0} pppoe · ${live.hotspotActive ?? 0} hotspot` : " "}
                </p>
              </div>
            </div>

            <div className="mt-2 grid grid-cols-2 gap-2">
              <div className="rounded-lg bg-surface-muted px-2.5 py-2">
                <p className="text-[0.6rem] font-semibold uppercase tracking-wide text-muted-foreground">Live throughput</p>
                <p className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs font-semibold tabular">
                  <span className="inline-flex items-center gap-1">
                    <ArrowDownToLine className="h-3 w-3 text-primary" aria-hidden="true" />
                    {formatRate(rate?.down)}
                  </span>
                  <span className="inline-flex items-center gap-1">
                    <ArrowUpFromLine className="h-3 w-3 text-accent" aria-hidden="true" />
                    {formatRate(rate?.up)}
                  </span>
                </p>
              </div>
              <div className="rounded-lg bg-surface-muted px-2.5 py-2">
                <p className="text-[0.6rem] font-semibold uppercase tracking-wide text-muted-foreground">Data today</p>
                <p className="mt-0.5 truncate text-xs font-semibold tabular">
                  {todayDown != null || todayUp != null
                    ? `↓ ${formatBytes(todayDown ?? 0)} · ↑ ${formatBytes(todayUp ?? 0)}`
                    : "—"}
                </p>
              </div>
            </div>

            <p className="mt-2.5 text-[0.65rem] text-muted-foreground">
              {live?.reachable
                ? `Up ${live.uptime || "—"}${interfaces.length ? ` · ${linksUp}/${interfaces.length} links up${linksDown ? ` (${linksDown} down)` : ""}` : ""}`
                : live?.message || "Waiting for the first read…"}
            </p>

            {openIssue ? (
              <p className="mt-2 flex items-start gap-1.5 rounded-lg border border-destructive-border/60 bg-destructive-soft/60 px-2.5 py-1.5 text-[0.7rem] font-medium text-destructive">
                <AlertTriangle className="mt-px h-3 w-3 shrink-0" aria-hidden="true" />
                {openIssue.reason} — for {openIssue.duration}
              </p>
            ) : null}

            <div className="mt-3 grid gap-3 sm:grid-cols-2">
              <div>
                <p className="text-[0.6rem] font-semibold uppercase tracking-wide text-muted-foreground">CPU trend</p>
                <Sparkline points={points.map((sample) => sample.cpu)} tone={cpu != null ? percentTone(cpu) : "primary"} />
              </div>
              <div>
                <p className="text-[0.6rem] font-semibold uppercase tracking-wide text-muted-foreground">Memory trend</p>
                <Sparkline points={points.map((sample) => sample.memory)} tone={memory != null ? percentTone(memory) : "primary"} />
              </div>
            </div>

            <div className="mt-3">
              <div className="flex items-center justify-between gap-2">
                <p className="text-[0.6rem] font-semibold uppercase tracking-wide text-muted-foreground">Downtime · last 7 days</p>
                {totalWeekDown != null ? (
                  <p className="text-[0.65rem] tabular text-muted-foreground">{totalWeekDown} min total</p>
                ) : null}
              </div>
              {trend ? (
                <div className="mt-1.5">
                  <DowntimeBars points={trend} />
                </div>
              ) : (
                <div className="skeleton mt-1.5 h-16 w-full" />
              )}
            </div>
          </>
        )}

        <div className="mt-auto flex items-center justify-between gap-3 pt-4">
          <Link to={href} className="text-xs font-semibold text-primary hover:underline">
            Open live view
          </Link>
          {device.apiReady ? (
            <span className="text-[0.65rem] tabular text-muted-foreground" title={live?.checkedAt ? `Router read at ${live.checkedAt}` : undefined}>
              {readAt ? (stale ? `last read ${formatAge(now - readAt)}` : `read ${formatAge(now - readAt)}`) : "reading…"}
            </span>
          ) : null}
        </div>
      </article>
    </li>
  );
}
