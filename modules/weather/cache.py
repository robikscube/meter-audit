"""Deterministic atomic local file cache for weather and geocoding responses."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

CACHE_DIR_ENV_VAR = "METER_AUDIT_WEATHER_CACHE_DIR"


def default_cache_dir() -> Path:
    """Return the configured weather cache directory outside the git workspace."""
    override = os.environ.get(CACHE_DIR_ENV_VAR)
    if override and override.strip():
        return Path(override.strip())
    return Path(tempfile.gettempdir()) / "meter-audit" / "weather-cache"


class WeatherFileCache:
    """JSON file cache with SHA-256 keys, optional TTL, and atomic writes."""

    def __init__(
        self,
        cache_dir: Path | str | None = None,
        ttl_seconds: float | None = None,
    ) -> None:
        self._cache_dir = Path(cache_dir) if cache_dir is not None else default_cache_dir()
        if ttl_seconds is not None and ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive when provided.")
        self._ttl_seconds = ttl_seconds

    @property
    def cache_dir(self) -> Path:
        """Root directory where namespaced cache files are stored."""
        return self._cache_dir

    @staticmethod
    def make_key(namespace: str, payload: Mapping[str, object]) -> str:
        """Compute a deterministic SHA-256 hex key from a namespace and payload mapping."""
        canonical = json.dumps(
            {"namespace": namespace, "payload": payload},
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _entry_path(self, namespace: str, key: str) -> Path:
        return self._cache_dir / namespace / f"{key}.json"

    def get(self, namespace: str, key: str) -> dict[str, Any] | None:
        """Return cached JSON object or None on miss, expiry, or corruption."""
        path = self._entry_path(namespace, key)
        if not path.is_file():
            return None
        try:
            raw_text = path.read_text(encoding="utf-8")
            envelope = json.loads(raw_text)
        except (OSError, json.JSONDecodeError):
            return None

        if not isinstance(envelope, dict):
            return None
        cached_at = envelope.get("cached_at_epoch")
        data = envelope.get("data")
        if (
            isinstance(cached_at, bool)
            or not isinstance(cached_at, (int, float))
            or not isinstance(data, dict)
        ):
            return None

        if self._ttl_seconds is not None and (time.time() - float(cached_at)) > self._ttl_seconds:
            return None
        return data

    def set(self, namespace: str, key: str, data: dict[str, Any]) -> Path:
        """Atomically persist a JSON object under the given namespace and key."""
        target = self._entry_path(namespace, key)
        target.parent.mkdir(parents=True, exist_ok=True)
        envelope = {
            "cached_at_epoch": time.time(),
            "data": data,
        }
        serialized = json.dumps(envelope, sort_keys=True, separators=(",", ":"))

        fd, tmp_name = tempfile.mkstemp(
            dir=str(target.parent),
            prefix=f".{key}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(serialized)
            os.replace(tmp_path, target)
        except OSError:
            tmp_path.unlink(missing_ok=True)
            raise
        return target
