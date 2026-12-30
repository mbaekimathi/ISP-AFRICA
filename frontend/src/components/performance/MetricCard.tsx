import type { ReactNode } from "react";

export type HealthDrop = {
  subject: string;
  reason: string;
  severity: "warning" | "critical";
  startedAt: string;
  endedAt: string | null;
  duration: string;
  open: boolean;
};

export function formatBytes(value: number) {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let size = value;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  return `${size >= 100 ? Math.round(size) : size.toFixed(1)} ${units[unit]}`;
}

export function formatDuration(seconds: number) {
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h ${minutes}m`;
  return `${minutes}m`;
}

export type MetricTone = "primary" | "warning" | "critical";

const toneClasses: Record<MetricTone, { chart: string; value: string; ring: string }> = {
  primary: { chart: "text-primary", value: "text-foreground", ring: "" },
  warning: { chart: "text-warning", value: "text-warning", ring: "ring-1 ring-warning/40" },
  critical: { chart: "text-destructive", value: "text-destructive", ring: "ring-1 ring-destructive/40" },
};

export function percentTone(percent: number | null): MetricTone {
  if (percent == null) return "primary";
  if (percent >= 90) return "critical";
  if (percent >= 75) return "warning";
  return "primary";
}

export function latencyTone(ms: number | null, warnAt: number, criticalAt: number): MetricTone {
  if (ms == null) return "primary";
  if (ms >= criticalAt) return "critical";
  if (ms >= warnAt) return "warning";
  return "primary";
}

export function openDropFor(drops: HealthDrop[], subject: string) {
  return drops.find((drop) => drop.subject === subject && drop.open) ?? null;
}

export function Sparkline({ points, tone = "primary" }: { points: (number | null)[]; tone?: MetricTone }) {
  const values = points.filter((point): point is number => point != null);
  if (values.length < 2) {
    return <div className="flex h-12 items-center text-xs text-muted-foreground">Collecting trend…</div>;
  }
  const width = 260;
  const height = 48;
  const max = Math.max(...values);
  const min = Math.min(...values);
  const span = max - min || 1;
  const step = width / (values.length - 1);
  const coords = values.map(
    (value, index) => `${(index * step).toFixed(1)},${(height - 4 - ((value - min) / span) * (height - 8)).toFixed(1)}`,
  );
  const line = coords.join(" ");
  const area = `0,${height} ${line} ${width},${height}`;
  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      className={`h-12 w-full ${toneClasses[tone].chart}`}
      aria-hidden="true"
    >
      <polygon points={area} fill="currentColor" opacity="0.12" />
      <polyline
        points={line}
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinejoin="round"
        strokeLinecap="round"
      />
    </svg>
  );
}

export function MetricCard({
  title,
  icon,
  value,
  detail,
  points,
  meter,
  tone = "primary",
  issue,
  selected,
  onSelect,
}: {
  title: string;
  icon: ReactNode;
  value: ReactNode;
  detail: string;
  points?: (number | null)[];
  meter?: number | null;
  tone?: MetricTone;
  issue?: HealthDrop | null;
  selected?: boolean;
  onSelect?: () => void;
}) {
  const interactive = Boolean(onSelect);
  const className = `card p-5 text-left transition ${toneClasses[tone].ring} ${
    interactive ? "cursor-pointer hover:border-foreground/20 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary" : ""
  } ${selected ? "border-foreground/30 bg-muted/30" : ""}`;
  const body = (
    <>
      <header className="flex items-center justify-between gap-2">
        <h2 className="text-caption font-semibold uppercase tracking-wide text-muted-foreground">{title}</h2>
        <span className={toneClasses[tone].chart}>{icon}</span>
      </header>
      <p className={`mt-2 text-2xl font-semibold tabular ${toneClasses[tone].value}`}>{value}</p>
      <p className="mt-1 text-xs text-muted-foreground">{detail}</p>
      {meter != null ? (
        <div className="live-meter mt-2.5" data-tone={tone === "warning" ? "warn" : tone === "critical" ? "crit" : undefined}>
          <span style={{ ["--meter" as string]: `${Math.min(100, Math.max(0, meter))}%` }} />
        </div>
      ) : null}
      {issue ? (
        <p className={`mt-2 text-xs font-medium ${toneClasses[tone].value}`}>
          {issue.open ? `Poor for ${issue.duration}` : `Last drop ${issue.duration}`}
          {interactive ? " · view details" : ""}
        </p>
      ) : tone !== "primary" && interactive ? (
        <p className="mt-2 text-xs text-muted-foreground">Health needs attention · view details</p>
      ) : null}
      {points ? (
        <div className="mt-3">
          <Sparkline points={points} tone={tone} />
        </div>
      ) : null}
    </>
  );
  if (interactive) {
    return (
      <button type="button" onClick={onSelect} className={className} aria-pressed={selected}>
        {body}
      </button>
    );
  }
  return <article className={className}>{body}</article>;
}
