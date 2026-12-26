import type { Meta, StoryObj } from "@storybook/react-vite";
import { Banner } from "./Banner";

const meta: Meta<typeof Banner> = {
  title: "Primitives/Banner",
  component: Banner,
  tags: ["autodocs"],
};

export default meta;
type Story = StoryObj<typeof Banner>;

export const InfoBanner: Story = {
  args: {
    variant: "info",
    title: "Read-Only Pre-Audit Board",
    children: "Flags are persisted eagerly to logs/pre_audit_flags.json without altering raw utility files.",
  },
};

export const WarningBanner: Story = {
  args: {
    variant: "warning",
    title: "Cold-Climate Slope Break Detected (< -15 °C)",
    children: "Slope steepens 2.09x below -15.8 °C. Review auxiliary heating operation.",
  },
};

export const AuditFailBanner: Story = {
  args: {
    variant: "audit-fail",
    nonDismissible: true,
    title: "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA",
    children: "Missing full calendar months: 2022-07, 2022-08. Certified exports locked (403).",
  },
};
