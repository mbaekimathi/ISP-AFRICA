import { PackageOpen } from "lucide-react";
import type { CSSProperties, ReactNode } from "react";
import { PageHeader } from "@/components/ui/DetailGrid";
import { EmptyState } from "@/components/ui/EmptyState";
import { usePageMeta } from "@/hooks/usePageMeta";

export function SectionPage({
  title,
  description,
  icon,
}: {
  title: string;
  description?: string;
  icon?: ReactNode;
}) {
  usePageMeta(`${title} — ISP CENTRIC`, `${title} in ISP CENTRIC.`);

  return (
    <div className="page-shell py-6 sm:py-8">
      <PageHeader title={title} />
      <section className="hero-panel animate-rise p-5 sm:p-7">
        <div className="flex items-center gap-4">
          <span className="icon-tile icon-tile-primary h-12 w-12 rounded-2xl" aria-hidden="true">
            {icon ?? <PackageOpen className="h-6 w-6" />}
          </span>
          <div className="min-w-0">
            <p className="text-xs font-semibold uppercase tracking-[0.16em] text-accent">Workspace</p>
            <p className="mt-0.5 text-xl font-bold tracking-tight sm:text-2xl" aria-hidden="true">
              {title}
            </p>
            {description ? <p className="mt-1 text-sm text-muted-foreground">{description}</p> : null}
          </div>
        </div>
      </section>
      <div className="mt-5 animate-rise" style={{ "--rise-delay": "80ms" } as CSSProperties}>
        <EmptyState
          icon={icon ?? <PackageOpen />}
          title="Nothing here yet"
          description="This section is still being set up — anything assigned to you will appear here."
        />
      </div>
    </div>
  );
}
