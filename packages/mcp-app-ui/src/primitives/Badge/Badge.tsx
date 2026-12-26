import type { HTMLAttributes, ReactNode } from "react";
import { cn } from "../../utils/cn";

export type BadgeVariant = "neutral" | "pass" | "nre" | "gap" | "fail" | "markup";

export interface BadgeProps extends HTMLAttributes<HTMLSpanElement> {
  variant?: BadgeVariant;
  icon?: ReactNode;
}

const variantClasses: Record<BadgeVariant, string> = {
  neutral:
    "bg-[var(--ma-bg-subtle)] text-[var(--ma-text-primary)] border border-[var(--ma-border-strong)]",
  pass:
    "bg-[var(--ma-bg-subtle)] text-[var(--ma-text-primary)] border border-[var(--ma-data-actual)]",
  nre:
    "bg-[var(--ma-data-nre-bg)] text-[var(--ma-text-primary)] border border-[var(--ma-data-nre)]",
  gap:
    "bg-[var(--ma-data-gap-fill)] text-[var(--ma-text-primary)] border border-dashed border-[var(--ma-data-gap-stroke)]",
  fail:
    "bg-[var(--ma-audit-fail-bg)] text-[var(--ma-audit-fail-text)] border border-[var(--ma-audit-fail)]",
  markup:
    "bg-[var(--ma-markup-fill)] text-[var(--ma-text-primary)] border border-[var(--ma-markup-accent)]",
};

export function Badge({
  variant = "neutral",
  icon,
  className,
  children,
  ...props
}: BadgeProps) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-[var(--ma-radius-sm)] px-2 py-0.5 text-xs font-medium leading-4 whitespace-nowrap",
        variantClasses[variant],
        className,
      )}
      {...props}
    >
      {icon ? (
        <span aria-hidden="true" className="inline-flex shrink-0 items-center">
          {icon}
        </span>
      ) : null}
      <span>{children}</span>
    </span>
  );
}
