import { useCallback, useEffect, useRef, useState, type CSSProperties } from "react";
import { Navigate } from "react-router-dom";
import { Bell, BellRing, CheckCheck, Router, Server, Settings2, Users, Wallet } from "lucide-react";
import {
  NotificationFeed,
  type FeedNotification,
  type NotificationCategoryMeta,
} from "@/components/notifications/NotificationFeed";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { EmptyState } from "@/components/ui/EmptyState";
import { LiveLoad } from "@/components/ui/LiveLoad";
import { usePageMeta } from "@/hooks/usePageMeta";
import { apiRequest } from "@/lib/api";
import { employeePage } from "@/lib/employees";
import { cn } from "@/lib/cn";
import { playChime } from "@/lib/pushAlerts";
import { useEmployeeAuth } from "@/providers/EmployeeAuthProvider";

type NotificationItem = FeedNotification;

const kindLabels: Record<string, string> = {
  serverUnreachable: "Servers",
  mikrotikUnreachable: "MikroTik down",
  mikrotikAdded: "MikroTik onboarded",
  ispRegistered: "New ISP",
  systemPerformance: "Performance",
  communicationsFailed: "Communications",
  paymentsFailed: "Payments",
  gateway: "Billing",
};

type CategoryKey = "clients" | "mikrotik" | "billing" | "system";

const categoryMeta: Record<CategoryKey, NotificationCategoryMeta> = {
  clients: { label: "ISP clients", icon: Users, chip: "bg-violet-500/10 text-violet-500" },
  mikrotik: { label: "MikroTik", icon: Router, chip: "bg-sky-500/10 text-sky-500" },
  billing: { label: "Billing", icon: Wallet, chip: "bg-emerald-500/10 text-emerald-500" },
  system: { label: "System", icon: Server, chip: "bg-amber-500/10 text-amber-500" },
};

const categoryTiles: Record<CategoryKey, string> = {
  clients: "icon-tile-accent",
  mikrotik: "icon-tile-info",
  billing: "icon-tile-success",
  system: "icon-tile-warning",
};

const categoryOrder: CategoryKey[] = ["clients", "mikrotik", "billing", "system"];

function categoryOf(kind: string): CategoryKey {
  if (kind === "ispRegistered") {
    return "clients";
  }
  if (kind === "mikrotikAdded" || kind === "mikrotikUnreachable") {
    return "mikrotik";
  }
  if (kind === "paymentsFailed" || kind === "gateway") {
    return "billing";
  }
  return "system";
}

export function CompanyNotificationsPage() {
  const { employee, ready } = useEmployeeAuth();
  usePageMeta("COMPANY NOTIFICATIONS — ISP CENTRIC", "Company notifications.");
  const [items, setItems] = useState<NotificationItem[]>([]);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);
  const audioRef = useRef<AudioContext | null>(null);
  const pushOnRef = useRef(false);
  const seenRef = useRef<Set<string> | null>(null);

  const loadFeed = useCallback(() => {
    apiRequest<{ notifications: NotificationItem[] }>("/api/employee/company/notifications/feed")
      .then((body) => {
        const fresh = new Set(body.notifications.map((item) => item.id));
        if (seenRef.current !== null && pushOnRef.current) {
          if (body.notifications.some((item) => !seenRef.current!.has(item.id))) {
            playChime(audioRef.current);
          }
        }
        seenRef.current = fresh;
        setItems(body.notifications);
        setLoaded(true);
        setError("");
      })
      .catch((cause: unknown) => {
        setLoaded(true);
        setError(cause instanceof Error ? cause.message : "Notifications could not be loaded.");
      });
  }, []);

  useEffect(() => {
    if (!employee || employee.status !== "approved") return;
    loadFeed();
    const timer = setInterval(loadFeed, 10000);
    return () => clearInterval(timer);
  }, [employee, loadFeed]);

  useEffect(() => {
    if ("serviceWorker" in navigator && "PushManager" in window) {
      navigator.serviceWorker
        .getRegistration("/push-sw.js")
        .then((registration) => registration?.pushManager.getSubscription())
        .then((subscription) => {
          pushOnRef.current = Boolean(subscription);
        })
        .catch(() => {});
    }
    // Browsers keep AudioContext suspended until a user gesture — unlock it on
    // the first interaction so the chime can ring afterwards.
    const unlock = () => {
      audioRef.current ??= new AudioContext();
      void audioRef.current.resume();
    };
    document.addEventListener("pointerdown", unlock, { once: true });
    return () => document.removeEventListener("pointerdown", unlock);
  }, []);

  function markRead(payload: { itemIds?: string[]; all?: boolean }) {
    apiRequest<{ notifications: NotificationItem[] }>(
      "/api/employee/company/notifications/read",
      { method: "POST", body: JSON.stringify(payload) },
    )
      .then((body) => {
        setItems(body.notifications);
      })
      .catch(() => undefined);
  }

  if (!ready) {
    return <LiveLoad label="Loading account" />;
  }

  if (!employee) {
    return <Navigate to="/employee/login" replace />;
  }

  if (employee.status !== "approved") {
    return <Navigate to="/employee/account" replace />;
  }

  const detailLink = (item: NotificationItem) => {
    const cat = categoryOf(item.kind);
    if (cat === "clients" || cat === "mikrotik")
      return { to: employeePage(employee, "/clients"), label: "Open ISP clients" };
    if (cat === "billing")
      return { to: employeePage(employee, "/company-settings/billings"), label: "Open billings" };
    return { to: employeePage(employee, "/performance"), label: "System performance" };
  };

  const unread = items.filter((item) => !item.read).length;
  const ongoing = items.filter((item) => item.open).length;
  const summary = !loaded
    ? "Recent alerts and events for the company."
    : unread > 0
      ? `${unread} unread alert${unread === 1 ? "" : "s"}${ongoing ? ` — ${ongoing} still ongoing` : ""}. ISP client, MikroTik, and billing events land here as they happen.`
      : items.length > 0
        ? `All caught up — ${items.length} alert${items.length === 1 ? "" : "s"} on record for the company.`
        : "Alerts about ISP clients, MikroTiks, and company APIs will show up here.";

  return (
    <div className="page-shell py-6 sm:py-8">
      <section className="hero-panel animate-rise p-5 sm:p-7">
        <div className="flex flex-col gap-5 sm:flex-row sm:items-center sm:gap-6">
          <span className="icon-tile icon-tile-warning h-14 w-14 rounded-2xl" aria-hidden="true">
            <BellRing className="h-6 w-6" />
          </span>
          <div className="min-w-0 flex-1">
            <p className="text-xs font-semibold uppercase tracking-[0.16em] text-accent">
              Company alerts
            </p>
            <h1 className="mt-1 text-2xl font-bold tracking-tight sm:text-3xl">Notifications</h1>
            <p className="mt-1.5 max-w-xl text-sm leading-6 text-muted-foreground">{summary}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {unread > 0 ? (
              <SecondaryButton type="button" onClick={() => markRead({ all: true })}>
                <CheckCheck className="h-4 w-4" aria-hidden="true" />
                Mark all read
              </SecondaryButton>
            ) : null}
            <PrimaryButton to={employeePage(employee, "/company-settings/notifications/settings")}>
              <Settings2 className="h-4 w-4" aria-hidden="true" />
              Notification settings
            </PrimaryButton>
          </div>
        </div>
      </section>

      <section className="mt-5 grid grid-cols-2 gap-3 lg:grid-cols-4" aria-label="Alert categories">
        {categoryOrder.map((key, index) => {
          const meta = categoryMeta[key];
          const rows = items.filter((item) => categoryOf(item.kind) === key);
          const fresh = rows.filter((item) => !item.read).length;
          const Icon = meta.icon;
          return (
            <div
              key={key}
              className="stat-tile animate-rise"
              style={{ "--rise-delay": `${60 + index * 50}ms` } as CSSProperties}
            >
              <span className={cn("icon-tile h-10 w-10", categoryTiles[key])} aria-hidden="true">
                <Icon className="h-5 w-5" />
              </span>
              <span className="min-w-0">
                <span className="block text-xl font-bold tracking-tight tabular">
                  {loaded ? rows.length : "—"}
                </span>
                <span className="block truncate text-caption font-semibold uppercase tracking-wide text-muted-foreground">
                  {meta.label}
                </span>
              </span>
              {fresh > 0 ? (
                <span className="ml-auto self-start rounded-full bg-primary/10 px-2 py-0.5 text-[0.65rem] font-bold tabular text-primary">
                  {fresh > 99 ? "99+" : fresh} new
                </span>
              ) : null}
            </div>
          );
        })}
      </section>

      {error ? (
        <p className="mt-4 notice" role="alert">
          {error}
        </p>
      ) : null}
      {!loaded ? (
        <LiveLoad label="Loading notifications" />
      ) : items.length === 0 ? (
        <div className="mt-6">
          <EmptyState
            icon={<Bell />}
            title="No notifications yet"
            description="Alerts about ISP clients, MikroTiks, and company APIs will show up here."
          />
        </div>
      ) : (
        <>
          <div className="section-heading mt-8">
            <h2>Activity</h2>
            <span className="section-count">{items.length}</span>
          </div>
          <NotificationFeed
            items={items}
            kindLabels={kindLabels}
            categories={categoryMeta}
            categoryOrder={categoryOrder}
            categoryOf={categoryOf}
            onOpenItem={(item) => markRead({ itemIds: [item.id] })}
            onMarkAllRead={() => markRead({ all: true })}
            detailLink={detailLink}
            emptyNewDescription="New company alerts will show up here."
          />
        </>
      )}
    </div>
  );
}
