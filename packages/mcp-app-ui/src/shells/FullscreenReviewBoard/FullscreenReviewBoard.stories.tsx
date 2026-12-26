import type { Meta, StoryObj } from "@storybook/react-vite";
import {
  auditReadyDualFuelFixture,
  exploratoryPartialSyracuseFixture,
  toolErrorStateFixture,
} from "../../fixtures";
import type { PreAuditFlag } from "../../types/contracts";
import { FullscreenReviewBoard } from "./FullscreenReviewBoard";

const meta: Meta<typeof FullscreenReviewBoard> = {
  title: "Shells/FullscreenReviewBoard",
  component: FullscreenReviewBoard,
  tags: ["autodocs"],
};

export default meta;
type Story = StoryObj<typeof FullscreenReviewBoard>;

const sampleFlags: readonly PreAuditFlag[] = [
  {
    flag_id: "flag-seed-1",
    target_type: "chart_range",
    target_id: "range-2025-03",
    target_label: "2025-03-01 to 2025-03-31",
    start_date: "2025-03-01",
    end_date: "2025-03-31",
    category: "nre",
    note: "Confirm spring commissioning schedule dates with site engineer.",
    created_at: "2025-11-15T14:32:00Z",
    source_file: "logs/pre_audit_flags.json",
  },
];

export const AuditReadyDualFuel: Story = {
  args: {
    data: auditReadyDualFuelFixture,
    initialFlags: sampleFlags,
    onExitFullscreen: () => console.info("ui/request-display-mode: inline"),
  },
};

export const ExploratoryPartialSyracuse: Story = {
  args: {
    data: exploratoryPartialSyracuseFixture,
    onExitFullscreen: () => console.info("ui/request-display-mode: inline"),
  },
};

export const ToolError: Story = {
  args: {
    data: toolErrorStateFixture,
    onExitFullscreen: () => console.info("ui/request-display-mode: inline"),
  },
};
