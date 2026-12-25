"""V2 contract tests: backwards compatibility, diagnostics, exploratory trend, NRE, tariffs."""

from __future__ import annotations

import json
from datetime import date

import pytest
from pydantic import ValidationError

from contracts import (
    SCHEMA_VERSION,
    CalculateSavingsInput,
    ChartArtifact,
    DataSufficiencyReport,
    DataSufficiencyStatus,
    DateGap,
    DetectNreInput,
    DetectNreOutput,
    ExploratoryTrendPayload,
    Granularity,
    GridEmissionFactor,
    NreChangePoint,
    NreDetectionResult,
    SavingsResult,
    TariffSchedule,
    ToolStatus,
    TouPeriodRate,
    WeatherStationMetadata,
)
from contracts.tests.factories import (
    make_baseline_artifact,
    make_date_gap,
    make_executive_report,
    make_exploratory_trend_payload,
    make_goodness_of_fit,
    make_grid_emission_factor,
    make_insufficient_sufficiency,
    make_meter_profile,
    make_meter_series,
    make_nre_detection_result,
    make_savings_result,
    make_tariff_schedule,
    make_weather_series,
)


def test_schema_version_bumped_to_v2() -> None:
    assert SCHEMA_VERSION == "2.1.0"
    assert make_meter_series().schema_version == "2.1.0"


def test_v1_payloads_remain_valid_without_v2_fields() -> None:
    """Ensure raw schema_version='1.0.0' JSON payloads deserialize cleanly."""
    v1_meter = json.loads(make_meter_series().model_dump_json())
    v1_meter["schema_version"] = "1.0.0"
    restored_meter = type(make_meter_series()).model_validate(v1_meter)
    assert restored_meter.schema_version == "1.0.0"

    v1_weather = json.loads(make_weather_series().model_dump_json())
    v1_weather["schema_version"] = "1.0.0"
    v1_weather.pop("is_tmy", None)
    v1_weather["station"].pop("fallback_reason", None)
    restored_weather = type(make_weather_series()).model_validate(v1_weather)
    assert restored_weather.schema_version == "1.0.0"
    assert restored_weather.is_tmy is False

    v1_suff = {
        "status": "fail",
        "passed": False,
        "min_required_days": 329,
        "observed_days": 293,
        "missing_interval_count": 72,
        "missing_interval_pct": 19.73,
        "reasons": ["Insufficient baseline span."],
    }
    restored_suff = DataSufficiencyReport.model_validate(v1_suff)
    assert restored_suff.missing_calendar_months == ()
    assert restored_suff.date_gaps == ()
    assert restored_suff.remediation_guidance is None

    v1_savings = json.loads(make_savings_result().model_dump_json())
    v1_savings["schema_version"] = "1.0.0"
    for field in (
        "energy_cost_saved",
        "demand_cost_saved",
        "tariff_id",
        "emission_factor_metadata",
    ):
        v1_savings.pop(field, None)
    restored_savings = SavingsResult.model_validate(v1_savings)
    assert restored_savings.schema_version == "1.0.0"

    v1_report = json.loads(make_executive_report().model_dump_json())
    v1_report["schema_version"] = "1.0.0"
    restored_report = type(make_executive_report()).model_validate(v1_report)
    assert restored_report.schema_version == "1.0.0"


def test_date_gap_and_sufficiency_diagnostics() -> None:
    report = make_insufficient_sufficiency()
    assert DataSufficiencyReport.model_validate_json(report.model_dump_json()) == report
    assert report.missing_calendar_months == ("2022-06", "2022-07")

    with pytest.raises(ValidationError, match="gap_end"):
        DateGap(gap_start=date(2022, 7, 1), gap_end=date(2022, 6, 1), missing_days=1)

    with pytest.raises(ValidationError, match="missing_days"):
        DateGap(gap_start=date(2022, 6, 1), gap_end=date(2022, 6, 5), missing_days=10)

    for bad_month in ("2022-00", "2022-13", "22-06", "2022/06", "1899-01"):
        with pytest.raises(ValidationError):
            DataSufficiencyReport(
                status=DataSufficiencyStatus.FAIL,
                passed=False,
                min_required_days=329,
                observed_days=200,
                missing_interval_count=100,
                missing_interval_pct=33.3,
                reasons=("Missing months.",),
                missing_calendar_months=(bad_month,),
            )

    with pytest.raises(ValidationError, match="strictly sorted and unique"):
        DataSufficiencyReport(
            status=DataSufficiencyStatus.FAIL,
            passed=False,
            min_required_days=329,
            observed_days=200,
            missing_interval_count=100,
            missing_interval_pct=33.3,
            reasons=("Unsorted months.",),
            missing_calendar_months=("2022-07", "2022-06"),
        )

    gap_a = make_date_gap()
    gap_overlap = DateGap(gap_start=date(2022, 7, 31), gap_end=date(2022, 8, 10), missing_days=11)
    with pytest.raises(ValidationError, match="non-overlapping"):
        DataSufficiencyReport(
            status=DataSufficiencyStatus.FAIL,
            passed=False,
            min_required_days=329,
            observed_days=200,
            missing_interval_count=100,
            missing_interval_pct=33.3,
            reasons=("Overlapping gaps.",),
            date_gaps=(gap_a, gap_overlap),
        )


def test_exploratory_trend_payload_isolation_and_guardrails() -> None:
    payload = make_exploratory_trend_payload()
    assert ExploratoryTrendPayload.model_validate_json(payload.model_dump_json()) == payload
    assert payload.audit_status == "NOT_AUDIT_READY"
    assert payload.warning_banner == "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA"
    assert payload.export_certified_report_allowed is False

    # Passing profile must be rejected
    with pytest.raises(ValidationError, match="passed is False"):
        ExploratoryTrendPayload.model_validate(
            {**payload.model_dump(), "meter_profile": make_meter_profile().model_dump()}
        )

    # All savings / counterfactual / audit fields must be structurally forbidden
    for forbidden_field in (
        "counterfactual_kwh",
        "avoided_kwh",
        "savings_pct",
        "cost_saved",
        "co2_saved_kg",
        "savings",
        "goodness_of_fit",
    ):
        with pytest.raises(ValidationError):
            ExploratoryTrendPayload.model_validate({**payload.model_dump(), forbidden_field: 123.0})

    # Tampering with fixed NOT_AUDIT_READY banners / export gate must fail
    with pytest.raises(ValidationError):
        ExploratoryTrendPayload.model_validate(
            {**payload.model_dump(), "audit_status": "CERTIFIED"}
        )
    with pytest.raises(ValidationError):
        ExploratoryTrendPayload.model_validate(
            {**payload.model_dump(), "export_certified_report_allowed": True}
        )
    with pytest.raises(ValidationError, match="exploratory_raw_trend"):
        ExploratoryTrendPayload.model_validate(
            {
                **payload.model_dump(),
                "chart": ChartArtifact(
                    chart_type="actual_vs_counterfactual",
                    file_path="reports/bad.png",
                    mime_type="image/png",
                    caption="Wrong chart type.",
                ).model_dump(),
            }
        )


def test_nre_detection_schemas_and_invariants() -> None:
    nre = make_nre_detection_result(with_change_point=True)
    assert NreDetectionResult.model_validate_json(nre.model_dump_json()) == nre

    clean = make_nre_detection_result(with_change_point=False)
    assert clean.nre_detected is False
    assert NreDetectionResult.model_validate_json(clean.model_dump_json()) == clean

    with pytest.raises(ValidationError, match="mean_shift"):
        NreChangePoint(
            index=50,
            change_date=date(2024, 3, 1),
            segment_start=date(2024, 3, 1),
            segment_end=date(2024, 6, 1),
            pre_mean_residual=0.0,
            post_mean_residual=10.0,
            mean_shift=5.0,
            z_score=2.0,
            severity="moderate",
            explanation="Bad shift math.",
        )

    with pytest.raises(ValidationError, match="nre_detected"):
        NreDetectionResult.model_validate({**clean.model_dump(), "nre_detected": True})

    cp1 = nre.change_points[0]
    cp2 = NreChangePoint(
        index=cp1.index,
        change_date=date(2024, 6, 1),
        segment_start=date(2024, 6, 1),
        segment_end=date(2024, 12, 31),
        pre_mean_residual=34.8,
        post_mean_residual=20.0,
        mean_shift=-14.8,
        z_score=-2.1,
        severity="moderate",
        explanation="Duplicate index.",
    )
    with pytest.raises(ValidationError, match="strictly increasing index"):
        NreDetectionResult.model_validate({**nre.model_dump(), "change_points": (cp1, cp2)})

    tmy_weather = make_weather_series(granularity=Granularity.DAILY).model_copy(
        update={"is_tmy": True}
    )
    with pytest.raises(ValidationError, match="TMY weather"):
        DetectNreInput(
            baseline_model_id="model-001",
            post_meter_series=make_meter_series(granularity=Granularity.DAILY),
            post_weather_series=tmy_weather,
        )

    out = DetectNreOutput(status=ToolStatus.OK, nre_result=nre)
    assert DetectNreOutput.model_validate_json(out.model_dump_json()) == out


def test_tariff_emission_weather_and_savings_v2_fields() -> None:
    tariff = make_tariff_schedule()
    assert TariffSchedule.model_validate_json(tariff.model_dump_json()) == tariff

    ef = make_grid_emission_factor()
    assert GridEmissionFactor.model_validate_json(ef.model_dump_json()) == ef

    with pytest.raises(ValidationError, match="urdb_label"):
        TariffSchedule.model_validate({**tariff.model_dump(), "source": "openei_urdb"})

    with pytest.raises(ValidationError, match="sum to 1.0"):
        TariffSchedule(
            tariff_id="bad-weights",
            name="Bad Weights",
            tou_periods=(
                TouPeriodRate(period_name="off_peak", rate_per_kwh=0.1, energy_share_weight=0.5),
                TouPeriodRate(period_name="on_peak", rate_per_kwh=0.2, energy_share_weight=0.3),
            ),
        )

    with pytest.raises(ValidationError, match="between 0 and 23"):
        TouPeriodRate(period_name="on_peak", rate_per_kwh=0.2, weekday_hours=(24,))

    with pytest.raises(ValidationError, match="between 1 and 12"):
        TouPeriodRate(period_name="off_peak", rate_per_kwh=0.1, months=(13,))

    # V2 weather providers and fallback metadata
    meta = WeatherStationMetadata(
        provider="eccc_geomet",
        station_id="6158350",
        latitude=43.6777,
        longitude=-79.6248,
        elevation_m=173.4,
        distance_km=12.4,
        attribution="Environment and Climate Change Canada GeoMet",
        fallback_reason="Primary station missing 14.2% of daily observations.",
    )
    assert meta.provider == "eccc_geomet"

    # CalculateSavingsInput rejects TMY reporting weather
    tmy_weather = make_weather_series().model_copy(update={"is_tmy": True})
    with pytest.raises(ValidationError, match="TMY weather"):
        CalculateSavingsInput(
            baseline_model_id="model-001",
            post_meter_series=make_meter_series(),
            post_weather_series=tmy_weather,
            baseline_model=make_baseline_artifact(),
            tariff_schedule=tariff,
            emission_region_code="CA-ON",
        )

    # V2 SavingsResult with tariff breakdown & emission metadata
    base_sav = make_savings_result().model_dump()
    v2_sav = SavingsResult.model_validate(
        {
            **base_sav,
            "tariff_id": tariff.tariff_id,
            "rate_per_kwh": None,
            "energy_cost_saved": 70.0,
            "demand_cost_saved": 25.0,
            "cost_saved": 95.0,
            "co2_factor_kg_per_kwh": ef.kg_co2e_per_kwh,
            "co2_saved_kg": 569.5 * ef.kg_co2e_per_kwh,
            "emission_factor_metadata": ef.model_dump(),
        }
    )
    assert SavingsResult.model_validate_json(v2_sav.model_dump_json()) == v2_sav

    with pytest.raises(ValidationError, match="energy_cost_saved"):
        SavingsResult.model_validate({**v2_sav.model_dump(), "cost_saved": 120.0})

    with pytest.raises(ValidationError, match="emission_factor_metadata"):
        SavingsResult.model_validate({**v2_sav.model_dump(), "co2_factor_kg_per_kwh": 0.40})

    # Sanity-check ExecutiveReportPayload still validates with V2+ schemas
    assert make_goodness_of_fit().schema_version == "2.1.0"
