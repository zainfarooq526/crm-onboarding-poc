# CRM Onboarding POC

[![CI](https://github.com/zainfarooq526/crm-onboarding-poc/actions/workflows/ci.yml/badge.svg)](https://github.com/zainfarooq526/crm-onboarding-poc/actions/workflows/ci.yml)

Upload a messy CSV of leads, map its columns, clean and dedupe the records, and sync them to Salesforce or HubSpot through their REST APIs. A second page compares the two CRMs and reports where their records disagree.

**Stack:** React (Vite) · Flask · PostgreSQL · Salesforce REST API · HubSpot CRM API v3 · rapidfuzz · Docker

![Review step](docs/screenshot-review.png)

> This repo used to be called `salesforce-onboarding-poc`. Version 2 added HubSpot and the data-quality report.

## What it does

| Step | What happens |
|---|---|
| **1. Upload** | Pick the target CRM and drag in any CSV. Encoding (UTF-8, Windows-1252) and delimiter (comma, semicolon, tab) are detected automatically. |
| **2. Map fields** | Columns are auto-matched to the target's fields (`E-mail Address` → `Email`, `Surname` → `LastName`, `Name` → split into first/last). You can change any of them. Required fields are checked before you continue. |
| **3. Review & dedupe** | Each row is normalized: name casing, lower-case emails, phones to E.164, `https://` on websites, `1,200` → `1200`. Rows are validated. Duplicates in the file are merged so no data is lost. Bad rows can be downloaded as an exceptions CSV. |
| **4. Sync** | Existing records are looked up in the CRM (by email, or by name + company), then updated. The rest are created. Every row records its CRM id and whether it was created or updated. |

Running the same file twice updates the existing records and creates no duplicates.

| Upload, with target picker | Map fields | Sync results |
|---|---|---|
| ![Upload](docs/screenshot-upload.png) | ![Mapping](docs/screenshot-mapping.png) | ![Results](docs/screenshot-results.png) |

## Two CRMs behind one interface

The pipeline talks to a `CRMClient` protocol (`backend/app/crm.py`) with six methods: `find_by_email`, `find_without_email`, `create`, `update`, `describe_fields`, `list_records`. There are three implementations.

| | Salesforce (`salesforce.py`) | HubSpot (`hubspot.py`) | Mock (`crm.py`) |
|---|---|---|---|
| Object | Lead | Contact | either |
| Auth | OAuth client credentials | private app token | none |
| Lookup | SOQL `WHERE Email IN (...)` | Search API, `IN` filter, 100 per call | dict |
| Writes | sObject Collections, 200 per call, per-record results | batch create/update, 100 per call | dict |
| A bad record in a batch | only that record fails | whole batch is rejected, so the client resends that batch one record at a time | only that record fails |
| Rate limits | n/a here | waits on 429 (`Retry-After`, else exponential backoff, 5 tries) | n/a |

The pipeline uses one set of field names (the Salesforce Lead ones). The HubSpot client translates them in one dict (`Title` → `jobtitle`, `Company` → `company`, ...). `LeadSource` and `NumberOfEmployees` have no standard contact property, so the mapping step doesn't offer them when HubSpot is the target.

**What has and hasn't been run against a real CRM:** with no credentials the app uses in-memory mocks for both, and that is how every number in this README was produced. The HubSpot client is written from the API reference and covered by 11 tests with mocked HTTP responses. It has not been run against a live HubSpot portal yet, so treat its handling of real error payloads as unproven.

## Data-quality report

![Data quality page](docs/screenshot-quality.png)

`GET /api/quality-report`, the Data quality page, or from the command line:

```bash
cd backend
python -m app.quality --source salesforce --target hubspot
python -m app.quality --demo          # no accounts needed, uses 15 built-in mismatched records
```

It pulls up to 5,000 records from each CRM and reports, each with a CSV download:

- **Only in one system.** Records are matched on normalized email. Records without an email are matched on last name + company with a similarity score (rapidfuzz, threshold 90), and the score is shown.
- **Matched but fields disagree** for phone, title and company, both values side by side. Phones are compared by digits, so `+13125550100` and `(312) 555-0100` are not a conflict.
- **Likely duplicates inside each system:** same key, different ids.
- **Format problems:** invalid emails, phones not in E.164, missing last name or company.

The report is read-only. It never writes to either CRM, and a test checks that.

On the 15 demo records (8 in Salesforce, 7 in HubSpot) it finds 4 matches, 3 + 2 unmatched, 3 field conflicts, 2 duplicate groups and 4 format problems. Those counts are worked out by hand in the docstring of `backend/tests/test_quality.py` and asserted there.

## Evaluation: 100 records, 5 criteria

`backend/eval/` builds a fixed 100-row dataset with known answers and runs it through the whole pipeline. The rows include messy formatting, 10 duplicates, 10 invalid rows, 12 records that already exist in the CRM, and 4 with no email.

| # | Criterion | Salesforce (mock) | HubSpot (mock) |
|---|---|---|---|
| 1 | Field mapping: every column auto-mapped correctly | 12/12 | 12/12 |
| 2 | Validation: exactly the bad rows rejected, each for the right reason | 100/100 | 100/100 |
| 3 | Dedupe & merge: duplicates caught, linked to the right row, missing fields filled | 100/100 | 100/100 |
| 4 | Sync accuracy: correct values in the CRM, create vs update correct | 81/81 | 81/81 |
| 5 | Idempotency: re-running the same file creates zero new records | 3/3 | 3/3 |

Full report: [docs/eval-report.md](docs/eval-report.md). Both columns run against the mocks, so they measure the pipeline, not the live APIs. CI runs the evaluation against PostgreSQL on every push.

## Architecture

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

- **frontend/**: React single-page app, a four-step wizard, import history and the data-quality page
- **backend/app/**: Flask API (`routes.py`), import pipeline (`pipeline.py`), field definitions and auto-mapping (`fields.py`), cleaning and validation (`transform.py`), dedupe (`dedupe.py`), CRM protocol, retry helper and mock (`crm.py`), the two clients, and the report (`quality.py`)
- **PostgreSQL**: `import_jobs` and `staged_records` tables. Every row keeps its raw data, cleaned data, status, errors, duplicate link and CRM id, which gives a full audit trail.

The customer demo script, which ties each requirement to its business value, is in [docs/demo-script.md](docs/demo-script.md).

## Run it locally

No accounts or keys needed. Both CRMs are mocked until you add credentials.

### Docker (app + PostgreSQL)

```bash
docker compose up --build
```

Open http://localhost:8000 and click **Use the sample file**.

### Without Docker

```bash
# API (uses SQLite if DATABASE_URL isn't set)
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
flask --app wsgi run --port 5000

# Front end, in a second terminal (proxies /api to :5000)
cd frontend
npm install
npm run dev
```

Open http://localhost:5173.

### Tests and evaluation

```bash
cd backend
pytest -q                                   # 59 tests
python -m eval.run_eval --target both       # 100 records, 5 criteria, both CRMs
TEST_DATABASE_URL=postgresql://... pytest   # run against PostgreSQL
```

## Connecting real CRMs

**Salesforce** (a free Developer Edition or a sandbox):

1. **Setup → App Manager → New Connected App** (or an External Client App). Enable OAuth and the **Client Credentials Flow**, and add the `api` scope.
2. Under **Manage → Edit Policies**, set a **Run As** user, ideally a dedicated integration user.
3. Copy `.env.example` to `.env` and fill in `SF_DOMAIN_URL` (your My Domain URL), `SF_CLIENT_ID` and `SF_CLIENT_SECRET`.

**HubSpot** (a free developer test account):

1. In the test account, create a private app with the scopes `crm.objects.contacts.read`, `crm.objects.contacts.write` and `crm.schemas.contacts.read`.
2. Put its token in `.env` as `HUBSPOT_TOKEN`.

Restart. The header badges show which CRMs are live.

## API

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/imports` | Upload a CSV (multipart `file`, optional `target`) → headers, preview, suggested mapping |
| `POST` | `/api/imports/sample?target=` | Load the bundled sample file |
| `GET` | `/api/imports` · `/api/imports/:id` | Import history / one import |
| `PUT` | `/api/imports/:id/mapping` | Apply a mapping → normalize, validate, dedupe |
| `GET` | `/api/imports/:id/records?status=` | Paged rows (`valid`, `invalid`, `duplicate`, `synced`, `failed`) |
| `POST` | `/api/imports/:id/sync` | Push to the import's target CRM |
| `GET` | `/api/imports/:id/errors.csv` | Exceptions file |
| `GET` | `/api/crm` · `/api/crm/:name/fields` | CRMs and whether each is live / fields you can map to |
| `GET` | `/api/quality-report` · `/api/quality-report/:section.csv` | Cross-CRM report / one section as CSV |
| `GET` | `/api/health` | Status |

## Design decisions

- **A protocol, not a base class.** The two clients share almost no code: one speaks SOQL and composite collections, the other a search API and batch endpoints. What they share is the six calls the pipeline makes, so that is all the protocol says. The mock satisfies it too, which is why the whole thing runs with no accounts.
- **One retry helper for both clients.** `request_with_retry` handles 429 and 5xx with `Retry-After` or exponential backoff, capped at 5 tries. Each client keeps its own error parsing.
- **HubSpot batches fall back to single records.** Salesforce reports success or failure per record. HubSpot rejects a whole batch of 100 for one invalid email. Resending that batch one by one costs up to 100 extra calls, but 99 good records get in and the bad one gets its own message in the exceptions CSV.
- **Fuzzy matching only when there is no email, with a high threshold.** Email is exact and cheap. Name + company at 90 catches `Obrien` / `O'Brian` at the same company, and does not match two different people who share an employer. A lower threshold finds more but starts merging different people, which in a CRM is worse than a missed match.
- **The quality report is read-only.** Deciding which value is right when two systems disagree is a human call. The report shows both values and leaves it there.
- **Mapping uses the Salesforce field names for both targets.** It kept validation and dedupe unchanged when HubSpot was added. The cost is that HubSpot-only properties can't be mapped to.

## What I'd do next

- Run the HubSpot client against a real test portal: import the 100-record set twice and check the second run only updates.
- Schedule the quality report and keep history, so you can see whether the data is getting cleaner.
- Rename the `sf_id` / `sf_error` columns in `staged_records`. They hold HubSpot ids too now.
- Contacts and Accounts on the Salesforce side, and the Bulk API 2.0 for files over 10,000 rows.

## License

MIT
