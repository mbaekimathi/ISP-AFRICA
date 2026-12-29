/* Runtime app identity. The installable-app name itself is resolved
   server-side — /manifest.webmanifest carries the signed-in ISP's company
   name. This module keeps the in-page pieces in step: the iOS
   "Add to Home Screen" name, the og:site_name tag, and the name shown on
   the install banner. */

import { apiRequest } from "@/lib/api";

export const DEFAULT_APP_NAME = "ISP CENTRIC";

let appName = DEFAULT_APP_NAME;
const listeners = new Set<() => void>();

export function subscribeAppIdentity(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function getAppIdentity(): string {
  return appName;
}

export function applyAppIdentity(name: string | null | undefined) {
  const next = (name ?? "").trim() || DEFAULT_APP_NAME;
  if (next === appName) return;
  appName = next;
  const appleTitle = document.querySelector('meta[name="apple-mobile-web-app-title"]');
  if (appleTitle) appleTitle.setAttribute("content", next);
  const siteName = document.querySelector('meta[property="og:site_name"]');
  if (siteName) siteName.setAttribute("content", next);
  listeners.forEach((listener) => listener());
}

export async function syncClientAppIdentity() {
  try {
    const body = await apiRequest<{ company: { name?: string } | null }>("/api/company");
    applyAppIdentity(body.company?.name);
  } catch {
    applyAppIdentity(null);
  }
}

export async function syncEmployeeAppIdentity() {
  try {
    const body = await apiRequest<{ company: { name?: string } | null }>("/api/employee/company/profile");
    applyAppIdentity(body.company?.name);
  } catch {
    applyAppIdentity(null);
  }
}
