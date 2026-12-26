import type { Meta, StoryObj } from "@storybook/react-vite";
import { Button } from "../Button/Button";
import { Popover, PopoverContent, PopoverTrigger } from "./Popover";

const meta: Meta = {
  title: "Primitives/Popover",
  tags: ["autodocs"],
};

export default meta;
type Story = StoryObj;

export const Default: Story = {
  render: () => (
    <Popover defaultOpen>
      <PopoverTrigger asChild>
        <Button variant="secondary" size="sm">
          Open Markup Popover
        </Button>
      </PopoverTrigger>
      <PopoverContent>
        <p className="text-sm font-semibold">Range 2025-01-15 to 2025-02-01</p>
        <p className="mt-1 text-xs text-[var(--ma-text-secondary)]">
          Anchored contextual review note synced to host context.
        </p>
      </PopoverContent>
    </Popover>
  ),
};
