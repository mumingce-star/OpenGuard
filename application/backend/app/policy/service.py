"""Build the policy overlay from one immutable scan revision and one governance snapshot."""
from __future__ import annotations

from app.scanners.monorepo_discovery import scoped_root_paths

from app.assessment.engine import canonical_bytes
from app.api.service import ApiError
from app.domain.models import ComponentType, SourceType
from app.licenses.compatibility import build_root_license_checks, normalize_target_license
from app.p1.notice_source_store import NoticeSourceStoreError
from app.policy.engine import evaluate_policy, scan_compatibility_baselines
from app.policy.models import PolicyEvaluationResponse, PolicyExportBundle, canonical_digest, format_utc_iso
from app.policy.store import PolicyStoreError
from app.scan_report_safety import redact_workbench_values


class PolicyService:
    def __init__(self, store, *, root_license_reader=None):
        self.store = store
        self.root_license_reader = root_license_reader

    def export_versions(self, version_id):
        records, active, now = self.store.version_export_inputs(version_id)
        payload = {
            "schema_version": "openguard-policy-export/1", "exported_at": format_utc_iso(now),
            "active_version_id": active, "versions": [record.model_dump(mode="json") for record in records],
        }
        if redact_workbench_values(payload) != payload:
            raise PolicyStoreError("policy_export_sensitive_content")
        bundle = PolicyExportBundle.model_validate({**payload, "bundle_sha256": canonical_digest(payload)})
        return canonical_bytes(bundle.model_dump(mode="json"))

    def evaluation(self, scans, scan_id, *, version_id=None, target_license=None):
        stored = scans._get_stored_run(scan_id)
        run = stored.run
        scans._require_ready(run)
        try:
            target = normalize_target_license(target_license)
        except ValueError as exc:
            raise ApiError(status_code=400, code="invalid_target_license",
                           message="Unsupported target license.", reason="invalid_target_license") from exc
        policy, waivers, now = self.store.evaluation_inputs(version_id)
        checks = []
        if self.root_license_reader is not None:
            try:
                files = self.root_license_reader(run)
            except NoticeSourceStoreError as exc:
                raise ApiError(status_code=503, code="policy_source_unavailable", message="Scan evidence is unavailable.",
                               reason="policy_source_unavailable") from exc
            if files:
                roots = [c for c in run.components if c.component_type is ComponentType.APPLICATION]
                checks, _ = build_root_license_checks(files, roots, {x.id: x for x in run.licenses}, manifest_paths=scoped_root_paths(run))
        elif run.project.source_type == SourceType.ZIP:
            raise ApiError(status_code=503, code="policy_source_unavailable",
                           message="Required scan evidence reader is unavailable.", reason="policy_source_unavailable")

        usage = run.project.usage.model_dump(mode="json") if run.project.usage else {}
        document = policy.policy if policy else None
        _, compat = scan_compatibility_baselines(
            run, usage=usage, normalized_target=target, root_license_checks=checks, policy=document,
        )
        ai_assets = ()
        if document is not None and document.ai_asset_rules:
            from app.ai_compliance import build_ai_compliance
            from app.ai_asset_rules import AiRulesUnavailable
            try:
                ai_assets = build_ai_compliance(run)["assets"]
            except AiRulesUnavailable:
                raise ApiError(status_code=503, code="ai_rules_unavailable",
                               message="AI 许可目录暂时无法读取。", reason="ai_rules_unavailable") from None
        source_header_files = ()
        from app.source_header_compliance import build_source_headers_report, has_source_header_facts
        if has_source_header_facts(run):
            effective_target = target or (compat.get("target") or {}).get("license")
            sh_report = build_source_headers_report(
                run, usage=usage, target_license=effective_target, root_license_checks=checks,
            )
            if (document is not None and document.source_header_rules) or sh_report["summary"]["conflict_files"]:
                source_header_files = sh_report["files"]
        container_images = ()
        if document is not None and document.container_rules:
            from app.container_compliance import build_container_compliance, has_container_facts
            from app.container_rules import ContainerRulesUnavailable
            if has_container_facts(run):
                try:
                    container_images = build_container_compliance(run, usage=usage)["images"]
                except ContainerRulesUnavailable:
                    raise ApiError(status_code=503, code="container_rules_unavailable",
                                   message="容器合规规则目录暂时无法读取。", reason="container_rules_unavailable") from None
        overlay = evaluate_policy(
            compat, policy=document, waivers=waivers, root_license_checks=checks,
            diagnostics=run.errors, policy_version_id=policy.version_id if policy else None, now=now,
            ai_assets=ai_assets, source_header_files=source_header_files, container_images=container_images,
        )
        return PolicyEvaluationResponse(scan_ref=scans._scan_ref(stored), **overlay)
