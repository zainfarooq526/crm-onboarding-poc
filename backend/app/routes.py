"""REST API consumed by the React frontend."""

from __future__ import annotations

from pathlib import Path

from flask import Blueprint, Response, current_app, jsonify, request

from app import __version__, pipeline, quality
from app.crm import CRMError
from app.fields import FULL_NAME, LEAD_FIELDS, suggest_mapping

api = Blueprint("api", __name__, url_prefix="/api")

SAMPLE_CSV = Path(__file__).resolve().parents[2] / "sample_data" / "leads_sample.csv"


def _db():
    return current_app.extensions["db"]


def _crm(name: str):
    crms = current_app.extensions["crms"]
    if name not in crms:
        raise LookupError(f"Unknown CRM '{name}'. Choose one of: {', '.join(crms)}")
    return crms[name]


@api.errorhandler(pipeline.PipelineError)
def _bad_request(exc):
    return jsonify(error=str(exc)), 400


@api.errorhandler(LookupError)
def _not_found(exc):
    return jsonify(error=str(exc)), 404


@api.errorhandler(CRMError)
def _crm_error(exc):
    return jsonify(error=f"CRM error: {exc}"), 502


@api.get("/health")
def health():
    crms = current_app.extensions["crms"]
    return {
        "status": "ok",
        "version": __version__,
        "database": _db().kind,
        "salesforce": crms["salesforce"].mode,
        "hubspot": crms["hubspot"].mode,
    }


@api.get("/crm")
def list_crms():
    labels = {"salesforce": "Salesforce (Leads)", "hubspot": "HubSpot (Contacts)"}
    crms = current_app.extensions["crms"]
    return {"items": [{"name": n, "label": labels[n], "mode": c.mode} for n, c in crms.items()]}


@api.get("/crm/<name>/fields")
def fields(name: str):
    """Fields you can map to for this CRM: the pipeline's fields that the CRM says it has."""
    crm = _crm(name)
    try:
        available = {f.name for f in crm.describe_fields()}
    except CRMError:
        # can't reach the CRM right now: fall back to the built-in list so mapping still works
        current_app.logger.warning("describe_fields failed for %s, using the static field list", name)
        available = {f.name for f in LEAD_FIELDS}
    usable = [f for f in LEAD_FIELDS if f.name in available]
    return {"crm": name, "mode": crm.mode, "fields": [f.to_dict() for f in [*usable, FULL_NAME]]}


def _target() -> str:
    name = request.form.get("target") or request.args.get("target") or "salesforce"
    _crm(name)
    return name


@api.post("/imports")
def upload():
    file = request.files.get("file")
    if file is None or not file.filename:
        raise pipeline.PipelineError("Attach a CSV file as 'file'")
    if not file.filename.lower().endswith((".csv", ".txt")):
        raise pipeline.PipelineError("Only .csv files are supported")
    return pipeline.create_import(_db(), file.filename, file.read(), _target()), 201


@api.post("/imports/sample")
def upload_sample():
    return pipeline.create_import(_db(), SAMPLE_CSV.name, SAMPLE_CSV.read_bytes(), _target()), 201


@api.get("/imports")
def list_imports():
    return {"items": pipeline.list_jobs(_db())}


@api.get("/imports/<int:job_id>")
def get_import(job_id: int):
    job = pipeline.get_job(_db(), job_id)
    preview = [r["raw"] for r in pipeline.get_records(_db(), job_id, page_size=5)["items"]]
    return {**job, "preview": preview, "suggested_mapping": suggest_mapping(job["headers"])}


@api.put("/imports/<int:job_id>/mapping")
def set_mapping(job_id: int):
    body = request.get_json(silent=True) or {}
    mapping = body.get("mapping")
    if not isinstance(mapping, dict):
        raise pipeline.PipelineError('Body must be {"mapping": {"CSV column": "FieldName" | null}}')
    return pipeline.apply_mapping(_db(), job_id, {str(k): (v or None) for k, v in mapping.items()})


@api.get("/imports/<int:job_id>/records")
def records(job_id: int):
    page = max(1, request.args.get("page", 1, type=int))
    page_size = min(200, max(1, request.args.get("page_size", 50, type=int)))
    return pipeline.get_records(_db(), job_id, request.args.get("status") or None, page, page_size)


@api.post("/imports/<int:job_id>/sync")
def sync(job_id: int):
    job = pipeline.get_job(_db(), job_id)
    return pipeline.sync_job(_db(), job_id, _crm(job["target_crm"]))


@api.get("/imports/<int:job_id>/errors.csv")
def errors_csv(job_id: int):
    return Response(
        pipeline.errors_csv(_db(), job_id),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename=import-{job_id}-exceptions.csv"},
    )


# -- data quality (read-only) --------------------------------------------------------------------


def _report() -> dict:
    source, target = request.args.get("source", "salesforce"), request.args.get("target", "hubspot")
    return quality.build_report(_crm(source), _crm(target))


@api.get("/quality-report")
def quality_report():
    return quality.summarise(_report())


@api.get("/quality-report/<section>.csv")
def quality_csv(section: str):
    report = _report()
    if section not in quality.SECTIONS:
        raise LookupError(f"Unknown section '{section}'")
    return Response(
        quality.section_csv(report, section),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename=quality-{section}.csv"},
    )


@api.post("/quality-report/demo-data")
def quality_demo_data():
    """Fill the two mock CRMs with records that disagree on purpose. Refused for a live CRM."""
    crms = current_app.extensions["crms"]
    if any(c.mode != "mock" for c in crms.values()):
        raise pipeline.PipelineError("Demo data can only be loaded when both CRMs are mocks")
    return quality.load_demo_data(crms["salesforce"], crms["hubspot"]), 201
