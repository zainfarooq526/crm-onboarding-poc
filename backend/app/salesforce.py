"""Salesforce REST API client (OAuth 2.0 client credentials). Implements app.crm.CRMClient for Leads."""

from __future__ import annotations

import logging

import requests

from app.crm import CRMError, FieldInfo, MockCRM, SaveResult, chunks, request_with_retry

log = logging.getLogger(__name__)

BATCH_SIZE = 200  # sObject Collections limit per request
SOQL_IN_BATCH = 100


class SalesforceError(CRMError):
    pass


def soql_quote(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _parse_results(payload: list[dict]) -> list[SaveResult]:
    out = []
    for r in payload:
        if r.get("success"):
            out.append(SaveResult(True, r.get("id")))
        else:
            msg = "; ".join(f"{e.get('statusCode')}: {e.get('message')}" for e in r.get("errors", []))
            out.append(SaveResult(False, r.get("id"), msg or "Unknown error"))
    return out


LIST_FIELDS = "Id, FirstName, LastName, Email, Phone, Company, Title"


class SalesforceClient:
    name = "salesforce"
    mode = "live"

    def __init__(
        self,
        instance_url: str,
        access_token: str,
        api_version: str = "61.0",
        session: requests.Session | None = None,
        timeout: float = 30,
    ):
        self.instance_url = instance_url.rstrip("/")
        self.base = f"{self.instance_url}/services/data/v{api_version}"
        self.session = session or requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"})
        self.timeout = timeout

    @classmethod
    def from_client_credentials(
        cls,
        domain_url: str,
        client_id: str,
        client_secret: str,
        api_version: str = "61.0",
        session: requests.Session | None = None,
    ):
        """Authenticate with a Connected App's client-credentials flow (needs a 'Run As' user)."""
        session = session or requests.Session()
        resp = session.post(
            f"{domain_url.rstrip('/')}/services/oauth2/token",
            data={"grant_type": "client_credentials", "client_id": client_id, "client_secret": client_secret},
            timeout=30,
        )
        if resp.status_code != 200:
            raise SalesforceError(f"OAuth failed ({resp.status_code}): {resp.text[:300]}")
        token = resp.json()
        return cls(token["instance_url"], token["access_token"], api_version, session)

    def _request(self, method: str, url: str, **kwargs) -> requests.Response:
        resp = request_with_retry(self.session, method, url, timeout=self.timeout, **kwargs)
        if resp.status_code >= 400:
            raise SalesforceError(f"{method} {url} -> {resp.status_code}: {resp.text[:500]}")
        return resp

    def query(self, soql: str) -> list[dict]:
        records: list[dict] = []
        data = self._request("GET", f"{self.base}/query", params={"q": soql}).json()
        records += data.get("records", [])
        while not data.get("done", True) and data.get("nextRecordsUrl"):
            data = self._request("GET", self.instance_url + data["nextRecordsUrl"]).json()
            records += data.get("records", [])
        return records

    def find_by_email(self, emails: list[str]) -> dict[str, str]:
        found: dict[str, str] = {}
        for chunk in chunks(sorted({e.lower() for e in emails if e}), SOQL_IN_BATCH):
            soql = (
                "SELECT Id, Email FROM Lead WHERE IsConverted = false AND Email IN ("
                + ",".join(soql_quote(e) for e in chunk)
                + ") ORDER BY CreatedDate ASC"
            )
            for r in self.query(soql):
                found.setdefault(r["Email"].lower(), r["Id"])
        return found

    def find_without_email(self, last_names: list[str]) -> list[dict]:
        """Candidates for name+company matching when a record has no email."""
        found: list[dict] = []
        for chunk in chunks(sorted({n for n in last_names if n}), SOQL_IN_BATCH):
            soql = (
                "SELECT Id, FirstName, LastName, Company FROM Lead WHERE IsConverted = false AND Email = null "
                "AND LastName IN (" + ",".join(soql_quote(n) for n in chunk) + ")"
            )
            found += self.query(soql)
        return found

    def _collection(self, method: str, records: list[dict]) -> list[SaveResult]:
        results: list[SaveResult] = []
        for chunk in chunks(records, BATCH_SIZE):
            body = {"allOrNone": False, "records": [{"attributes": {"type": "Lead"}, **r} for r in chunk]}
            results += _parse_results(self._request(method, f"{self.base}/composite/sobjects", json=body).json())
        return results

    def create(self, records: list[dict]) -> list[SaveResult]:
        return self._collection("POST", records)

    def update(self, records: list[dict]) -> list[SaveResult]:
        return self._collection("PATCH", records)

    def describe_fields(self) -> list[FieldInfo]:
        data = self._request("GET", f"{self.base}/sobjects/Lead/describe").json()
        return [
            FieldInfo(f["name"], f["label"], f["type"], required=not f["nillable"] and not f["defaultedOnCreate"])
            for f in data["fields"]
            if f.get("createable")
        ]

    def list_records(self, limit: int = 5000) -> list[dict]:
        rows = self.query(f"SELECT {LIST_FIELDS} FROM Lead WHERE IsConverted = false LIMIT {int(limit)}")
        return [{k: v for k, v in r.items() if k != "attributes"} for r in rows]


class MockSalesforce(MockCRM):
    """The mock under its old name."""
