import { useMemo, useState } from "react";
import { Bell, CheckCheck, ChevronDown, type LucideIcon } from "lucide-react";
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
        <div className="overflow-hidden rounded-2xl border border-border bg-surface shadow-xs">
          {groups.map((group, index) => (
            <section key={group.label} className={index > 0 ? "border-t border-border" : undefined}>
              <header className="flex items-center justify-between gap-3 border-b border-border/70 bg-surface-muted/40 px-4 py-2 sm:px-5">
                <h3 className="text-[0.65rem] font-semibold uppercase tracking-[0.14em] text-muted-foreground">
                  {group.label}
                </h3>
                <span className="rounded-full bg-foreground/[0.06] px-2 py-0.5 text-[0.62rem] font-bold tabular text-muted-foreground">
                  {group.rows.length}
                </span>
              </header>
              <ul className="divide-y divide-border/60">
                {group.rows.map((item) => {
                  const expanded = expandedIds.has(item.id);
                  const meta = categories[categoryOf(item.kind)];
                  const Icon = meta.icon;
                  return (
                    <li key={item.id}>
                      <button
                        type="button"
                        onClick={() => toggleItem(item)}
                        aria-expanded={expanded}
                        className={cn(
                          "relative grid w-full grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-3 px-4 py-3 text-left transition-colors duration-fast ease-out sm:gap-x-4 sm:px-5",
                          item.read
                            ? "hover:bg-surface-muted/50"
                            : "bg-primary/[0.05] hover:bg-primary/[0.08]",
                        )}
                      >
                        {!item.read ? (
                          <span
                            className="absolute inset-y-0 left-0 w-[3px] bg-primary"
                            aria-hidden="true"
                          />
                        ) : null}
                        <span
                          className={cn(
                            "flex h-10 w-10 items-center justify-center rounded-xl",
                            meta.chip,
                          )}
                        >
                          <Icon className="h-[1.1rem] w-[1.1rem]" aria-hidden="true" />
                        </span>
                        <span className="min-w-0">
                          <span className="flex items-center gap-2">
                            <span
                              className={cn(
                                "truncate text-sm text-foreground",
                                item.read ? "font-medium" : "font-semibold",
                              )}
                            >
                              {item.subject}
                            </span>
                            {!item.read ? (
                              <span
                                className="h-1.5 w-1.5 shrink-0 rounded-full bg-primary"
                                aria-hidden="true"
                              />
                            ) : null}
                          </span>
                          {item.detail ? (
                            <span
                              className={cn(
                                "mt-0.5 block text-[0.8125rem] leading-5 text-muted-foreground",
                                expanded ? "whitespace-pre-wrap" : "truncate",
                              )}
                            >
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
