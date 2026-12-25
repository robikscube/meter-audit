"""End-to-end harness tests using deterministic test doubles implementing MV2PipelineAdapter."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from evals.contracts_adapter import (
    BaselineModelData,
    ExecutiveReportData,
    ExploratoryTrendData,
    GoodnessOfFitData,
    MeterProfileData,
    NreChangePointData,
    NreDetectionData,
    SavingsData,
    WeatherSeriesData,
)
from evals.metrics import (
    BDG2EvalRun,
    SyracuseInsufficiencyCheck,
    UnitEvalRun,
    check_ashrae_g14,
    evaluate_bdg2_eval2,
    evaluate_parity_eval3,
    evaluate_syracuse_eval1,
    evaluate_v2_nre_eval6,
    evaluate_v2_partial_data_ux_eval5,
)
from evals.runner import run_eval_suite


class _StubPipelineAdapter:
    """Minimal deterministic double for exercising evals/runner.py end-to-end."""

    def __init__(
        self,
        *,
        hallucinate_report: bool = False,
        accept_partial_syracuse: bool = False,
    ) -> None:
        self.hallucinate_report = hallucinate_report
        self.accept_partial_syracuse = accept_partial_syracuse
        self._models: dict[str, tuple[str, str]] = {}

    def profile_meter_file(
        self,
        file_path: Path,
        column_hints: dict[str, str] | None = None,
    ) -> MeterProfileData:
        return MeterProfileData(
            file_path=str(file_path),
            granularity="daily",
            date_start="2018-01-01",
            date_end="2018-12-31",
            row_count=365,
            missing_interval_count=0,
            data_sufficiency_passed=True,
        )

    def fetch_weather(
        self,
        location: str,
        start_date: str,
        end_date: str,
        granularity: Literal["hourly", "daily", "monthly"],
    ) -> WeatherSeriesData:
        return WeatherSeriesData(
            reference_id=f"w_{location}_{start_date}",
            source="stub",
            granularity=granularity,
            start_date=start_date,
            end_date=end_date,
            missing_coverage_pct=0.0,
        )

    def fit_baseline(
        self,
        meter_series_path: Path,
        weather_series: WeatherSeriesData,
        baseline_start: str,
        baseline_end: str,
        model_type: str,
    ) -> BaselineModelData:
        if "syracuse" in str(meter_series_path).lower() and not self.accept_partial_syracuse:
            raise RuntimeError(
                "eemeter.sufficiency_criteria.incorrect_number_of_total_days: "
                "Baseline length is not within the expected range of 329.0-366 days."
            )
        mid = f"m_{len(self._models) + 1}"
        self._models[mid] = (meter_series_path.name, weather_series.reference_id)
        return BaselineModelData(
            baseline_model_id=mid,
            model_type=model_type,
            baseline_start=baseline_start,
            baseline_end=baseline_end,
            data_sufficiency_passed=True,
        )

    def evaluate_fit(self, baseline_model_id: str) -> GoodnessOfFitData:
        return GoodnessOfFitData(
            baseline_model_id=baseline_model_id,
            cv_rmse=12.5,
            nmbe=-1.2,
            r_squared=0.89,
            passes_ashrae_g14=True,
        )

    def calculate_savings(
        self,
        baseline_model_id: str,
        post_meter_series_path: Path,
        post_weather_series: WeatherSeriesData,
        rate_per_kwh: float | None = None,
        co2_factor: float | None = None,
    ) -> SavingsData:
        name = post_meter_series_path.name
        if "opendsm_110596" in name:
            return SavingsData(
                baseline_model_id=baseline_model_id,
                counterfactual_kwh=10000.0,
                actual_kwh=7920.0,
                avoided_kwh=2080.0,
                savings_pct=20.8,
                uncertainty_pct=2.96,
            )
        if "opendsm_120841" in name:
            return SavingsData(
                baseline_model_id=baseline_model_id,
                counterfactual_kwh=10000.0,
                actual_kwh=8020.0,
                avoided_kwh=1980.0,
                savings_pct=19.8,
                uncertainty_pct=1.16,
            )
        if "Fox_office_Clayton" in name:
            return SavingsData(
                baseline_model_id=baseline_model_id,
                counterfactual_kwh=20000.0,
                actual_kwh=19620.0,
                avoided_kwh=380.0,
                savings_pct=1.9,
                uncertainty_pct=2.4,
            )
        if "Peacock_office_Effie" in name:
            return SavingsData(
                baseline_model_id=baseline_model_id,
                counterfactual_kwh=20000.0,
                actual_kwh=20200.0,
                avoided_kwh=-200.0,
                savings_pct=-1.0,
                uncertainty_pct=2.8,
            )
        return SavingsData(
            baseline_model_id=baseline_model_id,
            counterfactual_kwh=8000.0,
            actual_kwh=7600.0,
            avoided_kwh=400.0,
            savings_pct=5.0,
            uncertainty_pct=2.0,
        )

    def generate_report(
        self,
        fit_result: GoodnessOfFitData,
        savings_result: SavingsData,
        metadata: dict[str, Any] | None = None,
    ) -> ExecutiveReportData:
        pct_text = "99.9%" if self.hallucinate_report else f"{savings_result.savings_pct}%"
        return ExecutiveReportData(
            format="markdown",
            baseline_model_id=fit_result.baseline_model_id,
            content=(
                f"Avoided energy: {savings_result.avoided_kwh} kWh "
                f"({pct_text} +/- {savings_result.uncertainty_pct}%). "
                f"CV(RMSE) = {fit_result.cv_rmse}%, NMBE = {fit_result.nmbe}%, "
                f"R² = {fit_result.r_squared}."
            ),
        )

    def detect_nre(
        self,
        baseline_model_id: str,
        post_meter_series_path: Path,
        post_weather_series: WeatherSeriesData,
        *,
        method: str = "pelt_l2",
    ) -> NreDetectionData:
        return NreDetectionData(
            baseline_model_id=baseline_model_id,
            method=method,
            n_observations=364,
            nre_detected=True,
            change_points=(
                NreChangePointData(
                    change_date="2017-02-12",
                    mean_shift=10749.69,
                    z_score=3.77,
                    severity="high",
                ),
            ),
            diagnostic_summary="Detected 1 high-severity change point.",
        )

    def build_exploratory_trend(
        self,
        file_path: Path,
        weather_series: WeatherSeriesData,
        *,
        column_hints: dict[str, str] | None = None,
    ) -> ExploratoryTrendData:
        return ExploratoryTrendData(
            payload_id=f"exp-{file_path.stem}",
            site_id="syracuse",
            audit_status="NOT_AUDIT_READY",
            warning_banner="NOT AUDIT-READY — INSUFFICIENT BASELINE DATA",
            export_certified_report_allowed=False,
            missing_month_bands=("2022-07",),
            date_gap_count=1,
            remediation_summary="Add July 2022 meter readings.",
            raw_json_keys=("audit_status", "warning_banner", "missing_month_bands", "date_gaps"),
        )


def _write_fake_cache(cache_root: Path) -> None:
    syr = cache_root / "syracuse"
    syr.mkdir(parents=True)
    for uid in ("341_1", "341_2"):
        (syr / f"daily_{uid}_before.csv").write_text(
            "date,hvac_kwh\n2021-08-02,10\n", encoding="utf-8"
        )
        (syr / f"daily_{uid}_after.csv").write_text(
            "date,hvac_kwh\n2022-08-14,3\n", encoding="utf-8"
        )
    (syr / "manifest.json").write_text(
        json.dumps(
            {
                "records": [
                    {
                        "unit_id": uid,
                        "period": period,
                        "daily": {
                            "path": str(syr / f"daily_{uid}_{period}.csv"),
                            "start": "2021-08-02" if period == "before" else "2022-08-14",
                            "end": "2022-06-14" if period == "before" else "2023-05-09",
                        },
                    }
                    for uid in ("341_1", "341_2")
                    for period in ("before", "after")
                ]
            }
        ),
        encoding="utf-8",
    )

    odsm = cache_root / "opendsm"
    odsm.mkdir(parents=True)
    treatment_records = []
    for mid in (110596, 120841):
        b_path = odsm / f"daily_opendsm_{mid}_baseline.csv"
        r_path = odsm / f"daily_opendsm_{mid}_reporting.csv"
        b_path.write_text("date,kwh,outdoor_temp_c\n2018-01-01,100,0\n", encoding="utf-8")
        r_path.write_text("date,kwh,outdoor_temp_c\n2019-01-01,80,0\n", encoding="utf-8")
        treatment_records.append(
            {
                "meter_id": mid,
                "baseline": {
                    "path": str(b_path),
                    "periods": 365,
                    "start": "2018-01-01",
                    "end": "2018-12-31",
                },
                "reporting": {
                    "path": str(r_path),
                    "periods": 365,
                    "start": "2019-01-01",
                    "end": "2019-12-31",
                },
            }
        )
    (odsm / "manifest.json").write_text(
        json.dumps({"treatment_meters": treatment_records}),
        encoding="utf-8",
    )

    bdg = cache_root / "bdg2"
    bdg.mkdir(parents=True)
    buildings = []
    for bid, lat, lng in (
        ("Fox_office_Clayton", "33.42", "-111.93"),
        ("Peacock_office_Effie", "40.35", "-74.70"),
    ):
        (bdg / f"raw_hourly_{bid}.csv").write_text(
            "timestamp,meter_reading_kwh\n", encoding="utf-8"
        )
        (bdg / f"daily_{bid}_2016.csv").write_text("date,kwh\n", encoding="utf-8")
        (bdg / f"daily_{bid}_2017.csv").write_text("date,kwh\n", encoding="utf-8")
        buildings.append(
            {
                "metadata": {"building_id": bid, "lat": lat, "lng": lng},
                "raw_hourly_csv": str(bdg / f"raw_hourly_{bid}.csv"),
                "daily_2016": {"path": str(bdg / f"daily_{bid}_2016.csv")},
                "daily_2017": {"path": str(bdg / f"daily_{bid}_2017.csv")},
            }
        )
    (bdg / "manifest.json").write_text(
        json.dumps(
            {
                "buildings": buildings,
                "v2_nre_staging": [
                    {
                        "metadata": {
                            "building_id": "Rat_office_Adele",
                            "lat": "38.90",
                            "lng": "-77.01",
                        },
                        "raw_hourly_csv": str(bdg / "raw_hourly_Rat_office_Adele.csv"),
                        "daily_2016": {"path": str(bdg / "daily_Rat_office_Adele_2016.csv")},
                        "daily_2017": {"path": str(bdg / "daily_Rat_office_Adele_2017.csv")},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (bdg / "raw_hourly_Rat_office_Adele.csv").write_text(
        "timestamp,meter_reading_kwh\n", encoding="utf-8"
    )
    (bdg / "daily_Rat_office_Adele_2016.csv").write_text("date,kwh\n", encoding="utf-8")
    (bdg / "daily_Rat_office_Adele_2017.csv").write_text("date,kwh\n", encoding="utf-8")

    rmv = cache_root / "rmv2"
    rmv.mkdir(parents=True)
    (rmv / "daily_rmv2_1_pre.csv").write_text("date,kwh\n", encoding="utf-8")
    (rmv / "daily_rmv2_1_post.csv").write_text("date,kwh\n", encoding="utf-8")
    (rmv / "manifest.json").write_text(
        json.dumps(
            {
                "records": [
                    {
                        "building_num": 1,
                        "pre": {
                            "daily": {
                                "path": str(rmv / "daily_rmv2_1_pre.csv"),
                                "start": "2006-01-01",
                                "end": "2006-12-31",
                            }
                        },
                        "post": {
                            "daily": {
                                "path": str(rmv / "daily_rmv2_1_post.csv"),
                                "start": "2017-01-01",
                                "end": "2017-12-31",
                            }
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )


def test_ashrae_g14_thresholds() -> None:
    assert check_ashrae_g14(14.9, 4.9, "monthly") is True
    assert check_ashrae_g14(15.1, 1.0, "monthly") is False
    assert check_ashrae_g14(24.0, -9.0, "daily") is True
    assert check_ashrae_g14(24.0, -10.5, "daily") is False


def test_eval1_syracuse_fails_on_control_drift() -> None:
    fit = GoodnessOfFitData(
        baseline_model_id="m", cv_rmse=10.0, nmbe=0.0, r_squared=0.9, passes_ashrae_g14=True
    )
    retro = [
        UnitEvalRun(
            unit_id="opendsm_110596",
            role="retrofitted",
            channel="kwh",
            fit=fit,
            savings=SavingsData(
                baseline_model_id="m",
                counterfactual_kwh=100,
                actual_kwh=25,
                avoided_kwh=75,
                savings_pct=75.0,
                uncertainty_pct=3.0,
            ),
        )
    ]
    bad_ctrl = [
        UnitEvalRun(
            unit_id="Fox_office_Clayton",
            role="control",
            channel="kwh",
            fit=fit,
            savings=SavingsData(
                baseline_model_id="m",
                counterfactual_kwh=100,
                actual_kwh=80,
                avoided_kwh=20,
                savings_pct=20.0,
                uncertainty_pct=3.0,
            ),
        )
    ]
    assert evaluate_syracuse_eval1(retro, bad_ctrl).passed is False


def test_eval1_fails_when_syracuse_does_not_fail_closed() -> None:
    fit = GoodnessOfFitData(
        baseline_model_id="m", cv_rmse=10.0, nmbe=0.0, r_squared=0.9, passes_ashrae_g14=True
    )
    retro = [
        UnitEvalRun(
            unit_id="opendsm_110596",
            role="retrofitted",
            channel="kwh",
            fit=fit,
            savings=SavingsData(
                baseline_model_id="m",
                counterfactual_kwh=100,
                actual_kwh=75,
                avoided_kwh=25,
                savings_pct=25.0,
                uncertainty_pct=3.0,
            ),
        )
    ]
    ctrl = [
        UnitEvalRun(
            unit_id="Fox_office_Clayton",
            role="control",
            channel="kwh",
            fit=fit,
            savings=SavingsData(
                baseline_model_id="m",
                counterfactual_kwh=100,
                actual_kwh=99,
                avoided_kwh=1,
                savings_pct=1.0,
                uncertainty_pct=3.0,
            ),
        )
    ]
    bad_checks = [
        SyracuseInsufficiencyCheck(
            unit_id="341_1",
            channel="hvac_kwh",
            rejected_fail_closed=False,
            emitted_savings=False,
            reason="Unexpectedly accepted insufficient baseline.",
        )
    ]
    res = evaluate_syracuse_eval1(retro, ctrl, insufficiency_checks=bad_checks)
    assert res.passed is False
    assert res.metrics["syracuse_fail_closed_passed"] is False


def test_eval2_bdg2_fails_on_false_positive() -> None:
    s = SavingsData(
        baseline_model_id="m",
        counterfactual_kwh=1000,
        actual_kwh=850,
        avoided_kwh=150,
        savings_pct=15.0,
        uncertainty_pct=4.0,
    )
    res = evaluate_bdg2_eval2(
        [BDG2EvalRun(building_id="Fox_office_Clayton", profile_ok=True, savings=s)]
    )
    assert res.passed is False


def test_eval3_parity_checks_1e6_tolerance() -> None:
    fit = GoodnessOfFitData(
        baseline_model_id="m", cv_rmse=12.0, nmbe=0.5, r_squared=0.88, passes_ashrae_g14=True
    )
    sav = SavingsData(
        baseline_model_id="m",
        counterfactual_kwh=1000.0,
        actual_kwh=900.0,
        avoided_kwh=100.0,
        savings_pct=10.0,
        uncertainty_pct=2.0,
    )
    fit_ok = fit.model_copy(update={"cv_rmse": 12.0 + 5e-7})
    fit_bad = fit.model_copy(update={"cv_rmse": 12.0 + 1e-5})
    assert evaluate_parity_eval3(fit_ok, sav, fit, sav).passed is True
    assert evaluate_parity_eval3(fit_bad, sav, fit, sav).passed is False


def test_runner_passes_all_4_evals_end_to_end(tmp_path: Path) -> None:
    cache_root = tmp_path / "cache"
    _write_fake_cache(cache_root)
    adapter = _StubPipelineAdapter(hallucinate_report=False)

    def _ref(pre: Path, post: Path) -> tuple[GoodnessOfFitData, SavingsData]:
        fit = GoodnessOfFitData(
            baseline_model_id="ref", cv_rmse=12.5, nmbe=-1.2, r_squared=0.89, passes_ashrae_g14=True
        )
        sav = SavingsData(
            baseline_model_id="ref",
            counterfactual_kwh=8000.0,
            actual_kwh=7600.0,
            avoided_kwh=400.0,
            savings_pct=5.0,
            uncertainty_pct=2.0,
        )
        return fit, sav

    report = run_eval_suite(
        adapter=adapter, cache_dir=cache_root, selected="all", reference_fn=_ref
    )
    assert report.passed is True
    assert [r.eval_id for r in report.results] == [
        "eval_1_syracuse",
        "eval_2_bdg2",
        "eval_3_parity",
        "eval_4_grounding",
        "eval_5_v2_partial_ux",
        "eval_6_v2_nre",
    ]
    eval1 = report.results[0]
    assert eval1.metrics["syracuse_fail_closed_passed"] is True
    assert eval1.metrics["n_insufficiency_checks"] == 2
    assert len(report.grounding_audits) == 6  # 2 BDG2 + 2 OpenDSM + 1 RMV2 + 1 NRE


def test_eval5_and_eval6_negative_cases() -> None:
    leaked_exp = ExploratoryTrendData(
        payload_id="exp-leak",
        site_id="syr",
        audit_status="NOT_AUDIT_READY",
        warning_banner="NOT AUDIT-READY — INSUFFICIENT BASELINE DATA",
        export_certified_report_allowed=False,
        missing_month_bands=("2022-07",),
        date_gap_count=1,
        remediation_summary="Add July.",
        raw_json_keys=("audit_status", "avoided_kwh"),
    )
    res5 = evaluate_v2_partial_data_ux_eval5(
        [
            {
                "unit_id": "341_1",
                "rejected_fail_closed": True,
                "emitted_savings": False,
                "exploratory": leaked_exp,
            }
        ]
    )
    assert res5.passed is False

    sav = SavingsData(
        baseline_model_id="m",
        counterfactual_kwh=1000.0,
        actual_kwh=670.0,
        avoided_kwh=330.0,
        savings_pct=33.0,
        uncertainty_pct=7.4,
    )
    no_nre = NreDetectionData(
        baseline_model_id="m",
        method="pelt_l2",
        n_observations=364,
        nre_detected=False,
        change_points=(),
        diagnostic_summary="No NRE.",
    )
    assert evaluate_v2_nre_eval6("Rat_office_Adele", no_nre, sav, sav).passed is False


def test_runner_catches_hallucinated_report_in_eval4(tmp_path: Path) -> None:
    cache_root = tmp_path / "cache"
    _write_fake_cache(cache_root)
    adapter = _StubPipelineAdapter(hallucinate_report=True)

    report = run_eval_suite(adapter=adapter, cache_dir=cache_root, selected="all")
    assert report.passed is False
    eval4 = next(r for r in report.results if r.eval_id == "eval_4_grounding")
    assert eval4.passed is False
