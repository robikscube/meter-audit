"""Thin stateless MCP server exposing the 23 V2.8.3 meter-audit tools and MCP App UI resource.

Zero business logic, zero M&V math, zero ingestion parsing, and zero weather
fetching live inside these handlers. Every call validates against frozen
``contracts/`` schemas, enforces remote security controls when ``remote_mode=True``,
enforces canonical ``workspace_dir`` allowlisting when configured, and delegates
directly to the owning module.
"""

from __future__ import annotations

import hashlib
import importlib
import json
from datetime import date
from pathlib import Path
from typing import Any, Final, Literal, cast

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent
from pydantic import ValidationError

from contracts import (
    MODEL_TYPE_GRANULARITY,
    AuditBundleExportResult,
    AuditBundleFormat,
    AuditBundleVerificationResult,
    AuditComparisonPayload,
    AuditEvidenceManifest,
    BaselineModelArtifact,
    BillTableRowStatus,
    BuildAuditEvidenceBundleInput,
    BuildAuditEvidenceBundleOutput,
    CalculateDualFuelSavingsInput,
    CalculateDualFuelSavingsOutput,
    CalculateSavingsInput,
    CalculateSavingsOutput,
    CompareRetrofitPeriodsInput,
    CompareRetrofitPeriodsOutput,
    ComparisonAlignmentMode,
    CountryCode,
    DataSufficiencyReport,
    DataSufficiencyStatus,
    DeletePreAuditFlagInput,
    DeletePreAuditFlagOutput,
    DetectNreInput,
    DetectNreOutput,
    EmissionFactorBasis,
    EvaluateFitInput,
    EvaluateFitOutput,
    ExecutiveReportPayload,
    ExploratoryTrendPayload,
    ExportAuditBundleInput,
    ExportAuditBundleOutput,
    ExportRetscreenHandoffInput,
    ExportRetscreenHandoffOutput,
    ExportReviewArtifactInput,
    ExportReviewArtifactOutput,
    FetchWeatherInput,
    FetchWeatherOutput,
    FitBaselineInput,
    FitBaselineOutput,
    FuelType,
    GoodnessOfFitResult,
    Granularity,
    IngestRawDocumentInput,
    IngestRawDocumentOutput,
    ListPreAuditFlagsInput,
    ListPreAuditFlagsOutput,
    LocaleCode,
    LocationQuery,
    ManualNraEntry,
    MeterProfile,
    MeterScope,
    MeterSeries,
    ModelType,
    NreDetectionResult,
    NreMethod,
    PaginateMeterRowsInput,
    PaginateMeterRowsOutput,
    PeriodWeatherSummary,
    PreAuditFlag,
    ProfileMeterFileInput,
    ProfileMeterFileOutput,
    ProgramProfileId,
    RecordStaticFactorChecklistInput,
    RecordStaticFactorChecklistOutput,
    ReviewBoardPayload,
    SavePreAuditFlagInput,
    SavePreAuditFlagOutput,
    SavingsResult,
    StaticFactorChecklist,
    TariffSchedule,
    ToolStatus,
    VerifyAuditBundleInput,
    VerifyAuditBundleOutput,
    WeatherComparisonSummary,
    WeatherSeries,
)
from modules.ingestion import (
    AlignedRow,
    assess_quality_and_sufficiency,
    ingest_raw_document_tool,
    profile_meter_file_tool,
)
from modules.ingestion.allowlist import (
    is_safe_explicit_identifier,
    sanitize_error_for_egress,
    sanitize_explicit_identifier,
    scan_egress_for_violations,
)
from modules.mcp_app import (
    HARD_SEP1865_LIMIT_BYTES,
    MAX_INITIAL_PAYLOAD_BYTES,
    build_review_board_payload,
    format_review_board_text_summary,
    sanitize_audit_comparison_for_view,
    sanitize_exploratory_trend_for_view,
    serialize_review_board_payload,
)
from modules.mcp_server.app_tools import (
    delete_pre_audit_flag_impl,
    export_review_artifact_impl,
    get_app_only_tool_meta,
    get_review_board_mime_type,
    get_review_board_resource_meta,
    get_review_board_resource_uri,
    get_tool_resource_meta,
    list_pre_audit_flags_impl,
    paginate_meter_rows_impl,
    record_static_factor_checklist_impl,
    render_review_board_html_safe,
    save_pre_audit_flag_impl,
)
from modules.mcp_server.jurisdiction import build_jurisdiction_profile_hint
from modules.mcp_server.security import (
    RemoteSecurityConfig,
    SecurityValidationError,
    ephemeral_uploaded_file,
    reject_host_path_in_remote_mode,
    resolve_workspace_path,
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


def _error_status(status: ToolStatus) -> ToolStatus:
    """Normalize non-error ToolStatus values when returning an error envelope."""
    if status in {ToolStatus.ERROR, ToolStatus.VALIDATION_ERROR}:
        return status
    return ToolStatus.ERROR


def _model_type_for_granularity(granularity: Granularity) -> ModelType:
    if granularity == Granularity.MONTHLY:
        return ModelType.CALTRACK_BILLING
    if granularity == Granularity.HOURLY:
        return ModelType.HOURLY_NON_SOLAR
    return ModelType.CALTRACK_DAILY


def _enforce_workspace_path(
    raw_path: str | None,
    *,
    field_name: str,
    remote_mode: bool,
    workspace_dir: Path | None,
    allow_missing: bool = False,
    extra_allowed_roots: tuple[Path, ...] = (),
) -> str | None:
    """Enforce remote host-path blocking and optional canonical ``workspace_dir`` allowlisting."""
    if raw_path is None:
        return None
    reject_host_path_in_remote_mode(
        raw_path,
        field_name=field_name,
        remote_mode=remote_mode,
    )
    if workspace_dir is None:
        return raw_path
    resolved = resolve_workspace_path(
        raw_path,
        workspace_dir=workspace_dir,
        allow_missing=allow_missing,
        extra_allowed_roots=extra_allowed_roots,
    )
    return str(resolved)


def _resolve_workspace_rel_path(path_obj: Path, workspace_dir: Path | None) -> str:
    if workspace_dir is None or not path_obj.is_absolute():
        return path_obj.as_posix() if not path_obj.is_absolute() else str(path_obj)
    try:
        return (
            path_obj.resolve(strict=False)
            .relative_to(workspace_dir.resolve(strict=False))
            .as_posix()
        )
    except ValueError:
        return path_obj.name


def _scrub_error_text(
    message: str,
    *,
    workspace_dir: Path | None = None,
    raw_path: str | None = None,
    raw_paths: tuple[str, ...] = (),
) -> str:
    paths = tuple(p for p in (raw_path, *raw_paths) if p)
    return sanitize_error_for_egress(
        message,
        workspace_dir=workspace_dir,
        raw_paths=paths,
    )


def _check_egress_guard(payload_json: str, *, tool_name: str) -> str | None:
    violations = scan_egress_for_violations(payload_json)
    if not violations:
        return None
    return (
        f"Privacy egress guard blocked '{tool_name}' response: "
        + "; ".join(violations)
    )


def _enforce_view_payload_budget_exploratory(
    payload: ExploratoryTrendPayload,
    *,
    max_bytes: int = MAX_INITIAL_PAYLOAD_BYTES,
) -> ExploratoryTrendPayload:
    raw_bytes = len(payload.model_dump_json().encode("utf-8"))
    if raw_bytes < max_bytes:
        return payload
    sanitized, _level = sanitize_exploratory_trend_for_view(payload, max_bytes=max_bytes)
    return sanitized


def _enforce_compare_output_budget(
    output: CompareRetrofitPeriodsOutput,
    *,
    target_bytes: int = MAX_INITIAL_PAYLOAD_BYTES,
    artifact_dir: Path | None = None,
    workspace_dir: Path | None = None,
) -> CompareRetrofitPeriodsOutput:
    serialized_len = len(output.model_dump_json().encode("utf-8"))
    if serialized_len < target_bytes:
        return output

    # OpenDSM hourly serialized_model_json alone can exceed 190 KB; persist it locally
    # (artifact_dir or workspace_dir/logs/baseline_models/) and omit from the view payload
    # so the entire SEP-1865 tool response stays strictly < 100 KB while KPIs stay verbatim.
    working = output
    if working.baseline_model is not None:
        model_bytes = len(working.baseline_model.model_dump_json().encode("utf-8"))
        if serialized_len >= target_bytes and model_bytes > target_bytes // 2:
            model_artifact = working.baseline_model
            safe_path = _resolve_artifact_path(artifact_dir, model_artifact.baseline_model_id)
            if safe_path is None and workspace_dir is not None:
                try:
                    safe_id = validate_safe_identifier(
                        model_artifact.baseline_model_id, field_name="baseline_model_id"
                    )
                    resolved = resolve_workspace_path(
                        f"logs/baseline_models/{safe_id}.json",
                        workspace_dir=workspace_dir,
                        allow_missing=True,
                        extra_allowed_roots=(),
                    )
                    safe_path = str(resolved)
                except SecurityValidationError:
                    safe_path = None
            if safe_path is not None:
                save_baseline_artifact(model_artifact, safe_path)
            working = working.model_copy(update={"baseline_model": None})
            if len(working.model_dump_json().encode("utf-8")) < target_bytes:
                return working

    if working.audit_comparison is not None:
        shell = working.model_copy(
            update={
                "audit_comparison": working.audit_comparison.model_copy(
                    update={
                        "baseline_profile": working.audit_comparison.baseline_profile.model_copy(
                            update={"normalized_series": None}
                        ),
                        "reporting_profile": working.audit_comparison.reporting_profile.model_copy(
                            update={"normalized_series": None}
                        ),
                        "energy_vs_temp_points": (),
                        "calendar_aligned_series": (),
                    }
                )
            }
        )
        shell_bytes = len(shell.model_dump_json().encode("utf-8"))
        model_bytes = (
            len(working.baseline_model.model_dump_json().encode("utf-8"))
            if working.baseline_model is not None
            else 0
        )
        cmp_budget = max(
            8_000,
            target_bytes - max(0, shell_bytes - 4_000) - min(model_bytes, 4_000),
        )
        cmp_budget = min(cmp_budget, target_bytes - 2_000)
        sanitized_cmp, _ = sanitize_audit_comparison_for_view(
            working.audit_comparison,
            max_bytes=cmp_budget,
        )
        candidate = working.model_copy(update={"audit_comparison": sanitized_cmp})
        if len(candidate.model_dump_json().encode("utf-8")) < HARD_SEP1865_LIMIT_BYTES:
            return candidate
        # Final safeguard: clear calendar_aligned_series while keeping KPIs verbatim.
        fallback_cmp, _ = sanitize_audit_comparison_for_view(
            working.audit_comparison,
            max_bytes=cmp_budget,
            clear_calendar_series=True,
        )
        candidate = working.model_copy(update={"audit_comparison": fallback_cmp})
        if (
            len(candidate.model_dump_json().encode("utf-8")) >= HARD_SEP1865_LIMIT_BYTES
            and candidate.baseline_model is not None
        ):
            model_artifact = candidate.baseline_model
            safe_path = _resolve_artifact_path(artifact_dir, model_artifact.baseline_model_id)
            if safe_path is not None:
                save_baseline_artifact(model_artifact, safe_path)
            candidate = candidate.model_copy(update={"baseline_model": None})
        return candidate

    if working.exploratory_trend is not None:
        sanitized_exp, _ = sanitize_exploratory_trend_for_view(
            working.exploratory_trend,
            max_bytes=max(8_000, target_bytes - 2_000),
        )
        return working.model_copy(update={"exploratory_trend": sanitized_exp})

    return working


def _profile_input_in_sandbox(
    request: ProfileMeterFileInput,
    *,
    effective_remote: bool,
    cfg: RemoteSecurityConfig,
    field_prefix: str = "file_path",
    weather_override: WeatherSeries | None = None,
) -> ProfileMeterFileOutput:
    """Enforce remote host-path blocking, workspace containment, allowlist & upload cleanup."""
    try:
        resolved_file_path = _enforce_workspace_path(
            request.file_path,
            field_name=field_prefix,
            remote_mode=effective_remote,
            workspace_dir=cfg.workspace_dir,
            allow_missing=False,
            extra_allowed_roots=cfg.extra_allowed_read_dirs,
        )
    except SecurityValidationError as exc:
        return ProfileMeterFileOutput(
            status=ToolStatus.VALIDATION_ERROR,
            profile=None,
            error_message=_scrub_error_text(
                str(exc),
                workspace_dir=cfg.workspace_dir,
                raw_path=request.file_path,
            ),
        )

    effective_weather = request.weather_series or weather_override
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
                    weather_series=effective_weather,
                    companion_value_columns=request.companion_value_columns,
                )
                out = profile_meter_file_tool(delegated)
        except SecurityValidationError as exc:
            return ProfileMeterFileOutput(
                status=ToolStatus.VALIDATION_ERROR,
                profile=None,
                error_message=_scrub_error_text(
                    str(exc),
                    workspace_dir=cfg.workspace_dir,
                    raw_path=request.filename,
                ),
            )
    else:
        updates: dict[str, Any] = {}
        if resolved_file_path != request.file_path:
            updates["file_path"] = resolved_file_path
        if request.weather_series is None and effective_weather is not None:
            updates["weather_series"] = effective_weather
        delegated = request.model_copy(update=updates) if updates else request
        out = profile_meter_file_tool(
            delegated,
            workspace_dir=cfg.workspace_dir if resolved_file_path is not None else None,
        )

    violation_msg = _check_egress_guard(
        out.model_dump_json(),
        tool_name="profile_meter_file",
    )
    if violation_msg is not None:
        return ProfileMeterFileOutput(
            status=ToolStatus.VALIDATION_ERROR,
            profile=None,
            error_message=violation_msg,
        )
    return out


def _wrap_series_as_profile(
    series: MeterSeries,
    *,
    label: str,
    weather_series: WeatherSeries | None = None,
) -> MeterProfile:
    """Delegate sufficiency screening of an inline MeterSeries to modules.ingestion."""
    rows = tuple(
        AlignedRow(
            timestamp=pt.timestamp,
            end_timestamp=pt.end_timestamp,
            value=pt.value,
            is_estimated=pt.is_estimated,
            is_conflict=False,
            peak_kw=pt.peak_kw,
            peak_kva=pt.peak_kva,
        )
        for pt in series.points
    )
    assessment = assess_quality_and_sufficiency(
        rows,
        series.granularity,
        fuel_type=series.fuel_type,
        meter_scope=series.meter_scope,
        weather_series=weather_series,
    )
    normalized = series.model_copy(update={"points": assessment.points})
    peak_kws = [pt.peak_kw for pt in assessment.points if pt.peak_kw is not None]
    peak_kvas = [pt.peak_kva for pt in assessment.points if pt.peak_kva is not None]
    return MeterProfile(
        file_path=f"inline://{label}",
        detected_columns=("timestamp", "value"),
        mapped_timestamp_column="timestamp",
        mapped_value_column="value",
        detected_peak_kw=max(peak_kws) if peak_kws else None,
        detected_peak_kva=max(peak_kvas) if peak_kvas else None,
        meter_scope=series.meter_scope,
        detected_unit=series.unit,
        granularity=series.granularity,
        date_start=assessment.date_start,
        date_end=assessment.date_end,
        total_intervals=assessment.total_intervals,
        missing_interval_count=assessment.missing_interval_count,
        outlier_timestamps=assessment.outlier_timestamps,
        zero_dropout_spans=assessment.zero_dropout_spans,
        sufficiency=assessment.sufficiency,
        audit_trail=series.audit_trail,
        normalized_series=normalized,
    )


def _mark_profile_insufficient(profile: MeterProfile, reason: str) -> MeterProfile:
    """Return a copy of profile marked failed when OpenDSM rejects baseline sufficiency."""
    if not profile.sufficiency.passed:
        return profile
    suff_data = profile.sufficiency.model_dump()
    suff_data.update(
        {
            "status": DataSufficiencyStatus.FAIL,
            "passed": False,
            "reasons": (reason,),
            "remediation_guidance": profile.sufficiency.remediation_guidance or reason,
        }
    )
    failed_suff = DataSufficiencyReport.model_validate(suff_data)
    return profile.model_copy(update={"sufficiency": failed_suff})


def _summarize_and_compare_weather(
    pre_weather: WeatherSeries | None,
    post_weather: WeatherSeries | None,
) -> tuple[
    PeriodWeatherSummary | None,
    PeriodWeatherSummary | None,
    WeatherComparisonSummary | None,
]:
    """Lazily delegate weather summaries and comparison to modules.weather."""
    if pre_weather is None and post_weather is None:
        return None, None, None
    summarize_fn = _lazy_import_attr("modules.weather", "summarize_weather_period")
    pre_summary = (
        cast(PeriodWeatherSummary, summarize_fn(pre_weather))
        if pre_weather is not None
        else None
    )
    post_summary = (
        cast(PeriodWeatherSummary, summarize_fn(post_weather))
        if post_weather is not None
        else None
    )
    comparison: WeatherComparisonSummary | None = None
    if pre_weather is not None and post_weather is not None:
        compare_fn = _lazy_import_attr("modules.weather", "compare_weather_periods")
        comparison = cast(WeatherComparisonSummary, compare_fn(pre_weather, post_weather))
    return pre_summary, post_summary, comparison


def _call_exploratory_trend(
    *,
    payload_id: str,
    site_id: str,
    meter_profile: MeterProfile,
    weather_series: WeatherSeries | None = None,
    post_meter_profile: MeterProfile | None = None,
    post_weather_series: WeatherSeries | None = None,
    pre_weather_summary: PeriodWeatherSummary | None = None,
    post_weather_summary: PeriodWeatherSummary | None = None,
    weather_comparison: WeatherComparisonSummary | None = None,
    alignment_mode: ComparisonAlignmentMode = "calendar_month_day",
) -> ExploratoryTrendPayload:
    kwargs: dict[str, Any] = {
        "payload_id": payload_id,
        "site_id": site_id,
        "meter_profile": meter_profile,
        "weather_series": weather_series,
        "include_chart": False,
    }
    if post_meter_profile is not None:
        kwargs["post_meter_profile"] = post_meter_profile
    if post_weather_series is not None:
        kwargs["post_weather_series"] = post_weather_series
    if pre_weather_summary is not None:
        kwargs["pre_weather_summary"] = pre_weather_summary
    if post_weather_summary is not None:
        kwargs["post_weather_summary"] = post_weather_summary
    if weather_comparison is not None:
        kwargs["weather_comparison"] = weather_comparison
    if alignment_mode != "calendar_month_day":
        kwargs["alignment_mode"] = alignment_mode

    build_fn = _lazy_import_attr("modules.reporting", "build_exploratory_trend_payload")
    return cast(ExploratoryTrendPayload, build_fn(**kwargs))


def _fetch_period_weather(
    *,
    provided: WeatherSeries | None,
    location: LocationQuery | None,
    profile: MeterProfile,
    enable_station_matching: bool,
    program_profile: ProgramProfileId | None = None,
) -> FetchWeatherOutput | None:
    if provided is not None:
        return FetchWeatherOutput(status=ToolStatus.OK, weather_series=provided)
    if location is None:
        return None
    weather_req = FetchWeatherInput(
        location=location,
        start_date=profile.date_start,
        end_date=profile.date_end,
        granularity=profile.granularity,
        program_profile=program_profile,
    )
    if enable_station_matching:
        return weather_fetch_with_cascade(weather_req)
    return weather_fetch_weather(
        weather_req,
        program_profile=program_profile,
        enable_station_matching=False,
    )


def create_mcp_server(
    *,
    name: str = "meter-audit",
    artifact_dir: Path | None = None,
    remote_mode: bool = False,
    security_config: RemoteSecurityConfig | None = None,
    workspace_dir: Path | None = None,
    extra_allowed_read_dirs: tuple[Path, ...] = (),
) -> MCPServer:
    """Build a stateless ``MCPServer`` exposing the 23 V2.8.3 tools and MCP App resource."""
    effective_remote = remote_mode or (security_config.remote_mode if security_config else False)
    effective_workspace = (
        Path(workspace_dir)
        if workspace_dir is not None
        else (security_config.workspace_dir if security_config is not None else None)
    )
    effective_extra_reads = (
        tuple(Path(p) for p in extra_allowed_read_dirs)
        if extra_allowed_read_dirs
        else (security_config.extra_allowed_read_dirs if security_config is not None else ())
    )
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
            workspace_dir=effective_workspace,
            extra_allowed_read_dirs=effective_extra_reads,
        )
        if security_config is not None
        else RemoteSecurityConfig(
            remote_mode=effective_remote,
            workspace_dir=effective_workspace,
            extra_allowed_read_dirs=effective_extra_reads,
        )
    )

    server = MCPServer(
        name=name,
        description=(
            "Deterministic Automated M&V 2.0 (OpenDSM) MCP server for retrofit "
            "savings verification. Zero business logic inside protocol handlers."
        ),
    )

    review_board_uri = get_review_board_resource_uri()
    review_board_mime = get_review_board_mime_type()
    review_board_resource_meta = get_review_board_resource_meta()
    tool_resource_meta = get_tool_resource_meta(review_board_uri)
    app_only_tool_meta = get_app_only_tool_meta(review_board_uri)

    @server.resource(
        review_board_uri,
        name="review_board",
        title="meter-audit Pre-Audit Review Board",
        description=(
            "Read-only SEP-1865 interactive review board with strict empty connectDomains CSP."
        ),
        mime_type=review_board_mime,
        meta=review_board_resource_meta,
    )
    def review_board_ui() -> str:
        """Return the self-contained zero-CDN HTML shell for the MCP App review board."""
        return render_review_board_html_safe()

    @server.tool()
    def ingest_raw_document(
        file_path: str,
        column_hints: dict[str, str] | None = None,
        fuel_type: FuelType | None = None,
        meter_scope: MeterScope = "whole_building",
        source_timezone: str | None = None,
        country_code: str | None = None,
        region_code: str | None = None,
        weather_series: WeatherSeries | None = None,
        companion_value_columns: tuple[str, ...] = (),
        force_reingest: bool = False,
        min_required_days: int = 365,
    ) -> IngestRawDocumentOutput:
        """Convert raw utility file in /raw/ to opaque timestamped /cleaned/ CSV offline."""
        try:
            reject_host_path_in_remote_mode(
                file_path, field_name="file_path", remote_mode=effective_remote
            )
            if cfg.workspace_dir is None:
                return IngestRawDocumentOutput(
                    status=ToolStatus.VALIDATION_ERROR,
                    error_message=(
                        "ingest_raw_document requires a configured workspace_dir "
                        "(--workspace-dir) for immutable /raw/ -> /cleaned/ containment."
                    ),
                )
            request = IngestRawDocumentInput(
                file_path=file_path,
                column_hints=column_hints or {},
                fuel_type=fuel_type,
                meter_scope=meter_scope,
                source_timezone=source_timezone,
                country_code=country_code,
                region_code=region_code,
                weather_series=weather_series,
                companion_value_columns=companion_value_columns,
                force_reingest=force_reingest,
                min_required_days=min_required_days,
            )
            resolved_path = resolve_workspace_path(
                request.file_path,
                workspace_dir=cfg.workspace_dir,
                allow_missing=False,
                extra_allowed_roots=cfg.extra_allowed_read_dirs,
            )
        except (SecurityValidationError, ValidationError) as exc:
            return IngestRawDocumentOutput(
                status=ToolStatus.VALIDATION_ERROR,
                error_message=_scrub_error_text(
                    str(exc),
                    workspace_dir=cfg.workspace_dir,
                    raw_path=file_path,
                ),
            )

        delegated = request.model_copy(update={"file_path": str(resolved_path)})
        out = ingest_raw_document_tool(
            delegated,
            workspace_dir=cfg.workspace_dir,
        )
        violation_msg = _check_egress_guard(
            out.model_dump_json(),
            tool_name="ingest_raw_document",
        )
        if violation_msg is not None:
            return IngestRawDocumentOutput(
                status=ToolStatus.VALIDATION_ERROR,
                error_message=violation_msg,
            )
        return out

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
                error_message=_scrub_error_text(
                    str(exc),
                    workspace_dir=cfg.workspace_dir,
                    raw_path=file_path or filename,
                ),
            )

        output = _profile_input_in_sandbox(
            request,
            effective_remote=effective_remote,
            cfg=cfg,
            field_prefix="file_path",
        )
        if output.status != ToolStatus.OK or output.profile is None:
            return output
        hint = build_jurisdiction_profile_hint(
            country_code=request.country_code,
            region_code=request.region_code,
            weather_series=(request.weather_series,),
            meter_profiles=(output.profile,),
        )
        return output.model_copy(update={"jurisdiction_hint": hint})

    @server.tool()
    def fetch_weather(
        location: LocationQuery,
        start_date: date,
        end_date: date,
        granularity: Granularity,
        enable_station_matching: bool = True,
        program_profile: ProgramProfileId | None = None,
    ) -> FetchWeatherOutput:
        """Retrieve outdoor temperature via ground-station-first ECCC/GHCNh/NASA POWER cascade."""
        try:
            request = FetchWeatherInput(
                location=location,
                start_date=start_date,
                end_date=end_date,
                granularity=granularity,
                program_profile=program_profile,
            )
        except ValidationError as exc:
            return FetchWeatherOutput(
                status=ToolStatus.VALIDATION_ERROR,
                weather_series=None,
                error_message=_scrub_error_text(str(exc), workspace_dir=cfg.workspace_dir),
            )
        output = weather_fetch_weather(
            request,
            program_profile=program_profile,
            enable_station_matching=enable_station_matching,
        )
        if output.status != ToolStatus.OK or output.weather_series is None:
            return output
        hint = build_jurisdiction_profile_hint(
            location=request.location,
            weather_series=(output.weather_series,),
        )
        return output.model_copy(update={"jurisdiction_hint": hint})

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
            resolved_tmy_path = _enforce_workspace_path(
                tmy_file_path,
                field_name="tmy_file_path",
                remote_mode=effective_remote,
                workspace_dir=cfg.workspace_dir,
                allow_missing=False,
                extra_allowed_roots=cfg.extra_allowed_read_dirs,
            )
        except SecurityValidationError as exc:
            return FetchWeatherOutput(
                status=ToolStatus.VALIDATION_ERROR,
                weather_series=None,
                error_message=_scrub_error_text(
                    str(exc),
                    workspace_dir=cfg.workspace_dir,
                    raw_path=tmy_file_path,
                ),
            )
        output = weather_fetch_tmy_weather(
            location=location,
            tmy_file_path=resolved_tmy_path,
            granularity=granularity,
            reference_year=reference_year,
            raddatabase=raddatabase,
        )
        if output.status != ToolStatus.OK or output.weather_series is None:
            return output
        hint = build_jurisdiction_profile_hint(
            location=location,
            weather_series=(output.weather_series,),
        )
        return output.model_copy(update={"jurisdiction_hint": hint})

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
                error_message=_scrub_error_text(str(exc), workspace_dir=cfg.workspace_dir),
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
        program_profile: ProgramProfileId = "ashrae_14_2023",
        target_savings_pct: float | None = None,
        annual_baseline_mwh: float | None = None,
        nre_excluded_pct: float | None = None,
        iv_coverage_pct: float | None = None,
        excluded_data_pct: float | None = None,
        has_net_export_solar: bool = False,
    ) -> EvaluateFitOutput:
        """Evaluate baseline fit against a North American compliance profile with MDS triage."""
        try:
            resolved_path = _enforce_workspace_path(
                baseline_model_path,
                field_name="baseline_model_path",
                remote_mode=effective_remote,
                workspace_dir=cfg.workspace_dir,
                allow_missing=False,
                extra_allowed_roots=cfg.extra_allowed_read_dirs,
            )
        except SecurityValidationError as exc:
            return EvaluateFitOutput(
                status=ToolStatus.VALIDATION_ERROR,
                fit_result=None,
                error_message=_scrub_error_text(
                    str(exc),
                    workspace_dir=cfg.workspace_dir,
                    raw_path=baseline_model_path,
                ),
            )

        if baseline_model is None and resolved_path is None:
            resolved_path = _resolve_artifact_path(artifact_dir, baseline_model_id)

        try:
            request = EvaluateFitInput(
                baseline_model_id=baseline_model_id,
                baseline_model=baseline_model,
                baseline_model_path=resolved_path,
                program_profile=program_profile,
                target_savings_pct=target_savings_pct,
                annual_baseline_mwh=annual_baseline_mwh,
                nre_excluded_pct=nre_excluded_pct,
                iv_coverage_pct=iv_coverage_pct,
                excluded_data_pct=excluded_data_pct,
                has_net_export_solar=has_net_export_solar,
            )
        except ValidationError as exc:
            return EvaluateFitOutput(
                status=ToolStatus.VALIDATION_ERROR,
                fit_result=None,
                error_message=_scrub_error_text(
                    str(exc),
                    workspace_dir=cfg.workspace_dir,
                    raw_path=baseline_model_path,
                ),
            )
        output = mv_evaluate_fit(request)
        if output.status != ToolStatus.OK or output.fit_result is None:
            return output
        hint = build_jurisdiction_profile_hint(
            baseline_model=request.baseline_model,
            explicit_program_profile=request.program_profile,
        )
        return output.model_copy(update={"jurisdiction_hint": hint})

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
            resolved_path = _enforce_workspace_path(
                baseline_model_path,
                field_name="baseline_model_path",
                remote_mode=effective_remote,
                workspace_dir=cfg.workspace_dir,
                allow_missing=False,
                extra_allowed_roots=cfg.extra_allowed_read_dirs,
            )
        except SecurityValidationError as exc:
            return CalculateSavingsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                savings=None,
                error_message=_scrub_error_text(
                    str(exc),
                    workspace_dir=cfg.workspace_dir,
                    raw_path=baseline_model_path,
                ),
            )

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
                error_message=_scrub_error_text(
                    str(exc),
                    workspace_dir=cfg.workspace_dir,
                    raw_path=baseline_model_path,
                ),
            )
        savings_out = mv_calculate_savings(request)
        if len(savings_out.model_dump_json().encode("utf-8")) >= HARD_SEP1865_LIMIT_BYTES:
            return CalculateSavingsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                savings=None,
                error_message=(
                    f"calculate_savings response exceeds strict {HARD_SEP1865_LIMIT_BYTES}-byte "
                    "SEP-1865 view payload ceiling."
                ),
            )
        return savings_out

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
        apply_lbnl_rule_1: bool = True,
        rule1_slope_threshold: float = 0.75,
        rule1_min_segment_days: int = 14,
        rule1_proximity_k: float = 2.5,
    ) -> DetectNreOutput:
        """Screen post-retrofit OpenDSM residuals for NREs using PELT + LBNL Rule 1 filtering."""
        try:
            resolved_path = _enforce_workspace_path(
                baseline_model_path,
                field_name="baseline_model_path",
                remote_mode=effective_remote,
                workspace_dir=cfg.workspace_dir,
                allow_missing=False,
                extra_allowed_roots=cfg.extra_allowed_read_dirs,
            )
        except SecurityValidationError as exc:
            return DetectNreOutput(
                status=ToolStatus.VALIDATION_ERROR,
                nre_result=None,
                error_message=_scrub_error_text(
                    str(exc),
                    workspace_dir=cfg.workspace_dir,
                    raw_path=baseline_model_path,
                ),
            )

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
                apply_lbnl_rule_1=apply_lbnl_rule_1,
                rule1_slope_threshold=rule1_slope_threshold,
                rule1_min_segment_days=rule1_min_segment_days,
                rule1_proximity_k=rule1_proximity_k,
            )
        except ValidationError as exc:
            return DetectNreOutput(
                status=ToolStatus.VALIDATION_ERROR,
                nre_result=None,
                error_message=_scrub_error_text(
                    str(exc),
                    workspace_dir=cfg.workspace_dir,
                    raw_path=baseline_model_path,
                ),
            )
        return mv_detect_nre(request)

    @server.tool()
    def build_exploratory_trend(
        payload_id: str,
        site_id: str,
        meter_profile: MeterProfile,
        weather_series: WeatherSeries | None = None,
        post_meter_profile: MeterProfile | None = None,
        post_weather_series: WeatherSeries | None = None,
        alignment_mode: ComparisonAlignmentMode = "calendar_month_day",
    ) -> ExploratoryTrendPayload:
        """Build a non-audit-ready ExploratoryTrendPayload (single- or dual-period)."""
        safe_site_id = sanitize_explicit_identifier(site_id, fallback="site-opaque")
        safe_payload_id = sanitize_explicit_identifier(payload_id, fallback="exp-opaque")
        pre_summary, post_summary, weather_comparison = _summarize_and_compare_weather(
            weather_series, post_weather_series
        )
        payload = _call_exploratory_trend(
            payload_id=safe_payload_id,
            site_id=safe_site_id,
            meter_profile=meter_profile,
            weather_series=weather_series,
            post_meter_profile=post_meter_profile,
            post_weather_series=post_weather_series,
            pre_weather_summary=pre_summary,
            post_weather_summary=post_summary,
            weather_comparison=weather_comparison,
            alignment_mode=alignment_mode,
        )
        return _enforce_view_payload_budget_exploratory(payload)

    @server.tool()
    def compare_retrofit_periods(
        pre_profile_input: ProfileMeterFileInput | None = None,
        post_profile_input: ProfileMeterFileInput | None = None,
        pre_meter_series: MeterSeries | None = None,
        post_meter_series: MeterSeries | None = None,
        site_id: str | None = None,
        pre_weather_series: WeatherSeries | None = None,
        post_weather_series: WeatherSeries | None = None,
        location: LocationQuery | None = None,
        enable_station_matching: bool = True,
        model_type: ModelType | None = None,
        alignment_mode: ComparisonAlignmentMode = "calendar_month_day",
        rate_per_kwh: float | None = None,
        co2_factor_kg_per_kwh: float | None = None,
        tariff_schedule: TariffSchedule | None = None,
        emission_region_code: str | None = None,
        emission_factor_basis: EmissionFactorBasis = "average",
        baseline_peak_kw: float | None = None,
        reporting_peak_kw: float | None = None,
        baseline_peak_kva: float | None = None,
        reporting_peak_kva: float | None = None,
        manual_nra_entries: tuple[ManualNraEntry, ...] = (),
        check_cold_climate_slope_break: bool = False,
        run_nre_detection: bool = False,
        nre_method: NreMethod = "pelt_l2",
        nre_penalty_multiplier: float = 3.0,
        program_profile: ProgramProfileId = "ashrae_14_2023",
        target_savings_pct: float | None = None,
        apply_lbnl_rule_1: bool = True,
    ) -> CompareRetrofitPeriodsOutput:
        """Compare Pre and Post retrofit periods with strict XOR audit/exploratory output."""
        try:
            if pre_profile_input is not None:
                reject_host_path_in_remote_mode(
                    pre_profile_input.file_path,
                    field_name="pre_profile_input.file_path",
                    remote_mode=effective_remote,
                )
            if post_profile_input is not None:
                reject_host_path_in_remote_mode(
                    post_profile_input.file_path,
                    field_name="post_profile_input.file_path",
                    remote_mode=effective_remote,
                )
            request = CompareRetrofitPeriodsInput(
                pre_profile_input=pre_profile_input,
                post_profile_input=post_profile_input,
                pre_meter_series=pre_meter_series,
                post_meter_series=post_meter_series,
                site_id=site_id,
                pre_weather_series=pre_weather_series,
                post_weather_series=post_weather_series,
                location=location,
                enable_station_matching=enable_station_matching,
                model_type=model_type,
                alignment_mode=alignment_mode,
                rate_per_kwh=rate_per_kwh,
                co2_factor_kg_per_kwh=co2_factor_kg_per_kwh,
                tariff_schedule=tariff_schedule,
                emission_region_code=emission_region_code,
                emission_factor_basis=emission_factor_basis,
                baseline_peak_kw=baseline_peak_kw,
                reporting_peak_kw=reporting_peak_kw,
                baseline_peak_kva=baseline_peak_kva,
                reporting_peak_kva=reporting_peak_kva,
                manual_nra_entries=manual_nra_entries,
                check_cold_climate_slope_break=check_cold_climate_slope_break,
                run_nre_detection=run_nre_detection,
                nre_method=nre_method,
                nre_penalty_multiplier=nre_penalty_multiplier,
                program_profile=program_profile,
                target_savings_pct=target_savings_pct,
                apply_lbnl_rule_1=apply_lbnl_rule_1,
            )
        except (SecurityValidationError, ValidationError) as exc:
            return CompareRetrofitPeriodsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                audit_ready=False,
                error_message=_scrub_error_text(str(exc), workspace_dir=cfg.workspace_dir),
            )

        if request.site_id is not None and not is_safe_explicit_identifier(request.site_id):
            return CompareRetrofitPeriodsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                audit_ready=False,
                error_message=(
                    "Invalid site_id: must be a safe opaque identifier matching "
                    "[A-Za-z0-9._-] with zero PII."
                ),
            )

        # 1. Profile Pre & Post (or wrap inline MeterSeries via modules.ingestion).
        # Note: profile_meter_file_tool returns status=INSUFFICIENT_DATA with a populated
        # MeterProfile when sufficiency fails; both Pre and Post must continue so Pre
        # can fail closed into dual-period ExploratoryTrendPayload and partial Post stays
        # audit-ready when Pre passes.
        if request.pre_profile_input is not None:
            pre_prof_out = _profile_input_in_sandbox(
                request.pre_profile_input,
                effective_remote=effective_remote,
                cfg=cfg,
                field_prefix="pre_profile_input.file_path",
                weather_override=request.pre_weather_series,
            )
            if (
                pre_prof_out.status not in {ToolStatus.OK, ToolStatus.INSUFFICIENT_DATA}
                or pre_prof_out.profile is None
            ):
                return CompareRetrofitPeriodsOutput(
                    status=_error_status(pre_prof_out.status),
                    audit_ready=False,
                    error_message=pre_prof_out.error_message or "Pre-period profiling failed.",
                )
            pre_profile = pre_prof_out.profile
        else:
            assert request.pre_meter_series is not None
            try:
                pre_profile = _wrap_series_as_profile(
                    request.pre_meter_series,
                    label="pre",
                    weather_series=request.pre_weather_series,
                )
            except (ValidationError, ValueError) as exc:
                return CompareRetrofitPeriodsOutput(
                    status=ToolStatus.VALIDATION_ERROR,
                    audit_ready=False,
                    error_message=f"Invalid pre_meter_series: {exc}",
                )

        if request.post_profile_input is not None:
            post_prof_out = _profile_input_in_sandbox(
                request.post_profile_input,
                effective_remote=effective_remote,
                cfg=cfg,
                field_prefix="post_profile_input.file_path",
                weather_override=request.post_weather_series,
            )
            if (
                post_prof_out.status not in {ToolStatus.OK, ToolStatus.INSUFFICIENT_DATA}
                or post_prof_out.profile is None
            ):
                return CompareRetrofitPeriodsOutput(
                    status=_error_status(post_prof_out.status),
                    audit_ready=False,
                    error_message=post_prof_out.error_message or "Post-period profiling failed.",
                )
            post_profile = post_prof_out.profile
        else:
            assert request.post_meter_series is not None
            try:
                post_profile = _wrap_series_as_profile(
                    request.post_meter_series,
                    label="post",
                    weather_series=request.post_weather_series,
                )
            except (ValidationError, ValueError) as exc:
                return CompareRetrofitPeriodsOutput(
                    status=ToolStatus.VALIDATION_ERROR,
                    audit_ready=False,
                    error_message=f"Invalid post_meter_series: {exc}",
                )

        if pre_profile.granularity != post_profile.granularity:
            return CompareRetrofitPeriodsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                audit_ready=False,
                error_message=(
                    f"Pre granularity ({pre_profile.granularity}) must match "
                    f"post granularity ({post_profile.granularity})."
                ),
            )
        pre_series = pre_profile.normalized_series
        post_series = post_profile.normalized_series
        if pre_series is None or post_series is None:
            return CompareRetrofitPeriodsOutput(
                status=ToolStatus.ERROR,
                audit_ready=False,
                error_message="Normalized meter series missing from profiled Pre/Post inputs.",
            )

        selected_model_type = request.model_type or _model_type_for_granularity(
            pre_profile.granularity
        )
        expected_granularity = MODEL_TYPE_GRANULARITY[selected_model_type]
        if pre_profile.granularity != expected_granularity:
            return CompareRetrofitPeriodsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                audit_ready=False,
                error_message=(
                    f"model_type '{selected_model_type}' requires granularity "
                    f"'{expected_granularity}', got '{pre_profile.granularity}'."
                ),
            )

        resolved_site_id = request.site_id or pre_series.site_id
        span_key = (
            f"{resolved_site_id}-{pre_profile.date_start.isoformat()}"
            f"-{post_profile.date_end.isoformat()}"
        )

        # 2. Fetch/align Pre & Post weather and compute weather summaries/comparison.
        try:
            pre_w_out = _fetch_period_weather(
                provided=request.pre_weather_series,
                location=request.location,
                profile=pre_profile,
                enable_station_matching=request.enable_station_matching,
                program_profile=request.program_profile,
            )
            post_w_out = _fetch_period_weather(
                provided=request.post_weather_series,
                location=request.location,
                profile=post_profile,
                enable_station_matching=request.enable_station_matching,
                program_profile=request.program_profile,
            )
        except ValidationError as exc:
            return CompareRetrofitPeriodsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                audit_ready=False,
                error_message=str(exc),
            )

        if pre_w_out is not None and (
            pre_w_out.status != ToolStatus.OK or pre_w_out.weather_series is None
        ):
            return CompareRetrofitPeriodsOutput(
                status=_error_status(pre_w_out.status),
                audit_ready=False,
                error_message=pre_w_out.error_message or "Pre-period weather fetch failed.",
            )
        if post_w_out is not None and (
            post_w_out.status != ToolStatus.OK or post_w_out.weather_series is None
        ):
            return CompareRetrofitPeriodsOutput(
                status=_error_status(post_w_out.status),
                audit_ready=False,
                error_message=post_w_out.error_message or "Post-period weather fetch failed.",
            )

        pre_weather = pre_w_out.weather_series if pre_w_out is not None else None
        post_weather = post_w_out.weather_series if post_w_out is not None else None

        if pre_weather is not None and pre_weather.granularity != pre_profile.granularity:
            return CompareRetrofitPeriodsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                audit_ready=False,
                error_message=(
                    f"pre_weather_series granularity ({pre_weather.granularity}) must match "
                    f"pre meter granularity ({pre_profile.granularity})."
                ),
            )
        if post_weather is not None and post_weather.granularity != post_profile.granularity:
            return CompareRetrofitPeriodsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                audit_ready=False,
                error_message=(
                    f"post_weather_series granularity ({post_weather.granularity}) must match "
                    f"post meter granularity ({post_profile.granularity})."
                ),
            )

        try:
            pre_w_summary, post_w_summary, w_comparison = _summarize_and_compare_weather(
                pre_weather, post_weather
            )
        except (AttributeError, ImportError) as exc:
            return CompareRetrofitPeriodsOutput(
                status=ToolStatus.ERROR,
                audit_ready=False,
                error_message=f"weather summary helpers unavailable: {exc}",
            )

        cmp_hint = build_jurisdiction_profile_hint(
            country_code=(
                request.pre_profile_input.country_code
                if request.pre_profile_input is not None
                else None
            ),
            region_code=(
                request.emission_region_code
                or (
                    request.pre_profile_input.region_code
                    if request.pre_profile_input is not None
                    else None
                )
            ),
            location=request.location,
            weather_series=(pre_weather, post_weather),
            meter_profiles=(pre_profile, post_profile),
            explicit_program_profile=request.program_profile,
        )

        # 3. Fail closed to dual-period exploratory output if Pre sufficiency failed.
        if not pre_profile.sufficiency.passed:
            try:
                exploratory = _call_exploratory_trend(
                    payload_id=f"exp-{span_key}",
                    site_id=resolved_site_id,
                    meter_profile=pre_profile,
                    weather_series=pre_weather,
                    post_meter_profile=post_profile,
                    post_weather_series=post_weather,
                    pre_weather_summary=pre_w_summary,
                    post_weather_summary=post_w_summary,
                    weather_comparison=w_comparison,
                    alignment_mode=request.alignment_mode,
                )
            except (AttributeError, ImportError, TypeError, ValueError) as exc:
                return CompareRetrofitPeriodsOutput(
                    status=ToolStatus.ERROR,
                    audit_ready=False,
                    error_message=f"Failed to build exploratory comparison payload: {exc}",
                )
            return _enforce_compare_output_budget(
                CompareRetrofitPeriodsOutput(
                    status=ToolStatus.INSUFFICIENT_DATA,
                    audit_ready=False,
                    audit_comparison=None,
                    exploratory_trend=exploratory,
                    baseline_model=None,
                    jurisdiction_hint=cmp_hint,
                )
            )

        if (
            pre_weather is None
            or post_weather is None
            or pre_w_summary is None
            or post_w_summary is None
            or w_comparison is None
        ):
            return CompareRetrofitPeriodsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                audit_ready=False,
                error_message=(
                    "Provide both pre_weather_series and post_weather_series, "
                    "or a location to fetch historical weather for both periods."
                ),
            )

        # 4. Fit Pre baseline via OpenDSM (auto-selected model_type if None).
        try:
            fit_req = FitBaselineInput(
                meter_series=pre_series,
                weather_series=pre_weather,
                baseline_start=pre_profile.date_start,
                baseline_end=pre_profile.date_end,
                model_type=selected_model_type,
            )
        except ValidationError as exc:
            return CompareRetrofitPeriodsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                audit_ready=False,
                error_message=str(exc),
            )

        fit_out = mv_fit_baseline(fit_req)
        if fit_out.status == ToolStatus.INSUFFICIENT_DATA:
            failed_pre = _mark_profile_insufficient(
                pre_profile,
                fit_out.error_message or "Pre-period baseline failed OpenDSM sufficiency checks.",
            )
            try:
                exploratory = _call_exploratory_trend(
                    payload_id=f"exp-{span_key}",
                    site_id=resolved_site_id,
                    meter_profile=failed_pre,
                    weather_series=pre_weather,
                    post_meter_profile=post_profile,
                    post_weather_series=post_weather,
                    pre_weather_summary=pre_w_summary,
                    post_weather_summary=post_w_summary,
                    weather_comparison=w_comparison,
                    alignment_mode=request.alignment_mode,
                )
            except (AttributeError, ImportError, TypeError, ValueError) as exc:
                return CompareRetrofitPeriodsOutput(
                    status=ToolStatus.ERROR,
                    audit_ready=False,
                    error_message=f"Failed to build exploratory comparison payload: {exc}",
                )
            return _enforce_compare_output_budget(
                CompareRetrofitPeriodsOutput(
                    status=ToolStatus.INSUFFICIENT_DATA,
                    audit_ready=False,
                    audit_comparison=None,
                    exploratory_trend=exploratory,
                    baseline_model=None,
                    jurisdiction_hint=cmp_hint,
                )
            )

        if fit_out.status != ToolStatus.OK or fit_out.baseline_model is None:
            return CompareRetrofitPeriodsOutput(
                status=_error_status(fit_out.status),
                audit_ready=False,
                error_message=fit_out.error_message or "Baseline model fitting failed.",
            )

        model_artifact = fit_out.baseline_model

        # 5. Evaluate fit -> calculate savings -> optional NRE -> counterfactual scatter -> payload.
        eval_out = mv_evaluate_fit(
            EvaluateFitInput(
                baseline_model_id=model_artifact.baseline_model_id,
                baseline_model=model_artifact,
                program_profile=request.program_profile,
                target_savings_pct=request.target_savings_pct,
            )
        )
        if eval_out.status != ToolStatus.OK or eval_out.fit_result is None:
            return CompareRetrofitPeriodsOutput(
                status=_error_status(eval_out.status),
                audit_ready=False,
                error_message=eval_out.error_message or "Goodness-of-fit evaluation failed.",
            )

        try:
            sav_req = CalculateSavingsInput(
                baseline_model_id=model_artifact.baseline_model_id,
                baseline_model=model_artifact,
                post_meter_series=post_series,
                post_weather_series=post_weather,
                rate_per_kwh=request.rate_per_kwh,
                co2_factor_kg_per_kwh=request.co2_factor_kg_per_kwh,
                tariff_schedule=request.tariff_schedule,
                emission_region_code=request.emission_region_code,
                baseline_peak_kw=request.baseline_peak_kw,
                reporting_peak_kw=request.reporting_peak_kw,
                baseline_peak_kva=request.baseline_peak_kva,
                reporting_peak_kva=request.reporting_peak_kva,
                emission_factor_basis=request.emission_factor_basis,
                manual_nra_entries=request.manual_nra_entries,
                check_cold_climate_slope_break=request.check_cold_climate_slope_break,
            )
        except ValidationError as exc:
            return CompareRetrofitPeriodsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                audit_ready=False,
                error_message=str(exc),
            )

        sav_out = mv_calculate_savings(sav_req)
        if sav_out.status != ToolStatus.OK or sav_out.savings is None:
            return CompareRetrofitPeriodsOutput(
                status=_error_status(sav_out.status),
                audit_ready=False,
                error_message=sav_out.error_message or "Savings calculation failed.",
            )

        nre_result: NreDetectionResult | None = None
        if request.run_nre_detection:
            nre_out = mv_detect_nre(
                DetectNreInput(
                    baseline_model_id=model_artifact.baseline_model_id,
                    baseline_model=model_artifact,
                    post_meter_series=post_series,
                    post_weather_series=post_weather,
                    method=request.nre_method,
                    penalty_multiplier=request.nre_penalty_multiplier,
                    apply_lbnl_rule_1=request.apply_lbnl_rule_1,
                )
            )
            if nre_out.status != ToolStatus.OK or nre_out.nre_result is None:
                return CompareRetrofitPeriodsOutput(
                    status=_error_status(nre_out.status),
                    audit_ready=False,
                    error_message=nre_out.error_message or "NRE detection failed.",
                )
            nre_result = nre_out.nre_result

        try:
            predict_cf = _lazy_import_attr("modules.mv_engine", "predict_counterfactual_points")
            post_cf_points = predict_cf(model_artifact, post_series, post_weather)
            build_cmp = _lazy_import_attr("modules.reporting", "build_audit_comparison_payload")
            comparison_payload = build_cmp(
                comparison_id=f"cmp-{span_key}",
                site_id=resolved_site_id,
                baseline_profile=pre_profile,
                reporting_profile=post_profile,
                pre_weather_summary=pre_w_summary,
                post_weather_summary=post_w_summary,
                weather_comparison=w_comparison,
                goodness_of_fit=eval_out.fit_result,
                savings=sav_out.savings,
                pre_weather_series=pre_weather,
                post_energy_temp_points=post_cf_points,
                nre_result=nre_result,
                alignment_mode=request.alignment_mode,
            )
        except (AttributeError, ImportError, TypeError, ValueError) as exc:
            return CompareRetrofitPeriodsOutput(
                status=ToolStatus.ERROR,
                audit_ready=False,
                error_message=f"Failed to build audit comparison payload: {exc}",
            )

        if artifact_dir is not None:
            safe_model_path = _resolve_artifact_path(
                artifact_dir, model_artifact.baseline_model_id
            )
            if safe_model_path is not None:
                save_baseline_artifact(model_artifact, safe_model_path)
        elif cfg.workspace_dir is not None and not effective_remote:
            try:
                safe_id = validate_safe_identifier(
                    model_artifact.baseline_model_id, field_name="baseline_model_id"
                )
                ws_model_path = resolve_workspace_path(
                    f"logs/baseline_models/{safe_id}.json",
                    workspace_dir=cfg.workspace_dir,
                    allow_missing=True,
                    extra_allowed_roots=(),
                )
                save_baseline_artifact(model_artifact, ws_model_path)
            except (OSError, SecurityValidationError):
                pass

        return _enforce_compare_output_budget(
            CompareRetrofitPeriodsOutput(
                status=ToolStatus.OK,
                audit_ready=True,
                audit_comparison=cast(AuditComparisonPayload, comparison_payload),
                exploratory_trend=None,
                baseline_model=model_artifact,
                jurisdiction_hint=cmp_hint,
            ),
            artifact_dir=artifact_dir,
            workspace_dir=cfg.workspace_dir,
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
            if cfg.workspace_dir is not None:
                safe_dir = str(
                    resolve_workspace_path(
                        output_dir,
                        workspace_dir=cfg.workspace_dir,
                        allow_missing=True,
                        extra_allowed_roots=(),
                    )
                )
            else:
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
                error_message=_scrub_error_text(
                    str(exc),
                    workspace_dir=cfg.workspace_dir,
                    raw_path=output_dir,
                ),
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
            output_path=_resolve_workspace_rel_path(written, cfg.workspace_dir),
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
            if cfg.workspace_dir is not None:
                safe_dir = str(
                    resolve_workspace_path(
                        output_dir,
                        workspace_dir=cfg.workspace_dir,
                        allow_missing=True,
                        extra_allowed_roots=(),
                    )
                )
            else:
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
                error_message=_scrub_error_text(
                    str(exc),
                    workspace_dir=cfg.workspace_dir,
                    raw_path=output_dir,
                ),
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
            bundle_path=_resolve_workspace_rel_path(zip_path, cfg.workspace_dir),
        )

    @server.tool()
    def export_audit_bundle(
        bundle_id: str,
        site_id: str,
        output_dir: str,
        bundle_format: AuditBundleFormat = "zip",
        baseline_model: BaselineModelArtifact | None = None,
        baseline_model_id: str | None = None,
        goodness_of_fit: GoodnessOfFitResult | None = None,
        savings: SavingsResult | None = None,
        audit_comparison: AuditComparisonPayload | None = None,
        meter_profile: MeterProfile | None = None,
        post_meter_profile: MeterProfile | None = None,
        raw_input_paths: tuple[str, ...] = (),
        weather_series: WeatherSeries | None = None,
        post_weather_series: WeatherSeries | None = None,
        report_payload: ExecutiveReportPayload | None = None,
        include_pdf: bool = True,
        locale: LocaleCode = "en",
    ) -> ExportAuditBundleOutput:
        """Export an immutable structured audit evidence bundle (fail-closed if non-audit)."""
        try:
            reject_host_path_in_remote_mode(
                output_dir, field_name="output_dir", remote_mode=effective_remote
            )
            for idx, raw_p in enumerate(raw_input_paths):
                reject_host_path_in_remote_mode(
                    raw_p,
                    field_name=f"raw_input_paths[{idx}]",
                    remote_mode=effective_remote,
                )
            safe_bundle_id = validate_safe_identifier(bundle_id, field_name="bundle_id")
            request = ExportAuditBundleInput(
                bundle_id=safe_bundle_id,
                site_id=site_id,
                output_dir=output_dir,
                bundle_format=bundle_format,
                baseline_model=baseline_model,
                baseline_model_id=baseline_model_id,
                goodness_of_fit=goodness_of_fit,
                savings=savings,
                audit_comparison=audit_comparison,
                meter_profile=meter_profile,
                post_meter_profile=post_meter_profile,
                raw_input_paths=raw_input_paths,
                weather_series=weather_series,
                post_weather_series=post_weather_series,
                report_payload=report_payload,
                include_pdf=include_pdf,
                locale=locale,
            )
            if cfg.workspace_dir is not None:
                resolved_output_dir = resolve_workspace_path(
                    request.output_dir,
                    workspace_dir=cfg.workspace_dir,
                    allow_missing=True,
                    extra_allowed_roots=(),
                )
                resolved_raw_paths = tuple(
                    resolve_workspace_path(
                        raw_p,
                        workspace_dir=cfg.workspace_dir,
                        allow_missing=False,
                        extra_allowed_roots=cfg.extra_allowed_read_dirs,
                    )
                    for raw_p in request.raw_input_paths
                )
            else:
                resolved_output_dir = Path(
                    validate_path_string(request.output_dir, field_name="output_dir")
                )
                resolved_raw_paths = tuple(
                    Path(validate_path_string(raw_p, field_name=f"raw_input_paths[{idx}]"))
                    for idx, raw_p in enumerate(request.raw_input_paths)
                )
        except (SecurityValidationError, ValidationError) as exc:
            return ExportAuditBundleOutput(
                status=ToolStatus.VALIDATION_ERROR,
                export_result=None,
                error_message=_scrub_error_text(
                    str(exc),
                    workspace_dir=cfg.workspace_dir,
                    raw_paths=(output_dir, *raw_input_paths),
                ),
            )

        baseline_artifact = request.baseline_model
        if baseline_artifact is None and request.baseline_model_id is not None:
            artifact_path = _resolve_artifact_path(artifact_dir, request.baseline_model_id)
            if artifact_path is not None and Path(artifact_path).exists():
                try:
                    baseline_artifact = BaselineModelArtifact.model_validate_json(
                        Path(artifact_path).read_text(encoding="utf-8")
                    )
                except (OSError, ValidationError, ValueError) as exc:
                    return ExportAuditBundleOutput(
                        status=ToolStatus.ERROR,
                        export_result=None,
                        error_message=(
                            f"Failed to load baseline model artifact "
                            f"'{request.baseline_model_id}': {exc}"
                        ),
                    )

        raw_inputs: dict[str, Path] = {}
        for idx, resolved_raw in enumerate(resolved_raw_paths):
            ext = resolved_raw.suffix.lower() if resolved_raw.suffix else ".dat"
            key = f"raw_src_{_sha256_file(resolved_raw)[:8]}{ext}"
            if key in raw_inputs:
                key = f"raw_src_{_sha256_file(resolved_raw)[:8]}_{idx}{ext}"
            raw_inputs[key] = resolved_raw

        weather_payloads: dict[str, bytes] = {}
        if request.weather_series is not None:
            weather_payloads["weather_series.json"] = (
                request.weather_series.model_dump_json().encode("utf-8")
            )
        if request.post_weather_series is not None:
            weather_payloads["post_weather_series.json"] = (
                request.post_weather_series.model_dump_json().encode("utf-8")
            )

        try:
            export_fn = _lazy_import_attr("modules.reporting", "export_audit_evidence_bundle")
            insufficient_exc = _lazy_import_attr(
                "modules.reporting", "AuditBundleInsufficientDataError"
            )
        except (AttributeError, ImportError) as exc:
            return ExportAuditBundleOutput(
                status=ToolStatus.ERROR,
                export_result=None,
                error_message=f"reporting.export_audit_evidence_bundle unavailable: {exc}",
            )

        try:
            export_result = export_fn(
                output_dir=resolved_output_dir,
                bundle_id=request.bundle_id,
                site_id=request.site_id,
                baseline_artifact=baseline_artifact,
                goodness_of_fit=request.goodness_of_fit,
                savings=request.savings,
                meter_profile=request.meter_profile,
                post_meter_profile=request.post_meter_profile,
                raw_inputs=raw_inputs,
                weather_payloads=weather_payloads,
                audit_comparison=request.audit_comparison,
                report_payload=request.report_payload,
                bundle_format=request.bundle_format,
                include_pdf=request.include_pdf,
                locale=request.locale,
            )
        except insufficient_exc as exc:
            return ExportAuditBundleOutput(
                status=ToolStatus.INSUFFICIENT_DATA,
                export_result=None,
                error_message=str(exc),
            )
        except (TypeError, ValueError) as exc:
            return ExportAuditBundleOutput(
                status=ToolStatus.VALIDATION_ERROR,
                export_result=None,
                error_message=str(exc),
            )

        return ExportAuditBundleOutput(
            status=ToolStatus.OK,
            export_result=(
                cast(AuditBundleExportResult, export_result).model_copy(
                    update={
                        "bundle_path": _resolve_workspace_rel_path(
                            Path(export_result.bundle_path), cfg.workspace_dir
                        )
                    }
                )
                if cfg.workspace_dir is not None
                else cast(AuditBundleExportResult, export_result)
            ),
        )

    @server.tool()
    def verify_audit_bundle(
        bundle_path: str,
        verify_grounding: bool = True,
    ) -> VerifyAuditBundleOutput:
        """Verify SHA-256 manifest digests and offline number grounding for an audit bundle."""
        try:
            reject_host_path_in_remote_mode(
                bundle_path, field_name="bundle_path", remote_mode=effective_remote
            )
            request = VerifyAuditBundleInput(
                bundle_path=bundle_path,
                verify_grounding=verify_grounding,
            )
            if cfg.workspace_dir is not None:
                resolved_path = resolve_workspace_path(
                    request.bundle_path,
                    workspace_dir=cfg.workspace_dir,
                    allow_missing=False,
                    extra_allowed_roots=cfg.extra_allowed_read_dirs,
                )
            else:
                resolved_path = Path(
                    validate_path_string(request.bundle_path, field_name="bundle_path")
                )
        except (SecurityValidationError, ValidationError) as exc:
            return VerifyAuditBundleOutput(
                status=ToolStatus.VALIDATION_ERROR,
                verification=None,
                error_message=_scrub_error_text(
                    str(exc),
                    workspace_dir=cfg.workspace_dir,
                    raw_path=bundle_path,
                ),
            )

        try:
            verify_fn = _lazy_import_attr("modules.reporting", "verify_audit_evidence_bundle")
            result = verify_fn(resolved_path, verify_grounding=request.verify_grounding)
        except (AttributeError, ImportError) as exc:
            return VerifyAuditBundleOutput(
                status=ToolStatus.ERROR,
                verification=None,
                error_message=f"reporting.verify_audit_evidence_bundle unavailable: {exc}",
            )
        except (TypeError, ValueError) as exc:
            return VerifyAuditBundleOutput(
                status=ToolStatus.VALIDATION_ERROR,
                verification=None,
                error_message=_scrub_error_text(
                    str(exc),
                    workspace_dir=cfg.workspace_dir,
                    raw_path=bundle_path,
                ),
            )

        verification = cast(AuditBundleVerificationResult, result)
        if cfg.workspace_dir is not None:
            verification = verification.model_copy(
                update={
                    "bundle_path": _resolve_workspace_rel_path(
                        Path(verification.bundle_path), cfg.workspace_dir
                    )
                }
            )
        return VerifyAuditBundleOutput(
            status=ToolStatus.OK,
            verification=verification,
        )

    @server.tool(meta=tool_resource_meta)
    def open_review_board(
        comparison_output: CompareRetrofitPeriodsOutput | None = None,
        audit_comparison: AuditComparisonPayload | None = None,
        executive_report: ExecutiveReportPayload | None = None,
        exploratory_trend: ExploratoryTrendPayload | None = None,
        nre_result: NreDetectionResult | None = None,
        site_id: str | None = None,
        locale: LocaleCode = "en",
        include_persisted_flags: bool = True,
    ) -> CallToolResult:
        """Build and return a strictly < 98 KB SEP-1865 ReviewBoardPayload for the UI."""

        def _error_result(message: str) -> CallToolResult:
            safe_msg = _scrub_error_text(
                message,
                workspace_dir=cfg.workspace_dir,
            )
            return CallToolResult(
                isError=True,
                content=[TextContent(type="text", text=safe_msg)],
            )

        resolved_cmp = audit_comparison
        resolved_exec = executive_report
        resolved_exp = exploratory_trend

        if comparison_output is not None:
            if any(x is not None for x in (resolved_cmp, resolved_exec, resolved_exp)):
                return _error_result(
                    "Provide either comparison_output OR direct audit_comparison / "
                    "executive_report / exploratory_trend inputs, not both."
                )
            if comparison_output.audit_comparison is not None:
                resolved_cmp = comparison_output.audit_comparison
            elif comparison_output.exploratory_trend is not None:
                resolved_exp = comparison_output.exploratory_trend
            else:
                detail = (
                    comparison_output.error_message
                    or f"comparison_output has status '{comparison_output.status}' "
                    "without an audit_comparison or exploratory_trend payload."
                )
                return _error_result(f"Cannot open review board: {detail}")

        if resolved_exp is not None and (resolved_cmp is not None or resolved_exec is not None):
            return _error_result(
                "Cannot mix exploratory_trend with audit_comparison or executive_report."
            )
        if resolved_exp is None and resolved_cmp is None and resolved_exec is None:
            return _error_result(
                "open_review_board requires one of comparison_output, audit_comparison, "
                "executive_report, or exploratory_trend."
            )

        resolved_site_id = (
            site_id
            or (resolved_cmp.site_id if resolved_cmp is not None else None)
            or (resolved_exec.site_id if resolved_exec is not None else None)
            or (resolved_exp.site_id if resolved_exp is not None else None)
        )
        if resolved_site_id is not None and not is_safe_explicit_identifier(resolved_site_id):
            return _error_result(
                "Invalid site_id: must be a safe opaque identifier matching "
                "[A-Za-z0-9._-] with zero PII."
            )

        persisted_flags: tuple[PreAuditFlag, ...] = ()
        if include_persisted_flags and not effective_remote and cfg.workspace_dir is not None:
            flags_out = list_pre_audit_flags_impl(
                site_id=resolved_site_id,
                workspace_dir=cfg.workspace_dir,
            )
            if flags_out.status == ToolStatus.OK:
                persisted_flags = flags_out.flags

        budget_bytes = MAX_INITIAL_PAYLOAD_BYTES - 2_048
        try:
            payload = build_review_board_payload(
                site_id=resolved_site_id,
                locale=locale,
                executive_report=resolved_exec,
                audit_comparison=resolved_cmp,
                exploratory_trend=resolved_exp,
                nre_result=nre_result,
                flags=persisted_flags,
                max_payload_bytes=budget_bytes,
            )
        except (ValidationError, ValueError) as exc:
            return _error_result(f"Failed to build ReviewBoardPayload: {exc}")

        compact_json = serialize_review_board_payload(payload)
        summary_text = format_review_board_text_summary(payload)
        # Scan non-flag portion of ReviewBoardPayload + summary_text for zero-PII egress.
        egress_probe = serialize_review_board_payload(payload.model_copy(update={"flags": ()}))
        violation_msg = _check_egress_guard(
            egress_probe + "\n" + summary_text,
            tool_name="open_review_board",
        )
        if violation_msg is not None:
            return _error_result(violation_msg)
        structured = json.loads(compact_json)
        result = CallToolResult(
            isError=False,
            content=[TextContent(type="text", text=summary_text)],
            structuredContent=structured,
        )
        wire_bytes = len(result.model_dump_json(by_alias=True, exclude_none=True).encode("utf-8"))
        if wire_bytes >= MAX_INITIAL_PAYLOAD_BYTES:
            tighter_budget = max(
                16_384,
                budget_bytes - (wire_bytes - MAX_INITIAL_PAYLOAD_BYTES) - 1_024,
            )
            try:
                payload = build_review_board_payload(
                    site_id=resolved_site_id,
                    locale=locale,
                    executive_report=resolved_exec,
                    audit_comparison=resolved_cmp,
                    exploratory_trend=resolved_exp,
                    nre_result=nre_result,
                    flags=persisted_flags,
                    max_payload_bytes=tighter_budget,
                )
            except (ValidationError, ValueError) as exc:
                return _error_result(f"ReviewBoardPayload exceeds strict view budget: {exc}")
            compact_json = serialize_review_board_payload(payload)
            summary_text = format_review_board_text_summary(payload)
            egress_probe = serialize_review_board_payload(
                payload.model_copy(update={"flags": ()})
            )
            violation_msg = _check_egress_guard(
                egress_probe + "\n" + summary_text,
                tool_name="open_review_board",
            )
            if violation_msg is not None:
                return _error_result(violation_msg)
            structured = json.loads(compact_json)
            result = CallToolResult(
                isError=False,
                content=[TextContent(type="text", text=summary_text)],
                structuredContent=structured,
            )
        return result

    open_rb_tool = server._tool_manager.get_tool("open_review_board")
    if open_rb_tool is not None:
        open_rb_tool.output_schema = ReviewBoardPayload.model_json_schema()

    @server.tool(meta=app_only_tool_meta)
    def paginate_meter_rows(
        file_path: str,
        offset: int = 0,
        limit: int = 100,
        sort_by: Literal[
            "period_start",
            "consumption_value",
            "peak_kw",
            "avg_temperature_c",
            "status",
        ] = "period_start",
        sort_dir: Literal["asc", "desc"] = "asc",
        search_query: str | None = None,
        status_filter: BillTableRowStatus | None = None,
        fuel_type: FuelType | None = None,
    ) -> PaginateMeterRowsOutput:
        """App-only read-only pagination for normalized CSV/Excel meter rows (< 100 KB)."""
        try:
            reject_host_path_in_remote_mode(
                file_path, field_name="file_path", remote_mode=effective_remote
            )
            request = PaginateMeterRowsInput(
                file_path=file_path,
                offset=offset,
                limit=limit,
                sort_by=sort_by,
                sort_dir=sort_dir,
                search_query=search_query,
                status_filter=status_filter,
                fuel_type=fuel_type,
            )
        except (SecurityValidationError, ValidationError) as exc:
            return PaginateMeterRowsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                rows=(),
                total_rows=0,
                offset=max(0, offset) if isinstance(offset, int) else 0,
                limit=limit if isinstance(limit, int) and 1 <= limit <= 1000 else 100,
                has_more=False,
                error_message=_scrub_error_text(
                    str(exc),
                    workspace_dir=cfg.workspace_dir,
                    raw_path=file_path,
                ),
            )
        out = paginate_meter_rows_impl(
            request,
            workspace_dir=cfg.workspace_dir,
            extra_allowed_roots=cfg.extra_allowed_read_dirs,
        )
        violation_msg = _check_egress_guard(
            out.model_dump_json(),
            tool_name="paginate_meter_rows",
        )
        if violation_msg is not None:
            return PaginateMeterRowsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                rows=(),
                total_rows=0,
                offset=request.offset,
                limit=request.limit,
                has_more=False,
                error_message=violation_msg,
            )
        return out

    @server.tool(meta=app_only_tool_meta)
    def save_pre_audit_flag(
        flag: PreAuditFlag,
        site_id: str | None = None,
    ) -> SavePreAuditFlagOutput:
        """App-only non-destructive upsert of a pre-audit flag into workspace logs/."""
        if effective_remote:
            return SavePreAuditFlagOutput(
                status=ToolStatus.VALIDATION_ERROR,
                flag=None,
                total_flags=0,
                error_message=(
                    "save_pre_audit_flag is disabled in remote mode; "
                    "workspace persistence requires local mode."
                ),
            )
        try:
            request = SavePreAuditFlagInput(flag=flag, site_id=site_id)
        except ValidationError as exc:
            return SavePreAuditFlagOutput(
                status=ToolStatus.VALIDATION_ERROR,
                flag=None,
                total_flags=0,
                error_message=str(exc),
            )
        return save_pre_audit_flag_impl(
            request.flag,
            site_id=request.site_id,
            workspace_dir=cfg.workspace_dir,
        )

    @server.tool(meta=app_only_tool_meta)
    def list_pre_audit_flags(
        site_id: str | None = None,
    ) -> ListPreAuditFlagsOutput:
        """App-only read-only listing of persisted flags from workspace logs/."""
        if effective_remote:
            return ListPreAuditFlagsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                flags=(),
                error_message=(
                    "list_pre_audit_flags is disabled in remote mode; "
                    "workspace persistence requires local mode."
                ),
            )
        try:
            request = ListPreAuditFlagsInput(site_id=site_id)
        except ValidationError as exc:
            return ListPreAuditFlagsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                flags=(),
                error_message=str(exc),
            )
        return list_pre_audit_flags_impl(
            site_id=request.site_id,
            workspace_dir=cfg.workspace_dir,
        )

    @server.tool(meta=app_only_tool_meta)
    def delete_pre_audit_flag(
        flag_id: str,
        site_id: str | None = None,
    ) -> DeletePreAuditFlagOutput:
        """App-only immediate deletion of a persisted pre-audit flag from workspace logs/."""
        if effective_remote:
            return DeletePreAuditFlagOutput(
                status=ToolStatus.VALIDATION_ERROR,
                error_message=(
                    "delete_pre_audit_flag is disabled in remote mode; "
                    "workspace persistence requires local mode."
                ),
            )
        try:
            request = DeletePreAuditFlagInput(flag_id=flag_id, site_id=site_id)
        except ValidationError as exc:
            return DeletePreAuditFlagOutput(
                status=ToolStatus.VALIDATION_ERROR,
                error_message=str(exc),
            )
        return delete_pre_audit_flag_impl(
            request.flag_id,
            site_id=request.site_id,
            workspace_dir=cfg.workspace_dir,
        )

    @server.tool()
    def record_static_factor_checklist(
        checklist: StaticFactorChecklist,
    ) -> RecordStaticFactorChecklistOutput:
        """Persist a 5-dimension pre-retrofit static factor checklist to workspace logs/."""
        if effective_remote:
            return RecordStaticFactorChecklistOutput(
                status=ToolStatus.VALIDATION_ERROR,
                checklist=None,
                error_message=(
                    "record_static_factor_checklist is disabled in remote mode; "
                    "workspace persistence requires local mode."
                ),
            )
        try:
            request = RecordStaticFactorChecklistInput(checklist=checklist)
        except ValidationError as exc:
            return RecordStaticFactorChecklistOutput(
                status=ToolStatus.VALIDATION_ERROR,
                checklist=None,
                error_message=str(exc),
            )
        return record_static_factor_checklist_impl(
            request.checklist,
            workspace_dir=cfg.workspace_dir,
        )

    @server.tool(meta=app_only_tool_meta)
    def export_review_artifact(
        artifact_id: str,
        site_id: str,
        artifact_format: Literal["PDF", "XLSX", "CSV", "ZIP"],
        report_payload: ExecutiveReportPayload | None = None,
        audit_comparison: AuditComparisonPayload | None = None,
        baseline_model: BaselineModelArtifact | None = None,
        goodness_of_fit: GoodnessOfFitResult | None = None,
        savings: SavingsResult | None = None,
        meter_profile: MeterProfile | None = None,
        post_meter_profile: MeterProfile | None = None,
        raw_input_paths: tuple[str, ...] = (),
        weather_series: WeatherSeries | None = None,
        post_weather_series: WeatherSeries | None = None,
        locale: LocaleCode = "en",
    ) -> ExportReviewArtifactOutput:
        """App-only writer exporting verified PDF/XLSX/CSV/ZIP artifacts to /exports/."""
        if effective_remote:
            return ExportReviewArtifactOutput(
                status=ToolStatus.VALIDATION_ERROR,
                artifact_format=artifact_format,
                error_message=(
                    "export_review_artifact is disabled in remote mode; "
                    "workspace /exports/ writes require local mode."
                ),
            )
        try:
            request = ExportReviewArtifactInput(
                artifact_id=artifact_id,
                site_id=site_id,
                artifact_format=artifact_format,
                report_payload=report_payload,
                audit_comparison=audit_comparison,
                baseline_model=baseline_model,
                goodness_of_fit=goodness_of_fit,
                savings=savings,
                meter_profile=meter_profile,
                post_meter_profile=post_meter_profile,
                raw_input_paths=raw_input_paths,
                weather_series=weather_series,
                post_weather_series=post_weather_series,
                locale=locale,
            )
        except ValidationError as exc:
            return ExportReviewArtifactOutput(
                status=ToolStatus.VALIDATION_ERROR,
                artifact_format=artifact_format,
                error_message=_scrub_error_text(
                    str(exc),
                    workspace_dir=cfg.workspace_dir,
                    raw_paths=raw_input_paths,
                ),
            )
        return export_review_artifact_impl(
            request,
            workspace_dir=cfg.workspace_dir,
            extra_allowed_roots=cfg.extra_allowed_read_dirs,
            artifact_dir=artifact_dir,
        )

    return server
