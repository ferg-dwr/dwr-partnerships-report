"""Tests for the SQLite row history."""

import json
import stat

import pytest

from dwr_report.ingest.history import HistoryError, changes, connect, main, record


def entry(item_id, version, status="Active", day=None, **extra):
    """A Graph list item or version record: both share this shape."""
    return {
        "id": str(item_id),
        "lastModifiedDateTime": f"2026-01-{day or version:02d}T00:00:00Z",
        "lastModifiedBy": {"user": {"displayName": "Test Editor"}},
        "fields": {"_UIVersionString": f"{version}.0", "Status": status, "Modified": "x", **extra},
    }


@pytest.fixture
def db(tmp_path):
    connection = connect(tmp_path / "history.db")
    yield connection
    connection.close()


def count(db, table="row_versions"):
    return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_first_sync_stores_every_version(db):
    past = {"1": [entry(1, 2, "Ended"), entry(1, 1)], "2": [entry(2, 1)]}
    result = record(db, [entry(1, 2, "Ended"), entry(2, 1)], past.__getitem__)
    assert (result.new_rows, result.new_versions, result.deleted_rows) == (2, 3, 0)


def test_unchanged_rows_are_not_fetched_again(db):
    record(db, [entry(1, 1)], lambda i: [])

    def fail(item_id):
        raise AssertionError("fetched an unchanged row")

    assert record(db, [entry(1, 1)], fail).new_versions == 0
    assert count(db) == 1


def test_versions_survive_being_trimmed_by_sharepoint(db):
    record(db, [entry(1, 1)], lambda i: [entry(1, 1)])
    record(db, [entry(1, 3)], lambda i: [entry(1, 3)])
    assert count(db) == 2


def test_edits_are_kept_when_versioning_is_off(db):
    record(db, [entry(1, 1, "Active", day=1)], lambda i: [])
    record(db, [entry(1, 1, "Ended", day=5)], lambda i: [])
    assert [(c.old, c.new) for c in changes(db)] == [("Active", "Ended")]


def test_deleted_row_keeps_history_and_can_return(db):
    rows = [entry(i, 1) for i in range(1, 11)]
    record(db, rows, lambda i: [])
    assert record(db, rows[1:], lambda i: [], synced_at="2026-02-01").deleted_rows == 1
    sql = "SELECT deleted_at FROM items WHERE item_id = 1"
    assert db.execute(sql).fetchone() == ("2026-02-01",)
    assert count(db) == 10

    assert record(db, rows[1:], lambda i: []).deleted_rows == 0
    record(db, rows, lambda i: [])
    assert db.execute(sql).fetchone() == (None,)


def test_mass_deletion_is_refused_unless_allowed(db):
    record(db, [entry(1, 1), entry(2, 1)], lambda i: [])
    with pytest.raises(HistoryError, match="2 of 2 rows"):
        record(db, [], lambda i: [])
    assert count(db, "syncs") == 1
    assert record(db, [], lambda i: [], allow_deletions=True).deleted_rows == 2


def test_failed_fetch_writes_nothing(db):
    def fail(item_id):
        raise RuntimeError("network")

    with pytest.raises(RuntimeError):
        record(db, [entry(1, 1)], fail)
    assert count(db, "items") == count(db) == count(db, "syncs") == 0


def test_changes_are_ordered_and_skip_housekeeping(db):
    past = [entry(1, v, f"s{v}", Modified=str(v)) for v in (10, 9, 2)]
    record(db, [past[0]], lambda i: past)
    found = list(changes(db, item_id=1))
    assert [(c.version, c.field, c.old, c.new) for c in found] == [
        ("9.0", "Status", "s2", "s9"),
        ("10.0", "Status", "s9", "s10"),
    ]
    assert found[0].modified_by == "Test Editor"


def test_load_command_imports_once_and_hides_row_data(tmp_path, capsys):
    backup, path = tmp_path / "backup.json", tmp_path / "h.db"
    saved = {
        "captured_at": "2026-01-09",
        "items": [entry(1, 2, "Private")],
        "versions": {"1": [entry(1, 2, "Private"), entry(1, 1)]},
    }
    backup.write_text(json.dumps(saved))
    assert main(["--db", str(path), "load", str(backup)]) == 0
    out = capsys.readouterr().out
    assert "2 new version(s)" in out and "1 field changes" in out and "Private" not in out
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert main(["--db", str(path), "load", str(backup)]) == 1
