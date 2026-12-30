"""Self-contained, zero-CDN, read-only SEP-1865 MCP App HTML review board renderer."""

from __future__ import annotations

from contracts.mcp_app import NOT_AUDIT_READY_BANNER, ReviewBoardPayload
from modules.mcp_app.csp import (
    MAX_INITIAL_PAYLOAD_BYTES,
    escape_json_for_html_script,
)

_BOARD_CSS = r"""
:root {
  color-scheme: light dark;

  /* Layer 1: Host-Adaptive Chrome (SEP-1865 Host Vars + Fallbacks) */
  --ma-bg-canvas: transparent;
  --ma-bg-surface: var(--color-background-primary, light-dark(#ffffff, #18181b));
  --ma-bg-subtle: var(--color-background-secondary, light-dark(#f4f4f5, #27272a));
  --ma-bg-elevated: var(--color-background-tertiary, light-dark(#ffffff, #27272a));
  --ma-text-primary: var(--color-text-primary, light-dark(#09090b, #fafafa));
  --ma-text-secondary: var(--color-text-secondary, light-dark(#52525b, #a1a1aa));
  --ma-text-muted: var(--color-text-tertiary, light-dark(#71717a, #71717a));
  --ma-border-subtle: var(--color-border-primary, light-dark(#e4e4e7, #3f3f46));
  --ma-border-strong: var(--color-border-secondary, light-dark(#d4d4d8, #52525b));
  --ma-focus-ring: var(
    --color-ring-primary,
    light-dark(oklch(0.55 0.22 255), oklch(0.72 0.18 255))
  );
  --ma-font-sans: var(--font-sans, ui-sans-serif, system-ui, -apple-system, sans-serif);
  --ma-font-mono: var(
    --font-mono,
    ui-monospace,
    SFMono-Regular,
    Menlo,
    Monaco,
    Consolas,
    monospace
  );
  --ma-radius-sm: var(--border-radius-sm, 4px);
  --ma-radius-md: var(--border-radius-md, 8px);
  --ma-radius-lg: var(--border-radius-lg, 12px);

  /* Layer 2: Strictly 6 High-Contrast OKLCH Domain Tokens */
  --ma-data-actual: light-dark(oklch(0.45 0.18 255), oklch(0.74 0.15 245));
  --ma-data-counterfactual: light-dark(oklch(0.48 0.02 255), oklch(0.78 0.02 255));
  --ma-data-gap: light-dark(oklch(0.58 0.02 255), oklch(0.62 0.02 255));
  --ma-data-gap-fill: light-dark(oklch(0.88 0.01 255 / 0.45), oklch(0.32 0.01 255 / 0.45));
  --ma-data-nre: light-dark(oklch(0.58 0.17 55), oklch(0.78 0.16 65));
  --ma-data-nre-bg: light-dark(oklch(0.95 0.05 70), oklch(0.28 0.06 60));
  --ma-audit-fail: light-dark(oklch(0.50 0.21 25), oklch(0.68 0.20 25));
  --ma-audit-fail-bg: light-dark(oklch(0.95 0.04 25), oklch(0.26 0.08 25));
  --ma-audit-fail-text: light-dark(oklch(0.38 0.18 25), oklch(0.92 0.06 25));
  --ma-markup-accent: light-dark(oklch(0.52 0.15 205), oklch(0.76 0.14 200));
  --ma-markup-fill: light-dark(oklch(0.65 0.14 205 / 0.14), oklch(0.76 0.14 200 / 0.18));
}

*,
*::before,
*::after {
  box-sizing: border-box;
}

[hidden] {
  display: none !important;
}

html,
body {
  margin: 0;
  padding: 0;
  background: transparent;
  color: var(--ma-text-primary);
  font-family: var(--ma-font-sans);
  font-size: 13px;
  line-height: 1.45;
  -webkit-font-smoothing: antialiased;
}

.ma-tabular {
  font-family: var(--ma-font-mono);
  font-variant-numeric: tabular-nums;
}

:focus-visible {
  outline: 2px solid var(--ma-focus-ring);
  outline-offset: 2px;
}

.ma-shell {
  width: 100%;
  border: 1px solid var(--ma-border-subtle);
  border-radius: var(--ma-radius-lg);
  background: var(--ma-bg-surface);
  color: var(--ma-text-primary);
  overflow: hidden;
}

.ma-shell[data-display-mode="inline"] {
  max-height: 320px;
}

.ma-shell[data-display-mode="fullscreen"] {
  min-height: 100vh;
  border-radius: 0;
  border: none;
  display: flex;
  flex-direction: column;
}

.ma-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 12px;
  font-weight: 600;
  font-size: 12px;
  border-bottom: 1px solid var(--ma-border-subtle);
}

.ma-banner-fail {
  background: var(--ma-audit-fail-bg);
  color: var(--ma-audit-fail-text);
  border-bottom: 2px solid var(--ma-audit-fail);
}

.ma-banner-ok {
  background: var(--ma-bg-subtle);
  color: var(--ma-text-primary);
}

.ma-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  border: 1px solid var(--ma-border-strong);
  background: var(--ma-bg-elevated);
  white-space: nowrap;
}

.ma-pill-fail {
  border-color: var(--ma-audit-fail);
  color: var(--ma-audit-fail-text);
  background: var(--ma-audit-fail-bg);
}

.ma-pill-nre {
  border-color: var(--ma-data-nre);
  background: var(--ma-data-nre-bg);
  color: var(--ma-text-primary);
}

.ma-pill-gap {
  border-color: var(--ma-data-gap);
  border-style: dashed;
  background: var(--ma-data-gap-fill);
  color: var(--ma-text-primary);
}

.ma-pill-flag {
  border-color: var(--ma-markup-accent);
  background: var(--ma-markup-fill);
  color: var(--ma-text-primary);
}

.ma-btn {
  appearance: none;
  border: 1px solid var(--ma-border-strong);
  background: var(--ma-bg-elevated);
  color: var(--ma-text-primary);
  border-radius: var(--ma-radius-sm);
  padding: 5px 10px;
  font-family: var(--ma-font-sans);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
}

.ma-btn:hover:not(:disabled) {
  background: var(--ma-bg-subtle);
}

.ma-btn:disabled {
  opacity: 0.48;
  cursor: not-allowed;
}

.ma-btn-primary {
  border-color: var(--ma-data-actual);
  color: var(--ma-data-actual);
  font-weight: 600;
}

.ma-btn-accent {
  border-color: var(--ma-markup-accent);
  background: var(--ma-markup-fill);
  color: var(--ma-text-primary);
  font-weight: 600;
}

.ma-inline-body {
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.ma-kpi-strip {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}

.ma-kpi-card {
  padding: 6px 8px;
  border: 1px solid var(--ma-border-subtle);
  border-radius: var(--ma-radius-md);
  background: var(--ma-bg-subtle);
  min-width: 0;
}

.ma-kpi-label {
  font-size: 11px;
  color: var(--ma-text-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.ma-kpi-value {
  font-family: var(--ma-font-mono);
  font-variant-numeric: tabular-nums;
  font-size: 14px;
  font-weight: 700;
  color: var(--ma-text-primary);
  margin-top: 2px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.ma-inline-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.ma-sparkline-wrap {
  flex: 1;
  min-width: 120px;
  height: 54px;
  border: 1px solid var(--ma-border-subtle);
  border-radius: var(--ma-radius-sm);
  background: var(--ma-bg-subtle);
  padding: 4px;
  overflow: hidden;
  display: flex;
  align-items: center;
}

.ma-sparkline-wrap .ma-chart-svg {
  width: 100%;
  height: 100%;
}

.ma-topbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--ma-border-subtle);
  background: var(--ma-bg-subtle);
}

.ma-topbar-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.ma-site-title {
  font-family: var(--ma-font-mono);
  font-weight: 700;
  font-size: 13px;
}

.ma-workspace {
  display: flex;
  flex: 1;
  min-height: 440px;
}

.ma-main-pane {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.ma-rail {
  width: 280px;
  flex-shrink: 0;
  border-left: 1px solid var(--ma-border-subtle);
  background: var(--ma-bg-subtle);
  padding: 10px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  overflow-y: auto;
}

.ma-rail[hidden] {
  display: none;
}

.ma-tablist {
  display: flex;
  gap: 2px;
  padding: 6px 12px 0;
  border-bottom: 1px solid var(--ma-border-subtle);
}

.ma-tab {
  appearance: none;
  border: 1px solid transparent;
  border-bottom: none;
  background: transparent;
  color: var(--ma-text-secondary);
  padding: 7px 12px;
  font-family: var(--ma-font-sans);
  font-size: 12px;
  font-weight: 600;
  border-radius: var(--ma-radius-sm) var(--ma-radius-sm) 0 0;
  cursor: pointer;
}

.ma-tab[aria-selected="true"] {
  background: var(--ma-bg-surface);
  color: var(--ma-text-primary);
  border-color: var(--ma-border-subtle);
  margin-bottom: -1px;
  padding-bottom: 8px;
}

.ma-tabpanel {
  padding: 12px;
  flex: 1;
  overflow: auto;
}

.ma-tabpanel[hidden] {
  display: none;
}

.ma-chart-card {
  border: 1px solid var(--ma-border-subtle);
  border-radius: var(--ma-radius-md);
  padding: 10px;
  background: var(--ma-bg-surface);
}

.ma-chart-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}

.ma-legend {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  font-size: 11px;
  color: var(--ma-text-secondary);
}

.ma-legend-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.ma-swatch {
  display: inline-block;
  width: 16px;
  height: 3px;
}

.ma-swatch-actual {
  background: var(--ma-data-actual);
}

.ma-swatch-cf {
  border-top: 2px dashed var(--ma-data-counterfactual);
  height: 0;
}

.ma-swatch-gap {
  width: 12px;
  height: 10px;
  border: 1px dashed var(--ma-data-gap);
  background: var(--ma-data-gap-fill);
}

.ma-swatch-nre {
  width: 9px;
  height: 9px;
  transform: rotate(45deg);
  background: var(--ma-data-nre);
}

.ma-swatch-markup {
  width: 12px;
  height: 10px;
  border: 2px solid var(--ma-markup-accent);
  background: var(--ma-markup-fill);
}

.ma-chart-stage {
  position: relative;
  width: 100%;
  user-select: none;
  touch-action: none;
  cursor: crosshair;
}

.ma-chart-readout {
  position: absolute;
  top: 6px;
  right: 10px;
  padding: 3px 8px;
  border-radius: var(--ma-radius-sm);
  border: 1px solid var(--ma-border-strong);
  background: var(--ma-bg-elevated);
  color: var(--ma-text-primary);
  font-family: var(--ma-font-mono);
  font-variant-numeric: tabular-nums;
  font-size: 11px;
  pointer-events: none;
  box-shadow: 0 1px 3px rgb(0 0 0 / 0.08);
}

.ma-chart-svg {
  width: 100%;
  height: auto;
  display: block;
}

.ma-range-bar {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 8px;
  padding: 8px 10px;
  border-top: 1px solid var(--ma-border-subtle);
  background: var(--ma-bg-subtle);
  border-radius: var(--ma-radius-sm);
  font-size: 12px;
}

.ma-range-track {
  position: relative;
  width: 100%;
  height: 10px;
  border-radius: 999px;
  background: var(--ma-bg-surface);
  border: 1px solid var(--ma-border-subtle);
  overflow: hidden;
  cursor: pointer;
}

.ma-range-track-highlight {
  position: absolute;
  top: 0;
  bottom: 0;
  background: var(--ma-markup-fill);
  border-left: 2px solid var(--ma-markup-accent);
  border-right: 2px solid var(--ma-markup-accent);
  transition: left 60ms linear, width 60ms linear, opacity 120ms ease;
  pointer-events: none;
}

.ma-range-track-highlight[data-mode="preview"] {
  opacity: 0.72;
  border-left-style: dashed;
  border-right-style: dashed;
}

.ma-range-track-highlight[data-mode="active"] {
  opacity: 1;
}

.ma-range-track-saved {
  position: absolute;
  top: 0;
  bottom: 0;
  background: var(--ma-markup-accent);
  opacity: 0.24;
  pointer-events: none;
}

.ma-range-track-saved[data-active="true"] {
  opacity: 0.55;
}

.ma-chart-flag-pin {
  cursor: pointer;
}

.ma-popover-existing {
  border-top: 1px solid var(--ma-border-subtle);
  padding-top: 6px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.ma-popover-existing-item {
  font-size: 11px;
  padding: 4px 6px;
  border-radius: var(--ma-radius-sm);
  background: var(--ma-bg-subtle);
  border-left: 2px solid var(--ma-markup-accent);
}

.ma-range-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.ma-range-fields {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.ma-input,
.ma-select,
.ma-textarea {
  border: 1px solid var(--ma-border-strong);
  border-radius: var(--ma-radius-sm);
  background: var(--ma-bg-surface);
  color: var(--ma-text-primary);
  font-family: var(--ma-font-sans);
  font-size: 12px;
  padding: 4px 8px;
}

.ma-popover {
  margin-top: 10px;
  padding: 10px;
  border: 2px solid var(--ma-markup-accent);
  border-radius: var(--ma-radius-md);
  background: var(--ma-bg-elevated);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.ma-popover[hidden] {
  display: none;
}

.ma-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.ma-table-wrap {
  width: 100%;
  overflow-x: auto;
  border: 1px solid var(--ma-border-subtle);
  border-radius: var(--ma-radius-md);
}

.ma-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}

.ma-table th,
.ma-table td {
  padding: 6px 8px;
  text-align: left;
  border-bottom: 1px solid var(--ma-border-subtle);
}

.ma-table th {
  background: var(--ma-bg-subtle);
  color: var(--ma-text-secondary);
  font-weight: 600;
  white-space: nowrap;
}

.ma-sort-btn {
  appearance: none;
  border: none;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
  padding: 0;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.ma-row-flagged {
  background: var(--ma-markup-fill);
  box-shadow: inset 3px 0 0 var(--ma-markup-accent);
}

.ma-pagination {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 8px;
  font-size: 12px;
  color: var(--ma-text-secondary);
}

.ma-grid-2 {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  gap: 10px;
}

.ma-card {
  border: 1px solid var(--ma-border-subtle);
  border-radius: var(--ma-radius-md);
  padding: 10px;
  background: var(--ma-bg-surface);
}

.ma-card h3 {
  margin: 0 0 8px;
  font-size: 13px;
}

.ma-export-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 0;
  border-bottom: 1px solid var(--ma-border-subtle);
}

.ma-export-row:last-child {
  border-bottom: none;
}

.ma-flag-card {
  position: relative;
  border: 1px solid var(--ma-border-strong);
  border-left: 3px solid var(--ma-markup-accent);
  border-radius: var(--ma-radius-sm);
  padding: 6px 8px;
  background: var(--ma-bg-surface);
  font-size: 11px;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.ma-flag-card-head {
  padding-right: 22px;
}

.ma-flag-delete {
  position: absolute;
  top: 4px;
  right: 4px;
  width: 20px;
  height: 20px;
  padding: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--ma-audit-fail);
  border-radius: 999px;
  background: var(--ma-audit-fail-bg);
  color: var(--ma-audit-fail);
  font-size: 14px;
  font-weight: 700;
  line-height: 1;
  cursor: pointer;
}

.ma-flag-delete:hover,
.ma-flag-delete:focus-visible {
  background: var(--ma-audit-fail);
  color: var(--ma-bg-surface);
}

.ma-flag-edit {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.ma-flag-edit-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.ma-flag-card[data-active="true"] {
  border-color: var(--ma-markup-accent);
  background: var(--ma-markup-fill);
}

.ma-flag-num {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 22px;
  padding: 1px 5px;
  border-radius: 999px;
  background: var(--ma-markup-accent);
  color: var(--ma-bg-surface);
  font-family: var(--ma-font-mono);
  font-variant-numeric: tabular-nums;
  font-size: 10px;
  font-weight: 700;
}

.ma-flag-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-top: 2px;
}

.ma-btn-xs {
  padding: 2px 6px;
  font-size: 11px;
}

.ma-skeleton {
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.ma-skeleton[hidden] {
  display: none;
}

.ma-skel-bar {
  height: 14px;
  border-radius: var(--ma-radius-sm);
  background: var(--ma-bg-subtle);
  border: 1px solid var(--ma-border-subtle);
}

.ma-error-box {
  margin: 8px 12px;
  padding: 8px 10px;
  border: 1px solid var(--ma-audit-fail);
  border-left: 4px solid var(--ma-audit-fail);
  border-radius: var(--ma-radius-sm);
  background: var(--ma-audit-fail-bg);
  color: var(--ma-audit-fail-text);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.ma-error-box[hidden] {
  display: none;
}

.ma-muted {
  color: var(--ma-text-secondary);
  font-size: 11px;
}

.ma-sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

@media (max-width: 780px) {
  .ma-kpi-strip {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .ma-workspace {
    flex-direction: column;
  }
  .ma-rail {
    width: 100%;
    border-left: none;
    border-top: 1px solid var(--ma-border-subtle);
  }
}
"""

_BOARD_JS = r"""
(function () {
  "use strict";

  var NOT_AUDIT_READY_BANNER = "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA";
  var ALLOWED_TOOLS = {
    paginate_meter_rows: true,
    save_pre_audit_flag: true,
    list_pre_audit_flags: true,
    delete_pre_audit_flag: true,
    export_review_artifact: true
  };
  var ALLOWED_OUTBOUND = {
    "ui/initialize": true,
    "ui/request-display-mode": true,
    "ui/update-model-context": true,
    "ui/message": true,
    "tools/call": true
  };

  var I18N = {
    en: {
      expand: "Expand Review Board",
      exitFullscreen: "Exit Fullscreen",
      flags: "Pre-Audit Flags",
      tabChart: "Time-Series & Anomaly Board",
      tabTable: "Bill / Interval Table Inspector",
      tabReport: "Report & Export Preview",
      askAi: "Ask AI",
      saveFlag: "Save Flag",
      saveAndAnother: "Save & Add Another",
      editFlag: "Edit",
      saveEdit: "Save",
      deleteFlag: "Delete flag",
      deleteFlagAria: "Delete pre-audit flag",
      noteRequired: "Note cannot be empty.",
      flagUpdated: "Pre-audit flag updated.",
      flagDeleted: "Pre-audit flag deleted.",
      addComment: "Add Comment",
      existingComments: "Saved comments on this interval",
      cancel: "Cancel",
      clearSelection: "Clear Selection",
      selectRange: "Select Range",
      startLabel: "Start",
      endLabel: "End",
      category: "Category",
      notePlaceholder: "Add non-destructive pre-audit observation note...",
      searchPlaceholder: "Search date, note, status...",
      allStatuses: "All statuses",
      prev: "Previous",
      next: "Next",
      flagRow: "Flag",
      noFlags: "No pre-audit flags saved yet.",
      noRows: "No rows match the active filter.",
      noData: "Waiting for structured review payload from host...",
      download: "Save to /exports/",
      savedToExports: "Saved to ",
      aggBadgePrefix: "Aggregated: ",
      aggDrilldownNote: " (hourly drill-down in Tab 2)",
      aggLabels: {
        daily: "daily",
        weekly: "weekly",
        biweekly: "biweekly"
      },
      exportLocked: "Certified exports disabled on insufficient baseline data.",
      summaryTitle: "Grounded Summary",
      checklistTitle: "ISO 50015 / IPMVP Option C Checklist",
      exportsTitle: "Workspace /exports/ Artifacts",
      nreTitle: "Detected Change Points & Cold-Climate Slope Breaks",
      auditReady: "AUDIT-READY",
      ashraePass: "ASHRAE G14 PASS",
      ashraeFail: "ASHRAE G14 CHECK",
      avoidedKwh: "Avoided Energy",
      savingsPct: "Savings %",
      costSaved: "Cost Saved",
      co2Saved: "CO2e Saved",
      observedDays: "Observed Days",
      missingMonths: "Missing Months",
      dateGaps: "Date Gaps",
      zeroDropouts: "Zero Dropouts",
      actualLegend: "Actual (solid)",
      cfLegend: "Counterfactual (dashed)",
      gapLegend: "Missing gap (hatched)",
      nreLegend: "NRE / < -15°C break (diamond)",
      markupLegend: "Markup selection",
      markupHint:
        "Drag horizontally across the chart or use the range selector to flag an interval.",
      readonlyNote:
        "Read-only board: flags never modify /raw/ files or trigger math recalculations.",
      dismissError: "Dismiss"
    },
    fr: {
      expand: "Ouvrir le panneau",
      exitFullscreen: "Quitter plein écran",
      flags: "Marqueurs pré-audit",
      tabChart: "Séries temporelles et anomalies",
      tabTable: "Inspecteur factures / intervalles",
      tabReport: "Aperçu du rapport et exports",
      askAi: "Demander à l'IA",
      saveFlag: "Enregistrer",
      saveAndAnother: "Enregistrer et ajouter",
      editFlag: "Modifier",
      saveEdit: "Enregistrer",
      deleteFlag: "Supprimer le marqueur",
      deleteFlagAria: "Supprimer le marqueur pré-audit",
      noteRequired: "La note ne peut pas être vide.",
      flagUpdated: "Marqueur pré-audit mis à jour.",
      flagDeleted: "Marqueur pré-audit supprimé.",
      addComment: "Ajouter un commentaire",
      existingComments: "Commentaires enregistrés sur cet intervalle",
      cancel: "Annuler",
      clearSelection: "Effacer",
      selectRange: "Sélectionner",
      startLabel: "Début",
      endLabel: "Fin",
      category: "Catégorie",
      notePlaceholder: "Ajouter une note de pré-audit non destructive...",
      searchPlaceholder: "Rechercher date, note, statut...",
      allStatuses: "Tous les statuts",
      prev: "Précédent",
      next: "Suivant",
      flagRow: "Marquer",
      noFlags: "Aucun marqueur pré-audit enregistré.",
      noRows: "Aucune ligne ne correspond au filtre.",
      noData: "En attente des données structurées de l'hôte...",
      download: "Enregistrer dans /exports/",
      savedToExports: "Enregistré dans ",
      aggBadgePrefix: "Agrégé : ",
      aggDrilldownNote: " (détail horaire dans l'onglet 2)",
      aggLabels: {
        daily: "quotidien",
        weekly: "hebdomadaire",
        biweekly: "bimensuel"
      },
      exportLocked: "Exports certifiés désactivés : données de référence insuffisantes.",
      summaryTitle: "Synthèse vérifiée",
      checklistTitle: "Liste ISO 50015 / IPMVP Option C",
      exportsTitle: "Artefacts /exports/ de l'espace de travail",
      nreTitle: "Points de rupture et cassures de pente < -15 °C",
      auditReady: "PRÊT POUR AUDIT",
      ashraePass: "ASHRAE G14 RÉUSSI",
      ashraeFail: "ASHRAE G14 À VÉRIFIER",
      avoidedKwh: "Énergie évitée",
      savingsPct: "Économies %",
      costSaved: "Coûts économisés",
      co2Saved: "CO2e évité",
      observedDays: "Jours observés",
      missingMonths: "Mois manquants",
      dateGaps: "Écarts de dates",
      zeroDropouts: "Coupures à zéro",
      actualLegend: "Réel (continu)",
      cfLegend: "Contrefactuel (pointillé)",
      gapLegend: "Écart (hachuré)",
      nreLegend: "Rupture NRE / < -15 °C (losange)",
      markupLegend: "Sélection active",
      markupHint: "Glissez sur le graphique ou utilisez le sélecteur pour marquer un intervalle.",
      readonlyNote: "Lecture seule : les marqueurs ne modifient jamais /raw/ ni les calculs.",
      dismissError: "Fermer"
    }
  };

  var svgNsNode = document.getElementById("ma-svg-ns");
  var SVG_NS = svgNsNode ? svgNsNode.namespaceURI : null;

  var HOST_THEME_PRESETS = {
    "codex-light": {
      colorScheme: "light",
      variables: {
        "--color-background-primary": "#ffffff",
        "--color-background-secondary": "#f4f4f5",
        "--color-background-tertiary": "#f8fafc",
        "--color-text-primary": "#09090b",
        "--color-text-secondary": "#52525b",
        "--color-text-tertiary": "#71717a",
        "--color-border-primary": "#e4e4e7",
        "--color-border-secondary": "#d4d4d8",
        "--color-ring-primary": "#2563eb"
      }
    },
    "codex-dark": {
      colorScheme: "dark",
      variables: {
        "--color-background-primary": "#18181b",
        "--color-background-secondary": "#202024",
        "--color-background-tertiary": "#27272a",
        "--color-text-primary": "#fafafa",
        "--color-text-secondary": "#a1a1aa",
        "--color-text-tertiary": "#71717a",
        "--color-border-primary": "#333338",
        "--color-border-secondary": "#46464f",
        "--color-ring-primary": "#60a5fa"
      }
    },
    "claude-light": {
      colorScheme: "light",
      variables: {
        "--color-background-primary": "#faf9f5",
        "--color-background-secondary": "#f0eee6",
        "--color-background-tertiary": "#ffffff",
        "--color-text-primary": "#141413",
        "--color-text-secondary": "#5c5b57",
        "--color-text-tertiary": "#7a7973",
        "--color-border-primary": "#e2dfd7",
        "--color-border-secondary": "#c9c5ba",
        "--color-ring-primary": "#2563eb"
      }
    },
    "claude-dark": {
      colorScheme: "dark",
      variables: {
        "--color-background-primary": "#262624",
        "--color-background-secondary": "#30302e",
        "--color-background-tertiary": "#1f1f1d",
        "--color-text-primary": "#faf9f5",
        "--color-text-secondary": "#c2c0b6",
        "--color-text-tertiary": "#96948a",
        "--color-border-primary": "#3e3e39",
        "--color-border-secondary": "#56554e",
        "--color-ring-primary": "#60a5fa"
      }
    }
  };

  var state = {
    payload: null,
    displayMode: "inline",
    locale: "en",
    activeTab: "chart",
    railOpen: true,
    errorMessage: null,
    selection: null,
    dragStartIdx: null,
    dragCurrentIdx: null,
    previewStartIdx: null,
    previewEndIdx: null,
    selectedStartIdx: null,
    selectedEndIdx: null,
    tableRows: [],
    totalRowCount: 0,
    tableOffset: 0,
    tableLimit: 100,
    tableHasMore: false,
    tableSearch: "",
    tableStatus: "",
    sortBy: "period_start",
    sortDir: "asc",
    flags: [],
    activeFlagId: null,
    editingFlagId: null,
    lastSavedSummary: null,
    exportStatusById: {},
    nextFlagSeq: 1,
    nextId: 1,
    pending: {},
    hostFamily: "codex",
    colorScheme: "light",
    hostThemeId: "codex-light",
    explicitHostTheme: false
  };

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        var v = attrs[k];
        if (v === null || v === undefined || v === false) return;
        if (k === "text") {
          node.textContent = String(v);
        } else if (k === "className") {
          node.className = String(v);
        } else if (k.indexOf("on") === 0 && typeof v === "function") {
          node.addEventListener(k.slice(2).toLowerCase(), v);
        } else {
          node.setAttribute(k, v === true ? "" : String(v));
        }
      });
    }
    if (children) {
      children.forEach(function (c) {
        if (c === null || c === undefined || c === false) return;
        node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
      });
    }
    return node;
  }

  function svgEl(tag, attrs) {
    var node = SVG_NS ? document.createElementNS(SVG_NS, tag) : document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        var v = attrs[k];
        if (v === null || v === undefined) return;
        node.setAttribute(k, String(v));
      });
    }
    return node;
  }

  function clearNode(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function t(key) {
    var pack = I18N[state.locale] || I18N.en;
    return pack[key] || I18N.en[key] || key;
  }

  function announce(msg) {
    var live = document.getElementById("ma-live-region");
    if (live) live.textContent = msg;
  }

  function setError(msg) {
    state.errorMessage = msg ? String(msg) : null;
    renderError();
  }

  function fmtNum(val, digits) {
    if (val === null || val === undefined || isNaN(Number(val))) return "—";
    return Number(val).toLocaleString(state.locale === "fr" ? "fr-CA" : "en-US", {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits
    });
  }

  function detectHostFamily(hostInfo, ctx) {
    var parts = [];
    if (hostInfo && typeof hostInfo === "object") {
      if (typeof hostInfo.name === "string") parts.push(hostInfo.name);
      if (typeof hostInfo.title === "string") parts.push(hostInfo.title);
    }
    if (ctx && typeof ctx === "object" && typeof ctx.hostName === "string") {
      parts.push(ctx.hostName);
    }
    var raw = parts.join(" ").trim().toLowerCase();
    if (!raw && typeof navigator === "object" && typeof navigator.userAgent === "string") {
      raw = navigator.userAgent.toLowerCase();
    }
    if (
      raw.indexOf("claude") !== -1 &&
      raw.indexOf("codex") === -1 &&
      raw.indexOf("antigravity") === -1 &&
      raw.indexOf("dsh") === -1 &&
      raw.indexOf("openrouter") === -1
    ) {
      return "claude";
    }
    return "codex";
  }

  function detectColorScheme(ctx) {
    if (ctx && typeof ctx === "object" && (ctx.theme === "dark" || ctx.theme === "light")) {
      return ctx.theme;
    }
    if (typeof window.matchMedia === "function") {
      try {
        return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
      } catch (err) {
        return "light";
      }
    }
    return "light";
  }

  function applyResolvedTheme(family, scheme, overrideVariables) {
    var resolvedFamily = family === "claude" ? "claude" : "codex";
    var resolvedScheme = scheme === "dark" ? "dark" : "light";
    var themeId = resolvedFamily + "-" + resolvedScheme;
    var preset = HOST_THEME_PRESETS[themeId] || HOST_THEME_PRESETS["codex-light"];
    state.hostFamily = resolvedFamily;
    state.colorScheme = resolvedScheme;
    state.hostThemeId = themeId;
    document.documentElement.setAttribute("data-host-family", resolvedFamily);
    document.documentElement.setAttribute("data-host-theme", themeId);
    document.documentElement.setAttribute("data-theme", resolvedScheme);
    document.documentElement.style.colorScheme = resolvedScheme;
    Object.keys(preset.variables).forEach(function (name) {
      document.documentElement.style.setProperty(name, preset.variables[name]);
    });
    if (overrideVariables && typeof overrideVariables === "object") {
      Object.keys(overrideVariables).forEach(function (name) {
        if (name.indexOf("--") === 0 && typeof overrideVariables[name] === "string") {
          document.documentElement.style.setProperty(name, overrideVariables[name]);
        }
      });
    }
  }

  function applyHostContext(ctx, hostInfo) {
    var safeCtx = (ctx && typeof ctx === "object") ? ctx : {};
    var hasHostIdentity =
      (hostInfo && typeof hostInfo === "object" && (hostInfo.name || hostInfo.title)) ||
      Boolean(safeCtx.hostName);
    var family = hasHostIdentity ? detectHostFamily(hostInfo, safeCtx) : state.hostFamily;
    var scheme = state.colorScheme;
    if (safeCtx.theme === "dark" || safeCtx.theme === "light") {
      state.explicitHostTheme = true;
      scheme = safeCtx.theme;
    } else if (!state.explicitHostTheme) {
      scheme = detectColorScheme(null);
    }
    var vars = (safeCtx.styles && typeof safeCtx.styles.variables === "object")
      ? safeCtx.styles.variables
      : null;
    applyResolvedTheme(family, scheme, vars);
    if (safeCtx.displayMode === "inline" || safeCtx.displayMode === "fullscreen") {
      state.displayMode = safeCtx.displayMode;
      render();
    }
  }

  function sendJsonRpcRequest(method, params) {
    if (!ALLOWED_OUTBOUND[method]) {
      return Promise.reject(new Error("Disallowed bridge method: " + method));
    }
    if (method === "tools/call") {
      var toolName = params && params.name;
      if (!ALLOWED_TOOLS[toolName]) {
        return Promise.reject(new Error("Disallowed app-only tool: " + String(toolName)));
      }
    }
    var id = state.nextId++;
    var msg = { jsonrpc: "2.0", id: id, method: method, params: params || {} };
    return new Promise(function (resolve, reject) {
      state.pending[id] = { resolve: resolve, reject: reject, method: method };
      try {
        if (window.parent && window.parent !== window) {
          window.parent.postMessage(msg, "*");
        } else {
          delete state.pending[id];
          resolve({ offlinePreview: true });
        }
      } catch (err) {
        delete state.pending[id];
        reject(err);
      }
    });
  }

  function requestDisplayMode(mode) {
    state.displayMode = mode;
    render();
    sendJsonRpcRequest("ui/request-display-mode", { mode: mode }).then(function (res) {
      if (res && (res.mode === "inline" || res.mode === "fullscreen")) {
        state.displayMode = res.mode;
        render();
      }
    }).catch(function (err) {
      setError(err.message);
    });
  }

  function syncMarkupContext(selection) {
    if (!selection) return;
    sendJsonRpcRequest("ui/update-model-context", {
      content: [{ type: "text", text: "Selected pre-audit markup: " + selection.summary }],
      structuredContent: { markup_selection: selection }
    }).catch(function (err) {
      setError(err.message);
    });
  }

  function sendAskAiMessage(selection, note) {
    var promptText = "Please review this pre-audit selection (" + selection.target_label + "): " +
      selection.summary + (note ? "\nAuditor note: " + note : "");
    sendJsonRpcRequest("ui/message", {
      role: "user",
      content: [{ type: "text", text: promptText }]
    }).then(function () {
      announce("Sent scoped question to AI chat.");
    }).catch(function (err) {
      setError(err.message);
    });
  }

  function invokePaginateRows(offset) {
    var sourcePath = resolvePaginationSourcePath();
    if (!sourcePath) {
      state.tableOffset = offset;
      renderTableTab();
      return;
    }
    var args = {
      file_path: sourcePath,
      offset: offset,
      limit: state.tableLimit,
      sort_by: state.sortBy,
      sort_dir: state.sortDir
    };
    if (state.tableSearch) args.search_query = state.tableSearch;
    if (state.tableStatus) args.status_filter = state.tableStatus;
    sendJsonRpcRequest("tools/call", {
      name: "paginate_meter_rows",
      arguments: args
    }).then(function (res) {
      var data = extractToolResult(res);
      if (!data || data.offlinePreview) return;
      if (data.status === "ok" && Array.isArray(data.rows)) {
        state.tableRows = data.rows;
        state.totalRowCount = Number(data.total_rows || data.rows.length);
        state.tableOffset = Number(data.offset || 0);
        state.tableHasMore = Boolean(data.has_more);
        renderTableTab();
      } else if (data.error_message) {
        setError(data.error_message);
      }
    }).catch(function (err) {
      setError(err.message);
    });
  }

  function invokeSaveFlag(selection, category, note, keepSelection) {
    var seq = state.nextFlagSeq++;
    var flagId = "flag-" + Date.now() + "-" + seq;
    var flag = {
      flag_id: flagId,
      site_id: state.payload ? state.payload.site_id : null,
      target_type: selection.target_type,
      target_id: selection.target_id,
      target_label: selection.target_label,
      start_date: selection.start_date || null,
      end_date: selection.end_date || null,
      category: category || "general",
      note: note && note.trim() ? note.trim() : selection.summary,
      created_at: new Date().toISOString(),
      source_file: "logs/pre_audit_flags.json"
    };
    sendJsonRpcRequest("tools/call", {
      name: "save_pre_audit_flag",
      arguments: {
        flag: flag,
        site_id: state.payload ? state.payload.site_id : null
      }
    }).then(function (res) {
      var data = extractToolResult(res);
      if (data && data.status && data.status !== "ok" && data.error_message) {
        setError(data.error_message);
        return;
      }
      var saved = (data && data.flag) ? data.flag : flag;
      upsertLocalFlag(saved);
      state.activeFlagId = saved.flag_id;
      state.railOpen = true;
      state.lastSavedSummary = "Saved #" + state.flags.length + " (" + saved.target_label + ")";
      if (!keepSelection) {
        state.selection = null;
        state.selectedStartIdx = null;
        state.selectedEndIdx = null;
        state.previewStartIdx = null;
        state.previewEndIdx = null;
      }
      announce("Saved pre-audit flag #" + state.flags.length + ".");
      render();
    }).catch(function (err) {
      setError(err.message);
    });
  }

  function invokeListFlags() {
    if (!state.payload) return;
    sendJsonRpcRequest("tools/call", {
      name: "list_pre_audit_flags",
      arguments: { site_id: state.payload.site_id }
    }).then(function (res) {
      var data = extractToolResult(res);
      if (data && data.status === "ok" && Array.isArray(data.flags)) {
        state.flags = data.flags;
        renderChartTab();
        renderFlagsRail();
      }
    }).catch(function () {
      // Silently ignore when host does not expose flag storage during offline preview.
    });
  }

  function invokeUpdateFlag(flag, category, note) {
    if (!flag) return;
    var trimmed = note && note.trim() ? note.trim() : "";
    if (!trimmed) {
      setError(t("noteRequired"));
      return;
    }
    var updated = {
      flag_id: flag.flag_id,
      site_id: flag.site_id || (state.payload ? state.payload.site_id : null),
      target_type: flag.target_type,
      target_id: flag.target_id,
      target_label: flag.target_label,
      start_date: flag.start_date || null,
      end_date: flag.end_date || null,
      category: category || flag.category || "general",
      note: trimmed,
      created_at: flag.created_at,
      source_file: flag.source_file || "logs/pre_audit_flags.json"
    };
    sendJsonRpcRequest("tools/call", {
      name: "save_pre_audit_flag",
      arguments: {
        flag: updated,
        site_id: state.payload ? state.payload.site_id : null
      }
    }).then(function (res) {
      var data = extractToolResult(res);
      if (data && !data.offlinePreview && data.status && data.status !== "ok") {
        if (data.error_message) setError(data.error_message);
        return;
      }
      var saved = (data && data.flag) ? data.flag : updated;
      upsertLocalFlag(saved);
      state.editingFlagId = null;
      state.activeFlagId = saved.flag_id;
      state.railOpen = true;
      state.lastSavedSummary = t("flagUpdated") + " (" + saved.target_label + ")";
      announce(t("flagUpdated"));
      render();
    }).catch(function (err) {
      setError(err.message);
    });
  }

  function invokeDeleteFlag(flag) {
    if (!flag) return;
    sendJsonRpcRequest("tools/call", {
      name: "delete_pre_audit_flag",
      arguments: {
        flag_id: flag.flag_id,
        site_id: state.payload ? state.payload.site_id : null
      }
    }).then(function (res) {
      var data = extractToolResult(res);
      if (data && !data.offlinePreview && data.status && data.status !== "ok") {
        if (data.error_message) setError(data.error_message);
        return;
      }
      removeLocalFlag(flag.flag_id);
      if (state.activeFlagId === flag.flag_id) state.activeFlagId = null;
      if (state.editingFlagId === flag.flag_id) state.editingFlagId = null;
      state.lastSavedSummary = t("flagDeleted") + " (" + flag.target_label + ")";
      announce(t("flagDeleted"));
      render();
    }).catch(function (err) {
      setError(err.message);
    });
  }

  function removeLocalFlag(flagId) {
    state.flags = state.flags.filter(function (item) {
      return item.flag_id !== flagId;
    });
  }

  function invokeDownloadArtifact(artifact) {
    if (!state.payload || state.payload.mode === "exploratory" || !artifact.ready) return;
    var p = state.payload;
    var sav = getActiveSavings();
    var gof = getActiveGof();
    var args = {
      artifact_id: artifact.id,
      site_id: p.site_id,
      artifact_format: artifact.format,
      locale: state.locale
    };
    if (p.executive_report) args.report_payload = p.executive_report;
    if (p.audit_comparison) args.audit_comparison = p.audit_comparison;
    if (gof) args.goodness_of_fit = gof;
    if (sav) args.savings = sav;
    if (p.audit_comparison && p.audit_comparison.baseline_profile) {
      args.meter_profile = p.audit_comparison.baseline_profile;
    } else if (p.executive_report && p.executive_report.meter_profile) {
      args.meter_profile = p.executive_report.meter_profile;
    }
    if (p.audit_comparison && p.audit_comparison.reporting_profile) {
      args.post_meter_profile = p.audit_comparison.reporting_profile;
    }
    sendJsonRpcRequest("tools/call", {
      name: "export_review_artifact",
      arguments: args
    }).then(function (res) {
      var data = extractToolResult(res);
      if (data && data.offlinePreview) return;
      if (data && data.status === "ok" && data.output_path) {
        var shaNote = data.sha256 ? " (SHA-256: " + String(data.sha256).slice(0, 12) + "...)" : "";
        state.exportStatusById[artifact.id] = t("savedToExports") + data.output_path + shaNote;
        announce(state.exportStatusById[artifact.id]);
        renderReportTab();
      } else if (data && data.error_message) {
        setError(data.error_message);
      }
    }).catch(function (err) {
      setError(err.message);
    });
  }

  function extractToolResult(res) {
    if (!res || typeof res !== "object") return res;
    if (res.structuredContent) return res.structuredContent;
    if (res.offlinePreview) return res;
    return res;
  }

  function resolvePaginationSourcePath() {
    var p = state.payload;
    if (!p) return null;
    if (p.exploratory_trend && p.exploratory_trend.meter_profile) {
      return p.exploratory_trend.meter_profile.file_path;
    }
    if (p.audit_comparison && p.audit_comparison.reporting_profile) {
      return p.audit_comparison.reporting_profile.file_path;
    }
    if (p.executive_report && p.executive_report.meter_profile) {
      return p.executive_report.meter_profile.file_path;
    }
    return null;
  }

  function upsertLocalFlag(flag) {
    var idx = -1;
    for (var i = 0; i < state.flags.length; i++) {
      if (state.flags[i].flag_id === flag.flag_id) {
        idx = i;
        break;
      }
    }
    if (idx >= 0) state.flags[idx] = flag;
    else state.flags.push(flag);
  }

  function ingestPayload(raw) {
    if (!raw || typeof raw !== "object") return;
    if (raw.mode !== "audit_ready" && raw.mode !== "exploratory") {
      setError("Invalid ReviewBoardPayload mode received.");
      return;
    }
    if (raw.mode === "exploratory") {
      // Fail-closed defensive enforcement on incoming payloads.
      raw.audit_ready = false;
      raw.export_certified_report_allowed = false;
      raw.warning_banner = NOT_AUDIT_READY_BANNER;
      raw.executive_report = null;
      raw.audit_comparison = null;
      if (Array.isArray(raw.series)) {
        raw.series.forEach(function (pt) {
          pt.counterfactual_kwh = null;
        });
      }
    }
    state.payload = raw;
    state.locale = raw.locale === "fr" ? "fr" : "en";
    state.tableRows = Array.isArray(raw.initial_rows) ? raw.initial_rows.slice() : [];
    state.totalRowCount = Number(raw.total_row_count || state.tableRows.length);
    state.tableOffset = 0;
    state.tableHasMore = state.tableRows.length < state.totalRowCount;
    state.flags = Array.isArray(raw.flags) ? raw.flags.slice() : [];
    state.activeFlagId = null;
    state.editingFlagId = null;
    state.lastSavedSummary = null;
    state.exportStatusById = {};
    state.selection = null;
    state.dragStartIdx = null;
    state.dragCurrentIdx = null;
    state.previewStartIdx = null;
    state.previewEndIdx = null;
    state.selectedStartIdx = null;
    state.selectedEndIdx = null;
    state.errorMessage = null;
    render();
  }

  function getActiveSavings() {
    var p = state.payload;
    if (!p || p.mode !== "audit_ready") return null;
    if (p.audit_comparison && p.audit_comparison.savings) return p.audit_comparison.savings;
    if (p.executive_report && p.executive_report.savings) return p.executive_report.savings;
    return null;
  }

  function getActiveGof() {
    var p = state.payload;
    if (!p || p.mode !== "audit_ready") return null;
    if (p.audit_comparison && p.audit_comparison.goodness_of_fit) {
      return p.audit_comparison.goodness_of_fit;
    }
    if (p.executive_report && p.executive_report.goodness_of_fit) {
      return p.executive_report.goodness_of_fit;
    }
    return null;
  }

  function getKpiItems() {
    var p = state.payload;
    if (!p) return [];
    if (p.mode === "exploratory") {
      var exp = p.exploratory_trend || {};
      var prof = exp.meter_profile || {};
      var suff = prof.sufficiency || {};
      var missing = Array.isArray(exp.missing_month_bands) ? exp.missing_month_bands.length : 0;
      var gaps = Array.isArray(exp.date_gaps) ? exp.date_gaps.length : 0;
      var dropouts = Array.isArray(exp.zero_dropout_spans) ? exp.zero_dropout_spans.length : 0;
      return [
        { label: t("observedDays"), value: String(suff.observed_days || 0) },
        { label: t("missingMonths"), value: String(missing) },
        { label: t("dateGaps"), value: String(gaps) },
        { label: t("zeroDropouts"), value: String(dropouts) }
      ];
    }
    var sav = getActiveSavings() || {};
    var cur = sav.currency || "USD";
    return [
      { label: t("avoidedKwh"), value: fmtNum(sav.avoided_kwh, 0) + " " + (sav.unit || "kWh") },
      { label: t("savingsPct"), value: fmtNum(sav.savings_pct, 1) + "%" },
      {
        label: t("costSaved"),
        value: sav.cost_saved !== null && sav.cost_saved !== undefined
          ? cur + " " + fmtNum(sav.cost_saved, 0)
          : "—"
      },
      {
        label: t("co2Saved"),
        value: sav.co2_saved_kg !== null && sav.co2_saved_kg !== undefined
          ? fmtNum(sav.co2_saved_kg, 0) + " kg"
          : "—"
      }
    ];
  }

  function renderError() {
    var box = document.getElementById("ma-error-box");
    var msg = document.getElementById("ma-error-msg");
    if (!box || !msg) return;
    if (!state.errorMessage) {
      box.hidden = true;
      msg.textContent = "";
      return;
    }
    msg.textContent = state.errorMessage;
    box.hidden = false;
  }

  function renderBanner(container) {
    clearNode(container);
    var p = state.payload;
    if (!p) return;
    if (p.mode === "exploratory") {
      container.className = "ma-banner ma-banner-fail";
      container.setAttribute("role", "alert");
      container.appendChild(el("span", { text: "▲ " + NOT_AUDIT_READY_BANNER }));
      container.appendChild(el("span", { className: "ma-pill ma-pill-fail", text: "FAIL-CLOSED" }));
    } else {
      var gof = getActiveGof();
      var pass = gof ? Boolean(gof.passes_ashrae_g14) : true;
      container.className = "ma-banner ma-banner-ok";
      container.setAttribute("role", "status");
      container.appendChild(el("span", { text: "● " + t("auditReady") + " — " + p.site_id }));
      container.appendChild(
        el("span", {
          className: pass ? "ma-pill" : "ma-pill ma-pill-nre",
          text: pass ? "✓ " + t("ashraePass") : "◆ " + t("ashraeFail")
        })
      );
    }
  }

  function buildSparklineSvg(series, isExploratory) {
    var w = 220;
    var h = 44;
    var svg = svgEl("svg", {
      viewBox: "0 0 " + w + " " + h,
      preserveAspectRatio: "none",
      class: "ma-chart-svg",
      role: "img",
      "aria-label": "Compact time-series preview"
    });
    if (!series || !series.length) return svg;
    var vals = [];
    series.forEach(function (pt) {
      if (typeof pt.actual_kwh === "number") vals.push(pt.actual_kwh);
      if (!isExploratory && typeof pt.counterfactual_kwh === "number") {
        vals.push(pt.counterfactual_kwh);
      }
    });
    if (!vals.length) return svg;
    var minV = Math.min.apply(null, vals);
    var maxV = Math.max.apply(null, vals);
    if (maxV === minV) maxV = minV + 1;
    var xOf = function (i) {
      return series.length === 1 ? w / 2 : (i / (series.length - 1)) * (w - 8) + 4;
    };
    var yOf = function (v) {
      return h - 4 - ((v - minV) / (maxV - minV)) * (h - 8);
    };
    var buildPath = function (key) {
      var d = [];
      var open = false;
      series.forEach(function (pt, i) {
        var v = pt[key];
        if (typeof v !== "number") {
          open = false;
          return;
        }
        d.push((open ? "L" : "M") + xOf(i).toFixed(1) + "," + yOf(v).toFixed(1));
        open = true;
      });
      return d.join(" ");
    };
    if (!isExploratory) {
      var cfPath = buildPath("counterfactual_kwh");
      if (cfPath) {
        svg.appendChild(svgEl("path", {
          d: cfPath,
          fill: "none",
          stroke: "var(--ma-data-counterfactual)",
          "stroke-width": "1.5",
          "stroke-dasharray": "4 3",
          "vector-effect": "non-scaling-stroke"
        }));
      }
    }
    var actPath = buildPath("actual_kwh");
    if (actPath) {
      svg.appendChild(svgEl("path", {
        d: actPath,
        fill: "none",
        stroke: "var(--ma-data-actual)",
        "stroke-width": "1.8",
        "vector-effect": "non-scaling-stroke"
      }));
    }
    return svg;
  }

  function renderInlineShell() {
    var root = document.getElementById("ma-inline-view");
    clearNode(root);
    var p = state.payload;
    if (!p) return;

    var banner = el("div");
    renderBanner(banner);
    root.appendChild(banner);

    var body = el("div", { className: "ma-inline-body" });
    var kpis = el("div", { className: "ma-kpi-strip" });
    getKpiItems().forEach(function (item) {
      kpis.appendChild(el("div", { className: "ma-kpi-card" }, [
        el("div", { className: "ma-kpi-label", text: item.label }),
        el("div", { className: "ma-kpi-value", text: item.value })
      ]));
    });
    body.appendChild(kpis);

    var footer = el("div", { className: "ma-inline-footer" });
    var sparkWrap = el("div", { className: "ma-sparkline-wrap" });
    sparkWrap.appendChild(buildSparklineSvg(p.series || [], p.mode === "exploratory"));
    footer.appendChild(sparkWrap);

    footer.appendChild(el("button", {
      type: "button",
      className: "ma-btn ma-btn-primary",
      text: t("expand"),
      onClick: function () { requestDisplayMode("fullscreen"); }
    }));
    body.appendChild(footer);
    root.appendChild(body);
  }

  function renderFullscreenChrome() {
    var banner = document.getElementById("ma-fs-banner");
    renderBanner(banner);

    var topbar = document.getElementById("ma-topbar");
    clearNode(topbar);
    var p = state.payload;
    if (!p) return;

    var left = el("div", { className: "ma-topbar-group" }, [
      el("span", { className: "ma-site-title", text: p.site_id }),
      el("span", {
        className: "ma-pill",
        text: p.mode === "exploratory" ? "EXPLORATORY" : "IPMVP / ASHRAE G14"
      })
    ]);
    if (p.aggregation_level && p.aggregation_level !== "raw") {
      var aggText = (t("aggLabels")[p.aggregation_level] || p.aggregation_level);
      var badgeLabel = t("aggBadgePrefix") + aggText +
        (p.full_resolution_available ? t("aggDrilldownNote") : "");
      left.appendChild(el("span", {
        className: "ma-pill ma-tabular",
        "data-aggregation-level": p.aggregation_level,
        text: badgeLabel
      }));
    }
    var series = p.series || [];
    if (series.length) {
      left.appendChild(el("span", {
        className: "ma-muted ma-tabular",
        text: series[0].date + " → " + series[series.length - 1].date
      }));
    }

    var right = el("div", { className: "ma-topbar-group" }, [
      el("button", {
        type: "button",
        className: "ma-btn",
        text: state.locale === "en" ? "FR" : "EN",
        "aria-label": "Toggle EN/FR locale",
        onClick: function () {
          state.locale = state.locale === "en" ? "fr" : "en";
          render();
        }
      }),
      el("button", {
        type: "button",
        className: "ma-btn",
        text: t("flags") + " (" + state.flags.length + ")",
        "aria-expanded": String(state.railOpen),
        onClick: function () {
          state.railOpen = !state.railOpen;
          renderFlagsRail();
        }
      }),
      el("button", {
        type: "button",
        className: "ma-btn",
        text: t("exitFullscreen"),
        onClick: function () { requestDisplayMode("inline"); }
      })
    ]);
    topbar.appendChild(left);
    topbar.appendChild(right);

    var tabChart = document.getElementById("tab-chart");
    var tabTable = document.getElementById("tab-table");
    var tabReport = document.getElementById("tab-report");
    if (tabChart) tabChart.textContent = t("tabChart");
    if (tabTable) tabTable.textContent = t("tabTable");
    if (tabReport) tabReport.textContent = t("tabReport");
    updateTabVisibility();
  }

  function updateTabVisibility() {
    var ids = ["chart", "table", "report"];
    ids.forEach(function (id) {
      var btn = document.getElementById("tab-" + id);
      var panel = document.getElementById("panel-" + id);
      var active = state.activeTab === id;
      if (btn) {
        btn.setAttribute("aria-selected", active ? "true" : "false");
        btn.setAttribute("tabindex", active ? "0" : "-1");
      }
      if (panel) panel.hidden = !active;
    });
  }

  function selectRangeIndices(idxA, idxB, targetType) {
    var series = (state.payload && state.payload.series) || [];
    if (!series.length) return;
    var lo = Math.max(0, Math.min(idxA, idxB));
    var hi = Math.min(series.length - 1, Math.max(idxA, idxB));
    var sPt = series[lo];
    var ePt = series[hi];
    var isoDate = /^\d{4}-\d{2}-\d{2}$/;
    var startDate = isoDate.test(sPt.date) ? sPt.date : null;
    var endDate = isoDate.test(ePt.date) ? ePt.date : null;
    var selection = {
      target_type: targetType || "chart_range",
      target_id: "range-" + sPt.date + "-" + ePt.date,
      target_label: sPt.date === ePt.date ? sPt.date : (sPt.date + " → " + ePt.date),
      start_date: startDate,
      end_date: endDate,
      summary: "Selected interval " + sPt.date + " to " + ePt.date +
        " (" + (hi - lo + 1) + " points).",
      suggested_category: sPt.is_gap || ePt.is_gap ? "gap" : "general"
    };
    state.selectedStartIdx = lo;
    state.selectedEndIdx = hi;
    state.previewStartIdx = lo;
    state.previewEndIdx = hi;
    state.selection = selection;
    syncMarkupContext(selection);
    renderChartTab();
    renderMarkupPopover("chart");
  }

  function clearChartSelection() {
    state.selection = null;
    state.selectedStartIdx = null;
    state.selectedEndIdx = null;
    state.previewStartIdx = null;
    state.previewEndIdx = null;
    state.dragStartIdx = null;
    state.dragCurrentIdx = null;
    renderChartTab();
  }

  function resolveFlagSeriesIndices(flag, series, dateToIdx) {
    if (!flag || !series || !series.length) return null;
    var lookup = function (raw) {
      if (!raw || typeof raw !== "string") return undefined;
      var s = raw.trim();
      if (dateToIdx[s] !== undefined) return dateToIdx[s];
      if (/^\d{4}-\d{2}-\d{2}$/.test(s) && dateToIdx[s.slice(5)] !== undefined) {
        return dateToIdx[s.slice(5)];
      }
      return undefined;
    };
    var lo = lookup(flag.start_date);
    var hi = lookup(flag.end_date);
    if (lo !== undefined && hi !== undefined) {
      return { lo: Math.min(lo, hi), hi: Math.max(lo, hi) };
    }
    if (lo !== undefined) return { lo: lo, hi: lo };
    if (typeof flag.target_label === "string") {
      var arrowParts = flag.target_label.split("→");
      if (arrowParts.length === 2) {
        var a = lookup(arrowParts[0]);
        var b = lookup(arrowParts[1]);
        if (a !== undefined && b !== undefined) {
          return { lo: Math.min(a, b), hi: Math.max(a, b) };
        }
      }
      var cleanLbl = flag.target_label.replace(/^NRE\s+/i, "").trim();
      var single = lookup(cleanLbl);
      if (single !== undefined) return { lo: single, hi: single };
    }
    return null;
  }

  function focusSavedFlag(flag) {
    if (!flag) return;
    state.activeFlagId = flag.flag_id;
    state.editingFlagId = null;
    state.activeTab = "chart";
    updateTabVisibility();
    renderChartTab();
    renderFlagsRail();
  }

  function reopenFlagForComment(flag) {
    var series = (state.payload && state.payload.series) || [];
    var dateToIdx = {};
    series.forEach(function (pt, idx) { dateToIdx[pt.date] = idx; });
    var span = resolveFlagSeriesIndices(flag, series, dateToIdx);
    state.activeFlagId = flag.flag_id;
    state.editingFlagId = null;
    state.activeTab = "chart";
    updateTabVisibility();
    if (span) {
      selectRangeIndices(span.lo, span.hi, flag.target_type || "chart_range");
      return;
    }
    state.selection = {
      target_type: flag.target_type || "chart_range",
      target_id: flag.target_id,
      target_label: flag.target_label,
      start_date: flag.start_date || null,
      end_date: flag.end_date || null,
      summary: "Adding follow-up comment on " + flag.target_label + ".",
      suggested_category: flag.category || "general"
    };
    syncMarkupContext(state.selection);
    renderChartTab();
    renderMarkupPopover("chart");
  }

  function renderChartTab() {
    var panel = document.getElementById("panel-chart");
    clearNode(panel);
    var p = state.payload;
    if (!p) return;

    var isExp = p.mode === "exploratory";
    var series = p.series || [];
    var card = el("div", { className: "ma-chart-card" });

    var controls = el("div", { className: "ma-chart-controls" });
    var legend = el("div", { className: "ma-legend" }, [
      el("span", { className: "ma-legend-item" }, [
        el("span", { className: "ma-swatch ma-swatch-actual" }),
        t("actualLegend")
      ])
    ]);
    if (!isExp) {
      legend.appendChild(el("span", { className: "ma-legend-item" }, [
        el("span", { className: "ma-swatch ma-swatch-cf" }),
        t("cfLegend")
      ]));
    }
    legend.appendChild(el("span", { className: "ma-legend-item" }, [
      el("span", { className: "ma-swatch ma-swatch-gap" }),
      t("gapLegend")
    ]));
    legend.appendChild(el("span", { className: "ma-legend-item" }, [
      el("span", { className: "ma-swatch ma-swatch-nre" }),
      t("nreLegend")
    ]));
    legend.appendChild(el("span", { className: "ma-legend-item" }, [
      el("span", { className: "ma-swatch ma-swatch-markup" }),
      t("markupLegend")
    ]));
    controls.appendChild(legend);
    controls.appendChild(el("span", { className: "ma-muted", text: t("markupHint") }));
    card.appendChild(controls);

    var w = 780;
    var h = 260;
    var padL = 56;
    var padR = 20;
    var padT = 18;
    var padB = 34;
    var plotW = w - padL - padR;
    var plotH = h - padT - padB;

    var svg = svgEl("svg", {
      viewBox: "0 0 " + w + " " + h,
      class: "ma-chart-svg",
      role: "img",
      "aria-label": isExp ? "Exploratory raw consumption chart" : "Actual vs counterfactual chart"
    });
    var defs = svgEl("defs");
    var pattern = svgEl("pattern", {
      id: "ma-gap-hatch",
      patternUnits: "userSpaceOnUse",
      width: "8",
      height: "8",
      patternTransform: "rotate(45)"
    });
    pattern.appendChild(svgEl("rect", {
      width: "8", height: "8", fill: "var(--ma-data-gap-fill)"
    }));
    pattern.appendChild(svgEl("line", {
      x1: "0", y1: "0", x2: "0", y2: "8",
      stroke: "var(--ma-data-gap)", "stroke-width": "1.5"
    }));
    defs.appendChild(pattern);
    svg.appendChild(defs);

    var vals = [];
    series.forEach(function (pt) {
      if (typeof pt.actual_kwh === "number") vals.push(pt.actual_kwh);
      if (!isExp && typeof pt.counterfactual_kwh === "number") vals.push(pt.counterfactual_kwh);
    });
    var minV = vals.length ? Math.min.apply(null, vals) * 0.92 : 0;
    var maxV = vals.length ? Math.max.apply(null, vals) * 1.06 : 100;
    if (maxV <= minV) maxV = minV + 10;

    var xOf = function (i) {
      return series.length <= 1 ? padL + plotW / 2 : padL + (i / (series.length - 1)) * plotW;
    };
    var yOf = function (v) {
      return padT + plotH - ((v - minV) / (maxV - minV)) * plotH;
    };

    // Grid lines
    for (var g = 0; g <= 4; g++) {
      var gv = minV + (g / 4) * (maxV - minV);
      var gy = yOf(gv);
      svg.appendChild(svgEl("line", {
        x1: padL, y1: gy, x2: padL + plotW, y2: gy,
        stroke: "var(--ma-border-subtle)", "stroke-width": "1"
      }));
      var glbl = svgEl("text", {
        x: padL - 6, y: gy + 4, "text-anchor": "end",
        fill: "var(--ma-text-secondary)", "font-size": "10",
        "font-family": "var(--ma-font-mono)"
      });
      glbl.textContent = fmtNum(gv, 0);
      svg.appendChild(glbl);
    }

    // Gap bands & zero-dropout spans (hatched)
    var stepW = series.length > 1 ? plotW / (series.length - 1) : plotW;
    series.forEach(function (pt, i) {
      var isDropout = pt.zero_classification === "meter_dropout_zero_filled" ||
        pt.zero_classification === "suspected_meter_dropout";
      if (pt.is_gap || isDropout) {
        var bx = Math.max(padL, xOf(i) - stepW / 2);
        var bw = Math.min(stepW, padL + plotW - bx);
        svg.appendChild(svgEl("rect", {
          x: bx, y: padT, width: Math.max(bw, 4), height: plotH,
          fill: "url(#ma-gap-hatch)", stroke: "var(--ma-data-gap)",
          "stroke-width": "0.8", "stroke-dasharray": "3 2"
        }));
      }
      if (typeof pt.temperature_c === "number" && pt.temperature_c < -15) {
        var tx = xOf(i);
        svg.appendChild(svgEl("line", {
          x1: tx, y1: padT, x2: tx, y2: padT + plotH,
          stroke: "var(--ma-data-nre)", "stroke-width": "1", "stroke-dasharray": "2 2"
        }));
        svg.appendChild(svgEl("polygon", {
          points: tx + "," + (padT + 2) + " " + (tx + 5) + "," + (padT + 10) + " " +
            (tx - 5) + "," + (padT + 10),
          fill: "var(--ma-data-nre)"
        }));
      }
    });

    // NRE change points (vertical amber line + diamond marker)
    var nrePoints = (p.nre_result && Array.isArray(p.nre_result.change_points))
      ? p.nre_result.change_points
      : [];
    var dateToIdx = {};
    series.forEach(function (pt, idx) { dateToIdx[pt.date] = idx; });
    nrePoints.forEach(function (cp) {
      var idx = dateToIdx[cp.change_date];
      if (idx === undefined) return;
      var cx = xOf(idx);
      svg.appendChild(svgEl("line", {
        x1: cx, y1: padT, x2: cx, y2: padT + plotH,
        stroke: "var(--ma-data-nre)", "stroke-width": "1.6", "stroke-dasharray": "4 3"
      }));
      svg.appendChild(svgEl("polygon", {
        points: cx + "," + (padT - 6) + " " + (cx + 6) + "," + padT + " " +
          cx + "," + (padT + 6) + " " + (cx - 6) + "," + padT,
        fill: "var(--ma-data-nre)"
      }));
    });

    // Saved persistent Bluebeam flags on the chart (supports multiple comments & ranges)
    var savedPinBoxes = [];
    var savedChartEntries = [];
    state.flags.forEach(function (flag, fIdx) {
      var span = resolveFlagSeriesIndices(flag, series, dateToIdx);
      if (!span) return;
      savedChartEntries.push({ flag: flag, num: fIdx + 1, lo: span.lo, hi: span.hi });
      var isFocused = state.activeFlagId === flag.flag_id;
      var fx1 = Math.min(xOf(span.lo), xOf(span.hi));
      var fx2 = Math.max(xOf(span.lo), xOf(span.hi));
      var fw = Math.max(fx2 - fx1, 8);
      svg.appendChild(svgEl("rect", {
        x: fx1, y: padT, width: fw, height: plotH,
        fill: "var(--ma-markup-fill)",
        "fill-opacity": isFocused ? "0.95" : "0.42",
        stroke: "var(--ma-markup-accent)",
        "stroke-width": isFocused ? "2" : "1",
        "stroke-opacity": isFocused ? "1" : "0.65",
        "pointer-events": "none"
      }));
      var pinW = 26;
      var pinH = 16;
      var pinX = Math.max(padL, Math.min(padL + plotW - pinW, fx1 + fw / 2 - pinW / 2));
      var row = 0;
      while (row < 4) {
        var collides = false;
        for (var pb = 0; pb < savedPinBoxes.length; pb++) {
          var box = savedPinBoxes[pb];
          if (box.row === row && Math.abs(box.x - pinX) < pinW + 4) {
            collides = true;
            break;
          }
        }
        if (!collides) break;
        row += 1;
      }
      var pinY = padT + 4 + row * (pinH + 3);
      savedPinBoxes.push({ x: pinX, row: row });
      var pinG = svgEl("g", {
        class: "ma-chart-flag-pin",
        role: "button",
        tabindex: "0",
        "aria-label": "Flag #" + (fIdx + 1) + ": " + flag.target_label + " — " + flag.note
      });
      pinG.appendChild(svgEl("rect", {
        x: pinX, y: pinY, width: pinW, height: pinH, rx: "8", ry: "8",
        fill: isFocused ? "var(--ma-markup-accent)" : "var(--ma-bg-elevated)",
        stroke: "var(--ma-markup-accent)",
        "stroke-width": isFocused ? "2" : "1.5"
      }));
      var pinTxt = svgEl("text", {
        x: pinX + pinW / 2, y: pinY + 11.5,
        "text-anchor": "middle",
        fill: isFocused ? "var(--ma-bg-surface)" : "var(--ma-text-primary)",
        "font-size": "9.5",
        "font-weight": "700",
        "font-family": "var(--ma-font-mono)"
      });
      pinTxt.textContent = "#" + (fIdx + 1);
      pinG.appendChild(pinTxt);
      pinG.addEventListener("pointerdown", function (ev) { ev.stopPropagation(); });
      pinG.addEventListener("click", function (ev) {
        ev.stopPropagation();
        focusSavedFlag(flag);
      });
      svg.appendChild(pinG);
    });

    // Active Bluebeam selection marquee (index-based so both YYYY-MM-DD and MM-DD render)
    var activeMarquee = svgEl("rect", {
      id: "ma-active-marquee",
      x: padL, y: padT, width: 0, height: plotH,
      fill: "var(--ma-markup-fill)",
      stroke: "var(--ma-markup-accent)",
      "stroke-width": "2",
      "pointer-events": "none",
      hidden: "hidden"
    });
    if (state.selectedStartIdx !== null && state.selectedEndIdx !== null && series.length) {
      var actLo = Math.max(0, Math.min(state.selectedStartIdx, state.selectedEndIdx));
      var actHi = Math.min(
        series.length - 1,
        Math.max(state.selectedStartIdx, state.selectedEndIdx)
      );
      var sx = Math.min(xOf(actLo), xOf(actHi));
      var ex = Math.max(xOf(actLo), xOf(actHi));
      activeMarquee.setAttribute("x", String(sx));
      activeMarquee.setAttribute("width", String(Math.max(ex - sx, 8)));
      activeMarquee.removeAttribute("hidden");
    } else if (state.selection && state.selection.start_date && state.selection.end_date) {
      var sIdx = dateToIdx[state.selection.start_date];
      var eIdx = dateToIdx[state.selection.end_date];
      if (sIdx !== undefined && eIdx !== undefined) {
        var sx2 = Math.min(xOf(sIdx), xOf(eIdx));
        var ex2 = Math.max(xOf(sIdx), xOf(eIdx));
        activeMarquee.setAttribute("x", String(sx2));
        activeMarquee.setAttribute("width", String(Math.max(ex2 - sx2, 8)));
        activeMarquee.removeAttribute("hidden");
      }
    }
    svg.appendChild(activeMarquee);

    // Live faint preview marquee (updates in real time on drag or Start/End dropdown change)
    var previewMarquee = svgEl("rect", {
      id: "ma-preview-marquee",
      x: padL, y: padT, width: 0, height: plotH,
      fill: "var(--ma-markup-fill)",
      "fill-opacity": "0.65",
      stroke: "var(--ma-markup-accent)",
      "stroke-width": "1.5",
      "stroke-dasharray": "4 3",
      "pointer-events": "none",
      hidden: "hidden"
    });
    svg.appendChild(previewMarquee);

    // Hover crosshair hairline
    var hoverLine = svgEl("line", {
      id: "ma-hover-line",
      x1: padL, y1: padT, x2: padL, y2: padT + plotH,
      stroke: "var(--ma-markup-accent)",
      "stroke-width": "1",
      "stroke-dasharray": "3 3",
      opacity: "0.75",
      "pointer-events": "none",
      hidden: "hidden"
    });
    svg.appendChild(hoverLine);

    // Counterfactual (dashed, strictly omitted in exploratory mode)
    var buildSeriesPath = function (key) {
      var d = [];
      var open = false;
      series.forEach(function (pt, i) {
        var v = pt[key];
        if (typeof v !== "number") {
          open = false;
          return;
        }
        d.push((open ? "L" : "M") + xOf(i).toFixed(1) + "," + yOf(v).toFixed(1));
        open = true;
      });
      return d.join(" ");
    };
    if (!isExp) {
      var cfPath = buildSeriesPath("counterfactual_kwh");
      if (cfPath) {
        svg.appendChild(svgEl("path", {
          d: cfPath, fill: "none", stroke: "var(--ma-data-counterfactual)",
          "stroke-width": "2", "stroke-dasharray": "6 4"
        }));
      }
    }
    var actPath = buildSeriesPath("actual_kwh");
    if (actPath) {
      svg.appendChild(svgEl("path", {
        d: actPath, fill: "none", stroke: "var(--ma-data-actual)", "stroke-width": "2.2"
      }));
    }

    // X-axis sparse labels
    if (series.length) {
      var tickCount = Math.min(6, series.length);
      for (var tk = 0; tk < tickCount; tk++) {
        var ti = tickCount === 1 ? 0 : Math.round((tk / (tickCount - 1)) * (series.length - 1));
        var xl = svgEl("text", {
          x: xOf(ti), y: h - 10, "text-anchor": "middle",
          fill: "var(--ma-text-secondary)", "font-size": "10",
          "font-family": "var(--ma-font-mono)"
        });
        xl.textContent = series[ti].date;
        svg.appendChild(xl);
      }
    }

    var stage = el("div", { className: "ma-chart-stage" });
    var readout = el("div", { className: "ma-chart-readout", hidden: true });
    var idxFromEvent = function (ev) {
      var rect = svg.getBoundingClientRect();
      var rel = (ev.clientX - rect.left) / (rect.width || 1);
      var vx = rel * w;
      var frac = Math.max(0, Math.min(1, (vx - padL) / plotW));
      return Math.round(frac * Math.max(0, series.length - 1));
    };

    var rangeTrackHighlight = null;
    var rangeMetaBadge = null;
    var startSel = null;
    var endSel = null;

    var updateRangePreviewVisuals = function (idxA, idxB, isActiveCommitted) {
      if (!series.length) return;
      if (idxA === null || idxB === null) {
        previewMarquee.setAttribute("hidden", "hidden");
        if (rangeTrackHighlight) rangeTrackHighlight.hidden = true;
        if (rangeMetaBadge) rangeMetaBadge.textContent = series.length + " pts";
        return;
      }
      var lo = Math.max(0, Math.min(idxA, idxB));
      var hi = Math.min(series.length - 1, Math.max(idxA, idxB));
      var sx = Math.min(xOf(lo), xOf(hi));
      var ex = Math.max(xOf(lo), xOf(hi));
      if (!isActiveCommitted) {
        previewMarquee.setAttribute("x", String(sx));
        previewMarquee.setAttribute("width", String(Math.max(ex - sx, 8)));
        previewMarquee.removeAttribute("hidden");
      } else {
        previewMarquee.setAttribute("hidden", "hidden");
      }
      if (rangeTrackHighlight) {
        var denom = Math.max(1, series.length - 1);
        var leftPct = series.length <= 1 ? 0 : (lo / denom) * 100;
        var widthPct = series.length <= 1 ? 100 : Math.max(((hi - lo) / denom) * 100, 1.5);
        rangeTrackHighlight.style.left = leftPct.toFixed(2) + "%";
        rangeTrackHighlight.style.width = Math.min(100 - leftPct, widthPct).toFixed(2) + "%";
        rangeTrackHighlight.setAttribute("data-mode", isActiveCommitted ? "active" : "preview");
        rangeTrackHighlight.hidden = false;
      }
      if (rangeMetaBadge) {
        rangeMetaBadge.textContent = series[lo].date + " → " + series[hi].date +
          " (" + (hi - lo + 1) + " pts)";
      }
      if (startSel && endSel) {
        startSel.value = String(lo);
        endSel.value = String(hi);
      }
    };

    stage.addEventListener("pointerdown", function (ev) {
      if (!series.length || ev.button !== 0) return;
      var idx = idxFromEvent(ev);
      state.dragStartIdx = idx;
      state.dragCurrentIdx = idx;
      state.previewStartIdx = idx;
      state.previewEndIdx = idx;
      if (typeof stage.setPointerCapture === "function") {
        try { stage.setPointerCapture(ev.pointerId); } catch (e) { /* ignore */ }
      }
      updateRangePreviewVisuals(idx, idx, false);
      readout.textContent = "Selecting: " + series[idx].date + " (1 pt)";
      readout.hidden = false;
    });
    stage.addEventListener("pointermove", function (ev) {
      if (!series.length) return;
      var idx = idxFromEvent(ev);
      var hx = xOf(idx);
      hoverLine.setAttribute("x1", String(hx));
      hoverLine.setAttribute("x2", String(hx));
      hoverLine.removeAttribute("hidden");
      if (state.dragStartIdx !== null) {
        state.dragCurrentIdx = idx;
        state.previewStartIdx = state.dragStartIdx;
        state.previewEndIdx = idx;
        updateRangePreviewVisuals(state.dragStartIdx, idx, false);
        var dLo = Math.min(state.dragStartIdx, idx);
        var dHi = Math.max(state.dragStartIdx, idx);
        readout.textContent = "Selecting: " + series[dLo].date + " → " + series[dHi].date +
          " (" + (dHi - dLo + 1) + " pts)";
        readout.hidden = false;
      } else {
        var pt = series[idx];
        var parts = [pt.date];
        if (typeof pt.actual_kwh === "number") parts.push("Act: " + fmtNum(pt.actual_kwh, 1));
        if (!isExp && typeof pt.counterfactual_kwh === "number") {
          parts.push("CF: " + fmtNum(pt.counterfactual_kwh, 1));
        }
        readout.textContent = parts.join(" · ");
        readout.hidden = false;
      }
    });
    stage.addEventListener("pointerleave", function () {
      hoverLine.setAttribute("hidden", "hidden");
      if (state.dragStartIdx === null) readout.hidden = true;
    });
    stage.addEventListener("pointerup", function (ev) {
      if (state.dragStartIdx === null || !series.length) return;
      var endIdx = idxFromEvent(ev);
      var startIdx = state.dragStartIdx;
      state.dragStartIdx = null;
      state.dragCurrentIdx = null;
      readout.hidden = true;
      selectRangeIndices(startIdx, endIdx, "chart_range");
    });
    stage.addEventListener("pointercancel", function () {
      state.dragStartIdx = null;
      state.dragCurrentIdx = null;
      readout.hidden = true;
      hoverLine.setAttribute("hidden", "hidden");
      updateRangePreviewVisuals(state.selectedStartIdx, state.selectedEndIdx, true);
    });
    stage.appendChild(svg);
    stage.appendChild(readout);
    card.appendChild(stage);

    // Keyboard-accessible Bluebeam range selector with faint range-bar highlight preview
    if (series.length) {
      startSel = el("select", { className: "ma-select", "aria-label": t("startLabel") });
      endSel = el("select", { className: "ma-select", "aria-label": t("endLabel") });
      series.forEach(function (pt, idx) {
        startSel.appendChild(el("option", { value: String(idx), text: pt.date }));
        endSel.appendChild(el("option", { value: String(idx), text: pt.date }));
      });
      var initLo = state.previewStartIdx !== null
        ? state.previewStartIdx
        : (state.selectedStartIdx !== null ? state.selectedStartIdx : 0);
      var initHi = state.previewEndIdx !== null
        ? state.previewEndIdx
        : (state.selectedEndIdx !== null ? state.selectedEndIdx : series.length - 1);
      startSel.value = String(initLo);
      endSel.value = String(initHi);

      rangeTrackHighlight = el("div", {
        className: "ma-range-track-highlight",
        "data-mode": state.selectedStartIdx !== null ? "active" : "preview"
      });
      var rangeTrackChildren = [];
      var trackDenom = Math.max(1, series.length - 1);
      savedChartEntries.forEach(function (entry) {
        var lPct = series.length <= 1 ? 0 : (entry.lo / trackDenom) * 100;
        var wPct = series.length <= 1
          ? 100
          : Math.max(((entry.hi - entry.lo) / trackDenom) * 100, 1.5);
        var seg = el("div", {
          className: "ma-range-track-saved",
          "data-active": state.activeFlagId === entry.flag.flag_id ? "true" : "false",
          title: "#" + entry.num + " " + entry.flag.target_label + ": " + entry.flag.note
        });
        seg.style.left = lPct.toFixed(2) + "%";
        seg.style.width = Math.min(100 - lPct, wPct).toFixed(2) + "%";
        rangeTrackChildren.push(seg);
      });
      rangeTrackChildren.push(rangeTrackHighlight);
      var rangeTrack = el("div", {
        className: "ma-range-track",
        role: "presentation",
        title: "Drag or click along the timeline bar to preview and select an interval"
      }, rangeTrackChildren);
      var trackDragStart = null;
      var idxFromTrackEvent = function (ev) {
        var rect = rangeTrack.getBoundingClientRect();
        var frac = Math.max(0, Math.min(1, (ev.clientX - rect.left) / (rect.width || 1)));
        return Math.round(frac * Math.max(0, series.length - 1));
      };
      rangeTrack.addEventListener("pointerdown", function (ev) {
        if (ev.button !== 0) return;
        trackDragStart = idxFromTrackEvent(ev);
        if (typeof rangeTrack.setPointerCapture === "function") {
          try { rangeTrack.setPointerCapture(ev.pointerId); } catch (e) { /* ignore */ }
        }
        state.previewStartIdx = trackDragStart;
        state.previewEndIdx = trackDragStart;
        updateRangePreviewVisuals(trackDragStart, trackDragStart, false);
      });
      rangeTrack.addEventListener("pointermove", function (ev) {
        if (trackDragStart === null) return;
        var cur = idxFromTrackEvent(ev);
        state.previewStartIdx = Math.min(trackDragStart, cur);
        state.previewEndIdx = Math.max(trackDragStart, cur);
        updateRangePreviewVisuals(trackDragStart, cur, false);
      });
      rangeTrack.addEventListener("pointerup", function (ev) {
        if (trackDragStart === null) return;
        var endIdx = idxFromTrackEvent(ev);
        var startIdx = trackDragStart;
        trackDragStart = null;
        selectRangeIndices(startIdx, endIdx, "chart_range");
      });
      rangeTrack.addEventListener("pointercancel", function () {
        trackDragStart = null;
        updateRangePreviewVisuals(state.selectedStartIdx, state.selectedEndIdx, true);
      });
      rangeMetaBadge = el("span", { className: "ma-muted ma-tabular" });

      var onDropdownPreviewChange = function () {
        var a = Number(startSel.value);
        var b = Number(endSel.value);
        var lo = Math.min(a, b);
        var hi = Math.max(a, b);
        state.previewStartIdx = lo;
        state.previewEndIdx = hi;
        updateRangePreviewVisuals(lo, hi, false);
      };
      startSel.addEventListener("change", onDropdownPreviewChange);
      endSel.addEventListener("change", onDropdownPreviewChange);

      var rangeActions = el("div", { className: "ma-range-fields" }, [
        rangeMetaBadge,
        el("button", {
          type: "button",
          className: "ma-btn ma-btn-accent",
          text: t("selectRange"),
          onClick: function () {
            selectRangeIndices(Number(startSel.value), Number(endSel.value), "chart_range");
          }
        })
      ]);
      if (state.selection) {
        rangeActions.appendChild(el("button", {
          type: "button",
          className: "ma-btn",
          text: t("cancel"),
          onClick: function () { clearChartSelection(); }
        }));
      }

      card.appendChild(el("div", { className: "ma-range-bar" }, [
        rangeTrack,
        el("div", { className: "ma-range-row" }, [
          el("div", { className: "ma-range-fields" }, [
            el("span", { text: t("startLabel") + ":" }),
            startSel,
            el("span", { text: t("endLabel") + ":" }),
            endSel
          ]),
          rangeActions
        ])
      ]));

      if (state.selectedStartIdx !== null && state.selectedEndIdx !== null) {
        updateRangePreviewVisuals(state.selectedStartIdx, state.selectedEndIdx, true);
      } else if (state.previewStartIdx !== null && state.previewEndIdx !== null) {
        updateRangePreviewVisuals(state.previewStartIdx, state.previewEndIdx, false);
      } else {
        updateRangePreviewVisuals(initLo, initHi, false);
      }
    }

    var popoverHost = el("div", { id: "ma-chart-popover", className: "ma-popover", hidden: true });
    card.appendChild(popoverHost);
    panel.appendChild(card);

    // NRE & slope-break summary badges
    var sb = p.executive_report && p.executive_report.slope_break_diagnostic;
    if (nrePoints.length || (sb && sb.detected)) {
      var nreCard = el("div", { className: "ma-card", style: "margin-top:10px" }, [
        el("h3", { text: t("nreTitle") })
      ]);
      nrePoints.forEach(function (cp) {
        nreCard.appendChild(el("div", { className: "ma-export-row" }, [
          el("span", { className: "ma-pill ma-pill-nre", text: "◆ " + cp.change_date }),
          el("span", { text: cp.explanation }),
          el("button", {
            type: "button",
            className: "ma-btn",
            text: t("flagRow"),
            onClick: function () {
              state.selection = {
                target_type: "nre_marker",
                target_id: "nre-" + cp.index,
                target_label: "NRE " + cp.change_date,
                start_date: cp.change_date,
                end_date: cp.change_date,
                summary: cp.explanation,
                suggested_category: "nre"
              };
              syncMarkupContext(state.selection);
              renderMarkupPopover("chart");
            }
          })
        ]));
      });
      if (sb && sb.detected) {
        nreCard.appendChild(el("div", { className: "ma-export-row" }, [
          el("span", { className: "ma-pill ma-pill-nre", text: "▲ < -15°C" }),
          el("span", { text: sb.diagnostic_note })
        ]));
      }
      panel.appendChild(nreCard);
    }

    if (state.selection) renderMarkupPopover("chart");
  }

  function renderMarkupPopover(hostKey) {
    var hostId = hostKey === "table" ? "ma-table-popover" : "ma-chart-popover";
    var host = document.getElementById(hostId);
    if (!host) return;
    clearNode(host);
    var sel = state.selection;
    if (!sel) {
      host.hidden = true;
      return;
    }
    host.hidden = false;
    var catSelect = el("select", { className: "ma-select", "aria-label": t("category") }, [
      el("option", { value: "gap", text: "gap" }),
      el("option", { value: "nre", text: "nre" }),
      el("option", { value: "outlier", text: "outlier" }),
      el("option", { value: "billing", text: "billing" }),
      el("option", { value: "general", text: "general" })
    ]);
    catSelect.value = sel.suggested_category || "general";
    var noteInput = el("textarea", {
      className: "ma-textarea",
      rows: "2",
      placeholder: t("notePlaceholder"),
      "aria-label": t("notePlaceholder")
    });
    host.appendChild(el("div", { className: "ma-topbar-group" }, [
      el("span", { className: "ma-pill ma-pill-flag", text: "■ " + sel.target_label }),
      el("span", { className: "ma-muted", text: sel.summary })
    ]));
    var matchingFlags = [];
    state.flags.forEach(function (f, idx) {
      if (f.target_id === sel.target_id || f.target_label === sel.target_label) {
        matchingFlags.push({ flag: f, num: idx + 1 });
      }
    });
    if (matchingFlags.length) {
      var existingBox = el("div", { className: "ma-popover-existing" }, [
        el("span", {
          className: "ma-muted",
          text: t("existingComments") + " (" + matchingFlags.length + "):"
        })
      ]);
      matchingFlags.forEach(function (item) {
        existingBox.appendChild(el("div", { className: "ma-popover-existing-item" }, [
          el("strong", {
            className: "ma-tabular",
            text: "#" + item.num + " [" + item.flag.category + "] "
          }),
          item.flag.note
        ]));
      });
      host.appendChild(existingBox);
    }
    host.appendChild(el("div", { className: "ma-topbar-group" }, [
      el("label", { text: t("category") + ":" }),
      catSelect
    ]));
    host.appendChild(noteInput);
    host.appendChild(el("div", { className: "ma-topbar-group" }, [
      el("button", {
        type: "button",
        className: "ma-btn ma-btn-accent",
        text: t("saveFlag"),
        onClick: function () { invokeSaveFlag(sel, catSelect.value, noteInput.value, false); }
      }),
      el("button", {
        type: "button",
        className: "ma-btn",
        text: t("saveAndAnother"),
        onClick: function () { invokeSaveFlag(sel, catSelect.value, noteInput.value, true); }
      }),
      el("button", {
        type: "button",
        className: "ma-btn ma-btn-primary",
        text: t("askAi"),
        onClick: function () { sendAskAiMessage(sel, noteInput.value); }
      }),
      el("button", {
        type: "button",
        className: "ma-btn",
        text: t("clearSelection"),
        onClick: function () { clearChartSelection(); }
      })
    ]));
  }

  function getFlaggedTargetIds() {
    var map = {};
    state.flags.forEach(function (f) { map[f.target_id] = true; });
    return map;
  }

  function renderTableTab() {
    var panel = document.getElementById("panel-table");
    clearNode(panel);
    var p = state.payload;
    if (!p) return;

    var toolbar = el("div", { className: "ma-toolbar" });
    var search = el("input", {
      type: "search",
      className: "ma-input",
      placeholder: t("searchPlaceholder"),
      value: state.tableSearch,
      "aria-label": t("searchPlaceholder")
    });
    search.addEventListener("input", function () {
      state.tableSearch = search.value;
      renderTableRowsOnly();
    });
    var statusSel = el("select", { className: "ma-select", "aria-label": t("allStatuses") }, [
      el("option", { value: "", text: t("allStatuses") }),
      el("option", { value: "ok", text: "ok" }),
      el("option", { value: "missing", text: "missing" }),
      el("option", { value: "dropout", text: "dropout" }),
      el("option", { value: "estimated", text: "estimated" }),
      el("option", { value: "outlier", text: "outlier" })
    ]);
    statusSel.value = state.tableStatus;
    statusSel.addEventListener("change", function () {
      state.tableStatus = statusSel.value;
      renderTableRowsOnly();
    });
    toolbar.appendChild(search);
    toolbar.appendChild(statusSel);
    toolbar.appendChild(el("span", { className: "ma-muted", text: t("readonlyNote") }));
    panel.appendChild(toolbar);

    var pop = el("div", { id: "ma-table-popover", className: "ma-popover", hidden: true });
    panel.appendChild(pop);

    var wrap = el("div", { className: "ma-table-wrap", id: "ma-table-host" });
    panel.appendChild(wrap);

    var pager = el("div", { className: "ma-pagination", id: "ma-table-pager" });
    panel.appendChild(pager);

    renderTableRowsOnly();
  }

  function renderTableRowsOnly() {
    var wrap = document.getElementById("ma-table-host");
    var pager = document.getElementById("ma-table-pager");
    if (!wrap || !pager) return;
    clearNode(wrap);
    clearNode(pager);

    var q = state.tableSearch.trim().toLowerCase();
    var sf = state.tableStatus;
    var rows = state.tableRows.filter(function (r) {
      if (sf && r.status !== sf) return false;
      if (q) {
        var hay = (r.period_start + " " + r.period_end + " " + r.status + " " +
          (r.source_note || "") + " " + r.fuel_type).toLowerCase();
        if (hay.indexOf(q) === -1) return false;
      }
      return true;
    });

    rows.sort(function (a, b) {
      var av = a[state.sortBy];
      var bv = b[state.sortBy];
      if (av === null || av === undefined) return 1;
      if (bv === null || bv === undefined) return -1;
      var cmp = typeof av === "number" && typeof bv === "number"
        ? av - bv
        : String(av).localeCompare(String(bv));
      return state.sortDir === "desc" ? -cmp : cmp;
    });

    var cols = [
      { key: "period_start", label: "Period" },
      { key: "fuel_type", label: "Fuel" },
      { key: "consumption_value", label: "Consumption" },
      { key: "peak_kw", label: "Peak kW" },
      { key: "avg_temperature_c", label: "Temp °C" },
      { key: "status", label: "Status" }
    ];
    var table = el("table", { className: "ma-table" });
    var thead = el("thead");
    var hr = el("tr");
    cols.forEach(function (c) {
      var ariaSort = state.sortBy === c.key
        ? (state.sortDir === "desc" ? "descending" : "ascending")
        : "none";
      var btn = el("button", {
        type: "button",
        className: "ma-sort-btn",
        text: c.label + (state.sortBy === c.key ? (state.sortDir === "desc" ? " ↓" : " ↑") : ""),
        onClick: function () {
          if (state.sortBy === c.key) {
            state.sortDir = state.sortDir === "asc" ? "desc" : "asc";
          } else {
            state.sortBy = c.key;
            state.sortDir = "asc";
          }
          renderTableRowsOnly();
        }
      });
      hr.appendChild(el("th", { "aria-sort": ariaSort }, [btn]));
    });
    hr.appendChild(el("th", { text: "Note" }));
    hr.appendChild(el("th", { text: "Action" }));
    thead.appendChild(hr);
    table.appendChild(thead);

    var tbody = el("tbody");
    var flagged = getFlaggedTargetIds();
    if (!rows.length) {
      tbody.appendChild(el("tr", {}, [
        el("td", { colspan: "8", className: "ma-muted", text: t("noRows") })
      ]));
    } else {
      rows.forEach(function (r) {
        var tr = el("tr", { className: flagged[r.row_id] ? "ma-row-flagged" : "" });
        tr.appendChild(el("td", { className: "ma-tabular", text: r.period_start }));
        tr.appendChild(el("td", { text: r.fuel_type }));
        tr.appendChild(el("td", {
          className: "ma-tabular",
          text: r.consumption_value !== null && r.consumption_value !== undefined
            ? fmtNum(r.consumption_value, 2) + " " + r.unit
            : "—"
        }));
        tr.appendChild(el("td", { className: "ma-tabular", text: fmtNum(r.peak_kw, 1) }));
        tr.appendChild(el("td", { className: "ma-tabular", text: fmtNum(r.avg_temperature_c, 1) }));
        var statusClass = r.status === "missing" || r.status === "dropout"
          ? "ma-pill ma-pill-gap"
          : (r.status === "outlier" ? "ma-pill ma-pill-nre" : "ma-pill");
        tr.appendChild(el("td", {}, [el("span", { className: statusClass, text: r.status })]));
        tr.appendChild(el("td", { className: "ma-muted", text: r.source_note || "" }));
        tr.appendChild(el("td", {}, [
          el("button", {
            type: "button",
            className: "ma-btn",
            text: t("flagRow"),
            onClick: function () {
              var isoDate = /^\d{4}-\d{2}-\d{2}$/;
              state.selection = {
                target_type: "table_row",
                target_id: r.row_id,
                target_label: r.period_start + " (" + r.status + ")",
                start_date: isoDate.test(r.period_start) ? r.period_start : null,
                end_date: isoDate.test(r.period_end) ? r.period_end : null,
                summary: "Row " + r.row_id + " status=" + r.status +
                  " value=" + String(r.consumption_value),
                suggested_category: r.status === "missing" || r.status === "dropout"
                  ? "gap"
                  : (r.status === "outlier" ? "outlier" : "billing")
              };
              syncMarkupContext(state.selection);
              renderMarkupPopover("table");
            }
          })
        ]));
        tbody.appendChild(tr);
      });
    }
    table.appendChild(tbody);
    wrap.appendChild(table);

    var endRow = Math.min(state.totalRowCount, state.tableOffset + state.tableRows.length);
    pager.appendChild(el("span", {
      className: "ma-tabular",
      text: (state.totalRowCount ? state.tableOffset + 1 : 0) + "–" + endRow +
        " / " + state.totalRowCount
    }));
    pager.appendChild(el("div", { className: "ma-topbar-group" }, [
      el("button", {
        type: "button",
        className: "ma-btn",
        text: t("prev"),
        disabled: state.tableOffset <= 0,
        onClick: function () {
          invokePaginateRows(Math.max(0, state.tableOffset - state.tableLimit));
        }
      }),
      el("button", {
        type: "button",
        className: "ma-btn",
        text: t("next"),
        disabled: !state.tableHasMore,
        onClick: function () { invokePaginateRows(state.tableOffset + state.tableLimit); }
      })
    ]));
  }

  function renderReportTab() {
    var panel = document.getElementById("panel-report");
    clearNode(panel);
    var p = state.payload;
    if (!p) return;

    var isExp = p.mode === "exploratory";
    if (isExp) {
      panel.appendChild(el("div", { className: "ma-banner ma-banner-fail", role: "alert" }, [
        el("span", { text: "▲ " + NOT_AUDIT_READY_BANNER }),
        el("span", { className: "ma-muted", text: t("exportLocked") })
      ]));
    }

    var grid = el("div", { className: "ma-grid-2", style: "margin-top:10px" });
    var summaryCard = el("div", { className: "ma-card" }, [el("h3", { text: t("summaryTitle") })]);
    if (isExp && p.exploratory_trend) {
      summaryCard.appendChild(el("p", { text: p.exploratory_trend.remediation_summary }));
      var miss = p.exploratory_trend.missing_month_bands || [];
      if (miss.length) {
        summaryCard.appendChild(el("div", { className: "ma-topbar-group" }, miss.map(function (m) {
          return el("span", { className: "ma-pill ma-pill-gap ma-tabular", text: m });
        })));
      }
    } else if (p.executive_report) {
      summaryCard.appendChild(el("pre", {
        className: "ma-muted",
        style: "white-space:pre-wrap;margin:0;font-family:var(--ma-font-sans);",
        text: p.executive_report.markdown_report.slice(0, 1200)
      }));
    } else if (p.audit_comparison && p.audit_comparison.savings) {
      var s = p.audit_comparison.savings;
      summaryCard.appendChild(el("p", {
        className: "ma-tabular",
        text: "Avoided: " + fmtNum(s.avoided_kwh, 2) + " " + s.unit +
          " (" + fmtNum(s.savings_pct, 2) + "% ± " + fmtNum(s.uncertainty_pct, 2) + "%)."
      }));
    }
    grid.appendChild(summaryCard);

    var checkCard = el("div", { className: "ma-card" }, [el("h3", { text: t("checklistTitle") })]);
    var items = (p.executive_report && Array.isArray(p.executive_report.compliance_checklist))
      ? p.executive_report.compliance_checklist
      : [];
    if (!items.length) {
      checkCard.appendChild(el("p", {
        className: "ma-muted",
        text: isExp ? NOT_AUDIT_READY_BANNER : "ASHRAE Guideline 14 / IPMVP Option C verified."
      }));
    } else {
      items.forEach(function (it) {
        checkCard.appendChild(el("div", { className: "ma-export-row" }, [
          el("span", { text: it.standard + " · " + it.requirement_label }),
          el("span", {
            className: it.status === "fail" ? "ma-pill ma-pill-fail" : "ma-pill",
            text: it.status
          })
        ]));
      });
    }
    grid.appendChild(checkCard);
    panel.appendChild(grid);

    var expCard = el("div", { className: "ma-card", style: "margin-top:10px" }, [
      el("h3", { text: t("exportsTitle") })
    ]);
    var exportsList = Array.isArray(p.exports) ? p.exports : [];
    exportsList.forEach(function (art) {
      var disabled = isExp || !art.ready;
      var lbl = state.locale === "fr" ? art.label_fr : art.label;
      var savedMsg = state.exportStatusById[art.id];
      var infoChildren = [
        el("div", { text: lbl }),
        el("div", { className: "ma-muted ma-tabular", text: art.path })
      ];
      if (savedMsg) {
        infoChildren.push(el("div", { className: "ma-pill ma-tabular", text: savedMsg }));
      }
      expCard.appendChild(el("div", { className: "ma-export-row" }, [
        el("div", {}, infoChildren),
        el("button", {
          type: "button",
          className: "ma-btn",
          disabled: disabled,
          "aria-disabled": disabled ? "true" : "false",
          text: disabled ? "LOCKED" : t("download"),
          onClick: function () { invokeDownloadArtifact(art); }
        })
      ]));
    });
    panel.appendChild(expCard);
  }

  function renderFlagsRail() {
    var rail = document.getElementById("ma-flags-rail");
    if (!rail) return;
    rail.hidden = !state.railOpen;
    clearNode(rail);
    rail.appendChild(el("div", { className: "ma-topbar-group" }, [
      el("strong", { text: t("flags") + " (" + state.flags.length + ")" })
    ]));
    if (state.lastSavedSummary) {
      rail.appendChild(
        el("div", { className: "ma-muted ma-tabular", text: state.lastSavedSummary })
      );
    }
    if (!state.flags.length) {
      rail.appendChild(el("p", { className: "ma-muted", text: t("noFlags") }));
      return;
    }
    state.flags.forEach(function (f, idx) {
      var isFocused = state.activeFlagId === f.flag_id;
      var isEditing = state.editingFlagId === f.flag_id;
      var cardChildren = [];
      if (isEditing) {
        var editCatSelect = el("select", {
          className: "ma-select",
          "aria-label": t("category")
        }, [
          el("option", { value: "gap", text: "gap" }),
          el("option", { value: "nre", text: "nre" }),
          el("option", { value: "outlier", text: "outlier" }),
          el("option", { value: "billing", text: "billing" }),
          el("option", { value: "general", text: "general" })
        ]);
        editCatSelect.value = f.category || "general";
        var editNote = el("textarea", {
          className: "ma-textarea",
          rows: "2",
          "aria-label": t("notePlaceholder")
        });
        editNote.value = f.note || "";
        cardChildren.push(el("div", {
          className: "ma-flag-edit",
          onClick: function (ev) { ev.stopPropagation(); }
        }, [
          el("div", { className: "ma-topbar-group" }, [
            el("span", { className: "ma-flag-num", text: "#" + (idx + 1) }),
            el("span", { className: "ma-tabular", text: f.target_label })
          ]),
          editCatSelect,
          editNote,
          el("div", { className: "ma-flag-edit-actions" }, [
            el("button", {
              type: "button",
              className: "ma-btn ma-btn-accent ma-btn-xs",
              text: t("saveEdit"),
              "data-action": "save-edit-flag",
              onClick: function (ev) {
                ev.stopPropagation();
                invokeUpdateFlag(f, editCatSelect.value, editNote.value);
              }
            }),
            el("button", {
              type: "button",
              className: "ma-btn ma-btn-xs",
              text: t("cancel"),
              onClick: function (ev) {
                ev.stopPropagation();
                state.editingFlagId = null;
                renderFlagsRail();
              }
            })
          ])
        ]));
      } else {
        cardChildren.push(
          el("div", { className: "ma-topbar-group ma-flag-card-head" }, [
            el("span", { className: "ma-flag-num", text: "#" + (idx + 1) }),
            el("span", { className: "ma-pill ma-pill-flag", text: f.category }),
            el("span", { className: "ma-tabular", text: f.target_label })
          ]),
          el("div", { text: f.note }),
          el("div", { className: "ma-flag-actions" }, [
            el("span", { className: "ma-muted ma-tabular", text: f.source_file }),
            el("div", { className: "ma-topbar-group" }, [
              el("button", {
                type: "button",
                className: "ma-btn ma-btn-xs",
                text: t("editFlag"),
                "data-action": "edit-flag",
                onClick: function (ev) {
                  ev.stopPropagation();
                  state.editingFlagId = f.flag_id;
                  renderFlagsRail();
                }
              }),
              el("button", {
                type: "button",
                className: "ma-btn ma-btn-xs",
                text: t("addComment"),
                onClick: function (ev) {
                  ev.stopPropagation();
                  reopenFlagForComment(f);
                }
              })
            ])
          ])
        );
      }
      cardChildren.push(el("button", {
        type: "button",
        className: "ma-flag-delete",
        text: "×",
        title: t("deleteFlag"),
        "aria-label": t("deleteFlagAria") + " #" + (idx + 1),
        "data-action": "delete-flag",
        "data-flag-id": f.flag_id,
        onClick: function (ev) {
          ev.stopPropagation();
          invokeDeleteFlag(f);
        }
      }));
      var card = el("div", {
        className: "ma-flag-card",
        "data-active": isFocused ? "true" : "false",
        "data-editing": isEditing ? "true" : "false",
        "data-flag-id": f.flag_id,
        onClick: function () { focusSavedFlag(f); }
      }, cardChildren);
      rail.appendChild(card);
    });
  }

  function render() {
    var shell = document.getElementById("ma-shell");
    var skel = document.getElementById("ma-skeleton");
    var inlineView = document.getElementById("ma-inline-view");
    var fsView = document.getElementById("ma-fullscreen-view");
    shell.setAttribute("data-display-mode", state.displayMode);
    renderError();

    if (!state.payload) {
      skel.hidden = false;
      inlineView.hidden = true;
      fsView.hidden = true;
      var skelText = document.getElementById("ma-skeleton-text");
      if (skelText) skelText.textContent = t("noData");
      return;
    }
    skel.hidden = true;
    if (state.displayMode === "inline") {
      inlineView.hidden = false;
      fsView.hidden = true;
      renderInlineShell();
    } else {
      inlineView.hidden = true;
      fsView.hidden = false;
      renderFullscreenChrome();
      renderChartTab();
      renderTableTab();
      renderReportTab();
      renderFlagsRail();
    }
  }

  function wireTabs() {
    var tabs = ["chart", "table", "report"];
    tabs.forEach(function (id, idx) {
      var btn = document.getElementById("tab-" + id);
      if (!btn) return;
      btn.addEventListener("click", function () {
        state.activeTab = id;
        updateTabVisibility();
      });
      btn.addEventListener("keydown", function (ev) {
        var nextIdx = idx;
        if (ev.key === "ArrowRight") nextIdx = (idx + 1) % tabs.length;
        else if (ev.key === "ArrowLeft") nextIdx = (idx + tabs.length - 1) % tabs.length;
        else return;
        ev.preventDefault();
        state.activeTab = tabs[nextIdx];
        updateTabVisibility();
        var nextBtn = document.getElementById("tab-" + state.activeTab);
        if (nextBtn) nextBtn.focus();
      });
    });
  }

  window.addEventListener("message", function (event) {
    if (window.parent && window.parent !== window && event.source !== window.parent) return;
    var msg = event.data;
    if (!msg || typeof msg !== "object" || msg.jsonrpc !== "2.0") return;

    if (msg.id !== undefined && state.pending[msg.id]) {
      var entry = state.pending[msg.id];
      delete state.pending[msg.id];
      if (msg.error) {
        entry.reject(new Error(msg.error.message || "Host RPC error"));
      } else {
        entry.resolve(msg.result);
      }
      return;
    }

    if (msg.method === "ui/notifications/host-context-changed") {
      applyHostContext(msg.params);
    } else if (msg.method === "ui/notifications/tool-result") {
      var params = msg.params || {};
      if (params.isError) {
        setError("Tool returned an error. Check workspace diagnostics and retry.");
      } else if (params.structuredContent) {
        ingestPayload(params.structuredContent);
        invokeListFlags();
      }
    }
  });

  var dismissBtn = document.getElementById("ma-error-dismiss");
  if (dismissBtn) {
    dismissBtn.addEventListener("click", function () { setError(null); });
  }

  wireTabs();

  applyResolvedTheme(detectHostFamily(null, null), detectColorScheme(null), null);
  if (typeof window.matchMedia === "function") {
    try {
      var colorQuery = window.matchMedia("(prefers-color-scheme: dark)");
      var onSchemeChange = function () {
        if (!state.explicitHostTheme) {
          applyResolvedTheme(state.hostFamily, detectColorScheme(null), null);
        }
      };
      if (typeof colorQuery.addEventListener === "function") {
        colorQuery.addEventListener("change", onSchemeChange);
      } else if (typeof colorQuery.addListener === "function") {
        colorQuery.addListener(onSchemeChange);
      }
    } catch (err) {
      // Ignore matchMedia errors in restricted iframe environments.
    }
  }

  var payloadEl = document.getElementById("ma-initial-payload");
  if (payloadEl && payloadEl.textContent && payloadEl.textContent.trim() !== "null") {
    try {
      ingestPayload(JSON.parse(payloadEl.textContent));
    } catch (err) {
      setError("Failed to parse initial review board payload.");
    }
  } else {
    render();
  }

  sendJsonRpcRequest("ui/initialize", {
    protocolVersion: "2025-11-21",
    appInfo: { name: "meter-audit-review-board", version: "2.8.0" },
    appCapabilities: {}
  }).then(function (res) {
    if (res && (res.hostContext || res.hostInfo)) {
      applyHostContext(res.hostContext, res.hostInfo);
    }
    if (state.payload) invokeListFlags();
  }).catch(function () {
    // Host bridge unavailable (standalone preview); keep rendered initial payload.
  });
})();
"""


def render_review_board_html(*, initial_payload: ReviewBoardPayload | None = None) -> str:
    """Render the self-contained, zero-CDN SEP-1865 MCP App review board HTML document."""
    if initial_payload is not None:
        raw_json = initial_payload.model_dump_json()
        raw_bytes = len(raw_json.encode("utf-8"))
        if raw_bytes >= MAX_INITIAL_PAYLOAD_BYTES:
            raise ValueError(
                f"initial_payload serialized size ({raw_bytes} bytes) exceeds "
                f"MAX_INITIAL_PAYLOAD_BYTES ({MAX_INITIAL_PAYLOAD_BYTES})."
            )
        escaped_json = escape_json_for_html_script(raw_json)
    else:
        escaped_json = "null"

    return (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8" />\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1" />\n'
        '<meta name="color-scheme" content="light dark" />\n'
        "<title>meter-audit Review Board</title>\n"
        f"<style>{_BOARD_CSS}</style>\n"
        "</head>\n"
        "<body>\n"
        '<svg id="ma-svg-ns" aria-hidden="true" hidden="hidden" width="0" height="0"></svg>\n'
        '<div id="ma-live-region" class="ma-sr-only" aria-live="polite"></div>\n'
        '<main id="ma-shell" class="ma-shell" data-display-mode="inline" '
        'aria-label="meter-audit Pre-Audit Review Board">\n'
        '  <div id="ma-error-box" class="ma-error-box" role="alert" hidden="hidden">\n'
        '    <span id="ma-error-msg"></span>\n'
        '    <button id="ma-error-dismiss" type="button" class="ma-btn">Dismiss</button>\n'
        "  </div>\n"
        '  <section id="ma-skeleton" class="ma-skeleton" aria-live="polite" '
        'aria-label="Loading review board">\n'
        '    <div class="ma-skel-bar" style="width:45%"></div>\n'
        '    <div class="ma-skel-bar" style="width:100%;height:38px"></div>\n'
        '    <div id="ma-skeleton-text" class="ma-muted">'
        "Waiting for structured review payload from host...</div>\n"
        "  </section>\n"
        '  <section id="ma-inline-view" hidden="hidden"></section>\n'
        '  <section id="ma-fullscreen-view" hidden="hidden">\n'
        f'    <div id="ma-fs-banner" data-fail-banner="{NOT_AUDIT_READY_BANNER}"></div>\n'
        '    <header id="ma-topbar" class="ma-topbar"></header>\n'
        '    <div class="ma-workspace">\n'
        '      <div class="ma-main-pane">\n'
        '        <div class="ma-tablist" role="tablist" aria-label="Review Board Sections">\n'
        '          <button id="tab-chart" type="button" class="ma-tab" role="tab" '
        'aria-selected="true" aria-controls="panel-chart">'
        "Time-Series &amp; Anomaly Board</button>\n"
        '          <button id="tab-table" type="button" class="ma-tab" role="tab" '
        'aria-selected="false" aria-controls="panel-table" tabindex="-1">'
        "Bill / Interval Table Inspector</button>\n"
        '          <button id="tab-report" type="button" class="ma-tab" role="tab" '
        'aria-selected="false" aria-controls="panel-report" tabindex="-1">'
        "Report &amp; Export Preview</button>\n"
        "        </div>\n"
        '        <div id="panel-chart" class="ma-tabpanel" role="tabpanel" '
        'aria-labelledby="tab-chart"></div>\n'
        '        <div id="panel-table" class="ma-tabpanel" role="tabpanel" '
        'aria-labelledby="tab-table" hidden="hidden"></div>\n'
        '        <div id="panel-report" class="ma-tabpanel" role="tabpanel" '
        'aria-labelledby="tab-report" hidden="hidden"></div>\n'
        "      </div>\n"
        '      <aside id="ma-flags-rail" class="ma-rail" aria-label="Pre-Audit Flags"></aside>\n'
        "    </div>\n"
        "  </section>\n"
        "</main>\n"
        f'<script type="application/json" id="ma-initial-payload">{escaped_json}</script>\n'
        f"<script>{_BOARD_JS}</script>\n"
        "</body>\n"
        "</html>\n"
    )


__all__ = ["render_review_board_html"]
