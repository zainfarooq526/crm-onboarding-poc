# CRM Onboarding POC

[![CI](https://github.com/zainfarooq526/crm-onboarding-poc/actions/workflows/ci.yml/badge.svg)](https://github.com/zainfarooq526/crm-onboarding-poc/actions/workflows/ci.yml)

Someone hands you a spreadsheet of leads from a trade show. The column names are whatever the last person typed, half the phone numbers are formatted differently, a few people are in there twice, and some of them are already in your CRM. This takes that file and gets it into Salesforce or HubSpot cleanly.

React (Vite), Flask, PostgreSQL, the Salesforce REST API and the HubSpot CRM v3 API.

![Review step](docs/screenshot-review.png)

This repo used to be `salesforce-onboarding-poc`. Version 2 added HubSpot and a page that compares the two CRMs.

## Quick start

Nothing to sign up for. Both CRMs are replaced by in-memory mocks until you add credentials.

```bash
docker compose up --build
```

Open http://localhost:8000, click **Use the sample file**, and click through.

Or without Docker:

```bash
# API, uses SQLite if DATABASE_URL isn't set
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
flask --app wsgi run --port 5000

# frontend in another terminal, proxies /api to :5000
cd frontend
npm install
npm run dev
```

Then http://localhost:5173.

## The four steps

| | |
|---|---|
| **Upload** | Pick Salesforce or HubSpot and drop in a CSV. It works out the encoding (UTF-8 or Windows-1252) and the delimiter (comma, semicolon, tab). |
| **Map fields** | Columns are matched to CRM fields for you: `E-mail Address` becomes `Email`, `Surname` becomes `LastName`, a single `Name` column gets split into first and last. Change whatever it got wrong. |
| **Review** | Rows are cleaned up (name casing, lower-case emails, phones to E.164, `https://` on websites, `1,200` to `1200`) and validated. Duplicates inside the file are merged so nothing is lost. Bad rows can be downloaded as a CSV with the reason for each. |
| **Sync** | Each record is looked up in the CRM by email, or by name + company if there's no email. Found ones are updated, the rest created. Every row keeps its CRM id and whether it was a create or an update. |

Run the same file through twice and the second run only updates. No duplicates.

| Upload | Map fields | Results |
|---|---|---|
| ![Upload](docs/screenshot-upload.png) | ![Mapping](docs/screenshot-mapping.png) | ![Results](docs/screenshot-results.png) |

## Salesforce and HubSpot are not the same shape

Adding HubSpot was most of the work in v2, and the two APIs disagree about nearly everything:

| | Salesforce | HubSpot |
|---|---|---|
| Object | Lead | Contact |
| Auth | OAuth client credentials | private app token |
| Lookup | SOQL, `WHERE Email IN (...)` | Search API with an `IN` filter, 100 per call |
| Writes | sObject Collections, 200 per call | batch create / update, 100 per call |
| One bad record in a batch | that record fails, the rest go in | the whole batch is rejected |
| Rate limit | not an issue at this size | about 100 requests per 10 seconds |

The pipeline doesn't know any of that. It calls six methods on a `CRMClient` protocol (`backend/app/crm.py`): `find_by_email`, `find_without_email`, `create`, `update`, `describe_fields`, `list_records`. Each client turns those into its own API calls. The mock implements the same six, which is why the whole project runs with no accounts.

The "one bad record" row is the one that needed real thought. If HubSpot rejects a batch of 100 over one invalid email, the client resends those 100 one at a time. That's up to 100 extra calls, but 99 good records get in and the bad one gets its own error message in the exceptions file. Dropping all 100 seemed worse.

Field names inside the pipeline are the Salesforce Lead ones. The HubSpot client translates in a single dict (`Title` to `jobtitle` and so on). `LeadSource` and `NumberOfEmployees` don't have a standard HubSpot contact property, so the mapping screen doesn't offer them when HubSpot is the target. This kept validation and dedupe untouched, but it means HubSpot-only properties can't be mapped at all.

### What hasn't touched a real CRM

I want to be straight about this. Every number in this README came from the in-memory mocks. The HubSpot client is written from the API reference and has 11 tests that feed it mocked HTTP responses, including a 429, a rejected batch and a 207 multi-status. It has not been run against a live HubSpot portal. I'd expect the first real run to turn up something the docs didn't mention.

## Data quality page

![Data quality page](docs/screenshot-quality.png)

If a company runs both CRMs, the records drift apart. This page pulls up to 5,000 records from each and shows where:

- people who are only in one system
- people in both whose phone, title or company doesn't match, with both values next to each other
- likely duplicates inside one system (same key, different ids)
- format problems: invalid emails, phones not in E.164, missing last name or company

Matching is on email first. Records with no email are matched on last name + company using a similarity score (rapidfuzz, threshold 90), and the score is shown so you can judge it. At 90 it matches `Obrien` and `O'Brian` at the same company and does not match Smith and Jones who happen to share an employer. Go lower and it starts merging different people, which in a CRM does more damage than a missed match.

Phones are compared by digits, so `+13125550100` and `(312) 555-0100` don't count as a conflict (the second one does show up under format problems).

It only reads. When two systems disagree, which one is right is a person's call, so the page shows both and stops there. There's a test that checks nothing was written.

From the command line:

```bash
cd backend
python -m app.quality --source salesforce --target hubspot
python -m app.quality --demo          # no accounts, uses 15 built-in mismatched records
```

On those 15 records (8 Salesforce, 7 HubSpot) it should find 4 matches, 3 + 2 unmatched, 3 field conflicts, 2 duplicate groups and 4 format problems. I counted those by hand first (the working is in the docstring of `backend/tests/test_quality.py`) and the test asserts them.

## Evaluation

`backend/eval/` builds a fixed set of 100 rows where I know the right answer for each one: messy formatting, 10 duplicates, 10 invalid rows, 12 people who already exist in the CRM, 4 with no email. It runs them through the full pipeline and scores five things.

| | Salesforce (mock) | HubSpot (mock) |
|---|---|---|
| Field mapping: every column auto-mapped correctly | 12/12 | 12/12 |
| Validation: only the bad rows rejected, each for the right reason | 100/100 | 100/100 |
| Dedupe: duplicates caught, linked to the right row, gaps filled | 100/100 | 100/100 |
| Sync: right values in the CRM, right create vs update | 81/81 | 81/81 |
| Re-run creates nothing new | 3/3 | 3/3 |

Both columns are the mocks, so this scores my pipeline and says nothing about the live APIs. CI runs it against PostgreSQL on every push. Report: [docs/eval-report.md](docs/eval-report.md).

```bash
cd backend
pytest -q                                   # 59 tests
python -m eval.run_eval --target both
TEST_DATABASE_URL=postgresql://... pytest   # same tests on PostgreSQL
```

## Layout

```mermaid
flowchart LR
    UI[React wizard + Data quality page] --> API[Flask API]
    API --> P[pipeline: map, clean, validate, dedupe]
    P --> DB[(PostgreSQL: import_jobs, staged_records)]
    P --> C{{CRMClient protocol}}
    Q[quality report, read-only] --> C
    API --> Q
    C --> SF[SalesforceClient]
    C --> HS[HubSpotClient]
    C --> M[MockCRM]
```

`backend/app/` has the routes, the pipeline, field definitions and auto-mapping (`fields.py`), cleaning (`transform.py`), dedupe, the protocol plus retry helper plus mock (`crm.py`), one file per CRM client, and `quality.py`.

Postgres has two tables, `import_jobs` and `staged_records`. A staged record keeps the raw row, the cleaned row, its status, errors, which row it duplicates and its CRM id, so you can always trace what happened to any line of the file.

There's a demo script that ties each feature to why a customer would care: [docs/demo-script.md](docs/demo-script.md).

## Using real CRMs

**Salesforce** (free Developer Edition or a sandbox):

1. Setup → App Manager → New Connected App (or External Client App). Turn on OAuth and the Client Credentials Flow, add the `api` scope.
2. Manage → Edit Policies → set a Run As user. A dedicated integration user is best.
3. Copy `.env.example` to `.env` and fill in `SF_DOMAIN_URL`, `SF_CLIENT_ID`, `SF_CLIENT_SECRET`.

**HubSpot** (free developer test account):

1. In the test account, create a private app with scopes `crm.objects.contacts.read`, `crm.objects.contacts.write`, `crm.schemas.contacts.read`.
2. Put the token in `.env` as `HUBSPOT_TOKEN`.

Restart and the badges in the header show which ones are live.

## API

| Method | Path | |
|---|---|---|
| `POST` | `/api/imports` | upload a CSV (multipart `file`, optional `target`) |
| `POST` | `/api/imports/sample?target=` | load the bundled sample |
| `GET` | `/api/imports`, `/api/imports/:id` | history, one import |
| `PUT` | `/api/imports/:id/mapping` | apply a mapping: clean, validate, dedupe |
| `GET` | `/api/imports/:id/records?status=` | paged rows |
| `POST` | `/api/imports/:id/sync` | push to that import's CRM |
| `GET` | `/api/imports/:id/errors.csv` | exceptions file |
| `GET` | `/api/crm`, `/api/crm/:name/fields` | which CRMs are live, fields you can map to |
| `GET` | `/api/quality-report`, `/api/quality-report/:section.csv` | the report, one section as CSV |
| `GET` | `/api/health` | status |

## Loose ends

- Run the HubSpot client against a real test portal. Import the 100 records twice and confirm the second run only updates.
- `staged_records` still has columns called `sf_id` and `sf_error`. They hold HubSpot ids now too. I left the rename for later because it touches every query.
- Only Leads on the Salesforce side. Contacts and Accounts need their own field lists and match rules.
- 10,000 rows per file is the cap. Past that it should use Salesforce's Bulk API 2.0.
- The quality report is a snapshot. Keeping history would show whether the data is getting cleaner or worse.

MIT license.
