"""Validate a local openguard-cli-scan/3 document before using its decisions."""

from __future__ import annotations

import json
import math
import re
from typing import Literal
from urllib.parse import unquote

from pydantic import Field, ValidationError

from app.domain.models import Ecosystem, _contains_absolute_path_fragment
from app.headless_scan_report import SCHEMA_VERSION, _safe_locator, _safe_path
from app.licenses.compatibility_models import CompatibilityUsageSummary, LicenseCompatibilityResponse
from app.p1.models import Hash, P1Model
from app.policy.models import PolicyLiveEvaluationSummary
from app.scan_report_safety import contains_credentials
from app.scanners.modern_dependency_sources import modern_format
from app.scanners.ecosystem_coordinates import extension_identity

MAX_BASELINE_FILE_BYTES = 16 * 1024 * 1024
_MAX_DEPTH = 32
_PROSE_SLASH = re.compile(r"(?<=\S) +/ +(?=\S)")
_PATH_FIELDS = {"file_path", "manifest_path", "root_dir"}
_GATE = Literal["conflict", "copyleft", "partial", "incompatible", "policy"]


class _Input(P1Model):
    kind: Literal["directory", "zip"]
    name: str
    sha256: Hash
    root_digest: Hash
    excluded_dirs: list[str]
    scan_mode: Literal["monorepo", "single-root"] | None = None


class _Scan(P1Model):
    status: Literal["completed", "partial"]
    usage: CompatibilityUsageSummary
    component_count: int = Field(ge=0)
    root_package_count: int = Field(ge=0)
    ecosystem_counts: dict[Ecosystem, int]
    conflict_count: int = Field(ge=0)
    copyleft_count: int = Field(ge=0)
    incompatible_count: int = Field(ge=0)
    review_required_count: int = Field(ge=0)
    gap_count: int = Field(ge=0)
    policy_blocked_count: int = Field(ge=0)
    policy_review_count: int = Field(ge=0)
    policy_waived_count: int = Field(ge=0)


class _Evidence(P1Model):
    evidence_id: str = Field(min_length=1)
    file_path: str | None
    locator: str | None
    source_sha256: Hash | None


class _Coordinate(P1Model):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    version: str | None
    ecosystem: Ecosystem
    purl: str | None
    package_type: Literal["composer", "nuget", "generic"] | None = None
    declared_license: str | None
    root_dir: str | None = None
    manifest_path: str | None = None


class _Component(_Coordinate):
    component_type: Literal["application", "library", "framework", "runtime", "unknown"]
    sources: list[Literal["manifest", "lock", "sbom", "unknown"]]
    evidence: list[_Evidence]


class _Root(_Coordinate):
    evidence_ids: list[str]


class _Side(P1Model):
    resource_id: str
    version: str | None
    evidence: list[_Evidence]


class _Conflict(P1Model):
    name: str
    ecosystem: Ecosystem
    status: Literal["confirmed", "incomplete", "ambiguous", "pending", "candidate"]
    declaration: _Side | None
    lock: _Side | None


class _RootCheck(P1Model):
    file_path: str
    sha256: Hash
    text_license: str | None
    copyleft_family: str | None
    root_package_id: str | None
    declared_license: str | None
    spdx_text_conflict: bool
    support_state: str


class _Copyleft(P1Model):
    source: Literal["declared_license", "root_license_text", "spdx_text_conflict"]
    severity: Literal["strong", "weak"]
    license_id: str = Field(min_length=1)
    resource_id: str | None = None
    file_path: str | None = None


class _Diagnostic(P1Model):
    code: str = Field(min_length=1)
    stage: str = Field(min_length=1)
    message: str
    evidence_ids: list[str]
    evidence: list[_Evidence] = Field(default_factory=list)


class _Compatibility(LicenseCompatibilityResponse):
    scan_ref: None = None


class _Gate(P1Model):
    fail_on: list[_GATE]
    triggered: list[_GATE]
    exit_code: Literal[0, 1]


class _AiFindingLocation(P1Model):
    file_path: str
    evidence_id: str
    sha256: Hash | None
    start_line: int | None
    end_line: int | None


class _AiFinding(P1Model):
    code: Literal["AI_LICENSE_CONFLICT","AI_LINEAGE_LICENSE_MISMATCH","AI_LICENSE_HIGH_RISK","AI_LICENSE_UNDECLARED"]
    asset_id: str
    asset_type: Literal["model","dataset"]
    name: str
    license_id: str
    message: str
    locations: list[_AiFindingLocation] = Field(max_length=4096)


class _AiReport(P1Model):
    schema_version: Literal["openguard-ai-compliance/1"]
    summary: dict[str,int]
    findings: list[_AiFinding] = Field(max_length=16384)
    usage: dict[Literal["commercial","training","redistributed_assets","distributed"],bool | None]


class _Baseline(P1Model):
    schema_version: Literal[SCHEMA_VERSION]
    input: _Input
    scan: _Scan
    root_packages: list[_Root]
    components: list[_Component]
    conflicts: list[_Conflict]
    root_license_checks: list[_RootCheck]
    copyleft_findings: list[_Copyleft]
    license_compatibility: _Compatibility
    policy_evaluation: PolicyLiveEvaluationSummary
    diagnostics: list[_Diagnostic]
    policy: _Gate
    baseline_diff: dict | None = None
    context_warnings: list[dict] | None = None
    ai_compliance: _AiReport | None = None
    source_headers: dict | None = None
    container_compliance: dict | None = None


def _unique(pairs):
    document = {}
    for key, value in pairs:
        if key in document:
            raise ValueError("duplicate_baseline_key")
        document[key] = value
    return document


def _finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non_finite_baseline_number")
    return number


def _plain(value):
    line = value.replace("\n", " ")
    for _ in range(5):
        if (line and not line.isprintable()) or "\\" in line or "//" in line or line.startswith("~") or (
            _contains_absolute_path_fragment(_PROSE_SLASH.sub(" ", line))
        ):
            return False
        decoded = unquote(line)
        if decoded == line:
            return not contains_credentials(value)
        line = decoded
    return False


def _check_values(value, depth=0, name="", owner=None):
    if depth > _MAX_DEPTH:
        raise ValueError("baseline_nesting")
    if isinstance(value, dict):
        for key, child in value.items():
            if not _plain(key):
                raise ValueError("unsafe_baseline_key")
            _check_values(child, depth + 1, key, value)
    elif isinstance(value, list):
        for item in value:
            _check_values(item, depth + 1, name, owner)
    elif isinstance(value, str):
        if name == "locator":
            if owner is not None and "file_path" in owner:
                safe = _safe_locator(owner.get("file_path"), value) == value
            else:
                safe = _safe_path(value) == value
        elif name in _PATH_FIELDS or name == "excluded_dirs":
            safe = (name == "root_dir" and not value) or _safe_path(value) == value
        else:
            safe = _plain(value)
        if not safe:
            raise ValueError("unsafe_baseline_value")


def load_baseline_report(raw: bytes) -> dict:
    """Accept the historical scan projection without forwarding untrusted extras."""
    if not 0 < len(raw) <= MAX_BASELINE_FILE_BYTES:
        raise ValueError("invalid_baseline_size")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_float=_finite, parse_constant=_finite)
    _check_values(data)
    try:
        parsed = _Baseline.model_validate(data, strict=True)
    except ValidationError:
        raise ValueError("invalid_baseline_schema") from None
    for coordinate in (*parsed.root_packages, *parsed.components):
        if coordinate.package_type is not None and (
                coordinate.ecosystem != "unknown" or
                extension_identity(coordinate.purl, coordinate.name, coordinate.version) != coordinate.package_type):
            raise ValueError("invalid_baseline_coordinate")
    components = {row.id for row in parsed.components}
    if (len(components) != len(parsed.components) or any(root.id not in components for root in parsed.root_packages)
            or parsed.scan.component_count != len(components) or parsed.scan.root_package_count != len(parsed.root_packages)):
        raise ValueError("invalid_baseline_components")
    for diagnostic in parsed.diagnostics:
        allowed = set(diagnostic.evidence_ids)
        for ref in diagnostic.evidence:
            if (ref.evidence_id not in allowed or not ref.file_path or not ref.locator
                    or ref.source_sha256 is None or not modern_format(ref.file_path.rpartition("/")[2])):
                raise ValueError("invalid_diagnostic_reference")
            allowed.remove(ref.evidence_id)
    roots = {row.id for row in parsed.root_packages}
    if any(row.root_package_id is not None and row.root_package_id not in roots for row in parsed.root_license_checks):
        raise ValueError("invalid_baseline_root_reference")
    if any((row.source == "declared_license" and row.resource_id not in components)
           or (row.source in {"root_license_text", "spdx_text_conflict"} and not row.file_path) for row in parsed.copyleft_findings):
        raise ValueError("invalid_baseline_copyleft_reference")
    if any(row.resource_id not in components for row in (*parsed.license_compatibility.target_assessments,
                                                         *parsed.policy_evaluation.component_decisions)):
        raise ValueError("invalid_baseline_risk_reference")
    if data["input"].get("scan_mode") is None:
        data["input"].pop("scan_mode", None)
    return {key: value for key, value in data.items() if key not in {"baseline_diff", "context_warnings"}}
