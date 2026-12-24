"""Structured exception hierarchy for meter data ingestion."""

from __future__ import annotations


class IngestionError(Exception):
    """Base exception for all meter-ingestion failures."""


class FileLoadError(IngestionError):
    """Raised when a meter file cannot be located, read, decoded, or parsed."""


class SchemaMappingError(IngestionError):
    """Raised when required meter columns are missing, ambiguous, or invalidly hinted."""


class TimestampNormalizationError(IngestionError):
    """Raised when timestamps, timezones, duplicates, or granularity fail validation."""


class UnsupportedUnitError(IngestionError):
    """Raised when a unit is missing, unknown, or incompatible with energy consumption."""
