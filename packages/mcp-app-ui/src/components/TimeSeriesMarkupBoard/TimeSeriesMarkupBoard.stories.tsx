import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import {
  auditReadyDualFuelFixture,
  exploratoryPartialSyracuseFixture,
} from "../../fixtures";
import type { PreAuditFlag, TimeSeriesPlotPoint } from "../../types/contracts";
import { TimeSeriesMarkupBoard } from "./TimeSeriesMarkupBoard";

const meta: Meta<typeof TimeSeriesMarkupBoard> = {
  title: "Components/TimeSeriesMarkupBoard",
  component: TimeSeriesMarkupBoard,
  tags: ["autodocs"],
};

export default meta;
type Story = StoryObj<typeof TimeSeriesMarkupBoard>;

function AuditReadyBoard() {
  const [flags, setFlags] = useState<PreAuditFlag[]>([]);
  return (
    <TimeSeriesMarkupBoard
      mode="audit_ready"
      siteId={auditReadyDualFuelFixture.report.site_id}
      series={auditReadyDualFuelFixture.series}
      nreChangePoints={auditReadyDualFuelFixture.nre_result.change_points}
      slopeBreak={auditReadyDualFuelFixture.report.slope_break_diagnostic}
      flags={flags}
      onAskAi={(p) => console.info("Ask AI", p)}
      onSaveFlag={(f) => setFlags((prev) => [...prev, f])}
    />
  );
}

const syracuseSeries: readonly TimeSeriesPlotPoint[] =
  exploratoryPartialSyracuseFixture.exploratory.raw_points.map((pt) => ({
    date: pt.timestamp.slice(0, 10),
    label: pt.timestamp.slice(0, 7),
    actual_kwh: pt.observed_value,
    temperature_c: pt.temperature_c ?? null,
    zero_classification: pt.zero_classification ?? null,
  }));

function ExploratoryBoard() {
  const [flags, setFlags] = useState<PreAuditFlag[]>([]);
  return (
    <TimeSeriesMarkupBoard
      mode="exploratory"
      siteId={exploratoryPartialSyracuseFixture.exploratory.site_id}
      series={syracuseSeries}
      dateGaps={exploratoryPartialSyracuseFixture.exploratory.date_gaps}
      missingMonthBands={exploratoryPartialSyracuseFixture.exploratory.missing_month_bands}
      flags={flags}
      onAskAi={(p) => console.info("Ask AI", p)}
      onSaveFlag={(f) => setFlags((prev) => [...prev, f])}
    />
  );
}

export const AuditReadyDualFuel: Story = {
  render: () => <AuditReadyBoard />,
};

export const ExploratoryPartialSyracuse: Story = {
  render: () => <ExploratoryBoard />,
};
