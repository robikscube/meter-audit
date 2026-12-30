"""EN/FR localization catalog, branding safety helpers, and compliance checklist builder.

Uses an immutable dictionary catalog and WinAnsi/ReportLab-safe formatting rules:
- ``en``: comma thousands separator, dot decimal (e.g. ``3,000.0``, ``18.98%``, ``$85.43``).
- ``fr``: ASCII space thousands separator, comma decimal (e.g. ``3 000,0``, ``18,98 %``,
  ``85,43 $``). Avoids ``U+202F`` narrow no-break space so ReportLab built-in Helvetica
  (WinAnsiEncoding) never renders missing-glyph boxes.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Sequence
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Final

from contracts import (
    ComplianceChecklistItem,
    GoodnessOfFitResult,
    LocaleCode,
    ManualNraEntry,
    MeterProfile,
    NreDetectionResult,
    ReportBrandingConfig,
    SavingsResult,
    SlopeBreakDiagnostic,
)

_HEX_COLOR_RE: Final[re.Pattern[str]] = re.compile(r"^#[0-9A-Fa-f]{6}$")
_REMOTE_SCHEME_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_ALLOWED_LOGO_EXTENSIONS_HTML: Final[frozenset[str]] = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp"}
)
_ALLOWED_LOGO_EXTENSIONS_PDF: Final[frozenset[str]] = frozenset({".png", ".jpg", ".jpeg", ".gif"})
_MAX_LOGO_BYTES: Final[int] = 5 * 1024 * 1024  # 5 MiB

_LOGO_MIME_TYPES: Final[dict[str, str]] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}

DEFAULT_ACCENT_COLOR: Final[str] = "#0F172A"

LABELS: Final[dict[LocaleCode, dict[str, str]]] = {
    "en": {
        "report_title": "Executive M&V 2.0 Retrofit Savings Report",
        "site": "Site",
        "report_id": "Report ID",
        "generated_at": "Generated At",
        "baseline_model_id": "Baseline Model ID",
        "reporting_period": "Reporting Period",
        "to": "to",
        "granularity_unit": "Granularity / Unit",
        "granularity": "Granularity",
        "unit": "Unit",
        "executive_summary": "Executive Summary",
        "headline_savings": "Headline Savings Summary",
        "metric": "Metric",
        "value": "Value",
        "observed": "Observed",
        "threshold": "Threshold",
        "counterfactual": "Counterfactual Baseline",
        "actual": "Actual Consumption",
        "avoided_energy": "Avoided Energy",
        "relative_savings": "Relative Savings",
        "uncertainty": "Fractional Uncertainty",
        "confidence": "confidence",
        "uncertainty_short": "Uncertainty",
        "statistically_significant": "Statistically Significant",
        "yes": "Yes",
        "no": "No",
        "tariff_id": "Tariff Schedule ID",
        "energy_rate": "Energy Rate",
        "energy_cost_saved": "Energy Cost Saved",
        "demand_cost_saved": "Demand Cost Saved",
        "carbon_levy_saved": "Carbon Levy Saved",
        "cost_saved": "Cost Saved",
        "co2_factor": "CO2 Intensity Factor",
        "emission_provenance": "Emission Factor Provenance",
        "emission_attribution": "Emission Factor Attribution",
        "co2_avoided": "CO2 Avoided",
        "baseline_reliability": "Baseline Model Reliability",
        "ashrae_g14": "ASHRAE Guideline 14",
        "ashrae_g14_short": "ASHRAE G14",
        "pass": "PASS",
        "fail": "FAIL",
        "warning": "WARNING",
        "not_applicable": "N/A",
        "sig_badge_yes": "Statistically Significant",
        "sig_badge_no": "Not Significant",
        "observations": "Observations",
        "informational": "Informational",
        "diagnostic_flags": "Diagnostic Flags",
        "charts_single": "Actual vs. Counterfactual Chart",
        "charts_multi": "Verification & Diagnostic Charts",
        "period_comparison": "Period-by-Period Comparison",
        "period": "Period",
        "avg_temp": "Avg Temp (°C)",
        "dual_fuel_heading": "Combined Dual-Fuel Net Site Summary",
        "fuel_stream": "Fuel Stream",
        "electricity": "Electricity",
        "natural_gas": "Natural Gas",
        "net_site_total": "Net Site Total",
        "net_savings_pct": "Net Savings",
        "slope_break_heading": "Cold-Climate Heat-Pump Slope-Break Diagnostic",
        "slope_break_detected": "Slope Break Detected",
        "slope_break_not_detected": "No Slope Break Detected",
        "threshold_temp": "Threshold Temperature",
        "cold_obs_count": "Cold Observations",
        "warm_slope": "Warm Slope",
        "cold_slope": "Cold Slope",
        "slope_ratio": "Slope Ratio",
        "breakpoint_temp": "Breakpoint Temperature",
        "compliance_heading": "ISO 50015 / IPMVP Option C Compliance Checklist",
        "standard": "Standard",
        "req_id": "ID",
        "requirement": "Requirement",
        "status": "Status",
        "evidence": "Evidence",
        "nre_heading": "Non-Routine Event (NRE) Screening",
        "nre_method": "Method",
        "nre_penalty": "Penalty",
        "nre_min_segment": "Min Segment Size",
        "nre_detected_count": "Detected Change Points",
        "nre_summary": "Summary",
        "nre_audit_note": (
            "Diagnostic screening only; verified savings are not automatically adjusted."
        ),
        "change_date": "Change Date",
        "segment": "Segment",
        "pre_mean": "Pre Mean",
        "post_mean": "Post Mean",
        "shift": "Shift",
        "z_score": "z-score",
        "severity": "Severity",
        "explanation": "Explanation",
        "manual_nra_heading": "Appendix: Manual Non-Routine Adjustment (NRA) Site-Event Log",
        "manual_nra_note": (
            "Logged site events are retained strictly for audit review and are non-destructive "
            "to raw opendsm counterfactual calculations."
        ),
        "entry_id": "Entry ID",
        "event_date": "Event Date",
        "end_date": "End Date",
        "category": "Category",
        "description": "Description",
        "reported_by": "Reported By",
        "impact_note": "Impact Note",
        "data_quality_heading": "Data Quality & Audit Trail",
        "source_file": "Source File",
        "meter_span": "Meter Span",
        "total_intervals": "Total Intervals",
        "missing_intervals": "Missing Intervals",
        "flagged_outliers": "Flagged Outliers",
        "data_sufficiency": "Data Sufficiency",
        "observed_days": "observed days",
        "required_days": "required days",
        "sufficiency_notes": "Sufficiency Notes",
        "ingestion_transforms": "Ingestion Transformations",
        "affected_rows": "affected rows",
        "none_recorded": "None recorded.",
        "footer_disclaimer": (
            "Deterministic M&V 2.0 outputs grounded verbatim to evaluate_fit, "
            "calculate_savings, and calculate_dual_fuel_savings JSON contracts."
        ),
        "prepared_by": "Prepared by",
        "auditor": "Auditor",
        "kpi_avoided": "Avoided Energy",
        "kpi_uncertainty": "Uncertainty",
        "kpi_cv_rmse": "Baseline CV(RMSE)",
        "kpi_cost_saved": "Cost Saved",
        "kpi_co2_avoided": "CO2 Avoided",
        "kpi_counterfactual": "Counterfactual Baseline",
        "kpi_vs_baseline": "vs. baseline",
        "kpi_limit": "limit",
        "factor_basis_average": "average",
        "factor_basis_marginal": "marginal",
        "provenance_heading": "Tariff & Emission-Factor Provenance",
        "weather_comparison_heading": "Pre-vs-Post Weather Context (18 °C Base)",
        "period_pre": "Pre (Baseline)",
        "period_post": "Post (Reporting)",
        "delta_post_minus_pre": "Delta (Post - Pre)",
        "mean_temp": "Mean Temp (°C)",
        "hdd_18": "HDD 18 °C (°C·days)",
        "cdd_18": "CDD 18 °C (°C·days)",
        "coverage_pct": "Weather Coverage",
        "reporting_span": "Reporting Span",
        "days": "days",
        "partial_period_notice": "Partial Reporting Period Notice",
        "weather_delta_note": (
            "Weather statistics are contextual only; savings remain weather-normalized via opendsm."
        ),
        "grounding_verified": "GROUNDING VERIFIED",
        "claims_verified": "claims verified",
        "md_numbers": "MD",
        "html_numbers": "HTML numbers audited",
        "page": "Page",
        "unknown": "Unknown",
        "mwh_per_year": "MWh/yr",
        "program_compliance_heading": "Program Compliance Profile Verdict",
        "program_profile": "Program Profile",
        "vintage": "Vintage",
        "overall_verdict": "Overall Verdict",
        "gate": "Gate",
        "gate_type": "Type",
        "binding": "Binding",
        "detail": "Detail",
        "failure_diagnosis": "Failure Diagnosis",
        "routing_guidance": "Routing Guidance",
        "diag_none": "None",
        "diag_insufficient_granularity": "Insufficient Granularity",
        "diag_non_weather_load": "Non-Weather Process / Occupancy Load",
        "diag_net_export_solar": "Net-Export Solar / Negative Readings",
        "diag_data_coverage": "Data Coverage / Exclusion Limit",
        "diag_scale_or_cliff": "Facility Scale or Payout Cliff",
        "diag_multiple": "Multiple Binding Failures",
        "mds_triage_heading": "Minimum Detectable Savings (MDS) & Granularity Triage",
        "mds_floor_pct": "MDS Floor (%)",
        "mds_floor_mwh": "MDS Floor (Annual Energy)",
        "fsu_ceiling": "FSU Ceiling",
        "cv_rmse_autocorr": "Autocorrelation-Adjusted CV(RMSE)",
        "n_prime_effective": "Effective Sample Size (n')",
        "target_savings": "Target Annual Savings",
        "program_cliff": "Program Payout Cliff",
        "clears_mds": "Clears MDS Floor",
        "clears_program_cliff": "Clears Program Cliff",
        "granularity_upgrade": "Monthly-to-Daily Upgrade MDS Projection",
        "assumed_rho": "assumed rho",
        "hourly_autocorr_caveat_label": "Hourly Autocorrelation Methodological Caveat",
        "daily_aggregated_cv_rmse": "Daily-Aggregated CV(RMSE)",
        "daily_aggregated_mds": "Daily-Aggregated MDS",
        "nre_filter_method": "NRE Post-Filter",
        "nre_raw_pelt_breaks": "Raw PELT Breaks",
        "nre_filtered_breaks": "Filtered High-Confidence Breaks",
        "nre_suppressed_breaks": "Suppressed Noise Breaks",
        "nre_rule1_params": "LBNL Rule 1 Parameters",
        "nre_slope_threshold": "slope threshold",
        "nre_min_segment_days": "min segment days",
        "nre_proximity_k": "proximity k",
        "static_factor_heading": "Pre-Retrofit Static Factor & Disqualifier Checklist",
        "static_factor_risk_detected": "DISQUALIFIER RISK DETECTED",
        "static_factor_no_risk": "NO DISQUALIFIER RISK DETECTED",
        "static_factor_checklist_id": "Checklist ID",
        "static_factor_recorded_at": "Recorded At",
        "static_factor_dimension": "Disqualifier Dimension",
        "static_factor_notes": "Notes",
        "static_factor_summary": "Summary Note",
        "sf_upcoming_24mo_renovations": "Upcoming 24-Month Renovations",
        "sf_occupancy_or_shift_changes": "Occupancy or Shift Changes",
        "sf_planned_solar_pv_or_ev": "Planned Solar PV or EV Chargers",
        "sf_fuel_switching_boundaries": "Fuel-Switching Boundaries",
        "sf_pos_rebate_clawback_conflicts": "Point-of-Sale Rebate / Clawback Conflicts",
    },
    "fr": {
        "report_title": "Rapport exécutif de vérification des économies M&V 2.0",
        "site": "Site",
        "report_id": "ID du rapport",
        "generated_at": "Généré le",
        "baseline_model_id": "ID du modèle de référence",
        "reporting_period": "Période de suivi",
        "to": "au",
        "granularity_unit": "Granularité / Unité",
        "granularity": "Granularité",
        "unit": "Unité",
        "executive_summary": "Résumé exécutif",
        "headline_savings": "Synthèse des économies",
        "metric": "Indicateur",
        "value": "Valeur",
        "observed": "Observé",
        "threshold": "Seuil",
        "counterfactual": "Consommation de référence (contrefactuelle)",
        "actual": "Consommation réelle",
        "avoided_energy": "Énergie évitée",
        "relative_savings": "Économies relatives",
        "uncertainty": "Incertitude fractionnelle",
        "confidence": "niveau de confiance",
        "uncertainty_short": "Incertitude",
        "statistically_significant": "Statistiquement significatif",
        "yes": "Oui",
        "no": "Non",
        "tariff_id": "ID de grille tarifaire",
        "energy_rate": "Tarif énergétique",
        "energy_cost_saved": "Coût énergétique économisé",
        "demand_cost_saved": "Coût de puissance économisé",
        "carbon_levy_saved": "Taxe carbone évitée",
        "cost_saved": "Coût économisé",
        "co2_factor": "Facteur d'intensité CO2",
        "emission_provenance": "Provenance du facteur d'émission",
        "emission_attribution": "Attribution du facteur d'émission",
        "co2_avoided": "CO2 évité",
        "baseline_reliability": "Fiabilité du modèle de référence",
        "ashrae_g14": "Ligne directrice 14 de l'ASHRAE",
        "ashrae_g14_short": "ASHRAE G14",
        "pass": "CONFORME",
        "fail": "NON CONFORME",
        "warning": "AVERTISSEMENT",
        "not_applicable": "S.O.",
        "sig_badge_yes": "Statistiquement significatif",
        "sig_badge_no": "Non significatif",
        "observations": "Observations",
        "informational": "Informatif",
        "diagnostic_flags": "Indicateurs de diagnostic",
        "charts_single": "Graphique consommation réelle vs référence",
        "charts_multi": "Graphiques de vérification et de diagnostic",
        "period_comparison": "Comparaison par période",
        "period": "Période",
        "avg_temp": "Temp. moy. (°C)",
        "dual_fuel_heading": "Synthèse nette bi-énergie du site",
        "fuel_stream": "Filière énergétique",
        "electricity": "Électricité",
        "natural_gas": "Gaz naturel",
        "net_site_total": "Total net du site",
        "net_savings_pct": "Économies nettes",
        "slope_break_heading": "Diagnostic de rupture de pente (climat froid)",
        "slope_break_detected": "Rupture de pente détectée",
        "slope_break_not_detected": "Aucune rupture de pente détectée",
        "threshold_temp": "Température seuil",
        "cold_obs_count": "Observations en grand froid",
        "warm_slope": "Pente tempérée",
        "cold_slope": "Pente grand froid",
        "slope_ratio": "Ratio de pentes",
        "breakpoint_temp": "Température de cassure",
        "compliance_heading": "Liste de conformité ISO 50015 / IPMVP Option C",
        "standard": "Norme",
        "req_id": "ID",
        "requirement": "Exigence",
        "status": "Statut",
        "evidence": "Preuve",
        "nre_heading": "Détection d'événements non routiniers (NRE)",
        "nre_method": "Méthode",
        "nre_penalty": "Pénalité",
        "nre_min_segment": "Taille min. de segment",
        "nre_detected_count": "Points de rupture détectés",
        "nre_summary": "Résumé",
        "nre_audit_note": (
            "Dépistage diagnostique uniquement ; les économies vérifiées ne sont pas "
            "ajustées automatiquement."
        ),
        "change_date": "Date de rupture",
        "segment": "Segment",
        "pre_mean": "Moy. avant",
        "post_mean": "Moy. après",
        "shift": "Écart",
        "z_score": "Score z",
        "severity": "Gravité",
        "explanation": "Explication",
        "manual_nra_heading": (
            "Annexe : Journal des ajustements non routiniers manuels (NRA)"
        ),
        "manual_nra_note": (
            "Les événements consignés sont conservés à des fins de vérification et ne "
            "modifient jamais les calculs contrefactuels bruts d'opendsm."
        ),
        "entry_id": "ID d'entrée",
        "event_date": "Date de l'événement",
        "end_date": "Date de fin",
        "category": "Catégorie",
        "description": "Description",
        "reported_by": "Déclaré par",
        "impact_note": "Note d'impact",
        "data_quality_heading": "Qualité des données et piste d'audit",
        "source_file": "Fichier source",
        "meter_span": "Plage de relevés",
        "total_intervals": "Intervalles totaux",
        "missing_intervals": "Intervalles manquants",
        "flagged_outliers": "Valeurs aberrantes signalées",
        "data_sufficiency": "Suffisance des données",
        "observed_days": "jours observés",
        "required_days": "jours requis",
        "sufficiency_notes": "Notes de suffisance",
        "ingestion_transforms": "Transformations d'ingestion",
        "affected_rows": "lignes affectées",
        "none_recorded": "Aucune enregistrée.",
        "footer_disclaimer": (
            "Résultats déterministes M&V 2.0 ancrés mot pour mot aux contrats JSON "
            "evaluate_fit, calculate_savings et calculate_dual_fuel_savings."
        ),
        "prepared_by": "Préparé par",
        "auditor": "Vérificateur",
        "kpi_avoided": "Énergie évitée",
        "kpi_uncertainty": "Incertitude",
        "kpi_cv_rmse": "CV(RMSE) de référence",
        "kpi_cost_saved": "Coût économisé",
        "kpi_co2_avoided": "CO2 évité",
        "kpi_counterfactual": "Référence contrefactuelle",
        "kpi_vs_baseline": "par rapport à la référence",
        "kpi_limit": "seuil",
        "factor_basis_average": "moyen",
        "factor_basis_marginal": "marginal",
        "provenance_heading": "Provenance tarifaire et facteur d'émission",
        "weather_comparison_heading": "Contexte météorologique avant/après (base 18 °C)",
        "period_pre": "Avant (référence)",
        "period_post": "Après (suivi)",
        "delta_post_minus_pre": "Écart (après - avant)",
        "mean_temp": "Temp. moy. (°C)",
        "hdd_18": "DJC 18 °C (°C·jours)",
        "cdd_18": "DJR 18 °C (°C·jours)",
        "coverage_pct": "Couverture météo",
        "reporting_span": "Durée de suivi",
        "days": "jours",
        "partial_period_notice": "Avis de période de suivi partielle",
        "weather_delta_note": (
            "Les statistiques météo sont contextuelles ; les économies restent normalisées "
            "via opendsm."
        ),
        "grounding_verified": "ANCRAGE VÉRIFIÉ",
        "claims_verified": "affirmations vérifiées",
        "md_numbers": "MD",
        "html_numbers": "nombres HTML vérifiés",
        "page": "Page",
        "unknown": "Inconnu",
        "mwh_per_year": "MWh/an",
        "program_compliance_heading": "Verdict de conformité au profil de programme",
        "program_profile": "Profil de programme",
        "vintage": "Millésime",
        "overall_verdict": "Verdict global",
        "gate": "Critère",
        "gate_type": "Type",
        "binding": "Contraignant",
        "detail": "Détail",
        "failure_diagnosis": "Diagnostic d'échec",
        "routing_guidance": "Orientation recommandée",
        "diag_none": "Aucun",
        "diag_insufficient_granularity": "Granularité insuffisante",
        "diag_non_weather_load": "Charge de procédé ou d'occupation non météo",
        "diag_net_export_solar": "Exportation solaire nette / relevés négatifs",
        "diag_data_coverage": "Couverture de données / limite d'exclusion",
        "diag_scale_or_cliff": "Taille du site ou seuil de versement",
        "diag_multiple": "Échecs multiples de critères contraignants",
        "mds_triage_heading": "Économies minimales détectables (MDS) et triage de granularité",
        "mds_floor_pct": "Seuil MDS (%)",
        "mds_floor_mwh": "Seuil MDS (énergie annuelle)",
        "fsu_ceiling": "Plafond FSU",
        "cv_rmse_autocorr": "CV(RMSE) ajusté pour l'autocorrélation",
        "n_prime_effective": "Taille d'échantillon effective (n')",
        "target_savings": "Économies annuelles visées",
        "program_cliff": "Seuil minimal du programme",
        "clears_mds": "Dépasse le seuil MDS",
        "clears_program_cliff": "Dépasse le seuil du programme",
        "granularity_upgrade": "Projection MDS (passage mensuel à quotidien)",
        "assumed_rho": "rho supposé",
        "hourly_autocorr_caveat_label": "Mise en garde méthodologique (autocorrélation horaire)",
        "daily_aggregated_cv_rmse": "CV(RMSE) agrégé quotidiennement",
        "daily_aggregated_mds": "MDS agrégé quotidiennement",
        "nre_filter_method": "Post-filtre NRE",
        "nre_raw_pelt_breaks": "Ruptures PELT brutes",
        "nre_filtered_breaks": "Ruptures filtrées haute confiance",
        "nre_suppressed_breaks": "Ruptures de bruit supprimées",
        "nre_rule1_params": "Paramètres Règle 1 LBNL",
        "nre_slope_threshold": "seuil de pente",
        "nre_min_segment_days": "durée min. (jours)",
        "nre_proximity_k": "proximité k",
        "static_factor_heading": "Liste des facteurs statiques et critères d'exclusion pré-projet",
        "static_factor_risk_detected": "RISQUE D'EXCLUSION DÉTECTÉ",
        "static_factor_no_risk": "AUCUN RISQUE D'EXCLUSION DÉTECTÉ",
        "static_factor_checklist_id": "ID de liste",
        "static_factor_recorded_at": "Enregistré le",
        "static_factor_dimension": "Dimension d'exclusion",
        "static_factor_notes": "Notes",
        "static_factor_summary": "Note de synthèse",
        "sf_upcoming_24mo_renovations": "Rénovations prévues (24 mois)",
        "sf_occupancy_or_shift_changes": "Changements d'occupation ou d'horaire",
        "sf_planned_solar_pv_or_ev": "Projets solaires PV ou bornes VÉ",
        "sf_fuel_switching_boundaries": "Frontières de conversion énergétique",
        "sf_pos_rebate_clawback_conflicts": "Conflits de rabais au point de vente / récupération",
    },
}


def t(locale: LocaleCode, key: str) -> str:
    """Look up a localized report label for ``locale`` ('en' or 'fr')."""
    return LABELS[locale][key]


def validate_accent_color(accent_color_hex: str | None) -> str:
    """Validate optional branding accent hex color and return safe uppercase ``#RRGGBB``."""
    if accent_color_hex is None:
        return DEFAULT_ACCENT_COLOR
    candidate = accent_color_hex.strip()
    if not _HEX_COLOR_RE.match(candidate):
        raise ValueError(
            f"Invalid accent_color_hex '{accent_color_hex}'; expected 6-digit hex like '#0F172A'."
        )
    return candidate.upper()


def resolve_safe_logo_path(
    logo_ref: str | None,
    *,
    for_pdf: bool = False,
) -> Path | None:
    """Validate a local branding logo reference safely.

    Never loads remote URLs (``http://``, ``https://``, ``data:``, ``javascript:``,
    ``file://``), rejects ``..`` path traversal, checks file extension and size cap,
    and returns ``None`` if the file does not exist or fails validation so report
    generation never crashes on a missing logo.
    """
    if logo_ref is None:
        return None
    raw = logo_ref.strip()
    if not raw:
        return None

    # Allow Windows drive letter (e.g. C:\...) only when not a remote URI scheme.
    is_windows_drive = (
        len(raw) >= 3 and raw[0].isalpha() and raw[1] == ":" and raw[2] in ("\\", "/")
    )
    if not is_windows_drive and (_REMOTE_SCHEME_RE.match(raw) or "://" in raw):
        return None

    # Reject path-traversal segments on both POSIX and Windows views.
    if ".." in PurePosixPath(raw).parts or ".." in PureWindowsPath(raw).parts:
        return None

    path = Path(raw)
    allowed_exts = _ALLOWED_LOGO_EXTENSIONS_PDF if for_pdf else _ALLOWED_LOGO_EXTENSIONS_HTML
    if path.suffix.lower() not in allowed_exts:
        return None

    try:
        if not path.is_file():
            return None
        size = path.stat().st_size
        if size <= 0 or size > _MAX_LOGO_BYTES:
            return None
    except OSError:
        return None

    return path


def build_logo_data_uri(branding: ReportBrandingConfig | None) -> str | None:
    """Return a safe base64 ``data:`` URI for a local branding logo, or ``None``."""
    if branding is None or branding.logo_ref is None:
        return None
    logo_path = resolve_safe_logo_path(branding.logo_ref, for_pdf=False)
    if logo_path is None:
        return None
    mime = _LOGO_MIME_TYPES.get(logo_path.suffix.lower())
    if mime is None:
        return None
    try:
        encoded = base64.b64encode(logo_path.read_bytes()).decode("ascii")
    except OSError:
        return None
    return f"data:{mime};base64,{encoded}"


def build_compliance_checklist(
    *,
    meter_profile: MeterProfile,
    goodness_of_fit: GoodnessOfFitResult,
    savings: SavingsResult,
    grounding_passed: bool,
    nre_result: NreDetectionResult | None = None,
    manual_nra_entries: Sequence[ManualNraEntry] = (),
    slope_break_diagnostic: SlopeBreakDiagnostic | None = None,
    locale: LocaleCode = "en",
) -> tuple[ComplianceChecklistItem, ...]:
    """Deterministically build ISO 50015 / IPMVP Option C / ASHRAE G14 checklist items."""
    suff = meter_profile.sufficiency
    fit = goodness_of_fit
    is_fr = locale == "fr"

    nre_count = len(nre_result.change_points) if nre_result is not None else 0
    nra_count = len(manual_nra_entries)
    effective_sb = (
        slope_break_diagnostic
        if slope_break_diagnostic is not None
        else savings.slope_break_diagnostic
    )

    items: list[ComplianceChecklistItem] = [
        ComplianceChecklistItem(
            standard="ISO_50015",
            requirement_id="ISO-50015-01",
            requirement_label=(
                "Suffisance des données de référence et traçabilité"
                if is_fr
                else "Baseline data sufficiency and audit trail"
            ),
            status="pass" if suff.passed else "fail",
            evidence=(
                f"{suff.status.value.upper()}: {suff.observed_days}/{suff.min_required_days} "
                + ("jours observés" if is_fr else "observed days")
            ),
        ),
        ComplianceChecklistItem(
            standard="ISO_50015",
            requirement_id="ISO-50015-02",
            requirement_label=(
                "Intégrité numérique vérifiée (ancrage déterministe)"
                if is_fr
                else "Verified numeric grounding (deterministic integrity)"
            ),
            status="pass" if grounding_passed else "fail",
            evidence=(
                ("Vérification d'ancrage réussie" if grounding_passed else "Échec d'ancrage")
                if is_fr
                else ("Grounding verification passed" if grounding_passed else "Grounding failed")
            ),
        ),
        ComplianceChecklistItem(
            standard="IPMVP_Option_C",
            requirement_id="IPMVP-C-01",
            requirement_label=(
                "Incertitude et signification statistique déclarées"
                if is_fr
                else "Savings uncertainty and statistical significance reported"
            ),
            status="pass" if savings.statistically_significant else "warning",
            evidence=(
                (
                    "Statistiquement significatif"
                    if savings.statistically_significant
                    else "Non significatif"
                )
                if is_fr
                else (
                    "Statistically significant"
                    if savings.statistically_significant
                    else "Not statistically significant"
                )
            ),
        ),
        ComplianceChecklistItem(
            standard="IPMVP_Option_C",
            requirement_id="IPMVP-C-02",
            requirement_label=(
                "Dépistage et journal des événements non routiniers (NRE/NRA)"
                if is_fr
                else "Non-routine event screening and manual NRA log"
            ),
            status=(
                "warning"
                if (nre_result is not None and nre_count > 0)
                else ("pass" if (nre_result is not None or nra_count > 0) else "not_applicable")
            ),
            evidence=(
                f"NRE={nre_count}, NRA={nra_count}"
                if (nre_result is not None or nra_count > 0)
                else ("Non exécuté" if is_fr else "Not executed")
            ),
        ),
        ComplianceChecklistItem(
            standard="IPMVP_Option_C",
            requirement_id="IPMVP-C-03",
            requirement_label=(
                "Diagnostic de rupture de pente en climat froid"
                if is_fr
                else "Cold-climate slope-break diagnostic"
            ),
            status=(
                "not_applicable"
                if effective_sb is None
                else ("warning" if effective_sb.detected else "pass")
            ),
            evidence=(
                ("Non applicable" if is_fr else "Not applicable")
                if effective_sb is None
                else (
                    ("Rupture détectée" if effective_sb.detected else "Aucune rupture")
                    if is_fr
                    else ("Slope break detected" if effective_sb.detected else "No slope break")
                )
            ),
        ),
        ComplianceChecklistItem(
            standard="ASHRAE_G14",
            requirement_id="ASHRAE-G14-01",
            requirement_label=(
                "Conformité du modèle de référence ASHRAE G14 (CV(RMSE) et NMBE)"
                if is_fr
                else "ASHRAE G14 baseline fit thresholds (CV(RMSE) and NMBE)"
            ),
            status="pass" if fit.passes_ashrae_g14 else "fail",
            evidence=(
                ("PASS" if fit.passes_ashrae_g14 else "FAIL")
                + f" ({fit.granularity.value})"
            ),
        ),
    ]
    return tuple(items)
