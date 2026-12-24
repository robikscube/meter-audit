"""Append-only audit trail builder emitting frozen TransformationRecord items."""

from __future__ import annotations

from contracts import TransformationRecord


class AuditTrailBuilder:
    """Collects immutable audit-trail entries for every ingestion transformation."""

    def __init__(self) -> None:
        self._records: list[TransformationRecord] = []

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
                description=description,
                source_field=source_field,
                target_field=target_field,
                conversion_factor=conversion_factor,
                affected_rows=affected_rows,
            )
        )

    def build(self) -> tuple[TransformationRecord, ...]:
        """Return an immutable snapshot of all recorded transformations."""
        return tuple(self._records)
