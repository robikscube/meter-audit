"""Fetch and stream-aggregate the Syracuse University Dormitory Retrofit Dataset.

Source: Nature Scientific Data (2025), doi:10.1038/s41597-025-05166-7
Figshare deposit: doi:10.6084/m9.figshare.27155988.v1 (16 CSV files, 1-min resolution).

Important caveat verified in docs/research/evals_research.md:
All 8 dormitory units (341_1..341_8) in Figshare 27155988 underwent the Summer 2022
retrofit. Raw files are segregated into ``before/`` and ``after/`` subdirectories by
Figshare file ID because both periods reuse identical filenames. For zero-synthetic
control checks, preparation extracts real unretrofitted sub-meter control channels
(``non_hvac_kwh = overall_kwh - hvac_kwh`` and ``refrigerator_kwh``) and supports an
optional ``--external-controls-dir`` if separate control buildings are obtained later.
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from evals.datasets.manifest import (
    SYRACUSE_ALL_UNITS,
    SYRACUSE_DEFAULT_UNITS,
    SYRACUSE_DOI,
    SYRACUSE_FIGSHARE_DOI,
    SYRACUSE_FILES,
    SyracuseFileSpec,
    cache_dir,
    download_file,
    parse_flexible_timestamp,
    parse_optional_float,
    raw_dir,
)

TIMESTAMP_COL = "Timestamp"
HVAC_COL = "HVAC_Energy_usage_KWh"
OVERALL_COL = "Overall_Energy_usage_KWh"
REFRIG_COL = "Refrigerator_KWh"
OUTDOOR_TEMP_COL = "Outdoor_Temp_C"


@dataclass
class _Bucket:
    total_rows: int = 0
    hvac_sum: float = 0.0
    hvac_count: int = 0
    overall_sum: float = 0.0
    overall_count: int = 0
    non_hvac_sum: float = 0.0
    non_hvac_count: int = 0
    refrig_sum: float = 0.0
    refrig_count: int = 0
    temp_sum: float = 0.0
    temp_count: int = 0
    missing_hvac: int = 0
    missing_temp: int = 0
    extra: dict[str, int] = field(default_factory=dict)


def _select_specs(units: tuple[str, ...]) -> list[SyracuseFileSpec]:
    unit_set = set(units)
    unknown = sorted(unit_set - set(SYRACUSE_ALL_UNITS))
    if unknown:
        raise ValueError(f"Unknown Syracuse units: {unknown}; valid={SYRACUSE_ALL_UNITS}")
    return [spec for spec in SYRACUSE_FILES if spec.unit_id in unit_set]


def _write_agg_csv(path: Path, key_name: str, buckets: dict[str, _Bucket]) -> dict[str, object]:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        key_name,
        "hvac_kwh",
        "overall_kwh",
        "non_hvac_kwh",
        "refrigerator_kwh",
        "outdoor_temp_c",
        "observed_minutes",
        "missing_hvac_minutes",
        "missing_temp_minutes",
        "hvac_coverage_pct",
    ]
    sorted_keys = sorted(buckets.keys())
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for key in sorted_keys:
            b = buckets[key]
            cov = (b.hvac_count / b.total_rows * 100.0) if b.total_rows else 0.0
            writer.writerow(
                {
                    key_name: key,
                    "hvac_kwh": f"{b.hvac_sum:.6f}" if b.hvac_count else "",
                    "overall_kwh": f"{b.overall_sum:.6f}" if b.overall_count else "",
                    "non_hvac_kwh": f"{b.non_hvac_sum:.6f}" if b.non_hvac_count else "",
                    "refrigerator_kwh": f"{b.refrig_sum:.6f}" if b.refrig_count else "",
                    "outdoor_temp_c": f"{(b.temp_sum / b.temp_count):.4f}" if b.temp_count else "",
                    "observed_minutes": b.hvac_count,
                    "missing_hvac_minutes": b.missing_hvac,
                    "missing_temp_minutes": b.missing_temp,
                    "hvac_coverage_pct": f"{cov:.2f}",
                }
            )
    return {
        "path": str(path),
        "periods": len(sorted_keys),
        "start": sorted_keys[0] if sorted_keys else None,
        "end": sorted_keys[-1] if sorted_keys else None,
    }


def prep_syracuse_unit(
    raw_csv: Path,
    unit_id: str,
    period: str,
    out_dir: Path,
) -> dict[str, object]:
    """Stream-aggregate one 1-minute Syracuse CSV into daily and monthly CSVs."""
    daily: dict[str, _Bucket] = defaultdict(_Bucket)
    monthly: dict[str, _Bucket] = defaultdict(_Bucket)
    total_rows = 0
    bad_timestamps = 0

    with raw_csv.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            raise ValueError(f"Empty CSV header in {raw_csv}")
        required = {TIMESTAMP_COL, HVAC_COL, OVERALL_COL, OUTDOOR_TEMP_COL}
        missing_cols = sorted(required - set(reader.fieldnames))
        if missing_cols:
            raise ValueError(f"Missing required Syracuse columns in {raw_csv}: {missing_cols}")
        has_refrig = REFRIG_COL in reader.fieldnames

        for row in reader:
            total_rows += 1
            raw_ts = row.get(TIMESTAMP_COL, "")
            try:
                ts = parse_flexible_timestamp(raw_ts)
            except ValueError:
                bad_timestamps += 1
                continue

            day_key = ts.strftime("%Y-%m-%d")
            month_key = ts.strftime("%Y-%m")
            hvac = parse_optional_float(row.get(HVAC_COL))
            overall = parse_optional_float(row.get(OVERALL_COL))
            refrig = parse_optional_float(row.get(REFRIG_COL)) if has_refrig else None
            temp = parse_optional_float(row.get(OUTDOOR_TEMP_COL))

            for bucket in (daily[day_key], monthly[month_key]):
                bucket.total_rows += 1
                if hvac is not None:
                    bucket.hvac_sum += hvac
                    bucket.hvac_count += 1
                else:
                    bucket.missing_hvac += 1
                if overall is not None:
                    bucket.overall_sum += overall
                    bucket.overall_count += 1
                if overall is not None and hvac is not None:
                    bucket.non_hvac_sum += overall - hvac
                    bucket.non_hvac_count += 1
                if refrig is not None:
                    bucket.refrig_sum += refrig
                    bucket.refrig_count += 1
                if temp is not None:
                    bucket.temp_sum += temp
                    bucket.temp_count += 1
                else:
                    bucket.missing_temp += 1

    daily_path = out_dir / f"daily_{unit_id}_{period}.csv"
    monthly_path = out_dir / f"monthly_{unit_id}_{period}.csv"
    daily_meta = _write_agg_csv(daily_path, "date", daily)
    monthly_meta = _write_agg_csv(monthly_path, "month", monthly)

    return {
        "unit_id": unit_id,
        "period": period,
        "source_csv": str(raw_csv),
        "total_rows": total_rows,
        "bad_timestamps": bad_timestamps,
        "retrofitted_channels": ["hvac_kwh", "overall_kwh"],
        "control_channels": ["non_hvac_kwh", "refrigerator_kwh"],
        "daily": daily_meta,
        "monthly": monthly_meta,
    }


def fetch_and_prep_syracuse(
    *,
    units: tuple[str, ...] = SYRACUSE_DEFAULT_UNITS,
    raw_base: Path | None = None,
    cache_base: Path | None = None,
    prep_only: bool = False,
    dry_run: bool = False,
    overwrite: bool = False,
    external_controls_dir: Path | None = None,
) -> dict[str, object]:
    """Download and prepare selected Syracuse dormitory retrofit units."""
    specs = _select_specs(units)
    target_raw = raw_dir("syracuse", raw_base)
    target_cache = cache_dir("syracuse", cache_base)

    if dry_run:
        return {
            "dataset": "syracuse",
            "doi": SYRACUSE_DOI,
            "figshare_doi": SYRACUSE_FIGSHARE_DOI,
            "dry_run": True,
            "files": [
                {
                    "unit_id": s.unit_id,
                    "period": s.period,
                    "file_id": s.file_id,
                    "url": s.url,
                    "dest": str(target_raw / s.relative_path),
                    "expected_bytes": s.expected_bytes,
                    "expected_md5": s.expected_md5,
                }
                for s in specs
            ],
        }

    records: list[dict[str, object]] = []
    for spec in specs:
        dest = target_raw / spec.relative_path
        if not prep_only:
            download_file(
                spec.url,
                dest,
                expected_md5=spec.expected_md5,
                expected_bytes=spec.expected_bytes,
                overwrite=overwrite,
                timeout_s=300,
            )
        if not dest.exists():
            raise FileNotFoundError(f"Raw Syracuse file missing: {dest}")
        records.append(prep_syracuse_unit(dest, spec.unit_id, spec.period, target_cache))

    external_controls: list[str] = []
    if external_controls_dir and external_controls_dir.exists():
        external_controls = sorted(str(p) for p in external_controls_dir.glob("*.csv"))

    manifest: dict[str, object] = {
        "dataset": "syracuse",
        "doi": SYRACUSE_DOI,
        "figshare_doi": SYRACUSE_FIGSHARE_DOI,
        "units": list(units),
        "control_note": (
            "All 8 units in Figshare 27155988 were retrofitted in Summer 2022. "
            "Within-building unretrofitted sub-meters (non_hvac_kwh, refrigerator_kwh) "
            "serve as default real control channels; pass --external-controls-dir to "
            "register separate unretrofitted building CSVs from the authors."
        ),
        "external_controls": external_controls,
        "records": records,
    }
    target_cache.mkdir(parents=True, exist_ok=True)
    (target_cache / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch and prepare Syracuse Dormitory Retrofit dataset."
    )
    parser.add_argument(
        "--units",
        nargs="+",
        default=list(SYRACUSE_DEFAULT_UNITS),
        help="Unit IDs (e.g. 341_1 341_2).",
    )
    parser.add_argument(
        "--all", action="store_true", help="Fetch and prep all 8 units (341_1..341_8)."
    )
    parser.add_argument(
        "--prep-only", action="store_true", help="Skip downloading; aggregate existing raw CSVs."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print pinned endpoints and paths without downloading.",
    )
    parser.add_argument("--overwrite", action="store_true", help="Re-download existing raw files.")
    parser.add_argument(
        "--external-controls-dir",
        type=Path,
        default=None,
        help="Optional folder of external control CSVs.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    units = SYRACUSE_ALL_UNITS if args.all else tuple(args.units)
    result = fetch_and_prep_syracuse(
        units=units,
        prep_only=args.prep_only,
        dry_run=args.dry_run,
        overwrite=args.overwrite,
        external_controls_dir=args.external_controls_dir,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
