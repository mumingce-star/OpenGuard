"""A06 immutable Report V2 construction and rendering.

The service reads already-persisted Scan Facts, a fixed Formal Assessment and
explicit Task versions. It never scans, reassesses, calls AI, mutates Tasks, or
changes Formal Assessment state.

Graph inclusion requires an explicitly configured fixed-scan reader and a
matching algorithm version/hash. Notice requires a persisted snapshot reader;
Profile remains unavailable;
client-provided hashes never substitute for a source reader.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import html
import json
import re
from uuid import uuid4

from app.assessment.engine import facts_digest
from app.assessment.store import AssessmentStore, AssessmentStoreError
from app.domain.models import ComponentType, ScanStatus
from app.licenses.compatibility import normalize_target_license
from app.persistence import (
    SQLiteScanRunRegistry,
    ScanRegistryError,
)

from .report_v2_integrity import bound_fingerprint, explicit_identity
from .report_v2_sources import validate_fixed_sources, validate_task
from .report_v2_dependency_evidence import (
    MAX_REPORT_DOCUMENT_BYTES,
    MAX_REPORT_ITEMS,
    ReportItemCapacityError,
    base_archive_items,
    dependency_observation,
)

from .models import (
    P1AlgorithmRef,
    P1AssessmentRef,
    P1Binding,
    P1HistoryProvenance,
    P1NoticeRef,
    P1Producer,
    P1ReportArtifact,
    P1ReportDependencyEvidenceSection,
    P1ReportGovernanceSection,
    P1ScanRef,
    P1SnapshotSection,
    P1TaskRef,
    P1VersionedReportV2Snapshot,
    REPORT_DEPENDENCY_EVIDENCE_SCHEMA,
    REPORT_DEPENDENCY_EVIDENCE_TITLE,
    REPORT_GOVERNANCE_SNAPSHOT_SCHEMA,
    REPORT_GOVERNANCE_SNAPSHOT_TITLE,
    ReportV2SchemaVersion,
    report_v2_snapshot_adapter,
)
from .remediation_store import (
    RemediationStoreError,
    RemediationTaskStore,
)
from .report_v2_store import (
    ReportV2Store,
    ReportV2StoreError,
)


REPORT_V2_VERSION = "report-v2/1.2"


class ReportV2ServiceError(RuntimeError):
    def __init__(
        self,
        code: str,
        *,
        reason: str | None = None,
    ):
        self.code = code
        self.reason = reason or code
        super().__init__(self.reason)


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _digest_value(value: object) -> str:
    return _digest(_canonical_bytes(value))


def _utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _report_content_hash(snapshot: dict) -> str:
    value = dict(snapshot)

    # Frozen Contract:
    # Report snapshot hash excludes its own content_hash and artifacts.
    value.pop("content_hash", None)
    value.pop("artifacts", None)

    return _digest_value(value)


def _render_json(document: dict) -> bytes:
    """Render the complete immutable report content.

    This artifact intentionally does not contain the ReportV2Snapshot artifact
    metadata itself, avoiding a self-referential artifact hash.
    """
    return _canonical_bytes(document)


def _render_html(document: dict) -> bytes:
    """Present the same fixed document; never mutate facts or regenerate AI."""
    from .report_v2_html import ReportHTMLCapacityError, render_report_html

    try:
        return render_report_html(document)
    except ReportHTMLCapacityError as error:
        raise ReportV2ServiceError("upstream_unavailable", reason="storage_capacity_exceeded") from error


class ReportV2Service:
    def __init__(
        self,
        registry: SQLiteScanRunRegistry,
        assessment_store: AssessmentStore,
        task_store: RemediationTaskStore,
        report_store: ReportV2Store,
        *,
        graph_reader=None,
        notice_reader=None,
        max_included_items: int = MAX_REPORT_ITEMS,
        max_document_bytes: int = MAX_REPORT_DOCUMENT_BYTES,
        enable_v11_writes: bool = False,
        enable_v12_writes: bool = False,
        policy_store=None,
        root_license_reader=None,
        initialize_on_first_write: bool = False,
    ):
        self.registry = registry
        self.assessment_store = assessment_store
        self.task_store = task_store
        self.report_store = report_store
        self.graph_reader = graph_reader
        self.notice_reader = notice_reader
        if type(enable_v11_writes) is not bool or type(enable_v12_writes) is not bool:
            raise ValueError("invalid Report V2 write switch")
        self.enable_v11_writes = enable_v11_writes
        self.enable_v12_writes = enable_v12_writes
        self.policy_store = policy_store
        self.root_license_reader = root_license_reader
        self.initialize_on_first_write = initialize_on_first_write
        if any(type(v) is not int or v<1 for v in (max_included_items,max_document_bytes)):
            raise ValueError('invalid report generation budget')
        self.max_included_items=max_included_items
        self.max_document_bytes=max_document_bytes

    @staticmethod
    def _scan_ref(
        stored,
        assessment,
    ) -> P1ScanRef:
        run = stored.run

        inventory = run.provenance.inventory_digest

        return P1ScanRef(
            scan_id=run.id,
            revision=run.project.revision,
            facts_hash=assessment.facts_hash,
            input_hash=run.provenance.input_digest.value,
            inventory_hash=(
                inventory.value
                if inventory is not None
                else None
            ),
            status=run.status,
            registry_revision=stored.revision,
        )

    @staticmethod
    def _assessment_ref(
        assessment,
    ) -> P1AssessmentRef:
        return P1AssessmentRef(
            assessment_id=assessment.id,
            version=assessment.version,
            scan_id=assessment.scan_id,
            facts_hash=assessment.facts_hash,
            usage_hash=assessment.usage_hash,
            rule_version=assessment.rule_version,
            formal=True,
        )

    def _fixed_inputs(
        self,
        scan_id: str,
        assessment_id: str,
    ):
        try:
            stored = self.registry.get(scan_id)

        except ScanRegistryError as error:
            if error.code == "registry_not_found":
                raise ReportV2ServiceError(
                    "not_found",
                    reason="scan_not_found",
                ) from error

            if error.code == "registry_invalid_argument":
                raise ReportV2ServiceError(
                    "invalid_argument",
                    reason="scan_id_invalid",
                ) from error

            raise ReportV2ServiceError(
                "upstream_unavailable",
                reason="scan_store_unavailable",
            ) from error

        run = stored.run

        if run.status not in {
            ScanStatus.COMPLETED,
            ScanStatus.PARTIAL,
        }:
            raise ReportV2ServiceError(
                "not_ready",
                reason="scan_not_reportable",
            )

        try:
            assessment = self.assessment_store.get(
                scan_id,
                assessment_id,
            )

            if assessment is None:
                other = self.assessment_store.get_by_id(
                    assessment_id
                )

                if other is not None:
                    raise ReportV2ServiceError(
                        "conflict",
                        reason="assessment_scan_mismatch",
                    )

                raise ReportV2ServiceError(
                    "not_found",
                    reason="assessment_not_found",
                )

        except ReportV2ServiceError:
            raise

        except AssessmentStoreError as error:
            raise ReportV2ServiceError(
                "upstream_unavailable",
                reason="assessment_store_unavailable",
            ) from error

        if assessment.formal is not True:
            raise ReportV2ServiceError(
                "conflict",
                reason="assessment_not_formal",
            )

        if assessment.scan_id != scan_id:
            raise ReportV2ServiceError(
                "conflict",
                reason="assessment_scan_mismatch",
            )

        if assessment.facts_hash != facts_digest(run):
            raise ReportV2ServiceError(
                "conflict",
                reason="facts_hash_mismatch",
            )

        try:
            validate_fixed_sources(stored,assessment,scan_id,assessment_id)
        except (ValueError,KeyError,TypeError,AttributeError) as error:
            raise ReportV2ServiceError('upstream_unavailable',reason='report_source_integrity') from error
        return stored, assessment

    def _task_snapshots(
        self,
        scan_id: str,
        assessment,
        task_refs: list[P1TaskRef],
        stored,
    ) -> tuple[list[P1TaskRef], list[dict]]:
        normalized = sorted(
            task_refs,
            key=lambda item: (
                item.task_id,
                item.version,
            ),
        )

        task_ids = [
            item.task_id
            for item in normalized
        ]

        if len(task_ids) != len(set(task_ids)):
            raise ReportV2ServiceError(
                "invalid_argument",
                reason="duplicate_task_ref",
            )

        snapshots: list[dict] = []

        for ref in normalized:
            try:
                task = self.task_store.get_version(scan_id,assessment.id,ref.task_id,ref.version)
            except RemediationStoreError as error:
                raise ReportV2ServiceError('upstream_unavailable',reason='task_store_unavailable') from error

            if task is None:
                raise ReportV2ServiceError(
                    "not_found",
                    reason="task_version_not_found",
                )

            task_assessment = task["assessment_ref"]

            if task["scan_id"] != scan_id:
                raise ReportV2ServiceError(
                    "conflict",
                    reason="task_scan_mismatch",
                )

            if (
                task_assessment["assessment_id"]
                != assessment.id
            ):
                raise ReportV2ServiceError(
                    "conflict",
                    reason="task_assessment_mismatch",
                )

            if (
                task_assessment["version"]
                != assessment.version
                or task_assessment["facts_hash"]
                != assessment.facts_hash
                or task_assessment["usage_hash"]
                != assessment.usage_hash
                or task_assessment["rule_version"]
                != assessment.rule_version
                or task_assessment["formal"] is not True
            ):
                raise ReportV2ServiceError(
                    "conflict",
                    reason="task_binding_mismatch",
                )

            try:
                validate_task(task,ref,stored,assessment)
            except (ValueError,KeyError,TypeError,AttributeError) as error:
                raise ReportV2ServiceError('upstream_unavailable',reason='task_source_integrity') from error
            snapshots.append(task)

        return normalized, snapshots

    def _graph_source(self, stored, algorithm_refs):
        """Read only the explicitly selected, server-verified full graph."""
        from .report_v2_graph import ReportGraphError

        if not algorithm_refs:
            return [], None
        if not isinstance(algorithm_refs, list) or not all(
            isinstance(ref, P1AlgorithmRef) for ref in algorithm_refs
        ):
            raise ReportV2ServiceError("invalid_argument", reason="algorithm_reference_invalid")
        kinds = [ref.kind for ref in algorithm_refs]
        if len(kinds) != len(set(kinds)):
            raise ReportV2ServiceError("invalid_argument", reason="duplicate_algorithm_ref")
        if kinds != ["graph"] or self.graph_reader is None:
            raise ReportV2ServiceError(
                "not_ready", reason="observation_snapshot_reader_not_available"
            )
        try:
            reference, graph = self.graph_reader.read(stored, algorithm_refs[0])
        except ReportGraphError as error:
            raise ReportV2ServiceError(error.code, reason=error.reason) from error
        return [reference], graph

    def _notice_sources(self, refs, scan_ref, assessment_ref, stored):
        from .report_v2_notice import ReportNoticeError, validate_notice_content, validate_notice_binding
        normalized = sorted(refs, key=lambda ref: ref.draft_id)
        snapshots = []
        scan = stored.run.model_dump(mode='json')
        for ref in normalized:
            try:
                draft = self.notice_reader.read(scan_ref.scan_id, assessment_ref.assessment_id, ref)
            except ReportNoticeError as error:
                raise ReportV2ServiceError(error.code, reason=error.reason) from error
            if draft is None:
                raise ReportV2ServiceError('not_found', reason='notice_draft_not_found')
            try:
                validate_notice_content(draft)
            except (ValueError, KeyError, TypeError, RecursionError) as error:
                raise ReportV2ServiceError('upstream_unavailable', reason='notice_snapshot_integrity') from error
            try:
                validate_notice_binding(draft, ref.model_dump(mode='json'), scan_ref.model_dump(mode='json'),
                                        assessment_ref.model_dump(mode='json'), scan)
            except ValueError as error:
                raise ReportV2ServiceError('conflict', reason='notice_binding_mismatch') from error
            snapshots.append(draft)
        return normalized, snapshots

    @staticmethod
    def _fingerprint(
        scan_ref: P1ScanRef,
        assessment_ref: P1AssessmentRef,
        task_refs: list[P1TaskRef],
        notice_refs: list[P1NoticeRef],
        algorithm_refs: list[P1AlgorithmRef],
    ) -> str:
        request_value = {
            "schema_version": "1.0",
            "scan_ref": scan_ref.model_dump(
                mode="json"
            ),
            "assessment_ref": assessment_ref.model_dump(
                mode="json"
            ),
            "task_refs": [
                ref.model_dump(mode="json")
                for ref in task_refs
            ],
            "notice_refs": [
                ref.model_dump(mode="json")
                for ref in notice_refs
            ],
            "algorithm_refs": [
                ref.model_dump(mode="json")
                for ref in algorithm_refs
            ],
        }

        return _digest_value(request_value)

    @staticmethod
    def _section(
        *,
        authority: str,
        schema_version: str,
        source_ids: list[str],
        content: object,
        snapshot_ref: str,
    ) -> P1SnapshotSection:
        if schema_version == REPORT_DEPENDENCY_EVIDENCE_SCHEMA:
            return P1ReportDependencyEvidenceSection(
                authority="observation",
                schema_version=REPORT_DEPENDENCY_EVIDENCE_SCHEMA,
                source_ids=source_ids,
                content_hash=_digest_value(content),
                snapshot_ref=snapshot_ref,
                title=REPORT_DEPENDENCY_EVIDENCE_TITLE,
            )
        if schema_version == REPORT_GOVERNANCE_SNAPSHOT_SCHEMA:
            return P1ReportGovernanceSection(
                authority="observation", schema_version=REPORT_GOVERNANCE_SNAPSHOT_SCHEMA,
                source_ids=source_ids, content_hash=_digest_value(content), snapshot_ref=snapshot_ref,
                title=REPORT_GOVERNANCE_SNAPSHOT_TITLE,
            )
        return P1SnapshotSection(
            authority=authority,
            schema_version=schema_version,
            source_ids=source_ids,
            content_hash=_digest_value(content),
            snapshot_ref=snapshot_ref,
        )

    def create(
        self,
        scan_id: str,
        assessment_id: str,
        *,
        idempotency_key: str,
        schema_version: ReportV2SchemaVersion = "1.0",
        target_license: str | None = None,
        policy_version_id: str | None = None,
        task_refs: list[P1TaskRef] | None = None,
        notice_refs: list[P1NoticeRef] | None = None,
        algorithm_refs: list[P1AlgorithmRef] | None = None,
    ) -> P1VersionedReportV2Snapshot:
        if (
            not isinstance(idempotency_key, str)
            or not 1 <= len(idempotency_key) <= 200
            or not idempotency_key.strip()
        ):
            raise ReportV2ServiceError(
                "invalid_argument",
                reason="idempotency_key_invalid",
            )

        if schema_version not in ("1.0", "1.1", "1.2"):
            raise ReportV2ServiceError("invalid_argument", reason="report_schema_version_invalid")
        if schema_version != "1.2" and (target_license is not None or policy_version_id is not None):
            raise ReportV2ServiceError("invalid_argument", reason="report_governance_parameters_not_supported")
        if target_license is not None:
            if type(target_license) is not str or len(target_license) > 100:
                raise ReportV2ServiceError("invalid_argument", reason="invalid_target_license")
            try:
                target_license = normalize_target_license(target_license)
            except ValueError as error:
                raise ReportV2ServiceError("invalid_argument", reason="invalid_target_license") from error
        if policy_version_id is not None and (
            type(policy_version_id) is not str or not re.fullmatch(
                r"pol_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", policy_version_id
            )
        ):
            raise ReportV2ServiceError("invalid_argument", reason="invalid_policy_version_id")
        task_refs = task_refs or []
        notice_refs = notice_refs or []
        algorithm_refs = algorithm_refs or []

        normalized=[]
        for values, model, key in ((task_refs,P1TaskRef,'task_id'),(notice_refs,P1NoticeRef,'draft_id'),(algorithm_refs,P1AlgorithmRef,'kind')):
            if not isinstance(values,list) or not all(isinstance(ref,model) for ref in values):
                raise ReportV2ServiceError('invalid_argument',reason='report_reference_invalid')
            if len({getattr(ref,key) for ref in values})!=len(values):
                raise ReportV2ServiceError('invalid_argument',reason='duplicate_'+{'task_id':'task_ref','draft_id':'notice_ref','kind':'algorithm_ref'}[key])
            normalized.append([ref.model_dump(mode='json') for ref in values])
        identity = explicit_identity(scan_id, assessment_id, *normalized, schema_version=schema_version,
                                     target_license=target_license, policy_version_id=policy_version_id)
        try:
            existing=self.report_store.replay(scan_id,assessment_id,idempotency_key,identity)
        except ReportV2StoreError as error:
            raise ReportV2ServiceError('conflict' if error.code=='idempotency_conflict' else 'upstream_unavailable',reason=error.code) from error
        if existing is not None:
            return report_v2_snapshot_adapter.validate_python(existing)
        if schema_version == "1.1" and not self.enable_v11_writes:
            raise ReportV2ServiceError("not_ready", reason="report_v2_1_1_write_disabled")

        if schema_version == "1.2" and not self.enable_v12_writes:
            raise ReportV2ServiceError("not_ready", reason="report_v2_1_2_write_disabled")

        # Do not trust client-supplied immutable Notice or observation hashes
        # until those source stores/readers are actually available.
        if notice_refs and self.notice_reader is None:
            raise ReportV2ServiceError(
                "not_ready",
                reason="notice_snapshot_reader_not_available",
            )

        if sum(len(v) for v in normalized)>self.max_included_items:
            raise ReportV2ServiceError('upstream_unavailable',reason='report_generation_capacity_exceeded')
        stored, assessment = self._fixed_inputs(
            scan_id,
            assessment_id,
        )

        run=stored.run
        if sum(len(getattr(run,name)) for name in ('components','ai_assets','evidence','findings','licenses','obligations','remediations')) + len(assessment.resource_evaluations)>self.max_included_items:
            raise ReportV2ServiceError('upstream_unavailable',reason='report_generation_capacity_exceeded')
        scan_ref = self._scan_ref(
            stored,
            assessment,
        )

        assessment_ref = self._assessment_ref(
            assessment
        )

        fixed_task_refs, task_snapshots = (
            self._task_snapshots(
                scan_id,
                assessment,
                task_refs,
                stored,
            )
        )

        fixed_algorithm_refs, graph_content = self._graph_source(stored, algorithm_refs)

        fixed_notice_refs, notice_snapshots = self._notice_sources(notice_refs, scan_ref, assessment_ref, stored)
        if notice_snapshots:
            included = (sum(len(v) for v in normalized) + len(assessment.resource_evaluations)
                        + sum(len(getattr(run, name)) for name in
                              ('components','ai_assets','evidence','findings','licenses','obligations','remediations'))
                        + sum(len(draft['entries']) for draft in notice_snapshots))
            if included > self.max_included_items:
                raise ReportV2ServiceError('upstream_unavailable', reason='report_generation_capacity_exceeded')

        binding = P1Binding(
            scan_ref=scan_ref,
            assessment_ref=assessment_ref,
            task_refs=fixed_task_refs,
            notice_refs=fixed_notice_refs,
            algorithm_refs=fixed_algorithm_refs,
        )

        binding_value = binding.model_dump(mode="json")
        if schema_version == "1.0":
            fingerprint = self._fingerprint(
                scan_ref,
                assessment_ref,
                fixed_task_refs,
                fixed_notice_refs,
                fixed_algorithm_refs,
            )
        elif schema_version == "1.1":
            fingerprint = bound_fingerprint(binding_value, schema_version)

        snapshot_id = f"rptv2_{uuid4()}"
        governance = None
        if schema_version != "1.2":
            created_at = _utc_now()

        base_href = (
            f"/api/v1/scans/{scan_id}"
            f"/assessments/{assessment_id}"
            f"/report-v2/{snapshot_id}"
        )

        scan_content = stored.run.model_dump(
            mode="json"
        )

        assessment_content = assessment.model_dump(
            mode="json"
        )

        workflow_content = {
            "task_refs": [
                ref.model_dump(mode="json")
                for ref in fixed_task_refs
            ],
            "tasks": task_snapshots,
        }

        ai_content = {
            "assessment_id": assessment.id,
            "assessment_version": assessment.version,
            "ai_status": assessment.ai_status,
            "ai_summary": assessment.ai_summary,
            "ai_evidence_ids": list(
                assessment.ai_evidence_ids
            ),
        }

        raw_sections = [
            (
                "scan_facts",
                stored.run.contract_version,
                [scan_id],
                scan_content,
            ),
            (
                "formal_assessment",
                assessment.schema_version,
                [assessment.id],
                assessment_content,
            ),
            (
                "workflow",
                "1.0",
                [
                    ref.task_id
                    for ref in fixed_task_refs
                ],
                workflow_content,
            ),
            (
                "ai_explanation",
                assessment.schema_version,
                [assessment.id],
                ai_content,
            ),
        ]
        if graph_content is not None:
            raw_sections.append((
                "observation", graph_content["schema_version"],
                [graph_content["view_id"]], graph_content,
            ))
        for draft in notice_snapshots:
            raw_sections.append(('observation', draft['schema_version'], [draft['draft_id']], draft))
        if schema_version in ("1.1", "1.2"):
            archive_items = base_archive_items(
                scan_content, assessment_content, binding_value, task_snapshots,
                notice_snapshots, [graph_content] if graph_content is not None else [],
            )
            remaining = min(self.max_included_items, MAX_REPORT_ITEMS) - archive_items
            try:
                if schema_version == "1.2":
                    from .report_v2_governance import GovernanceSourceError, capture_governance, governance_item_count
                    try:
                        governance = capture_governance(
                            run, scan_ref, assessment_ref, policy_store=self.policy_store,
                            root_license_reader=self.root_license_reader, target_license=target_license,
                            policy_version_id=policy_version_id, remaining=remaining,
                        )
                    except GovernanceSourceError as error:
                        code = "not_found" if error.reason == "policy_version_not_found" else "upstream_unavailable"
                        raise ReportV2ServiceError(code, reason=error.reason) from error
                    remaining -= governance_item_count(governance)
                    if remaining < sum(c.component_type is not ComponentType.APPLICATION for c in run.components):
                        raise ReportItemCapacityError("report_generation_capacity_exceeded")
                dependency = dependency_observation(run, scan_ref, remaining=remaining)
            except ReportItemCapacityError as error:
                raise ReportV2ServiceError(
                    "upstream_unavailable", reason="report_generation_capacity_exceeded",
                ) from error
            raw_sections.append(("observation", REPORT_DEPENDENCY_EVIDENCE_SCHEMA, [scan_id], dependency))

        if governance is not None:
            raw_sections.append(("observation", REPORT_GOVERNANCE_SNAPSHOT_SCHEMA, [scan_id], governance))
            created_at = governance["captured_at"]
            fingerprint = bound_fingerprint(
                binding_value, schema_version, target_license=target_license, policy_version_id=policy_version_id,
                governance_sha256=_digest_value(governance),
            )

        sections: list[P1SnapshotSection] = []
        document_sections: list[dict] = []

        for index, (
            authority,
            section_version,
            source_ids,
            content,
        ) in enumerate(raw_sections):
            snapshot_ref = (
                f"{base_href}"
                f"?format=json"
                f"#/sections/{index}/content"
            )

            section = self._section(
                authority=authority,
                schema_version=section_version,
                source_ids=source_ids,
                content=content,
                snapshot_ref=snapshot_ref,
            )

            sections.append(section)

            document_sections.append(
                {
                    **section.model_dump(
                        mode="json"
                    ),
                    "content": content,
                }
            )

        provenance = P1HistoryProvenance(
            producer=P1Producer(
                name="openguard-report-v2",
                version="1.2",
            ),
            source_refs=[scan_ref],
            assessment_refs=[assessment_ref],
            generated_at=created_at,
            algorithm_version=REPORT_V2_VERSION,
            parameters_hash=fingerprint,
        )

        document = {
            "schema_version": schema_version,
            "snapshot_id": snapshot_id,
            "binding": binding_value,
            "created_at": created_at,
            "generator_version": REPORT_V2_VERSION,
            "sections": document_sections,
            "provenance": provenance.model_dump(
                mode="json"
            ),
        }

        document_limit = self.max_document_bytes
        if schema_version in ("1.1", "1.2"):
            document_limit = min(document_limit, MAX_REPORT_DOCUMENT_BYTES)
        encoded_size=0
        encoder=json.JSONEncoder(sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
        try:
            for chunk in encoder.iterencode(document):
                encoded_size+=len(chunk.encode('utf-8'))
                if encoded_size > document_limit:
                    raise ReportV2ServiceError('upstream_unavailable',reason='report_generation_capacity_exceeded')
        except (ValueError,RecursionError,TypeError) as error:
            raise ReportV2ServiceError('upstream_unavailable',reason='report_source_integrity') from error
        json_artifact = _render_json(document)
        try:
            html_artifact = _render_html(document)
        except ReportV2ServiceError as error:
            if schema_version == "1.2" and error.reason == "storage_capacity_exceeded":
                raise ReportV2ServiceError("upstream_unavailable", reason="report_generation_capacity_exceeded") from error
            raise

        artifacts = [
            P1ReportArtifact(
                format="html",
                content_hash=_digest(
                    html_artifact
                ),
                size_bytes=len(
                    html_artifact
                ),
                href=(
                    f"{base_href}?format=html"
                ),
            ),
            P1ReportArtifact(
                format="json",
                content_hash=_digest(
                    json_artifact
                ),
                size_bytes=len(
                    json_artifact
                ),
                href=(
                    f"{base_href}?format=json"
                ),
            ),
        ]

        snapshot_value = {
            "schema_version": schema_version,
            "snapshot_id": snapshot_id,
            "binding": binding_value,
            "created_at": created_at,
            "generator_version": REPORT_V2_VERSION,
            "sections": [
                section.model_dump(mode="json")
                for section in sections
            ],
            "content_hash": "0" * 64,
            "artifacts": [
                artifact.model_dump(
                    mode="json"
                )
                for artifact in artifacts
            ],
            "provenance": provenance.model_dump(
                mode="json"
            ),
        }

        snapshot_value["content_hash"] = (
            _report_content_hash(
                snapshot_value
            )
        )

        snapshot = (
            report_v2_snapshot_adapter.validate_python(
                snapshot_value
            )
        )

        try:
            if self.initialize_on_first_write:
                self.report_store.initialize_if_absent()
            saved = self.report_store.create(
                scan_id,
                assessment_id,
                idempotency_key,
                fingerprint,
                snapshot.model_dump(
                    mode="json"
                ),
                {
                    "html": html_artifact,
                    "json": json_artifact,
                },
                request_identity=identity,
            )

        except ReportV2StoreError as error:
            if error.code in {
                "idempotency_conflict",
                "conflict",
            }:
                raise ReportV2ServiceError(
                    "conflict",
                    reason=error.code,
                ) from error

            if schema_version == "1.2" and error.code == "storage_capacity_exceeded":
                raise ReportV2ServiceError("upstream_unavailable", reason="report_generation_capacity_exceeded") from error

            if error.code == "invalid_argument":
                raise ReportV2ServiceError(
                    "invalid_argument",
                    reason="report_snapshot_invalid",
                ) from error

            raise ReportV2ServiceError(
                "upstream_unavailable",
                reason=error.code,
            ) from error

        return report_v2_snapshot_adapter.validate_python(
            saved
        )

    def list_snapshots(self, *, scan_id=None, assessment_id=None, limit=25, offset=0):
        return self.report_store.list_snapshots(scan_id=scan_id, assessment_id=assessment_id, limit=limit, offset=offset)

    def get(
        self,
        scan_id: str,
        assessment_id: str,
        snapshot_id: str,
    ) -> P1VersionedReportV2Snapshot | None:
        try:
            value = self.report_store.get(
                scan_id,
                assessment_id,
                snapshot_id,
            )

        except ReportV2StoreError as error:
            raise ReportV2ServiceError(
                "upstream_unavailable",
                reason=error.code,
            ) from error

        if value is None:
            return None

        return report_v2_snapshot_adapter.validate_python(
            value
        )

    def artifact(
        self,
        scan_id: str,
        assessment_id: str,
        snapshot_id: str,
        format: str,
    ) -> bytes | None:
        if format not in {"html", "json"}:
            raise ReportV2ServiceError(
                "invalid_argument",
                reason="format_invalid",
            )

        try:
            return self.report_store.get_artifact(
                scan_id,
                assessment_id,
                snapshot_id,
                format,
            )

        except ReportV2StoreError as error:
            if error.code == "invalid_argument":
                raise ReportV2ServiceError(
                    "invalid_argument",
                    reason="format_invalid",
                ) from error

            raise ReportV2ServiceError(
                "upstream_unavailable",
                reason=error.code,
            ) from error
