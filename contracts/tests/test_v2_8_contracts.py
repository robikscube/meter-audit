"""Gate 2.8 (v2.8.0) contract tests: weather provenance, PII redaction, SEP-1865 metadata."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from contracts import (
    SCHEMA_VERSION,
    ExportReviewArtifactInput,
    ExportReviewArtifactOutput,
    FetchWeatherInput,
    Granularity,
    MeterProfile,
    MeterSeries,
    PiiRedactionSummary,
    ReviewBoardPayload,
    ToolStatus,
    WeatherSeries,
    WeatherSourceTier,
    WeatherStationMetadata,
)
from contracts.tests.factories import (
    make_executive_report,
    make_location_query,
    make_meter_profile,
    make_meter_series,
    make_pii_redaction_summary,
    make_review_board_payload,
    make_weather_series,
)


def test_schema_version_2_8_and_backward_compatibility() -> None:
    assert SCHEMA_VERSION == "2.8.1"

    tiers: tuple[WeatherSourceTier, ...] = (
        "ground_station",
        "ground_station_gap_filled",
        "satellite_fallback",
        "tmy_local",
        "tmy_satellite",
    )
    assert len(tiers) == 5

    for legacy_version in ("1.0.0", "2.0.0", "2.1.0", "2.2.0", "2.5.0", "2.6.0", "2.7.0"):
        raw_meter = json.loads(make_meter_series().model_dump_json())
        raw_meter["schema_version"] = legacy_version
        assert MeterSeries.model_validate(raw_meter).schema_version == legacy_version

        raw_profile = json.loads(make_meter_profile().model_dump_json())
        raw_profile["schema_version"] = legacy_version
        raw_profile.pop("pii_redaction", None)
        restored_profile = MeterProfile.model_validate(raw_profile)
        assert restored_profile.schema_version == legacy_version
        assert restored_profile.pii_redaction is None

        raw_weather = json.loads(make_weather_series().model_dump_json())
        raw_weather["schema_version"] = legacy_version
        for k in (
            "station_id",
            "station_name",
            "latitude",
            "longitude",
            "distance_km",
            "coverage_pct",
            "source_tier",
            "backup_station_ids",
            "compliance_warning",
        ):
            raw_weather.pop(k, None)
        for k in ("station_name", "source_tier", "backup_station_ids", "compliance_warning"):
            raw_weather["station"].pop(k, None)
        restored_weather = WeatherSeries.model_validate(raw_weather)
        assert restored_weather.schema_version == legacy_version
        assert restored_weather.station_id is None
        assert restored_weather.source_tier is None
        assert restored_weather.coverage_pct is None

        raw_board = json.loads(make_review_board_payload().model_dump_json())
        raw_board["schema_version"] = legacy_version
        raw_board.pop("aggregation_level", None)
        raw_board.pop("full_resolution_available", None)
        restored_board = ReviewBoardPayload.model_validate(raw_board)
        assert restored_board.aggregation_level == "raw"
        assert restored_board.full_resolution_available is False

    # Reject unknown schema version and extra fields
    with pytest.raises(ValidationError):
        MeterSeries.model_validate({**make_meter_series().model_dump(), "schema_version": "3.0.0"})
    with pytest.raises(ValidationError):
        WeatherSeries.model_validate({**make_weather_series().model_dump(), "unexpected": True})


def test_weather_series_v2_8_provenance_and_consistency() -> None:
    base = make_weather_series()
    station = WeatherStationMetadata(
        provider="noaa_ghcnh",
        station_id="USW00014771",
        station_name="SYRACUSE HANCOCK INTL AP",
        latitude=43.1112,
        longitude=-76.1063,
        distance_km=8.4,
        source_tier="ground_station_gap_filled",
        backup_station_ids=("USW00014735", "USW00014768"),
        compliance_warning=None,
        attribution="NOAA NCEI GHCNh",
    )
    coverage = 100.0 - base.missing_temperature_pct
    enriched = base.model_copy(
        update={
            "station": station,
            "station_id": "USW00014771",
            "station_name": "SYRACUSE HANCOCK INTL AP",
            "latitude": 43.1112,
            "longitude": -76.1063,
            "distance_km": 8.4,
            "coverage_pct": coverage,
            "source_tier": "ground_station_gap_filled",
            "backup_station_ids": ("USW00014735", "USW00014768"),
            "compliance_warning": None,
        }
    )
    validated = WeatherSeries.model_validate_json(enriched.model_dump_json())
    assert validated.station.provider == "noaa_ghcnh"
    assert validated.source_tier == "ground_station_gap_filled"
    assert validated.backup_station_ids == ("USW00014735", "USW00014768")
    assert validated.coverage_pct == pytest.approx(coverage)

    # Mismatched coverage_pct rejected
    with pytest.raises(ValidationError, match="coverage_pct"):
        WeatherSeries.model_validate({**enriched.model_dump(), "coverage_pct": 50.0})

    # Mismatched station_id rejected
    with pytest.raises(ValidationError, match="station_id"):
        WeatherSeries.model_validate({**enriched.model_dump(), "station_id": "OTHER"})

    # Mismatched latitude rejected
    with pytest.raises(ValidationError, match="latitude"):
        WeatherSeries.model_validate({**enriched.model_dump(), "latitude": 12.34})

    # Mismatched source_tier rejected
    with pytest.raises(ValidationError, match="source_tier"):
        WeatherSeries.model_validate({**enriched.model_dump(), "source_tier": "satellite_fallback"})

    # Mismatched backup_station_ids rejected
    with pytest.raises(ValidationError, match="backup_station_ids"):
        WeatherSeries.model_validate(
            {**enriched.model_dump(), "backup_station_ids": ("OTHER-BACKUP",)}
        )

    # Satellite fallback compliance warning round-trips
    sat_station = station.model_copy(
        update={
            "provider": "nasa_power",
            "source_tier": "satellite_fallback",
            "backup_station_ids": (),
            "compliance_warning": "Program profile ieso_epp_v1_2_2 mandates ground station data.",
        }
    )
    sat_series = base.model_copy(
        update={
            "station": sat_station,
            "source_tier": "satellite_fallback",
            "compliance_warning": "Program profile ieso_epp_v1_2_2 mandates ground station data.",
        }
    )
    assert WeatherSeries.model_validate_json(sat_series.model_dump_json()).source_tier == (
        "satellite_fallback"
    )


def test_pii_redaction_summary_and_meter_profile() -> None:
    summary = make_pii_redaction_summary(applied=True)
    assert PiiRedactionSummary.model_validate_json(summary.model_dump_json()) == summary

    clean = make_pii_redaction_summary(applied=False)
    assert PiiRedactionSummary.model_validate_json(clean.model_dump_json()) == clean

    # Applied=True with 0 redactions is valid for PII-free files
    zero_redacted = PiiRedactionSummary(
        redaction_applied=True,
        total_redactions=0,
        token_counts={},
        token_map_rel_path=None,
    )
    assert zero_redacted.redaction_applied is True

    # Inconsistent redaction_applied=False when total_redactions > 0
    with pytest.raises(ValidationError, match="redaction_applied"):
        PiiRedactionSummary(redaction_applied=False, total_redactions=1)

    # Inconsistent sum(token_counts) vs total_redactions
    with pytest.raises(ValidationError, match="total_redactions"):
        PiiRedactionSummary(
            redaction_applied=True,
            total_redactions=2,
            token_counts={"customer_name": 1},
        )

    # Invalid token_map_rel_path rejected
    with pytest.raises(ValidationError):
        PiiRedactionSummary.model_validate(
            {**summary.model_dump(), "token_map_rel_path": "../secret.json"}
        )

    # Attached to MeterProfile
    prof = make_meter_profile().model_copy(update={"pii_redaction": summary})
    restored = MeterProfile.model_validate_json(prof.model_dump_json())
    assert restored.pii_redaction == summary


def test_review_board_aggregation_and_tool_contracts() -> None:
    board = make_review_board_payload().model_copy(
        update={
            "aggregation_level": "weekly",
            "full_resolution_available": True,
        }
    )
    restored = ReviewBoardPayload.model_validate_json(board.model_dump_json())
    assert restored.aggregation_level == "weekly"
    assert restored.full_resolution_available is True

    with pytest.raises(ValidationError):
        ReviewBoardPayload.model_validate({**board.model_dump(), "aggregation_level": "monthly"})

    fetch_in = FetchWeatherInput(
        location=make_location_query(),
        start_date=make_weather_series().start_date,
        end_date=make_weather_series().end_date,
        granularity=Granularity.HOURLY,
        program_profile="ieso_epp_v1_2_2",
    )
    assert FetchWeatherInput.model_validate_json(fetch_in.model_dump_json()) == fetch_in

    export_in = ExportReviewArtifactInput(
        artifact_id="art-pdf-001",
        site_id="site-syr-01",
        artifact_format="PDF",
        report_payload=make_executive_report(),
    )
    assert ExportReviewArtifactInput.model_validate_json(export_in.model_dump_json()) == export_in

    export_out = ExportReviewArtifactOutput(
        status=ToolStatus.OK,
        output_path="exports/site-syr-01_executive_report.pdf",
        artifact_format="PDF",
        sha256="a" * 64,
        size_bytes=2048,
    )
    assert (
        ExportReviewArtifactOutput.model_validate_json(export_out.model_dump_json()) == export_out
    )

    with pytest.raises(ValidationError, match="output_path"):
        ExportReviewArtifactOutput(status=ToolStatus.OK)
