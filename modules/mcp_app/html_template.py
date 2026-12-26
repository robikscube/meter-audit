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
}

.ma-chart-svg {
  width: 100%;
  height: auto;
  display: block;
}

.ma-range-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px solid var(--ma-border-subtle);
  font-size: 12px;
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
  border: 1px solid var(--ma-markup-accent);
  border-left: 3px solid var(--ma-markup-accent);
  border-radius: var(--ma-radius-sm);
  padding: 6px 8px;
  background: var(--ma-bg-surface);
  font-size: 11px;
}

.ma-skeleton {
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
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
    list_pre_audit_flags: true
  };
  var ALLOWED_OUTBOUND = {
    "ui/initialize": true,
    "ui/request-display-mode": true,
    "ui/update-model-context": true,
    "ui/message": true,
    "ui/download-file": true,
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
      download: "Download via Host",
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
      download: "Télécharger",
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
    nextId: 1,
    pending: {}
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

  function applyHostContext(ctx) {
    if (!ctx || typeof ctx !== "object") return;
    if (ctx.theme === "dark" || ctx.theme === "light") {
      document.documentElement.setAttribute("data-theme", ctx.theme);
      document.documentElement.style.colorScheme = ctx.theme;
    }
    if (ctx.styles && ctx.styles.variables && typeof ctx.styles.variables === "object") {
      Object.keys(ctx.styles.variables).forEach(function (name) {
        if (name.indexOf("--") === 0 && typeof ctx.styles.variables[name] === "string") {
          document.documentElement.style.setProperty(name, ctx.styles.variables[name]);
        }
      });
    }
    if (ctx.displayMode === "inline" || ctx.displayMode === "fullscreen") {
      state.displayMode = ctx.displayMode;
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

  function invokeSaveFlag(selection, category, note) {
    var flagId = "flag-" + Date.now() + "-" + Math.floor(Math.random() * 10000);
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
      state.selection = null;
      announce("Saved pre-audit flag " + saved.flag_id + ".");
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
        renderFlagsRail();
      }
    }).catch(function () {
      // Silently ignore when host does not expose flag storage during offline preview.
    });
  }

  function invokeDownloadArtifact(artifact) {
    if (!state.payload || state.payload.mode === "exploratory" || !artifact.ready) return;
    sendJsonRpcRequest("ui/download-file", {
      contents: [
        {
          type: "resource_link",
          uri: "file:///" + artifact.path.replace(/^\/+/, ""),
          name: artifact.path
        }
      ]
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
          "stroke-dasharray": "4 3"
        }));
      }
    }
    var actPath = buildPath("actual_kwh");
    if (actPath) {
      svg.appendChild(svgEl("path", {
        d: actPath,
        fill: "none",
        stroke: "var(--ma-data-actual)",
        "stroke-width": "1.8"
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
    state.selection = selection;
    syncMarkupContext(selection);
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

    // Active Bluebeam selection marquee
    if (state.selection && state.selection.start_date && state.selection.end_date) {
      var sIdx = dateToIdx[state.selection.start_date];
      var eIdx = dateToIdx[state.selection.end_date];
      if (sIdx !== undefined && eIdx !== undefined) {
        var sx = Math.min(xOf(sIdx), xOf(eIdx));
        var ex = Math.max(xOf(sIdx), xOf(eIdx));
        svg.appendChild(svgEl("rect", {
          x: sx, y: padT, width: Math.max(ex - sx, 8), height: plotH,
          fill: "var(--ma-markup-fill)",
          stroke: "var(--ma-markup-accent)",
          "stroke-width": "2"
        }));
      }
    }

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
    var idxFromEvent = function (ev) {
      var rect = svg.getBoundingClientRect();
      var rel = (ev.clientX - rect.left) / (rect.width || 1);
      var vx = rel * w;
      var frac = Math.max(0, Math.min(1, (vx - padL) / plotW));
      return Math.round(frac * Math.max(0, series.length - 1));
    };
    stage.addEventListener("pointerdown", function (ev) {
      if (!series.length) return;
      state.dragStartIdx = idxFromEvent(ev);
      state.dragCurrentIdx = state.dragStartIdx;
    });
    stage.addEventListener("pointerup", function (ev) {
      if (state.dragStartIdx === null || !series.length) return;
      var endIdx = idxFromEvent(ev);
      var startIdx = state.dragStartIdx;
      state.dragStartIdx = null;
      state.dragCurrentIdx = null;
      selectRangeIndices(startIdx, endIdx, "chart_range");
    });
    stage.appendChild(svg);
    card.appendChild(stage);

    // Keyboard-accessible Bluebeam range selector
    if (series.length) {
      var startSel = el("select", { className: "ma-select", "aria-label": t("startLabel") });
      var endSel = el("select", { className: "ma-select", "aria-label": t("endLabel") });
      series.forEach(function (pt, idx) {
        startSel.appendChild(el("option", { value: String(idx), text: pt.date }));
        endSel.appendChild(el("option", { value: String(idx), text: pt.date }));
      });
      endSel.value = String(series.length - 1);
      card.appendChild(el("div", { className: "ma-range-bar" }, [
        el("span", { text: t("startLabel") + ":" }),
        startSel,
        el("span", { text: t("endLabel") + ":" }),
        endSel,
        el("button", {
          type: "button",
          className: "ma-btn ma-btn-accent",
          text: t("selectRange"),
          onClick: function () {
            selectRangeIndices(Number(startSel.value), Number(endSel.value), "chart_range");
          }
        })
      ]));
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
    host.appendChild(el("div", { className: "ma-topbar-group" }, [
      el("label", { text: t("category") + ":" }),
      catSelect
    ]));
    host.appendChild(noteInput);
    host.appendChild(el("div", { className: "ma-topbar-group" }, [
      el("button", {
        type: "button",
        className: "ma-btn ma-btn-primary",
        text: t("askAi"),
        onClick: function () { sendAskAiMessage(sel, noteInput.value); }
      }),
      el("button", {
        type: "button",
        className: "ma-btn ma-btn-accent",
        text: t("saveFlag"),
        onClick: function () { invokeSaveFlag(sel, catSelect.value, noteInput.value); }
      }),
      el("button", {
        type: "button",
        className: "ma-btn",
        text: t("clearSelection"),
        onClick: function () {
          state.selection = null;
          host.hidden = true;
          renderChartTab();
        }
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
      expCard.appendChild(el("div", { className: "ma-export-row" }, [
        el("div", {}, [
          el("div", { text: lbl }),
          el("div", { className: "ma-muted ma-tabular", text: art.path })
        ]),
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
    if (!state.flags.length) {
      rail.appendChild(el("p", { className: "ma-muted", text: t("noFlags") }));
      return;
    }
    state.flags.forEach(function (f) {
      rail.appendChild(el("div", { className: "ma-flag-card" }, [
        el("div", { className: "ma-topbar-group" }, [
          el("span", { className: "ma-pill ma-pill-flag", text: f.category }),
          el("span", { className: "ma-tabular", text: f.target_label })
        ]),
        el("div", { text: f.note, style: "margin-top:4px" }),
        el("div", { className: "ma-muted ma-tabular", text: f.source_file })
      ]));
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
    appInfo: { name: "meter-audit-review-board", version: "2.6.0" },
    appCapabilities: {}
  }).then(function (res) {
    if (res && res.hostContext) applyHostContext(res.hostContext);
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
