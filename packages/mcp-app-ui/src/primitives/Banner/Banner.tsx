import { AlertTriangle, Info, ShieldAlert, X } from "lucide-react";
import type { HTMLAttributes, ReactNode } from "react";
import { cn } from "../../utils/cn";

export type BannerVariant = "info" | "warning" | "audit-fail";

export interface BannerProps extends HTMLAttributes<HTMLDivElement> {
  variant?: BannerVariant;
  title: string;
  nonDismissible?: boolean;
  onDismiss?: () => void;
  icon?: ReactNode;
}

const variantClasses: Record<BannerVariant, string> = {
  info: "bg-[var(--ma-bg-subtle)] text-[var(--ma-text-primary)] border-[var(--ma-border-strong)]",
  warning:
    "bg-[var(--ma-data-nre-bg)] text-[var(--ma-text-primary)] border-[var(--ma-data-nre)]",
  "audit-fail":
    "bg-[var(--ma-audit-fail-bg)] text-[var(--ma-audit-fail-text)] border-[var(--ma-audit-fail)]",
};

const defaultIcons: Record<BannerVariant, ReactNode> = {
  info: <Info className="h-4 w-4 shrink-0" />,
  warning: <AlertTriangle className="h-4 w-4 shrink-0 text-[var(--ma-data-nre)]" />,
  "audit-fail": <ShieldAlert className="h-4 w-4 shrink-0 text-[var(--ma-audit-fail)]" />,
};

export function Banner({
  variant = "info",
  title,
  nonDismissible = false,
  onDismiss,
  icon,
  children,
  className,
  ...props
}: BannerProps) {
  const role = variant === "audit-fail" ? "alert" : "status";
  return (
    <div
      role={role}
      aria-live={variant === "audit-fail" ? "assertive" : "polite"}
      data-non-dismissible={nonDismissible ? "true" : undefined}
      className={cn(
        "flex items-start gap-2.5 rounded-[var(--ma-radius-md)] border px-3 py-2.5 text-sm",
        variantClasses[variant],
        className,
      )}
      {...props}
    >
      <span aria-hidden="true" className="mt-0.5 shrink-0">
        {icon ?? defaultIcons[variant]}
      </span>
      <div className="min-w-0 flex-1">
        <p className="font-semibold leading-5 tracking-tight">{title}</p>
        {children ? <div className="mt-0.5 text-xs leading-4">{children}</div> : null}
      </div>
      {!nonDismissible && onDismiss ? (
        <button
          type="button"
          onClick={onDismiss}
          aria-label="Dismiss banner"
          className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-[var(--ma-radius-sm)] hover:opacity-75 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ma-focus-ring)]"
        >
          <X className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
      ) : null}
    </div>
  );
}
