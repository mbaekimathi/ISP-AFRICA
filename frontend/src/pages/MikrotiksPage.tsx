import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import {
  Activity,
  ChevronLeft,
  ChevronRight,
  CirclePause,
  CirclePlay,
  CirclePlus,
  HeartPulse,
  MapPin,
  Router,
  Trash2,
  Upload,
  Wifi,
  WifiOff,
} from "lucide-react";
import { DestructiveButton, PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { EmptyState } from "@/components/ui/EmptyState";
import { StatusBadge, type StatusTone } from "@/components/ui/StatusBadge";
import { usePageMeta } from "@/hooks/usePageMeta";
import { useSavedQuery } from "@/hooks/useSavedQuery";
import { apiRequest } from "@/lib/api";
import { clientPage } from "@/lib/accounts";
import { useAuth } from "@/providers/AuthProvider";
import { cn } from "@/lib/cn";

type PendingAction = {
  action: "suspend" | "delete";
  email: string;
  expiresAt: string | null;
  requestedAt: string | null;
};

type Device = {
  id: string;
  name: string;
  site: string;
  status: string;
  tunnelStatus: "up" | "down" | "unknown" | string;
  healthPercent?: number;
  pendingAction?: PendingAction | null;
  routerosVersion?: string;
  role?: string;
  latitude?: number | null;
  longitude?: number | null;
};

type DevicePage = {
  devices: Device[];
  total: number;
  limit: number;
  offset: number;
  generatedAt?: string;
};

type LocationGroup = {
  key: string;
  label: string;
  devices: Device[];
};

type StatusFilter = "all" | "up" | "down" | "suspended";

/** Nearby routers share one category: every 0.10° of lat/lon is one cell (~11 km). */
const LOCATION_STEP = 0.1;

function connectionState(tunnelStatus: Device["tunnelStatus"]): { label: string; tone: StatusTone } {
  if (tunnelStatus === "up") return { label: "Online", tone: "online" };
  if (tunnelStatus === "down") return { label: "Offline", tone: "critical" };
  return { label: "Unknown", tone: "due" };
}

function deviceTile(device: Device) {
  if (device.status === "suspended") return "icon-tile-warning";
  if (device.tunnelStatus === "up") return "icon-tile-success";
  if (device.tunnelStatus === "down") return "icon-tile-danger";
  return "icon-tile-muted";
}

function deviceEdge(device: Device) {
  if (device.status === "suspended") return "bg-warning/70";
  if (device.tunnelStatus === "up") return "bg-success/60";
  if (device.tunnelStatus === "down") return "bg-destructive/60";
  return "bg-border";
}

function deviceStatusLabel(status: string) {
  if (status === "identity") return "Setting up";
  if (status === "waiting") return "Awaiting router";
  return status;
}

function healthTone(percent: number, tunnelStatus: Device["tunnelStatus"]) {
  if (tunnelStatus === "down") return "text-destructive";
  if (tunnelStatus !== "up") return "text-muted-foreground";
  if (percent >= 90) return "text-success";
  if (percent >= 70) return "text-warning";
  return "text-destructive";
}

function healthTrack(percent: number, tunnelStatus: Device["tunnelStatus"]) {
  if (tunnelStatus === "down") return "stroke-destructive";
  if (tunnelStatus !== "up") return "stroke-muted-foreground/40";
  if (percent >= 90) return "stroke-success";
  if (percent >= 70) return "stroke-warning";
  return "stroke-destructive";
}

function HealthMeter({
  percent,
  tunnelStatus,
  checking,
  tick,
  checkedAt,
}: {
  percent: number;
  tunnelStatus: Device["tunnelStatus"];
  checking?: boolean;
  tick?: number;
  checkedAt?: string;
}) {
  const value = Math.max(0, Math.min(100, Math.round(percent)));
  const liveDown = tunnelStatus === "down";
  const liveUp = tunnelStatus === "up";
  const radius = 18;
  const circumference = 2 * Math.PI * radius;
  const offset = circumference * (1 - value / 100);
  const title = liveDown
    ? `Live check: tunnel down · ${value}% uptime over the last 24 hours`
    : liveUp
      ? `Live check: online · ${value}% uptime over the last 24 hours`
      : `Tunnel not verified yet · ${value}% uptime over the last 24 hours`;
  return (
    <div
      className="flex shrink-0 flex-col items-center gap-1"
      title={checkedAt ? `${title} · Checked ${checkedAt}` : title}
    >
      <div className="relative h-12 w-12">
        {liveUp ? (
          <span
            className="pointer-events-none absolute inset-0 rounded-full bg-success/15 animate-badge-ping"
            aria-hidden="true"
          />
        ) : null}
        <svg
          key={tick}
          viewBox="0 0 44 44"
          className={cn("relative h-12 w-12 -rotate-90", checking && "opacity-80")}
          aria-hidden="true"
        >
          <circle cx="22" cy="22" r={radius} fill="none" className="stroke-border" strokeWidth="4" />
          <circle
            cx="22"
            cy="22"
            r={radius}
            fill="none"
            className={cn("transition-[stroke-dashoffset] duration-500 ease-out", healthTrack(value, tunnelStatus))}
            strokeWidth="4"
            strokeLinecap="round"
            strokeDasharray={circumference}
            strokeDashoffset={offset}
          />
          {checking ? (
            <circle
              cx="22"
              cy="22"
              r={radius}
              fill="none"
              className="stroke-primary/40"
              strokeWidth="4"
              strokeLinecap="round"
              strokeDasharray={`${circumference * 0.22} ${circumference}`}
              style={{ animation: "spin 1.1s linear infinite" }}
            />
          ) : null}
        </svg>
        <span
          className={cn(
            "absolute inset-0 flex items-center justify-center text-[0.7rem] font-bold tabular",
            healthTone(value, tunnelStatus),
          )}
        >
          {value}%
        </span>
      </div>
      <span
        className={cn(
          "inline-flex items-center gap-1 text-[0.65rem] font-semibold uppercase tracking-wide",
          liveDown ? "text-destructive" : liveUp ? "text-success" : "text-muted-foreground",
        )}
      >
        <HeartPulse className={cn("h-3 w-3", (liveUp || checking) && "animate-pulse")} aria-hidden="true" />
        {checking ? "Checking" : liveDown ? "Down" : liveUp ? "Live" : "Health"}
        {liveUp && !checking ? <span className="live-dot scale-75" aria-hidden="true" /> : null}
      </span>
      <span className="sr-only">
        {title}
        {checking ? " Checking now." : ""}
      </span>
    </div>
  );
}

function floorStep(value: number, step: number) {
  return Math.floor(value / step) * step;
}

function formatStep(value: number) {
  return value.toFixed(1);
}

function locationKey(device: Device) {
  const lat = device.latitude;
  const lon = device.longitude;
  if (typeof lat !== "number" || typeof lon !== "number" || Number.isNaN(lat) || Number.isNaN(lon)) {
    return "unlocated";
  }
  const lat0 = floorStep(lat, LOCATION_STEP);
  const lon0 = floorStep(lon, LOCATION_STEP);
  return `${formatStep(lat0)}:${formatStep(lon0)}`;
}

function commonSite(devices: Device[]) {
  const counts = new Map<string, number>();
  for (const device of devices) {
    const site = device.site.trim();
    if (!site) continue;
    counts.set(site, (counts.get(site) ?? 0) + 1);
  }
  let best = "";
  let bestCount = 0;
  for (const [site, count] of counts) {
    if (count > bestCount || (count === bestCount && site.localeCompare(best) < 0)) {
      best = site;
      bestCount = count;
    }
  }
  return best;
}

function locationLabel(key: string, devices: Device[]) {
  const site = commonSite(devices);
  if (key === "unlocated") return site || "Unlocated";
  return site || `Area ${key.replace(":", ", ")}`;
}

function deviceHealth(device: Device) {
  return typeof device.healthPercent === "number" ? device.healthPercent : 100;
}

function matchesStatus(device: Device, filter: StatusFilter) {
  if (filter === "suspended") return device.status === "suspended";
  if (filter === "up") return device.tunnelStatus === "up";
  if (filter === "down") return device.tunnelStatus === "down";
  return true;
}

function groupByLocation(devices: Device[]): LocationGroup[] {
  const buckets = new Map<string, Device[]>();
  for (const device of devices) {
    const key = locationKey(device);
    const list = buckets.get(key) ?? [];
    list.push(device);
    buckets.set(key, list);
  }
  const groups: LocationGroup[] = [];
  for (const [key, items] of buckets) {
    const sorted = [...items].sort((a, b) => {
      const healthDelta = deviceHealth(a) - deviceHealth(b);
      if (healthDelta !== 0) return healthDelta;
      return a.name.localeCompare(b.name);
    });
    groups.push({
      key,
      label: locationLabel(key, sorted),
      devices: sorted,
    });
  }
  groups.sort((a, b) => {
    if (a.key === "unlocated") return 1;
    if (b.key === "unlocated") return -1;
    return a.label.localeCompare(b.label) || a.key.localeCompare(b.key);
  });
  return groups;
}

function roleChips(role?: string) {
  return (role || "")
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

function CardSkeleton() {
  return (
    <div className="card relative overflow-hidden p-4 pl-5 sm:p-5 sm:pl-6" aria-hidden="true">
      <span className="absolute inset-y-0 left-0 w-1 bg-border" />
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="skeleton h-11 w-11 rounded-2xl" />
          <div className="grid gap-2">
            <div className="skeleton h-4 w-32" />
            <div className="skeleton h-3.5 w-20" />
          </div>
        </div>
        <div className="skeleton h-12 w-12 rounded-full" />
      </div>
      <div className="mt-4 flex gap-1.5">
        <div className="skeleton h-5 w-16 rounded-full" />
        <div className="skeleton h-5 w-20 rounded-full" />
      </div>
      <div className="mt-5 flex gap-2">
        <div className="skeleton h-10 w-24 rounded-lg" />
        <div className="skeleton h-10 w-24 rounded-lg" />
        <div className="skeleton h-10 w-24 rounded-lg" />
      </div>
    </div>
  );
}

export function MikrotiksPage() {
  usePageMeta("Mikrotiks — ISP CENTRIC", "Saved MikroTik records.");
  const { user } = useAuth();
  const [offset, setOffset] = useState(0);
  const [reload, setReload] = useState(0);
  const [locationFilter, setLocationFilter] = useState("all");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const saved = useSavedQuery<DevicePage>(`/api/mikrotiks?limit=50&offset=${offset}&reload=${reload}`);
  const page = saved.data;
  const [actionError, setActionError] = useState("");
  const [actionNote, setActionNote] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [healthTick, setHealthTick] = useState(0);
  const [healthChecking, setHealthChecking] = useState(false);
  const lastHealthAt = useRef("");
  const href = (path: string) => (user ? clientPage(user, path) : path);

  const groups = useMemo(() => groupByLocation(page?.devices ?? []), [page?.devices]);
  const counts = useMemo(() => {
    const devices = page?.devices ?? [];
    return {
      up: devices.filter((device) => device.tunnelStatus === "up").length,
      down: devices.filter((device) => device.tunnelStatus === "down").length,
      suspended: devices.filter((device) => device.status === "suspended").length,
    };
  }, [page?.devices]);
  const visibleGroups = useMemo(() => {
    const byLocation =
      locationFilter === "all" ? groups : groups.filter((group) => group.key === locationFilter);
    if (statusFilter === "all") return byLocation;
    return byLocation
      .map((group) => ({ ...group, devices: group.devices.filter((device) => matchesStatus(device, statusFilter)) }))
      .filter((group) => group.devices.length > 0);
  }, [groups, locationFilter, statusFilter]);

  useEffect(() => {
    if (locationFilter !== "all" && !groups.some((group) => group.key === locationFilter)) {
      setLocationFilter("all");
    }
  }, [groups, locationFilter]);

  useEffect(() => {
    const stamp = page?.generatedAt || "";
    if (!stamp || stamp === lastHealthAt.current) return;
    lastHealthAt.current = stamp;
    setHealthTick((current) => current + 1);
    setHealthChecking(false);
  }, [page?.generatedAt]);

  useEffect(() => {
    if (!page) return;
    // useSavedQuery refreshes every 10s; show the probe spinner shortly before each pass.
    const timer = window.setInterval(() => setHealthChecking(true), 9000);
    return () => window.clearInterval(timer);
  }, [page]);

  function changePage(nextOffset: number) {
    setLocationFilter("all");
    setStatusFilter("all");
    setOffset(nextOffset);
  }

  async function setSuspended(device: Device, suspended: boolean) {
    setActionError("");
    setActionNote("");
    setBusyId(device.id);
    try {
      if (!suspended) {
        await apiRequest(`/api/mikrotiks/${device.id}/unsuspend`, {
          method: "POST",
          body: "{}",
        });
        setActionNote(`${device.name} was unsuspended.`);
        setReload((current) => current + 1);
        return;
      }
      const body = await apiRequest<{ message?: string; email?: string }>(`/api/mikrotiks/${device.id}/suspend`, {
        method: "POST",
        body: "{}",
      });
      setActionNote(body.message || `A confirmation email was sent${body.email ? ` to ${body.email}` : ""}.`);
      setReload((current) => current + 1);
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : "The router status could not be changed.");
    } finally {
      setBusyId(null);
    }
  }

  async function requestDelete(device: Device) {
    setActionError("");
    setActionNote("");
    setBusyId(device.id);
    try {
      const body = await apiRequest<{ message?: string; email?: string }>(`/api/mikrotiks/${device.id}/delete`, {
        method: "POST",
        body: "{}",
      });
      setActionNote(body.message || `A confirmation email was sent${body.email ? ` to ${body.email}` : ""}.`);
      setReload((current) => current + 1);
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : "The router could not be deleted.");
    } finally {
      setBusyId(null);
    }
  }

  async function cancelPending(device: Device) {
    setActionError("");
    setActionNote("");
    setBusyId(device.id);
    try {
      await apiRequest(`/api/mikrotiks/${device.id}/cancel-action`, { method: "POST", body: "{}" });
      setActionNote(`The pending ${device.pendingAction?.action || "action"} confirmation was cancelled.`);
      setReload((current) => current + 1);
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : "The pending confirmation could not be cancelled.");
    } finally {
      setBusyId(null);
    }
  }

  const stats: { id: StatusFilter; label: string; value: number | null; icon: typeof Wifi; tile: string }[] = [
    { id: "all", label: "Routers", value: page ? page.total : null, icon: Router, tile: "icon-tile-primary" },
    { id: "up", label: "Online", value: page ? counts.up : null, icon: Wifi, tile: "icon-tile-success" },
    { id: "down", label: "Offline", value: page ? counts.down : null, icon: WifiOff, tile: "icon-tile-danger" },
    { id: "suspended", label: "Suspended", value: page ? counts.suspended : null, icon: CirclePause, tile: "icon-tile-warning" },
  ];

  let cardIndex = 0;

  return (
    <div className="page-shell py-6 sm:py-8">
      {/* ---- fleet hero ---- */}
      <section className="hero-panel animate-rise p-5 sm:p-7">
        <div className="flex flex-col gap-5 sm:flex-row sm:items-center sm:gap-6">
          <span
            className="icon-tile icon-tile-primary h-14 w-14 rounded-2xl ring-1 ring-inset ring-primary/20"
            aria-hidden="true"
          >
            <Router className="h-7 w-7" />
          </span>
          <div className="min-w-0 flex-1">
            <p className="text-xs font-semibold uppercase tracking-[0.16em] text-accent">Network fleet</p>
            <h1 className="mt-1 text-2xl font-bold tracking-tight sm:text-3xl">MikroTik routers</h1>
            <p className="mt-1.5 max-w-xl text-sm leading-6 text-muted-foreground">
              {page
                ? `${page.total} router${page.total === 1 ? "" : "s"} across ${groups.length} location${groups.length === 1 ? "" : "s"}`
                : "Loading your routers…"}
              {page?.generatedAt ? ` — tunnels checked ${page.generatedAt}` : ""}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <SecondaryButton to={href("/mikrotiks/import-clients")}>
              <Upload className="h-4 w-4" aria-hidden="true" />
              Import clients
            </SecondaryButton>
            <PrimaryButton to={href("/mikrotiks/onboard")}>
              <CirclePlus className="h-4 w-4" aria-hidden="true" />
              Onboard MikroTik
            </PrimaryButton>
          </div>
        </div>
      </section>

      {/* ---- fleet status ---- */}
      <section className="mt-5 grid grid-cols-2 gap-3 lg:grid-cols-4" aria-label="Fleet status">
        {stats.map((stat, index) => {
          const active = statusFilter === stat.id;
          return (
            <button
              key={stat.id}
              type="button"
              aria-pressed={active}
              onClick={() => setStatusFilter(stat.id)}
              title={stat.id === "all" ? "Show every router" : `Show only ${stat.label.toLowerCase()} routers`}
              className="stat-tile animate-rise"
              data-active={active}
              style={{ "--rise-delay": `${60 + index * 50}ms` } as CSSProperties}
            >
              <span className={cn("icon-tile h-10 w-10", stat.tile)} aria-hidden="true">
                <stat.icon className="h-5 w-5" />
              </span>
              <span className="min-w-0">
                <span className="block text-xl font-bold tracking-tight tabular">
                  {stat.value === null ? "—" : stat.value}
                </span>
                <span className="block truncate text-caption font-semibold uppercase tracking-wide text-muted-foreground">
                  {stat.label}
                </span>
              </span>
            </button>
          );
        })}
      </section>

      {saved.error || actionError ? (
        <p className="notice notice-destructive mt-5" role="alert">
          {saved.error || actionError}
        </p>
      ) : null}
      {actionNote ? (
        <p
          className="notice mt-5 border-success-border/60 bg-success-soft/70 text-success"
          role="status"
        >
          {actionNote}
        </p>
      ) : null}

      {page?.devices.length === 0 ? (
        <div className="mt-6">
          <EmptyState
            icon={<Router />}
            title="No routers are saved yet"
            description="Onboard your first MikroTik to manage tunnels, PPPoE, and hotspot access from here."
            action={
              <PrimaryButton to={href("/mikrotiks/onboard")}>
                <CirclePlus className="h-4 w-4" aria-hidden="true" />
                Onboard MikroTik
              </PrimaryButton>
            }
          />
        </div>
      ) : null}

      {!page && !saved.error ? (
        <div className="mt-6 grid gap-4 sm:grid-cols-2 xl:grid-cols-3" aria-hidden="true">
          {Array.from({ length: 6 }).map((_, index) => (
            <CardSkeleton key={index} />
          ))}
        </div>
      ) : null}

      {page && page.devices.length > 0 ? (
        <div className="mt-5 grid gap-5 sm:mt-6 sm:gap-6">
          {groups.length > 1 ? (
            <div className="flex flex-wrap gap-2" aria-label="Location categories">
              <button
                type="button"
                onClick={() => setLocationFilter("all")}
                className={cn(
                  "inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-semibold transition duration-fast ease-out",
                  locationFilter === "all"
                    ? "border-primary bg-primary/10 text-primary"
                    : "border-border bg-surface text-muted-foreground hover:border-primary/50 hover:text-foreground",
                )}
              >
                All locations
                <span
                  className={cn(
                    "inline-flex min-h-4 min-w-4 items-center justify-center rounded-full px-1 text-[0.6rem] font-bold leading-none",
                    locationFilter === "all" ? "bg-primary text-white" : "bg-foreground/10 text-muted-foreground",
                  )}
                >
                  {page.devices.length}
                </span>
              </button>
              {groups.map((group) => {
                const active = locationFilter === group.key;
                return (
                  <button
                    key={group.key}
                    type="button"
                    onClick={() => setLocationFilter(group.key)}
                    className={cn(
                      "inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-semibold transition duration-fast ease-out",
                      active
                        ? "border-primary bg-primary/10 text-primary"
                        : "border-border bg-surface text-muted-foreground hover:border-primary/50 hover:text-foreground",
                    )}
                  >
                    <MapPin className="h-3.5 w-3.5" aria-hidden="true" />
                    {group.label}
                    <span
                      className={cn(
                        "inline-flex min-h-4 min-w-4 items-center justify-center rounded-full px-1 text-[0.6rem] font-bold leading-none",
                        active ? "bg-primary text-white" : "bg-foreground/10 text-muted-foreground",
                      )}
                    >
                      {group.devices.length}
                    </span>
                  </button>
                );
              })}
            </div>
          ) : null}

          {page.devices.length > 0 && visibleGroups.length === 0 ? (
            <EmptyState
              icon={<WifiOff />}
              title="No routers match this filter"
              description="Try a different status or location to see more routers."
              action={
                <SecondaryButton
                  type="button"
                  onClick={() => {
                    setStatusFilter("all");
                    setLocationFilter("all");
                  }}
                >
                  Clear filters
                </SecondaryButton>
              }
            />
          ) : null}

          {visibleGroups.map((group) => (
            <section key={group.key} className="grid gap-3">
              <div className="section-heading">
                <h2 className="inline-flex items-center gap-2">
                  <MapPin className="h-3.5 w-3.5 text-muted-foreground" aria-hidden="true" />
                  {group.label}
                </h2>
                <span className="section-count">{group.devices.length}</span>
              </div>
              <ul className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
                {group.devices.map((device) => {
                  const index = cardIndex++;
                  const suspended = device.status === "suspended";
                  const busy = busyId === device.id;
                  const connection = connectionState(device.tunnelStatus);
                  const healthPercent = typeof device.healthPercent === "number" ? device.healthPercent : 100;
                  const roles = roleChips(device.role);
                  return (
                    <li key={device.id} className="min-w-0">
                      <article
                        className="card hover-lift animate-rise relative flex h-full flex-col overflow-hidden"
                        style={{ "--rise-delay": `${Math.min(index, 12) * 40}ms` } as CSSProperties}
                      >
                        <span
                          className={cn("absolute inset-y-0 left-0 w-1", deviceEdge(device))}
                          aria-hidden="true"
                        />
                        <div className="flex flex-1 flex-col p-4 pl-5 sm:p-5 sm:pl-6">
                          <div className="flex items-start justify-between gap-3">
                            <div className="flex min-w-0 items-start gap-3">
                              <span
                                className={cn("icon-tile h-11 w-11 rounded-2xl", deviceTile(device))}
                                aria-hidden="true"
                              >
                                <Router className="h-5 w-5" />
                              </span>
                              <div className="min-w-0">
                                <h3 className="truncate text-base font-semibold tracking-tight">{device.name}</h3>
                                <p className="mt-0.5 flex min-w-0 items-center gap-1.5 text-sm text-muted-foreground">
                                  <MapPin className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                                  <span className="truncate">{device.site || "No site set"}</span>
                                </p>
                              </div>
                            </div>
                            <HealthMeter
                              percent={healthPercent}
                              tunnelStatus={device.tunnelStatus}
                              checking={healthChecking || saved.loading}
                              tick={healthTick}
                              checkedAt={page.generatedAt}
                            />
                          </div>

                          <div className="mt-4 flex flex-wrap items-center gap-1.5">
                            <StatusBadge tone={connection.tone}>{connection.label}</StatusBadge>
                            {device.status !== "active" ? (
                              <StatusBadge tone={suspended ? "suspended" : "pending"}>
                                {suspended ? "Suspended" : deviceStatusLabel(device.status)}
                              </StatusBadge>
                            ) : null}
                            {device.pendingAction ? (
                              <StatusBadge tone="pending">
                                {device.pendingAction.action === "delete" ? "Delete emailed" : "Suspend emailed"}
                              </StatusBadge>
                            ) : null}
                            {roles.map((role) => (
                              <span
                                key={role}
                                className="inline-flex items-center rounded-full border border-border bg-surface-muted px-2 py-0.5 text-caption font-semibold capitalize text-muted-foreground"
                              >
                                {role}
                              </span>
                            ))}
                            {device.routerosVersion ? (
                              <span className="text-caption font-medium tabular text-muted-foreground">
                                RouterOS {device.routerosVersion}
                              </span>
                            ) : null}
                          </div>

                          {device.pendingAction ? (
                            <p className="mt-4 rounded-xl border border-info-border/60 bg-info-soft/70 px-3 py-2 text-xs text-info">
                              Confirm {device.pendingAction.action} in the email sent to {device.pendingAction.email}
                              {device.pendingAction.expiresAt ? ` · expires ${device.pendingAction.expiresAt}` : ""}.
                            </p>
                          ) : null}

                          <div className="mt-auto flex flex-wrap gap-2 pt-5">
                            <PrimaryButton to={href(`/mikrotiks/${device.id}`)} className="max-sm:flex-1">
                              <Activity className="h-4 w-4" aria-hidden="true" />
                              View live
                            </PrimaryButton>
                            {device.pendingAction ? (
                              <SecondaryButton
                                type="button"
                                disabled={busy}
                                onClick={() => void cancelPending(device)}
                                className="max-sm:flex-1"
                              >
                                {busy ? "Cancelling…" : "Cancel email"}
                              </SecondaryButton>
                            ) : (
                              <>
                                <SecondaryButton
                                  type="button"
                                  disabled={busy}
                                  onClick={() => void setSuspended(device, !suspended)}
                                  className="max-sm:flex-1"
                                >
                                  {suspended ? (
                                    <CirclePlay className="h-4 w-4" aria-hidden="true" />
                                  ) : (
                                    <CirclePause className="h-4 w-4" aria-hidden="true" />
                                  )}
                                  {suspended ? "Unsuspend" : busy ? "Emailing…" : "Suspend"}
                                </SecondaryButton>
                                <DestructiveButton
                                  type="button"
                                  disabled={busy || busyId !== null}
                                  onClick={() => void requestDelete(device)}
                                  className="max-sm:flex-1"
                                >
                                  <Trash2 className="h-4 w-4" aria-hidden="true" />
                                  {busy ? "Emailing…" : "Delete"}
                                </DestructiveButton>
                              </>
                            )}
                          </div>
                        </div>
                      </article>
                    </li>
                  );
                })}
              </ul>
            </section>
          ))}
        </div>
      ) : null}

      {page && page.total > page.limit ? (
        <div className="mt-6 flex flex-wrap items-center justify-between gap-3">
          <p className="text-caption text-muted-foreground">
            Showing {offset + 1}–{Math.min(offset + page.limit, page.total)} of {page.total} routers
          </p>
          <div className="flex gap-2">
            <SecondaryButton
              type="button"
              disabled={offset === 0}
              onClick={() => changePage(Math.max(0, offset - page.limit))}
            >
              <ChevronLeft className="h-4 w-4" aria-hidden="true" />
              Previous
            </SecondaryButton>
            <SecondaryButton
              type="button"
              disabled={offset + page.limit >= page.total}
              onClick={() => changePage(offset + page.limit)}
            >
              Next
              <ChevronRight className="h-4 w-4" aria-hidden="true" />
            </SecondaryButton>
          </div>
        </div>
      ) : null}
    </div>
  );
}
