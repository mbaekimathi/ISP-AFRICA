import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Navigate, useNavigate } from "react-router-dom";
import { ExternalLink, MonitorSmartphone, RefreshCw } from "lucide-react";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { PageHeader } from "@/components/ui/DetailGrid";
import { FormField } from "@/components/ui/FormField";
import { LiveLoad } from "@/components/ui/LiveLoad";
import { StatusBadge, type StatusTone } from "@/components/ui/StatusBadge";
import { usePageMeta } from "@/hooks/usePageMeta";
import { apiRequest } from "@/lib/api";
import { clientPage } from "@/lib/accounts";
import { useAuth } from "@/providers/AuthProvider";

type Credentials = {
  cpeUser: string;
  cpePassword: string;
};

type RouterClient = {
  id: string;
  name: string;
  username: string;
  phone: string;
  cpeIp: string;
  routerName: string;
  tunnelStatus: string;
  connection: string;
  state: string;
  label: string;
  ready: boolean;
};

type TestResult = {
  pppActive: boolean;
  pingOk: boolean;
  webOk: boolean;
  accessible: boolean;
  label: string;
};

const emptyCredentials: Credentials = { cpeUser: "telecomadmin", cpePassword: "admintelecom" };

function stateTone(row: RouterClient): StatusTone {
  if (row.state === "ready") return "online";
  if (row.state === "client-offline" || row.state === "no-address") return "due";
  return "offline";
}

export function RemoteAccessSettingsPage() {
  const { user, ready } = useAuth();
  const navigate = useNavigate();
  usePageMeta(
    "REMOTE ACCESS SETTINGS — ISP CENTRIC",
    "Set the admin login used on every client router and see which routers answer.",
  );
  const [credentials, setCredentials] = useState<Credentials>(emptyCredentials);
  const [showPassword, setShowPassword] = useState(false);
  const [clients, setClients] = useState<RouterClient[] | null>(null);
  const [tests, setTests] = useState<Record<string, TestResult | "busy" | string>>({});
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [pending, setPending] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  const loadClients = useCallback(() => {
    setRefreshing(true);
    return apiRequest<{ clients: RouterClient[] }>("/api/pppoe/remote-access/clients")
      .then((body) => setClients(body.clients))
      .catch((cause: unknown) => {
        setError((current) => current || (cause instanceof Error ? cause.message : "Client routers could not be loaded."));
      })
      .finally(() => setRefreshing(false));
  }, []);

  useEffect(() => {
    if (!user || user.status !== "approved") return;
    let stopped = false;
    apiRequest<{ credentials: Credentials }>("/api/pppoe/remote-access-settings")
      .then((body) => {
        if (!stopped) {
          setCredentials({
            cpeUser: body.credentials.cpeUser || "telecomadmin",
            cpePassword: body.credentials.cpePassword || "admintelecom",
          });
          setLoaded(true);
        }
      })
      .catch((cause: unknown) => {
        if (!stopped) {
          setLoaded(true);
          setError(cause instanceof Error ? cause.message : "Remote access settings could not be loaded.");
        }
      });
    void loadClients();
    return () => {
      stopped = true;
    };
  }, [loadClients, user]);

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setNotice("");
    setPending(true);
    apiRequest<{ credentials: Credentials }>("/api/pppoe/remote-access-settings", {
      method: "POST",
      body: JSON.stringify(credentials),
    })
      .then((body) => {
        setCredentials(body.credentials);
        setNotice("Saved — this login is now used for remote access and WiFi reads on every client router.");
      })
      .catch((cause: unknown) => {
        setError(cause instanceof Error ? cause.message : "The router credentials could not be saved.");
      })
      .finally(() => setPending(false));
  }

  function testClient(row: RouterClient) {
    setTests((current) => ({ ...current, [row.id]: "busy" }));
    apiRequest<{ test: TestResult }>(`/api/pppoe/subscribers/${row.id}/remote-access-test`, {
      method: "POST",
      body: JSON.stringify({}),
    })
      .then((body) => setTests((current) => ({ ...current, [row.id]: body.test })))
      .catch((cause: unknown) =>
        setTests((current) => ({
          ...current,
          [row.id]: cause instanceof Error ? cause.message : "The router could not be checked.",
        })),
      );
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
      <PageHeader
        title="Remote access"
        description="Set the admin login used on every client router, and check which routers answer through the management tunnel."
      />
      {error ? (
        <p className="mt-4 notice" role="alert">
          {error}
        </p>
      ) : null}
      {notice ? (
        <p className="notice mt-4 border-success-border bg-success-soft/60" role="status">
          {notice}
        </p>
      ) : null}

      <form className="form-card mt-6 max-w-2xl" onSubmit={save}>
        <div className="flex items-center gap-2.5">
          <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-primary/10 text-primary" aria-hidden="true">
            <MonitorSmartphone className="h-4 w-4" />
          </span>
          <h2 className="text-sm font-semibold">Client router credentials</h2>
        </div>
        <p className="mt-3 text-sm text-muted-foreground">
          Admin login used for remote access and WiFi reads across all client routers (CPEs). Staff can still type a
          different login when opening a single router.
        </p>
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          <FormField id="cpe-user" label="Router admin username">
            <input
              id="cpe-user"
              className="field"
              maxLength={64}
              autoComplete="off"
              value={credentials.cpeUser}
              onChange={(event) => setCredentials((current) => ({ ...current, cpeUser: event.target.value }))}
            />
          </FormField>
          <FormField id="cpe-password" label="Router admin password">
            <div className="flex items-center gap-2">
              <input
                id="cpe-password"
                type={showPassword ? "text" : "password"}
                className="field min-w-0 flex-1"
                maxLength={64}
                autoComplete="new-password"
                value={credentials.cpePassword}
                onChange={(event) => setCredentials((current) => ({ ...current, cpePassword: event.target.value }))}
              />
              <SecondaryButton type="button" onClick={() => setShowPassword((current) => !current)}>
                {showPassword ? "Hide" : "Show"}
              </SecondaryButton>
            </div>
          </FormField>
        </div>
        <div className="mt-4">
          <PrimaryButton type="submit" disabled={pending || !loaded}>
            {pending ? "Saving…" : "Save credentials"}
          </PrimaryButton>
        </div>
      </form>

      <section className="mt-6 rounded-2xl border border-border bg-surface shadow-card">
        <header className="flex flex-wrap items-center justify-between gap-3 px-5 py-4 sm:px-6">
          <div>
            <h2 className="text-sm font-semibold">Client routers</h2>
            <p className="mt-0.5 text-caption text-muted-foreground">
              Whether each client's router can be reached through the management tunnel. Run a live check on any row.
            </p>
          </div>
          <SecondaryButton type="button" onClick={() => void loadClients()} disabled={refreshing}>
            <RefreshCw className={`h-4 w-4 ${refreshing ? "animate-spin" : ""}`} aria-hidden="true" />
            {refreshing ? "Refreshing…" : "Refresh"}
          </SecondaryButton>
        </header>
        <div className="overflow-x-auto">
          <table className="data-table min-w-[56rem]">
            <thead>
              <tr>
                <th className="px-5 py-3 font-medium">Client</th>
                <th className="px-5 py-3 font-medium">PPPoE</th>
                <th className="px-5 py-3 font-medium">MikroTik</th>
                <th className="px-5 py-3 font-medium">Router IP</th>
                <th className="px-5 py-3 font-medium">Connection</th>
                <th className="px-5 py-3 font-medium">Access</th>
                <th className="px-5 py-3 font-medium">Live check</th>
                <th className="px-5 py-3 text-right font-medium">Actions</th>
              </tr>
            </thead>
            <tbody>
              {clients === null ? (
                <tr>
                  <td colSpan={8} className="px-5 py-10 text-center text-muted-foreground">
                    Loading client routers…
                  </td>
                </tr>
              ) : null}
              {clients !== null && clients.length === 0 ? (
                <tr>
                  <td colSpan={8} className="px-5 py-10 text-center text-muted-foreground">
                    No PPPoE clients yet.
                  </td>
                </tr>
              ) : null}
              {(clients ?? []).map((row) => {
                const test = tests[row.id];
                return (
                  <tr key={row.id}>
                    <td className="px-5 py-3">
                      <p className="font-medium text-foreground">{row.name}</p>
                      <p className="text-caption text-muted-foreground">{row.phone}</p>
                    </td>
                    <td className="px-5 py-3 text-muted-foreground">{row.username}</td>
                    <td className="px-5 py-3 text-muted-foreground">{row.routerName || "—"}</td>
                    <td className="px-5 py-3 tabular text-muted-foreground">{row.cpeIp || "—"}</td>
                    <td className="px-5 py-3">
                      <StatusBadge tone={row.connection === "online" ? "online" : "offline"}>
                        {row.connection === "online" ? "Online" : "Offline"}
                      </StatusBadge>
                    </td>
                    <td className="px-5 py-3">
                      <StatusBadge tone={stateTone(row)}>{row.label}</StatusBadge>
                    </td>
                    <td className="px-5 py-3">
                      {test === "busy" ? (
                        <span className="text-caption text-muted-foreground">Checking…</span>
                      ) : test && typeof test === "object" ? (
                        <StatusBadge tone={test.accessible ? "online" : "offline"}>{test.label}</StatusBadge>
                      ) : typeof test === "string" ? (
                        <span className="text-caption font-medium text-destructive">{test}</span>
                      ) : (
                        <span className="text-caption text-muted-foreground">—</span>
                      )}
                    </td>
                    <td className="px-5 py-3">
                      <div className="flex items-center justify-end gap-2">
                        <SecondaryButton type="button" onClick={() => testClient(row)} disabled={test === "busy"}>
                          {test === "busy" ? "Checking…" : "Check"}
                        </SecondaryButton>
                        {user ? (
                          <button
                            type="button"
                            onClick={() => navigate(clientPage(user, `/pppoe/${row.id}/remote-access`))}
                            className="inline-flex items-center gap-1 text-caption font-medium text-primary hover:underline"
                          >
                            Open <ExternalLink className="h-3 w-3" aria-hidden="true" />
                          </button>
                        ) : null}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
