"""FastAPI application factory for the frozen OpenGuard P0 routes."""

from __future__ import annotations
from app.domain.usage import UsageDeclaration

import os
import json
import logging
import stat
import secrets
import threading
from base64 import b64encode
from contextlib import asynccontextmanager
from pathlib import Path
from collections.abc import Awaitable, Callable
from typing import Annotated, AsyncIterator, Literal
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, Query, Request, status
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.p1.history import HistoryReader
from app.p1.models import P1HistoryPage, P1ScanDiffView, P1ResourceGraphView, P1GraphCapacityErrorEnvelope
from app.p1.graph import GraphReader, GraphCapacityError
from app.p1.models import P1TaskDeriveRequest, P1TaskPatchRequest, P1TaskCollection, P1TaskPage, P1RemediationTask
from app.p1.diff import DiffReader
from app.p1.dependency_evidence import DependencySource
from app.ai import OllamaProvider
from app.api.models import (
    ErrorBody,
    ErrorEnvelope,
    GitScanCreateRequest,
    ResourceFilters, ResourceEcosystem,
    ResourcePage,
    ResourcesResponse,
    RiskFilters,
    RisksResponse,
    ScanCreateAccepted,
    ScanRunStatusView,
    ZipScanCreateFields,
)
from app.api.service import APPLICATION_VERSION, ApiError, DependencyEvidencePage, FormattedDependencyEvidencePage, ScanApiService
from app.licenses.compatibility_models import LicenseCompatibilityResponse
from app.api.git_scan import GitScanRuntime
from app.api.zip_scan import MULTIPART_REQUEST_MAX_BYTES, RequestBodyTooLarge, ZipScanRuntime
from app.domain.models import Evidence, FindingOutcome, ReportFormat, ReportLink, Severity, VerificationStatus
from app.local_accounts import ACCOUNT_ID, AI_LICENSE_RESOLVE_PATH, EXPRESSION_EVALUATION_PATH, is_policy_write_path
from app.persistence import SQLiteScanRunRegistry, ZipDispatchStore
from app.pipeline.zip_dispatcher import ZipDispatcher
from app.reporting import PipelineReportPublisher, ReportArtifactStore


_P1_GRAPH_MAX_NODES = 20_000
_P1_GRAPH_MAX_EDGES = 60_000
_REPORT_V2_V11_WRITES_ENV = "OPENGUARD_ENABLE_REPORT_V2_1_1_WRITES"
_REPORT_V2_V12_WRITES_ENV = "OPENGUARD_ENABLE_REPORT_V2_1_2_WRITES"

_ERROR_RESPONSES = {
    404: {"model": ErrorEnvelope},
    409: {"model": ErrorEnvelope},
    422: {"model": ErrorEnvelope},
    500: {"model": ErrorEnvelope},
}


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", f"req_{uuid4()}")


def _error_response(request: Request, error: ApiError) -> JSONResponse:
    request_id = _request_id(request)
    if isinstance(error, GraphCapacityError):
        payload = P1GraphCapacityErrorEnvelope.model_validate({"error": {
            "code": error.code, "message": error.message, "request_id": request_id,
            "details": {"reason": error.reason, **error.capacity_details},
        }})
        return JSONResponse(status_code=413, content=payload.model_dump(mode="json"),
                            headers={"X-Request-ID": request_id})
    payload = ErrorEnvelope(
        error=ErrorBody(
            code=error.code,
            message=error.message,
            request_id=request_id,
            details={"reason": error.reason},
        )
    )
    return JSONResponse(
        status_code=error.status_code,
        content=payload.model_dump(mode="json"),
        headers={"X-Request-ID": request_id},
    )


def _service(request: Request) -> ScanApiService:
    return request.app.state.scan_api_service


def _router() -> APIRouter:
    router = APIRouter(prefix="/api/v1")

    @router.post(
        "/scans",
        status_code=status.HTTP_202_ACCEPTED,
        response_model=ScanCreateAccepted,
        responses={**_ERROR_RESPONSES, 503: {"model": ErrorEnvelope}},
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "required": ["source_type", "source"],
                            "properties": {
                                "source_type": {"type": "string", "const": "git"},
                                "source": {"type": "string", "minLength": 1, "maxLength": 2048},
                                "idempotency_key": {"type": "string", "minLength": 1, "maxLength": 200},
                                "usage": {"anyOf": [UsageDeclaration.model_json_schema(), {"type": "null"}]},
                            },
                            "additionalProperties": False,
                        },
                    },
                    "multipart/form-data": {
                        "schema": {
                            "type": "object",
                            "required": ["source_type", "file"],
                            "properties": {
                                "source_type": {"type": "string", "const": "zip"},
                                "file": {"type": "string", "format": "binary"},
                                "idempotency_key": {"type": "string", "minLength": 1, "maxLength": 200},
                                "usage": {"type": "string", "maxLength": 2048, "description": "Optional UsageDeclaration JSON; omission preserves legacy behavior"},
                            },
                            "additionalProperties": False,
                        }
                    },
                },
            }
        },
    )
    async def create_scan(
        request: Request,
        background_tasks: BackgroundTasks,
        service: Annotated[ScanApiService, Depends(_service)],
    ) -> ScanCreateAccepted:
        media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type == "application/json":
            try:
                body = GitScanCreateRequest.model_validate(await request.json())
            except Exception:
                raise ApiError(
                    status_code=422,
                    code="invalid_source",
                    message="Request parameters are invalid.",
                    reason="request_invalid",
                ) from None
            runtime: GitScanRuntime | None = request.app.state.git_scan_runtime
            if runtime is None:
                raise ApiError(status_code=503, code="git_scanning_unavailable", message="当前环境未启用 Git 扫描，请使用已启用扫描服务的入口。", reason="git_runtime_disabled")
            return runtime.submit(body, service, background_tasks)

        if media_type == "multipart/form-data":
            runtime: ZipScanRuntime | None = request.app.state.zip_scan_runtime
            if runtime is None:
                raise ApiError(
                    status_code=500,
                    code="internal_error",
                    message="ZIP scanning is unavailable.",
                    reason="zip_runtime_unavailable",
                )
            dispatcher: ZipDispatcher | None = request.app.state.zip_dispatcher
            if dispatcher is not None and not dispatcher.is_accepting:
                raise ApiError(
                    status_code=500,
                    code="internal_error",
                    message="ZIP scanning is unavailable.",
                    reason="dispatch_storage_failure",
                )
            reservation = runtime.reserve_upload_capacity()
            try:
                async with request.form(max_files=1, max_fields=4, max_part_size=64 * 1024 * 1024) as form:
                    grouped: dict[str, list[object]] = {}
                    for key, value in form.multi_items():
                        grouped.setdefault(key, []).append(value)
                    if set(grouped) - {"source_type", "idempotency_key", "file", "usage", "single_root"}:
                        raise ValueError
                    if len(grouped.get("source_type", [])) != 1 or len(grouped.get("file", [])) != 1:
                        raise ValueError
                    if len(grouped.get("idempotency_key", [])) > 1:
                        raise ValueError
                    if len(grouped.get("usage", [])) > 1:
                        raise ValueError
                    modes = grouped.get("single_root", ["false"])
                    if len(modes) != 1 or not isinstance(modes[0], str) or modes[0] not in {"true", "false"}:
                        raise ValueError
                    usage = grouped.get("usage", [None])[0]
                    if usage is not None and (not isinstance(usage, str) or len(usage)>2048):
                        raise ValueError
                    source_type = grouped["source_type"][0]
                    idempotency = grouped.get("idempotency_key", [None])[0]
                    upload = grouped["file"][0]
                    if type(source_type) is not str or (idempotency is not None and type(idempotency) is not str):
                        raise ValueError
                    if not isinstance(upload, UploadFile):
                        raise ValueError
                    fields = ZipScanCreateFields(
                        source_type=source_type,
                        idempotency_key=idempotency,
                        usage=json.loads(usage) if usage is not None else None,
                        single_root=modes[0] == "true",
                    )
                    return await runtime.submit(upload, fields, service, background_tasks, reservation=reservation)
            except ApiError:
                raise
            except RequestBodyTooLarge:
                raise ApiError(
                    status_code=413,
                    code="archive_limit_exceeded",
                    message="ZIP upload exceeds the configured limit.",
                    reason="archive_upload_size_limit",
                ) from None
            except (ValidationError, ValueError, StarletteHTTPException):
                raise ApiError(
                    status_code=422,
                    code="invalid_archive",
                    message="ZIP upload is invalid.",
                    reason="request_invalid",
                ) from None
            finally:
                runtime.release_upload_capacity(reservation)

        raise ApiError(
            status_code=415,
            code="invalid_source",
            message="Request content type is not supported.",
            reason="unsupported_media_type",
        )

    @router.get("/scans", response_model=P1HistoryPage, responses={400: {"model": ErrorEnvelope}, 503: {"model": ErrorEnvelope}})
    def list_scans(
        request: Request,
        cursor: str | None = None,
        limit: str = "20",
        status: str | None = None,
        source_type: str | None = None,
        q: str | None = None,
        project_key: str | None = None,
    ) -> P1HistoryPage:
        assessment = request.app.state.assessment_service
        return HistoryReader(
            request.app.state.scan_api_service._registry,
            assessment.store if assessment is not None else None,
            request.app.state.history_cursor_key,
        ).page(cursor=cursor, limit=limit, status=status, source_type=source_type, q=q, project_key=project_key)

    @router.get("/scans/{target_scan_id}/diff", response_model=P1ScanDiffView,
                responses={code: {"model": ErrorEnvelope} for code in (400, 404, 409, 503)})
    def compare_scans(
        target_scan_id: str,
        request: Request,
        base_scan_id: str,
        base_assessment_id: str | None = None,
        target_assessment_id: str | None = None,
    ) -> P1ScanDiffView:
        assessment = request.app.state.assessment_service
        value = DiffReader(
            request.app.state.scan_api_service._registry,
            assessment.store if assessment is not None else None,
        ).compare(target_scan_id, base_scan_id, base_assessment_id, target_assessment_id)
        try:
            return P1ScanDiffView.model_validate(value)
        except ValidationError:
            raise ApiError(
                status_code=503, code="upstream_unavailable",
                message="Stored facts cannot be represented by the Diff contract.",
                reason="diff_reference_integrity",
            ) from None

    def task_service(request: Request):
        service = request.app.state.remediation_service
        if service is None:
            raise ApiError(status_code=503, code="feature_disabled",
                           message="整改任务服务尚未配置。", reason="remediation_not_configured")
        return service

    @router.get("/scans/{scan_id}/assessments/{assessment_id}/remediation-tasks", response_model=P1TaskPage,
                responses={code: {"model": ErrorEnvelope} for code in (400, 404, 409, 503)})
    def list_remediation_tasks(scan_id: str, assessment_id: str, request: Request,
                               cursor: str | None = None, limit: str = "20") -> P1TaskPage:
        if set(request.query_params) - {"cursor", "limit"} or any(len(request.query_params.getlist(k)) > 1 for k in request.query_params):
            raise ApiError(status_code=400, code="invalid_argument", message="任务查询参数无效。", reason="request_invalid")
        return task_service(request).page(scan_id, assessment_id, cursor=cursor, limit=limit)

    @router.post("/scans/{scan_id}/assessments/{assessment_id}/remediation-tasks/derive", response_model=P1TaskCollection,
                 responses={code: {"model": ErrorEnvelope} for code in (400, 404, 409, 503)})
    def derive_remediation_tasks(scan_id: str, assessment_id: str, request: Request,
                                 payload: P1TaskDeriveRequest) -> P1TaskCollection:
        return task_service(request).derive(scan_id, assessment_id, payload)

    @router.patch("/scans/{scan_id}/assessments/{assessment_id}/remediation-tasks/{task_id}", response_model=P1RemediationTask,
                  responses={code: {"model": ErrorEnvelope} for code in (400, 404, 409, 503)})
    def patch_remediation_task(scan_id: str, assessment_id: str, task_id: str, request: Request,
                               payload: P1TaskPatchRequest) -> P1RemediationTask:
        return task_service(request).patch(scan_id, assessment_id, task_id, payload)

    @router.get("/scans/{scan_id}/graph", response_model=P1ResourceGraphView,
                responses={**{code: {"model": ErrorEnvelope} for code in (400, 404, 409, 503)},
                           413: {"model": P1GraphCapacityErrorEnvelope}})
    def get_resource_graph(
        scan_id: str,
        request: Request,
        resource_ids: Annotated[list[str] | None, Query()] = None,
        resource_kinds: Annotated[list[str] | None, Query()] = None,
    ) -> P1ResourceGraphView:
        if set(request.query_params) - {"resource_ids", "resource_kinds"}:
            raise ApiError(status_code=400, code="invalid_argument",
                           message="资源筛选参数无效。", reason="resource_filter_invalid")
        value = GraphReader(
            request.app.state.scan_api_service._registry,
            max_nodes=request.app.state.p1_graph_max_nodes,
            max_edges=request.app.state.p1_graph_max_edges,
        ).read(scan_id, resource_ids, resource_kinds)
        try:
            return P1ResourceGraphView.model_validate(value)
        except ValidationError:
            raise ApiError(status_code=503, code="upstream_unavailable",
                           message="Stored facts cannot be represented by the Graph contract.",
                           reason="graph_reference_integrity") from None

    @router.get("/scans/{scan_id}", response_model=ScanRunStatusView, responses=_ERROR_RESPONSES)
    def get_scan(
        scan_id: str,
        service: Annotated[ScanApiService, Depends(_service)],
    ) -> ScanRunStatusView:
        return service.status(scan_id)

    @router.get("/scans/{scan_id}/resources", response_model=ResourcePage | ResourcesResponse, responses=_ERROR_RESPONSES)
    def get_resources(
        scan_id: str,
        request: Request,
        service: Annotated[ScanApiService, Depends(_service)],
        kind: Annotated[Literal["component", "ai_asset"] | None, Query()] = None,
        ecosystem: Annotated[ResourceEcosystem | None, Query()] = None,
        source_format: Annotated[str | None, Query()] = None,
        provider: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
        verification_status: Annotated[VerificationStatus | None, Query()] = None,
        root_path: Annotated[str | None, Query(min_length=1, max_length=1024)] = None,
        q: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
        limit: Annotated[int | None, Query(ge=1, le=100)] = None,
        offset: Annotated[int | None, Query(ge=0, le=100_000)] = None,
    ) -> ResourcePage | ResourcesResponse:
        query = request.query_params
        if set(query) - {"kind", "ecosystem", "provider", "verification_status", "root_path", "q", "limit", "offset", "source_format"} or len(query.multi_items()) != len(query):
            raise ApiError(status_code=400, code="invalid_argument", message="Invalid resource query parameters.", reason="query_invalid")
        return service.resources(
            scan_id,
            ResourceFilters(
                kind=kind,
                ecosystem=ecosystem,
                provider=provider,
                verification_status=verification_status,
            ),
            root_path=root_path, q=q, limit=limit, offset=offset, source_format=source_format,
        )

    @router.get(
        "/scans/{scan_id}/dependency-evidence", response_model=FormattedDependencyEvidencePage | DependencyEvidencePage,
        responses={**_ERROR_RESPONSES, 400: {"model": ErrorEnvelope}, 401: {"model": ErrorEnvelope}},
    )
    def get_dependency_evidence(
        scan_id: str, request: Request, response: Response,
        service: Annotated[ScanApiService, Depends(_service)],
        source: Annotated[DependencySource | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: Annotated[str | None, Query(max_length=2048)] = None,
        format: Annotated[str | None, Query()] = None,
        q: Annotated[str | None, Query()] = None,
    ) -> FormattedDependencyEvidencePage | DependencyEvidencePage:
        account_id = getattr(request.state, "local_account_id", None)
        if not isinstance(account_id, str) or not ACCOUNT_ID.fullmatch(account_id):
            raise ApiError(status_code=401, code="auth_login_required",
                           message="Sign in to read dependency evidence.", reason="login_required")
        query = request.query_params
        if set(query) - {"source", "limit", "cursor", "format", "q"} or len(query.multi_items()) != len(query):
            raise ApiError(status_code=400, code="dependency_evidence_query_invalid",
                           message="Use one value for each supported query parameter.", reason="query_invalid")
        response.headers["Cache-Control"] = "private, no-store"
        return service.dependency_evidence(
            scan_id, account_id=account_id, cursor_key=request.app.state.history_cursor_key,
            source=source, limit=limit, cursor=cursor, format=format, q=q,
        )

    @router.get(
        "/scans/{scan_id}/license-compatibility", response_model=LicenseCompatibilityResponse,
        responses={**_ERROR_RESPONSES, 400: {"model": ErrorEnvelope}, 401: {"model": ErrorEnvelope}},
    )
    def get_license_compatibility(
        scan_id: str, request: Request, response: Response,
        service: Annotated[ScanApiService, Depends(_service)],
        target_license: Annotated[str | None, Query(max_length=100)] = None,
    ) -> LicenseCompatibilityResponse:
        account_id = getattr(request.state, "local_account_id", None)
        if not isinstance(account_id, str) or not ACCOUNT_ID.fullmatch(account_id):
            raise ApiError(status_code=401, code="auth_login_required",
                           message="Sign in to read license compatibility.", reason="login_required")
        query = request.query_params
        if set(query) - {"target_license"} or len(query.multi_items()) != len(query):
            raise ApiError(status_code=400, code="license_compatibility_query_invalid",
                           message="Use one value for each supported query parameter.", reason="query_invalid")
        response.headers["Cache-Control"] = "private, no-store"
        return service.license_compatibility(scan_id, target_license=target_license)

    @router.get("/scans/{scan_id}/risks", response_model=RisksResponse, responses=_ERROR_RESPONSES)
    def get_risks(
        scan_id: str,
        service: Annotated[ScanApiService, Depends(_service)],
        outcome: Annotated[FindingOutcome | None, Query()] = None,
        severity: Annotated[Severity | None, Query()] = None,
        resource_kind: Annotated[Literal["component", "ai_asset"] | None, Query()] = None,
    ) -> RisksResponse:
        return service.risks(
            scan_id,
            RiskFilters(outcome=outcome, severity=severity, resource_kind=resource_kind),
        )

    @router.get(
        "/scans/{scan_id}/evidence/{evidence_id}",
        response_model=Evidence,
        responses=_ERROR_RESPONSES,
    )
    def get_evidence(
        scan_id: str,
        evidence_id: str,
        service: Annotated[ScanApiService, Depends(_service)],
    ) -> Evidence:
        return service.evidence(scan_id, evidence_id)

    @router.get("/scans/{scan_id}/report", response_model=ReportLink, responses=_ERROR_RESPONSES)
    def get_report(
        scan_id: str,
        service: Annotated[ScanApiService, Depends(_service)],
        report_format: Annotated[ReportFormat, Query(alias="format")],
        download: Annotated[bool, Query()] = False,
    ) -> ReportLink | Response:
        if download:
            stored = service.download_report(scan_id, report_format)
            digest = b64encode(bytes.fromhex(stored.link.content_hash.value)).decode("ascii")
            return Response(
                content=stored.content,
                media_type=stored.media_type,
                headers={
                    "Cache-Control": "private, no-store",
                    "Content-Disposition": f'attachment; filename="{stored.filename}"',
                    "Content-Digest": f"sha-256=:{digest}:",
                    "Content-Security-Policy": "sandbox allow-downloads; default-src 'none'; base-uri 'none'; form-action 'none'",
                    "ETag": f'"sha256:{stored.link.content_hash.value}"',
                    "X-Content-Type-Options": "nosniff",
                },
            )
        return service.report(scan_id, report_format)

    return router


class _PersistentCapacity:
    """Single-process admission watermark, not a filesystem hard quota.

    The request lock bridges upload parsing and durable record creation. After
    202, queued/running rows retain their headroom, including after restart.
    """

    def __init__(self, root: Path, registry: SQLiteScanRunRegistry, *,
                 limit_bytes: int = 2 * 1024**3, reserve_bytes: int = 256 * 1024**2,
                 free_floor_bytes: int = 512 * 1024**2) -> None:
        if any(type(v) is not int or v <= 0 for v in (limit_bytes, reserve_bytes, free_floor_bytes)):
            raise ValueError("invalid persistent capacity budget")
        if reserve_bytes > limit_bytes:
            raise ValueError("persistent capacity reserve exceeds budget")
        self.root, self.registry = root, registry
        self.limit_bytes, self.reserve_bytes, self.free_floor_bytes = limit_bytes, reserve_bytes, free_floor_bytes
        self.lock = threading.Lock()

    def check(self) -> None:
        root_info = self.root.lstat()
        if not stat.S_ISDIR(root_info.st_mode) or root_info.st_uid != os.geteuid() or root_info.st_mode & 0o077:
            raise OSError("invalid capacity root")
        pending = [self.root]
        seen: set[tuple[int, int]] = set()
        used = 0
        entries = 0
        while pending:
            directory = pending.pop()
            for path in directory.iterdir():
                info = path.lstat()
                # Only the separate Compose workspace mount is excluded.
                # A same-filesystem local workspace consumes persistent space.
                if path == self.root / "workspaces" and stat.S_ISDIR(info.st_mode) and info.st_dev != root_info.st_dev:
                    continue
                entries += 1
                if entries > 100_000:
                    raise OSError("capacity inventory limit")
                if stat.S_ISDIR(info.st_mode):
                    if info.st_dev != root_info.st_dev:
                        raise OSError("unexpected capacity mount")
                    pending.append(path)
                elif stat.S_ISREG(info.st_mode):
                    identity = (info.st_dev, info.st_ino)
                    if identity not in seen:
                        used += max(info.st_size, info.st_blocks * 512)
                        seen.add(identity)
                else:
                    raise OSError("unexpected capacity entry")
        reservation = (self.registry.active_count() + 1) * self.reserve_bytes
        fs = os.statvfs(self.root)
        if used + reservation > self.limit_bytes or fs.f_bavail * fs.f_frsize < self.free_floor_bytes + reservation:
            raise ApiError(status_code=503, code="scan_capacity_unavailable",
                           message="持久存储容量不足，已保留历史报告。请由负责人检查存储后再提交扫描。",
                           reason="persistent_capacity_exceeded")


def create_app(
    registry: SQLiteScanRunRegistry,
    *,
    zip_runtime: ZipScanRuntime | None = None,
    git_runtime: GitScanRuntime | None = None,
    report_store: ReportArtifactStore | None = None,
    close_registry: bool = False,
    zip_dispatcher: ZipDispatcher | None = None,
    persistent_capacity: _PersistentCapacity | None = None,
    assessment_service=None,
    remediation_service=None,
    report_v2_service=None,
    notice_draft_service=None,
    p2_service=None,
    profile_service=None,
    profile_routes_enabled=True,
    progress_event_store=None,
    assistant_service=None,
    root_license_reader=None,
    policy_service=None,
    compliance_root_license_reader=None,
) -> FastAPI:
    if zip_dispatcher is not None:
        # Durable lifecycle ownership is deliberately all-or-nothing.  An
        # injected dispatcher must use exactly this registry and runtime store,
        # and this lifespan must close the registry before it can release the
        # flock.  That prevents a caller from accidentally pairing a lock for
        # one data root with a worker using another.
        if (
            not close_registry
            or zip_runtime is None
            or zip_runtime._registry is not registry
            or type(zip_runtime._dispatch_store) is not ZipDispatchStore
            or not zip_dispatcher.is_bound_to(
                registry,
                zip_runtime._dispatch_store,
                ai_provider=zip_runtime._ai_provider,
                ai_enabled=zip_runtime._ai_enabled,
                ai_timeout_seconds=zip_runtime._ai_timeout_seconds,
                external_scanners=zip_runtime._external_scanners,
            )
        ):
            raise ValueError("zip dispatcher must own the matching ZIP runtime and registry lifecycle")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        dispatcher_started = False
        try:
            if zip_dispatcher is not None:
                zip_dispatcher.start()
                dispatcher_started = True
            yield
        finally:
            if dispatcher_started:
                zip_dispatcher.stop_and_join()
            official = getattr(p2_service, 'official_sources', None)
            if official is not None:
                await run_in_threadpool(official.close)
            if close_registry:
                registry.close()
            if zip_dispatcher is not None and zip_dispatcher.has_lifecycle_lock:
                zip_dispatcher.release_lifecycle_lock()

    app = FastAPI(title="OpenGuard API", version=APPLICATION_VERSION, lifespan=lifespan)
    app.state.scan_api_service = ScanApiService(
        registry, report_store=report_store, root_license_reader=root_license_reader,
    )
    if progress_event_store is not None:
        from app.progress_events import ProgressEventView
        @app.get('/api/v1/scans/{scan_id}/progress-events', response_model=ProgressEventView)
        def read_progress_events(scan_id: str):
            state = app.state.scan_api_service.status(scan_id)
            view = progress_event_store.read(scan_id, state.status.value if hasattr(state.status, 'value') else state.status)
            run = registry.get(scan_id).run
            return view.model_copy(update={'source': run.project.source, 'project_name': run.project.name})

    app.state.policy_service = policy_service
    app.state.zip_scan_runtime = zip_runtime
    app.state.git_scan_runtime = git_runtime
    app.state.zip_dispatcher = zip_dispatcher
    app.state.assessment_service = assessment_service
    app.state.remediation_service = remediation_service
    app.state.report_v2_service = report_v2_service
    app.state.notice_draft_service = notice_draft_service
    app.state.p2_service = p2_service
    app.state.assistant_service = assistant_service
    from app.p1.profile import ProfileService
    app.state.profile_service = profile_service or ProfileService(registry)
    app.state.history_cursor_key = secrets.token_bytes(32)
    app.state.p1_graph_max_nodes = _P1_GRAPH_MAX_NODES
    app.state.p1_graph_max_edges = _P1_GRAPH_MAX_EDGES

    @app.middleware("http")
    async def v4_write_boundary(request: Request, call_next):
        path = request.url.path
        segments = path.strip("/").split("/")
        task_path = (len(segments) == 8 and segments[:3] == ["api", "v1", "scans"]
                     and segments[4] == "assessments" and segments[6] == "remediation-tasks")
        task_write = task_path and (request.method == "PATCH" or (request.method == "POST" and segments[7] == "derive"))
        existing_write = assessment_service is not None and request.method in {"POST", "DELETE"} and ("/assessments" in path or path.endswith("/chat"))
        report_write = (
            request.method == "POST" and len(segments) == 7
            and segments[:3] == ["api", "v1", "scans"]
            and segments[4] == "assessments" and segments[6] == "report-v2"
        )
        profile_write = (profile_routes_enabled and request.method == 'POST' and len(segments) == 6
                         and segments[:3] == ['api', 'v1', 'scans'] and segments[4:] == ['resource-profiles', 'refresh'])
        notice_write = (request.method == 'POST' and len(segments) == 7
                        and segments[:3] == ['api', 'v1', 'scans']
                        and segments[4] == 'assessments' and segments[6] == 'notice-drafts')
        p2_write = (request.method == 'POST' and len(segments) == 8 and segments[:3] == ['api', 'v1', 'scans']
                    and segments[4] == 'assessments' and segments[6] == 'p2') or (
                    request.method == 'POST' and len(segments) == 9 and segments[:3] == ['api', 'v1', 'scans']
                    and segments[4] == 'assessments' and segments[6:8] == ['p2', 'official-sources']
                    and segments[8] in {'adopt', 'fetch', 'analyze'})
        policy_write = policy_service is not None and request.method == "POST" and is_policy_write_path(path)
        expression_write = request.method == "POST" and path == EXPRESSION_EVALUATION_PATH
        ai_resolve = request.method == "POST" and path == AI_LICENSE_RESOLVE_PATH
        if task_write or report_write or existing_write or profile_write or notice_write or p2_write or policy_write or expression_write or ai_resolve:
            from urllib.parse import urlsplit
            configured = os.environ.get("OPENGUARD_WEB_ORIGINS", "http://127.0.0.1:8080,http://localhost:8080")
            allowed = configured.split(",")
            origin = request.headers.get("origin")
            if any(urlsplit(x).hostname not in {"127.0.0.1", "localhost", "::1"} or urlsplit(x).scheme != "http" for x in allowed):
                return _error_response(request, ApiError(status_code=503,code="origin_configuration_invalid",message="本地来源配置不可用。",reason="origin_configuration_invalid"))
            if (expression_write or ai_resolve) and any(len(request.headers.getlist(key)) > 1
                                        for key in ("origin", "sec-fetch-site", "content-type", "content-length")):
                return _error_response(request, ApiError(status_code=400, code="invalid_argument",
                                       message="Ambiguous request headers.", reason="request_invalid"))
            if ((policy_write or expression_write or ai_resolve) and origin is None) or (origin is not None and origin not in allowed) or request.headers.get("sec-fetch-site", "").lower() == "cross-site":
                return _error_response(request, ApiError(status_code=403,code="origin_rejected",message="仅允许本地产品页面提交此操作。",reason="origin_rejected"))
            if request.method in {"POST", "PATCH"}:
                if request.headers.get("content-type", "").split(";")[0] != "application/json":
                    if task_write or report_write or profile_write or notice_write:
                        return _error_response(request, ApiError(status_code=400,code="invalid_argument",message="请求必须为JSON。",reason="request_invalid"))
                    return _error_response(request, ApiError(status_code=422,code="request_invalid",message="请求必须为JSON。",reason="request_invalid"))
                chunks=[]; size=0
                limit = 98304 if p2_write and segments[7] == 'materials' else 16384
                if policy_write and path == "/api/v1/policies":
                    limit = 262144
                if expression_write:
                    from app.api.rules_workbench import EXPRESSION_BODY_LIMIT
                    limit = EXPRESSION_BODY_LIMIT
                if ai_resolve:
                    from app.api.ai_compliance import AI_RESOLVE_BODY_LIMIT
                    limit = AI_RESOLVE_BODY_LIMIT
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > limit:
                        return _error_response(request, ApiError(status_code=413,code="request_too_large",message="问题内容超过请求容量。",reason="request_too_large"))
                    chunks.append(chunk)
                request._body = b"".join(chunks)
                if expression_write or ai_resolve:
                    from app.p1.report_v2_integrity import strict_json
                    try:
                        if not isinstance(strict_json(request._body), dict):
                            raise ValueError
                    except (ValueError, RecursionError):
                        code = "ai_license_request_invalid" if ai_resolve else "expression_request_invalid"
                        message = "请核对 AI 许可试算请求。" if ai_resolve else "Invalid expression request."
                        return _error_response(request, ApiError(status_code=422, code=code, message=message,
                                               reason="request_invalid"))
                if policy_write:
                    from app.api.policy import validate_write
                    try:
                        validate_write(path, request._body, limit)
                    except (ValueError, TypeError):
                        return _error_response(request, ApiError(status_code=422, code="policy_request_invalid",
                                               message="Invalid governance request.", reason="policy_request_invalid"))
                if p2_write:
                    from app.p2.contract import strict_json, P2Error
                    from app.api.p2 import error_response
                    try:
                        strict_json(request._body)
                    except (ValueError, UnicodeError):
                        return error_response(request, P2Error('p2_json_invalid', 422))
        return await call_next(request)

    @app.middleware("http")
    async def limit_zip_request_body(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if request.method == "POST" and request.url.path == "/api/v1/scans" and media_type == "multipart/form-data":
            content_length = request.headers.get("content-length")
            if content_length is not None:
                try:
                    declared = int(content_length)
                except ValueError:
                    return _error_response(
                        request,
                        ApiError(
                            status_code=422,
                            code="invalid_archive",
                            message="ZIP upload is invalid.",
                            reason="request_invalid",
                        ),
                    )
                if declared < 0 or declared > MULTIPART_REQUEST_MAX_BYTES:
                    return _error_response(
                        request,
                        ApiError(
                            status_code=413,
                            code="archive_limit_exceeded",
                            message="ZIP upload exceeds the configured limit.",
                            reason="archive_upload_size_limit",
                        ),
                    )
            received = 0
            original_receive = request._receive

            async def receive() -> dict[str, object]:
                nonlocal received
                message = await original_receive()
                body = message.get("body", b"")
                if type(body) is not bytes:
                    raise RequestBodyTooLarge
                received += len(body)
                if received > MULTIPART_REQUEST_MAX_BYTES:
                    raise RequestBodyTooLarge
                return message

            request._receive = receive
        return await call_next(request)

    @app.middleware("http")
    async def persistent_capacity_admission(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if persistent_capacity is None or request.method != "POST" or request.url.path.rstrip("/") != "/api/v1/scans":
            return await call_next(request)
        if not persistent_capacity.lock.acquire(blocking=False):
            return _error_response(request, ApiError(status_code=503, code="scan_capacity_unavailable",
                message="扫描提交正在受理，请稍后重试。", reason="persistent_capacity_busy"))
        try:
            try:
                await run_in_threadpool(persistent_capacity.check)
            except ApiError as error:
                return _error_response(request, error)
            except Exception:
                return _error_response(request, ApiError(status_code=503, code="scan_capacity_unavailable",
                    message="无法核实持久存储容量，已暂停新扫描；历史报告保留。", reason="persistent_capacity_unavailable"))
            return await call_next(request)
        finally:
            persistent_capacity.lock.release()

    from app.api.compliance_diff import API_PATH as compliance_diff_path, router as compliance_diff_router
    from app.api.sbom import API_PATH as sbom_path, router as sbom_router
    from app.api.ai_compliance import AI_CATALOG_PATH, AI_COMPLIANCE_PATH, router as ai_compliance_router
    from app.api.source_container_compliance import (
        CONTAINER_COMPLIANCE_PATH,
        CONTAINER_RULES_PATH,
        SOURCE_HEADERS_PATH,
        router as source_container_router,
    )
    from app.api.bundle_portfolio import (
        DISTRIBUTION_BUNDLE_PATH,
        PORTFOLIO_EXPORT_PATH,
        PORTFOLIO_OVERVIEW_PATH,
        PORTFOLIO_TRENDS_PATH, PORTFOLIO_WAIVERS_PATH, PORTFOLIO_TASKS_PATH,
        router as bundle_portfolio_router,
    )
    from app.api.sarif import API_PATH as sarif_path, router as sarif_router
    from app.api.report_v2 import INDEX_PATH as report_v2_index_path
    from app.api.rules_workbench import CATALOG_PATH as rules_path, router as rules_router
    from app.api.benchmarks_workbench import PATH as benchmarks_path, router as benchmarks_router

    @app.middleware("http")
    async def add_request_id(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        request.state.request_id = f"req_{uuid4()}"
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        if request.method == "GET" and getattr(request.scope.get("route"), "path", None) in {
            compliance_diff_path, sbom_path, sarif_path, AI_COMPLIANCE_PATH, SOURCE_HEADERS_PATH,
            CONTAINER_COMPLIANCE_PATH, DISTRIBUTION_BUNDLE_PATH, PORTFOLIO_OVERVIEW_PATH, PORTFOLIO_EXPORT_PATH,
            PORTFOLIO_TRENDS_PATH, PORTFOLIO_WAIVERS_PATH, PORTFOLIO_TASKS_PATH,
        }:
            response.headers["Cache-Control"] = "private, no-store"
        elif (request.url.path.startswith(("/api/v1/policies", "/api/v1/waivers"))
                or request.url.path in {"/api/v1/policy-audit-events", report_v2_index_path, rules_path,
                                        EXPRESSION_EVALUATION_PATH, benchmarks_path, AI_LICENSE_RESOLVE_PATH,
                                        AI_CATALOG_PATH, CONTAINER_RULES_PATH}
                or request.url.path.endswith("/policy-evaluation")):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ApiError)
    async def handle_api_error(request: Request, error: ApiError) -> JSONResponse:
        return _error_response(request, error)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, _: RequestValidationError) -> JSONResponse:
        route = request.scope.get("route")
        if request.url.path == AI_LICENSE_RESOLVE_PATH:
            return _error_response(request, ApiError(status_code=422, code="ai_license_request_invalid",
                                   message="请核对 AI 许可标识和用途字段。", reason="request_invalid"))
        if request.url.path == EXPRESSION_EVALUATION_PATH:
            return _error_response(request, ApiError(status_code=422, code="expression_request_invalid",
                                   message="Invalid expression request.", reason="request_invalid"))
        if '/p2/' in (getattr(route, 'path', '') or ''):
            from app.api.p2 import error_response
            from app.p2.contract import P2Error
            return error_response(request, P2Error('p2_request_invalid', 422))
        if (request.method, getattr(route, "path", None)) == ("POST", "/api/v1/scans/{scan_id}/resource-profiles/refresh"):
            return _error_response(request, ApiError(
                status_code=400, code="invalid_argument",
                message="Profile刷新请求参数无效。", reason="request_invalid",
            ))
        if (request.method, getattr(route, "path", None)) in {
            ("POST", "/api/v1/scans/{scan_id}/assessments/{assessment_id}/notice-drafts"),
            ("GET", "/api/v1/scans/{scan_id}/assessments/{assessment_id}/notice-drafts/{draft_id}"),
            ("POST", "/api/v1/scans/{scan_id}/assessments/{assessment_id}/report-v2"),
            ("GET", "/api/v1/scans/{scan_id}/assessments/{assessment_id}/report-v2/{snapshot_id}"),
        }:
            return _error_response(request, ApiError(
                status_code=400, code="invalid_argument",
                message="报告请求参数无效。", reason="request_invalid",
            ))
        if (request.method, getattr(route, "path", None)) in {
            ("POST", "/api/v1/scans/{scan_id}/assessments/{assessment_id}/remediation-tasks/derive"),
            ("PATCH", "/api/v1/scans/{scan_id}/assessments/{assessment_id}/remediation-tasks/{task_id}"),
        }:
            return _error_response(request, ApiError(
                status_code=400, code="invalid_argument",
                message="Remediation task parameters are invalid.", reason="request_invalid",
            ))
        if request.method == "GET" and getattr(route, "path", None) == sbom_path:
            return _error_response(request, ApiError(
                status_code=400, code="invalid_argument",
                message="SBOM query parameters are invalid.", reason="request_invalid",
            ))
        if request.method == "GET" and getattr(route, "path", None) in {
            "/api/v1/scans/{target_scan_id}/diff", compliance_diff_path,
        }:
            return _error_response(request, ApiError(
                status_code=400, code="invalid_argument",
                message="Diff parameters are invalid.", reason="request_invalid",
            ))
        return _error_response(
            request,
            ApiError(
                status_code=422,
                code="invalid_source",
                message="Request parameters are invalid.",
                reason="request_invalid",
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
        if error.status_code == 404:
            message = "The requested route was not found."
            reason = "route_not_found"
        elif error.status_code == 405:
            message = "The request method is not allowed."
            reason = "method_not_allowed"
        else:
            message = "The request could not be completed."
            reason = "http_error"
        return _error_response(
            request,
            ApiError(
                status_code=error.status_code,
                code="invalid_source",
                message=message,
                reason=reason,
            ),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, _: Exception) -> JSONResponse:
        return _error_response(
            request,
            ApiError(
                status_code=500,
                code="internal_error",
                message="The request could not be completed.",
                reason="unexpected_failure",
            ),
        )

    if policy_service is not None:
        from app.api.policy import router as policy_router, storage_error
        from app.policy.store import PolicyStoreError

        @app.exception_handler(PolicyStoreError)
        async def handle_policy_error(request, error):
            return _error_response(request, storage_error(error))

        app.include_router(policy_router(policy_service))
    app.include_router(compliance_diff_router(compliance_root_license_reader))
    app.include_router(sbom_router())
    app.include_router(ai_compliance_router())
    app.include_router(source_container_router(compliance_root_license_reader))
    app.include_router(bundle_portfolio_router(compliance_root_license_reader))
    app.include_router(sarif_router(compliance_root_license_reader))
    app.include_router(rules_router())
    app.include_router(benchmarks_router())
    app.include_router(_router())
    from app.api.p2 import router as p2_router
    app.include_router(p2_router())
    from app.api.assistant import router as assistant_router
    app.include_router(assistant_router())
    from app.api.evaluation_export import router as evaluation_export_router
    app.include_router(evaluation_export_router())
    from app.api.report_v2 import index_router, router as report_v2_router
    app.include_router(report_v2_router())
    app.include_router(index_router())
    from app.api.notice_draft import router as notice_draft_router
    app.include_router(notice_draft_router())
    if profile_routes_enabled:
        from app.api.profile import router as profile_router
        app.include_router(profile_router())
    if assessment_service is not None:
        from app.api.assessment import router as assessment_router
        app.include_router(assessment_router())
    return app


def report_v2_v11_writes_from_environment() -> bool:
    """Read the process setting when composing the app or its tenant factory."""
    setting = os.environ.get(_REPORT_V2_V11_WRITES_ENV, "0")
    if setting not in {"0", "1"}:
        logging.getLogger(__name__).warning("%s is invalid; new Report V2 1.1 writes are disabled",
                                           _REPORT_V2_V11_WRITES_ENV)
    return setting == "1"


def report_v2_v12_writes_from_environment() -> bool:
    setting = os.environ.get(_REPORT_V2_V12_WRITES_ENV, "0")
    if setting not in {"0", "1"}:
        raise RuntimeError("invalid OPENGUARD_ENABLE_REPORT_V2_1_2_WRITES")
    return setting == "1"


def create_default_app(
    *,
    git_ingestion_factory=None,
    data_dir: Path | None = None,
    report_v2_v11_writes: bool | None = None,
    report_v2_v12_writes: bool | None = None,
    report_v2_lazy: bool = False,
) -> FastAPI:
    # Internal composition only; HTTP requests cannot supply a snapshot or factory.
    if git_ingestion_factory is not None and not callable(git_ingestion_factory):
        raise ValueError("invalid Git ingestion factory")
    if report_v2_v11_writes is None:
        report_v2_v11_writes = report_v2_v11_writes_from_environment()
    elif type(report_v2_v11_writes) is not bool:
        raise ValueError("invalid Report V2 write configuration")
    if report_v2_v12_writes is None:
        report_v2_v12_writes = report_v2_v12_writes_from_environment()
    elif type(report_v2_v12_writes) is not bool:
        raise ValueError("invalid Report V2 write configuration")
    v4_ai_plan = os.environ.get("OPENGUARD_P2_AI_V4_PLAN", "0")
    if v4_ai_plan not in {"0", "1"}:
        raise RuntimeError("invalid OPENGUARD_P2_AI_V4_PLAN")
    profile_metadata_enabled = os.environ.get("OPENGUARD_ENABLE_PROFILE_METADATA", "0")
    if profile_metadata_enabled not in {"0", "1"}:
        raise RuntimeError("invalid OPENGUARD_ENABLE_PROFILE_METADATA")
    external_scanners = os.environ.get("OPENGUARD_ENABLE_EXTERNAL_SCANNERS", "0")
    if external_scanners not in {"0", "1"}:
        raise RuntimeError("invalid OPENGUARD_ENABLE_EXTERNAL_SCANNERS")
    durable_zip_enabled = os.environ.get("OPENGUARD_ENABLE_DURABLE_ZIP", "0")
    if durable_zip_enabled not in {"0", "1"}:
        raise RuntimeError("invalid OPENGUARD_ENABLE_DURABLE_ZIP")
    # Internal composition only. The local account gateway supplies a distinct
    # private root per account; requests never change process-wide environment.
    configured = str(data_dir) if data_dir is not None else os.environ.get("OPENGUARD_DATA_DIR", "data")
    if not configured or "\x00" in configured:
        raise RuntimeError("invalid OPENGUARD_DATA_DIR")
    from app.policy.store import PolicyStore
    policy_store = PolicyStore(Path(configured) / "policy.db")
    if any(parent.is_symlink() for parent in policy_store.path.parents):
        raise RuntimeError("OpenGuard policy store requires an unlinked directory")
    data_dir = policy_store.path.parent.resolve()
    try:
        data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = data_dir.lstat()
    except OSError as error:
        raise RuntimeError("OpenGuard data directory is unavailable") from error
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise RuntimeError("OpenGuard data directory must be private")
    upload_root = data_dir / "uploads"
    workspace_root = data_dir / "workspaces"
    report_root = data_dir / "reports"
    dispatch_root = data_dir / "dispatch"
    roots = (upload_root, workspace_root, report_root)
    if durable_zip_enabled == "1":
        roots = (*roots, dispatch_root)
    for root in roots:
        try:
            root.mkdir(mode=0o700, exist_ok=True)
            info = root.lstat()
        except OSError as error:
            raise RuntimeError("OpenGuard runtime directory is unavailable") from error
        if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise RuntimeError("OpenGuard runtime directory must be private")
    ai_enabled = os.environ.get("OPENGUARD_ENABLE_AI", "0")
    if ai_enabled not in {"0", "1"}:
        raise RuntimeError("invalid OPENGUARD_ENABLE_AI")
    registry = SQLiteScanRunRegistry(data_dir / "scans.db")
    progress_enabled = os.environ.get('OPENGUARD_ENABLE_PROGRESS_EVENTS', '0')
    if progress_enabled not in {'0','1'}:
        raise RuntimeError('invalid OPENGUARD_ENABLE_PROGRESS_EVENTS')
    progress_event_store = None
    if progress_enabled == '1':
        from app.progress_events import ProgressEventStore
        progress_event_store = ProgressEventStore(data_dir / 'progress_events.db')
        progress_event_store.initialize()
        registry.progress_observer = progress_event_store.write

    report_store = ReportArtifactStore(report_root)
    docker_ollama = os.environ.get("OPENGUARD_OLLAMA_DOCKER_HOST", "0")
    if docker_ollama not in {"0", "1"}:
        raise RuntimeError("invalid OPENGUARD_OLLAMA_DOCKER_HOST")
    ai_provider = (
        OllamaProvider("http://host.docker.internal:11434", docker_host=True)
        if docker_ollama == "1" else OllamaProvider()
    ) if ai_enabled == "1" else None
    dispatch_store = (
        ZipDispatchStore(dispatch_root, upload_root, recovery_mode=True)
        if durable_zip_enabled == "1"
        else None
    )
    v4_enabled = os.environ.get("OPENGUARD_ENABLE_ASSESSMENTS", "0")
    if v4_enabled not in {"0", "1"}:
        raise RuntimeError("invalid OPENGUARD_ENABLE_ASSESSMENTS")
    assessment_service = None
    remediation_service = None
    policy_store.initialize()
    report_v2_service = None
    notice_draft_service = None
    notice_lifecycle = None
    root_license_reader = report_root_license_reader = None
    if v4_enabled == "1":
        from app.assessment.service import AssessmentService
        from app.assessment.store import AssessmentStore
        from app.p1.remediation import RemediationService
        from app.p1.remediation_store import RemediationTaskStore
        from app.p1.report_v2 import ReportV2Service
        from app.p1.report_v2_store import ReportV2Store
        from app.p1.report_v2_graph import ReportGraphReader
        from app.p1.notice_source_store import NoticeSourceStore, BoundNoticeSourceReader, StagedRootLicenseReader
        from app.p1.notice_source_lifecycle import NoticeSourceLifecycle
        from app.p1.notice_draft_store import NoticeDraftStore
        from app.p1.notice_draft import NoticeDraftService
        from app.p1.report_v2_notice import ReportNoticeReader

        assessment_store = AssessmentStore(data_dir / "assessment.db")
        assessment_service = AssessmentService(registry, assessment_store, ai_provider)
        assessment_service.initialize()
        # Initialize all opted-in sidecars before making runtime capabilities.
        # Any failure still rejects startup, without repairing/deleting sidecars.
        remediation_store = RemediationTaskStore(data_dir / "remediation.db")
        remediation_store.initialize()
        report_v2_store = ReportV2Store(data_dir / "report_v2.db")
        if not report_v2_lazy:
            report_v2_store.initialize()
        notice_source_store = NoticeSourceStore(data_dir / "notice_source.db")
        notice_source_store.initialize()
        from app.scanners.monorepo_discovery import root_license_directories, scoped_root_paths

        staged_root_reader = StagedRootLicenseReader(notice_source_store)
        def root_license_reader(run, *, require_stage=False):
            return staged_root_reader.read_root_license_files(
                run.id,
                expected_input_digest=run.provenance.input_digest.value,
                expected_inventory_digest=run.provenance.inventory_digest.value if run.provenance.inventory_digest else None,
                require_stage=require_stage,
                directories=root_license_directories(scoped_root_paths(run)),
            )

        def report_root_license_reader(run):
            return root_license_reader(run, require_stage=run.project.source_type.value == "zip")

        notice_draft_store = NoticeDraftStore(data_dir / "notice_draft.db")
        notice_draft_store.initialize()
        notice_lifecycle = NoticeSourceLifecycle(registry, assessment_store, notice_source_store)
        assessment_service.assessment_saved_observer = notice_lifecycle.on_assessment_saved
        notice_draft_service = NoticeDraftService(
            registry, assessment_store, notice_draft_store,
            bound_source_reader=BoundNoticeSourceReader(notice_source_store),
        )
        remediation_service = RemediationService(registry, assessment_store, remediation_store)
        report_v2_service = ReportV2Service(
            registry, assessment_store, remediation_store, report_v2_store,
            notice_reader=ReportNoticeReader(notice_draft_store),
            graph_reader=ReportGraphReader(max_nodes=_P1_GRAPH_MAX_NODES, max_edges=_P1_GRAPH_MAX_EDGES),
            enable_v11_writes=report_v2_v11_writes,
            enable_v12_writes=report_v2_v12_writes,
            root_license_reader=report_root_license_reader,
            policy_store=policy_store,
            initialize_on_first_write=report_v2_lazy,
        )
        # Startup/GET do not collect, stage or bind. Only future actual work does.
        registry.assessment_observer = assessment_service.on_terminal
    scan_ai_enabled = ai_enabled == "1" and v4_enabled != "1"
    runtime = ZipScanRuntime(
        registry,
        upload_root=upload_root,
        workspace_root=workspace_root,
        report_publisher=PipelineReportPublisher(report_store),
        ai_provider=ai_provider,
        ai_enabled=scan_ai_enabled,
        ai_timeout_seconds=30.0,
        dispatch_store=dispatch_store,
        external_scanners=external_scanners == "1",
        notice_lifecycle=notice_lifecycle,
    )
    git_enabled = os.environ.get("OPENGUARD_ENABLE_PUBLIC_GIT", "0")
    if git_enabled not in {"0", "1"}:
        raise RuntimeError("invalid OPENGUARD_ENABLE_PUBLIC_GIT")
    git_runtime = (
        GitScanRuntime(
            registry,
            workspace_root=workspace_root,
            ingestion_factory=git_ingestion_factory,
            report_publisher=PipelineReportPublisher(report_store),
            ai_provider=ai_provider,
            ai_enabled=scan_ai_enabled,
            ai_timeout_seconds=30.0,
            external_scanners=external_scanners == "1",
            notice_lifecycle=notice_lifecycle,
        )
        if git_enabled == "1"
        else None
    )
    dispatcher = (
        ZipDispatcher(
            registry,
            dispatch_store,
            data_dir=data_dir,
            workspace_root=workspace_root,
            report_publisher=PipelineReportPublisher(report_store),
            ai_provider=ai_provider,
            ai_enabled=scan_ai_enabled,
            ai_timeout_seconds=30.0,
            external_scanners=external_scanners == "1",
            notice_lifecycle=notice_lifecycle,
        )
        if dispatch_store is not None
        else None
    )
    profile_service = None
    p2_service = None
    p2_enabled = os.environ.get('OPENGUARD_ENABLE_P2', '0')
    p2_readonly = os.environ.get('OPENGUARD_P2_READONLY', '1')
    p2_scope = os.environ.get('OPENGUARD_P2_DATA_SCOPE', 'OWNER')
    if p2_enabled not in {'0', '1'} or p2_readonly not in {'0', '1'} or p2_scope not in {'OWNER', 'TEST_ONLY'}:
        raise RuntimeError('invalid P2 configuration')
    if p2_enabled == '1':
        if assessment_service is None:
            raise RuntimeError('P2 requires OPENGUARD_ENABLE_ASSESSMENTS=1')
        from app.p2.store import P2Store
        from app.p2.service import P2Service
        p2_store = P2Store(data_dir / 'p2.db')
        p2_store.initialize()
        p2_service = P2Service(registry, assessment_service.store, p2_store,
                               readonly=p2_readonly == '1', data_scope=p2_scope,
                               public_source_root=os.environ.get('OPENGUARD_P2_PUBLIC_SOURCE_ROOT'),
                               public_source_profile_sha256=os.environ.get('OPENGUARD_P2_PUBLIC_SOURCE_PROFILE_SHA256'),
                               automatic_source_root=os.environ.get('OPENGUARD_P2_AUTOMATIC_SOURCE_ROOT'),
                               automatic_source_profile_sha256=os.environ.get('OPENGUARD_P2_AUTOMATIC_SOURCE_PROFILE_SHA256'))
        p2_ai_enabled = os.environ.get('OPENGUARD_ENABLE_P2_AI', '0')
        if p2_ai_enabled not in {'0', '1'}:
            raise RuntimeError('invalid independent P2 AI configuration')
        if p2_ai_enabled == '1':
            if os.environ.get('OPENGUARD_ENABLE_AI', '0') != '0':
                raise RuntimeError('Independent P2 AI requires legacy scan AI disabled')
            from app.p2.ai_analysis import configured_service
            intent_ceiling = os.environ.get('OPENGUARD_P2_AI_INTENT_CEILING')
            usage_mode = os.environ.get('OPENGUARD_P2_AI_USAGE_MODE', 'bounded')
            if usage_mode not in {'bounded', 'continuous'}:
                raise RuntimeError('invalid P2 AI usage mode')
            usage_options = {'continuous': True} if usage_mode == 'continuous' else {}
            input_scope = os.environ.get('OPENGUARD_P2_AI_INPUT_SCOPE', 'fixed_public_sample')
            if input_scope not in {'fixed_public_sample', 'bound_materials'}:
                raise RuntimeError('invalid P2 AI input scope')
            if input_scope == 'bound_materials':
                usage_options['public_sample_only'] = False
            p2_service.ai_analysis = configured_service(p2_service, os.environ.get('OPENGUARD_P2_AI_BUDGET_PATH'),
                max_generations=int(os.environ.get('OPENGUARD_P2_AI_MAX_GENERATIONS', '20')),
                intent_ceiling=None if intent_ceiling is None else int(intent_ceiling),
                v4_plan_enabled=v4_ai_plan == '1', **usage_options)
    from app.api.official_runtime import configure_official_sources
    configure_official_sources(p2_service, assessment_service, registry, data_dir)
    if p2_service is not None:
        from app.p2.project_chat import configured_service as configure_project_chat
        p2_service.project_chat = configure_project_chat(p2_service, data_dir)
    if profile_metadata_enabled == "1":
        from app.p1.profile import ProfileService
        from app.p1.profile_store import MetadataStore
        from app.ingestion.metadata_egress import MetadataTransport
        from app.scanners.metadata_parser_router import ProviderMetadataParser

        # Independent opt-in observation sidecar, not Formal Assessment.
        # Fail closed on initialization; construction must not fetch metadata.
        metadata_store = MetadataStore(data_dir / "metadata.db")
        metadata_store.initialize()
        profile_service = ProfileService(
            registry, metadata_store,
            transport=MetadataTransport(enabled=True),
            parser=ProviderMetadataParser(),
        )
    from app.assistant.service import configured_service as configure_assistant
    assistant_service = configure_assistant(data_dir, p2_service)
    from app.policy.service import PolicyService
    return create_app(
        registry,
        policy_service=PolicyService(policy_store, root_license_reader=report_root_license_reader),
        zip_runtime=runtime,
        git_runtime=git_runtime,
        report_store=report_store,
        close_registry=True,
        zip_dispatcher=dispatcher,
        persistent_capacity=_PersistentCapacity(data_dir, registry),
        assessment_service=assessment_service,
        remediation_service=remediation_service,
        report_v2_service=report_v2_service,
        notice_draft_service=notice_draft_service,
        p2_service=p2_service,
        assistant_service=assistant_service,
        profile_service=profile_service,
        progress_event_store=progress_event_store,
        root_license_reader=root_license_reader,
        compliance_root_license_reader=report_root_license_reader,
    )


__all__ = ["create_app", "create_default_app", "report_v2_v11_writes_from_environment", "report_v2_v12_writes_from_environment"]
