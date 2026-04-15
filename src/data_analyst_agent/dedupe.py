"""Duplicate detection and grain validation.

The business key(s) are declared in Schema_Registry via ``is_business_key=true``.
Identical business-key tuples in the incoming batch and in Master_Data are
treated as duplicates. Resolution rules (in deterministic order):

  1. Latest ``last_updated`` wins.
  2. Ties broken by greatest completeness (fewest empty canonical fields).
  3. Remaining ties broken by the existing master record (incumbent wins).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

import pandas as pd


@dataclass
class DedupeDecision:
    incoming_index: int
    action: str               # "insert" | "supersede" | "drop_duplicate" | "drop_inferior"
    reason: str
    key: tuple[str, ...]
    superseded_row_hash: str = ""


@dataclass
class DedupeReport:
    decisions: list[DedupeDecision] = field(default_factory=list)
    kept_rows: list[dict[str, str]] = field(default_factory=list)

    def summary(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for d in self.decisions:
            counts[d.action] = counts.get(d.action, 0) + 1
        return counts


def _completeness(row: dict[str, str], canonical_cols: list[str]) -> int:
    return sum(1 for c in canonical_cols if str(row.get(c, "")).strip() != "")


def _better(
    a: dict[str, str],
    b: dict[str, str],
    canonical_cols: list[str],
) -> int:
    """Return 1 if a is better, -1 if b is better, 0 if equivalent."""
    ta = str(a.get("last_updated", "")).strip()
    tb = str(b.get("last_updated", "")).strip()
    if ta and tb and ta != tb:
        return 1 if ta > tb else -1
    if ta and not tb:
        return 1
    if tb and not ta:
        return -1
    ca = _completeness(a, canonical_cols)
    cb = _completeness(b, canonical_cols)
    if ca != cb:
        return 1 if ca > cb else -1
    return 0


def deduplicate(
    incoming: list[dict[str, str]],
    master: pd.DataFrame,
    business_keys: list[str],
    canonical_cols: list[str],
) -> DedupeReport:
    """Apply deterministic dedup rules against the incoming batch and master.

    Parameters
    ----------
    incoming:
        List of row dicts (canonical columns only, metadata not yet attached).
    master:
        The current Master_Data DataFrame (string dtype).
    business_keys:
        Ordered list of canonical column names that together form the key.
    canonical_cols:
        All canonical column names (used for completeness scoring).
    """
    report = DedupeReport()

    if not business_keys:
        # Without a declared business key, we can only drop exact duplicates.
        seen: set[tuple[str, ...]] = set()
        for idx, row in enumerate(incoming):
            sig = tuple(str(row.get(c, "")).strip() for c in canonical_cols)
            if sig in seen:
                report.decisions.append(
                    DedupeDecision(idx, "drop_duplicate", "Exact duplicate row within batch.", sig)
                )
                continue
            seen.add(sig)
            report.kept_rows.append(row)
            report.decisions.append(
                DedupeDecision(idx, "insert", "No business key declared.", sig)
            )
        return report

    # Build master-key → master-row index
    master_index: dict[tuple[str, ...], int] = {}
    for mi, mrow in master.iterrows():
        key = tuple(str(mrow.get(c, "")).strip() for c in business_keys)
        if all(k == "" for k in key):
            continue
        # If master already has duplicates for a key, we keep the best.
        if key in master_index:
            existing = master.iloc[master_index[key]].to_dict()
            current = mrow.to_dict()
            if _better(current, existing, canonical_cols) > 0:
                master_index[key] = mi
        else:
            master_index[key] = mi

    # Within-batch best-pick per key
    batch_best: dict[tuple[str, ...], int] = {}
    for idx, row in enumerate(incoming):
        key = tuple(str(row.get(c, "")).strip() for c in business_keys)
        if all(k == "" for k in key):
            continue
        if key not in batch_best:
            batch_best[key] = idx
        else:
            if _better(row, incoming[batch_best[key]], canonical_cols) > 0:
                report.decisions.append(
                    DedupeDecision(
                        batch_best[key],
                        "drop_inferior",
                        "Another row in the same batch supersedes this one.",
                        key,
                    )
                )
                batch_best[key] = idx
            else:
                report.decisions.append(
                    DedupeDecision(
                        idx,
                        "drop_inferior",
                        "An earlier row in the batch is at least as complete / recent.",
                        key,
                    )
                )

    for idx, row in enumerate(incoming):
        key = tuple(str(row.get(c, "")).strip() for c in business_keys)
        # Reject rows with a missing business key entirely.
        if all(k == "" for k in key):
            report.decisions.append(
                DedupeDecision(idx, "drop_duplicate", "Missing business key.", key)
            )
            continue
        # Skip rows already eliminated in the within-batch pass.
        if batch_best.get(key) != idx:
            continue

        if key in master_index:
            master_row = master.iloc[master_index[key]].to_dict()
            verdict = _better(row, master_row, canonical_cols)
            if verdict > 0:
                report.kept_rows.append(row)
                report.decisions.append(
                    DedupeDecision(
                        idx,
                        "supersede",
                        "Incoming row is newer / more complete than master.",
                        key,
                        superseded_row_hash=str(master_row.get("record_hash", "")),
                    )
                )
            else:
                report.decisions.append(
                    DedupeDecision(
                        idx,
                        "drop_duplicate",
                        "Master already holds an equivalent or better record.",
                        key,
                    )
                )
        else:
            report.kept_rows.append(row)
            report.decisions.append(
                DedupeDecision(idx, "insert", "New business key.", key)
            )

    return report


def check_grain(
    incoming: Iterable[dict[str, str]], business_keys: list[str]
) -> list[tuple[int, str]]:
    """Return (row_index, reason) for rows whose grain is invalid."""
    issues: list[tuple[int, str]] = []
    if not business_keys:
        return issues
    for idx, row in enumerate(incoming):
        missing = [k for k in business_keys if str(row.get(k, "")).strip() == ""]
        if missing:
            issues.append(
                (idx, f"Missing business-key field(s): {', '.join(missing)}.")
            )
    return issues
