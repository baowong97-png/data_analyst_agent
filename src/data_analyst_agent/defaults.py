"""Default canonical schema and reference mappings.

These seed the Schema_Registry and Reference_Mappings sheets the first time a
master workbook is created. They encode the Border Force ports & regions
domain and can be extended at runtime via MCP tools without code changes.
"""
from __future__ import annotations

from typing import Sequence

# Sheet names -----------------------------------------------------------------

SHEET_MASTER = "Master_Data"
SHEET_SCHEMA = "Schema_Registry"
SHEET_MAPPINGS = "Reference_Mappings"
SHEET_DQ = "DQ_Issue_Log"
SHEET_INGESTION = "Ingestion_Log"

ALL_SHEETS: tuple[str, ...] = (
    SHEET_MASTER,
    SHEET_SCHEMA,
    SHEET_MAPPINGS,
    SHEET_DQ,
    SHEET_INGESTION,
)

# Metadata columns automatically appended to every Master_Data row.
METADATA_COLUMNS: tuple[str, ...] = (
    "source_file",
    "source_worksheet",
    "ingestion_id",
    "ingestion_timestamp",
    "record_hash",
)

# Schema_Registry columns -----------------------------------------------------

SCHEMA_REGISTRY_COLUMNS: tuple[str, ...] = (
    "column_name",
    "data_type",       # string | number | integer | date | datetime | boolean
    "description",
    "accepted_values", # pipe-separated canonical values, empty = open
    "default_value",
    "is_required",     # "true" / "false"
    "is_business_key", # "true" / "false"
)

REFERENCE_MAPPING_COLUMNS: tuple[str, ...] = (
    "mapping_type",    # "column" or "value"
    "scope",           # "*" for column mappings, canonical column name for value mappings
    "source_value",    # normalised incoming text
    "canonical_value", # what to map to
    "notes",
)

DQ_LOG_COLUMNS: tuple[str, ...] = (
    "logged_at",
    "ingestion_id",
    "source_file",
    "source_worksheet",
    "row_index",
    "issue_category",
    "field",
    "original_value",
    "resolution_applied",
    "new_value",
    "confidence",      # "high" | "medium" | "low"
    "status",          # "auto-fixed" | "flagged" | "rejected"
)

INGESTION_LOG_COLUMNS: tuple[str, ...] = (
    "ingestion_id",
    "filename",
    "worksheet",
    "ingested_at",
    "raw_rows",
    "accepted_rows",
    "rejected_rows",
    "flagged_rows",
    "status",          # "success" | "partial" | "failed"
    "notes",
)

# Canonical schema for Border Force ports & regions ---------------------------

CANONICAL_SCHEMA: tuple[dict[str, str], ...] = (
    {
        "column_name": "port_code",
        "data_type": "string",
        "description": "Unique port identifier (UN/LOCODE or BF internal code), uppercase.",
        "accepted_values": "",
        "default_value": "",
        "is_required": "true",
        "is_business_key": "true",
    },
    {
        "column_name": "port_name",
        "data_type": "string",
        "description": "Official port name in title case.",
        "accepted_values": "",
        "default_value": "",
        "is_required": "true",
        "is_business_key": "false",
    },
    {
        "column_name": "port_type",
        "data_type": "string",
        "description": "Mode of border crossing.",
        "accepted_values": "sea|air|rail|land",
        "default_value": "",
        "is_required": "true",
        "is_business_key": "false",
    },
    {
        "column_name": "region",
        "data_type": "string",
        "description": "Operational Border Force region (e.g. South East, North West).",
        "accepted_values": "",
        "default_value": "",
        "is_required": "true",
        "is_business_key": "false",
    },
    {
        "column_name": "country",
        "data_type": "string",
        "description": "ISO 3166-1 alpha-2 country code.",
        "accepted_values": "",
        "default_value": "GB",
        "is_required": "false",
        "is_business_key": "false",
    },
    {
        "column_name": "latitude",
        "data_type": "number",
        "description": "Latitude, WGS84 decimal degrees.",
        "accepted_values": "",
        "default_value": "",
        "is_required": "false",
        "is_business_key": "false",
    },
    {
        "column_name": "longitude",
        "data_type": "number",
        "description": "Longitude, WGS84 decimal degrees.",
        "accepted_values": "",
        "default_value": "",
        "is_required": "false",
        "is_business_key": "false",
    },
    {
        "column_name": "status",
        "data_type": "string",
        "description": "Operational status of the port.",
        "accepted_values": "active|inactive|provisional|closed",
        "default_value": "active",
        "is_required": "false",
        "is_business_key": "false",
    },
    {
        "column_name": "effective_date",
        "data_type": "date",
        "description": "Date the record becomes effective (ISO 8601, YYYY-MM-DD).",
        "accepted_values": "",
        "default_value": "",
        "is_required": "true",
        "is_business_key": "true",
    },
    {
        "column_name": "last_updated",
        "data_type": "datetime",
        "description": "Source system last-update timestamp (ISO 8601).",
        "accepted_values": "",
        "default_value": "",
        "is_required": "false",
        "is_business_key": "false",
    },
)

# Seed mappings ---------------------------------------------------------------

DEFAULT_COLUMN_MAPPINGS: Sequence[tuple[str, str, str, str, str]] = (
    # (mapping_type, scope, source_value, canonical_value, notes)
    ("column", "*", "port code", "port_code", "Common alias."),
    ("column", "*", "portcode", "port_code", ""),
    ("column", "*", "port id", "port_code", ""),
    ("column", "*", "port_id", "port_code", ""),
    ("column", "*", "locode", "port_code", "UN/LOCODE column."),
    ("column", "*", "un_locode", "port_code", ""),
    ("column", "*", "bf_code", "port_code", "Legacy BF code column."),
    ("column", "*", "port name", "port_name", ""),
    ("column", "*", "portname", "port_name", ""),
    ("column", "*", "port", "port_name", "Ambiguous – may also map to code."),
    ("column", "*", "name", "port_name", ""),
    ("column", "*", "port type", "port_type", ""),
    ("column", "*", "type", "port_type", ""),
    ("column", "*", "category", "port_type", ""),
    ("column", "*", "mode", "port_type", ""),
    ("column", "*", "operational region", "region", ""),
    ("column", "*", "bf region", "region", ""),
    ("column", "*", "uk region", "region", ""),
    ("column", "*", "region name", "region", ""),
    ("column", "*", "ctry", "country", ""),
    ("column", "*", "country code", "country", ""),
    ("column", "*", "iso country", "country", ""),
    ("column", "*", "nation", "country", ""),
    ("column", "*", "lat", "latitude", ""),
    ("column", "*", "latitude_deg", "latitude", ""),
    ("column", "*", "lng", "longitude", ""),
    ("column", "*", "lon", "longitude", ""),
    ("column", "*", "long", "longitude", ""),
    ("column", "*", "longitude_deg", "longitude", ""),
    ("column", "*", "operational status", "status", ""),
    ("column", "*", "state", "status", ""),
    ("column", "*", "valid from", "effective_date", ""),
    ("column", "*", "effective from", "effective_date", ""),
    ("column", "*", "start date", "effective_date", ""),
    ("column", "*", "as of", "effective_date", ""),
    ("column", "*", "updated", "last_updated", ""),
    ("column", "*", "modified", "last_updated", ""),
    ("column", "*", "last modified", "last_updated", ""),
    ("column", "*", "updated_at", "last_updated", ""),
)

DEFAULT_VALUE_MAPPINGS: Sequence[tuple[str, str, str, str, str]] = (
    # port_type
    ("value", "port_type", "seaport", "sea", ""),
    ("value", "port_type", "sea port", "sea", ""),
    ("value", "port_type", "maritime", "sea", ""),
    ("value", "port_type", "ferry", "sea", ""),
    ("value", "port_type", "ferry terminal", "sea", ""),
    ("value", "port_type", "harbour", "sea", ""),
    ("value", "port_type", "s", "sea", "Legacy one-letter code."),
    ("value", "port_type", "airport", "air", ""),
    ("value", "port_type", "air port", "air", ""),
    ("value", "port_type", "aviation", "air", ""),
    ("value", "port_type", "a", "air", "Legacy one-letter code."),
    ("value", "port_type", "rail terminal", "rail", ""),
    ("value", "port_type", "railway", "rail", ""),
    ("value", "port_type", "channel tunnel", "rail", ""),
    ("value", "port_type", "eurotunnel", "rail", ""),
    ("value", "port_type", "r", "rail", "Legacy one-letter code."),
    ("value", "port_type", "land border", "land", ""),
    ("value", "port_type", "border crossing", "land", ""),
    ("value", "port_type", "l", "land", "Legacy one-letter code."),
    # status
    ("value", "status", "a", "active", "Legacy one-letter code."),
    ("value", "status", "act", "active", ""),
    ("value", "status", "operational", "active", ""),
    ("value", "status", "open", "active", ""),
    ("value", "status", "live", "active", ""),
    ("value", "status", "i", "inactive", "Legacy one-letter code."),
    ("value", "status", "non-operational", "inactive", ""),
    ("value", "status", "suspended", "inactive", ""),
    ("value", "status", "c", "closed", "Legacy one-letter code."),
    ("value", "status", "decommissioned", "closed", ""),
    ("value", "status", "shut", "closed", ""),
    ("value", "status", "p", "provisional", "Legacy one-letter code."),
    ("value", "status", "pending", "provisional", ""),
    ("value", "status", "proposed", "provisional", ""),
    # country
    ("value", "country", "uk", "GB", ""),
    ("value", "country", "u.k.", "GB", ""),
    ("value", "country", "united kingdom", "GB", ""),
    ("value", "country", "great britain", "GB", ""),
    ("value", "country", "england", "GB", ""),
    ("value", "country", "scotland", "GB", ""),
    ("value", "country", "wales", "GB", ""),
    ("value", "country", "northern ireland", "GB", ""),
    ("value", "country", "ireland", "IE", ""),
    ("value", "country", "republic of ireland", "IE", ""),
    ("value", "country", "eire", "IE", ""),
    ("value", "country", "france", "FR", ""),
    ("value", "country", "fra", "FR", ""),
    ("value", "country", "belgium", "BE", ""),
    ("value", "country", "netherlands", "NL", ""),
    ("value", "country", "holland", "NL", ""),
    ("value", "country", "germany", "DE", ""),
    ("value", "country", "spain", "ES", ""),
    # region (light-touch, common synonyms)
    ("value", "region", "se", "South East", ""),
    ("value", "region", "sw", "South West", ""),
    ("value", "region", "ne", "North East", ""),
    ("value", "region", "nw", "North West", ""),
    ("value", "region", "northen ireland", "Northern Ireland", "Common typo."),
    ("value", "region", "n ireland", "Northern Ireland", ""),
)
