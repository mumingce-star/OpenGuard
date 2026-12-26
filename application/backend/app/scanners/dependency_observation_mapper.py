"""Map sealed lock/SBOM observations to existing P0 objects without admission.

Graph edges stay private until A/Sol approve a public graph mapping. Component
identity includes the document and instance, so workspaces never merge by name.
"""
from __future__ import annotations

import json
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from app.ai_asset_facts import BOM_PRODUCER
from app.ai_bom import LICENSE, LINEAGE, TYPE
from app.container_bom import IMAGE_REF as CONTAINER_IMAGE_REF
from app.scan_report_safety import contains_credentials, public_workbench_text
from app.domain.models import (
    AIAsset, Component, DetectionMethod, Evidence, EvidenceKind, HashValue,
    ProducerRef, ProducerType, VerificationStatus,
)
from app.ingestion import ReadOnlyScanSession
from app.ingestion.inventory import Inventory, InventoryEntry
from .dependency_observations import MAX_BYTES, Edge, Gap, RootObservation, read_dependency_observations, relative_path
from .ecosystem_coordinates import MANIFEST_FORMATS, MULTI_ECOSYSTEMS, exact_purl
from .modern_dependency_sources import PYTHON_LOCKS, modern_format, modern_line_location
from .lock_graph import make_lock_edge, scoped_pnpm

_NAMESPACE = uuid.UUID("1e91b3a5-47bb-45aa-aeb1-b06f837f92ef")
_MULTI_FORMATS = {
    "go.mod": "go-mod", "go.sum": "go-sum", "Cargo.toml": "cargo-toml",
    "Cargo.lock": "cargo-lock", "pom.xml": "maven-pom", "gradle.lockfile": "gradle-lock",
}
_FORMATS_BY_NAME = {
    **_MULTI_FORMATS,
    "uv.lock": "uv",
    "poetry.lock": "poetry",
    "pdm.lock": "pdm",
    "Pipfile.lock": "pipfile",
    "package-lock.json": "npm-v1",
    "npm-shrinkwrap.json": "npm-v1",
    "bom.json": "cyclonedx-json",
    "bom.xml": "cyclonedx-xml",
}
_FORMATS_BY_SUFFIX = (
    (".cdx.json", "cyclonedx-json"),
    (".cdx.xml", "cyclonedx-xml"),
    (".spdx.json", "spdx-json"),
    (".spdx", "spdx-tag-value"),
)
_READ_BATCH_LIMIT = 4096


@dataclass(frozen=True)
class ObservationMapping:
    components: tuple[Component, ...]
    evidence: tuple[Evidence, ...]
    edges: tuple[Edge, ...]
    gaps: tuple[Gap, ...]
    status: str
    format: str = ""
    source_path: str = ""
    source_sha256: str = ""
    root: RootObservation | None = None
    ai_assets: tuple[AIAsset, ...] = ()
    license_fields: tuple[tuple[str, str, Evidence], ...] = ()


_GO_SUBJECT_SOURCES = {
    "go-mod": "manifest", "go-sum": "lock",
    "cyclonedx-json": "sbom", "cyclonedx-xml": "sbom",
    "spdx-json": "sbom", "spdx-tag-value": "sbom",
}


def coalesce_go_subjects(components: list[Component], documents: tuple[ObservationMapping, ...]) -> list[Component]:
    """Anchor compatible sealed observations to the require entry in their own module directory.

    The underlying document-specific nodes, graph edges and original evidence remain
    intact. Only the component list of a newly built scan uses the shared identity.
    """
    groups: dict[tuple[str, str], list[tuple[str, Component]]] = defaultdict(list)
    uncertain_dirs = set()
    for doc in documents:
        source = _GO_SUBJECT_SOURCES.get(doc.format)
        if source is None:
            continue
        directory = doc.source_path.rpartition("/")[0]
        # Absent SBOM edges do not affect package identity. Unverified locations,
        # inconsistent PURLs, replacements and malformed documents can affect it.
        if any(gap.code != "dependency_graph_not_provided" for gap in doc.gaps):
            uncertain_dirs.add(directory)
        for item in doc.components:
            if item.ecosystem == "golang" or (source == "sbom" and item.ecosystem == "unknown"):
                groups[directory, item.name].append((source, item))

    anchors = {}
    absorbed = set()
    for (directory, name), rows in groups.items():
        sources = {source for source, _ in rows}
        if directory in uncertain_dirs or "manifest" not in sources or len(rows) < 2 or len(rows) != len(sources):
            continue
        anchor = next(item for source, item in rows if source == "manifest")
        coordinate = ("golang", name, anchor.version)
        if any(item.ecosystem != "golang" or item.version != anchor.version
               or exact_purl(item.purl) != coordinate or item.license_expression_id is not None
               for _, item in rows):
            continue
        ids = sorted({eid for _, item in rows for eid in item.evidence_ids})
        anchors[anchor.id] = anchor.model_copy(update={"evidence_ids": ids})
        absorbed.update(item.id for _, item in rows if item.id != anchor.id)
    return [anchors.get(item.id, item) for item in components if item.id not in absorbed]


@dataclass(frozen=True)
class _SealedDocument:
    inventory: Inventory
    raw: bytes

    def read_bytes(self, path: str, *, max_bytes: int) -> bytes:
        if path != self.inventory.entries[0].relative_path or len(self.raw) > max_bytes:
            raise ValueError("inventory_entry_invalid")
        return self.raw


def _rejected_mapping(entry, format, root, observed_at, reason):
    identity = uuid.uuid5(_NAMESPACE, f"{root}:{entry.relative_path}:{entry.sha256}:document")
    evidence = Evidence(
        id=f"evd_{identity}", kind=EvidenceKind.FILE, locator=entry.relative_path,
        content_hash=HashValue(algorithm="sha256", value=entry.sha256),
        detected_by=DetectionMethod.MANIFEST_PARSER,
        producer=ProducerRef(type=ProducerType.PARSER, name="openguard.dependency-observations.diagnostic",
                             version="b58/1", config_digest=HashValue(algorithm="sha256", value=root)),
        observed_at=observed_at, verification_status=VerificationStatus.PENDING,
    )
    return ObservationMapping((), (evidence,), (), (Gap(reason, entry.relative_path),), "partial",
                              format, entry.relative_path, entry.sha256)


def collect_dependency_observations(
    session: ReadOnlyScanSession,
    observed_at: datetime,
    *,
    remaining_budget: int,
    reserve_for_existing_root: int = 0,
    discovery_scope=None,
    skipped: list[ObservationMapping] | None = None,
) -> tuple[ObservationMapping, ...]:
    """Keep unread entries out of the returned Python lock observations."""
    available = min(remaining_budget, session.remaining_read_bytes)
    inventory = session.inventory
    selected: list[tuple[InventoryEntry, str]] = []
    mappings = []
    rejected_count = 0
    def priority(entry):
        name = entry.relative_path.rsplit("/", 1)[-1]
        return name not in PYTHON_LOCKS and _extended(name), entry.relative_path

    entries = sorted(inventory.entries, key=priority)
    for entry in entries:
        if discovery_scope is not None and not discovery_scope.contains(entry.relative_path):
            continue
        name = entry.relative_path.rsplit("/", 1)[-1]
        format = _FORMATS_BY_NAME.get(name)
        if format is None:
            format = modern_format(name)
        if format is None:
            format = next((kind for suffix, kind in _FORMATS_BY_SUFFIX if name.endswith(suffix)), None)
        if format is None:
            continue
        try:
            relative_path(entry.relative_path)
        except ValueError:
            continue
        new_format = _extended(name)
        budget = available - reserve_for_existing_root if new_format else available
        if not 0 < entry.size_bytes <= min(MAX_BYTES, budget):
            diagnostics = skipped if name in PYTHON_LOCKS else mappings
            if new_format and diagnostics is not None and rejected_count < 64:
                reason = "input_limit_exceeded" if not 0 < entry.size_bytes <= MAX_BYTES else "read_budget_exhausted"
                diagnostics.append(_rejected_mapping(entry, format, inventory.root_digest, observed_at, reason))
                rejected_count += 1
            continue
        selected.append((entry, format))
        available -= entry.size_bytes

    for start in range(0, len(selected), _READ_BATCH_LIMIT):
        batch = selected[start:start + _READ_BATCH_LIMIT]
        paths = tuple(entry.relative_path for entry, _ in batch)
        raw_by_path = session.read_many_bytes(paths, max_bytes=MAX_BYTES)
        for entry, format in batch:
            path = entry.relative_path
            document = _SealedDocument(Inventory((entry,), inventory.root_digest), raw_by_path[path])
            try:
                mapping = map_sealed_dependency_document(
                    document, path, format=format, observed_at=observed_at,
                    allow_nested_root=discovery_scope is not None, discovery_scope=discovery_scope,
                )
            except ValueError as error:
                if not _extended(entry.relative_path.rsplit("/", 1)[-1]):
                    continue
                reason = str(error)
                if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", reason):
                    reason = "invalid_document"
                mapping = _rejected_mapping(entry, format, inventory.root_digest, observed_at, reason)
            if (_extended(entry.relative_path.rsplit("/", 1)[-1]) and mapping.gaps
                    and not any(item.locator == path for item in mapping.evidence)):
                diagnostic = _rejected_mapping(entry, format, inventory.root_digest, observed_at, mapping.gaps[0].code)
                mapping = replace(mapping, evidence=(*mapping.evidence, *diagnostic.evidence))
            mappings.append(mapping)
    return tuple(mappings)


def _extended(filename: str) -> bool:
    return filename in _MULTI_FORMATS or modern_format(filename) is not None


def map_sealed_dependency_document(session, path: str, *, format: str,
                                   observed_at: datetime, allow_nested_root: bool = False,
                                   discovery_scope=None) -> ObservationMapping:
    root = session.inventory.root_digest
    if type(root) is not str or not re.fullmatch(r"[0-9a-f]{64}", root):
        raise ValueError("invalid_root_digest")
    if (type(observed_at) is not datetime or observed_at.tzinfo is None
            or observed_at.utcoffset() != timezone.utc.utcoffset(observed_at)):
        raise ValueError("observation_time_not_utc")
    result = read_dependency_observations(session, path, format=format, allow_nested_root=allow_nested_root)
    importers = {}
    if result.importers:
        result, importers = scoped_pnpm(result, discovery_scope)
    def identifier(prefix, key):
        material = json.dumps([root, path, result.source_sha256, result.format, key], separators=(",", ":"))
        return f"{prefix}_{uuid.uuid5(_NAMESPACE, material)}"
    components, evidence, gaps, identities = [], [], list(result.gaps), {}
    ai_assets = []
    ai_nodes = {node.instance_id for node in result.nodes if TYPE in dict(node.metadata)}
    container_nodes = {node.instance_id for node in result.nodes if CONTAINER_IMAGE_REF in dict(node.metadata)}
    kind = result.format.split("/", 1)[0]
    license_fields = []
    virtual = {n.instance_id for n in result.nodes if kind == "uv" and n.source_kind == "virtual"}
    source_kind = ("sbom" if result.format.startswith(("cyclonedx-", "spdx-"))
                   else "manifest" if kind in MANIFEST_FORMATS else "lock")
    format_ecosystems = {
        "uv": "pypi", "poetry": "pypi", "pdm": "pypi", "pipfile": "pypi", "npm-lock": "npm",
        "pnpm": "npm", "yarn": "npm", "requirements-lock": "pypi", "constraints-txt": "pypi",
        "go-mod": "golang", "go-sum": "golang", "cargo-toml": "cargo", "cargo-lock": "cargo",
        "maven-pom": "maven", "gradle-lock": "maven", "gradle-build": "maven",
    }
    for node in result.nodes:
        if kind in {"uv", "poetry", "pipfile", "composer-json", "composer-lock", "nuget-lock", "vcpkg"} and (
            not public_workbench_text(node.name) or node.version and not public_workbench_text(node.version)
            or contains_credentials(node.locator)
        ):
            gaps.append(Gap("coordinate_withheld", path))
            continue
        if len(node.name) > 200 or node.version is not None and len(node.version) > 200 or len(node.locator) > 2048:
            gaps.append(Gap("component_contract_limit", node.locator)); continue
        if node.instance_id in container_nodes:
            continue
        if node.instance_id in ai_nodes:
            metadata = dict(node.metadata)
            name = public_workbench_text(node.name, "BOM AI 资产")
            observed = [("type", metadata[TYPE])]
            if LICENSE in metadata:
                observed.append(("reported_license", metadata[LICENSE]))
            for edge in json.loads(metadata.get(LINEAGE,"[]")):
                target = public_workbench_text(edge["target_ref"])
                if target:
                    observed.append((edge["kind"], target))
            ids = []
            for i, (field,value) in enumerate(observed):
                evidence_id = identifier("evd", [node.locator, "ai-bom", i])
                evidence.append(Evidence(
                    id=evidence_id,kind="manifest_field",locator=path,
                    excerpt=json.dumps({"field":field,"value":value},ensure_ascii=False,separators=(",",":")),
                    content_hash={"algorithm":"sha256","value":result.source_sha256},
                    detected_by="manifest_parser",producer=BOM_PRODUCER,
                    observed_at=observed_at,verification_status="pending",
                ))
                ids.append(evidence_id)
            ai_assets.append(AIAsset(id=identifier("ast",node.instance_id),asset_type=metadata[TYPE],name=name,
                                     version=public_workbench_text(node.version),provider="sbom",
                                     evidence_ids=ids,detected_by=["manifest_parser"],confidence=0.8))
            continue
        component_id, evidence_id = identifier("cmp", node.instance_id), identifier("evd", node.locator)
        line = int(node.locator.rsplit("#L", 1)[1]) if result.format.startswith("spdx-tag-value/") else None
        modern_line = modern_line_location(node.locator)
        purl_type = node.purl.partition("/")[0].removeprefix("pkg:") if node.purl else "unknown"
        ecosystem = format_ecosystems.get(kind, purl_type if purl_type in MULTI_ECOSYSTEMS | {"pypi", "npm"} else "unknown")
        excerpt = json.dumps(node.excerpt, ensure_ascii=False) if node.excerpt is not None else None
        if node.metadata and node.instance_id not in virtual and (kind != "uv" or discovery_scope is not None):
            excerpt = json.dumps(dict(node.metadata), ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        if excerpt and (len(excerpt) > 1000 or contains_credentials(excerpt) or re.search(r"(?i)(?:api[_-]?key|secret|token|password)\s*[=:]", excerpt)):
            gaps.append(Gap("selector_excerpt_withheld", node.locator))
            excerpt = None
        evidence.append(Evidence(
            id=evidence_id, kind=EvidenceKind.FILE if line else EvidenceKind.MANIFEST_FIELD,
            locator=path if line else node.locator, start_line=modern_line[1] if modern_line else line,
            end_line=modern_line[2] if modern_line else line, excerpt=excerpt,
            content_hash=HashValue(algorithm="sha256", value=result.source_sha256),
            detected_by=DetectionMethod.MANIFEST_PARSER,
            producer=ProducerRef(type=ProducerType.PARSER, name=f"openguard.dependency-observations.{source_kind}",
                                 version="b58/1", config_digest=HashValue(algorithm="sha256", value=root)),
            observed_at=observed_at, verification_status=VerificationStatus.PENDING,
        ))
        # A uv virtual workspace member is an importer, never a library.
        if node.instance_id in virtual:
            if dict(node.metadata).get("virtual_path") == ".":
                importers[node.instance_id] = path.rpartition("/")[0]
            else:
                gaps.append(Gap("uv_workspace_scope_unbound", node.locator))
            continue
        identities[node.instance_id] = component_id
        base_evidence = evidence[-1]
        ids = [evidence_id]
        for locator, fields in node.occurrences:
            if len(locator) > 2048 or contains_credentials(locator):
                gaps.append(Gap("component_contract_limit", path))
                continue
            extra_id = identifier("evd", locator)
            metadata = json.dumps(dict(fields), ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            if len(metadata) > 1000 or contains_credentials(metadata):
                gaps.append(Gap("selector_excerpt_withheld", locator))
                metadata = None
            evidence.append(Evidence.model_validate({**base_evidence.model_dump(), "id": extra_id,
                                                     "locator": locator, "excerpt": metadata}))
            ids.append(extra_id)
        if node.declared_license is not None and kind == "composer-lock":
            locator = node.locator + "/license"
            value = json.dumps(node.declared_license, ensure_ascii=False)
            license_fields.append((component_id, node.declared_license, Evidence.model_validate({
                **base_evidence.model_dump(), "id": identifier("evd", locator), "locator": locator,
                "excerpt": value if len(value) <= 1000 else None,
            })))
        components.append(Component(
            id=component_id, name=node.name, version=node.version, ecosystem=ecosystem,
            purl=node.purl, evidence_ids=ids, detected_by=[DetectionMethod.MANIFEST_PARSER],
            confidence=1.0,  # Exact parsed field, not authorization or runtime confidence.
        ))
    edges = []
    for edge in result.edges:
        if edge.parent in ai_nodes or edge.child in ai_nodes or edge.parent in container_nodes or edge.child in container_nodes:
            continue
        if edge.child in virtual or edge.parent in virtual and edge.parent not in importers:
            continue
        if edge.child not in identities or edge.parent not in identities and edge.parent not in importers:
            gaps.append(Gap("mapped_edge_endpoint_missing", edge.locator))
        else:
            parent = identities.get(edge.parent)
            child = identities[edge.child]
            if parent is not None:
                edges.append(Edge(parent, child, edge.locator))
            if kind in {"pnpm", "yarn"} or (discovery_scope is not None and kind in {
                "uv", "poetry", "composer-lock", "nuget-lock",
            }):
                sealed = make_lock_edge(
                    identifier("evd", [edge.parent, edge.child, edge.locator]), edge.locator, result,
                    parent, child, importers.get(edge.parent), root, observed_at,
                )
                if sealed:
                    evidence.append(sealed)
                else:
                    gaps.append(Gap("lock_edge_location_unverified", path))
    if (not components and result.root is None and not gaps and
            kind in {"uv", "pipfile", "poetry", "nuget-lock", "composer-lock", "composer-json", "vcpkg"}):
        gaps.append(Gap("no_external_dependency_recorded", path))
    return ObservationMapping(tuple(components), tuple(evidence), tuple(edges),
                              tuple(sorted(set(gaps))), "partial" if gaps else "complete",
                              format, result.source_path, result.source_sha256, result.root, tuple(ai_assets),
                              tuple(license_fields))
