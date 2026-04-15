"""FastMCP server exposing the Data Analyst Agent as local MCP tools.

Launch with::

    python -m data_analyst_agent                # stdio transport (default)
    data-analyst-agent                          # same, via entry point
    data-analyst-agent --transport http         # HTTP transport on :8765

Environment variables::

    DAA_WORKSPACE              Root directory for incoming / archive / master.
                               Default: ./daa_workspace
    DAA_CONFIDENCE_THRESHOLD   Minimum row confidence (0-1) to auto-accept.
                               Default: 0.7
    DAA_DAYFIRST               "true" (UK default) or "false"
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Optional

import pandas as pd
from fastmcp import FastMCP

from .audit import ISSUE_CATEGORIES
from .config import Settings
from .defaults import (
    CANONICAL_SCHEMA,
    DQ_LOG_COLUMNS,
    INGESTION_LOG_COLUMNS,
    REFERENCE_MAPPING_COLUMNS,
    SCHEMA_REGISTRY_COLUMNS,
    SHEET_DQ,
    SHEET_INGESTION,
    SHEET_MAPPINGS,
    SHEET_MASTER,
    SHEET_SCHEMA,
)
from .ingestion import ingest_file
from .workbook import MasterWorkbook


mcp = FastMCP(
    "data-analyst-agent",
    instructions=(
        "Border Force Data Analyst Agent. Ingests Excel spreadsheets of ports "
        "and regions data, standardises columns and values, deduplicates, and "
        "consolidates everything into a single append-only Master Workbook. "
        "All transformations are logged in DQ_Issue_Log for full auditability."
    ),
)


# ---- helpers ----------------------------------------------------------------


def _settings() -> Settings:
    s = Settings.from_env()
    s.ensure_dirs()
    return s


def _load_or_explain() -> tuple[Settings, MasterWorkbook, dict[str, pd.DataFrame]]:
    s = _settings()
    wb = MasterWorkbook(s.master_workbook)
    if not wb.exists():
        raise FileNotFoundError(
            "Master workbook does not exist. Call `initialise_workspace` first."
        )
    return s, wb, wb.load()


def _df_preview(df: pd.DataFrame, limit: int) -> list[dict[str, Any]]:
    if limit <= 0 or df.empty:
        return []
    return df.head(limit).astype(object).where(df.notna(), "").to_dict(orient="records")


# ---- tools ------------------------------------------------------------------


@mcp.tool()
def initialise_workspace(overwrite: bool = False) -> dict[str, Any]:
    """Create the workspace directories and a fresh Master Workbook.

    Seeds Schema_Registry and Reference_Mappings with the canonical Border
    Force ports & regions defaults. Safe to call on an existing workspace –
    it will only overwrite the master workbook if ``overwrite=True``.
    """
    s = _settings()
    wb = MasterWorkbook(s.master_workbook)
    created = False
    if not wb.exists() or overwrite:
        wb.initialise(overwrite=True)
        created = True
    return {
        "workspace": str(s.workspace),
        "master_workbook": str(s.master_workbook),
        "incoming_dir": str(s.incoming_dir),
        "archive_dir": str(s.archive_dir),
        "quarantine_dir": str(s.quarantine_dir),
        "master_created": created,
        "canonical_columns": [c["column_name"] for c in CANONICAL_SCHEMA],
    }


@mcp.tool()
def get_workspace_status() -> dict[str, Any]:
    """Report current counts and file queues for the workspace."""
    s = _settings()
    wb = MasterWorkbook(s.master_workbook)
    if not wb.exists():
        return {
            "workspace": str(s.workspace),
            "master_exists": False,
            "incoming_files": [f.name for f in sorted(s.incoming_dir.glob("*.xls*"))],
        }
    sheets = wb.load()
    return {
        "workspace": str(s.workspace),
        "master_exists": True,
        "master_workbook": str(s.master_workbook),
        "row_counts": {name: int(len(df)) for name, df in sheets.items()},
        "incoming_files": [f.name for f in sorted(s.incoming_dir.glob("*.xls*"))],
        "quarantine_files": [f.name for f in sorted(s.quarantine_dir.glob("*.xls*"))],
        "archive_files": [f.name for f in sorted(s.archive_dir.glob("*.xls*"))],
        "confidence_threshold": s.confidence_threshold,
        "dayfirst_dates": s.dayfirst_dates,
    }


@mcp.tool()
def list_incoming_files() -> list[dict[str, Any]]:
    """List Excel files awaiting ingestion in the incoming queue."""
    s = _settings()
    files = sorted(s.incoming_dir.glob("*.xls*"))
    return [
        {
            "name": f.name,
            "path": str(f),
            "size_bytes": f.stat().st_size,
            "modified_at": pd.Timestamp(f.stat().st_mtime, unit="s").isoformat(),
        }
        for f in files
    ]


@mcp.tool()
def profile_file(filename: str) -> dict[str, Any]:
    """Inspect an incoming file *without* ingesting it.

    Returns the sheet names, detected headers, and the canonical mapping that
    would be applied. Use this to preview ingestion before committing.
    """
    s, wb, sheets = _load_or_explain()
    path = _resolve_incoming_path(s, filename)

    from .normalise import build_column_lookup, resolve_column

    lookup = build_column_lookup(sheets[SHEET_MAPPINGS])
    canonical = {c["column_name"] for c in CANONICAL_SCHEMA}

    raw = pd.read_excel(path, sheet_name=None, dtype=str, nrows=5)
    worksheets: list[dict[str, Any]] = []
    for name, df in raw.items():
        mappings = []
        for h in df.columns:
            r = resolve_column(str(h), canonical, lookup)
            mappings.append(
                {
                    "incoming": r.incoming,
                    "canonical": r.canonical,
                    "confidence": r.confidence,
                    "reason": r.reason,
                }
            )
        worksheets.append(
            {
                "worksheet": name,
                "rows_sampled": int(len(df)),
                "column_mappings": mappings,
                "sample_rows": _df_preview(df, 5),
            }
        )
    return {"file": path.name, "worksheets": worksheets}


@mcp.tool()
def ingest_incoming_file(filename: str, archive_after: bool = True) -> dict[str, Any]:
    """Run the full ingestion pipeline on a single incoming file.

    Parameters
    ----------
    filename:
        Name (or path) of the file in the incoming directory.
    archive_after:
        If True (default), move the file into the archive directory on success.
    """
    s = _settings()
    path = _resolve_incoming_path(s, filename)
    summary = ingest_file(path, s, archive_after=archive_after)
    return {
        "file": summary.file,
        "worksheets": summary.worksheets,
        "totals": summary.totals(),
    }


@mcp.tool()
def ingest_all_pending(archive_after: bool = True) -> dict[str, Any]:
    """Ingest every Excel file currently in the incoming directory."""
    s = _settings()
    files = sorted(s.incoming_dir.glob("*.xls*"))
    results = []
    for f in files:
        try:
            summary = ingest_file(f, s, archive_after=archive_after)
            results.append(
                {
                    "file": summary.file,
                    "worksheets": summary.worksheets,
                    "totals": summary.totals(),
                    "error": None,
                }
            )
        except Exception as exc:
            results.append({"file": str(f), "error": str(exc)})
    return {"processed": len(results), "results": results}


@mcp.tool()
def query_master_data(
    filters: Optional[dict[str, str]] = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Return rows from Master_Data, optionally filtered by exact-match fields."""
    _, _, sheets = _load_or_explain()
    df = sheets[SHEET_MASTER]
    if filters:
        for col, val in filters.items():
            if col not in df.columns:
                return {"error": f"Unknown column '{col}'.", "columns": list(df.columns)}
            df = df[df[col].astype(str).str.strip().str.lower() == str(val).strip().lower()]
    return {
        "row_count": int(len(df)),
        "columns": list(df.columns),
        "rows": _df_preview(df, limit),
    }


@mcp.tool()
def get_schema_registry() -> list[dict[str, str]]:
    """Return the current canonical Schema_Registry."""
    _, _, sheets = _load_or_explain()
    return sheets[SHEET_SCHEMA].to_dict(orient="records")


@mcp.tool()
def update_schema_field(
    column_name: str,
    data_type: str = "string",
    description: str = "",
    accepted_values: str = "",
    default_value: str = "",
    is_required: bool = False,
    is_business_key: bool = False,
) -> dict[str, Any]:
    """Add or update a canonical field in Schema_Registry.

    ``accepted_values`` is a pipe-separated list (e.g. ``active|inactive``).
    Existing master rows are untouched; the new rule applies to future ingests.
    """
    if data_type not in {"string", "number", "integer", "date", "datetime", "boolean"}:
        return {"error": f"Unsupported data_type '{data_type}'."}
    s, wb, sheets = _load_or_explain()
    reg = sheets[SHEET_SCHEMA]
    row = {
        "column_name": column_name,
        "data_type": data_type,
        "description": description,
        "accepted_values": accepted_values,
        "default_value": default_value,
        "is_required": "true" if is_required else "false",
        "is_business_key": "true" if is_business_key else "false",
    }
    if (reg["column_name"].astype(str) == column_name).any():
        idx = reg.index[reg["column_name"].astype(str) == column_name][0]
        for k, v in row.items():
            reg.at[idx, k] = v
        action = "updated"
    else:
        reg = pd.concat([reg, pd.DataFrame([row])], ignore_index=True)
        action = "added"
    sheets[SHEET_SCHEMA] = reg

    # Ensure Master_Data has the new column.
    master = sheets[SHEET_MASTER]
    if column_name not in master.columns:
        master[column_name] = ""
        sheets[SHEET_MASTER] = master

    wb.save(sheets)
    return {"action": action, "column_name": column_name}


@mcp.tool()
def add_column_mapping(
    source_value: str,
    canonical_value: str,
    notes: str = "",
) -> dict[str, Any]:
    """Teach the agent that an incoming column header maps to a canonical name."""
    return _add_mapping("column", "*", source_value, canonical_value, notes)


@mcp.tool()
def add_value_mapping(
    canonical_column: str,
    source_value: str,
    canonical_value: str,
    notes: str = "",
) -> dict[str, Any]:
    """Teach the agent that a raw value for ``canonical_column`` maps to ``canonical_value``."""
    return _add_mapping("value", canonical_column, source_value, canonical_value, notes)


def _add_mapping(
    mapping_type: str, scope: str, source_value: str, canonical_value: str, notes: str
) -> dict[str, Any]:
    _, wb, sheets = _load_or_explain()
    df = sheets[SHEET_MAPPINGS]
    existing = df[
        (df["mapping_type"] == mapping_type)
        & (df["scope"] == scope)
        & (df["source_value"].astype(str).str.lower() == source_value.lower())
    ]
    if len(existing):
        df.loc[existing.index, ["canonical_value", "notes"]] = [canonical_value, notes]
        action = "updated"
    else:
        new_row = {
            "mapping_type": mapping_type,
            "scope": scope,
            "source_value": source_value,
            "canonical_value": canonical_value,
            "notes": notes,
        }
        df = pd.concat([df, pd.DataFrame([new_row])], ignore_index=True)
        action = "added"
    sheets[SHEET_MAPPINGS] = df
    wb.save(sheets)
    return {
        "action": action,
        "mapping_type": mapping_type,
        "scope": scope,
        "source_value": source_value,
        "canonical_value": canonical_value,
    }


@mcp.tool()
def get_dq_issue_log(
    ingestion_id: Optional[str] = None,
    status: Optional[str] = None,
    issue_category: Optional[str] = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Return (filtered) entries from DQ_Issue_Log."""
    _, _, sheets = _load_or_explain()
    df = sheets[SHEET_DQ]
    if ingestion_id:
        df = df[df["ingestion_id"] == ingestion_id]
    if status:
        df = df[df["status"] == status]
    if issue_category:
        if issue_category not in ISSUE_CATEGORIES:
            return {
                "error": f"Unknown issue_category '{issue_category}'.",
                "valid_categories": sorted(ISSUE_CATEGORIES),
            }
        df = df[df["issue_category"] == issue_category]
    return {
        "row_count": int(len(df)),
        "columns": list(DQ_LOG_COLUMNS),
        "rows": _df_preview(df, limit),
    }


@mcp.tool()
def get_ingestion_log(limit: int = 50) -> dict[str, Any]:
    """Return the most recent Ingestion_Log entries (newest last)."""
    _, _, sheets = _load_or_explain()
    df = sheets[SHEET_INGESTION]
    return {
        "row_count": int(len(df)),
        "columns": list(INGESTION_LOG_COLUMNS),
        "rows": _df_preview(df.tail(limit), limit),
    }


@mcp.tool()
def generate_audit_summary(ingestion_id: Optional[str] = None) -> dict[str, Any]:
    """Produce a plain-English summary of what happened during ingestion.

    If ``ingestion_id`` is given the summary is scoped to that run, otherwise
    it covers the entire DQ_Issue_Log.
    """
    _, _, sheets = _load_or_explain()
    dq = sheets[SHEET_DQ]
    ing = sheets[SHEET_INGESTION]
    if ingestion_id:
        dq = dq[dq["ingestion_id"] == ingestion_id]
        ing = ing[ing["ingestion_id"] == ingestion_id]

    total = len(dq)
    if total == 0:
        return {
            "ingestion_id": ingestion_id,
            "narrative": "No data-quality events recorded for this scope.",
            "counts": {},
        }

    by_status = dq["status"].value_counts().to_dict()
    by_category = dq["issue_category"].value_counts().to_dict()
    by_confidence = dq["confidence"].value_counts().to_dict()

    auto = by_status.get("auto-fixed", 0)
    flagged = by_status.get("flagged", 0)
    rejected = by_status.get("rejected", 0)

    lines = []
    if ingestion_id:
        lines.append(f"Audit for ingestion {ingestion_id}:")
    else:
        lines.append("Audit across all ingestions:")
    lines.append(
        f"- {total} data-quality event(s) recorded: "
        f"{auto} auto-fixed, {flagged} flagged for human review, {rejected} rejected."
    )
    if by_category:
        top = ", ".join(f"{k}={v}" for k, v in sorted(by_category.items(), key=lambda x: -x[1])[:5])
        lines.append(f"- Top issue categories: {top}.")
    if not ing.empty:
        totals = {
            "raw": ing["raw_rows"].astype(int).sum(),
            "accepted": ing["accepted_rows"].astype(int).sum(),
            "rejected": ing["rejected_rows"].astype(int).sum(),
            "flagged": ing["flagged_rows"].astype(int).sum(),
        }
        lines.append(
            f"- Rows: {totals['raw']} ingested, {totals['accepted']} accepted into master, "
            f"{totals['rejected']} rejected, {totals['flagged']} flagged."
        )
    if flagged:
        lines.append(
            "- Flagged rows were NOT written to Master_Data. Review DQ_Issue_Log "
            "entries with status='flagged' and re-ingest the corrected source if required."
        )

    return {
        "ingestion_id": ingestion_id,
        "narrative": "\n".join(lines),
        "counts": {
            "by_status": {str(k): int(v) for k, v in by_status.items()},
            "by_category": {str(k): int(v) for k, v in by_category.items()},
            "by_confidence": {str(k): int(v) for k, v in by_confidence.items()},
        },
    }


@mcp.tool()
def export_dq_report(path: Optional[str] = None) -> dict[str, Any]:
    """Export DQ_Issue_Log and Ingestion_Log to a standalone .xlsx file."""
    s, _, sheets = _load_or_explain()
    target = Path(path) if path else (s.log_dir / "dq_report.xlsx")
    target.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(target, engine="openpyxl") as writer:
        sheets[SHEET_DQ].to_excel(writer, sheet_name=SHEET_DQ, index=False)
        sheets[SHEET_INGESTION].to_excel(writer, sheet_name=SHEET_INGESTION, index=False)
    return {"exported_to": str(target)}


# ---- resources --------------------------------------------------------------


@mcp.resource("daa://schema")
def schema_resource() -> str:
    """The active Schema_Registry, JSON encoded (for LLM grounding)."""
    try:
        _, _, sheets = _load_or_explain()
        return json.dumps(sheets[SHEET_SCHEMA].to_dict(orient="records"), indent=2)
    except FileNotFoundError:
        return json.dumps(list(CANONICAL_SCHEMA), indent=2)


@mcp.resource("daa://master-sample")
def master_sample_resource() -> str:
    """First 25 rows of Master_Data, JSON encoded."""
    try:
        _, _, sheets = _load_or_explain()
        return json.dumps(_df_preview(sheets[SHEET_MASTER], 25), indent=2)
    except FileNotFoundError:
        return "[]"


# ---- infra ------------------------------------------------------------------


def _resolve_incoming_path(s: Settings, filename: str) -> Path:
    p = Path(filename)
    if p.is_absolute() and p.exists():
        return p
    candidate = s.incoming_dir / p.name
    if candidate.exists():
        return candidate
    raise FileNotFoundError(
        f"File '{filename}' not found in {s.incoming_dir} or as an absolute path."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Border Force Data Analyst Agent — FastMCP server.")
    parser.add_argument(
        "--transport",
        choices=["stdio", "http", "sse"],
        default="stdio",
        help="MCP transport to use (default: stdio).",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    # Ensure the workspace directories exist so tools can run immediately.
    _settings()

    if args.transport == "stdio":
        mcp.run()
    else:
        mcp.run(transport=args.transport, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
