"""Structured exception hierarchy for meter data ingestion."""

from __future__ import annotations


class IngestionError(Exception):
    """Base exception for all meter-ingestion failures."""


class FileLoadError(IngestionError):
    """Raised when a meter file cannot be located, read, decoded, or parsed."""


class OfflineOcrModelError(FileLoadError):
    """Raised when offline OCR model assets are missing, corrupt, or fail SHA-256 verification."""


class PdfExtractionError(FileLoadError):
    """Raised when a PDF utility bill cannot be parsed offline or needs human review."""

    def __init__(
        self,
        message: str,
        *,
        needs_human_review: bool = True,
        scanned_pages: tuple[int, ...] = (),
    ) -> None:
        super().__init__(message)
        self.needs_human_review = needs_human_review
        self.scanned_pages = scanned_pages


class SchemaMappingError(IngestionError):
    """Raised when required meter columns are missing, ambiguous, or invalidly hinted."""


class TimestampNormalizationError(IngestionError):
    """Raised when timestamps, timezones, duplicates, or granularity fail validation."""


class UnsupportedUnitError(IngestionError):
    """Raised when a unit is missing, unknown, or incompatible with energy consumption."""
