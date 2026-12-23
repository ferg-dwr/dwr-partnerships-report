"""
history.py — Permanent row history for the partnership inventory, in SQLite.

Microsoft Lists caps how many versions it keeps and drops them when a row is
deleted. This database keeps every version it has ever seen, and records when
rows disappear.

    python -m dwr_report.ingest.history sync           # update from Microsoft Lists
    python -m dwr_report.ingest.history load FILE      # import a sharepoint.py backup
    python -m dwr_report.ingest.history summary        # counts only, no row data

The database holds partner contacts and staff names: it lives in the gitignored
data/private/ and must never be committed.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

from dwr_report.ingest.sharepoint import BACKUP_DIR, Settings, SharePointError, SharePointList

DB_PATH = BACKUP_DIR / "history.db"

# Refuse a sync that would mark more than this share of rows deleted: a partial
# reply or lost permission is likelier than a mass deletion.
MAX_DELETED_SHARE = 0.2

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    item_id    INTEGER PRIMARY KEY,
    first_seen TEXT NOT NULL,
    deleted_at TEXT              -- when a sync first found the row missing
);
CREATE TABLE IF NOT EXISTS row_versions (
    item_id     INTEGER NOT NULL REFERENCES items (item_id),
    version     TEXT NOT NULL,
    modified_at TEXT NOT NULL,
    modified_by TEXT NOT NULL,
    fields      TEXT NOT NULL,   -- JSON, keyed by SharePoint internal name
    -- modified_at is included so edits are still kept if versioning is turned
    -- off in the list and the version number stops advancing.
    PRIMARY KEY (item_id, version, modified_at)
);
CREATE TABLE IF NOT EXISTS people (
    person_id TEXT PRIMARY KEY,  -- rows store only this ID for the DWR contact
    name      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS syncs (
    synced_at    TEXT NOT NULL,
    rows_seen    INTEGER NOT NULL,
    new_rows     INTEGER NOT NULL,
    new_versions INTEGER NOT NULL,
    deleted_rows INTEGER NOT NULL
);
"""

# Present only on current rows, or different on every request.
DROPPED_FIELDS = {"@odata.etag", "ContentType", "LinkTitle", "LinkTitleNoMenu"}

# Stored, but not edits a person made to the partnership.
HOUSEKEEPING_FIELDS = {
    "AppEditorLookupId",
    "AuthorLookupId",
    "Created",
    "Edit",
    "EditorLookupId",
    "FolderChildCount",
    "ItemChildCount",
    "Modified",
    "id",
}

Record = dict[str, Any]


class HistoryError(RuntimeError):
    """A sync that was refused because its input looks wrong."""


@dataclass(frozen=True)
class SyncResult:
    rows_seen: int
    new_rows: int
    new_versions: int
    deleted_rows: int


@dataclass(frozen=True)
class Change:
    item_id: int
    version: str
    modified_at: str
    modified_by: str
    field: str
    old: Any
    new: Any


def connect(path: Path = DB_PATH) -> sqlite3.Connection:
    """Open the database, creating it readable only by the current user."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
    db = sqlite3.connect(path)
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript(SCHEMA)
    return db


def record(
    db: sqlite3.Connection,
    items: list[Record],
    fetch_versions: Callable[[str], Iterable[Record]],
    *,
    synced_at: str | None = None,
    allow_deletions: bool = False,
) -> SyncResult:
    """
    Store anything not seen before, and mark rows missing from `items` as deleted.

    Versions are fetched only for rows whose current version is new, so a sync
    with no edits needs no extra requests. All writes happen in one transaction.
    """
    synced_at = synced_at or datetime.now(UTC).isoformat(timespec="seconds")
    current = {int(item["id"]): item for item in items}
    known = {row[0] for row in db.execute("SELECT item_id FROM items")}
    active = {row[0] for row in db.execute("SELECT item_id FROM items WHERE deleted_at IS NULL")}
    stored = set(db.execute("SELECT item_id, version, modified_at FROM row_versions"))

    deleted = active - current.keys()
    if not allow_deletions and len(deleted) > MAX_DELETED_SHARE * len(active):
        raise HistoryError(
            f"{len(deleted)} of {len(active)} rows are missing from the list. Nothing was "
            "changed. If they were really deleted, rerun with --allow-deletions."
        )

    changed = [i for i, item in current.items() if _key(i, item) not in stored]
    with ThreadPoolExecutor(max_workers=4) as pool:
        fetched = list(pool.map(lambda i: list(fetch_versions(str(i))), changed))

    new: dict[tuple[int, str, str], Record] = {}
    for item_id, versions in zip(changed, fetched, strict=True):
        # The current row goes last: it is normally the newest version again.
        for entry in [*versions, current[item_id]]:
            key = _key(item_id, entry)
            if key not in stored:
                new.setdefault(key, entry)

    with db:
        db.executemany(
            "INSERT INTO items (item_id, first_seen) VALUES (?, ?) "
            "ON CONFLICT (item_id) DO UPDATE SET deleted_at = NULL",
            [(i, synced_at) for i in current],
        )
        db.executemany(
            "INSERT INTO row_versions VALUES (?, ?, ?, ?, ?)",
            [(*key, _editor(entry), _fields_json(entry)) for key, entry in new.items()],
        )
        db.executemany(
            "UPDATE items SET deleted_at = ? WHERE item_id = ?", [(synced_at, i) for i in deleted]
        )
        result = SyncResult(len(current), len(current.keys() - known), len(new), len(deleted))
        db.execute(
            "INSERT INTO syncs VALUES (?, ?, ?, ?, ?)",
            (
                synced_at,
                result.rows_seen,
                result.new_rows,
                result.new_versions,
                result.deleted_rows,
            ),
        )
    return result


def save_people(db: sqlite3.Connection, lookup: Callable[[str], str | None]) -> None:
    """Store names for any DWR contacts not looked up yet, past contacts included."""
    unknown = [
        row[0]
        for row in db.execute(
            "SELECT DISTINCT json_extract(fields, '$.MainDWRPointofContactLookupId') AS person "
            "FROM row_versions WHERE person IS NOT NULL "
            "AND person NOT IN (SELECT person_id FROM people)"
        )
    ]
    with ThreadPoolExecutor(max_workers=4) as pool:
        names = list(pool.map(lookup, unknown))
    with db:
        db.executemany(
            "INSERT INTO people VALUES (?, ?)",
            [(person, name) for person, name in zip(unknown, names, strict=True) if name],
        )


def sync(db: sqlite3.Connection, *, allow_deletions: bool = False) -> SyncResult:
    """Update the database from Microsoft Lists, using settings from the environment."""
    load_dotenv(".env", interpolate=False)
    source = SharePointList(Settings.from_env())
    source.sign_in()
    result = record(db, source.items(), source.versions, allow_deletions=allow_deletions)
    save_people(db, source.person_name)
    return result


def changes(db: sqlite3.Connection, item_id: int | None = None) -> Iterator[Change]:
    """Field-by-field edits between consecutive versions, oldest first within a row."""
    rows = db.execute(
        "SELECT item_id, version, modified_at, modified_by, fields FROM row_versions "
        "WHERE ? IS NULL OR item_id = ? "
        "ORDER BY item_id, modified_at, CAST(version AS REAL)",
        (item_id, item_id),
    )
    previous_id: int | None = None
    previous: Record = {}
    for id_, version, modified_at, modified_by, raw in rows:
        fields = json.loads(raw)
        if id_ == previous_id:
            for name in sorted((fields.keys() | previous.keys()) - HOUSEKEEPING_FIELDS):
                old, new = previous.get(name), fields.get(name)
                if old != new and not name.startswith("_"):
                    yield Change(id_, version, modified_at, modified_by, name, old, new)
        previous_id, previous = id_, fields


def _key(item_id: int, entry: Record) -> tuple[int, str, str]:
    """Identify a version. Works for both current rows and version records."""
    return item_id, entry["fields"]["_UIVersionString"], entry["lastModifiedDateTime"]


def _editor(entry: Record) -> str:
    """Name of whoever saved this version: a person, or an app."""
    for identity in (entry.get("lastModifiedBy") or {}).values():
        if isinstance(identity, dict) and identity.get("displayName"):
            return str(identity["displayName"])
    return ""


def _fields_json(entry: Record) -> str:
    kept = {k: v for k, v in entry["fields"].items() if k not in DROPPED_FIELDS}
    return json.dumps(kept, sort_keys=True, ensure_ascii=False)


def _print_summary(db: sqlite3.Connection) -> None:
    def one(sql: str) -> Any:
        return db.execute(sql).fetchone()[0]

    print(
        f"Rows:     {one('SELECT COUNT(*) FROM items WHERE deleted_at IS NULL')} active, ", end=""
    )
    print(f"{one('SELECT COUNT(*) FROM items WHERE deleted_at IS NOT NULL')} deleted")
    print(f"Versions: {one('SELECT COUNT(*) FROM row_versions')}")
    print(f"Edits:    {sum(1 for _ in changes(db))} field changes")
    print(
        f"Syncs:    {one('SELECT COUNT(*) FROM syncs')}, last {one('SELECT MAX(synced_at) FROM syncs')}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Keep the inventory's row history")
    parser.add_argument("--db", type=Path, default=DB_PATH)
    commands = parser.add_subparsers(dest="command", required=True)
    sync_args = commands.add_parser("sync", help="update from Microsoft Lists")
    sync_args.add_argument("--allow-deletions", action="store_true")
    load = commands.add_parser("load", help="import a backup into an empty database")
    load.add_argument("file", type=Path)
    commands.add_parser("summary", help="show counts")
    args = parser.parse_args(argv)

    try:
        with closing(connect(args.db)) as db:
            result = None
            if args.command == "sync":
                result = sync(db, allow_deletions=args.allow_deletions)
            elif args.command == "load":
                # A backup is older than any later sync, so it would undo deletions.
                if db.execute("SELECT 1 FROM syncs LIMIT 1").fetchone():
                    raise HistoryError("Backups can only be loaded into an empty database")
                saved = json.loads(args.file.read_text())
                result = record(
                    db,
                    saved["items"],
                    lambda i: saved["versions"].get(i, []),
                    synced_at=saved["captured_at"],
                )
            if result:
                print(
                    f"{result.rows_seen} rows read: {result.new_rows} new, "
                    f"{result.deleted_rows} deleted, {result.new_versions} new version(s) saved"
                )
            _print_summary(db)
    except (HistoryError, SharePointError, requests.RequestException, OSError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
