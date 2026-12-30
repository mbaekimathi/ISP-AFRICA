import * as Dialog from "@radix-ui/react-dialog";
import {
  Boxes,
  ChevronRight,
  CircleAlert,
  CircleCheck,
  Layers,
  ListOrdered,
  Package,
  ShoppingCart,
  type LucideIcon,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { EmptyState } from "@/components/ui/EmptyState";
import { FormField } from "@/components/ui/FormField";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { usePageMeta } from "@/hooks/usePageMeta";
import { clientPage, fileToPackageImage } from "@/lib/accounts";
import { apiRequest } from "@/lib/api";
import { cn } from "@/lib/cn";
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

type BuyDraft = {
  detail: string;
  quantity: string;
  supplier: string;
  supplierPhone: string;
  amount: string;
  status: "paid" | "unpaid";
  reference: string;
};

const emptyBuyDraft: BuyDraft = { detail: "", quantity: "", supplier: "", supplierPhone: "", amount: "", status: "paid", reference: "" };

type SupplierMatch = { name: string; phone: string };

const ITEM_RGBS = [
  "var(--chart-1-rgb)",
  "var(--chart-2-rgb)",
  "var(--chart-3-rgb)",
  "var(--chart-4-rgb)",
  "var(--chart-5-rgb)",
  "var(--chart-6-rgb)",
];

function to254(value: string) {
  const digits = value.replace(/\D/g, "");
  if (digits.startsWith("254") && digits.length === 12) return digits;
  if (digits.startsWith("0") && digits.length === 10) return `254${digits.slice(1)}`;
  if (digits.length === 9 && (digits[0] === "1" || digits[0] === "7")) return `254${digits}`;
  return digits;
}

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

function HeroStat({
  icon: Icon,
  label,
  value,
  tone = "neutral",
}: {
  icon: LucideIcon;
  label: string;
  value: ReactNode;
  tone?: "neutral" | "success" | "danger";
}) {
  return (
    <div className="min-w-0 border-l border-white/10 pl-2.5">
      <p className="flex items-center gap-1 truncate text-[9px] font-semibold uppercase tracking-[0.14em] text-white/50">
        <Icon className="h-3 w-3 shrink-0" aria-hidden="true" />
        <span className="truncate">{label}</span>
      </p>
      <p
        className={cn(
          "mt-0.5 truncate text-sm font-semibold tabular tracking-tight",
          tone === "success" && "text-emerald-300",
          tone === "danger" && "text-rose-300",
          tone === "neutral" && "text-white",
        )}
      >
        {value}
      </p>
    </div>
  );
}

function TopItems({ items }: { items: StockItem[] }) {
  const top = [...items].sort((a, b) => Number(b.units) - Number(a.units)).slice(0, 3);
  const max = Math.max(0, ...top.map((item) => Number(item.units) || 0));
  if (top.length === 0 || max <= 0) {
    return <p className="text-xs leading-6 text-white/50">Item rankings appear once stock is bought.</p>;
  }
  return (
    <div className="grid gap-1.5" role="img" aria-label="Top stock items by units">
      {top.map((item, index) => {
        const share = max > 0 ? Number(item.units) / max : 0;
        const rgb = ITEM_RGBS[index % ITEM_RGBS.length];
        return (
          <div key={item.item} className="min-w-0">
            <div className="flex items-baseline justify-between gap-3">
              <p className="truncate text-[11px] font-medium text-white/75">{item.item}</p>
              <p className="shrink-0 text-[11px] font-semibold tabular text-white/90">{units(item.units)}</p>
            </div>
            <div className="mt-0.5 h-1 overflow-hidden rounded-full bg-white/10">
              <div
                className="h-full rounded-full transition-[width] duration-slow ease-out"
                style={{
                  width: `${Math.max(share * 100, 3)}%`,
                  background: `linear-gradient(90deg, rgb(${rgb} / 0.55), rgb(${rgb}))`,
                }}
              />
            </div>
          </div>
        );
      })}
    </div>
  );
}

function StockItemCard({
  item,
  index,
  onOpen,
}: {
  item: StockItem;
  index: number;
  onOpen: (item: string) => void;
}) {
  const rgb = ITEM_RGBS[index % ITEM_RGBS.length];
  const owedAmount = Number(item.owed) || 0;
  return (
    <article
      className="card group relative cursor-pointer overflow-hidden p-4 transition duration-base ease-out hover:-translate-y-0.5 hover:shadow-lift"
      style={{ animation: `port-rise 420ms var(--ease-out) ${40 + index * 45}ms both` }}
      tabIndex={0}
      onClick={() => onOpen(item.item)}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onOpen(item.item);
        }
      }}
    >
      <div
        className="absolute inset-x-0 top-0 h-0.5"
        style={{ background: `linear-gradient(90deg, rgb(${rgb} / 0.9), rgb(${rgb} / 0.15))` }}
        aria-hidden="true"
      />
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 items-center gap-3">
          {item.imageDataUrl ? (
            <img
              src={item.imageDataUrl}
              alt=""
              className="h-11 w-16 shrink-0 rounded-xl border border-border object-cover"
            />
          ) : (
            <span
              className="flex h-11 w-16 shrink-0 items-center justify-center rounded-xl"
              style={{ background: `rgb(${rgb} / 0.14)`, color: `rgb(${rgb})` }}
              aria-hidden="true"
            >
              <Package className="h-5 w-5" />
            </span>
          )}
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-1.5">
              <h3 className="truncate text-sm font-semibold tracking-tight">{item.item}</h3>
              {!item.registered ? <StatusBadge tone="disabled">Not registered</StatusBadge> : null}
            </div>
            <p className="mt-0.5 truncate text-[11px] text-muted-foreground">
              {item.category || "Uncategorised"} · {item.entries} purchase{item.entries === 1 ? "" : "s"}
            </p>
          </div>
        </div>
        <ChevronRight
          className="h-4 w-4 shrink-0 text-muted-foreground transition group-hover:translate-x-0.5 group-hover:text-foreground"
          aria-hidden="true"
        />
      </div>

      <p className="mt-3 truncate text-xl font-semibold tabular tracking-tight">{units(item.units)}</p>
      <p className="mt-0.5 truncate text-[11px] text-muted-foreground">
        units in
        {owedAmount > 0 ? ` · ${money(item.owed)} owed` : ""}
      </p>

      <div className="mt-3 flex items-center justify-between gap-3 border-t border-border/70 pt-3 text-[11px] text-muted-foreground">
        <span className="truncate">
          {item.lastQuantity ? `Last: ${item.lastQuantity}` : "No purchases yet"}
          {item.lastBought ? ` · ${item.lastBought}` : ""}
        </span>
        <span className="shrink-0 font-semibold tabular text-foreground">{money(item.spent)}</span>
      </div>
    </article>
  );
}

function SkeletonCard() {
  return (
    <div className="card p-4" aria-hidden="true">
      <div className="flex items-center gap-3">
        <div className="skeleton h-11 w-16 rounded-xl" />
        <div className="grid flex-1 gap-1.5">
          <div className="skeleton h-3.5 w-28" />
          <div className="skeleton h-3 w-20" />
        </div>
      </div>
      <div className="skeleton mt-4 h-5 w-24" />
      <div className="skeleton mt-2 h-3 w-32" />
      <div className="skeleton mt-4 h-3 w-full" />
    </div>
  );
}

export function StockPage() {
  const { user } = useAuth();
  const navigate = useNavigate();
  usePageMeta("Stock — ISP CENTRIC", "Stock items bought and what is still owed on them.");

  const [searchParams, setSearchParams] = useSearchParams();
  const wantsRegister = searchParams.get("register") === "1";
  const wantsBuy = searchParams.get("buy") === "1";
  const [report, setReport] = useState<StockReport | null>(null);
  const [message, setMessage] = useState("");
  const [notice, setNotice] = useState("");
  const dialogOpen = wantsRegister;
  const buyOpen = wantsBuy;
  const [draft, setDraft] = useState<RegisterDraft>(emptyDraft);
  const [buyDraft, setBuyDraft] = useState<BuyDraft>(emptyBuyDraft);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState("");
  const [supplierMatches, setSupplierMatches] = useState<SupplierMatch[]>([]);
  const [supplierFocus, setSupplierFocus] = useState(false);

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

  useEffect(() => {
    if (!buyOpen || !supplierFocus) {
      setSupplierMatches([]);
      return;
    }
    const handle = window.setTimeout(() => {
      const term = buyDraft.supplier.trim();
      apiRequest<{ suppliers: SupplierMatch[] }>(`/api/accounts/suppliers?q=${encodeURIComponent(term)}`)
        .then((body) => setSupplierMatches(body.suppliers ?? []))
        .catch(() => setSupplierMatches([]));
    }, 250);
    return () => window.clearTimeout(handle);
  }, [buyDraft.supplier, buyOpen, supplierFocus]);

  const items = report?.items ?? [];
  const owedTotal = report ? Number(report.owed) : 0;
  const owedDue = owedTotal > 0;
  const spentTotal = report ? Number(report.spent) : 0;
  const paidShare = report && spentTotal + owedTotal > 0 ? spentTotal / (spentTotal + owedTotal) : null;
  const categoryCount = useMemo(
    () => new Set(items.map((item) => item.category).filter(Boolean)).size,
    [items],
  );

  function openMovement(item: string) {
    if (!user) return;
    navigate(`${clientPage(user, "/stock/movement")}?item=${encodeURIComponent(item)}`);
  }

  function openParam(key: "register" | "buy") {
    setDraft(emptyDraft);
    setBuyDraft(emptyBuyDraft);
    setFormError("");
    const next = new URLSearchParams(searchParams);
    next.set(key, "1");
    setSearchParams(next, { replace: true });
  }

  function closeDialog() {
    setDraft(emptyDraft);
    setBuyDraft(emptyBuyDraft);
    setFormError("");
    if (wantsRegister || wantsBuy) {
      const next = new URLSearchParams(searchParams);
      next.delete("register");
      next.delete("buy");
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

  async function submitPurchase(event: React.FormEvent) {
    event.preventDefault();
    if (saving) return;
    setSaving(true);
    setFormError("");
    try {
      await apiRequest("/api/accounts/expenses", {
        method: "POST",
        body: JSON.stringify({ kind: "stock", ...buyDraft }),
      });
      setNotice("Stock purchase saved.");
      closeDialog();
      load();
    } catch (error) {
      setFormError(error instanceof Error ? error.message : "The purchase could not be saved.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="page-shell py-6 sm:py-8">
      <div className="page-header">
        <div className="page-header-text">
          <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">Stock</h1>
          <p className="mt-1 text-sm leading-6 text-muted-foreground">
            Items bought for the business, totals per item, and unpaid balances.
          </p>
        </div>
        <div className="page-header-actions">
          <SecondaryButton type="button" onClick={() => openParam("register")}>
            <Package className="h-4 w-4" aria-hidden="true" />
            Register stock
          </SecondaryButton>
          <PrimaryButton type="button" onClick={() => openParam("buy")}>
            <ShoppingCart className="h-4 w-4" aria-hidden="true" />
            Buy stock
          </PrimaryButton>
        </div>
      </div>
      {message ? (
        <p className="notice mt-4" role="alert">
          {message}
        </p>
      ) : null}
      {notice ? (
        <p className="notice notice-info mt-4" role="status">
          {notice}
        </p>
      ) : null}

      <section
        className="relative mt-4 overflow-hidden rounded-2xl border border-border shadow-lift sm:rounded-3xl"
        style={{
          background:
            "radial-gradient(ellipse 80% 70% at 12% 0%, rgb(var(--accent-rgb) / 0.28), transparent 55%), radial-gradient(ellipse 60% 50% at 100% 100%, rgb(var(--primary-rgb) / 0.35), transparent 50%), linear-gradient(145deg, #0e1322 0%, #151b2e 48%, #1a2340 100%)",
        }}
      >
        <div
          className="pointer-events-none absolute inset-0 opacity-[0.12]"
          style={{
            backgroundImage:
              "linear-gradient(rgb(255 255 255 / 0.06) 1px, transparent 1px), linear-gradient(90deg, rgb(255 255 255 / 0.06) 1px, transparent 1px)",
            backgroundSize: "28px 28px",
          }}
          aria-hidden="true"
        />
        <div className="relative grid gap-3 p-4 text-white sm:gap-4 sm:p-5">
          <div className="grid gap-4 lg:grid-cols-[minmax(0,0.95fr)_minmax(0,1.05fr)] lg:items-center lg:gap-8">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <p className="inline-flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-[0.18em] text-white/50">
                  <Boxes className="h-3 w-3" aria-hidden="true" />
                  Spent on stock · all time
                </p>
                {report ? (
                  <span
                    className={cn(
                      "inline-flex items-center gap-1 rounded-full border px-2 py-px text-[10px] font-semibold",
                      owedDue
                        ? "border-rose-400/30 bg-rose-500/15 text-rose-200"
                        : "border-emerald-400/30 bg-emerald-500/15 text-emerald-200",
                    )}
                  >
                    <span
                      className={cn("h-1.5 w-1.5 rounded-full", owedDue ? "bg-rose-300" : "bg-emerald-300")}
                      aria-hidden="true"
                    />
                    {owedDue ? "Suppliers owed" : "Settled"}
                  </span>
                ) : null}
              </div>
              <p className="mt-1 text-2xl font-semibold tracking-tight tabular sm:text-3xl">
                {report ? money(report.spent) : "…"}
              </p>
              <p className="mt-0.5 text-[11px] leading-5 text-white/55 sm:text-xs">
                {report
                  ? owedDue
                    ? `${money(report.owed)} still owed to suppliers.`
                    : `${units(report.units)} units across ${items.length} item${items.length === 1 ? "" : "s"} — all paid up.`
                  : "Loading the latest stock…"}
              </p>
              {report && paidShare !== null ? (
                <div className="mt-2 flex max-w-56 items-center gap-2">
                  <div
                    className="h-1 flex-1 overflow-hidden rounded-full bg-white/10"
                    role="img"
                    aria-label={`${Math.round(paidShare * 100)}% of stock spend already paid`}
                  >
                    <div
                      className="h-full rounded-full bg-gradient-to-r from-emerald-400 to-emerald-300 transition-[width] duration-slow ease-out"
                      style={{ width: `${Math.max(paidShare * 100, 2)}%` }}
                    />
                  </div>
                  <span className="shrink-0 text-[10px] font-medium tabular text-white/55">
                    {Math.round(paidShare * 100)}%
                  </span>
                </div>
              ) : null}
            </div>

            <div className="grid min-w-0 gap-1.5">
              <div className="flex items-baseline justify-between gap-3">
                <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-white/50">
                  Top items by units
                </p>
                <p className="text-xs font-semibold tabular text-cyan-300">
                  {report ? `${units(report.units)} units` : "…"}
                </p>
              </div>
              <TopItems items={items} />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-x-4 gap-y-2 border-t border-white/10 pt-3 sm:grid-cols-4">
            <HeroStat
              icon={owedDue ? CircleAlert : CircleCheck}
              label="Unpaid"
              value={report ? money(report.owed) : "…"}
              tone={report ? (owedDue ? "danger" : "success") : "neutral"}
            />
            <HeroStat
              icon={Package}
              label="Items"
              value={report ? String(items.length) : "…"}
            />
            <HeroStat
              icon={Layers}
              label="Categories"
              value={report ? String(categoryCount) : "…"}
            />
            <HeroStat
              icon={ListOrdered}
              label="Purchases"
              value={report ? String(items.reduce((sum, item) => sum + item.entries, 0)) : "…"}
            />
          </div>
        </div>
      </section>

      <section className="mt-4" style={{ animation: "port-rise 480ms var(--ease-out) 80ms both" }}>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 px-1 pb-3">
          <span
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-white shadow-glow-sm"
            style={{ background: "var(--gradient-brand)" }}
            aria-hidden="true"
          >
            <Boxes className="h-4 w-4" />
          </span>
          <div className="min-w-0">
            <h2 className="text-sm font-semibold">Stock items</h2>
            <p className="text-[11px] text-muted-foreground">
              Click an item to see its stock movement
              {report ? ` · ${items.length} item${items.length === 1 ? "" : "s"}` : ""}
            </p>
          </div>
        </div>

        {report === null && !message ? (
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {Array.from({ length: 3 }, (_, index) => (
              <SkeletonCard key={index} />
            ))}
          </div>
        ) : items.length === 0 ? (
          <EmptyState
            icon={<Package className="h-5 w-5" />}
            title="No stock yet"
            description="Register an item or record a purchase — everything you buy shows up here."
            action={
              <div className="flex flex-wrap items-center justify-center gap-2">
                <SecondaryButton type="button" onClick={() => openParam("register")}>
                  <Package className="h-4 w-4" aria-hidden="true" />
                  Register stock
                </SecondaryButton>
                <PrimaryButton type="button" onClick={() => openParam("buy")}>
                  <ShoppingCart className="h-4 w-4" aria-hidden="true" />
                  Buy stock
                </PrimaryButton>
              </div>
            }
          />
        ) : (
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {items.map((item, index) => (
              <StockItemCard key={item.item} item={item} index={index} onOpen={openMovement} />
            ))}
          </div>
        )}
      </section>

      <Dialog.Root open={dialogOpen} onOpenChange={(next) => { if (!next && !saving) closeDialog(); }}>
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content className="dialog-content max-w-2xl">
            <div className="flex items-start gap-3">
              <span
                className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl text-white shadow-glow-sm"
                style={{ background: "var(--gradient-brand)" }}
                aria-hidden="true"
              >
                <Package className="h-5 w-5" />
              </span>
              <div className="min-w-0">
                <Dialog.Title className="text-base font-semibold tracking-tight text-foreground">
                  Register stock
                </Dialog.Title>
                <Dialog.Description className="mt-1 text-sm leading-6 text-muted-foreground">
                  Register a stock item once — purchases recorded under its name build up its units and stock movement.
                </Dialog.Description>
              </div>
            </div>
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
                    <span className="flex h-24 w-40 items-center justify-center rounded-xl border border-dashed border-input bg-surface-muted/50 text-xs text-muted-foreground">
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

      <Dialog.Root open={buyOpen} onOpenChange={(next) => { if (!next && !saving) closeDialog(); }}>
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content className="dialog-content max-w-2xl">
            <div className="flex items-start gap-3">
              <span
                className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl text-white shadow-glow-sm"
                style={{ background: "var(--gradient-brand)" }}
                aria-hidden="true"
              >
                <ShoppingCart className="h-5 w-5" />
              </span>
              <div className="min-w-0">
                <Dialog.Title className="text-base font-semibold tracking-tight text-foreground">
                  Buy stock
                </Dialog.Title>
                <Dialog.Description className="mt-1 text-sm leading-6 text-muted-foreground">
                  Record money spent on stock — routers, cables, or other materials.
                </Dialog.Description>
              </div>
            </div>
            <form className="grid gap-4" onSubmit={submitPurchase} noValidate>
              <FormField id="buy-detail" label="Item" hint="What was bought">
                <input
                  id="buy-detail"
                  className="field"
                  value={buyDraft.detail}
                  onChange={(event) => setBuyDraft((current) => ({ ...current, detail: event.target.value.toUpperCase() }))}
                  required
                />
              </FormField>
              <div className="grid gap-4 sm:grid-cols-2">
                <FormField id="buy-amount" label="Amount (KES)">
                  <div className="relative">
                    <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-xs font-semibold text-muted-foreground">
                      KES
                    </span>
                    <input
                      id="buy-amount"
                      className="field pl-12"
                      inputMode="decimal"
                      value={buyDraft.amount}
                      onChange={(event) => setBuyDraft((current) => ({ ...current, amount: event.target.value.toUpperCase() }))}
                      required
                    />
                  </div>
                </FormField>
                <FormField id="buy-quantity" label="Quantity" hint="Optional">
                  <input
                    id="buy-quantity"
                    className="field"
                    value={buyDraft.quantity}
                    onChange={(event) => setBuyDraft((current) => ({ ...current, quantity: event.target.value.toUpperCase() }))}
                  />
                </FormField>
                <FormField id="buy-supplier" label="Supplier name" hint="Optional">
                  <div className="relative">
                    <input
                      id="buy-supplier"
                      className="field"
                      autoComplete="off"
                      placeholder="Search or type a supplier…"
                      value={buyDraft.supplier}
                      onFocus={() => setSupplierFocus(true)}
                      onBlur={() => window.setTimeout(() => setSupplierFocus(false), 150)}
                      onChange={(event) => setBuyDraft((current) => ({ ...current, supplier: event.target.value.toUpperCase() }))}
                    />
                    {supplierFocus && supplierMatches.length > 0 ? (
                      <ul
                        className="absolute left-0 right-0 z-20 mt-1 max-h-56 overflow-auto rounded-lg border border-border bg-surface-raised py-1 shadow-lift"
                        role="listbox"
                      >
                        {supplierMatches.map((item) => (
                          <li key={`${item.name}|${item.phone}`} role="option" aria-selected={false}>
                            <button
                              type="button"
                              className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-sm transition hover:bg-surface-muted"
                              onMouseDown={(event) => {
                                event.preventDefault();
                                setBuyDraft((current) => ({ ...current, supplier: item.name, supplierPhone: item.phone }));
                                setSupplierFocus(false);
                                setSupplierMatches([]);
                              }}
                            >
                              <span className="truncate">{item.name}</span>
                              <span className="shrink-0 text-xs text-muted-foreground">{item.phone ? `+${item.phone}` : ""}</span>
                            </button>
                          </li>
                        ))}
                      </ul>
                    ) : null}
                  </div>
                </FormField>
                <FormField id="buy-supplier-phone" label="Supplier phone" hint="With country code, e.g. +254712345678 — optional">
                  <input
                    id="buy-supplier-phone"
                    className="field"
                    inputMode="tel"
                    value={buyDraft.supplierPhone}
                    onBlur={() => setBuyDraft((current) => ({ ...current, supplierPhone: to254(current.supplierPhone) }))}
                    onChange={(event) => setBuyDraft((current) => ({ ...current, supplierPhone: event.target.value.toUpperCase() }))}
                  />
                </FormField>
                <FormField id="buy-reference" label="Reference" hint="Receipt or payment reference — optional">
                  <input
                    id="buy-reference"
                    className="field"
                    value={buyDraft.reference}
                    onChange={(event) => setBuyDraft((current) => ({ ...current, reference: event.target.value.toUpperCase() }))}
                  />
                </FormField>
              </div>
              <div className="grid grid-cols-2 gap-2">
                {([
                  { id: "paid", label: "Paid", icon: CircleCheck },
                  { id: "unpaid", label: "Not paid", icon: CircleAlert },
                ] as const).map((option) => {
                  const OptionIcon = option.icon;
                  const selected = buyDraft.status === option.id;
                  return (
                    <button
                      key={option.id}
                      type="button"
                      onClick={() => setBuyDraft((current) => ({ ...current, status: option.id }))}
                      aria-pressed={selected}
                      className={cn(
                        "flex items-center justify-center gap-2 rounded-xl border px-3 py-2.5 text-sm font-semibold transition",
                        selected && option.id === "paid" && "border-success-border bg-success-soft/60 text-success",
                        selected && option.id === "unpaid" && "border-warning-border bg-warning-soft/60 text-warning",
                        !selected && "border-border bg-surface text-muted-foreground hover:text-foreground",
                      )}
                    >
                      <OptionIcon className="h-4 w-4" aria-hidden="true" />
                      {option.label}
                    </button>
                  );
                })}
              </div>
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
                  {saving ? "Saving…" : "Save purchase"}
                </PrimaryButton>
              </div>
            </form>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  );
}
