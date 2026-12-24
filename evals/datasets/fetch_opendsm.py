"""Fetch OpenDSM built-in reference test fixtures for Eval 3 parity checks."""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
from pathlib import Path

from evals.datasets.manifest import (
    OPENDSM_CSV_FIXTURE,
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


def fetch_and_prep_opendsm(
    *,
    raw_base: Path | None = None,
    cache_base: Path | None = None,
    include_parquet: bool = False,
    prep_only: bool = False,
    dry_run: bool = False,
    overwrite: bool = False,
) -> dict[str, object]:
    """Download lightweight OpenDSM CSV fixture and optionally Parquet tutorial data."""
    target_raw = raw_dir("opendsm", raw_base)
    target_cache = cache_dir("opendsm", cache_base)

    has_opendsm = importlib.util.find_spec("opendsm") is not None
    has_pyarrow = importlib.util.find_spec("pyarrow") is not None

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

    manifest: dict[str, object] = {
        "dataset": "opendsm",
        "license": "Apache-2.0",
        "opendsm_installed": has_opendsm,
        "pyarrow_installed": has_pyarrow,
        "csv_fixture": _summarize_csv(csv_dest),
        "hourly_parquet": parquet_info,
        "note": (
            "Install opendsm[tutorial] (includes pyarrow) to invoke "
            "opendsm.common.test_data.load_test_data() directly for Eval 3."
        ),
    }
    target_cache.mkdir(parents=True, exist_ok=True)
    (target_cache / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fetch OpenDSM reference test fixtures.")
    parser.add_argument("--include-parquet", action="store_true", help="Also download 7.4 MB hourly_data_0.parquet.")
    parser.add_argument("--prep-only", action="store_true", help="Skip downloading; inspect existing raw files.")
    parser.add_argument("--dry-run", action="store_true", help="Print endpoints and paths without downloading.")
    parser.add_argument("--overwrite", action="store_true", help="Re-download existing raw files.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    result = fetch_and_prep_opendsm(
        include_parquet=args.include_parquet,
        prep_only=args.prep_only,
        dry_run=args.dry_run,
        overwrite=args.overwrite,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
