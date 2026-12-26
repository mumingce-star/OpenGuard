"""Shared deterministic dependency stages after a trusted A2 ingestion."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import unquote
from uuid import NAMESPACE_URL, uuid5

from packaging.version import InvalidVersion, Version

from app.domain.models import (
    Component,
    Evidence,
    FindingOutcome,
    HashValue,
    ProducerRef,
    RunProvenance,
    ScanError,
    ScanRun,
    ScanStage,
    ScanSummary,
)
from app.ai import Provider, apply_ai_remediations
from app.ingestion import ReadOnlyScanSession, ScanReadLimits
from app.pipeline.worker import PipelineError, PipelinePlan, PipelineStageFailure, PipelineStep
from app.pipeline.ai_assets import AIAssetScan, apply_ai_asset_licenses
from app.pipeline.external_scans import ExternalScanFacts, merge_external_components, apply_external_licenses
from app.pipeline.license_rules import apply_license_rules
from app.pipeline.manifest_licenses import ManifestLicenseBinding, ManifestLicenseRejection, apply_manifest_licenses
from app.scanners import (
    JavascriptP0MappingResult,
    JavascriptParseStatus,
    ParseStatus,
    PythonP0MappingResult,
    map_javascript_manifest_result,
    map_python_manifest_result,
    parse_javascript_manifests,
    parse_python_manifests,
)
from app.scanners.dependency_observation_mapper import ObservationMapping, coalesce_go_subjects
from app.scanners.modern_dependency_sources import modern_format, modern_line_location
from app.scanners.lock_graph import LOCK_EDGE_PRODUCER, saved_lock_graph
from app.scanners.monorepo_discovery import DiscoveryScope, PRODUCER as DISCOVERY_PRODUCER, ROOT_INVENTORY_PRODUCER
from app.scan_report_safety import public_workbench_text
from app.scan_mode import SINGLE_ROOT_PRODUCER, is_single_root
from app.scanners.container_manifests import ContainerManifestScan
from app.scanners.source_headers import SourceHeaderScan
from app.scanners.ecosystem_coordinates import (
    LOCK_FORMATS, LOCK_PRODUCER, MANIFEST_FORMATS, MANIFEST_PRODUCER, MULTI_ECOSYSTEMS, component_family, composer_pin, observation_version,
)


READ_LIMITS = ScanReadLimits(single_file_max_bytes=4 * 1024 * 1024, total_max_bytes=16 * 1024 * 1024)
ZERO_FINDINGS = {outcome: 0 for outcome in FindingOutcome}


@dataclass(frozen=True)
class LaneResult:
    name: str
    mapping: PythonP0MappingResult | JavascriptP0MappingResult | None


@dataclass(frozen=True)
class DependencyConsumerResult:
    lanes: tuple[LaneResult, LaneResult]
    manifest_licenses: tuple[ManifestLicenseBinding, ...] = ()
    ai_scan: AIAssetScan | None = None
    dependency_observations: tuple[ObservationMapping, ...] = ()
    skipped_locks: tuple[ObservationMapping, ...] = ()
    rejected_manifest_licenses: tuple[ManifestLicenseRejection, ...] = ()
    discovery: DiscoveryScope | None = None
    source_header_scan: SourceHeaderScan | None = None
    container_scan: ContainerManifestScan | None = None


@dataclass
class DependencyPlanState:
    consumer_result: DependencyConsumerResult | None = None
    root_digest: str | None = None
    external: ExternalScanFacts | None = None
    ingestion_producers: list[ProducerRef] = field(default_factory=list)
    completed_notice: object | None = None


def fail(code: str, message: str, *, recoverable: bool = False) -> None:
    raise PipelineStageFailure(code, message, recoverable) from None


def replace_run(run: ScanRun, **changes: object) -> ScanRun:
    payload = run.model_dump(mode="python")
    payload.update(changes)
    return ScanRun.model_validate(payload)


def is_pristine(run: ScanRun) -> bool:
    summary = run.summary
    return (
        run.project.root_digest is None
        and run.provenance.inventory_digest is None
        and not run.provenance.ai_enabled
        and run.provenance.ai_model is None
        and not any(
            (
                run.components,
                run.ai_assets,
                run.licenses,
                run.evidence,
                run.obligations,
                run.findings,
                run.remediations,
                run.errors,
                run.report_links,
            )
        )
        and summary.component_count == 0
        and summary.ai_asset_count == 0
        and summary.evidence_count == 0
        and summary.finding_counts == ZERO_FINDINGS
    )


def consume_dependencies(session: ReadOnlyScanSession, clock: Callable[[], datetime]) -> DependencyConsumerResult:
    try:
        python_mapping = map_python_manifest_result(
            parse_python_manifests(session),
            root_digest=session.inventory.root_digest,
            observed_at=clock(),
        )
        if type(python_mapping) is not PythonP0MappingResult:
            raise TypeError
    except Exception:
        python_mapping = None
    try:
        javascript_mapping = map_javascript_manifest_result(
            parse_javascript_manifests(session),
            root_digest=session.inventory.root_digest,
            observed_at=clock(),
        )
        if type(javascript_mapping) is not JavascriptP0MappingResult:
            raise TypeError
    except Exception:
        javascript_mapping = None
    return DependencyConsumerResult(
        lanes=(LaneResult("python", python_mapping), LaneResult("javascript", javascript_mapping))
    )


def _deduplicate(items: list[Component] | list[Evidence]) -> list[Component] | list[Evidence]:
    values: dict[str, Component | Evidence] = {}
    for item in items:
        prior = values.get(item.id)
        if prior is not None and prior != item:
            fail("dependency_scan_failed", "Dependency scanning failed.")
        values[item.id] = item
    return list(values.values())


def _producer_key(producer: ProducerRef) -> str:
    return json.dumps(producer.model_dump(mode="json"), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _lock_version_conflicts(components: list[Component], evidence: list[Evidence], root=None) -> list[ScanError]:
    """Compare unambiguous exact versions within each manifest/lock directory."""
    by_id = {item.id: item for item in evidence}
    declared: dict[tuple[str, str, str], dict[str | Version, set[str]]] = {}
    locked: dict[tuple[str, str, str], dict[str | Version, set[str]]] = {}
    direct: dict[str, set[str]] = {}
    for directory, identifier in saved_lock_graph(components, evidence, root).direct:
        direct.setdefault(identifier, set()).add(directory)
    for component in components:
        family = component_family(component)
        if component.version is None or family == "unknown":
            continue
        version: str | Version = component.version
        if component.ecosystem == "pypi":
            try:
                version = Version(version)
            except InvalidVersion:
                continue
        for evidence_id in component.evidence_ids:
            item = by_id[evidence_id]
            if item.content_hash is None:
                continue
            path, _, locator = item.locator.partition(":")
            position = modern_line_location(item.locator)
            if position:
                path = position[0]
            directory, _, filename = path.rpartition("/")
            if component.ecosystem == "npm" and filename == "pnpm-lock.yaml" and item.producer.name == LOCK_PRODUCER:
                for owner in direct.get(component.id, ()):
                    versions = locked.setdefault((owner, component.ecosystem, component.name), {})
                    versions.setdefault(version, set()).add(evidence_id)
                continue
            producer = item.producer.name
            if family == "composer":
                version = composer_pin(component, filename, producer, locator)
                if version is None:
                    continue
                group = declared if producer == MANIFEST_PRODUCER else locked
            elif component.ecosystem in MULTI_ECOSYSTEMS:
                sources = {MANIFEST_PRODUCER: ("manifest", declared), LOCK_PRODUCER: ("lock", locked)}
                if producer not in sources:
                    continue
                source, group = sources[producer]
                exact = observation_version(component.ecosystem, component.version, filename, source, item.excerpt)
                if exact is None:
                    continue
                version = exact
            elif producer == "openguard.dependency-observations.lock":
                # npm v1 nested instances are not a direct declaration's lock entry.
                if component.ecosystem == "npm" and locator.count("/") != 2:
                    continue
                group = locked
            elif producer == "openguard-python-manifest-parser" and component.ecosystem == "pypi":
                directory = unquote(directory)
                group = declared
            elif producer == "openguard.javascript-manifest" and filename == "package.json" and component.ecosystem == "npm":
                # A component version enriched from an older lock is not an exact selector.
                if item.excerpt not in {json.dumps(version), json.dumps(f"v{version}")}:
                    continue
                group = declared
            else:
                continue
            versions = group.setdefault((directory, family, component.name), {})
            versions.setdefault(version, set()).add(evidence_id)

    errors = []
    for identity in sorted(declared.keys() & locked.keys()):
        declarations, locks = declared[identity], locked[identity]
        if len(declarations) != 1 or len(locks) != 1 or declarations.keys() == locks.keys():
            continue
        evidence_ids = sorted(next(iter(declarations.values())) | next(iter(locks.values())))
        errors.append(ScanError(
            code="lock_version_conflict",
            stage=ScanStage.SCAN,
            message="Declared and locked dependency versions conflict.",
            recoverable=True,
            evidence_ids=evidence_ids,
        ))
    return errors


def _python_partial_messages(mapping: PythonP0MappingResult) -> list[str]:
    """Expose validated parser reasons without declaration text or unsafe paths."""
    messages: list[str] = []
    for diagnostic in mapping.diagnostics:
        path = diagnostic.manifest_path or ""
        # Repository filenames can contain credentials or control characters too.
        # Only a conservative relative display path crosses into the error message.
        safe_path = (
            len(path) <= 500
            and re.fullmatch(r"[\w./ -]+", path) is not None
            and not path.startswith("/")
            and all(part not in {"", ".", ".."} for part in path.split("/"))
        )
        location = path if safe_path else "[path withheld]"
        field = diagnostic.field_locator
        if field and len(field) <= 250 and re.fullmatch(r"[A-Za-z0-9._%\[\]-]+", field):
            location += f" ({field})"
        elif diagnostic.start_line is not None:
            location += f":{diagnostic.start_line}"
        messages.append(f"Python dependency scan was partial: {diagnostic.code} at {location}. {diagnostic.message}")
    return messages or ["Python dependency scan was partial."]


def build_dependency_plan(
    ingestion: Callable[[ScanRun], ScanRun],
    state: DependencyPlanState,
    *,
    ingestion_error_code: str,
    ingestion_error_message: str,
    ai_provider: Provider | None = None,
    ai_enabled: bool = False,
    ai_timeout_seconds: float = 10.0,
    notice_terminal_observer: Callable | None = None,
) -> PipelinePlan:
    """Attach the existing B1/A4 tail to one source-specific ingestion stage."""

    if (
        type(ai_enabled) is not bool
        or type(ai_timeout_seconds) not in {int, float}
        or isinstance(ai_timeout_seconds, bool)
        or not math.isfinite(ai_timeout_seconds)
        or ai_timeout_seconds <= 0
        or (ai_enabled and ai_provider is None)
    ):
        raise PipelineError("pipeline_invalid_argument") from None

    def inventory(run: ScanRun) -> ScanRun:
        if (
            state.consumer_result is None
            or state.root_digest is None
            or run.project.root_digest is None
            or run.provenance.inventory_digest is None
            or run.project.root_digest != run.provenance.inventory_digest
            or run.project.root_digest.value != state.root_digest
        ):
            fail(ingestion_error_code, ingestion_error_message)
        return run

    def scan(run: ScanRun) -> ScanRun:
        if state.consumer_result is None:
            fail("dependency_scan_failed", "Dependency scanning failed.")
        lanes = state.consumer_result.lanes
        observations = state.consumer_result.dependency_observations + state.consumer_result.skipped_locks
        mappings = [*(lane.mapping for lane in lanes if lane.mapping is not None), *observations]
        discovery = state.consumer_result.discovery
        omitted = discovery.omitted if discovery is not None else ()
        source_header_scan = state.consumer_result.source_header_scan
        container_scan = state.consumer_result.container_scan
        has_v35_facts = bool(
            (source_header_scan and source_header_scan.evidence)
            or (container_scan and container_scan.evidence)
        )
        if not mappings and not omitted and not (state.consumer_result.ai_scan and state.consumer_result.ai_scan.assets) and not has_v35_facts:
            fail("dependency_scan_failed", "Dependency scanning failed.")
        components = _deduplicate([item for mapping in mappings for item in mapping.components])
        evidence = _deduplicate([item for mapping in mappings for item in mapping.evidence])
        errors: list[ScanError] = list(state.external.errors) if state.external else []
        for code, entries in omitted:
            # Keep a bounded, digest-bound example for every selected root
            # touched by this omission, without claiming to have parsed it.
            selected = frozenset(discovery.directories)
            located = {}
            for item in entries:
                directory = item.relative_path.rpartition("/")[0]
                while directory and directory not in selected:
                    directory = directory.rpartition("/")[0]
                owner = directory if directory in selected else None
                if public_workbench_text(item.relative_path) is not None:
                    located.setdefault(owner, item)
            coverage_ids = []
            for item in located.values():
                identity = json.dumps([state.root_digest, code, item.relative_path, item.sha256])
                coverage = Evidence(
                    id="evd_" + str(uuid5(NAMESPACE_URL, identity)),
                    kind="file", locator=item.relative_path,
                    content_hash=HashValue(algorithm="sha256", value=item.sha256),
                    detected_by="manifest_parser", producer=DISCOVERY_PRODUCER,
                    observed_at=run.started_at or run.created_at, verification_status="pending",
                )
                evidence.append(coverage)
                coverage_ids.append(coverage.id)
            errors.append(ScanError(
                code=code, stage=ScanStage.SCAN, recoverable=True, evidence_ids=coverage_ids,
                message=f"Monorepo discovery omitted {len(entries)} candidate files at the configured limit.",
            ))
        if observations:
            errors.extend(_lock_version_conflicts(components, evidence, run.project.root_digest))
            components = coalesce_go_subjects(components, observations)
        new_gaps = {}
        for mapping in observations:
            if (mapping.format not in MANIFEST_FORMATS | LOCK_FORMATS
                    and modern_format(mapping.source_path.rpartition("/")[2]) is None):
                continue
            references = {item.locator: item.id for item in mapping.evidence if item.producer.name != LOCK_EDGE_PRODUCER}
            for gap in mapping.gaps:
                if re.fullmatch(r"[a-z][a-z0-9_]{0,63}", gap.code) and (gap.code in new_gaps or len(new_gaps) < 64):
                    ids = new_gaps.setdefault(gap.code, set())
                    evidence_id = references.get(gap.locator) or references.get(mapping.source_path)
                    if evidence_id and len(ids) < 16:
                        ids.add(evidence_id)
        errors.extend(ScanError(
            code="multi_ecosystem_scan_partial", stage=ScanStage.SCAN, recoverable=True,
            message=f"Offline dependency observation is incomplete: {code}.", evidence_ids=sorted(ids),
        ) for code, ids in sorted(new_gaps.items()))
        ai_scan = state.consumer_result.ai_scan
        assets = list(ai_scan.assets) if ai_scan else []
        if ai_scan:
            evidence = _deduplicate(evidence + list(ai_scan.evidence))
        if source_header_scan and source_header_scan.evidence:
            evidence = _deduplicate(evidence + list(source_header_scan.evidence))
        if container_scan and container_scan.evidence:
            evidence = _deduplicate(evidence + list(container_scan.evidence))
        if state.external is not None:
            components = merge_external_components(components, state.external.components)
            evidence = _deduplicate(evidence + state.external.evidence)
        components.sort(key=lambda item: (item.ecosystem.encode(), item.name.encode(), (item.version or "").encode(), item.id))
        evidence.sort(key=lambda item: (item.locator.encode(), item.id))
        if not (components or assets or new_gaps or omitted or has_v35_facts) or not evidence:
            fail("dependency_manifest_not_found", "No dependency manifest was found.")

        if discovery is not None:
            for item in discovery.root_inventory:
                if public_workbench_text(item.relative_path) is None:
                    continue
                identity = json.dumps([ROOT_INVENTORY_PRODUCER.name, state.root_digest, item.relative_path, item.sha256])
                evidence.append(Evidence(
                    id="evd_" + str(uuid5(NAMESPACE_URL, identity)), kind="file", locator=item.relative_path,
                    content_hash=HashValue(algorithm="sha256", value=item.sha256),
                    detected_by="manifest_parser", producer=ROOT_INVENTORY_PRODUCER,
                    observed_at=run.started_at or run.created_at, verification_status="pending",
                ))
            evidence.sort(key=lambda item: (item.locator.encode(), item.id))

        if ai_scan:
            errors.extend(ai_scan.errors)
        if source_header_scan and source_header_scan.errors:
            errors.extend(source_header_scan.errors)
        if container_scan and container_scan.errors:
            errors.extend(container_scan.errors)
        for lane in lanes:
            mapping = lane.mapping
            title = "Python" if lane.name == "python" else "JavaScript"
            if mapping is None:
                errors.append(
                    ScanError(
                        code=f"{lane.name}_dependency_scan_failed",
                        stage=ScanStage.SCAN,
                        message=f"{title} dependency scan failed.",
                        recoverable=True,
                    )
                )
            elif (
                mapping.status is ParseStatus.PARTIAL
                if type(mapping) is PythonP0MappingResult
                else mapping.status is JavascriptParseStatus.PARTIAL
            ):
                messages = (
                    _python_partial_messages(mapping)
                    if type(mapping) is PythonP0MappingResult
                    else [f"{title} dependency scan was partial."]
                )
                errors.extend(
                    ScanError(
                        code=f"{lane.name}_dependency_scan_partial",
                        stage=ScanStage.SCAN,
                        message=message,
                        recoverable=True,
                    )
                    for message in messages
                )

        producers = {_producer_key(item.producer): item.producer for item in evidence}
        if is_single_root(run):
            producers[_producer_key(SINGLE_ROOT_PRODUCER)] = SINGLE_ROOT_PRODUCER
        producers.update({_producer_key(item): item for item in state.ingestion_producers})
        if discovery is not None:
            producers[_producer_key(DISCOVERY_PRODUCER)] = DISCOVERY_PRODUCER
            if all(public_workbench_text(item.relative_path) is not None for item in discovery.root_inventory):
                producers[_producer_key(ROOT_INVENTORY_PRODUCER)] = ROOT_INVENTORY_PRODUCER
        if state.external is not None:
            producers.update({_producer_key(item): item for item in state.external.producers})
        provenance = RunProvenance.model_validate(
            {**run.provenance.model_dump(mode="python"), "tool_versions": [producers[key] for key in sorted(producers)]}
        )
        summary = ScanSummary(
            component_count=len(components),
            ai_asset_count=len(assets),
            evidence_count=len(evidence),
            finding_counts=dict(ZERO_FINDINGS),
        )
        return replace_run(run, components=components, ai_assets=assets, evidence=evidence, errors=errors, summary=summary, provenance=provenance)

    def normalize(run: ScanRun) -> ScanRun:
        bindings = state.consumer_result.manifest_licenses if state.consumer_result else ()
        rejected = state.consumer_result.rejected_manifest_licenses if state.consumer_result else ()
        normalized = apply_manifest_licenses(run, bindings, rejected)
        # The v4 declaration requires the saved license's evidence to be linked
        # from the component too. Root package declarations already link it.
        lock_declarations = {
            binding.component_id: binding.evidence.id for binding in bindings
            if binding.evidence.producer.name == "openguard.npm-lock-license"
            and binding.license.normalized_ids == [binding.license.expression]
            and binding.license.expression.endswith("-or-later")
        }
        if lock_declarations:
            components = [
                item.model_copy(update={"evidence_ids": sorted(set(item.evidence_ids) | {lock_declarations[item.id]})})
                if item.id in lock_declarations else item
                for item in normalized.components
            ]
            normalized = replace_run(normalized, components=components)
        if state.external is not None:
            normalized = apply_external_licenses(normalized, state.external)
        return apply_ai_asset_licenses(normalized)

    def rules(run: ScanRun) -> ScanRun:
        if not run.licenses:
            fail("rules_stage_not_connected", "License rules are not connected for this scan.", recoverable=True)
        return apply_license_rules(run)

    def ai_assist(run: ScanRun) -> ScanRun:
        return apply_ai_remediations(
            run,
            ai_provider,
            enabled=ai_enabled,
            timeout_seconds=float(ai_timeout_seconds),
        ).run

    def report(run: ScanRun) -> ScanRun:
        if state.consumer_result and state.consumer_result.ai_scan and state.consumer_result.ai_scan.errors:
            fail("ai_asset_scan_incomplete", "AI reference scanning was incomplete.", recoverable=True)
        if state.external is not None and state.external.errors:
            fail("external_scan_incomplete", "External scanning was incomplete.", recoverable=True)
        if run.errors:
            fail("scan_incomplete", "Some scan results are incomplete; review the recorded errors and coverage.", recoverable=True)
        return ScanRun.model_validate(run.model_dump(mode="python"))

    return PipelinePlan(
        steps=(
            PipelineStep(ScanStage.INGESTION, ingestion),
            PipelineStep(ScanStage.INVENTORY, inventory),
            PipelineStep(ScanStage.SCAN, scan),
            PipelineStep(ScanStage.NORMALIZE, normalize),
            PipelineStep(ScanStage.RULES, rules),
            PipelineStep(ScanStage.AI_ASSIST, ai_assist),
            PipelineStep(ScanStage.REPORT, report),
        ),
        notice_terminal_observer=notice_terminal_observer,
    )


__all__ = [
    "DependencyConsumerResult",
    "DependencyPlanState",
    "LaneResult",
    "READ_LIMITS",
    "ZERO_FINDINGS",
    "build_dependency_plan",
    "consume_dependencies",
    "fail",
    "is_pristine",
    "replace_run",
]
