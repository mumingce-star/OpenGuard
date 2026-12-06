"""Online SARIF projection of saved evidence under the account's current policy."""

from fastapi import APIRouter, Request, Response

from app.api.compliance_diff import _require_comparable, current_report_projector
from app.api.sbom import _FILENAME_ID
from app.api.service import ApiError
from app.api.workbench import account_query, document_response, query_download, workbench_error
from app.baseline_diff import attach_baseline_diff
from app.headless_scan_sarif import render_sarif
from app.licenses.compatibility import normalize_target_license
from app.policy.store import PolicyStoreError
from app.scan_report_safety import redact_workbench_values

PATH = "/scans/{scan_id}/sarif"
API_PATH = "/api/v1" + PATH
_CACHE = "private, no-store"
_CSP = "sandbox allow-downloads; default-src 'none'; base-uri 'none'; form-action 'none'"


def _source_unavailable():
    return workbench_error(503, "policy_source_unavailable", "Required scan or policy inputs are unavailable.")


def _stored_run(scans, scan_id):
    try:
        run = scans._get_stored_run(scan_id).run
    except ApiError as exc:
        if exc.status_code == 404:
            raise
        raise _source_unavailable() from None
    _require_comparable(run)
    inventory = run.provenance.inventory_digest
    if (not _FILENAME_ID.fullmatch(run.id) or not inventory or inventory != run.project.root_digest):
        raise _source_unavailable()
    return run


def router(root_license_reader):
    routes = APIRouter(prefix="/api/v1", tags=["Scan SARIF"])

    @routes.get(PATH, response_class=Response)
    def sarif(scan_id: str, request: Request):
        params = account_query(request, {"base_scan_id", "target_license", "download"})
        attachment = query_download(params)
        base_id = params.get("base_scan_id")
        if base_id is not None and (not 1 <= len(base_id) <= 128 or base_id == scan_id):
            raise workbench_error(400, "invalid_argument", "Choose a distinct baseline scan.")
        try:
            target = normalize_target_license(params.get("target_license"))
        except ValueError:
            raise workbench_error(400, "invalid_target_license", "Unsupported target license.") from None

        scans = request.app.state.scan_api_service
        run = _stored_run(scans, scan_id)
        base_run = _stored_run(scans, base_id) if base_id is not None else None
        try:
            project = current_report_projector(request.app.state.policy_service, root_license_reader, license_id=target)
            document = redact_workbench_values(project(run))
            baseline = redact_workbench_values(project(base_run)) if base_run is not None else None
            if baseline is not None:
                document = attach_baseline_diff(document, baseline)
            data = render_sarif(document, baseline_report=baseline).encode("utf-8")
        except (PolicyStoreError, ValueError):
            raise _source_unavailable() from None
        return document_response(
            data, media_type="application/sarif+json; charset=utf-8", cache=_CACHE,
            filename=f"openguard-{run.id}.sarif.json" if attachment else None, content_security_policy=_CSP,
        )

    return routes
