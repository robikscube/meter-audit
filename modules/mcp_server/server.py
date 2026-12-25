"""Thin stateless MCP server exposing the 12 V2.1 meter-audit tools.

Zero business logic, zero M&V math, zero ingestion parsing, and zero weather
fetching live inside these handlers. Every call validates against frozen
``contracts/`` schemas, enforces remote security controls when ``remote_mode=True``,
and delegates directly to the owning module.
"""

from __future__ import annotations

import hashlib
import importlib
from datetime import date
from pathlib import Path
from typing import Any, Final, Literal, cast

from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError

from contracts import (
    AuditEvidenceManifest,
    BaselineModelArtifact,
    BuildAuditEvidenceBundleInput,
    BuildAuditEvidenceBundleOutput,
    CalculateDualFuelSavingsInput,
    CalculateDualFuelSavingsOutput,
    CalculateSavingsInput,
    CalculateSavingsOutput,
    CountryCode,
    DetectNreInput,
    DetectNreOutput,
    EmissionFactorBasis,
    EvaluateFitInput,
    EvaluateFitOutput,
    ExecutiveReportPayload,
    ExploratoryTrendPayload,
    ExportRetscreenHandoffInput,
    ExportRetscreenHandoffOutput,
    FetchWeatherInput,
    FetchWeatherOutput,
    FitBaselineInput,
    FitBaselineOutput,
    FuelType,
    GoodnessOfFitResult,
    Granularity,
    LocaleCode,
    LocationQuery,
    ManualNraEntry,
    MeterProfile,
    MeterScope,
    MeterSeries,
    ModelType,
    NreMethod,
    ProfileMeterFileInput,
    ProfileMeterFileOutput,
    SavingsResult,
    TariffSchedule,
    ToolStatus,
    WeatherSeries,
)
from modules.ingestion import profile_meter_file_tool
from modules.mcp_server.security import (
    RemoteSecurityConfig,
    SecurityValidationError,
    ephemeral_uploaded_file,
    reject_host_path_in_remote_mode,
    validate_path_string,
    validate_safe_identifier,
)
from modules.mv_engine import (
    calculate_savings as mv_calculate_savings,
)
from modules.mv_engine import (
    detect_nre as mv_detect_nre,
)
from modules.mv_engine import (
    evaluate_fit as mv_evaluate_fit,
)
from modules.mv_engine import (
    fit_baseline as mv_fit_baseline,
)
from modules.mv_engine import (
    save_baseline_artifact,
)
from modules.reporting import build_exploratory_trend_payload
from modules.weather.service import (
    fetch_tmy_weather as weather_fetch_tmy_weather,
)
from modules.weather.service import (
    fetch_weather as weather_fetch_weather,
)
from modules.weather.service import (
    fetch_weather_with_cascade as weather_fetch_with_cascade,
)

DEFAULT_ARTIFACT_DIR: Final[Path] = Path("artifacts") / "baseline_models"


def _resolve_artifact_path(artifact_dir: Path | None, baseline_model_id: str) -> str | None:
    if artifact_dir is None:
        return None
    try:
        safe_id = validate_safe_identifier(baseline_model_id, field_name="baseline_model_id")
    except SecurityValidationError:
        return None
    base = artifact_dir.resolve()
    candidate = (base / f"{safe_id}.json").resolve()
    if candidate.parent != base:
        return None
    return str(candidate)


def _lazy_import_attr(module_name: str, attr_name: str) -> Any:
    """Resolve optional V2.1 sibling functions lazily so handlers stay decoupled."""
    module = importlib.import_module(module_name)
    return getattr(module, attr_name)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def create_mcp_server(
    *,
    name: str = "meter-audit",
    artifact_dir: Path | None = None,
    remote_mode: bool = False,
    security_config: RemoteSecurityConfig | None = None,
) -> MCPServer:
    """Build a stateless ``MCPServer`` exposing the 12 V2.1 tools bound to ``contracts/``."""
    effective_remote = remote_mode or (security_config.remote_mode if security_config else False)
    cfg = (
        RemoteSecurityConfig(
            remote_mode=effective_remote,
            api_keys=security_config.api_keys,
            max_upload_bytes=security_config.max_upload_bytes,
            rate_limit_requests=security_config.rate_limit_requests,
            rate_limit_window_s=security_config.rate_limit_window_s,
            request_timeout_s=security_config.request_timeout_s,
            allowed_extensions=security_config.allowed_extensions,
            allowed_egress_hosts=security_config.allowed_egress_hosts,
            max_rate_limit_clients=security_config.max_rate_limit_clients,
            allow_insecure_no_auth=security_config.allow_insecure_no_auth,
            max_http_body_bytes=security_config.max_http_body_bytes,
        )
        if security_config is not None
        else RemoteSecurityConfig(remote_mode=effective_remote)
    )

    server = MCPServer(
        name=name,
        description=(
            "Deterministic Automated M&V 2.0 (OpenDSM) MCP server for retrofit "
            "savings verification. Zero business logic inside protocol handlers."
        ),
    )

    @server.tool()
    def profile_meter_file(
        file_path: str | None = None,
        column_hints: dict[str, str] | None = None,
        inline_content_base64: str | None = None,
        filename: str | None = None,
        fuel_type: FuelType | None = None,
        meter_scope: MeterScope = "whole_building",
        country_code: CountryCode | None = None,
        region_code: str | None = None,
        weather_series: WeatherSeries | None = None,
        companion_value_columns: tuple[str, ...] | None = None,
    ) -> ProfileMeterFileOutput:
        """Inspect and normalize raw CSV/Excel/PDF/XML meter data with gap diagnostics."""
        try:
            reject_host_path_in_remote_mode(
                file_path, field_name="file_path", remote_mode=effective_remote
            )
            request = ProfileMeterFileInput(
                file_path=file_path,
                column_hints=column_hints,
                inline_content_base64=inline_content_base64,
                filename=filename,
                fuel_type=fuel_type,
                meter_scope=meter_scope,
                country_code=country_code,
                region_code=region_code,
                weather_series=weather_series,
                companion_value_columns=companion_value_columns,
            )
        except (SecurityValidationError, ValidationError) as exc:
            return ProfileMeterFileOutput(
                status=ToolStatus.VALIDATION_ERROR,
                profile=None,
                error_message=str(exc),
            )

        if request.inline_content_base64 is not None and request.filename is not None:
            try:
                with ephemeral_uploaded_file(
                    request.inline_content_base64,
                    request.filename,
                    config=cfg,
                ) as tmp_path:
                    delegated = ProfileMeterFileInput(
                        file_path=str(tmp_path),
                        column_hints=request.column_hints,
                        fuel_type=request.fuel_type,
                        meter_scope=request.meter_scope,
                        country_code=request.country_code,
                        region_code=request.region_code,
                        weather_series=request.weather_series,
                        companion_value_columns=request.companion_value_columns,
                    )
                    return profile_meter_file_tool(delegated)
            except SecurityValidationError as exc:
                return ProfileMeterFileOutput(
                    status=ToolStatus.VALIDATION_ERROR,
                    profile=None,
                    error_message=str(exc),
                )

        return profile_meter_file_tool(request)

    @server.tool()
    def fetch_weather(
        location: LocationQuery,
        start_date: date,
        end_date: date,
        granularity: Granularity,
        enable_station_matching: bool = False,
    ) -> FetchWeatherOutput:
        """Retrieve historical outdoor temperature (NASA POWER or NOAA/ECCC station cascade)."""
        try:
            request = FetchWeatherInput(
                location=location,
                start_date=start_date,
                end_date=end_date,
                granularity=granularity,
            )
        except ValidationError as exc:
            return FetchWeatherOutput(
                status=ToolStatus.VALIDATION_ERROR,
                weather_series=None,
                error_message=str(exc),
            )
        if enable_station_matching:
            return weather_fetch_with_cascade(request)
        return weather_fetch_weather(request)

    @server.tool()
    def fetch_tmy_weather(
        location: LocationQuery | None = None,
        tmy_file_path: str | None = None,
        granularity: Granularity = Granularity.DAILY,
        reference_year: int = 2020,
        raddatabase: str | None = None,
    ) -> FetchWeatherOutput:
        """Fetch a normalized TMY WeatherSeries (is_tmy=True) from a local file or PVGIS."""
        try:
            reject_host_path_in_remote_mode(
                tmy_file_path, field_name="tmy_file_path", remote_mode=effective_remote
            )
        except SecurityValidationError as exc:
            return FetchWeatherOutput(
                status=ToolStatus.VALIDATION_ERROR,
                weather_series=None,
                error_message=str(exc),
            )
        return weather_fetch_tmy_weather(
            location=location,
            tmy_file_path=tmy_file_path,
            granularity=granularity,
            reference_year=reference_year,
            raddatabase=raddatabase,
        )

    @server.tool()
    def fit_baseline(
        meter_series: MeterSeries,
        weather_series: WeatherSeries,
        baseline_start: date,
        baseline_end: date,
        model_type: ModelType,
    ) -> FitBaselineOutput:
        """Train a weather-normalized baseline model using OpenDSM (fail-closed on gaps)."""
        try:
            request = FitBaselineInput(
                meter_series=meter_series,
                weather_series=weather_series,
                baseline_start=baseline_start,
                baseline_end=baseline_end,
                model_type=model_type,
            )
        except ValidationError as exc:
            return FitBaselineOutput(
                status=ToolStatus.VALIDATION_ERROR,
                baseline_model=None,
                error_message=str(exc),
            )

        output = mv_fit_baseline(request)
        if (
            artifact_dir is not None
            and output.status == ToolStatus.OK
            and output.baseline_model is not None
        ):
            target = artifact_dir.resolve() / f"{output.baseline_model.baseline_model_id}.json"
            save_baseline_artifact(output.baseline_model, target)
        return output

    @server.tool()
    def evaluate_fit(
        baseline_model_id: str,
        baseline_model: BaselineModelArtifact | None = None,
        baseline_model_path: str | None = None,
    ) -> EvaluateFitOutput:
        """Evaluate whether a fitted baseline model meets ASHRAE Guideline 14 thresholds."""
        try:
            reject_host_path_in_remote_mode(
                baseline_model_path,
                field_name="baseline_model_path",
                remote_mode=effective_remote,
            )
        except SecurityValidationError as exc:
            return EvaluateFitOutput(
                status=ToolStatus.VALIDATION_ERROR,
                fit_result=None,
                error_message=str(exc),
            )

        resolved_path = baseline_model_path
        if baseline_model is None and resolved_path is None:
            resolved_path = _resolve_artifact_path(artifact_dir, baseline_model_id)

        try:
            request = EvaluateFitInput(
                baseline_model_id=baseline_model_id,
                baseline_model=baseline_model,
                baseline_model_path=resolved_path,
            )
        except ValidationError as exc:
            return EvaluateFitOutput(
                status=ToolStatus.VALIDATION_ERROR,
                fit_result=None,
                error_message=str(exc),
            )
        return mv_evaluate_fit(request)

    @server.tool()
    def calculate_savings(
        baseline_model_id: str,
        post_meter_series: MeterSeries,
        post_weather_series: WeatherSeries,
        baseline_model: BaselineModelArtifact | None = None,
        baseline_model_path: str | None = None,
        rate_per_kwh: float | None = None,
        co2_factor_kg_per_kwh: float | None = None,
        tariff_schedule: TariffSchedule | None = None,
        emission_region_code: str | None = None,
        baseline_peak_kw: float | None = None,
        reporting_peak_kw: float | None = None,
        baseline_peak_kva: float | None = None,
        reporting_peak_kva: float | None = None,
        emission_factor_basis: EmissionFactorBasis = "average",
        manual_nra_entries: tuple[ManualNraEntry, ...] = (),
        check_cold_climate_slope_break: bool = False,
    ) -> CalculateSavingsOutput:
        """Compute counterfactual energy use, TOU/demand cost, CO₂, and savings via OpenDSM."""
        try:
            reject_host_path_in_remote_mode(
                baseline_model_path,
                field_name="baseline_model_path",
                remote_mode=effective_remote,
            )
        except SecurityValidationError as exc:
            return CalculateSavingsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                savings=None,
                error_message=str(exc),
            )

        resolved_path = baseline_model_path
        if baseline_model is None and resolved_path is None:
            resolved_path = _resolve_artifact_path(artifact_dir, baseline_model_id)

        try:
            request = CalculateSavingsInput(
                baseline_model_id=baseline_model_id,
                post_meter_series=post_meter_series,
                post_weather_series=post_weather_series,
                baseline_model=baseline_model,
                baseline_model_path=resolved_path,
                rate_per_kwh=rate_per_kwh,
                co2_factor_kg_per_kwh=co2_factor_kg_per_kwh,
                tariff_schedule=tariff_schedule,
                emission_region_code=emission_region_code,
                baseline_peak_kw=baseline_peak_kw,
                reporting_peak_kw=reporting_peak_kw,
                baseline_peak_kva=baseline_peak_kva,
                reporting_peak_kva=reporting_peak_kva,
                emission_factor_basis=emission_factor_basis,
                manual_nra_entries=manual_nra_entries,
                check_cold_climate_slope_break=check_cold_climate_slope_break,
            )
        except ValidationError as exc:
            return CalculateSavingsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                savings=None,
                error_message=str(exc),
            )
        return mv_calculate_savings(request)

    @server.tool()
    def detect_nre(
        baseline_model_id: str,
        post_meter_series: MeterSeries,
        post_weather_series: WeatherSeries,
        baseline_model: BaselineModelArtifact | None = None,
        baseline_model_path: str | None = None,
        method: NreMethod = "pelt_l2",
        penalty_multiplier: float = 3.0,
        min_segment_size: int | None = None,
    ) -> DetectNreOutput:
        """Screen post-retrofit OpenDSM residuals for Non-Routine Events using PELT."""
        try:
            reject_host_path_in_remote_mode(
                baseline_model_path,
                field_name="baseline_model_path",
                remote_mode=effective_remote,
            )
        except SecurityValidationError as exc:
            return DetectNreOutput(
                status=ToolStatus.VALIDATION_ERROR,
                nre_result=None,
                error_message=str(exc),
            )

        resolved_path = baseline_model_path
        if baseline_model is None and resolved_path is None:
            resolved_path = _resolve_artifact_path(artifact_dir, baseline_model_id)

        try:
            request = DetectNreInput(
                baseline_model_id=baseline_model_id,
                post_meter_series=post_meter_series,
                post_weather_series=post_weather_series,
                baseline_model=baseline_model,
                baseline_model_path=resolved_path,
                method=method,
                penalty_multiplier=penalty_multiplier,
                min_segment_size=min_segment_size,
            )
        except ValidationError as exc:
            return DetectNreOutput(
                status=ToolStatus.VALIDATION_ERROR,
                nre_result=None,
                error_message=str(exc),
            )
        return mv_detect_nre(request)

    @server.tool()
    def build_exploratory_trend(
        payload_id: str,
        site_id: str,
        meter_profile: MeterProfile,
        weather_series: WeatherSeries | None = None,
    ) -> ExploratoryTrendPayload:
        """Build a non-audit-ready ExploratoryTrendPayload for insufficient baseline data."""
        return build_exploratory_trend_payload(
            payload_id=payload_id,
            site_id=site_id,
            meter_profile=meter_profile,
            weather_series=weather_series,
            include_chart=False,
        )

    @server.tool()
    def calculate_dual_fuel_savings(
        site_id: str,
        electricity_savings: SavingsResult,
        gas_savings: SavingsResult,
        currency: Literal["USD", "CAD"] = "USD",
    ) -> CalculateDualFuelSavingsOutput:
        """Combine electricity and natural gas SavingsResults into net site accounting."""
        try:
            request = CalculateDualFuelSavingsInput(
                site_id=site_id,
                electricity_savings=electricity_savings,
                gas_savings=gas_savings,
                currency=currency,
            )
        except ValidationError as exc:
            return CalculateDualFuelSavingsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                dual_fuel_result=None,
                error_message=str(exc),
            )

        try:
            fn = _lazy_import_attr("modules.mv_engine", "calculate_dual_fuel_savings")
            result = fn(request)
        except (AttributeError, ImportError) as exc:
            return CalculateDualFuelSavingsOutput(
                status=ToolStatus.ERROR,
                dual_fuel_result=None,
                error_message=f"mv_engine.calculate_dual_fuel_savings unavailable: {exc}",
            )
        return cast(CalculateDualFuelSavingsOutput, result)

    @server.tool()
    def list_tariff_templates() -> list[str]:
        """List available pre-built Canadian provincial tariff template identifiers."""
        fn = _lazy_import_attr("modules.mv_engine", "list_canadian_tariff_templates")
        templates = fn()
        return cast(list[str], list(templates))

    @server.tool()
    def export_retscreen_handoff(
        report_payload: ExecutiveReportPayload,
        output_dir: str,
        format: Literal["csv", "xlsx"] = "csv",
        locale: LocaleCode = "en",
    ) -> ExportRetscreenHandoffOutput:
        """Export an audit-ready ExecutiveReportPayload to RETScreen CSV/XLSX format."""
        try:
            reject_host_path_in_remote_mode(
                output_dir, field_name="output_dir", remote_mode=effective_remote
            )
            safe_dir = validate_path_string(output_dir, field_name="output_dir")
            request = ExportRetscreenHandoffInput(
                report_payload=report_payload,
                output_dir=safe_dir,
                format=format,
                locale=locale,
            )
            safe_report_id = validate_safe_identifier(
                request.report_payload.report_id, field_name="report_id"
            )
        except (SecurityValidationError, ValidationError) as exc:
            return ExportRetscreenHandoffOutput(
                status=ToolStatus.VALIDATION_ERROR,
                output_path=None,
                error_message=str(exc),
            )

        target_path = Path(request.output_dir) / f"retscreen_{safe_report_id}.{request.format}"
        try:
            fn = _lazy_import_attr("modules.reporting", "export_retscreen_handoff")
            written = Path(fn(request.report_payload, target_path, fmt=request.format))
        except (AttributeError, ImportError) as exc:
            return ExportRetscreenHandoffOutput(
                status=ToolStatus.ERROR,
                output_path=None,
                error_message=f"reporting.export_retscreen_handoff unavailable: {exc}",
            )
        except (TypeError, ValueError) as exc:
            return ExportRetscreenHandoffOutput(
                status=ToolStatus.VALIDATION_ERROR,
                output_path=None,
                error_message=str(exc),
            )

        return ExportRetscreenHandoffOutput(
            status=ToolStatus.OK,
            output_path=str(written),
            row_count=len(request.report_payload.savings.monthly_comparison),
            sha256=_sha256_file(written) if written.exists() else None,
        )

    @server.tool()
    def build_audit_evidence_bundle(
        bundle_id: str,
        site_id: str,
        output_dir: str,
        baseline_model: BaselineModelArtifact,
        goodness_of_fit: GoodnessOfFitResult,
        savings: SavingsResult,
        meter_profile: MeterProfile | None = None,
        weather_series: WeatherSeries | None = None,
        report_payload: ExecutiveReportPayload | None = None,
        locale: LocaleCode = "en",
    ) -> BuildAuditEvidenceBundleOutput:
        """Package an immutable SHA-256-verified audit evidence ZIP bundle."""
        try:
            reject_host_path_in_remote_mode(
                output_dir, field_name="output_dir", remote_mode=effective_remote
            )
            safe_dir = validate_path_string(output_dir, field_name="output_dir")
            safe_bundle_id = validate_safe_identifier(bundle_id, field_name="bundle_id")
            request = BuildAuditEvidenceBundleInput(
                bundle_id=safe_bundle_id,
                site_id=site_id,
                output_dir=safe_dir,
                baseline_model=baseline_model,
                goodness_of_fit=goodness_of_fit,
                savings=savings,
                meter_profile=meter_profile,
                weather_series=weather_series,
                report_payload=report_payload,
                locale=locale,
            )
        except (SecurityValidationError, ValidationError) as exc:
            return BuildAuditEvidenceBundleOutput(
                status=ToolStatus.VALIDATION_ERROR,
                manifest=None,
                error_message=str(exc),
            )

        zip_path = Path(request.output_dir) / f"{request.bundle_id}.zip"
        raw_inputs: dict[str, bytes] = (
            {"meter_profile.json": request.meter_profile.model_dump_json().encode("utf-8")}
            if request.meter_profile is not None
            else {}
        )
        weather_payloads: dict[str, bytes] = (
            {"weather_series.json": request.weather_series.model_dump_json().encode("utf-8")}
            if request.weather_series is not None
            else {}
        )

        try:
            fn = _lazy_import_attr("modules.reporting", "build_audit_evidence_bundle")
            manifest = fn(
                output_zip_path=zip_path,
                bundle_id=request.bundle_id,
                site_id=request.site_id,
                raw_inputs=raw_inputs,
                weather_payloads=weather_payloads,
                baseline_artifact=request.baseline_model,
                goodness_of_fit=request.goodness_of_fit,
                savings=request.savings,
                report_payload=request.report_payload,
                locale=request.locale,
            )
        except (AttributeError, ImportError) as exc:
            return BuildAuditEvidenceBundleOutput(
                status=ToolStatus.ERROR,
                manifest=None,
                error_message=f"reporting.build_audit_evidence_bundle unavailable: {exc}",
            )
        except (TypeError, ValueError) as exc:
            return BuildAuditEvidenceBundleOutput(
                status=ToolStatus.VALIDATION_ERROR,
                manifest=None,
                error_message=str(exc),
            )

        return BuildAuditEvidenceBundleOutput(
            status=ToolStatus.OK,
            manifest=cast(AuditEvidenceManifest, manifest),
            bundle_path=str(zip_path),
        )

    return server
