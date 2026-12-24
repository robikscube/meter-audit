"""Fetch and prepare OpenDSM built-in reference test fixtures for Evals 1 & 3."""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
from pathlib import Path

from evals.datasets.manifest import (
    OPENDSM_CSV_FIXTURE,
    OPENDSM_DEFAULT_TREATMENT_IDS,
    OPENDSM_HOURLY_PARQUET,
    cache_dir,
    download_file,
    raw_dir,
)


def _summarize_csv(path: Path) -> dict[str, object]:
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, [])
        row_count = sum(1 for _ in reader)
    return {"path": str(path), "columns": header, "rows": row_count}


def prep_opendsm_treatment_meters(
    parquet_path: Path,
    out_dir: Path,
    meter_ids: tuple[int, ...] = OPENDSM_DEFAULT_TREATMENT_IDS,
) -> list[dict[str, object]]:
    """Extract full-year daily baseline/reporting CSVs (°C weather) from OpenDSM Parquet.

    Mirrors ``opendsm.common.test_data._load_time_series_data`` by shifting the
    reporting period forward by 365 days relative to the baseline period.
    """
    import pandas as pd  # type: ignore[import-untyped]

    df = pd.read_parquet(parquet_path, engine="pyarrow").reset_index()
    if "datetime" not in df.columns or "id" not in df.columns:
        raise ValueError(f"Unexpected OpenDSM Parquet schema in {parquet_path}: {list(df.columns)}")

    dt_series = pd.to_datetime(df["datetime"])
    if dt_series.dt.tz is None:
        dt_series = dt_series.dt.tz_localize("UTC")
    else:
        dt_series = dt_series.dt.tz_convert("UTC")
    df["datetime"] = dt_series

    out_dir.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, object]] = []
    available_ids = set(df["id"].unique().tolist())

    for meter_id in meter_ids:
        if meter_id not in available_ids:
            raise ValueError(f"OpenDSM meter_id={meter_id} not found in {parquet_path}")
        sub = df[df["id"] == meter_id].set_index("datetime").sort_index()
        temp_c = ((sub["temperature"].resample("D").mean() - 32.0) * 5.0) / 9.0
        base_kwh = sub["observed_baseline"].resample("D").sum()
        rep_kwh = sub["observed_reporting"].resample("D").sum()

        base_df = pd.DataFrame({"kwh": base_kwh, "outdoor_temp_c": temp_c}).dropna()
        rep_df = pd.DataFrame({"kwh": rep_kwh, "outdoor_temp_c": temp_c}).dropna()
        rep_df.index = rep_df.index + pd.Timedelta(days=365)

        base_path = out_dir / f"daily_opendsm_{meter_id}_baseline.csv"
        rep_path = out_dir / f"daily_opendsm_{meter_id}_reporting.csv"

        base_out = base_df.copy()
        base_out.insert(0, "date", base_out.index.strftime("%Y-%m-%d"))
        base_out.to_csv(base_path, index=False)

        rep_out = rep_df.copy()
        rep_out.insert(0, "date", rep_out.index.strftime("%Y-%m-%d"))
        rep_out.to_csv(rep_path, index=False)

        records.append(
            {
                "meter_id": meter_id,
                "baseline": {
                    "path": str(base_path),
                    "periods": int(len(base_out)),
                    "start": str(base_out["date"].iloc[0]),
                    "end": str(base_out["date"].iloc[-1]),
                },
                "reporting": {
                    "path": str(rep_path),
                    "periods": int(len(rep_out)),
                    "start": str(rep_out["date"].iloc[0]),
                    "end": str(rep_out["date"].iloc[-1]),
                },
            }
        )

    return records


def fetch_and_prep_opendsm(
    *,
    raw_base: Path | None = None,
    cache_base: Path | None = None,
    include_parquet: bool = True,
    meter_ids: tuple[int, ...] = OPENDSM_DEFAULT_TREATMENT_IDS,
    prep_only: bool = False,
    dry_run: bool = False,
    overwrite: bool = False,
) -> dict[str, object]:
    """Download OpenDSM CSV fixture and full-year Parquet treatment meters."""
    target_raw = raw_dir("opendsm", raw_base)
    target_cache = cache_dir("opendsm", cache_base)

    has_opendsm = importlib.util.find_spec("opendsm") is not None
    has_pyarrow = importlib.util.find_spec("pyarrow") is not None
    has_pandas = importlib.util.find_spec("pandas") is not None

    if dry_run:
        files = [
            {
                "name": OPENDSM_CSV_FIXTURE.name,
                "url": OPENDSM_CSV_FIXTURE.url,
                "dest": str(target_raw / OPENDSM_CSV_FIXTURE.relative_path),
                "expected_bytes": OPENDSM_CSV_FIXTURE.expected_bytes,
            }
        ]
        if include_parquet:
            files.append(
                {
                    "name": OPENDSM_HOURLY_PARQUET.name,
                    "url": OPENDSM_HOURLY_PARQUET.url,
                    "dest": str(target_raw / OPENDSM_HOURLY_PARQUET.relative_path),
                    "expected_bytes": OPENDSM_HOURLY_PARQUET.expected_bytes,
                }
            )
        return {
            "dataset": "opendsm",
            "dry_run": True,
            "opendsm_installed": has_opendsm,
            "pyarrow_installed": has_pyarrow,
            "meter_ids": list(meter_ids),
            "files": files,
        }

    csv_dest = target_raw / OPENDSM_CSV_FIXTURE.relative_path
    if not prep_only:
        download_file(
            OPENDSM_CSV_FIXTURE.url,
            csv_dest,
            expected_bytes=OPENDSM_CSV_FIXTURE.expected_bytes,
            overwrite=overwrite,
        )

    parquet_info: dict[str, object] | None = None
    treatment_meters: list[dict[str, object]] = []
    if include_parquet:
        parquet_dest = target_raw / OPENDSM_HOURLY_PARQUET.relative_path
        if not prep_only:
            download_file(
                OPENDSM_HOURLY_PARQUET.url,
                parquet_dest,
                expected_bytes=OPENDSM_HOURLY_PARQUET.expected_bytes,
                overwrite=overwrite,
            )
        parquet_info = {
            "path": str(parquet_dest),
            "bytes": parquet_dest.stat().st_size if parquet_dest.exists() else None,
        }
        if parquet_dest.exists() and has_pyarrow and has_pandas:
            treatment_meters = prep_opendsm_treatment_meters(
                parquet_dest,
                target_cache,
                meter_ids=meter_ids,
            )

    manifest: dict[str, object] = {
        "dataset": "opendsm",
        "license": "Apache-2.0",
        "source_url": OPENDSM_HOURLY_PARQUET.url,
        "opendsm_installed": has_opendsm,
        "pyarrow_installed": has_pyarrow,
        "csv_fixture": _summarize_csv(csv_dest),
        "hourly_parquet": parquet_info,
        "treatment_meters": treatment_meters,
        "note": (
            "Full-year (365-day) NREL ComStock treatment meters from opendsm/opendsm "
            "hourly_data_0.parquet back Eval 1 true retrofit savings verification."
        ),
    }
    target_cache.mkdir(parents=True, exist_ok=True)
    (target_cache / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fetch OpenDSM reference test fixtures.")
    parser.add_argument(
        "--include-parquet",
        action="store_true",
        default=True,
        help="Download and prepare hourly_data_0.parquet (enabled by default).",
    )
    parser.add_argument(
        "--csv-only",
        action="store_true",
        help="Skip downloading 7.4 MB hourly_data_0.parquet; fetch lightweight CSV fixture only.",
    )
    parser.add_argument(
        "--meters",
        nargs="+",
        type=int,
        default=list(OPENDSM_DEFAULT_TREATMENT_IDS),
        help="OpenDSM meter IDs to extract into daily baseline/reporting CSVs.",
    )
    parser.add_argument(
        "--prep-only",
        action="store_true",
        help="Skip downloading; inspect/prep existing raw files.",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Print endpoints and paths without downloading."
    )
    parser.add_argument("--overwrite", action="store_true", help="Re-download existing raw files.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    result = fetch_and_prep_opendsm(
        include_parquet=not args.csv_only,
        meter_ids=tuple(args.meters),
        prep_only=args.prep_only,
        dry_run=args.dry_run,
        overwrite=args.overwrite,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
