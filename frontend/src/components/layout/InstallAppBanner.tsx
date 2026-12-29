import { Download, Share, X } from "lucide-react";
import { useEffect, useState, useSyncExternalStore } from "react";
import { createPortal } from "react-dom";
import { getAppIdentity, subscribeAppIdentity } from "@/lib/appIdentity";
import { getPwa, installPwa, subscribePwa } from "@/lib/pwa";

const DISMISS_KEY = "isp-install-dismissed-at";
const DISMISS_DAYS = 7;

function dismissed(): boolean {
  try {
    const stamp = Number(localStorage.getItem(DISMISS_KEY) || "0");
    return stamp > 0 && Date.now() - stamp < DISMISS_DAYS * 24 * 60 * 60 * 1000;
  } catch {
    return false;
  }
}

/* "Get the app" card — floats over whichever page is open. It only appears
   when the device reports the app as not installed (display-mode, the
   appinstalled event, and getInstalledRelatedApps all feed pwa.installed)
   and the browser can actually install it — or on iOS, where we explain
   the Share → Add to Home Screen path instead. */
export function InstallAppBanner() {
  const pwa = useSyncExternalStore(subscribePwa, getPwa);
  const appName = useSyncExternalStore(subscribeAppIdentity, getAppIdentity);
  const [hidden, setHidden] = useState(dismissed);
  const [ready, setReady] = useState(false);
  const [installing, setInstalling] = useState(false);

  // Small settle delay so the card slides in after the page, not under it.
  useEffect(() => {
    const timer = window.setTimeout(() => setReady(true), 1200);
    return () => window.clearTimeout(timer);
  }, []);

  if (typeof document === "undefined" || !ready || hidden || pwa.installed) return null;
  if (!pwa.canInstall && !pwa.ios) return null;

  const dismiss = () => {
    try {
      localStorage.setItem(DISMISS_KEY, String(Date.now()));
    } catch {
      /* private mode — the card still hides for this visit */
    }
    setHidden(true);
  };

  const install = async () => {
    setInstalling(true);
    try {
      if (await installPwa()) dismiss();
    } finally {
      setInstalling(false);
    }
  };

  return createPortal(
    <div
      className="pointer-events-none fixed inset-x-0 bottom-0 z-[60] flex justify-center p-4 pb-[max(1rem,env(safe-area-inset-bottom))] sm:bottom-6"
      role="region"
      aria-label="Install the app"
    >
      <div
        className="tunnel-toast pointer-events-auto relative w-full max-w-md overflow-hidden rounded-2xl border border-border/70 bg-surface-raised shadow-lift"
        role="alertdialog"
        aria-label={`Install ${appName}`}
      >
        <span
          className="absolute inset-x-6 top-0 h-0.5 rounded-full bg-[linear-gradient(90deg,transparent,rgb(var(--primary-rgb)/0.65),rgb(var(--accent-rgb)/0.65),transparent)]"
          aria-hidden="true"
        />
        <div className="flex items-start gap-3 px-4 py-3.5">
          <img
            src="/icons/icon-192.png"
            alt=""
            className="h-11 w-11 shrink-0 rounded-xl shadow-xs ring-1 ring-border/60"
          />
          <div className="min-w-0 flex-1 pt-0.5">
            <p className="text-sm font-semibold tracking-tight text-foreground">Install {appName}</p>
            <p className="mt-1 text-sm leading-5 text-muted-foreground">
              {pwa.ios && !pwa.canInstall
                ? "One tap from your home screen — faster sign-in and instant alerts."
                : `Add ${appName} to this device for one-tap access and instant alerts.`}
            </p>
            {pwa.ios && !pwa.canInstall ? (
              <p className="mt-2 flex items-start gap-1.5 text-xs leading-5 text-muted-foreground">
                <Share className="mt-0.5 h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
                Tap Share, then “Add to Home Screen” to install {appName}.
              </p>
            ) : null}
          </div>
          <button
            type="button"
            aria-label="Dismiss install suggestion"
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md text-muted-foreground transition duration-fast ease-out hover:bg-surface-muted hover:text-foreground"
            onClick={dismiss}
          >
            <X className="h-4 w-4" />
          </button>
        </div>
        {pwa.canInstall ? (
          <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border/70 px-4 py-3">
            <button
              type="button"
              className="inline-flex h-9 items-center justify-center rounded-lg px-3 text-sm font-medium text-muted-foreground transition duration-fast ease-out hover:bg-surface-muted hover:text-foreground"
              onClick={dismiss}
            >
              Not now
            </button>
            <button
              type="button"
              disabled={installing}
              className="inline-flex h-9 items-center justify-center gap-2 rounded-lg bg-primary px-3.5 text-sm font-semibold text-primary-foreground shadow-xs transition duration-fast ease-out hover:bg-primary-hover disabled:opacity-60"
              onClick={() => void install()}
            >
              <Download className="h-4 w-4" aria-hidden="true" />
              {installing ? "Installing…" : "Install app"}
            </button>
          </div>
        ) : null}
      </div>
    </div>,
    document.body,
  );
}
