"""Ingestion orchestrator.

Single entry point ``ingest_file`` runs the full pipeline for one incoming
Excel file:

    1. Register the file (per-worksheet ingestion id).
    2. Profile & normalise headers → canonical columns.
    3. Standardise cell values (controlled vocabularies, formatting, dates).
    4. Apply missing-data rules.
    5. Validate grain (business keys).
    6. Deduplicate against master and within batch.
    7. Append accepted rows; archive the source file.
    8. Record every decision in DQ_Issue_Log + Ingestion_Log.

The pipeline is deterministic: the same input file against the same master
workbook (same schema + mappings) always produces the same output.
"""
from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import pandas as pd

from .audit import DQIssue, IngestionRecord, make_ingestion_id
from .config import Settings
from .dates import parse_date, parse_datetime, parse_number
from .dedupe import check_grain, deduplicate
from .defaults import (
    METADATA_COLUMNS,
    SHEET_DQ,
    SHEET_INGESTION,
    SHEET_MAPPINGS,
    SHEET_MASTER,
    SHEET_SCHEMA,
)
from .normalise import (
    build_column_lookup,
    build_value_lookup,
    normalise_cell,
    resolve_column,
    resolve_value,
)
from .workbook import MasterWorkbook


# ---- data classes -----------------------------------------------------------


@dataclass
class IngestionSummary:
    """Return value of ``ingest_file`` – safe to serialise over MCP."""

    file: str
    worksheets: list[dict] = field(default_factory=list)

    def totals(self) -> dict[str, int]:
        tot = {"raw": 0, "accepted": 0, "rejected": 0, "flagged": 0}
        for w in self.worksheets:
            tot["raw"] += w.get("raw_rows", 0)
            tot["accepted"] += w.get("accepted_rows", 0)
            tot["rejected"] += w.get("rejected_rows", 0)
            tot["flagged"] += w.get("flagged_rows", 0)
        return tot


# ---- helpers ----------------------------------------------------------------


def _schema_lookup(schema_df: pd.DataFrame) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for _, row in schema_df.iterrows():
        name = str(row["column_name"]).strip()
        if not name:
            continue
        out[name] = {k: str(row[k]) for k in schema_df.columns}
    return out


def _required_cols(schema: dict[str, dict[str, str]]) -> list[str]:
    return [c for c, s in schema.items() if s.get("is_required", "").lower() == "true"]


def _business_keys(schema: dict[str, dict[str, str]]) -> list[str]:
    return [c for c, s in schema.items() if s.get("is_business_key", "").lower() == "true"]


def _accepted_values(spec: dict[str, str]) -> Optional[list[str]]:
    av = str(spec.get("accepted_values", "")).strip()
    if not av:
        return None
    return [v.strip() for v in av.split("|") if v.strip()]


def _record_hash(row: dict[str, str], canonical_cols: list[str]) -> str:
    blob = "\x1f".join(str(row.get(c, "")).strip() for c in canonical_cols)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()  # noqa: S324 (non-crypto use)


def _confidence_rank(c: str) -> int:
    return {"high": 3, "medium": 2, "low": 1, "none": 0}.get(c, 0)


def _min_confidence(values: list[str]) -> str:
    if not values:
        return "high"
    ranked = sorted(values, key=_confidence_rank)
    return ranked[0]


# ---- main entry point -------------------------------------------------------


def ingest_file(
    file_path: Path,
    settings: Settings,
    *,
    archive_after: bool = True,
) -> IngestionSummary:
    """Process a single Excel file end-to-end."""
    file_path = Path(file_path)
    if not file_path.exists():
        raise FileNotFoundError(f"Input file not found: {file_path}")
    if file_path.suffix.lower() not in {".xlsx", ".xlsm"}:
        raise ValueError(f"Unsupported file type: {file_path.suffix}")

    workbook = MasterWorkbook(settings.master_workbook)
    sheets = workbook.load()

    schema = _schema_lookup(sheets[SHEET_SCHEMA])
    canonical_cols = list(schema.keys())
    required_cols = _required_cols(schema)
    business_keys = _business_keys(schema)
    column_lookup = build_column_lookup(sheets[SHEET_MAPPINGS])
    value_lookup = build_value_lookup(sheets[SHEET_MAPPINGS])

    summary = IngestionSummary(file=str(file_path))

    incoming = pd.read_excel(file_path, sheet_name=None, dtype=str)
    for ws_name, df in incoming.items():
        ws_summary = _ingest_worksheet(
            df=df,
            worksheet=ws_name,
            file_path=file_path,
            schema=schema,
            canonical_cols=canonical_cols,
            required_cols=required_cols,
            business_keys=business_keys,
            column_lookup=column_lookup,
            value_lookup=value_lookup,
            sheets=sheets,
            settings=settings,
        )
        summary.worksheets.append(ws_summary)

    # Persist everything atomically at the end of the file ingestion.
    workbook.save(sheets)

    if archive_after:
        target = settings.archive_dir / file_path.name
        if target.exists():
            target = settings.archive_dir / f"{file_path.stem}__{target.stat().st_mtime_ns}{file_path.suffix}"
        shutil.move(str(file_path), target)

    return summary


# ---- per-worksheet pipeline -------------------------------------------------


def _ingest_worksheet(
    *,
    df: pd.DataFrame,
    worksheet: str,
    file_path: Path,
    schema: dict[str, dict[str, str]],
    canonical_cols: list[str],
    required_cols: list[str],
    business_keys: list[str],
    column_lookup: dict[str, str],
    value_lookup: dict[tuple[str, str], str],
    sheets: dict[str, pd.DataFrame],
    settings: Settings,
) -> dict:
    ingestion_id = make_ingestion_id(file_path.name, worksheet)
    dq_rows: list[dict[str, str]] = []
    raw_rows = len(df)

    # --- 1. Column resolution ------------------------------------------------

    canonical_set = set(canonical_cols)
    col_map: dict[str, str] = {}   # canonical → incoming header
    unknown_cols: list[str] = []
    for header in df.columns:
        res = resolve_column(str(header), canonical_set, column_lookup)
        if res.canonical is None:
            unknown_cols.append(str(header))
            dq_rows.append(
                DQIssue(
                    ingestion_id=ingestion_id,
                    source_file=file_path.name,
                    source_worksheet=worksheet,
                    row_index=-1,
                    issue_category="column_naming",
                    field=str(header),
                    original_value=str(header),
                    resolution_applied="Column dropped – no canonical target.",
                    new_value="",
                    confidence="low",
                    status="flagged",
                ).to_row()
            )
            continue
        if res.canonical != str(header):
            dq_rows.append(
                DQIssue(
                    ingestion_id=ingestion_id,
                    source_file=file_path.name,
                    source_worksheet=worksheet,
                    row_index=-1,
                    issue_category="column_naming",
                    field=res.canonical,
                    original_value=str(header),
                    resolution_applied=res.reason,
                    new_value=res.canonical,
                    confidence=res.confidence,
                    status="auto-fixed",
                ).to_row()
            )
        # If two incoming headers map to the same canonical, keep the first and flag duplicates.
        if res.canonical in col_map:
            dq_rows.append(
                DQIssue(
                    ingestion_id=ingestion_id,
                    source_file=file_path.name,
                    source_worksheet=worksheet,
                    row_index=-1,
                    issue_category="schema_drift",
                    field=res.canonical,
                    original_value=str(header),
                    resolution_applied=f"Duplicate source column for '{res.canonical}' ignored; kept '{col_map[res.canonical]}'.",
                    new_value="",
                    confidence="low",
                    status="flagged",
                ).to_row()
            )
            continue
        col_map[res.canonical] = str(header)

    missing_required = [r for r in required_cols if r not in col_map]
    if missing_required:
        # Entire worksheet cannot be consolidated without required fields.
        note = f"Missing required columns: {', '.join(missing_required)}"
        dq_rows.append(
            DQIssue(
                ingestion_id=ingestion_id,
                source_file=file_path.name,
                source_worksheet=worksheet,
                row_index=-1,
                issue_category="schema_drift",
                field=",".join(missing_required),
                original_value="",
                resolution_applied="Worksheet quarantined – required canonical columns missing.",
                new_value="",
                confidence="high",
                status="rejected",
            ).to_row()
        )
        _write_logs(sheets, dq_rows, IngestionRecord(
            ingestion_id=ingestion_id,
            filename=file_path.name,
            worksheet=worksheet,
            raw_rows=raw_rows,
            accepted_rows=0,
            rejected_rows=raw_rows,
            flagged_rows=0,
            status="failed",
            notes=note,
        ))
        _quarantine_worksheet(file_path, worksheet, df, settings, note)
        return {
            "ingestion_id": ingestion_id,
            "worksheet": worksheet,
            "raw_rows": raw_rows,
            "accepted_rows": 0,
            "rejected_rows": raw_rows,
            "flagged_rows": 0,
            "status": "failed",
            "notes": note,
        }

    # --- 2. Row-level standardisation ---------------------------------------

    accepted_rows: list[dict[str, str]] = []
    rejected_count = 0
    flagged_count = 0

    for row_idx in range(raw_rows):
        source_row = df.iloc[row_idx].to_dict()
        canonical_row: dict[str, str] = {c: "" for c in canonical_cols}
        row_confidences: list[str] = []
        row_flagged = False
        row_rejected = False

        for canonical, incoming_header in col_map.items():
            spec = schema[canonical]
            raw_value = source_row.get(incoming_header)
            cleaned = normalise_cell(raw_value)

            # Record formatting fix if whitespace / case was non-trivial.
            if raw_value is not None and cleaned != (str(raw_value) if not pd.isna(raw_value) else ""):
                dq_rows.append(
                    DQIssue(
                        ingestion_id=ingestion_id,
                        source_file=file_path.name,
                        source_worksheet=worksheet,
                        row_index=row_idx,
                        issue_category="formatting",
                        field=canonical,
                        original_value="" if pd.isna(raw_value) else str(raw_value),
                        resolution_applied="Whitespace / casing normalised.",
                        new_value=cleaned,
                        confidence="high",
                        status="auto-fixed",
                    ).to_row()
                )

            dtype = str(spec.get("data_type", "string")).lower()

            if dtype == "date":
                dr = parse_date(cleaned, dayfirst=settings.dayfirst_dates)
                if dr.iso == "" and cleaned != "":
                    row_rejected = True
                    dq_rows.append(
                        DQIssue(
                            ingestion_id=ingestion_id,
                            source_file=file_path.name,
                            source_worksheet=worksheet,
                            row_index=row_idx,
                            issue_category="date_format",
                            field=canonical,
                            original_value=cleaned,
                            resolution_applied=dr.reason,
                            new_value="",
                            confidence=dr.confidence,
                            status="rejected",
                        ).to_row()
                    )
                elif dr.iso != cleaned and cleaned != "":
                    # Record the deterministic fix (including ambiguous → dayfirst).
                    # Row-level confidence gate (further down) decides whether to
                    # admit the row; we do not auto-flag here.
                    dq_rows.append(
                        DQIssue(
                            ingestion_id=ingestion_id,
                            source_file=file_path.name,
                            source_worksheet=worksheet,
                            row_index=row_idx,
                            issue_category="date_format",
                            field=canonical,
                            original_value=cleaned,
                            resolution_applied=dr.reason,
                            new_value=dr.iso,
                            confidence=dr.confidence,
                            status="auto-fixed",
                        ).to_row()
                    )
                canonical_row[canonical] = dr.iso
                row_confidences.append(dr.confidence)

            elif dtype == "datetime":
                dr = parse_datetime(cleaned, dayfirst=settings.dayfirst_dates)
                if dr.iso == "" and cleaned != "":
                    row_flagged = True
                    dq_rows.append(
                        DQIssue(
                            ingestion_id=ingestion_id,
                            source_file=file_path.name,
                            source_worksheet=worksheet,
                            row_index=row_idx,
                            issue_category="date_format",
                            field=canonical,
                            original_value=cleaned,
                            resolution_applied=dr.reason,
                            new_value="",
                            confidence=dr.confidence,
                            status="flagged",
                        ).to_row()
                    )
                elif dr.iso != cleaned and cleaned != "":
                    dq_rows.append(
                        DQIssue(
                            ingestion_id=ingestion_id,
                            source_file=file_path.name,
                            source_worksheet=worksheet,
                            row_index=row_idx,
                            issue_category="date_format",
                            field=canonical,
                            original_value=cleaned,
                            resolution_applied="Coerced to ISO 8601.",
                            new_value=dr.iso,
                            confidence=dr.confidence,
                            status="auto-fixed",
                        ).to_row()
                    )
                canonical_row[canonical] = dr.iso
                row_confidences.append(dr.confidence)

            elif dtype in {"number", "integer"}:
                num, reason = parse_number(cleaned)
                if num is None and cleaned != "":
                    row_flagged = True
                    dq_rows.append(
                        DQIssue(
                            ingestion_id=ingestion_id,
                            source_file=file_path.name,
                            source_worksheet=worksheet,
                            row_index=row_idx,
                            issue_category="validation",
                            field=canonical,
                            original_value=cleaned,
                            resolution_applied=reason,
                            new_value="",
                            confidence="low",
                            status="flagged",
                        ).to_row()
                    )
                    row_confidences.append("low")
                    canonical_row[canonical] = ""
                else:
                    if num is None:
                        canonical_row[canonical] = ""
                    elif dtype == "integer":
                        canonical_row[canonical] = str(int(num))
                    else:
                        canonical_row[canonical] = (
                            str(int(num)) if num.is_integer() else str(num)
                        )
                    row_confidences.append("high")

            else:  # string
                accepted = _accepted_values(spec)
                vr = resolve_value(canonical, cleaned, accepted, value_lookup)
                if vr.changed:
                    dq_rows.append(
                        DQIssue(
                            ingestion_id=ingestion_id,
                            source_file=file_path.name,
                            source_worksheet=worksheet,
                            row_index=row_idx,
                            issue_category="value_standardisation",
                            field=canonical,
                            original_value=cleaned,
                            resolution_applied=vr.reason,
                            new_value=vr.canonical,
                            confidence=vr.confidence,
                            status="auto-fixed",
                        ).to_row()
                    )
                if vr.confidence == "low":
                    row_flagged = True
                    dq_rows.append(
                        DQIssue(
                            ingestion_id=ingestion_id,
                            source_file=file_path.name,
                            source_worksheet=worksheet,
                            row_index=row_idx,
                            issue_category="value_standardisation",
                            field=canonical,
                            original_value=cleaned,
                            resolution_applied=vr.reason,
                            new_value=vr.canonical,
                            confidence="low",
                            status="flagged",
                        ).to_row()
                    )
                canonical_row[canonical] = vr.canonical
                row_confidences.append(vr.confidence)

        # --- 3. Missing-data rules ------------------------------------------

        for canonical in canonical_cols:
            if canonical_row[canonical] != "":
                continue
            spec = schema[canonical]
            default = str(spec.get("default_value", "")).strip()
            required = str(spec.get("is_required", "")).lower() == "true"
            if default:
                canonical_row[canonical] = default
                dq_rows.append(
                    DQIssue(
                        ingestion_id=ingestion_id,
                        source_file=file_path.name,
                        source_worksheet=worksheet,
                        row_index=row_idx,
                        issue_category="missing_data",
                        field=canonical,
                        original_value="",
                        resolution_applied="Registered default applied.",
                        new_value=default,
                        confidence="high",
                        status="auto-fixed",
                    ).to_row()
                )
            elif required:
                row_rejected = True
                dq_rows.append(
                    DQIssue(
                        ingestion_id=ingestion_id,
                        source_file=file_path.name,
                        source_worksheet=worksheet,
                        row_index=row_idx,
                        issue_category="missing_data",
                        field=canonical,
                        original_value="",
                        resolution_applied="Required field is missing; row rejected.",
                        new_value="",
                        confidence="high",
                        status="rejected",
                    ).to_row()
                )

        # --- 4. Confidence gate & outcome -----------------------------------

        overall_conf = _min_confidence([c for c in row_confidences if c in {"high", "medium", "low"}])
        conf_value = {"high": 1.0, "medium": 0.7, "low": 0.3}.get(overall_conf, 0.3)
        if conf_value < settings.confidence_threshold and not row_rejected:
            row_flagged = True
            dq_rows.append(
                DQIssue(
                    ingestion_id=ingestion_id,
                    source_file=file_path.name,
                    source_worksheet=worksheet,
                    row_index=row_idx,
                    issue_category="validation",
                    field="(row)",
                    original_value="",
                    resolution_applied=(
                        f"Row confidence {conf_value:.2f} below threshold "
                        f"{settings.confidence_threshold:.2f}."
                    ),
                    new_value="",
                    confidence=overall_conf,
                    status="flagged",
                ).to_row()
            )

        if row_rejected:
            rejected_count += 1
            continue
        if row_flagged:
            flagged_count += 1
            # Flagged rows are excluded from Master_Data per the spec.
            continue

        accepted_rows.append(canonical_row)

    # --- 5. Grain validation + dedupe ---------------------------------------

    grain_issues = check_grain(accepted_rows, business_keys)
    if grain_issues:
        # Pop offending rows out of accepted_rows.
        bad_indices = {idx for idx, _ in grain_issues}
        kept: list[dict[str, str]] = []
        for i, row in enumerate(accepted_rows):
            if i in bad_indices:
                rejected_count += 1
                dq_rows.append(
                    DQIssue(
                        ingestion_id=ingestion_id,
                        source_file=file_path.name,
                        source_worksheet=worksheet,
                        row_index=i,
                        issue_category="grain_mismatch",
                        field=",".join(business_keys),
                        original_value="",
                        resolution_applied=next(r for idx, r in grain_issues if idx == i),
                        new_value="",
                        confidence="high",
                        status="rejected",
                    ).to_row()
                )
            else:
                kept.append(row)
        accepted_rows = kept

    master_df = sheets[SHEET_MASTER]
    dedupe_report = deduplicate(accepted_rows, master_df, business_keys, canonical_cols)

    for d in dedupe_report.decisions:
        if d.action in {"drop_duplicate", "drop_inferior"}:
            rejected_count += 1
            dq_rows.append(
                DQIssue(
                    ingestion_id=ingestion_id,
                    source_file=file_path.name,
                    source_worksheet=worksheet,
                    row_index=d.incoming_index,
                    issue_category="duplicate",
                    field=",".join(business_keys),
                    original_value="|".join(d.key),
                    resolution_applied=d.reason,
                    new_value="",
                    confidence="high",
                    status="rejected",
                ).to_row()
            )
        elif d.action == "supersede":
            dq_rows.append(
                DQIssue(
                    ingestion_id=ingestion_id,
                    source_file=file_path.name,
                    source_worksheet=worksheet,
                    row_index=d.incoming_index,
                    issue_category="duplicate",
                    field=",".join(business_keys),
                    original_value="|".join(d.key),
                    resolution_applied=(
                        f"Supersedes master record (hash={d.superseded_row_hash}). "
                        "Previous record retained for audit (append-only)."
                    ),
                    new_value="",
                    confidence="high",
                    status="auto-fixed",
                ).to_row()
            )

    # --- 6. Append to Master_Data -------------------------------------------

    final_rows: list[dict[str, str]] = []
    for row in dedupe_report.kept_rows:
        row = dict(row)
        row["record_hash"] = _record_hash(row, canonical_cols)
        row["source_file"] = file_path.name
        row["source_worksheet"] = worksheet
        row["ingestion_id"] = ingestion_id
        row["ingestion_timestamp"] = _now_iso()
        # Guarantee every metadata column exists.
        for mc in METADATA_COLUMNS:
            row.setdefault(mc, "")
        final_rows.append(row)

    if final_rows:
        MasterWorkbook.append_rows(sheets, SHEET_MASTER, final_rows)

    status = "success"
    if rejected_count and not final_rows:
        status = "failed"
    elif rejected_count or flagged_count:
        status = "partial"

    _write_logs(
        sheets,
        dq_rows,
        IngestionRecord(
            ingestion_id=ingestion_id,
            filename=file_path.name,
            worksheet=worksheet,
            raw_rows=raw_rows,
            accepted_rows=len(final_rows),
            rejected_rows=rejected_count,
            flagged_rows=flagged_count,
            status=status,
            notes=f"{len(unknown_cols)} unknown source columns dropped." if unknown_cols else "",
        ),
    )

    return {
        "ingestion_id": ingestion_id,
        "worksheet": worksheet,
        "raw_rows": raw_rows,
        "accepted_rows": len(final_rows),
        "rejected_rows": rejected_count,
        "flagged_rows": flagged_count,
        "status": status,
        "unknown_columns": unknown_cols,
        "dedupe_summary": dedupe_report.summary(),
    }


# ---- logging / quarantine ---------------------------------------------------


def _write_logs(
    sheets: dict[str, pd.DataFrame],
    dq_rows: list[dict[str, str]],
    ingestion_record: IngestionRecord,
) -> None:
    if dq_rows:
        MasterWorkbook.append_rows(sheets, SHEET_DQ, dq_rows)
    MasterWorkbook.append_rows(sheets, SHEET_INGESTION, [ingestion_record.to_row()])


def _quarantine_worksheet(
    file_path: Path,
    worksheet: str,
    df: pd.DataFrame,
    settings: Settings,
    note: str,
) -> None:
    settings.quarantine_dir.mkdir(parents=True, exist_ok=True)
    target = settings.quarantine_dir / f"{file_path.stem}__{worksheet}.xlsx"
    with pd.ExcelWriter(target, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name=worksheet[:31] or "Sheet1", index=False)
        pd.DataFrame({"reason": [note]}).to_excel(writer, sheet_name="_reason", index=False)


def _now_iso() -> str:
    # Local helper so we don't create a circular import with audit._now_iso.
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()
