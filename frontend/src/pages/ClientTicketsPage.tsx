import * as Dialog from "@radix-ui/react-dialog";
import {
  BadgeCheck,
  CalendarDays,
  CheckCircle2,
  CirclePlus,
  CircleX,
  Clock3,
  Eye,
  FileSpreadsheet,
  FileText,
  Inbox,
  MapPin,
  Pencil,
  Phone,
  Router,
  Undo2,
  UserPlus,
  UserRoundCheck,
  UserRoundPlus,
  Wrench,
} from "lucide-react";
import type { CSSProperties, FormEvent, ReactNode } from "react";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { DetailGrid } from "@/components/ui/DetailGrid";
import { DialogHeader, FormSection } from "@/components/ui/DialogHeader";
import { EmptyState } from "@/components/ui/EmptyState";
import { FormField } from "@/components/ui/FormField";
import { PeriodCalendar, type PeriodMode } from "@/components/ui/PeriodCalendar";
import { StatusBadge, type StatusTone } from "@/components/ui/StatusBadge";
import { CustomerCareMobileNav, SalesMobileNav, TechnicianMobileNav } from "@/components/staff/TechnicianNav";
import { usePageMeta } from "@/hooks/usePageMeta";
import { clientPage } from "@/lib/accounts";
import { apiRequest } from "@/lib/api";
import { cn } from "@/lib/cn";
import { useAuth } from "@/providers/AuthProvider";

const alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz0123456789";

function generatePassword() {
  const bytes = new Uint32Array(10);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (value) => alphabet[value % alphabet.length]).join("");
}

type RouterOption = { id: string; name: string; tunnelStatus: string };
type PackageOption = { id: string; name: string; price: string; downloadMbps: number; uploadMbps: number; cycleDays?: number };

type Ticket = {
  id: string;
  firstName: string;
  lastName: string;
  phone: string;
  email: string;
  buildingName: string;
  houseNumber: string;
  packageName: string;
  routerId: string | null;
  packageId: string | null;
  serial: string;
  pppoeUsername: string;
  pppoePassword: string;
  wifiName: string;
  wifiPassword: string;
  status: string;
  assignedTo: string | null;
  onboardedBy: string | null;
  kind: string;
  faultClient: string;
  faultClientId: string | null;
  faultDetails: string;
  scheduledDate: string;
  returnReason: string;
  closeReason: string;
  pendingApproval: boolean;
  createdAt: string;
};

type TicketDraft = {
  firstName: string;
  lastName: string;
  phone: string;
  email: string;
  buildingName: string;
  houseNumber: string;
  packageName: string;
  pppoeUsername: string;
  pppoePassword: string;
};

type ServiceDraft = {
  routerId: string;
  packageId: string;
  serial: string;
  pppoeUsername: string;
  pppoePassword: string;
  wifiName: string;
  wifiPassword: string;
};

const emptyTicket: TicketDraft = {
  firstName: "",
  lastName: "",
  phone: "",
  email: "",
  buildingName: "",
  houseNumber: "",
  packageName: "",
  pppoeUsername: "",
  pppoePassword: "",
};
const emptyService: ServiceDraft = {
  routerId: "",
  packageId: "",
  serial: "",
  pppoeUsername: "",
  pppoePassword: "",
  wifiName: "",
  wifiPassword: "",
};
const emptyFaultClient = {
  firstName: "",
  lastName: "",
  phone: "",
  buildingName: "",
  houseNumber: "",
};

type EditDraft = {
  firstName: string;
  lastName: string;
  phone: string;
  email: string;
  buildingName: string;
  houseNumber: string;
  packageName: string;
  scheduledDate: string;
  faultClientId: string;
  faultDetails: string;
  routerId: string;
  packageId: string;
  serial: string;
  pppoeUsername: string;
  pppoePassword: string;
  wifiName: string;
  wifiPassword: string;
};

const emptyEdit: EditDraft = {
  firstName: "",
  lastName: "",
  phone: "",
  email: "",
  buildingName: "",
  houseNumber: "",
  packageName: "",
  scheduledDate: "",
  faultClientId: "",
  faultDetails: "",
  routerId: "",
  packageId: "",
  serial: "",
  pppoeUsername: "",
  pppoePassword: "",
  wifiName: "",
  wifiPassword: "",
};

type FaultClientOption = {
  id: string;
  label: string;
  phone: string;
  location: string;
  packageName: string;
  speed: string;
  routerName: string;
  routerStatus: string;
};

const CLIENT_STATE_META: Record<string, { rank: number; label: string; tone: StatusTone }> = {
  not_surfing: { rank: 0, label: "Not surfing", tone: "offline" },
  pending_activation: { rank: 0, label: "Pending activation", tone: "pending" },
  disconnected: { rank: 1, label: "Disconnected", tone: "error" },
  disconnecting: { rank: 1, label: "Disconnecting", tone: "error" },
  suspended: { rank: 1, label: "Suspended", tone: "suspended" },
  suspended_online: { rank: 1, label: "Suspended", tone: "suspended" },
  expired: { rank: 2, label: "Expired", tone: "expired" },
  expired_online: { rank: 2, label: "Expired", tone: "expired" },
  surfing: { rank: 3, label: "Surfing", tone: "online" },
};

function clientStateMeta(status: string) {
  return CLIENT_STATE_META[status] ?? { rank: 4, label: "Unknown", tone: "neutral" as StatusTone };
}

const pad2 = (n: number) => String(n).padStart(2, "0");
const isoOf = (d: Date) => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
const parseIso = (value: string) => new Date(`${value}T00:00:00`);

function todayStamp() {
  return isoOf(new Date());
}

const SHORT_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const MONTHS = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];
const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

function formatDate(value: string) {
  const [y, m, d] = value.split("-").map(Number);
  return `${d} ${SHORT_MONTHS[(m || 1) - 1]} ${y}`;
}

function formatDay(value: string) {
  const parsed = parseIso(value);
  return `${WEEKDAYS[parsed.getDay()]} ${formatDate(value)}`;
}

function rangeForMode(mode: PeriodMode, anchorIso: string) {
  const anchor = parseIso(anchorIso);
  if (mode === "day") return { from: anchorIso, to: anchorIso };
  if (mode === "period") {
    const start = new Date(anchor);
    start.setDate(start.getDate() - 6);
    return { from: isoOf(start), to: isoOf(anchor) };
  }
  if (mode === "month") {
    const last = new Date(anchor.getFullYear(), anchor.getMonth() + 1, 0).getDate();
    return {
      from: `${anchor.getFullYear()}-${pad2(anchor.getMonth() + 1)}-01`,
      to: `${anchor.getFullYear()}-${pad2(anchor.getMonth() + 1)}-${pad2(last)}`,
    };
  }
  return { from: `${anchor.getFullYear()}-01-01`, to: `${anchor.getFullYear()}-12-31` };
}

function rangeLabel(mode: PeriodMode, from: string, to: string) {
  if (mode === "day") return formatDay(from);
  if (mode === "period") return `${formatDate(from)} – ${formatDate(to)}`;
  if (mode === "month") {
    const anchor = parseIso(from);
    return `${MONTHS[anchor.getMonth()]} ${anchor.getFullYear()}`;
  }
  return from.slice(0, 4);
}

const PERIOD_MODES: { value: PeriodMode; label: string }[] = [
  { value: "day", label: "Day" },
  { value: "period", label: "Period" },
  { value: "month", label: "Month" },
  { value: "year", label: "Year" },
];

const tabs = [
  { id: "new", label: "New tickets", status: "new", icon: Inbox, tile: "icon-tile-warning" },
  { id: "onboarding", label: "Onboarding", status: "onboarding", icon: Wrench, tile: "icon-tile-info" },
  { id: "pending", label: "Pending activation", status: "pending_activation", icon: Clock3, tile: "icon-tile-primary" },
  { id: "completed", label: "Completed", status: "completed", icon: CheckCircle2, tile: "icon-tile-success" },
] as const;

type Tab = (typeof tabs)[number]["id"];

function badgeTone(status: string): "active" | "pending" | "due" | "error" {
  return status === "completed" ? "active" : status === "cancelled" ? "error" : status === "onboarding" ? "pending" : "due";
}

function badgeLabel(status: string) {
  return status === "new"
    ? "New"
    : status === "onboarding"
      ? "Onboarding"
      : status === "pending_activation"
        ? "Pending activation"
        : status === "cancelled"
          ? "Cancelled"
          : "Completed";
}

function ticketName(row: Ticket) {
  return row.kind === "fault" ? row.faultClient : `${row.firstName} ${row.lastName}`;
}

function ticketInitials(row: Ticket) {
  return (
    ticketName(row)
      .split(/\s+/)
      .map((part) => part[0] ?? "")
      .join("")
      .slice(0, 2)
      .toUpperCase() || "?"
  );
}

function hasTicketAction(overview: boolean, row: Ticket) {
  return overview
    ? row.status === "new" || row.status === "onboarding" || row.status === "pending_activation"
    : row.status === "new" || row.status === "onboarding";
}

function canEditTicket(overview: boolean, staffId: string | null, row: Ticket) {
  if (row.status === "completed" || row.status === "cancelled") return false;
  if (overview) return true;
  return Boolean(staffId && (row.assignedTo === staffId || row.onboardedBy === staffId));
}

export function ClientTicketsPage({ kind }: { kind?: "fault" }) {
  const faultOnly = kind === "fault";
  usePageMeta(
    faultOnly ? "Faulty tickets — ISP CENTRIC" : "Tickets — ISP CENTRIC",
    "Pick up and onboard client tickets.",
  );
  const [searchParams, setSearchParams] = useSearchParams();
  const tab = (tabs.some((item) => item.id === searchParams.get("tab")) ? searchParams.get("tab") : "new") as Tab;
  const [rows, setRows] = useState<Ticket[] | null>(null);
  const [listError, setListError] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const [formOpen, setFormOpen] = useState(false);
  const wantsAdd = searchParams.get("add") === "1";
  const ticketOpen = formOpen || wantsAdd;
  const closeTicketForm = () => {
    setFormOpen(false);
    if (wantsAdd) {
      const next = new URLSearchParams(searchParams);
      next.delete("add");
      setSearchParams(next, { replace: true });
    }
  };
  const [ticket, setTicket] = useState<TicketDraft>({ ...emptyTicket, pppoePassword: generatePassword() });
  const [ticketKind, setTicketKind] = useState<"onboarding" | "fault">(faultOnly ? "fault" : "onboarding");
  const [faultClientId, setFaultClientId] = useState("");
  const [faultDetails, setFaultDetails] = useState("");
  const [faultMode, setFaultMode] = useState<"existing" | "new">("existing");
  const [faultNew, setFaultNew] = useState(emptyFaultClient);
  const [faultDate, setFaultDate] = useState(todayStamp);
  const [subscribers, setSubscribers] = useState<FaultClientOption[]>([]);
  const [faultQuery, setFaultQuery] = useState("");
  const [faultFocus, setFaultFocus] = useState(false);
  const [usernameEdited, setUsernameEdited] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  const [showServicePassword, setShowServicePassword] = useState(false);
  const [showWifiPassword, setShowWifiPassword] = useState(false);

  const [periodMode, setPeriodMode] = useState<PeriodMode>("day");
  const [periodRange, setPeriodRange] = useState(() => rangeForMode("day", todayStamp()));
  const [calendarOpen, setCalendarOpen] = useState(false);

  function choosePeriodMode(next: PeriodMode) {
    setPeriodMode(next);
    setPeriodRange(rangeForMode(next, periodRange.from));
    setCalendarOpen(true);
  }

  function resetToToday() {
    setPeriodMode("day");
    setPeriodRange(rangeForMode("day", todayStamp()));
  }

  useEffect(() => {
    const digits = ticket.phone.replace(/\D/g, "");
    if (!usernameEdited && digits.length >= 3) setTicket((c) => ({ ...c, pppoeUsername: digits }));
  }, [ticket.phone, usernameEdited]);

  useEffect(() => {
    apiRequest<{ items?: Record<string, unknown>[]; subscribers?: Record<string, unknown>[] }>("/api/pppoe/subscribers")
      .then((body) => {
        const items = body.items ?? body.subscribers ?? [];
        setSubscribers(
          items
            .map((item) => {
              const id = String(item.id ?? "");
              const name = String(
                item.name ?? [item.firstName, item.lastName].filter(Boolean).join(" ") ?? "",
              );
              const down = Number(item.downloadMbps ?? 0);
              const up = Number(item.uploadMbps ?? 0);
              return {
                id,
                label: name || String(item.username ?? item.pppoeUsername ?? item.phone ?? id),
                phone: String(item.phone ?? item.phoneNumber ?? ""),
                location: [item.buildingName, item.houseNumber]
                  .map((part) => String(part ?? "").trim())
                  .filter(Boolean)
                  .join(" · "),
                packageName: String(item.packageName ?? ""),
                speed: down || up ? `${down}/${up} Mbps` : "",
                routerName: String(item.routerName ?? ""),
                routerStatus: String(item.routerStatus ?? ""),
              };
            })
            .filter((item) => item.id)
            .sort(
              (a, b) =>
                clientStateMeta(a.routerStatus).rank - clientStateMeta(b.routerStatus).rank ||
                a.label.localeCompare(b.label),
            ),
        );
      })
      .catch(() => setSubscribers([]));
  }, []);
  const [target, setTarget] = useState<Ticket | null>(null);
  const [service, setService] = useState<ServiceDraft>(emptyService);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState("");
  const [routers, setRouters] = useState<RouterOption[]>([]);
  const [packages, setPackages] = useState<PackageOption[]>([]);

  const selectedPackage = packages.find((item) => item.id === service.packageId);
  const { user } = useAuth();
  const overview =
    !user?.delegate ||
    (user.delegate.kind === "isp-employee" &&
      (user.delegate.role === "isp-customercare" || user.delegate.role === "isp-manager"));
  const myStaffId = user?.delegate?.kind === "isp-employee" ? user.delegate.id ?? null : null;
  const [technicians, setTechnicians] = useState<{ id: string; name: string; status?: string }[]>([]);
  useEffect(() => {
    if (!overview) return;
    apiRequest<{ technicians: { id: string; name: string; status?: string }[] }>("/api/client/technicians")
      .then((body) => setTechnicians(body.technicians))
      .catch(() => setTechnicians([]));
  }, [overview]);

  const [detailsTarget, setDetailsTarget] = useState<Ticket | null>(null);
  const [returnTarget, setReturnTarget] = useState<Ticket | null>(null);
  const [returnReason, setReturnReason] = useState("");

  const [closeTarget, setCloseTarget] = useState<Ticket | null>(null);
  const [closeOutcome, setCloseOutcome] = useState<"" | "successful" | "failed">("");
  const [closeReason, setCloseReason] = useState("");

  const [activateTarget, setActivateTarget] = useState<Ticket | null>(null);
  const [activateDraft, setActivateDraft] = useState({ amount: "", reference: "" });
  const [activatePackages, setActivatePackages] = useState<PackageOption[]>([]);

  const [editTarget, setEditTarget] = useState<Ticket | null>(null);
  const [editDraft, setEditDraft] = useState<EditDraft>(emptyEdit);
  const [editFaultMode, setEditFaultMode] = useState<"existing" | "new">("existing");
  const [editFaultQuery, setEditFaultQuery] = useState("");
  const [editFaultFocus, setEditFaultFocus] = useState(false);
  const [editPackages, setEditPackages] = useState<PackageOption[]>([]);
  const [showEditPassword, setShowEditPassword] = useState(false);
  const [showEditWifiPassword, setShowEditWifiPassword] = useState(false);

  const activatePackage = activatePackages.find((item) => item.id === activateTarget?.packageId);
  const activateAmount = Number(activateDraft.amount);
  const activateDays =
    activatePackage && Number(activatePackage.price) > 0 && activateAmount > 0
      ? Math.max(1, Math.ceil((activateAmount * (activatePackage.cycleDays ?? 30)) / Number(activatePackage.price)))
      : 0;
  const activateExpiry = activateDays
    ? new Date(Date.now() + activateDays * 24 * 60 * 60 * 1000).toISOString().slice(0, 10)
    : "";

  function openActivate(row: Ticket) {
    setActivateDraft({ amount: "", reference: "" });
    setActivatePackages([]);
    setFormError("");
    setActivateTarget(row);
    if (row.routerId) {
      apiRequest<{ packages: PackageOption[] }>(`/api/routers/${row.routerId}/packages`)
        .then((body) => setActivatePackages(body.packages))
        .catch(() => setActivatePackages([]));
    }
  }

  async function submitActivate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!activateTarget) return;
    const amount = activateDraft.amount.trim();
    if (amount && !/^\d+(\.\d{1,2})?$/.test(amount)) {
      setFormError("Enter the amount the client paid, or leave it empty.");
      return;
    }
    setSaving(true);
    setFormError("");
    try {
      applyUpdate(
        (await apiRequest<{ onboarding: Ticket }>(`/api/client/onboardings/${activateTarget.id}/activate`, {
          method: "POST",
          body: JSON.stringify({ amount, mpesaReference: activateDraft.reference.trim() }),
        })).onboarding,
      );
      setActivateTarget(null);
    } catch (cause) {
      setFormError(cause instanceof Error ? cause.message : "The ticket could not be activated.");
    } finally {
      setSaving(false);
    }
  }

  async function submitClose(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!closeTarget || !closeOutcome) return;
    setSaving(true);
    setFormError("");
    try {
      applyUpdate(
        (
          await apiRequest<{ onboarding: Ticket }>(`/api/client/onboardings/${closeTarget.id}/close`, {
            method: "POST",
            body: JSON.stringify({
              outcome: closeOutcome,
              reason: closeOutcome === "failed" ? closeReason.trim() : "",
            }),
          })
        ).onboarding,
      );
      setCloseTarget(null);
    } catch (cause) {
      setFormError(cause instanceof Error ? cause.message : "The ticket could not be closed.");
    } finally {
      setSaving(false);
    }
  }

  async function submitReturn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!returnTarget) return;
    setSaving(true);
    setFormError("");
    try {
      applyUpdate(
        (await apiRequest<{ onboarding: Ticket }>(`/api/client/onboardings/${returnTarget.id}/return`, {
          method: "POST",
          body: JSON.stringify({ reason: returnReason }),
        })).onboarding,
      );
      setReturnTarget(null);
      setReturnReason("");
    } catch (cause) {
      setFormError(cause instanceof Error ? cause.message : "The ticket could not be returned.");
    } finally {
      setSaving(false);
    }
  }

  function setEditField(field: keyof EditDraft, value: string) {
    const next =
      field === "email"
        ? value.toLowerCase()
        : field === "firstName" || field === "lastName" || field === "buildingName" || field === "houseNumber" || field === "packageName"
          ? value.toUpperCase()
          : value;
    setEditDraft((current) => ({ ...current, [field]: next }));
  }

  function openEdit(row: Ticket) {
    setEditDraft({
      firstName: row.firstName,
      lastName: row.lastName,
      phone: row.phone,
      email: row.email,
      buildingName: row.buildingName,
      houseNumber: row.houseNumber,
      packageName: row.packageName,
      scheduledDate: row.scheduledDate,
      faultClientId: row.faultClientId ?? "",
      faultDetails: row.faultDetails,
      routerId: row.routerId ?? "",
      packageId: row.packageId ?? "",
      serial: row.serial,
      pppoeUsername: row.pppoeUsername,
      pppoePassword: row.pppoePassword,
      wifiName: row.wifiName,
      wifiPassword: row.wifiPassword,
    });
    setEditFaultMode(row.faultClientId ? "existing" : "new");
    setEditFaultQuery("");
    setEditFaultFocus(false);
    setEditPackages([]);
    setShowEditPassword(false);
    setShowEditWifiPassword(false);
    setFormError("");
    setEditTarget(row);
  }

  async function submitEdit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!editTarget) return;
    let payload: Record<string, unknown>;
    if (editTarget.kind === "fault") {
      if (editFaultMode === "existing") {
        if (!editDraft.faultClientId) {
          setFormError("Choose the client facing the fault.");
          return;
        }
      } else {
        if (editDraft.firstName.trim().length < 2) {
          setFormError("Enter the client's first name.");
          return;
        }
        const digits = editDraft.phone.replace(/\D/g, "");
        if (digits.length < 10 || digits.length > 15) {
          setFormError("Enter a phone number with 10 to 15 digits.");
          return;
        }
        if (!editDraft.buildingName.trim()) {
          setFormError("Enter the client's location.");
          return;
        }
      }
      if (editDraft.faultDetails.trim().length < 3) {
        setFormError("Describe the fault briefly.");
        return;
      }
      payload = {
        faultClientId: editFaultMode === "existing" ? editDraft.faultClientId : "",
        faultDetails: editDraft.faultDetails.trim(),
        scheduledDate: editDraft.scheduledDate,
        ...(editFaultMode === "new"
          ? {
              firstName: editDraft.firstName.trim(),
              lastName: editDraft.lastName.trim(),
              phone: editDraft.phone.trim(),
              email: editDraft.email.trim(),
              buildingName: editDraft.buildingName.trim(),
              houseNumber: editDraft.houseNumber.trim(),
            }
          : {}),
      };
    } else {
      if (editDraft.firstName.trim().length < 2) {
        setFormError("Enter the client's first name.");
        return;
      }
      const digits = editDraft.phone.replace(/\D/g, "");
      if (digits.length < 10 || digits.length > 15) {
        setFormError("Enter a phone number with 10 to 15 digits.");
        return;
      }
      if (!editDraft.buildingName.trim()) {
        setFormError("Enter the client's location.");
        return;
      }
      if (editDraft.email.trim() && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(editDraft.email.trim())) {
        setFormError("Enter a valid email address.");
        return;
      }
      const serviceEditable = editTarget.status !== "pending_activation";
      if (serviceEditable && (editDraft.pppoeUsername.trim().length < 3 || editDraft.pppoePassword.trim().length < 4)) {
        setFormError("Enter the PPPoE username and password.");
        return;
      }
      payload = {
        firstName: editDraft.firstName.trim(),
        lastName: editDraft.lastName.trim(),
        phone: editDraft.phone.trim(),
        email: editDraft.email.trim(),
        buildingName: editDraft.buildingName.trim(),
        houseNumber: editDraft.houseNumber.trim(),
        packageName: editDraft.packageName.trim(),
        scheduledDate: editDraft.scheduledDate,
        ...(serviceEditable
          ? {
              routerId: editDraft.routerId,
              packageId: editDraft.packageId,
              serial: editDraft.serial.trim(),
              pppoeUsername: editDraft.pppoeUsername.trim(),
              pppoePassword: editDraft.pppoePassword,
              wifiName: editDraft.wifiName.trim(),
              wifiPassword: editDraft.wifiPassword,
            }
          : {}),
      };
    }
    setSaving(true);
    setFormError("");
    try {
      applyUpdate(
        (
          await apiRequest<{ onboarding: Ticket }>(`/api/client/onboardings/${editTarget.id}/update`, {
            method: "POST",
            body: JSON.stringify(payload),
          })
        ).onboarding,
      );
      setEditTarget(null);
    } catch (cause) {
      setFormError(cause instanceof Error ? cause.message : "The ticket could not be updated.");
    } finally {
      setSaving(false);
    }
  }

  async function approve(row: Ticket) {
    setBusyId(row.id);
    setNotice("");
    try {
      applyUpdate(
        (await apiRequest<{ onboarding: Ticket }>(`/api/client/onboardings/${row.id}/approve`, {
          method: "POST",
          body: "{}",
        })).onboarding,
      );
    } catch (cause) {
      setNotice(cause instanceof Error ? cause.message : "The ticket could not be approved.");
    } finally {
      setBusyId(null);
    }
  }

  async function reassign(row: Ticket, staffId: string) {
    if (!staffId) return;
    setBusyId(row.id);
    setNotice("");
    try {
      applyUpdate(
        (await apiRequest<{ onboarding: Ticket }>(`/api/client/onboardings/${row.id}/reassign`, {
          method: "POST",
          body: JSON.stringify({ assignedTo: staffId === "pool" ? "" : staffId }),
        })).onboarding,
      );
    } catch (cause) {
      setNotice(cause instanceof Error ? cause.message : "The ticket could not be reallocated.");
    } finally {
      setBusyId(null);
    }
  }
  const filtered =
    rows === null
      ? null
      : rows.filter((row) => {
          const day = row.createdAt.slice(0, 10);
          return day >= periodRange.from && day <= periodRange.to;
        });
  const visible =
    filtered === null
      ? null
      : faultOnly
        ? filtered.filter((row) => row.kind === "fault")
        : overview
          ? filtered
          : filtered.filter((row) => row.status === tabs.find((item) => item.id === tab)?.status);
  const periodNoun = periodMode === "day" ? "on this day" : "in this range";
  const faultTerm = faultQuery.trim().toLowerCase();
  const faultMatches = faultTerm
    ? subscribers.filter(
        (item) => item.label.toLowerCase().includes(faultTerm) || item.phone.toLowerCase().includes(faultTerm),
      )
    : subscribers;
  const faultClient = subscribers.find((item) => item.id === faultClientId);
  const editFaultTerm = editFaultQuery.trim().toLowerCase();
  const editFaultMatches = editFaultTerm
    ? subscribers.filter(
        (item) => item.label.toLowerCase().includes(editFaultTerm) || item.phone.toLowerCase().includes(editFaultTerm),
      )
    : subscribers;
  const editFaultClient = subscribers.find((item) => item.id === editDraft.faultClientId);
  const editSelectedPackage = editPackages.find((item) => item.id === editDraft.packageId);

  useEffect(() => {
    let stopped = false;
    apiRequest<{ onboardings: Ticket[] }>("/api/client/onboardings")
      .then((body) => {
        if (!stopped) setRows(body.onboardings);
      })
      .catch((cause: unknown) => {
        if (!stopped) setListError(cause instanceof Error ? cause.message : "Tickets could not be loaded.");
      });
    apiRequest<{ routers: RouterOption[] }>("/api/routers")
      .then((body) => setRouters(body.routers))
      .catch(() => setRouters([]));
    return () => {
      stopped = true;
    };
  }, []);

  useEffect(() => {
    if (!service.routerId) {
      setPackages([]);
      return;
    }
    apiRequest<{ packages: PackageOption[] }>(`/api/routers/${service.routerId}/packages`)
      .then((body) => setPackages(body.packages))
      .catch(() => setPackages([]));
  }, [service.routerId]);

  useEffect(() => {
    if (!editTarget || !editDraft.routerId) {
      setEditPackages([]);
      return;
    }
    apiRequest<{ packages: PackageOption[] }>(`/api/routers/${editDraft.routerId}/packages`)
      .then((body) => setEditPackages(body.packages))
      .catch(() => setEditPackages([]));
  }, [editTarget, editDraft.routerId]);

  function applyUpdate(updated: Ticket) {
    setRows((current) => current?.map((row) => (row.id === updated.id ? updated : row)) ?? null);
  }

  async function claim(row: Ticket) {
    setBusyId(row.id);
    setNotice("");
    try {
      applyUpdate(await apiRequest<{ onboarding: Ticket }>(`/api/client/onboardings/${row.id}/claim`, { method: "POST", body: "{}" }).then((b) => b.onboarding));
    } catch (cause) {
      setNotice(cause instanceof Error ? cause.message : "The ticket could not be picked up.");
    } finally {
      setBusyId(null);
    }
  }

  function setFaultNewField(field: keyof typeof emptyFaultClient, value: string) {
    setFaultNew((current) => ({ ...current, [field]: field === "phone" ? value : value.toUpperCase() }));
  }

  function setTicketField(field: keyof TicketDraft, value: string) {
    const next =
      field === "email"
        ? value.toLowerCase()
        : field === "firstName" || field === "lastName" || field === "buildingName" || field === "houseNumber" || field === "packageName"
          ? value.toUpperCase()
          : value;
    setTicket((current) => ({ ...current, [field]: next }));
  }

  async function submitTicket(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (ticketKind === "fault") {
      if (faultMode === "existing") {
        if (!faultClientId) {
          setFormError("Choose the client facing the fault.");
          return;
        }
      } else {
        if (faultNew.firstName.trim().length < 2) {
          setFormError("Enter the client's first name.");
          return;
        }
        const digits = faultNew.phone.replace(/\D/g, "");
        if (digits.length < 10 || digits.length > 15) {
          setFormError("Enter a phone number with 10 to 15 digits.");
          return;
        }
        if (!faultNew.buildingName.trim()) {
          setFormError("Enter the client's location.");
          return;
        }
      }
      if (faultDetails.trim().length < 3) {
        setFormError("Describe the fault briefly.");
        return;
      }
    } else {
      if (ticket.firstName.trim().length < 2) {
        setFormError("Enter the client's first name.");
        return;
      }
      const digits = ticket.phone.replace(/\D/g, "");
      if (digits.length < 10 || digits.length > 15) {
        setFormError("Enter a phone number with 10 to 15 digits.");
        return;
      }
      if (!ticket.buildingName.trim()) {
        setFormError("Enter the client's location.");
        return;
      }
      if (ticket.email.trim() && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(ticket.email.trim())) {
        setFormError("Enter a valid email address.");
        return;
      }
      if (ticket.pppoeUsername.trim().length < 3 || ticket.pppoePassword.trim().length < 4) {
        setFormError("Enter the PPPoE username and password.");
        return;
      }
    }
    setSaving(true);
    setFormError("");
    try {
      const payload =
        ticketKind === "fault"
          ? faultMode === "existing"
            ? {
                kind: "fault",
                faultClientId,
                faultClient: faultClient?.label ?? "",
                faultDetails: faultDetails.trim(),
                scheduledDate: faultDate,
              }
            : {
                kind: "fault",
                firstName: faultNew.firstName.trim(),
                lastName: faultNew.lastName.trim(),
                phone: faultNew.phone.trim(),
                buildingName: faultNew.buildingName.trim(),
                houseNumber: faultNew.houseNumber.trim(),
                faultDetails: faultDetails.trim(),
                scheduledDate: faultDate,
              }
          : { kind: "onboarding", ...ticket, pppoeUsername: ticket.pppoeUsername.trim() };
      const body = await apiRequest<{ onboarding: Ticket }>("/api/client/onboardings/new", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setRows((current) => [body.onboarding, ...(current ?? [])]);
      setTicket({ ...emptyTicket, pppoePassword: generatePassword() });
      setFaultClientId("");
      setFaultDetails("");
      setFaultQuery("");
      setFaultMode("existing");
      setFaultNew(emptyFaultClient);
      setFaultDate(todayStamp());
      setUsernameEdited(false);
      closeTicketForm();
    } catch (cause) {
      setFormError(cause instanceof Error ? cause.message : "The ticket could not be created.");
    } finally {
      setSaving(false);
    }
  }

  async function resolveFault(row: Ticket) {
    setBusyId(row.id);
    setNotice("");
    try {
      applyUpdate(
        (await apiRequest<{ onboarding: Ticket }>(`/api/client/onboardings/${row.id}/onboard`, { method: "POST", body: "{}" })).onboarding,
      );
    } catch (cause) {
      setNotice(cause instanceof Error ? cause.message : "The ticket could not be resolved.");
    } finally {
      setBusyId(null);
    }
  }

  async function submitService(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!target) return;
    if (!service.routerId || !service.packageId) {
      setFormError("Choose the router and package.");
      return;
    }
    if (service.pppoeUsername.trim().length < 3 || service.pppoePassword.trim().length < 4) {
      setFormError("Enter the PPPoE username and password.");
      return;
    }
    setSaving(true);
    setFormError("");
    try {
      const body = await apiRequest<{ onboarding: Ticket }>(`/api/client/onboardings/${target.id}/onboard`, {
        method: "POST",
        body: JSON.stringify({ ...service, packageName: selectedPackage?.name ?? "" }),
      });
      applyUpdate(body.onboarding);
      setTarget(null);
      setService(emptyService);
    } catch (cause) {
      setFormError(cause instanceof Error ? cause.message : "The ticket could not be onboarded.");
    } finally {
      setSaving(false);
    }
  }

  function assigneeName(row: Ticket) {
    return row.assignedTo ? technicians.find((tech) => tech.id === row.assignedTo)?.name ?? "A technician" : null;
  }

  function rowActions(row: Ticket): ReactNode {
    return (
      <>
        {overview && row.pendingApproval ? (
          <PrimaryButton type="button" disabled={busyId === row.id} onClick={() => void approve(row)}>
            {busyId === row.id ? "Approving…" : "Approve"}
          </PrimaryButton>
        ) : null}
        {overview && !row.pendingApproval && (row.status === "new" || row.status === "onboarding") ? (
          <select
            className="field w-auto min-w-0"
            value=""
            disabled={busyId === row.id}
            aria-label={row.status === "new" ? "Allocate ticket" : "Reallocate ticket"}
            onChange={(event) => void reassign(row, event.target.value)}
          >
            <option value="">{row.status === "new" ? "Allocate…" : "Reallocate…"}</option>
            {row.assignedTo ? <option value="pool">Return to new queue</option> : null}
            {technicians
              .filter((tech) => tech.id !== row.assignedTo)
              .map((tech) => (
                <option key={tech.id} value={tech.id}>
                  {tech.name}
                  {tech.status === "pending" ? " (pending approval)" : ""}
                </option>
              ))}
          </select>
        ) : null}
        {overview && row.status === "pending_activation" ? (
          <>
            <PrimaryButton type="button" disabled={busyId === row.id} onClick={() => openActivate(row)}>
              Activate
            </PrimaryButton>
            <SecondaryButton
              type="button"
              disabled={busyId === row.id}
              onClick={() => {
                setReturnReason("");
                setFormError("");
                setReturnTarget(row);
              }}
            >
              Return
            </SecondaryButton>
          </>
        ) : null}
        {overview &&
        (row.status === "new" || row.status === "onboarding" || row.status === "pending_activation") ? (
          <SecondaryButton
            type="button"
            disabled={busyId === row.id}
            onClick={() => {
              setCloseOutcome("");
              setCloseReason("");
              setFormError("");
              setCloseTarget(row);
            }}
          >
            Close
          </SecondaryButton>
        ) : null}
        {!overview && row.status === "new" && row.pendingApproval ? (
          <StatusBadge tone="due">Awaiting approval</StatusBadge>
        ) : null}
        {!overview && row.status === "new" && !row.pendingApproval ? (
          <SecondaryButton type="button" disabled={busyId === row.id} onClick={() => void claim(row)}>
            {busyId === row.id ? "Picking…" : "Select ticket"}
          </SecondaryButton>
        ) : null}
        {!overview && row.status === "onboarding" && row.kind === "fault" ? (
          <PrimaryButton type="button" disabled={busyId === row.id} onClick={() => void resolveFault(row)}>
            {busyId === row.id ? "Resolving…" : "Mark resolved"}
          </PrimaryButton>
        ) : null}
        {!overview && row.status === "onboarding" && row.kind !== "fault" ? (
          <PrimaryButton
            type="button"
            onClick={() => {
              setService({ ...emptyService, pppoePassword: generatePassword(), pppoeUsername: row.pppoeUsername || row.phone.replace(/\D/g, "") });
              setFormError("");
              setTarget(row);
            }}
          >
            Onboard
          </PrimaryButton>
        ) : null}
        {canEditTicket(overview, myStaffId, row) ? (
          <SecondaryButton type="button" disabled={busyId === row.id} onClick={() => openEdit(row)}>
            <Pencil className="h-4 w-4" aria-hidden="true" />
            Edit
          </SecondaryButton>
        ) : null}
      </>
    );
  }

  function metaLine(row: Ticket) {
    return row.kind === "fault"
      ? row.faultDetails || "Fault reported"
      : [row.buildingName, row.houseNumber].filter(Boolean).join(" · ") || "No address";
  }

  return (
    <div className="page-shell py-6 sm:py-8">
      <div className="page-header">
        <div className="page-header-text">
          <p className="text-xs font-semibold uppercase tracking-[0.16em] text-accent">
            {overview ? "Team queue" : "My work"}
          </p>
          <h1 className="mt-1 text-xl font-bold tracking-tight sm:text-2xl">
            {faultOnly ? "Faulty tickets" : "Tickets"}
          </h1>
          <p className="mt-1 text-sm leading-6 text-muted-foreground">
            {faultOnly
              ? "Every fault ticket filed for your clients — pick one up, fix it, and mark it resolved."
              : "Pick up client tickets, onboard them, and track activation."}
          </p>
        </div>
        <div className="page-header-actions">
          <SecondaryButton to={user ? clientPage(user, "/tickets/report") : "/tickets/report"}>
            <FileSpreadsheet className="h-4 w-4" aria-hidden="true" />
            Report
          </SecondaryButton>
          <Dialog.Root open={ticketOpen} onOpenChange={(next) => (next ? setFormOpen(true) : closeTicketForm())}>
            <Dialog.Trigger asChild>
              <PrimaryButton type="button">
                <CirclePlus className="h-4 w-4" aria-hidden="true" />
                New ticket
              </PrimaryButton>
            </Dialog.Trigger>
            <Dialog.Portal>
              <Dialog.Overlay className="dialog-overlay" />
              <Dialog.Content className="dialog-content max-w-2xl">
                <DialogHeader
                  icon={<CirclePlus className="h-5 w-5" />}
                  tone="accent"
                  title="New ticket"
                  description="Every technician can see new tickets and pick the one they want to onboard."
                />
                <form className="grid gap-5" onSubmit={submitTicket} noValidate>
                  <div className="grid grid-cols-2 gap-2" role="group" aria-label="Ticket type">
                    {([
                      { id: "onboarding", label: "Onboarding client", icon: UserPlus },
                      { id: "fault", label: "Fault ticket", icon: Wrench },
                    ] as const).map((option) => (
                      <button
                        key={option.id}
                        type="button"
                        aria-pressed={ticketKind === option.id}
                        onClick={() => setTicketKind(option.id)}
                        className={cn(
                          "flex items-center justify-center gap-2 rounded-xl border px-3 py-3 text-sm font-semibold transition duration-fast ease-out",
                          ticketKind === option.id
                            ? "border-primary bg-primary/10 text-primary shadow-xs"
                            : "border-border bg-surface text-muted-foreground hover:border-input hover:text-foreground",
                        )}
                      >
                        <option.icon className="h-4 w-4" aria-hidden="true" />
                        {option.label}
                      </button>
                    ))}
                  </div>
                  {ticketKind === "fault" ? (
                    <div className="grid gap-4">
                      <div className="grid grid-cols-2 gap-2" role="group" aria-label="Fault client">
                        {([
                          { id: "existing", label: "Registered client", icon: UserRoundCheck },
                          { id: "new", label: "New client", icon: UserRoundPlus },
                        ] as const).map((option) => (
                          <button
                            key={option.id}
                            type="button"
                            aria-pressed={faultMode === option.id}
                            onClick={() => setFaultMode(option.id)}
                            className={cn(
                              "flex items-center justify-center gap-2 rounded-xl border px-3 py-2.5 text-sm font-semibold transition duration-fast ease-out",
                              faultMode === option.id
                                ? "border-primary bg-primary/10 text-primary shadow-xs"
                                : "border-border bg-surface text-muted-foreground hover:border-input hover:text-foreground",
                            )}
                          >
                            <option.icon className="h-4 w-4" aria-hidden="true" />
                            {option.label}
                          </button>
                        ))}
                      </div>
                      {faultMode === "new" ? (
                        <div className="grid gap-4 sm:grid-cols-2">
                          <FormField id="tk-fault-first" label="First name">
                            <input id="tk-fault-first" className="field" value={faultNew.firstName} onChange={(e) => setFaultNewField("firstName", e.target.value)} />
                          </FormField>
                          <FormField id="tk-fault-last" label="Last name" hint="Optional">
                            <input id="tk-fault-last" className="field" value={faultNew.lastName} onChange={(e) => setFaultNewField("lastName", e.target.value)} />
                          </FormField>
                          <FormField id="tk-fault-phone" label="Phone number">
                            <input id="tk-fault-phone" className="field" value={faultNew.phone} onChange={(e) => setFaultNewField("phone", e.target.value)} />
                          </FormField>
                          <FormField id="tk-fault-building" label="Building / location">
                            <input id="tk-fault-building" className="field" value={faultNew.buildingName} onChange={(e) => setFaultNewField("buildingName", e.target.value)} />
                          </FormField>
                          <FormField id="tk-fault-house" label="House number" hint="Optional">
                            <input id="tk-fault-house" className="field" value={faultNew.houseNumber} onChange={(e) => setFaultNewField("houseNumber", e.target.value)} />
                          </FormField>
                        </div>
                      ) : (
                      <FormField id="tk-fault-client" label="Client facing the fault">
                        <div className="relative">
                          {faultClient ? (
                            <div className="rounded-xl border border-border bg-surface-muted/50 p-3.5">
                              <div className="flex items-center justify-between gap-2">
                                <div className="flex min-w-0 items-center gap-2.5">
                                  <span className="icon-tile icon-tile-danger h-9 w-9" aria-hidden="true">
                                    <Wrench className="h-4 w-4" />
                                  </span>
                                  <p className="truncate font-semibold">{faultClient.label}</p>
                                  <StatusBadge tone={clientStateMeta(faultClient.routerStatus).tone}>
                                    {clientStateMeta(faultClient.routerStatus).label}
                                  </StatusBadge>
                                </div>
                                <button
                                  type="button"
                                  className="shrink-0 text-sm font-semibold text-primary transition hover:text-primary-hover"
                                  onClick={() => {
                                    setFaultClientId("");
                                    setFaultQuery("");
                                  }}
                                >
                                  Change
                                </button>
                              </div>
                              <dl className="mt-2.5 grid gap-x-6 gap-y-1.5 sm:grid-cols-2">
                                {[
                                  { label: "Phone", value: faultClient.phone },
                                  { label: "Location", value: faultClient.location },
                                  { label: "Package", value: faultClient.packageName },
                                  { label: "Speed", value: faultClient.speed },
                                  { label: "Router", value: faultClient.routerName },
                                ].map((item) => (
                                  <div key={item.label} className="flex items-baseline justify-between gap-2 text-sm">
                                    <dt className="text-muted-foreground">{item.label}</dt>
                                    <dd className="min-w-0 truncate font-medium text-foreground">{item.value || "—"}</dd>
                                  </div>
                                ))}
                              </dl>
                            </div>
                          ) : (
                            <input
                              id="tk-fault-client"
                              className="field"
                              autoComplete="off"
                              placeholder="Search by name or phone number…"
                              value={faultQuery}
                              onFocus={() => setFaultFocus(true)}
                              onBlur={() => window.setTimeout(() => setFaultFocus(false), 150)}
                              onChange={(event) => setFaultQuery(event.target.value)}
                            />
                          )}
                          {faultFocus && !faultClientId ? (
                            <ul
                              className="absolute left-0 right-0 z-20 mt-1 max-h-56 overflow-auto rounded-xl border border-border bg-surface-raised py-1 shadow-lift"
                              role="listbox"
                            >
                              {faultMatches.length === 0 ? (
                                <li className="px-3 py-2 text-sm text-muted-foreground">No matching clients.</li>
                              ) : null}
                              {faultMatches.map((item) => (
                                <li key={item.id} role="option" aria-selected={false}>
                                  <button
                                    type="button"
                                    className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-sm transition hover:bg-surface-muted"
                                    onMouseDown={(event) => {
                                      event.preventDefault();
                                      setFaultClientId(item.id);
                                      setFaultQuery("");
                                      setFaultFocus(false);
                                    }}
                                  >
                                    <span className="truncate">{item.label}</span>
                                    <span className="flex shrink-0 items-center gap-2">
                                      <StatusBadge tone={clientStateMeta(item.routerStatus).tone}>
                                        {clientStateMeta(item.routerStatus).label}
                                      </StatusBadge>
                                      <span className="text-xs text-muted-foreground">{item.phone}</span>
                                    </span>
                                  </button>
                                </li>
                              ))}
                            </ul>
                          ) : null}
                        </div>
                      </FormField>
                      )}
                      <div className="grid gap-4 sm:grid-cols-2">
                        <FormField id="tk-fault-date" label="Date to be done">
                          <input
                            id="tk-fault-date"
                            className="field"
                            type="date"
                            value={faultDate}
                            onChange={(event) => setFaultDate(event.target.value)}
                          />
                        </FormField>
                      </div>
                      <FormField id="tk-fault-details" label="Fault details">
                        <textarea
                          id="tk-fault-details"
                          className="field min-h-24"
                          placeholder="Briefly explain the fault"
                          value={faultDetails}
                          onChange={(event) => setFaultDetails(event.target.value)}
                        />
                      </FormField>
                    </div>
                  ) : (
                    <>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <FormField id="tk-first" label="First name">
                      <input id="tk-first" className="field" value={ticket.firstName} onChange={(e) => setTicketField("firstName", e.target.value)} />
                    </FormField>
                    <FormField id="tk-last" label="Last name" hint="Optional">
                      <input id="tk-last" className="field" value={ticket.lastName} onChange={(e) => setTicketField("lastName", e.target.value)} />
                    </FormField>
                    <FormField id="tk-phone" label="Phone number">
                      <input id="tk-phone" className="field" value={ticket.phone} onChange={(e) => setTicketField("phone", e.target.value)} />
                    </FormField>
                    <FormField id="tk-email" label="Email" hint="Optional">
                      <input id="tk-email" className="field" type="email" value={ticket.email} onChange={(e) => setTicketField("email", e.target.value)} />
                    </FormField>
                    <FormField id="tk-building" label="Building name">
                      <input id="tk-building" className="field" value={ticket.buildingName} onChange={(e) => setTicketField("buildingName", e.target.value)} />
                    </FormField>
                    <FormField id="tk-house" label="House number" hint="Optional">
                      <input id="tk-house" className="field" value={ticket.houseNumber} onChange={(e) => setTicketField("houseNumber", e.target.value)} />
                    </FormField>
                    <FormField id="tk-package" label="Package" hint="Optional">
                      <input id="tk-package" className="field" value={ticket.packageName} onChange={(e) => setTicketField("packageName", e.target.value)} />
                    </FormField>
                  </div>
                  <FormSection title="PPPoE credentials">
                    <div className="mt-3 grid gap-4 sm:grid-cols-2">
                      <FormField id="tk-pppoe-user" label="PPPoE username" hint="Auto-filled from the phone number.">
                        <input
                          id="tk-pppoe-user"
                          className="field"
                          value={ticket.pppoeUsername}
                          onChange={(e) => {
                            setUsernameEdited(true);
                            setTicket((c) => ({ ...c, pppoeUsername: e.target.value }));
                          }}
                        />
                      </FormField>
                      <FormField id="tk-pppoe-pass" label="PPPoE password">
                        <div className="flex flex-wrap gap-2">
                          <input
                            id="tk-pppoe-pass"
                            className="field min-w-0 flex-1"
                            type={showPassword ? "text" : "password"}
                            value={ticket.pppoePassword}
                            onChange={(e) => setTicket((c) => ({ ...c, pppoePassword: e.target.value }))}
                          />
                          <SecondaryButton type="button" onClick={() => setShowPassword((c) => !c)}>
                            {showPassword ? "Hide" : "Show"}
                          </SecondaryButton>
                          <SecondaryButton type="button" onClick={() => setTicket((c) => ({ ...c, pppoePassword: generatePassword() }))}>
                            New
                          </SecondaryButton>
                        </div>
                      </FormField>
                    </div>
                  </FormSection>
                    </>
                  )}
                  {formError ? <p className="text-sm text-destructive" role="alert">{formError}</p> : null}
                  <div className="flex justify-end gap-2 border-t border-border/80 pt-4">
                    <SecondaryButton type="button" onClick={closeTicketForm} disabled={saving}>Cancel</SecondaryButton>
                    <PrimaryButton type="submit" disabled={saving}>{saving ? "Saving…" : "Create ticket"}</PrimaryButton>
                  </div>
                </form>
              </Dialog.Content>
            </Dialog.Portal>
          </Dialog.Root>
        </div>
      </div>

      {user?.delegate?.kind === "isp-employee" && user.delegate.role === "isp-technician" ? (
        <TechnicianMobileNav />
      ) : null}
      {user?.delegate?.kind === "isp-employee" && user.delegate.role === "isp-customercare" ? (
        <CustomerCareMobileNav />
      ) : null}
      {user?.delegate?.kind === "isp-employee" && user.delegate.role === "isp-sales" ? (
        <SalesMobileNav />
      ) : null}

      {/* ---- period filter: filed date within the picked range (defaults to today) ---- */}
      <div className="mt-5 flex flex-wrap items-center gap-2">
        <div
          className="inline-flex rounded-lg border border-border bg-surface p-1"
          role="group"
          aria-label="Tickets period"
        >
          {PERIOD_MODES.map((item) => (
            <button
              key={item.value}
              type="button"
              aria-pressed={periodMode === item.value}
              className={cn(
                "min-h-9 rounded-md px-3.5 text-sm font-semibold transition duration-fast ease-out",
                periodMode === item.value
                  ? "bg-primary text-primary-foreground shadow-xs"
                  : "text-muted-foreground hover:text-foreground",
              )}
              onClick={() => choosePeriodMode(item.value)}
            >
              {item.label}
            </button>
          ))}
        </div>
        <div className="relative">
          <SecondaryButton type="button" onClick={() => setCalendarOpen((open) => !open)} aria-expanded={calendarOpen}>
            <CalendarDays className="h-4 w-4" aria-hidden="true" />
            {rangeLabel(periodMode, periodRange.from, periodRange.to)}
          </SecondaryButton>
          {calendarOpen ? (
            <>
              <button
                type="button"
                className="fixed inset-0 z-30 cursor-default"
                aria-label="Close calendar"
                onClick={() => setCalendarOpen(false)}
              />
              <div className="absolute left-0 z-40 mt-2 rounded-xl border border-border bg-surface shadow-lg">
                <PeriodCalendar
                  key={periodMode}
                  mode={periodMode}
                  from={periodRange.from}
                  to={periodRange.to}
                  onPick={(from, to) => {
                    setPeriodRange({ from, to });
                    setCalendarOpen(false);
                  }}
                />
              </div>
            </>
          ) : null}
        </div>
        <SecondaryButton type="button" onClick={resetToToday}>
          Today
        </SecondaryButton>
      </div>

      {/* ---- status tiles: for technicians they double as the tab switcher ---- */}
      <section className="mt-5 grid grid-cols-2 gap-3 lg:grid-cols-4" aria-label="Ticket queues">
        {tabs.map((item, index) => {
          const count = filtered?.filter(
            (row) => row.status === item.status && (!faultOnly || row.kind === "fault"),
          ).length;
          const active = !overview && !faultOnly && tab === item.id;
          const body = (
            <>
              <span className={cn("icon-tile h-10 w-10", item.tile)} aria-hidden="true">
                <item.icon className="h-5 w-5" />
              </span>
              <span className="min-w-0">
                <span className="block text-xl font-bold tracking-tight tabular">{rows === null ? "—" : count}</span>
                <span className="block truncate text-caption font-semibold uppercase tracking-wide text-muted-foreground">
                  {item.label}
                </span>
              </span>
            </>
          );
          return overview || faultOnly ? (
            <div
              key={item.id}
              className="stat-tile animate-rise"
              style={{ "--rise-delay": `${index * 50}ms` } as CSSProperties}
            >
              {body}
            </div>
          ) : (
            <button
              key={item.id}
              type="button"
              data-active={active}
              aria-pressed={active}
              className="stat-tile animate-rise"
              style={{ "--rise-delay": `${index * 50}ms` } as CSSProperties}
              onClick={() => setSearchParams({ tab: item.id }, { replace: true })}
            >
              {body}
            </button>
          );
        })}
      </section>

      {notice ? <p className="mt-4 notice" role="alert">{notice}</p> : null}
      {listError ? <p className="mt-4 notice" role="alert">{listError}</p> : null}

      {/* ---- mobile & tablet: card list ---- */}
      <div className="mt-4 grid gap-3 lg:hidden">
        {visible === null ? (
          <>
            <div className="panel flex items-center gap-4 p-4" aria-hidden="true">
              <div className="skeleton h-11 w-11 rounded-2xl" />
              <div className="grid flex-1 gap-2">
                <div className="skeleton h-4 w-2/5" />
                <div className="skeleton h-3.5 w-3/5" />
              </div>
            </div>
            <div className="panel flex items-center gap-4 p-4" aria-hidden="true">
              <div className="skeleton h-11 w-11 rounded-2xl" />
              <div className="grid flex-1 gap-2">
                <div className="skeleton h-4 w-2/5" />
                <div className="skeleton h-3.5 w-3/5" />
              </div>
            </div>
          </>
        ) : visible.length === 0 ? (
          <EmptyState
            icon={faultOnly ? <Wrench /> : <Inbox />}
            title={
              faultOnly
                ? `No fault tickets ${periodNoun}`
                : `No ${tabs.find((item) => item.id === tab)?.label.toLowerCase()} ${periodNoun}`
            }
            description="Try a wider period, or file a new ticket."
          />
        ) : (
          visible.map((row, index) => {
            const fault = row.kind === "fault";
            const assignee = overview ? assigneeName(row) : null;
            return (
              <article
                key={row.id}
                className="panel hover-lift animate-rise grid gap-3 p-4"
                style={{ "--rise-delay": `${Math.min(index, 10) * 40}ms` } as CSSProperties}
              >
                <div className="flex items-start gap-3">
                  <span
                    className={cn(
                      "icon-tile h-11 w-11 rounded-2xl text-xs font-bold",
                      fault ? "icon-tile-danger" : "icon-tile-primary",
                    )}
                    aria-hidden="true"
                  >
                    {fault ? <Wrench className="h-5 w-5" /> : ticketInitials(row)}
                  </span>
                  <div className="min-w-0 flex-1">
                    <p className="truncate font-semibold tracking-tight">{ticketName(row)}</p>
                    <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                      <StatusBadge tone={fault ? "error" : "neutral"}>{fault ? "Fault" : "Onboarding"}</StatusBadge>
                      <StatusBadge tone={badgeTone(row.status)}>{badgeLabel(row.status)}</StatusBadge>
                      {row.pendingApproval ? <StatusBadge tone="due">Awaiting approval</StatusBadge> : null}
                      {row.returnReason && row.status === "onboarding" ? (
                        <StatusBadge tone="due">Returned</StatusBadge>
                      ) : null}
                    </div>
                  </div>
                  <button
                    type="button"
                    aria-label="View ticket details"
                    title="View ticket details"
                    className="icon-tile icon-tile-muted h-9 w-9 transition duration-fast ease-out hover:text-foreground"
                    onClick={() => setDetailsTarget(row)}
                  >
                    <Eye className="h-4 w-4" aria-hidden="true" />
                  </button>
                </div>
                <div className="grid gap-1.5 text-sm">
                  {row.phone ? (
                    <p className="flex min-w-0 items-center gap-2 text-muted-foreground">
                      <Phone className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                      <a
                        href={`tel:${row.phone.replace(/[^+\d]/g, "")}`}
                        className="truncate font-medium text-foreground hover:text-primary hover:underline"
                      >
                        {row.phone}
                      </a>
                    </p>
                  ) : null}
                  <p className="flex min-w-0 items-center gap-2 text-muted-foreground">
                    <MapPin className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                    <span className="truncate">
                      {metaLine(row)}
                      {!fault && row.packageName ? ` · ${row.packageName}` : ""}
                    </span>
                  </p>
                  <p className="flex min-w-0 items-center gap-2 text-caption text-muted-foreground">
                    <CalendarDays className="h-3 w-3 shrink-0" aria-hidden="true" />
                    <span className="truncate">
                      {row.scheduledDate ? `Scheduled ${row.scheduledDate} · ` : ""}
                      {row.createdAt}
                      {assignee ? ` · ${assignee}` : ""}
                    </span>
                  </p>
                </div>
                {row.returnReason && row.status === "onboarding" ? (
                  <p className="truncate text-caption font-medium text-warning">Returned: {row.returnReason}</p>
                ) : null}
                {row.status === "cancelled" && row.closeReason ? (
                  <p className="truncate text-caption font-medium text-destructive">Closed — failed: {row.closeReason}</p>
                ) : null}
                {hasTicketAction(overview, row) || canEditTicket(overview, myStaffId, row) ? (
                  <div className="flex flex-wrap items-center gap-2 border-t border-border/70 pt-3">
                    {rowActions(row)}
                  </div>
                ) : null}
              </article>
            );
          })
        )}
      </div>

      {/* ---- desktop: table ---- */}
      <div className="table-wrap mt-4 hidden lg:block">
        <table className="data-table min-w-[64rem]">
          <thead>
            <tr>
              <th className="px-5 py-3 font-medium">Client</th>
              <th className="px-5 py-3 font-medium">Details</th>
              <th className="px-5 py-3 font-medium">Status</th>
              {overview ? <th className="px-5 py-3 font-medium">Assigned to</th> : null}
              <th className="px-5 py-3 font-medium">Created</th>
              <th className="px-5 py-3 text-right font-medium">Actions</th>
            </tr>
          </thead>
          <tbody>
            {visible === null ? (
              <tr>
                <td colSpan={overview ? 6 : 5} className="px-5 py-6">
                  <div className="grid gap-2.5" aria-hidden="true">
                    <div className="skeleton h-4 w-1/3" />
                    <div className="skeleton h-4 w-3/5" />
                    <div className="skeleton h-4 w-2/5" />
                  </div>
                </td>
              </tr>
            ) : visible.length === 0 ? (
              <tr>
                <td colSpan={overview ? 6 : 5} className="px-5 py-10 text-center text-muted-foreground">
                  {faultOnly
                    ? `No fault tickets ${periodNoun}.`
                    : `No ${tabs.find((item) => item.id === tab)?.label.toLowerCase()} ${periodNoun}.`}
                </td>
              </tr>
            ) : (
              visible.map((row) => (
                <tr key={row.id}>
                  <td className="px-5 py-3">
                    <div className="flex items-center gap-3">
                      <span
                        className={cn(
                          "icon-tile h-10 w-10 rounded-xl text-xs font-bold",
                          row.kind === "fault" ? "icon-tile-danger" : "icon-tile-primary",
                        )}
                        aria-hidden="true"
                      >
                        {row.kind === "fault" ? <Wrench className="h-4 w-4" /> : ticketInitials(row)}
                      </span>
                      <div className="min-w-0">
                        <p className="truncate font-semibold">{ticketName(row)}</p>
                        <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-1">
                          <StatusBadge tone={row.kind === "fault" ? "error" : "neutral"}>
                            {row.kind === "fault" ? "Fault" : "Onboarding"}
                          </StatusBadge>
                          {row.phone ? (
                            <a
                              href={`tel:${row.phone.replace(/[^+\d]/g, "")}`}
                              className="text-xs font-medium text-primary hover:underline"
                            >
                              {row.phone}
                            </a>
                          ) : null}
                        </div>
                      </div>
                    </div>
                  </td>
                  <td className="px-5 py-3">
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        aria-label="View ticket details"
                        title="View ticket details"
                        className="icon-tile icon-tile-muted h-8 w-8 transition duration-fast ease-out hover:text-foreground"
                        onClick={() => setDetailsTarget(row)}
                      >
                        <Eye className="h-4 w-4" aria-hidden="true" />
                      </button>
                      {row.returnReason && row.status === "onboarding" ? (
                        <span className="text-xs font-medium text-warning">Returned</span>
                      ) : null}
                    </div>
                  </td>
                  <td className="whitespace-nowrap px-5 py-3">
                    <StatusBadge tone={badgeTone(row.status)}>{badgeLabel(row.status)}</StatusBadge>
                    {row.pendingApproval ? (
                      <StatusBadge tone="due">Awaiting approval</StatusBadge>
                    ) : null}
                  </td>
                  {overview ? (
                    <td className="whitespace-nowrap px-5 py-3">
                      {assigneeName(row) ?? "—"}
                    </td>
                  ) : null}
                  <td className="whitespace-nowrap px-5 py-3 text-muted-foreground">{row.createdAt}</td>
                  <td className="px-5 py-3">
                    <div className="flex flex-wrap items-center justify-end gap-2">
                      {rowActions(row)}
                      {!hasTicketAction(overview, row) && !canEditTicket(overview, myStaffId, row) ? (
                        <span className="text-muted-foreground">—</span>
                      ) : null}
                    </div>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {/* ---- details dialog ---- */}
      <Dialog.Root open={detailsTarget !== null} onOpenChange={(next) => (next ? undefined : setDetailsTarget(null))}>
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content className="dialog-content max-w-2xl">
            {detailsTarget ? (
              <>
                <div className="flex items-start gap-3.5">
                  <span
                    className={cn(
                      "icon-tile h-11 w-11",
                      detailsTarget.kind === "fault" ? "icon-tile-danger" : "icon-tile-info",
                    )}
                    aria-hidden="true"
                  >
                    {detailsTarget.kind === "fault" ? <Wrench className="h-5 w-5" /> : <FileText className="h-5 w-5" />}
                  </span>
                  <div className="min-w-0 flex-1">
                    <Dialog.Title className="text-base font-semibold tracking-tight text-foreground">
                      {detailsTarget.kind === "fault"
                        ? `Fault — ${detailsTarget.faultClient || "client"}`
                        : `${detailsTarget.firstName} ${detailsTarget.lastName}`.trim() || "Ticket details"}
                    </Dialog.Title>
                    <Dialog.Description className="mt-1 text-sm leading-6 text-muted-foreground">
                      {detailsTarget.kind === "fault"
                        ? "Fault ticket reported by customer care."
                        : "Client and service details for this ticket."}
                    </Dialog.Description>
                    <div className="mt-2 flex flex-wrap items-center gap-1.5">
                      <StatusBadge tone={detailsTarget.kind === "fault" ? "error" : "neutral"}>
                        {detailsTarget.kind === "fault" ? "Fault" : "Onboarding"}
                      </StatusBadge>
                      <StatusBadge tone={badgeTone(detailsTarget.status)}>{badgeLabel(detailsTarget.status)}</StatusBadge>
                    </div>
                  </div>
                  {detailsTarget.phone ? (
                    <a
                      href={`tel:${detailsTarget.phone.replace(/[^+\d]/g, "")}`}
                      className="icon-tile icon-tile-success h-10 w-10 shrink-0 transition duration-fast ease-out hover:scale-105"
                      aria-label={`Call ${detailsTarget.phone}`}
                      title={`Call ${detailsTarget.phone}`}
                    >
                      <Phone className="h-5 w-5" aria-hidden="true" />
                    </a>
                  ) : null}
                </div>
                {detailsTarget.kind === "fault" ? (
                  <div className="mt-4 grid gap-4">
                    <DetailGrid
                      items={[
                        { label: "Client", value: detailsTarget.faultClient || "—" },
                        { label: "Phone", value: detailsTarget.phone || "—" },
                        {
                          label: "Location",
                          value:
                            [detailsTarget.buildingName, detailsTarget.houseNumber].filter(Boolean).join(" · ") || "—",
                        },
                        { label: "Package", value: detailsTarget.packageName || "—" },
                        { label: "Date to be done", value: detailsTarget.scheduledDate || "—" },
                        { label: "Status", value: badgeLabel(detailsTarget.status) },
                      ]}
                    />
                    <div className="rounded-xl border border-border bg-surface-muted/50 p-3.5">
                      <p className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.14em] text-muted-foreground">
                        <span className="h-1.5 w-1.5 rounded-full bg-destructive" aria-hidden="true" />
                        Fault details
                      </p>
                      <p className="mt-1.5 text-sm leading-6 text-foreground">{detailsTarget.faultDetails || "—"}</p>
                    </div>
                  </div>
                ) : (
                  <div className="mt-4">
                    <DetailGrid
                      items={[
                        { label: "Phone", value: detailsTarget.phone || "—" },
                        { label: "Email", value: detailsTarget.email || "—" },
                        {
                          label: "Address",
                          value: [detailsTarget.buildingName, detailsTarget.houseNumber].filter(Boolean).join(" · ") || "—",
                        },
                        { label: "Package", value: detailsTarget.packageName || "—" },
                        { label: "PPPoE user", value: detailsTarget.pppoeUsername || "—" },
                        { label: "Serial", value: detailsTarget.serial || "—" },
                        { label: "WiFi name", value: detailsTarget.wifiName || "—" },
                      ]}
                    />
                  </div>
                )}
                {detailsTarget.returnReason && detailsTarget.status === "onboarding" ? (
                  <p className="mt-3 text-sm font-medium text-warning">Returned: {detailsTarget.returnReason}</p>
                ) : null}
                {detailsTarget.status === "cancelled" && detailsTarget.closeReason ? (
                  <p className="mt-3 text-sm font-medium text-destructive">Closed — failed: {detailsTarget.closeReason}</p>
                ) : null}
                <div className="mt-5 flex justify-end gap-2 border-t border-border/80 pt-4">
                  {canEditTicket(overview, myStaffId, detailsTarget) ? (
                    <SecondaryButton
                      type="button"
                      onClick={() => {
                        const row = detailsTarget;
                        setDetailsTarget(null);
                        openEdit(row);
                      }}
                    >
                      <Pencil className="h-4 w-4" aria-hidden="true" />
                      Edit
                    </SecondaryButton>
                  ) : null}
                  <SecondaryButton type="button" onClick={() => setDetailsTarget(null)}>
                    Close
                  </SecondaryButton>
                </div>
              </>
            ) : null}
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>

      {/* ---- edit dialog ---- */}
      <Dialog.Root open={editTarget !== null} onOpenChange={(next) => (next ? undefined : setEditTarget(null))}>
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content className="dialog-content max-w-2xl">
            <DialogHeader
              icon={<Pencil className="h-5 w-5" />}
              tone="accent"
              title={`Edit ${editTarget ? ticketName(editTarget) : "ticket"}`}
              description="Update the details on this ticket — it stays in the same queue."
            />
            {editTarget ? (
              <form className="grid gap-5" onSubmit={submitEdit} noValidate>
                {editTarget.kind === "fault" ? (
                  <div className="grid gap-4">
                    <div className="grid grid-cols-2 gap-2" role="group" aria-label="Fault client">
                      {([
                        { id: "existing", label: "Registered client", icon: UserRoundCheck },
                        { id: "new", label: "New client", icon: UserRoundPlus },
                      ] as const).map((option) => (
                        <button
                          key={option.id}
                          type="button"
                          aria-pressed={editFaultMode === option.id}
                          onClick={() => setEditFaultMode(option.id)}
                          className={cn(
                            "flex items-center justify-center gap-2 rounded-xl border px-3 py-2.5 text-sm font-semibold transition duration-fast ease-out",
                            editFaultMode === option.id
                              ? "border-primary bg-primary/10 text-primary shadow-xs"
                              : "border-border bg-surface text-muted-foreground hover:border-input hover:text-foreground",
                          )}
                        >
                          <option.icon className="h-4 w-4" aria-hidden="true" />
                          {option.label}
                        </button>
                      ))}
                    </div>
                    {editFaultMode === "new" ? (
                      <div className="grid gap-4 sm:grid-cols-2">
                        <FormField id="ed-fault-first" label="First name">
                          <input id="ed-fault-first" className="field" value={editDraft.firstName} onChange={(e) => setEditField("firstName", e.target.value)} />
                        </FormField>
                        <FormField id="ed-fault-last" label="Last name" hint="Optional">
                          <input id="ed-fault-last" className="field" value={editDraft.lastName} onChange={(e) => setEditField("lastName", e.target.value)} />
                        </FormField>
                        <FormField id="ed-fault-phone" label="Phone number">
                          <input id="ed-fault-phone" className="field" value={editDraft.phone} onChange={(e) => setEditField("phone", e.target.value)} />
                        </FormField>
                        <FormField id="ed-fault-email" label="Email" hint="Optional">
                          <input id="ed-fault-email" className="field" type="email" value={editDraft.email} onChange={(e) => setEditField("email", e.target.value)} />
                        </FormField>
                        <FormField id="ed-fault-building" label="Building / location">
                          <input id="ed-fault-building" className="field" value={editDraft.buildingName} onChange={(e) => setEditField("buildingName", e.target.value)} />
                        </FormField>
                        <FormField id="ed-fault-house" label="House number" hint="Optional">
                          <input id="ed-fault-house" className="field" value={editDraft.houseNumber} onChange={(e) => setEditField("houseNumber", e.target.value)} />
                        </FormField>
                      </div>
                    ) : (
                      <FormField id="ed-fault-client" label="Client facing the fault">
                        <div className="relative">
                          {editDraft.faultClientId ? (
                            <div className="rounded-xl border border-border bg-surface-muted/50 p-3.5">
                              <div className="flex items-center justify-between gap-2">
                                <div className="flex min-w-0 items-center gap-2.5">
                                  <span className="icon-tile icon-tile-danger h-9 w-9" aria-hidden="true">
                                    <Wrench className="h-4 w-4" />
                                  </span>
                                  <p className="truncate font-semibold">
                                    {editFaultClient?.label ?? editTarget.faultClient}
                                  </p>
                                  {editFaultClient ? (
                                    <StatusBadge tone={clientStateMeta(editFaultClient.routerStatus).tone}>
                                      {clientStateMeta(editFaultClient.routerStatus).label}
                                    </StatusBadge>
                                  ) : null}
                                </div>
                                <button
                                  type="button"
                                  className="shrink-0 text-sm font-semibold text-primary transition hover:text-primary-hover"
                                  onClick={() => {
                                    setEditField("faultClientId", "");
                                    setEditFaultQuery("");
                                  }}
                                >
                                  Change
                                </button>
                              </div>
                              {editFaultClient ? (
                                <dl className="mt-2.5 grid gap-x-6 gap-y-1.5 sm:grid-cols-2">
                                  {[
                                    { label: "Phone", value: editFaultClient.phone },
                                    { label: "Location", value: editFaultClient.location },
                                    { label: "Package", value: editFaultClient.packageName },
                                    { label: "Speed", value: editFaultClient.speed },
                                    { label: "Router", value: editFaultClient.routerName },
                                  ].map((item) => (
                                    <div key={item.label} className="flex items-baseline justify-between gap-2 text-sm">
                                      <dt className="text-muted-foreground">{item.label}</dt>
                                      <dd className="min-w-0 truncate font-medium text-foreground">{item.value || "—"}</dd>
                                    </div>
                                  ))}
                                </dl>
                              ) : null}
                            </div>
                          ) : (
                            <input
                              id="ed-fault-client"
                              className="field"
                              autoComplete="off"
                              placeholder="Search by name or phone number…"
                              value={editFaultQuery}
                              onFocus={() => setEditFaultFocus(true)}
                              onBlur={() => window.setTimeout(() => setEditFaultFocus(false), 150)}
                              onChange={(event) => setEditFaultQuery(event.target.value)}
                            />
                          )}
                          {editFaultFocus && !editDraft.faultClientId ? (
                            <ul
                              className="absolute left-0 right-0 z-20 mt-1 max-h-56 overflow-auto rounded-xl border border-border bg-surface-raised py-1 shadow-lift"
                              role="listbox"
                            >
                              {editFaultMatches.length === 0 ? (
                                <li className="px-3 py-2 text-sm text-muted-foreground">No matching clients.</li>
                              ) : null}
                              {editFaultMatches.map((item) => (
                                <li key={item.id} role="option" aria-selected={false}>
                                  <button
                                    type="button"
                                    className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-sm transition hover:bg-surface-muted"
                                    onMouseDown={(event) => {
                                      event.preventDefault();
                                      setEditField("faultClientId", item.id);
                                      setEditFaultQuery("");
                                      setEditFaultFocus(false);
                                    }}
                                  >
                                    <span className="truncate">{item.label}</span>
                                    <span className="flex shrink-0 items-center gap-2">
                                      <StatusBadge tone={clientStateMeta(item.routerStatus).tone}>
                                        {clientStateMeta(item.routerStatus).label}
                                      </StatusBadge>
                                      <span className="text-xs text-muted-foreground">{item.phone}</span>
                                    </span>
                                  </button>
                                </li>
                              ))}
                            </ul>
                          ) : null}
                        </div>
                      </FormField>
                    )}
                    <div className="grid gap-4 sm:grid-cols-2">
                      <FormField id="ed-fault-date" label="Date to be done">
                        <input
                          id="ed-fault-date"
                          className="field"
                          type="date"
                          value={editDraft.scheduledDate}
                          onChange={(event) => setEditField("scheduledDate", event.target.value)}
                        />
                      </FormField>
                    </div>
                    <FormField id="ed-fault-details" label="Fault details">
                      <textarea
                        id="ed-fault-details"
                        className="field min-h-24"
                        placeholder="Briefly explain the fault"
                        value={editDraft.faultDetails}
                        onChange={(event) => setEditField("faultDetails", event.target.value)}
                      />
                    </FormField>
                  </div>
                ) : (
                  <>
                    <div className="grid gap-4 sm:grid-cols-2">
                      <FormField id="ed-first" label="First name">
                        <input id="ed-first" className="field" value={editDraft.firstName} onChange={(e) => setEditField("firstName", e.target.value)} />
                      </FormField>
                      <FormField id="ed-last" label="Last name" hint="Optional">
                        <input id="ed-last" className="field" value={editDraft.lastName} onChange={(e) => setEditField("lastName", e.target.value)} />
                      </FormField>
                      <FormField id="ed-phone" label="Phone number">
                        <input id="ed-phone" className="field" value={editDraft.phone} onChange={(e) => setEditField("phone", e.target.value)} />
                      </FormField>
                      <FormField id="ed-email" label="Email" hint="Optional">
                        <input id="ed-email" className="field" type="email" value={editDraft.email} onChange={(e) => setEditField("email", e.target.value)} />
                      </FormField>
                      <FormField id="ed-building" label="Building name">
                        <input id="ed-building" className="field" value={editDraft.buildingName} onChange={(e) => setEditField("buildingName", e.target.value)} />
                      </FormField>
                      <FormField id="ed-house" label="House number" hint="Optional">
                        <input id="ed-house" className="field" value={editDraft.houseNumber} onChange={(e) => setEditField("houseNumber", e.target.value)} />
                      </FormField>
                      <FormField id="ed-package" label="Package" hint="Optional">
                        <input id="ed-package" className="field" value={editDraft.packageName} onChange={(e) => setEditField("packageName", e.target.value)} />
                      </FormField>
                      <FormField id="ed-date" label="Date to be done" hint="Optional">
                        <input
                          id="ed-date"
                          className="field"
                          type="date"
                          value={editDraft.scheduledDate}
                          onChange={(event) => setEditField("scheduledDate", event.target.value)}
                        />
                      </FormField>
                    </div>
                    {editTarget.status !== "pending_activation" ? (
                      <>
                        <FormSection title="Service">
                          <div className="mt-3 grid gap-4 sm:grid-cols-2">
                            <FormField id="ed-router" label="MikroTik router" hint="Optional — picked again at onboarding.">
                              <select
                                id="ed-router"
                                className="field"
                                value={editDraft.routerId}
                                onChange={(e) =>
                                  setEditDraft((c) => ({ ...c, routerId: e.target.value, packageId: "" }))
                                }
                              >
                                <option value="">Choose a router</option>
                                {routers.map((item) => (
                                  <option key={item.id} value={item.id}>{item.name} ({item.tunnelStatus})</option>
                                ))}
                              </select>
                            </FormField>
                            <FormField
                              id="ed-package-pick"
                              label="Package"
                              hint={editSelectedPackage ? `${editSelectedPackage.downloadMbps}/${editSelectedPackage.uploadMbps} Mbps · KSh ${editSelectedPackage.price}` : "Choose a router first."}
                            >
                              <select
                                id="ed-package-pick"
                                className="field"
                                value={editDraft.packageId}
                                disabled={!editDraft.routerId}
                                onChange={(e) => setEditDraft((c) => ({ ...c, packageId: e.target.value }))}
                              >
                                <option value="">Choose a package</option>
                                {editPackages.map((item) => (
                                  <option key={item.id} value={item.id}>{item.name} · {item.downloadMbps}/{item.uploadMbps} Mbps · KSh {item.price}</option>
                                ))}
                              </select>
                            </FormField>
                            <FormField id="ed-serial" label="Router / ONU serial" hint="Optional — scan or type the serial number.">
                              <input id="ed-serial" className="field" value={editDraft.serial} onChange={(e) => setEditField("serial", e.target.value)} />
                            </FormField>
                          </div>
                        </FormSection>
                        <FormSection title="PPPoE credentials">
                          <div className="mt-3 grid gap-4 sm:grid-cols-2">
                            <FormField id="ed-pppoe-user" label="PPPoE username">
                              <input id="ed-pppoe-user" className="field" value={editDraft.pppoeUsername} onChange={(e) => setEditField("pppoeUsername", e.target.value)} />
                            </FormField>
                            <FormField id="ed-pppoe-pass" label="PPPoE password">
                              <div className="flex flex-wrap gap-2">
                                <input
                                  id="ed-pppoe-pass"
                                  className="field min-w-0 flex-1"
                                  type={showEditPassword ? "text" : "password"}
                                  value={editDraft.pppoePassword}
                                  onChange={(e) => setEditField("pppoePassword", e.target.value)}
                                />
                                <SecondaryButton type="button" onClick={() => setShowEditPassword((c) => !c)}>
                                  {showEditPassword ? "Hide" : "Show"}
                                </SecondaryButton>
                                <SecondaryButton type="button" onClick={() => setEditField("pppoePassword", generatePassword())}>
                                  New
                                </SecondaryButton>
                              </div>
                            </FormField>
                          </div>
                        </FormSection>
                        <FormSection title="WiFi details" hint="Sent to the client with their account details.">
                          <div className="mt-3 grid gap-4 sm:grid-cols-2">
                            <FormField id="ed-ssid" label="WiFi name (SSID)">
                              <input id="ed-ssid" className="field" value={editDraft.wifiName} onChange={(e) => setEditField("wifiName", e.target.value)} />
                            </FormField>
                            <FormField id="ed-wifi-pass" label="WiFi password">
                              <div className="flex flex-wrap gap-2">
                                <input
                                  id="ed-wifi-pass"
                                  className="field min-w-0 flex-1"
                                  type={showEditWifiPassword ? "text" : "password"}
                                  value={editDraft.wifiPassword}
                                  onChange={(e) => setEditField("wifiPassword", e.target.value)}
                                />
                                <SecondaryButton type="button" onClick={() => setShowEditWifiPassword((c) => !c)}>
                                  {showEditWifiPassword ? "Hide" : "Show"}
                                </SecondaryButton>
                                <SecondaryButton type="button" onClick={() => setEditField("wifiPassword", generatePassword())}>
                                  New
                                </SecondaryButton>
                              </div>
                            </FormField>
                          </div>
                        </FormSection>
                      </>
                    ) : null}
                  </>
                )}
                {formError ? <p className="text-sm text-destructive" role="alert">{formError}</p> : null}
                <div className="flex justify-end gap-2 border-t border-border/80 pt-4">
                  <SecondaryButton type="button" onClick={() => setEditTarget(null)} disabled={saving}>
                    Cancel
                  </SecondaryButton>
                  <PrimaryButton type="submit" disabled={saving}>
                    {saving ? "Saving…" : "Save changes"}
                  </PrimaryButton>
                </div>
              </form>
            ) : null}
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>

      {/* ---- onboard service dialog ---- */}
      <Dialog.Root open={target !== null} onOpenChange={(next) => (next ? undefined : setTarget(null))}>
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content className="dialog-content max-w-2xl">
            <DialogHeader
              icon={<Router className="h-5 w-5" />}
              tone="accent"
              title={`Onboard ${target?.firstName ?? ""} ${target?.lastName ?? ""}`}
              description="Assign the service — the client gets an SMS with the link to pay and activate their account."
            />
            <form className="grid gap-5" onSubmit={submitService} noValidate>
              <div className="grid gap-4 sm:grid-cols-2">
                <FormField id="svc-router" label="MikroTik router">
                  <select
                    id="svc-router"
                    className="field"
                    value={service.routerId}
                    onChange={(e) => setService((c) => ({ ...c, routerId: e.target.value, packageId: "" }))}
                  >
                    <option value="">Choose a router</option>
                    {routers.map((item) => (
                      <option key={item.id} value={item.id}>{item.name} ({item.tunnelStatus})</option>
                    ))}
                  </select>
                </FormField>
                <FormField
                  id="svc-package"
                  label="Package"
                  hint={selectedPackage ? `${selectedPackage.downloadMbps}/${selectedPackage.uploadMbps} Mbps · KSh ${selectedPackage.price}` : "Choose a router first."}
                >
                  <select
                    id="svc-package"
                    className="field"
                    value={service.packageId}
                    disabled={!service.routerId}
                    onChange={(e) => setService((c) => ({ ...c, packageId: e.target.value }))}
                  >
                    <option value="">Choose a package</option>
                    {packages.map((item) => (
                      <option key={item.id} value={item.id}>{item.name} · {item.downloadMbps}/{item.uploadMbps} Mbps · KSh {item.price}</option>
                    ))}
                  </select>
                </FormField>
                <FormField id="svc-serial" label="Router / ONU serial" hint="Optional — scan or type the serial number.">
                  <input id="svc-serial" className="field" value={service.serial} onChange={(e) => setService((c) => ({ ...c, serial: e.target.value }))} />
                </FormField>
              </div>
              <FormSection title="PPPoE credentials">
                <div className="mt-3 grid gap-4 sm:grid-cols-2">
                  <FormField id="svc-user" label="PPPoE username">
                    <input id="svc-user" className="field" value={service.pppoeUsername} onChange={(e) => setService((c) => ({ ...c, pppoeUsername: e.target.value }))} />
                  </FormField>
                  <FormField id="svc-pass" label="PPPoE password">
                    <div className="flex flex-wrap gap-2">
                      <input id="svc-pass" className="field min-w-0 flex-1" type={showServicePassword ? "text" : "password"} value={service.pppoePassword} onChange={(e) => setService((c) => ({ ...c, pppoePassword: e.target.value }))} />
                      <SecondaryButton type="button" onClick={() => setShowServicePassword((c) => !c)}>{showServicePassword ? "Hide" : "Show"}</SecondaryButton>
                      <SecondaryButton type="button" onClick={() => setService((c) => ({ ...c, pppoePassword: generatePassword() }))}>New</SecondaryButton>
                    </div>
                  </FormField>
                </div>
              </FormSection>
              <FormSection title="WiFi details" hint="Sent to the client with their account details.">
                <div className="mt-3 grid gap-4 sm:grid-cols-2">
                  <FormField id="svc-ssid" label="WiFi name (SSID)">
                    <input id="svc-ssid" className="field" value={service.wifiName} onChange={(e) => setService((c) => ({ ...c, wifiName: e.target.value }))} />
                  </FormField>
                  <FormField id="svc-wifi-pass" label="WiFi password">
                    <div className="flex flex-wrap gap-2">
                      <input id="svc-wifi-pass" className="field min-w-0 flex-1" type={showWifiPassword ? "text" : "password"} value={service.wifiPassword} onChange={(e) => setService((c) => ({ ...c, wifiPassword: e.target.value }))} />
                      <SecondaryButton type="button" onClick={() => setShowWifiPassword((c) => !c)}>{showWifiPassword ? "Hide" : "Show"}</SecondaryButton>
                      <SecondaryButton type="button" onClick={() => setService((c) => ({ ...c, wifiPassword: generatePassword() }))}>New</SecondaryButton>
                    </div>
                  </FormField>
                </div>
              </FormSection>
              {formError ? <p className="text-sm text-destructive" role="alert">{formError}</p> : null}
              <div className="flex justify-end gap-2 border-t border-border/80 pt-4">
                <SecondaryButton type="button" onClick={() => setTarget(null)} disabled={saving}>Cancel</SecondaryButton>
                <PrimaryButton type="submit" disabled={saving}>{saving ? "Saving…" : "Onboard client"}</PrimaryButton>
              </div>
            </form>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>

      {/* ---- activate dialog ---- */}
      <Dialog.Root open={activateTarget !== null} onOpenChange={(next) => (next ? undefined : setActivateTarget(null))}>
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content className="dialog-content">
            <DialogHeader
              icon={<BadgeCheck className="h-5 w-5" />}
              tone="success"
              title={`Activate ${activateTarget?.firstName ?? ""} ${activateTarget?.lastName ?? ""}`}
              description="Record what the client paid — the amount becomes days on their package and they are welcomed with the expiry date. Leave it empty when they already paid through the SMS link."
            />
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <StatusBadge tone="neutral">{activateTarget?.packageName || "Package"}</StatusBadge>
              {activatePackage ? (
                <StatusBadge tone="pending">
                  {`KSh ${activatePackage.price} per ${activatePackage.cycleDays ?? 30} days`}
                </StatusBadge>
              ) : null}
            </div>
            <form className="grid gap-4" onSubmit={submitActivate} noValidate>
              <FormField
                id="act-amount"
                label="Amount paid (KSh)"
                hint={
                  activateDays
                    ? ""
                    : activatePackage
                      ? "Any amount is converted into whole days on this package."
                      : "Optional — only when the client paid something now."
                }
              >
                <input
                  id="act-amount"
                  className="field"
                  inputMode="decimal"
                  autoComplete="off"
                  value={activateDraft.amount}
                  onChange={(event) => setActivateDraft((c) => ({ ...c, amount: event.target.value }))}
                />
              </FormField>
              {activateDays ? (
                <div className="notice-info notice flex items-center gap-3" role="status">
                  <span className="icon-tile icon-tile-info h-9 w-9 shrink-0" aria-hidden="true">
                    <CalendarDays className="h-4 w-4" />
                  </span>
                  <p>
                    ≈ <strong>{activateDays} day{activateDays === 1 ? "" : "s"}</strong> — the account is live until{" "}
                    <strong>{activateExpiry}</strong>.
                  </p>
                </div>
              ) : null}
              <FormField id="act-ref" label="Reference number" hint="Optional — the M-Pesa or receipt code.">
                <input
                  id="act-ref"
                  className="field"
                  autoComplete="off"
                  value={activateDraft.reference}
                  onChange={(event) => setActivateDraft((c) => ({ ...c, reference: event.target.value }))}
                />
              </FormField>
              {formError ? <p className="text-sm text-destructive" role="alert">{formError}</p> : null}
              <div className="flex justify-end gap-2 border-t border-border/80 pt-4">
                <SecondaryButton type="button" onClick={() => setActivateTarget(null)} disabled={saving}>
                  Cancel
                </SecondaryButton>
                <PrimaryButton type="submit" disabled={saving}>
                  {saving ? "Activating…" : "Activate client"}
                </PrimaryButton>
              </div>
            </form>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>

      {/* ---- close dialog ---- */}
      <Dialog.Root open={closeTarget !== null} onOpenChange={(next) => (next ? undefined : setCloseTarget(null))}>
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content className="dialog-content">
            <DialogHeader
              icon={<CircleX className="h-5 w-5" />}
              tone="warning"
              title={`Close ${closeTarget ? ticketName(closeTarget) : "ticket"}`}
              description="Mark the ticket done without the full onboarding or activation flow — the client gets an SMS with the outcome."
            />
            <form className="grid gap-4" onSubmit={submitClose} noValidate>
              <div className="grid grid-cols-2 gap-2" role="group" aria-label="Ticket outcome">
                {([
                  { id: "successful", label: "Successful", icon: CheckCircle2 },
                  { id: "failed", label: "Failed", icon: CircleX },
                ] as const).map((option) => (
                  <button
                    key={option.id}
                    type="button"
                    aria-pressed={closeOutcome === option.id}
                    onClick={() => setCloseOutcome(option.id)}
                    className={cn(
                      "flex items-center justify-center gap-2 rounded-xl border px-3 py-3 text-sm font-semibold transition duration-fast ease-out",
                      closeOutcome === option.id
                        ? option.id === "failed"
                          ? "border-destructive bg-destructive/10 text-destructive shadow-xs"
                          : "border-success bg-success/10 text-success shadow-xs"
                        : "border-border bg-surface text-muted-foreground hover:border-input hover:text-foreground",
                    )}
                  >
                    <option.icon className="h-4 w-4" aria-hidden="true" />
                    {option.label}
                  </button>
                ))}
              </div>
              {closeOutcome === "failed" ? (
                <FormField id="close-reason" label="Reason" hint="Optional — included in the client's SMS.">
                  <textarea
                    id="close-reason"
                    className="field min-h-24"
                    placeholder="Why could this ticket not be completed?"
                    value={closeReason}
                    onChange={(event) => setCloseReason(event.target.value)}
                  />
                </FormField>
              ) : null}
              {formError ? <p className="text-sm text-destructive" role="alert">{formError}</p> : null}
              <div className="flex justify-end gap-2 border-t border-border/80 pt-4">
                <SecondaryButton type="button" onClick={() => setCloseTarget(null)} disabled={saving}>
                  Cancel
                </SecondaryButton>
                <PrimaryButton type="submit" disabled={saving || !closeOutcome}>
                  {saving ? "Closing…" : "Close ticket"}
                </PrimaryButton>
              </div>
            </form>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>

      {/* ---- return dialog ---- */}
      <Dialog.Root open={returnTarget !== null} onOpenChange={(next) => (next ? undefined : setReturnTarget(null))}>
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content className="dialog-content">
            <DialogHeader
              icon={<Undo2 className="h-5 w-5" />}
              tone="warning"
              title="Return ticket"
              description="Sends it back to the technician as onboarding — tell them why."
            />
            <form className="grid gap-4" onSubmit={submitReturn} noValidate>
              <FormField id="return-reason" label="Reason">
                <textarea
                  id="return-reason"
                  className="field min-h-24"
                  placeholder="Why is this ticket being returned?"
                  value={returnReason}
                  onChange={(event) => setReturnReason(event.target.value)}
                />
              </FormField>
              {formError ? <p className="text-sm text-destructive" role="alert">{formError}</p> : null}
              <div className="flex justify-end gap-2 border-t border-border/80 pt-4">
                <SecondaryButton type="button" onClick={() => setReturnTarget(null)} disabled={saving}>
                  Cancel
                </SecondaryButton>
                <PrimaryButton type="submit" disabled={saving}>
                  {saving ? "Returning…" : "Return ticket"}
                </PrimaryButton>
              </div>
            </form>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  );
}
