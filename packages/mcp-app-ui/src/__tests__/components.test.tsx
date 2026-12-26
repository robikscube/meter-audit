import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { describe, expect, it, vi } from "vitest";
import { AuditStatusBanner } from "../components/AuditStatusBanner/AuditStatusBanner";
import { BillTableInspector } from "../components/BillTableInspector/BillTableInspector";
import { TimeSeriesMarkupBoard } from "../components/TimeSeriesMarkupBoard/TimeSeriesMarkupBoard";
import {
  auditReadyDualFuelFixture,
  exploratoryPartialSyracuseFixture,
  toolErrorStateFixture,
} from "../fixtures";
import { FullscreenReviewBoard } from "../shells/FullscreenReviewBoard/FullscreenReviewBoard";
import { InlineSummaryCard } from "../shells/InlineSummaryCard/InlineSummaryCard";

describe("AuditStatusBanner", () => {
  it("renders permanent non-dismissible crimson banner on exploratory runs", () => {
    render(
      <AuditStatusBanner
        mode="exploratory"
        exploratory={exploratoryPartialSyracuseFixture.exploratory}
      />,
    );
    const banner = screen.getByTestId("not-audit-ready-banner");
    expect(banner).toHaveAttribute("role", "alert");
    expect(banner).toHaveAttribute("data-non-dismissible", "true");
    expect(banner).toHaveTextContent("NOT AUDIT-READY — INSUFFICIENT BASELINE DATA");
    expect(banner).toHaveTextContent("2022-07, 2022-08");
    expect(screen.queryByRole("button", { name: /dismiss/i })).not.toBeInTheDocument();
  });

  it("renders compact ASHRAE G14 pass pill on audit-ready runs", () => {
    render(
      <AuditStatusBanner
        mode="audit_ready"
        goodnessOfFit={auditReadyDualFuelFixture.report.goodness_of_fit}
      />,
    );
    expect(screen.getByTestId("audit-status-pill")).toHaveTextContent("ASHRAE G14 PASS");
    expect(screen.getByTestId("audit-status-pill")).toHaveTextContent("10.21%");
  });
});

describe("TimeSeriesMarkupBoard", () => {
  it("hides counterfactual baseline on exploratory runs and renders gap bands", () => {
    const syracuseSeries = exploratoryPartialSyracuseFixture.exploratory.raw_points.map((pt) => ({
      date: pt.timestamp.slice(0, 10),
      label: pt.timestamp.slice(0, 7),
      actual_kwh: pt.observed_value,
      temperature_c: pt.temperature_c ?? null,
    }));

    const { container } = render(
      <TimeSeriesMarkupBoard
        mode="exploratory"
        siteId="SYRACUSE-341-1"
        series={syracuseSeries}
        dateGaps={exploratoryPartialSyracuseFixture.exploratory.date_gaps}
        missingMonthBands={exploratoryPartialSyracuseFixture.exploratory.missing_month_bands}
        onAskAi={vi.fn()}
        onSaveFlag={vi.fn()}
      />,
    );

    expect(container.querySelector('[data-series="actual"]')).toBeInTheDocument();
    expect(container.querySelector('[data-series="counterfactual"]')).not.toBeInTheDocument();
    expect(screen.getAllByTestId("gap-band").length).toBeGreaterThan(0);
  });

  it("supports keyboard markup popover Ask AI + Save Flag actions", async () => {
    const user = userEvent.setup();
    const onAskAi = vi.fn();
    const onSaveFlag = vi.fn();

    render(
      <TimeSeriesMarkupBoard
        mode="audit_ready"
        siteId="MTL-OFFICE-001"
        series={auditReadyDualFuelFixture.series}
        nreChangePoints={auditReadyDualFuelFixture.nre_result.change_points}
        slopeBreak={auditReadyDualFuelFixture.report.slope_break_diagnostic}
        onAskAi={onAskAi}
        onSaveFlag={onSaveFlag}
      />,
    );

    await user.click(screen.getByRole("button", { name: /markup range/i }));
    await user.type(screen.getByLabelText(/review note/i), "Check March chiller schedule");
    await user.click(screen.getByRole("button", { name: /save flag/i }));

    expect(onSaveFlag).toHaveBeenCalledTimes(1);
    expect(onSaveFlag.mock.calls[0]?.[0]?.source_file).toBe("logs/pre_audit_flags.json");

    await user.click(screen.getByRole("button", { name: /markup range/i }));
    await user.click(screen.getByRole("button", { name: /ask ai/i }));
    expect(onAskAi).toHaveBeenCalledTimes(1);
    expect(onAskAi.mock.calls[0]?.[0]?.context_json.audit_status).toBe("AUDIT_READY");
  });
});

describe("BillTableInspector", () => {
  it("paginates rows and saves row-level pre-audit flags", async () => {
    const user = userEvent.setup();
    const onSaveFlag = vi.fn();

    render(
      <BillTableInspector
        siteId="MTL-OFFICE-001"
        auditStatus="AUDIT_READY"
        rows={auditReadyDualFuelFixture.bill_rows}
        pageSize={6}
        onAskAi={vi.fn()}
        onSaveFlag={onSaveFlag}
      />,
    );

    expect(screen.getByText(/Page 1 \/ 3/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /next page/i }));
    expect(screen.getByText(/Page 2 \/ 3/)).toBeInTheDocument();

    const flagButtons = screen.getAllByRole("button", { name: /flag /i });
    const firstFlag = flagButtons[0];
    expect(firstFlag).toBeDefined();
    if (firstFlag) {
      await user.click(firstFlag);
    }
    await user.click(screen.getByRole("button", { name: /save flag/i }));
    expect(onSaveFlag).toHaveBeenCalledTimes(1);
  });
});

describe("Shells & axe-core DOM checks", () => {
  it("InlineSummaryCard handles loading, error, exploratory, and audit-ready states", async () => {
    const { container, rerender } = render(<InlineSummaryCard loading />);
    expect(screen.getByLabelText(/loading pre-audit summary/i)).toHaveAttribute("aria-busy", "true");

    rerender(<InlineSummaryCard data={toolErrorStateFixture} onRetry={vi.fn()} />);
    expect(screen.getByText(/SCHEMA_TIMESTAMP_UNPARSEABLE/)).toBeInTheDocument();

    rerender(<InlineSummaryCard data={exploratoryPartialSyracuseFixture} onExpand={vi.fn()} />);
    expect(screen.getByTestId("not-audit-ready-banner")).toBeInTheDocument();
    expect(screen.queryByText(/Avoided kWh/i)).not.toBeInTheDocument();

    rerender(<InlineSummaryCard data={auditReadyDualFuelFixture} onExpand={vi.fn()} />);
    expect(screen.getByText("237,100")).toBeInTheDocument();

    const results = await axe.run(container, {
      rules: { "color-contrast": { enabled: false } }, // Real computed contrast verified in Chromium script
    });
    const severe = results.violations.filter((v) => v.impact === "critical" || v.impact === "serious");
    expect(severe).toEqual([]);
  });

  it("FullscreenReviewBoard locks certified exports on exploratory runs and supports 3 tabs", async () => {
    const user = userEvent.setup();
    render(<FullscreenReviewBoard data={exploratoryPartialSyracuseFixture} />);

    expect(screen.getByTestId("not-audit-ready-banner")).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: /report & export preview/i }));
    expect(screen.getByTestId("export-btn-pdf")).toBeDisabled();
    expect(screen.getByTestId("export-btn-retscreen")).toBeDisabled();
    expect(screen.getByTestId("export-btn-bundle")).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "FR" }));
    expect(screen.getByText(/RAPPORT CERTIFIÉ BLOQUÉ/i)).toBeInTheDocument();
  });
});
