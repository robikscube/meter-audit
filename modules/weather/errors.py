"""Typed exceptions raised by the weather retrieval module."""

from __future__ import annotations


class WeatherError(Exception):
    """Base exception for weather module errors."""


class LocationResolutionError(WeatherError):
    """Raised when a postal/ZIP code is invalid or cannot be geocoded."""


class WeatherProviderError(WeatherError):
    """Raised when an upstream weather provider fails or returns invalid data."""
