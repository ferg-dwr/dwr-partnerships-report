"""Tests for building the report from stored history."""

from datetime import UTC, datetime

import pytest

from dwr_report.ingest.export import COLUMNS, snapshot, write_csv
from dwr_report.ingest.history import connect, record, save_people
from dwr_report.ingest.loader import PartnershipData
from dwr_report.pipeline.live import build, main


def entry(item_id, version, modified_at, status="Active"):
    return {
        "id": str(item_id),
        "lastModifiedDateTime": modified_at,
        "lastModifiedBy": {"user": {"displayName": "Editor, Test@DWR"}},
        "fields": {
            "_UIVersionString": f"{version}.0",
            "PartnershipOrganization": ["Example's University", "Delta Lab"],
            "OrganizationType": ["University"],
            "DWRDivision_x002f_Office_x002f_P": "Flood Operations",
            "MainDWRPointofContactLookupId": "7",
            "StatusofPartnership": [status],
            "ApplicableScienceandTechnologyFi": ["Hydrology"],
            "TotalContractAmountv2": 1500.0,
            "LinktoProduct_x0028_s_x0029_": {"Url": "https://example.org", "Description": "x"},
        },
    }


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "history.db"
    db = connect(path)
    past = [entry(1, 2, "2026-03-01T20:00:00Z", "Ended"), entry(1, 1, "2026-01-01T20:00:00Z")]
    second = entry(2, 1, "2026-03-05T20:00:00Z")
    record(db, [past[0], second], lambda i: past if i == "1" else [])
    save_people(db, {"7": "Rivera, Sam@DWR"}.get)
    db.close()
    return path


@pytest.fixture
def db(db_path):
    connection = connect(db_path)
    yield connection
    connection.close()


def test_snapshot_uses_export_layout(db):
    row = snapshot(db)[0]
    assert list(row) == COLUMNS
    assert row["Partnership Organization Name"] == '["Example\'s University", "Delta Lab"]'
    assert row["Main DWR Point of Contact"] == "Rivera, Sam@DWR"
    assert row["Total Contract Amount v2"] == "1500"
    assert row["Total Contract Amount"] == ""
    assert row["Link to Main Product(s)"] == "https://example.org"
    assert row["Modified"] == "3/1/2026 12:00"


def test_columns_match_the_sample_export():
    sample = PartnershipData("data/latest.csv").df
    assert list(sample.columns)[: len(COLUMNS)] == COLUMNS


def test_snapshot_reconstructs_the_past(db):
    rows = snapshot(db, datetime(2026, 2, 1, tzinfo=UTC))
    assert [(r["ID"], r["Status of Partnership"]) for r in rows] == [("1", '["Active"]')]


def test_deleted_rows_leave_current_but_not_past_snapshots(db):
    kept = entry(2, 1, "2026-03-05T20:00:00Z")
    record(db, [kept], lambda i: [], synced_at="2026-04-01T00:00:00+00:00", allow_deletions=True)
    assert [r["ID"] for r in snapshot(db)] == ["2"]
    assert len(snapshot(db, datetime(2026, 3, 10, tzinfo=UTC))) == 2


def test_unresolved_contact_is_labelled(db):
    db.execute("DELETE FROM people")
    assert snapshot(db)[0]["Main DWR Point of Contact"] == "Unknown contact #7"


def test_people_are_looked_up_once(db):
    def fail(person_id):
        raise AssertionError("looked up a known person")

    save_people(db, fail)


def test_written_csv_loads_with_lists_parsed(db, tmp_path):
    path = tmp_path / "out.csv"
    write_csv(snapshot(db), path)
    orgs = PartnershipData(path).df["Partnership Organization Name"][0]
    assert orgs == ["Example's University", "Delta Lab"]


def test_build_offline_reports_changes(db_path, tmp_path):
    out = tmp_path / "out" / "index.html"
    build(db_path, out, days=36500, offline=True, work_dir=tmp_path)
    internal = (out.parent / "internal_report.html").read_text(encoding="utf-8")
    assert "What changed since" in internal and "+2 new" in internal
    # These two are published on GitHub Pages, so they must not name staff.
    for name in ("index.html", "treemap_coverage.html"):
        assert "Rivera" not in (out.parent / name).read_text(encoding="utf-8")


def test_offline_with_no_history_fails_clearly(tmp_path, capsys):
    assert main(["--db", str(tmp_path / "empty.db"), "--offline"]) == 1
    assert "No stored rows" in capsys.readouterr().err
