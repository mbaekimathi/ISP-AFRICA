import { ArrowDownToLine, ArrowLeft, Boxes, Landmark, ListOrdered, Package, Wallet } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { SecondaryButton } from "@/components/ui/Buttons";
import { PageHeader } from "@/components/ui/DetailGrid";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { usePageMeta } from "@/hooks/usePageMeta";
import { clientPage } from "@/lib/accounts";
import { apiRequest } from "@/lib/api";
import { useAuth } from "@/providers/AuthProvider";

type StockMovementItem = {
  id: string | null;
  category: string;
  name: string;
  description: string;
  imageDataUrl: string;
  registered: boolean;
};

type Movement = {
  id: string;
  direction: "in" | "out";
  quantity: string;
  units: string;
  supplier: string;
  supplierPhone: string;
  amount: string;
  status: string;
  reference: string;
  createdAt: string;
};

type MovementReport = {
  item: StockMovementItem;
  movements: Movement[];
  units: string;
  spent: string;
  owed: string;
};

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

export function StockMovementPage() {
  const navigate = useNavigate();
  const { user } = useAuth();
  const [searchParams] = useSearchParams();
  const itemName = (searchParams.get("item") ?? "").trim();
  const backTo = user ? clientPage(user, "/stock") : "/stock";
  usePageMeta(
    itemName ? `${itemName} — Stock — ISP CENTRIC` : "Stock movement — ISP CENTRIC",
    "Stock movement for one item.",
  );

  const [report, setReport] = useState<MovementReport | null>(null);
  const [message, setMessage] = useState("");

  useEffect(() => {
    if (!itemName) {
      setMessage("Choose a stock item first.");
      return;
    }
    apiRequest<MovementReport>(`/api/accounts/stock/movement?item=${encodeURIComponent(itemName)}`)
      .then((body) => {
        setReport(body);
        setMessage("");
      })
      .catch((error: unknown) => {
        setMessage(error instanceof Error ? error.message : "Stock movement could not be loaded.");
      });
  }, [itemName]);

  const item = report?.item ?? null;
  const movements = report?.movements ?? [];

  return (
    <div className="page-shell py-6 sm:py-8">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <PageHeader
          title={item ? item.name : itemName || "Stock movement"}
          description={item?.description || "Purchases and stock in/out for this item."}
        />
        <SecondaryButton type="button" onClick={() => navigate(backTo)}>
          <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          All stock
        </SecondaryButton>
      </div>
      {message ? (
        <p className="notice mt-4" role="alert">
          {message}
        </p>
      ) : null}

      {item ? (
        <section className="card mt-4 flex flex-col gap-4 p-5 sm:flex-row sm:items-center">
          {item.imageDataUrl ? (
            <img
              src={item.imageDataUrl}
              alt=""
              className="h-24 w-40 shrink-0 rounded-xl border border-border object-cover"
            />
          ) : (
            <span className="flex h-24 w-40 shrink-0 items-center justify-center rounded-xl border border-dashed border-border text-muted-foreground">
              <Package className="h-6 w-6" aria-hidden="true" />
            </span>
          )}
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-base font-semibold">{item.name}</h2>
              {item.category ? <StatusBadge tone="neutral">{item.category}</StatusBadge> : null}
              {!item.registered ? <StatusBadge tone="disabled">Not registered</StatusBadge> : null}
            </div>
            {item.description ? (
              <p className="mt-1 text-sm text-muted-foreground">{item.description}</p>
            ) : null}
          </div>
        </section>
      ) : null}

      <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard
          icon={<ListOrdered className="h-4 w-4" />}
          label="Movements"
          value={report ? String(movements.length) : "…"}
          hint="Stock entries recorded"
        />
        <StatCard
          icon={<Boxes className="h-4 w-4" />}
          label="Units in"
          value={report ? units(report.units) : "…"}
          hint="Total quantity bought"
        />
        <StatCard
          icon={<Wallet className="h-4 w-4" />}
          label="Spent"
          value={report ? money(report.spent) : "…"}
          hint="Paid for this item"
        />
        <StatCard
          icon={<Landmark className="h-4 w-4" />}
          label="Unpaid"
          value={report ? money(report.owed) : "…"}
          hint="Still owed on this item"
        />
      </div>

      <section className="card mt-4 overflow-hidden">
        <header className="flex flex-wrap items-center gap-2.5 border-b border-border px-5 py-4">
          <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-primary/10 text-primary">
            <ArrowDownToLine className="h-4 w-4" />
          </span>
          <h2 className="text-sm font-semibold">Stock movement</h2>
        </header>
        <div className="overflow-x-auto">
          <table className="data-table min-w-[44rem]">
            <thead>
              <tr>
                <th className="px-5 py-3 font-medium">When</th>
                <th className="px-5 py-3 font-medium">Direction</th>
                <th className="px-5 py-3 font-medium">Quantity</th>
                <th className="px-5 py-3 font-medium">Supplier</th>
                <th className="px-5 py-3 font-medium">Reference</th>
                <th className="px-5 py-3 text-right font-medium">Amount</th>
                <th className="px-5 py-3 font-medium">Status</th>
              </tr>
            </thead>
            <tbody>
              {report === null && !message ? (
                <tr>
                  <td colSpan={7} className="px-5 py-6">
                    <div className="grid gap-2.5" aria-hidden="true">
                      <div className="skeleton h-4 w-1/3" />
                      <div className="skeleton h-4 w-3/5" />
                      <div className="skeleton h-4 w-2/5" />
                    </div>
                  </td>
                </tr>
              ) : null}
              {report !== null && movements.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-5 py-10 text-center text-muted-foreground">
                    No movement yet — use Buy stock to record a purchase for this item.
                  </td>
                </tr>
              ) : null}
              {movements.map((row) => (
                <tr key={row.id}>
                  <td className="px-5 py-3 text-muted-foreground">{row.createdAt}</td>
                  <td className="px-5 py-3">
                    <StatusBadge tone={row.direction === "out" ? "due" : "active"}>
                      {row.direction === "out" ? "Out" : "In"}
                    </StatusBadge>
                  </td>
                  <td className="px-5 py-3 font-medium">{row.quantity || "—"}</td>
                  <td className="px-5 py-3">
                    {row.supplier ? <p className="font-medium">{row.supplier}</p> : <span className="text-muted-foreground">—</span>}
                    {row.supplierPhone ? <p className="text-[11px] text-muted-foreground">+{row.supplierPhone}</p> : null}
                  </td>
                  <td className="px-5 py-3 text-muted-foreground">{row.reference || "—"}</td>
                  <td className="px-5 py-3 text-right font-semibold tabular">{money(row.amount)}</td>
                  <td className="px-5 py-3">
                    {row.status === "unpaid" ? (
                      <StatusBadge tone="due">Not paid</StatusBadge>
                    ) : (
                      <StatusBadge tone="active">Paid</StatusBadge>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
