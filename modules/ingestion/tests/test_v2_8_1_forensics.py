"""Gate 2.8.1 unit tests covering all 8 deterministic forensic utility pre-flight rules."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from reportlab.lib.pagesizes import letter  # type: ignore[import-untyped]
from reportlab.pdfgen import canvas  # type: ignore[import-untyped]

from contracts import FuelType, Granularity
from modules.ingestion import ingest_raw_document, profile_meter_file


def _build_checksum_bill_pdf(
    path: Path,
    *,
    tier1_kwh: float,
    tier2_kwh: float,
    billed_total_kwh: float,
    prev_read: float,
    curr_read: float,
    multiplier: float = 1.0,
) -> Path:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica", 11)
    c.drawString(54, 740, "Provider: Metro Electric Utility")
    c.drawString(54, 720, "Service Period: 2025-01-01 to 2025-02-01")
    c.drawString(54, 700, f"Previous Read: {prev_read:.0f}")
    c.drawString(54, 680, f"Current Read: {curr_read:.0f}")
    c.drawString(54, 660, f"Multiplier: {multiplier:.1f}")
    c.drawString(54, 635, f"Tier 1: {tier1_kwh:.1f} kWh")
    c.drawString(54, 615, f"Tier 2: {tier2_kwh:.1f} kWh")
    c.drawString(54, 590, f"Total Usage: {billed_total_kwh:.1f} kWh")
    c.showPage()
    c.save()
    return path


def test_rule_a_invoice_total_checksum_pass_and_mismatch(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()

    # Passing invoice: 800 + 400 == 1200 AND (11200 - 10000) * 1.0 == 1200
    pass_pdf = _build_checksum_bill_pdf(
        tmp_path / "bill_pass.pdf",
        tier1_kwh=800.0,
        tier2_kwh=400.0,
        billed_total_kwh=1200.0,
        prev_read=10000.0,
        curr_read=11200.0,
    )
    entry_ok, prof_ok = ingest_raw_document(pass_pdf, workspace_dir=ws)
    assert entry_ok.reconciliation.invoice_checksum.checked_count == 1
    assert entry_ok.reconciliation.invoice_checksum.passed_count == 1
    assert entry_ok.reconciliation.invoice_checksum.failed_count == 0
    assert entry_ok.reconciliation.needs_human_review is False
    assert not any(w.code == "INVOICE_CHECKSUM_MISMATCH" for w in prof_ok.forensic_warnings)

    # Failing invoice: 800 + 400 = 1200 != 1500 billed subtotal
    fail_pdf = _build_checksum_bill_pdf(
        tmp_path / "bill_fail.pdf",
        tier1_kwh=800.0,
        tier2_kwh=400.0,
        billed_total_kwh=1500.0,
        prev_read=10000.0,
        curr_read=11200.0,
    )
    entry_fail, prof_fail = ingest_raw_document(fail_pdf, workspace_dir=ws)
    assert entry_fail.reconciliation.invoice_checksum.checked_count == 1
    assert entry_fail.reconciliation.invoice_checksum.failed_count == 1
    assert entry_fail.reconciliation.invoice_checksum.needs_human_review is True
    assert entry_fail.reconciliation.needs_human_review is True
    mismatch = next(w for w in prof_fail.forensic_warnings if w.code == "INVOICE_CHECKSUM_MISMATCH")
    assert mismatch.severity == "error"


def test_rule_b_fuel_aware_zero_dropout_forensic_warnings(tmp_path: Path) -> None:
    # Whole-building electricity zero -> ZERO_ELECTRICITY_TO_NULL
    elec_csv = tmp_path / "elec_zero.csv"
    elec_rows = ["Date,Usage (kWh)"] + [
        f"2024-{m:02d}-01,{0.0 if m == 5 else 1000.0}" for m in range(1, 13)
    ]
    elec_csv.write_text("\n".join(elec_rows), encoding="utf-8")
    elec_prof = profile_meter_file(elec_csv, fuel_type="electricity", meter_scope="whole_building")
    assert any(w.code == "ZERO_ELECTRICITY_TO_NULL" for w in elec_prof.forensic_warnings)
    assert elec_prof.normalized_series is not None
    assert elec_prof.normalized_series.points[4].value is None

    # Summer natural gas zeros -> VALID_SEASONAL_ZERO (preserved!)
    gas_csv = tmp_path / "gas_summer.csv"
    gas_rows = ["Date,Usage (m3)"]
    start = datetime(2024, 6, 1, tzinfo=UTC)
    for d in range(30):
        val = 0.0 if 10 <= d <= 15 else 12.0
        gas_rows.append(f"{(start + timedelta(days=d)).strftime('%Y-%m-%d')},{val}")
    gas_csv.write_text("\n".join(gas_rows), encoding="utf-8")
    gas_prof = profile_meter_file(gas_csv, fuel_type="natural_gas", min_required_days=20)
    assert any(w.code == "VALID_SEASONAL_ZERO" for w in gas_prof.forensic_warnings)
    assert gas_prof.normalized_series is not None
    assert gas_prof.normalized_series.points[12].value == 0.0


def test_rule_c_irregular_billing_cycles(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    csv_path = tmp_path / "irregular_bills.csv"
    csv_path.write_text(
        "Service Start,Service End,Usage (kWh)\n"
        "2024-01-01,2024-02-01,1000\n"  # 31d normal
        "2024-02-01,2024-02-15,420\n"  # 14d < 25d -> OFF_CYCLE_SHORT_BILL (nulled)
        "2024-02-15,2024-04-05,1650\n"  # 50d -> EXTENDED_MONTHLY_BILL (retained)
        "2024-04-05,2024-06-25,2700\n"  # 81d > 70d -> EXCESSIVE_BILLING_SPAN_GT_70D (nulled)
        "2024-06-25,2024-07-26,990\n"  # 31d normal
        "2024-07-26,2024-08-26,1010\n",  # 31d normal
        encoding="utf-8",
    )
    entry, prof = ingest_raw_document(csv_path, workspace_dir=ws, min_required_days=60)
    assert entry.reconciliation.off_cycle_short_bills == 1
    assert entry.reconciliation.extended_monthly_bills == 1
    assert entry.reconciliation.excessive_span_bills_gt_70d == 1

    codes = {w.code for w in prof.forensic_warnings}
    assert "OFF_CYCLE_SHORT_BILL" in codes
    assert "EXTENDED_MONTHLY_BILL" in codes
    assert "EXCESSIVE_BILLING_SPAN_GT_70D" in codes

    assert prof.normalized_series is not None
    vals = [p.value for p in prof.normalized_series.points]
    assert vals[0] == pytest.approx(1000.0)
    assert vals[1] is None  # <25d nulled
    assert vals[2] == pytest.approx(1650.0)  # 50d retained
    assert vals[3] is None  # >70d nulled


def test_rule_d_estimated_read_chaining_le_70d_gt_70d_and_trailing(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    csv_path = tmp_path / "est_chains.csv"
    csv_path.write_text(
        "Service Start,Service End,Usage (kWh),Read Type\n"
        # Chain 1: 31d est + 29d actual = 60d <= 70d -> merged into exact sum 2150.0!
        "2024-01-01,2024-02-01,1000,Estimated\n"
        "2024-02-01,2024-03-01,1150,Actual\n"
        # Normal actual
        "2024-03-01,2024-04-01,980,Actual\n"
        # Chain 2: 30d est + 31d est + 30d actual = 91d > 70d -> nulled!
        "2024-04-01,2024-05-01,900,Estimated\n"
        "2024-05-01,2024-06-01,910,Estimated\n"
        "2024-06-01,2024-07-01,920,Actual\n"
        # Trailing estimate -> retained & flagged TRAILING_ESTIMATED_READ
        "2024-07-01,2024-08-01,940,Estimated\n",
        encoding="utf-8",
    )
    entry, prof = ingest_raw_document(csv_path, workspace_dir=ws, min_required_days=60)
    assert entry.reconciliation.estimated_chains_merged == 1
    assert entry.reconciliation.needs_human_review is True

    codes = {w.code for w in prof.forensic_warnings}
    assert "ESTIMATED_READ_CHAINED" in codes
    assert "ESTIMATED_CHAIN_EXCEEDS_70D" in codes
    assert "TRAILING_ESTIMATED_READ" in codes

    assert prof.normalized_series is not None
    pts = prof.normalized_series.points
    # 7 raw rows -> 6 output rows because rows 0+1 merged into 1
    assert len(pts) == 6
    assert pts[0].value == pytest.approx(2150.0)
    assert pts[0].is_estimated is False
    assert pts[0].end_timestamp == datetime(2024, 3, 1, tzinfo=UTC)
    assert pts[1].value == pytest.approx(980.0)
    # Exceeded 70d chain rows nulled
    assert pts[2].value is None
    assert pts[3].value is None
    assert pts[4].value is None
    # Trailing estimate preserved with is_estimated=True
    assert pts[5].value == pytest.approx(940.0)
    assert pts[5].is_estimated is True


def test_rule_e_cancel_rebill_reversals_and_unmatched_conflicts(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    csv_path = tmp_path / "cancel_rebill.csv"
    csv_path.write_text(
        "Service Start,Service End,Usage (kWh),Status\n"
        "2024-01-01,2024-02-01,1000,Actual\n"
        # Clean (+X, -X, +Y) cancel-rebill -> promotes 1120!
        "2024-02-01,2024-03-01,1500,Actual\n"
        "2024-02-01,2024-03-01,-1500,Annulation\n"
        "2024-02-01,2024-03-01,1120,Réfacturation\n"
        # Unmatched conflicting duplicates -> must STILL fail closed!
        "2024-03-01,2024-04-01,900,Actual\n"
        "2024-03-01,2024-04-01,1300,Actual\n"
        "2024-04-01,2024-05-01,950,Actual\n",
        encoding="utf-8",
    )
    entry, prof = ingest_raw_document(csv_path, workspace_dir=ws, min_required_days=60)
    assert entry.reconciliation.cancel_rebill_pairs_reconciled == 1
    assert entry.reconciliation.needs_human_review is True
    codes = {w.code for w in prof.forensic_warnings}
    assert "CANCEL_REBILL_RECONCILED" in codes
    assert "CONFLICTING_DUPLICATE_BILL" in codes

    assert prof.normalized_series is not None
    pts = prof.normalized_series.points
    feb_pt = next(p for p in pts if p.timestamp.month == 2)
    mar_pt = next(p for p in pts if p.timestamp.month == 3)
    assert feb_pt.value == pytest.approx(1120.0)
    assert feb_pt.is_outlier is False
    assert mar_pt.value is None
    assert mar_pt.is_outlier is True


def test_rule_f_dst_23h_25h_and_local_midnight_alignment(tmp_path: Path) -> None:
    tz = ZoneInfo("America/Montreal")

    # 1. Clean 23h spring-forward (2024-03-10) -> 0 DST anomalies
    clean_spring_rows = ["Timestamp,Usage (kWh)"]
    for h in range(24):
        if h == 2:
            continue  # 02:00 does not exist on spring-forward
        clean_spring_rows.append(f"2024-03-10 {h:02d}:00:00,50.0")
    for h in range(24):
        clean_spring_rows.append(f"2024-03-11 {h:02d}:00:00,50.0")
    clean_spring_csv = tmp_path / "dst_spring_clean.csv"
    clean_spring_csv.write_text("\n".join(clean_spring_rows), encoding="utf-8")
    p_clean = profile_meter_file(
        clean_spring_csv, source_timezone="America/Montreal", min_required_days=1
    )
    assert p_clean.granularity == Granularity.HOURLY
    assert not any(w.code.startswith("DST_") for w in p_clean.forensic_warnings)

    # 2. Phantom 02:00 spring-forward (24 rows on 23h day) -> DST_SPRING_PHANTOM_HOUR
    bad_spring_rows = ["Timestamp,Usage (kWh)"] + [
        f"2024-03-10 {h:02d}:00:00,{50.0 + h * 0.1}" for h in range(24)
    ] + [f"2024-03-11 {h:02d}:00:00,50.0" for h in range(24)]
    bad_spring_csv = tmp_path / "dst_spring_phantom.csv"
    bad_spring_csv.write_text("\n".join(bad_spring_rows), encoding="utf-8")
    p_phantom = profile_meter_file(
        bad_spring_csv, source_timezone="America/Montreal", min_required_days=1
    )
    assert any(w.code == "DST_SPRING_PHANTOM_HOUR" for w in p_phantom.forensic_warnings)

    # 3. Fall-back (2024-11-03): 25h clean vs 24h missing fold
    clean_fall_rows = ["Timestamp,Usage (kWh)"]
    for h in range(24):
        clean_fall_rows.append(f"2024-11-03 {h:02d}:00:00,55.0")
        if h == 1:
            clean_fall_rows.append("2024-11-03 01:00:00,56.0")  # second 01:00 (fold=1)
    for h in range(24):
        clean_fall_rows.append(f"2024-11-04 {h:02d}:00:00,55.0")
    clean_fall_csv = tmp_path / "dst_fall_clean.csv"
    clean_fall_csv.write_text("\n".join(clean_fall_rows), encoding="utf-8")
    p_fall_ok = profile_meter_file(
        clean_fall_csv, source_timezone="America/Montreal", min_required_days=1
    )
    assert not any(w.code.startswith("DST_") for w in p_fall_ok.forensic_warnings)

    missing_fold_rows = ["Timestamp,Usage (kWh)"] + [
        f"2024-11-03 {h:02d}:00:00,55.0" for h in range(24)
    ] + [f"2024-11-04 {h:02d}:00:00,55.0" for h in range(24)]
    missing_fold_csv = tmp_path / "dst_fall_missing.csv"
    missing_fold_csv.write_text("\n".join(missing_fold_rows), encoding="utf-8")
    p_fall_miss = profile_meter_file(
        missing_fold_csv, source_timezone="America/Montreal", min_required_days=1
    )
    assert any(w.code == "DST_FALL_MISSING_FOLD_HOUR" for w in p_fall_miss.forensic_warnings)

    # 4. Daily local building midnight alignment in America/Montreal
    daily_csv = tmp_path / "daily_mtl.csv"
    daily_rows = ["Date,Usage (kWh)"] + [
        f"{(datetime(2024, 1, 1) + timedelta(days=d)).strftime('%Y-%m-%d')},120.0"
        for d in range(10)
    ]
    daily_csv.write_text("\n".join(daily_rows), encoding="utf-8")
    p_daily = profile_meter_file(daily_csv, source_timezone="America/Montreal", min_required_days=5)
    assert any(w.code == "LOCAL_MIDNIGHT_ALIGNED" for w in p_daily.forensic_warnings)
    assert p_daily.normalized_series is not None
    # 2024-01-01 00:00 EST == 2024-01-01 05:00 UTC
    first_ts = p_daily.normalized_series.points[0].timestamp
    assert first_ts == datetime(2024, 1, 1, 5, 0, tzinfo=UTC)
    assert first_ts.astimezone(tz).hour == 0


def test_rule_g_meter_swap_ct_step_shift_and_solar_net_export(tmp_path: Path) -> None:
    # 1. Explicit meter_id swap + 2x CT multiplier step shift (daily, 40 days)
    ct_csv = tmp_path / "ct_swap.csv"
    ct_rows = ["Date,Usage (kWh),Meter ID"]
    start = datetime(2024, 1, 1)
    for d in range(40):
        dt = (start + timedelta(days=d)).strftime("%Y-%m-%d")
        val = 100.0 + (d % 3) if d < 20 else 200.0 + (d % 3)
        mid = "MTR-111111" if d < 20 else "MTR-222222"
        ct_rows.append(f"{dt},{val:.1f},{mid}")
    ct_csv.write_text("\n".join(ct_rows), encoding="utf-8")

    p_ct = profile_meter_file(ct_csv, min_required_days=30)
    codes = {w.code for w in p_ct.forensic_warnings}
    assert "METER_SWAP_DETECTED" in codes
    assert "SUSPECTED_CT_MULTIPLIER_SHIFT" in codes

    # Raw meter IDs projected to non-reversible per-run ordinal slots (zero reversible tokens)
    swap_warn = next(w for w in p_ct.forensic_warnings if w.code == "METER_SWAP_DETECTED")
    assert "111111" not in swap_warn.message
    assert "222222" not in swap_warn.message
    assert "METER_" not in swap_warn.message
    assert "meter_slot_1 -> meter_slot_2" in swap_warn.message

    # CT warning detects ~2x ratio AND NEVER auto-rescales original values!
    ct_warn = next(w for w in p_ct.forensic_warnings if w.code == "SUSPECTED_CT_MULTIPLIER_SHIFT")
    assert ct_warn.metrics.get("nearest_standard_ct_ratio") == pytest.approx(2.0)
    assert p_ct.normalized_series is not None
    assert p_ct.normalized_series.points[25].value == pytest.approx(201.0)

    # 2. Behind-the-meter solar net-export (hourly electricity, negative midday readings >= 3 days)
    solar_csv = tmp_path / "solar_pv.csv"
    solar_rows = ["Timestamp,Usage (kWh)"]
    s_base = datetime(2024, 6, 1, 0, 0)
    for d in range(5):
        for h in range(24):
            ts_str = (s_base + timedelta(days=d, hours=h)).strftime("%Y-%m-%d %H:%M:%S")
            # Negative export during solar hours 11:00-14:00 every day
            kwh = -8.5 if 11 <= h <= 14 else 12.0
            solar_rows.append(f"{ts_str},{kwh:.2f}")
    solar_csv.write_text("\n".join(solar_rows), encoding="utf-8")

    p_solar = profile_meter_file(
        solar_csv,
        fuel_type=FuelType.ELECTRICITY,
        source_timezone="America/Toronto",
        min_required_days=3,
    )
    solar_warn = next(
        (w for w in p_solar.forensic_warnings if w.code == "SOLAR_NET_EXPORT_DETECTED"),
        None,
    )
    assert solar_warn is not None
    assert solar_warn.severity == "error"
    assert p_solar.normalized_series is not None
    # Negative solar hours are nulled/flagged (never silently clamped to 0.0!)
    assert all(p.value != 0.0 for p in p_solar.normalized_series.points)


def test_rule_h_monotonic_baseline_drift_and_seasonal_non_false_positive(tmp_path: Path) -> None:
    # 1. Genuine monotonic upward drift (+30%/yr over 12 months) -> flagged WITHOUT detrending!
    drift_csv = tmp_path / "drift_monthly.csv"
    drift_rows = ["Date,Usage (kWh)"]
    for m in range(1, 13):
        val = 1000.0 + m * 35.0  # +42%/yr monotonic creep
        drift_rows.append(f"2024-{m:02d}-01,{val:.1f}")
    drift_csv.write_text("\n".join(drift_rows), encoding="utf-8")

    p_drift = profile_meter_file(drift_csv)
    drift_warn = next(
        (w for w in p_drift.forensic_warnings if w.code == "MONOTONIC_BASELINE_DRIFT_DETECTED"),
        None,
    )
    assert drift_warn is not None
    assert drift_warn.metrics["direction"] == "increasing"
    assert float(drift_warn.metrics["kendall_tau"]) >= 0.30
    assert float(drift_warn.metrics["p_value"]) < 0.05
    assert p_drift.normalized_series is not None
    # Zero detrending: exact original values preserved
    assert p_drift.normalized_series.points[0].value == pytest.approx(1035.0)
    assert p_drift.normalized_series.points[-1].value == pytest.approx(1420.0)

    # 2. Pure seasonal winter-summer-winter 12-month cycle -> NO drift false positive
    seasonal_csv = tmp_path / "seasonal_clean.csv"
    seasonal_rows = ["Date,Usage (kWh)"]
    for m in range(1, 13):
        # Symmetric cosine (high in Jan & Dec, low in Jul) -> zero net trend
        val = 1200.0 + 400.0 * math.cos(2.0 * math.pi * (m - 1) / 11.0)
        seasonal_rows.append(f"2024-{m:02d}-01,{val:.1f}")
    seasonal_csv.write_text("\n".join(seasonal_rows), encoding="utf-8")
    p_seas = profile_meter_file(seasonal_csv)
    assert not any(
        w.code == "MONOTONIC_BASELINE_DRIFT_DETECTED" for w in p_seas.forensic_warnings
    )

    # 3. Short 6-month (180-day < 300-day) ramp -> skipped (avoids half-year seasonal false pos)
    short_csv = tmp_path / "short_half_year.csv"
    short_rows = ["Date,Usage (kWh)"] + [
        f"2024-{m:02d}-01,{1000.0 + m * 80.0:.1f}" for m in range(1, 7)
    ]
    short_csv.write_text("\n".join(short_rows), encoding="utf-8")
    p_short = profile_meter_file(short_csv, min_required_days=90)
    assert not any(
        w.code == "MONOTONIC_BASELINE_DRIFT_DETECTED" for w in p_short.forensic_warnings
    )
