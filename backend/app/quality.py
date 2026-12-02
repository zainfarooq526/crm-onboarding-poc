"""Compare the records in two CRMs and report where they disagree. Read-only: nothing here writes
to a real CRM.

    python -m app.quality --source salesforce --target hubspot
    python -m app.quality --demo        (no accounts needed: fills the two mocks with test records)
"""

from __future__ import annotations

import argparse
import csv
import io
import os
import re

from rapidfuzz import fuzz

from app.crm import CRMClient

MAX_RECORDS = 5000
FUZZY_THRESHOLD = 90
COMPARED_FIELDS = ["Phone", "Title", "Company"]
REQUIRED_FIELDS = ["LastName", "Company"]
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
E164 = re.compile(r"^\+[1-9]\d{7,14}$")

SECTIONS = {
    "only_in_source": ["Id", "FirstName", "LastName", "Email", "Company"],
    "only_in_target": ["Id", "FirstName", "LastName", "Email", "Company"],
    "field_conflicts": ["match_key", "match_score", "field", "source_id", "source_value", "target_id",
                        "target_value"],
    "duplicates_source": ["key", "ids", "count"],
    "duplicates_target": ["key", "ids", "count"],
    "format_problems": ["system", "Id", "problem", "value"],
}


def norm(text) -> str:
    return re.sub(r"[^a-z0-9 ]", "", str(text or "").lower()).strip()


def email_key(record: dict) -> str | None:
    email = str(record.get("Email") or "").strip().lower()
    return email if EMAIL.match(email) else None


def name_key(record: dict) -> str:
    return f"{norm(record.get('LastName'))} {norm(record.get('Company'))}".strip()


def same_value(field: str, a, b) -> bool:
    if field == "Phone":
        # +1 (312) 555-0101 and 3125550101 are the same number for this purpose
        return re.sub(r"\D", "", str(a or ""))[-10:] == re.sub(r"\D", "", str(b or ""))[-10:]
    return norm(a) == norm(b)


def group_by_key(records: list[dict]) -> tuple[dict[str, list[dict]], list[dict]]:
    """Split into {email: [records]} and the records that have no usable email."""
    by_email: dict[str, list[dict]] = {}
    without = []
    for r in records:
        key = email_key(r)
        if key:
            by_email.setdefault(key, []).append(r)
        else:
            without.append(r)
    return by_email, without


def duplicates(by_email: dict[str, list[dict]], without_email: list[dict]) -> list[dict]:
    groups = dict(by_email)
    for r in without_email:
        if name_key(r):
            groups.setdefault("name: " + name_key(r), []).append(r)
    return [{"key": key, "ids": " ".join(r["Id"] for r in recs), "count": len(recs)}
            for key, recs in groups.items() if len(recs) > 1]


def format_problems(system: str, records: list[dict]) -> list[dict]:
    problems = []
    for r in records:
        email, phone = str(r.get("Email") or "").strip(), str(r.get("Phone") or "").strip()
        if email and not EMAIL.match(email):
            problems.append({"system": system, "Id": r["Id"], "problem": "Invalid email", "value": email})
        if phone and not E164.match(phone):
            problems.append({"system": system, "Id": r["Id"], "problem": "Phone not in E.164 format", "value": phone})
        for field in REQUIRED_FIELDS:
            if not str(r.get(field) or "").strip():
                problems.append({"system": system, "Id": r["Id"], "problem": f"Missing {field}", "value": ""})
    return problems


def build_report(source: CRMClient, target: CRMClient) -> dict:
    src_records, tgt_records = source.list_records(MAX_RECORDS), target.list_records(MAX_RECORDS)
    src_email, src_rest = group_by_key(src_records)
    tgt_email, tgt_rest = group_by_key(tgt_records)

    # 1. match on email
    matches = [(key, 100.0, recs[0], tgt_email[key][0]) for key, recs in src_email.items() if key in tgt_email]
    only_source = [recs[0] for key, recs in src_email.items() if key not in tgt_email]
    only_target = [recs[0] for key, recs in tgt_email.items() if key not in src_email]

    # 2. records without an email: closest "last name + company" above the threshold
    unused = list(tgt_rest)
    for s in src_rest:
        best, best_score = None, 0.0
        for t in unused:
            score = fuzz.ratio(name_key(s), name_key(t)) if name_key(s) and name_key(t) else 0.0
            if score > best_score:
                best, best_score = t, score
        if best is not None and best_score >= FUZZY_THRESHOLD:
            unused.remove(best)
            matches.append(("name: " + name_key(s), round(best_score, 1), s, best))
        else:
            only_source.append(s)
    only_target += unused

    conflicts = []
    for key, score, s, t in matches:
        for field in COMPARED_FIELDS:
            if (s.get(field) or t.get(field)) and not same_value(field, s.get(field), t.get(field)):
                conflicts.append({"match_key": key, "match_score": score, "field": field, "source_id": s["Id"],
                                  "source_value": s.get(field) or "", "target_id": t["Id"],
                                  "target_value": t.get(field) or ""})

    return {
        "source": {"name": source.name, "mode": source.mode, "records": len(src_records)},
        "target": {"name": target.name, "mode": target.mode, "records": len(tgt_records)},
        "matched": len(matches),
        "matched_by_name": sum(1 for key, *_ in matches if key.startswith("name: ")),
        "fuzzy_threshold": FUZZY_THRESHOLD,
        "sections": {
            "only_in_source": only_source,
            "only_in_target": only_target,
            "field_conflicts": conflicts,
            "duplicates_source": duplicates(src_email, src_rest),
            "duplicates_target": duplicates(tgt_email, tgt_rest),
            "format_problems": format_problems(source.name, src_records) + format_problems(target.name, tgt_records),
        },
    }


def summarise(report: dict, rows_per_section: int = 50) -> dict:
    """What the API returns: counts for everything, and the first rows of each section."""
    out = {k: v for k, v in report.items() if k != "sections"}
    out["counts"] = {name: len(rows) for name, rows in report["sections"].items()}
    out["conflicts_by_field"] = {
        f: sum(1 for c in report["sections"]["field_conflicts"] if c["field"] == f) for f in COMPARED_FIELDS
    }
    out["sections"] = {
        name: [{col: row.get(col, "") for col in SECTIONS[name]} for row in rows[:rows_per_section]]
        for name, rows in report["sections"].items()
    }
    return out


def section_csv(report: dict, section: str) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=SECTIONS[section], extrasaction="ignore")
    writer.writeheader()
    writer.writerows(report["sections"][section])
    return out.getvalue()


# -- demo data ------------------------------------------------------------------------------------
# Small on purpose so the expected counts can be checked by reading it. See tests/test_quality.py.

DEMO_SALESFORCE = [
    {"FirstName": "Alice", "LastName": "Nguyen", "Email": "alice@acme.example", "Company": "Acme",
     "Phone": "+13125550100", "Title": "CTO"},
    {"FirstName": "Alice", "LastName": "Nguyen", "Email": "Alice@Acme.example", "Company": "Acme"},  # duplicate
    {"FirstName": "Bob", "LastName": "Ortiz", "Email": "bob@acme.example", "Company": "Acme",
     "Phone": "+13125550101", "Title": "Buyer"},
    {"FirstName": "Carol", "LastName": "Park", "Email": "carol@globex.example", "Company": "Globex",
     "Title": "VP Sales"},
    {"FirstName": "Dan", "LastName": "Obrien", "Company": "Initech", "Title": "Engineer"},  # no email
    {"FirstName": "Eve", "LastName": "Quinn", "Email": "eve@sf-only.example", "Company": "Umbrella"},
    {"FirstName": "Frank", "LastName": "Reyes", "Email": "frank@sf-only.example", "Company": "Hooli"},
    {"FirstName": "Heidi", "LastName": "Stone", "Email": "heidi@@bad", "Company": "Stark"},  # invalid email
]
DEMO_HUBSPOT = [
    {"FirstName": "Alice", "LastName": "Nguyen", "Email": "alice@acme.example", "Company": "Acme",
     "Phone": "+13125550100", "Title": "CTO"},
    {"FirstName": "Bob", "LastName": "Ortiz", "Email": "bob@acme.example", "Company": "Acme",
     "Phone": "(312) 555-0199", "Title": "Buyer"},  # different phone, and not E.164
    {"FirstName": "Carol", "LastName": "Park", "Email": "carol@globex.example", "Company": "Globex Corporation",
     "Title": "SVP Sales"},  # company and title differ
    {"FirstName": "Dan", "LastName": "O'Brian", "Company": "Initech", "Title": "Engineer"},  # fuzzy name match
    {"FirstName": "Grace", "LastName": "Tan", "Email": "grace@hs-only.example", "Company": "Wayne"},
    {"FirstName": "Grace", "LastName": "Tan", "Email": "grace@hs-only.example", "Company": "Wayne"},  # duplicate
    {"FirstName": "Ivan", "Email": "ivan@hs-only.example"},  # no last name, no company
]


def load_demo_data(salesforce, hubspot) -> dict:
    for crm, records in ((salesforce, DEMO_SALESFORCE), (hubspot, DEMO_HUBSPOT)):
        if crm.mode != "mock":
            raise ValueError("Demo data only goes into mock CRMs")
        crm.records.clear()
        for r in records:
            crm._insert(dict(r))
    return {"salesforce": len(DEMO_SALESFORCE), "hubspot": len(DEMO_HUBSPOT)}


def main() -> None:
    from dotenv import load_dotenv

    from app import build_crms

    parser = argparse.ArgumentParser(description="Cross-CRM data-quality report (read-only)")
    parser.add_argument("--source", default="salesforce")
    parser.add_argument("--target", default="hubspot")
    parser.add_argument("--demo", action="store_true", help="load the demo records into the mocks first")
    args = parser.parse_args()

    load_dotenv()
    keys = ("SF_DOMAIN_URL", "SF_CLIENT_ID", "SF_CLIENT_SECRET", "HUBSPOT_TOKEN")
    crms = build_crms({**{k: os.getenv(k) for k in keys}, "SF_API_VERSION": os.getenv("SF_API_VERSION", "61.0")})
    if args.demo:
        load_demo_data(crms["salesforce"], crms["hubspot"])

    report = summarise(build_report(crms[args.source], crms[args.target]))
    for side in ("source", "target"):
        print(f"{side}: {report[side]['name']} ({report[side]['mode']}), {report[side]['records']} records")
    print(f"matched: {report['matched']} ({report['matched_by_name']} by name)")
    for name, count in report["counts"].items():
        print(f"  {name:<20} {count}")


if __name__ == "__main__":
    main()
