import { CheckCircle2, ShieldAlert, XCircle } from "lucide-react";
import { Badge } from "../../primitives/Badge/Badge";
import { Banner } from "../../primitives/Banner/Banner";
import type {
  ExploratoryTrendPayload,
  GoodnessOfFitResult,
  LocaleCode,
} from "../../types/contracts";
import { cn, formatNumber, formatSignedNumber } from "../../utils/cn";

export interface AuditStatusBannerProps {
  mode: "audit_ready" | "exploratory";
  goodnessOfFit?: GoodnessOfFitResult;
  exploratory?: ExploratoryTrendPayload;
  locale?: LocaleCode;
  compact?: boolean;
  className?: string;
}

export function AuditStatusBanner({
  mode,
  goodnessOfFit,
  exploratory,
  locale = "en",
  compact = false,
  className,
}: AuditStatusBannerProps) {
  if (mode === "exploratory") {
    const missingMonths = exploratory?.missing_month_bands ?? [];
    return (
      <Banner
        variant="audit-fail"
        nonDismissible
        data-testid="not-audit-ready-banner"
        title="NOT AUDIT-READY — INSUFFICIENT BASELINE DATA"
        className={cn(compact ? "px-2.5 py-1.5 text-xs" : "", className)}
      >
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span>
            {locale === "fr"
              ? "Exports certifiés verrouillés (403)."
              : "Certified exports locked (403)."}
          </span>
          {missingMonths.length > 0 ? (
            <span className="ma-tabular font-medium">
              {locale === "fr" ? "Mois manquants :" : "Missing months:"}{" "}
              {missingMonths.join(", ")}
            </span>
          ) : null}
        </div>
      </Banner>
    );
  }

  if (!goodnessOfFit) {
    return null;
  }

  const passed = goodnessOfFit.passes_ashrae_g14;
  return (
    <div
      role="status"
      data-testid="audit-status-pill"
      className={cn(
        "flex flex-wrap items-center gap-2 rounded-[var(--ma-radius-md)] border px-2.5 py-1.5 text-xs",
        passed
          ? "border-[var(--ma-data-actual)] bg-[var(--ma-bg-subtle)] text-[var(--ma-text-primary)]"
          : "border-[var(--ma-audit-fail)] bg-[var(--ma-audit-fail-bg)] text-[var(--ma-audit-fail-text)]",
        className,
      )}
    >
      <Badge
        variant={passed ? "pass" : "fail"}
        icon={
          passed ? (
            <CheckCircle2 className="h-3 w-3 text-[var(--ma-data-actual)]" />
          ) : (
            <XCircle className="h-3 w-3 text-[var(--ma-audit-fail)]" />
          )
        }
      >
        {passed
          ? locale === "fr"
            ? "ASHRAE G14 CONFORME"
            : "ASHRAE G14 PASS"
          : locale === "fr"
            ? "ASHRAE G14 ÉCHEC"
            : "ASHRAE G14 FAIL"}
      </Badge>
      {!compact ? (
        <span className="inline-flex items-center gap-1 text-[var(--ma-text-secondary)]">
          <ShieldAlert className="sr-only h-3 w-3" aria-hidden="true" />
          <span>{locale === "fr" ? "Modèle vérifié" : "Verified baseline"}</span>
        </span>
      ) : null}
      <span className="ma-tabular ml-auto flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[var(--ma-text-primary)]">
        <span>CV(RMSE) {formatNumber(goodnessOfFit.cv_rmse, 2)}%</span>
        <span>NMBE {formatSignedNumber(goodnessOfFit.nmbe, 2)}%</span>
        <span>R² {formatNumber(goodnessOfFit.r_squared, 3)}</span>
      </span>
    </div>
  );
}
