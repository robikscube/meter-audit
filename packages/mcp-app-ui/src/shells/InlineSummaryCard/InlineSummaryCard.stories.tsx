import type { Meta, StoryObj } from "@storybook/react-vite";
import {
  auditReadyDualFuelFixture,
  exploratoryPartialSyracuseFixture,
  toolErrorStateFixture,
} from "../../fixtures";
import { InlineSummaryCard } from "./InlineSummaryCard";

const meta: Meta<typeof InlineSummaryCard> = {
  title: "Shells/InlineSummaryCard",
  component: InlineSummaryCard,
  tags: ["autodocs"],
};

export default meta;
type Story = StoryObj<typeof InlineSummaryCard>;

export const AuditReadyDualFuel: Story = {
  args: {
    data: auditReadyDualFuelFixture,
    onExpand: () => console.info("ui/request-display-mode: fullscreen"),
  },
};

export const ExploratoryPartialSyracuse: Story = {
  args: {
    data: exploratoryPartialSyracuseFixture,
    onExpand: () => console.info("ui/request-display-mode: fullscreen"),
  },
};

export const SkeletonLoading: Story = {
  args: {
    loading: true,
  },
};

export const ToolError: Story = {
  args: {
    data: toolErrorStateFixture,
    onRetry: () => console.info("Retry profile_meter_file"),
  },
};
