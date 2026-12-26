import type { HTMLAttributes, TableHTMLAttributes, TdHTMLAttributes, ThHTMLAttributes } from "react";
import { cn } from "../../utils/cn";

export function Table({ className, ...props }: TableHTMLAttributes<HTMLTableElement>) {
  return (
    <table
      className={cn(
        "w-full border-collapse text-left text-xs text-[var(--ma-text-primary)]",
        className,
      )}
      {...props}
    />
  );
}

export function TableHeader({ className, ...props }: HTMLAttributes<HTMLTableSectionElement>) {
  return (
    <thead
      className={cn(
        "sticky top-0 z-10 border-b border-[var(--ma-border-strong)] bg-[var(--ma-bg-subtle)] text-[var(--ma-text-secondary)]",
        className,
      )}
      {...props}
    />
  );
}

export function TableBody({ className, ...props }: HTMLAttributes<HTMLTableSectionElement>) {
  return <tbody className={cn("divide-y divide-[var(--ma-border-subtle)]", className)} {...props} />;
}

export interface TableRowProps extends HTMLAttributes<HTMLTableRowElement> {
  flagged?: boolean;
}

export function TableRow({ flagged = false, className, ...props }: TableRowProps) {
  return (
    <tr
      data-flagged={flagged ? "true" : undefined}
      className={cn(
        "transition-colors",
        flagged
          ? "bg-[var(--ma-markup-fill)] outline-1 outline-inset outline-[var(--ma-markup-accent)]"
          : "hover:bg-[var(--ma-bg-subtle)]",
        className,
      )}
      {...props}
    />
  );
}

export function TableHead({
  scope = "col",
  className,
  ...props
}: ThHTMLAttributes<HTMLTableCellElement>) {
  return (
    <th
      scope={scope}
      className={cn(
        "px-2.5 py-2 font-semibold whitespace-nowrap text-[var(--ma-text-secondary)]",
        className,
      )}
      {...props}
    />
  );
}

export function TableCell({ className, ...props }: TdHTMLAttributes<HTMLTableCellElement>) {
  return <td className={cn("px-2.5 py-2 align-middle", className)} {...props} />;
}
