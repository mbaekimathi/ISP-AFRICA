import * as Dialog from "@radix-ui/react-dialog";
import { ChevronDown, Database, Gauge, ImagePlus, Network, Package, Pencil, Plus, Wifi, X, Zap } from "lucide-react";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Navigate, useLocation } from "react-router-dom";
import { RouterChoices, routerLabel, type PackageRouter } from "@/components/packages/RouterChoices";
import { PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { DialogHeader } from "@/components/ui/DialogHeader";
import { LiveLoad } from "@/components/ui/LiveLoad";
import { DetailGrid, PageHeader } from "@/components/ui/DetailGrid";
import { FormField } from "@/components/ui/FormField";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { usePageMeta } from "@/hooks/usePageMeta";
import { fileToPackageImage } from "@/lib/accounts";
import { apiRequest } from "@/lib/api";
import { cn } from "@/lib/cn";
import { useAuth } from "@/providers/AuthProvider";

type ServiceType = "pppoe" | "hotspot";
type BillingModel = "recurring" | "prepaid" | "voucher" | "usage";
type TimeUnit = "hours" | "days" | "weeks" | "months";
type DataUnit = "MB" | "GB";
type FairUseAction = "throttle" | "disconnect";
type PackageStatus = "draft" | "active" | "archived" | "suspended";

type PackageRecord = {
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
  routers: string[];
  defaultPackage: boolean;
  imageDataUrl: string;
};

type Draft = {
  name: string;
  serviceType: "" | ServiceType;
  linkKind: "retail" | "wholesale";
  price: string;
  billingModel: "" | BillingModel;
  downloadMbps: string;
  uploadMbps: string;
  burstEnabled: boolean;
  burstSeconds: string;
  validityAmount: string;
  validityUnit: "" | TimeUnit;
  dataEnabled: boolean;
  dataAllowanceAmount: string;
  dataAllowanceUnit: "" | DataUnit;
  dataAllowanceAction: "" | FairUseAction;
  dataThrottleDownloadMbps: string;
  dataThrottleUploadMbps: string;
  dataResetAmount: string;
  dataResetUnit: "" | TimeUnit;
  fairEnabled: boolean;
  fairUseAmount: string;
  fairUseUnit: "" | DataUnit;
  fairUseAction: "" | FairUseAction;
  fairThrottleDownloadMbps: string;
  fairThrottleUploadMbps: string;
  fairResetAmount: string;
  fairResetUnit: "" | TimeUnit;
  extraDevicePrice: string;
  extraPeriodPrice: string;
  graceAmount: string;
  graceUnit: "" | TimeUnit;
  status: "" | PackageStatus;
  deviceMode: "" | "one" | "multiple";
  devicesUnlimited: boolean;
  devicesLimit: string;
  routers: string[];
  imageDataUrl: string;
};

const emptyDraft: Draft = {
  name: "",
  serviceType: "",
  linkKind: "retail",
  price: "",
  billingModel: "",
  downloadMbps: "",
  uploadMbps: "",
  burstEnabled: false,
  burstSeconds: "",
  validityAmount: "",
  validityUnit: "",
  dataEnabled: false,
  dataAllowanceAmount: "",
  dataAllowanceUnit: "",
  dataAllowanceAction: "",
  dataThrottleDownloadMbps: "",
  dataThrottleUploadMbps: "",
  dataResetAmount: "",
  dataResetUnit: "",
  fairEnabled: false,
  fairUseAmount: "",
  fairUseUnit: "",
  fairUseAction: "",
  fairThrottleDownloadMbps: "",
  fairThrottleUploadMbps: "",
  fairResetAmount: "",
  fairResetUnit: "",
  extraDevicePrice: "",
  extraPeriodPrice: "",
  graceAmount: "",
  graceUnit: "",
  status: "",
  deviceMode: "",
  devicesUnlimited: true,
  devicesLimit: "",
  routers: [],
  imageDataUrl: "",
};

const serviceLabels: Record<ServiceType, string> = {
  pppoe: "PPPoE",
  hotspot: "Hotspot",
};

const billingLabels: Record<BillingModel, string> = {
  recurring: "Recurring",
  prepaid: "Prepaid",
  voucher: "Voucher",
  usage: "Usage-based",
};

const statusLabels: Record<PackageStatus, string> = {
  draft: "Draft",
  active: "Active",
  archived: "Archived",
  suspended: "Suspended",
};

function payload(draft: Draft) {
  return {
    name: draft.name.trim(),
    serviceType: draft.serviceType,
    linkKind: draft.serviceType === "pppoe" ? draft.linkKind : "retail",
    price: draft.price.trim(),
    billingModel: draft.billingModel,
    downloadMbps: Number(draft.downloadMbps),
    uploadMbps: Number(draft.uploadMbps),
    burstEnabled: draft.burstEnabled,
    burstTimeSeconds: draft.burstEnabled ? draft.burstSeconds.trim() : "",
    validityAmount: draft.serviceType === "hotspot" && draft.deviceMode === "multiple" ? 1 : Number(draft.validityAmount),
    validityUnit: draft.validityUnit,
    dataAllowanceAmount: draft.dataEnabled ? draft.dataAllowanceAmount.trim() : "",
    dataAllowanceUnit: draft.dataEnabled ? draft.dataAllowanceUnit : "",
    dataAllowanceAction: draft.dataEnabled ? draft.dataAllowanceAction : "",
    dataThrottleDownloadMbps: draft.dataEnabled && draft.dataAllowanceAction === "throttle" ? Number(draft.dataThrottleDownloadMbps) : "",
    dataThrottleUploadMbps: draft.dataEnabled && draft.dataAllowanceAction === "throttle" ? Number(draft.dataThrottleUploadMbps) : "",
    dataResetAmount: draft.dataEnabled ? draft.dataResetAmount.trim() : "",
    dataResetUnit: draft.dataEnabled ? draft.dataResetUnit : "",
    fairUseAmount: draft.fairEnabled ? draft.fairUseAmount.trim() : "",
    fairUseUnit: draft.fairEnabled ? draft.fairUseUnit : "",
    fairUseAction: draft.fairEnabled ? draft.fairUseAction : "",
    fairThrottleDownloadMbps: draft.fairEnabled && draft.fairUseAction === "throttle" ? Number(draft.fairThrottleDownloadMbps) : "",
    fairThrottleUploadMbps: draft.fairEnabled && draft.fairUseAction === "throttle" ? Number(draft.fairThrottleUploadMbps) : "",
    fairResetAmount: draft.fairEnabled ? draft.fairResetAmount.trim() : "",
    fairResetUnit: draft.fairEnabled ? draft.fairResetUnit : "",
    deviceMode: draft.serviceType === "hotspot" ? draft.deviceMode : "",
    simultaneousDevices: draft.serviceType === "pppoe" ? (draft.devicesUnlimited ? 0 : Number(draft.devicesLimit)) : "",
    extraDevicePrice: draft.serviceType === "hotspot" && draft.deviceMode === "multiple" ? draft.extraDevicePrice.trim() : "",
    extraPeriodPrice: draft.serviceType === "hotspot" && draft.deviceMode === "multiple" ? draft.extraPeriodPrice.trim() : "",
    graceAmount: draft.graceAmount.trim(),
    graceUnit: draft.graceUnit,
    status: draft.status,
    routers: draft.routers,
    imageDataUrl: draft.imageDataUrl,
  };
}

function draftFrom(record: PackageRecord): Draft {
  return {
    name: record.name,
    serviceType: record.serviceType,
    linkKind: record.linkKind === "wholesale" ? "wholesale" : "retail",
    price: record.price,
    billingModel: record.billingModel,
    downloadMbps: String(record.downloadMbps),
    uploadMbps: String(record.uploadMbps),
    burstEnabled: Boolean(record.burstEnabled),
    burstSeconds: record.burstTimeSeconds ? String(record.burstTimeSeconds) : "",
    validityAmount: String(record.validityAmount),
    validityUnit: record.validityUnit,
    dataEnabled: Boolean(record.dataAllowanceAmount),
    dataAllowanceAmount: record.dataAllowanceAmount ?? "",
    dataAllowanceUnit: record.dataAllowanceUnit ?? "",
    dataAllowanceAction: record.dataAllowanceAction ?? "",
    dataThrottleDownloadMbps: record.dataThrottleDownloadMbps == null ? "" : String(record.dataThrottleDownloadMbps),
    dataThrottleUploadMbps: record.dataThrottleUploadMbps == null ? "" : String(record.dataThrottleUploadMbps),
    dataResetAmount: record.dataResetAmount == null ? "" : String(record.dataResetAmount),
    dataResetUnit: record.dataResetUnit ?? "",
    fairEnabled: Boolean(record.fairUseAmount),
    fairUseAmount: record.fairUseAmount ?? "",
    fairUseUnit: record.fairUseUnit ?? "",
    fairUseAction: record.fairUseAction ?? "",
    fairThrottleDownloadMbps: record.fairThrottleDownloadMbps == null ? "" : String(record.fairThrottleDownloadMbps),
    fairThrottleUploadMbps: record.fairThrottleUploadMbps == null ? "" : String(record.fairThrottleUploadMbps),
    fairResetAmount: record.fairResetAmount == null ? "" : String(record.fairResetAmount),
    fairResetUnit: record.fairResetUnit ?? "",
    extraDevicePrice: record.extraDevicePrice ?? "",
    extraPeriodPrice: record.extraPeriodPrice ?? "",
    deviceMode: record.serviceType === "hotspot" ? (record.simultaneousDevices === 1 ? "one" : "multiple") : "",
    devicesUnlimited: record.simultaneousDevices === 0,
    devicesLimit: record.simultaneousDevices > 0 ? String(record.simultaneousDevices) : "",
    graceAmount: record.graceAmount == null ? "" : String(record.graceAmount),
    graceUnit: record.graceUnit ?? "",
    status: record.status,
    routers: record.routers,
    imageDataUrl: record.imageDataUrl,
  };
}

function statusTone(status: PackageStatus) {
  if (status === "active") return "active" as const;
  if (status === "draft") return "due" as const;
  return "paused" as const;
}

const bareField = "min-w-0 flex-1 bg-transparent px-3 py-2.5 text-base outline-none placeholder:text-subtle/80";

function InputShell({ prefix, suffix, children }: { prefix?: ReactNode; suffix?: ReactNode; children: ReactNode }) {
  return (
    <div className="field flex items-center gap-0 overflow-hidden p-0 transition focus-within:border-primary focus-within:shadow-[0_0_0_3px_rgb(var(--ring-rgb)/0.25)]">
      {prefix ? (
        <span className="flex shrink-0 items-center self-stretch border-r border-border bg-surface-muted px-2.5 text-xs font-semibold text-muted-foreground">
          {prefix}
        </span>
      ) : null}
      {children}
      {suffix ? (
        <span className="flex shrink-0 items-center self-stretch border-l border-border bg-surface-muted px-2.5 text-xs font-semibold text-muted-foreground">
          {suffix}
        </span>
      ) : null}
    </div>
  );
}

function AmountAndUnit({
  amountId,
  unitId,
  label,
  hint,
  amount,
  unit,
  unitOptions,
  emptyUnit,
  required,
  onAmount,
  onUnit,
}: {
  amountId: string;
  unitId: string;
  label: string;
  hint?: string;
  amount: string;
  unit: string;
  unitOptions: { value: string; label: string }[];
  emptyUnit?: string;
  required?: boolean;
  onAmount: (value: string) => void;
  onUnit: (value: string) => void;
}) {
  return (
    <div className="grid gap-1.5">
      <label htmlFor={amountId} className="text-sm font-medium text-foreground">
        {label}
      </label>
      <InputShell>
        <input
          id={amountId}
          className={bareField}
          inputMode={required ? "numeric" : "decimal"}
          required={required}
          value={amount}
          onChange={(event) => onAmount(event.target.value)}
        />
        <select
          id={unitId}
          className="w-28 shrink-0 cursor-pointer self-stretch border-l border-border bg-surface-muted/70 pl-2 pr-1 text-sm font-medium outline-none"
          aria-label={`${label} unit`}
          required={required}
          value={unit}
          onChange={(event) => onUnit(event.target.value)}
        >
          {emptyUnit ? <option value="">{emptyUnit}</option> : null}
          {unitOptions.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </InputShell>
      {hint ? <p className="text-xs text-muted-foreground">{hint}</p> : null}
    </div>
  );
}

const timeUnits = [
  { value: "hours", label: "Hours" },
  { value: "days", label: "Days" },
  { value: "weeks", label: "Weeks" },
  { value: "months", label: "Months" },
];

const dataUnits = [
  { value: "MB", label: "MB" },
  { value: "GB", label: "GB" },
];

function LimitTrigger({
  idPrefix,
  label,
  action,
  download,
  upload,
  onAction,
  onDownload,
  onUpload,
}: {
  idPrefix: string;
  label: string;
  action: "" | FairUseAction;
  download: string;
  upload: string;
  onAction: (value: "" | FairUseAction) => void;
  onDownload: (value: string) => void;
  onUpload: (value: string) => void;
}) {
  return (
    <div className="sm:col-span-2 grid gap-2.5 rounded-xl border border-border/70 bg-surface p-3">
      <FormField id={`${idPrefix}-action`} label={label}>
        <select
          id={`${idPrefix}-action`}
          className="field"
          required
          value={action}
          onChange={(event) => onAction(event.target.value as "" | FairUseAction)}
        >
          <option value="">Choose what happens</option>
          <option value="throttle">Throttle speeds</option>
          <option value="disconnect">Disconnect the user</option>
        </select>
      </FormField>
      {action === "throttle" ? (
        <div className="grid gap-2">
          <p className="text-sm font-medium text-foreground">Throttle speeds to</p>
          <ThrottleSpeeds
            idPrefix={idPrefix}
            download={download}
            upload={upload}
            onDownload={onDownload}
            onUpload={onUpload}
          />
        </div>
      ) : null}
    </div>
  );
}

function ThrottleSpeeds({
  idPrefix,
  download,
  upload,
  onDownload,
  onUpload,
}: {
  idPrefix: string;
  download: string;
  upload: string;
  onDownload: (value: string) => void;
  onUpload: (value: string) => void;
}) {
  return (
    <div className="grid gap-2 sm:grid-cols-2">
      <FormField id={`${idPrefix}-download`} label="Download (Mbps)">
        <input
          id={`${idPrefix}-download`}
          className="field"
          inputMode="numeric"
          required
          value={download}
          onChange={(event) => onDownload(event.target.value)}
        />
      </FormField>
      <FormField id={`${idPrefix}-upload`} label="Upload (Mbps)">
        <input
          id={`${idPrefix}-upload`}
          className="field"
          inputMode="numeric"
          required
          value={upload}
          onChange={(event) => onUpload(event.target.value)}
        />
      </FormField>
    </div>
  );
}

function SectionLabel({ children }: { children: ReactNode }) {
  return (
    <p className="sm:col-span-2 flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.14em] text-muted-foreground">
      <span className="h-1.5 w-1.5 rounded-full bg-accent" aria-hidden="true" />
      {children}
    </p>
  );
}

const limitTones = {
  primary: { tile: "icon-tile-primary", active: "border-primary/40 bg-primary/5", divider: "border-primary/15" },
  info: { tile: "icon-tile-info", active: "border-info/40 bg-info/5", divider: "border-info/15" },
  warning: { tile: "icon-tile-warning", active: "border-warning/40 bg-warning/5", divider: "border-warning/15" },
} as const;

function UsageLimit({
  id,
  icon,
  tone = "primary",
  title,
  description,
  enabled,
  onToggle,
  children,
}: {
  id: string;
  icon: ReactNode;
  tone?: keyof typeof limitTones;
  title: string;
  description: string;
  enabled: boolean;
  onToggle: (enabled: boolean) => void;
  children: ReactNode;
}) {
  const colors = limitTones[tone];
  return (
    <section className={cn("overflow-hidden rounded-xl border transition", enabled ? colors.active : "border-border")}>
      <label htmlFor={id} className="flex cursor-pointer items-center gap-3 px-3 py-2.5">
        <input
          id={id}
          type="checkbox"
          className="sr-only"
          checked={enabled}
          onChange={(event) => onToggle(event.target.checked)}
        />
        <span className={cn("icon-tile h-9 w-9 shrink-0", colors.tile)} aria-hidden="true">
          {icon}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-sm font-semibold">{title}</span>
          <span className="block text-xs text-muted-foreground">{description}</span>
        </span>
        <span
          aria-hidden="true"
          className={cn(
            "relative h-5 w-9 shrink-0 rounded-full transition",
            enabled ? "bg-primary" : "bg-muted-foreground/30",
          )}
        >
          <span
            className={cn(
              "absolute left-0.5 top-0.5 h-4 w-4 rounded-full bg-surface shadow transition-transform",
              enabled && "translate-x-4",
            )}
          />
        </span>
      </label>
      {enabled ? <div className={cn("grid gap-3 border-t p-3", colors.divider)}>{children}</div> : null}
    </section>
  );
}

function PackageFields({
  idPrefix,
  draft,
  routers,
  pending,
  submitLabel,
  extraActions,
  onChange,
}: {
  idPrefix: string;
  draft: Draft;
  routers: PackageRouter[];
  pending: boolean;
  submitLabel: string;
  extraActions?: ReactNode;
  onChange: (draft: Draft) => void;
}) {
  function set<K extends keyof Draft>(key: K, value: Draft[K]) {
    onChange({ ...draft, [key]: value });
  }

  function chooseService(serviceType: Draft["serviceType"]) {
    onChange({
      ...draft,
      serviceType,
      deviceMode: "",
      extraDevicePrice: "",
      extraPeriodPrice: "",
    });
  }

  function setUsage(kind: "data" | "fair", enabled: boolean) {
    if (kind === "data") {
      onChange({
        ...draft,
        dataEnabled: enabled,
        dataAllowanceAmount: enabled ? draft.dataAllowanceAmount : "",
        dataAllowanceUnit: enabled ? draft.dataAllowanceUnit : "",
        dataAllowanceAction: enabled ? draft.dataAllowanceAction : "",
        dataThrottleDownloadMbps: enabled ? draft.dataThrottleDownloadMbps : "",
        dataThrottleUploadMbps: enabled ? draft.dataThrottleUploadMbps : "",
        dataResetAmount: enabled ? draft.dataResetAmount : "",
        dataResetUnit: enabled ? draft.dataResetUnit : "",
      });
      return;
    }
    onChange({
      ...draft,
      fairEnabled: enabled,
      fairUseAmount: enabled ? draft.fairUseAmount : "",
      fairUseUnit: enabled ? draft.fairUseUnit : "",
      fairUseAction: enabled ? draft.fairUseAction : "",
      fairThrottleDownloadMbps: enabled ? draft.fairThrottleDownloadMbps : "",
      fairThrottleUploadMbps: enabled ? draft.fairThrottleUploadMbps : "",
      fairResetAmount: enabled ? draft.fairResetAmount : "",
      fairResetUnit: enabled ? draft.fairResetUnit : "",
    });
  }

  return (
    <div className="grid gap-4">
      <fieldset>
        <legend className="sr-only">Service type</legend>
        <div className="grid grid-cols-2 gap-1 rounded-xl border border-border bg-surface-muted p-1">
          {(
            [
              ["pppoe", "PPPoE", Network, "bg-primary text-primary-foreground"],
              ["hotspot", "Hotspot", Wifi, "bg-accent text-accent-foreground"],
            ] as const
          ).map(([value, label, Icon, active]) => (
            <label
              key={value}
              className={cn(
                "flex min-h-10 cursor-pointer items-center justify-center gap-2 rounded-lg px-3 text-sm font-semibold transition",
                draft.serviceType === value
                  ? `${active} shadow-sm`
                  : "text-muted-foreground hover:bg-surface/60 hover:text-foreground",
              )}
            >
              <input
                className="sr-only"
                type="radio"
                name={`${idPrefix}-service`}
                value={value}
                required
                checked={draft.serviceType === value}
                onChange={() => chooseService(value)}
              />
              <Icon className="h-4 w-4" aria-hidden="true" />
              {label}
            </label>
          ))}
        </div>
      </fieldset>
      {draft.serviceType ? (
        <div className="grid gap-3 sm:grid-cols-2">
          <SectionLabel>Basics</SectionLabel>
          <div className="sm:col-span-2">
            <div className="flex flex-wrap items-center gap-3 rounded-xl border border-dashed border-border px-3 py-2.5">
              {draft.imageDataUrl ? (
                <img src={draft.imageDataUrl} alt="Package image" className="h-11 w-16 shrink-0 rounded-lg object-cover" />
              ) : (
                <span className="flex h-11 w-16 shrink-0 items-center justify-center rounded-lg bg-muted/60 text-muted-foreground">
                  <ImagePlus className="h-4 w-4" aria-hidden="true" />
                </span>
              )}
              <div className="min-w-0 flex-1">
                <p className="text-sm font-medium text-foreground">
                  Package image <span className="font-normal text-muted-foreground">· optional</span>
                </p>
                <p className="text-xs text-muted-foreground">JPEG, PNG, or WebP. Shown with this package.</p>
              </div>
              <label className="inline-flex min-h-9 cursor-pointer items-center justify-center gap-2 rounded-lg border border-border bg-surface px-3 text-sm font-semibold shadow-xs transition hover:bg-surface-muted active:bg-muted">
                {draft.imageDataUrl ? "Change" : "Upload"}
                <input
                  id={`${idPrefix}-image`}
                  type="file"
                  accept="image/*"
                  className="sr-only"
                  onChange={(event) => {
                    const file = event.target.files?.[0];
                    event.target.value = "";
                    if (!file) return;
                    void fileToPackageImage(file)
                      .then((image) => set("imageDataUrl", image))
                      .catch((cause: unknown) => {
                        window.alert(cause instanceof Error ? cause.message : "Could not use that image.");
                      });
                  }}
                />
              </label>
              {draft.imageDataUrl ? (
                <button
                  type="button"
                  className="text-sm font-medium text-muted-foreground underline-offset-4 transition hover:text-foreground hover:underline"
                  onClick={() => set("imageDataUrl", "")}
                >
                  Remove
                </button>
              ) : null}
            </div>
          </div>
        <FormField id={`${idPrefix}-name`} label="Package name">
          <input
            id={`${idPrefix}-name`}
            className="field"
            maxLength={80}
            placeholder="e.g. Home 10 Mbps"
            required
            value={draft.name}
            onChange={(event) => set("name", event.target.value)}
          />
        </FormField>
        <FormField id={`${idPrefix}-status`} label="Status">
          <select
            id={`${idPrefix}-status`}
            className="field"
            required
            value={draft.status}
            onChange={(event) => set("status", event.target.value as Draft["status"])}
          >
            <option value="">Choose status</option>
            <option value="draft">Draft</option>
            <option value="active">Active</option>
            <option value="archived">Archived</option>
            {draft.status === "suspended" ? <option value="suspended">Suspended</option> : null}
          </select>
        </FormField>
        {draft.serviceType === "hotspot" ? (
          <div className="sm:col-span-2 grid gap-2.5">
            <fieldset className="grid gap-1.5">
              <legend className="text-sm font-medium text-foreground">Devices</legend>
              <div className="grid grid-cols-2 gap-1 rounded-xl border border-border bg-surface-muted p-1">
                {(["one", "multiple"] as const).map((mode) => (
                  <label
                    key={mode}
                    className={cn(
                      "flex min-h-9 cursor-pointer items-center justify-center rounded-lg px-3 text-sm font-semibold transition",
                      draft.deviceMode === mode
                        ? "bg-primary text-primary-foreground shadow-sm"
                        : "text-muted-foreground hover:bg-surface/60 hover:text-foreground",
                    )}
                  >
                    <input
                      className="sr-only"
                      type="radio"
                      name={`${idPrefix}-device-mode`}
                      required
                      checked={draft.deviceMode === mode}
                      onChange={() =>
                        onChange(
                          mode === "one"
                            ? { ...draft, deviceMode: "one", extraDevicePrice: "", extraPeriodPrice: "" }
                            : { ...draft, deviceMode: "multiple" },
                        )
                      }
                    />
                    {mode === "one" ? "One device" : "Multiple devices"}
                  </label>
                ))}
              </div>
              <p className="text-xs text-muted-foreground">
                Multiple devices lets the customer pick how many devices and periods to buy on the pay page.
              </p>
            </fieldset>
            {draft.deviceMode === "multiple" ? (
              <div className="grid gap-2.5 rounded-xl border border-accent/30 bg-accent/5 p-3">
                <p className="text-xs text-muted-foreground">
                  The price covers 1 device for one period — the customer pays the extra charges for each additional
                  device or period they choose.
                </p>
                <div className="grid gap-3 sm:grid-cols-2">
                  <FormField
                    id={`${idPrefix}-period-unit`}
                    label="Period unit"
                    hint="How long each period lasts."
                  >
                    <select
                      id={`${idPrefix}-period-unit`}
                      className="field"
                      required
                      value={draft.validityUnit}
                      onChange={(event) => set("validityUnit", event.target.value as Draft["validityUnit"])}
                    >
                      <option value="">Choose a unit</option>
                      <option value="hours">Hour</option>
                      <option value="days">Day</option>
                      <option value="weeks">Week</option>
                      <option value="months">Month</option>
                    </select>
                  </FormField>
                  <div className="grid gap-1.5">
                    <label htmlFor={`${idPrefix}-extra-device`} className="text-sm font-medium text-foreground">
                      Per extra device
                    </label>
                    <InputShell prefix="KSh">
                      <input
                        id={`${idPrefix}-extra-device`}
                        className={bareField}
                        inputMode="decimal"
                        placeholder="0"
                        required
                        value={draft.extraDevicePrice}
                        onChange={(event) => set("extraDevicePrice", event.target.value)}
                      />
                    </InputShell>
                  </div>
                  <div className="grid gap-1.5">
                    <label htmlFor={`${idPrefix}-extra-period`} className="text-sm font-medium text-foreground">
                      Per extra period
                    </label>
                    <InputShell prefix="KSh">
                      <input
                        id={`${idPrefix}-extra-period`}
                        className={bareField}
                        inputMode="decimal"
                        placeholder="0"
                        required
                        value={draft.extraPeriodPrice}
                        onChange={(event) => set("extraPeriodPrice", event.target.value)}
                      />
                    </InputShell>
                  </div>
                </div>
              </div>
            ) : null}
          </div>
        ) : null}
        {draft.serviceType === "pppoe" ? (
          <FormField
            id={`${idPrefix}-link-kind`}
            label="Package tier"
            hint="Business dedicated is for reseller links — a downstream ISP billing its own customers."
          >
            <select
              id={`${idPrefix}-link-kind`}
              className="field"
              value={draft.linkKind}
              onChange={(event) => set("linkKind", event.target.value as Draft["linkKind"])}
            >
              <option value="retail">Retail</option>
              <option value="wholesale">Business dedicated (wholesale)</option>
            </select>
          </FormField>
        ) : null}
        {draft.serviceType === "pppoe" ? (
          <FormField
            id={`${idPrefix}-devices`}
            label="Devices"
            hint="Devices that may connect at once."
          >
            <div className="grid gap-2 sm:grid-cols-2">
              <select
                id={`${idPrefix}-devices`}
                className="field"
                value={draft.devicesUnlimited ? "unlimited" : "limited"}
                onChange={(event) => onChange({ ...draft, devicesUnlimited: event.target.value === "unlimited" })}
              >
                <option value="unlimited">Unlimited</option>
                <option value="limited">Set a limit</option>
              </select>
              {!draft.devicesUnlimited ? (
                <input
                  className="field"
                  inputMode="numeric"
                  required
                  placeholder="e.g. 3"
                  value={draft.devicesLimit}
                  onChange={(event) => set("devicesLimit", event.target.value)}
                />
              ) : null}
            </div>
          </FormField>
        ) : null}
        <SectionLabel>Plan &amp; speed</SectionLabel>
        <div className="grid gap-1.5">
          <label htmlFor={`${idPrefix}-price`} className="text-sm font-medium text-foreground">
            Price
          </label>
          <InputShell prefix="KSh">
            <input
              id={`${idPrefix}-price`}
              className={bareField}
              inputMode="decimal"
              placeholder="0"
              required
              value={draft.price}
              onChange={(event) => set("price", event.target.value)}
            />
          </InputShell>
        </div>
        <FormField id={`${idPrefix}-billing`} label="Billing model">
          <select
            id={`${idPrefix}-billing`}
            className="field"
            required
            value={draft.billingModel}
            onChange={(event) => set("billingModel", event.target.value as Draft["billingModel"])}
          >
            <option value="">Choose billing model</option>
            <option value="recurring">Recurring</option>
            <option value="prepaid">Prepaid</option>
            <option value="voucher">Voucher</option>
            <option value="usage">Usage-based</option>
          </select>
        </FormField>
        <div className="grid gap-1.5">
          <label htmlFor={`${idPrefix}-download`} className="text-sm font-medium text-foreground">
            Speed
          </label>
          <InputShell suffix="Mbps">
            <input
              id={`${idPrefix}-download`}
              className={bareField}
              aria-label="Download speed (Mbps)"
              inputMode="numeric"
              placeholder="Down"
              required
              value={draft.downloadMbps}
              onChange={(event) => set("downloadMbps", event.target.value)}
            />
            <span className="shrink-0 text-muted-foreground" aria-hidden="true">
              /
            </span>
            <input
              id={`${idPrefix}-upload`}
              className={bareField}
              aria-label="Upload speed (Mbps)"
              inputMode="numeric"
              placeholder="Up"
              required
              value={draft.uploadMbps}
              onChange={(event) => set("uploadMbps", event.target.value)}
            />
          </InputShell>
        </div>
        {draft.serviceType === "hotspot" && draft.deviceMode === "multiple" ? null : (
          <AmountAndUnit
            amountId={`${idPrefix}-validity-amount`}
            unitId={`${idPrefix}-validity-unit`}
            label="Validity"
            hint="How long the package stays valid."
            amount={draft.validityAmount}
            unit={draft.validityUnit}
            unitOptions={timeUnits}
            emptyUnit="Unit"
            required
            onAmount={(value) => set("validityAmount", value)}
            onUnit={(value) => set("validityUnit", value as Draft["validityUnit"])}
          />
        )}
        <AmountAndUnit
          amountId={`${idPrefix}-grace-amount`}
          unitId={`${idPrefix}-grace-unit`}
          label="Grace period"
          hint="Extra time before suspension — optional."
          amount={draft.graceAmount}
          unit={draft.graceUnit}
          unitOptions={timeUnits}
          emptyUnit="None"
          onAmount={(value) => set("graceAmount", value)}
          onUnit={(value) => set("graceUnit", value as Draft["graceUnit"])}
        />
        <div className="grid gap-2.5 sm:col-span-2">
        <div className="grid gap-1">
          <SectionLabel>Usage limits</SectionLabel>
          <p className="text-xs text-muted-foreground">Enable a speed burst, a data allowance, fair use, or any mix.</p>
        </div>
        <UsageLimit
          id={`${idPrefix}-burst-enabled`}
          icon={<Zap className="h-4 w-4" />}
          tone="primary"
          title="Speed burst"
          description="Double the package speed for short bursts on spare capacity."
          enabled={draft.burstEnabled}
          onToggle={(enabled) => set("burstEnabled", enabled)}
        >
          <div className="grid gap-3 sm:grid-cols-2">
            <FormField
              id={`${idPrefix}-burst-seconds`}
              label="Burst window (seconds)"
              hint="How long the average is measured before the client settles back to the package speed. Leave empty for 8."
            >
              <input
                id={`${idPrefix}-burst-seconds`}
                className="field"
                inputMode="numeric"
                placeholder="8"
                value={draft.burstSeconds}
                onChange={(event) => set("burstSeconds", event.target.value)}
              />
            </FormField>
          </div>
        </UsageLimit>
        <UsageLimit
          id={`${idPrefix}-data-enabled`}
          icon={<Database className="h-4 w-4" />}
          tone="info"
          title="Data allowance"
          description="Cap how much data the customer can use, then reset that usage."
          enabled={draft.dataEnabled}
          onToggle={(enabled) => setUsage("data", enabled)}
        >
          <div className="grid gap-3 sm:grid-cols-2">
            <AmountAndUnit
              amountId={`${idPrefix}-data-amount`}
              unitId={`${idPrefix}-data-unit`}
              label="Allowance"
              amount={draft.dataAllowanceAmount}
              unit={draft.dataAllowanceUnit}
              unitOptions={dataUnits}
              emptyUnit="Unit"
              required
              onAmount={(value) => set("dataAllowanceAmount", value)}
              onUnit={(value) => set("dataAllowanceUnit", value as Draft["dataAllowanceUnit"])}
            />
            <AmountAndUnit
              amountId={`${idPrefix}-data-reset-amount`}
              unitId={`${idPrefix}-data-reset-unit`}
              label="Resets after"
              amount={draft.dataResetAmount}
              unit={draft.dataResetUnit}
              unitOptions={timeUnits}
              emptyUnit="Unit"
              required
              onAmount={(value) => set("dataResetAmount", value)}
              onUnit={(value) => set("dataResetUnit", value as Draft["dataResetUnit"])}
            />
          </div>
          <LimitTrigger
            idPrefix={`${idPrefix}-data`}
            label="When the user hits the data allowance"
            action={draft.dataAllowanceAction}
            download={draft.dataThrottleDownloadMbps}
            upload={draft.dataThrottleUploadMbps}
            onAction={(value) => set("dataAllowanceAction", value)}
            onDownload={(value) => set("dataThrottleDownloadMbps", value)}
            onUpload={(value) => set("dataThrottleUploadMbps", value)}
          />
        </UsageLimit>
        <UsageLimit
          id={`${idPrefix}-fair-enabled`}
          icon={<Gauge className="h-4 w-4" />}
          tone="warning"
          title="Fair use"
          description="Set a usage threshold, then reset it on its own period."
          enabled={draft.fairEnabled}
          onToggle={(enabled) => setUsage("fair", enabled)}
        >
          <div className="grid gap-3 sm:grid-cols-2">
            <AmountAndUnit
              amountId={`${idPrefix}-fair-amount`}
              unitId={`${idPrefix}-fair-unit`}
              label="Threshold"
              amount={draft.fairUseAmount}
              unit={draft.fairUseUnit}
              unitOptions={dataUnits}
              emptyUnit="Unit"
              required
              onAmount={(value) => set("fairUseAmount", value)}
              onUnit={(value) => set("fairUseUnit", value as Draft["fairUseUnit"])}
            />
            <AmountAndUnit
              amountId={`${idPrefix}-fair-reset-amount`}
              unitId={`${idPrefix}-fair-reset-unit`}
              label="Resets after"
              amount={draft.fairResetAmount}
              unit={draft.fairResetUnit}
              unitOptions={timeUnits}
              emptyUnit="Unit"
              required
              onAmount={(value) => set("fairResetAmount", value)}
              onUnit={(value) => set("fairResetUnit", value as Draft["fairResetUnit"])}
            />
          </div>
          <LimitTrigger
            idPrefix={`${idPrefix}-fair`}
            label="When the user hits the fair-use threshold"
            action={draft.fairUseAction}
            download={draft.fairThrottleDownloadMbps}
            upload={draft.fairThrottleUploadMbps}
            onAction={(value) => set("fairUseAction", value)}
            onDownload={(value) => set("fairThrottleDownloadMbps", value)}
            onUpload={(value) => set("fairThrottleUploadMbps", value)}
          />
        </UsageLimit>
        </div>
        <RouterChoices
          idPrefix={idPrefix}
          routers={routers}
          selected={draft.routers}
          showClient={false}
          hint="Routers linked to your account, grouped by site."
          onChange={(next) => set("routers", next)}
        />
      <div className="grid grid-cols-2 gap-2 border-t border-border/70 pt-3 sm:col-span-2 sm:flex sm:flex-wrap">
        <PrimaryButton type="submit" disabled={pending}>
          {submitLabel}
        </PrimaryButton>
        {extraActions}
      </div>
        </div>
      ) : null}
    </div>
  );
}

function periodLabel(amount: number | null, unit: TimeUnit | null) {
  if (!amount || !unit) return "";
  const name = amount === 1 ? unit.replace(/s$/, "") : unit;
  return `${amount} ${name}`;
}

function deviceLabel(item: PackageRecord) {
  if (item.serviceType !== "hotspot") return item.simultaneousDevices === 0 ? "Unlimited" : String(item.simultaneousDevices);
  if (item.simultaneousDevices === 0) {
    return `Customer chooses · +KSh ${item.extraDevicePrice ?? "0"} per extra device · +KSh ${item.extraPeriodPrice ?? "0"} per extra period`;
  }
  return item.simultaneousDevices > 1 ? `Up to ${item.simultaneousDevices}` : "1";
}

function packageDetails(item: PackageRecord, routers: PackageRouter[]) {
  const availability = item.routers.length
    ? item.routers
        .map((id) => {
          const router = routers.find((candidate) => candidate.id === id);
          return router ? routerLabel(router, false) : "Removed router";
        })
        .join(", ")
    : "None";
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
    { label: "Price", value: `KSh ${item.price}` },
    { label: "Service", value: serviceLabels[item.serviceType] },
    { label: "Tier", value: item.linkKind === "wholesale" ? "Business dedicated" : "Retail" },
    { label: "Billing", value: billingLabels[item.billingModel] },
    { label: "Speed", value: `${item.downloadMbps} / ${item.uploadMbps} Mbps` },
    { label: "Burst", value: item.burstEnabled ? `2× for ~${item.burstTimeSeconds}s` : "Off" },
    { label: "Validity", value: item.serviceType === "hotspot" && item.simultaneousDevices === 0 ? `Each period = ${periodLabel(item.validityAmount, item.validityUnit)}` : `${item.validityAmount} ${item.validityUnit}` },
    { label: "Grace", value: item.graceAmount ? periodLabel(item.graceAmount, item.graceUnit) : "None" },
    { label: "Devices", value: deviceLabel(item) },
    { label: "Data", value: item.dataResetAmount ? `${dataAction}. Resets after ${periodLabel(item.dataResetAmount, item.dataResetUnit)}` : dataAction },
    { label: "Fair use", value: item.fairResetAmount ? `${fairAction}. Resets after ${periodLabel(item.fairResetAmount, item.fairResetUnit)}` : fairAction },
    { label: "Routers", value: availability },
  ];
}

function packageSummary(item: PackageRecord) {
  const parts = [`KSh ${item.price}`, billingLabels[item.billingModel], `${item.downloadMbps}/${item.uploadMbps} Mbps`];
  if (item.burstEnabled) parts.push("2× burst");
  if (item.serviceType === "hotspot" && item.simultaneousDevices === 0) {
    parts.push(`Multi-device · ${periodLabel(item.validityAmount, item.validityUnit)} periods`);
  } else {
    parts.push(periodLabel(item.validityAmount, item.validityUnit) || `${item.validityAmount} ${item.validityUnit}`);
  }
  if (item.dataAllowanceAmount) parts.push(`${item.dataAllowanceAmount} ${item.dataAllowanceUnit} cap`);
  return parts.join(" · ");
}

export function IspPackagePage() {
  const { user, ready } = useAuth();
  usePageMeta("ISP PACKAGE SETTINGS — ISP CENTRIC", "Register, edit, suspend, unsuspend, and delete internet packages.");
  const [packages, setPackages] = useState<PackageRecord[]>([]);
  const [routers, setRouters] = useState<PackageRouter[]>([]);
  const [draft, setDraft] = useState<Draft>(emptyDraft);
  const [registerOpen, setRegisterOpen] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editDraft, setEditDraft] = useState<Draft>(emptyDraft);
  const [confirmingId, setConfirmingId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const location = useLocation();

  const load = useCallback(async () => {
    const body = await apiRequest<{ packages: PackageRecord[]; routers: PackageRouter[] }>("/api/packages");
    setPackages(body.packages);
    setRouters(body.routers);
    setLoaded(true);
  }, []);

  useEffect(() => {
    if (!user || user.status !== "approved") return;
    let stopped = false;
    load()
      .catch((cause: unknown) => {
        if (!stopped) setError(cause instanceof Error ? cause.message : "Packages could not be loaded.");
      })
      .finally(() => {
        if (!stopped) setLoaded(true);
      });
    return () => {
      stopped = true;
    };
  }, [load, user]);

  useEffect(() => {
    if (!loaded || !location.hash) return;
    document.getElementById(location.hash.slice(1))?.scrollIntoView({ block: "start" });
  }, [loaded, location.hash]);

  async function run(task: () => Promise<void>) {
    setError("");
    setPending(true);
    try {
      await task();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "That package change could not be saved.");
    } finally {
      setPending(false);
    }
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

  const editingItem = editingId ? packages.find((item) => item.id === editingId) : undefined;

  return (
    <div className="page-shell py-8">
      <PageHeader
        title="Packages"
        description="Company packages appear here as defaults. Edit a default for this account, or register a package of your own."
      />
      <div id="register-package" className="section-anchor flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold">Packages</h2>
          <p className="mt-1 text-sm leading-6 text-muted-foreground">
            Defaults from the company are marked so you can edit them for this account.
          </p>
        </div>
        <PrimaryButton
          type="button"
          onClick={() => {
            setDraft(emptyDraft);
            setRegisterOpen(true);
          }}
        >
          <Plus className="h-4 w-4" aria-hidden="true" />
          Register package
        </PrimaryButton>
      </div>
      {error ? (
        <p className="mt-4 notice" role="alert">
          {error}
        </p>
      ) : null}
      <div id="registered-packages" className="section-anchor mt-6 grid gap-3">
        {loaded && packages.length === 0 ? (
          <p className="rounded-2xl border border-dashed border-border p-6 text-center text-sm text-muted-foreground">
            No packages are registered yet — register your first package.
          </p>
        ) : null}
        {packages.map((item) => (
          <article key={item.id} className="rounded-2xl border border-border bg-surface p-3 shadow-card sm:px-4">
            <div className="flex flex-wrap items-center gap-3">
              {item.imageDataUrl ? (
                <img src={item.imageDataUrl} alt="" className="h-12 w-20 shrink-0 rounded-lg object-cover" />
              ) : (
                <span className="flex h-12 w-20 shrink-0 items-center justify-center rounded-lg bg-muted/60 text-muted-foreground">
                  <ImagePlus className="h-4 w-4" aria-hidden="true" />
                </span>
              )}
              <div className="min-w-0 flex-1 basis-52">
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                  <h3 className="break-words font-semibold">{item.name}</h3>
                  <StatusBadge tone={statusTone(item.status)}>{statusLabels[item.status]}</StatusBadge>
                  <StatusBadge tone="neutral">{serviceLabels[item.serviceType]}</StatusBadge>
                  {item.linkKind === "wholesale" ? <StatusBadge tone="active">Business</StatusBadge> : null}
                  {item.defaultPackage ? <StatusBadge tone="due">Default</StatusBadge> : null}
                </div>
                <p className="mt-1 text-sm text-muted-foreground">{packageSummary(item)}</p>
              </div>
              <div className="flex flex-wrap gap-2">
                <SecondaryButton
                  type="button"
                  disabled={pending}
                  onClick={() => {
                    setConfirmingId(null);
                    setEditingId(item.id);
                    setEditDraft(draftFrom(item));
                  }}
                >
                  Edit
                </SecondaryButton>
                {item.status === "active" || item.status === "suspended" ? (
                  <SecondaryButton
                    type="button"
                    disabled={pending}
                    onClick={() =>
                      void run(async () => {
                        const action = item.status === "active" ? "suspend" : "unsuspend";
                        await apiRequest(`/api/packages/${item.id}/${action}`, { method: "POST", body: "{}" });
                        setConfirmingId(null);
                        await load();
                      })
                    }
                  >
                    {item.status === "active" ? "Suspend" : "Unsuspend"}
                  </SecondaryButton>
                ) : null}
                {confirmingId === item.id ? (
                  <SecondaryButton
                    type="button"
                    disabled={pending}
                    onClick={() =>
                      void run(async () => {
                        await apiRequest(`/api/packages/${item.id}/delete`, { method: "POST", body: "{}" });
                        setConfirmingId(null);
                        if (editingId === item.id) setEditingId(null);
                        await load();
                      })
                    }
                  >
                    Confirm delete
                  </SecondaryButton>
                ) : (
                  <SecondaryButton type="button" disabled={pending} onClick={() => setConfirmingId(item.id)}>
                    Delete
                  </SecondaryButton>
                )}
              </div>
            </div>
            <details className="group mt-2 border-t border-border/70 pt-1.5">
              <summary className="flex w-fit cursor-pointer list-none items-center gap-1 text-xs font-semibold uppercase tracking-wide text-muted-foreground transition hover:text-foreground [&::-webkit-details-marker]:hidden">
                <ChevronDown className="h-3.5 w-3.5 transition group-open:rotate-180" aria-hidden="true" />
                Details
              </summary>
              <div className="pt-1">
                <DetailGrid items={packageDetails(item, routers)} />
              </div>
            </details>
          </article>
        ))}
      </div>
      <Dialog.Root
        open={registerOpen}
        onOpenChange={(next) => {
          if (pending) return;
          setRegisterOpen(next);
          if (!next) setDraft(emptyDraft);
        }}
      >
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content className="dialog-content max-w-2xl">
            <div className="flex items-start justify-between gap-3">
              <DialogHeader
                icon={<Package className="h-5 w-5" />}
                tone="primary"
                title="Register a package"
                description="Add a package for this account. It stays separate from the company defaults."
              />
              <Dialog.Close
                className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition hover:bg-surface-muted hover:text-foreground"
                aria-label="Close"
              >
                <X className="h-4 w-4" />
              </Dialog.Close>
            </div>
            {error ? (
              <p className="notice" role="alert">
                {error}
              </p>
            ) : null}
            <form
              onSubmit={(event) => {
                event.preventDefault();
                void run(async () => {
                  await apiRequest("/api/packages", { method: "POST", body: JSON.stringify(payload(draft)) });
                  setDraft(emptyDraft);
                  setRegisterOpen(false);
                  await load();
                });
              }}
            >
              <PackageFields
                idPrefix="package"
                draft={draft}
                routers={routers}
                pending={pending}
                submitLabel="Register package"
                extraActions={
                  <SecondaryButton type="button" disabled={pending} onClick={() => setRegisterOpen(false)}>
                    Cancel
                  </SecondaryButton>
                }
                onChange={setDraft}
              />
            </form>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
      <Dialog.Root
        open={editingId !== null}
        onOpenChange={(next) => {
          if (!next && !pending) setEditingId(null);
        }}
      >
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content className="dialog-content max-w-2xl">
            <div className="flex items-start justify-between gap-3">
              <DialogHeader
                icon={<Pencil className="h-5 w-5" />}
                tone="accent"
                title={editingItem ? `Edit ${editingItem.name}` : "Edit package"}
              />
              <Dialog.Close
                className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition hover:bg-surface-muted hover:text-foreground"
                aria-label="Close"
              >
                <X className="h-4 w-4" />
              </Dialog.Close>
            </div>
            {error ? (
              <p className="notice" role="alert">
                {error}
              </p>
            ) : null}
            {editingId ? (
              <form
                onSubmit={(event) => {
                  event.preventDefault();
                  const id = editingId;
                  void run(async () => {
                    await apiRequest(`/api/packages/${id}/edit`, {
                      method: "POST",
                      body: JSON.stringify(payload(editDraft)),
                    });
                    setEditingId(null);
                    await load();
                  });
                }}
              >
                <PackageFields
                  idPrefix={`edit-${editingId}`}
                  draft={editDraft}
                  routers={routers}
                  pending={pending}
                  submitLabel="Save package"
                  extraActions={
                    <SecondaryButton type="button" disabled={pending} onClick={() => setEditingId(null)}>
                      Cancel
                    </SecondaryButton>
                  }
                  onChange={setEditDraft}
                />
              </form>
            ) : null}
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  );
}
