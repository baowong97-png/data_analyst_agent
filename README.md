# Border Force Data Analyst Agent (FastMCP)

A local **MCP server**, built with the [FastMCP](https://github.com/jlowin/fastmcp)
framework, that behaves as a specialist **Data Analyst Agent** for a Border
Force team working with ports and regions spreadsheets.

The agent ingests Excel files arriving over time, systematically resolves the
common data-quality issues that plague hand-maintained government datasets,
and consolidates every validated record into a single **append-only Master
Workbook** that acts as the authoritative source of truth.

Everything the agent touches is logged. Every fix it applies is attributed to
a rule, a confidence level, and an ingestion id. Nothing is ever silently
mutated.

---

## What the agent handles

| # | Data-quality category | How the agent resolves it |
|---|---|---|
| 1 | Inconsistent column naming | `Reference_Mappings` + normalised-token matching against `Schema_Registry`. |
| 2 | Unstandardised values | Value-level mappings per canonical column, scoped to `accepted_values`. |
| 3 | Data-entry errors (typos / formatting) | Whitespace trim, case normalisation, controlled-vocabulary snap. |
| 4 | Missing / incomplete data | Distinguishes true nulls from defaults; required fields reject the row. |
| 5 | Date / time format inconsistency | Coercion to ISO-8601; ambiguous `dd/mm` resolved day-first (UK) and flagged. |
| 6 | Duplicate records | Deterministic supersession rules (newest `last_updated` → completeness). |
| 7 | Evolving definitions / legacy codes | Legacy → canonical mappings live in `Reference_Mappings` and evolve at runtime. |
| 8 | Grain / aggregation mismatch | Business-key check (`is_business_key=true`) rejects off-grain rows. |
| 9 | Cross-system integration | Per-row provenance columns (`source_file`, `ingestion_id`, `ingestion_timestamp`, `record_hash`). |

---

## Architecture

```
incoming/                      ← drop .xlsx files here
archive/                       ← successfully ingested files land here
quarantine/                    ← worksheets that cannot be consolidated
master_workbook.xlsx           ← the single source of truth
    ├─ Master_Data             ← append-only, analyst-ready
    ├─ Schema_Registry         ← canonical columns + types + rules
    ├─ Reference_Mappings      ← column & value lookup tables
    ├─ DQ_Issue_Log            ← every fix, with confidence & status
    └─ Ingestion_Log           ← per-worksheet run metadata
logs/                          ← exported DQ reports
```

The pipeline is **deterministic**: given the same input file and the same
master workbook (same schema + mappings), the same rows, fixes, and log
entries are produced every time.

### Pipeline (per worksheet)

1. **Register** – assign a unique `ingestion_id`; record filename, worksheet, timestamp, row count.
2. **Profile & normalise headers** – resolve each incoming header to a canonical column via (a) exact match, (b) normalised-token match, (c) `Reference_Mappings`. Unknown columns are dropped and logged. Missing required columns ⇒ worksheet quarantined.
3. **Row-level standardisation** – trim/normalise whitespace, apply value mappings against `accepted_values`, coerce dates to ISO-8601, parse numbers.
4. **Missing-data rules** – apply registered defaults; reject rows missing required fields.
5. **Grain validation** – reject rows that do not satisfy the business-key grain.
6. **Deduplication** – against existing master and within the incoming batch: latest `last_updated` wins; ties broken by greatest completeness.
7. **Append** – accepted rows are appended to `Master_Data` with full provenance; source file is moved to `archive/`.
8. **Audit** – every decision is written to `DQ_Issue_Log`; per-worksheet summary written to `Ingestion_Log`.

Any row whose combined confidence falls below
`DAA_CONFIDENCE_THRESHOLD` (default `0.7`) is **flagged and excluded** from
`Master_Data` until a human resolves it by either correcting the source file
or adding a rule / mapping.

---

## Install

```bash
git clone <this repo>
cd data_analyst_agent
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

## Run the MCP server

```bash
# stdio (default) – for local MCP clients
python -m data_analyst_agent

# HTTP
python -m data_analyst_agent --transport http --port 8765
```

### Configure an MCP client

Example `claude_desktop_config.json` / `mcp.json` snippet:

```json
{
  "mcpServers": {
    "data-analyst-agent": {
      "command": "python",
      "args": ["-m", "data_analyst_agent"],
      "env": {
        "DAA_WORKSPACE": "/absolute/path/to/workspace",
        "DAA_CONFIDENCE_THRESHOLD": "0.7",
        "DAA_DAYFIRST": "true"
      }
    }
  }
}
```

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `DAA_WORKSPACE` | `./daa_workspace` | Root for all state (master workbook, queues, logs). |
| `DAA_CONFIDENCE_THRESHOLD` | `0.7` | Min row confidence to auto-accept (range 0–1). |
| `DAA_DAYFIRST` | `true` | Prefer day-first dates (UK convention). |
| `DAA_DEDUPE_TS_TOLERANCE` | `60` | Seconds tolerance when comparing timestamps. |

---

## MCP tool surface

| Tool | Purpose |
|---|---|
| `initialise_workspace` | Create the workspace and seeded Master Workbook. |
| `get_workspace_status` | Row counts, pending / quarantined / archived files. |
| `list_incoming_files` | Files awaiting ingestion. |
| `profile_file` | Preview a file (sheets, headers, mappings) without ingesting. |
| `ingest_incoming_file` | Run the pipeline on one file. |
| `ingest_all_pending` | Run the pipeline on every file in `incoming/`. |
| `query_master_data` | Filter `Master_Data` by exact-match fields. |
| `get_schema_registry` | Read the canonical schema. |
| `update_schema_field` | Add / update a canonical column (type, accepted values, defaults, keys). |
| `add_column_mapping` | Teach the agent a new header alias. |
| `add_value_mapping` | Teach the agent a new value alias (e.g. `"Seaport" → "sea"`). |
| `get_dq_issue_log` | Filter DQ events by ingestion id, status, or category. |
| `get_ingestion_log` | Per-worksheet run metadata. |
| `generate_audit_summary` | Plain-English narrative of what happened. |
| `export_dq_report` | Export DQ + Ingestion logs to a standalone workbook. |

Plus two **resources** (read-only JSON) for LLM grounding:

- `daa://schema` – current Schema_Registry.
- `daa://master-sample` – first 25 rows of Master_Data.

---

## Try it end-to-end

```bash
python examples/generate_sample_files.py        # writes 3 messy .xlsx files
python -m data_analyst_agent                    # run the MCP server
```

From your MCP client:

```
1. initialise_workspace
2. list_incoming_files
3. profile_file   → filename=ports_messy_may2024.xlsx
4. ingest_all_pending
5. generate_audit_summary
6. query_master_data  → filters={"port_code":"GBDOV"}
```

You should see:
- Dover's record superseded by the newer April file (auto-fixed).
- Folkestone inserted with a value mapping (`Rail Terminal → rail`).
- The row with a missing `port_code` rejected with a grain-mismatch log.
- The row with `"not a date"` rejected with a date-format log.
- An ambiguous `02/05/2024` row flagged (not written to master until reviewed).

---

## Tests

```bash
pytest
```

The test suite exercises the full pipeline end-to-end: the same messy inputs
used in the example above are fed through a temporary workspace and every
expected DQ outcome is asserted.

---

## Design principles

- **Append-only master.** Master_Data is never mutated in place. A superseded
  row is kept for audit; its replacement gets a new row with a fresh ingestion
  id and `record_hash`.
- **No silent fixes.** Every change is logged with an original value, a
  resolution, a confidence, and a status. Low-confidence rows are *flagged,
  not written*, until a human intervenes.
- **Explicit rules over heuristics.** The Schema_Registry and
  Reference_Mappings are the primary levers — extend them, don't patch code.
- **Deterministic.** Same input + same registry ⇒ identical output and logs.
- **Analyst-first outputs.** Everything lives in one Excel workbook; tooling
  is optional; the logs read like English.
