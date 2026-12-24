"""Unified CLI orchestrator for fetching and preparing eval datasets."""

from __future__ import annotations

import argparse
import json

from evals.datasets.fetch_bdg2 import fetch_and_prep_bdg2
from evals.datasets.fetch_opendsm import fetch_and_prep_opendsm
from evals.datasets.fetch_rmv2 import fetch_and_prep_rmv2
from evals.datasets.fetch_syracuse import fetch_and_prep_syracuse

ALL_DATASETS = ("syracuse", "bdg2", "rmv2", "opendsm")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch and prepare one or more real M&V 2.0 eval datasets."
    )
    parser.add_argument(
        "--datasets",
        nargs="+",
        default=["rmv2", "opendsm"],
        help=f"Datasets to fetch/prep: 'all' or subset of {list(ALL_DATASETS)}.",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Print all upstream endpoints without downloading."
    )
    parser.add_argument(
        "--prep-only", action="store_true", help="Skip downloading; aggregate existing raw files."
    )
    parser.add_argument("--overwrite", action="store_true", help="Re-download existing raw files.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    selected = list(ALL_DATASETS) if "all" in args.datasets else args.datasets
    unknown = sorted(set(selected) - set(ALL_DATASETS))
    if unknown:
        raise ValueError(f"Unknown dataset names: {unknown}; valid={list(ALL_DATASETS)}")

    results: dict[str, object] = {}
    for name in selected:
        if name == "syracuse":
            results[name] = fetch_and_prep_syracuse(
                dry_run=args.dry_run, prep_only=args.prep_only, overwrite=args.overwrite
            )
        elif name == "bdg2":
            results[name] = fetch_and_prep_bdg2(
                dry_run=args.dry_run, prep_only=args.prep_only, overwrite=args.overwrite
            )
        elif name == "rmv2":
            results[name] = fetch_and_prep_rmv2(
                dry_run=args.dry_run, prep_only=args.prep_only, overwrite=args.overwrite
            )
        elif name == "opendsm":
            results[name] = fetch_and_prep_opendsm(
                dry_run=args.dry_run, prep_only=args.prep_only, overwrite=args.overwrite
            )

    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
