import * as Dialog from "@radix-ui/react-dialog";
import { Boxes, ChevronRight, Landmark, ListOrdered, Package, Wallet } from "lucide-react";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { PageHeader } from "@/components/ui/DetailGrid";
import { FormField } from "@/components/ui/FormField";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { usePageMeta } from "@/hooks/usePageMeta";
import { clientPage, fileToPackageImage } from "@/lib/accounts";
import { apiRequest } from "@/lib/api";
import { useAuth } from "@/providers/AuthProvider";

type StockItem = {
  id: string | null;
  item: string;
  category: string;
  description: string;
  imageDataUrl: string;
  registered: boolean;
  entries: number;
  units: string;
  spent: string;
  owed: string;
  supplier: string;
  supplierPhone: string;
  lastBought: string | null;
  lastQuantity: string;
};

type StockReport = {
  items: StockItem[];
  spent: string;
  owed: string;
  units: string;
};

type RegisterDraft = {
  category: string;
  name: string;
  description: string;
  imageDataUrl: string;
};

const emptyDraft: RegisterDraft = { category: "", name: "", description: "", imageDataUrl: "" };

function money(value: string | number) {
  const amount = Number(value);
  if (!Number.isFinite(amount)) return String(value);
  return new Intl.NumberFormat("en-KE", { style: "currency", currency: "KES", minimumFractionDigits: 0 }).format(amount);
}

function units(value: string | number) {
  const amount = Number(value);
  if (!Number.isFinite(amount)) return String(value);
  return new Intl.NumberFormat("en-KE", { maximumFractionDigits: 2 }).format(amount);
}

function StatCard({ icon, label, value, hint }: { icon: ReactNode; label: string; value: ReactNode; hint?: string }) {
  return (
    <div className="rounded-2xl border border-border bg-surface p-4 shadow-card">
      <div className="flex items-center justify-between gap-2">
        <p className="truncate text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{label}</p>
        <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary" aria-hidden="true">
          {icon}
        </span>
      </div>
      <div className="mt-2 flex min-w-0 items-center gap-1.5 text-lg font-semibold tracking-tight">{value}</div>
      {hint ? <p className="mt-0.5 truncate text-xs text-muted-foreground">{hint}</p> : null}
    </div>
  );
}

function LoadingRow({ cols }: { cols: number }) {
  return (
    <tr>
      <td colSpan={cols} className="px-5 py-6">
        <div className="grid gap-2.5" aria-hidden="true">
          <div className="skeleton h-4 w-1/3" />
          <div className="skeleton h-4 w-3/5" />
          <div className="skeleton h-4 w-2/5" />
        </div>
      </td>
    </tr>
  );
}

export function StockPage() {
  const { user } = useAuth();
  const navigate = useNavigate();
  usePageMeta("Stock — ISP CENTRIC", "Stock items bought and what is still owed on them.");

  const [searchParams, setSearchParams] = useSearchParams();
  const wantsRegister = searchParams.get("register") === "1";
  const [report, setReport] = useState<StockReport | null>(null);
  const [message, setMessage] = useState("");
  const [notice, setNotice] = useState("");
  const dialogOpen = wantsRegister;
  const [draft, setDraft] = useState<RegisterDraft>(emptyDraft);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState("");

  const load = useCallback(() => {
    apiRequest<StockReport>("/api/accounts/stock")
      .then((body) => {
        setReport(body);
        setMessage("");
      })
      .catch((error: unknown) => {
        setMessage(error instanceof Error ? error.message : "Stock could not be loaded.");
      });
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const items = report?.items ?? [];

  function openMovement(item: string) {
    if (!user) return;
    navigate(`${clientPage(user, "/stock/movement")}?item=${encodeURIComponent(item)}`);
  }

  function closeDialog() {
    setDraft(emptyDraft);
    setFormError("");
    if (wantsRegister) {
      const next = new URLSearchParams(searchParams);
      next.delete("register");
      setSearchParams(next, { replace: true });
    }
  }

  async function submitItem(event: React.FormEvent) {
    event.preventDefault();
    if (saving) return;
    setSaving(true);
    setFormError("");
    try {
      await apiRequest("/api/accounts/stock/items", {
        method: "POST",
        body: JSON.stringify(draft),
      });
      setNotice("Stock item registered.");
      closeDialog();
      load();
    } catch (error) {
      setFormError(error instanceof Error ? error.message : "The stock item could not be saved.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="page-shell py-6 sm:py-8">
      <PageHeader title="Stock" description="Items bought for the business, totals per item, and unpaid balances." />
      {message ? (
        <p className="notice mt-4" role="alert">
          {message}
        </p>
      ) : null}
      {notice ? (
        <p className="notice mt-4" role="status">
          {notice}
        </p>
      ) : null}

      <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard
          icon={<Boxes className="h-4 w-4" />}
          label="Items"
          value={report ? String(items.length) : "…"}
          hint="Distinct stock items bought"
        />
        <StatCard
          icon={<ListOrdered className="h-4 w-4" />}
          label="Units"
          value={report ? units(report.units) : "…"}
          hint="Total quantity bought"
        />
        <StatCard
          icon={<Wallet className="h-4 w-4" />}
          label="Spent"
          value={report ? money(report.spent) : "…"}
          hint="Paid for stock so far"
        />
        <StatCard
          icon={<Landmark className="h-4 w-4" />}
          label="Unpaid"
          value={report ? money(report.owed) : "…"}
          hint="Still owed to suppliers"
        />
      </div>

      <section className="card mt-4 overflow-hidden">
        <header className="flex flex-wrap items-center gap-2.5 border-b border-border px-5 py-4">
          <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-primary/10 text-primary">
            <Package className="h-4 w-4" />
          </span>
          <h2 className="text-sm font-semibold">Stock items</h2>
          <p className="ml-auto text-xs text-muted-foreground">Click an item to see its stock movement</p>
        </header>
        <div className="overflow-x-auto">
          <table className="data-table min-w-[36rem]">
            <thead>
              <tr>
                <th className="px-5 py-3 font-medium">Category</th>
                <th className="px-5 py-3 font-medium">Item</th>
                <th className="px-5 py-3 text-right font-medium">Units</th>
                <th className="w-10 px-3 py-3" aria-label="Open stock movement" />
              </tr>
            </thead>
            <tbody>
              {report === null && !message ? <LoadingRow cols={4} /> : null}
              {report !== null && items.length === 0 ? (
                <tr>
                  <td colSpan={4} className="px-5 py-10 text-center text-muted-foreground">
                    No stock yet — register an item or use Buy stock to record a purchase.
                  </td>
                </tr>
              ) : null}
              {items.map((row) => (
                <tr
                  key={row.item}
                  className="cursor-pointer transition hover:bg-surface-muted/60"
                  tabIndex={0}
                  onClick={() => openMovement(row.item)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" || event.key === " ") {
                      event.preventDefault();
                      openMovement(row.item);
                    }
                  }}
                >
                  <td className="px-5 py-3">
                    {row.category ? (
                      <StatusBadge tone="neutral">{row.category}</StatusBadge>
                    ) : (
                      <span className="text-muted-foreground">—</span>
                    )}
                  </td>
                  <td className="px-5 py-3">
                    <div className="flex items-center gap-3">
                      {row.imageDataUrl ? (
                        <img
                          src={row.imageDataUrl}
                          alt=""
                          className="h-10 w-14 shrink-0 rounded-lg border border-border object-cover"
                        />
                      ) : (
                        <span className="flex h-10 w-14 shrink-0 items-center justify-center rounded-lg border border-dashed border-border text-muted-foreground">
                          <Package className="h-4 w-4" aria-hidden="true" />
                        </span>
                      )}
                      <div className="min-w-0">
                        <p className="truncate font-medium">{row.item}</p>
                        <p className="truncate text-[11px] text-muted-foreground">
                          {row.lastQuantity ? `Last: ${row.lastQuantity}` : "No purchases yet"}
                          {row.lastBought ? ` · ${row.lastBought}` : ""}
                        </p>
                      </div>
                    </div>
                  </td>
                  <td className="px-5 py-3 text-right font-semibold tabular">{units(row.units)}</td>
                  <td className="px-3 py-3 text-muted-foreground">
                    <ChevronRight className="h-4 w-4" aria-hidden="true" />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <Dialog.Root open={dialogOpen} onOpenChange={(next) => { if (!next && !saving) closeDialog(); }}>
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content className="dialog-content max-w-2xl">
            <Dialog.Title className="text-base font-semibold tracking-tight text-foreground">
              Register stock
            </Dialog.Title>
            <Dialog.Description className="mt-1 text-sm leading-6 text-muted-foreground">
              Register a stock item once — purchases recorded under its name build up its units and stock movement.
            </Dialog.Description>
            <form className="grid gap-4" onSubmit={submitItem} noValidate>
              <div className="grid gap-4 sm:grid-cols-2">
                <FormField id="stock-category" label="Category" hint="e.g. ROUTERS, CABLES, ACCESSORIES">
                  <input
                    id="stock-category"
                    className="field"
                    maxLength={120}
                    required
                    value={draft.category}
                    onChange={(event) => setDraft((current) => ({ ...current, category: event.target.value.toUpperCase() }))}
                  />
                </FormField>
                <FormField id="stock-name" label="Stock name">
                  <input
                    id="stock-name"
                    className="field"
                    maxLength={160}
                    required
                    value={draft.name}
                    onChange={(event) => setDraft((current) => ({ ...current, name: event.target.value.toUpperCase() }))}
                  />
                </FormField>
              </div>
              <FormField id="stock-description" label="Stock description">
                <textarea
                  id="stock-description"
                  className="field min-h-20 resize-y"
                  maxLength={255}
                  required
                  value={draft.description}
                  onChange={(event) => setDraft((current) => ({ ...current, description: event.target.value.toUpperCase() }))}
                />
              </FormField>
              <FormField id="stock-image" label="Image" hint="Optional — JPEG, PNG, or WebP.">
                <div className="flex flex-col items-start gap-4 sm:flex-row sm:items-center">
                  {draft.imageDataUrl ? (
                    <img src={draft.imageDataUrl} alt="Stock preview" className="h-24 w-40 rounded-xl object-cover" />
                  ) : (
                    <span className="flex h-24 w-40 items-center justify-center rounded-xl border border-dashed border-border text-xs text-muted-foreground">
                      No image
                    </span>
                  )}
                  <div className="grid gap-2">
                    <input
                      id="stock-image"
                      type="file"
                      accept="image/*"
                      className="field py-2"
                      onChange={(event) => {
                        const file = event.target.files?.[0];
                        if (!file) return;
                        void fileToPackageImage(file)
                          .then((image) => setDraft((current) => ({ ...current, imageDataUrl: image })))
                          .catch((cause: unknown) => {
                            setFormError(cause instanceof Error ? cause.message : "Could not use that image.");
                          });
                      }}
                    />
                    {draft.imageDataUrl ? (
                      <SecondaryButton type="button" onClick={() => setDraft((current) => ({ ...current, imageDataUrl: "" }))}>
                        Remove image
                      </SecondaryButton>
                    ) : null}
                  </div>
                </div>
              </FormField>
              {formError ? (
                <p className="notice" role="alert">
                  {formError}
                </p>
              ) : null}
              <div className="flex items-center justify-end gap-2">
                <SecondaryButton type="button" onClick={closeDialog} disabled={saving}>
                  Cancel
                </SecondaryButton>
                <PrimaryButton type="submit" disabled={saving} aria-busy={saving}>
                  {saving ? "Saving…" : "Register item"}
                </PrimaryButton>
              </div>
            </form>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  );
}
