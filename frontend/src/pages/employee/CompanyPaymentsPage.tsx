import { Check, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Navigate } from "react-router-dom";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { LiveLoad } from "@/components/ui/LiveLoad";
import { PageHeader } from "@/components/ui/DetailGrid";
import { FormField } from "@/components/ui/FormField";
import { usePageMeta } from "@/hooks/usePageMeta";
import { apiRequest } from "@/lib/api";
import { useEmployeeAuth } from "@/providers/EmployeeAuthProvider";

type DarajaDraft = {
  environment: "" | "sandbox" | "live";
  accountType: "" | "paybill" | "till";
  shortCode: string;
  consumerKey: string;
  consumerSecret: string;
  passkey: string;
  initiatorName: string;
  initiatorPassword: string;
  payoutShortcode: string;
};

type ChecklistItem = { key: string; label: string; ok: boolean };

type DarajaInfo = {
  callbackSecret: string;
  callbackBase: string;
  callbackBaseSource: "" | "environment" | "learned";
  callbackUrls: Record<string, string>;
  updatedAt: string;
  certificate: string;
  certificateSource: "" | "saved" | "environment" | "builtin";
};

type C2bCheck = { key: string; label: string; ok: boolean; detail: string };

type C2bActivity = {
  id: string;
  receipt: string | null;
  accountReference: string;
  amount: string;
  msisdn: string;
  status: string;
  reason: string;
  createdAt: string;
};

type C2bHealth = {
  ready: boolean;
  checks: C2bCheck[];
  confirmationUrl: string;
  validationUrl: string;
  registration: {
    registeredAt: string | null;
    ok: boolean;
    detail: string;
    accountType: string;
    shortCode: string;
  };
  counts: { matched: number; unmatched: number };
  recent: C2bActivity[];
};

type CompanyPayments = {
  daraja:
    | (Omit<DarajaDraft, "environment" | "accountType"> & {
        environment: "sandbox" | "live";
        accountType: "paybill" | "till";
      } & Partial<DarajaInfo>)
    | null;
  checklist?: ChecklistItem[];
  c2b?: C2bHealth;
};

const CALLBACK_ENDPOINTS: { key: string; label: string; path: string }[] = [
  { key: "stk", label: "STK push result", path: "stk" },
  { key: "c2bValidation", label: "C2B validation", path: "c2b/validation" },
  { key: "c2bConfirmation", label: "C2B confirmation", path: "c2b/confirmation" },
  { key: "b2cResult", label: "B2C result", path: "b2c/result" },
  { key: "b2cTimeout", label: "B2C timeout", path: "b2c/timeout" },
  { key: "b2bResult", label: "B2B result", path: "b2b/result" },
  { key: "b2bTimeout", label: "B2B timeout", path: "b2b/timeout" },
  { key: "accountBalance", label: "Account balance", path: "account-balance" },
];

const emptyDaraja: DarajaDraft = {
  environment: "",
  accountType: "",
  shortCode: "",
  consumerKey: "",
  consumerSecret: "",
  passkey: "",
  initiatorName: "",
  initiatorPassword: "",
  payoutShortcode: "",
};

export function CompanyPaymentsPage() {
  const { employee, ready } = useEmployeeAuth();
  usePageMeta(
    "COMPANY PAYMENTS — ISP CENTRIC",
    "Set up the company payment gateway — collections, B2C/B2B transfers, and callbacks through the company Daraja API.",
  );
  const [daraja, setDaraja] = useState<DarajaDraft>(emptyDaraja);
  const [certificate, setCertificate] = useState("");
  const [certificateSaved, setCertificateSaved] = useState(false);
  const [darajaInfo, setDarajaInfo] = useState<DarajaInfo | null>(null);
  const [checklist, setChecklist] = useState<ChecklistItem[]>([]);
  const [c2b, setC2b] = useState<C2bHealth | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [pending, setPending] = useState(false);
  const [c2bBusy, setC2bBusy] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [check, setCheck] = useState<{ state: "idle" | "checking" | "ok" | "failed"; reason: string }>({
    state: "idle",
    reason: "",
  });

  const testConnection = useCallback((form?: DarajaDraft) => {
    setCheck({ state: "checking", reason: "" });
    apiRequest<{ test: { connected: boolean; reason: string } }>(
      "/api/employee/company/payments/test",
      {
        method: "POST",
        body: JSON.stringify(
          form
            ? {
                daraja: {
                  environment: form.environment,
                  consumerKey: form.consumerKey,
                  consumerSecret: form.consumerSecret,
                },
              }
            : {},
        ),
      },
    )
      .then((body) =>
        setCheck(
          body.test.connected
            ? { state: "ok", reason: "" }
            : { state: "failed", reason: body.test.reason },
        ),
      )
      .catch((cause: unknown) =>
        setCheck({
          state: "failed",
          reason:
            cause instanceof Error ? cause.message : "The connection test could not be completed.",
        }),
      );
  }, []);

  const apply = useCallback(
    (body: CompanyPayments) => {
      setChecklist(body.checklist ?? []);
      setC2b(body.c2b ?? null);
      if (body.daraja) {
        const {
          callbackSecret,
          callbackBase,
          callbackBaseSource,
          callbackUrls,
          updatedAt,
          certificate: certificateFlag,
          certificateSource,
          ...draft
        } = body.daraja;
        setDaraja(draft);
        setCertificate("");
        setCertificateSaved(Boolean(certificateFlag));
        setDarajaInfo({
          callbackSecret: callbackSecret ?? "",
          callbackBase: callbackBase ?? "",
          callbackBaseSource: callbackBaseSource ?? "",
          callbackUrls: callbackUrls ?? {},
          updatedAt: updatedAt ?? "",
          certificate: certificateFlag ?? "",
          certificateSource: certificateSource ?? "",
        });
        testConnection();
      } else {
        setDaraja(emptyDaraja);
        setCertificate("");
        setCertificateSaved(false);
        setDarajaInfo(null);
        setCheck({ state: "idle", reason: "" });
      }
      setLoaded(true);
    },
    [testConnection],
  );

  const approvedId = employee?.status === "approved" ? employee.id : null;

  useEffect(() => {
    if (!approvedId) return;
    let stopped = false;
    apiRequest<CompanyPayments>("/api/employee/company/payments")
      .then((body) => {
        if (!stopped) apply(body);
      })
      .catch((cause: unknown) => {
        if (!stopped) {
          setLoaded(true);
          setError(cause instanceof Error ? cause.message : "Company payment settings could not be loaded.");
        }
      });
    return () => {
      stopped = true;
    };
  }, [apply, approvedId]);

  function save() {
    postDaraja({ gateway: "daraja", daraja: { ...daraja, certificate } });
  }

  function useBuiltinCertificate() {
    postDaraja({ gateway: "daraja", daraja: { ...daraja, certificate: "", certificateReset: true } });
  }

  function refreshC2b() {
    apiRequest<{ c2b: C2bHealth }>("/api/employee/company/payments/c2b")
      .then((body) => setC2b(body.c2b))
      .catch((cause: unknown) =>
        setError(cause instanceof Error ? cause.message : "Manual Paybill status could not be loaded."),
      );
  }

  function registerC2b(external = false) {
    setError("");
    setNotice("");
    setC2bBusy(true);
    apiRequest<{ c2b: C2bHealth }>("/api/employee/company/payments/c2b/register", {
      method: "POST",
      body: JSON.stringify({ external }),
    })
      .then((body) => {
        setC2b(body.c2b);
        setNotice(
          external
            ? "Marked as registered — Safaricom applied the generated URLs."
            : "C2B URLs registered with Safaricom — manual Paybill payments can now reach this system.",
        );
      })
      .catch((cause: unknown) => {
        setError(cause instanceof Error ? cause.message : "C2B registration failed.");
        refreshC2b();
      })
      .finally(() => setC2bBusy(false));
  }

  function c2bNeedsExternal(detail: string) {
    return /access token|not subscribed|not entitled|lacks the c2b/i.test(detail);
  }

  function postDaraja(body: { gateway: "daraja"; daraja: Record<string, unknown> }) {
    setError("");
    setNotice("");
    setPending(true);
    apiRequest<CompanyPayments>("/api/employee/company/payments", {
      method: "POST",
      body: JSON.stringify(body),
    })
      .then((body) => {
        apply(body);
        setError("");
        setNotice("Saved.");
      })
      .catch((cause: unknown) => {
        setError(cause instanceof Error ? cause.message : "Company payment settings could not be saved.");
      })
      .finally(() => setPending(false));
  }

  const statusDot =
    check.state === "ok"
      ? "bg-success"
      : check.state === "failed"
        ? "bg-destructive"
        : "bg-muted-foreground";
  const statusText =
    check.state === "checking"
      ? "Checking the connection…"
      : check.state === "ok"
        ? "Connected — Daraja accepted the credentials."
        : check.state === "failed"
          ? `Not connected — ${check.reason}`
          : darajaInfo
            ? "Connection not tested yet."
            : "Save the details, then test the connection.";

  const missing = checklist.filter((item) => !item.ok);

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
      <PageHeader
        title="Company payments"
        description="Set up the company payment gateway — collections, B2C/B2B transfers, and callbacks all run through the company Daraja API. Saved secrets stay hidden and are kept when you leave those fields unchanged."
      />
      <form
        className="form-card mt-6 max-w-2xl"
        onSubmit={(event) => {
          event.preventDefault();
          save();
        }}
      >
        <h2 className="text-lg font-semibold">Company payment gateway — Daraja</h2>
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <span className={`h-2 w-2 rounded-full ${statusDot}`} />
          {statusText}
        </p>
        {checklist.length > 0 ? (
          <div className="grid gap-1.5 rounded-lg border border-border bg-surface-muted/60 px-3.5 py-3">
            <p className="text-sm font-medium">
              {missing.length
                ? `Missing — collections and payouts stay off until ${missing.length === 1 ? "this is" : "these are"} saved:`
                : "Every credential the gateway needs is saved."}
            </p>
            <ul className="grid gap-1">
              {checklist.map((item) => (
                <li key={item.key} className="flex items-center gap-2 text-caption">
                  {item.ok ? (
                    <Check className="h-3.5 w-3.5 shrink-0 text-success" aria-hidden="true" />
                  ) : (
                    <X className="h-3.5 w-3.5 shrink-0 text-destructive" aria-hidden="true" />
                  )}
                  <span className={item.ok ? "text-muted-foreground" : "font-medium"}>{item.label}</span>
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        <div className="grid gap-4">
          <h3 className="text-sm font-semibold">Collections — STK push &amp; C2B</h3>
          <p className="-mt-2 text-caption leading-5 text-muted-foreground">
            Copied from your Daraja app on the M-Pesa portal.
          </p>
          <FormField id="company-daraja-environment" label="Environment">
            <select
              id="company-daraja-environment"
              className="field"
              value={daraja.environment}
              onChange={(event) => setDaraja((current) => ({ ...current, environment: event.target.value as DarajaDraft["environment"] }))}
            >
              <option value="">Choose environment</option>
              <option value="sandbox">Sandbox</option>
              <option value="live">Live</option>
            </select>
          </FormField>
          <FormField id="company-daraja-account-type" label="Account type">
            <select
              id="company-daraja-account-type"
              className="field"
              value={daraja.accountType}
              onChange={(event) => setDaraja((current) => ({ ...current, accountType: event.target.value as DarajaDraft["accountType"] }))}
            >
              <option value="">Choose account type</option>
              <option value="paybill">Paybill</option>
              <option value="till">Till</option>
            </select>
          </FormField>
          <FormField id="company-daraja-short-code" label="Business short code">
            <input
              id="company-daraja-short-code"
              className="field"
              inputMode="numeric"
              maxLength={10}
              value={daraja.shortCode}
              onChange={(event) =>
                setDaraja((current) => ({ ...current, shortCode: event.target.value.replace(/\D/g, "").slice(0, 10) }))
              }
            />
          </FormField>
          <FormField
            id="company-daraja-consumer-key"
            label="Consumer key"
            hint="Daraja portal → your app → consumer key."
          >
            <input
              id="company-daraja-consumer-key"
              className="field"
              autoComplete="off"
              value={daraja.consumerKey}
              onChange={(event) => setDaraja((current) => ({ ...current, consumerKey: event.target.value }))}
            />
          </FormField>
          <FormField
            id="company-daraja-consumer-secret"
            label="Consumer secret"
            hint="Daraja portal → your app → consumer secret."
          >
            <input
              id="company-daraja-consumer-secret"
              type="password"
              className="field"
              autoComplete="new-password"
              value={daraja.consumerSecret}
              onChange={(event) => setDaraja((current) => ({ ...current, consumerSecret: event.target.value }))}
            />
          </FormField>
          <FormField
            id="company-daraja-passkey"
            label="Passkey"
            hint="Lipa Na M-Pesa Online passkey — signs STK push prompts."
          >
            <input
              id="company-daraja-passkey"
              type="password"
              className="field"
              autoComplete="new-password"
              value={daraja.passkey}
              onChange={(event) => setDaraja((current) => ({ ...current, passkey: event.target.value }))}
            />
          </FormField>
          <h3 className="text-sm font-semibold">Transfers — B2C &amp; B2B</h3>
          <p className="-mt-2 text-caption leading-5 text-muted-foreground">
            The initiator operator created on the M-Pesa portal for payouts and business transfers.
          </p>
          <FormField
            id="company-daraja-initiator-name"
            label="Initiator name"
            hint="The operator username with B2C/B2B rights."
          >
            <input
              id="company-daraja-initiator-name"
              className="field"
              autoComplete="off"
              maxLength={60}
              value={daraja.initiatorName}
              onChange={(event) => setDaraja((current) => ({ ...current, initiatorName: event.target.value }))}
            />
          </FormField>
          <FormField
            id="company-daraja-initiator-password"
            label="Initiator password"
            hint="The system RSA-encrypts this into the security credential when sending — it is stored sealed."
          >
            <input
              id="company-daraja-initiator-password"
              type="password"
              className="field"
              autoComplete="new-password"
              value={daraja.initiatorPassword}
              onChange={(event) => setDaraja((current) => ({ ...current, initiatorPassword: event.target.value }))}
            />
          </FormField>
          <FormField
            id="company-daraja-payout-shortcode"
            label="Payout shortcode"
            hint="Optional — the shortcode transfers are sent from. Defaults to the collection short code."
          >
            <input
              id="company-daraja-payout-shortcode"
              className="field"
              inputMode="numeric"
              maxLength={10}
              placeholder="Same as business short code"
              value={daraja.payoutShortcode}
              onChange={(event) =>
                setDaraja((current) => ({ ...current, payoutShortcode: event.target.value.replace(/\D/g, "").slice(0, 10) }))
              }
            />
          </FormField>
          <FormField
            id="company-daraja-certificate"
            label="Safaricom certificate (PEM)"
            hint={
              darajaInfo?.certificateSource === "environment"
                ? "The server environment already provides one for this environment — paste a PEM here to override it."
                : "Optional — payouts already use the built-in Safaricom certificate for the selected environment; paste a PEM only to override it."
            }
          >
            <textarea
              id="company-daraja-certificate"
              className="field font-mono text-xs"
              rows={6}
              spellCheck={false}
              autoComplete="off"
              placeholder={
                certificateSaved
                  ? "Saved — paste a new certificate to replace it"
                  : "-----BEGIN CERTIFICATE-----"
              }
              value={certificate}
              onChange={(event) => setCertificate(event.target.value)}
            />
            {certificateSaved ? (
              <SecondaryButton type="button" disabled={pending} onClick={useBuiltinCertificate}>
                Use the built-in certificate instead
              </SecondaryButton>
            ) : null}
          </FormField>
        </div>
        {darajaInfo ? (
          <div className="grid gap-2">
            <h3 className="text-sm font-semibold">Callback endpoints — generated automatically</h3>
            <p className="text-caption leading-5 text-muted-foreground">
              Nothing to type — the system builds these from the callback secret it issued. Register them on
              the M-Pesa portal; Daraja posts collection, payout, and balance results to them.
            </p>
            {darajaInfo.callbackBase ? null : (
              <p className="notice" role="status">
                The callback base is learned automatically from the domain this page is opened on — sign in
                through the server’s public https address, or set ISP_GATEWAY_PUBLIC_URL on the server. The
                paths below only work once Daraja can reach it.
              </p>
            )}
            {darajaInfo.callbackBaseSource === "learned" ? (
              <p className="text-caption text-muted-foreground">
                Callback base learned automatically: {darajaInfo.callbackBase} — set
                ISP_GATEWAY_PUBLIC_URL on the server to override it.
              </p>
            ) : null}
            <dl className="grid gap-2">
              {CALLBACK_ENDPOINTS.map((endpoint) => (
                <div key={endpoint.key} className="grid gap-0.5">
                  <dt className="text-caption text-muted-foreground">{endpoint.label}</dt>
                  <dd className="break-all rounded-md bg-surface-muted px-2.5 py-1.5 font-mono text-caption">
                    {darajaInfo.callbackUrls[endpoint.key] ||
                      `/api/daraja/${darajaInfo.callbackSecret}/${endpoint.path}`}
                  </dd>
                </div>
              ))}
            </dl>
            {darajaInfo.updatedAt ? (
              <p className="text-caption text-muted-foreground">Last saved {darajaInfo.updatedAt}</p>
            ) : null}
          </div>
        ) : null}
        {error ? (
          <p className="notice" role="alert">
            {error}
          </p>
        ) : notice ? (
          <p className="notice border-success-border bg-success-soft/60" role="status">
            {notice}
          </p>
        ) : null}
        <div className="flex flex-wrap items-center gap-3">
          <PrimaryButton type="submit" disabled={pending || !loaded}>
            {pending ? "Saving…" : "Save company gateway"}
          </PrimaryButton>
          <SecondaryButton
            type="button"
            disabled={pending || check.state === "checking"}
            onClick={() => {
              setNotice("");
              testConnection(daraja);
            }}
          >
            {check.state === "checking" ? "Testing…" : "Test connection"}
          </SecondaryButton>
        </div>
      </form>

      <section className="form-card mt-6 max-w-2xl">
        <h2 className="text-lg font-semibold">Manual Paybill recognition (C2B)</h2>
        <p className="text-sm text-muted-foreground">
          When a customer pays the company Paybill without STK and enters their PPPoE username as the
          account number, Safaricom posts here. Use this panel to see whether that path is ready and
          why a payment did or did not credit.
        </p>
        {c2b ? (
          <>
            <p className="flex items-center gap-2 text-sm text-muted-foreground">
              <span className={`h-2 w-2 rounded-full ${c2b.ready ? "bg-success" : "bg-destructive"}`} />
              {c2b.ready
                ? "Ready — matched payments renew the line automatically."
                : "Not ready yet — fix the items below, then register the C2B URLs."}
            </p>
            <ul className="grid gap-1.5 rounded-lg border border-border bg-surface-muted/60 px-3.5 py-3">
              {c2b.checks.map((item) => (
                <li key={item.key} className="grid gap-0.5">
                  <div className="flex items-center gap-2 text-caption">
                    {item.ok ? (
                      <Check className="h-3.5 w-3.5 shrink-0 text-success" aria-hidden="true" />
                    ) : (
                      <X className="h-3.5 w-3.5 shrink-0 text-destructive" aria-hidden="true" />
                    )}
                    <span className={item.ok ? "text-muted-foreground" : "font-medium"}>{item.label}</span>
                  </div>
                  <p className="pl-5 text-[11px] leading-4 text-muted-foreground">{item.detail}</p>
                </li>
              ))}
            </ul>
            <div className="grid gap-1 text-caption text-muted-foreground">
              <p>
                Matched {c2b.counts.matched} · Unmatched {c2b.counts.unmatched}
                {c2b.registration.registeredAt
                  ? ` · Last register attempt ${c2b.registration.registeredAt}`
                  : ""}
              </p>
              {c2b.confirmationUrl ? (
                <p className="break-all font-mono text-[11px]">Confirmation: {c2b.confirmationUrl}</p>
              ) : null}
              {c2b.validationUrl ? (
                <p className="break-all font-mono text-[11px]">Validation: {c2b.validationUrl}</p>
              ) : null}
            </div>
            {!c2b.registration.ok && c2bNeedsExternal(c2b.registration.detail) ? (
              <div className="grid gap-1.5 rounded-lg border border-amber-300/60 bg-amber-50/70 px-3.5 py-3 text-xs leading-5 text-amber-900">
                <p className="font-medium">Safaricom is refusing this app's token for Register URL.</p>
                <p>
                  The consumer key/secret is valid — the app just isn't subscribed to the “Customer to
                  Business” product for this shortcode. Enable it on the Daraja portal app, or email the
                  two URLs above to <span className="font-mono">apisupport@safaricom.co.ke</span> and ask
                  them to register them for shortcode {c2b.registration.shortCode || "the Paybill"} (response
                  type “Completed”). Once they confirm, use “Safaricom registered these” below.
                </p>
              </div>
            ) : null}
            <div className="flex flex-wrap items-center gap-3">
              <PrimaryButton
                type="button"
                disabled={c2bBusy || !c2b.confirmationUrl || c2b.registration.accountType !== "paybill"}
                onClick={() => registerC2b()}
              >
                {c2bBusy ? "Registering…" : c2b.registration.ok ? "Re-register C2B URLs" : "Register C2B URLs"}
              </PrimaryButton>
              {!c2b.registration.ok ? (
                <SecondaryButton
                  type="button"
                  disabled={c2bBusy || !c2b.confirmationUrl || c2b.registration.accountType !== "paybill"}
                  onClick={() => registerC2b(true)}
                >
                  Safaricom registered these
                </SecondaryButton>
              ) : null}
              <SecondaryButton type="button" disabled={c2bBusy} onClick={refreshC2b}>
                Refresh status
              </SecondaryButton>
            </div>
            <div className="grid gap-2">
              <h3 className="text-sm font-semibold">Recent manual payments</h3>
              {c2b.recent.length === 0 ? (
                <p className="text-sm text-muted-foreground">
                  No C2B receipts yet. After registration, a manual Paybill payment with the PPPoE
                  username as account number should appear here within seconds.
                </p>
              ) : (
                <div className="overflow-hidden rounded-lg border border-border">
                  <table className="w-full text-left text-sm">
                    <thead className="border-b border-border bg-surface-muted/50 text-caption text-muted-foreground">
                      <tr>
                        <th className="px-3 py-2 font-medium">When</th>
                        <th className="px-3 py-2 font-medium">Receipt</th>
                        <th className="px-3 py-2 font-medium">Account</th>
                        <th className="px-3 py-2 font-medium">Amount</th>
                        <th className="px-3 py-2 font-medium">Result</th>
                      </tr>
                    </thead>
                    <tbody>
                      {c2b.recent.map((row) => (
                        <tr key={row.id} className="border-b border-border last:border-0">
                          <td className="whitespace-nowrap px-3 py-2 text-xs text-muted-foreground">{row.createdAt}</td>
                          <td className="px-3 py-2 font-mono text-xs">{row.receipt || "—"}</td>
                          <td className="px-3 py-2 font-mono text-xs">{row.accountReference || "—"}</td>
                          <td className="px-3 py-2 tabular">KES {row.amount}</td>
                          <td className="px-3 py-2">
                            <div className={row.status === "confirmed" ? "text-success" : "text-destructive"}>
                              {row.status === "confirmed" ? "Matched" : "Unmatched"}
                            </div>
                            <div className="text-[11px] leading-4 text-muted-foreground">{row.reason}</div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </>
        ) : (
          <p className="text-sm text-muted-foreground">Save company Daraja settings first to enable this panel.</p>
        )}
      </section>
    </div>
  );
}
