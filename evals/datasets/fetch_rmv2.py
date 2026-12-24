"""Fetch and prepare LBNL RMV2.0 sample CSV datasets for Eval 3 reference parity."""

from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from evals.datasets.manifest import (
    RMV2_ALL_BUILDINGS,
    RMV2_DEFAULT_BUILDINGS,
    RMV2_HOLIDAYS_FILE,
    cache_dir,
    download_file,
    parse_flexible_timestamp,
    parse_optional_float,
    raw_dir,
    rmv2_building_files,
)


@dataclass
class _HourBucket:
    total_hours: int = 0
    eload_sum: float = 0.0
    eload_count: int = 0
    temp_sum: float = 0.0
    temp_count: int = 0
    missing_hours: int = 0


def _write_agg(path: Path, key_name: str, buckets: dict[str, _HourBucket]) -> dict[str, object]:
    path.parent.mkdir(parents=True, exist_ok=True)
    keys = sorted(buckets.keys())
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[key_name, "kwh", "outdoor_temp_c", "observed_hours", "missing_hours"],
        )
        writer.writeheader()
        for key in keys:
            b = buckets[key]
            writer.writerow(
                {
                    key_name: key,
                    "kwh": f"{b.eload_sum:.6f}" if b.eload_count else "",
                    "outdoor_temp_c": f"{(b.temp_sum / b.temp_count):.4f}" if b.temp_count else "",
                    "observed_hours": b.eload_count,
                    "missing_hours": b.missing_hours,
                }
            )
    return {
        "path": str(path),
        "periods": len(keys),
        "start": keys[0] if keys else None,
        "end": keys[-1] if keys else None,
    }


def _prep_single_csv(
    raw_csv: Path, building_num: int, period: str, out_dir: Path
) -> dict[str, object]:
    daily: dict[str, _HourBucket] = defaultdict(_HourBucket)
    monthly: dict[str, _HourBucket] = defaultdict(_HourBucket)
    total_rows = 0
    bad_rows = 0

    with raw_csv.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        required = {"time", "eload", "Temp"}
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            raise ValueError(f"RMV2.0 CSV missing required columns {sorted(required)} in {raw_csv}")

        for row in reader:
            total_rows += 1
            try:
                dt = parse_flexible_timestamp(row.get("time", ""))
            except ValueError:
                bad_rows += 1
                continue
            eload = parse_optional_float(row.get("eload"))
            temp = parse_optional_float(row.get("Temp"))
            day_key = dt.strftime("%Y-%m-%d")
            month_key = dt.strftime("%Y-%m")
            for b in (daily[day_key], monthly[month_key]):
                b.total_hours += 1
                if eload is not None:
                    b.eload_sum += eload
                    b.eload_count += 1
                else:
                    b.missing_hours += 1
                if temp is not None:
                    b.temp_sum += temp
                    b.temp_count += 1

    return {
        "building_num": building_num,
        "period": period,
        "source_csv": str(raw_csv),
        "total_rows": total_rows,
        "bad_timestamps": bad_rows,
        "daily": _write_agg(out_dir / f"daily_rmv2_{building_num}_{period}.csv", "date", daily),
        "monthly": _write_agg(
            out_dir / f"monthly_rmv2_{building_num}_{period}.csv", "month", monthly
        ),
    }


def prep_rmv2_building(
    pre_csv: Path, post_csv: Path, building_num: int, out_dir: Path
) -> dict[str, object]:
    """Aggregate one RMV2.0 pre/post building pair into daily and monthly CSVs."""
    return {
        "building_num": building_num,
        "pre": _prep_single_csv(pre_csv, building_num, "pre", out_dir),
        "post": _prep_single_csv(post_csv, building_num, "post", out_dir),
    }


def fetch_and_prep_rmv2(
    *,
    buildings: tuple[int, ...] = RMV2_DEFAULT_BUILDINGS,
    raw_base: Path | None = None,
    cache_base: Path | None = None,
    prep_only: bool = False,
    dry_run: bool = False,
    overwrite: bool = False,
) -> dict[str, object]:
    """Download LBNL RMV2.0 sample CSVs and aggregate to daily/monthly formats."""
    target_raw = raw_dir("rmv2", raw_base)
    target_cache = cache_dir("rmv2", cache_base)

    specs = []
    for bnum in buildings:
        pre_spec, post_spec = rmv2_building_files(bnum)
        specs.append((bnum, pre_spec, post_spec))

    if dry_run:
        files = [
            {
                "name": RMV2_HOLIDAYS_FILE.name,
                "url": RMV2_HOLIDAYS_FILE.url,
                "dest": str(target_raw / RMV2_HOLIDAYS_FILE.relative_path),
            }
        ]
        for _, pre_spec, post_spec in specs:
            files.append(
                {
                    "name": pre_spec.name,
                    "url": pre_spec.url,
                    "dest": str(target_raw / pre_spec.relative_path),
                }
            )
            files.append(
                {
                    "name": post_spec.name,
                    "url": post_spec.url,
                    "dest": str(target_raw / post_spec.relative_path),
                }
            )
        return {"dataset": "rmv2", "dry_run": True, "buildings": list(buildings), "files": files}

    if not prep_only:
        download_file(
            RMV2_HOLIDAYS_FILE.url,
            target_raw / RMV2_HOLIDAYS_FILE.relative_path,
            expected_bytes=RMV2_HOLIDAYS_FILE.expected_bytes,
            overwrite=overwrite,
        )
        for _, pre_spec, post_spec in specs:
            download_file(pre_spec.url, target_raw / pre_spec.relative_path, overwrite=overwrite)
            download_file(post_spec.url, target_raw / post_spec.relative_path, overwrite=overwrite)

    records = [
        prep_rmv2_building(
            target_raw / pre_spec.relative_path,
            target_raw / post_spec.relative_path,
            bnum,
            target_cache,
        )
        for bnum, pre_spec, post_spec in specs
    ]

    manifest: dict[str, object] = {
        "dataset": "rmv2",
        "license_note": (
            "LBNL/UC Regents BSD-style with no-endorsement clause (reference fixture only)."
        ),
        "holidays_csv": str(target_raw / RMV2_HOLIDAYS_FILE.relative_path),
        "records": records,
    }
    target_cache.mkdir(parents=True, exist_ok=True)
    (target_cache / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fetch and prepare LBNL RMV2.0 sample data.")
    parser.add_argument(
        "--buildings",
        nargs="+",
        type=int,
        default=list(RMV2_DEFAULT_BUILDINGS),
        help="Building numbers (1, 2, 3).",
    )
    parser.add_argument("--all", action="store_true", help="Fetch all 3 sample buildings.")
    parser.add_argument(
        "--prep-only", action="store_true", help="Skip downloading; aggregate existing raw CSVs."
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Print endpoints and paths without downloading."
    )
    parser.add_argument("--overwrite", action="store_true", help="Re-download existing raw files.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    buildings = RMV2_ALL_BUILDINGS if args.all else tuple(args.buildings)
    result = fetch_and_prep_rmv2(
        buildings=buildings,
        prep_only=args.prep_only,
        dry_run=args.dry_run,
        overwrite=args.overwrite,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
