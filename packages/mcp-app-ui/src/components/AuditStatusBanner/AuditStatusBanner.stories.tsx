import type { Meta, StoryObj } from "@storybook/react-vite";
import {
  auditReadyDualFuelFixture,
  exploratoryPartialSyracuseFixture,
} from "../../fixtures";
import { AuditStatusBanner } from "./AuditStatusBanner";

const meta: Meta<typeof AuditStatusBanner> = {
  title: "Components/AuditStatusBanner",
  component: AuditStatusBanner,
  tags: ["autodocs"],
};

export default meta;
type Story = StoryObj<typeof AuditStatusBanner>;

export const AshraePass: Story = {
  args: {
    mode: "audit_ready",
    goodnessOfFit: auditReadyDualFuelFixture.report.goodness_of_fit,
  },
};

export const ExploratoryFailClosed: Story = {
  args: {
    mode: "exploratory",
    exploratory: exploratoryPartialSyracuseFixture.exploratory,
  },
};

export const ExploratoryFrench: Story = {
  args: {
    mode: "exploratory",
    exploratory: exploratoryPartialSyracuseFixture.exploratory,
    locale: "fr",
  },
};
