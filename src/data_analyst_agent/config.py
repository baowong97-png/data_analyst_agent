"""Runtime configuration for the Data Analyst Agent MCP server.

All paths and thresholds are controlled via environment variables so that the
server remains deterministic and the same input always yields the same output
in a given workspace.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    """Immutable settings used throughout the agent."""

    workspace: Path
    incoming_dir: Path
    archive_dir: Path
    quarantine_dir: Path
    master_workbook: Path
    log_dir: Path
    confidence_threshold: float
    duplicate_timestamp_tolerance_seconds: int
    dayfirst_dates: bool

    @classmethod
    def from_env(cls) -> "Settings":
        workspace = Path(
            os.environ.get("DAA_WORKSPACE", Path.cwd() / "daa_workspace")
        ).resolve()
        return cls(
            workspace=workspace,
            incoming_dir=workspace / "incoming",
            archive_dir=workspace / "archive",
            quarantine_dir=workspace / "quarantine",
            master_workbook=workspace / "master_workbook.xlsx",
            log_dir=workspace / "logs",
            confidence_threshold=float(
                os.environ.get("DAA_CONFIDENCE_THRESHOLD", "0.7")
            ),
            duplicate_timestamp_tolerance_seconds=int(
                os.environ.get("DAA_DEDUPE_TS_TOLERANCE", "60")
            ),
            # UK / Border Force context defaults to day-first interpretation.
            dayfirst_dates=os.environ.get("DAA_DAYFIRST", "true").lower() == "true",
        )

    def ensure_dirs(self) -> None:
        for p in (
            self.workspace,
            self.incoming_dir,
            self.archive_dir,
            self.quarantine_dir,
            self.log_dir,
        ):
            p.mkdir(parents=True, exist_ok=True)
