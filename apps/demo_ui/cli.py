"""CLI runner for the meter-audit V1 demo (presets, uploads, or 1-page web UI)."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import uvicorn

from apps.demo_ui.datasets import DEFAULT_CACHE_ROOT, discover_presets, find_preset
from apps.demo_ui.orchestrator import run_mcp_workflow
from apps.demo_ui.web import create_demo_app
from contracts import LocationQuery, ModelType


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="meter-audit V1 demo CLI & 1-page web UI.")
    parser.add_argument("--cache-root", type=Path, default=DEFAULT_CACHE_ROOT)
    parser.add_argument("--list-datasets", action="store_true", help="List prepared real datasets.")
    parser.add_argument("--dataset", type=str, default=None, help="Preset dataset ID to run.")
    parser.add_argument("--pre", type=Path, default=None, help="Custom pre-retrofit CSV/XLSX.")
    parser.add_argument("--post", type=Path, default=None, help="Custom post-retrofit CSV/XLSX.")
    parser.add_argument("--lat", type=float, default=None, help="Latitude for weather lookup.")
    parser.add_argument("--lon", type=float, default=None, help="Longitude for weather lookup.")
    parser.add_argument("--postal-code", type=str, default=None, help="Postal/ZIP code.")
    parser.add_argument(
        "--model-type",
        choices=("caltrack_daily", "caltrack_billing"),
        default="caltrack_daily",
    )
    parser.add_argument(
        "--weather-mode",
        choices=("auto", "mcp_weather", "bundled"),
        default="auto",
        help="Weather source: auto uses preset default, or force mcp_weather/bundled.",
    )
    parser.add_argument("--rate", type=float, default=None, help="Flat electricity rate ($/kWh).")
    parser.add_argument("--co2-factor", type=float, default=None, help="CO₂ factor (kg/kWh).")
    parser.add_argument("--output-json", type=Path, default=None, help="Save JSON output to path.")
    parser.add_argument("--serve", action="store_true", help="Launch 1-page web UI server.")
    parser.add_argument("--host", type=str, default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    if args.serve:
        app = create_demo_app(cache_root=args.cache_root)
        uvicorn.run(app, host=args.host, port=args.port)
        return 0

    if args.list_datasets:
        presets = discover_presets(args.cache_root)
        payload = [json.loads(p.model_dump_json()) for p in presets]
        print(json.dumps(payload, indent=2))
        return 0

    if args.dataset:
        preset = find_preset(args.dataset, args.cache_root)
        if preset is None:
            print(json.dumps({"ok": False, "error_message": f"Unknown dataset: {args.dataset}"}))
            return 2
        weather_mode = (
            preset.default_weather_mode if args.weather_mode == "auto" else args.weather_mode
        )
        loc = (
            LocationQuery(latitude=preset.latitude, longitude=preset.longitude)
            if preset.latitude is not None and preset.longitude is not None
            else None
        )
        result = asyncio.run(
            run_mcp_workflow(
                label=preset.label,
                pre_csv=Path(preset.pre_csv),
                post_csv=Path(preset.post_csv),
                model_type=preset.model_type,
                value_column=preset.value_column,
                location=loc,
                weather_mode=weather_mode,
                bundled_weather_col=preset.bundled_weather_col or "outdoor_temp_c",
                rate_per_kwh=args.rate,
                co2_factor_kg_per_kwh=args.co2_factor,
            )
        )
    elif args.pre and args.post:
        loc = None
        if args.lat is not None and args.lon is not None:
            loc = LocationQuery(latitude=args.lat, longitude=args.lon)
        elif args.postal_code:
            loc = LocationQuery(postal_code=args.postal_code)
        weather_mode = "mcp_weather" if args.weather_mode == "auto" else args.weather_mode
        result = asyncio.run(
            run_mcp_workflow(
                label=f"{args.pre.name} → {args.post.name}",
                pre_csv=args.pre,
                post_csv=args.post,
                model_type=ModelType(args.model_type),
                location=loc,
                weather_mode=weather_mode,
                rate_per_kwh=args.rate,
                co2_factor_kg_per_kwh=args.co2_factor,
            )
        )
    else:
        print("Specify --serve, --list-datasets, --dataset <id>, or --pre/--post files.")
        return 2

    rendered = result.model_dump_json(indent=2)
    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(rendered, encoding="utf-8")
    print(rendered)
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
