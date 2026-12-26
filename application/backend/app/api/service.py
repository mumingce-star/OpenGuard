"""Application service for the minimal P0 FastAPI vertical slice."""

from __future__ import annotations

from app.scanners.monorepo_discovery import root_license_directories, safe_root_license_path, scoped_root_paths
from app.api.resource_roots import project_root_coverage
from app.scan_report_safety import public_workbench_text

import hashlib
from app.scan_mode import SINGLE_ROOT_PRODUCER, scan_mode
import hmac
import json
import platform
import sys
from base64 import b64decode, urlsafe_b64encode
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import unquote, urlsplit
from uuid import UUID, uuid4

from app.api.models import (
    FormattedResourceView, ResourcePage,
    GitScanCreateRequest,
    ResourceFilters,
    ResourcesResponse,
    ResourceView,
    RiskFilters,
    RisksResponse,
    ScanCreateAccepted,
    ScanRunStatusView,
    ZipScanCreateFields,
)
from app.domain.models import (
    CONTRACT_VERSION,
    ComponentType,
    Evidence,
    FindingOutcome,
    HashValue,
    Project,
    ReportFormat,
    ReportLink,
    RunEnvironment,
    RunProvenance,
    ScanRun,
    ScanStage,
    ScanStatus,
    ScanSummary,
    SourceType,
)
from app.assessment.engine import canonical_bytes, digest, facts_digest
from app.licenses.compatibility import (
    build_root_license_checks,
    evaluate_scan_compatibility,
    normalize_target_license,
)
from app.licenses.compatibility_models import LicenseCompatibilityResponse
from app.p1.dependency_evidence import DependencyEvidenceItem, DependencySource, project_dependency_evidence
from app.api.dependency_queries import (
    SOURCE_FORMATS, FormattedDependencyEvidenceItem, dependency_paths, formats_for,
    formatted_items, matches_query, search_query, validate_root_path,
)
from app.scanners.lock_graph import saved_lock_graph
from app.scanners.ecosystem_coordinates import component_family
from app.p1.models import P1Model, P1ScanRef
from app.p1.notice_source_store import NoticeSourceStoreError
from app.persistence import SQLiteScanRunRegistry, ScanRegistryError, StoredScanRun
from app.reporting import ReportArtifactStore, ReportStoreError, StoredReport
from app.ingestion.url_policy import parse_public_git_url
from app.security.errors import IngestionSecurityError


APPLICATION_VERSION = "0.1.0"
_RESULT_STATUSES = frozenset({ScanStatus.COMPLETED, ScanStatus.PARTIAL})


class ApiError(RuntimeError):
    """A stable public error without internal exception context."""

    def __init__(self, *, status_code: int, code: str, message: str, reason: str) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        self.reason = reason
        super().__init__(code)


def _fail(*, status_code: int, code: str, message: str, reason: str) -> None:
    raise ApiError(status_code=status_code, code=code, message=message, reason=reason) from None


class DependencyEvidencePage(P1Model):
    schema_version: Literal["openguard-dependency-evidence/1"] = "openguard-dependency-evidence/1"
    scan_ref: P1ScanRef
    source: DependencySource | None
    limit: int
    total: int
    returned: int
    next_cursor: str | None
    coverage: Literal["unknown"] = "unknown"
    incomplete: bool
    items: list[DependencyEvidenceItem]


class FormattedDependencyEvidencePage(DependencyEvidencePage):
    format: str | None
    q: str | None
    items: list[FormattedDependencyEvidenceItem]


def _dependency_cursor(key: bytes, query: str, snapshot: str, after: str) -> str:
    payload = canonical_bytes({"query": query, "snapshot": snapshot, "after": after})
    return urlsafe_b64encode(hmac.digest(key, payload, "sha256") + payload).decode("ascii").rstrip("=")


def _dependency_cursor_after(token: str, key: bytes, query: str, snapshot: str) -> str:
    try:
        signed = b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
        if urlsafe_b64encode(signed).decode("ascii").rstrip("=") != token:
            raise ValueError("noncanonical cursor")
        signature, payload = signed[:32], signed[32:]
        if not hmac.compare_digest(signature, hmac.digest(key, payload, "sha256")):
            raise ValueError("invalid signature")
        value = json.loads(payload)
        if (type(value) is not dict or set(value) != {"query", "snapshot", "after"}
                or value["query"] != query or not isinstance(value["after"], str)
                or not value["after"]):
            raise ValueError("invalid binding")
    except ValueError:
        _fail(status_code=400, code="dependency_evidence_cursor_invalid",
              message="The cursor does not match this dependency evidence query.", reason="cursor_invalid")
    if value["snapshot"] != snapshot:
        _fail(status_code=409, code="dependency_evidence_cursor_stale",
              message="The scan facts changed. Read the first page again.", reason="cursor_stale")
    return value["after"]


@dataclass(frozen=True)
class ZipScanCandidate:
    """A constructed ZIP request that has not yet touched the A3 registry."""

    run: ScanRun
    idempotency_fingerprint: str | None


def canonicalize_public_git_url(value: str) -> str:
    """Validate the frozen public-HTTPS Git source boundary without networking."""
    try:
        return parse_public_git_url(value).canonical
    except IngestionSecurityError as error:
        message = "Public repository URL is not allowed." if error.reason == "host_not_public" else "Public repository URL is invalid."
        _fail(status_code=422, code="invalid_source", message=message, reason=error.reason)
    raise AssertionError("unreachable")


def _project_name(source: str) -> str:
    name = unquote(urlsplit(source).path.rstrip("/").rsplit("/", 1)[-1])
    if name.endswith(".git"):
        name = name[:-4]
    if not name:
        _fail(status_code=422, code="invalid_source", message="Public repository URL is invalid.", reason="path_invalid")
    return name[:200]


class ScanApiService:
    def __init__(
        self,
        registry: SQLiteScanRunRegistry,
        *,
        report_store: ReportArtifactStore | None = None,
        root_license_reader: Callable[[ScanRun], Mapping[str, bytes]] | None = None,
        clock: Callable[[], datetime] | None = None,
        id_factory: Callable[[], UUID] | None = None,
    ) -> None:
        self._registry = registry
        self._report_store = report_store
        self._root_license_reader = root_license_reader
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._id_factory = id_factory or uuid4

    def create_git_scan(self, request: GitScanCreateRequest) -> ScanCreateAccepted:
        accepted, _ = self.create_git_scan_record(request)
        return accepted

    def create_git_scan_record(self, request: GitScanCreateRequest) -> tuple[ScanCreateAccepted, bool]:
        source = canonicalize_public_git_url(request.source)
        created_at = self._clock()
        source_digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
        fingerprint_payload = json.dumps(
            {"source": source, "source_type": "git", **({"single_root": True} if request.single_root else {}),
             **({"usage": request.usage.model_dump(mode="json", exclude={"declared_at"})} if request.usage else {})},
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        run = ScanRun(
            contract_version=CONTRACT_VERSION,
            id=f"scn_{self._id_factory()}",
            idempotency_key=request.idempotency_key,
            status=ScanStatus.QUEUED,
            stage=ScanStage.QUEUED,
            progress=0,
            project=Project(
                id=f"prj_{self._id_factory()}",
                name=_project_name(source),
                source_type=SourceType.GIT,
                source=source,
                usage=request.usage,
                created_at=created_at,
            ),
            summary=ScanSummary(
                component_count=0,
                ai_asset_count=0,
                evidence_count=0,
                finding_counts={outcome: 0 for outcome in FindingOutcome},
            ),
            provenance=RunProvenance(
                input_digest=HashValue(algorithm="sha256", value=source_digest),
                tool_versions=[SINGLE_ROOT_PRODUCER] if request.single_root else [],
                ruleset_version="pending",
                contract_version=CONTRACT_VERSION,
                ai_enabled=False,
                run_environment=RunEnvironment(
                    python_version=platform.python_version(),
                    platform=f"{sys.platform}/{platform.machine()}",
                    openguard_version=APPLICATION_VERSION,
                ),
            ),
            created_at=created_at,
        )
        fingerprint = hashlib.sha256(fingerprint_payload).hexdigest() if request.idempotency_key is not None else None
        try:
            stored = self._registry.create(run, idempotency_fingerprint=fingerprint)
        except ScanRegistryError as error:
            if error.code == "registry_idempotency_conflict":
                _fail(
                    status_code=409,
                    code="invalid_source",
                    message="Idempotency key was already used for a different source.",
                    reason="idempotency_conflict",
                )
            _fail(status_code=500, code="internal_error", message="The scan could not be created.", reason="registry_failure")
        accepted = ScanCreateAccepted(
            scan_id=stored.run.id,
            status=stored.run.status,
            status_url=f"/api/v1/scans/{stored.run.id}",
        )
        return accepted, stored.run.id == run.id

    def create_zip_scan(
        self,
        request: ZipScanCreateFields,
        *,
        staged_name: str,
        project_name: str,
        input_digest: str,
    ) -> tuple[ScanCreateAccepted, bool]:
        return self.commit_zip_scan_candidate(
            self.build_zip_scan_candidate(
                request,
                staged_name=staged_name,
                project_name=project_name,
                input_digest=input_digest,
            )
        )

    def build_zip_scan_candidate(
        self,
        request: ZipScanCreateFields,
        *,
        staged_name: str,
        project_name: str,
        input_digest: str,
    ) -> ZipScanCandidate:
        """Construct the original ZIP fingerprint before I1 writes a descriptor."""

        if (
            type(staged_name) is not str
            or not staged_name
            or "/" in staged_name
            or "\\" in staged_name
            or type(project_name) is not str
            or not project_name
            or len(project_name) > 200
            or type(input_digest) is not str
            or len(input_digest) != 64
        ):
            _fail(status_code=500, code="internal_error", message="The scan could not be created.", reason="zip_runtime_failure")
        try:
            int(input_digest, 16)
        except ValueError:
            _fail(status_code=500, code="internal_error", message="The scan could not be created.", reason="zip_runtime_failure")

        created_at = self._clock()
        candidate_id = f"scn_{self._id_factory()}"
        fingerprint_payload = json.dumps(
            {"input_digest": input_digest, "source_type": "zip", **({"single_root": True} if request.single_root else {}),
             **({"usage": request.usage.model_dump(mode="json", exclude={"declared_at"})} if request.usage else {})},
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        run = ScanRun(
            contract_version=CONTRACT_VERSION,
            id=candidate_id,
            idempotency_key=request.idempotency_key,
            status=ScanStatus.QUEUED,
            stage=ScanStage.QUEUED,
            progress=0,
            project=Project(
                id=f"prj_{self._id_factory()}",
                name=project_name,
                source_type=SourceType.ZIP,
                source=staged_name,
                usage=request.usage,
                created_at=created_at,
            ),
            summary=ScanSummary(
                component_count=0,
                ai_asset_count=0,
                evidence_count=0,
                finding_counts={outcome: 0 for outcome in FindingOutcome},
            ),
            provenance=RunProvenance(
                input_digest=HashValue(algorithm="sha256", value=input_digest),
                tool_versions=[SINGLE_ROOT_PRODUCER] if request.single_root else [],
                ruleset_version="pending",
                contract_version=CONTRACT_VERSION,
                ai_enabled=False,
                run_environment=RunEnvironment(
                    python_version=platform.python_version(),
                    platform=f"{sys.platform}/{platform.machine()}",
                    openguard_version=APPLICATION_VERSION,
                ),
            ),
            created_at=created_at,
        )
        fingerprint = hashlib.sha256(fingerprint_payload).hexdigest() if request.idempotency_key is not None else None
        return ZipScanCandidate(run=run, idempotency_fingerprint=fingerprint)

    def commit_zip_scan_candidate(self, candidate: ZipScanCandidate) -> tuple[ScanCreateAccepted, bool]:
        """Commit a prebuilt ZIP candidate through the unchanged A3 create contract."""

        if type(candidate) is not ZipScanCandidate:
            _fail(status_code=500, code="internal_error", message="The scan could not be created.", reason="zip_runtime_failure")
        try:
            stored = self._registry.create(candidate.run, idempotency_fingerprint=candidate.idempotency_fingerprint)
        except ScanRegistryError as error:
            if error.code == "registry_idempotency_conflict":
                _fail(
                    status_code=409,
                    code="invalid_source",
                    message="Idempotency key was already used for a different source.",
                    reason="idempotency_conflict",
                )
            _fail(status_code=500, code="internal_error", message="The scan could not be created.", reason="registry_failure")
        accepted = ScanCreateAccepted(
            scan_id=stored.run.id,
            status=stored.run.status,
            status_url=f"/api/v1/scans/{stored.run.id}",
        )
        return accepted, stored.run.id == candidate.run.id

    def status(self, scan_id: str) -> ScanRunStatusView:
        run = self._get_run(scan_id)
        from app.ai.group_plan import get_group_progress
        from app.work_progress import get as get_work_progress
        work_progress = get_work_progress(run.id) if run.status.value == "running" else None
        ai_progress = get_group_progress(run.id) if run.status.value == "running" and run.stage.value == "ai_assist" else None
        if work_progress is not None:
            percent = max(run.progress, int(work_progress["percent"]))
            if ai_progress is not None:
                total = ai_progress.get("groups_total")
                done = ai_progress.get("groups_done")
                if type(total) is int and total > 0 and type(done) is int:
                    percent = max(percent, min(94, 85 + (max(0, min(done, total)) * 9 // total)))
                    work_progress["operation"] = "AI 分组建议处理中" if done < total else "AI 分组建议已完成"
            work_progress["percent"] = min(99, percent)
        return ScanRunStatusView(
            scan_id=run.id,
            status=run.status,
            stage=run.stage,
            progress=run.progress,
            summary=run.summary,
            errors=run.errors,
            created_at=run.created_at, started_at=run.started_at, finished_at=run.finished_at,
            ai_progress=ai_progress,
            work_progress=work_progress,
            scan_mode=scan_mode(run),
        )

    def resources(
        self, scan_id: str, filters: ResourceFilters, *, root_path: str | None = None,
        q: str | None = None, limit: int | None = None, offset: int | None = None,
        source_format: str | None = None,
    ) -> ResourcesResponse | ResourcePage:
        try:
            if source_format is not None and source_format not in SOURCE_FORMATS:
                raise ValueError("invalid_source_format")
            root_path = validate_root_path(root_path)
            query = search_query(q)
        except ValueError:
            _fail(status_code=400, code="invalid_argument", message="Invalid resource search parameters.", reason="query_invalid")
        run = self._ready_run(scan_id)
        items: list[ResourceView] = []
        if filters.kind in {None, "component"} and filters.provider is None and filters.verification_status is None:
            for component in run.components:
                if filters.ecosystem is None or component_family(component) == filters.ecosystem:
                    items.append(ResourceView(kind="component", resource=component))
        if filters.kind in {None, "ai_asset"} and filters.ecosystem is None:
            for asset in run.ai_assets:
                if filters.provider is not None and asset.provider != filters.provider:
                    continue
                if filters.verification_status is not None and asset.authorization_status is not filters.verification_status:
                    continue
                items.append(ResourceView(kind="ai_asset", resource=asset))
        items.sort(key=lambda item: (item.kind, item.resource.id))
        roots, root_map, complete = project_root_coverage(run)
        base = dict(filters=filters, project_roots=roots, resource_root_map=root_map, project_root_inventory_complete=complete)
        if all(value is None for value in (root_path, query, limit, offset, source_format)):
            return ResourcesResponse(items=items, total=len(items), **base)
        paths = dependency_paths(run)
        owners = saved_lock_graph(run.components, run.evidence, run.project.root_digest).owners() if root_path is not None else {}
        matching = [
            item for item in items
            if (root_path is None or root_map.get(item.resource.id) == root_path
                or ("" if root_path == "." else root_path) in owners.get(item.resource.id, ()))
            and (source_format is None or source_format in formats_for(item.resource, paths))
            and matches_query(item.resource, paths, query)
        ]
        page_size, start = limit or 50, offset or 0
        page = []
        format_map = {}
        for item in matching[start:start+page_size]:
            formats = formats_for(item.resource, paths)
            format_map[item.resource.id] = formats
            page.append(FormattedResourceView(kind=item.kind, resource=item.resource,
                source_format=formats[0] if len(formats) == 1 else None, source_formats=formats))
        return ResourcePage(items=page, total=len(page), total_count=len(matching), root_path=root_path,
            q=query, limit=page_size, offset=start, resource_source_formats=format_map, **base)

    def risks(self, scan_id: str, filters: RiskFilters) -> RisksResponse:
        run = self._ready_run(scan_id)
        items = [
            finding
            for finding in run.findings
            if (filters.outcome is None or finding.outcome is filters.outcome)
            and (filters.severity is None or finding.severity is filters.severity)
            and (filters.resource_kind is None or finding.resource_kind == filters.resource_kind)
        ]
        items.sort(key=lambda finding: finding.id)
        from app.domain.grouping import build_grouping
        return RisksResponse(items=items, total=len(items), grouping=build_grouping(run, {item.id for item in items}))

    def evidence(self, scan_id: str, evidence_id: str) -> Evidence:
        run = self._ready_run(scan_id)
        for evidence in run.evidence:
            if evidence.id == evidence_id:
                return evidence
        _fail(status_code=404, code="evidence_not_found", message="Evidence was not found.", reason="not_found")

    @staticmethod
    def _scan_ref(stored: StoredScanRun) -> P1ScanRef:
        run = stored.run
        inventory = run.provenance.inventory_digest
        return P1ScanRef(
            scan_id=run.id, registry_revision=stored.revision, revision=run.project.revision,
            facts_hash=facts_digest(run), input_hash=run.provenance.input_digest.value,
            inventory_hash=inventory.value if inventory else None, status=run.status,
        )

    def dependency_evidence(
        self, scan_id: str, *, account_id: str, cursor_key: bytes,
        source: DependencySource | None, limit: int, cursor: str | None,
        format: str | None = None, q: str | None = None,
    ) -> DependencyEvidencePage | FormattedDependencyEvidencePage:
        try:
            if format is not None and format not in SOURCE_FORMATS and format != "all":
                raise ValueError
            query_text = search_query(q)
        except ValueError:
            _fail(status_code=400, code="dependency_evidence_query_invalid",
                  message="Invalid dependency evidence filter.", reason="query_invalid")
        stored = self._get_stored_run(scan_id)
        run = stored.run
        self._require_ready(run)
        scan_ref = self._scan_ref(stored)
        key = hmac.digest(cursor_key, b"openguard/dependency-evidence/1\0" + account_id.encode(), "sha256")
        arguments = {"scan_id": scan_ref.scan_id, "source": source, "limit": limit}
        enhanced = format is not None or query_text is not None
        if enhanced:
            arguments.update(format=format, q=query_text)
        query = digest(arguments)
        snapshot = digest(scan_ref.model_dump(mode="json"))
        after = _dependency_cursor_after(cursor, key, query, snapshot) if cursor is not None else None
        resource_ids = None
        if enhanced:
            paths = dependency_paths(run)
            resources = {component.id: component for component in run.components}
            resource_ids = frozenset(component.id for component in run.components
                if (format in (None, "all") or format in formats_for(component, paths))
                and matches_query(component, paths, query_text))
        items, total, more = project_dependency_evidence(run, source=source, after=after, limit=limit, resource_ids=resource_ids)
        next_cursor = _dependency_cursor(key, query, snapshot, items[-1].resource_id) if more else None
        base = dict(scan_ref=scan_ref, source=source, limit=limit, total=total, returned=len(items), next_cursor=next_cursor,
                    incomplete=run.status is ScanStatus.PARTIAL or any(item.incomplete for item in items))
        if enhanced:
            return FormattedDependencyEvidencePage(**base, format=format, q=query_text,
                items=formatted_items(items, resources, paths, format))
        return DependencyEvidencePage(**base, items=items)

    def license_compatibility(
        self, scan_id: str, *, target_license: str | None = None,
    ) -> LicenseCompatibilityResponse:
        stored = self._get_stored_run(scan_id)
        run = stored.run
        self._require_ready(run)
        try:
            normalized_target = normalize_target_license(target_license)
        except ValueError:
            _fail(
                status_code=400,
                code="invalid_target_license",
                message="Use a single supported SPDX identifier or PROPRIETARY.",
                reason="invalid_target_license",
            )
        usage_obj = run.project.usage
        usage = {
            "commercial": usage_obj.commercial if usage_obj else False,
            "distributed": usage_obj.distributed if usage_obj else False,
            "modified": usage_obj.modified if usage_obj else False,
            "network_service": usage_obj.network_service if usage_obj else False,
        }
        root_checks: list[dict] | tuple[()] = ()
        if self._root_license_reader is not None:
            try:
                license_files = self._root_license_reader(run)
            except NoticeSourceStoreError:
                _fail(
                    status_code=503,
                    code="storage_unavailable",
                    message="Scan license source storage is unavailable.",
                    reason="storage_unavailable",
                )
            if license_files:
                roots = [component for component in run.components if component.component_type is ComponentType.APPLICATION]
                licenses = {item.id: item for item in run.licenses}
                root_checks, _ = build_root_license_checks(license_files, roots, licenses, manifest_paths=scoped_root_paths(run))
        payload = evaluate_scan_compatibility(
            run, usage=usage, target_license=normalized_target, root_license_checks=root_checks,
        )
        directories = root_license_directories(scoped_root_paths(run))
        has_candidate = any(
            evidence.kind.value == "file" and evidence.content_hash is not None
            and evidence.content_hash.algorithm == "sha256"
            and public_workbench_text(evidence.locator) is not None
            and safe_root_license_path(evidence.locator, directories)
            for evidence in run.evidence
        )
        checks_view = [
            {**row, "root_path": row["file_path"].rpartition("/")[0] or ".",
             "declared_license": public_workbench_text(row["declared_license"])}
            for row in root_checks if public_workbench_text(row["file_path"]) is not None
        ]
        return LicenseCompatibilityResponse(
            scan_ref=self._scan_ref(stored), root_checks=checks_view,
            root_license_source_available=self._root_license_reader is not None or has_candidate, **payload,
        )

    def report(self, scan_id: str, report_format: ReportFormat) -> ReportLink:
        run = self._get_run(scan_id)
        if run.status not in _RESULT_STATUSES:
            _fail(status_code=409, code="report_not_ready", message="Requested report is not ready.", reason="status_not_ready")
        if self._report_store is not None:
            return self._stored_report(run, report_format).link
        for link in run.report_links:
            if link.format is report_format:
                return link
        _fail(status_code=409, code="report_not_ready", message="Requested report is not ready.", reason="not_generated")

    def download_report(self, scan_id: str, report_format: ReportFormat) -> StoredReport:
        run = self._get_run(scan_id)
        if run.status not in _RESULT_STATUSES:
            _fail(status_code=409, code="report_not_ready", message="Requested report is not ready.", reason="status_not_ready")
        if self._report_store is None:
            _fail(status_code=409, code="report_not_ready", message="Requested report is not ready.", reason="not_generated")
        return self._stored_report(run, report_format)

    def _stored_report(self, run: ScanRun, report_format: ReportFormat) -> StoredReport:
        store = self._report_store
        if store is None:
            _fail(
                status_code=409,
                code="report_not_ready",
                message="Requested report is not ready.",
                reason="not_generated",
            )
        links = [link for link in run.report_links if link.format is report_format]
        if not links:
            _fail(
                status_code=409,
                code="report_not_ready",
                message="Requested report is not ready.",
                reason="not_generated",
            )
        if len(links) != 1:
            _fail(
                status_code=500,
                code="internal_error",
                message="The report could not be read.",
                reason="report_storage_failure",
            )
        try:
            stored = store.get(run.id, report_format)
            if stored.link != links[0]:
                raise ReportStoreError("report_store_corrupt")
            return stored
        except ReportStoreError:
            _fail(
                status_code=500,
                code="internal_error",
                message="The report could not be read.",
                reason="report_storage_failure",
            )

    def _get_stored_run(self, scan_id: str) -> StoredScanRun:
        try:
            return self._registry.get(scan_id)
        except ScanRegistryError as error:
            if error.code in {"registry_not_found", "registry_invalid_argument"}:
                _fail(status_code=404, code="scan_not_found", message="Scan was not found.", reason="not_found")
            _fail(status_code=500, code="internal_error", message="The scan could not be read.", reason="registry_failure")

    def _get_run(self, scan_id: str) -> ScanRun:
        return self._get_stored_run(scan_id).run

    @staticmethod
    def _require_ready(run: ScanRun) -> None:
        if run.status not in _RESULT_STATUSES:
            _fail(status_code=409, code="scan_not_ready", message="Scan results are not ready.", reason="status_not_ready")

    def _ready_run(self, scan_id: str) -> ScanRun:
        run = self._get_run(scan_id)
        self._require_ready(run)
        return run


__all__ = ["APPLICATION_VERSION", "ApiError", "ScanApiService", "ZipScanCandidate", "canonicalize_public_git_url"]
