import type { ReactNode } from "react";
import { AlertCircle } from "lucide-react";
import { cn } from "@/lib/cn";

export function FormField({
  id,
  label,
  error,
  children,
  hint,
}: {
  id: string;
  label: string;
  error?: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <div className="grid gap-1.5">
      <label htmlFor={id} className="text-sm font-medium text-foreground">
        {label}
      </label>
      <div className={cn(error && "[&_.field]:border-destructive [&_.field]:bg-destructive-soft/20 [&_.field:focus-visible]:border-destructive")}>{children}</div>
      {hint && !error ? (
        <p id={`${id}-hint`} className="text-caption leading-5 text-muted-foreground">
          {hint}
        </p>
      ) : null}
      {error ? (
        <p id={`${id}-error`} className="flex items-center gap-1.5 text-sm font-medium text-destructive" role="alert">
          <AlertCircle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          {error}
        </p>
      ) : null}
    </div>
  );
}

const pickerTones = {
  success: "bg-success text-success-foreground shadow-xs",
  warning: "bg-warning text-warning-foreground shadow-xs",
  danger: "bg-destructive text-destructive-foreground shadow-xs",
  info: "bg-info text-info-foreground shadow-xs",
} as const;

export function FormPicker({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: { id: string; label: string; tone?: keyof typeof pickerTones }[];
  value: string;
  onChange: (id: string) => void;
}) {
  return (
    <div className="grid gap-1.5" role="tablist" aria-label={label}>
      <div className="flex gap-1 overflow-x-auto rounded-lg border border-border bg-surface-muted p-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
        {options.map((option) => {
          const selected = value === option.id;
          return (
            <button
              key={option.id}
              type="button"
              role="tab"
              aria-selected={selected}
              className={cn(
                "min-h-9 flex-1 shrink-0 whitespace-nowrap rounded-md px-3 text-sm font-medium transition duration-fast ease-out",
                selected
                  ? (option.tone && pickerTones[option.tone]) ||
                      "bg-surface text-foreground shadow-xs ring-1 ring-inset ring-border"
                  : "text-muted-foreground hover:bg-surface/60 hover:text-foreground",
              )}
              onClick={() => onChange(option.id)}
            >
              {option.label}
            </button>
          );
        })}
      </div>
    </div>
  );
}
