"""HubSpot CRM v3 client for Contacts (private app token). Implements app.crm.CRMClient.

Private apps are limited to about 100 requests per 10 seconds on free and starter accounts.
Every call goes through request_with_retry, which waits on a 429 (Retry-After if present).

Written from the API reference and tested with mocked HTTP. It has not been run against a live portal.
"""

from __future__ import annotations

import logging

import requests

from app.crm import CRMError, FieldInfo, SaveResult, chunks, request_with_retry

log = logging.getLogger(__name__)

BASE = "https://api.hubapi.com"
BATCH_SIZE = 100

# pipeline field -> HubSpot contact property. LeadSource and NumberOfEmployees have no standard
# contact property, so they are left out when the target is HubSpot.
PROPERTY_FOR = {
    "FirstName": "firstname",
    "LastName": "lastname",
    "Email": "email",
    "Phone": "phone",
    "Company": "company",
    "Title": "jobtitle",
    "Industry": "industry",
    "City": "city",
    "State": "state",
    "Country": "country",
    "Website": "website",
}
FIELD_FOR = {v: k for k, v in PROPERTY_FOR.items()}


class HubSpotError(CRMError):
    pass


def to_properties(record: dict) -> dict:
    return {PROPERTY_FOR[k]: v for k, v in record.items() if k in PROPERTY_FOR and v not in (None, "")}


def from_contact(contact: dict) -> dict:
    record = {FIELD_FOR[k]: v for k, v in (contact.get("properties") or {}).items() if k in FIELD_FOR and v}
    record["Id"] = contact["id"]
    return record


def error_message(body: dict) -> str:
    category = body.get("category") or "ERROR"
    return f"{category}: {body.get('message') or 'Unknown error'}"[:300]


class HubSpotClient:
    name = "hubspot"
    mode = "live"

    def __init__(self, token: str, session: requests.Session | None = None, timeout: float = 30, sleep=None):
        self.session = session or requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        self.timeout = timeout
        self.retry_args = {"sleep": sleep} if sleep else {}

    def _send(self, method: str, path: str, **kwargs) -> requests.Response:
        return request_with_retry(self.session, method, BASE + path, timeout=self.timeout, **self.retry_args, **kwargs)

    def _request(self, method: str, path: str, **kwargs) -> dict:
        resp = self._send(method, path, **kwargs)
        if resp.status_code >= 400:
            raise HubSpotError(f"{method} {path} -> {resp.status_code}: {resp.text[:300]}")
        return resp.json()

    def _search(self, filters: list[dict], properties: list[str]) -> list[dict]:
        results, after = [], None
        while True:
            body = {"filterGroups": [{"filters": filters}], "properties": properties, "limit": 100}
            if after:
                body["after"] = after
            data = self._request("POST", "/crm/v3/objects/contacts/search", json=body)
            results += data.get("results", [])
            after = (data.get("paging") or {}).get("next", {}).get("after")
            if not after:
                return results

    def find_by_email(self, emails: list[str]) -> dict[str, str]:
        found: dict[str, str] = {}
        for chunk in chunks(sorted({e.lower() for e in emails if e}), 100):
            contacts = self._search([{"propertyName": "email", "operator": "IN", "values": chunk}], ["email"])
            # lowest id first, so if HubSpot somehow has two contacts for an email we keep the older one
            for c in sorted(contacts, key=lambda c: int(c["id"])):
                found.setdefault(c["properties"]["email"].lower(), c["id"])
        return found

    def find_without_email(self, last_names: list[str]) -> list[dict]:
        found: list[dict] = []
        # the IN operator only matches string properties when the values are lowercase
        for chunk in chunks(sorted({n.lower() for n in last_names if n}), 100):
            filters = [
                {"propertyName": "lastname", "operator": "IN", "values": chunk},
                {"propertyName": "email", "operator": "NOT_HAS_PROPERTY"},
            ]
            found += [from_contact(c) for c in self._search(filters, ["firstname", "lastname", "company"])]
        return found

    def _save_one(self, record: dict) -> SaveResult:
        """Single-record call, used to find out which record a rejected batch choked on."""
        record_id = record.get("Id")
        body = {"properties": to_properties(record)}
        if record_id:
            resp = self._send("PATCH", f"/crm/v3/objects/contacts/{record_id}", json=body)
        else:
            resp = self._send("POST", "/crm/v3/objects/contacts", json=body)
        data = resp.json()
        if resp.status_code >= 400:
            return SaveResult(False, record_id, error_message(data))
        return SaveResult(True, data["id"])

    def _batch(self, action: str, records: list[dict]) -> list[SaveResult]:
        results: list[SaveResult] = []
        for chunk in chunks(records, BATCH_SIZE):
            inputs = []
            for i, r in enumerate(chunk):
                item = {"properties": to_properties(r), "objectWriteTraceId": str(i)}
                if action == "update":
                    item["id"] = r["Id"]
                inputs.append(item)
            resp = self._send("POST", f"/crm/v3/objects/contacts/batch/{action}", json={"inputs": inputs})

            if resp.status_code in (400, 409):
                # HubSpot rejects the whole batch when one record is bad (invalid email, contact already
                # exists). Send them one at a time so the good ones get in and each bad one gets its own error.
                log.info("Batch %s rejected (%s), retrying %s records one by one", action, resp.status_code, len(chunk))
                results += [self._save_one(r) for r in chunk]
                continue
            if resp.status_code >= 400:
                raise HubSpotError(f"batch/{action} -> {resp.status_code}: {resp.text[:300]}")
            results += self._match_results(chunk, resp.json(), action)
        return results

    @staticmethod
    def _match_results(chunk: list[dict], body: dict, action: str) -> list[SaveResult]:
        """HubSpot doesn't promise results come back in input order, so line them up by trace id,
        then by id (updates) or email (creates)."""
        out: list[SaveResult | None] = [None] * len(chunk)
        leftovers = []
        for item in body.get("results", []):
            trace = item.get("objectWriteTraceId")
            if trace is not None and str(trace).isdigit() and int(trace) < len(chunk):
                out[int(trace)] = SaveResult(True, item["id"])
            else:
                leftovers.append(item)
        for err in body.get("errors", []):  # 207 multi-status
            trace = (err.get("context") or {}).get("objectWriteTraceId", [None])[0]
            if trace is not None and str(trace).isdigit() and int(trace) < len(chunk):
                out[int(trace)] = SaveResult(False, chunk[int(trace)].get("Id"), error_message(err))

        if action == "update":
            by_key = {item["id"]: item for item in leftovers}
            keys = [r["Id"] for r in chunk]
        else:
            by_key = {(item.get("properties", {}).get("email") or "").lower(): item for item in leftovers}
            keys = [(r.get("Email") or "").lower() for r in chunk]
        for i, key in enumerate(keys):
            if out[i] is None and key and key in by_key:
                out[i] = SaveResult(True, by_key.pop(key)["id"])
        # whatever is left has no email to match on: fall back to order
        rest = list(by_key.values())
        for i in range(len(chunk)):
            if out[i] is None:
                out[i] = SaveResult(True, rest.pop(0)["id"]) if rest else SaveResult(False, error="No result returned")
        return out  # type: ignore[return-value]

    def create(self, records: list[dict]) -> list[SaveResult]:
        return self._batch("create", records)

    def update(self, records: list[dict]) -> list[SaveResult]:
        return self._batch("update", records)

    def describe_fields(self) -> list[FieldInfo]:
        data = self._request("GET", "/crm/v3/properties/contacts")
        return [
            FieldInfo(FIELD_FOR[p["name"]], p["label"], p.get("fieldType") or p.get("type") or "string")
            for p in data.get("results", [])
            if p["name"] in FIELD_FOR
        ]

    def list_records(self, limit: int = 5000) -> list[dict]:
        records, after = [], None
        while len(records) < limit:
            params = {"limit": 100, "properties": ",".join(PROPERTY_FOR.values())}
            if after:
                params["after"] = after
            data = self._request("GET", "/crm/v3/objects/contacts", params=params)
            records += [from_contact(c) for c in data.get("results", [])]
            after = (data.get("paging") or {}).get("next", {}).get("after")
            if not after:
                break
        return records[:limit]
