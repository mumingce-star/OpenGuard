"""Deterministic, evidence-bound CycloneDX 1.5 and SPDX 2.3 projections."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import timezone
from hashlib import sha256
import json
import re
from typing import Literal
from urllib.parse import quote, unquote
from uuid import NAMESPACE_URL, uuid5

from packaging.licenses import InvalidLicenseExpression, canonicalize_license_expression
from packaging.utils import InvalidName, canonicalize_name

from app.domain.models import ComponentType, ScanRun, VerificationStatus
from app.headless_scan_report import _safe_path, _safe_text
from app.licenses.spdx import parse_license_expression
from app.p1.dependency_evidence import _fact, _source
from app.scanners.dependency_observations import (
    MAX_BYTES, MAX_EDGES, MAX_NODES, parse_cyclonedx_json, parse_spdx_json,
)
from app.scanners.ecosystem_coordinates import MULTI_ECOSYSTEMS, coordinate_key, exact_purl, sbom_name
from app.scanners.javascript_manifest import _name as valid_npm_name
from app.scanners.monorepo_discovery import application_manifest_paths, scoped_root_paths
from app.scanners.lock_graph import saved_lock_graph
from app.scanners.modern_dependency_sources import modern_format

SbomFormat = Literal["cyclonedx", "spdx"]
FORMATS = ("cyclonedx", "spdx")
LIMIT_ERROR = "sbom_export_limit_exceeded"
_CDX_SCHEMA = "http://cyclonedx.org/schema/bom-1.5.schema.json"
_DOCUMENT = "SPDXRef-DOCUMENT"
_UNAVAILABLE = "NOASSERTION"
_INFORMATIONAL_GAPS = {"component_locations_not_verified", "version_missing", "dependency_graph_not_provided"}
_PURL = re.compile(r"pkg:(npm|pypi)/([^?#\s]+)@([^@/?#\s]+)")


class SbomExportError(ValueError):
    """Stable, path-free export failure."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class _Part:
    ref: str
    name: str
    version: str | None
    purl: str | None
    ecosystem: str
    component_type: ComponentType
    directories: tuple[str, ...]
    manifests: tuple[str, ...]
    sources: tuple[str, ...]
    declaration: str | None
    expression: str | None
    formats: tuple[str, ...] = ()

    @property
    def root(self) -> bool:
        return self.component_type is ComponentType.APPLICATION

    @property
    def spdx_id(self) -> str:
        return "SPDXRef-" + self.ref


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _safe_label(value, fallback=None):
    checked = _safe_text(value)
    if checked is not None and checked.strip():
        return checked
    return fallback


def _license(declaration):
    text = _safe_label(declaration)
    if text is None or text.strip().upper() in {"NONE", _UNAVAILABLE}:
        return None, None
    scanned = parse_license_expression(text)
    candidate = scanned.expression if scanned.supported else text
    # LicenseRef without the actual extracted-license record has no definition
    # in this BOM. Retain the text as a declaration, never assert an expression.
    if re.search(r"(?:LicenseRef|DocumentRef)-", candidate, re.I):
        return text, None
    try:
        # Use the already pinned packaging SPDX catalog for valid identifiers
        # outside the scanner's deliberately smaller normalization set.
        return text, canonicalize_license_expression(candidate)
    except InvalidLicenseExpression:
        return text, None


def _purl(component, name, version):
    recorded = _safe_label(component.purl)
    ecosystem = component.ecosystem
    if version is None or recorded is None or ecosystem == "unknown":
        return None
    if ecosystem in MULTI_ECOSYSTEMS:
        if exact_purl(recorded) != (ecosystem, name, version) or sbom_name(ecosystem, name, None) != name:
            return None
        return f"{coordinate_key(ecosystem, name)}@{quote(version, safe='')}"
    match = _PURL.fullmatch(recorded)
    if match is None or ecosystem != match[1] or re.search(r"%(?![a-fA-F0-9]{2})", recorded):
        return None
    try:
        observed, observed_version = (unquote(token, errors="strict") for token in match.groups()[1:])
        if observed_version != version:
            return None
        if ecosystem == "pypi":
            name = canonicalize_name(name, validate=True)
            observed = canonicalize_name(observed, validate=True)
        elif not valid_npm_name(name):
            return None
    except (UnicodeDecodeError, InvalidName):
        return None
    if observed != name:
        return None
    return f"pkg:{ecosystem}/{quote(name, safe='/')}@{quote(version, safe='')}"


def _directory(path: str) -> str:
    return path.rpartition("/")[0]


def _scope(component, facts, roots, directories):
    if component.id in roots:
        manifest = roots[component.id]
        return (_directory(manifest),), (manifest,), ("manifest",)
    paths, manifests, sources = set(), set(), set()
    for identifier in component.evidence_ids:
        fact = facts.get(identifier)
        if fact is None or fact.entry.verification_status is VerificationStatus.REJECTED:
            continue
        if fact.source != "unknown":
            sources.add(fact.source)
        path = _safe_path(fact.path)
        if path is None or fact.sha256 is None:
            continue
        directory = _directory(path)
        if fact.source == "sbom":
            # Match the closest known root. An unowned nested SBOM is
            # provenance, not evidence for an invented root dependency.
            known = [root for root in directories if root == directory or (root and path.startswith(root + "/"))]
            if not known:
                continue
            directory = max(known, key=len)
        if fact.source == "manifest":
            manifests.add(path)
        paths.add(directory)
    return tuple(sorted(paths)), tuple(sorted(manifests)), tuple(sorted(sources))


def _parts(run, graph):
    roots = {key: safe for key, path in (scoped_root_paths(run) or application_manifest_paths(run)).items()
             if (safe := _safe_path(path)) is not None}
    directories = {_directory(path) for path in roots.values()}
    facts = {entry.id: _fact(entry, _source(entry)) for entry in run.evidence}
    licenses = {item.id: item.expression for item in run.licenses}
    result = []
    owners = graph.owners()
    for component in run.components:
        scopes, manifests, sources = _scope(component, facts, roots, directories)
        if component.id in owners:
            scopes = tuple(sorted(owners[component.id]))
        formats = tuple(sorted({kind for eid in component.evidence_ids
                                if (fact := facts.get(eid)) and fact.path and fact.sha256
                                and fact.entry.verification_status is not VerificationStatus.REJECTED
                                and (kind := modern_format(fact.path.rpartition("/")[2]))}))
        name = _safe_label(component.name, "Redacted component")
        version = _safe_label(component.version)
        declaration, expression = _license(licenses.get(component.license_expression_id))
        coordinate = [component.id, component.ecosystem, component.component_type, name, version, scopes]
        ref = "component-" + sha256(_json(coordinate).encode()).hexdigest()
        part = _Part(ref, name, version, _purl(component, name, version), component.ecosystem, component.component_type,
                     scopes, manifests, sources, declaration, expression, formats)
        result.append((component.id, part))
    return dict(sorted(result, key=lambda row: (
        row[1].directories[0] if len(row[1].directories) == 1 else "",
        row[1].ecosystem, row[1].component_type, row[1].name, row[1].version or "", row[0],
    )))


def _edges(parts, graph):
    roots = defaultdict(list)
    for part in parts.values():
        if part.root:
            for directory in part.directories:
                roots[directory, part.ecosystem].append(part.ref)
    edges = {(matches[0], part.ref) for identifier, part in parts.items() if not part.root
             and identifier not in graph.nodes for directory in part.directories
             if len(matches := roots[directory, part.ecosystem]) == 1}
    edges.update((parts[parent].ref, parts[child].ref) for parent, child in graph.library_edges)
    edges.update((matches[0], parts[child].ref) for directory, child in graph.direct
                 if len(matches := roots[directory, parts[child].ecosystem]) == 1)
    return sorted(edges)


def _properties(part):
    values = {"openguard:ecosystem": part.ecosystem, "openguard:component_type": part.component_type}
    if len(part.directories) == 1:
        values["openguard:root_dir"] = part.directories[0]
    elif part.directories:
        values["openguard:root_dirs"] = _json(part.directories)
    if len(part.manifests) == 1:
        values["openguard:manifest_path"] = part.manifests[0]
    elif part.manifests:
        values["openguard:manifest_paths"] = _json(part.manifests)
    if part.sources:
        values["openguard:sources"] = _json(part.sources)
    if part.formats:
        values["openguard:source_formats"] = _json(part.formats)
    return values


def _cdx_properties(values):
    return [{"name": name, "value": value} for name, value in values.items()]


def _cdx_part(part):
    # CycloneDX 1.5 has no runtime or unknown enum. Keep the saved P0 type
    # in its own property so the wire category cannot erase that boundary.
    kind = {ComponentType.RUNTIME: "platform", ComponentType.UNKNOWN: "library"}.get(
        part.component_type, part.component_type.value,
    )
    values = {"bom-ref": part.ref, "type": kind, "name": part.name, "properties": _cdx_properties(_properties(part))}
    if part.ecosystem == "maven" and part.purl:
        values["group"] = part.name.partition(":")[0]
    if part.version is not None:
        values["version"] = part.version
    if part.purl is not None:
        values["purl"] = part.purl
    if part.expression is not None:
        values["licenses"] = [{"expression": part.expression}]
    elif part.declaration is not None:
        values["licenses"] = [{"license": {"name": part.declaration}}]
    return values


def _cyclonedx(parts, edges, tool_version, name, timestamp, facts, identity):
    roots = [part for part in parts if part.root]
    primary = roots[0] if len(roots) == 1 else None
    primary_scope = primary.directories[0] if primary and primary.directories else ""
    if primary and any(directory != primary_scope for part in parts for directory in part.directories):
        primary = None
    root = _cdx_part(primary) if primary else {
        "type": "application", "bom-ref": "snapshot-" + identity, "name": name,
        "properties": [{"name": "openguard:role", "value": "aggregate_scan_snapshot"}],
    }
    components = [_cdx_part(part) for part in parts if part is not primary]
    dependencies = {root["bom-ref"]: []}
    dependencies.update({part.ref: [] for part in parts})
    for parent, child in edges:
        dependencies[parent].append(child)
    return {
        "$schema": _CDX_SCHEMA, "bomFormat": "CycloneDX", "specVersion": "1.5",
        "serialNumber": "urn:uuid:" + str(uuid5(NAMESPACE_URL, identity)), "version": 1,
        "metadata": {"timestamp": timestamp, "tools": [{"name": "OpenGuard", "version": tool_version}],
                     "component": root, "properties": _cdx_properties(facts)},
        "components": components,
        "dependencies": [{"ref": ref, "dependsOn": children} for ref, children in sorted(dependencies.items())],
    }


def _spdx_part(part):
    result = {
        "SPDXID": part.spdx_id, "name": part.name, "downloadLocation": _UNAVAILABLE, "filesAnalyzed": False,
        "licenseDeclared": part.expression or _UNAVAILABLE, "licenseConcluded": _UNAVAILABLE,
        "copyrightText": _UNAVAILABLE,
    }
    if part.version is not None:
        result["versionInfo"] = part.version
    if part.purl:
        result["externalRefs"] = [{"referenceCategory": "PACKAGE-MANAGER", "referenceType": "purl",
                                   "referenceLocator": part.purl}]
    properties = _properties(part)
    if part.declaration and part.expression is None:
        properties["openguard:source_license_label"] = part.declaration
    result["comment"] = _json(properties)
    return result


def _spdx(parts, edges, tool_version, name, timestamp, facts, identity):
    roots = [part.spdx_id for part in parts if part.root] or [part.spdx_id for part in parts]
    relationships = [
        {"spdxElementId": _DOCUMENT, "relationshipType": "DESCRIBES", "relatedSpdxElement": root}
        for root in roots
    ] + [
        {"spdxElementId": "SPDXRef-" + parent, "relationshipType": "DEPENDS_ON", "relatedSpdxElement": "SPDXRef-" + child}
        for parent, child in edges
    ]
    slug = re.sub("[^A-Za-z0-9.-]+", "-", name).strip(".-")[:80] or "snapshot"
    return {
        "spdxVersion": "SPDX-2.3", "dataLicense": "CC0-1.0", "SPDXID": _DOCUMENT, "name": name,
        "documentNamespace": f"https://openguard.local/spdx/{slug}-{identity[:16]}",
        "creationInfo": {"creators": [f"Tool: OpenGuard-{tool_version}"], "created": timestamp},
        "packages": [_spdx_part(part) for part in parts], "documentDescribes": roots,
        "relationships": relationships, "comment": _json(facts),
    }


def _verify_roundtrip(document, raw, format, edges):
    if len(raw) > MAX_BYTES:
        raise SbomExportError(LIMIT_ERROR)
    if format == "cyclonedx":
        packages = [document["metadata"]["component"], *document["components"]]
        expected = {p["bom-ref"]: (p["name"], p.get("version"), p.get("purl")) for p in packages}
        parser = parse_cyclonedx_json
    else:
        packages = document["packages"]
        expected = {p["SPDXID"]: (p["name"], p.get("versionInfo"),
                                  p["externalRefs"][0]["referenceLocator"] if "externalRefs" in p else None)
                    for p in packages}
        edges = [("SPDXRef-" + a, "SPDXRef-" + b) for a, b in edges]
        parser = parse_spdx_json
    if len(packages) > MAX_NODES or len(edges) > MAX_EDGES:
        raise SbomExportError(LIMIT_ERROR)
    try:
        observed = parser(raw)
    except ValueError as exc:
        if str(exc) in {"input_limit_exceeded", "graph_limit_exceeded", "structure_limit_exceeded"}:
            raise SbomExportError(LIMIT_ERROR) from None
        raise SbomExportError("sbom_export_invalid") from None
    if (
        len(observed.nodes) != len(packages)
        or {n.instance_id: (n.name, n.version, n.purl) for n in observed.nodes} != expected
        or [(e.parent, e.child) for e in observed.edges] != edges
        or any(g.code not in _INFORMATIONAL_GAPS for g in observed.gaps)
    ):
        raise SbomExportError("sbom_export_invalid")


def export_sbom(run: ScanRun, format: SbomFormat, *, tool_version: str, scan_mode: str = "not-recorded") -> bytes:
    """Serialize and verify a single complete BOM, without looking up files or time."""
    if format not in FORMATS:
        raise SbomExportError("invalid_sbom_format")
    if len(run.components) > MAX_NODES:
        raise SbomExportError(LIMIT_ERROR)
    graph = saved_lock_graph(run.components, run.evidence, run.project.root_digest)
    by_id = _parts(run, graph)
    parts = list(by_id.values())
    edges = _edges(by_id, graph)
    name = _safe_label(run.project.name, "OpenGuard snapshot")
    version = _safe_label(tool_version, "0.0.0")
    timestamp = (run.finished_at or run.created_at).astimezone(timezone.utc)
    facts = {
        "openguard:input_sha256": run.provenance.input_digest.value,
        "openguard:scan_status": run.status.value, "openguard:scan_mode": _safe_label(scan_mode, "not-recorded"),
    }
    if run.project.root_digest is None:
        facts["openguard:root_digest_status"] = "unavailable"
    else:
        facts["openguard:root_digest"] = run.project.root_digest.value
    stamp = timestamp.isoformat().replace("+00:00", "Z")
    signature = [facts, name, stamp, version, [_cdx_part(part) for part in parts], edges]
    identity = sha256(_json(signature).encode()).hexdigest()
    if format == "cyclonedx":
        document = _cyclonedx(parts, edges, version, name, stamp, facts, identity)
    else:
        if len(edges) + (sum(part.root for part in parts) or len(parts)) > MAX_EDGES:
            raise SbomExportError(LIMIT_ERROR)
        spdx_time = timestamp.isoformat(timespec="seconds").replace("+00:00", "Z")
        document = _spdx(parts, edges, version, name, spdx_time, facts, identity)
    raw = (_json(document) + "\n").encode()
    _verify_roundtrip(document, raw, format, edges)
    return raw
