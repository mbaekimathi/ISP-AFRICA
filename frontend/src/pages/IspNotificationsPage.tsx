import { useEffect, useState, type CSSProperties } from "react";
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
import { clientPage } from "@/lib/accounts";
import { cn } from "@/lib/cn";
import { useAuth } from "@/providers/AuthProvider";

type NotificationItem = FeedNotification;

const kindLabels: Record<string, string> = {
  mikrotikOnboarded: "Onboarded",
  mikrotikUnreachable: "MikroTik down",
  mikrotikNoInternet: "No internet",
  clientCannotSurf: "Client offline",
  clientsMoved: "Clients moved",
  massDisconnect: "Mass disconnect",
  uplinkRenewalNear: "Uplink renewal",
  usageLimitHit: "Usage limit",
  subscriptionEnding: "Subscription",
  communicationsFailed: "Communications",
  paymentsFailed: "Payments",
  serverUnreachable: "Servers",
  gateway: "Billing",
};

type CategoryKey = "mikrotik" | "clients" | "billing" | "system";

const categoryMeta: Record<CategoryKey, NotificationCategoryMeta> = {
  mikrotik: { label: "MikroTik", icon: Router, chip: "bg-sky-500/10 text-sky-500" },
  clients: { label: "Clients", icon: Users, chip: "bg-violet-500/10 text-violet-500" },
  billing: { label: "Billing", icon: Wallet, chip: "bg-emerald-500/10 text-emerald-500" },
  system: { label: "System", icon: Server, chip: "bg-amber-500/10 text-amber-500" },
};

const categoryTiles: Record<CategoryKey, string> = {
  mikrotik: "icon-tile-info",
  clients: "icon-tile-accent",
  billing: "icon-tile-success",
  system: "icon-tile-warning",
};

const categoryOrder: CategoryKey[] = ["mikrotik", "clients", "billing", "system"];

function categoryOf(kind: string): CategoryKey {
  if (
    kind === "mikrotikOnboarded" ||
    kind === "mikrotikUnreachable" ||
    kind === "mikrotikNoInternet" ||
    kind === "uplinkRenewalNear" ||
    kind === "usageLimitHit"
  ) {
    return "mikrotik";
  }
  if (
    kind === "clientCannotSurf" ||
    kind === "clientsMoved" ||
    kind === "massDisconnect" ||
    kind === "subscriptionEnding"
  ) {
    return "clients";
  }
  if (kind === "paymentsFailed" || kind === "gateway") {
    return "billing";
  }
  return "system";
}

export function IspNotificationsPage() {
  const { user, ready } = useAuth();
  usePageMeta("ISP NOTIFICATIONS — ISP CENTRIC", "Notifications for this account.");
  const [items, setItems] = useState<NotificationItem[]>([]);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    if (!user || user.status !== "approved") return;
    let stopped = false;
    apiRequest<{ notifications: NotificationItem[] }>("/api/notifications/feed")
      .then((body) => {
        if (!stopped) {
          setItems(body.notifications);
          setLoaded(true);
        }
      })
      .catch((cause: unknown) => {
        if (!stopped) {
          setLoaded(true);
          setError(cause instanceof Error ? cause.message : "Notifications could not be loaded.");
        }
      });
    return () => {
      stopped = true;
    };
  }, [user]);

  function markAllRead() {
    apiRequest("/api/notifications/feed/read", {
      method: "POST",
      body: JSON.stringify({ all: true }),
    })
      .then(() => {
        setItems((prev) => prev.map((item) => ({ ...item, read: true })));
      })
      .catch(() => undefined);
  }

  function openItem(item: NotificationItem) {
    apiRequest("/api/notifications/feed/read", {
      method: "POST",
      body: JSON.stringify({ itemIds: [item.id] }),
    })
      .then(() => {
        setItems((prev) =>
          prev.map((row) => (row.id === item.id ? { ...row, read: true } : row)),
        );
      })
      .catch(() => undefined);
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

  const detailLink = (item: NotificationItem) => {
    const cat = categoryOf(item.kind);
    if (cat === "mikrotik") return { to: clientPage(user, "/mikrotiks"), label: "Open MikroTiks" };
    if (cat === "clients") return { to: clientPage(user, "/clients"), label: "Open clients" };
    if (cat === "billing") return { to: clientPage(user, "/billings"), label: "Open billings" };
    return { to: clientPage(user, "/account/settings"), label: "System performance" };
  };

  const unread = items.filter((item) => !item.read).length;
  const ongoing = items.filter((item) => item.open).length;
  const summary = !loaded
    ? "Recent alerts and events for this account."
    : unread > 0
      ? `${unread} unread alert${unread === 1 ? "" : "s"}${ongoing ? ` — ${ongoing} still ongoing` : ""}. Router, client, and billing events land here as they happen.`
      : items.length > 0
        ? `All caught up — ${items.length} alert${items.length === 1 ? "" : "s"} on record for this account.`
        : "Alerts about your MikroTiks, clients, and APIs will show up here.";

  return (
    <div className="page-shell py-6 sm:py-8">
      <section className="hero-panel animate-rise p-5 sm:p-7">
        <div className="flex flex-col gap-5 sm:flex-row sm:items-center sm:gap-6">
          <span className="icon-tile icon-tile-warning h-14 w-14 rounded-2xl" aria-hidden="true">
            <BellRing className="h-6 w-6" />
          </span>
          <div className="min-w-0 flex-1">
            <p className="text-xs font-semibold uppercase tracking-[0.16em] text-accent">
              Account alerts
            </p>
            <h1 className="mt-1 text-2xl font-bold tracking-tight sm:text-3xl">Notifications</h1>
            <p className="mt-1.5 max-w-xl text-sm leading-6 text-muted-foreground">{summary}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {unread > 0 ? (
              <SecondaryButton type="button" onClick={markAllRead}>
                <CheckCheck className="h-4 w-4" aria-hidden="true" />
                Mark all read
              </SecondaryButton>
            ) : null}
            <PrimaryButton to={clientPage(user, "/account/settings/isp-notifications/settings")}>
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
            description="Alerts about your MikroTiks, clients, and APIs will show up here."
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
            onOpenItem={openItem}
            onMarkAllRead={markAllRead}
            detailLink={detailLink}
            emptyNewDescription="New alerts for this account will show up here."
          />
        </>
      )}
    </div>
  );
}
