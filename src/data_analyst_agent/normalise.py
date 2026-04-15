"""Normalisation and standardisation utilities.

These functions are pure and deterministic. They are used by the ingestion
pipeline to map incoming column names and cell values to their canonical forms
defined in the Schema_Registry and Reference_Mappings sheets.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

import pandas as pd


_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def normalise_token(value: str) -> str:
    """Lower-case, trim, collapse non-alphanumerics to single underscores.

    Used to compare incoming column names / values to the lookup tables without
    being sensitive to punctuation, case, or spacing.
    """
    if value is None:
        return ""
    s = str(value).strip().lower()
    s = _NON_ALNUM.sub("_", s)
    return s.strip("_")


def normalise_cell(value) -> str:
    """Convert any cell value to a clean, trimmed string.

    - None / NaN → ""
    - Collapses internal whitespace runs to a single space
    """
    if value is None:
        return ""
    try:
        if pd.isna(value):  # handles NaN, NaT
            return ""
    except (TypeError, ValueError):
        pass
    s = str(value).strip()
    s = re.sub(r"\s+", " ", s)
    return s


# ---- Column mapping ---------------------------------------------------------


@dataclass
class ColumnResolution:
    incoming: str
    canonical: Optional[str]
    confidence: str  # "high" | "medium" | "low" | "none"
    reason: str


def build_column_lookup(mappings: pd.DataFrame) -> dict[str, str]:
    """Return a dict of normalised-source → canonical for mapping_type='column'."""
    out: dict[str, str] = {}
    if mappings.empty:
        return out
    cols = mappings[mappings["mapping_type"] == "column"]
    for _, row in cols.iterrows():
        key = normalise_token(row["source_value"])
        if key and row["canonical_value"]:
            out[key] = str(row["canonical_value"]).strip()
    return out


def resolve_column(
    incoming_header: str,
    canonical_columns: set[str],
    column_lookup: dict[str, str],
) -> ColumnResolution:
    """Resolve a single incoming header to a canonical column name.

    Deterministic priority order:
      1. Exact match to a canonical name → high confidence.
      2. Normalised-token match to a canonical name → high confidence.
      3. Match in the Reference_Mappings column lookup → high confidence.
      4. No match → none.
    """
    if not incoming_header or not str(incoming_header).strip():
        return ColumnResolution(incoming_header, None, "none", "Empty header.")

    raw = str(incoming_header).strip()
    if raw in canonical_columns:
        return ColumnResolution(raw, raw, "high", "Exact canonical name.")

    token = normalise_token(raw)
    if token in canonical_columns:
        return ColumnResolution(raw, token, "high", "Normalised canonical match.")

    if token in column_lookup:
        canonical = column_lookup[token]
        if canonical in canonical_columns:
            return ColumnResolution(
                raw, canonical, "high", "Explicit reference mapping."
            )
        return ColumnResolution(
            raw,
            canonical,
            "medium",
            f"Mapping targets '{canonical}' which is not in the registry.",
        )

    return ColumnResolution(
        raw, None, "none", "No canonical target found — column will be dropped."
    )


# ---- Value mapping ----------------------------------------------------------


@dataclass
class ValueResolution:
    canonical: str
    confidence: str  # "high" | "medium" | "low"
    reason: str
    changed: bool


def build_value_lookup(mappings: pd.DataFrame) -> dict[tuple[str, str], str]:
    """Return a dict of (canonical_column, normalised_source) → canonical_value."""
    out: dict[tuple[str, str], str] = {}
    if mappings.empty:
        return out
    vals = mappings[mappings["mapping_type"] == "value"]
    for _, row in vals.iterrows():
        scope = str(row["scope"]).strip()
        key = normalise_token(row["source_value"])
        if scope and key and row["canonical_value"] != "":
            out[(scope, key)] = str(row["canonical_value"]).strip()
    return out


def resolve_value(
    column: str,
    value: str,
    accepted_values: Optional[list[str]],
    value_lookup: dict[tuple[str, str], str],
) -> ValueResolution:
    """Resolve a single cell value against accepted values and the lookup."""
    cleaned = normalise_cell(value)
    if cleaned == "":
        return ValueResolution("", "high", "Empty value preserved.", changed=False)

    token = normalise_token(cleaned)
    original_str = "" if value is None else str(value)

    # 1. Already canonical (only meaningful when the field is constrained).
    if accepted_values:
        for av in accepted_values:
            if normalise_token(av) == token:
                return ValueResolution(
                    av, "high", "Already canonical.", changed=av != original_str
                )

    # 2. Explicit value mapping — always consulted, even for free-text fields.
    mapped = value_lookup.get((column, token))
    if mapped is not None:
        return ValueResolution(
            mapped,
            "high",
            "Mapped via Reference_Mappings.",
            changed=mapped != original_str,
        )

    # 3. No accepted-values constraint — accept as trimmed string.
    if not accepted_values:
        return ValueResolution(
            cleaned,
            "high",
            "Free-text value, whitespace normalised.",
            changed=cleaned != original_str,
        )

    # 4. Out-of-vocabulary for a constrained field.
    return ValueResolution(
        cleaned,
        "low",
        f"Value '{cleaned}' is not in accepted set: {accepted_values}",
        changed=False,
    )
