"""Build the policy overlay from one immutable scan revision and one governance snapshot."""
from __future__ import annotations

from app.scanners.monorepo_discovery import scoped_root_paths

from app.api.service import ApiError
from app.domain.models import ComponentType, SourceType
from app.licenses.compatibility import build_root_license_checks, normalize_target_license
from app.p1.notice_source_store import NoticeSourceStoreError
from app.policy.engine import evaluate_policy, scan_compatibility_baselines
from app.policy.models import PolicyEvaluationResponse


class PolicyService:
    def __init__(self, store, *, root_license_reader=None):
        self.store = store
        self.root_license_reader = root_license_reader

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
        overlay = evaluate_policy(
            compat, policy=document, waivers=waivers, root_license_checks=checks,
            diagnostics=run.errors, policy_version_id=policy.version_id if policy else None, now=now,
        )
        return PolicyEvaluationResponse(scan_ref=scans._scan_ref(stored), **overlay)
