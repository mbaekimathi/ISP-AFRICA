import { useEffect, useState } from "react";
import { Navigate } from "react-router-dom";
import { Bell, Router, Server, Users, Wallet } from "lucide-react";
import {
  NotificationFeed,
  type FeedNotification,
  type NotificationCategoryMeta,
} from "@/components/notifications/NotificationFeed";
import { SecondaryButton } from "@/components/ui/Buttons";
import { EmptyState } from "@/components/ui/EmptyState";
import { LiveLoad } from "@/components/ui/LiveLoad";
import { PageHeader } from "@/components/ui/DetailGrid";
import { usePageMeta } from "@/hooks/usePageMeta";
import { apiRequest } from "@/lib/api";
import { clientPage } from "@/lib/accounts";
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

  return (
    <div className="page-shell py-8">
      <PageHeader title="Notifications" description="Recent alerts and events for this account." />
      <div className="mt-4 flex flex-wrap items-center gap-3">
        <SecondaryButton to={clientPage(user, "/account/settings/isp-notifications/settings")}>
          Notification settings
        </SecondaryButton>
      </div>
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
        <NotificationFeed
          items={items}
          kindLabels={kindLabels}
          categories={categoryMeta}
          categoryOrder={categoryOrder}
          categoryOf={categoryOf}
          onOpenItem={openItem}
          onMarkAllRead={markAllRead}
          emptyNewDescription="New alerts for this account will show up here."
        />
      )}
    </div>
  );
}
