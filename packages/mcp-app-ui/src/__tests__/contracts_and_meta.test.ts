import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import {
  auditReadyDualFuelFixture,
  exploratoryPartialSyracuseFixture,
  toolErrorStateFixture,
} from "../fixtures";

const ROOT = resolve(process.cwd());

const EXPECTED_PRIMITIVES = [
  "Button",
  "Badge",
  "Tabs",
  "Tooltip",
  "Popover",
  "Banner",
  "Table",
  "ScrollArea",
];

const EXPECTED_COMPONENTS = [
  "AuditStatusBanner",
  "TimeSeriesMarkupBoard",
  "BillTableInspector",
  "MarkupAskPopover",
];

const EXPECTED_SHELLS = ["InlineSummaryCard", "FullscreenReviewBoard"];

const FORBIDDEN_EXPLORATORY_KEYS = new Set([
  "savings",
  "avoided_kwh",
  "savings_pct",
  "counterfactual_kwh",
  "cost_saved",
  "co2_saved_kg",
  "dual_fuel_summary",
  "net_avoided_kwh",
  "net_cost_saved",
  "net_co2_saved_kg",
]);

function collectKeys(obj: unknown, found = new Set<string>()): Set<string> {
  if (Array.isArray(obj)) {
    obj.forEach((item) => collectKeys(item, found));
  } else if (obj && typeof obj === "object") {
    for (const [k, v] of Object.entries(obj)) {
      found.add(k);
      collectKeys(v, found);
    }
  }
  return found;
}

describe("Agent accessibility contracts (.meta.json)", () => {
  const entries = [
    ...EXPECTED_PRIMITIVES.map((n) => ({ name: n, dir: `src/primitives/${n}` })),
    ...EXPECTED_COMPONENTS.map((n) => ({ name: n, dir: `src/components/${n}` })),
    ...EXPECTED_SHELLS.map((n) => ({ name: n, dir: `src/shells/${n}` })),
  ];

  it("ships valid .meta.json for all 8 primitives, 4 components, and 2 shells", () => {
    for (const { name, dir } of entries) {
      const metaPath = resolve(ROOT, dir, `${name}.meta.json`);
      expect(existsSync(metaPath), `Missing ${metaPath}`).toBe(true);
      const parsed = JSON.parse(readFileSync(metaPath, "utf8")) as Record<string, unknown>;
      expect(parsed["name"]).toBe(name);
      expect(Array.isArray(parsed["ariaRoles"])).toBe(true);
      expect(Array.isArray(parsed["keyboardInteractions"])).toBe(true);
      expect(Array.isArray(parsed["allowedTokens"])).toBe(true);
      expect(typeof parsed["wcagContrast"]).toBe("string");
      expect(Array.isArray(parsed["props"])).toBe(true);
    }
  });
});

describe("Mock fixtures match contracts/ invariants", () => {
  it("audit_ready_dual_fuel.json passes math consistency checks", () => {
    const { report, nre_result } = auditReadyDualFuelFixture;
    expect(report.goodness_of_fit.passes_ashrae_g14).toBe(true);
    expect(report.grounding_passed).toBe(true);
    expect(report.savings.avoided_kwh).toBeCloseTo(
      report.savings.counterfactual_kwh - report.savings.actual_kwh,
      4,
    );
    const dual = report.dual_fuel_summary;
    expect(dual).toBeTruthy();
    if (dual) {
      expect(dual.net_counterfactual_kwh).toBeCloseTo(
        dual.electricity_savings.counterfactual_kwh + dual.gas_savings.counterfactual_kwh,
        4,
      );
      expect(dual.net_actual_kwh).toBeCloseTo(
        dual.electricity_savings.actual_kwh + dual.gas_savings.actual_kwh,
        4,
      );
      expect(dual.net_avoided_kwh).toBeCloseTo(
        dual.net_counterfactual_kwh - dual.net_actual_kwh,
        4,
      );
      expect(dual.net_cost_saved).toBeCloseTo(
        (dual.electricity_savings.cost_saved ?? 0) + (dual.gas_savings.cost_saved ?? 0),
        2,
      );
      expect(dual.net_co2_saved_kg).toBeCloseTo(
        (dual.electricity_savings.co2_saved_kg ?? 0) + (dual.gas_savings.co2_saved_kg ?? 0),
        2,
      );
    }
    expect(nre_result.nre_detected).toBe(true);
    expect(report.slope_break_diagnostic?.detected).toBe(true);
  });

  it("exploratory_partial_syracuse.json is fail-closed with zero savings keys", () => {
    const { exploratory, exports: artifactExports } = exploratoryPartialSyracuseFixture;
    expect(exploratory.audit_status).toBe("NOT_AUDIT_READY");
    expect(exploratory.warning_banner).toBe("NOT AUDIT-READY — INSUFFICIENT BASELINE DATA");
    expect(exploratory.export_certified_report_allowed).toBe(false);
    expect(exploratory.missing_month_bands).toEqual(["2022-07", "2022-08"]);
    expect(exploratory.meter_profile.sufficiency.passed).toBe(false);
    expect(artifactExports.every((e) => e.ready === false)).toBe(true);

    const keys = collectKeys(exploratory);
    for (const forbidden of FORBIDDEN_EXPLORATORY_KEYS) {
      expect(keys.has(forbidden), `Forbidden savings key leaked: ${forbidden}`).toBe(false);
    }
  });

  it("tool_error_state.json encodes structured error diagnostics", () => {
    expect(toolErrorStateFixture.status).toBe("error");
    expect(toolErrorStateFixture.error_code.length).toBeGreaterThan(0);
    expect(toolErrorStateFixture.remediation_steps.length).toBeGreaterThan(0);
  });
});
