"""One-shot A2/B1 local-ZIP dependency plan; no parser logic lives here."""

from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path
from typing import BinaryIO, Callable

from app.ai import Provider
from app.domain.models import HashValue, Project, RunProvenance, ScanRun, SourceType
from app.ingestion import ReadOnlyScanSession, ZipIngestionService
from app.notice_source import select_notice_source_candidates
from app.pipeline.dependency_plan import (
    DependencyConsumerResult,
    DependencyPlanState,
    LaneResult,
    READ_LIMITS,
    build_dependency_plan,
    fail,
    is_pristine,
    replace_run,
)
from app.pipeline.ai_assets import AIAssetScan, collect_ai_assets
from app.pipeline.local_ai_assets import collect_local_ai_assets
from app.pipeline.external_scans import collect_external_scans
from app.pipeline.worker import PipelineError, PipelinePlan
from app.work_progress import observe as observe_work_progress
from app.pipeline.manifest_licenses import collect_manifest_licenses
from app.pipeline.root_package import add_observed_root, collect_python_root_package, collect_root_package
from app.scanners import (
    JavascriptP0MappingResult,
    PythonP0MappingResult,
    map_javascript_manifest_result,
    map_python_manifest_result,
    parse_javascript_manifests,
    parse_python_manifests,
)
from app.scanners.container_manifests import collect_container_manifests
from app.scanners.dependency_observation_mapper import collect_dependency_observations
from app.scanners.monorepo_discovery import discover
from app.scanners.modern_dependency_sources import PYTHON_LOCKS
from app.scanners.source_headers import collect_source_headers


class _DigestingReader:
    def __init__(self, raw: BinaryIO) -> None:
        self._raw = raw
        self.digest = hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        data = self._raw.read(size)
        if type(data) is not bytes:
            raise OSError("invalid binary stream")
        self.digest.update(data)
        return data


def _budget_after_notice(session: ReadOnlyScanSession) -> int:
    """Leave the next consumer enough bytes for its existing NOTICE reads."""
    remaining = session.remaining_read_bytes
    selected = select_notice_source_candidates(session.inventory)
    sizes = {entry.relative_path: entry.size_bytes for entry in session.inventory.entries}
    for candidate in selected.candidates:
        size = sizes[candidate.locator]
        if size <= min(remaining, READ_LIMITS.single_file_max_bytes):
            remaining -= size
    return remaining


def _consume_dependencies(session: ReadOnlyScanSession, clock: Callable[[], datetime], *, single_root=False) -> DependencyConsumerResult:
    """Keep the established local-ZIP monkeypatch seam for implementation tests."""

    scope = discover(session.inventory, single_root=single_root)
    parser_scope = {} if all("/" not in item.relative_path for item in session.inventory.entries) else {"discovery_scope": scope}
    # Partition before merging declarations. A sibling's exact pin cannot
    # invalidate this directory's manifest-to-lock comparison.
    split_python = len(scope.directories) > 1 and any(
        scope.contains(entry.relative_path) and entry.relative_path.rpartition("/")[2] in PYTHON_LOCKS
        for entry in session.inventory.entries
    )
    options = {"separate_roots": True} if split_python else {}
    try:
        python_mapping = map_python_manifest_result(
            parse_python_manifests(session, **parser_scope, **options),
            root_digest=session.inventory.root_digest,
            observed_at=clock(), **options,
        )
        if type(python_mapping) is not PythonP0MappingResult:
            raise TypeError
    except Exception:
        python_mapping = None
    try:
        javascript_mapping = map_javascript_manifest_result(
            parse_javascript_manifests(session, **parser_scope),
            root_digest=session.inventory.root_digest,
            observed_at=clock(),
            **parser_scope,
        )
        if type(javascript_mapping) is not JavascriptP0MappingResult:
            raise TypeError
    except Exception:
        javascript_mapping = None
    root_licenses = []
    python_paths = {item.relative_path: item.size_bytes for item in session.inventory.entries
                    if item.relative_path.rpartition("/")[2] == "pyproject.toml" and scope.contains(item.relative_path)}
    for directory in scope.directories:
        path = f"{directory}/package.json" if directory else "package.json"
        javascript_mapping, bindings = collect_root_package(
            session, javascript_mapping, clock(), path=path, discovery_scope=scope,
            total_read_budget=READ_LIMITS.total_max_bytes,
        )
        root_licenses.extend(bindings)
    manifest_licenses, rejected_licenses = collect_manifest_licenses(
        session, javascript_mapping, clock(), total_read_budget=READ_LIMITS.total_max_bytes, discovery_scope=scope,
    )
    ai_scan = collect_ai_assets(session, clock(), total_read_budget=READ_LIMITS.total_max_bytes)
    dependency_budget = _budget_after_notice(session)
    notice_reserve = session.remaining_read_bytes - dependency_budget
    python_root_reserve = sum(size for size in python_paths.values() if 0 < size <= 2 * 1024 * 1024)
    observation_time = clock()
    skipped_locks = []
    observations = collect_dependency_observations(
        session, observation_time, remaining_budget=dependency_budget,
        reserve_for_existing_root=python_root_reserve if python_mapping is not None else 0, skipped=skipped_locks,
        discovery_scope=scope,
    )
    dependency_observations, observed_root_licenses = [], []
    for mapping in observations:
        observed, bindings = add_observed_root(
            mapping, root_digest=session.inventory.root_digest, observed_at=observation_time, allow_nested_root=True,
        )
        dependency_observations.append(observed)
        observed_root_licenses.extend(bindings)
    # Root enrichment is additional to the established scans. Leave all earlier
    # reads and the later NOTICE consumer at their original priority.
    for path in python_paths:
        python_mapping, bindings = collect_python_root_package(
            session, python_mapping, clock(), path=path,
            total_read_budget=session.remaining_read_bytes - notice_reserve,
        )
        root_licenses.extend(bindings)
    ai_scan = collect_local_ai_assets(session, ai_scan, observation_time, single_root=single_root,
                                      notice_reserve=notice_reserve)
    container_scan = collect_container_manifests(session, observation_time, notice_reserve=notice_reserve)
    source_header_scan = collect_source_headers(session, observation_time, notice_reserve=notice_reserve)
    imported_assets = tuple(a for observation in dependency_observations for a in observation.ai_assets)
    if imported_assets:
        ai_scan = AIAssetScan((*ai_scan.assets,*imported_assets),ai_scan.evidence,ai_scan.errors)
    return DependencyConsumerResult(
        lanes=(LaneResult("python", python_mapping), LaneResult("javascript", javascript_mapping)),
        manifest_licenses=tuple(root_licenses) + manifest_licenses + tuple(observed_root_licenses),
        rejected_manifest_licenses=rejected_licenses, skipped_locks=tuple(skipped_locks),
        ai_scan=ai_scan,
        dependency_observations=tuple(dependency_observations),
        discovery=scope,
        source_header_scan=source_header_scan,
        container_scan=container_scan,
    )


def build_local_zip_dependency_plan(
    archive_path: Path,
    workspace_root: Path,
    *,
    clock: Callable[[], datetime],
    ai_provider: Provider | None = None,
    ai_enabled: bool = False,
    ai_timeout_seconds: float = 10.0,
    external_scanners: bool = False,
    notice_lifecycle=None,
    upload_root: Path | None = None,
    single_root: bool = False,
) -> PipelinePlan:
    """Build one explicit plan for one queued ZIP ScanRun."""

    if type(external_scanners) is not bool or not isinstance(archive_path, Path) or not isinstance(workspace_root, Path) or not callable(clock):
        raise PipelineError("pipeline_invalid_argument") from None
    if notice_lifecycle is not None:
        from app.p1.notice_source_lifecycle import NoticeSourceLifecycle
        if type(notice_lifecycle) is not NoticeSourceLifecycle or not isinstance(upload_root, Path):
            raise PipelineError("pipeline_invalid_argument") from None
    state = DependencyPlanState()
    used = False

    def ingestion(run: ScanRun) -> ScanRun:
        nonlocal used
        if used:
            fail("local_zip_plan_reused", "Local ZIP plan was already used.")
        used = True
        if run.project.source_type is not SourceType.ZIP or run.project.source != archive_path.name or not is_pristine(run):
            fail("local_zip_plan_incompatible", "Queued scan is incompatible with this local ZIP plan.")
        raw = None
        if notice_lifecycle is None:
            try:
                raw = archive_path.open("rb")
            except OSError:
                fail("local_zip_unavailable", "Local ZIP is unavailable.")

        service: ZipIngestionService | None = None
        result = None
        reader: _DigestingReader | None = None
        failed = False
        completed = None
        wrapper_owns_close = False
        try:
            options = {}
            if external_scanners:
                def scan_tree(tree, inventory):
                    state.external = collect_external_scans(tree, inventory, clock)
                options["tree_consumer"] = scan_tree
            if notice_lifecycle is not None:
                from app.ingestion.notice_ingestion import complete_zip_ingestion
                service = ZipIngestionService(workspace_root)
                wrapper_owns_close = True
                completed = complete_zip_ingestion(service, archive_path=archive_path, upload_root=upload_root,
                    scan_id=run.id, expected_input_digest=run.provenance.input_digest.value,
                    dependency_consumer=lambda session: _consume_dependencies(session, clock, single_root=single_root),
                    notice_consumer=notice_lifecycle.collect, read_limits=READ_LIMITS, **options)
                result = completed.result
            else:
                with raw:
                    service = ZipIngestionService(workspace_root)
                    reader = _DigestingReader(raw)
                    result = service.ingest_with_consumer(reader, lambda session: _consume_dependencies(session, clock, single_root=single_root),
                        read_limits=READ_LIMITS, **options)
        except Exception:
            failed = True
        finally:
            if service is not None and not wrapper_owns_close:
                try:
                    service.close()
                except Exception:
                    failed = True
        dependencies = (result.consumer_result.dependencies if completed is not None
                        else result.consumer_result if result is not None else None)
        if failed or result is None or type(dependencies) is not DependencyConsumerResult:
            fail("zip_ingestion_failed", "Local ZIP ingestion failed.")
        if completed is None and (reader is None or reader.digest.hexdigest() != run.provenance.input_digest.value):
            fail("input_digest_mismatch", "Local ZIP input digest did not match.")

        state.consumer_result = dependencies
        state.completed_notice = completed
        observe_work_progress(70, "输入处理与扫描已完成")
        state.root_digest = result.inventory.root_digest
        digest = HashValue(algorithm="sha256", value=state.root_digest)
        project = Project.model_validate({**run.project.model_dump(mode="python"), "root_digest": digest})
        provenance = RunProvenance.model_validate(
            {**run.provenance.model_dump(mode="python"), "inventory_digest": digest}
        )
        return replace_run(run, project=project, provenance=provenance)

    return build_dependency_plan(
        ingestion,
        state,
        ingestion_error_code="zip_ingestion_failed",
        ingestion_error_message="Local ZIP ingestion failed.",
        ai_provider=ai_provider,
        ai_enabled=ai_enabled,
        ai_timeout_seconds=ai_timeout_seconds,
        notice_terminal_observer=(lambda stored: notice_lifecycle.on_terminal(state.completed_notice, stored))
            if notice_lifecycle is not None else None,
    )
