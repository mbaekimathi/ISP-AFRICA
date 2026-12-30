import * as Dialog from "@radix-ui/react-dialog";
import { CalendarDays, CirclePlus, Clock3, MapPin, Phone, UserRoundPlus, Users } from "lucide-react";
import type { CSSProperties, FormEvent } from "react";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { DialogHeader, FormSection } from "@/components/ui/DialogHeader";
import { EmptyState } from "@/components/ui/EmptyState";
import { FormField } from "@/components/ui/FormField";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { usePageMeta } from "@/hooks/usePageMeta";
import { apiRequest } from "@/lib/api";
import { cn } from "@/lib/cn";

const alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz0123456789";

function generatePassword() {
  const bytes = new Uint32Array(10);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (value) => alphabet[value % alphabet.length]).join("");
}

type RouterOption = { id: string; name: string; tunnelStatus: string };
type PackageOption = { id: string; name: string; price: string; downloadMbps: number; uploadMbps: number };

type Onboarding = {
  id: string;
  firstName: string;
  lastName: string;
  phone: string;
  email: string;
  buildingName: string;
  houseNumber: string;
  routerId: string | null;
  packageId: string | null;
  packageName: string;
  serial: string;
  pppoeUsername: string;
  pppoePassword: string;
  status: string;
  pendingApproval: boolean;
  createdAt: string;
};

type Draft = {
  firstName: string;
  lastName: string;
  phone: string;
  email: string;
  buildingName: string;
  houseNumber: string;
  routerId: string;
  packageId: string;
  serial: string;
  pppoeUsername: string;
  pppoePassword: string;
};

type DraftErrors = Partial<Record<keyof Draft | "form", string>>;

const emptyDraft: Draft = {
  firstName: "",
  lastName: "",
  phone: "",
  email: "",
  buildingName: "",
  houseNumber: "",
  routerId: "",
  packageId: "",
  serial: "",
  pppoeUsername: "",
  pppoePassword: "",
};

function validate(draft: Draft): DraftErrors {
  const errors: DraftErrors = {};
  if (draft.firstName.trim().length < 2) errors.firstName = "Enter the client's first name.";
  if (draft.lastName.trim().length < 2) errors.lastName = "Enter the client's last name.";
  const digits = draft.phone.replace(/\D/g, "");
  if (digits.length < 10 || digits.length > 15) errors.phone = "Enter a phone number with 10 to 15 digits.";
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(draft.email.trim())) errors.email = "Enter a valid email address.";
  if (!draft.routerId) errors.routerId = "Choose the MikroTik router for this client.";
  if (!draft.packageId) errors.packageId = "Choose the client's package.";
  if (draft.pppoeUsername.trim().length < 3) errors.pppoeUsername = "Enter the PPPoE username (at least 3 characters).";
  if (draft.pppoePassword.trim().length < 4) errors.pppoePassword = "Enter the PPPoE password.";
  return errors;
}

function initials(row: Onboarding) {
  return `${row.firstName[0] ?? ""}${row.lastName[0] ?? ""}`.toUpperCase() || "?";
}

export function ClientOnboardPage() {
  usePageMeta("Onboard client — ISP CENTRIC", "Register a new client account for activation.");
  const [allRows, setAllRows] = useState<Onboarding[] | null>(null);
  const rows = allRows?.filter((row) => row.status === "pending_activation" || row.pendingApproval) ?? null;
  const [listError, setListError] = useState("");
  const [searchParams, setSearchParams] = useSearchParams();
  const [formOpen, setFormOpen] = useState(false);
  const wantsAdd = searchParams.get("add") === "1";
  const dialogOpen = formOpen || wantsAdd;

  function closeForm() {
    setFormOpen(false);
    if (wantsAdd) {
      const next = new URLSearchParams(searchParams);
      next.delete("add");
      setSearchParams(next, { replace: true });
    }
  }
  const [draft, setDraft] = useState<Draft>({ ...emptyDraft, pppoePassword: generatePassword() });
  const [errors, setErrors] = useState<DraftErrors>({});
  const [saving, setSaving] = useState(false);
  const [routers, setRouters] = useState<RouterOption[]>([]);
  const [packages, setPackages] = useState<PackageOption[]>([]);
  const [usernameEdited, setUsernameEdited] = useState(false);
  const [showPassword, setShowPassword] = useState(false);

  useEffect(() => {
    const digits = draft.phone.replace(/\D/g, "");
    if (!usernameEdited && digits.length >= 3) {
      setDraft((current) => ({ ...current, pppoeUsername: digits }));
    }
  }, [draft.phone, usernameEdited]);

  const selectedPackage = packages.find((item) => item.id === draft.packageId);

  useEffect(() => {
    apiRequest<{ routers: RouterOption[] }>("/api/routers")
      .then((body) => setRouters(body.routers))
      .catch(() => setRouters([]));
  }, []);

  useEffect(() => {
    if (!draft.routerId) {
      setPackages([]);
      return;
    }
    apiRequest<{ packages: PackageOption[] }>(`/api/routers/${draft.routerId}/packages`)
      .then((body) => setPackages(body.packages))
      .catch(() => setPackages([]));
  }, [draft.routerId]);

  useEffect(() => {
    let stopped = false;
    apiRequest<{ onboardings: Onboarding[] }>("/api/client/onboardings")
      .then((body) => {
        if (!stopped) setAllRows(body.onboardings);
      })
      .catch((cause: unknown) => {
        if (!stopped)
          setListError(cause instanceof Error ? cause.message : "The onboarded accounts could not be loaded.");
      });
    return () => {
      stopped = true;
    };
  }, []);

  function update(field: keyof Draft, value: string) {
    const next =
      field === "email"
        ? value.toLowerCase()
        : field === "firstName" || field === "lastName" || field === "buildingName" || field === "houseNumber"
          ? value.toUpperCase()
          : value;
    setDraft((current) => ({ ...current, [field]: next }));
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const nextErrors = validate(draft);
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length > 0) return;
    setSaving(true);
    try {
      const body = await apiRequest<{ onboarding: Onboarding }>("/api/client/onboardings", {
        method: "POST",
        body: JSON.stringify({
          firstName: draft.firstName.trim(),
          lastName: draft.lastName.trim(),
          phone: draft.phone.trim(),
          email: draft.email.trim(),
          buildingName: draft.buildingName.trim(),
          houseNumber: draft.houseNumber.trim(),
          routerId: draft.routerId,
          packageId: draft.packageId,
          packageName: selectedPackage?.name ?? "",
          serial: draft.serial.trim(),
          pppoeUsername: draft.pppoeUsername.trim(),
          pppoePassword: draft.pppoePassword,
        }),
      });
      setAllRows((current) => [body.onboarding, ...(current ?? [])]);
      setDraft({ ...emptyDraft, pppoePassword: generatePassword() });
      setUsernameEdited(false);
      setErrors({});
      closeForm();
    } catch (cause) {
      setErrors({ form: cause instanceof Error ? cause.message : "The client could not be registered." });
    } finally {
      setSaving(false);
    }
  }

  const summary = [
    { label: "Pending activation", value: rows?.length ?? 0, icon: Clock3, tile: "icon-tile-warning" },
    { label: "All registrations", value: allRows?.length ?? 0, icon: Users, tile: "icon-tile-primary" },
  ];

  return (
    <div className="page-shell py-6 sm:py-8">
      <section className="hero-panel animate-rise flex flex-wrap items-start justify-between gap-x-4 gap-y-3 p-4 sm:p-6">
        <div className="min-w-0 max-w-2xl">
          <p className="text-[10px] font-semibold uppercase tracking-[0.16em] text-accent sm:text-xs">Technician</p>
          <h1 className="mt-0.5 text-lg font-bold tracking-tight sm:mt-1 sm:text-2xl">New client onboarding</h1>
          <p className="mt-1 text-xs leading-5 text-muted-foreground sm:text-sm sm:leading-6">
            Register a client's details — the account is created once a manager approves it, then stays pending
            until it is activated.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Dialog.Root open={dialogOpen} onOpenChange={(next) => (next ? setFormOpen(true) : closeForm())}>
            <Dialog.Trigger asChild>
              <PrimaryButton type="button">
                <CirclePlus className="h-4 w-4" aria-hidden="true" />
                Onboard client
              </PrimaryButton>
            </Dialog.Trigger>
            <Dialog.Portal>
              <Dialog.Overlay className="dialog-overlay" />
              <Dialog.Content className="dialog-content max-w-2xl">
                <DialogHeader
                  icon={<UserRoundPlus className="h-5 w-5" />}
                  tone="accent"
                  title="Register a client"
                  description="The account is created once a manager approves the ticket — the client then gets an SMS with the link to pay and activate."
                />
                <form className="grid gap-5" onSubmit={onSubmit} noValidate>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <FormField id="onb-first" label="First name" error={errors.firstName}>
                      <input
                        id="onb-first"
                        className="field"
                        autoComplete="off"
                        value={draft.firstName}
                        onChange={(event) => update("firstName", event.target.value)}
                      />
                    </FormField>
                    <FormField id="onb-last" label="Last name" error={errors.lastName}>
                      <input
                        id="onb-last"
                        className="field"
                        autoComplete="off"
                        value={draft.lastName}
                        onChange={(event) => update("lastName", event.target.value)}
                      />
                    </FormField>
                    <FormField id="onb-phone" label="Phone number" error={errors.phone}>
                      <input
                        id="onb-phone"
                        className="field"
                        type="tel"
                        inputMode="tel"
                        autoComplete="off"
                        value={draft.phone}
                        onChange={(event) => update("phone", event.target.value)}
                      />
                    </FormField>
                    <FormField id="onb-email" label="Email" error={errors.email}>
                      <input
                        id="onb-email"
                        className="field"
                        type="email"
                        autoComplete="off"
                        value={draft.email}
                        onChange={(event) => update("email", event.target.value)}
                      />
                    </FormField>
                  </div>
                  <FormSection title="PPPoE credentials">
                    <div className="mt-3 grid gap-4 sm:grid-cols-2">
                      <FormField
                        id="onb-pppoe-user"
                        label="PPPoE username"
                        error={errors.pppoeUsername}
                        hint="Auto-filled from the phone number."
                      >
                        <input
                          id="onb-pppoe-user"
                          className="field"
                          autoComplete="off"
                          value={draft.pppoeUsername}
                          onChange={(event) => {
                            setUsernameEdited(true);
                            update("pppoeUsername", event.target.value);
                          }}
                        />
                      </FormField>
                      <FormField id="onb-pppoe-pass" label="PPPoE password" error={errors.pppoePassword}>
                        <div className="flex flex-wrap gap-2">
                          <input
                            id="onb-pppoe-pass"
                            className="field min-w-0 flex-1"
                            type={showPassword ? "text" : "password"}
                            autoComplete="off"
                            value={draft.pppoePassword}
                            onChange={(event) => update("pppoePassword", event.target.value)}
                          />
                          <SecondaryButton type="button" onClick={() => setShowPassword((c) => !c)}>
                            {showPassword ? "Hide" : "Show"}
                          </SecondaryButton>
                          <SecondaryButton type="button" onClick={() => update("pppoePassword", generatePassword())}>
                            New
                          </SecondaryButton>
                        </div>
                      </FormField>
                    </div>
                  </FormSection>
                  <FormSection title="Installation details">
                    <div className="mt-3 grid gap-4 sm:grid-cols-2">
                      <FormField id="onb-building" label="Building name" hint="Optional">
                        <input
                          id="onb-building"
                          className="field"
                          autoComplete="off"
                          value={draft.buildingName}
                          onChange={(event) => update("buildingName", event.target.value)}
                        />
                      </FormField>
                      <FormField id="onb-house" label="House number" hint="Optional">
                        <input
                          id="onb-house"
                          className="field"
                          autoComplete="off"
                          value={draft.houseNumber}
                          onChange={(event) => update("houseNumber", event.target.value)}
                        />
                      </FormField>
                    </div>
                  </FormSection>
                  <FormSection title="Service">
                    <div className="mt-3 grid gap-4 sm:grid-cols-2">
                      <FormField id="onb-router" label="MikroTik router" error={errors.routerId}>
                        <select
                          id="onb-router"
                          className="field"
                          value={draft.routerId}
                          onChange={(event) => {
                            update("routerId", event.target.value);
                            update("packageId", "");
                          }}
                        >
                          <option value="">Choose a router</option>
                          {routers.map((item) => (
                            <option key={item.id} value={item.id}>
                              {item.name} ({item.tunnelStatus})
                            </option>
                          ))}
                        </select>
                      </FormField>
                      <FormField
                        id="onb-package"
                        label="Package"
                        error={errors.packageId}
                        hint={
                          selectedPackage
                            ? `${selectedPackage.downloadMbps}/${selectedPackage.uploadMbps} Mbps · KSh ${selectedPackage.price}`
                            : "Choose a router first."
                        }
                      >
                        <select
                          id="onb-package"
                          className="field"
                          value={draft.packageId}
                          disabled={!draft.routerId}
                          onChange={(event) => update("packageId", event.target.value)}
                        >
                          <option value="">Choose a package</option>
                          {packages.map((item) => (
                            <option key={item.id} value={item.id}>
                              {item.name} · {item.downloadMbps}/{item.uploadMbps} Mbps · KSh {item.price}
                            </option>
                          ))}
                        </select>
                      </FormField>
                      <FormField
                        id="onb-serial"
                        label="Router / ONU serial"
                        error={errors.serial}
                        hint="Optional — scan or type the device serial number."
                      >
                        <input
                          id="onb-serial"
                          className="field"
                          autoComplete="off"
                          value={draft.serial}
                          onChange={(event) => update("serial", event.target.value)}
                        />
                      </FormField>
                    </div>
                  </FormSection>
                  {errors.form ? (
                    <p className="text-sm text-destructive" role="alert">
                      {errors.form}
                    </p>
                  ) : null}
                  <div className="flex flex-wrap justify-end gap-2 border-t border-border/80 pt-4">
                    <SecondaryButton type="button" onClick={closeForm} disabled={saving}>
                      Cancel
                    </SecondaryButton>
                    <PrimaryButton type="submit" disabled={saving}>
                      {saving ? "Saving…" : "Register client"}
                    </PrimaryButton>
                  </div>
                </form>
              </Dialog.Content>
            </Dialog.Portal>
          </Dialog.Root>
        </div>

        <div
          className="mt-1 grid w-full grid-cols-2 gap-1.5 border-t border-border/70 pt-4 sm:gap-3"
          role="group"
          aria-label="Onboarding summary"
        >
          {summary.map((stat) => (
            <div key={stat.label} className="stat-item">
              <span className={cn("icon-tile h-8 w-8 sm:h-10 sm:w-10", stat.tile)} aria-hidden="true">
                <stat.icon className="h-4 w-4 sm:h-5 sm:w-5" />
              </span>
              <span className="min-w-0">
                <span className="block text-lg font-bold tracking-tight tabular sm:text-xl">
                  {allRows === null ? "—" : stat.value}
                </span>
                <span className="block truncate text-[10px] font-semibold uppercase tracking-wide text-muted-foreground sm:text-caption">
                  {stat.label}
                </span>
              </span>
            </div>
          ))}
        </div>
      </section>

      {listError ? (
        <p className="mt-4 notice" role="alert">
          {listError}
        </p>
      ) : null}

      <div className="section-heading mt-8">
        <h2>Waiting for activation</h2>
        <span className="section-count">{rows?.length ?? 0}</span>
      </div>
      {rows === null ? (
        <div className="mt-3 grid gap-3">
          <div className="panel flex items-center gap-4 p-4" aria-hidden="true">
            <div className="skeleton h-12 w-12 rounded-2xl" />
            <div className="grid flex-1 gap-2">
              <div className="skeleton h-4 w-2/5" />
              <div className="skeleton h-3.5 w-3/5" />
            </div>
          </div>
          <div className="panel flex items-center gap-4 p-4" aria-hidden="true">
            <div className="skeleton h-12 w-12 rounded-2xl" />
            <div className="grid flex-1 gap-2">
              <div className="skeleton h-4 w-2/5" />
              <div className="skeleton h-3.5 w-3/5" />
            </div>
          </div>
        </div>
      ) : rows.length === 0 ? (
        <div className="mt-3">
          <EmptyState
            icon={<Clock3 />}
            title="No accounts pending activation"
            description="Register a client and their pending account will appear here."
          />
        </div>
      ) : (
        <div className="mt-3 grid gap-3">
          {rows.map((row, index) => (
            <article
              key={row.id}
              className="panel hover-lift animate-rise flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:gap-4"
              style={{ "--rise-delay": `${index * 45}ms` } as CSSProperties}
            >
              <span
                className="icon-tile icon-tile-primary h-12 w-12 rounded-2xl text-sm font-bold"
                aria-hidden="true"
              >
                {initials(row)}
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <p className="truncate text-base font-semibold tracking-tight">
                    {row.firstName} {row.lastName}
                  </p>
                  <StatusBadge tone="due">
                    {row.pendingApproval ? "Awaiting approval" : "Pending activation"}
                  </StatusBadge>
                  {row.packageName ? <StatusBadge tone="neutral">{row.packageName}</StatusBadge> : null}
                </div>
                <p className="mt-1 flex min-w-0 items-center gap-1.5 truncate text-sm text-muted-foreground">
                  <Phone className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                  <a
                    href={`tel:${row.phone.replace(/[^+\d]/g, "")}`}
                    className="truncate font-medium text-foreground hover:text-primary hover:underline"
                  >
                    {row.phone}
                  </a>
                  {row.email ? <span className="truncate">· {row.email}</span> : null}
                </p>
                <p className="mt-0.5 flex min-w-0 items-center gap-1.5 truncate text-caption text-muted-foreground">
                  <MapPin className="h-3 w-3 shrink-0" aria-hidden="true" />
                  <span className="truncate">
                    {[row.buildingName, row.houseNumber].filter(Boolean).join(" · ") || "No address"}
                    {row.serial ? ` · SN ${row.serial}` : ""}
                  </span>
                </p>
              </div>
              <p className="flex shrink-0 items-center gap-1.5 text-caption text-muted-foreground">
                <CalendarDays className="h-3.5 w-3.5" aria-hidden="true" />
                {row.createdAt}
              </p>
            </article>
          ))}
        </div>
      )}
    </div>
  );
}
