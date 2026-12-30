"""Unit tests for v2.7.1 additive JurisdictionProfileHint contract and v2.7.0 compatibility."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from contracts import (
    SCHEMA_VERSION,
    CompareRetrofitPeriodsOutput,
    EvaluateFitOutput,
    FetchWeatherOutput,
    JurisdictionProfileHint,
    ProfileMeterFileOutput,
    ToolStatus,
)
from contracts.tests.factories import (
    make_audit_comparison_payload,
    make_baseline_artifact,
    make_goodness_of_fit,
    make_meter_profile,
    make_weather_series,
)


def test_jurisdiction_profile_hint_valid_regions_and_defaults() -> None:
    assert SCHEMA_VERSION == "2.7.0"

    default_hint = JurisdictionProfileHint()
    assert default_hint.country == "UNKNOWN"
    assert default_hint.region is None
    assert default_hint.source == "none"
    assert default_hint.suggested_profiles == ()
    assert default_hint.fallback_profile == "ashrae_14_2023"
    assert default_hint.requires_user_confirmation is True

    on_hint = JurisdictionProfileHint(
        country="CA",
        region="on",
        source="weather_station",
        suggested_profiles=("ieso_epp_v1_2_2", "ieso_xlerate_v3_2"),
    )
    assert on_hint.region == "ON"
    assert JurisdictionProfileHint.model_validate_json(on_hint.model_dump_json()) == on_hint

    ca_us_hint = JurisdictionProfileHint(
        country="US",
        region="CA",
        source="utility_header",
        suggested_profiles=("cpuc_nmec_v2_1",),
        requires_user_confirmation=False,
    )
    assert ca_us_hint.country == "US"
    assert ca_us_hint.region == "CA"
    assert ca_us_hint.requires_user_confirmation is False


@pytest.mark.parametrize(
    "bad_region",
    [
        "M5V 2T6",
        "13210",
        "123 Main St",
        "Ontario",
        "CA-ON",
        "O",
        "12",
        "   ",
    ],
)
def test_jurisdiction_profile_hint_rejects_pii_and_non_iso_region(bad_region: str) -> None:
    with pytest.raises(ValidationError):
        JurisdictionProfileHint(country="CA", region=bad_region, source="user_input")


def test_jurisdiction_profile_hint_forbids_extra_fields_and_invalid_invariants() -> None:
    with pytest.raises(ValidationError):
        JurisdictionProfileHint.model_validate(
            {
                "country": "CA",
                "region": "ON",
                "source": "user_input",
                "postal_code": "M5V 2T6",
            }
        )

    with pytest.raises(ValidationError, match="region must be None"):
        JurisdictionProfileHint(country="UNKNOWN", region="ON", source="none")

    with pytest.raises(ValidationError, match="suggested_profiles must be empty"):
        JurisdictionProfileHint(
            country="UNKNOWN",
            region=None,
            source="none",
            suggested_profiles=("ieso_epp_v1_2_2",),
        )

    with pytest.raises(ValidationError, match="duplicate"):
        JurisdictionProfileHint(
            country="CA",
            region="ON",
            source="user_input",
            suggested_profiles=("ieso_epp_v1_2_2", "ieso_epp_v1_2_2"),
        )


def test_v2_7_0_tool_outputs_remain_backward_compatible_without_hint() -> None:
    profile_out = ProfileMeterFileOutput(status=ToolStatus.OK, profile=make_meter_profile())
    raw_profile = json.loads(profile_out.model_dump_json())
    raw_profile.pop("jurisdiction_hint", None)
    assert ProfileMeterFileOutput.model_validate(raw_profile).jurisdiction_hint is None

    weather_out = FetchWeatherOutput(status=ToolStatus.OK, weather_series=make_weather_series())
    raw_weather = json.loads(weather_out.model_dump_json())
    raw_weather.pop("jurisdiction_hint", None)
    assert FetchWeatherOutput.model_validate(raw_weather).jurisdiction_hint is None

    eval_out = EvaluateFitOutput(status=ToolStatus.OK, fit_result=make_goodness_of_fit())
    raw_eval = json.loads(eval_out.model_dump_json())
    raw_eval.pop("jurisdiction_hint", None)
    assert EvaluateFitOutput.model_validate(raw_eval).jurisdiction_hint is None

    cmp_out = CompareRetrofitPeriodsOutput(
        status=ToolStatus.OK,
        audit_ready=True,
        audit_comparison=make_audit_comparison_payload(),
        baseline_model=make_baseline_artifact(),
    )
    raw_cmp = json.loads(cmp_out.model_dump_json())
    raw_cmp.pop("jurisdiction_hint", None)
    assert CompareRetrofitPeriodsOutput.model_validate(raw_cmp).jurisdiction_hint is None
