import { RefreshCw } from "lucide-react";
import { useState } from "react";

/* Hard refresh: drop every Cache Storage bucket (the push-sw app shell and
   asset cache included), nudge the service worker for an update, then reload
   so the tab always comes back on the freshest bundle. */
export function HardRefreshButton({ className = "" }: { className?: string }) {
  const [refreshing, setRefreshing] = useState(false);

  const refresh = async () => {
    if (refreshing) return;
    setRefreshing(true);
    try {
      if ("caches" in window) {
        const keys = await caches.keys();
        await Promise.all(keys.map((key) => caches.delete(key)));
      }
      const registration = await navigator.serviceWorker?.getRegistration?.();
      await registration?.update?.();
    } catch {
      // Best effort — the plain reload below still applies.
    }
    window.location.reload();
  };

  return (
    <button
      type="button"
      className={`inline-flex h-11 w-11 items-center justify-center rounded-lg border border-border bg-surface/80 text-foreground shadow-xs transition duration-fast ease-out hover:bg-surface active:scale-[0.97] disabled:opacity-60 ${className}`}
      onClick={refresh}
      disabled={refreshing}
      aria-label="Hard refresh"
      title="Hard refresh"
    >
      <RefreshCw className={`h-4 w-4 ${refreshing ? "animate-spin" : ""}`} aria-hidden="true" />
    </button>
  );
}
