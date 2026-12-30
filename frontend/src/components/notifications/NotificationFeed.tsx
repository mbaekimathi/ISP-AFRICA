import { useMemo, useState } from "react";
import { ArrowRight, Bell, CheckCheck, ChevronDown, type LucideIcon } from "lucide-react";
import { Link } from "react-router-dom";
import { EmptyState } from "@/components/ui/EmptyState";
import { cn } from "@/lib/cn";

export type FeedNotification = {
  id: string;
  kind: string;
  subject: string;
  detail: string;
  at: string | null;
  open: boolean;
  read: boolean;
};

export type NotificationCategoryMeta = {
  label: string;
  icon: LucideIcon;
  chip: string;
};

type StatusKey = "new" | "read";

export type NotificationDetailLink = { to: string; label: string };

function fullWhen(at: string | null) {
  return at ? at.replace("T", " ").slice(0, 16) : "—";
}

function MetaField({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0">
      <dt className="text-[0.62rem] font-semibold uppercase tracking-[0.12em] text-muted-foreground">
        {label}
      </dt>
      <dd className="mt-0.5 truncate text-xs font-medium text-foreground" title={value}>
        {value}
      </dd>
    </div>
  );
}

function FilterPill({
  active,
  count,
  onClick,
  children,
}: {
  active: boolean;
  count: number;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        "inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-semibold transition duration-fast ease-out",
        active
          ? "bg-primary/10 text-primary"
          : "text-muted-foreground hover:bg-surface-muted hover:text-foreground",
      )}
    >
      {children}
      <span
        className={cn(
          "inline-flex min-h-4 min-w-4 items-center justify-center rounded-full px-1 text-[0.62rem] font-bold leading-none tabular",
          active ? "bg-primary text-white" : "bg-foreground/10 text-muted-foreground",
        )}
      >
        {count > 99 ? "99+" : count}
      </span>
    </button>
  );
}

export function NotificationFeed<C extends string>({
  items,
  kindLabels,
  categories,
  categoryOrder,
  categoryOf,
  onOpenItem,
  onMarkAllRead,
  detailLink,
  emptyNewDescription = "New alerts will show up here.",
  emptyReadDescription = "Notifications you open will be listed here.",
  emptyCategoryDescription = "No notifications in this category.",
}: {
  items: FeedNotification[];
  kindLabels: Record<string, string>;
  categories: Record<C, NotificationCategoryMeta>;
  categoryOrder: readonly C[];
  categoryOf: (kind: string) => C;
  onOpenItem: (item: FeedNotification) => void;
  onMarkAllRead: () => void;
  detailLink?: (item: FeedNotification) => NotificationDetailLink | null;
  emptyNewDescription?: string;
  emptyReadDescription?: string;
  emptyCategoryDescription?: string;
}) {
  const [status, setStatus] = useState<StatusKey>("new");
  const [category, setCategory] = useState<"all" | C>("all");
  const [expandedIds, setExpandedIds] = useState<Set<string>>(new Set());
  const [viewedIds, setViewedIds] = useState<Set<string>>(new Set());

  const unread = items.filter((item) => !item.read).length;
  const viewItems = useMemo(
    () =>
      items.filter((item) =>
        status === "new" ? !item.read || viewedIds.has(item.id) : item.read,
      ),
    [items, status, viewedIds],
  );
  const categoryCounts = useMemo(() => {
    const tally = {} as Record<C, number>;
    for (const item of viewItems) {
      const key = categoryOf(item.kind);
      tally[key] = (tally[key] ?? 0) + 1;
    }
    return tally;
  }, [viewItems, categoryOf]);
  const visible =
    category === "all" ? viewItems : viewItems.filter((item) => categoryOf(item.kind) === category);

  const groups = useMemo(() => {
    const today = new Date().toLocaleDateString("en-CA");
    const yesterday = new Date(Date.now() - 86_400_000).toLocaleDateString("en-CA");
    const out: { label: string; rows: FeedNotification[] }[] = [];
    for (const item of visible) {
      const day = (item.at ?? "").slice(0, 10);
      const label = day === today ? "Today" : day === yesterday ? "Yesterday" : day || "Earlier";
      const last = out[out.length - 1];
      if (last && last.label === label) {
        last.rows.push(item);
      } else {
        out.push({ label, rows: [item] });
      }
    }
    return out;
  }, [visible]);

  function toggleItem(item: FeedNotification) {
    setExpandedIds((prev) => {
      const next = new Set(prev);
      if (next.has(item.id)) {
        next.delete(item.id);
      } else {
        next.add(item.id);
      }
      return next;
    });
    if (!item.read) {
      setViewedIds((prev) => new Set(prev).add(item.id));
      onOpenItem(item);
    }
  }

  function markAll() {
    setViewedIds(new Set(items.map((item) => item.id)));
    onMarkAllRead();
  }

  return (
    <div className="mt-6 grid gap-4">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-2 rounded-2xl border border-border bg-surface px-3 py-2.5 shadow-xs sm:px-4">
        <div
          className="inline-flex rounded-lg bg-surface-muted/80 p-0.5"
          role="tablist"
          aria-label="Notification state"
        >
          {(
            [
              ["new", "New", unread],
              ["read", "Read", items.length - unread],
            ] as const
          ).map(([key, label, count]) => (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={status === key}
              onClick={() => setStatus(key)}
              className={cn(
                "inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-semibold transition duration-fast ease-out",
                status === key
                  ? "bg-surface text-foreground shadow-xs"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              {label}
              <span
                className={cn(
                  "rounded-full px-1.5 py-px text-[0.62rem] font-bold leading-none tabular",
                  status === key
                    ? "bg-primary/10 text-primary"
                    : "bg-foreground/10 text-muted-foreground",
                )}
              >
                {count > 99 ? "99+" : count}
              </span>
            </button>
          ))}
        </div>
        <span className="hidden h-5 w-px bg-border sm:block" aria-hidden="true" />
        <div className="flex flex-wrap items-center gap-1" aria-label="Notification categories">
          <FilterPill active={category === "all"} count={viewItems.length} onClick={() => setCategory("all")}>
            All
          </FilterPill>
          {categoryOrder.map((key) => {
            const meta = categories[key];
            const count = categoryCounts[key] ?? 0;
            if (count === 0 && category !== key) return null;
            const Icon = meta.icon;
            return (
              <FilterPill
                key={key}
                active={category === key}
                count={count}
                onClick={() => setCategory(key)}
              >
                <Icon className="h-3.5 w-3.5" aria-hidden="true" />
                {meta.label}
              </FilterPill>
            );
          })}
        </div>
        {unread > 0 ? (
          <button
            type="button"
            onClick={markAll}
            className="ms-auto inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold text-muted-foreground transition duration-fast ease-out hover:bg-surface-muted hover:text-foreground"
          >
            <CheckCheck className="h-3.5 w-3.5" aria-hidden="true" />
            Mark all read
          </button>
        ) : null}
      </div>

      {visible.length === 0 ? (
        <EmptyState
          icon={<Bell />}
          title={status === "new" ? "You're all caught up" : "Nothing here yet"}
          description={
            status === "new"
              ? emptyNewDescription
              : category === "all"
                ? emptyReadDescription
                : emptyCategoryDescription
          }
        />
      ) : (
        <div className="grid gap-5">
          {groups.map((group) => (
            <section key={group.label}>
              <header className="section-heading">
                <h2>{group.label}</h2>
                <span className="section-count">{group.rows.length}</span>
              </header>
              <ul className="mt-2.5 grid gap-2.5">
                {group.rows.map((item) => {
                  const expanded = expandedIds.has(item.id);
                  const meta = categories[categoryOf(item.kind)];
                  const Icon = meta.icon;
                  const link = expanded && detailLink ? detailLink(item) : null;
                  return (
                    <li key={item.id}>
                      <article
                        className={cn(
                          "overflow-hidden rounded-xl border shadow-xs transition duration-fast ease-out hover:-translate-y-px hover:shadow-md",
                          item.read
                            ? "border-border bg-surface hover:border-primary/30"
                            : "border-primary/40 bg-primary/[0.05] hover:border-primary/60",
                        )}
                      >
                        <button
                          type="button"
                          onClick={() => toggleItem(item)}
                          aria-expanded={expanded}
                          className="relative grid w-full grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-3 px-4 py-3.5 text-left sm:gap-x-4 sm:px-5"
                        >
                          {!item.read ? (
                            <span
                              className="absolute inset-y-0 left-0 w-[3px] rounded-r bg-primary"
                              aria-hidden="true"
                            />
                          ) : null}
                          <span
                            className={cn(
                              "flex h-11 w-11 items-center justify-center rounded-xl ring-1 ring-inset ring-foreground/[0.06]",
                              meta.chip,
                            )}
                          >
                            <Icon className="h-5 w-5" aria-hidden="true" />
                          </span>
                          <span className="min-w-0">
                            <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
                              <span
                                className={cn(
                                  "truncate text-sm text-foreground",
                                  item.read ? "font-medium" : "font-semibold",
                                )}
                              >
                                {item.subject}
                              </span>
                              {!item.read ? (
                                <span className="inline-flex shrink-0 items-center rounded-full bg-primary px-1.5 py-px text-[0.58rem] font-bold uppercase tracking-[0.1em] text-primary-foreground">
                                  New
                                </span>
                              ) : null}
                            </span>
                            {item.detail ? (
                              <span className="mt-0.5 block truncate text-[0.8125rem] leading-5 text-muted-foreground">
                                {item.detail}
                              </span>
                            ) : null}
                          </span>
                          <span className="flex items-center gap-2 sm:gap-3">
                            {item.open ? (
                              <span className="inline-flex items-center gap-1 rounded-full border border-destructive/40 bg-destructive/10 px-2 py-0.5 text-[0.6rem] font-semibold uppercase tracking-[0.08em] text-destructive">
                                <span
                                  className="h-1.5 w-1.5 rounded-full bg-destructive"
                                  aria-hidden="true"
                                />
                                Ongoing
                              </span>
                            ) : null}
                            <span className="hidden rounded-full border border-border bg-surface-muted px-2 py-0.5 text-[0.62rem] font-semibold uppercase tracking-[0.08em] text-muted-foreground sm:inline-flex">
                              {kindLabels[item.kind] ?? item.kind}
                            </span>
                            {item.at ? (
                              <time
                                className="w-10 text-right text-xs tabular text-muted-foreground"
                                dateTime={item.at}
                              >
                                {item.at.slice(11, 16)}
                              </time>
                            ) : (
                              <span className="w-10" aria-hidden="true" />
                            )}
                            <ChevronDown
                              className={cn(
                                "h-4 w-4 shrink-0 text-muted-foreground transition-transform duration-fast",
                                expanded && "rotate-180",
                              )}
                              aria-hidden="true"
                            />
                          </span>
                        </button>
                        {expanded ? (
                          <div className="border-t border-border/70 bg-surface-muted/30 px-4 py-4 sm:px-5">
                            {item.detail ? (
                              <p className="whitespace-pre-wrap text-sm leading-6 text-foreground">
                                {item.detail}
                              </p>
                            ) : (
                              <p className="text-sm text-muted-foreground">
                                No extra detail was recorded for this event.
                              </p>
                            )}
                            <dl className="mt-4 grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4">
                              <MetaField label="Type" value={kindLabels[item.kind] ?? item.kind} />
                              <MetaField label="Category" value={meta.label} />
                              <MetaField
                                label="Status"
                                value={item.open ? "Ongoing" : "Closed"}
                              />
                              <MetaField label="Reported" value={fullWhen(item.at)} />
                            </dl>
                            <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-border/60 pt-3">
                              <span
                                className="font-mono text-[0.65rem] text-muted-foreground"
                                title={item.id}
                              >
                                Ref {item.id.length > 12 ? `${item.id.slice(0, 12)}…` : item.id}
                              </span>
                              {link ? (
                                <Link
                                  to={link.to}
                                  className="inline-flex items-center gap-1 text-xs font-semibold text-primary transition duration-fast ease-out hover:underline"
                                >
                                  {link.label}
                                  <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                                </Link>
                              ) : null}
                            </div>
                          </div>
                        ) : null}
                      </article>
                    </li>
                  );
                })}
              </ul>
            </section>
          ))}
        </div>
      )}
    </div>
  );
}
