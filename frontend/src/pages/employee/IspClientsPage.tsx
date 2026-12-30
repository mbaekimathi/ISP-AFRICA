import * as Dialog from "@radix-ui/react-dialog";
import { useEffect, useState, type ReactNode } from "react";
import { Loader2 } from "lucide-react";
import { Navigate, useNavigate } from "react-router-dom";
import { DestructiveButton, PrimaryButton, SecondaryButton, WarningButton } from "@/components/ui/Buttons";
import { FormField } from "@/components/ui/FormField";
import { LiveLoad } from "@/components/ui/LiveLoad";
import { DetailGrid, PageHeader } from "@/components/ui/DetailGrid";
import { PasswordInput } from "@/components/ui/PasswordInput";
import { StatusBadge, type StatusTone } from "@/components/ui/StatusBadge";
import { usePageMeta } from "@/hooks/usePageMeta";
import {
  clientHomePath,
  deleteClientAccount,
  fileToProfilePhoto,
  listAccountsForReview,
  setAccountStatus,
  setClientAdverts,
  updateClientAccount,
  type AccountInput,
  type PublicAccount,
} from "@/lib/accounts";
import { employeeHomePath, employeePage } from "@/lib/employees";
import { useAuth } from "@/providers/AuthProvider";
import { useEmployeeAuth } from "@/providers/EmployeeAuthProvider";

const statusMeta: Record<PublicAccount["status"], { label: string; tone: StatusTone }> = {
  approved: { label: "Approved", tone: "active" },
  pending: { label: "Pending", tone: "due" },
  suspended: { label: "Suspended", tone: "suspended" },
};

type ClientDialog = { kind: "edit" | "suspend" | "delete"; client: PublicAccount };

function ConfirmDialog({
  open,
  onClose,
  title,
  description,
  confirmLabel,
  destructive,
  error,
  confirmDisabled,
  onConfirm,
  children,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  description: string;
  confirmLabel: string;
  destructive?: boolean;
  error?: string;
  confirmDisabled?: boolean;
  onConfirm: () => Promise<void> | void;
  children?: ReactNode;
}) {
  const [busy, setBusy] = useState(false);
  return (
    <Dialog.Root open={open} onOpenChange={(next) => { if (!next && !busy) onClose(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="dialog-overlay" />
        <Dialog.Content className="dialog-content">
          <div>
            <Dialog.Title className="text-base font-semibold text-foreground">{title}</Dialog.Title>
            <Dialog.Description className="mt-2 text-sm text-muted-foreground">{description}</Dialog.Description>
          </div>
          {children}
          {error ? <p className="text-sm text-destructive">{error}</p> : null}
          <div className="flex flex-wrap justify-end gap-2">
            <SecondaryButton type="button" onClick={onClose} disabled={busy}>
              Cancel
            </SecondaryButton>
            <PrimaryButton
              type="button"
              disabled={busy || confirmDisabled}
              className={destructive ? "bg-destructive text-destructive-foreground hover:bg-destructive/90" : undefined}
              onClick={() => {
                setBusy(true);
                void Promise.resolve()
                  .then(() => onConfirm())
                  .then(() => onClose())
                  .catch(() => undefined)
                  .finally(() => setBusy(false));
              }}
            >
              {busy ? (
                <span className="inline-flex items-center gap-2">
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                  Working…
                </span>
              ) : (
                confirmLabel
              )}
            </PrimaryButton>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

type EditForm = {
  firstName: string;
  lastName: string;
  username: string;
  email: string;
  phone: string;
  loginCode: string;
  password: string;
};

function EditClientDialog({
  client,
  open,
  onClose,
  onSaved,
}: {
  client: PublicAccount;
  open: boolean;
  onClose: () => void;
  onSaved: (account: PublicAccount) => void;
}) {
  const [form, setForm] = useState<EditForm>({
    firstName: client.firstName,
    lastName: client.lastName,
    username: client.username,
    email: client.email,
    phone: client.phone,
    loginCode: client.loginCode,
    password: "",
  });
  const [photo, setPhoto] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  function set<K extends keyof EditForm>(key: K, value: string) {
    setForm((current) => ({ ...current, [key]: value }));
  }

  function pickPhoto(file: File | null) {
    if (!file) return;
    fileToProfilePhoto(file)
      .then(setPhoto)
      .catch((err: unknown) => setError(err instanceof Error ? err.message : "Choose a different photo."));
  }

  async function save() {
    setError("");
    const input: AccountInput = { ...form, photoDataUrl: photo };
    try {
      const account = await updateClientAccount(client.id, input);
      onSaved(account);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save that account.");
      throw err;
    }
  }

  return (
    <Dialog.Root open={open} onOpenChange={(next) => { if (!next && !busy) onClose(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="dialog-overlay" />
        <Dialog.Content className="dialog-content">
          <div>
            <Dialog.Title className="text-base font-semibold text-foreground">Edit account</Dialog.Title>
            <Dialog.Description className="mt-2 text-sm text-muted-foreground">
              Update {client.firstName} {client.lastName}'s sign-in details. Leave the password empty to keep the current one.
            </Dialog.Description>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <FormField id="edit-first-name" label="First name">
              <input id="edit-first-name" className="field" value={form.firstName} onChange={(e) => set("firstName", e.target.value)} />
            </FormField>
            <FormField id="edit-last-name" label="Last name">
              <input id="edit-last-name" className="field" value={form.lastName} onChange={(e) => set("lastName", e.target.value)} />
            </FormField>
            <FormField id="edit-username" label="Username">
              <input id="edit-username" className="field" value={form.username} onChange={(e) => set("username", e.target.value)} />
            </FormField>
            <FormField id="edit-email" label="Email">
              <input id="edit-email" className="field" type="email" value={form.email} onChange={(e) => set("email", e.target.value)} />
            </FormField>
            <FormField id="edit-phone" label="Phone number">
              <input id="edit-phone" className="field" value={form.phone} onChange={(e) => set("phone", e.target.value)} />
            </FormField>
            <FormField id="edit-login-code" label="6-digit login code">
              <input
                id="edit-login-code"
                className="field tracking-[0.3em]"
                inputMode="numeric"
                maxLength={6}
                value={form.loginCode}
                onChange={(e) => set("loginCode", e.target.value.replace(/\D/g, "").slice(0, 6))}
              />
            </FormField>
            <FormField id="edit-password" label="New password" hint="Numbers only, at least 6 digits. Empty keeps the current password.">
              <PasswordInput
                id="edit-password"
                className="field"
                autoComplete="new-password"
                value={form.password}
                onChange={(e) => set("password", e.target.value.replace(/\D/g, ""))}
              />
            </FormField>
            <FormField id="edit-photo" label="Profile photo" hint="Optional — a square crop is saved.">
              <div className="flex items-center gap-3">
                <img src={photo || client.photoDataUrl} alt="" className="h-10 w-10 rounded-full border border-border object-cover" />
                <input
                  id="edit-photo"
                  type="file"
                  accept="image/*"
                  className="field text-sm"
                  onChange={(e) => pickPhoto(e.target.files?.[0] ?? null)}
                />
              </div>
            </FormField>
          </div>
          {error ? <p className="text-sm text-destructive">{error}</p> : null}
          <div className="flex flex-wrap justify-end gap-2">
            <SecondaryButton type="button" onClick={onClose} disabled={busy}>
              Cancel
            </SecondaryButton>
            <PrimaryButton
              type="button"
              disabled={busy}
              onClick={() => {
                setBusy(true);
                void save()
                  .catch(() => undefined)
                  .finally(() => setBusy(false));
              }}
            >
              {busy ? (
                <span className="inline-flex items-center gap-2">
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                  Saving…
                </span>
              ) : (
                "Save changes"
              )}
            </PrimaryButton>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

export function IspClientsPage() {
  usePageMeta("ISP Clients — ISP CENTRIC", "Every ISP client registered in this system.");
  const { employee, ready } = useEmployeeAuth();
  const { approve, openAsClient } = useAuth();
  const navigate = useNavigate();
  const [clients, setClients] = useState<PublicAccount[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [message, setMessage] = useState("");
  const [openingId, setOpeningId] = useState("");
  const [approvingId, setApprovingId] = useState("");
  const [advertsId, setAdvertsId] = useState("");
  const [dialog, setDialog] = useState<ClientDialog | null>(null);
  const [dialogError, setDialogError] = useState("");
  const [deleteConfirm, setDeleteConfirm] = useState("");

  useEffect(() => {
    if (employee?.role !== "director") return;
    listAccountsForReview()
      .then(setClients)
      .catch((error: unknown) => {
        setMessage(error instanceof Error ? error.message : "Could not load ISP clients.");
      })
      .finally(() => setLoaded(true));
  }, [employee?.role]);

  if (!ready) {
    return <LiveLoad label="Loading clients" />;
  }

  if (!employee) {
    return <Navigate to="/employee/login" replace />;
  }

  if (employee.role !== "director") {
    return <Navigate to={employeeHomePath(employee)} replace />;
  }

  function refresh() {
    return listAccountsForReview().then(setClients);
  }

  function openDialog(next: ClientDialog) {
    setDialogError("");
    setDeleteConfirm("");
    setDialog(next);
  }

  function approveClient(client: PublicAccount) {
    setApprovingId(client.id);
    setMessage("");
    approve(client.id)
      .then(refresh)
      .catch((error: unknown) => {
        setMessage(error instanceof Error ? error.message : "Could not approve that client.");
      })
      .finally(() => setApprovingId(""));
  }

  function openPortal(client: PublicAccount) {
    setOpeningId(client.id);
    setMessage("");
    openAsClient(client.id)
      .then((account) => navigate(clientHomePath(account)))
      .catch((error: unknown) => {
        setOpeningId("");
        setMessage(error instanceof Error ? error.message : "Could not open that portal.");
      });
  }

  function toggleAdverts(client: PublicAccount) {
    setAdvertsId(client.id);
    setMessage("");
    setClientAdverts(client.id, !client.advertsEnabled)
      .then((account) =>
        setClients((current) => current.map((item) => (item.id === account.id ? account : item))),
      )
      .catch((error: unknown) => {
        setMessage(error instanceof Error ? error.message : "Could not change adverts for that client.");
      })
      .finally(() => setAdvertsId(""));
  }

  async function suspendClient(client: PublicAccount) {
    setDialogError("");
    try {
      await setAccountStatus(client.id, "suspended");
      await refresh();
    } catch (error) {
      setDialogError(error instanceof Error ? error.message : "Could not suspend that account.");
      throw error;
    }
  }

  async function reactivateClient(client: PublicAccount) {
    setDialogError("");
    try {
      await setAccountStatus(client.id, "approved");
      await refresh();
    } catch (error) {
      setDialogError(error instanceof Error ? error.message : "Could not reactivate that account.");
      throw error;
    }
  }

  async function removeClient(client: PublicAccount) {
    setDialogError("");
    try {
      await deleteClientAccount(client.id);
      await refresh();
    } catch (error) {
      setDialogError(error instanceof Error ? error.message : "Could not delete that account.");
      throw error;
    }
  }

  function savedClient(account: PublicAccount) {
    setClients((current) => current.map((item) => (item.id === account.id ? account : item)));
  }

  const dialogClient = dialog?.client ?? null;

  return (
    <div className="page-shell py-8">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <PageHeader
          title="ISP clients"
          description="Every ISP client in this system. Approve a pending client to activate their account; access opens their portal in this browser as that client."
        />
        <SecondaryButton to={employeePage(employee, "/hr")}>Company HR</SecondaryButton>
      </div>
      {message ? (
        <p className="notice mt-4" role="alert">
          {message}
        </p>
      ) : null}
      {!loaded && !message ? (
        <div className="mt-6 grid gap-4" aria-hidden="true">
          {[0, 1, 2].map((index) => (
            <div key={index} className="card p-5">
              <div className="flex items-center gap-3">
                <div className="skeleton h-10 w-10 rounded-full" />
                <div className="grid flex-1 gap-2">
                  <div className="skeleton h-4 w-1/3" />
                  <div className="skeleton h-3 w-1/2" />
                </div>
              </div>
            </div>
          ))}
          <span className="sr-only">Loading ISP clients…</span>
        </div>
      ) : null}
      {loaded && clients.length === 0 && !message ? (
        <p className="panel mt-6 p-5 text-sm text-muted-foreground">No ISP clients are registered yet.</p>
      ) : (
        <div className="mt-6 grid gap-4">
          {clients.map((client) => {
            const status = statusMeta[client.status] ?? statusMeta.pending;
            return (
              <article key={client.id} className="card p-5">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div className="flex min-w-0 items-center gap-3">
                    <img src={client.photoDataUrl} alt="" className="h-10 w-10 rounded-full border border-border object-cover" />
                    <div className="flex min-w-0 flex-wrap items-center gap-2">
                      <h2 className="text-base font-semibold">{client.firstName} {client.lastName}</h2>
                      <StatusBadge tone={status.tone}>{status.label}</StatusBadge>
                      <StatusBadge tone={client.advertsEnabled ? "active" : "disabled"}>
                        {client.advertsEnabled ? "Adverts on" : "Adverts off"}
                      </StatusBadge>
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    {client.status === "pending" ? (
                      <PrimaryButton
                        type="button"
                        disabled={approvingId === client.id}
                        onClick={() => approveClient(client)}
                      >
                        {approvingId === client.id ? "Approving…" : "Approve & activate"}
                      </PrimaryButton>
                    ) : null}
                    {client.status === "approved" ? (
                      <WarningButton type="button" onClick={() => openDialog({ kind: "suspend", client })}>
                        Suspend
                      </WarningButton>
                    ) : null}
                    {client.status === "suspended" ? (
                      <PrimaryButton type="button" onClick={() => openDialog({ kind: "suspend", client })}>
                        Reactivate
                      </PrimaryButton>
                    ) : null}
                    <SecondaryButton
                      type="button"
                      disabled={advertsId === client.id}
                      onClick={() => toggleAdverts(client)}
                    >
                      {advertsId === client.id ? "Updating…" : client.advertsEnabled ? "Disable adverts" : "Enable adverts"}
                    </SecondaryButton>
                    <SecondaryButton type="button" onClick={() => openDialog({ kind: "edit", client })}>
                      Edit
                    </SecondaryButton>
                    <SecondaryButton
                      type="button"
                      disabled={openingId === client.id}
                      onClick={() => openPortal(client)}
                    >
                      {openingId === client.id ? "Opening portal…" : "Open portal"}
                    </SecondaryButton>
                    <DestructiveButton type="button" onClick={() => openDialog({ kind: "delete", client })}>
                      Delete
                    </DestructiveButton>
                  </div>
                </div>
                <div className="mt-3">
                  <DetailGrid
                    items={[
                      { label: "Username", value: client.username },
                      { label: "Email", value: client.email },
                      { label: "Phone", value: client.phone },
                      { label: "Login code", value: client.loginCode },
                      { label: "Client code", value: client.clientCode ?? "Not assigned" },
                      { label: "Portal code", value: client.dashboardCode ?? "Not assigned" },
                    ]}
                  />
                </div>
              </article>
            );
          })}
        </div>
      )}

      {dialogClient ? (
        <EditClientDialog
          key={dialogClient.id}
          client={dialogClient}
          open={dialog?.kind === "edit"}
          onClose={() => setDialog(null)}
          onSaved={savedClient}
        />
      ) : null}

      <ConfirmDialog
        open={dialog?.kind === "suspend"}
        onClose={() => setDialog(null)}
        title={dialogClient?.status === "suspended" ? "Reactivate this account" : "Suspend this account"}
        description={
          dialogClient?.status === "suspended"
            ? `${dialogClient?.firstName ?? ""} ${dialogClient?.lastName ?? ""} can sign in again and the account returns to Approved.`
            : `Sign-in is blocked for ${dialogClient?.firstName ?? ""} ${dialogClient?.lastName ?? ""} and every staff sign-in under the account until it is reactivated. Live sessions are signed out now.`
        }
        confirmLabel={dialogClient?.status === "suspended" ? "Reactivate account" : "Suspend account"}
        destructive={dialogClient?.status !== "suspended"}
        error={dialogError}
        onConfirm={() => (dialogClient?.status === "suspended" ? reactivateClient(dialogClient) : suspendClient(dialogClient!))}
      />

      <ConfirmDialog
        open={dialog?.kind === "delete"}
        onClose={() => setDialog(null)}
        title="Delete this account"
        description={`Permanently deletes ${dialogClient?.firstName ?? ""} ${dialogClient?.lastName ?? ""} and everything under it — routers, clients, packages, invoices, payments, sessions and settings. This cannot be undone.`}
        confirmLabel="Delete account"
        destructive
        error={dialogError}
        confirmDisabled={deleteConfirm !== dialogClient?.loginCode}
        onConfirm={() => removeClient(dialogClient!)}
      >
        <FormField
          id="delete-confirm"
          label={`Type the login code ${dialogClient?.loginCode ?? ""} to confirm`}
        >
          <input
            id="delete-confirm"
            className="field tracking-[0.3em]"
            inputMode="numeric"
            maxLength={6}
            value={deleteConfirm}
            onChange={(event) => setDeleteConfirm(event.target.value.replace(/\D/g, "").slice(0, 6))}
          />
        </FormField>
      </ConfirmDialog>
    </div>
  );
}
