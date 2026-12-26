import { Slot } from "@radix-ui/react-slot";
import { forwardRef, type ButtonHTMLAttributes } from "react";
import { cn } from "../../utils/cn";

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";
export type ButtonSize = "sm" | "md";

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  asChild?: boolean;
}

const variantClasses: Record<ButtonVariant, string> = {
  primary:
    "bg-[var(--ma-text-primary)] text-[var(--ma-bg-surface)] border border-transparent hover:opacity-90",
  secondary:
    "bg-[var(--ma-bg-subtle)] text-[var(--ma-text-primary)] border border-[var(--ma-border-strong)] hover:bg-[var(--ma-bg-elevated)]",
  ghost:
    "bg-transparent text-[var(--ma-text-primary)] border border-transparent hover:bg-[var(--ma-bg-subtle)]",
  danger:
    "bg-[var(--ma-audit-fail-bg)] text-[var(--ma-audit-fail-text)] border border-[var(--ma-audit-fail)] hover:opacity-90",
};

const sizeClasses: Record<ButtonSize, string> = {
  sm: "h-7 px-2.5 text-xs gap-1.5",
  md: "h-9 px-3.5 text-sm gap-2",
};

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(
  (
    {
      variant = "secondary",
      size = "md",
      asChild = false,
      type = "button",
      className,
      ...props
    },
    ref,
  ) => {
    const Comp = asChild ? Slot : "button";
    return (
      <Comp
        ref={ref}
        type={asChild ? undefined : type}
        className={cn(
          "inline-flex shrink-0 items-center justify-center rounded-[var(--ma-radius-sm)] font-medium transition-opacity",
          "disabled:cursor-not-allowed disabled:opacity-50",
          "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ma-focus-ring)]",
          variantClasses[variant],
          sizeClasses[size],
          className,
        )}
        {...props}
      />
    );
  },
);

Button.displayName = "Button";
