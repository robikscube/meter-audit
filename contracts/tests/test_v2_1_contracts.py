"""Gate 2.1 (v2.1.0) contract unit tests, rejection checks, and backward compatibility."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from contracts import (
    MODEL_TYPE_GRANULARITY,
    SCHEMA_VERSION,
    AshraeG14Thresholds,
    AuditEvidenceFileHash,
    AuditEvidenceManifest,
    BuildAuditEvidenceBundleOutput,
    CalculateDualFuelSavingsOutput,
    CalculateSavingsInput,
    ComplianceChecklistItem,
    DateGap,
    DualFuelAccountResult,
    EnergyUnit,
    ExecutiveReportPayload,
    ExploratoryDataPoint,
    ExploratoryTrendPayload,
    ExportRetscreenHandoffOutput,
    FuelType,
    Granularity,
    GridEmissionFactor,
    GroundedMetricClaim,
    ManualNraEntry,
    MeterPoint,
    MeterProfile,
    MeterSeries,
    ModelType,
    ProfileMeterFileInput,
    SavingsResult,
    TariffSchedule,
    ToolStatus,
    TouPeriodRate,
    WeatherSeries,
    ZeroDropoutSpan,
)
from contracts.tests.factories import (
    make_audit_evidence_manifest,
    make_compliance_checklist_item,
    make_dual_fuel_account_result,
    make_executive_report,
    make_exploratory_trend_payload,
    make_manual_nra_entry,
    make_meter_profile,
    make_meter_series,
    make_report_branding_config,
    make_savings_result,
    make_slope_break_diagnostic,
    make_weather_series,
    make_zero_dropout_span,
)


def test_schema_version_2_1_and_hourly_enums() -> None:
    assert SCHEMA_VERSION == "2.5.0"
    assert Granularity.HOURLY.value == "hourly"
    assert ModelType.HOURLY_NON_SOLAR.value == "hourly_non_solar"
    assert MODEL_TYPE_GRANULARITY[ModelType.HOURLY_NON_SOLAR] == Granularity.HOURLY

    hourly_g14 = AshraeG14Thresholds.for_granularity(Granularity.HOURLY)
    assert hourly_g14.max_cv_rmse == 30.0
    assert hourly_g14.max_abs_nmbe == 10.0

    with pytest.raises(ValidationError):
        MeterSeries.model_validate({**make_meter_series().model_dump(), "schema_version": "3.0.0"})


def test_v1_and_v2_payloads_remain_backward_compatible() -> None:
    for legacy_version in ("1.0.0", "2.0.0"):
        raw_meter = json.loads(make_meter_series().model_dump_json())
        raw_meter["schema_version"] = legacy_version
        for key in ("meter_scope", "source_unit", "hhv_factor_kwh_per_unit", "hhv_region"):
            raw_meter.pop(key, None)
        for pt in raw_meter["points"]:
            pt.pop("peak_kw", None)
            pt.pop("peak_kva", None)
        restored_meter = MeterSeries.model_validate(raw_meter)
        assert restored_meter.schema_version == legacy_version
        assert restored_meter.meter_scope == "whole_building"

        raw_weather = json.loads(make_weather_series().model_dump_json())
        raw_weather["schema_version"] = legacy_version
        raw_weather.pop("timezone", None)
        raw_weather.pop("expected_interval_count", None)
        restored_weather = WeatherSeries.model_validate(raw_weather)
        assert restored_weather.schema_version == legacy_version
        assert restored_weather.timezone == "UTC"

        raw_savings = json.loads(make_savings_result().model_dump_json())
        raw_savings["schema_version"] = legacy_version
        for key in (
            "currency",
            "carbon_levy_saved",
            "demand_billing_unit",
            "slope_break_diagnostic",
            "manual_nra_entries",
        ):
            raw_savings.pop(key, None)
        restored_savings = SavingsResult.model_validate(raw_savings)
        assert restored_savings.schema_version == legacy_version
        assert restored_savings.manual_nra_entries == ()

        raw_report = json.loads(make_executive_report().model_dump_json())
        raw_report["schema_version"] = legacy_version
        for key in (
            "locale",
            "branding",
            "dual_fuel_summary",
            "manual_nra_entries",
            "slope_break_diagnostic",
            "compliance_checklist",
        ):
            raw_report.pop(key, None)
        restored_report = ExecutiveReportPayload.model_validate(raw_report)
        assert restored_report.schema_version == legacy_version
        assert restored_report.locale == "en"


def test_meter_peak_demand_hhv_and_zero_dropout_models() -> None:
    pt = MeterPoint(
        timestamp=datetime(2024, 1, 1, tzinfo=UTC),
        value=1200.0,
        peak_kw=45.5,
        peak_kva=50.2,
    )
    assert pt.peak_kw == 45.5
    assert pt.peak_kva == 50.2
    with pytest.raises(ValidationError):
        MeterPoint(timestamp=datetime(2024, 1, 1, tzinfo=UTC), value=10.0, peak_kw=-1.0)
    with pytest.raises(ValidationError):
        MeterPoint(timestamp=datetime(2024, 1, 1, tzinfo=UTC), value=10.0, peak_kva=-1.0)

    span = make_zero_dropout_span()
    assert ZeroDropoutSpan.model_validate_json(span.model_dump_json()) == span
    with pytest.raises(ValidationError, match="span_end"):
        ZeroDropoutSpan(
            span_start=date(2022, 6, 1),
            span_end=date(2022, 5, 1),
            zero_days=1,
            classification="suspected_meter_dropout",
            converted_to_null=True,
            evidence="Inverted dates.",
        )
    with pytest.raises(ValidationError, match="zero_days"):
        ZeroDropoutSpan(
            span_start=date(2022, 5, 1),
            span_end=date(2022, 5, 5),
            zero_days=6,
            classification="valid_seasonal_zero",
            converted_to_null=False,
            evidence="Exceeds calendar span.",
        )

    gap = DateGap(
        gap_start=date(2022, 4, 6),
        gap_end=date(2022, 6, 1),
        missing_days=57,
        reason="meter_dropout_zero_filled",
    )
    assert gap.reason == "meter_dropout_zero_filled"
    with pytest.raises(ValidationError):
        DateGap(
            gap_start=date(2022, 4, 6),
            gap_end=date(2022, 4, 8),
            missing_days=3,
            reason="unknown_reason",
        )

    profile = make_meter_profile().model_copy(
        update={
            "peak_kw_column": "Peak kW",
            "peak_kva_column": "Peak kVA",
            "detected_peak_kw": 48.0,
            "detected_peak_kva": 53.3,
            "meter_scope": "submeter",
            "zero_dropout_spans": (span,),
        }
    )
    assert MeterProfile.model_validate_json(profile.model_dump_json()) == profile

    series = make_meter_series().model_copy(
        update={
            "meter_scope": "submeter",
            "source_unit": EnergyUnit.M3,
            "hhv_factor_kwh_per_unit": 10.69,
            "hhv_region": "CA-ON",
        }
    )
    assert MeterSeries.model_validate_json(series.model_dump_json()) == series
    with pytest.raises(ValidationError):
        MeterSeries.model_validate({**series.model_dump(), "hhv_factor_kwh_per_unit": 0.0})


def test_weather_tariffs_and_emission_factor_v2_1_fields() -> None:
    weather = make_weather_series().model_copy(
        update={"timezone": "America/Toronto", "expected_interval_count": 2}
    )
    assert WeatherSeries.model_validate_json(weather.model_dump_json()) == weather

    tariff = TariffSchedule(
        tariff_id="on-class-b-kva",
        name="Ontario Class B Sample",
        currency="CAD",
        province_or_state="ON",
        country_code="CA",
        rate_class="GS>50kW",
        source="canadian_provincial_template",
        demand_unit="kva",
        flat_demand_rate_per_kva=9.5,
        carbon_levy_per_unit=0.05,
        carbon_levy_unit=EnergyUnit.M3,
        power_factor_default=0.90,
        tou_periods=(
            TouPeriodRate(
                period_name="on_peak",
                rate_per_kwh=0.18,
                demand_rate_per_kva=4.0,
            ),
        ),
    )
    assert TariffSchedule.model_validate_json(tariff.model_dump_json()) == tariff
    with pytest.raises(ValidationError):
        TariffSchedule.model_validate({**tariff.model_dump(), "power_factor_default": 1.2})

    ef_marginal = GridEmissionFactor(
        source="eccc_nir",
        edition="NIR2024",
        region_code="CA-ON",
        country_code="CA",
        effective_year=2024,
        kg_co2e_per_kwh=0.120,
        factor_basis="marginal",
        attribution="ECCC NIR2024 marginal factor",
    )
    assert GridEmissionFactor.model_validate_json(ef_marginal.model_dump_json()) == ef_marginal
    with pytest.raises(ValidationError):
        GridEmissionFactor.model_validate({**ef_marginal.model_dump(), "factor_basis": "peak"})


def test_slope_break_nra_savings_carbon_levy_and_dual_fuel() -> None:
    slope = make_slope_break_diagnostic()
    nra = make_manual_nra_entry()
    with pytest.raises(ValidationError, match="end_date"):
        ManualNraEntry(
            entry_id="nra-bad",
            event_date=date(2024, 5, 10),
            end_date=date(2024, 5, 1),
            category="other",
            description="Inverted NRA dates.",
        )

    base = make_savings_result().model_dump()
    levy_savings = SavingsResult.model_validate(
        {
            **base,
            "tariff_id": "qc-rate-g",
            "rate_per_kwh": None,
            "currency": "CAD",
            "demand_billing_unit": "kva",
            "energy_cost_saved": 60.0,
            "demand_cost_saved": 25.0,
            "carbon_levy_saved": 10.0,
            "cost_saved": 95.0,
            "slope_break_diagnostic": slope.model_dump(),
            "manual_nra_entries": (nra.model_dump(),),
        }
    )
    assert SavingsResult.model_validate_json(levy_savings.model_dump_json()) == levy_savings

    with pytest.raises(ValidationError, match="carbon_levy_saved"):
        SavingsResult.model_validate({**levy_savings.model_dump(), "cost_saved": 85.0})

    dual = make_dual_fuel_account_result()
    assert DualFuelAccountResult.model_validate_json(dual.model_dump_json()) == dual
    with pytest.raises(ValidationError, match="net_counterfactual_kwh"):
        DualFuelAccountResult.model_validate({**dual.model_dump(), "net_counterfactual_kwh": 1.0})
    with pytest.raises(ValidationError, match="net_actual_kwh"):
        DualFuelAccountResult.model_validate({**dual.model_dump(), "net_actual_kwh": 1.0})
    with pytest.raises(ValidationError, match="net_avoided_kwh"):
        DualFuelAccountResult.model_validate({**dual.model_dump(), "net_avoided_kwh": 1.0})
    with pytest.raises(ValidationError, match="net_cost_saved"):
        DualFuelAccountResult.model_validate({**dual.model_dump(), "net_cost_saved": 1.0})
    with pytest.raises(ValidationError, match="net_co2_saved_kg"):
        DualFuelAccountResult.model_validate({**dual.model_dump(), "net_co2_saved_kg": 1.0})
    with pytest.raises(ValidationError, match="cost_saved must be"):
        DualFuelAccountResult.model_validate(
            {
                **dual.model_dump(),
                "gas_savings": {**dual.gas_savings.model_dump(), "cost_saved": None},
            }
        )
    with pytest.raises(ValidationError, match="co2_saved_kg must be"):
        DualFuelAccountResult.model_validate(
            {
                **dual.model_dump(),
                "electricity_savings": {
                    **dual.electricity_savings.model_dump(),
                    "co2_saved_kg": None,
                },
            }
        )


def test_reporting_manifest_sha256_and_exploratory_zero_dropout() -> None:
    manifest = make_audit_evidence_manifest()
    assert AuditEvidenceManifest.model_validate_json(manifest.model_dump_json()) == manifest

    for bad_hex in ("A" * 64, "a" * 63, "g" * 64):
        with pytest.raises(ValidationError, match="SHA-256"):
            AuditEvidenceFileHash(
                artifact_role="raw_meter",
                relative_path="meter.csv",
                sha256=bad_hex,
                size_bytes=128,
            )
    with pytest.raises(ValidationError):
        AuditEvidenceManifest.model_validate({**manifest.model_dump(), "entries": ()})

    claim = GroundedMetricClaim(
        claim_id="df-001",
        source_tool="calculate_dual_fuel_savings",
        source_field="net_avoided_kwh",
        expected_value=4600.0,
        rendered_text="4,600 kWh",
        verified=True,
    )
    assert claim.source_tool == "calculate_dual_fuel_savings"

    exploratory = make_exploratory_trend_payload().model_copy(
        update={
            "raw_points": (
                ExploratoryDataPoint(
                    timestamp=datetime(2022, 4, 6, tzinfo=UTC),
                    observed_value=0.0,
                    temperature_c=4.2,
                    zero_classification="meter_dropout_zero_filled",
                ),
            ),
            "zero_dropout_spans": (make_zero_dropout_span(),),
        }
    )
    assert ExploratoryTrendPayload.model_validate_json(exploratory.model_dump_json()) == exploratory

    report = make_executive_report().model_copy(
        update={
            "locale": "fr",
            "branding": make_report_branding_config(),
            "dual_fuel_summary": make_dual_fuel_account_result(),
            "manual_nra_entries": (make_manual_nra_entry(),),
            "slope_break_diagnostic": make_slope_break_diagnostic(),
            "compliance_checklist": (make_compliance_checklist_item(),),
        }
    )
    assert ExecutiveReportPayload.model_validate_json(report.model_dump_json()) == report
    assert ComplianceChecklistItem.model_validate(make_compliance_checklist_item().model_dump())


def test_tool_contracts_v2_1_validation() -> None:
    inline = ProfileMeterFileInput(
        inline_content_base64="ZGF0ZSxrd2gKMjAyNC0wMS0wMSwxMDAK",
        filename="meter.csv",
        fuel_type=FuelType.NATURAL_GAS,
        meter_scope="submeter",
        country_code="CA",
        region_code="CA-ON",
        weather_series=make_weather_series(),
        companion_value_columns=("overall_kwh", "refrigerator_kwh"),
    )
    assert ProfileMeterFileInput.model_validate_json(inline.model_dump_json()) == inline

    with pytest.raises(ValidationError, match="either file_path"):
        ProfileMeterFileInput()
    with pytest.raises(ValidationError, match="not both"):
        ProfileMeterFileInput(
            file_path="data/meter.csv",
            inline_content_base64="ZGF0YQ==",
            filename="meter.csv",
        )
    with pytest.raises(ValidationError, match="not both"):
        ProfileMeterFileInput(file_path="data/meter.csv", filename="meter.csv")
    with pytest.raises(ValidationError, match="both inline_content_base64 and filename"):
        ProfileMeterFileInput(inline_content_base64="ZGF0YQ==")
    with pytest.raises(ValidationError, match="both inline_content_base64 and filename"):
        ProfileMeterFileInput(filename="meter.csv")

    calc_in = CalculateSavingsInput(
        baseline_model_id="model-001",
        post_meter_series=make_meter_series(),
        post_weather_series=make_weather_series(),
        baseline_peak_kva=62.5,
        reporting_peak_kva=54.0,
        emission_factor_basis="marginal",
        manual_nra_entries=(make_manual_nra_entry(),),
        check_cold_climate_slope_break=True,
    )
    assert CalculateSavingsInput.model_validate_json(calc_in.model_dump_json()) == calc_in

    with pytest.raises(ValidationError, match="dual_fuel_result"):
        CalculateDualFuelSavingsOutput(status=ToolStatus.OK)
    with pytest.raises(ValidationError, match="output_path"):
        ExportRetscreenHandoffOutput(status=ToolStatus.OK)
    with pytest.raises(ValidationError, match="manifest"):
        BuildAuditEvidenceBundleOutput(status=ToolStatus.OK)
