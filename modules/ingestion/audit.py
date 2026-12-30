"""Append-only audit trail builder emitting frozen TransformationRecord items."""

from __future__ import annotations

from typing import TYPE_CHECKING

from contracts import TransformationRecord

if TYPE_CHECKING:
    from modules.ingestion.pii_scrubber import PiiTokenizer


class AuditTrailBuilder:
    """Collects immutable audit-trail entries for every ingestion transformation."""

    def __init__(self, *, pii_tokenizer: PiiTokenizer | None = None) -> None:
        self._records: list[TransformationRecord] = []
        self._pii_tokenizer = pii_tokenizer

    @property
    def pii_tokenizer(self) -> PiiTokenizer | None:
        """Return the active PII tokenizer attached to this audit trail, if any."""
        return self._pii_tokenizer

    def _scrub(self, text: str) -> str:
        if self._pii_tokenizer is None:
            return text
        return self._pii_tokenizer.scrub_text(text)

    def _scrub_opt(self, text: str | None) -> str | None:
        if text is None or self._pii_tokenizer is None:
            return text
        return self._pii_tokenizer.scrub_text(text)

    def record(
        self,
        step: str,
        description: str,
        *,
        source_field: str | None = None,
        target_field: str | None = None,
        conversion_factor: float | None = None,
        affected_rows: int = 0,
    ) -> None:
        """Append a validated TransformationRecord to the audit trail."""
        self._records.append(
            TransformationRecord(
                step=step,
                description=self._scrub(description),
                source_field=self._scrub_opt(source_field),
                target_field=self._scrub_opt(target_field),
                conversion_factor=conversion_factor,
                affected_rows=affected_rows,
            )
        )

    def build(self) -> tuple[TransformationRecord, ...]:
        """Return an immutable snapshot of all recorded transformations."""
        return tuple(self._records)
