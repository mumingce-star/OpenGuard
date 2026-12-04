"""Report V2 1.2's immutable, account-scoped governance observation."""
from __future__ import annotations

from app.scanners.monorepo_discovery import root_license_directories, safe_root_license_path, scoped_root_paths

from collections import Counter
from typing import Annotated, Literal

from pydantic import Field, model_validator

from app.domain.models import ComponentType, ScanStatus, SourceType
from app.licenses.compatibility import (
    ROOT_LICENSE_LIMIT, _MAX_MATRIX_LICENSES, _component_license_text,
    _component_ref, _usage_flags, build_root_license_checks, canonicalize_compatibility_expression, normalize_target_license,
)
from app.licenses.compatibility_models import CompatibilityUsageSummary, LicenseCompatibilityResponse
from app.licenses.spdx import parse_license_expression
from app.p2.material_claims_contract import TextLicense
from app.policy.engine import evaluate_policy, scan_compatibility_baselines
from app.policy.models import PolicyEvaluationSummary, format_utc_iso, parse_utc_iso
from app.policy.store import PolicyStoreError

from .models import Hash, P1AssessmentRef, P1Model, P1ScanRef, REPORT_GOVERNANCE_SNAPSHOT_SCHEMA, Text, Utc
from .report_v2_dependency_evidence import MAX_REPORT_ITEMS, ReportItemCapacityError
from .report_v2_integrity import canonical

IMMUTABILITY_NOTE = "此归档固定了创建时的兼容矩阵、组织策略版本与豁免快照。后续策略变更、豁免撤回或到期均不改变本报告。"


class GovernanceSourceError(RuntimeError):
    def __init__(self, reason="report_governance_source_unavailable"):
        super().__init__(reason)
        self.reason = reason


class RootLicenseCheck(P1Model):
    file_path: Text
    sha256: Hash
    text_license: TextLicense
    copyleft_family: str | None
    root_package_id: str | None
    declared_license: str | None
    spdx_text_conflict: bool
    support_state: Literal["UNKNOWN"]


class ArchivedWaiver(P1Model):
    waiver_id: Text
    status: Literal["applied", "ignored"]
    reason: Text
    approver: Text
    expires_at: Utc
    reason_code: Literal["expired", "status_not_approved", "scope_mismatch", "non_waivable_rule"] | None


class GovernanceProvenance(P1Model):
    policy_source: Literal["active", "explicit", "none"]
    policy_version_id: Annotated[str, Field(pattern=r"^pol_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")] | None
    policy_sha256: Hash | None
    policy_title: str | None
    requested_target_license: str | None
    applied_waiver_ids: list[Text]
    ignored_waiver_ids: list[Text]
    waiver_snapshot_count: Annotated[int, Field(strict=True, ge=0)]
    waiver_audit: list[ArchivedWaiver]
    immutability_note: Literal[IMMUTABILITY_NOTE]


class P1ReportGovernanceSnapshot(P1Model):
    schema_version: Literal["openguard-report-v2-governance-snapshot/1"]
    scan_ref: P1ScanRef
    assessment_ref: P1AssessmentRef
    captured_at: Utc
    usage: CompatibilityUsageSummary
    root_license_checks: list[RootLicenseCheck]
    license_compatibility: dict
    policy_evaluation: PolicyEvaluationSummary
    governance_provenance: GovernanceProvenance

    @model_validator(mode="after")
    def validate_frozen_facts(self):
        parse_utc_iso(self.captured_at)
        if (self.scan_ref.scan_id, self.scan_ref.facts_hash) != (self.assessment_ref.scan_id, self.assessment_ref.facts_hash):
            raise ValueError("report_governance_binding")
        raw = self.license_compatibility
        if "scan_ref" in raw:
            raise ValueError("report_governance_compatibility")
        typed = LicenseCompatibilityResponse.model_validate({**raw, "scan_ref": self.scan_ref})
        if canonical(typed.model_dump(mode="json", exclude={"scan_ref"})) != canonical(raw):
            raise ValueError("report_governance_compatibility")
        policy, provenance = self.policy_evaluation, self.governance_provenance
        if self.usage != typed.usage or self.usage != policy.usage:
            raise ValueError("report_governance_usage")
        requested = provenance.requested_target_license
        if (normalize_target_license(requested) != requested or (requested is not None) != (typed.target.source == "explicit")
                or (requested is not None and typed.target.license != requested)):
            raise ValueError("report_governance_target")
        if self.scan_ref.status not in (ScanStatus.COMPLETED, ScanStatus.PARTIAL):
            raise ValueError("report_governance_scan_status")
        if typed.matrix.truncated:
            raise ValueError("report_governance_truncated")
        if len(typed.matrix.cells) != len(typed.matrix.licenses) ** 2:
            raise ValueError("report_governance_matrix")
        for i, cell in enumerate(typed.matrix.cells):
            if (cell.row, cell.col) != divmod(i, len(typed.matrix.licenses)):
                raise ValueError("report_governance_matrix")
        counts = Counter(row.status for row in typed.target_assessments)
        if (typed.summary.dependency_count != len(typed.target_assessments)
                or counts != +Counter(typed.summary.target_counts.model_dump())):
            raise ValueError("report_governance_compatibility_counts")
        pair_counts = typed.summary.pairwise_counts.model_dump()
        n = len(typed.matrix.licenses)
        visible_pairs = Counter(pair.status for pair in typed.pairwise_conflicts)
        if (typed.summary.unique_license_count != n or sum(pair_counts.values()) != n * (n - 1) // 2
                or any(visible_pairs[key] != pair_counts[key] for key in ("CONDITIONAL", "INCOMPATIBLE", "REVIEW_REQUIRED"))
                or any(getattr(typed.summary, key.lower() + "_count") != counts[key] + pair_counts[key] for key in pair_counts)):
            raise ValueError("report_governance_pair_counts")
        decisions = Counter(row.decision for row in policy.component_decisions)
        decisions.update(row.decision for row in policy.pairwise_decisions)
        decisions["BLOCKED"] += len(policy.non_waivable_blocks)
        if decisions != Counter(policy.counts.model_dump()):
            raise ValueError("report_governance_policy_counts")
        applied = {}
        for row in policy.component_decisions:
            if row.waived != (row.decision == "WAIVED") or row.waived != (row.waiver is not None):
                raise ValueError("report_governance_waiver_decision")
            if row.waiver:
                applied[row.waiver.waiver_id] = row.waiver
        ignored = {row.waiver_id: row.reason_code for row in policy.ignored_waivers}
        if (provenance.applied_waiver_ids != sorted(applied) or provenance.ignored_waiver_ids != sorted(ignored)
                or len(ignored) != len(policy.ignored_waivers) or applied.keys() & ignored.keys()):
            raise ValueError("report_governance_waiver_ids")
        ref = policy.policy_ref
        actual_policy = provenance.policy_version_id, provenance.policy_sha256, provenance.policy_title
        if ((provenance.policy_source == "none") != (ref is None)
                or actual_policy != ((ref.version_id, ref.policy_sha256, ref.name) if ref else (None, None, None))):
            raise ValueError("report_governance_policy_source")
        bundle = policy.waivers_ref
        expected_mode = {(False, False): "none", (True, False): "policy_only",
                         (False, True): "waivers_only", (True, True): "policy_and_waivers"}[bool(ref), bool(bundle)]
        if (policy.mode != expected_mode or policy.evaluated_at != (self.captured_at if bundle else None)
                or provenance.waiver_snapshot_count != (bundle.waiver_count if bundle else 0)):
            raise ValueError("report_governance_capture")
        if ([row.waiver_id for row in provenance.waiver_audit] != sorted(applied.keys() | ignored.keys())
                or len(provenance.waiver_audit) > provenance.waiver_snapshot_count):
            raise ValueError("report_governance_audit")
        for row in provenance.waiver_audit:
            source = applied.get(row.waiver_id)
            if (row.status != ("applied" if source else "ignored")
                    or row.reason_code != ignored.get(row.waiver_id)
                    or source and (row.reason, row.approver, row.expires_at) != (source.reason, source.approver, source.expires_at)):
                raise ValueError("report_governance_audit_binding")
            parse_utc_iso(row.expires_at)
        return self


def governance_item_count(value) -> int:
    """Charge each element of every nested array once, including repeated evidence references."""
    if isinstance(value, list):
        return len(value) + sum(governance_item_count(item) for item in value)
    if isinstance(value, dict):
        return sum(governance_item_count(item) for item in value.values())
    return 0


def _capacity(count, remaining):
    if count > min(MAX_REPORT_ITEMS, remaining):
        raise ReportItemCapacityError("report_generation_capacity_exceeded")


def _bounded_matrix(run, licenses):
    """The baseline caps displayed cells. Reject an overflow before building all pairs."""
    expressions = set()
    for component in run.components:
        if component.component_type is ComponentType.APPLICATION:
            continue
        expression = _component_license_text(component, licenses)
        if expression:
            parsed = parse_license_expression(expression)
            if parsed.supported:
                expressions.add(canonicalize_compatibility_expression(expression))
                if len(expressions) > _MAX_MATRIX_LICENSES:
                    raise ReportItemCapacityError("report_generation_capacity_exceeded")


def capture_governance(run, scan_ref, assessment_ref, *, policy_store, root_license_reader,
                       target_license, policy_version_id, remaining):
    """Read each governing source once; its transaction clock is also the snapshot clock."""
    if policy_store is None or (run.project.source_type == SourceType.ZIP and root_license_reader is None):
        raise GovernanceSourceError()
    try:
        policy, bundle, now = policy_store.evaluation_inputs(policy_version_id)
        files = root_license_reader(run) if root_license_reader is not None else {}
    except PolicyStoreError as exc:
        if exc.code == "policy_version_not_found" and policy_version_id is not None:
            raise GovernanceSourceError("policy_version_not_found") from exc
        raise GovernanceSourceError() from exc
    except Exception as exc:
        raise GovernanceSourceError() from exc
    manifest_paths = scoped_root_paths(run)
    directories = root_license_directories(manifest_paths)
    if (not isinstance(files, dict) or any(type(path) is not str or not safe_root_license_path(path, directories)
            or type(raw) is not bytes or not 0 < len(raw) <= ROOT_LICENSE_LIMIT for path, raw in files.items())):
        raise GovernanceSourceError()
    if policy_version_id is not None and (policy is None or policy.version_id != policy_version_id):
        raise GovernanceSourceError("policy_version_not_found")
    roots = [c for c in run.components if c.component_type is ComponentType.APPLICATION]
    licenses = {entry.id: entry for entry in run.licenses}
    if manifest_paths is None:
        _capacity(len(files) * max(1, len(roots)), remaining)
    _bounded_matrix(run, licenses)
    checks, _ = build_root_license_checks(files, roots, licenses, manifest_paths=manifest_paths)
    usage = _usage_flags(run.project.usage.model_dump() if run.project.usage else {})
    source = policy.policy if policy else None
    compatibility, scoped = scan_compatibility_baselines(run, usage=usage, normalized_target=target_license,
                                                         root_license_checks=checks, policy=source)
    _capacity(len(checks) + governance_item_count(compatibility), remaining)
    overlay = evaluate_policy(scoped, policy=source, waivers=bundle, root_license_checks=checks,
                              diagnostics=run.errors, policy_version_id=policy.version_id if policy else None, now=now)
    applied = sorted({r["waiver"]["waiver_id"] for r in overlay["component_decisions"] if r["waiver"]})
    ignored = {r["waiver_id"]: r["reason_code"] for r in overlay["ignored_waivers"]}
    by_id = {w.waiver_id: w for w in bundle.waivers} if bundle else {}
    audit = []
    for id_ in sorted(set(applied) | ignored.keys()):
        entry = by_id[id_]
        audit.append({"waiver_id": id_, "status": "ignored" if id_ in ignored else "applied",
                      "reason_code": ignored.get(id_), "reason": entry.reason, "approver": entry.approver,
                      "expires_at": entry.expires_at})
    observation = {
        "schema_version": REPORT_GOVERNANCE_SNAPSHOT_SCHEMA, "scan_ref": scan_ref.model_dump(mode="json"),
        "assessment_ref": assessment_ref.model_dump(mode="json"), "captured_at": format_utc_iso(now),
        "usage": usage, "root_license_checks": checks, "license_compatibility": compatibility, "policy_evaluation": overlay,
        "governance_provenance": {"policy_source": ("explicit" if policy_version_id else "active") if policy else "none",
                   "policy_version_id": policy.version_id if policy else None, "policy_sha256": policy.policy_sha256 if policy else None,
                   "policy_title": policy.name if policy else None, "requested_target_license": target_license,
                   "applied_waiver_ids": applied, "ignored_waiver_ids": sorted(ignored),
                   "waiver_snapshot_count": len(by_id), "waiver_audit": audit, "immutability_note": IMMUTABILITY_NOTE},
    }
    validate_governance_snapshot(observation, run, scan_ref, assessment_ref, observation["captured_at"], remaining=remaining)
    return observation


def validate_governance_snapshot(content, scan_model, scan_ref, assessment_ref, created_at, *, remaining):
    """Check frozen values and source binding. No stores, renderer or clock are consulted."""
    _capacity(governance_item_count(content), remaining)
    record = P1ReportGovernanceSnapshot.model_validate(content)
    if canonical(record.model_dump(mode="json")) != canonical(content):
        raise ValueError("report_governance_structure")
    if (record.scan_ref != P1ScanRef.model_validate(scan_ref)
            or record.assessment_ref != P1AssessmentRef.model_validate(assessment_ref)
            or record.captured_at != created_at
            or record.usage.model_dump() != _usage_flags(scan_model.project.usage.model_dump() if scan_model.project.usage else {})):
        raise ValueError("report_governance_binding")
    raw_resources = {c.id: _component_ref(c) for c in scan_model.components if c.component_type is not ComponentType.APPLICATION}
    for rows in (record.license_compatibility["target_assessments"], content["policy_evaluation"]["component_decisions"]):
        if len(rows) != len(raw_resources) or {r["resource_id"] for r in rows} != raw_resources.keys():
            raise ValueError("report_governance_component_scope")
        for row in rows:
            if any(row[key] != val for key, val in raw_resources[row["resource_id"]].items()):
                raise ValueError("report_governance_evidence_binding")
    roots = {c.id for c in scan_model.components if c.component_type is ComponentType.APPLICATION}
    manifest_paths = scoped_root_paths(scan_model)
    directories = root_license_directories(manifest_paths)
    for check in record.root_license_checks:
        if manifest_paths is None:
            eligible = roots or {None}
        else:
            directory = check.file_path.rpartition("/")[0]
            eligible = {identifier for identifier, path in manifest_paths.items() if path.rpartition("/")[0] == directory}
            if not directory and not eligible:
                eligible = {None}
        if not safe_root_license_path(check.file_path, directories) or check.root_package_id not in eligible:
            raise ValueError("report_governance_root_binding")
