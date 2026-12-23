"""
sharepoint.py — Read-only access to the partnership inventory in Microsoft Lists.

Uses Microsoft Graph with app-only (client credentials) authentication.
Settings come from environment variables, or a gitignored .env file locally:
see .env.example.

    python -m dwr_report.ingest.sharepoint check    # test access, print no row data
    python -m dwr_report.ingest.sharepoint backup   # save all rows + versions locally
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import requests
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

GRAPH = "https://graph.microsoft.com/v1.0"
LOGIN = "https://login.microsoftonline.com"
TIMEOUT = 30

# Gitignored: backups contain partner emails and staff names.
BACKUP_DIR = Path("data/private")


class SharePointError(RuntimeError):
    """A configuration, sign-in or Graph request failure, safe to show the user."""


@dataclass(frozen=True)
class Settings:
    tenant_id: str
    client_id: str
    client_secret: str = field(repr=False)
    site_url: str
    list_name: str

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> Settings:
        names = {
            "tenant_id": "AZURE_TENANT_ID",
            "client_id": "AZURE_CLIENT_ID",
            "client_secret": "AZURE_CLIENT_SECRET",
            "site_url": "SHAREPOINT_SITE_URL",
            "list_name": "SHAREPOINT_LIST_NAME",
        }
        values = {key: env.get(name, "").strip() for key, name in names.items()}
        missing = [names[key] for key, value in values.items() if not value]
        if missing:
            raise SharePointError(f"Missing settings: {', '.join(missing)}")
        return cls(**values)


class SharePointList:
    """Read-only client for one Microsoft List."""

    def __init__(self, settings: Settings, session: requests.Session | None = None) -> None:
        self.settings = settings
        self.session = session or self._new_session()
        self.roles: list[str] = []
        self._list_url = ""

    @staticmethod
    def _new_session() -> requests.Session:
        session = requests.Session()
        # Graph throttles with 429 + Retry-After, which urllib3 honours.
        retry = Retry(total=5, backoff_factor=1, status_forcelist=[429, 502, 503, 504])
        session.mount("https://", HTTPAdapter(max_retries=retry))
        return session

    def sign_in(self) -> None:
        s = self.settings
        response = self.session.post(
            f"{LOGIN}/{quote(s.tenant_id, safe='')}/oauth2/v2.0/token",
            data={
                "client_id": s.client_id,
                "client_secret": s.client_secret,
                "scope": "https://graph.microsoft.com/.default",
                "grant_type": "client_credentials",
            },
            timeout=TIMEOUT,
        )
        body = _json(response)
        if not response.ok:
            detail = str(body.get("error_description", response.reason)).splitlines()[0]
            raise SharePointError(f"Sign-in failed: {detail}")
        token = body["access_token"]
        self.session.headers["Authorization"] = f"Bearer {token}"
        self.roles = _token_roles(token)

    def get(self, url: str) -> dict[str, Any]:
        response = self.session.get(url, timeout=TIMEOUT)
        body = _json(response)
        if not response.ok:
            error = body.get("error", {})
            raise SharePointError(
                f"Graph returned {response.status_code} "
                f"{error.get('code', '')}: {error.get('message', response.reason)}"
            )
        return body

    def pages(self, url: str) -> Iterator[dict[str, Any]]:
        """Yield every record of a Graph collection, following nextLink."""
        next_url: str | None = url
        while next_url:
            body = self.get(next_url)
            yield from body.get("value", [])
            next_url = body.get("@odata.nextLink")

    def list_url(self) -> str:
        """Resolve the configured site and list to a Graph URL (cached)."""
        if not self._list_url:
            parts = urlsplit(self.settings.site_url)
            path = parts.path.rstrip("/")
            if parts.scheme != "https" or not parts.netloc:
                raise SharePointError("SHAREPOINT_SITE_URL must be a full https:// address")
            site_ref = f"{parts.netloc}:{quote(path)}" if path else parts.netloc
            site = self.get(f"{GRAPH}/sites/{site_ref}")
            name = quote(self.settings.list_name, safe="")
            found = self.get(f"{GRAPH}/sites/{site['id']}/lists/{name}")
            self._list_url = f"{GRAPH}/sites/{site['id']}/lists/{found['id']}"
        return self._list_url

    def columns(self) -> list[dict[str, Any]]:
        return list(self.pages(f"{self.list_url()}/columns"))

    def items(self) -> list[dict[str, Any]]:
        return list(self.pages(f"{self.list_url()}/items?$expand=fields&$top=200"))

    def versions(self, item_id: str) -> list[dict[str, Any]]:
        """Saved versions of one row, as retained by SharePoint."""
        item = quote(str(item_id), safe="")
        return list(self.pages(f"{self.list_url()}/items/{item}/versions?$expand=fields"))

    def person_name(self, person_id: str) -> str | None:
        """Display name for a person-column ID, or None if it can't be read."""
        site = self.list_url().rsplit("/lists/", 1)[0]
        person = quote(str(person_id), safe="")
        url = f"{site}/lists/User%20Information%20List/items/{person}?$expand=fields($select=Title)"
        try:
            name = self.get(url).get("fields", {}).get("Title")
        except SharePointError:
            return None
        return str(name) if name else None


def _json(response: requests.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _token_roles(token: str) -> list[str]:
    """Permissions named in the token. Diagnostic only, so never fatal."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return sorted(claims.get("roles", []))
    except (IndexError, ValueError, AttributeError):
        return []


def check(source: SharePointList) -> None:
    """Test each layer of access in turn. Prints counts and column names, not row data."""
    source.sign_in()
    print("Sign-in:     ok")
    print(f"Permissions: {', '.join(source.roles) or 'none listed in token'}")

    source.list_url()
    print("Site + list: ok")

    items = source.items()
    print(f"Rows:        {len(items)}")

    try:
        columns = source.columns()
    except SharePointError as e:
        # Graph can fail on column definitions while serving the rows normally.
        print(f"Columns:     definitions not readable ({e})")
        print("Field names found in rows:")
        for name in sorted({name for item in items for name in item.get("fields", {})}):
            print(f"  {name}")
    else:
        print("Columns (display name <- internal name):")
        for col in columns:
            if not col.get("hidden") and not col.get("readOnly"):
                print(f"  {col.get('displayName')} <- {col.get('name')}")

    if items:
        # The most recently edited row is the likeliest to have earlier versions.
        latest = max(items, key=lambda i: i.get("lastModifiedDateTime", ""))
        try:
            versions = source.versions(latest["id"])
        except SharePointError as e:
            print(f"Row history: not readable ({e})")
        else:
            with_fields = sum(bool(v.get("fields")) for v in versions)
            print(
                f"Row history: {len(versions)} version(s) of the latest-edited row, "
                f"{with_fields} with field values"
            )


def backup(source: SharePointList, directory: Path = BACKUP_DIR) -> Path:
    """Save the raw columns, rows and any row versions to a private JSON file."""
    source.sign_in()
    items = source.items()
    versions: dict[str, list[dict[str, Any]]] = {}
    failed: dict[str, str] = {}
    for item in items:
        try:
            versions[item["id"]] = source.versions(item["id"])
        except SharePointError as e:
            failed[item["id"]] = str(e)

    columns: list[dict[str, Any]] = []
    column_error = ""
    try:
        columns = source.columns()
    except SharePointError as e:
        column_error = str(e)

    now = datetime.now(UTC)
    snapshot = {
        "captured_at": now.isoformat(),
        "columns": columns,
        "column_error": column_error,
        "items": items,
        "versions": versions,
        "version_errors": failed,
    }
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"inventory_{now:%Y%m%dT%H%M%SZ}.json"
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(snapshot, f, indent=2)

    print(f"Saved {len(items)} rows and {sum(map(len, versions.values()))} versions to '{path}'")
    if column_error:
        print(f"Warning: column definitions not saved ({column_error})")
    if failed:
        print(f"Warning: history could not be read for {len(failed)} row(s): see version_errors")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read the inventory from Microsoft Lists")
    parser.add_argument("command", choices=["check", "backup"])
    args = parser.parse_args(argv)

    load_dotenv(".env", interpolate=False)
    try:
        source = SharePointList(Settings.from_env())
        if args.command == "check":
            check(source)
        else:
            backup(source)
    except (SharePointError, requests.RequestException) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
