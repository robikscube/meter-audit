"""Discovery of pre-loaded real public datasets under evals/datasets/cache/."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

from contracts import Granularity, ModelType

DEFAULT_CACHE_ROOT: Final[Path] = Path("evals") / "datasets" / "cache"


class PresetDataset(BaseModel):
    """Metadata describing one pre-loaded real-data demo scenario."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_id: str
    label: str
    group: Literal["syracuse", "opendsm", "bdg2", "rmv2"]
    description: str
    pre_csv: str
    post_csv: str
    pre_start: str
    pre_end: str
    post_start: str
    post_end: str
    granularity: Granularity
    model_type: ModelType
    value_column: str
    latitude: float | None = None
    longitude: float | None = None
    bundled_weather_col: str | None = "outdoor_temp_c"
    default_weather_mode: Literal["mcp_weather", "bundled"] = "mcp_weather"
    ready: bool = True


def _next_day_iso(raw_iso: str) -> str:
    return (date.fromisoformat(raw_iso) + timedelta(days=1)).isoformat()


def _discover_syracuse(cache_root: Path) -> list[PresetDataset]:
    manifest_path = cache_root / "syracuse" / "manifest.json"
    if not manifest_path.exists():
        return []
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    by_unit: dict[str, dict[str, dict[str, object]]] = {}
    for rec in manifest.get("records", []):
        by_unit.setdefault(str(rec["unit_id"]), {})[str(rec["period"])] = rec

    presets: list[PresetDataset] = []
    for unit_id, periods in sorted(by_unit.items()):
        if "before" not in periods or "after" not in periods:
            continue
        pre_daily = periods["before"]["daily"]
        post_daily = periods["after"]["daily"]
        assert isinstance(pre_daily, dict) and isinstance(post_daily, dict)
        pre_path = Path(str(pre_daily["path"]))
        post_path = Path(str(post_daily["path"]))
        ready = pre_path.exists() and post_path.exists()
        for channel, label_suffix, desc in (
            ("hvac_kwh", "HVAC (Retrofitted)", "Baseboard → air-source heat pump + envelope"),
            ("non_hvac_kwh", "Non-HVAC (Control)", "Unretrofitted plug-load control channel"),
        ):
            presets.append(
                PresetDataset(
                    dataset_id=f"syracuse_{unit_id}_{channel}",
                    label=f"Syracuse {unit_id} — {label_suffix}",
                    group="syracuse",
                    description=f"Nature Scientific Data 2025 dormitory unit {unit_id}: {desc}.",
                    pre_csv=str(pre_path),
                    post_csv=str(post_path),
                    pre_start=str(pre_daily["start"]),
                    pre_end=_next_day_iso(str(pre_daily["end"])),
                    post_start=str(post_daily["start"]),
                    post_end=_next_day_iso(str(post_daily["end"])),
                    granularity=Granularity.DAILY,
                    model_type=ModelType.CALTRACK_DAILY,
                    value_column=channel,
                    latitude=43.0392,
                    longitude=-76.1351,
                    bundled_weather_col="outdoor_temp_c",
                    default_weather_mode="bundled",
                    ready=ready,
                )
            )
    return presets


def _discover_bdg2(cache_root: Path) -> list[PresetDataset]:
    manifest_path = cache_root / "bdg2" / "manifest.json"
    if not manifest_path.exists():
        return []
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    presets: list[PresetDataset] = []
    for rec in manifest.get("buildings", []):
        meta = rec["metadata"]
        bid = str(meta["building_id"])
        d16 = rec["daily_2016"]
        d17 = rec["daily_2017"]
        pre_path = Path(str(d16["path"]))
        post_path = Path(str(d17["path"]))
        presets.append(
            PresetDataset(
                dataset_id=f"bdg2_{bid}",
                label=f"BDG2 {bid} (No-Retrofit Control)",
                group="bdg2",
                description=(
                    f"{meta.get('primaryspaceusage', 'Commercial')} building "
                    f"(site {meta.get('site_id', '')}): 2016 baseline vs. 2017 actuals."
                ),
                pre_csv=str(pre_path),
                post_csv=str(post_path),
                pre_start=str(d16["start"]),
                pre_end=_next_day_iso(str(d16["end"])),
                post_start=str(d17["start"]),
                post_end=_next_day_iso(str(d17["end"])),
                granularity=Granularity.DAILY,
                model_type=ModelType.CALTRACK_DAILY,
                value_column="kwh",
                latitude=float(meta["lat"]),
                longitude=float(meta["lng"]),
                bundled_weather_col="outdoor_temp_c",
                default_weather_mode="bundled",
                ready=pre_path.exists() and post_path.exists(),
            )
        )
    for rec in manifest.get("v2_nre_staging", []):
        meta = rec["metadata"]
        bid = str(meta["building_id"])
        d16 = rec["daily_2016"]
        d17 = rec["daily_2017"]
        pre_path = Path(str(d16["path"]))
        post_path = Path(str(d17["path"]))
        presets.append(
            PresetDataset(
                dataset_id=f"bdg2_{bid}",
                label=f"BDG2 {bid} (V2 NRE Change-Point Demo)",
                group="bdg2",
                description=(
                    f"{meta.get('primaryspaceusage', 'Commercial')} building "
                    f"(site {meta.get('site_id', '')}): staged non-routine load shift "
                    "(2016 vs. 2017)."
                ),
                pre_csv=str(pre_path),
                post_csv=str(post_path),
                pre_start=str(d16["start"]),
                pre_end=_next_day_iso(str(d16["end"])),
                post_start=str(d17["start"]),
                post_end=_next_day_iso(str(d17["end"])),
                granularity=Granularity.DAILY,
                model_type=ModelType.CALTRACK_DAILY,
                value_column="kwh",
                latitude=float(meta["lat"]),
                longitude=float(meta["lng"]),
                bundled_weather_col="outdoor_temp_c",
                default_weather_mode="bundled",
                ready=pre_path.exists() and post_path.exists(),
            )
        )
    return presets


def _discover_rmv2(cache_root: Path) -> list[PresetDataset]:
    manifest_path = cache_root / "rmv2" / "manifest.json"
    if not manifest_path.exists():
        return []
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    presets: list[PresetDataset] = []
    for rec in manifest.get("records", []):
        bnum = rec["building_num"]
        pre_daily = rec["pre"]["daily"]
        post_daily = rec["post"]["daily"]
        pre_path = Path(str(pre_daily["path"]))
        post_path = Path(str(post_daily["path"]))
        presets.append(
            PresetDataset(
                dataset_id=f"rmv2_{bnum}",
                label=f"LBNL RMV2.0 Sample #{bnum} (Reference)",
                group="rmv2",
                description="Official LBNL RMV2.0 daily-aggregated pre/post reference fixture.",
                pre_csv=str(pre_path),
                post_csv=str(post_path),
                pre_start=str(pre_daily["start"]),
                pre_end=_next_day_iso(str(pre_daily["end"])),
                post_start=str(post_daily["start"]),
                post_end=_next_day_iso(str(post_daily["end"])),
                granularity=Granularity.DAILY,
                model_type=ModelType.CALTRACK_DAILY,
                value_column="kwh",
                latitude=None,
                longitude=None,
                bundled_weather_col="outdoor_temp_c",
                default_weather_mode="bundled",
                ready=pre_path.exists() and post_path.exists(),
            )
        )
    return presets


def _discover_opendsm(cache_root: Path) -> list[PresetDataset]:
    manifest_path = cache_root / "opendsm" / "manifest.json"
    if not manifest_path.exists():
        return []
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    presets: list[PresetDataset] = []
    for rec in manifest.get("treatment_meters", []):
        meter_id = rec["meter_id"]
        pre_info = rec["baseline"]
        post_info = rec["reporting"]
        pre_path = Path(str(pre_info["path"]))
        post_path = Path(str(post_info["path"]))
        presets.append(
            PresetDataset(
                dataset_id=f"opendsm_{meter_id}",
                label=f"OpenDSM ComStock #{meter_id} (Full-Year Retrofit)",
                group="opendsm",
                description=(
                    f"OpenDSM hourly_data_0.parquet meter {meter_id}: "
                    "365-day baseline vs. 365-day post-retrofit."
                ),
                pre_csv=str(pre_path),
                post_csv=str(post_path),
                pre_start=str(pre_info["start"]),
                pre_end=_next_day_iso(str(pre_info["end"])),
                post_start=str(post_info["start"]),
                post_end=_next_day_iso(str(post_info["end"])),
                granularity=Granularity.DAILY,
                model_type=ModelType.CALTRACK_DAILY,
                value_column="kwh",
                latitude=None,
                longitude=None,
                bundled_weather_col="outdoor_temp_c",
                default_weather_mode="bundled",
                ready=pre_path.exists() and post_path.exists(),
            )
        )
    return presets


def discover_presets(cache_root: Path = DEFAULT_CACHE_ROOT) -> list[PresetDataset]:
    """Return all prepared real public datasets found under ``cache_root``."""
    return [
        *_discover_opendsm(cache_root),
        *_discover_syracuse(cache_root),
        *_discover_bdg2(cache_root),
        *_discover_rmv2(cache_root),
    ]


def find_preset(dataset_id: str, cache_root: Path = DEFAULT_CACHE_ROOT) -> PresetDataset | None:
    """Lookup one preset dataset by ``dataset_id``."""
    for preset in discover_presets(cache_root):
        if preset.dataset_id == dataset_id:
            return preset
    return None
