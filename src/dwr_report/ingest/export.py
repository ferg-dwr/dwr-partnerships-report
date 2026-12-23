"""
export.py — Turn stored row history into the CSV layout the report expects.

The charts and diff were written for Microsoft Lists CSV exports. Producing the
same columns from history.db lets them run unchanged on live data, for today or
for any past date.
"""

from __future__ import annotations

import csv
import json
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

# SharePoint internal field name -> CSV export column, in export order.
# Internal names are fixed when a column is created, so renaming a column in
# Microsoft Lists does not break this mapping.
FIELD_COLUMNS = {
    "PartnershipOrganization": "Partnership Organization Name",
    "Department_x002f_CenterNameofthe": (
        "Department, Center, Institute Name of the Partnership Organization"
    ),
    "OrganizationType": "Organization Type",
    "DescriptionofPartnershipActivity": "Description of Partnership Activity",
    "Name": "Partner's website and/or contact information",
    "DWRDivision_x002f_Office_x002f_P": "DWR Division/ Office/ Branch",
    "RelevantDWRProgram": "Relevant DWR Program(s) and/ or Project(s)",
    "MainDWRPointofContactLookupId": "Main DWR Point of Contact",
    "PartnershipType": "Partnership Type",
    "HowactivelyisDWRengagedinthispar": "How actively is DWR engaged in this partnership?",
    "StatusofPartnership": "Status of Partnership",
    "RelevantContract_x002f_Agreement": "Relevant Contract/ Agreement",
    "TotalContractAmount": "Total Contract Amount",
    "TotalContractAmountv2": "Total Contract Amount v2",
    "DWRInvestments": "DWR Investments",
    "ApplicableScienceandTechnologyFi": "Science and Technology Fields",
    "LinktoProduct_x0028_s_x0029_": "Link to Main Product(s)",
    "LinktoSecondaryProduct": "Link to Secondary Product",
    "DWRStrategicPlanAlignment": "DWR Strategic Plan Alignment",
    "Hasthispartnershiphadanychalleng": "Has this partnership had any challenges or barriers?",
    "Arethereopportunitiestoexpandori": (
        "Are there opportunities to expand or improve this partnership? "
        "If so, what would be needed?"
    ),
}
COLUMNS = ["ID", *FIELD_COLUMNS.values(), "Modified", "Modified By"]
CONTACT_FIELD = "MainDWRPointofContactLookupId"
PACIFIC = ZoneInfo("America/Los_Angeles")


def snapshot(db: sqlite3.Connection, as_of: datetime | None = None) -> list[dict[str, str]]:
    """Rows as they stood at `as_of` (default: now), in CSV export layout."""
    moment = (as_of or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    people = dict(db.execute("SELECT person_id, name FROM people"))
    versions = db.execute(
        "SELECT v.item_id, v.modified_at, v.modified_by, v.fields "
        "FROM row_versions v JOIN items i USING (item_id) "
        "WHERE v.modified_at <= ? AND (i.deleted_at IS NULL OR i.deleted_at > ?) "
        "ORDER BY v.item_id, v.modified_at, CAST(v.version AS REAL)",
        (moment, moment),
    )
    # Ordered oldest to newest, so the last version of each row wins.
    latest = {item_id: rest for item_id, *rest in versions}

    rows = []
    for item_id, (modified_at, modified_by, raw) in latest.items():
        fields = json.loads(raw)
        contact = fields.get(CONTACT_FIELD)
        if contact:
            fields[CONTACT_FIELD] = people.get(str(contact), f"Unknown contact #{contact}")
        row = {column: _cell(fields.get(name)) for name, column in FIELD_COLUMNS.items()}
        local = datetime.fromisoformat(modified_at).astimezone(PACIFIC)
        rows.append(
            {
                "ID": str(item_id),
                **row,
                "Modified": f"{local.month}/{local.day}/{local.year} {local:%H:%M}",
                "Modified By": modified_by,
            }
        )
    return rows


def write_csv(rows: list[dict[str, str]], path: Path) -> None:
    """Write rows to a CSV readable only by the current user."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def _cell(value: Any) -> str:
    """Format a Graph value the way a Microsoft Lists CSV export does."""
    if value is None:
        return ""
    if isinstance(value, list):
        return json.dumps(value, ensure_ascii=False) if value else ""
    if isinstance(value, dict):  # hyperlink column
        return str(value.get("Url") or "")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)
