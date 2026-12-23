"""
live.py — Build the report from live Microsoft Lists data instead of a CSV upload.

    python -m dwr_report.pipeline.live                 # sync, then build
    python -m dwr_report.pipeline.live --offline       # build from stored history
    python -m dwr_report.pipeline.live --days 90       # compare with 90 days ago

Reads and writes only gitignored locations: the output contains real data.
"""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import requests

from dwr_report.ingest.export import snapshot, write_csv
from dwr_report.ingest.history import DB_PATH, HistoryError, connect, sync
from dwr_report.ingest.sharepoint import BACKUP_DIR, SharePointError
from dwr_report.pipeline.diff import diff_csvs, to_dict
from dwr_report.pipeline.generate_report import generate


def build(
    db_path: Path,
    output: Path,
    *,
    days: int = 30,
    offline: bool = False,
    pdf: bool = False,
    work_dir: Path = BACKUP_DIR,
) -> None:
    since = datetime.now(UTC) - timedelta(days=days)
    with closing(connect(db_path)) as db:
        if not offline:
            result = sync(db)
            print(f"Synced: {result.new_versions} new version(s), {result.deleted_rows} deleted")
        current, previous = snapshot(db), snapshot(db, since)
    if not current:
        raise HistoryError("No stored rows. Run without --offline first.")

    current_csv, previous_csv = work_dir / "inventory.csv", work_dir / "inventory_previous.csv"
    write_csv(current, current_csv)
    write_csv(previous, previous_csv)

    diff = to_dict(diff_csvs(previous_csv, current_csv))
    diff["title"] = f"What changed since {since:%B} {since.day}, {since.year}"
    # Collision warnings guard against reused IDs in hand-made exports.
    # SharePoint never reuses an ID, so here they would only flag renames.
    diff["warnings"] = [w for w in diff["warnings"] if w["kind"] != "collision"]
    diff_path = work_dir / "diff.json"
    diff_path.write_text(json.dumps(diff, indent=2))

    generate(current_csv, diff_path, output, pdf=pdf)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the report from Microsoft Lists")
    parser.add_argument("--db", type=Path, default=DB_PATH)
    parser.add_argument("--output", type=Path, default=Path("reports/index.html"))
    parser.add_argument("--days", type=int, default=30, help="how far back to compare")
    parser.add_argument("--offline", action="store_true", help="use stored history, no sync")
    parser.add_argument("--pdf", action="store_true")
    args = parser.parse_args(argv)
    try:
        build(args.db, args.output, days=args.days, offline=args.offline, pdf=args.pdf)
    except (HistoryError, SharePointError, requests.RequestException) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
