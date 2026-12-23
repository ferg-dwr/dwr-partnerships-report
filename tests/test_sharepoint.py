"""Tests for the Microsoft Lists client. No network: a fake session serves Graph replies."""

import base64
import json
import stat

import pytest

from dwr_report.ingest.sharepoint import (
    GRAPH,
    Settings,
    SharePointError,
    SharePointList,
    backup,
    check,
)

ENV = {
    "AZURE_TENANT_ID": "tenant",
    "AZURE_CLIENT_ID": "client",
    "AZURE_CLIENT_SECRET": "s3cret-value",
    "SHAREPOINT_SITE_URL": "https://example.sharepoint.com/sites/Science Team/",
    "SHAREPOINT_LIST_NAME": "Partner Inventory",
}
SITE = f"{GRAPH}/sites/example.sharepoint.com:/sites/Science%20Team"
LIST = f"{GRAPH}/sites/site-1/lists/list-1"
ITEMS = f"{LIST}/items?$expand=fields&$top=200"


class FakeResponse:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status
        self.ok, self.reason = status < 400, "reason"

    def json(self):
        return self.body


class FakeSession:
    def __init__(self, routes, token_reply=None):
        claims = base64.urlsafe_b64encode(json.dumps({"roles": ["Sites.Read.All"]}).encode())
        token = f"x.{claims.decode().rstrip('=')}.x"
        self.routes, self.headers = routes, {}
        self.token_reply = token_reply or FakeResponse({"access_token": token})

    def post(self, url, data, timeout):
        return self.token_reply

    def get(self, url, timeout):
        missing = FakeResponse({"error": {"code": "itemNotFound", "message": "no"}}, 404)
        return self.routes.get(url, missing)


def make_routes():
    def version_url(i):
        return f"{LIST}/items/{i}/versions?$expand=fields"

    return {
        SITE: FakeResponse({"id": "site-1"}),
        f"{GRAPH}/sites/site-1/lists/Partner%20Inventory": FakeResponse({"id": "list-1"}),
        f"{LIST}/columns": FakeResponse(
            {"value": [{"name": "field_1", "displayName": "Organization"}]}
        ),
        ITEMS: FakeResponse(
            {
                "value": [
                    {"id": "1", "lastModifiedDateTime": "2026-01-01", "fields": {"field_1": "Acme"}}
                ],
                "@odata.nextLink": "https://next",
            }
        ),
        "https://next": FakeResponse(
            {"value": [{"id": "2", "lastModifiedDateTime": "2026-02-01", "fields": {}}]}
        ),
        version_url(1): FakeResponse({"value": [{"id": "1.0", "fields": {"field_1": "Acme"}}]}),
        version_url(2): FakeResponse({"value": [{"id": "2.0", "fields": {"a": 1}}, {"id": "1.0"}]}),
    }


def make_source(routes=None, **kwargs):
    session = FakeSession(make_routes() if routes is None else routes, **kwargs)
    return SharePointList(Settings.from_env(ENV), session)


def test_missing_settings_are_named():
    with pytest.raises(SharePointError, match="AZURE_CLIENT_SECRET"):
        Settings.from_env({**ENV, "AZURE_CLIENT_SECRET": " "})


def test_secret_is_not_in_repr():
    assert "s3cret-value" not in repr(Settings.from_env(ENV))


def test_sign_in_failure_reports_reason():
    reply = FakeResponse({"error_description": "AADSTS7000222: expired\nTrace"}, 401)
    with pytest.raises(SharePointError, match=r"AADSTS7000222: expired$"):
        make_source(token_reply=reply).sign_in()


def test_items_follow_next_link():
    assert [i["id"] for i in make_source().items()] == ["1", "2"]


def test_graph_error_includes_status_and_code():
    with pytest.raises(SharePointError, match="404 itemNotFound"):
        make_source(routes={}).items()


def test_check_reports_access_without_row_data(capsys):
    check(make_source())
    out = capsys.readouterr().out
    assert "Sites.Read.All" in out
    assert "Rows:        2" in out
    assert "Organization <- field_1" in out
    assert "2 version(s) of the latest-edited row, 1 with field values" in out
    assert "Acme" not in out and "s3cret-value" not in out


def test_backup_saves_rows_and_versions_privately(tmp_path):
    path = backup(make_source(), tmp_path)
    saved = json.loads(path.read_text())
    assert len(saved["items"]) == 2
    assert len(saved["versions"]["2"]) == 2
    assert saved["version_errors"] == {}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_backup_keeps_rows_when_history_is_denied(tmp_path):
    routes = {k: v for k, v in make_routes().items() if "/versions" not in k}
    saved = json.loads(backup(make_source(routes), tmp_path).read_text())
    assert len(saved["items"]) == 2
    assert set(saved["version_errors"]) == {"1", "2"}


def test_check_and_backup_survive_column_failure(tmp_path, capsys):
    error = {"error": {"code": "generalException", "message": "oops"}}
    routes = {**make_routes(), f"{LIST}/columns": FakeResponse(error, 500)}
    check(make_source(routes))
    out = capsys.readouterr().out
    assert "field_1" in out and "2 version(s)" in out and "Acme" not in out

    saved = json.loads(backup(make_source(routes), tmp_path).read_text())
    assert len(saved["items"]) == 2
    assert saved["columns"] == [] and "500 generalException" in saved["column_error"]
