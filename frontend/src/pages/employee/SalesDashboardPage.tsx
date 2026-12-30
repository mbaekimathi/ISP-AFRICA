import * as Dialog from "@radix-ui/react-dialog";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import {
  ArrowRight,
  ArrowUpRight,
  Bell,
  Boxes,
  Building2,
  CalendarDays,
  Gauge,
  Hourglass,
  Inbox,
  Megaphone,
  MessagesSquare,
  Package,
  Router,
  Server,
  Sparkles,
  UserRound,
  Users,
  Wallet,
  Wifi,
  X,
  type LucideIcon,
} from "lucide-react";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { DetailGrid } from "@/components/ui/DetailGrid";
import { LiveLoad } from "@/components/ui/LiveLoad";
import { StatusBadge, type StatusTone } from "@/components/ui/StatusBadge";
import { usePageMeta } from "@/hooks/usePageMeta";
import { apiRequest } from "@/lib/api";
import { cn } from "@/lib/cn";
import { employeePage, type PublicEmployee } from "@/lib/employees";
import { useEmployeeAuth } from "@/providers/EmployeeAuthProvider";

const POLL_MS = 30_000;

type ServiceType = "pppoe" | "hotspot";
type BillingModel = "recurring" | "prepaid" | "voucher" | "usage";
type TimeUnit = "hours" | "days" | "weeks" | "months";
type DataUnit = "MB" | "GB";
type FairUseAction = "throttle" | "disconnect";
type PackageStatus = "draft" | "active" | "archived" | "suspended";

type CompanyPackage = {
  id: string;
  name: string;
  serviceType: ServiceType;
  linkKind?: string;
  price: string;
  billingModel: BillingModel;
  downloadMbps: number;
  uploadMbps: number;
  burstEnabled: boolean;
  burstTimeSeconds: number;
  validityAmount: number;
  validityUnit: TimeUnit;
  dataAllowanceAmount: string | null;
  dataAllowanceUnit: DataUnit | null;
  dataAllowanceAction: FairUseAction | null;
  dataThrottleDownloadMbps: number | null;
  dataThrottleUploadMbps: number | null;
  dataResetAmount: number | null;
  dataResetUnit: TimeUnit | null;
  fairUseAmount: string | null;
  fairUseUnit: DataUnit | null;
  fairUseAction: FairUseAction | null;
  fairThrottleDownloadMbps: number | null;
  fairThrottleUploadMbps: number | null;
  fairResetAmount: number | null;
  fairResetUnit: TimeUnit | null;
  simultaneousDevices: number;
  extraDevicePrice: string | null;
  extraPeriodPrice: string | null;
  graceAmount: number | null;
  graceUnit: TimeUnit | null;
  status: PackageStatus;
  clients: string[];
  appliesToAll: boolean;
  imageDataUrl: string;
};

type PackageClient = { id: string; name: string; routerCount: number };

type Advert = { id: string; name: string; category: string; website: string; imageDataUrl: string; enabled: boolean };

type FeedItem = {
  id: string;
  kind: string;
  subject: string;
  detail: string;
  at: string | null;
  open: boolean;
  read: boolean;
};

type CompanyProfile = { name: string; logoDataUrl: string } | null;

const serviceLabels: Record<ServiceType, string> = { pppoe: "PPPoE", hotspot: "Hotspot" };
const billingLabels: Record<BillingModel, string> = {
  recurring: "Recurring",
  prepaid: "Prepaid",
  voucher: "Voucher",
  usage: "Usage-based",
};

const kindMeta: Record<string, { icon: LucideIcon; chip: string; label: string }> = {
  ispRegistered: { icon: Users, chip: "bg-violet-500/10 text-violet-500", label: "New ISP" },
  mikrotikAdded: { icon: Router, chip: "bg-sky-500/10 text-sky-500", label: "MikroTik" },
  mikrotikUnreachable: { icon: Router, chip: "bg-sky-500/10 text-sky-500", label: "MikroTik" },
  paymentsFailed: { icon: Wallet, chip: "bg-emerald-500/10 text-emerald-500", label: "Billing" },
  gateway: { icon: Wallet, chip: "bg-emerald-500/10 text-emerald-500", label: "Billing" },
  communicationsFailed: { icon: MessagesSquare, chip: "bg-amber-500/10 text-amber-500", label: "Comms" },
};

const fallbackKind = { icon: Server, chip: "bg-amber-500/10 text-amber-500", label: "System" };

function partOfDay(date = new Date()) {
  const hour = date.getHours();
  if (hour < 12) return "morning";
  if (hour < 17) return "afternoon";
  return "evening";
}

function period(amount: number | null, unit: TimeUnit | null) {
  if (!amount || !unit) return "";
  return `${amount} ${amount === 1 ? unit.replace(/s$/, "") : unit}`;
}

function relativeTime(at: string | null) {
  if (!at) return "";
  const stamp = new Date(at.includes("T") ? at : at.replace(" ", "T"));
  if (Number.isNaN(stamp.getTime())) return at;
  const diff = Date.now() - stamp.getTime();
  const minutes = Math.round(diff / 60_000);
  if (minutes < 1) return "Just now";
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  if (days === 1) return "Yesterday";
  if (days < 7) return `${days}d ago`;
  return stamp.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function statusTone(status: PackageStatus): StatusTone {
  if (status === "active") return "active";
  if (status === "draft") return "due";
  return "paused";
}

function deviceLabel(item: CompanyPackage) {
  if (item.serviceType !== "hotspot") {
    return item.simultaneousDevices === 0 ? "Unlimited" : String(item.simultaneousDevices);
  }
  if (item.simultaneousDevices === 0) {
    return `Customer chooses · +KSh ${item.extraDevicePrice ?? "0"} per extra device`;
  }
  return item.simultaneousDevices > 1 ? `Up to ${item.simultaneousDevices}` : "1";
}

function packageSpecs(item: CompanyPackage, clients: PackageClient[]) {
  const chosen = item.appliesToAll ? clients : clients.filter((client) => item.clients.includes(client.id));
  const dataAction = !item.dataAllowanceAmount
    ? "No limit"
    : item.dataAllowanceAction === "disconnect"
      ? `Disconnect after ${item.dataAllowanceAmount} ${item.dataAllowanceUnit}`
      : `Throttle to ${item.dataThrottleDownloadMbps}/${item.dataThrottleUploadMbps} Mbps after ${item.dataAllowanceAmount} ${item.dataAllowanceUnit}`;
  const fairAction = !item.fairUseAmount
    ? "No threshold"
    : item.fairUseAction === "disconnect"
      ? `Disconnect after ${item.fairUseAmount} ${item.fairUseUnit}`
      : `Throttle to ${item.fairThrottleDownloadMbps}/${item.fairThrottleUploadMbps} Mbps after ${item.fairUseAmount} ${item.fairUseUnit}`;
  return [
    { label: "Service", value: serviceLabels[item.serviceType] },
    { label: "Tier", value: item.linkKind === "wholesale" ? "Business dedicated" : "Retail" },
    { label: "Billing", value: billingLabels[item.billingModel] },
    { label: "Speed", value: `${item.downloadMbps} / ${item.uploadMbps} Mbps` },
    { label: "Burst", value: item.burstEnabled ? `2× for ~${item.burstTimeSeconds}s` : "Off" },
    { label: "Validity", value: period(item.validityAmount, item.validityUnit) || "—" },
    { label: "Grace", value: item.graceAmount ? period(item.graceAmount, item.graceUnit) : "None" },
    { label: "Devices", value: deviceLabel(item) },
    {
      label: "Data",
      value: item.dataResetAmount ? `${dataAction}. Resets after ${period(item.dataResetAmount, item.dataResetUnit)}` : dataAction,
    },
    {
      label: "Fair use",
      value: item.fairResetAmount ? `${fairAction}. Resets after ${period(item.fairResetAmount, item.fairResetUnit)}` : fairAction,
    },
    { label: "Availability", value: chosen.length ? chosen.map((client) => client.name).join(", ") : "All approved ISP clients" },
  ];
}

function hostOf(website: string) {
  try {
    return new URL(website).hostname.replace(/^www\./, "");
  } catch {
    return website;
  }
}

function SectionTitle({
  title,
  description,
  action,
}: {
  title: string;
  description?: string;
  action?: { label: string; to: string };
}) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-3">
      <div>
        <h2 className="text-base font-semibold tracking-tight sm:text-lg">{title}</h2>
        {description ? <p className="mt-0.5 text-sm text-muted-foreground">{description}</p> : null}
      </div>
      {action ? (
        <Link
          to={action.to}
          className="group inline-flex items-center gap-1.5 text-sm font-semibold text-primary transition-colors hover:text-primary-hover"
        >
          {action.label}
          <ArrowRight className="h-4 w-4 transition-transform duration-fast ease-out group-hover:translate-x-0.5" aria-hidden="true" />
        </Link>
      ) : null}
    </div>
  );
}

function StatTile({
  to,
  icon: Icon,
  tint,
  value,
  label,
  hint,
}: {
  to: string;
  icon: LucideIcon;
  tint: string;
  value: string;
  label: string;
  hint: string;
}) {
  return (
    <Link
      to={to}
      className="group card relative overflow-hidden p-4 transition duration-fast ease-out hover:-translate-y-0.5 hover:border-primary/30 hover:shadow-lift sm:p-5"
    >
      <span
        className="pointer-events-none absolute -right-6 -top-8 h-24 w-24 rounded-full bg-primary/[0.07] blur-2xl transition-colors duration-fast group-hover:bg-primary/[0.12]"
        aria-hidden="true"
      />
      <div className="flex items-start justify-between gap-2">
        <span className={cn("flex h-10 w-10 items-center justify-center rounded-xl", tint)} aria-hidden="true">
          <Icon className="h-5 w-5" />
        </span>
        <ArrowUpRight
          className="h-4 w-4 text-muted-foreground/50 opacity-0 transition duration-fast ease-out group-hover:text-primary group-hover:opacity-100"
          aria-hidden="true"
        />
      </div>
      <p className="mt-3 text-2xl font-semibold tabular tracking-tight sm:text-3xl">{value}</p>
      <p className="mt-0.5 text-caption font-semibold uppercase tracking-[0.1em] text-muted-foreground">{label}</p>
      <p className="mt-1 truncate text-xs text-muted-foreground">{hint}</p>
    </Link>
  );
}

function ToolTile({
  to,
  icon: Icon,
  tint,
  title,
  description,
}: {
  to: string;
  icon: LucideIcon;
  tint: string;
  title: string;
  description: string;
}) {
  return (
    <Link
      to={to}
      className="group card flex items-center gap-4 p-4 transition duration-fast ease-out hover:-translate-y-0.5 hover:border-primary/30 hover:shadow-lift"
    >
      <span className={cn("flex h-11 w-11 shrink-0 items-center justify-center rounded-xl", tint)} aria-hidden="true">
        <Icon className="h-5 w-5" />
      </span>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm font-semibold">{title}</span>
        <span className="mt-0.5 block truncate text-xs text-muted-foreground">{description}</span>
      </span>
      <ArrowUpRight
        className="h-4 w-4 shrink-0 text-muted-foreground/50 transition duration-fast ease-out group-hover:-translate-y-0.5 group-hover:translate-x-0.5 group-hover:text-primary"
        aria-hidden="true"
      />
    </Link>
  );
}

function PackageCard({ item, onOpen }: { item: CompanyPackage; onOpen: () => void }) {
  return (
    <button
      type="button"
      onClick={onOpen}
      className="group card overflow-hidden text-left transition duration-fast ease-out hover:-translate-y-1 hover:border-primary/30 hover:shadow-lift focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      {item.imageDataUrl ? (
        <img src={item.imageDataUrl} alt="" className="h-28 w-full object-cover" loading="lazy" />
      ) : (
        <div
          className="relative flex h-28 w-full items-center justify-center overflow-hidden bg-gradient-to-br from-primary/20 via-surface-muted to-accent/15"
          aria-hidden="true"
        >
          <Package className="h-8 w-8 text-primary/60" />
        </div>
      )}
      <div className="grid gap-2.5 p-4">
        <div className="flex items-center justify-between gap-2">
          <span className="rounded-full border border-border bg-surface-muted px-2 py-0.5 text-[0.62rem] font-semibold uppercase tracking-[0.1em] text-muted-foreground">
            {serviceLabels[item.serviceType]}
          </span>
          <StatusBadge tone={statusTone(item.status)}>{item.status}</StatusBadge>
        </div>
        <h3 className="truncate text-sm font-semibold">{item.name}</h3>
        <p className="text-lg font-semibold tabular tracking-tight text-primary">
          KSh {item.price}
          <span className="ml-1.5 text-xs font-medium text-muted-foreground">{billingLabels[item.billingModel]}</span>
        </p>
        <div className="flex items-center gap-3 text-xs text-muted-foreground">
          <span className="inline-flex items-center gap-1">
            <Gauge className="h-3.5 w-3.5 text-accent" aria-hidden="true" />
            {item.downloadMbps}/{item.uploadMbps} Mbps
          </span>
          <span className="inline-flex items-center gap-1">
            <CalendarDays className="h-3.5 w-3.5 text-accent" aria-hidden="true" />
            {period(item.validityAmount, item.validityUnit) || "—"}
          </span>
        </div>
      </div>
    </button>
  );
}

function PackageDialog({
  item,
  open,
  clients,
  catalogTo,
  onClose,
}: {
  item: CompanyPackage | null;
  open: boolean;
  clients: PackageClient[];
  catalogTo: string;
  onClose: () => void;
}) {
  return (
    <Dialog.Root open={open} onOpenChange={(next) => { if (!next) onClose(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="dialog-overlay" />
        <Dialog.Content className="dialog-content dialog-sheet" aria-describedby={undefined}>
          {item ? (
            <>
              <div className="relative">
                {item.imageDataUrl ? (
                  <img src={item.imageDataUrl} alt="" className="h-36 w-full object-cover sm:h-44" />
                ) : (
                  <div
                    className="flex h-36 w-full items-center justify-center bg-gradient-to-br from-primary/25 via-surface-muted to-accent/20 sm:h-44"
                    aria-hidden="true"
                  >
                    <Package className="h-10 w-10 text-primary/60" />
                  </div>
                )}
                <div
                  className="absolute inset-0 bg-gradient-to-t from-surface-raised via-surface-raised/40 to-transparent"
                  aria-hidden="true"
                />
                <Dialog.Close
                  className="absolute right-3 top-3 inline-flex h-9 w-9 items-center justify-center rounded-full border border-border/60 bg-surface/80 text-foreground backdrop-blur transition duration-fast ease-out hover:bg-surface"
                  aria-label="Close"
                >
                  <X className="h-4 w-4" aria-hidden="true" />
                </Dialog.Close>
                <div className="absolute inset-x-0 bottom-0 flex flex-wrap items-end justify-between gap-2 px-5 pb-3 sm:px-6">
                  <div className="min-w-0">
                    <Dialog.Title className="truncate text-lg font-semibold tracking-tight sm:text-xl">
                      {item.name}
                    </Dialog.Title>
                    <p className="text-xs text-muted-foreground">
                      {serviceLabels[item.serviceType]} · {item.linkKind === "wholesale" ? "Business dedicated" : "Retail"}
                    </p>
                  </div>
                  <StatusBadge tone={statusTone(item.status)}>{item.status}</StatusBadge>
                </div>
              </div>
              <div className="grid gap-4 overflow-y-auto p-5 sm:p-6">
                <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-primary/25 bg-primary/[0.06] px-4 py-3">
                  <div>
                    <p className="text-caption font-semibold uppercase tracking-[0.12em] text-muted-foreground">Catalog price</p>
                    <p className="mt-0.5 text-2xl font-semibold tabular tracking-tight text-primary">KSh {item.price}</p>
                  </div>
                  <div className="text-right text-xs text-muted-foreground">
                    <p>{billingLabels[item.billingModel]}</p>
                    <p className="mt-0.5">{period(item.validityAmount, item.validityUnit) || "—"} validity</p>
                  </div>
                </div>
                <DetailGrid items={packageSpecs(item, clients)} />
                <div className="flex flex-wrap justify-end gap-2">
                  <Dialog.Close asChild>
                    <SecondaryButton type="button">Close</SecondaryButton>
                  </Dialog.Close>
                  <PrimaryButton to={catalogTo}>Open catalog</PrimaryButton>
                </div>
              </div>
            </>
          ) : null}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function AlertRow({ item }: { item: FeedItem }) {
  const meta = kindMeta[item.kind] ?? fallbackKind;
  const Icon = meta.icon;
  return (
    <li
      className={cn(
        "relative flex items-start gap-3 px-4 py-3 transition-colors duration-fast ease-out hover:bg-surface-muted/50 sm:px-5",
        !item.read && "bg-primary/[0.04]",
      )}
    >
      {!item.read ? <span className="absolute inset-y-0 left-0 w-[3px] bg-primary" aria-hidden="true" /> : null}
      <span className={cn("mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-xl", meta.chip)} aria-hidden="true">
        <Icon className="h-4 w-4" />
      </span>
      <span className="min-w-0 flex-1">
        <span className="flex items-center gap-2">
          <span className={cn("truncate text-sm", item.read ? "font-medium" : "font-semibold")}>{item.subject}</span>
          {!item.read ? <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-primary" aria-hidden="true" /> : null}
        </span>
        {item.detail ? <span className="mt-0.5 block truncate text-xs text-muted-foreground">{item.detail}</span> : null}
      </span>
      <span className="flex shrink-0 flex-col items-end gap-1">
        <span className="hidden rounded-full border border-border bg-surface-muted px-2 py-0.5 text-[0.6rem] font-semibold uppercase tracking-[0.08em] text-muted-foreground sm:inline-flex">
          {meta.label}
        </span>
        {item.at ? <time className="text-[0.68rem] tabular text-muted-foreground">{relativeTime(item.at)}</time> : null}
      </span>
    </li>
  );
}

function PendingNotice({ employee }: { employee: PublicEmployee }) {
  const waitingForRole = employee.status === "approved" && !employee.role;
  return (
    <div className="page-shell py-10">
      <div className="card relative mx-auto max-w-xl overflow-hidden p-8 text-center">
        <span className="pointer-events-none absolute -top-20 left-1/2 h-48 w-72 -translate-x-1/2 rounded-full bg-primary/15 blur-3xl" aria-hidden="true" />
        <span className="relative mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-warning/10 text-warning" aria-hidden="true">
          <Hourglass className="h-6 w-6" />
        </span>
        <h1 className="relative mt-4 text-xl font-semibold tracking-tight">
          {waitingForRole ? "Waiting for a role" : "Waiting for approval"}
        </h1>
        <p className="relative mt-2 text-sm leading-6 text-muted-foreground">
          {waitingForRole
            ? "This account is approved. The sales workspace opens after a role is allocated."
            : "Sign-in works. The sales workspace opens once this registration is approved."}
        </p>
        <div className="relative mt-5 flex items-center justify-center gap-2">
          <img src={employee.photoDataUrl} alt="" className="h-9 w-9 rounded-full border border-border object-cover" />
          <p className="text-sm font-medium">
            {employee.firstName} {employee.lastName}
          </p>
          <StatusBadge tone={waitingForRole ? "active" : "due"}>{waitingForRole ? "Approved" : "Pending"}</StatusBadge>
        </div>
      </div>
    </div>
  );
}

export function SalesDashboardPage() {
  const { employee, ready } = useEmployeeAuth();
  usePageMeta("Sales dashboard — ISP CENTRIC", "Sales workspace for the signed-in agent.");
  const [packages, setPackages] = useState<CompanyPackage[]>([]);
  const [clients, setClients] = useState<PackageClient[]>([]);
  const [adverts, setAdverts] = useState<Advert[]>([]);
  const [feed, setFeed] = useState<FeedItem[]>([]);
  const [company, setCompany] = useState<CompanyProfile>(null);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState("");
  const [spotlight, setSpotlight] = useState<CompanyPackage | null>(null);
  const [sheetOpen, setSheetOpen] = useState(false);

  const load = useCallback(async () => {
    const [packageBody, advertBody, feedBody, profileBody] = await Promise.all([
      apiRequest<{ packages: CompanyPackage[]; clients: PackageClient[] }>("/api/employee/company/packages"),
      apiRequest<{ adverts: Advert[] }>("/api/employee/company/adverts"),
      apiRequest<{ notifications: FeedItem[] }>("/api/employee/company/notifications/feed"),
      apiRequest<{ company: CompanyProfile }>("/api/employee/company/profile"),
    ]);
    return { packageBody, advertBody, feedBody, profileBody };
  }, []);

  useEffect(() => {
    if (!employee || employee.status !== "approved") return;
    let stopped = false;
    const refresh = (silent: boolean) => {
      load()
        .then(({ packageBody, advertBody, feedBody, profileBody }) => {
          if (stopped) return;
          setPackages(packageBody.packages);
          setClients(packageBody.clients);
          setAdverts(advertBody.adverts);
          setFeed(feedBody.notifications);
          setCompany(profileBody.company);
          setError("");
          setLoaded(true);
        })
        .catch((cause: unknown) => {
          if (stopped || silent) return;
          setLoaded(true);
          setError(cause instanceof Error ? cause.message : "The sales workspace could not be loaded.");
        });
    };
    refresh(false);
    const timer = window.setInterval(() => refresh(true), POLL_MS);
    return () => {
      stopped = true;
      window.clearInterval(timer);
    };
  }, [employee, load]);

  const activePackages = useMemo(() => packages.filter((item) => item.status === "active"), [packages]);
  const liveAdverts = useMemo(() => adverts.filter((advert) => advert.enabled), [adverts]);
  const unread = useMemo(() => feed.filter((item) => !item.read).length, [feed]);
  const latestAlerts = useMemo(() => feed.slice(0, 5), [feed]);

  if (!ready) {
    return <LiveLoad label="Loading sales workspace" />;
  }

  if (!employee) {
    return <LiveLoad label="Loading sales workspace" />;
  }

  if (employee.status !== "approved" || !employee.role) {
    return <PendingNotice employee={employee} />;
  }

  const today = new Date().toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" });
  const catalogTo = employeePage(employee, "/company-settings/packages");
  const advertsTo = employeePage(employee, "/company-settings/adverts");
  const notifyTo = employeePage(employee, "/company-settings/notifications");

  const tools: { to: string; icon: LucideIcon; tint: string; title: string; description: string }[] = [
    {
      to: catalogTo,
      icon: Boxes,
      tint: "bg-primary/10 text-primary",
      title: "Product catalog",
      description: "Company packages and what each ISP sells.",
    },
    {
      to: advertsTo,
      icon: Megaphone,
      tint: "bg-violet-500/10 text-violet-500",
      title: "Campaigns & adverts",
      description: "Partner adverts running on client portals.",
    },
    {
      to: employeePage(employee, "/company-settings/communications"),
      icon: MessagesSquare,
      tint: "bg-sky-500/10 text-sky-500",
      title: "Communications",
      description: "SMS, WhatsApp and email channel status.",
    },
    {
      to: employeePage(employee, "/company-settings/payments"),
      icon: Wallet,
      tint: "bg-emerald-500/10 text-emerald-500",
      title: "Payments",
      description: "How the company collects from ISPs.",
    },
    {
      to: notifyTo,
      icon: Bell,
      tint: "bg-amber-500/10 text-amber-500",
      title: "Notifications",
      description: unread > 0 ? `${unread} unread alert${unread === 1 ? "" : "s"} waiting.` : "Company alerts and events.",
    },
    {
      to: employeePage(employee, "/account"),
      icon: UserRound,
      tint: "bg-rose-500/10 text-rose-500",
      title: "My account",
      description: "Profile, sign-in code and password.",
    },
  ];

  return (
    <div className="page-shell grid gap-8 py-8">
      {/* Hero */}
      <section className="card relative overflow-hidden">
        <div className="pointer-events-none absolute inset-0 bg-gradient-glow" aria-hidden="true" />
        <span className="pointer-events-none absolute -right-20 -top-28 h-72 w-72 rounded-full bg-primary/[0.14] blur-3xl" aria-hidden="true" />
        <span className="pointer-events-none absolute -bottom-28 -left-16 h-64 w-64 rounded-full bg-accent/[0.12] blur-3xl" aria-hidden="true" />
        <div className="relative flex flex-col gap-6 p-6 sm:p-8 lg:flex-row lg:items-center lg:justify-between">
          <div className="min-w-0">
            <p className="inline-flex items-center gap-1.5 rounded-full border border-primary/30 bg-primary/10 px-3 py-1 text-[0.65rem] font-semibold uppercase tracking-[0.14em] text-primary">
              <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
              Sales workspace
            </p>
            <h1 className="mt-4 text-h2 tracking-tight sm:text-h1">
              Good {partOfDay()}, {employee.firstName}
            </h1>
            <p className="mt-2 max-w-xl text-sm leading-6 text-muted-foreground sm:text-[0.95rem]">
              {today}. Everything {company?.name || "the company"} sells and every signal worth your
              attention — catalog, campaigns, and alerts in one place.
            </p>
            <div className="mt-5 flex flex-wrap items-center gap-3">
              <PrimaryButton to={catalogTo}>
                <Boxes className="h-4 w-4" aria-hidden="true" />
                Browse the catalog
              </PrimaryButton>
              <SecondaryButton to={notifyTo}>
                <Bell className="h-4 w-4" aria-hidden="true" />
                Alerts
                {unread > 0 ? (
                  <span className="ml-0.5 inline-flex min-h-5 min-w-5 items-center justify-center rounded-full bg-primary px-1.5 text-[0.65rem] font-bold tabular text-primary-foreground">
                    {unread > 99 ? "99+" : unread}
                  </span>
                ) : null}
              </SecondaryButton>
            </div>
          </div>
          <div className="flex items-center gap-4 lg:flex-col lg:items-end lg:text-right">
            <div className="relative shrink-0">
              <span className="absolute -inset-1.5 rounded-full bg-gradient-to-br from-primary/50 to-accent/50 blur-md" aria-hidden="true" />
              <img
                src={employee.photoDataUrl}
                alt=""
                className="relative h-16 w-16 rounded-full border-2 border-surface object-cover shadow-md sm:h-20 sm:w-20"
              />
            </div>
            <div>
              <p className="text-sm font-semibold">
                {employee.firstName} {employee.lastName}
              </p>
              <p className="mt-0.5 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground lg:justify-end">
                <span>Sales agent</span>
                {employee.employeeCode ? <span className="font-mono">· {employee.employeeCode}</span> : null}
              </p>
            </div>
          </div>
        </div>
      </section>

      {error ? (
        <p className="notice" role="alert">
          {error}
        </p>
      ) : null}

      {/* KPI tiles */}
      <section aria-label="Key numbers">
        <div className="grid grid-cols-2 gap-3 sm:gap-4 lg:grid-cols-4">
          {!loaded ? (
            [0, 1, 2, 3].map((index) => (
              <div key={index} className="card p-4 sm:p-5" aria-hidden="true">
                <div className="skeleton h-10 w-10 rounded-xl" />
                <div className="skeleton mt-3 h-7 w-16" />
                <div className="skeleton mt-2 h-3 w-24" />
              </div>
            ))
          ) : (
            <>
              <StatTile
                to={catalogTo}
                icon={Boxes}
                tint="bg-primary/10 text-primary"
                value={String(activePackages.length)}
                label="Live packages"
                hint={`${packages.length} on the catalog`}
              />
              <StatTile
                to={advertsTo}
                icon={Megaphone}
                tint="bg-violet-500/10 text-violet-500"
                value={String(liveAdverts.length)}
                label="Adverts live"
                hint={`${adverts.length} partner${adverts.length === 1 ? "" : "s"} registered`}
              />
              <StatTile
                to={employeePage(employee, "/company-settings/profile")}
                icon={Building2}
                tint="bg-sky-500/10 text-sky-500"
                value={String(clients.length)}
                label="ISP clients"
                hint="Accounts you can sell into"
              />
              <StatTile
                to={notifyTo}
                icon={Bell}
                tint="bg-amber-500/10 text-amber-500"
                value={String(unread)}
                label="Unread alerts"
                hint={unread > 0 ? "Worth a look" : "All caught up"}
              />
            </>
          )}
        </div>
      </section>

      {/* Toolkit */}
      <section aria-labelledby="sales-toolkit" className="grid gap-4">
        <SectionTitle title="Your toolkit" description="Jump straight into the part of the console you need." />
        <div className="grid gap-3 sm:grid-cols-2 sm:gap-4 xl:grid-cols-3">
          {tools.map((tool) => (
            <ToolTile key={tool.title} {...tool} />
          ))}
        </div>
      </section>

      {/* Catalog spotlight */}
      <section aria-labelledby="catalog-spotlight" className="grid gap-4">
        <SectionTitle
          title="Catalog spotlight"
          description="The packages currently live for ISP clients."
          action={{ label: `View all ${packages.length}`, to: catalogTo }}
        />
        {!loaded ? (
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4" aria-hidden="true">
            {[0, 1, 2, 3].map((index) => (
              <div key={index} className="card overflow-hidden">
                <div className="skeleton h-28 w-full rounded-none" />
                <div className="grid gap-2 p-4">
                  <div className="skeleton h-3 w-20" />
                  <div className="skeleton h-4 w-3/4" />
                  <div className="skeleton h-5 w-1/2" />
                </div>
              </div>
            ))}
          </div>
        ) : activePackages.length === 0 ? (
          <div className="panel flex items-center gap-3 p-5 text-sm text-muted-foreground">
            <Inbox className="h-4 w-4 shrink-0" aria-hidden="true" />
            No packages are live yet — the catalog is where new offers are registered.
          </div>
        ) : (
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            {activePackages.slice(0, 4).map((item) => (
              <PackageCard
                key={item.id}
                item={item}
                onOpen={() => {
                  setSpotlight(item);
                  setSheetOpen(true);
                }}
              />
            ))}
          </div>
        )}
      </section>

      <div className="grid gap-8 xl:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
        {/* Live adverts */}
        <section aria-labelledby="live-adverts" className="grid content-start gap-4">
          <SectionTitle
            title="Campaigns on air"
            description="Partner adverts enabled on client portals."
            action={{ label: "Manage adverts", to: advertsTo }}
          />
          {!loaded ? (
            <div className="flex gap-4 overflow-hidden" aria-hidden="true">
              {[0, 1, 2].map((index) => (
                <div key={index} className="card w-60 shrink-0 overflow-hidden">
                  <div className="skeleton h-28 w-full rounded-none" />
                  <div className="grid gap-2 p-4">
                    <div className="skeleton h-4 w-2/3" />
                    <div className="skeleton h-3 w-1/2" />
                  </div>
                </div>
              ))}
            </div>
          ) : liveAdverts.length === 0 ? (
            <div className="panel flex items-center gap-3 p-5 text-sm text-muted-foreground">
              <Megaphone className="h-4 w-4 shrink-0" aria-hidden="true" />
              No partner adverts are live right now.
            </div>
          ) : (
            <div className="-mx-1 flex snap-x gap-4 overflow-x-auto px-1 pb-2">
              {liveAdverts.map((advert) => (
                <a
                  key={advert.id}
                  href={advert.website}
                  target="_blank"
                  rel="noreferrer"
                  className="group card w-60 shrink-0 snap-start overflow-hidden transition duration-fast ease-out hover:-translate-y-0.5 hover:border-primary/30 hover:shadow-lift"
                >
                  {advert.imageDataUrl ? (
                    <img src={advert.imageDataUrl} alt="" className="h-28 w-full object-cover" loading="lazy" />
                  ) : (
                    <div className="flex h-28 w-full items-center justify-center bg-gradient-to-br from-violet-500/15 via-surface-muted to-primary/10" aria-hidden="true">
                      <Megaphone className="h-7 w-7 text-violet-500/60" />
                    </div>
                  )}
                  <div className="flex items-center justify-between gap-2 p-3.5">
                    <div className="min-w-0">
                      {advert.category ? (
                        <p className="truncate text-[0.6rem] font-bold uppercase tracking-[0.12em] text-muted-foreground/80">
                          {advert.category}
                        </p>
                      ) : null}
                      <p className="truncate text-sm font-semibold">{advert.name}</p>
                      <p className="mt-0.5 inline-flex items-center gap-1 truncate text-xs text-muted-foreground">
                        <Wifi className="h-3 w-3 shrink-0" aria-hidden="true" />
                        {hostOf(advert.website)}
                      </p>
                    </div>
                    <ArrowUpRight
                      className="h-4 w-4 shrink-0 text-muted-foreground/50 transition duration-fast ease-out group-hover:-translate-y-0.5 group-hover:translate-x-0.5 group-hover:text-primary"
                      aria-hidden="true"
                    />
                  </div>
                </a>
              ))}
            </div>
          )}
        </section>

        {/* Latest alerts */}
        <section aria-labelledby="latest-alerts" className="grid content-start gap-4">
          <SectionTitle
            title="Latest alerts"
            description="Company events worth knowing about."
            action={{ label: "Open notifications", to: notifyTo }}
          />
          {!loaded ? (
            <div className="panel divide-y divide-border overflow-hidden" aria-hidden="true">
              {[0, 1, 2, 3].map((index) => (
                <div key={index} className="flex items-center gap-3 px-4 py-3.5 sm:px-5">
                  <div className="skeleton h-9 w-9 rounded-xl" />
                  <div className="grid flex-1 gap-2">
                    <div className="skeleton h-3.5 w-1/2" />
                    <div className="skeleton h-3 w-3/4" />
                  </div>
                </div>
              ))}
            </div>
          ) : latestAlerts.length === 0 ? (
            <div className="panel flex items-center gap-3 p-5 text-sm text-muted-foreground">
              <Bell className="h-4 w-4 shrink-0" aria-hidden="true" />
              Nothing yet — new signups, router events and billing alerts land here.
            </div>
          ) : (
            <ul className="panel divide-y divide-border/70 overflow-hidden">
              {latestAlerts.map((item) => (
                <AlertRow key={item.id} item={item} />
              ))}
            </ul>
          )}
        </section>
      </div>

      <PackageDialog
        item={spotlight}
        open={sheetOpen}
        clients={clients}
        catalogTo={catalogTo}
        onClose={() => setSheetOpen(false)}
      />
    </div>
  );
}
