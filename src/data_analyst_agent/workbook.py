"""Master workbook persistence.

The master workbook is a single .xlsx file holding five sheets:
    Master_Data, Schema_Registry, Reference_Mappings, DQ_Issue_Log, Ingestion_Log

Reads and writes are performed atomically (write to a sibling ``.tmp`` then
``os.replace``) so that a crashed write cannot corrupt the authoritative file.

The workbook is treated as append-only from the perspective of Master_Data:
new rows are added, but existing rows are never modified in place.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

import pandas as pd

from .defaults import (
    ALL_SHEETS,
    CANONICAL_SCHEMA,
    DEFAULT_COLUMN_MAPPINGS,
    DEFAULT_VALUE_MAPPINGS,
    DQ_LOG_COLUMNS,
    INGESTION_LOG_COLUMNS,
    METADATA_COLUMNS,
    REFERENCE_MAPPING_COLUMNS,
    SCHEMA_REGISTRY_COLUMNS,
    SHEET_DQ,
    SHEET_INGESTION,
    SHEET_MAPPINGS,
    SHEET_MASTER,
    SHEET_SCHEMA,
)


def _empty_sheets() -> dict[str, pd.DataFrame]:
    """Return fresh DataFrames for every sheet, seeded with defaults."""
    schema_df = pd.DataFrame(list(CANONICAL_SCHEMA), columns=list(SCHEMA_REGISTRY_COLUMNS))

    mapping_rows = list(DEFAULT_COLUMN_MAPPINGS) + list(DEFAULT_VALUE_MAPPINGS)
    mappings_df = pd.DataFrame(mapping_rows, columns=list(REFERENCE_MAPPING_COLUMNS))

    master_columns = [c["column_name"] for c in CANONICAL_SCHEMA] + list(METADATA_COLUMNS)
    master_df = pd.DataFrame(columns=master_columns)

    dq_df = pd.DataFrame(columns=list(DQ_LOG_COLUMNS))
    ingestion_df = pd.DataFrame(columns=list(INGESTION_LOG_COLUMNS))

    return {
        SHEET_MASTER: master_df,
        SHEET_SCHEMA: schema_df,
        SHEET_MAPPINGS: mappings_df,
        SHEET_DQ: dq_df,
        SHEET_INGESTION: ingestion_df,
    }


class MasterWorkbook:
    """A thin, transactional wrapper around the master .xlsx file."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    # ---- lifecycle ----------------------------------------------------------

    def exists(self) -> bool:
        return self.path.exists()

    def initialise(self, *, overwrite: bool = False) -> dict[str, pd.DataFrame]:
        """Create a brand new master workbook seeded with canonical defaults."""
        if self.path.exists() and not overwrite:
            raise FileExistsError(f"Master workbook already exists at {self.path}")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        sheets = _empty_sheets()
        self.save(sheets)
        return sheets

    # ---- I/O ----------------------------------------------------------------

    def load(self) -> dict[str, pd.DataFrame]:
        """Load every sheet. Missing sheets are filled with their canonical skeleton."""
        if not self.path.exists():
            raise FileNotFoundError(
                f"Master workbook not found at {self.path}. "
                "Call initialise_workspace first."
            )

        raw = pd.read_excel(self.path, sheet_name=None, dtype=str)
        sheets: dict[str, pd.DataFrame] = {}
        skeleton = _empty_sheets()
        for name in ALL_SHEETS:
            if name in raw:
                df = raw[name].fillna("")
                # Ensure every expected column exists; tolerate out-of-order cols.
                for col in skeleton[name].columns:
                    if col not in df.columns:
                        df[col] = ""
                # Re-order to canonical order, keeping any extra cols at the end.
                extra = [c for c in df.columns if c not in skeleton[name].columns]
                df = df[list(skeleton[name].columns) + extra]
                sheets[name] = df
            else:
                sheets[name] = skeleton[name].copy()
        return sheets

    def save(self, sheets: dict[str, pd.DataFrame]) -> None:
        """Write all sheets atomically."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        with pd.ExcelWriter(tmp, engine="openpyxl") as writer:
            for name in ALL_SHEETS:
                df = sheets.get(name)
                if df is None:
                    df = _empty_sheets()[name]
                # Ensure string dtype for consistent round-trips.
                df.astype(object).where(df.notna(), "").to_excel(
                    writer, sheet_name=name, index=False
                )
        tmp.replace(self.path)

    # ---- append helpers -----------------------------------------------------

    @staticmethod
    def append_rows(
        sheets: dict[str, pd.DataFrame], sheet: str, rows: Iterable[dict[str, str]]
    ) -> None:
        """Append rows to ``sheet`` in-place."""
        rows = list(rows)
        if not rows:
            return
        existing = sheets[sheet]
        incoming = pd.DataFrame(rows)
        # Align columns: keep canonical order, drop unknown cols, fill missing.
        for col in existing.columns:
            if col not in incoming.columns:
                incoming[col] = ""
        incoming = incoming[list(existing.columns)]
        sheets[sheet] = pd.concat([existing, incoming], ignore_index=True)
