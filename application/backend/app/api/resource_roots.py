"""Project only directories and ownership supported by saved scan evidence."""

from collections import Counter, defaultdict
from pathlib import PurePosixPath

from app.api.models import ProjectRootCoverageView
from app.domain.models import EvidenceKind, ScanRun, ScanStage, VerificationStatus
from app.headless_scan_report import _safe_path
from app.p1.dependency_evidence import saved_dependency_path
from app.scan_report_safety import public_workbench_text
from app.scanners.modern_dependency_sources import modern_format
from app.scanners.ecosystem_coordinates import GRADLE_BUILD_FILES
from app.scanners.lock_graph import saved_lock_graph
from app.scanners.monorepo_discovery import (
    DISCOVERY_GAPS, PROJECT_MANIFESTS, PRODUCER, ROOT_INVENTORY_PRODUCER,
    application_manifest_paths, is_discovery_path, scoped_root_paths,
)


def _safe_project_path(path: str | None) -> str | None:
    return _safe_path(path) if public_workbench_text(path) is not None else None


def _saved_path(entry) -> str | None:
    if (entry.producer in (PRODUCER, ROOT_INVENTORY_PRODUCER) and entry.kind is EvidenceKind.FILE
            and entry.content_hash and entry.content_hash.algorithm == "sha256"
            and entry.verification_status is not VerificationStatus.REJECTED):
        return _safe_project_path(entry.locator)
    if (entry.producer.name == "openguard.dependency-observations.diagnostic" and entry.kind is EvidenceKind.FILE
            and entry.content_hash and entry.content_hash.algorithm == "sha256"
            and modern_format(entry.locator.rpartition("/")[2]) and entry.verification_status is VerificationStatus.PENDING):
        return _safe_project_path(entry.locator)
    return _safe_project_path(saved_dependency_path(entry))


def project_root_coverage(run: ScanRun) -> tuple[list[ProjectRootCoverageView], dict[str, str], bool]:
    root_paths = scoped_root_paths(run)
    bindings = root_paths if root_paths is not None else application_manifest_paths(run)
    roots = defaultdict(set)
    paths = {entry.id: _saved_path(entry) for entry in run.evidence}
    gaps = set()
    limits = False
    for error in run.errors:
        if error.stage not in {ScanStage.INGESTION, ScanStage.INVENTORY, ScanStage.SCAN}:
            continue
        limits |= error.code in DISCOVERY_GAPS
        gaps.update(PurePosixPath(paths[id_]).parent for id_ in error.evidence_ids if paths.get(id_))

    # Root bindings, parser-bound paths and the selected inventory each carry
    # different evidence. An omitted-candidate diagnostic cannot create a root.
    parsed_manifests = set()
    for entry in run.evidence:
        path = paths[entry.id]
        if path and entry.producer != PRODUCER and is_discovery_path(path):
            directory = PurePosixPath(path).parent.as_posix()
            roots[directory].add(path)
            if entry.producer != ROOT_INVENTORY_PRODUCER and _is_manifest(path):
                parsed_manifests.add(directory)
    root_components = defaultdict(list)
    component_roots = {}
    components = {component.id: component for component in run.components}
    for id_, raw_path in bindings.items():
        path = _safe_project_path(raw_path)
        if path is not None:
            directory = PurePosixPath(path).parent.as_posix()
            roots[directory].add(path)
            parsed_manifests.add(directory)
            root_components[directory].append(components[id_])
            component_roots[id_] = directory

    proven_ecosystems = defaultdict(set)
    owners = saved_lock_graph(run.components, run.evidence, run.project.root_digest).owners()
    for component in run.components:
        if component.id in bindings:
            continue
        directories = {
            PurePosixPath(paths[id_]).parent.as_posix()
            for id_ in component.evidence_ids if paths.get(id_)
        }
        if component.id in owners:
            directories = {directory or "." for directory in owners[component.id]}
        if len(directories) == 1 and (directory := next(iter(directories))) in roots:
            component_roots[component.id] = directory
            if component.ecosystem != "unknown":
                proven_ecosystems[directory].add(component.ecosystem)

    licenses = {license_.id: license_.expression for license_ in run.licenses}
    partial = set()
    for gap in gaps:
        for ancestor in (gap, *gap.parents):
            if ancestor.as_posix() in roots:
                partial.add(ancestor.as_posix())
                break
    counts = Counter(component_roots.values())
    licensed = Counter(
        directory for id_, directory in component_roots.items()
        if public_workbench_text(licenses.get(components[id_].license_expression_id))
        and licenses[components[id_].license_expression_id].strip().upper() not in {"UNKNOWN", "NOASSERTION", "NONE", ""}
    )
    findings = Counter(
        component_roots[item.resource_id] for item in run.findings
        if item.resource_kind == "component" and item.resource_id in component_roots
    )
    rows = []
    for directory, observed in sorted(roots.items()):
        candidates = root_components[directory]
        root = candidates[0] if len(candidates) == 1 else None
        manifests = sorted(path for path in observed if _is_manifest(path))
        ecosystems = {component.ecosystem for component in candidates}
        if not candidates:
            ecosystems.update(proven_ecosystems[directory])
            if any(PurePosixPath(path).name == "go.mod" for path in manifests):
                ecosystems.add("golang")
            if any(PurePosixPath(path).name in GRADLE_BUILD_FILES for path in manifests):
                ecosystems.add("maven")
        rows.append(ProjectRootCoverageView(
            root_id=root.id if root else None, root_path=directory,
            name=public_workbench_text(root.name if root else None, directory),
            ecosystem=next(iter(ecosystems)) if len(ecosystems) == 1 else None,
            manifest_paths=manifests, resource_count=counts[directory], licensed_resource_count=licensed[directory],
            unlicensed_resource_count=counts[directory] - licensed[directory], finding_count=findings[directory],
            status=("partial" if directory in partial else
                    "ok" if counts[directory] or directory in parsed_manifests else "unobserved"),
        ))
    return rows, dict(sorted(component_roots.items())), ROOT_INVENTORY_PRODUCER in run.provenance.tool_versions and not limits


def _is_manifest(path: str) -> bool:
    name = PurePosixPath(path).name
    return (name in PROJECT_MANIFESTS or (name.startswith("requirements") and name.endswith(".txt"))
            or modern_format(name) is not None)
