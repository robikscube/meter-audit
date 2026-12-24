"""Unit tests for pinned dataset manifests, LFS guards, and CSV preprocessors."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from evals.datasets.fetch_bdg2 import prep_bdg2_buildings
from evals.datasets.fetch_opendsm import prep_opendsm_treatment_meters
from evals.datasets.fetch_rmv2 import prep_rmv2_building
from evals.datasets.fetch_syracuse import prep_syracuse_unit
from evals.datasets.manifest import (
    BDG2_DEFAULT_BUILDINGS,
    BDG2_FILES,
    BDG2_V2_NRE_STAGING_BUILDINGS,
    BDG2_ZENODO_RECORD_ID,
    SYRACUSE_FILES,
    DownloadError,
    download_file,
    is_git_lfs_pointer,
    parse_flexible_timestamp,
)


def test_syracuse_manifest_has_16_unique_file_ids() -> None:
    assert len(SYRACUSE_FILES) == 16
    file_ids = {s.file_id for s in SYRACUSE_FILES}
    assert len(file_ids) == 16
    before = [s for s in SYRACUSE_FILES if s.period == "before"]
    after = [s for s in SYRACUSE_FILES if s.period == "after"]
    assert len(before) == 8
    assert len(after) == 8
    assert all(s.expected_cols == 48 for s in before)
    assert all(s.expected_cols == 49 for s in after)
    assert all(len(s.expected_md5) == 32 for s in SYRACUSE_FILES)
    # Duplicate filenames must be segregated into distinct period folders.
    rel_paths = {s.relative_path for s in SYRACUSE_FILES}
    assert len(rel_paths) == 16


def test_bdg2_manifest_uses_lfs_media_and_correct_zenodo_record() -> None:
    assert BDG2_ZENODO_RECORD_ID == 3887306
    assert [b.building_id for b in BDG2_DEFAULT_BUILDINGS] == [
        "Fox_office_Clayton",
        "Peacock_office_Effie",
        "Robin_office_Gayle",
    ]
    assert [b.building_id for b in BDG2_V2_NRE_STAGING_BUILDINGS] == ["Rat_office_Adele"]
    for spec in BDG2_FILES:
        assert spec.url.startswith("https://media.githubusercontent.com/")
        assert spec.reject_git_lfs is True


def test_prep_opendsm_treatment_meters_converts_f_to_c_and_shifts_reporting(tmp_path: Path) -> None:
    import pandas as pd  # type: ignore[import-untyped]

    idx = pd.date_range("2018-01-01", periods=48, freq="h", tz="UTC")
    df = pd.DataFrame(
        {
            "id": [110596] * 48,
            "datetime": idx,
            "temperature": [32.0] * 24 + [50.0] * 24,
            "observed_baseline": [10.0] * 48,
            "observed_reporting": [8.0] * 48,
        }
    )
    pq_path = tmp_path / "hourly_data_0.parquet"
    df.to_parquet(pq_path, engine="pyarrow", index=False)

    out_dir = tmp_path / "cache"
    records = prep_opendsm_treatment_meters(pq_path, out_dir, meter_ids=(110596,))
    assert len(records) == 1
    assert records[0]["meter_id"] == 110596
    base_rows = list(
        csv.DictReader((out_dir / "daily_opendsm_110596_baseline.csv").open(encoding="utf-8"))
    )
    rep_rows = list(
        csv.DictReader((out_dir / "daily_opendsm_110596_reporting.csv").open(encoding="utf-8"))
    )
    assert [r["date"] for r in base_rows] == ["2018-01-01", "2018-01-02"]
    assert [r["date"] for r in rep_rows] == ["2019-01-01", "2019-01-02"]
    assert float(base_rows[0]["kwh"]) == pytest.approx(240.0)
    assert float(rep_rows[0]["kwh"]) == pytest.approx(192.0)
    assert float(base_rows[0]["outdoor_temp_c"]) == pytest.approx(0.0)
    assert float(base_rows[1]["outdoor_temp_c"]) == pytest.approx(10.0)


def test_git_lfs_pointer_detection_rejects_stub(tmp_path: Path) -> None:
    stub = tmp_path / "electricity.csv"
    stub.write_text(
        "version https://git-lfs.github.com/spec/v1\noid sha256:0123456789abcdef\nsize 123456\n",
        encoding="utf-8",
    )
    assert is_git_lfs_pointer(stub) is True
    with pytest.raises(DownloadError, match="Git LFS pointer"):
        download_file("https://example.invalid/electricity.csv", stub, reject_git_lfs=True)


def test_parse_flexible_timestamp_handles_all_syracuse_variants() -> None:
    assert parse_flexible_timestamp("8/2/2021 14:17").isoformat() == "2021-08-02T14:17:00"
    assert parse_flexible_timestamp("8/2/21 10:21").isoformat() == "2021-08-02T10:21:00"
    assert parse_flexible_timestamp("2022-08-14 13:35:00").isoformat() == "2022-08-14T13:35:00"


def test_prep_syracuse_unit_handles_mixed_timestamps_and_na(tmp_path: Path) -> None:
    raw = tmp_path / "All_Files_Combined_341_1.csv"
    with raw.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "Timestamp",
                "HVAC_Energy_usage_KWh",
                "Overall_Energy_usage_KWh",
                "Refrigerator_KWh",
                "Outdoor_Temp_C",
            ]
        )
        w.writerow(["8/2/2021 14:17", "0.50", "1.20", "0.10", "20.0"])
        w.writerow(["8/2/21 14:18", "0.25", "0.75", "0.15", "22.0"])
        w.writerow(["2021-08-02 14:19:00", "NA", "0.50", "NA", "NA"])

    out = tmp_path / "cache"
    meta = prep_syracuse_unit(raw, "341_1", "before", out)
    assert meta["total_rows"] == 3
    assert meta["bad_timestamps"] == 0

    daily_rows = list(csv.DictReader((out / "daily_341_1_before.csv").open(encoding="utf-8")))
    assert len(daily_rows) == 1
    row = daily_rows[0]
    assert row["date"] == "2021-08-02"
    assert float(row["hvac_kwh"]) == pytest.approx(0.75)
    assert float(row["overall_kwh"]) == pytest.approx(2.45)
    assert float(row["non_hvac_kwh"]) == pytest.approx(1.20)  # (1.20-0.50) + (0.75-0.25)
    assert float(row["refrigerator_kwh"]) == pytest.approx(0.25)
    assert float(row["outdoor_temp_c"]) == pytest.approx(21.0)
    assert int(row["observed_minutes"]) == 2
    assert int(row["missing_hvac_minutes"]) == 1
    assert int(row["missing_temp_minutes"]) == 1


def test_prep_bdg2_buildings_preserves_raw_and_splits_years(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "metadata.csv").write_text(
        "building_id,site_id,primaryspaceusage,sqft,lat,lng,timezone,electricity\n"
        "Panther_education_Rosalie,Panther,Education,7432.0,28.51,-81.37,US/Eastern,Yes\n",
        encoding="utf-8",
    )
    (raw / "weather.csv").write_text(
        "timestamp,site_id,airTemperature\n"
        "2016-01-01 00:00:00,Panther,20.0\n"
        "2016-01-01 01:00:00,Panther,22.0\n"
        "2017-01-01 00:00:00,Panther,18.0\n",
        encoding="utf-8",
    )
    (raw / "electricity.csv").write_text(
        "timestamp,Panther_education_Rosalie,Other_building\n"
        "2016-01-01 00:00:00,10.5,999.0\n"
        "2016-01-01 01:00:00,,888.0\n"
        "2017-01-01 00:00:00,0.0,777.0\n",
        encoding="utf-8",
    )

    out = tmp_path / "cache"
    manifest: dict[str, object] = prep_bdg2_buildings(raw, out, ("Panther_education_Rosalie",))
    assert (out / "manifest.json").exists()
    loaded = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert loaded["buildings"][0]["quality_stats"] == {
        "total_rows": 3,
        "missing_hours": 1,
        "zero_hours": 1,
        "missing_weather_hours": 0,
    }
    buildings = manifest["buildings"]
    assert isinstance(buildings, list)
    assert buildings[0]["metadata"]["site_id"] == "Panther"

    # Raw hourly extract must preserve exact blank and zero cells.
    raw_rows = list(
        csv.DictReader((out / "raw_hourly_Panther_education_Rosalie.csv").open(encoding="utf-8"))
    )
    assert [r["meter_reading_kwh"] for r in raw_rows] == ["10.5", "", "0.0"]

    d2016 = list(
        csv.DictReader((out / "daily_Panther_education_Rosalie_2016.csv").open(encoding="utf-8"))
    )
    d2017 = list(
        csv.DictReader((out / "daily_Panther_education_Rosalie_2017.csv").open(encoding="utf-8"))
    )
    assert float(d2016[0]["kwh"]) == pytest.approx(10.5)
    assert float(d2016[0]["outdoor_temp_c"]) == pytest.approx(21.0)
    assert float(d2017[0]["kwh"]) == pytest.approx(0.0)


def test_prep_rmv2_building_parses_short_year_format(tmp_path: Path) -> None:
    pre = tmp_path / "Data_pre_1.csv"
    post = tmp_path / "Data_post_1.csv"
    header = "time,eload,Temp,Drew_point\n"
    pre.write_text(
        header + "01/01/06 01:00,100.0,1.0,-2.0\n01/01/06 02:00,150.0,3.0,-1.0\n",
        encoding="utf-8",
    )
    post.write_text(
        header + "01/01/17 01:00,80.0,5.0,1.0\n",
        encoding="utf-8",
    )

    out = tmp_path / "cache"
    result = prep_rmv2_building(pre, post, 1, out)
    pre_meta = result["pre"]
    post_meta = result["post"]
    assert isinstance(pre_meta, dict) and isinstance(post_meta, dict)
    assert pre_meta["total_rows"] == 2
    assert post_meta["total_rows"] == 1
    pre_daily = list(csv.DictReader((out / "daily_rmv2_1_pre.csv").open(encoding="utf-8")))
    assert pre_daily[0]["date"] == "2006-01-01"
    assert float(pre_daily[0]["kwh"]) == pytest.approx(250.0)
    assert float(pre_daily[0]["outdoor_temp_c"]) == pytest.approx(2.0)
