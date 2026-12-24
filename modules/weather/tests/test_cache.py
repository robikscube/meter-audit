"""Unit tests for WeatherFileCache."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from modules.weather.cache import CACHE_DIR_ENV_VAR, WeatherFileCache, default_cache_dir


def test_default_cache_dir_env_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    custom = tmp_path / "custom-cache"
    monkeypatch.setenv(CACHE_DIR_ENV_VAR, str(custom))
    assert default_cache_dir() == custom


def test_cache_round_trip_and_deterministic_key(tmp_path: Path) -> None:
    cache = WeatherFileCache(cache_dir=tmp_path)
    key_a = cache.make_key("nasa_power", {"b": 2, "a": 1})
    key_b = cache.make_key("nasa_power", {"a": 1, "b": 2})
    assert key_a == key_b

    assert cache.get("nasa_power", key_a) is None
    payload = {"properties": {"parameter": {"T2M": {"20240101": -3.2}}}}
    written_path = cache.set("nasa_power", key_a, payload)
    assert written_path.is_file()
    assert cache.get("nasa_power", key_a) == payload


def test_cache_corrupt_json_returns_none(tmp_path: Path) -> None:
    cache = WeatherFileCache(cache_dir=tmp_path)
    key = cache.make_key("geocode", {"postal_code": "13210"})
    corrupt_path = tmp_path / "geocode" / f"{key}.json"
    corrupt_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_path.write_text("{not valid json", encoding="utf-8")

    assert cache.get("geocode", key) is None


def test_cache_ttl_expiry(tmp_path: Path) -> None:
    cache = WeatherFileCache(cache_dir=tmp_path, ttl_seconds=0.05)
    key = cache.make_key("nasa_power", {"k": "v"})
    cache.set("nasa_power", key, {"ok": True})
    assert cache.get("nasa_power", key) == {"ok": True}

    time.sleep(0.08)
    assert cache.get("nasa_power", key) is None


def test_cache_rejects_non_positive_ttl(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="positive"):
        WeatherFileCache(cache_dir=tmp_path, ttl_seconds=0.0)
