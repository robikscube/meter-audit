"""Fetch and prepare raw Building Data Genome Project 2 (BDG2) commercial meters.

Uses ``media.githubusercontent.com`` (never ``raw.githubusercontent.com``, which only
serves 133-byte Git LFS pointer stubs) with an optional ``--use-zenodo`` fallback to
Zenodo record ``10.5281/zenodo.3887306``.

Raw hourly CSV extracts preserve exact uncleaned values (blanks, zeros, spikes) so
Eval 2 validates messy-data ingestion, while daily/monthly weather-aligned CSVs feed
Year 1 (2016) vs. Year 2 (2017) zero-savings false-positive checks.
"""

from __future__ import annotations

import argparse
import csv
import json
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evals.datasets.manifest import (
    BDG2_DEFAULT_BUILDINGS,
    BDG2_FILES,
    BDG2_V2_NRE_STAGING_BUILDINGS,
    BDG2_ZENODO_ARCHIVE,
    BDG2_ZENODO_CONCEPT_DOI,
    cache_dir,
    download_file,
    parse_flexible_timestamp,
    parse_optional_float,
    raw_dir,
)


@dataclass
class _AggBucket:
    total_hours: int = 0
    energy_sum: float = 0.0
    energy_count: int = 0
    zero_hours: int = 0
    missing_hours: int = 0
    temp_sum: float = 0.0
    temp_count: int = 0


def _load_metadata(meta_csv: Path, building_ids: tuple[str, ...]) -> dict[str, dict[str, str]]:
    wanted = set(building_ids)
    found: dict[str, dict[str, str]] = {}
    with meta_csv.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            bid = row.get("building_id", "")
            if bid in wanted:
                found[bid] = {
                    "building_id": bid,
                    "site_id": row.get("site_id", ""),
                    "primaryspaceusage": row.get("primaryspaceusage", ""),
                    "sqft": row.get("sqft", ""),
                    "lat": row.get("lat", ""),
                    "lng": row.get("lng", ""),
                    "timezone": row.get("timezone", ""),
                    "electricity": row.get("electricity", ""),
                }
    missing = sorted(wanted - set(found.keys()))
    if missing:
        raise ValueError(f"Requested BDG2 building_ids not found in {meta_csv}: {missing}")
    return found


def _load_site_weather(weather_csv: Path, site_ids: set[str]) -> dict[tuple[str, str], float]:
    """Return mapping ``(site_id, 'YYYY-MM-DD HH:MM:SS') -> airTemperature (°C)``."""
    weather: dict[tuple[str, str], float] = {}
    with weather_csv.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            site = row.get("site_id", "")
            if site not in site_ids:
                continue
            temp = parse_optional_float(row.get("airTemperature"))
            if temp is None:
                continue
            try:
                ts_key = parse_flexible_timestamp(row.get("timestamp", "")).strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
            except ValueError:
                continue
            weather[(site, ts_key)] = temp
    return weather


def _write_period_csv(
    path: Path, key_name: str, buckets: dict[str, _AggBucket]
) -> dict[str, object]:
    path.parent.mkdir(parents=True, exist_ok=True)
    keys = sorted(buckets.keys())
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[
                key_name,
                "kwh",
                "outdoor_temp_c",
                "observed_hours",
                "missing_hours",
                "zero_hours",
                "coverage_pct",
            ],
        )
        writer.writeheader()
        for key in keys:
            b = buckets[key]
            cov = (b.energy_count / b.total_hours * 100.0) if b.total_hours else 0.0
            writer.writerow(
                {
                    key_name: key,
                    "kwh": f"{b.energy_sum:.6f}" if b.energy_count else "",
                    "outdoor_temp_c": f"{(b.temp_sum / b.temp_count):.4f}" if b.temp_count else "",
                    "observed_hours": b.energy_count,
                    "missing_hours": b.missing_hours,
                    "zero_hours": b.zero_hours,
                    "coverage_pct": f"{cov:.2f}",
                }
            )
    return {
        "path": str(path),
        "periods": len(keys),
        "start": keys[0] if keys else None,
        "end": keys[-1] if keys else None,
    }


def prep_bdg2_buildings(
    raw_dir_path: Path,
    out_dir: Path,
    building_ids: tuple[str, ...],
    *,
    nre_staging_ids: tuple[str, ...] = (),
) -> dict[str, object]:
    """Extract raw uncleaned hourly CSVs and Year 1/Year 2 daily/monthly aggregates."""
    meta_csv = raw_dir_path / "metadata.csv"
    weather_csv = raw_dir_path / "weather.csv"
    elec_csv = raw_dir_path / "electricity.csv"

    all_ids = tuple(dict.fromkeys((*building_ids, *nre_staging_ids)))
    meta = _load_metadata(meta_csv, all_ids)
    site_ids = {m["site_id"] for m in meta.values()}
    weather = _load_site_weather(weather_csv, site_ids)

    out_dir.mkdir(parents=True, exist_ok=True)
    hourly_writers: dict[str, Any] = {}
    hourly_handles = []
    daily_by_year: dict[str, dict[str, dict[str, _AggBucket]]] = {
        bid: {"2016": defaultdict(_AggBucket), "2017": defaultdict(_AggBucket)} for bid in all_ids
    }
    monthly_by_year: dict[str, dict[str, dict[str, _AggBucket]]] = {
        bid: {"2016": defaultdict(_AggBucket), "2017": defaultdict(_AggBucket)} for bid in all_ids
    }
    stats: dict[str, dict[str, int]] = {
        bid: {"total_rows": 0, "missing_hours": 0, "zero_hours": 0, "missing_weather_hours": 0}
        for bid in all_ids
    }

    try:
        for bid in all_ids:
            fh = (out_dir / f"raw_hourly_{bid}.csv").open("w", newline="", encoding="utf-8")
            hourly_handles.append(fh)
            writer = csv.writer(fh)
            writer.writerow(["timestamp", "meter_reading_kwh", "outdoor_temp_c"])
            hourly_writers[bid] = writer

        with elec_csv.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            if not reader.fieldnames or "timestamp" not in reader.fieldnames:
                raise ValueError(f"Invalid BDG2 electricity CSV header in {elec_csv}")
            missing_cols = [bid for bid in all_ids if bid not in reader.fieldnames]
            if missing_cols:
                raise ValueError(f"BDG2 buildings absent from {elec_csv}: {missing_cols}")

            for row in reader:
                raw_ts = row.get("timestamp", "")
                try:
                    dt = parse_flexible_timestamp(raw_ts)
                except ValueError:
                    continue
                ts_key = dt.strftime("%Y-%m-%d %H:%M:%S")
                year = dt.strftime("%Y")
                day_key = dt.strftime("%Y-%m-%d")
                month_key = dt.strftime("%Y-%m")

                for bid in all_ids:
                    raw_val = row.get(bid, "")
                    temp = weather.get((meta[bid]["site_id"], ts_key))
                    hourly_writers[bid].writerow(
                        [raw_ts, raw_val, "" if temp is None else f"{temp:.4f}"]
                    )

                    val = parse_optional_float(raw_val)
                    st = stats[bid]
                    st["total_rows"] += 1
                    if val is None:
                        st["missing_hours"] += 1
                    elif val == 0.0:
                        st["zero_hours"] += 1
                    if temp is None:
                        st["missing_weather_hours"] += 1

                    if year in ("2016", "2017"):
                        for b in (
                            daily_by_year[bid][year][day_key],
                            monthly_by_year[bid][year][month_key],
                        ):
                            b.total_hours += 1
                            if val is None:
                                b.missing_hours += 1
                            else:
                                b.energy_sum += val
                                b.energy_count += 1
                                if val == 0.0:
                                    b.zero_hours += 1
                            if temp is not None:
                                b.temp_sum += temp
                                b.temp_count += 1
    finally:
        for fh in hourly_handles:
            fh.close()

    def _build_record(bid: str) -> dict[str, object]:
        return {
            "metadata": meta[bid],
            "quality_stats": stats[bid],
            "raw_hourly_csv": str(out_dir / f"raw_hourly_{bid}.csv"),
            "daily_2016": _write_period_csv(
                out_dir / f"daily_{bid}_2016.csv", "date", daily_by_year[bid]["2016"]
            ),
            "daily_2017": _write_period_csv(
                out_dir / f"daily_{bid}_2017.csv", "date", daily_by_year[bid]["2017"]
            ),
            "monthly_2016": _write_period_csv(
                out_dir / f"monthly_{bid}_2016.csv", "month", monthly_by_year[bid]["2016"]
            ),
            "monthly_2017": _write_period_csv(
                out_dir / f"monthly_{bid}_2017.csv", "month", monthly_by_year[bid]["2017"]
            ),
        }

    building_records = [_build_record(bid) for bid in building_ids]
    nre_staging_records = [_build_record(bid) for bid in nre_staging_ids]

    manifest: dict[str, object] = {
        "dataset": "bdg2",
        "zenodo_concept_doi": BDG2_ZENODO_CONCEPT_DOI,
        "buildings": building_records,
        "v2_nre_staging": nre_staging_records,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def _extract_zenodo_files(archive_path: Path, target_raw: Path) -> None:
    targets = {
        "data/metadata/metadata.csv": "metadata.csv",
        "data/weather/weather.csv": "weather.csv",
        "data/meters/raw/electricity.csv": "electricity.csv",
    }
    with zipfile.ZipFile(archive_path, "r") as zf:
        names = zf.namelist()
        for suffix, out_name in targets.items():
            match = next((n for n in names if n.endswith(suffix)), None)
            if match is None:
                raise FileNotFoundError(
                    f"Expected member ending in {suffix!r} not found in {archive_path}"
                )
            dest = target_raw / out_name
            with zf.open(match) as src, dest.open("wb") as dst:
                while chunk := src.read(1024 * 1024):
                    dst.write(chunk)


def fetch_and_prep_bdg2(
    *,
    building_ids: tuple[str, ...] | None = None,
    raw_base: Path | None = None,
    cache_base: Path | None = None,
    use_zenodo: bool = False,
    prep_only: bool = False,
    dry_run: bool = False,
    overwrite: bool = False,
) -> dict[str, object]:
    """Download BDG2 metadata/weather/electricity files and prepare target buildings."""
    bids = building_ids or tuple(b.building_id for b in BDG2_DEFAULT_BUILDINGS)
    target_raw = raw_dir("bdg2", raw_base)
    target_cache = cache_dir("bdg2", cache_base)

    if dry_run:
        return {
            "dataset": "bdg2",
            "dry_run": True,
            "use_zenodo": use_zenodo,
            "buildings": list(bids),
            "files": [
                {
                    "name": BDG2_ZENODO_ARCHIVE.name,
                    "url": BDG2_ZENODO_ARCHIVE.url,
                    "dest": str(target_raw / BDG2_ZENODO_ARCHIVE.relative_path),
                    "expected_md5": BDG2_ZENODO_ARCHIVE.expected_md5,
                }
            ]
            if use_zenodo
            else [
                {"name": f.name, "url": f.url, "dest": str(target_raw / f.relative_path)}
                for f in BDG2_FILES
            ],
        }

    if not prep_only:
        if use_zenodo:
            zip_dest = target_raw / BDG2_ZENODO_ARCHIVE.relative_path
            download_file(
                BDG2_ZENODO_ARCHIVE.url,
                zip_dest,
                expected_bytes=BDG2_ZENODO_ARCHIVE.expected_bytes,
                expected_md5=BDG2_ZENODO_ARCHIVE.expected_md5,
                overwrite=overwrite,
                timeout_s=600,
            )
            _extract_zenodo_files(zip_dest, target_raw)
        else:
            for spec in BDG2_FILES:
                download_file(
                    spec.url,
                    target_raw / spec.relative_path,
                    reject_git_lfs=spec.reject_git_lfs,
                    overwrite=overwrite,
                    timeout_s=300,
                )

    nre_staging_ids = (
        tuple(b.building_id for b in BDG2_V2_NRE_STAGING_BUILDINGS)
        if building_ids is None
        else ()
    )
    return prep_bdg2_buildings(
        target_raw,
        target_cache,
        bids,
        nre_staging_ids=nre_staging_ids,
    )


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch and prepare BDG2 raw commercial meter data."
    )
    parser.add_argument(
        "--buildings",
        nargs="+",
        default=None,
        help="BDG2 building_id values (defaults to 3 verified US commercial buildings).",
    )
    parser.add_argument(
        "--use-zenodo",
        action="store_true",
        help="Fetch full Zenodo v1.0 zip instead of media.githubusercontent.com.",
    )
    parser.add_argument(
        "--prep-only", action="store_true", help="Skip downloading; process existing raw CSVs."
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Print endpoints and paths without downloading."
    )
    parser.add_argument("--overwrite", action="store_true", help="Re-download existing raw files.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    bids = tuple(args.buildings) if args.buildings else None
    result = fetch_and_prep_bdg2(
        building_ids=bids,
        use_zenodo=args.use_zenodo,
        prep_only=args.prep_only,
        dry_run=args.dry_run,
        overwrite=args.overwrite,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
