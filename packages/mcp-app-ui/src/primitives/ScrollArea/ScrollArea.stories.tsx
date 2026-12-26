import type { Meta, StoryObj } from "@storybook/react-vite";
import { ScrollArea } from "./ScrollArea";

const meta: Meta = {
  title: "Primitives/ScrollArea",
  tags: ["autodocs"],
};

export default meta;
type Story = StoryObj;

export const Default: Story = {
  render: () => (
    <ScrollArea className="h-36 w-64 rounded-[var(--ma-radius-md)] border border-[var(--ma-border-subtle)] bg-[var(--ma-bg-surface)] p-3">
      <ul className="space-y-2 text-xs text-[var(--ma-text-primary)]">
        {Array.from({ length: 12 }, (_, i) => (
          <li key={i} className="ma-tabular border-b border-[var(--ma-border-subtle)] pb-1">
            Pre-Audit Flag #{i + 1} — 2025-{String((i % 12) + 1).padStart(2, "0")}
          </li>
        ))}
      </ul>
    </ScrollArea>
  ),
};
