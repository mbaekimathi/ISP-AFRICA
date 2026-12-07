import { useCallback, useEffect, useRef, useState } from "react";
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
import { employeePage } from "@/lib/employees";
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

  return (
    <div className="page-shell py-8">
      <PageHeader title="Notifications" description="Recent alerts and events for the company." />
      <div className="mt-4 flex flex-wrap items-center gap-3">
        <SecondaryButton to={employeePage(employee, "/company-settings/notifications/settings")}>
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
            description="Alerts about ISP clients, MikroTiks, and company APIs will show up here."
          />
        </div>
      ) : (
        <NotificationFeed
          items={items}
          kindLabels={kindLabels}
          categories={categoryMeta}
          categoryOrder={categoryOrder}
          categoryOf={categoryOf}
          onOpenItem={(item) => markRead({ itemIds: [item.id] })}
          onMarkAllRead={() => markRead({ all: true })}
          emptyNewDescription="New company alerts will show up here."
        />
      )}
    </div>
  );
}
