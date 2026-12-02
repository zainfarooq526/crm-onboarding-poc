"""What the pipeline needs from a CRM, and the pieces both clients share.

The pipeline works with one set of field names (the Salesforce Lead ones: FirstName, LastName,
Email, Company, ...). Each client translates those to its own API.
"""

from __future__ import annotations

import logging
import secrets
import string
import time
from dataclasses import asdict, dataclass
from typing import Protocol

import requests

log = logging.getLogger(__name__)

MAX_TRIES = 5


@dataclass
class SaveResult:
    success: bool
    id: str | None = None
    error: str | None = None


@dataclass
class FieldInfo:
    name: str
    label: str
    type: str = "string"
    required: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


class CRMError(RuntimeError):
    pass


class CRMClient(Protocol):
    name: str  # "salesforce" | "hubspot"
    mode: str  # "live" | "mock"

    def find_by_email(self, emails: list[str]) -> dict[str, str]: ...
    def find_without_email(self, last_names: list[str]) -> list[dict]: ...
    def create(self, records: list[dict]) -> list[SaveResult]: ...
    def update(self, records: list[dict]) -> list[SaveResult]: ...
    def describe_fields(self) -> list[FieldInfo]: ...
    def list_records(self, limit: int = 5000) -> list[dict]: ...


def chunks(items: list, n: int):
    for i in range(0, len(items), n):
        yield items[i : i + n]


def request_with_retry(session: requests.Session, method: str, url: str, *, timeout: float = 30, sleep=time.sleep,
                       **kwargs) -> requests.Response:
    """Send a request, waiting and retrying on 429 and 5xx. Returns the last response either way."""
    for attempt in range(1, MAX_TRIES + 1):
        resp = session.request(method, url, timeout=timeout, **kwargs)
        if resp.status_code != 429 and resp.status_code < 500:
            return resp
        if attempt == MAX_TRIES:
            break
        retry_after = resp.headers.get("Retry-After") if hasattr(resp, "headers") else None
        try:
            wait = float(retry_after)
        except (TypeError, ValueError):
            wait = 2 ** (attempt - 1)
        log.warning("%s %s -> %s, retry %s in %ss", method, url, resp.status_code, attempt, wait)
        sleep(min(wait, 30))
    return resp


class MockCRM:
    """In-memory stand-in so the project runs without any CRM account. Mirrors the behaviour that
    matters here: required fields, per-record results, lookups by email or name."""

    mode = "mock"

    SEED = [
        {
            "FirstName": "Maria",
            "LastName": "Gonzalez",
            "Email": "maria.gonzalez@northwind.example",
            "Company": "Northwind",
        },
        {"FirstName": "Tom", "LastName": "Becker", "Email": "tom.becker@contoso.example", "Company": "Contoso"},
    ]

    def __init__(self, seed: list[dict] | None = None, name: str = "salesforce"):
        self.name = name
        self.records: dict[str, dict] = {}
        self.api_calls = 0
        for r in self.SEED if seed is None else seed:
            self._insert(dict(r))

    def _new_id(self) -> str:
        if self.name == "hubspot":
            return "".join(secrets.choice(string.digits) for _ in range(11))
        return "00Q" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(15))

    def _insert(self, rec: dict) -> str:
        record_id = self._new_id()
        self.records[record_id] = {**rec, "Id": record_id}
        return record_id

    def _count_call(self, items: int, batch: int) -> None:
        self.api_calls += max(1, -(-items // batch))

    def find_by_email(self, emails: list[str]) -> dict[str, str]:
        wanted = {e.lower() for e in emails if e}
        self._count_call(len(wanted), 100)
        found: dict[str, str] = {}
        for rec in self.records.values():
            email = str(rec.get("Email") or "").lower()
            if email in wanted:
                found.setdefault(email, rec["Id"])
        return found

    def find_without_email(self, last_names: list[str]) -> list[dict]:
        wanted = {n for n in last_names if n}
        self._count_call(len(wanted), 100)
        return [dict(r) for r in self.records.values() if not r.get("Email") and r.get("LastName") in wanted]

    def create(self, records: list[dict]) -> list[SaveResult]:
        self._count_call(len(records), 200 if self.name == "salesforce" else 100)
        out = []
        for r in records:
            missing = [f for f in ("LastName", "Company") if not r.get(f)]
            if missing:
                out.append(SaveResult(False, error=f"REQUIRED_FIELD_MISSING: {', '.join(missing)}"))
            else:
                out.append(SaveResult(True, self._insert(dict(r))))
        return out

    def update(self, records: list[dict]) -> list[SaveResult]:
        self._count_call(len(records), 200 if self.name == "salesforce" else 100)
        out = []
        for r in records:
            rec = self.records.get(r.get("Id", ""))
            if rec is None:
                out.append(SaveResult(False, r.get("Id"), "ENTITY_IS_DELETED: entity is deleted"))
            else:
                rec.update(r)
                out.append(SaveResult(True, rec["Id"]))
        return out

    def describe_fields(self) -> list[FieldInfo]:
        from app.fields import LEAD_FIELDS

        fields = [FieldInfo(f.name, f.label, f.type, f.required) for f in LEAD_FIELDS]
        if self.name == "hubspot":
            from app.hubspot import PROPERTY_FOR

            fields = [f for f in fields if f.name in PROPERTY_FOR]
        return fields

    def list_records(self, limit: int = 5000) -> list[dict]:
        self.api_calls += 1
        return [dict(r) for r in list(self.records.values())[:limit]]
