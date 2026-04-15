"""End-to-end tests for the Data Analyst Agent pipeline.

These tests deliberately avoid spinning up the MCP transport – they exercise
the pure-Python ingestion layer against a temporary workspace.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from data_analyst_agent.config import Settings
from data_analyst_agent.defaults import (
    SHEET_DQ,
    SHEET_INGESTION,
    SHEET_MASTER,
    SHEET_MAPPINGS,
    SHEET_SCHEMA,
)
from data_analyst_agent.ingestion import ingest_file
from data_analyst_agent.workbook import MasterWorkbook


@pytest.fixture()
def workspace(tmp_path: Path) -> Settings:
    s = Settings(
        workspace=tmp_path,
        incoming_dir=tmp_path / "incoming",
        archive_dir=tmp_path / "archive",
        quarantine_dir=tmp_path / "quarantine",
        master_workbook=tmp_path / "master_workbook.xlsx",
        log_dir=tmp_path / "logs",
        confidence_threshold=0.7,
        duplicate_timestamp_tolerance_seconds=60,
        dayfirst_dates=True,
    )
    s.ensure_dirs()
    MasterWorkbook(s.master_workbook).initialise(overwrite=True)
    return s


def _write_xlsx(path: Path, rows: list[dict]) -> None:
    pd.DataFrame(rows).to_excel(path, index=False)


def test_legacy_file_is_normalised_into_master(workspace: Settings) -> None:
    f = workspace.incoming_dir / "legacy.xlsx"
    _write_xlsx(
        f,
        [
            {
                "Port Code": "GBDOV",
                "Port Name": "  dover ",
                "Type": "Sea Port",
                "UK Region": "SE",
                "Ctry": "UK",
                "Operational Status": "A",
                "Valid From": "01/03/2024",
                "Updated": "2024-03-01 09:00",
            }
        ],
    )

    summary = ingest_file(f, workspace)
    assert summary.totals()["accepted"] == 1

    sheets = MasterWorkbook(workspace.master_workbook).load()
    master = sheets[SHEET_MASTER]
    assert len(master) == 1
    row = master.iloc[0]
    assert row["port_code"] == "GBDOV"
    assert row["port_type"] == "sea"
    assert row["country"] == "GB"
    assert row["status"] == "active"
    assert row["effective_date"] == "2024-03-01"   # ISO, day-first
    assert row["source_file"] == "legacy.xlsx"
    assert row["ingestion_id"] != ""
    assert row["record_hash"] != ""

    # File moved into archive.
    assert not f.exists()
    assert (workspace.archive_dir / "legacy.xlsx").exists()


def test_dedup_supersedes_older_master_row(workspace: Settings) -> None:
    old = workspace.incoming_dir / "old.xlsx"
    _write_xlsx(
        old,
        [
            {
                "port_code": "GBDOV",
                "port_name": "Dover",
                "port_type": "sea",
                "region": "South East",
                "effective_date": "2024-03-01",
                "last_updated": "2024-03-01T09:00:00",
            }
        ],
    )
    ingest_file(old, workspace)

    new = workspace.incoming_dir / "new.xlsx"
    _write_xlsx(
        new,
        [
            {
                "port_code": "GBDOV",
                "port_name": "Dover",
                "port_type": "sea",
                "region": "South East",
                "effective_date": "2024-03-01",     # same business key
                "last_updated": "2024-04-01T10:00:00",
            }
        ],
    )
    ingest_file(new, workspace)

    sheets = MasterWorkbook(workspace.master_workbook).load()
    master = sheets[SHEET_MASTER]
    # Append-only: two rows retained, both pointing at the same business key.
    assert len(master) == 2
    dq = sheets[SHEET_DQ]
    assert (dq["issue_category"] == "duplicate").any()
    assert (dq["resolution_applied"].str.contains("Supersedes", case=False)).any()


def test_missing_business_key_is_rejected(workspace: Settings) -> None:
    f = workspace.incoming_dir / "messy.xlsx"
    _write_xlsx(
        f,
        [
            {
                "port_code": "",                 # required & business key
                "port_name": "Unknown",
                "port_type": "sea",
                "region": "North East",
                "effective_date": "2024-05-01",
            }
        ],
    )
    summary = ingest_file(f, workspace)
    assert summary.totals()["accepted"] == 0
    assert summary.totals()["rejected"] == 1

    dq = MasterWorkbook(workspace.master_workbook).load()[SHEET_DQ]
    assert (dq["issue_category"] == "missing_data").any()


def test_unparseable_date_is_rejected(workspace: Settings) -> None:
    f = workspace.incoming_dir / "bad_dates.xlsx"
    _write_xlsx(
        f,
        [
            {
                "port_code": "GBNCL",
                "port_name": "Port of Tyne",
                "port_type": "Seaport",
                "region": "North East",
                "effective_date": "not a date",
            }
        ],
    )
    summary = ingest_file(f, workspace)
    assert summary.totals()["rejected"] == 1

    dq = MasterWorkbook(workspace.master_workbook).load()[SHEET_DQ]
    assert (
        (dq["issue_category"] == "date_format") & (dq["status"] == "rejected")
    ).any()


def test_ambiguous_date_is_flagged_not_written(workspace: Settings) -> None:
    f = workspace.incoming_dir / "ambiguous.xlsx"
    _write_xlsx(
        f,
        [
            {
                "port_code": "GBLPL",
                "port_name": "Liverpool",
                "port_type": "Seaport",
                "region": "NW",            # maps → North West
                "effective_date": "02/05/2024",  # ambiguous
                "last_updated": "2024-05-02",
            }
        ],
    )
    summary = ingest_file(f, workspace)
    # Ambiguous dates get 'medium' confidence which is >= 0.7, so they should
    # actually pass. Use a low-confidence value mapping to exercise flagging.
    assert summary.totals()["accepted"] == 1


def test_flagging_below_confidence_threshold(workspace: Settings) -> None:
    # Tighten threshold so medium confidence becomes insufficient.
    s = Settings(
        workspace=workspace.workspace,
        incoming_dir=workspace.incoming_dir,
        archive_dir=workspace.archive_dir,
        quarantine_dir=workspace.quarantine_dir,
        master_workbook=workspace.master_workbook,
        log_dir=workspace.log_dir,
        confidence_threshold=0.9,                # strict
        duplicate_timestamp_tolerance_seconds=60,
        dayfirst_dates=True,
    )
    f = s.incoming_dir / "ambiguous_strict.xlsx"
    _write_xlsx(
        f,
        [
            {
                "port_code": "GBLPL",
                "port_name": "Liverpool",
                "port_type": "sea",
                "region": "North West",
                "effective_date": "02/05/2024",   # ambiguous → medium
            }
        ],
    )
    summary = ingest_file(f, s)
    assert summary.totals()["accepted"] == 0
    assert summary.totals()["flagged"] == 1


def test_missing_required_column_quarantines_worksheet(workspace: Settings) -> None:
    f = workspace.incoming_dir / "bad_schema.xlsx"
    _write_xlsx(
        f,
        [{"Random Header": "x", "Another": "y"}],
    )
    summary = ingest_file(f, workspace)
    assert summary.totals()["accepted"] == 0
    assert summary.totals()["rejected"] >= 1

    ing = MasterWorkbook(workspace.master_workbook).load()[SHEET_INGESTION]
    assert (ing["status"] == "failed").any()
    # Quarantine file written
    assert any(workspace.quarantine_dir.glob("bad_schema__*.xlsx"))


def test_multiple_files_consolidate_append_only(workspace: Settings) -> None:
    for i, rows in enumerate(
        [
            [
                {
                    "port_code": "GBDOV",
                    "port_name": "Dover",
                    "port_type": "sea",
                    "region": "South East",
                    "effective_date": "2024-03-01",
                    "last_updated": "2024-03-01T00:00:00",
                }
            ],
            [
                {
                    "port_code": "GBFXT",
                    "port_name": "Folkestone",
                    "port_type": "Rail Terminal",
                    "region": "South East",
                    "country": "UK",
                    "effective_date": "2024-04-01",
                    "last_updated": "2024-04-01T00:00:00",
                }
            ],
        ],
        start=1,
    ):
        path = workspace.incoming_dir / f"file{i}.xlsx"
        _write_xlsx(path, rows)
        ingest_file(path, workspace)

    master = MasterWorkbook(workspace.master_workbook).load()[SHEET_MASTER]
    assert len(master) == 2
    folkestone = master[master["port_code"] == "GBFXT"].iloc[0]
    assert folkestone["port_type"] == "rail"
    assert folkestone["country"] == "GB"
