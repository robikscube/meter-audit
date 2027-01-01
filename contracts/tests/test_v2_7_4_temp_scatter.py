"""Gate 2.7.4 contract tests for additive TempScatterPoint & TempCounterfactualCurvePoint."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from contracts import (
    NOT_AUDIT_READY_BANNER,
    ReviewBoardPayload,
    TempCounterfactualCurvePoint,
    TempScatterPoint,
)
from contracts.tests.factories import make_exploratory_trend_payload, make_review_board_payload


def test_temp_scatter_models_enforce_extra_forbid_and_roundtrip() -> None:
    pt = TempScatterPoint(
        date="2025-01-15",
        temp_c=-16.8,
        pre_kwh=6210.5,
        post_kwh=3180.25,
        cf_kwh=6050.0,
    )
    curve_pt = TempCounterfactualCurvePoint(temp_c=-16.8, cf_kwh=6050.0)
    assert TempScatterPoint.model_validate_json(pt.model_dump_json()) == pt
    assert TempCounterfactualCurvePoint.model_validate_json(curve_pt.model_dump_json()) == curve_pt

    with pytest.raises(ValidationError):
        TempScatterPoint(date="2025-01-15", temp_c=-10.0, unexpected=1.0)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        TempCounterfactualCurvePoint(temp_c=-10.0, cf_kwh=100.0, extra_field="x")  # type: ignore[call-arg]


def test_review_board_payload_backward_compatible_and_fail_closed_for_scatter() -> None:
    base = make_review_board_payload()
    raw = base.model_dump(mode="json")
    raw.pop("temp_scatter_points", None)
    raw.pop("temp_cf_curve", None)
    restored = ReviewBoardPayload.model_validate(raw)
    assert restored.temp_scatter_points == ()
    assert restored.temp_cf_curve == ()

    exp = make_exploratory_trend_payload()
    with pytest.raises(ValidationError, match="cf_kwh must be None"):
        ReviewBoardPayload(
            mode="exploratory",
            site_id=exp.site_id,
            audit_ready=False,
            warning_banner=NOT_AUDIT_READY_BANNER,
            export_certified_report_allowed=False,
            exploratory_trend=exp,
            temp_scatter_points=(
                TempScatterPoint(date="2022-01-01", temp_c=-5.0, pre_kwh=42.0, cf_kwh=50.0),
            ),
        )

    with pytest.raises(ValidationError, match="temp_cf_curve must be empty"):
        ReviewBoardPayload(
            mode="exploratory",
            site_id=exp.site_id,
            audit_ready=False,
            warning_banner=NOT_AUDIT_READY_BANNER,
            export_certified_report_allowed=False,
            exploratory_trend=exp,
            temp_cf_curve=(TempCounterfactualCurvePoint(temp_c=-5.0, cf_kwh=50.0),),
        )
