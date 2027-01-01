"""Reusable sample payload builders for contract unit tests."""

from __future__ import annotations

from datetime import UTC, date, datetime

from contracts import (
    AshraeG14Thresholds,
    AuditBundleExportResult,
    AuditBundleVerificationResult,
    AuditComparisonPayload,
    AuditEvidenceFileHash,
    AuditEvidenceManifest,
    BaselineModelArtifact,
    BillTableRow,
    CalendarAlignedPoint,
    ChartArtifact,
    ComplianceChecklistItem,
    ComplianceGateResult,
    DataSufficiencyReport,
    DataSufficiencyStatus,
    DateGap,
    DualFuelAccountResult,
    EnergyTempPoint,
    EnergyUnit,
    ExecutiveReportPayload,
    ExploratoryDataPoint,
    ExploratoryTrendPayload,
    ExportArtifactStatus,
    FilteredNreSummary,
    ForensicWarning,
    FuelType,
    GoodnessOfFitResult,
    Granularity,
    GridEmissionFactor,
    GroundedMetricClaim,
    IngestionCleanedArtifact,
    IngestionManifestEntry,
    IngestionReconciliationSummary,
    IngestionSourceProvenance,
    InvoiceChecksumSummary,
    JurisdictionProfileHint,
    LocationQuery,
    ManualNraEntry,
    MarkupSelection,
    MdsTriageResult,
    MeterPoint,
    MeterProfile,
    MeterSeries,
    ModelType,
    MonthlyComparisonRow,
    NreChangePoint,
    NreDetectionResult,
    PdfPageTriageRecord,
    PdfTriageSummary,
    PeriodWeatherSummary,
    PiiRedactionSummary,
    PreAuditFlag,
    PreAuditFlagsLog,
    ProgramComplianceVerdict,
    ReportBrandingConfig,
    ReviewBoardPayload,
    SavingsResult,
    SlopeBreakDiagnostic,
    StaticFactorChecklist,
    StaticFactorResponse,
    TariffSchedule,
    TempCounterfactualCurvePoint,
    TempScatterPoint,
    TimeSeriesPlotPoint,
    TouPeriodRate,
    TransformationRecord,
    WeatherComparisonSummary,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
    ZeroDropoutSpan,
)


def make_sufficiency(passed: bool = True) -> DataSufficiencyReport:
    if passed:
        return DataSufficiencyReport(
            status=DataSufficiencyStatus.PASS,
            passed=True,
            min_required_days=365,
            observed_days=365,
            missing_interval_count=0,
            missing_interval_pct=0.0,
            reasons=(),
        )
    return DataSufficiencyReport(
        status=DataSufficiencyStatus.FAIL,
        passed=False,
        min_required_days=365,
        observed_days=180,
        missing_interval_count=20,
        missing_interval_pct=10.0,
        reasons=("Insufficient baseline span: 180 days < 365 required.",),
    )


def make_meter_series(
    granularity: Granularity = Granularity.MONTHLY,
    series_id: str = "meter-001",
) -> MeterSeries:
    return MeterSeries(
        series_id=series_id,
        site_id="site-syr-01",
        fuel_type=FuelType.ELECTRICITY,
        granularity=granularity,
        unit=EnergyUnit.KWH,
        source_timezone="America/New_York",
        points=(
            MeterPoint(
                timestamp=datetime(2024, 1, 1, tzinfo=UTC),
                end_timestamp=datetime(2024, 2, 1, tzinfo=UTC),
                value=1250.5,
            ),
            MeterPoint(
                timestamp=datetime(2024, 2, 1, tzinfo=UTC),
                end_timestamp=datetime(2024, 3, 1, tzinfo=UTC),
                value=1180.0,
            ),
        ),
        audit_trail=(
            TransformationRecord(
                step="unit_conversion",
                description="Converted Wh to kWh",
                source_field="usage_wh",
                target_field="value",
                conversion_factor=0.001,
                affected_rows=2,
            ),
        ),
    )


def make_meter_profile(granularity: Granularity = Granularity.MONTHLY) -> MeterProfile:
    return MeterProfile(
        file_path="data/sample_meter.csv",
        detected_columns=("reading_date", "usage_kwh"),
        mapped_timestamp_column="reading_date",
        mapped_value_column="usage_kwh",
        detected_unit=EnergyUnit.KWH,
        granularity=granularity,
        date_start=date(2024, 1, 1),
        date_end=date(2024, 3, 1),
        total_intervals=2,
        missing_interval_count=0,
        outlier_timestamps=(),
        sufficiency=make_sufficiency(True),
        audit_trail=(),
        normalized_series=make_meter_series(granularity=granularity),
    )


def make_location_query() -> LocationQuery:
    return LocationQuery(latitude=43.0481, longitude=-76.1474, country_code="US")


def make_weather_series(
    granularity: Granularity = Granularity.MONTHLY,
    include_missing: bool = False,
) -> WeatherSeries:
    points = (
        WeatherPoint(timestamp=datetime(2024, 1, 1, tzinfo=UTC), temperature_c=-3.2),
        WeatherPoint(
            timestamp=datetime(2024, 2, 1, tzinfo=UTC),
            temperature_c=None if include_missing else -1.5,
        ),
    )
    missing_count = 1 if include_missing else 0
    missing_pct = 50.0 if include_missing else 0.0
    return WeatherSeries(
        weather_series_id="weather-001",
        granularity=granularity,
        station=WeatherStationMetadata(
            provider="nasa_power",
            station_id="NASA-POWER-43.05_-76.15",
            latitude=43.0481,
            longitude=-76.1474,
            elevation_m=120.0,
            distance_km=0.0,
            attribution="NASA Langley Research Center POWER Project",
        ),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 3, 1),
        points=points,
        missing_temperature_count=missing_count,
        missing_temperature_pct=missing_pct,
    )


def make_baseline_artifact(
    baseline_model_id: str = "model-001",
    model_type: ModelType = ModelType.CALTRACK_BILLING,
    granularity: Granularity = Granularity.MONTHLY,
) -> BaselineModelArtifact:
    return BaselineModelArtifact(
        baseline_model_id=baseline_model_id,
        site_id="site-syr-01",
        model_type=model_type,
        granularity=granularity,
        fuel_type=FuelType.ELECTRICITY,
        unit=EnergyUnit.KWH,
        baseline_start=date(2023, 1, 1),
        baseline_end=date(2024, 1, 1),
        opendsm_version="1.2.7",
        selected_model_name="cdd_hdd_linear",
        parameters={"intercept": 850.0, "hdd_slope": 12.4, "balance_point_c": 18.3},
        serialized_model_json='{"model": "stub"}',
        training_sufficiency=make_sufficiency(True),
        fitted_at=datetime(2025, 1, 15, 12, 0, tzinfo=UTC),
    )


def make_goodness_of_fit(
    baseline_model_id: str = "model-001",
    granularity: Granularity = Granularity.MONTHLY,
) -> GoodnessOfFitResult:
    return GoodnessOfFitResult(
        baseline_model_id=baseline_model_id,
        granularity=granularity,
        cv_rmse=9.4,
        nmbe=-0.8,
        r_squared=0.92,
        n_observations=12,
        thresholds=AshraeG14Thresholds.for_granularity(granularity),
        passes_ashrae_g14=True,
        diagnostic_flags=(),
    )


def make_savings_result(baseline_model_id: str = "model-001") -> SavingsResult:
    return SavingsResult(
        baseline_model_id=baseline_model_id,
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2024, 3, 1),
        unit=EnergyUnit.KWH,
        counterfactual_kwh=3000.0,
        actual_kwh=2430.5,
        avoided_kwh=569.5,
        savings_pct=18.98,
        uncertainty_pct=4.2,
        confidence_level=0.90,
        statistically_significant=True,
        rate_per_kwh=0.15,
        co2_factor_kg_per_kwh=0.40,
        cost_saved=85.425,
        co2_saved_kg=227.8,
        monthly_comparison=(
            MonthlyComparisonRow(
                period_start=date(2024, 1, 1),
                period_end=date(2024, 2, 1),
                counterfactual_kwh=1550.0,
                actual_kwh=1250.5,
                avoided_kwh=299.5,
                avg_temperature_c=-3.2,
            ),
            MonthlyComparisonRow(
                period_start=date(2024, 2, 1),
                period_end=date(2024, 3, 1),
                counterfactual_kwh=1450.0,
                actual_kwh=1180.0,
                avoided_kwh=270.0,
                avg_temperature_c=-1.5,
            ),
        ),
    )


def make_executive_report(
    baseline_model_id: str = "model-001",
    grounding_passed: bool = True,
) -> ExecutiveReportPayload:
    return ExecutiveReportPayload(
        report_id="report-001",
        site_id="site-syr-01",
        generated_at=datetime(2025, 1, 16, 9, 30, tzinfo=UTC),
        meter_profile=make_meter_profile(),
        goodness_of_fit=make_goodness_of_fit(baseline_model_id=baseline_model_id),
        savings=make_savings_result(baseline_model_id=baseline_model_id),
        charts=(
            ChartArtifact(
                chart_type="actual_vs_counterfactual",
                file_path="reports/actual_vs_counterfactual.png",
                mime_type="image/png",
                caption="Actual consumption vs. weather-normalized counterfactual baseline.",
            ),
        ),
        markdown_report="# M&V Summary\nAvoided energy: 569.5 kWh (18.98%).",
        html_report="<h1>M&amp;V Summary</h1><p>Avoided energy: 569.5 kWh (18.98%).</p>",
        grounded_claims=(
            GroundedMetricClaim(
                claim_id="claim-001",
                source_tool="calculate_savings",
                source_field="avoided_kwh",
                expected_value=569.5,
                rendered_text="569.5 kWh",
                verified=True,
            ),
            GroundedMetricClaim(
                claim_id="claim-002",
                source_tool="evaluate_fit",
                source_field="cv_rmse",
                expected_value=9.4,
                rendered_text="9.4%",
                verified=True,
            ),
        ),
        grounding_passed=grounding_passed,
    )


def make_date_gap() -> DateGap:
    return DateGap(gap_start=date(2022, 6, 1), gap_end=date(2022, 7, 31), missing_days=61)


def make_insufficient_sufficiency() -> DataSufficiencyReport:
    return DataSufficiencyReport(
        status=DataSufficiencyStatus.FAIL,
        passed=False,
        min_required_days=329,
        observed_days=293,
        missing_interval_count=72,
        missing_interval_pct=19.73,
        reasons=("Baseline spans 293 days (< 329 required for caltrack_daily).",),
        missing_calendar_months=("2022-06", "2022-07"),
        date_gaps=(make_date_gap(),),
        observed_billing_periods=None,
        min_required_billing_periods=None,
        remediation_guidance=(
            "Add utility readings for 2022-06 and 2022-07 (at least 36 additional days) "
            "to qualify for an audit-grade CalTRACK baseline."
        ),
    )


def make_exploratory_trend_payload() -> ExploratoryTrendPayload:
    insufficient_profile = make_meter_profile(granularity=Granularity.DAILY).model_copy(
        update={"sufficiency": make_insufficient_sufficiency()}
    )
    return ExploratoryTrendPayload(
        payload_id="explore-syr-001",
        site_id="site-syr-01",
        generated_at=datetime(2025, 2, 1, 10, 0, tzinfo=UTC),
        meter_profile=insufficient_profile,
        raw_points=(
            ExploratoryDataPoint(
                timestamp=datetime(2022, 5, 1, tzinfo=UTC),
                observed_value=42.5,
                temperature_c=14.2,
            ),
            ExploratoryDataPoint(
                timestamp=datetime(2022, 8, 1, tzinfo=UTC),
                observed_value=58.1,
                temperature_c=23.4,
            ),
        ),
        missing_month_bands=("2022-06", "2022-07"),
        date_gaps=(make_date_gap(),),
        remediation_summary="Missing 2022-06 and 2022-07. Supply summer bills before auditing.",
        chart=ChartArtifact(
            chart_type="exploratory_raw_trend",
            file_path="reports/exploratory_trend.png",
            mime_type="image/png",
            caption="Raw observed kWh and temperature with shaded missing-month bands (non-audit).",
        ),
    )


def make_nre_detection_result(
    baseline_model_id: str = "model-001",
    *,
    with_change_point: bool = True,
) -> NreDetectionResult:
    cps = (
        (
            NreChangePoint(
                index=120,
                change_date=date(2024, 5, 1),
                segment_start=date(2024, 5, 1),
                segment_end=date(2024, 12, 31),
                pre_mean_residual=-1.2,
                post_mean_residual=34.8,
                mean_shift=36.0,
                z_score=3.85,
                severity="high",
                explanation="Sustained +36.0 kWh/day upward residual shift starting 2024-05-01.",
            ),
        )
        if with_change_point
        else ()
    )
    return NreDetectionResult(
        baseline_model_id=baseline_model_id,
        granularity=Granularity.DAILY,
        method="pelt_l2",
        penalty_value=17.7,
        min_segment_size=14,
        n_observations=365,
        change_points=cps,
        nre_detected=with_change_point,
        diagnostic_summary=(
            "1 potential Non-Routine Event detected for engineering review."
            if with_change_point
            else "No statistically significant Non-Routine Events detected."
        ),
    )


def make_tariff_schedule() -> TariffSchedule:
    return TariffSchedule(
        tariff_id="tou-on-sample",
        name="Ontario Sample TOU Commercial",
        currency="CAD",
        utility_name="Local Distribution Co.",
        source="custom",
        fixed_monthly_charge=45.0,
        flat_demand_rate_per_kw=12.5,
        tou_periods=(
            TouPeriodRate(
                period_name="off_peak",
                rate_per_kwh=0.087,
                energy_share_weight=0.55,
                weekday_hours=(0, 1, 2, 3, 4, 5, 6, 19, 20, 21, 22, 23),
                weekend_hours=tuple(range(24)),
            ),
            TouPeriodRate(
                period_name="mid_peak",
                rate_per_kwh=0.122,
                energy_share_weight=0.25,
                weekday_hours=(7, 8, 9, 10, 17, 18),
            ),
            TouPeriodRate(
                period_name="on_peak",
                rate_per_kwh=0.182,
                demand_rate_per_kw=8.0,
                energy_share_weight=0.20,
                weekday_hours=(11, 12, 13, 14, 15, 16),
            ),
        ),
    )


def make_grid_emission_factor() -> GridEmissionFactor:
    return GridEmissionFactor(
        source="eccc_nir",
        edition="NIR2024",
        region_code="CA-ON",
        country_code="CA",
        effective_year=2024,
        kg_co2e_per_kwh=0.030,
        attribution="Environment and Climate Change Canada National Inventory Report (2024)",
    )


def make_zero_dropout_span() -> ZeroDropoutSpan:
    return ZeroDropoutSpan(
        span_start=date(2022, 4, 6),
        span_end=date(2022, 6, 1),
        zero_days=57,
        classification="meter_dropout_zero_filled",
        converted_to_null=True,
        evidence="Exact 0.0 kWh across hvac_kwh, overall_kwh, and refrigerator_kwh.",
    )


def make_slope_break_diagnostic() -> SlopeBreakDiagnostic:
    return SlopeBreakDiagnostic(
        detected=True,
        threshold_temp_c=-15.0,
        cold_observation_count=18,
        warm_slope_kwh_per_c=-4.2,
        cold_slope_kwh_per_c=-9.8,
        slope_ratio=2.33,
        breakpoint_temp_c=-16.0,
        diagnostic_note="Backup electric resistance heating inflection detected below -15.0 C.",
    )


def make_manual_nra_entry() -> ManualNraEntry:
    return ManualNraEntry(
        entry_id="nra-001",
        event_date=date(2024, 2, 10),
        end_date=date(2024, 2, 20),
        category="occupancy_change",
        description="East wing unoccupied during lobby HVAC replacement.",
        reported_by="Facility Manager",
        estimated_impact_note="Expected temporary baseload reduction.",
    )


def make_dual_fuel_account_result() -> DualFuelAccountResult:
    elec = make_savings_result(baseline_model_id="elec-model-001").model_copy(
        update={
            "currency": "CAD",
            "counterfactual_kwh": 3000.0,
            "actual_kwh": 3400.0,
            "avoided_kwh": -400.0,
            "savings_pct": -13.33,
            "rate_per_kwh": 0.12,
            "cost_saved": -48.0,
            "co2_factor_kg_per_kwh": 0.03,
            "co2_saved_kg": -12.0,
        }
    )
    gas = SavingsResult(
        baseline_model_id="gas-model-001",
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2024, 3, 1),
        unit=EnergyUnit.KWH,
        counterfactual_kwh=8000.0,
        actual_kwh=3000.0,
        avoided_kwh=5000.0,
        savings_pct=62.5,
        uncertainty_pct=6.1,
        confidence_level=0.90,
        statistically_significant=True,
        rate_per_kwh=0.05,
        co2_factor_kg_per_kwh=0.18,
        cost_saved=250.0,
        currency="CAD",
        co2_saved_kg=900.0,
        monthly_comparison=(
            MonthlyComparisonRow(
                period_start=date(2024, 1, 1),
                period_end=date(2024, 2, 1),
                counterfactual_kwh=4500.0,
                actual_kwh=1700.0,
                avoided_kwh=2800.0,
                avg_temperature_c=-3.2,
            ),
            MonthlyComparisonRow(
                period_start=date(2024, 2, 1),
                period_end=date(2024, 3, 1),
                counterfactual_kwh=3500.0,
                actual_kwh=1300.0,
                avoided_kwh=2200.0,
                avg_temperature_c=-1.5,
            ),
        ),
    )
    return DualFuelAccountResult(
        site_id="site-on-01",
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2024, 3, 1),
        electricity_savings=elec,
        gas_savings=gas,
        net_counterfactual_kwh=11000.0,
        net_actual_kwh=6400.0,
        net_avoided_kwh=4600.0,
        net_savings_pct=41.82,
        currency="CAD",
        net_cost_saved=202.0,
        net_co2_saved_kg=888.0,
    )


def make_report_branding_config() -> ReportBrandingConfig:
    return ReportBrandingConfig(
        firm_name="Northwind Energy Audits Inc.",
        logo_ref="assets/logo.png",
        auditor_name="Alex Mercer, CEM",
        auditor_contact="alex@northwind.example",
        accent_color_hex="#0B5CAD",
    )


def make_compliance_checklist_item() -> ComplianceChecklistItem:
    return ComplianceChecklistItem(
        standard="ISO_50015",
        requirement_id="ISO-50015-4.3",
        requirement_label="Baseline and reporting period data quality documented",
        status="pass",
        evidence="DataSufficiencyReport passed with 0 missing intervals.",
    )


def make_audit_evidence_manifest() -> AuditEvidenceManifest:
    sample_hash = "a" * 64
    manifest_hash = "b" * 64
    return AuditEvidenceManifest(
        bundle_id="bundle-001",
        site_id="site-syr-01",
        generated_at=datetime(2025, 3, 1, 12, 0, tzinfo=UTC),
        opendsm_version="1.2.7",
        baseline_model_id="model-001",
        locale="en",
        entries=(
            AuditEvidenceFileHash(
                artifact_role="baseline_model_artifact",
                relative_path="baseline_model.json",
                sha256=sample_hash,
                size_bytes=2048,
            ),
        ),
        manifest_sha256=manifest_hash,
    )


def make_period_weather_summary(
    *,
    period_start: date = date(2023, 1, 1),
    period_end: date = date(2023, 12, 31),
    mean_temp_c: float | None = 10.0,
    min_temp_c: float | None = -12.0,
    max_temp_c: float | None = 31.0,
    hdd_18c: float | None = 3200.0,
    cdd_18c: float | None = 280.0,
) -> PeriodWeatherSummary:
    return PeriodWeatherSummary(
        period_start=period_start,
        period_end=period_end,
        observed_intervals=365,
        expected_intervals=365,
        coverage_pct=100.0,
        mean_temp_c=mean_temp_c,
        min_temp_c=min_temp_c,
        max_temp_c=max_temp_c,
        hdd_18c=hdd_18c,
        cdd_18c=cdd_18c,
    )


def make_weather_comparison_summary() -> WeatherComparisonSummary:
    pre = make_period_weather_summary(
        period_start=date(2023, 1, 1),
        period_end=date(2023, 12, 31),
        mean_temp_c=10.0,
        min_temp_c=-12.0,
        max_temp_c=31.0,
        hdd_18c=3200.0,
        cdd_18c=280.0,
    )
    post = make_period_weather_summary(
        period_start=date(2024, 1, 1),
        period_end=date(2024, 12, 31),
        mean_temp_c=11.5,
        min_temp_c=-9.0,
        max_temp_c=32.5,
        hdd_18c=2900.0,
        cdd_18c=340.0,
    )
    return WeatherComparisonSummary(
        pre=pre,
        post=post,
        mean_temp_delta_c=1.5,
        hdd_18c_delta=-300.0,
        cdd_18c_delta=60.0,
        summary_note="Post period was 1.5 C warmer on average with 300 fewer HDD18.",
    )


def make_audit_comparison_payload(
    *,
    is_partial_reporting_period: bool = False,
    partial_reporting_note: str | None = None,
) -> AuditComparisonPayload:
    weather_cmp = make_weather_comparison_summary()
    return AuditComparisonPayload(
        comparison_id="cmp-001",
        site_id="site-syr-01",
        generated_at=datetime(2025, 3, 15, 12, 0, tzinfo=UTC),
        baseline_profile=make_meter_profile(),
        reporting_profile=make_meter_profile(),
        pre_weather_summary=weather_cmp.pre,
        post_weather_summary=weather_cmp.post,
        weather_comparison=weather_cmp,
        goodness_of_fit=make_goodness_of_fit(),
        savings=make_savings_result(),
        nre_result=make_nre_detection_result(),
        reporting_span_days=182 if is_partial_reporting_period else 365,
        is_partial_reporting_period=is_partial_reporting_period,
        partial_reporting_note=(
            partial_reporting_note
            if partial_reporting_note is not None
            else (
                "Partial 6-month IPMVP Option C reporting period; not annualized."
                if is_partial_reporting_period
                else None
            )
        ),
        alignment_mode="calendar_month_day",
        energy_vs_temp_points=(
            EnergyTempPoint(
                period="pre",
                timestamp=datetime(2023, 1, 15, tzinfo=UTC),
                observed_value=48.0,
                temperature_c=-3.2,
            ),
            EnergyTempPoint(
                period="post",
                timestamp=datetime(2024, 1, 15, tzinfo=UTC),
                observed_value=36.5,
                temperature_c=-2.0,
                counterfactual_value=45.0,
            ),
        ),
        calendar_aligned_series=(
            CalendarAlignedPoint(
                alignment_key="01-15",
                pre_observed_value=48.0,
                post_observed_value=36.5,
                post_counterfactual_value=45.0,
                pre_temperature_c=-3.2,
                post_temperature_c=-2.0,
            ),
        ),
    )


def make_audit_bundle_export_result(
    *,
    bundle_format: str = "zip",
) -> AuditBundleExportResult:
    manifest = make_audit_evidence_manifest().model_copy(
        update={
            "tool_version": "2.5.0",
            "runtime_versions": {
                "python": "3.13.17",
                "opendsm": "1.2.7",
                "ruptures": "1.1.9",
                "pydantic": "2.11.0",
            },
            "bundle_layout": "v2_5_structured",
        }
    )
    fmt = "zip" if bundle_format == "zip" else "directory"
    return AuditBundleExportResult(
        bundle_id=manifest.bundle_id,
        site_id=manifest.site_id,
        bundle_format=fmt,
        bundle_path=(
            "exports/bundle-001.zip" if fmt == "zip" else "exports/bundle-001"
        ),
        bundle_sha256="d" * 64 if fmt == "zip" else None,
        manifest=manifest,
        file_count=len(manifest.entries),
    )


def make_audit_bundle_verification_result(
    *,
    verified: bool = True,
) -> AuditBundleVerificationResult:
    if verified:
        return AuditBundleVerificationResult(
            bundle_path="exports/bundle-001.zip",
            verified=True,
            manifest_valid=True,
            digests_valid=True,
            grounding_valid=True,
            checked_file_count=1,
            manifest=make_audit_evidence_manifest(),
        )
    return AuditBundleVerificationResult(
        bundle_path="exports/bundle-001.zip",
        verified=False,
        manifest_valid=True,
        digests_valid=False,
        grounding_valid=True,
        checked_file_count=1,
        mismatched_paths=("outputs/savings.json",),
        manifest=make_audit_evidence_manifest(),
    )


def make_markup_selection() -> MarkupSelection:
    return MarkupSelection(
        target_type="chart_range",
        target_id="range-2024-02",
        target_label="Feb 2024 Cold Snap",
        start_date=date(2024, 2, 1),
        end_date=date(2024, 2, 15),
        summary="Observed consumption spiked above counterfactual during extreme cold.",
        suggested_category="nre",
    )


def make_pre_audit_flag(*, flag_id: str = "flag-001") -> PreAuditFlag:
    return PreAuditFlag(
        flag_id=flag_id,
        site_id="site-syr-01",
        target_type="chart_range",
        target_id="range-2024-02",
        target_label="Feb 2024 Cold Snap",
        start_date=date(2024, 2, 1),
        end_date=date(2024, 2, 15),
        category="nre",
        note="Verify temporary electric heater operation with facility manager.",
        created_at=datetime(2026, 3, 1, 14, 30, tzinfo=UTC),
    )


def make_pre_audit_flags_log() -> PreAuditFlagsLog:
    return PreAuditFlagsLog(
        site_id="site-syr-01",
        updated_at=datetime(2026, 3, 1, 14, 30, tzinfo=UTC),
        flags=(make_pre_audit_flag(),),
    )


def make_time_series_plot_point(*, with_counterfactual: bool = True) -> TimeSeriesPlotPoint:
    return TimeSeriesPlotPoint(
        date="2024-01-15",
        label="Jan 15",
        actual_kwh=36.5,
        counterfactual_kwh=45.0 if with_counterfactual else None,
        temperature_c=-2.0,
        is_gap=False,
    )


def make_temp_scatter_point(*, with_counterfactual: bool = True) -> TempScatterPoint:
    return TempScatterPoint(
        date="2024-01-15",
        temp_c=-2.0,
        pre_kwh=48.0,
        post_kwh=36.5,
        cf_kwh=45.0 if with_counterfactual else None,
    )


def make_temp_counterfactual_curve_point() -> TempCounterfactualCurvePoint:
    return TempCounterfactualCurvePoint(temp_c=-2.0, cf_kwh=45.0)


def make_bill_table_row(*, row_id: str = "row-001") -> BillTableRow:
    return BillTableRow(
        row_id=row_id,
        period_start="2024-01-01",
        period_end="2024-02-01",
        fuel_type=FuelType.ELECTRICITY,
        consumption_value=12500.0,
        unit=EnergyUnit.KWH,
        peak_kw=42.5,
        avg_temperature_c=-3.2,
        status="ok",
        source_note="raw/bills.csv:row-2",
    )


def make_export_artifact_status(*, ready: bool = True) -> ExportArtifactStatus:
    return ExportArtifactStatus(
        id="exp-pdf",
        label="Executive Audit PDF",
        label_fr="PDF d'audit exécutif",
        path="exports/site-syr-01_audit_report.pdf",
        format="PDF",
        ready=ready,
        sha256_preview="a1b2c3d4" if ready else None,
    )


def make_review_board_payload(*, mode: str = "audit_ready") -> ReviewBoardPayload:
    if mode == "exploratory":
        return ReviewBoardPayload(
            mode="exploratory",
            site_id="site-syr-01",
            locale="en",
            audit_ready=False,
            warning_banner="NOT AUDIT-READY — INSUFFICIENT BASELINE DATA",
            export_certified_report_allowed=False,
            exploratory_trend=make_exploratory_trend_payload(),
            series=(make_time_series_plot_point(with_counterfactual=False),),
            total_row_count=1,
            initial_rows=(make_bill_table_row(),),
            exports=(make_export_artifact_status(ready=False),),
            flags=(make_pre_audit_flag(),),
        )
    return ReviewBoardPayload(
        mode="audit_ready",
        site_id="site-syr-01",
        locale="en",
        audit_ready=True,
        warning_banner=None,
        export_certified_report_allowed=True,
        executive_report=make_executive_report(),
        audit_comparison=make_audit_comparison_payload(),
        nre_result=make_nre_detection_result(),
        series=(make_time_series_plot_point(with_counterfactual=True),),
        total_row_count=1,
        initial_rows=(make_bill_table_row(),),
        exports=(make_export_artifact_status(ready=True),),
        flags=(make_pre_audit_flag(),),
    )


def make_compliance_gate_result(*, passed: bool = True) -> ComplianceGateResult:
    return ComplianceGateResult(
        gate_id="cv_rmse",
        label="CV(RMSE) <= 25%",
        binding=True,
        status="pass" if passed else "fail",
        observed_value=12.4 if passed else 29.8,
        threshold_value=25.0,
        unit="percent",
        detail="CV(RMSE) within ASHRAE 14-2023 threshold." if passed else "CV(RMSE) exceeds 25%.",
    )


def make_program_compliance_verdict(*, passed: bool = True) -> ProgramComplianceVerdict:
    return ProgramComplianceVerdict(
        profile_id="ashrae_14_2023",
        profile_name="ASHRAE Guideline 14-2023",
        vintage="2023 (2024 Errata)",
        passed=passed,
        gates=(
            make_compliance_gate_result(passed=passed),
            ComplianceGateResult(
                gate_id="ndbe_legacy_0_005",
                label="Legacy NDBE <= 0.005%",
                binding=False,
                status="informational",
                observed_value=0.12,
                threshold_value=0.005,
                unit="percent",
                detail="Informational legacy NDBE reference (2024 Errata relaxed binding to 0.5%).",
            ),
        ),
        failure_diagnosis="none" if passed else "non_weather_load",
        routing_guidance=() if passed else ("Consider IPMVP Option B retrofit isolation.",),
    )


def make_mds_triage_result(*, granularity: Granularity = Granularity.MONTHLY) -> MdsTriageResult:
    is_hourly = granularity == Granularity.HOURLY
    return MdsTriageResult(
        profile_id="ashrae_14_2023",
        granularity=granularity,
        confidence_level=0.68,
        fsu_ceiling_pct=50.0,
        t_statistic=1.0464 if not is_hourly else 0.9945,
        n_baseline=12 if not is_hourly else 8760,
        n_prime_raw=12.0 if not is_hourly else 1850.0,
        n_prime_effective=12.0 if not is_hourly else 1850.0,
        m_reporting=12 if not is_hourly else 8760,
        num_model_params=2,
        lag1_autocorr=0.0 if not is_hourly else 0.65,
        cv_rmse_pct=15.0,
        cv_rmse_autocorr_pct=15.0 if not is_hourly else 32.6,
        mds_pct=12.33 if not is_hourly else 1.85,
        mds_mwh_per_year=123.3 if not is_hourly else 18.5,
        target_savings_pct=15.0,
        program_cliff_pct=10.0,
        clears_mds=True,
        clears_program_cliff=True,
        upgrade_to_daily_mds_pct=3.44 if granularity == Granularity.MONTHLY else None,
        upgrade_assumed_rho=0.5 if granularity == Granularity.MONTHLY else None,
        hourly_autocorr_caveat=(
            "Hourly algebraic FSU ignores 24h/168h multi-lag autocorrelation; "
            "review daily-aggregated MDS alongside hourly metrics."
            if is_hourly
            else None
        ),
        daily_aggregated_cv_rmse_pct=11.2 if is_hourly else None,
        daily_aggregated_mds_pct=2.95 if is_hourly else None,
    )


def make_filtered_nre_summary(
    *,
    raw_count: int = 5,
    filtered_count: int = 1,
) -> FilteredNreSummary:
    return FilteredNreSummary(
        filter_applied=True,
        filter_method="lbnl_rule_1",
        raw_pelt_break_count=raw_count,
        filtered_break_count=filtered_count,
        suppressed_break_count=raw_count - filtered_count,
        slope_threshold=0.75,
        min_segment_days=14,
        proximity_k=2.5,
    )


def make_static_factor_checklist(*, risk_detected: bool = False) -> StaticFactorChecklist:
    return StaticFactorChecklist(
        checklist_id="sfc-001",
        site_id="site-syr-01",
        program_profile="ieso_epp_v1_2_2",
        recorded_at=datetime(2026, 4, 1, 10, 0, tzinfo=UTC),
        upcoming_24mo_renovations=StaticFactorResponse(
            status="yes" if risk_detected else "no",
            notes="Planned west-wing expansion." if risk_detected else "None planned.",
        ),
        occupancy_or_shift_changes=StaticFactorResponse(status="no"),
        planned_solar_pv_or_ev=StaticFactorResponse(status="no"),
        fuel_switching_boundaries=StaticFactorResponse(status="no"),
        pos_rebate_clawback_conflicts=StaticFactorResponse(status="no"),
        disqualifier_risk_detected=risk_detected,
        summary_note="Pre-retrofit disqualifier review completed.",
    )


def make_jurisdiction_profile_hint() -> JurisdictionProfileHint:
    return JurisdictionProfileHint(
        country="CA",
        region="ON",
        source="weather_station",
        suggested_profiles=("ieso_epp_v1_2_2", "ieso_xlerate_v3_2"),
        fallback_profile="ashrae_14_2023",
        requires_user_confirmation=True,
    )


def make_pii_redaction_summary(*, applied: bool = True) -> PiiRedactionSummary:
    if not applied:
        return PiiRedactionSummary(
            redaction_applied=False,
            total_redactions=0,
            token_counts={},
            token_map_rel_path=None,
        )
    return PiiRedactionSummary(
        redaction_applied=True,
        total_redactions=4,
        token_counts={
            "customer_name": 1,
            "account_number": 1,
            "meter_serial": 1,
            "civic_address": 1,
        },
        token_map_rel_path="logs/pii_token_map.json",
    )


def make_pdf_page_triage_record(
    *,
    page_number: int = 1,
    classification: str = "garbled_text_layer",
) -> PdfPageTriageRecord:
    if classification == "born_digital":
        return PdfPageTriageRecord(
            page_number=page_number,
            classification="born_digital",
            text_density_chars=1240,
            numeric_parse_rate=0.99,
            cid_garbage_ratio=0.0,
            diacritic_integrity_ok=True,
            extraction_method="pdfplumber",
        )
    return PdfPageTriageRecord(
        page_number=page_number,
        classification="garbled_text_layer",
        text_density_chars=412,
        numeric_parse_rate=0.78,
        cid_garbage_ratio=0.06,
        diacritic_integrity_ok=False,
        extraction_method="rapidocr_onnx_ppocrv5_latin",
        mean_ocr_confidence=0.942,
        min_ocr_confidence=0.871,
        fallback_reason="cid_and_mojibake_threshold_exceeded",
    )


def make_pdf_triage_summary() -> PdfTriageSummary:
    return PdfTriageSummary(
        page_count=2,
        pages=(
            make_pdf_page_triage_record(page_number=1, classification="born_digital"),
            make_pdf_page_triage_record(page_number=2, classification="garbled_text_layer"),
        ),
        ocr_engine="rapidocr_onnxruntime",
        ocr_model_bundle_sha256="c" * 64,
        offline_verified=True,
    )


def make_invoice_checksum_summary(*, failed_count: int = 0) -> InvoiceChecksumSummary:
    checked = 12
    passed = checked - failed_count
    return InvoiceChecksumSummary(
        checked_count=checked,
        passed_count=passed,
        failed_count=failed_count,
        tolerance_pct=0.5,
        needs_human_review=failed_count > 0,
    )


def make_forensic_warning() -> ForensicWarning:
    return ForensicWarning(
        code="EXTENDED_MONTHLY_BILL",
        severity="warning",
        message="Billing span of 60 days exceeds 35-day monthly norm (within 70-day ceiling).",
        row_indices=(4,),
        period_start=date(2025, 4, 15),
        period_end=date(2025, 6, 14),
        metrics={"billing_days": 60, "within_caltrack_ceiling": True, "unit": "days"},
    )


def make_ingestion_source_provenance() -> IngestionSourceProvenance:
    return IngestionSourceProvenance(
        rel_path="raw/HydroQC_Facture_2025.pdf",
        sha256="9" * 64,
        size_bytes=248192,
        format="pdf",
        immutable_verified=True,
    )


def make_ingestion_cleaned_artifact() -> IngestionCleanedArtifact:
    return IngestionCleanedArtifact(
        rel_path="cleaned/elec_src_99999999_20261230T183000Z.csv",
        sha256="4" * 64,
        row_count=12,
        granularity=Granularity.MONTHLY,
        fuel_type=FuelType.ELECTRICITY,
        unit=EnergyUnit.KWH,
        source_timezone="America/Montreal",
    )


def make_ingestion_reconciliation_summary() -> IngestionReconciliationSummary:
    return IngestionReconciliationSummary(
        invoice_checksum=make_invoice_checksum_summary(failed_count=0),
        cancel_rebill_pairs_reconciled=1,
        estimated_chains_merged=1,
        off_cycle_short_bills=0,
        extended_monthly_bills=1,
        excessive_span_bills_gt_70d=0,
        dst_anomalies=0,
        ct_or_meter_swap_flags=0,
        solar_net_export_flagged=False,
        monotonic_drift_flagged=False,
        needs_human_review=False,
    )


def make_ingestion_manifest_entry(*, cache_hit: bool = False) -> IngestionManifestEntry:
    return IngestionManifestEntry(
        ingestion_id="ing_20261230T183000Z_99999999",
        ingested_at_utc=datetime(2026, 12, 30, 18, 30, tzinfo=UTC),
        opaque_handle="elec_src_99999999",
        cache_hit=cache_hit,
        source=make_ingestion_source_provenance(),
        cleaned=make_ingestion_cleaned_artifact(),
        pdf_triage=make_pdf_triage_summary(),
        reconciliation=make_ingestion_reconciliation_summary(),
        forensic_warnings=(make_forensic_warning(),),
    )
