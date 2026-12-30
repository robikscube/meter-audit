"""Shared bounded retry/backoff HTTP helpers for weather API clients."""

from __future__ import annotations

import ipaddress
import math
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import httpx

from modules.weather.errors import WeatherProviderError

RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
DEFAULT_ALLOWED_WEATHER_HOSTS: frozenset[str] = frozenset(
    {
        "power.larc.nasa.gov",
        "www.ncei.noaa.gov",
        "ncei.noaa.gov",
        "api.weather.gc.ca",
        "re.jrc.ec.europa.eu",
    }
)


def validate_allowed_https_url(
    url: str,
    *,
    allowed_hosts: frozenset[str] = DEFAULT_ALLOWED_WEATHER_HOSTS,
    provider_label: str = "Weather API",
) -> str:
    """Validate an outbound HTTPS URL against a strict host allowlist (SSRF guard)."""
    candidate = url.strip()
    if not candidate:
        raise WeatherProviderError(f"{provider_label} returned an empty URL.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in candidate) or (
        "\\" in candidate
    ):
        raise WeatherProviderError(f"{provider_label} URL contains disallowed characters.")

    parsed = urlsplit(candidate)
    if parsed.scheme.lower() != "https":
        raise WeatherProviderError(
            f"{provider_label} URL scheme '{parsed.scheme or '<none>'}' blocked; HTTPS required."
        )
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise WeatherProviderError(f"{provider_label} URL credentials are not permitted.")
    if parsed.port is not None and parsed.port != 443:
        raise WeatherProviderError(
            f"{provider_label} URL port {parsed.port} blocked; only port 443 allowed."
        )
    hostname = parsed.hostname
    if not hostname:
        raise WeatherProviderError(f"{provider_label} URL is missing a valid hostname.")

    normalized_host = hostname.rstrip(".").lower()
    try:
        ipaddress.ip_address(normalized_host)
    except ValueError:
        pass
    else:
        raise WeatherProviderError(
            f"{provider_label} IP literal host '{normalized_host}' is blocked."
        )

    normalized_allowlist = {host.strip().rstrip(".").lower() for host in allowed_hosts}
    if normalized_host not in normalized_allowlist:
        raise WeatherProviderError(
            f"{provider_label} host '{normalized_host}' is not in the SSRF egress allowlist."
        )
    return candidate


def parse_retry_after(header_value: str | None) -> float | None:
    """Parse a numeric Retry-After header in seconds, or return None."""
    if header_value is None:
        return None
    try:
        delay = float(header_value.strip())
    except ValueError:
        return None
    if not math.isfinite(delay) or delay < 0.0:
        return None
    return delay


def get_with_retries(
    client: httpx.Client,
    url: str,
    *,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    provider_label: str,
    max_retries: int = 3,
    backoff_base_seconds: float = 0.5,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> httpx.Response:
    """Execute an HTTP GET with bounded exponential backoff on transient failures."""
    if max_retries < 0:
        raise ValueError("max_retries must be non-negative.")
    if backoff_base_seconds < 0:
        raise ValueError("backoff_base_seconds must be non-negative.")

    last_error: str | None = None
    for attempt in range(max_retries + 1):
        try:
            response = client.get(url, params=params, headers=headers)
        except httpx.TransportError as exc:
            last_error = f"{provider_label} transport error: {exc}"
            if attempt < max_retries:
                sleep_fn(backoff_base_seconds * (2**attempt))
                continue
            raise WeatherProviderError(last_error) from exc

        if response.status_code == 200:
            return response

        if response.status_code in RETRYABLE_STATUS_CODES:
            last_error = f"{provider_label} returned HTTP {response.status_code}."
            if attempt < max_retries:
                retry_after = parse_retry_after(response.headers.get("Retry-After"))
                delay = (
                    retry_after
                    if retry_after is not None
                    else backoff_base_seconds * (2**attempt)
                )
                sleep_fn(delay)
                continue
            raise WeatherProviderError(last_error)

        raise WeatherProviderError(
            f"{provider_label} request failed with HTTP {response.status_code}."
        )

    raise WeatherProviderError(last_error or f"{provider_label} request failed after retries.")


def get_json_with_retries(
    client: httpx.Client,
    url: str,
    *,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    provider_label: str,
    max_retries: int = 3,
    backoff_base_seconds: float = 0.5,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Execute an HTTP GET expecting a JSON object root with bounded retries."""
    response = get_with_retries(
        client,
        url,
        params=params,
        headers=headers,
        provider_label=provider_label,
        max_retries=max_retries,
        backoff_base_seconds=backoff_base_seconds,
        sleep_fn=sleep_fn,
    )
    try:
        payload = response.json()
    except ValueError as exc:
        raise WeatherProviderError(f"{provider_label} returned invalid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise WeatherProviderError(f"{provider_label} response root must be a JSON object.")
    return payload
