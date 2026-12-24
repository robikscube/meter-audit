"""Unit tests for deterministic Actual vs. Counterfactual Baseline chart generation."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import matplotlib.pyplot as plt
import pytest

from contracts import EnergyUnit, MonthlyComparisonRow, SavingsResult
from modules.reporting.charts import generate_actual_vs_counterfactual_chart

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def test_generate_png_chart(tmp_path: Path, sample_savings: SavingsResult) -> None:
    out_file = tmp_path / "charts" / "baseline.png"
    artifact = generate_actual_vs_counterfactual_chart(
        sample_savings,
        out_file,
        site_id="site-syr-01",
        image_format="png",
    )

    assert artifact.chart_type == "actual_vs_counterfactual"
    assert artifact.mime_type == "image/png"
    assert artifact.file_path == str(out_file)
    assert out_file.is_file()
    content = out_file.read_bytes()
    assert content.startswith(_PNG_SIGNATURE)
    assert len(content) > 1000
    assert "569.5" in artifact.caption
    assert "18.98%" in artifact.caption


def test_generate_svg_chart(tmp_path: Path, sample_savings: SavingsResult) -> None:
    out_file = tmp_path / "baseline.svg"
    artifact = generate_actual_vs_counterfactual_chart(
        sample_savings,
        out_file,
        site_id="site-syr-01",
        image_format="svg",
    )

    assert artifact.mime_type == "image/svg+xml"
    text = out_file.read_text(encoding="utf-8")
    assert "<svg" in text
    assert "</svg>" in text


def test_single_period_grouped_bar_chart(tmp_path: Path) -> None:
    single = SavingsResult(
        baseline_model_id="model-single",
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2024, 2, 1),
        unit=EnergyUnit.THERMS,
        counterfactual_kwh=420.0,
        actual_kwh=350.0,
        avoided_kwh=70.0,
        savings_pct=16.67,
        uncertainty_pct=3.5,
        statistically_significant=True,
        monthly_comparison=(
            MonthlyComparisonRow(
                period_start=date(2024, 1, 1),
                period_end=date(2024, 2, 1),
                counterfactual_kwh=420.0,
                actual_kwh=350.0,
                avoided_kwh=70.0,
                avg_temperature_c=2.1,
            ),
        ),
    )
    out_file = tmp_path / "single.png"
    artifact = generate_actual_vs_counterfactual_chart(single, out_file)
    assert out_file.read_bytes().startswith(_PNG_SIGNATURE)
    assert "therms" in artifact.caption


def test_twelve_period_chart_and_negative_savings(
    tmp_path: Path,
    negative_savings: SavingsResult,
) -> None:
    # 12-row chart with mixed positive/negative savings and a missing temp value.
    rows = []
    for month in range(1, 13):
        start = date(2024, month, 1)
        end = date(2025, 1, 1) if month == 12 else date(2024, month + 1, 1)
        cf = 1000.0 + month * 10.0
        act = cf - 80.0 if month % 3 != 0 else cf + 40.0
        rows.append(
            MonthlyComparisonRow(
                period_start=start,
                period_end=end,
                counterfactual_kwh=cf,
                actual_kwh=act,
                avoided_kwh=cf - act,
                avg_temperature_c=None if month == 5 else float(month - 2),
            )
        )
    total_cf = sum(r.counterfactual_kwh for r in rows)
    total_act = sum(r.actual_kwh for r in rows)
    twelve = SavingsResult(
        baseline_model_id="model-12m",
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2025, 1, 1),
        unit=EnergyUnit.KWH,
        counterfactual_kwh=total_cf,
        actual_kwh=total_act,
        avoided_kwh=total_cf - total_act,
        savings_pct=round(((total_cf - total_act) / total_cf) * 100.0, 2),
        uncertainty_pct=2.5,
        statistically_significant=True,
        monthly_comparison=tuple(rows),
    )

    twelve_png = tmp_path / "twelve.png"
    neg_png = tmp_path / "negative.png"
    generate_actual_vs_counterfactual_chart(twelve, twelve_png)
    generate_actual_vs_counterfactual_chart(negative_savings, neg_png)

    assert twelve_png.read_bytes().startswith(_PNG_SIGNATURE)
    assert neg_png.read_bytes().startswith(_PNG_SIGNATURE)


def test_chart_generation_does_not_leak_pyplot_figures(
    tmp_path: Path,
    sample_savings: SavingsResult,
) -> None:
    before = set(plt.get_fignums())
    generate_actual_vs_counterfactual_chart(sample_savings, tmp_path / "a.png")
    generate_actual_vs_counterfactual_chart(sample_savings, tmp_path / "b.svg", image_format="svg")
    after = set(plt.get_fignums())
    assert after == before


def test_invalid_dpi_raises(tmp_path: Path, sample_savings: SavingsResult) -> None:
    with pytest.raises(ValueError, match="dpi must be positive"):
        generate_actual_vs_counterfactual_chart(sample_savings, tmp_path / "bad.png", dpi=0)
