import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import {
  auditReadyDualFuelFixture,
  exploratoryPartialSyracuseFixture,
} from "../../fixtures";
import type { PreAuditFlag } from "../../types/contracts";
import { BillTableInspector } from "./BillTableInspector";

const meta: Meta<typeof BillTableInspector> = {
  title: "Components/BillTableInspector",
  component: BillTableInspector,
  tags: ["autodocs"],
};

export default meta;
type Story = StoryObj<typeof BillTableInspector>;

function DualFuelTable() {
  const [flags, setFlags] = useState<PreAuditFlag[]>([]);
  return (
    <BillTableInspector
      siteId={auditReadyDualFuelFixture.report.site_id}
      auditStatus="AUDIT_READY"
      rows={auditReadyDualFuelFixture.bill_rows}
      flags={flags}
      onAskAi={(p) => console.info("Ask AI", p)}
      onSaveFlag={(f) => setFlags((prev) => [...prev, f])}
    />
  );
}

function SyracuseTable() {
  const [flags, setFlags] = useState<PreAuditFlag[]>([]);
  return (
    <BillTableInspector
      siteId={exploratoryPartialSyracuseFixture.exploratory.site_id}
      auditStatus="NOT_AUDIT_READY"
      rows={exploratoryPartialSyracuseFixture.bill_rows}
      flags={flags}
      onAskAi={(p) => console.info("Ask AI", p)}
      onSaveFlag={(f) => setFlags((prev) => [...prev, f])}
    />
  );
}

export const AuditReadyDualFuel: Story = {
  render: () => <DualFuelTable />,
};

export const ExploratorySyracuseGaps: Story = {
  render: () => <SyracuseTable />,
};
