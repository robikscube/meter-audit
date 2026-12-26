import { AlertCircle, Maximize2, RefreshCw } from "lucide-react";
import { useId } from "react";
import { AuditStatusBanner } from "../../components/AuditStatusBanner/AuditStatusBanner";
import { Badge } from "../../primitives/Badge/Badge";
import { Banner } from "../../primitives/Banner/Banner";
import { Button } from "../../primitives/Button/Button";
import type {
  LocaleCode,
  ReviewBoardFixture,
  TimeSeriesPlotPoint,
} from "../../types/contracts";
import { cn, formatCurrency, formatNumber } from "../../utils/cn";

export interface InlineSummaryCardProps {
  data?: ReviewBoardFixture | null;
  loading?: boolean;
  locale?: LocaleCode;
  onExpand?: () => void;
  onRetry?: () => void;
  className?: string;
}

function buildSparkPath(
  points: ReadonlyArray<number | null | undefined>,
  w: number,
  h: number,
  lo: number,
  hi: number,
): string {
  const span = Math.max(hi - lo, 1);
  let d = "";
  let pen = false;
  points.forEach((v, i) => {
    if (v === null || v === undefined) {
      pen = false;
      return;
    }
    const x = points.length <= 1 ? w / 2 : (i / (points.length - 1)) * w;
    const y = h - 4 - ((v - lo) / span) * (h - 8);
    d += `${pen ? "L" : "M"} ${x.toFixed(1)} ${y.toFixed(1)} `;
    pen = true;
  });
  return d.trim();
}

export function InlineSummaryCard({
  data,
  loading = false,
  locale = "en",
  onExpand,
  onRetry,
  className,
}: InlineSummaryCardProps) {
  const hatchId = useId().replace(/:/g, "");

  if (loading) {
    return (
      <section
        aria-busy="true"
        aria-label={locale === "fr" ? "Chargement du résumé d'audit" : "Loading pre-audit summary"}
        className={cn(
          "w-full max-w-[680px] space-y-3 rounded-[var(--ma-radius-lg)] border border-[var(--ma-border-subtle)] bg-[var(--ma-bg-surface)] p-3.5",
          className,
        )}
      >
        <div className="h-6 w-2/3 animate-pulse rounded-[var(--ma-radius-sm)] bg-[var(--ma-bg-subtle)]" />
        <div className="grid grid-cols-4 gap-2">
          {[0, 1, 2, 3].map((k) => (
            <div
              key={k}
              className="h-14 animate-pulse rounded-[var(--ma-radius-sm)] bg-[var(--ma-bg-subtle)]"
            />
          ))}
        </div>
        <div className="h-16 w-full animate-pulse rounded-[var(--ma-radius-sm)] bg-[var(--ma-bg-subtle)]" />
        <div className="flex justify-end">
          <div className="h-8 w-40 animate-pulse rounded-[var(--ma-radius-sm)] bg-[var(--ma-bg-subtle)]" />
        </div>
      </section>
    );
  }

  if (!data || data.kind === "tool_error") {
    const err = data?.kind === "tool_error" ? data : null;
    return (
      <section
        aria-label="Pre-audit tool error"
        className={cn(
          "w-full max-w-[680px] space-y-3 rounded-[var(--ma-radius-lg)] border border-[var(--ma-border-subtle)] bg-[var(--ma-bg-surface)] p-3.5",
          className,
        )}
      >
        <Banner
          variant="audit-fail"
          nonDismissible
          title={err ? `${err.tool_name} — ${err.error_code}` : "No audit payload available"}
          icon={<AlertCircle className="h-4 w-4 shrink-0 text-[var(--ma-audit-fail)]" />}
        >
          <p>{err?.error_message ?? "Re-run the MCP tool to populate this review card."}</p>
        </Banner>
        {err ? (
          <ul className="list-inside list-disc space-y-1 text-xs text-[var(--ma-text-secondary)]">
            {err.remediation_steps.slice(0, 2).map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ul>
        ) : null}
        <div className="flex items-center justify-end gap-2">
          {onRetry ? (
            <Button variant="secondary" size="sm" onClick={onRetry}>
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
              {locale === "fr" ? "Réessayer" : "Retry Tool"}
            </Button>
          ) : null}
        </div>
      </section>
    );
  }

  const isExploratory = data.kind === "exploratory";
  const siteId = isExploratory ? data.exploratory.site_id : data.report.site_id;
  const dateRange = isExploratory
    ? `${data.exploratory.meter_profile.date_start} – ${data.exploratory.meter_profile.date_end}`
    : `${data.report.savings.reporting_start} – ${data.report.savings.reporting_end}`;

  const sparkSeries: readonly TimeSeriesPlotPoint[] = isExploratory
    ? data.exploratory.raw_points.map((pt) => ({
        date: pt.timestamp.slice(0, 10),
        label: pt.timestamp.slice(0, 7),
        actual_kwh: pt.observed_value,
      }))
    : data.series;

  const vals: number[] = [];
  sparkSeries.forEach((pt) => {
    if (pt.actual_kwh !== null) vals.push(pt.actual_kwh);
    if (!isExploratory && pt.counterfactual_kwh !== null && pt.counterfactual_kwh !== undefined) {
      vals.push(pt.counterfactual_kwh);
    }
  });
  const lo = vals.length ? Math.min(...vals) : 0;
  const hi = vals.length ? Math.max(...vals) : 100;

  const dual = !isExploratory ? data.report.dual_fuel_summary : null;
  const kpis = isExploratory
    ? [
        {
          label: locale === "fr" ? "Jours valides" : "Observed Days",
          value: formatNumber(data.exploratory.meter_profile.sufficiency.observed_days),
        },
        {
          label: locale === "fr" ? "Requis min." : "Required Min",
          value: formatNumber(data.exploratory.meter_profile.sufficiency.min_required_days),
        },
        {
          label: locale === "fr" ? "Mois manquants" : "Missing Months",
          value: String(data.exploratory.missing_month_bands.length),
        },
        {
          label: locale === "fr" ? "Intervalles vides" : "Missing %",
          value: `${formatNumber(data.exploratory.meter_profile.sufficiency.missing_interval_pct, 1)}%`,
        },
      ]
    : [
        {
          label: locale === "fr" ? "Énergie évitée" : "Avoided kWh",
          value: formatNumber(dual ? dual.net_avoided_kwh : data.report.savings.avoided_kwh),
        },
        {
          label: locale === "fr" ? "Économies %" : "Savings %",
          value: `${formatNumber(dual ? dual.net_savings_pct : data.report.savings.savings_pct, 2)}%`,
        },
        {
          label: locale === "fr" ? "Coût économisé" : "Cost Saved",
          value:
            dual?.net_cost_saved !== null && dual?.net_cost_saved !== undefined
              ? formatCurrency(dual.net_cost_saved, dual.currency)
              : data.report.savings.cost_saved !== null && data.report.savings.cost_saved !== undefined
                ? formatCurrency(data.report.savings.cost_saved, data.report.savings.currency ?? "USD")
                : "—",
        },
        {
          label: "CO₂e Saved",
          value:
            dual?.net_co2_saved_kg !== null && dual?.net_co2_saved_kg !== undefined
              ? `${formatNumber(dual.net_co2_saved_kg)} kg`
              : data.report.savings.co2_saved_kg !== null && data.report.savings.co2_saved_kg !== undefined
                ? `${formatNumber(data.report.savings.co2_saved_kg)} kg`
                : "—",
        },
      ];

  const actualSpark = buildSparkPath(
    sparkSeries.map((p) => p.actual_kwh),
    620,
    56,
    lo,
    hi,
  );
  const cfSpark = isExploratory
    ? ""
    : buildSparkPath(
        sparkSeries.map((p) => p.counterfactual_kwh),
        620,
        56,
        lo,
        hi,
      );

  return (
    <section
      aria-label={`Pre-audit summary card for ${siteId}`}
      className={cn(
        "flex max-h-[320px] w-full max-w-[680px] flex-col gap-2.5 overflow-hidden rounded-[var(--ma-radius-lg)] border border-[var(--ma-border-subtle)] bg-[var(--ma-bg-surface)] p-3",
        className,
      )}
    >
      {/* Top Status Strip */}
      <AuditStatusBanner
        mode={isExploratory ? "exploratory" : "audit_ready"}
        goodnessOfFit={isExploratory ? undefined : data.report.goodness_of_fit}
        exploratory={isExploratory ? data.exploratory : undefined}
        locale={locale}
        compact
      />

      {/* Site Header */}
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <div className="flex items-center gap-2">
          <span className="font-semibold text-[var(--ma-text-primary)]">{siteId}</span>
          <Badge variant="neutral">
            {isExploratory
              ? locale === "fr"
                ? "Exploratoire"
                : "Exploratory"
              : dual
                ? "Dual-Fuel"
                : "Single-Fuel"}
          </Badge>
        </div>
        <span className="ma-tabular text-[var(--ma-text-secondary)]">{dateRange}</span>
      </div>

      {/* 4-Metric Tabular KPI Strip */}
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {kpis.map((kpi) => (
          <div
            key={kpi.label}
            className="rounded-[var(--ma-radius-sm)] border border-[var(--ma-border-subtle)] bg-[var(--ma-bg-subtle)] px-2.5 py-1.5"
          >
            <p className="truncate text-[11px] text-[var(--ma-text-secondary)]">{kpi.label}</p>
            <p className="ma-tabular truncate text-sm font-semibold text-[var(--ma-text-primary)]">
              {kpi.value}
            </p>
          </div>
        ))}
      </div>

      {/* Compact Sparkline Preview */}
      <div className="rounded-[var(--ma-radius-sm)] border border-[var(--ma-border-subtle)] bg-[var(--ma-bg-subtle)] px-2 py-1">
        <svg
          viewBox="0 0 620 56"
          role="img"
          aria-label={
            isExploratory
              ? `Raw observed sparkline for ${siteId} with missing-month dropout band`
              : `Actual vs counterfactual sparkline for ${siteId}`
          }
          className="h-12 w-full"
          preserveAspectRatio="none"
        >
          <defs>
            <pattern
              id={hatchId}
              width="6"
              height="6"
              patternUnits="userSpaceOnUse"
              patternTransform="rotate(45)"
            >
              <rect width="6" height="6" fill="var(--ma-data-gap-fill)" />
              <line x1="0" y1="0" x2="0" y2="6" stroke="var(--ma-data-gap-stroke)" strokeWidth="1.2" />
            </pattern>
          </defs>
          {isExploratory ? (
            <rect
              x="290"
              y="2"
              width="120"
              height="52"
              fill={`url(#${hatchId})`}
              stroke="var(--ma-data-gap-stroke)"
              strokeDasharray="3 2"
            />
          ) : null}
          {!isExploratory && cfSpark ? (
            <path
              d={cfSpark}
              data-series="counterfactual"
              fill="none"
              stroke="var(--ma-data-counterfactual)"
              strokeWidth="2"
              strokeDasharray="5 3"
            />
          ) : null}
          {actualSpark ? (
            <path
              d={actualSpark}
              data-series="actual"
              fill="none"
              stroke="var(--ma-data-actual)"
              strokeWidth="2.2"
            />
          ) : null}
        </svg>
      </div>

      {/* Footer CTA */}
      <div className="flex items-center justify-between gap-2">
        <span className="truncate text-[11px] text-[var(--ma-text-secondary)]">
          {isExploratory
            ? locale === "fr"
              ? "Lecture seule · Aucune économie calculée"
              : "Read-only · No savings computed"
            : locale === "fr"
              ? "Lecture seule · Prêt pour révision"
              : "Read-only · Grounded deterministic output"}
        </span>
        <Button variant="primary" size="sm" onClick={onExpand}>
          <Maximize2 className="h-3.5 w-3.5" aria-hidden="true" />
          {locale === "fr" ? "Ouvrir le tableau" : "Expand Review Board"}
        </Button>
      </div>
    </section>
  );
}
