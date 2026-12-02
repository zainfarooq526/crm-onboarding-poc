"""Expected counts come from reading DEMO_SALESFORCE and DEMO_HUBSPOT in app/quality.py:

matched            Alice, Bob, Carol by email. Dan by name (Obrien vs O'Brian, both at Initech).
only in Salesforce Eve, Frank, and Heidi (her email is invalid so it can't match anything)
only in HubSpot    Grace, Ivan
conflicts          Bob's phone. Carol's title and company.
duplicates         Alice twice in Salesforce (email differs only by case). Grace twice in HubSpot.
format problems    Heidi's email (SF). Bob's phone, Ivan's missing last name and company (HS).
"""

import pytest

from app import quality
from app.crm import MockCRM


@pytest.fixture
def crms():
    sf, hs = MockCRM(seed=[], name="salesforce"), MockCRM(seed=[], name="hubspot")
    quality.load_demo_data(sf, hs)
    return sf, hs


@pytest.fixture
def report(crms):
    return quality.summarise(quality.build_report(*crms))


def test_counts(report):
    assert report["source"]["records"] == 8 and report["target"]["records"] == 7
    assert report["matched"] == 4
    assert report["matched_by_name"] == 1
    assert report["counts"] == {
        "only_in_source": 3,
        "only_in_target": 2,
        "field_conflicts": 3,
        "duplicates_source": 1,
        "duplicates_target": 1,
        "format_problems": 4,
    }
    assert report["conflicts_by_field"] == {"Phone": 1, "Title": 1, "Company": 1}


def test_conflict_rows_show_both_values(report):
    phone = next(c for c in report["sections"]["field_conflicts"] if c["field"] == "Phone")
    assert phone["match_key"] == "bob@acme.example"
    assert (phone["source_value"], phone["target_value"]) == ("+13125550101", "(312) 555-0199")


def test_name_match_reports_its_score(crms):
    raw = quality.build_report(*crms)
    assert raw["matched_by_name"] == 1
    # "obrien initech" vs "obrian initech" is one letter off: above the threshold but not 100
    sf, hs = crms
    dan_sf = next(r for r in sf.records.values() if r["FirstName"] == "Dan")
    dan_hs = next(r for r in hs.records.values() if r["FirstName"] == "Dan")
    score = quality.fuzz.ratio(quality.name_key(dan_sf), quality.name_key(dan_hs))
    assert quality.FUZZY_THRESHOLD <= score < 100


def test_different_people_at_the_same_company_do_not_match():
    sf = MockCRM(seed=[{"LastName": "Smith", "Company": "Initech"}], name="salesforce")
    hs = MockCRM(seed=[{"LastName": "Jones", "Company": "Initech"}], name="hubspot")
    report = quality.build_report(sf, hs)
    assert report["matched"] == 0
    assert len(report["sections"]["only_in_source"]) == len(report["sections"]["only_in_target"]) == 1


def test_same_phone_in_two_formats_is_not_a_conflict():
    sf = MockCRM(seed=[{"LastName": "A", "Company": "X", "Email": "a@x.example", "Phone": "+13125550100"}])
    hs = MockCRM(seed=[{"LastName": "A", "Company": "X", "Email": "a@x.example", "Phone": "(312) 555-0100"}],
                 name="hubspot")
    report = quality.build_report(sf, hs)
    assert report["sections"]["field_conflicts"] == []
    assert [p["problem"] for p in report["sections"]["format_problems"]] == ["Phone not in E.164 format"]


def test_report_does_not_write_to_either_crm(crms):
    sf, hs = crms
    before = (dict(sf.records), dict(hs.records))
    quality.build_report(sf, hs)
    assert (sf.records, hs.records) == before


def test_endpoint_csv_and_demo_data(client):
    assert client.post("/api/quality-report/demo-data").status_code == 201
    report = client.get("/api/quality-report").json
    assert report["counts"]["field_conflicts"] == 3
    assert (report["source"]["name"], report["target"]["name"]) == ("salesforce", "hubspot")

    csv_text = client.get("/api/quality-report/field_conflicts.csv").data.decode()
    assert csv_text.splitlines()[0].startswith("match_key,match_score,field")
    assert len(csv_text.splitlines()) == 4
    assert client.get("/api/quality-report/nonsense.csv").status_code == 404


def test_demo_data_refused_when_a_crm_is_live(client, app):
    app.extensions["crms"]["hubspot"].mode = "live"
    res = client.post("/api/quality-report/demo-data")
    assert res.status_code == 400
