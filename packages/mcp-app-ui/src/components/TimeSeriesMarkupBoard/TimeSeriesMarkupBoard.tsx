import { Flag, SquareDashedMousePointer } from "lucide-react";
import { useId, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import { Badge } from "../../primitives/Badge/Badge";
import { Button } from "../../primitives/Button/Button";
import type {
  AskAiPayload,
  DateGap,
  LocaleCode,
  MarkupSelection,
  NreChangePoint,
  PreAuditFlag,
  SlopeBreakDiagnostic,
  TempCounterfactualCurvePoint,
  TempScatterPoint,
  TimeSeriesPlotPoint,
} from "../../types/contracts";
import { cn, formatNumber } from "../../utils/cn";
import { MarkupAskPopover } from "../MarkupAskPopover/MarkupAskPopover";

export type ChartLens = "time_series" | "temp_scatter";

export interface TimeSeriesMarkupBoardProps {
  mode: "audit_ready" | "exploratory";
  siteId: string;
  unit?: string;
  series: readonly TimeSeriesPlotPoint[];
  tempScatterPoints?: readonly TempScatterPoint[];
  tempCfCurve?: readonly TempCounterfactualCurvePoint[];
  defaultLens?: ChartLens;
  dateGaps?: readonly DateGap[];
  missingMonthBands?: readonly string[];
  nreChangePoints?: readonly NreChangePoint[];
  slopeBreak?: SlopeBreakDiagnostic | null;
  flags?: readonly PreAuditFlag[];
  locale?: LocaleCode;
  onAskAi: (payload: AskAiPayload) => void;
  onSaveFlag: (flag: PreAuditFlag) => void;
  className?: string;
}

const SVG_W = 760;
const SVG_H = 290;
const PAD = { top: 34, right: 20, bottom: 42, left: 68 };
const PLOT_W = SVG_W - PAD.left - PAD.right;
const PLOT_H = SVG_H - PAD.top - PAD.bottom;
const COLD_THRESHOLD_C = -15;

function buildPath(points: ReadonlyArray<{ x: number; y: number | null }>): string {
  let d = "";
  let penDown = false;
  for (const pt of points) {
    if (pt.y === null) {
      penDown = false;
      continue;
    }
    d += `${penDown ? "L" : "M"} ${pt.x.toFixed(1)} ${pt.y.toFixed(1)} `;
    penDown = true;
  }
  return d.trim();
}

function findClosestIndex(dates: readonly string[], target: string): number {
  const exact = dates.indexOf(target);
  if (exact >= 0) return exact;
  const targetMs = Date.parse(target);
  if (Number.isNaN(targetMs)) return 0;
  let bestIdx = 0;
  let bestDiff = Number.POSITIVE_INFINITY;
  dates.forEach((d, i) => {
    const diff = Math.abs(Date.parse(d) - targetMs);
    if (diff < bestDiff) {
      bestDiff = diff;
      bestIdx = i;
    }
  });
  return bestIdx;
}

export function TimeSeriesMarkupBoard({
  mode,
  siteId,
  unit = "kWh",
  series,
  tempScatterPoints = [],
  tempCfCurve = [],
  defaultLens = "time_series",
  dateGaps = [],
  missingMonthBands = [],
  nreChangePoints = [],
  slopeBreak,
  flags = [],
  locale = "en",
  onAskAi,
  onSaveFlag,
  className,
}: TimeSeriesMarkupBoardProps) {
  const patternId = useId().replace(/:/g, "");
  const titleId = useId();
  const descId = useId();
  const svgRef = useRef<SVGSVGElement | null>(null);

  const [chartLens, setChartLens] = useState<ChartLens>(defaultLens);
  const [focusedDate, setFocusedDate] = useState<string | null>(null);
  const [hoverText, setHoverText] = useState<string | null>(null);
  const [dragStartX, setDragStartX] = useState<number | null>(null);
  const [dragCurrX, setDragCurrX] = useState<number | null>(null);
  const [dragBox, setDragBox] = useState<{
    x1: number;
    x2: number;
    startIdx: number;
    endIdx: number;
  } | null>(null);
  const [selection, setSelection] = useState<MarkupSelection | null>(null);
  const [popoverOpen, setPopoverOpen] = useState(false);

  const isExploratory = mode === "exploratory";
  const coldThreshold = slopeBreak?.threshold_temp_c ?? COLD_THRESHOLD_C;

  const {
    maxVal,
    minVal,
    xForIndex,
    yForVal,
    yTicks,
    actualPath,
    counterfactualPath,
    dates,
    coldBands,
    nreIndices,
  } = useMemo(() => {
    const vals: number[] = [];
    for (const pt of series) {
      if (pt.actual_kwh !== null) vals.push(pt.actual_kwh);
      if (
        !isExploratory &&
        pt.counterfactual_kwh !== null &&
        pt.counterfactual_kwh !== undefined
      ) {
        vals.push(pt.counterfactual_kwh);
      }
    }
    const rawMin = vals.length > 0 ? Math.min(...vals) : 0;
    const rawMax = vals.length > 0 ? Math.max(...vals) : 100;
    const padVal = Math.max((rawMax - rawMin) * 0.12, 10);
    const lo = Math.max(0, Math.floor((rawMin - padVal) / 100) * 100);
    const hi = Math.ceil((rawMax + padVal) / 100) * 100 || 100;

    const xFn = (idx: number) =>
      series.length <= 1 ? PAD.left + PLOT_W / 2 : PAD.left + (idx / (series.length - 1)) * PLOT_W;
    const yFn = (val: number) => PAD.top + PLOT_H - ((val - lo) / (hi - lo)) * PLOT_H;

    const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => lo + (hi - lo) * f);

    const actPts = series.map((pt, i) => ({
      x: xFn(i),
      y: pt.actual_kwh !== null ? yFn(pt.actual_kwh) : null,
    }));
    const cfPts = isExploratory
      ? []
      : series.map((pt, i) => ({
          x: xFn(i),
          y:
            pt.counterfactual_kwh !== null && pt.counterfactual_kwh !== undefined
              ? yFn(pt.counterfactual_kwh)
              : null,
        }));

    // Merge consecutive cold days (< threshold) into clean cool-blue background bands.
    const stepW = series.length > 1 ? PLOT_W / (series.length - 1) : PLOT_W;
    const bands: Array<{ key: string; x: number; w: number }> = [];
    let bandStart: number | null = null;
    for (let i = 0; i <= series.length; i += 1) {
      const pt = series[i];
      const isCold =
        pt !== undefined &&
        pt.temperature_c !== null &&
        pt.temperature_c !== undefined &&
        pt.temperature_c < coldThreshold;
      if (isCold && bandStart === null) {
        bandStart = i;
      } else if (!isCold && bandStart !== null) {
        const bx = Math.max(PAD.left, xFn(bandStart) - stepW / 2);
        const ex = Math.min(PAD.left + PLOT_W, xFn(i - 1) + stepW / 2);
        bands.push({
          key: `cold-${bandStart}-${i - 1}`,
          x: bx,
          w: Math.max(ex - bx, 12),
        });
        bandStart = null;
      }
    }

    const ds = series.map((pt) => pt.date);
    const nreSet = new Set<number>();
    if (!isExploratory) {
      nreChangePoints.forEach((cp) => {
        if (ds.length > 0) nreSet.add(findClosestIndex(ds, cp.change_date));
      });
    }

    return {
      minVal: lo,
      maxVal: hi,
      xForIndex: xFn,
      yForVal: yFn,
      yTicks: ticks,
      actualPath: buildPath(actPts),
      counterfactualPath: buildPath(cfPts),
      dates: ds,
      coldBands: bands,
      nreIndices: nreSet,
    };
  }, [series, isExploratory, coldThreshold, nreChangePoints]);

  // Pre-computed scatter & curve points (zero client-side regression math).
  const scatterData = useMemo(() => {
    const resolvedPoints: readonly TempScatterPoint[] =
      tempScatterPoints.length > 0
        ? tempScatterPoints
        : series
            .filter((pt) => pt.temperature_c !== null && pt.temperature_c !== undefined)
            .map((pt) => ({
              date: pt.date,
              temp_c: pt.temperature_c ?? 0,
              pre_kwh: null,
              post_kwh: pt.actual_kwh,
              cf_kwh: isExploratory ? null : pt.counterfactual_kwh ?? null,
            }));
    const curve = isExploratory ? [] : tempCfCurve;

    const temps: number[] = [];
    const vals: number[] = [];
    resolvedPoints.forEach((pt) => {
      temps.push(pt.temp_c);
      if (pt.pre_kwh !== null && pt.pre_kwh !== undefined) vals.push(pt.pre_kwh);
      if (pt.post_kwh !== null && pt.post_kwh !== undefined) vals.push(pt.post_kwh);
      if (!isExploratory && pt.cf_kwh !== null && pt.cf_kwh !== undefined) vals.push(pt.cf_kwh);
    });
    curve.forEach((cp) => {
      temps.push(cp.temp_c);
      vals.push(cp.cf_kwh);
    });

    const minT = temps.length > 0 ? Math.min(...temps) - 1.5 : -20;
    const maxT = temps.length > 0 ? Math.max(...temps) + 1.5 : 30;
    const safeMaxT = maxT <= minT ? minT + 5 : maxT;
    const rawMinV = vals.length > 0 ? Math.min(...vals) : 0;
    const rawMaxV = vals.length > 0 ? Math.max(...vals) : 100;
    const padV = Math.max((rawMaxV - rawMinV) * 0.1, 10);
    const minV = Math.max(0, rawMinV - padV);
    const maxV = rawMaxV + padV <= minV ? minV + 100 : rawMaxV + padV;

    const xOfTemp = (t: number) => PAD.left + ((t - minT) / (safeMaxT - minT)) * PLOT_W;
    const yOfEnergy = (v: number) => PAD.top + PLOT_H - ((v - minV) / (maxV - minV)) * PLOT_H;

    const cfPath = buildPath(
      curve.map((cp) => ({ x: xOfTemp(cp.temp_c), y: yOfEnergy(cp.cf_kwh) })),
    );
    const xTicks = [0, 0.2, 0.4, 0.6, 0.8, 1].map((f) => minT + (safeMaxT - minT) * f);
    const scatterYTicks = [0, 0.25, 0.5, 0.75, 1].map((f) => minV + (maxV - minV) * f);

    return {
      points: resolvedPoints,
      minT,
      maxT: safeMaxT,
      xOfTemp,
      yOfEnergy,
      cfPath,
      xTicks,
      scatterYTicks,
    };
  }, [tempScatterPoints, tempCfCurve, series, isExploratory]);

  const toSvgX = (clientX: number): number => {
    const svg = svgRef.current;
    if (!svg) return PAD.left;
    const rect = svg.getBoundingClientRect();
    const scaled = ((clientX - rect.left) / Math.max(rect.width, 1)) * SVG_W;
    return Math.min(PAD.left + PLOT_W, Math.max(PAD.left, scaled));
  };

  const indexFromSvgX = (svgX: number): number => {
    if (series.length <= 1) return 0;
    const ratio = (svgX - PAD.left) / PLOT_W;
    return Math.max(0, Math.min(series.length - 1, Math.round(ratio * (series.length - 1))));
  };

  const openRangeSelection = (
    startIdx: number,
    endIdx: number,
    suggestedCategory: MarkupSelection["suggested_category"] = "general",
  ) => {
    const s = Math.min(startIdx, endIdx);
    const e = Math.max(startIdx, endIdx);
    const startPt = series[s];
    const endPt = series[e];
    if (!startPt || !endPt) return;
    const label = startPt.date === endPt.date ? startPt.date : `${startPt.date} to ${endPt.date}`;
    const x1 = xForIndex(s);
    const x2 = s === e ? Math.min(PAD.left + PLOT_W, x1 + 24) : xForIndex(e);
    setDragBox({ x1: Math.min(x1, x2), x2: Math.max(x1, x2), startIdx: s, endIdx: e });
    setSelection({
      target_type: "chart_range",
      target_id: `range-${startPt.date}-${endPt.date}`,
      target_label: label,
      start_date: startPt.date,
      end_date: endPt.date,
      summary: isExploratory
        ? `Raw exploratory interval selection (${e - s + 1} plotted points, unnormalized).`
        : `Selected ${e - s + 1} points (${label}) comparing actual vs. counterfactual baseline.`,
      suggested_category: suggestedCategory,
    });
    setPopoverOpen(true);
  };

  const formatSeriesHover = (idx: number): string => {
    const pt = series[idx];
    if (!pt) return "";
    const parts = [pt.date];
    if (pt.actual_kwh !== null) parts.push(`Act: ${formatNumber(pt.actual_kwh)}`);
    if (!isExploratory && pt.counterfactual_kwh !== null && pt.counterfactual_kwh !== undefined) {
      parts.push(`CF: ${formatNumber(pt.counterfactual_kwh)}`);
    }
    if (nreIndices.has(idx)) parts.push("NRE");
    if (pt.temperature_c !== null && pt.temperature_c !== undefined && pt.temperature_c < coldThreshold) {
      parts.push("< -15°C");
    }
    return parts.join(" · ");
  };

  const formatScatterHover = (pt: TempScatterPoint): string => {
    const parts = [`${formatNumber(pt.temp_c, 1)}°C`];
    if (pt.pre_kwh !== null && pt.pre_kwh !== undefined) {
      parts.push(`Pre: ${formatNumber(pt.pre_kwh)} ${unit}`);
    }
    if (pt.post_kwh !== null && pt.post_kwh !== undefined) {
      parts.push(`Post: ${formatNumber(pt.post_kwh)} ${unit}`);
    }
    if (!isExploratory && pt.cf_kwh !== null && pt.cf_kwh !== undefined) {
      parts.push(`CF: ${formatNumber(pt.cf_kwh)} ${unit}`);
    }
    if (pt.temp_c < coldThreshold) parts.push("< -15°C");
    return parts.join(" · ");
  };

  const handlePointerDown = (e: ReactPointerEvent<SVGSVGElement>) => {
    if (chartLens !== "time_series" || e.button !== 0 || series.length === 0) return;
    const x = toSvgX(e.clientX);
    setDragStartX(x);
    setDragCurrX(x);
    setPopoverOpen(false);
    e.currentTarget.setPointerCapture(e.pointerId);
  };

  const handlePointerMove = (e: ReactPointerEvent<SVGSVGElement>) => {
    if (chartLens !== "time_series" || series.length === 0) return;
    const x = toSvgX(e.clientX);
    setHoverText(formatSeriesHover(indexFromSvgX(x)));
    if (dragStartX === null) return;
    setDragCurrX(x);
  };

  const handlePointerUp = (e: ReactPointerEvent<SVGSVGElement>) => {
    if (chartLens !== "time_series" || dragStartX === null || dragCurrX === null) return;
    const start = Math.min(dragStartX, dragCurrX);
    const end = Math.max(dragStartX, dragCurrX);
    setDragStartX(null);
    setDragCurrX(null);
    if (e.currentTarget.hasPointerCapture(e.pointerId)) {
      e.currentTarget.releasePointerCapture(e.pointerId);
    }
    if (end - start < 8) return;
    openRangeSelection(indexFromSvgX(start), indexFromSvgX(end), isExploratory ? "gap" : "general");
  };

  const handleJumpToDate = (dateStr: string) => {
    setFocusedDate(dateStr);
    setHoverText(null);
    setChartLens("time_series");
  };

  const gapRects = useMemo(() => {
    if (series.length === 0) return [];
    const rects: Array<{ key: string; x: number; w: number; label: string }> = [];
    if (dateGaps.length > 0) {
      for (const gap of dateGaps) {
        const s = findClosestIndex(dates, gap.gap_start);
        const e = findClosestIndex(dates, gap.gap_end);
        const x1 = xForIndex(Math.min(s, e)) - 8;
        const x2 = xForIndex(Math.max(s, e)) + 8;
        rects.push({
          key: `${gap.gap_start}-${gap.gap_end}`,
          x: Math.max(PAD.left, x1),
          w: Math.max(18, Math.min(PAD.left + PLOT_W, x2) - Math.max(PAD.left, x1)),
          label: gap.reason === "meter_dropout_zero_filled" ? "Dropout" : "Gap",
        });
      }
      return rects;
    }
    for (const ym of missingMonthBands) {
      const s = findClosestIndex(dates, `${ym}-01`);
      const x = Math.max(PAD.left, xForIndex(s) - 14);
      rects.push({ key: ym, x, w: 28, label: ym });
    }
    return rects;
  }, [dateGaps, missingMonthBands, dates, series.length, xForIndex]);

  const activeSelectionOverlay =
    dragStartX !== null && dragCurrX !== null
      ? { x: Math.min(dragStartX, dragCurrX), w: Math.max(2, Math.abs(dragCurrX - dragStartX)) }
      : dragBox
        ? { x: dragBox.x1, w: Math.max(10, dragBox.x2 - dragBox.x1) }
        : null;

  const xLabelStep = Math.max(1, Math.ceil(series.length / 7));
  const dateRangeReadout =
    chartLens === "temp_scatter"
      ? `${scatterData.points.length} pts`
      : series.length > 0
        ? `${series[0]?.date ?? ""} → ${series[series.length - 1]?.date ?? ""} (${series.length} pts)`
        : "0 pts";

  const focusedIdx = focusedDate && dates.length > 0 ? findClosestIndex(dates, focusedDate) : null;

  return (
    <div
      className={cn(
        "space-y-2.5 rounded-[var(--ma-radius-md)] border border-[var(--ma-border-subtle)] bg-[var(--ma-bg-surface)] p-3",
        className,
      )}
    >
      {/* Single-Card Header: Inline Legend + Date/Point Readout + Segmented Toggle */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2.5 text-xs">
          {chartLens === "time_series" ? (
            <>
              <span className="inline-flex items-center gap-1.5 font-medium text-[var(--ma-text-primary)]">
                <svg width="18" height="8" aria-hidden="true">
                  <line x1="0" y1="4" x2="18" y2="4" stroke="var(--ma-data-actual)" strokeWidth="2.5" />
                </svg>
                {locale === "fr" ? "Réel" : "Actual"} ({unit})
              </span>
              {!isExploratory ? (
                <span className="inline-flex items-center gap-1.5 font-medium text-[var(--ma-text-primary)]">
                  <svg width="18" height="8" aria-hidden="true">
                    <line
                      x1="0"
                      y1="4"
                      x2="18"
                      y2="4"
                      stroke="var(--ma-data-counterfactual)"
                      strokeWidth="2.2"
                      strokeDasharray="5 3"
                    />
                  </svg>
                  {locale === "fr" ? "Contrefactuel" : "Counterfactual"}
                </span>
              ) : (
                <Badge variant="gap">
                  {locale === "fr" ? "Brut non normalisé" : "Raw Unnormalized"}
                </Badge>
              )}
              {gapRects.length > 0 ? (
                <span className="inline-flex items-center gap-1.5 text-[var(--ma-text-secondary)]">
                  <svg width="14" height="10" aria-hidden="true">
                    <rect
                      x="0.5"
                      y="0.5"
                      width="13"
                      height="9"
                      fill="var(--ma-data-gap-fill)"
                      stroke="var(--ma-data-gap-stroke)"
                      strokeDasharray="2 1"
                    />
                  </svg>
                  {locale === "fr" ? "Écart" : "Missing gap"}
                </span>
              ) : null}
              {!isExploratory && (coldBands.length > 0 || slopeBreak?.detected) ? (
                <span className="inline-flex items-center gap-1.5 text-[var(--ma-text-secondary)]">
                  <svg width="14" height="10" aria-hidden="true">
                    <rect
                      x="0.5"
                      y="0.5"
                      width="13"
                      height="9"
                      fill="var(--ma-data-cold-fill)"
                      stroke="var(--ma-data-cold)"
                      strokeDasharray="2 1"
                    />
                  </svg>
                  {locale === "fr" ? "Régime < -15 °C" : "< -15°C regime"}
                </span>
              ) : null}
              {!isExploratory && nreChangePoints.length > 0 ? (
                <span className="inline-flex items-center gap-1.5 text-[var(--ma-text-secondary)]">
                  <svg width="10" height="10" aria-hidden="true">
                    <polygon points="5,0 10,5 5,10 0,5" fill="var(--ma-data-nre)" />
                  </svg>
                  {locale === "fr" ? "ÉNR" : "NRE"}
                </span>
              ) : null}
            </>
          ) : (
            <>
              <span className="inline-flex items-center gap-1.5 font-medium text-[var(--ma-text-primary)]">
                <svg width="12" height="12" aria-hidden="true">
                  <circle
                    cx="6"
                    cy="6"
                    r="4"
                    fill="none"
                    stroke="var(--ma-text-secondary)"
                    strokeWidth="1.6"
                  />
                </svg>
                {locale === "fr" ? "Pré observé" : "Pre Observed"}
              </span>
              <span className="inline-flex items-center gap-1.5 font-medium text-[var(--ma-text-primary)]">
                <svg width="12" height="12" aria-hidden="true">
                  <polygon points="6,1 11,6 6,11 1,6" fill="var(--ma-data-actual)" />
                </svg>
                {locale === "fr" ? "Post observé" : "Post Observed"}
              </span>
              {!isExploratory ? (
                <span className="inline-flex items-center gap-1.5 font-medium text-[var(--ma-text-primary)]">
                  <svg width="18" height="8" aria-hidden="true">
                    <line
                      x1="0"
                      y1="4"
                      x2="18"
                      y2="4"
                      stroke="var(--ma-data-counterfactual)"
                      strokeWidth="2.2"
                      strokeDasharray="5 3"
                    />
                  </svg>
                  {locale === "fr" ? "Contrefactuel OpenDSM" : "OpenDSM Counterfactual"}
                </span>
              ) : null}
              <span className="inline-flex items-center gap-1.5 text-[var(--ma-text-secondary)]">
                <svg width="14" height="10" aria-hidden="true">
                  <rect
                    x="0.5"
                    y="0.5"
                    width="13"
                    height="9"
                    fill="var(--ma-data-cold-fill)"
                    stroke="var(--ma-data-cold)"
                    strokeDasharray="2 1"
                  />
                </svg>
                {locale === "fr" ? "Régime < -15 °C" : "< -15°C regime"}
              </span>
            </>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <span className="ma-tabular text-[11px] text-[var(--ma-text-secondary)]">
            {dateRangeReadout}
          </span>
          <div
            role="group"
            aria-label={locale === "fr" ? "Vue du graphique" : "Chart view"}
            className="inline-flex items-center gap-0.5 rounded-[var(--ma-radius-sm)] border border-[var(--ma-border-strong)] bg-[var(--ma-bg-subtle)] p-0.5"
          >
            <button
              type="button"
              aria-pressed={chartLens === "time_series"}
              data-testid="lens-time-series"
              onClick={() => {
                setHoverText(null);
                setChartLens("time_series");
              }}
              className={cn(
                "rounded-[3px] px-2 py-0.5 text-[11px] font-semibold transition-colors",
                chartLens === "time_series"
                  ? "bg-[var(--ma-bg-elevated)] text-[var(--ma-text-primary)] shadow-xs"
                  : "text-[var(--ma-text-secondary)] hover:text-[var(--ma-text-primary)]",
              )}
            >
              {locale === "fr" ? "Séries temporelles" : "Time Series"}
            </button>
            <button
              type="button"
              aria-pressed={chartLens === "temp_scatter"}
              data-testid="lens-temp-scatter"
              onClick={() => {
                setHoverText(null);
                setChartLens("temp_scatter");
              }}
              className={cn(
                "rounded-[3px] px-2 py-0.5 text-[11px] font-semibold transition-colors",
                chartLens === "temp_scatter"
                  ? "bg-[var(--ma-bg-elevated)] text-[var(--ma-text-primary)] shadow-xs"
                  : "text-[var(--ma-text-secondary)] hover:text-[var(--ma-text-primary)]",
              )}
            >
              {locale === "fr" ? "Nuage temp." : "Temp Scatter"}
            </button>
          </div>
          {chartLens === "time_series" ? (
            <>
              <span className="hidden items-center gap-1 text-[11px] text-[var(--ma-text-secondary)] xl:inline-flex">
                <SquareDashedMousePointer
                  className="h-3.5 w-3.5 text-[var(--ma-markup-accent)]"
                  aria-hidden="true"
                />
                {locale === "fr" ? "Glisser" : "Drag"}
              </span>
              <MarkupAskPopover
                open={popoverOpen}
                onOpenChange={setPopoverOpen}
                selection={selection}
                siteId={siteId}
                auditStatus={isExploratory ? "NOT_AUDIT_READY" : "AUDIT_READY"}
                locale={locale}
                onAskAi={onAskAi}
                onSaveFlag={(flag) => {
                  onSaveFlag(flag);
                  setDragBox(null);
                }}
                trigger={
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => {
                      if (series.length === 0) return;
                      if (nreChangePoints[0]) {
                        const idx = findClosestIndex(dates, nreChangePoints[0].change_date);
                        openRangeSelection(
                          Math.max(0, idx - 1),
                          Math.min(series.length - 1, idx + 1),
                          "nre",
                        );
                      } else if (dateGaps[0]) {
                        const s = findClosestIndex(dates, dateGaps[0].gap_start);
                        const e = findClosestIndex(dates, dateGaps[0].gap_end);
                        openRangeSelection(s, e, "gap");
                      } else {
                        openRangeSelection(0, Math.min(2, series.length - 1), "general");
                      }
                    }}
                  >
                    <Flag
                      className="h-3.5 w-3.5 text-[var(--ma-markup-accent)]"
                      aria-hidden="true"
                    />
                    {locale === "fr" ? "Annoter plage" : "Markup Range"}
                  </Button>
                }
              />
            </>
          ) : null}
        </div>
      </div>

      {/* Fixed-Height Vector SVG Stage (Zero Layout Shift Between Lenses) */}
      <div className="relative overflow-x-auto">
        {hoverText ? (
          <div
            data-testid="chart-hover-readout"
            className="ma-tabular pointer-events-none absolute top-1.5 right-2.5 z-10 rounded-[var(--ma-radius-sm)] border border-[var(--ma-border-strong)] bg-[var(--ma-bg-elevated)] px-2 py-0.5 text-[11px] text-[var(--ma-text-primary)] shadow-xs"
          >
            {hoverText}
          </div>
        ) : null}

        {chartLens === "time_series" ? (
          <svg
            ref={svgRef}
            viewBox={`0 0 ${SVG_W} ${SVG_H}`}
            role="img"
            aria-labelledby={`${titleId} ${descId}`}
            data-testid="time-series-svg"
            onPointerDown={handlePointerDown}
            onPointerMove={handlePointerMove}
            onPointerLeave={() => setHoverText(null)}
            onPointerUp={handlePointerUp}
            className="h-auto w-full min-w-[520px] cursor-crosshair select-none touch-none"
          >
            <title id={titleId}>
              {isExploratory
                ? `Exploratory raw consumption chart for ${siteId} (not audit-ready)`
                : `Actual versus counterfactual consumption chart for ${siteId}`}
            </title>
            <desc id={descId}>
              {isExploratory
                ? `${series.length} raw points ranging ${formatNumber(minVal)} to ${formatNumber(maxVal)} ${unit}. Counterfactual baseline is hidden. Missing bands: ${missingMonthBands.join(", ") || "none"}.`
                : `${series.length} points comparing actual metered consumption against weather-normalized counterfactual baseline.`}
            </desc>

            <defs>
              <pattern
                id={patternId}
                width="8"
                height="8"
                patternUnits="userSpaceOnUse"
                patternTransform="rotate(45)"
              >
                <rect width="8" height="8" fill="var(--ma-data-gap-fill)" />
                <line
                  x1="0"
                  y1="0"
                  x2="0"
                  y2="8"
                  stroke="var(--ma-data-gap-stroke)"
                  strokeWidth="1.5"
                />
              </pattern>
            </defs>

            {/* Horizontal gridlines + Y-axis labels */}
            {yTicks.map((tick) => {
              const y = yForVal(tick);
              return (
                <g key={tick}>
                  <line
                    x1={PAD.left}
                    y1={y}
                    x2={PAD.left + PLOT_W}
                    y2={y}
                    stroke="var(--ma-border-subtle)"
                    strokeWidth="1"
                  />
                  <text
                    x={PAD.left - 8}
                    y={y + 3}
                    textAnchor="end"
                    fill="var(--ma-text-secondary)"
                    fontSize="10"
                    style={{
                      fontFamily: "var(--ma-font-mono)",
                      fontVariantNumeric: "tabular-nums",
                    }}
                  >
                    {formatNumber(tick)}
                  </text>
                </g>
              );
            })}

            {/* Merged < -15°C Cold-Snap Regime Bands (subtle cool-blue/slate) */}
            {!isExploratory
              ? coldBands.map((band) => (
                  <rect
                    key={band.key}
                    data-testid="cold-snap-band"
                    x={band.x}
                    y={PAD.top}
                    width={band.w}
                    height={PLOT_H}
                    fill="var(--ma-data-cold-fill)"
                    stroke="var(--ma-data-cold)"
                    strokeDasharray="3 2"
                    strokeWidth="0.8"
                  />
                ))
              : null}

            {/* Gap / Dropout hatched bands */}
            {gapRects.map((rect) => (
              <g key={rect.key} data-testid="gap-band">
                <rect
                  x={rect.x}
                  y={PAD.top}
                  width={rect.w}
                  height={PLOT_H}
                  fill={`url(#${patternId})`}
                  stroke="var(--ma-data-gap-stroke)"
                  strokeDasharray="3 2"
                  strokeWidth="1"
                />
                <text
                  x={rect.x + rect.w / 2}
                  y={PAD.top + 12}
                  textAnchor="middle"
                  fill="var(--ma-text-primary)"
                  fontSize="9"
                  fontWeight="600"
                >
                  {rect.label}
                </text>
              </g>
            ))}

            {/* Counterfactual Baseline — strictly suppressed on exploratory runs */}
            {!isExploratory && counterfactualPath ? (
              <path
                d={counterfactualPath}
                data-series="counterfactual"
                fill="none"
                stroke="var(--ma-data-counterfactual)"
                strokeWidth="2.2"
                strokeDasharray="6 4"
              />
            ) : null}

            {/* Actual Metered Series */}
            {actualPath ? (
              <path
                d={actualPath}
                data-series="actual"
                fill="none"
                stroke="var(--ma-data-actual)"
                strokeWidth="2.5"
              />
            ) : null}

            {/* Observed point markers */}
            {series.map((pt, i) => {
              if (pt.actual_kwh === null) return null;
              return (
                <circle
                  key={pt.date}
                  cx={xForIndex(i)}
                  cy={yForVal(pt.actual_kwh)}
                  r="3"
                  fill="var(--ma-data-actual)"
                  stroke="var(--ma-bg-surface)"
                  strokeWidth="1"
                />
              );
            })}

            {/* Focused date marker jumped from Temp Scatter */}
            {focusedIdx !== null ? (
              <line
                data-testid="scatter-focused-date-line"
                x1={xForIndex(focusedIdx)}
                y1={PAD.top}
                x2={xForIndex(focusedIdx)}
                y2={PAD.top + PLOT_H}
                stroke="var(--ma-data-actual)"
                strokeWidth="1.8"
              />
            ) : null}

            {/* PELT NRE Change-Point Markers (vertical amber line + unclipped full diamond) */}
            {!isExploratory
              ? nreChangePoints.map((cp) => {
                  const idx = findClosestIndex(dates, cp.change_date);
                  const x = xForIndex(idx);
                  const dy = PAD.top - 10;
                  return (
                    <g key={`${cp.index}-${cp.change_date}`} data-testid="nre-marker">
                      <line
                        x1={x}
                        y1={PAD.top}
                        x2={x}
                        y2={PAD.top + PLOT_H}
                        stroke="var(--ma-data-nre)"
                        strokeWidth="1.8"
                        strokeDasharray="4 3"
                      />
                      <polygon
                        points={`${x},${dy - 5.5} ${x + 5.5},${dy} ${x},${dy + 5.5} ${x - 5.5},${dy}`}
                        fill="var(--ma-data-nre)"
                      />
                      <text
                        x={x + 8}
                        y={dy + 3}
                        fill="var(--ma-text-primary)"
                        fontSize="9"
                        fontWeight="600"
                      >
                        NRE {cp.change_date}
                      </text>
                    </g>
                  );
                })
              : null}

            {/* Saved Bluebeam Flag Callout Pins */}
            {flags
              .filter((f) => f.start_date)
              .map((flag, i) => {
                const idx = findClosestIndex(dates, flag.start_date ?? dates[0] ?? "");
                const x = xForIndex(idx);
                return (
                  <g key={flag.flag_id} data-testid="saved-flag-pin">
                    <line
                      x1={x}
                      y1={PAD.top}
                      x2={x}
                      y2={PAD.top + PLOT_H}
                      stroke="var(--ma-markup-accent)"
                      strokeWidth="1.5"
                    />
                    <rect
                      x={x - 10}
                      y={PAD.top + 4}
                      width="20"
                      height="14"
                      rx="3"
                      fill="var(--ma-markup-accent)"
                    />
                    <text
                      x={x}
                      y={PAD.top + 14}
                      textAnchor="middle"
                      fill="var(--ma-bg-surface)"
                      fontSize="9"
                      fontWeight="700"
                    >
                      F{i + 1}
                    </text>
                  </g>
                );
              })}

            {/* Active Bluebeam Drag-to-Box Marquee */}
            {activeSelectionOverlay ? (
              <rect
                data-testid="bluebeam-selection-box"
                x={activeSelectionOverlay.x}
                y={PAD.top}
                width={activeSelectionOverlay.w}
                height={PLOT_H}
                fill="var(--ma-markup-fill)"
                stroke="var(--ma-markup-accent)"
                strokeWidth="2"
                strokeDasharray="5 3"
              />
            ) : null}

            {/* X-axis baseline & labels */}
            <line
              x1={PAD.left}
              y1={PAD.top + PLOT_H}
              x2={PAD.left + PLOT_W}
              y2={PAD.top + PLOT_H}
              stroke="var(--ma-border-strong)"
              strokeWidth="1"
            />
            {series.map((pt, i) => {
              if (i % xLabelStep !== 0 && i !== series.length - 1) return null;
              return (
                <text
                  key={`x-${pt.date}`}
                  x={xForIndex(i)}
                  y={PAD.top + PLOT_H + 18}
                  textAnchor="middle"
                  fill="var(--ma-text-secondary)"
                  fontSize="10"
                  style={{
                    fontFamily: "var(--ma-font-mono)",
                    fontVariantNumeric: "tabular-nums",
                  }}
                >
                  {pt.label}
                </text>
              );
            })}
            <text
              x={PAD.left + PLOT_W / 2}
              y={SVG_H - 6}
              textAnchor="middle"
              fill="var(--ma-text-secondary)"
              fontSize="10"
            >
              {locale === "fr" ? "Période (Lecture seule)" : "Period (Read-only review canvas)"}
            </text>
          </svg>
        ) : (
          <svg
            viewBox={`0 0 ${SVG_W} ${SVG_H}`}
            role="group"
            aria-labelledby={`${titleId} ${descId}`}
            data-testid="temp-scatter-svg"
            onPointerLeave={() => setHoverText(null)}
            className="h-auto w-full min-w-[520px] select-none"
          >
            <title id={titleId}>
              {`Energy versus outdoor temperature scatter plot for ${siteId}`}
            </title>
            <desc id={descId}>
              {`${scatterData.points.length} temperature points comparing Pre Observed, Post Observed, and OpenDSM counterfactual curve. Click any point to focus its date on Time Series.`}
            </desc>

            {/* Subtle cool-tint zone & dashed line left of -15°C */}
            {scatterData.minT < coldThreshold ? (
              <g data-testid="scatter-cold-zone">
                <rect
                  x={PAD.left}
                  y={PAD.top}
                  width={Math.max(
                    0,
                    Math.min(PAD.left + PLOT_W, scatterData.xOfTemp(coldThreshold)) - PAD.left,
                  )}
                  height={PLOT_H}
                  fill="var(--ma-data-cold-fill)"
                />
                {scatterData.maxT > coldThreshold ? (
                  <line
                    x1={scatterData.xOfTemp(coldThreshold)}
                    y1={PAD.top}
                    x2={scatterData.xOfTemp(coldThreshold)}
                    y2={PAD.top + PLOT_H}
                    stroke="var(--ma-data-cold)"
                    strokeWidth="1.2"
                    strokeDasharray="4 3"
                  />
                ) : null}
              </g>
            ) : null}

            {/* Y gridlines */}
            {scatterData.scatterYTicks.map((tick) => {
              const y = scatterData.yOfEnergy(tick);
              return (
                <g key={tick}>
                  <line
                    x1={PAD.left}
                    y1={y}
                    x2={PAD.left + PLOT_W}
                    y2={y}
                    stroke="var(--ma-border-subtle)"
                    strokeWidth="1"
                  />
                  <text
                    x={PAD.left - 8}
                    y={y + 3}
                    textAnchor="end"
                    fill="var(--ma-text-secondary)"
                    fontSize="10"
                    style={{
                      fontFamily: "var(--ma-font-mono)",
                      fontVariantNumeric: "tabular-nums",
                    }}
                  >
                    {formatNumber(tick)}
                  </text>
                </g>
              );
            })}

            {/* X-axis baseline & temperature ticks */}
            <line
              x1={PAD.left}
              y1={PAD.top + PLOT_H}
              x2={PAD.left + PLOT_W}
              y2={PAD.top + PLOT_H}
              stroke="var(--ma-border-strong)"
              strokeWidth="1"
            />
            {scatterData.xTicks.map((tVal) => (
              <text
                key={`t-${tVal.toFixed(1)}`}
                x={scatterData.xOfTemp(tVal)}
                y={PAD.top + PLOT_H + 18}
                textAnchor="middle"
                fill="var(--ma-text-secondary)"
                fontSize="10"
                style={{
                  fontFamily: "var(--ma-font-mono)",
                  fontVariantNumeric: "tabular-nums",
                }}
              >
                {formatNumber(tVal, 0)}°C
              </text>
            ))}

            {/* OpenDSM Counterfactual Dashed Curve */}
            {!isExploratory && scatterData.cfPath ? (
              <path
                d={scatterData.cfPath}
                data-series="cf-curve"
                fill="none"
                stroke="var(--ma-data-counterfactual)"
                strokeWidth="2.2"
                strokeDasharray="6 4"
              />
            ) : null}

            {/* Pre Observed (hollow circle) & Post Observed (solid diamond) */}
            {scatterData.points.map((pt) => {
              const cx = scatterData.xOfTemp(pt.temp_c);
              const readout = formatScatterHover(pt);
              return (
                <g key={`${pt.date}-${pt.temp_c}`}>
                  {pt.pre_kwh !== null && pt.pre_kwh !== undefined ? (
                    <circle
                      cx={cx}
                      cy={scatterData.yOfEnergy(pt.pre_kwh)}
                      r="4"
                      fill="none"
                      stroke="var(--ma-text-secondary)"
                      strokeWidth="1.6"
                      role="button"
                      tabIndex={0}
                      aria-label={readout}
                      className="cursor-pointer"
                      onPointerEnter={() => setHoverText(readout)}
                      onClick={() => handleJumpToDate(pt.date)}
                      onKeyDown={(ev) => {
                        if (ev.key === "Enter" || ev.key === " ") {
                          ev.preventDefault();
                          handleJumpToDate(pt.date);
                        }
                      }}
                    />
                  ) : null}
                  {pt.post_kwh !== null && pt.post_kwh !== undefined ? (
                    <polygon
                      data-testid="scatter-post-point"
                      points={`${cx},${scatterData.yOfEnergy(pt.post_kwh) - 4.5} ${cx + 4.5},${scatterData.yOfEnergy(pt.post_kwh)} ${cx},${scatterData.yOfEnergy(pt.post_kwh) + 4.5} ${cx - 4.5},${scatterData.yOfEnergy(pt.post_kwh)}`}
                      fill="var(--ma-data-actual)"
                      role="button"
                      tabIndex={0}
                      aria-label={readout}
                      className="cursor-pointer"
                      onPointerEnter={() => setHoverText(readout)}
                      onClick={() => handleJumpToDate(pt.date)}
                      onKeyDown={(ev) => {
                        if (ev.key === "Enter" || ev.key === " ") {
                          ev.preventDefault();
                          handleJumpToDate(pt.date);
                        }
                      }}
                    />
                  ) : null}
                </g>
              );
            })}

            <text
              x={PAD.left + PLOT_W / 2}
              y={SVG_H - 6}
              textAnchor="middle"
              fill="var(--ma-text-secondary)"
              fontSize="10"
            >
              {locale === "fr"
                ? "Température extérieure (°C) — Cliquez sur un point pour voir sa date"
                : "Outdoor Air Temperature (°C) — Click a point to focus its date on Time Series"}
            </text>
          </svg>
        )}
      </div>
    </div>
  );
}
