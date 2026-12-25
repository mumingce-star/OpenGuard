"""Strict Pydantic v2 DTOs and JSON Schemas for OpenGuard policy & waiver governance."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hmac
import json
import math
import re
from urllib.parse import unquote
from typing import Annotated, Any, Literal

import jsonschema
from pydantic import Field, field_validator, model_validator

from app.assessment.engine import canonical_bytes, digest as canonical_digest
from app.domain.models import Ecosystem, _contains_absolute_path_fragment
from app.licenses.compatibility import (
    CompatibilityStatus,
    SUPPORTED_SPDX,
    canonicalize_compatibility_expression,
    normalize_target_license,
)
from app.licenses.compatibility_models import (
    CompatibilityComponentRef,
    CompatibilityUsageSummary,
)
from app.licenses.spdx import parse_license_expression
from app.p1.models import Hash, P1Model, P1ScanRef, Utc

POLICY_SCHEMA_VERSION = "openguard-policy/1"
POLICY_REGISTRY_SCHEMA_VERSION = "openguard-policy-registry/1"
WAIVER_EXPORT_SCHEMA_VERSION = "openguard-waivers/1"
WAIVER_REGISTRY_SCHEMA_VERSION = "openguard-waiver-registry/1"
POLICY_EVALUATION_SCHEMA_VERSION = "openguard-policy-evaluation/1"

MAX_POLICY_FILE_BYTES = 262_144
MAX_WAIVER_FILE_BYTES = 524_288
MAX_WAIVER_TTL_DAYS = 365

NON_WAIVABLE_RULES = frozenset({
    "SPDX_TEXT_CONFLICT",
    "AI_LICENSE_CONFLICT",
    "SOURCE_HEADER_CONFLICT",
    "UNSAFE_ARCHIVE_OR_PARTIAL_ERROR",
    "root_spdx_text_conflict",
})

_SUPPORTED_SPDX_SET = frozenset(SUPPORTED_SPDX)
_MULTILINE_FIELDS = frozenset({"description", "rationale", "reason", "comment"})
_PROSE_SLASH = re.compile(r"(?<=\S) +/ +(?=\S)")
_SENSITIVE = re.compile(r"(?i)(?:(?:api[_-]?key|secret|token|password)\s*[=:]|bearer\s+\S+)")
_RULE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
_POLICY_VERSION_ID_RE = re.compile(r"^pol_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_WAIVER_ID_RE = re.compile(r"^wav_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_SCAN_ID_RE = re.compile(
    r"^scn_(?:[0-9a-hjkmnp-tv-z]{26}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$"
)

PolicyAction = Literal["allow", "review_required", "deny"]
PolicyDecision = Literal["PASS", "WAIVED", "REVIEW_REQUIRED", "BLOCKED", "UNKNOWN"]
WaiverStatus = Literal["PENDING", "APPROVED", "REJECTED", "REVOKED", "EXPIRED"]
WaiverAction = Literal["REQUEST", "APPROVE", "REJECT", "REVOKE"]
WaiverDecisionChoice = Literal["APPROVE", "REJECT", "REVOKE"]

def validate_safe_text(value: str, *, max_length: int, field_name: str, allow_blank: bool = False) -> str:
    """Reject control characters, embedded absolute paths, URLs, and secret tokens."""
    if not isinstance(value, str):
        raise ValueError(f"{field_name}_invalid")
    stripped = value.strip()
    if not allow_blank and not stripped:
        raise ValueError(f"{field_name}_blank")
    if len(value) > max_length:
        raise ValueError(f"{field_name}_too_long")
    # Permit literal line breaks only in prose. Keep the original value for storage and hashing.
    checked = value.replace("\n", " ") if field_name in _MULTILINE_FIELDS else value
    for spelling in (checked, unquote(checked)):
        # A standalone slash between words is punctuation; real path tokens remain intact.
        if (not spelling.isprintable() or "\\" in spelling or "//" in spelling
                or spelling.startswith("~") or _SENSITIVE.search(spelling)
                or _contains_absolute_path_fragment(_PROSE_SLASH.sub(" ", spelling))):
            raise ValueError(f"{field_name}_unsafe")
    return value


def validate_exact_version(value: str, *, field_name: str = "version") -> str:
    """Require an exact non-wildcard package version string."""
    checked = validate_safe_text(value, max_length=120, field_name=field_name)
    trimmed = checked.strip()
    if trimmed != checked or any(ch.isspace() for ch in trimmed):
        raise ValueError(f"{field_name}_whitespace")
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.!_+\-]*", trimmed)
            or ".." in trimmed or trimmed.casefold() in {"latest", "release", "next"}
            or re.search(r"(?:^|\.)[xX](?:\.|$)", trimmed)):
        raise ValueError(f"{field_name}_not_exact")
    return trimmed


def _exact_package_name(value: str) -> str:
    name = validate_safe_text(value, max_length=200, field_name="package_name")
    if (any(ch.isspace() or ch in "*?[]%" for ch in name)
            or any(part in {"", ".", ".."} for part in name.split("/"))):
        raise ValueError("package_name_unsafe")
    return name


def parse_utc_iso(value: str, *, field_name: str = "timestamp") -> datetime:
    """Parse an explicit UTC ISO-8601 timestamp (Z or +00:00)."""
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field_name}_invalid")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)", value):
        raise ValueError(f"{field_name}_must_be_utc")
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as error:
        raise ValueError(f"{field_name}_invalid") from error
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError(f"{field_name}_must_be_utc")
    return parsed.astimezone(timezone.utc)


def format_utc_iso(dt: datetime) -> str:
    """Format a UTC datetime in canonical Z-suffixed ISO-8601 form."""
    utc_dt = dt.astimezone(timezone.utc)
    return utc_dt.isoformat().replace("+00:00", "Z")


def is_non_waivable_rule(rule_id: str) -> bool:
    """Return True if rule_id designates an unwaivable evidence or archive integrity finding."""
    upper = rule_id.strip().upper()
    return (
        rule_id in NON_WAIVABLE_RULES
        or upper in {"AI_LICENSE_CONFLICT", "SOURCE_HEADER_CONFLICT"}
        or "SPDX_TEXT_CONFLICT" in upper
        or "UNSAFE_ARCHIVE" in upper
        or upper.startswith("ARCHIVE_")
        or upper in {"ZIP_INGESTION_FAILED", "DIRECTORY_ENTRIES_SKIPPED", "GIT_ENTRY_UNSAFE"}
    )


class PolicyUsageCondition(P1Model):
    commercial: bool | None = None
    distributed: bool | None = None
    modified: bool | None = None
    network_service: bool | None = None


class PolicyLicenseRule(P1Model):
    rule_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,80}$")]
    action: PolicyAction
    licenses: Annotated[list[str], Field(min_length=1, max_length=50)]
    when_usage: PolicyUsageCondition = Field(default_factory=PolicyUsageCondition)
    rationale: Annotated[str, Field(min_length=1, max_length=500)]

    @field_validator("licenses")
    @classmethod
    def _validate_licenses(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for raw in values:
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError("invalid_policy_license")
            parsed = parse_license_expression(raw.strip())
            if not parsed.supported or parsed.operators or len(parsed.normalized_ids) != 1:
                raise ValueError("unsupported_policy_license")
            canonical = parsed.normalized_ids[0]
            if canonical not in _SUPPORTED_SPDX_SET:
                raise ValueError("unsupported_policy_license")
            if canonical not in seen:
                seen.add(canonical)
                normalized.append(canonical)
        return normalized

    @field_validator("rationale")
    @classmethod
    def _validate_rationale(cls, value: str) -> str:
        return validate_safe_text(value, max_length=500, field_name="rationale")


class PolicyPackageOverride(P1Model):
    override_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,80}$")]
    ecosystem: Ecosystem
    name: Annotated[str, Field(min_length=1, max_length=200)]
    version: Annotated[str, Field(min_length=1, max_length=120)]
    action: PolicyAction
    when_usage: PolicyUsageCondition = Field(default_factory=PolicyUsageCondition)
    rationale: Annotated[str, Field(min_length=1, max_length=500)]

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _exact_package_name(value)

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        return validate_exact_version(value, field_name="package_version")

    @field_validator("rationale")
    @classmethod
    def _validate_rationale(cls, value: str) -> str:
        return validate_safe_text(value, max_length=500, field_name="rationale")


AiAssetRiskTag = Literal["non_commercial", "research_only", "use_restriction", "undeclared_license",
                         "ai_license_conflict", "ai_lineage_license_mismatch"]
_AI_ASSET_RISK_TAGS = ("non_commercial", "research_only", "use_restriction", "undeclared_license",
                       "ai_license_conflict", "ai_lineage_license_mismatch")

SourceHeaderRuleTag = Literal[
    "source_header_conflict", "source_header_root_conflict", "source_header_unknown", "source_header_missing",
]
_SOURCE_HEADER_RULE_TAGS = (
    "source_header_conflict", "source_header_root_conflict", "source_header_unknown", "source_header_missing",
)

ContainerRiskTag = Literal[
    "unpinned_image", "dynamic_source_gap", "redistribution_notice", "unknown_base_image",
]
_CONTAINER_RISK_TAGS = (
    "unpinned_image", "dynamic_source_gap", "redistribution_notice", "unknown_base_image",
)


class SourceHeaderPolicyRule(P1Model):
    rule_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,80}$")]
    action: PolicyAction
    tags: list[SourceHeaderRuleTag] = Field(default_factory=list, max_length=4)
    licenses: list[str] = Field(default_factory=list, max_length=50)
    rationale: Annotated[str, Field(min_length=1, max_length=500)]

    @field_validator("rationale")
    @classmethod
    def _validate_rationale(cls, value: str) -> str:
        return validate_safe_text(value, max_length=500, field_name="rationale")

    @field_validator("licenses")
    @classmethod
    def _validate_licenses(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for raw in values:
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError("invalid_source_header_policy_license")
            parsed = parse_license_expression(raw.strip())
            if not parsed.supported or not parsed.tree:
                raise ValueError("unsupported_source_header_policy_license")
            canonical = canonicalize_compatibility_expression(raw.strip())
            if canonical not in seen:
                seen.add(canonical)
                normalized.append(canonical)
        return normalized

    @model_validator(mode="after")
    def _validate_selectors(self):
        if not self.tags and not self.licenses or len(set(self.tags)) != len(self.tags):
            raise ValueError("invalid_source_header_policy_selectors")
        return self


class ContainerPolicyRule(P1Model):
    rule_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,80}$")]
    action: PolicyAction
    base_families: list[str] = Field(default_factory=list, max_length=32)
    image_patterns: list[str] = Field(default_factory=list, max_length=32)
    risk_tags: list[ContainerRiskTag] = Field(default_factory=list, max_length=4)
    rationale: Annotated[str, Field(min_length=1, max_length=500)]

    @field_validator("rationale")
    @classmethod
    def _validate_rationale(cls, value: str) -> str:
        return validate_safe_text(value, max_length=500, field_name="rationale")

    @field_validator("image_patterns")
    @classmethod
    def _validate_image_patterns(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in values:
            text = validate_safe_text(raw, max_length=180, field_name="image_pattern").strip()
            if not text or any(ch.isspace() for ch in text):
                raise ValueError("invalid_container_image_pattern")
            if text not in seen:
                seen.add(text)
                cleaned.append(text)
        return cleaned

    @model_validator(mode="after")
    def _validate_selectors(self):
        from app.container_rules import supported_base_families

        allowed = supported_base_families() | {"UNKNOWN"}
        if (
            not (self.base_families or self.image_patterns or self.risk_tags)
            or len(set(self.base_families)) != len(self.base_families)
            or len(set(self.risk_tags)) != len(self.risk_tags)
            or any(f not in allowed for f in self.base_families)
        ):
            raise ValueError("invalid_container_policy_selectors")
        return self


class AiAssetPolicyRule(P1Model):
    rule_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,80}$")]
    action: PolicyAction
    license_ids: list[str] = Field(default_factory=list, max_length=20)
    risk_tags: list[AiAssetRiskTag] = Field(default_factory=list, max_length=6)
    rationale: Annotated[str, Field(min_length=1, max_length=500)]

    @field_validator("rationale")
    @classmethod
    def _validate_rationale(cls, value):
        return validate_safe_text(value, max_length=500, field_name="rationale")

    @model_validator(mode="after")
    def _validate_selectors(self):
        from app.ai_asset_rules import normalize_ai_license

        if (not self.license_ids and not self.risk_tags
                or len(set(self.license_ids)) != len(self.license_ids)
                or len(set(self.risk_tags)) != len(self.risk_tags)
                or any(normalize_ai_license(v) != v for v in self.license_ids)):
            raise ValueError("invalid_ai_asset_policy_selectors")
        return self


class OrganizationPolicyDocument(P1Model):
    schema_version: Literal["openguard-policy/1"] = POLICY_SCHEMA_VERSION
    policy_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,80}$")]
    name: Annotated[str, Field(min_length=1, max_length=120)]
    version: Annotated[str, Field(min_length=1, max_length=64)]
    description: str | None = Field(default=None, max_length=500)
    default_target_license: str | None = Field(default=None, max_length=100)
    rules: list[PolicyLicenseRule] = Field(default_factory=list, max_length=200)
    package_overrides: list[PolicyPackageOverride] = Field(default_factory=list, max_length=200)
    ai_asset_rules: list[AiAssetPolicyRule] | None = Field(default=None, max_length=100, exclude_if=lambda rules: rules is None)
    source_header_rules: list[SourceHeaderPolicyRule] | None = Field(default=None, max_length=100, exclude_if=lambda rules: rules is None)
    container_rules: list[ContainerPolicyRule] | None = Field(default=None, max_length=100, exclude_if=lambda rules: rules is None)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return validate_safe_text(value, max_length=120, field_name="policy_name").strip()

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        return validate_safe_text(value, max_length=64, field_name="policy_version").strip()

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_safe_text(value, max_length=500, field_name="description")

    @field_validator("default_target_license")
    @classmethod
    def _validate_target(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_target_license(validate_safe_text(value, max_length=100, field_name="target_license"))

    @model_validator(mode="after")
    def _validate_unique_ids(self) -> OrganizationPolicyDocument:
        rule_ids = [item.rule_id for item in self.rules]
        if len(rule_ids) != len(set(rule_ids)):
            raise ValueError("duplicate_rule_id")
        ai_ids = [item.rule_id for item in self.ai_asset_rules or ()]
        if len(ai_ids) != len(set(ai_ids)) or set(rule_ids).intersection(ai_ids):
            raise ValueError("duplicate_ai_asset_rule_id")
        sh_ids = [item.rule_id for item in self.source_header_rules or ()]
        if len(sh_ids) != len(set(sh_ids)) or set(rule_ids + ai_ids).intersection(sh_ids):
            raise ValueError("duplicate_source_header_rule_id")
        cnt_ids = [item.rule_id for item in self.container_rules or ()]
        if len(cnt_ids) != len(set(cnt_ids)) or set(rule_ids + ai_ids + sh_ids).intersection(cnt_ids):
            raise ValueError("duplicate_container_rule_id")
        override_ids = [item.override_id for item in self.package_overrides]
        if len(override_ids) != len(set(override_ids)) or set(rule_ids + ai_ids + sh_ids + cnt_ids).intersection(override_ids):
            raise ValueError("duplicate_override_id")
        return self


class PolicyVersionRecord(P1Model):
    version_id: Annotated[str, Field(pattern=r"^pol_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")]
    policy_id: str
    version: str
    name: str
    policy_sha256: Hash
    created_by: str
    created_at: Utc
    is_active: bool
    policy: OrganizationPolicyDocument


class PolicyVersionListResponse(P1Model):
    schema_version: Literal["openguard-policy-registry/1"] = POLICY_REGISTRY_SCHEMA_VERSION
    active_version_id: str | None
    versions: list[PolicyVersionRecord]


class PolicyExportBundle(P1Model):
    schema_version: Literal["openguard-policy-export/1"] = "openguard-policy-export/1"
    exported_at: Utc
    active_version_id: str | None
    versions: list[PolicyVersionRecord]
    bundle_sha256: Hash


class PolicyAuditEventView(P1Model):
    event_id: str
    kind: Literal["policy_version", "policy_activation", "waiver_event"]
    action: Literal["CREATE_VERSION", "ACTIVATE", "DEACTIVATE", "REQUEST", "APPROVE", "REJECT", "REVOKE"]
    actor: str
    occurred_at: Utc
    target_id: str | None
    target_label: str | None
    summary: str
    digest_sha256: Hash
    metadata: dict[str, str | None]


class PolicyAuditEvents(P1Model):
    schema_version: Literal["openguard-policy-audit-events/1"] = "openguard-policy-audit-events/1"
    total: int = Field(ge=0)
    limit: int = Field(ge=1, le=100)
    offset: int = Field(ge=0)
    has_more: bool
    items: list[PolicyAuditEventView]


class PolicyCreateRequest(P1Model):
    policy: OrganizationPolicyDocument
    created_by: Annotated[str, Field(min_length=1, max_length=80)]
    activate: bool = False

    @field_validator("created_by")
    @classmethod
    def _validate_actor(cls, value: str) -> str:
        return validate_safe_text(value, max_length=80, field_name="created_by").strip()


class PolicyActivateRequest(P1Model):
    version_id: str | None = None
    actor: Annotated[str, Field(min_length=1, max_length=80)]

    @field_validator("version_id")
    @classmethod
    def _validate_version_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _POLICY_VERSION_ID_RE.fullmatch(value):
            raise ValueError("invalid_policy_version_id")
        return value

    @field_validator("actor")
    @classmethod
    def _validate_actor(cls, value: str) -> str:
        return validate_safe_text(value, max_length=80, field_name="actor").strip()


class WaiverScopeBinding(P1Model):
    ecosystem: Ecosystem
    name: Annotated[str, Field(min_length=1, max_length=200)]
    version: Annotated[str, Field(min_length=1, max_length=120)]
    declared_license: Annotated[str, Field(min_length=1, max_length=1000)]
    rule_id: Annotated[str, Field(min_length=1, max_length=200)]
    usage: CompatibilityUsageSummary

    @field_validator("usage", mode="before")
    @classmethod
    def _strict_usage(cls, value):
        if isinstance(value, dict) and any(type(flag) is not bool for flag in value.values()):
            raise ValueError("invalid_waiver_usage")
        return value

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _exact_package_name(value)

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        return validate_exact_version(value, field_name="waiver_component_version")

    @field_validator("declared_license")
    @classmethod
    def _validate_declared_license(cls, value: str) -> str:
        checked = validate_safe_text(value, max_length=1000, field_name="declared_license").strip()
        parsed = parse_license_expression(checked)
        if not parsed.supported:
            raise ValueError("waiver_requires_declared_license")
        canonical = canonicalize_compatibility_expression(checked)
        if len(canonical) > 1000:
            raise ValueError("canonical_license_too_long")
        return canonical

    @field_validator("rule_id")
    @classmethod
    def _validate_rule_id(cls, value: str) -> str:
        checked = validate_safe_text(value, max_length=200, field_name="rule_id").strip()
        if not _RULE_ID_RE.fullmatch(checked) or is_non_waivable_rule(checked):
            raise ValueError("non_waivable_rule")
        return checked


class WaiverCreateRequest(P1Model):
    scan_id: str | None = Field(default=None, max_length=120)
    scope: WaiverScopeBinding
    requester: Annotated[str, Field(min_length=1, max_length=80)]
    reason: Annotated[str, Field(min_length=1, max_length=1000)]
    expires_at: str

    @field_validator("scan_id")
    @classmethod
    def _validate_scan_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _SCAN_ID_RE.fullmatch(value):
            raise ValueError("invalid_scan_id")
        return value

    @field_validator("requester")
    @classmethod
    def _validate_requester(cls, value: str) -> str:
        return validate_safe_text(value, max_length=80, field_name="requester").strip()

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        return validate_safe_text(value, max_length=1000, field_name="reason").strip()

    @field_validator("expires_at")
    @classmethod
    def _validate_expires_at(cls, value: str) -> str:
        parsed = parse_utc_iso(value, field_name="expires_at")
        return format_utc_iso(parsed)


class WaiverDecisionRequest(P1Model):
    decision: WaiverDecisionChoice
    actor: Annotated[str, Field(min_length=1, max_length=80)]
    comment: Annotated[str, Field(min_length=1, max_length=1000)]

    @field_validator("actor")
    @classmethod
    def _validate_actor(cls, value: str) -> str:
        return validate_safe_text(value, max_length=80, field_name="actor").strip()

    @field_validator("comment")
    @classmethod
    def _validate_comment(cls, value: str) -> str:
        return validate_safe_text(value, max_length=1000, field_name="comment").strip()


class WaiverEventRecord(P1Model):
    event_id: str
    seq: Annotated[int, Field(ge=1)]
    action: WaiverAction
    actor: str
    comment: str
    occurred_at: Utc
    event_sha256: Hash


class WaiverRecordView(P1Model):
    waiver_id: Annotated[str, Field(pattern=_WAIVER_ID_RE.pattern)]
    scan_id: str | None
    scope: WaiverScopeBinding
    requester: str
    approver: str | None
    reason: str
    expires_at: Utc
    created_at: Utc
    updated_at: Utc
    status: WaiverStatus
    record_sha256: Hash
    events: list[WaiverEventRecord]


class WaiverListResponse(P1Model):
    schema_version: Literal["openguard-waiver-registry/1"] = WAIVER_REGISTRY_SCHEMA_VERSION
    items: list[WaiverRecordView]
    total: Annotated[int, Field(ge=0)]


class WaiverExportEntry(P1Model):
    waiver_id: Annotated[str, Field(pattern=_WAIVER_ID_RE.pattern)]
    scan_id: str | None
    scope: WaiverScopeBinding
    requester: str
    approver: str
    reason: str
    expires_at: Utc
    approved_at: Utc
    record_sha256: Hash


class WaiverExportBundle(P1Model):
    schema_version: Literal["openguard-waivers/1"] = WAIVER_EXPORT_SCHEMA_VERSION
    exported_at: Utc
    bundle_sha256: Hash
    waivers: list[WaiverExportEntry]


class PolicyRefInfo(P1Model):
    version_id: str | None = None
    policy_id: str
    name: str
    version: str
    policy_sha256: Hash


class WaiversRefInfo(P1Model):
    waiver_count: Annotated[int, Field(ge=0)]
    active_count: Annotated[int, Field(ge=0)]
    bundle_sha256: Hash | None = None


class PolicyAppliedWaiver(P1Model):
    waiver_id: str
    requester: str
    approver: str
    reason: str
    expires_at: Utc


class PolicyNonWaivableBlock(P1Model):
    code: str
    waivable: Literal[False] = False
    resource_id: str | None = None
    file_path: str | None = None
    license_id: str | None = None
    rationale: str


class PolicyComponentDecision(P1Model):
    resource_id: str
    name: str
    version: str | None
    ecosystem: Ecosystem
    evidence_ids: list[str]
    declared_license: str | None
    baseline_status: CompatibilityStatus
    baseline_rule_id: str
    baseline_rationale: str
    pre_waiver_decision: PolicyDecision
    decision: PolicyDecision
    policy_source: Literal["package_override", "license_rule", "baseline"]
    policy_rule_id: str
    policy_rationale: str
    waived: bool
    waiver: PolicyAppliedWaiver | None = None


class PolicyPairwiseDecision(P1Model):
    license_a: str
    license_b: str
    baseline_status: Literal["CONDITIONAL", "REVIEW_REQUIRED", "INCOMPATIBLE"]
    rule_id: str
    decision: PolicyDecision
    rationale: str
    components_a: list[CompatibilityComponentRef]
    components_b: list[CompatibilityComponentRef]


class PolicyIgnoredWaiver(P1Model):
    waiver_id: str
    reason_code: Literal["expired", "status_not_approved", "scope_mismatch", "non_waivable_rule"]
    detail: str


class PolicyEvaluationCounts(P1Model):
    PASS: Annotated[int, Field(ge=0)]
    WAIVED: Annotated[int, Field(ge=0)]
    REVIEW_REQUIRED: Annotated[int, Field(ge=0)]
    BLOCKED: Annotated[int, Field(ge=0)]
    UNKNOWN: Annotated[int, Field(ge=0)]


class PolicyEvaluationSummary(P1Model):
    schema_version: Literal["openguard-policy-evaluation/1"] = POLICY_EVALUATION_SCHEMA_VERSION
    mode: Literal["none", "policy_only", "waivers_only", "policy_and_waivers"]
    policy_ref: PolicyRefInfo | None
    waivers_ref: WaiversRefInfo | None
    evaluated_at: Utc | None
    usage: CompatibilityUsageSummary
    overall_decision: PolicyDecision
    counts: PolicyEvaluationCounts
    non_waivable_blocks: list[PolicyNonWaivableBlock]
    component_decisions: list[PolicyComponentDecision]
    pairwise_decisions: list[PolicyPairwiseDecision]
    ignored_waivers: list[PolicyIgnoredWaiver]
    formal_effect: Literal["none"] = "none"
    model_calls: Literal[0] = 0
    limitations: list[str]


class AiAssetPolicyDecision(P1Model):
    resource_id: str
    asset_type: Literal["model", "dataset"]
    name: str
    declared_license: str
    baseline_risk: Literal["low", "review_required", "high"]
    decision: Literal["PASS", "REVIEW_REQUIRED", "BLOCKED"]
    matched_rule_ids: list[str] = Field(max_length=100)
    block_codes: list[str] = Field(max_length=5)
    rationale: str
    waivable: Literal[False] = False


class SourceHeaderPolicyDecision(P1Model):
    locator: str
    status: Literal["ok", "conflict", "root_conflict", "unknown", "missing"]
    declared_license: str | None = None
    decision: Literal["PASS", "REVIEW_REQUIRED", "BLOCKED"]
    matched_rule_ids: list[str] = Field(max_length=100)
    block_codes: list[str] = Field(max_length=5)
    rationale: str
    waivable: Literal[False] = False


class ContainerPolicyDecision(P1Model):
    image_id: str
    manifest_path: str
    stage_or_service: str
    image_ref: str
    base_family: str
    baseline_risk: Literal["low", "medium", "high", "review_required"]
    decision: Literal["PASS", "REVIEW_REQUIRED", "BLOCKED"]
    matched_rule_ids: list[str] = Field(max_length=100)
    block_codes: list[str] = Field(max_length=5)
    rationale: str
    waivable: Literal[False] = False


class PolicyLiveEvaluationSummary(PolicyEvaluationSummary):
    ai_asset_decisions: list[AiAssetPolicyDecision] | None = Field(
        default=None, max_length=4096, exclude_if=lambda rows: rows is None,
    )
    source_header_decisions: list[SourceHeaderPolicyDecision] | None = Field(
        default=None, max_length=5000, exclude_if=lambda rows: rows is None,
    )
    container_decisions: list[ContainerPolicyDecision] | None = Field(
        default=None, max_length=4096, exclude_if=lambda rows: rows is None,
    )


class PolicyEvaluationResponse(PolicyLiveEvaluationSummary):
    scan_ref: P1ScanRef


_USAGE_COND_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "commercial": {"type": ["boolean", "null"]},
        "distributed": {"type": ["boolean", "null"]},
        "modified": {"type": ["boolean", "null"]},
        "network_service": {"type": ["boolean", "null"]},
    },
}

POLICY_DOCUMENT_JSON_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["schema_version", "policy_id", "name", "version"],
    "properties": {
        "schema_version": {"const": POLICY_SCHEMA_VERSION},
        "policy_id": {"type": "string", "pattern": "^[A-Za-z0-9._-]{1,80}$"},
        "name": {"type": "string", "minLength": 1, "maxLength": 120},
        "version": {"type": "string", "minLength": 1, "maxLength": 64},
        "description": {"type": ["string", "null"], "maxLength": 500},
        "default_target_license": {"type": ["string", "null"], "maxLength": 100},
        "rules": {
            "type": "array",
            "maxItems": 200,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["rule_id", "action", "licenses", "rationale"],
                "properties": {
                    "rule_id": {"type": "string", "pattern": "^[A-Za-z0-9._-]{1,80}$"},
                    "action": {"enum": ["allow", "review_required", "deny"]},
                    "licenses": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 50,
                        "items": {"type": "string", "minLength": 1, "maxLength": 100},
                    },
                    "when_usage": _USAGE_COND_SCHEMA,
                    "rationale": {"type": "string", "minLength": 1, "maxLength": 500},
                },
            },
        },
        "ai_asset_rules": {
            "type": ["array", "null"],
            "maxItems": 100,
            "items": {
                "type": "object",
                "required": ["rule_id", "action", "rationale"],
                "additionalProperties": False,
                "properties": {
                    "rule_id": {"type": "string", "pattern": "^[A-Za-z0-9._-]{1,80}$"},
                    "action": {"enum": ["allow", "review_required", "deny"]},
                    "rationale": {"type": "string", "minLength": 1, "maxLength": 500},
                    "license_ids": {"type": "array", "maxItems": 20, "uniqueItems": True,
                                    "items": {"type": "string", "minLength": 1, "maxLength": 100}},
                    "risk_tags": {"type": "array", "maxItems": 6, "uniqueItems": True,
                                  "items": {"enum": list(_AI_ASSET_RISK_TAGS)}},
                },
            },
        },
        "source_header_rules": {
            "type": ["array", "null"],
            "maxItems": 100,
            "items": {
                "type": "object",
                "required": ["rule_id", "action", "rationale"],
                "additionalProperties": False,
                "properties": {
                    "rule_id": {"type": "string", "pattern": "^[A-Za-z0-9._-]{1,80}$"},
                    "action": {"enum": ["allow", "review_required", "deny"]},
                    "rationale": {"type": "string", "minLength": 1, "maxLength": 500},
                    "tags": {"type": "array", "maxItems": 4, "uniqueItems": True,
                             "items": {"enum": list(_SOURCE_HEADER_RULE_TAGS)}},
                    "licenses": {"type": "array", "maxItems": 50, "uniqueItems": True,
                                 "items": {"type": "string", "minLength": 1, "maxLength": 200}},
                },
            },
        },
        "container_rules": {
            "type": ["array", "null"],
            "maxItems": 100,
            "items": {
                "type": "object",
                "required": ["rule_id", "action", "rationale"],
                "additionalProperties": False,
                "properties": {
                    "rule_id": {"type": "string", "pattern": "^[A-Za-z0-9._-]{1,80}$"},
                    "action": {"enum": ["allow", "review_required", "deny"]},
                    "rationale": {"type": "string", "minLength": 1, "maxLength": 500},
                    "base_families": {"type": "array", "maxItems": 32, "uniqueItems": True,
                                      "items": {"type": "string", "minLength": 1, "maxLength": 80}},
                    "image_patterns": {"type": "array", "maxItems": 32, "uniqueItems": True,
                                       "items": {"type": "string", "minLength": 1, "maxLength": 180}},
                    "risk_tags": {"type": "array", "maxItems": 4, "uniqueItems": True,
                                  "items": {"enum": list(_CONTAINER_RISK_TAGS)}},
                },
            },
        },
        "package_overrides": {
            "type": "array",
            "maxItems": 200,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["override_id", "ecosystem", "name", "version", "action", "rationale"],
                "properties": {
                    "override_id": {"type": "string", "pattern": "^[A-Za-z0-9._-]{1,80}$"},
                    "ecosystem": {"enum": ["pypi", "npm", "golang", "cargo", "maven", "unknown"]},
                    "name": {"type": "string", "minLength": 1, "maxLength": 200},
                    "version": {"type": "string", "minLength": 1, "maxLength": 120},
                    "action": {"enum": ["allow", "review_required", "deny"]},
                    "when_usage": _USAGE_COND_SCHEMA,
                    "rationale": {"type": "string", "minLength": 1, "maxLength": 500},
                },
            },
        },
    },
}

WAIVER_BUNDLE_JSON_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["schema_version", "exported_at", "bundle_sha256", "waivers"],
    "properties": {
        "schema_version": {"const": WAIVER_EXPORT_SCHEMA_VERSION},
        "exported_at": {"type": "string", "pattern": "Z$"},
        "bundle_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "waivers": {
            "type": "array",
            "maxItems": 1000,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "waiver_id", "scan_id", "scope", "requester", "approver",
                    "reason", "expires_at", "approved_at", "record_sha256",
                ],
                "properties": {
                    "waiver_id": {"type": "string", "pattern": _WAIVER_ID_RE.pattern},
                    "scan_id": {"type": ["string", "null"], "maxLength": 120},
                    "scope": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["ecosystem", "name", "version", "declared_license", "rule_id", "usage"],
                        "properties": {
                            "ecosystem": {"enum": ["pypi", "npm", "golang", "cargo", "maven", "unknown"]},
                            "name": {"type": "string", "minLength": 1, "maxLength": 200},
                            "version": {"type": "string", "minLength": 1, "maxLength": 120},
                            "declared_license": {"type": "string", "minLength": 1, "maxLength": 1000},
                            "rule_id": {"type": "string", "minLength": 1, "maxLength": 200},
                            "usage": {
                                "type": "object",
                                "additionalProperties": False,
                                "required": ["commercial", "distributed", "modified", "network_service"],
                                "properties": {
                                    "commercial": {"type": "boolean"},
                                    "distributed": {"type": "boolean"},
                                    "modified": {"type": "boolean"},
                                    "network_service": {"type": "boolean"},
                                },
                            },
                        },
                    },
                    "requester": {"type": "string", "minLength": 1, "maxLength": 80},
                    "approver": {"type": "string", "minLength": 1, "maxLength": 80},
                    "reason": {"type": "string", "minLength": 1, "maxLength": 1000},
                    "expires_at": {"type": "string", "pattern": "Z$"},
                    "approved_at": {"type": "string", "pattern": "Z$"},
                    "record_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                },
            },
        },
    },
}

_POLICY_SCHEMA_VALIDATOR = jsonschema.Draft202012Validator(POLICY_DOCUMENT_JSON_SCHEMA)
_WAIVER_SCHEMA_VALIDATOR = jsonschema.Draft202012Validator(WAIVER_BUNDLE_JSON_SCHEMA)


def validate_policy_json_schema(payload: dict[str, Any]) -> None:
    _POLICY_SCHEMA_VALIDATOR.validate(payload)


def validate_waivers_json_schema(payload: dict[str, Any]) -> None:
    _WAIVER_SCHEMA_VALIDATOR.validate(payload)


def strict_json_object(raw: bytes, *, max_bytes: int) -> dict:
    """Decode bounded UTF-8 JSON without implicit duplicate or nonfinite values."""
    if not isinstance(raw, bytes) or not 0 < len(raw) <= max_bytes:
        raise ValueError("invalid_governance_size")

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate_json_key")
            result[key] = value
        return result

    def finite(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("nonfinite_json_number")
        return number

    try:
        parsed = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                            parse_float=finite, parse_constant=finite)
    except (ValueError, RecursionError):
        raise ValueError("invalid_governance_json") from None
    if not isinstance(parsed, dict):
        raise ValueError("invalid_governance_json_object")
    # A field normalizer must not remove control or private text before checks.
    pending = [("json_text", parsed)]
    while pending:
        field_name, value = pending.pop()
        if isinstance(value, str):
            validate_safe_text(value, max_length=max_bytes, field_name=field_name, allow_blank=True)
        elif isinstance(value, dict):
            for key, child in value.items():
                validate_safe_text(key, max_length=max_bytes, field_name="json_key", allow_blank=True)
                pending.append((key if key in _MULTILINE_FIELDS else "json_text", child))
        elif isinstance(value, list):
            pending.extend(("json_text", child) for child in value)
    return parsed


def _validate_wire(validator, payload):
    try:
        validator.validate(payload)
    except (jsonschema.ValidationError, RecursionError):
        raise ValueError("invalid_governance_schema") from None


def validated_policy_document(payload: dict) -> OrganizationPolicyDocument:
    _validate_wire(_POLICY_SCHEMA_VALIDATOR, payload)
    return OrganizationPolicyDocument.model_validate(payload)


def load_policy_document(raw: bytes) -> OrganizationPolicyDocument:
    return validated_policy_document(strict_json_object(raw, max_bytes=MAX_POLICY_FILE_BYTES))


def make_waiver_bundle(entries: list[dict], exported_at: str) -> WaiverExportBundle:
    """Hash the canonical exported fields; audit view hashes have a separate scope."""
    sealed = []
    for entry in sorted(entries, key=lambda entry: entry["waiver_id"]):
        validated = WaiverExportEntry.model_validate({**entry, "record_sha256": "0" * 64})
        row = validated.model_dump(mode="json", exclude={"record_sha256"})
        sealed.append({**row, "record_sha256": canonical_digest(row)})
    payload = {"schema_version": WAIVER_EXPORT_SCHEMA_VERSION, "exported_at": exported_at,
               "waivers": sealed}
    bundle = WaiverExportBundle.model_validate({**payload, "bundle_sha256": canonical_digest(payload)})
    # Apply the same limits and invariants as a CLI import.
    return load_waiver_bundle(waiver_bundle_bytes(bundle))


def waiver_bundle_bytes(bundle: WaiverExportBundle) -> bytes:
    return canonical_bytes(bundle.model_dump(mode="json"))


def load_waiver_bundle(raw: bytes) -> WaiverExportBundle:
    payload = strict_json_object(raw, max_bytes=MAX_WAIVER_FILE_BYTES)
    _validate_wire(_WAIVER_SCHEMA_VALIDATOR, payload)
    digest = payload.pop("bundle_sha256")
    if not hmac.compare_digest(digest, canonical_digest(payload)):
        raise ValueError("waiver_bundle_digest_mismatch")
    exported = parse_utc_iso(payload["exported_at"])
    ids = set()
    for row in payload["waivers"]:
        fields = {key: value for key, value in row.items() if key != "record_sha256"}
        if not hmac.compare_digest(row["record_sha256"], canonical_digest(fields)):
            raise ValueError("waiver_record_digest_mismatch")
        approved, expires = parse_utc_iso(row["approved_at"]), parse_utc_iso(row["expires_at"])
        if approved > exported or not timedelta(0) < expires - approved <= timedelta(days=MAX_WAIVER_TTL_DAYS):
            raise ValueError("invalid_waiver_dates")
        if row["waiver_id"] in ids:
            raise ValueError("duplicate_waiver_id")
        ids.add(row["waiver_id"])
        for key, limit in (("requester", 80), ("approver", 80), ("reason", 1000)):
            validate_safe_text(row[key], max_length=limit, field_name=key)
        if row["scan_id"] is not None and not _SCAN_ID_RE.fullmatch(row["scan_id"]):
            raise ValueError("invalid_scan_id")
    bundle = WaiverExportBundle.model_validate({**payload, "bundle_sha256": digest})
    if raw != waiver_bundle_bytes(bundle):
        raise ValueError("waiver_export_bytes_changed")
    return bundle


__all__ = [
    "canonical_digest",
    "strict_json_object",
    "load_policy_document",
    "validated_policy_document",
    "load_waiver_bundle",
    "waiver_bundle_bytes",
    "make_waiver_bundle",
    "MAX_POLICY_FILE_BYTES",
    "MAX_WAIVER_FILE_BYTES",
    "MAX_WAIVER_TTL_DAYS",
    "NON_WAIVABLE_RULES",
    "OrganizationPolicyDocument",
    "POLICY_DOCUMENT_JSON_SCHEMA",
    "POLICY_EVALUATION_SCHEMA_VERSION",
    "POLICY_REGISTRY_SCHEMA_VERSION",
    "POLICY_SCHEMA_VERSION",
    "PolicyAction",
    "PolicyActivateRequest",
    "PolicyAppliedWaiver",
    "PolicyComponentDecision",
    "PolicyCreateRequest",
    "PolicyDecision",
    "PolicyEvaluationCounts",
    "PolicyEvaluationResponse",
    "PolicyEvaluationSummary",
    "PolicyIgnoredWaiver",
    "PolicyLicenseRule",
    "PolicyNonWaivableBlock",
    "PolicyPackageOverride",
    "PolicyPairwiseDecision",
    "PolicyRefInfo",
    "PolicyUsageCondition",
    "PolicyVersionListResponse",
    "PolicyVersionRecord",
    "WAIVER_BUNDLE_JSON_SCHEMA",
    "WAIVER_EXPORT_SCHEMA_VERSION",
    "WAIVER_REGISTRY_SCHEMA_VERSION",
    "WaiverAction",
    "WaiverCreateRequest",
    "WaiverDecisionChoice",
    "WaiverDecisionRequest",
    "WaiverEventRecord",
    "WaiverExportBundle",
    "WaiverExportEntry",
    "WaiverListResponse",
    "WaiverRecordView",
    "WaiverScopeBinding",
    "WaiverStatus",
    "WaiversRefInfo",
    "format_utc_iso",
    "is_non_waivable_rule",
    "parse_utc_iso",
    "validate_exact_version",
    "validate_policy_json_schema",
    "validate_safe_text",
    "validate_waivers_json_schema",
]
