import * as Dialog from "@radix-ui/react-dialog";
import { useEffect, useState, type CSSProperties, type FormEvent } from "react";
import { Navigate, useSearchParams } from "react-router-dom";
import {
  CirclePlus,
  ExternalLink,
  Globe,
  ImagePlus,
  Megaphone,
  Pause,
  Pencil,
  Play,
  Trash2,
  Users,
} from "lucide-react";
import { DestructiveButton, PrimaryButton, SecondaryButton } from "@/components/ui/Buttons";
import { DialogHeader } from "@/components/ui/DialogHeader";
import { EmptyState } from "@/components/ui/EmptyState";
import { FormField } from "@/components/ui/FormField";
import { LiveLoad } from "@/components/ui/LiveLoad";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { usePageMeta } from "@/hooks/usePageMeta";
import { ADVERT_IMAGE_OPTIONS, clientPage, fileToPackageImage } from "@/lib/accounts";
import { apiRequest } from "@/lib/api";
import { cn } from "@/lib/cn";
import { useAuth } from "@/providers/AuthProvider";

type Advert = {
  id: string;
  name: string;
  category: string;
  website: string;
  imageDataUrl: string;
  enabled: boolean;
};

type AdvertDraft = {
  name: string;
  category: string;
  website: string;
  imageDataUrl: string;
};

const emptyDraft: AdvertDraft = { name: "", category: "", website: "", imageDataUrl: "" };

export function IspAdvertsPage() {
  const { user, ready } = useAuth();
  usePageMeta(
    "ISP ADVERTS — ISP CENTRIC",
    "Register advertising partners and enable or disable their adverts.",
  );
  const [adverts, setAdverts] = useState<Advert[]>([]);
  const [defaultAdverts, setDefaultAdverts] = useState<Advert[]>([]);
  const [draft, setDraft] = useState<AdvertDraft>(emptyDraft);
  const [editingId, setEditingId] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [pending, setPending] = useState(false);
  const [busyId, setBusyId] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [searchParams, setSearchParams] = useSearchParams();
  const [formOpen, setFormOpen] = useState(false);
  const wantsAdd = searchParams.get("add") === "1";
  const dialogOpen = formOpen || wantsAdd;

  function closeForm() {
    setFormOpen(false);
    setEditingId("");
    setDraft(emptyDraft);
    if (wantsAdd) {
      const next = new URLSearchParams(searchParams);
      next.delete("add");
      setSearchParams(next, { replace: true });
    }
  }

  function openCreate() {
    setEditingId("");
    setDraft(emptyDraft);
    setError("");
    setFormOpen(true);
  }

  function openEdit(advert: Advert) {
    setEditingId(advert.id);
    setDraft({
      name: advert.name,
      category: advert.category,
      website: advert.website,
      imageDataUrl: advert.imageDataUrl,
    });
    setError("");
    setFormOpen(true);
  }

  useEffect(() => {
    if (!user || user.status !== "approved" || !user.advertsEnabled) return;
    let stopped = false;
    apiRequest<{ adverts: Advert[]; defaultAdverts: Advert[] }>("/api/adverts")
      .then((body) => {
        if (!stopped) {
          setAdverts(body.adverts);
          setDefaultAdverts(body.defaultAdverts ?? []);
          setLoaded(true);
        }
      })
      .catch((cause: unknown) => {
        if (!stopped) {
          setLoaded(true);
          setError(cause instanceof Error ? cause.message : "Adverts could not be loaded.");
        }
      });
    return () => {
      stopped = true;
    };
  }, [user]);

  function update(field: keyof AdvertDraft, value: string) {
    setDraft((current) => ({ ...current, [field]: value }));
  }

  function changeAdvert(advert: Advert & { isDefault?: boolean }, action: string) {
    setBusyId(advert.id);
    setError("");
    setNotice("");
    const path = advert.isDefault
      ? `/api/adverts/default/${advert.id}/${action}`
      : `/api/adverts/${advert.id}/${action}`;
    apiRequest<{ advert?: Advert }>(path, {
      method: "POST",
      body: "{}",
    })
      .then((body) => {
        if (action === "delete") {
          setAdverts((current) => current.filter((item) => item.id !== advert.id));
          if (editingId === advert.id) closeForm();
          setNotice(`${advert.name} was removed.`);
        } else if (body.advert) {
          const replace = (current: Advert[]) =>
            current.map((item) => (item.id === advert.id ? body.advert! : item));
          if (advert.isDefault) {
            setDefaultAdverts(replace);
          } else {
            setAdverts(replace);
          }
          setNotice(
            body.advert.enabled ? `${advert.name} is enabled.` : `${advert.name} is disabled.`,
          );
        }
      })
      .catch((cause: unknown) => {
        setError(cause instanceof Error ? cause.message : "That advert could not be updated.");
      })
      .finally(() => setBusyId(""));
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setNotice("");
    setPending(true);
    const editing = Boolean(editingId);
    apiRequest<{ advert: Advert }>(
      editing ? `/api/adverts/${editingId}/edit` : "/api/adverts",
      { method: "POST", body: JSON.stringify(draft) },
    )
      .then((body) => {
        setAdverts((current) =>
          editing
            ? current.map((item) => (item.id === editingId ? body.advert : item))
            : [...current, body.advert].sort((a, b) => a.name.localeCompare(b.name)),
        );
        closeForm();
        setNotice(
          editing ? `${body.advert.name} was updated.` : `${body.advert.name} is registered.`,
        );
      })
      .catch((cause: unknown) => {
        setError(cause instanceof Error ? cause.message : "That partner could not be saved.");
      })
      .finally(() => setPending(false));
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

  if (!user.advertsEnabled) {
    return <Navigate to={clientPage(user, "/account/settings")} replace />;
  }

  const partnerAdverts = [
    ...defaultAdverts.map((advert) => ({ ...advert, isDefault: true })),
    ...adverts.map((advert) => ({ ...advert, isDefault: false })),
  ].sort(
    (a, b) => a.category.localeCompare(b.category) || a.name.localeCompare(b.name),
  );

  const advertGroups: { category: string; items: typeof partnerAdverts }[] = [];
  for (const advert of partnerAdverts) {
    const last = advertGroups[advertGroups.length - 1];
    if (last && last.category === advert.category) {
      last.items.push(advert);
    } else {
      advertGroups.push({ category: advert.category, items: [advert] });
    }
  }
  const categories = [
    ...new Set(partnerAdverts.map((advert) => advert.category).filter(Boolean)),
  ].sort();

  const liveCount = partnerAdverts.filter((advert) => advert.enabled).length;
  const stats = [
    { label: "Adverts", value: partnerAdverts.length, icon: Megaphone, tile: "icon-tile-primary" },
    { label: "Live now", value: liveCount, icon: Play, tile: "icon-tile-success" },
    { label: "Paused", value: partnerAdverts.length - liveCount, icon: Pause, tile: "icon-tile-warning" },
    { label: "Partners", value: adverts.length, icon: Users, tile: "icon-tile-accent" },
  ];

  return (
    <div className="page-shell py-6 sm:py-8">
      {/* ---- advertising hero ---- */}
      <section className="hero-panel animate-rise p-5 sm:p-7">
        <div className="flex flex-col gap-5 sm:flex-row sm:items-center sm:gap-6">
          <span className="icon-tile icon-tile-accent h-14 w-14 rounded-2xl" aria-hidden="true">
            <Megaphone className="h-7 w-7" />
          </span>
          <div className="min-w-0 flex-1">
            <p className="text-xs font-semibold uppercase tracking-[0.16em] text-accent">
              Portal advertising
            </p>
            <h1 className="mt-1 text-2xl font-bold tracking-tight sm:text-3xl">Adverts</h1>
            <p className="mt-1.5 max-w-xl text-sm leading-6 text-muted-foreground">
              {loaded
                ? `${liveCount} of ${partnerAdverts.length} advert${partnerAdverts.length === 1 ? "" : "s"} live on your hotspot and PPPoE portals.`
                : "Run partner and house adverts on your hotspot and PPPoE portals."}{" "}
              Register a partner, upload their banner, and switch the advert on.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <PrimaryButton type="button" onClick={openCreate}>
              <CirclePlus className="h-4 w-4" aria-hidden="true" />
              Register partner
            </PrimaryButton>
          </div>
        </div>
      </section>

      {/* ---- advert stats ---- */}
      <section className="mt-5 grid grid-cols-2 gap-3 lg:grid-cols-4" aria-label="Advert summary">
        {stats.map((stat, index) => (
          <div
            key={stat.label}
            className="stat-tile animate-rise"
            style={{ "--rise-delay": `${60 + index * 50}ms` } as CSSProperties}
          >
            <span className={cn("icon-tile h-10 w-10", stat.tile)} aria-hidden="true">
              <stat.icon className="h-5 w-5" />
            </span>
            <span className="min-w-0">
              <span className="block text-xl font-bold tracking-tight tabular">
                {loaded ? stat.value : "—"}
              </span>
              <span className="block truncate text-caption font-semibold uppercase tracking-wide text-muted-foreground">
                {stat.label}
              </span>
            </span>
          </div>
        ))}
      </section>

      {notice ? (
        <p className="notice mt-5 border-success-border bg-success-soft/60" role="status">
          {notice}
        </p>
      ) : null}
      {error && !dialogOpen ? (
        <p className="notice notice-destructive mt-5" role="alert">
          {error}
        </p>
      ) : null}

      {/* ---- advert gallery ---- */}
      <section className="mt-8" aria-labelledby="partner-adverts">
        <div className="section-heading">
          <h2 id="partner-adverts">Advert gallery</h2>
          {loaded ? <span className="section-count">{partnerAdverts.length}</span> : null}
        </div>
        {!loaded && !error ? (
          <div className="mt-4 grid gap-4 sm:grid-cols-2 xl:grid-cols-3" aria-hidden="true">
            {Array.from({ length: 3 }).map((_, index) => (
              <div key={index} className="card overflow-hidden">
                <div className="skeleton aspect-video w-full rounded-none" />
                <div className="grid gap-3 p-4">
                  <div className="skeleton h-4 w-2/3" />
                  <div className="skeleton h-9 w-full" />
                </div>
              </div>
            ))}
          </div>
        ) : partnerAdverts.length === 0 ? (
          <div className="mt-4">
            <EmptyState
              icon={<Megaphone />}
              title="No adverts yet"
              description="Register your first advertising partner — their banner can then run on your hotspot and PPPoE portals."
              action={
                <PrimaryButton type="button" onClick={openCreate}>
                  <CirclePlus className="h-4 w-4" aria-hidden="true" />
                  Register partner
                </PrimaryButton>
              }
            />
          </div>
        ) : (
          <div className="mt-4 grid gap-7">
            {advertGroups.map((group) => (
              <div key={group.category || "general"}>
                {group.category ? (
                  <p className="mb-3 text-[0.7rem] font-bold uppercase tracking-[0.16em] text-muted-foreground">
                    {group.category}
                  </p>
                ) : null}
                <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
                  {group.items.map((advert, index) => (
                    <article
                      key={advert.id}
                      className="card hover-lift animate-rise overflow-hidden"
                      style={{ "--rise-delay": `${index * 40}ms` } as CSSProperties}
                    >
                <div className="relative aspect-video w-full overflow-hidden bg-surface-muted">
                  {advert.imageDataUrl ? (
                    <img
                      src={advert.imageDataUrl}
                      alt={`${advert.name} advert banner`}
                      className={cn(
                        "h-full w-full object-cover",
                        !advert.enabled && "opacity-60 grayscale",
                      )}
                    />
                  ) : (
                    <span className="flex h-full w-full items-center justify-center text-muted-foreground">
                      <Megaphone className="h-8 w-8" aria-hidden="true" />
                    </span>
                  )}
                  <div className="absolute left-3 top-3 flex items-center gap-1.5">
                    <span className="rounded-md bg-black/55 px-2 py-0.5 text-[0.65rem] font-bold uppercase tracking-[0.14em] text-white backdrop-blur-sm">
                      Ad
                    </span>
                    {advert.isDefault ? (
                      <span className="rounded-md bg-black/55 px-2 py-0.5 text-[0.65rem] font-bold uppercase tracking-[0.14em] text-white backdrop-blur-sm">
                        House
                      </span>
                    ) : null}
                  </div>
                  <div className="absolute inset-x-0 bottom-0 flex items-end justify-between gap-2 bg-gradient-to-t from-black/75 via-black/35 to-transparent p-3 pt-10">
                    <h3 className="min-w-0 truncate text-sm font-semibold text-white" title={advert.name}>
                      {advert.name}
                    </h3>
                    <StatusBadge tone={advert.enabled ? "active" : "paused"}>
                      {advert.enabled ? "Live" : "Paused"}
                    </StatusBadge>
                  </div>
                </div>
                <div className="grid gap-3 p-4">
                  <a
                    href={advert.website}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex min-w-0 items-center gap-1.5 text-sm text-primary hover:underline"
                    title={advert.website}
                  >
                    <Globe className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                    <span className="truncate">{advert.website}</span>
                    <ExternalLink className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                  </a>
                  <div className="flex flex-wrap items-center gap-2 border-t border-border/70 pt-3">
                    {advert.isDefault ? null : (
                      <SecondaryButton
                        type="button"
                        className="min-h-9 px-3 sm:min-h-9"
                        disabled={busyId === advert.id}
                        onClick={() => openEdit(advert)}
                      >
                        <Pencil className="h-3.5 w-3.5" aria-hidden="true" />
                        Edit
                      </SecondaryButton>
                    )}
                    <SecondaryButton
                      type="button"
                      className="min-h-9 px-3 sm:min-h-9"
                      disabled={busyId === advert.id}
                      aria-busy={busyId === advert.id}
                      onClick={() => changeAdvert(advert, advert.enabled ? "disable" : "enable")}
                    >
                      {advert.enabled ? (
                        <Pause className="h-3.5 w-3.5" aria-hidden="true" />
                      ) : (
                        <Play className="h-3.5 w-3.5" aria-hidden="true" />
                      )}
                      {advert.enabled ? "Disable" : "Enable"}
                    </SecondaryButton>
                    {advert.isDefault ? null : (
                      <DestructiveButton
                        type="button"
                        className="min-h-9 px-3 sm:min-h-9"
                        disabled={busyId === advert.id}
                        onClick={() => changeAdvert(advert, "delete")}
                      >
                        <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                        Delete
                      </DestructiveButton>
                    )}
                  </div>
                </div>
                    </article>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* ---- register / edit partner dialog ---- */}
      <Dialog.Root open={dialogOpen} onOpenChange={(next) => (next ? setFormOpen(true) : closeForm())}>
        <Dialog.Portal>
          <Dialog.Overlay className="dialog-overlay" />
          <Dialog.Content className="dialog-content max-w-2xl">
            <DialogHeader
              icon={<Megaphone className="h-5 w-5" />}
              tone="accent"
              title={editingId ? "Edit partner" : "Register a partner"}
              description="Add the partner's name, website link, and advert banner — then enable the advert when it should run on your portals."
            />
            <form className="grid gap-5" onSubmit={submit}>
              <div className="grid gap-4 sm:grid-cols-2">
                <FormField id="advert-name" label="Partner name">
                  <input
                    id="advert-name"
                    className="field"
                    maxLength={120}
                    required
                    value={draft.name}
                    onChange={(event) => update("name", event.target.value)}
                  />
                </FormField>
                <FormField id="advert-website" label="Website link" hint="The page this advert opens.">
                  <input
                    id="advert-website"
                    className="field"
                    inputMode="url"
                    placeholder="https://example.com"
                    maxLength={255}
                    required
                    value={draft.website}
                    onChange={(event) => update("website", event.target.value)}
                  />
                </FormField>
                <FormField
                  id="advert-category"
                  label="Category"
                  hint="Groups the partner row on the portal — e.g. Food & dining, Shopping, Services."
                >
                  <input
                    id="advert-category"
                    className="field"
                    list="advert-category-options"
                    placeholder="Food & dining"
                    maxLength={60}
                    value={draft.category}
                    onChange={(event) => update("category", event.target.value)}
                  />
                  <datalist id="advert-category-options">
                    {categories.map((category) => (
                      <option key={category} value={category} />
                    ))}
                  </datalist>
                </FormField>
              </div>
              <FormField
                id="advert-image"
                label="Advert image"
                hint="JPEG, PNG, or WebP — saved as a 640 × 360 banner."
              >
                <div className="grid gap-3">
                  <label
                    htmlFor="advert-image"
                    className="group relative block aspect-video w-full cursor-pointer overflow-hidden rounded-xl border border-dashed border-input bg-surface-muted transition duration-fast ease-out hover:border-primary/60 hover:bg-surface"
                  >
                    {draft.imageDataUrl ? (
                      <>
                        <img
                          src={draft.imageDataUrl}
                          alt="Advert preview"
                          className="h-full w-full object-cover"
                        />
                        <span className="absolute inset-0 flex items-center justify-center gap-2 bg-black/45 text-sm font-semibold text-white opacity-0 transition duration-fast ease-out group-hover:opacity-100">
                          <ImagePlus className="h-4 w-4" aria-hidden="true" />
                          Replace image
                        </span>
                      </>
                    ) : (
                      <span className="flex h-full w-full flex-col items-center justify-center gap-2 text-muted-foreground">
                        <span className="icon-tile icon-tile-accent h-11 w-11" aria-hidden="true">
                          <ImagePlus className="h-5 w-5" />
                        </span>
                        <span className="text-sm font-medium">Choose an advert image</span>
                        <span className="text-caption">640 × 360 banner</span>
                      </span>
                    )}
                  </label>
                  <input
                    id="advert-image"
                    type="file"
                    accept="image/*"
                    className="sr-only"
                    onChange={(event) => {
                      const file = event.target.files?.[0];
                      if (!file) return;
                      void fileToPackageImage(file, ADVERT_IMAGE_OPTIONS)
                        .then((image) => update("imageDataUrl", image))
                        .catch((cause: unknown) => {
                          setError(
                            cause instanceof Error ? cause.message : "Could not use that image.",
                          );
                        });
                    }}
                  />
                  {draft.imageDataUrl ? (
                    <div>
                      <SecondaryButton type="button" onClick={() => update("imageDataUrl", "")}>
                        Remove image
                      </SecondaryButton>
                    </div>
                  ) : null}
                </div>
              </FormField>
              {error ? (
                <p className="notice notice-destructive" role="alert">
                  {error}
                </p>
              ) : null}
              <div className="flex flex-wrap justify-end gap-2 border-t border-border/80 pt-4">
                <SecondaryButton type="button" onClick={closeForm} disabled={pending}>
                  Cancel
                </SecondaryButton>
                <PrimaryButton
                  type="submit"
                  disabled={pending || !draft.imageDataUrl}
                  aria-busy={pending}
                >
                  {pending ? "Saving…" : editingId ? "Save partner" : "Register partner"}
                </PrimaryButton>
              </div>
            </form>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  );
}
