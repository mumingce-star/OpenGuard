"""Authenticated, account-local policy administration and read-only scan evaluation."""
from __future__ import annotations

import re
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response

from app.api.models import ErrorEnvelope
from app.api.service import ApiError
from app.api.workbench import document_response, query_download, query_page, workbench_error
from app.local_accounts import ACCOUNT_ID
from app.policy.models import (
    PolicyActivateRequest, PolicyAuditEvents, PolicyCreateRequest, PolicyEvaluationResponse, PolicyVersionListResponse,
    PolicyVersionRecord, WaiverCreateRequest, WaiverDecisionRequest, WaiverListResponse, WaiverRecordView,
    WaiverExportBundle, strict_json_object, validated_policy_document, waiver_bundle_bytes,
)
from app.policy.store import PolicyStoreError

_POLICY_ID = r"^pol_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
_WAIVER_ID = r"^wav_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"


def _tenant(request: Request):
    account = getattr(request.state, "local_account_id", None)
    if not isinstance(account, str) or not ACCOUNT_ID.fullmatch(account):
        raise ApiError(status_code=401, code="auth_login_required", message="Sign in to manage policy.",
                       reason="login_required")
    params = request.query_params
    path = request.url.path
    allowed = {
        "/api/v1/policies/export": {"version_id", "download"},
        "/api/v1/policy-audit-events": {"kind", "limit", "offset"},
    }.get(path, {"target_license", "policy_version_id"} if path.endswith("/policy-evaluation") else set())
    if set(params) - allowed or len(params.multi_items()) != len(params):
        raise ApiError(status_code=400, code="invalid_argument", message="Invalid policy query.", reason="query_invalid")
    return params


def validate_write(path: str, raw: bytes, limit: int) -> None:
    data = strict_json_object(raw, max_bytes=limit)
    if path == "/api/v1/policies":
        validated_policy_document(data.get("policy"))
        model = PolicyCreateRequest
    elif path == "/api/v1/policies/activate":
        if "version_id" not in data:
            raise ValueError("missing_version_id")
        model = PolicyActivateRequest
    elif path == "/api/v1/waivers":
        model = WaiverCreateRequest
    else:
        model = WaiverDecisionRequest
    model.model_validate_json(raw, strict=True)


def storage_error(exc: PolicyStoreError):
    status = {
        "waiver_not_found": 404, "policy_version_not_found": 404, "invalid_waiver_transition": 409,
        "waiver_expired": 409, "policy_version_conflict": 409, "invalid_waiver_expiry": 422,
        "policy_capacity_exceeded": 413,
    }.get(exc.code, 503)
    return ApiError(status_code=status, code=exc.code, reason=exc.code,
                    message="The requested policy or waiver operation could not be completed.")


def router(service):
    routes = APIRouter(prefix="/api/v1", tags=["Policy governance"], dependencies=[Depends(_tenant)],
                       responses={code: {"model": ErrorEnvelope} for code in (400, 401, 403, 404, 409, 413, 422, 503)})
    store = service.store

    @routes.get("/policies", response_model=PolicyVersionListResponse)
    def policies():
        return store.list_versions()

    @routes.get("/policies/export", response_class=Response)
    def export_policies(params=Depends(_tenant)):
        version_id = params.get("version_id")
        if version_id is not None and not re.fullmatch(_POLICY_ID, version_id):
            raise workbench_error(400, "invalid_argument", "Invalid policy version ID.")
        download = query_download(params)
        return document_response(
            service.export_versions(version_id), media_type="application/json", cache="no-store",
            filename="openguard-policy-export.json" if download else None,
        )

    @routes.get("/policy-audit-events", response_model=PolicyAuditEvents)
    def audit(params=Depends(_tenant)):
        kind = params.get("kind", "all")
        if kind not in {"all", "policy_version", "policy_activation", "waiver_event"}:
            raise workbench_error(400, "invalid_argument", "Invalid policy event kind.")
        limit, offset = query_page(params, default_limit=50)
        return store.audit_events(kind=kind, limit=limit, offset=offset)

    @routes.post("/policies", status_code=201, response_model=PolicyVersionRecord)
    def create_policy(payload: PolicyCreateRequest):
        return store.create_policy(payload)

    @routes.post("/policies/activate", response_model=PolicyVersionListResponse)
    def activate(payload: PolicyActivateRequest):
        return store.activate(payload)

    @routes.get("/waivers", response_model=WaiverListResponse)
    def waivers():
        return store.list_waivers()

    @routes.post("/waivers", status_code=201, response_model=WaiverRecordView)
    def create_waiver(payload: WaiverCreateRequest, request: Request):
        if payload.scan_id is not None:
            scans = request.app.state.scan_api_service
            scans._require_ready(scans._get_stored_run(payload.scan_id).run)
        return store.create_waiver(payload)

    @routes.post("/waivers/{waiver_id}/decisions", response_model=WaiverRecordView)
    def decide(waiver_id: Annotated[str, Path(pattern=_WAIVER_ID)], payload: WaiverDecisionRequest):
        return store.decide(waiver_id, payload)

    @routes.get("/waivers/export", response_model=WaiverExportBundle)
    def export():
        return Response(waiver_bundle_bytes(store.export_waivers()), media_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="openguard-waivers.json"'})

    @routes.get("/scans/{scan_id}/policy-evaluation", response_model=PolicyEvaluationResponse)
    def evaluate(scan_id: str, request: Request,
                 target_license: Annotated[str | None, Query(max_length=100)] = None,
                 policy_version_id: Annotated[str | None, Query(pattern=_POLICY_ID)] = None):
        return service.evaluation(request.app.state.scan_api_service, scan_id, version_id=policy_version_id,
                                  target_license=target_license)

    return routes
