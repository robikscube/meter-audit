import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  FileDown,
  Flag,
  Lock,
  MessageSquare,
  Minimize2,
  PanelRightClose,
  PanelRightOpen,
  Trash2,
} from "lucide-react";
import { useState } from "react";
import { AuditStatusBanner } from "../../components/AuditStatusBanner/AuditStatusBanner";
import { BillTableInspector } from "../../components/BillTableInspector/BillTableInspector";
import { TimeSeriesMarkupBoard } from "../../components/TimeSeriesMarkupBoard/TimeSeriesMarkupBoard";
import { Badge } from "../../primitives/Badge/Badge";
import { Banner } from "../../primitives/Banner/Banner";
import { Button } from "../../primitives/Button/Button";
import { ScrollArea } from "../../primitives/ScrollArea/ScrollArea";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../../primitives/Tabs/Tabs";
import type {
  AskAiPayload,
  LocaleCode,
  PreAuditFlag,
  ReviewBoardFixture,
  TimeSeriesPlotPoint,
} from "../../types/contracts";
import { cn, formatCurrency, formatNumber } from "../../utils/cn";

export interface FullscreenReviewBoardProps {
  data?: ReviewBoardFixture | null;
  loading?: boolean;
  initialLocale?: LocaleCode;
  initialFlags?: readonly PreAuditFlag[];
  onAskAi?: (payload: AskAiPayload) => void;
  onSaveFlag?: (flag: PreAuditFlag) => void;
  onExitFullscreen?: () => void;
  className?: string;
}

export function FullscreenReviewBoard({
  data,
  loading = false,
  initialLocale = "en",
  initialFlags = [],
  onAskAi,
  onSaveFlag,
  onExitFullscreen,
  className,
}: FullscreenReviewBoardProps) {
  const [locale, setLocale] = useState<LocaleCode>(initialLocale);
  const [railOpen, setRailOpen] = useState(true);
  const [flags, setFlags] = useState<PreAuditFlag[]>([...initialFlags]);
  const [activeTab, setActiveTab] = useState<"series" | "table" | "report">("series");
  const [lastBridgeLog, setLastBridgeLog] = useState<string | null>(null);

  const handleAskAi = (payload: AskAiPayload) => {
    setLastBridgeLog(`ui/message + ui/update-model-context -> ${payload.selection.target_label}`);
    onAskAi?.(payload);
  };

  const handleSaveFlag = (flag: PreAuditFlag) => {
    setFlags((prev) => [flag, ...prev]);
    setRailOpen(true);
    setLastBridgeLog(`Persisted ${flag.flag_id} -> logs/pre_audit_flags.json`);
    onSaveFlag?.(flag);
  };

  const handleRemoveFlag = (flagId: string) => {
    setFlags((prev) => prev.filter((f) => f.flag_id !== flagId));
  };

  if (loading) {
    return (
      <section
        aria-busy="true"
        aria-label="Loading fullscreen review board"
        className={cn(
          "w-full space-y-3 rounded-[var(--ma-radius-lg)] border border-[var(--ma-border-subtle)] bg-[var(--ma-bg-surface)] p-4",
          className,
        )}
      >
        <div className="h-9 w-full animate-pulse rounded-[var(--ma-radius-sm)] bg-[var(--ma-bg-subtle)]" />
        <div className="h-10 w-3/4 animate-pulse rounded-[var(--ma-radius-sm)] bg-[var(--ma-bg-subtle)]" />
        <div className="h-72 w-full animate-pulse rounded-[var(--ma-radius-md)] bg-[var(--ma-bg-subtle)]" />
      </section>
    );
  }

  if (!data || data.kind === "tool_error") {
    const err = data?.kind === "tool_error" ? data : null;
    return (
      <section
        aria-label="Review board error state"
        className={cn(
          "w-full space-y-3 rounded-[var(--ma-radius-lg)] border border-[var(--ma-border-subtle)] bg-[var(--ma-bg-surface)] p-4",
          className,
        )}
      >
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-[var(--ma-text-primary)]">
            meter-audit · Pre-Audit Review Board
          </h2>
          {onExitFullscreen ? (
            <Button variant="ghost" size="sm" onClick={onExitFullscreen}>
              <Minimize2 className="h-3.5 w-3.5" aria-hidden="true" />
              {locale === "fr" ? "Réduire" : "Exit Fullscreen"}
            </Button>
          ) : null}
        </div>
        <Banner
          variant="audit-fail"
          nonDismissible
          title={err ? `${err.tool_name} — ${err.error_code}` : "Missing review board payload"}
          icon={<AlertCircle className="h-4 w-4 shrink-0 text-[var(--ma-audit-fail)]" />}
        >
          {err?.error_message ?? "Re-run an audit tool to load site data."}
        </Banner>
        {err ? (
          <ol className="list-inside list-decimal space-y-1 text-xs text-[var(--ma-text-secondary)]">
            {err.remediation_steps.map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ol>
        ) : null}
      </section>
    );
  }

  const isExploratory = data.kind === "exploratory";
  const siteId = isExploratory ? data.exploratory.site_id : data.report.site_id;
  const dateRange = isExploratory
    ? `${data.exploratory.meter_profile.date_start} – ${data.exploratory.meter_profile.date_end}`
    : `${data.report.savings.reporting_start} – ${data.report.savings.reporting_end}`;
  const dual = !isExploratory ? data.report.dual_fuel_summary : null;

  const series: readonly TimeSeriesPlotPoint[] = isExploratory
    ? data.exploratory.raw_points.map((pt) => ({
        date: pt.timestamp.slice(0, 10),
        label: pt.timestamp.slice(0, 7),
        actual_kwh: pt.observed_value,
        temperature_c: pt.temperature_c ?? null,
        zero_classification: pt.zero_classification ?? null,
      }))
    : data.series;

  return (
    <section
      aria-label={`Fullscreen pre-audit review board for ${siteId}`}
      className={cn(
        "flex w-full flex-col overflow-hidden rounded-[var(--ma-radius-lg)] border border-[var(--ma-border-subtle)] bg-[var(--ma-bg-surface)]",
        className,
      )}
    >
      {/* Top Bar */}
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--ma-border-subtle)] bg-[var(--ma-bg-subtle)] px-3.5 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="text-sm font-semibold text-[var(--ma-text-primary)]">{siteId}</h1>
          <span className="ma-tabular text-xs text-[var(--ma-text-secondary)]">{dateRange}</span>
          <Badge variant={isExploratory ? "gap" : "neutral"}>
            {isExploratory
              ? locale === "fr"
                ? "Exploratoire"
                : "Exploratory"
              : dual
                ? "Dual-Fuel (Elec + Gas)"
                : "Single-Fuel"}
          </Badge>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <div role="group" aria-label="Language toggle" className="inline-flex rounded-[var(--ma-radius-sm)] border border-[var(--ma-border-strong)] p-0.5">
            <button
              type="button"
              aria-pressed={locale === "en"}
              onClick={() => setLocale("en")}
              className={cn(
                "rounded-[var(--ma-radius-sm)] px-2 py-0.5 text-xs font-medium",
                locale === "en"
                  ? "bg-[var(--ma-text-primary)] text-[var(--ma-bg-surface)]"
                  : "text-[var(--ma-text-secondary)] hover:text-[var(--ma-text-primary)]",
              )}
            >
              EN
            </button>
            <button
              type="button"
              aria-pressed={locale === "fr"}
              onClick={() => setLocale("fr")}
              className={cn(
                "rounded-[var(--ma-radius-sm)] px-2 py-0.5 text-xs font-medium",
                locale === "fr"
                  ? "bg-[var(--ma-text-primary)] text-[var(--ma-bg-surface)]"
                  : "text-[var(--ma-text-secondary)] hover:text-[var(--ma-text-primary)]",
              )}
            >
              FR
            </button>
          </div>

          <Button
            variant="secondary"
            size="sm"
            aria-expanded={railOpen}
            onClick={() => setRailOpen((v) => !v)}
          >
            {railOpen ? (
              <PanelRightClose className="h-3.5 w-3.5" aria-hidden="true" />
            ) : (
              <PanelRightOpen className="h-3.5 w-3.5" aria-hidden="true" />
            )}
            <span className="ma-tabular">
              {locale === "fr" ? "Drapeaux" : "Pre-Audit Flags"} ({flags.length})
            </span>
          </Button>

          {onExitFullscreen ? (
            <Button variant="ghost" size="sm" onClick={onExitFullscreen}>
              <Minimize2 className="h-3.5 w-3.5" aria-hidden="true" />
              {locale === "fr" ? "Réduire" : "Exit Fullscreen"}
            </Button>
          ) : null}
        </div>
      </header>

      {/* Permanent Guardrail / ASHRAE Status Strip */}
      <div className="border-b border-[var(--ma-border-subtle)] px-3.5 py-2.5">
        <AuditStatusBanner
          mode={isExploratory ? "exploratory" : "audit_ready"}
          goodnessOfFit={isExploratory ? undefined : data.report.goodness_of_fit}
          exploratory={isExploratory ? data.exploratory : undefined}
          locale={locale}
        />
      </div>

      {/* Main Split: 3-Tab Workspace + Collapsible 280px Right Rail */}
      <div className="flex min-w-0 flex-1 flex-col lg:flex-row">
        <div className="min-w-0 flex-1">
          <Tabs
            value={activeTab}
            onValueChange={(v) => setActiveTab(v as "series" | "table" | "report")}
          >
            <TabsList aria-label={locale === "fr" ? "Onglets de révision" : "Review board sections"}>
              <TabsTrigger value="series">
                {locale === "fr"
                  ? "Séries temporelles & Anomalies"
                  : "Time-Series & Anomaly Board"}
              </TabsTrigger>
              <TabsTrigger value="table">
                {locale === "fr"
                  ? "Inspecteur factures / intervalles"
                  : "Bill / Interval Table Inspector"}
              </TabsTrigger>
              <TabsTrigger value="report">
                {locale === "fr" ? "Aperçu rapport & Exports" : "Report & Export Preview"}
              </TabsTrigger>
            </TabsList>

            <TabsContent value="series" className="space-y-3 p-3.5">
              <TimeSeriesMarkupBoard
                mode={isExploratory ? "exploratory" : "audit_ready"}
                siteId={siteId}
                series={series}
                tempScatterPoints={isExploratory ? [] : data.temp_scatter_points}
                tempCfCurve={isExploratory ? [] : data.temp_cf_curve}
                dateGaps={isExploratory ? data.exploratory.date_gaps : []}
                missingMonthBands={isExploratory ? data.exploratory.missing_month_bands : []}
                nreChangePoints={isExploratory ? [] : data.nre_result.change_points}
                slopeBreak={isExploratory ? null : data.report.slope_break_diagnostic}
                flags={flags}
                locale={locale}
                onAskAi={handleAskAi}
                onSaveFlag={handleSaveFlag}
              />

              {isExploratory ? (
                <Banner
                  variant="info"
                  title={locale === "fr" ? "Guide de remédiation" : "Remediation Guidance"}
                >
                  {data.exploratory.remediation_summary}
                </Banner>
              ) : (
                <div className="grid gap-2.5 md:grid-cols-2">
                  <div className="rounded-[var(--ma-radius-md)] border border-[var(--ma-data-nre)] bg-[var(--ma-data-nre-bg)] p-3 text-xs">
                    <p className="flex items-center gap-1.5 font-semibold text-[var(--ma-text-primary)]">
                      <AlertTriangle className="h-3.5 w-3.5 text-[var(--ma-data-nre)]" aria-hidden="true" />
                      PELT NRE Screening ({data.nre_result.method})
                    </p>
                    <p className="mt-1 text-[var(--ma-text-primary)]">
                      {data.nre_result.diagnostic_summary}
                    </p>
                  </div>
                  {data.report.slope_break_diagnostic?.detected ? (
                    <div className="rounded-[var(--ma-radius-md)] border border-[var(--ma-data-nre)] bg-[var(--ma-data-nre-bg)] p-3 text-xs">
                      <p className="flex items-center gap-1.5 font-semibold text-[var(--ma-text-primary)]">
                        <AlertTriangle className="h-3.5 w-3.5 text-[var(--ma-data-nre)]" aria-hidden="true" />
                        Cold-Climate Slope Break (&lt; {data.report.slope_break_diagnostic.threshold_temp_c} °C)
                      </p>
                      <p className="mt-1 text-[var(--ma-text-primary)]">
                        {data.report.slope_break_diagnostic.diagnostic_note}
                      </p>
                    </div>
                  ) : null}
                </div>
              )}
            </TabsContent>

            <TabsContent value="table" className="p-3.5">
              <BillTableInspector
                siteId={siteId}
                auditStatus={isExploratory ? "NOT_AUDIT_READY" : "AUDIT_READY"}
                rows={data.bill_rows}
                flags={flags}
                locale={locale}
                onAskAi={handleAskAi}
                onSaveFlag={handleSaveFlag}
              />
            </TabsContent>

            <TabsContent value="report" className="space-y-3 p-3.5">
              {isExploratory ? (
                <Banner
                  variant="audit-fail"
                  nonDismissible
                  title={
                    locale === "fr"
                      ? "RAPPORT CERTIFIÉ BLOQUÉ (403)"
                      : "CERTIFIED EXECUTIVE REPORT LOCKED (403)"
                  }
                >
                  {data.exploratory.remediation_summary}
                </Banner>
              ) : (
                <div className="space-y-3">
                  <div className="rounded-[var(--ma-radius-md)] border border-[var(--ma-border-subtle)] bg-[var(--ma-bg-subtle)] p-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h2 className="text-sm font-semibold text-[var(--ma-text-primary)]">
                        {locale === "fr" ? "Résumé exécutif vérifié" : "Grounded Executive Summary"}
                      </h2>
                      <Badge variant="pass" icon={<CheckCircle2 className="h-3 w-3" />}>
                        {data.report.grounded_claims.length}/{data.report.grounded_claims.length} Claims Grounded
                      </Badge>
                    </div>
                    <p className="mt-2 text-xs leading-5 text-[var(--ma-text-primary)]">
                      {data.report.markdown_report.replace(/\*\*/g, "")}
                    </p>
                    {dual ? (
                      <div className="mt-2.5 grid grid-cols-2 gap-2 sm:grid-cols-4">
                        <div className="rounded-[var(--ma-radius-sm)] border border-[var(--ma-border-subtle)] bg-[var(--ma-bg-surface)] px-2 py-1.5">
                          <p className="text-[11px] text-[var(--ma-text-secondary)]">Net Avoided</p>
                          <p className="ma-tabular text-xs font-semibold text-[var(--ma-text-primary)]">
                            {formatNumber(dual.net_avoided_kwh)} kWh
                          </p>
                        </div>
                        <div className="rounded-[var(--ma-radius-sm)] border border-[var(--ma-border-subtle)] bg-[var(--ma-bg-surface)] px-2 py-1.5">
                          <p className="text-[11px] text-[var(--ma-text-secondary)]">Net Savings</p>
                          <p className="ma-tabular text-xs font-semibold text-[var(--ma-text-primary)]">
                            {formatNumber(dual.net_savings_pct, 2)}%
                          </p>
                        </div>
                        <div className="rounded-[var(--ma-radius-sm)] border border-[var(--ma-border-subtle)] bg-[var(--ma-bg-surface)] px-2 py-1.5">
                          <p className="text-[11px] text-[var(--ma-text-secondary)]">Cost Saved</p>
                          <p className="ma-tabular text-xs font-semibold text-[var(--ma-text-primary)]">
                            {dual.net_cost_saved !== null && dual.net_cost_saved !== undefined
                              ? formatCurrency(dual.net_cost_saved, dual.currency)
                              : "—"}
                          </p>
                        </div>
                        <div className="rounded-[var(--ma-radius-sm)] border border-[var(--ma-border-subtle)] bg-[var(--ma-bg-surface)] px-2 py-1.5">
                          <p className="text-[11px] text-[var(--ma-text-secondary)]">CO₂e Saved</p>
                          <p className="ma-tabular text-xs font-semibold text-[var(--ma-text-primary)]">
                            {dual.net_co2_saved_kg !== null && dual.net_co2_saved_kg !== undefined
                              ? `${formatNumber(dual.net_co2_saved_kg)} kg`
                              : "—"}
                          </p>
                        </div>
                      </div>
                    ) : null}
                  </div>

                  {/* Compliance Checklist */}
                  <div className="space-y-1.5">
                    <h3 className="text-xs font-semibold text-[var(--ma-text-primary)]">
                      ISO 50015 / IPMVP Option C / ASHRAE G14 Checklist
                    </h3>
                    <ul className="divide-y divide-[var(--ma-border-subtle)] rounded-[var(--ma-radius-md)] border border-[var(--ma-border-subtle)]">
                      {data.report.compliance_checklist.map((item) => (
                        <li
                          key={item.requirement_id}
                          className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-xs"
                        >
                          <div className="min-w-0 flex-1">
                            <p className="font-medium text-[var(--ma-text-primary)]">
                              {item.requirement_label}
                            </p>
                            <p className="text-[11px] text-[var(--ma-text-secondary)]">
                              {item.evidence}
                            </p>
                          </div>
                          <Badge variant={item.status === "pass" ? "pass" : item.status === "warning" ? "nre" : "fail"}>
                            {item.status.toUpperCase()}
                          </Badge>
                        </li>
                      ))}
                    </ul>
                  </div>
                </div>
              )}

              {/* Workspace /exports/ Artifact Panel */}
              <div className="space-y-2">
                <h3 className="text-xs font-semibold text-[var(--ma-text-primary)]">
                  {locale === "fr" ? "Exports espace de travail (/exports/)" : "Workspace Exports (/exports/)"}
                </h3>
                <div className="grid gap-2 sm:grid-cols-3">
                  {data.exports.map((exp) => {
                    const locked = isExploratory || !exp.ready;
                    return (
                      <div
                        key={exp.id}
                        className="flex flex-col justify-between gap-2 rounded-[var(--ma-radius-md)] border border-[var(--ma-border-subtle)] bg-[var(--ma-bg-subtle)] p-2.5 text-xs"
                      >
                        <div>
                          <p className="font-semibold text-[var(--ma-text-primary)]">
                            {locale === "fr" ? exp.label_fr : exp.label}
                          </p>
                          <p className="ma-tabular mt-0.5 truncate text-[11px] text-[var(--ma-text-secondary)]">
                            {exp.path}
                          </p>
                        </div>
                        <Button
                          size="sm"
                          variant={locked ? "danger" : "secondary"}
                          disabled={locked}
                          data-testid={`export-btn-${exp.id}`}
                        >
                          {locked ? (
                            <Lock className="h-3.5 w-3.5" aria-hidden="true" />
                          ) : (
                            <FileDown className="h-3.5 w-3.5" aria-hidden="true" />
                          )}
                          {locked ? "Locked (403)" : `${exp.format} Ready`}
                        </Button>
                      </div>
                    );
                  })}
                </div>
              </div>
            </TabsContent>
          </Tabs>

          {lastBridgeLog ? (
            <div className="border-t border-[var(--ma-border-subtle)] bg-[var(--ma-bg-subtle)] px-3.5 py-1.5 text-[11px] text-[var(--ma-text-secondary)]">
              <span className="ma-tabular">{lastBridgeLog}</span>
            </div>
          ) : null}
        </div>

        {/* Collapsible 280px Right-Hand Pre-Audit Flags Rail */}
        {railOpen ? (
          <aside
            aria-label={locale === "fr" ? "Panneau des drapeaux pré-audit" : "Pre-Audit Flags rail"}
            className="flex w-full shrink-0 flex-col border-t border-[var(--ma-border-subtle)] bg-[var(--ma-bg-subtle)] lg:w-[280px] lg:border-t-0 lg:border-l"
          >
            <div className="flex items-center justify-between border-b border-[var(--ma-border-subtle)] px-3 py-2.5">
              <span className="flex items-center gap-1.5 text-xs font-semibold text-[var(--ma-text-primary)]">
                <Flag className="h-3.5 w-3.5 text-[var(--ma-markup-accent)]" aria-hidden="true" />
                {locale === "fr" ? "Drapeaux pré-audit" : "Pre-Audit Flags"}
              </span>
              <span className="ma-tabular text-[11px] text-[var(--ma-text-secondary)]">
                {flags.length}
              </span>
            </div>
            <ScrollArea className="max-h-96 flex-1 lg:max-h-none">
              <div className="space-y-2 p-2.5">
                {flags.length === 0 ? (
                  <p className="rounded-[var(--ma-radius-sm)] border border-dashed border-[var(--ma-border-strong)] p-3 text-xs text-[var(--ma-text-secondary)]">
                    {locale === "fr"
                      ? "Aucun drapeau enregistré. Encadrez une plage ou annotez une ligne."
                      : "No flags saved yet. Drag-select a chart range or flag a bill row."}
                  </p>
                ) : (
                  flags.map((flag) => (
                    <div
                      key={flag.flag_id}
                      className="space-y-1.5 rounded-[var(--ma-radius-sm)] border border-[var(--ma-markup-accent)] bg-[var(--ma-bg-surface)] p-2.5 text-xs"
                    >
                      <div className="flex items-start justify-between gap-1.5">
                        <Badge variant="markup">{flag.category.toUpperCase()}</Badge>
                        <button
                          type="button"
                          aria-label={`Remove flag ${flag.target_label}`}
                          onClick={() => handleRemoveFlag(flag.flag_id)}
                          className="rounded p-0.5 text-[var(--ma-text-secondary)] hover:bg-[var(--ma-bg-subtle)] hover:text-[var(--ma-text-primary)]"
                        >
                          <Trash2 className="h-3 w-3" aria-hidden="true" />
                        </button>
                      </div>
                      <p className="ma-tabular font-semibold text-[var(--ma-text-primary)]">
                        {flag.target_label}
                      </p>
                      <p className="text-[11px] text-[var(--ma-text-secondary)]">{flag.note}</p>
                      <Button
                        size="sm"
                        variant="ghost"
                        className="w-full justify-start px-1.5"
                        onClick={() =>
                          handleAskAi({
                            selection: {
                              target_type: flag.target_type,
                              target_id: flag.target_id,
                              target_label: flag.target_label,
                              start_date: flag.start_date,
                              end_date: flag.end_date,
                              summary: flag.note,
                              suggested_category: flag.category,
                            },
                            note: flag.note,
                            category: flag.category,
                            prompt_text: `[${siteId} · ${flag.target_label}] (${flag.category}) ${flag.note}`,
                            context_json: {
                              site_id: siteId,
                              audit_status: isExploratory ? "NOT_AUDIT_READY" : "AUDIT_READY",
                              target: {
                                target_type: flag.target_type,
                                target_id: flag.target_id,
                                target_label: flag.target_label,
                                start_date: flag.start_date,
                                end_date: flag.end_date,
                                summary: flag.note,
                              },
                              category: flag.category,
                              note: flag.note,
                            },
                          })
                        }
                      >
                        <MessageSquare className="h-3 w-3" aria-hidden="true" />
                        {locale === "fr" ? "Demander à l'IA" : "Ask AI"}
                      </Button>
                    </div>
                  ))
                )}
              </div>
            </ScrollArea>
            <div className="border-t border-[var(--ma-border-subtle)] px-3 py-2 text-[11px] text-[var(--ma-text-secondary)]">
              <span className="ma-tabular">logs/pre_audit_flags.json</span>
            </div>
          </aside>
        ) : null}
      </div>
    </section>
  );
}
