import json

import pytest
import responses

from app.hubspot import BASE, HubSpotClient, HubSpotError

SEARCH = f"{BASE}/crm/v3/objects/contacts/search"
CREATE = f"{BASE}/crm/v3/objects/contacts/batch/create"
UPDATE = f"{BASE}/crm/v3/objects/contacts/batch/update"
SINGLE = f"{BASE}/crm/v3/objects/contacts"


@pytest.fixture
def hs():
    return HubSpotClient("pat-test", sleep=lambda seconds: None)


def body(call):
    return json.loads(call.request.body)


@responses.activate
def test_describe_fields_keeps_only_properties_the_pipeline_uses(hs):
    responses.get(f"{BASE}/crm/v3/properties/contacts", json={"results": [
        {"name": "email", "label": "Email", "fieldType": "text"},
        {"name": "jobtitle", "label": "Job Title", "fieldType": "text"},
        {"name": "hs_analytics_source", "label": "Original Source", "fieldType": "select"},
    ]})
    fields = hs.describe_fields()
    assert [(f.name, f.label) for f in fields] == [("Email", "Email"), ("Title", "Job Title")]
    assert responses.calls[0].request.headers["Authorization"] == "Bearer pat-test"


@responses.activate
def test_find_by_email_searches_in_chunks_of_100(hs):
    responses.post(SEARCH, json={"results": [{"id": "7", "properties": {"email": "User5@x.example"}}]})
    responses.post(SEARCH, json={"results": []})
    emails = [f"user{i}@x.example" for i in range(150)]

    assert hs.find_by_email(emails) == {"user5@x.example": "7"}
    assert len(responses.calls) == 2
    first = body(responses.calls[0])["filterGroups"][0]["filters"][0]
    assert (first["propertyName"], first["operator"], len(first["values"])) == ("email", "IN", 100)
    assert len(body(responses.calls[1])["filterGroups"][0]["filters"][0]["values"]) == 50


@responses.activate
def test_search_follows_paging(hs):
    responses.post(SEARCH, json={"results": [{"id": "1", "properties": {"email": "a@x.example"}}],
                                 "paging": {"next": {"after": "100"}}})
    responses.post(SEARCH, json={"results": [{"id": "2", "properties": {"email": "b@x.example"}}]})
    assert hs.find_by_email(["a@x.example", "b@x.example"]) == {"a@x.example": "1", "b@x.example": "2"}
    assert body(responses.calls[1])["after"] == "100"


@responses.activate
def test_find_without_email_returns_pipeline_field_names(hs):
    responses.post(SEARCH, json={"results": [
        {"id": "9", "properties": {"firstname": "Dan", "lastname": "Obrien", "company": "Initech", "email": None}}]})
    assert hs.find_without_email(["Obrien"]) == [
        {"FirstName": "Dan", "LastName": "Obrien", "Company": "Initech", "Id": "9"}]
    filters = body(responses.calls[0])["filterGroups"][0]["filters"]
    assert filters[0]["values"] == ["obrien"]
    assert filters[1] == {"propertyName": "email", "operator": "NOT_HAS_PROPERTY"}


@responses.activate
def test_batch_create_maps_fields_and_matches_results_by_email(hs):
    # results come back in the opposite order to the inputs
    responses.post(CREATE, status=201, json={"results": [
        {"id": "102", "properties": {"email": "b@x.example"}},
        {"id": "101", "properties": {"email": "a@x.example"}},
    ]})
    results = hs.create([
        {"FirstName": "A", "LastName": "One", "Email": "a@x.example", "Title": "CTO", "LeadSource": "Web"},
        {"LastName": "Two", "Email": "B@x.example", "Company": ""},
    ])
    assert [r.id for r in results] == ["101", "102"]
    sent = body(responses.calls[0])["inputs"]
    assert sent[0]["properties"] == {"firstname": "A", "lastname": "One", "email": "a@x.example", "jobtitle": "CTO"}
    assert "company" not in sent[1]["properties"]


@responses.activate
def test_batches_are_split_at_100(hs):
    def reply(request):
        inputs = json.loads(request.body)["inputs"]
        return 200, {}, json.dumps({"results": [
            {"id": i["id"], "objectWriteTraceId": i["objectWriteTraceId"]} for i in inputs]})

    responses.add_callback(responses.POST, UPDATE, callback=reply)
    results = hs.update([{"Id": str(i), "Phone": "+13125550100"} for i in range(250)])
    assert [len(body(c)["inputs"]) for c in responses.calls] == [100, 100, 50]
    assert [r.id for r in results] == [str(i) for i in range(250)]
    assert all(r.success for r in results)


@responses.activate
def test_429_is_retried(hs):
    responses.post(CREATE, status=429, headers={"Retry-After": "1"}, json={"message": "rate limit"})
    responses.post(CREATE, status=201, json={"results": [{"id": "5", "properties": {"email": "a@x.example"}}]})
    (result,) = hs.create([{"LastName": "One", "Email": "a@x.example"}])
    assert result.success and result.id == "5"
    assert len(responses.calls) == 2


@responses.activate
def test_rejected_batch_is_retried_one_record_at_a_time(hs):
    responses.post(CREATE, status=400, json={"category": "VALIDATION_ERROR", "message": "batch has invalid input"})
    responses.post(SINGLE, status=201, json={"id": "201"})
    responses.post(SINGLE, status=400, json={
        "category": "VALIDATION_ERROR", "message": "Property values were not valid: Email address bad@ is invalid"})
    responses.post(SINGLE, status=409, json={
        "category": "CONFLICT", "message": "Contact already exists. Existing ID: 77"})

    results = hs.create([
        {"LastName": "Good", "Email": "good@x.example"},
        {"LastName": "Bad", "Email": "bad@"},
        {"LastName": "Dupe", "Email": "dupe@x.example"},
    ])
    assert [r.success for r in results] == [True, False, False]
    assert results[0].id == "201"
    assert results[1].error == "VALIDATION_ERROR: Property values were not valid: Email address bad@ is invalid"
    assert results[2].error.startswith("CONFLICT: Contact already exists")


@responses.activate
def test_multi_status_errors_are_matched_by_trace_id(hs):
    responses.post(CREATE, status=207, json={
        "results": [{"id": "301", "objectWriteTraceId": "1", "properties": {}}],
        "errors": [{"category": "VALIDATION_ERROR", "message": "Invalid phone",
                    "context": {"objectWriteTraceId": ["0"]}}],
    })
    results = hs.create([{"LastName": "A", "Phone": "x"}, {"LastName": "B"}])
    assert (results[0].success, results[0].error) == (False, "VALIDATION_ERROR: Invalid phone")
    assert (results[1].success, results[1].id) == (True, "301")


@responses.activate
def test_auth_failure_raises_a_readable_error(hs):
    responses.post(SEARCH, status=401, json={"message": "Authentication credentials not found"})
    with pytest.raises(HubSpotError, match="401"):
        hs.find_by_email(["a@x.example"])


@responses.activate
def test_list_records_pages_until_done(hs):
    responses.get(SINGLE, json={"results": [{"id": "1", "properties": {"email": "a@x.example", "jobtitle": "CTO"}}],
                                "paging": {"next": {"after": "1"}}})
    responses.get(SINGLE, json={"results": [{"id": "2", "properties": {"lastname": "Two"}}]})
    assert hs.list_records() == [{"Email": "a@x.example", "Title": "CTO", "Id": "1"}, {"LastName": "Two", "Id": "2"}]
