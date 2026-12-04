"""Bind explicit npm lock declarations to already mapped ZIP components."""

from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import math
import uuid
from dataclasses import dataclass
from datetime import datetime

from app.domain.models import Evidence, LicenseExpression, ProducerRef, ScanError, ScanRun, VerificationStatus
from app.ingestion import ReadOnlyScanSession
from app.licenses import normalize_license, parse_license_expression
from app.scanners import JavascriptP0MappingResult
from app.scanners.javascript_manifest import validate_npm_lock_bounds

_NAMESPACE = uuid.UUID("fd894c31-3dfa-5a9d-831d-7b332b80a4c1")
_MAX_FILE = 2 * 1024 * 1024
_PRODUCER = ProducerRef(type="parser", name="openguard.npm-lock-license", version="1")


@dataclass(frozen=True)
class ManifestLicenseBinding:
    component_id: str
    license: LicenseExpression
    evidence: Evidence


@dataclass(frozen=True)
class ManifestLicenseRejection:
    component_id: str
    code: str
    evidence: Evidence


_REJECTION_MESSAGES = {
    "npm_lock_license_invalid_value": "The lock file contains an empty or invalid license field.",
    "npm_lock_license_too_long": "The lock file license declaration exceeds 1000 characters.",
    "npm_lock_license_invalid_characters": "The lock file license declaration contains unsupported characters.",
    "npm_lock_license_unsupported": "The lock file license declaration is not a supported SPDX expression.",
    "npm_lock_license_conflict": "The lock file license declarations for this resource are not consistent.",
}


def _field_excerpt(value) -> str | None:
    # Evidence retains its locator and the full original file digest when the
    # JSON spelling (including quotes and escapes) exceeds the excerpt budget.
    excerpt = json.dumps(value, ensure_ascii=False)
    return excerpt if len(excerpt) <= 1000 else None


def _pairs(items: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _bounded(value: object, depth: int = 0) -> None:
    if depth > 32 or (type(value) is str and len(value) > 4096):
        raise ValueError("manifest limit")
    if type(value) is float and not math.isfinite(value):
        raise ValueError("non-finite JSON")
    if type(value) is dict:
        for key, item in value.items():
            _bounded(key, depth + 1)
            _bounded(item, depth + 1)
    elif type(value) is list:
        for item in value:
            _bounded(item, depth + 1)


def collect_manifest_licenses(
    session: ReadOnlyScanSession,
    mapping: JavascriptP0MappingResult | None,
    observed_at: datetime,
    *,
    total_read_budget: int,
    discovery_scope=None,
) -> tuple[tuple[ManifestLicenseBinding, ...], tuple[ManifestLicenseRejection, ...]]:
    """Read only during A2's callback; never infer a dependency's root license."""
    if mapping is None:
        return (), ()
    inventory = {item.relative_path: item for item in session.inventory.entries
                 if discovery_scope is None or discovery_scope.contains(item.relative_path)}
    # B1 reads each selected manifest once. All inventory bytes are a safe
    # upper bound; reserve every possible lock reread before touching A2.
    # Exceeding the shared budget poisons the session, so skip enrichment.
    prior_read_bound = sum(item.size_bytes for item in inventory.values())
    lock_read_bound = sum(
        item.size_bytes for path, item in inventory.items()
        if path.rsplit("/", 1)[-1] == "package-lock.json"
    )
    if prior_read_bound + lock_read_bound > total_read_budget or lock_read_bound > session.remaining_read_bytes:
        return (), ()
    evidence = {item.id: item for item in mapping.evidence}
    documents: dict[str, dict | None] = {}
    bindings: list[ManifestLicenseBinding] = []
    rejections: list[ManifestLicenseRejection] = []
    for component in mapping.components:
        rejected: list[ManifestLicenseRejection] = []
        candidates: list[ManifestLicenseBinding] = []
        token = ("node_modules/" + component.name).replace("~", "~0").replace("/", "~1")
        suffix = ":/packages/" + token + "/version"
        for evidence_id in component.evidence_ids:
            source = evidence.get(evidence_id)
            if source is None or not source.locator.endswith(suffix):
                continue
            path = source.locator[:-len(suffix)]
            entry = inventory.get(path)
            if (not path.endswith("package-lock.json") or entry is None
                    or source.content_hash is None or source.content_hash.value != entry.sha256):
                continue
            if path not in documents:
                documents[path] = None
                try:
                    data = session.read_bytes(path, max_bytes=_MAX_FILE)
                    if len(data) != entry.size_bytes or hashlib.sha256(data).hexdigest() != entry.sha256:
                        continue
                    document = json.loads(data.decode("utf-8"), object_pairs_hook=_pairs)
                    validate_npm_lock_bounds(document, _bounded)
                    if type(document) is dict and type(document.get("lockfileVersion")) is int and document["lockfileVersion"] in {2, 3}:
                        documents[path] = document
                except (ValueError, OSError, RecursionError):
                    continue
            document = documents[path]
            packages = document.get("packages") if document else None
            record = packages.get("node_modules/" + component.name) if type(packages) is dict else None
            if type(record) is not dict or ("name" in record and record["name"] != component.name):
                continue
            version = record.get("version")
            if (type(version) is not str or version.removeprefix("v") != component.version
                    or source.excerpt != json.dumps(version, ensure_ascii=False, separators=(",", ":"))):
                continue
            if "license" not in record:
                continue
            text = record["license"]
            if not isinstance(text, str) or not text:
                code = "npm_lock_license_invalid_value"
            elif len(text) > 1000:
                code = "npm_lock_license_too_long"
            elif not text.isascii() or not text.isprintable():
                code = "npm_lock_license_invalid_characters"
            elif not parse_license_expression(text).supported:
                code = "npm_lock_license_unsupported"
            else:
                code = None
            locator = source.locator.removesuffix("version") + "license"
            # The file digest and exact field locator identify even an unfit
            # declaration. Never put rejected raw values in diagnostic text.
            identity = [session.inventory.root_digest, locator, entry.sha256]
            if code is None:
                identity.append(text)
            item = Evidence.model_validate({
                **source.model_dump(mode="python"),
                "id": "evd_" + str(uuid.uuid5(_NAMESPACE, json.dumps(identity))),
                "locator": locator, "excerpt": _field_excerpt(text) if code is None else None, "producer": _PRODUCER,
                "observed_at": observed_at, "verification_status": VerificationStatus.PENDING,
            })
            if code is None:
                license_expression = normalize_license(text, [item])
                candidates.append(ManifestLicenseBinding(component.id, license_expression, item))
                continue
            rejected.append(ManifestLicenseRejection(component.id, code, item))
        expressions = {item.license.expression for item in candidates}
        if len(expressions) == 1 and not rejected:
            bindings.append(min(candidates, key=lambda item: item.evidence.id))
        elif candidates:
            rejected.extend(ManifestLicenseRejection(component.id, "npm_lock_license_conflict", b.evidence)
                            for b in candidates)
        rejections.extend(rejected)
    return tuple(bindings), tuple(rejections)


def apply_manifest_licenses(run: ScanRun, bindings: tuple[ManifestLicenseBinding, ...],
                           rejections: tuple[ManifestLicenseRejection, ...] = ()) -> ScanRun:
    if not bindings and not rejections:
        return ScanRun.model_validate(run.model_dump(mode="python"))
    by_component = {item.component_id: item for item in bindings}
    evidence = {item.id: item for item in run.evidence}
    rejected_evidence: dict[str, set[str]] = defaultdict(set)
    by_reason: dict[str, set[str]] = defaultdict(set)
    for gap in rejections:
        evidence[gap.evidence.id] = gap.evidence
        rejected_evidence[gap.component_id].add(gap.evidence.id)
        by_reason[gap.code].add(gap.evidence.id)
    errors = list(run.errors)
    errors.extend(ScanError(code=code, stage="normalize", recoverable=True, tool=_PRODUCER.name,
                            message=_REJECTION_MESSAGES[code], evidence_ids=sorted(ids))
                  for code, ids in sorted(by_reason.items()))
    components = []
    licenses = {}
    for component in run.components:
        if component.id in rejected_evidence:
            ids = sorted(set(component.evidence_ids) | rejected_evidence[component.id])
            component = component.model_copy(update={"evidence_ids": ids})
        binding = by_component.get(component.id)
        if binding:
            evidence[binding.evidence.id] = binding.evidence
            expression = binding.license
        else:
            expression = normalize_license("NOASSERTION", [evidence[key] for key in component.evidence_ids])
        licenses[expression.id] = expression
        components.append(component.model_copy(update={"license_expression_id": expression.id}))
    producers = {json.dumps(item.model_dump(mode="json"), sort_keys=True): item for item in run.provenance.tool_versions}
    producers[json.dumps(_PRODUCER.model_dump(mode="json"), sort_keys=True)] = _PRODUCER
    payload = run.model_dump(mode="python")
    payload.update(components=components, errors=errors, licenses=sorted(licenses.values(), key=lambda item: item.id),
                   evidence=sorted(evidence.values(), key=lambda item: (item.locator.encode(), item.id)),
                   summary=run.summary.model_copy(update={"evidence_count": len(evidence)}),
                   provenance=run.provenance.model_copy(update={"tool_versions": [producers[key] for key in sorted(producers)]}))
    return ScanRun.model_validate(payload)
