"""Audit-log helpers.

All modifications the agent makes to incoming data must be recorded here so
that the downstream analyst can see *what changed, why, and with what
confidence*. Nothing is ever silently fixed.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional


ISSUE_CATEGORIES = {
    "column_naming",
    "value_standardisation",
    "formatting",
    "missing_data",
    "date_format",
    "duplicate",
    "grain_mismatch",
    "legacy_code",
    "cross_system",
    "schema_drift",
    "validation",
}


@dataclass
class DQIssue:
    ingestion_id: str
    source_file: str
    source_worksheet: str
    row_index: int
    issue_category: str
    field: str
    original_value: str
    resolution_applied: str
    new_value: str
    confidence: str
    status: str           # "auto-fixed" | "flagged" | "rejected"
    logged_at: str = field(default_factory=lambda: _now_iso())

    def to_row(self) -> dict[str, str]:
        if self.issue_category not in ISSUE_CATEGORIES:
            raise ValueError(
                f"Unknown issue_category '{self.issue_category}'. "
                f"Expected one of {sorted(ISSUE_CATEGORIES)}."
            )
        if self.confidence not in {"high", "medium", "low"}:
            raise ValueError(f"Invalid confidence '{self.confidence}'.")
        if self.status not in {"auto-fixed", "flagged", "rejected"}:
            raise ValueError(f"Invalid status '{self.status}'.")
        return {
            "logged_at": self.logged_at,
            "ingestion_id": self.ingestion_id,
            "source_file": self.source_file,
            "source_worksheet": self.source_worksheet,
            "row_index": str(self.row_index),
            "issue_category": self.issue_category,
            "field": self.field,
            "original_value": "" if self.original_value is None else str(self.original_value),
            "resolution_applied": self.resolution_applied,
            "new_value": "" if self.new_value is None else str(self.new_value),
            "confidence": self.confidence,
            "status": self.status,
        }


@dataclass
class IngestionRecord:
    ingestion_id: str
    filename: str
    worksheet: str
    raw_rows: int
    accepted_rows: int
    rejected_rows: int
    flagged_rows: int
    status: str       # "success" | "partial" | "failed"
    notes: str = ""
    ingested_at: str = field(default_factory=lambda: _now_iso())

    def to_row(self) -> dict[str, str]:
        return {
            "ingestion_id": self.ingestion_id,
            "filename": self.filename,
            "worksheet": self.worksheet,
            "ingested_at": self.ingested_at,
            "raw_rows": str(self.raw_rows),
            "accepted_rows": str(self.accepted_rows),
            "rejected_rows": str(self.rejected_rows),
            "flagged_rows": str(self.flagged_rows),
            "status": self.status,
            "notes": self.notes,
        }


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def make_ingestion_id(filename: str, worksheet: Optional[str] = None) -> str:
    """A human-readable, deterministic-ish ingestion id.

    Example: ``2026-04-15T21-03-00Z__ports_march.xlsx__Sheet1``
    """
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
    base = filename
    if worksheet:
        return f"{ts}__{base}__{worksheet}"
    return f"{ts}__{base}"
