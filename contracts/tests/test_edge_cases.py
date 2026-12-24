"""Edge-case and invariant rejection tests for frozen contracts."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from contracts import (
    AshraeG14Thresholds,
    CalculateSavingsInput,
    CalculateSavingsOutput,
    EvaluateFitInput,
    EvaluateFitOutput,
    ExecutiveReportPayload,
    FitBaselineInput,
    GoodnessOfFitResult,
    Granularity,
    GroundedMetricClaim,
    LocationQuery,
    MeterPoint,
    ModelType,
    ProfileMeterFileOutput,
    ToolStatus,
    WeatherPoint,
)
from contracts.tests.factories import (
    make_baseline_artifact,
    make_executive_report,
    make_goodness_of_fit,
    make_meter_profile,
    make_meter_series,
    make_savings_result,
    make_weather_series,
)


def test_extra_fields_forbidden() -> None:
    with pytest.raises(ValidationError):
        LocationQuery(latitude=43.0, longitude=-76.0, unexpected="nope")  # type: ignore[call-arg]


def test_models_are_frozen() -> None:
    loc = LocationQuery(latitude=43.0, longitude=-76.0)
    with pytest.raises(ValidationError):
        loc.latitude = 40.0  # type: ignore[misc]


@pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), float("-inf"), True, "12.5"])
def test_finite_float_rejects_nan_inf_bool_str(bad_value: object) -> None:
    with pytest.raises(ValidationError):
        MeterPoint(timestamp=datetime(2024, 1, 1, tzinfo=UTC), value=bad_value)


def test_naive_timestamp_rejected() -> None:
    with pytest.raises(ValidationError, match="timezone-aware"):
        MeterPoint(timestamp=datetime(2024, 1, 1, 12, 0), value=100.0)


def test_unsorted_or_duplicate_meter_timestamps_rejected() -> None:
    series = make_meter_series()
    duplicate_points = (series.points[0], series.points[0])
    with pytest.raises(ValidationError, match="strictly increasing"):
        type(series).model_validate({**series.model_dump(), "points": duplicate_points})

    reversed_points = (series.points[1], series.points[0])
    with pytest.raises(ValidationError, match="strictly increasing"):
        type(series).model_validate({**series.model_dump(), "points": reversed_points})


def test_inverted_dates_rejected() -> None:
    payload = make_meter_profile().model_dump()
    payload["date_end"] = date(2023, 12, 31)
    with pytest.raises(ValidationError, match="date_end"):
        type(make_meter_profile()).model_validate(payload)


def test_nasa_power_fill_sentinel_rejected() -> None:
    with pytest.raises(ValidationError):
        WeatherPoint(timestamp=datetime(2024, 1, 1, tzinfo=UTC), temperature_c=-999.0)


def test_weather_missing_count_mismatch_rejected() -> None:
    weather = make_weather_series(include_missing=True)
    payload = weather.model_dump()
    payload["missing_temperature_count"] = 0
    with pytest.raises(ValidationError, match="missing_temperature_count"):
        type(weather).model_validate(payload)


def test_location_query_validation() -> None:
    with pytest.raises(ValidationError, match="postal_code"):
        LocationQuery()
    with pytest.raises(ValidationError, match="both be provided"):
        LocationQuery(latitude=43.0)
    with pytest.raises(ValidationError, match="both be provided"):
        LocationQuery(longitude=-76.0)
    assert LocationQuery(postal_code="13210", country_code="us").country_code == "US"


def test_model_type_granularity_mismatch_rejected() -> None:
    with pytest.raises(ValidationError, match="requires granularity"):
        make_baseline_artifact(
            model_type=ModelType.CALTRACK_DAILY,
            granularity=Granularity.MONTHLY,
        )

    with pytest.raises(ValidationError, match="requires granularity"):
        FitBaselineInput(
            meter_series=make_meter_series(granularity=Granularity.MONTHLY),
            weather_series=make_weather_series(granularity=Granularity.MONTHLY),
            baseline_start=date(2024, 1, 1),
            baseline_end=date(2024, 3, 1),
            model_type=ModelType.CALTRACK_DAILY,
        )


def test_goodness_of_fit_consistency_enforced() -> None:
    with pytest.raises(ValidationError, match="passes_ashrae_g14"):
        GoodnessOfFitResult(
            baseline_model_id="model-001",
            granularity=Granularity.MONTHLY,
            cv_rmse=22.0,
            nmbe=1.0,
            r_squared=0.7,
            n_observations=12,
            thresholds=AshraeG14Thresholds.for_granularity(Granularity.MONTHLY),
            passes_ashrae_g14=True,
        )


def test_savings_math_consistency_enforced() -> None:
    base = make_savings_result().model_dump()

    bad_avoided = {**base, "avoided_kwh": 999.0}
    with pytest.raises(ValidationError, match="avoided_kwh"):
        type(make_savings_result()).model_validate(bad_avoided)

    bad_cost = {**base, "cost_saved": 10.0}
    with pytest.raises(ValidationError, match="cost_saved"):
        type(make_savings_result()).model_validate(bad_cost)

    missing_rate = {**base, "rate_per_kwh": None}
    with pytest.raises(ValidationError, match="rate_per_kwh"):
        type(make_savings_result()).model_validate(missing_rate)

    bad_co2 = {**base, "co2_saved_kg": 1.0}
    with pytest.raises(ValidationError, match="co2_saved_kg"):
        type(make_savings_result()).model_validate(bad_co2)


def test_executive_report_grounding_and_model_id_checks() -> None:
    report = make_executive_report()
    bad_claim = GroundedMetricClaim(
        claim_id="claim-bad",
        source_tool="calculate_savings",
        source_field="avoided_kwh",
        expected_value=569.5,
        rendered_text="600 kWh",
        verified=False,
    )
    payload = report.model_dump()
    payload["grounded_claims"] = (bad_claim.model_dump(),)
    payload["grounding_passed"] = True
    with pytest.raises(ValidationError, match="grounding_passed"):
        ExecutiveReportPayload.model_validate(payload)

    mismatched = report.model_dump()
    mismatched["goodness_of_fit"] = make_goodness_of_fit(baseline_model_id="other-id").model_dump()
    with pytest.raises(ValidationError, match="baseline_model_id"):
        ExecutiveReportPayload.model_validate(mismatched)


def test_tool_envelope_invariants() -> None:
    with pytest.raises(ValidationError, match="profile must be populated"):
        ProfileMeterFileOutput(status=ToolStatus.OK)

    with pytest.raises(ValidationError, match="error_message must be None"):
        EvaluateFitOutput(
            status=ToolStatus.OK,
            fit_result=make_goodness_of_fit(),
            error_message="unexpected",
        )

    with pytest.raises(ValidationError, match="error_message is required"):
        CalculateSavingsOutput(status=ToolStatus.ERROR)

    with pytest.raises(ValidationError, match="baseline_model_id"):
        EvaluateFitInput(
            baseline_model_id="model-A",
            baseline_model=make_baseline_artifact(baseline_model_id="model-B"),
        )

    with pytest.raises(ValidationError, match="must match"):
        CalculateSavingsInput(
            baseline_model_id="model-001",
            post_meter_series=make_meter_series(granularity=Granularity.MONTHLY),
            post_weather_series=make_weather_series(granularity=Granularity.DAILY),
        )
