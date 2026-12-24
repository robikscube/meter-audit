"""Unit tests for Eval 4 deterministic zero-hallucination number-grounding verifier."""

from __future__ import annotations

from evals.contracts_adapter import GoodnessOfFitData, MonthlyComparisonRow, SavingsData
from evals.grounding import audit_report_grounding


def _sample_outputs() -> tuple[GoodnessOfFitData, SavingsData]:
    fit = GoodnessOfFitData(
        baseline_model_id="mdl_341_1",
        cv_rmse=11.42,
        nmbe=-0.85,
        r_squared=0.91,
        passes_ashrae_g14=True,
    )
    savings = SavingsData(
        baseline_model_id="mdl_341_1",
        counterfactual_kwh=12450.5,
        actual_kwh=2762.75,
        avoided_kwh=9687.75,
        savings_pct=77.81,
        uncertainty_pct=3.12,
        rate_per_kwh=0.14,
        co2_factor=0.386,
        cost_saved=1356.29,
        co2_saved_kg=3739.47,
        monthly_comparison=(
            MonthlyComparisonRow(
                month="2022-09",
                counterfactual_kwh=1200.5,
                actual_kwh=300.25,
                avoided_kwh=900.25,
            ),
        ),
    )
    return fit, savings


def test_grounded_markdown_report_passes_verbatim() -> None:
    fit, savings = _sample_outputs()
    report = """# 1. Executive M&V 2.0 Summary — Unit 341_1

Reporting period: 2022-09-01 to 2023-05-31 (Sep 2022). Evaluated against ASHRAE Guideline 14.

- Counterfactual baseline: 12,450.5 kWh
- Actual usage: 2,762.75 kWh
- Avoided energy: 9,687.75 kWh (77.81% ± 3.12%)
- Estimated savings: $1,356.29 and 3,739.47 kg CO₂
- Model fit: CV(RMSE) = 11.42%, NMBE = -0.85%, R² = 0.91

## 2. Monthly Comparison

| Month | Counterfactual (kWh) | Actual (kWh) | Avoided (kWh) |
| :--- | ---: | ---: | ---: |
| 2022-09 | 1,200.5 | 300.25 | 900.25 |
"""
    audit = audit_report_grounding(report, fit, savings)
    assert audit.passed is True
    assert audit.ungrounded_claims == ()
    assert audit.matched_claims == audit.total_claims
    assert audit.total_claims >= 12


def test_grounded_html_report_passes() -> None:
    fit, savings = _sample_outputs()
    html_report = """<html><body>
<h1>M&amp;V 2.0 Savings Report</h1>
<p>Unit 341_1 saved 9,687.75 kWh (77.81%) between 2022-09-01 and 2023-05-31.</p>
<p>Fit metrics: CV(RMSE): 11.42%, NMBE: -0.85%, R^2: 0.91.</p>
<table><tr><th>Month</th><th>Avoided</th></tr><tr><td>2022-09</td><td>900.25</td></tr></table>
</body></html>"""
    audit = audit_report_grounding(html_report, fit, savings)
    assert audit.passed is True


def test_subtle_rounding_or_hallucinated_claim_fails() -> None:
    fit, savings = _sample_outputs()
    bad_report = (
        "Unit 341_1 achieved 78.0% energy savings, saving 9,687.75 kWh "
        "and $1,400.00 under ASHRAE Guideline 14."
    )
    audit = audit_report_grounding(bad_report, fit, savings)
    assert audit.passed is False
    bad_values = [c.parsed_value for c in audit.ungrounded_claims]
    assert 78.0 in bad_values
    assert 1400.0 in bad_values


def test_table_hallucination_and_nan_fail() -> None:
    fit, savings = _sample_outputs()
    bad_report = """| Month | Counterfactual | Actual | Avoided |
| --- | --- | --- | --- |
| 2022-09 | 1200.5 | 300.25 | 999.99 |

Note: carbon figure was NaN.
"""
    audit = audit_report_grounding(bad_report, fit, savings)
    assert audit.passed is False
    kinds = {c.kind for c in audit.ungrounded_claims}
    assert "table_cell" in kinds
    assert "non_finite" in kinds


def test_mad_threshold_formula_masked_but_energy_claim_still_checked() -> None:
    fit, savings = _sample_outputs()
    clean_report = (
        "| Step | Description | Rows |\n"
        "| --- | --- | --- |\n"
        "| outlier_detection | Flagged via MAD Modified Z-Score (|M_i| > 3.5); preserved. | 2 |\n"
    )
    audit_ok = audit_report_grounding(clean_report, fit, savings, extra_grounded_values=(2.0,))
    assert audit_ok.passed is True
    assert audit_ok.ungrounded_claims == ()

    bad_report = clean_report + "\nEstimated bonus savings: 3.5 kWh (3.5%).\n"
    audit_bad = audit_report_grounding(bad_report, fit, savings, extra_grounded_values=(2.0,))
    assert audit_bad.passed is False
    assert {c.kind for c in audit_bad.ungrounded_claims} == {"energy", "percent"}
