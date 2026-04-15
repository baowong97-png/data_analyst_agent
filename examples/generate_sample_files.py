"""Generate a handful of messy sample Excel files to demonstrate the agent.

Run with::

    python examples/generate_sample_files.py

This drops three .xlsx files into ``daa_workspace/incoming`` that between them
exercise every data-quality category the agent is designed to handle.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parent.parent
INCOMING = ROOT / "daa_workspace" / "incoming"
INCOMING.mkdir(parents=True, exist_ok=True)


# File 1 – legacy schema, one-letter codes, mixed date formats ----------------

file1 = pd.DataFrame(
    [
        {
            "Port Code": "GBDOV",
            "Port Name": "  dover ",
            "Type": "Sea Port",
            "UK Region": "SE",
            "Ctry": "UK",
            "Lat": "51.12",
            "Lng": "1.31",
            "Operational Status": "A",
            "Valid From": "01/03/2024",
            "Updated": "2024-03-01 09:00",
        },
        {
            "Port Code": "GBHHE",
            "Port Name": "Heathrow Terminal 5",
            "Type": "Air",
            "UK Region": "South East",
            "Ctry": "United Kingdom",
            "Lat": "51.47",
            "Lng": "-0.45",
            "Operational Status": "Operational",
            "Valid From": "15/02/2024",
            "Updated": "2024-02-15T08:30:00",
        },
    ]
)

# File 2 – new schema, duplicate vs file1, newer data -------------------------

file2 = pd.DataFrame(
    [
        {
            "port_code": "GBDOV",
            "port_name": "Dover",
            "port_type": "Sea",
            "region": "South East",
            "country": "GB",
            "latitude": "51.1279",
            "longitude": "1.3134",
            "status": "active",
            "effective_date": "2024-04-01",
            "last_updated": "2024-04-01T10:00:00",
        },
        {
            "port_code": "GBFXT",
            "port_name": "Folkestone",
            "port_type": "Rail Terminal",   # maps → rail
            "region": "South East",
            "country": "UK",                 # maps → GB
            "latitude": "51.08",
            "longitude": "1.17",
            "status": "Open",                # maps → active
            "effective_date": "2024-04-01",
            "last_updated": "2024-04-01T10:00:00",
        },
    ]
)

# File 3 – problematic rows: missing business key, unparseable date -----------

file3 = pd.DataFrame(
    [
        {
            "port_code": "",                 # missing business key → rejected
            "port_name": "Unknown",
            "port_type": "sea",
            "region": "North East",
            "country": "GB",
            "effective_date": "2024-05-01",
        },
        {
            "port_code": "GBNCL",
            "port_name": "Port of Tyne",
            "port_type": "Seaport",
            "region": "North East",
            "country": "GB",
            "effective_date": "not a date",  # rejected by date parser
        },
        {
            "port_code": "GBNCL",
            "port_name": "Port of Tyne",
            "port_type": "Seaport",
            "region": "NE",                  # maps → North East
            "country": "GB",
            "effective_date": "02/05/2024",  # ambiguous slash → medium confidence
            "last_updated": "2024-05-02",
        },
    ]
)


if __name__ == "__main__":
    file1.to_excel(INCOMING / "ports_legacy_mar2024.xlsx", index=False)
    file2.to_excel(INCOMING / "ports_current_apr2024.xlsx", index=False)
    file3.to_excel(INCOMING / "ports_messy_may2024.xlsx", index=False)
    for f in sorted(INCOMING.glob("*.xlsx")):
        print(f"wrote {f}")
