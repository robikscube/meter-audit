import * as PopoverPrimitive from "@radix-ui/react-popover";
import type { ComponentPropsWithoutRef } from "react";
import { cn } from "../../utils/cn";

export const Popover = PopoverPrimitive.Root;
export const PopoverTrigger = PopoverPrimitive.Trigger;
export const PopoverAnchor = PopoverPrimitive.Anchor;
export const PopoverClose = PopoverPrimitive.Close;

export function PopoverContent({
  align = "start",
  sideOffset = 8,
  className,
  ...props
}: ComponentPropsWithoutRef<typeof PopoverPrimitive.Content>) {
  return (
    <PopoverPrimitive.Portal>
      <PopoverPrimitive.Content
        align={align}
        sideOffset={sideOffset}
        className={cn(
          "z-50 w-80 max-w-[calc(100vw-2rem)] rounded-[var(--ma-radius-md)] border border-[var(--ma-border-strong)]",
          "bg-[var(--ma-bg-elevated)] p-3.5 text-[var(--ma-text-primary)] shadow-md",
          "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ma-focus-ring)]",
          className,
        )}
        {...props}
      />
    </PopoverPrimitive.Portal>
  );
}
