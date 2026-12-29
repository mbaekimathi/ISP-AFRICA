import * as Dialog from "@radix-ui/react-dialog";
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

type DialogHeaderTone = "primary" | "accent" | "success" | "warning" | "info" | "danger";

/**
 * Standard header for modal dialogs: tinted icon tile + title + description.
 * Uses the Radix Title/Description primitives, so it must render inside
 * Dialog.Content.
 */
export function DialogHeader({
  icon,
  tone = "primary",
  title,
  description,
}: {
  icon?: ReactNode;
  tone?: DialogHeaderTone;
  title: ReactNode;
  description?: ReactNode;
}) {
  return (
    <div className="flex items-start gap-3.5">
      {icon ? (
        <span className={cn("icon-tile h-11 w-11", `icon-tile-${tone}`)} aria-hidden="true">
          {icon}
        </span>
      ) : null}
      <div className="min-w-0">
        <Dialog.Title className="text-base font-semibold tracking-tight text-foreground">{title}</Dialog.Title>
        {description ? (
          <Dialog.Description className="mt-1 text-sm leading-6 text-muted-foreground">
            {description}
          </Dialog.Description>
        ) : null}
      </div>
    </div>
  );
}

/**
 * Section divider inside dialog forms — accent tick + uppercase label,
 * replaces the ad-hoc `border-t` + label pattern.
 */
export function FormSection({ title, hint, children }: { title: string; hint?: string; children?: ReactNode }) {
  return (
    <div className="border-t border-border/80 pt-4">
      <p className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.14em] text-muted-foreground">
        <span className="h-1.5 w-1.5 rounded-full bg-accent" aria-hidden="true" />
        {title}
      </p>
      {hint ? <p className="mt-1 text-sm text-muted-foreground">{hint}</p> : null}
      {children}
    </div>
  );
}
