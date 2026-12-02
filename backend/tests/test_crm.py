import io

from app import pipeline
from app.crm import FieldInfo, MockCRM, SaveResult, request_with_retry

CSV = "First,Last,Email,Company\nJane,Doe,jane@acme.example,Acme\nSam,Lee,sam@acme.example,Acme\n"


class FakeCRM:
    """Smallest thing that satisfies CRMClient. Remembers what the pipeline asked it to do."""

    name, mode = "fake", "mock"

    def __init__(self):
        self.created, self.updated = [], []

    def find_by_email(self, emails):
        return {"sam@acme.example": "existing-1"}

    def find_without_email(self, last_names):
        return []

    def create(self, records):
        self.created += records
        return [SaveResult(True, f"new-{i}") for i, _ in enumerate(records)]

    def update(self, records):
        self.updated += records
        return [SaveResult(False, r["Id"], "LOCKED: record is locked") for r in records]

    def describe_fields(self):
        return [FieldInfo("LastName", "Last Name", required=True)]

    def list_records(self, limit=5000):
        return []


def test_sync_job_only_needs_the_protocol(db):
    job = pipeline.create_import(db, "leads.csv", CSV.encode(), "fake")
    pipeline.apply_mapping(db, job["id"], job["suggested_mapping"])
    crm = FakeCRM()
    result = pipeline.sync_job(db, job["id"], crm)

    assert [r["Email"] for r in crm.created] == ["jane@acme.example"]
    assert crm.updated[0]["Id"] == "existing-1"
    assert (result["status"], result["created_rows"], result["failed_rows"]) == ("partial", 1, 1)
    failed = pipeline.get_records(db, job["id"], status="failed")["items"][0]
    assert failed["sf_error"] == "LOCKED: record is locked"
    assert result["target_crm"] == "fake"


def upload(client, target=None):
    data = {"file": (io.BytesIO(CSV.encode()), "leads.csv")}
    if target:
        data["target"] = target
    return client.post("/api/imports", data=data, content_type="multipart/form-data")


def test_job_goes_to_the_crm_it_was_uploaded_for(client, app, sf):
    job = upload(client, "hubspot").json
    assert job["target_crm"] == "hubspot"
    client.put(f"/api/imports/{job['id']}/mapping", json={"mapping": job["suggested_mapping"]})
    assert client.post(f"/api/imports/{job['id']}/sync").json["created_rows"] == 2

    hubspot = app.extensions["crms"]["hubspot"]
    assert "jane@acme.example" in {r.get("Email") for r in hubspot.records.values()}
    assert "jane@acme.example" not in {r.get("Email") for r in sf.records.values()}


def test_default_target_is_salesforce_and_unknown_target_is_404(client):
    assert upload(client).json["target_crm"] == "salesforce"
    assert upload(client, "zoho").status_code == 404


def test_crm_list_and_fields_per_crm(client):
    crms = {c["name"]: c for c in client.get("/api/crm").json["items"]}
    assert crms["salesforce"]["mode"] == crms["hubspot"]["mode"] == "mock"

    sf_fields = [f["name"] for f in client.get("/api/crm/salesforce/fields").json["fields"]]
    hs_fields = [f["name"] for f in client.get("/api/crm/hubspot/fields").json["fields"]]
    assert "LeadSource" in sf_fields
    assert "LeadSource" not in hs_fields  # HubSpot contacts have no such property
    assert {"LastName", "Email", "Company", "_FullName"} <= set(hs_fields)


def test_mock_hubspot_ids_look_like_hubspot_ids():
    crm = MockCRM(name="hubspot", seed=[])
    (result,) = crm.create([{"LastName": "Doe", "Company": "Acme"}])
    assert result.id.isdigit()


class Reply:
    def __init__(self, status, headers=None):
        self.status_code, self.headers = status, headers or {}


class Session:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), 0

    def request(self, method, url, **kwargs):
        self.calls += 1
        return self.replies.pop(0)


def test_retry_waits_for_retry_after_then_succeeds():
    waits = []
    session = Session([Reply(429, {"Retry-After": "3"}), Reply(503), Reply(200)])
    resp = request_with_retry(session, "GET", "https://x.example", sleep=waits.append)
    assert resp.status_code == 200
    assert waits == [3.0, 2]  # Retry-After first, then exponential backoff


def test_retry_gives_up_after_five_tries():
    session = Session([Reply(429)] * 5)
    resp = request_with_retry(session, "GET", "https://x.example", sleep=lambda s: None)
    assert resp.status_code == 429
    assert session.calls == 5
