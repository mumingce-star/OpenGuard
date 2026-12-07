"""Account-local comparison of two scans under one current governance snapshot."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field, ValidationError

from app.api.policy import _POLICY_ID
from app.api.service import ApiError
from app.baseline_diff import compare_baselines
from app.domain.models import Ecosystem, ScanStatus, SourceType
from app.headless_scan_report import _safe_text, build_report
from app.licenses.compatibility import normalize_target_license
from app.licenses.compatibility_models import CompatibilityUsageSummary
from app.local_accounts import ACCOUNT_ID
from app.p1.history import identity, public_source
from app.p1.models import P1Model, P1ScanRef
from app.p1.notice_source_store import NoticeSourceStoreError

PATH = "/scans/{target_scan_id}/compliance-diff"
API_PATH = "/api/v1" + PATH

_Status = Literal[
    "confirmed", "incomplete", "ambiguous", "pending", "candidate", "weak", "strong",
    "spdx_text_conflict", "no_conflict_observed", "observed", "COMPATIBLE", "CONDITIONAL",
    "INCOMPATIBLE", "REVIEW_REQUIRED", "UNKNOWN", "PASS", "WAIVED", "BLOCKED",
]
_Nonnegative = Annotated[int, Field(ge=0)]


class _Component(P1Model):
    resource_id: str
    component_type: Literal["application", "library", "framework", "runtime", "unknown"]
    ecosystem: Ecosystem
    name: str
    version: str | None
    declared_license: str | None
    root_dir: str | None
    manifest_path: str | None
    evidence_ids: list[str]


class _ComponentChange(P1Model):
    before: _Component | None
    after: _Component | None
    changed_fields: list[Literal["version", "declared_license"]]


class _Components(P1Model):
    added: list[_ComponentChange]
    removed: list[_ComponentChange]
    changed: list[_ComponentChange]
    unchanged: list[_ComponentChange]


class _Finding(P1Model):
    status: _Status
    resource_id: str | None = None
    name: str | None = None
    root_dir: str | None = None
    manifest_path: str | None = None
    file_path: str | None = None
    version: str | None = None
    declaration_version: str | None = None
    lock_version: str | None = None
    ecosystem: Ecosystem | None = None
    declared_license: str | None = None
    rule_id: str | None = None
    license_id: str | None = None
    licenses: tuple[str, str] | None = None
    evidence_ids: list[str] | None = None
    source: str | None = None
    code: str | None = None
    stage: str | None = None
    waiver_id: str | None = None
    expires_at: str | None = None


class _FindingChange(P1Model):
    before: _Finding | None
    after: _Finding | None


class _Findings(P1Model):
    new: list[_FindingChange]
    regressed: list[_FindingChange]
    unchanged: list[_FindingChange]
    resolved: list[_FindingChange]


class _Waiver(P1Model):
    status: Literal["applied", "ignored"]
    waiver_id: str
    expires_at: str | None = None
    reason_code: Literal["expired", "status_not_approved", "scope_mismatch", "non_waivable_rule"] | None = None


class _WaiverChange(P1Model):
    before: _Waiver | None
    after: _Waiver | None


class _Waivers(P1Model):
    activated: list[_WaiverChange]
    invalidated: list[_WaiverChange]
    removed: list[_WaiverChange]


class _Compatibility(P1Model):
    target_assessments: _Findings
    pairwise_conflicts: _Findings


class _Policy(P1Model):
    component_decisions: _Findings
    pairwise_decisions: _Findings
    non_waivable_blocks: _Findings
    waiver_changes: _Waivers


class _FindingCounts(P1Model):
    new: _Nonnegative
    regressed: _Nonnegative
    unchanged: _Nonnegative
    resolved: _Nonnegative


class _ComponentCounts(P1Model):
    added: _Nonnegative
    removed: _Nonnegative
    changed: _Nonnegative
    unchanged: _Nonnegative


class _Summary(P1Model):
    new_blocked: _Nonnegative
    new_incompatible: _Nonnegative
    new_copyleft: _Nonnegative
    waiver_regressions: _Nonnegative
    resolved: _Nonnegative
    components: _ComponentCounts
    dimensions: dict[Literal["conflicts", "copyleft_findings", "root_license_checks", "target_assessments",
                             "pairwise_conflicts", "component_decisions", "pairwise_decisions",
                             "non_waivable_blocks", "diagnostics"], _FindingCounts]


class _Coverage(P1Model):
    base_complete: bool
    target_complete: bool
    status_regression: bool


class _ContextWarning(P1Model):
    field: Literal["scan.usage", "license_compatibility.target.license", "policy_evaluation.mode",
                   "policy_evaluation.policy_ref.policy_sha256", "input.scan_mode"]
    baseline: CompatibilityUsageSummary | str | None
    current: CompatibilityUsageSummary | str | None
    message: str


class ComplianceDiff(P1Model):
    schema_version: Literal["openguard-compliance-diff/1"]
    base_scan: P1ScanRef
    target_scan: P1ScanRef
    identity_relation: Literal["same_project", "cross_snapshot"]
    boundary_notice: str
    coverage: _Coverage
    context_warnings: list[_ContextWarning]
    summary: _Summary
    components: _Components
    license_compatibility: _Compatibility
    policy_evaluation: _Policy
    copyleft_findings: _Findings
    conflicts: _Findings
    root_license_checks: _Findings
    diagnostics: _Findings


def _error(status, code, message):
    return ApiError(status_code=status, code=code, message=message, reason=code)


def _authorize(request: Request):
    account = getattr(request.state, "local_account_id", None)
    if not isinstance(account, str) or not ACCOUNT_ID.fullmatch(account):
        raise _error(401, "auth_login_required", "Sign in to compare scans.")
    params = request.query_params
    allowed = {"base_scan_id", "target_license", "policy_version_id"}
    if set(params) - allowed or len(params.multi_items()) != len(params):
        raise _error(400, "invalid_argument", "Invalid compliance comparison query.")


def _require_comparable(run):
    if run.status in {ScanStatus.QUEUED, ScanStatus.RUNNING}:
        raise _error(409, "not_ready", "Scan results are not ready.")
    if run.status not in {ScanStatus.COMPLETED, ScanStatus.PARTIAL}:
        raise _error(409, "not_comparable", "Scan results cannot be compared.")


def _scan_identity(run):
    return identity(run, *public_source(run))


def current_report_projector(service, root_license_reader, *, license_id, policy_version_id=None):
    """Take one account-local policy, waiver and clock snapshot for all sides."""
    if service is None:
        raise _error(503, "policy_source_unavailable", "Current policy inputs are unavailable.")
    policy, waivers, now = service.store.evaluation_inputs(policy_version_id)

    def report(run):
        try:
            if root_license_reader is None and run.project.source_type is SourceType.ZIP:
                raise NoticeSourceStoreError("storage_unavailable")
            files = root_license_reader(run) if root_license_reader is not None else {}
        except NoticeSourceStoreError:
            raise _error(503, "policy_source_unavailable", "Required scan evidence is unavailable.") from None
        if run.project.root_digest is None:
            raise _error(503, "policy_source_unavailable", "The scan has no verified input inventory.")
        return build_report(
            run, input_kind=run.project.source_type.value, input_name="Scan snapshot",
            input_sha256=run.provenance.input_digest.value, excluded_dirs=[],
            usage=run.project.usage.model_dump(mode="json") if run.project.usage else {},
            license_files=files, fail_on=(), target_license=license_id,
            organization_policy=policy.policy if policy else None, waivers=waivers,
            policy_version_id=policy.version_id if policy else None, policy_now=now,
        )

    return report


def router(root_license_reader):
    routes = APIRouter(prefix="/api/v1", tags=["Compliance comparison"])

    @routes.get(PATH, response_model=ComplianceDiff, response_model_exclude_unset=True,
                dependencies=[Depends(_authorize)])
    def compare(
        target_scan_id: str,
        request: Request,
        base_scan_id: Annotated[str, Query(min_length=1, max_length=128)],
        target_license: Annotated[str | None, Query(max_length=100)] = None,
        policy_version_id: Annotated[str | None, Query(pattern=_POLICY_ID)] = None,
    ):
        if target_scan_id == base_scan_id:
            raise _error(400, "invalid_argument", "Choose two different scans.")
        scans = request.app.state.scan_api_service
        base = scans._get_stored_run(base_scan_id)
        target = scans._get_stored_run(target_scan_id)
        for stored in (base, target):
            _require_comparable(stored.run)
        try:
            license_id = normalize_target_license(target_license)
        except ValueError:
            raise _error(400, "invalid_target_license", "Unsupported target license.") from None

        report = current_report_projector(request.app.state.policy_service, root_license_reader,
                                          license_id=license_id, policy_version_id=policy_version_id)

        base_identity, target_identity = _scan_identity(base.run), _scan_identity(target.run)
        same_project = (base_identity["method"] == target_identity["method"] == "canonical_github_repo_v1"
                        and base_identity["key"] == target_identity["key"])
        current_context = "两次扫描均按同一份当前策略与豁免重算。历史豁免到期或撤回需用当时保存的报告核对。"
        boundary = ("两次扫描具有同一规范仓库身份。" if same_project else
                    "跨快照仅对照两次独立扫描采集与评估的结果，不推断它们来自同一仓库或连续提交。")
        boundary += current_context + "此视图不修改历史 Assessment。"
        base_ref, target_ref = (scans._scan_ref(stored) for stored in (base, target))
        try:
            return ComplianceDiff(
                schema_version="openguard-compliance-diff/1",
                base_scan=base_ref.model_copy(update={"revision": _safe_text(base_ref.revision)}),
                target_scan=target_ref.model_copy(update={"revision": _safe_text(target_ref.revision)}),
                identity_relation="same_project" if same_project else "cross_snapshot", boundary_notice=boundary,
                **compare_baselines(report(base.run), report(target.run)),
            )
        except ValidationError:
            raise _error(503, "policy_source_unavailable", "Stored scan facts cannot be compared.") from None

    return routes
