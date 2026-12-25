"""Read-only organizational decisions layered over one compatibility snapshot."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import NamedTuple

from app.licenses.compatibility import (
    _SOURCE_AVAILABLE, _evaluate_internal_and_contradiction, _target_bundle, canonicalize_compatibility_expression,
    evaluate_scan_compatibility, evaluate_target_expression,
)
from app.licenses.spdx import ExpressionBudgetExceeded, canonical_node, obligation_bundles, parse_license_expression
from app.policy.models import (
    OrganizationPolicyDocument, PolicyLiveEvaluationSummary, WaiverExportBundle,
    canonical_digest, format_utc_iso, parse_utc_iso,
)

_BASE = {"COMPATIBLE": "PASS", "CONDITIONAL": "PASS", "UNKNOWN": "UNKNOWN",
         "REVIEW_REQUIRED": "REVIEW_REQUIRED", "INCOMPATIBLE": "BLOCKED"}
_ACTION = {"allow": "PASS", "review_required": "REVIEW_REQUIRED", "deny": "BLOCKED"}
_RANK = {"PASS": 0, "WAIVED": 1, "UNKNOWN": 2, "REVIEW_REQUIRED": 3, "BLOCKED": 4}
_USAGE = ("commercial", "distributed", "modified", "network_service")


class _Choice(NamedTuple):
    decision: str
    source: str
    rule_id: str
    rationale: str


def _rank(choice: _Choice):
    # Stable tie-breaking makes both declaration order and policy row order irrelevant.
    return _RANK[choice.decision], choice.source, choice.rule_id


def _matches_usage(condition, usage):
    return all(value is None or usage[key] == value for key, value in condition.model_dump().items())


def _indexes(policy, usage):
    rules, overrides = defaultdict(list), defaultdict(list)
    if policy:
        for rule in policy.rules:
            if _matches_usage(rule.when_usage, usage):
                choice = _Choice(_ACTION[rule.action], "license_rule", rule.rule_id, rule.rationale)
                for license_id in rule.licenses:
                    rules[license_id].append(choice)
        for override in policy.package_overrides:
            if _matches_usage(override.when_usage, usage):
                key = (override.ecosystem, override.name, override.version)
                overrides[key].append(_Choice(_ACTION[override.action], "package_override",
                                              override.override_id, override.rationale))
    return ({key: max(rows, key=_rank) for key, rows in rules.items()},
            {key: max(rows, key=_rank) for key, rows in overrides.items()})


def _baseline(verdict):
    return _Choice(_BASE[verdict["status"]], "baseline", verdict["rule_id"], verdict["rationale"])


def scan_compatibility_baselines(run, *, usage, normalized_target, root_license_checks, policy):
    """Return the original scan verdicts and the baseline used by organization rules."""
    original = evaluate_scan_compatibility(
        run, usage=usage, target_license=normalized_target, root_license_checks=root_license_checks,
    )
    target = original["target"]
    if (normalized_target is None and target["license"] is None and target["source"] != "root_conflict"
            and policy is not None and policy.default_target_license is not None):
        fallback = evaluate_scan_compatibility(
            run, usage=usage, target_license=policy.default_target_license, root_license_checks=root_license_checks,
        )
        return original, fallback
    return original, original


def _component_choice(item, target, usage, rules, overrides):
    base = _baseline(item)
    expression = item["declared_license"]
    parsed = parse_license_expression(expression) if expression else None
    supported = bool(parsed and parsed.tree)
    override = overrides.get((item["ecosystem"], item["name"], item["version"]))
    if not supported:
        return override if override and override.decision != "PASS" else base
    try:
        bundles = obligation_bundles(canonical_node(parsed.tree))
    except ExpressionBudgetExceeded:
        return max((base, override), key=_rank) if override else base

    # An unrecognized exception pairing or unresolved mixed baseline is not a basis for an allowance.
    new_syntax = "WITH" in parsed.operators or len(set(parsed.operators)) > 1
    if override and (override.decision != "PASS" or not new_syntax or
                     (base.decision != "UNKNOWN" and base.rule_id != "COMPAT-WITH-OUT-OF-SCOPE")):
        return override
    if not any(identifier in rules for identifier in parsed.normalized_ids):
        return base
    retain_branch_baseline = new_syntax or target in _SOURCE_AVAILABLE
    choices = []
    for bundle in bundles:
        terms = []
        partial = False
        for term in bundle:
            identifier, _, exception = term.partition(" WITH ")
            rule = rules.get(identifier)
            if rule is None or exception:
                partial = True
                terms.append(_baseline(evaluate_target_expression(target, term, usage)))
            if rule:
                terms.append(rule)
        if retain_branch_baseline or any(term in _SOURCE_AVAILABLE for term in bundle):
            # An atomic organization rule does not approve a source-use restriction,
            # an exception's conditions, or contradictions within a selected branch.
            terms.append(_baseline(_target_bundle(target, bundle, usage)))
        else:
            internal = _evaluate_internal_and_contradiction(bundle, usage)
            if internal:
                terms.append(_baseline(internal))
        if "OR" not in parsed.operators and (partial or base.rule_id == "COMPAT-SELF-INCOMPATIBLE-AND"):
            terms.append(base)
        choices.append(max(terms, key=_rank))
    return min(choices, key=_rank)


def _hard_blocks(root_license_checks, diagnostics, skipped_entries):
    blocks = []
    for check in root_license_checks:
        if check.get("spdx_text_conflict"):
            blocks.append({"code": "SPDX_TEXT_CONFLICT", "resource_id": check.get("root_package_id"),
                           "file_path": check.get("file_path"), "license_id": check.get("declared_license"),
                           "rationale": "根声明与许可证正文冲突，请核对原始材料。"})
    codes = set()
    for diagnostic in diagnostics:
        if hasattr(diagnostic, "model_dump"):
            diagnostic = diagnostic.model_dump(mode="json")
        code = diagnostic.get("code", "")
        if diagnostic.get("stage") == "ingestion" and (
            code.startswith("archive_") or code in {"zip_ingestion_failed", "invalid_zip", "git_entry_unsafe",
                                                   "directory_entries_skipped", "input_digest_mismatch",
                                                   "git_scan_coverage_partial"}
        ):
            codes.add(code)
    if skipped_entries:
        codes.add("directory_entries_skipped")
    for code in sorted(codes):
        blocks.append({"code": "UNSAFE_ARCHIVE_OR_PARTIAL_ERROR",
                       "rationale": f"输入完整性或归档安全检查未通过（{code}）。"})
    return blocks


def _waiver_key(ecosystem, name, version, declared_license, rule_id, usage):
    return (ecosystem, name, version, declared_license, rule_id, *(usage[field] for field in _USAGE))


def _active_waivers(waivers, instant):
    index, ignored = defaultdict(list), []
    for entry in waivers.waivers if waivers else ():
        if instant >= parse_utc_iso(entry.expires_at):
            ignored.append({"waiver_id": entry.waiver_id, "reason_code": "expired", "detail": "豁免已到期。"})
        elif instant < parse_utc_iso(entry.approved_at):
            ignored.append({"waiver_id": entry.waiver_id, "reason_code": "status_not_approved",
                            "detail": "评估时点早于批准时点。"})
        else:
            index[_waiver_key(**entry.scope.model_dump(mode="json"))].append(entry)
    return index, ignored


def _asset_decisions(policy, assets):
    from app.ai_compliance import AI_LICENSE_CONFLICT

    rules = policy.ai_asset_rules if policy is not None else None
    if not rules or not assets:
        return None
    ranks = {"allow": 0, "review_required": 1, "deny": 2}
    presentation = {"allow": "PASS", "review_required": "REVIEW_REQUIRED", "deny": "BLOCKED"}
    result = []
    for asset in assets:
        tags = set(asset["risk_tags"])
        license_id = asset["resolved_license"]
        matched = [rule for rule in rules
                   if (not rule.license_ids or license_id in rule.license_ids)
                   and (not rule.risk_tags or tags.intersection(rule.risk_tags))]
        choice = max(matched, key=lambda rule: (ranks[rule.action], rule.rule_id), default=None)
        codes = []
        if AI_LICENSE_CONFLICT in asset["alerts"]:
            decision = "BLOCKED"
            codes = [AI_LICENSE_CONFLICT]
            reason = "本地许可声明发生冲突。请核对同一资产的各份许可原件。"
        elif choice is None or (choice.action == "allow" and license_id == "UNKNOWN"):
            decision = "REVIEW_REQUIRED"
            reason = "本次组织策略需继续核对 AI 资产许可和适用条件。"
        else:
            decision = presentation[choice.action]
            reason = choice.rationale
            if decision == "BLOCKED":
                codes = ["AI_ASSET_POLICY_DENY"]
        result.append({"resource_id":asset["asset_id"],"asset_type":asset["asset_type"],"name":asset["name"],
                       "declared_license":license_id,"baseline_risk":asset["risk_level"],"decision":decision,
                       "matched_rule_ids":sorted(rule.rule_id for rule in matched),
                       "rationale":reason,"block_codes":codes,"waivable":False})
    return result


def _source_header_decisions(policy, source_header_files):
    from app.source_header_compliance import SOURCE_HEADER_CONFLICT, SOURCE_HEADER_POLICY_DENY

    rules = policy.source_header_rules if policy is not None else None
    if not rules or not source_header_files:
        return None
    ranks = {"allow": 0, "review_required": 1, "deny": 2}
    presentation = {"allow": "PASS", "review_required": "REVIEW_REQUIRED", "deny": "BLOCKED"}
    status_tag = {
        "conflict": "source_header_conflict",
        "root_conflict": "source_header_root_conflict",
        "unknown": "source_header_unknown",
        "missing": "source_header_missing",
    }
    result = []
    for row in source_header_files:
        tag = status_tag.get(row["status"])
        expr = row.get("resolved_license")
        matched = [
            rule for rule in rules
            if (not rule.tags or (tag is not None and tag in rule.tags))
            and (not rule.licenses or (expr is not None and expr in rule.licenses))
        ]
        if not matched and row["status"] != "conflict":
            continue
        choice = max(matched, key=lambda rule: (ranks[rule.action], rule.rule_id), default=None)
        codes = []
        if row["status"] == "conflict":
            decision = "BLOCKED"
            codes = [SOURCE_HEADER_CONFLICT]
            reason = "单文件源码头存在互相冲突的 SPDX 许可声明，属于不可豁免阻断项。请逐行核对原文件。"
        else:
            decision = presentation[choice.action]
            reason = choice.rationale
            if decision == "BLOCKED":
                codes = [SOURCE_HEADER_POLICY_DENY]
        result.append({
            "locator": row["locator"],
            "status": row["status"],
            "declared_license": expr,
            "decision": decision,
            "matched_rule_ids": sorted(rule.rule_id for rule in matched),
            "block_codes": codes,
            "rationale": reason,
            "waivable": False,
        })
    return result or None


def _container_decisions(policy, container_images):
    import fnmatch
    from app.container_compliance import CONTAINER_POLICY_DENY

    rules = policy.container_rules if policy is not None else None
    if not rules or not container_images:
        return None
    ranks = {"allow": 0, "review_required": 1, "deny": 2}
    presentation = {"allow": "PASS", "review_required": "REVIEW_REQUIRED", "deny": "BLOCKED"}
    result = []
    for img in container_images:
        tags = set(img.get("risk_tags") or ())
        family = img["base_family"]
        raw_ref = img["raw_ref"]
        image_name = img.get("image_name") or raw_ref
        matched = [
            rule for rule in rules
            if (not rule.base_families or family in rule.base_families)
            and (not rule.risk_tags or tags.intersection(rule.risk_tags))
            and (not rule.image_patterns or any(
                fnmatch.fnmatchcase(raw_ref.casefold(), pat.casefold())
                or fnmatch.fnmatchcase(image_name.casefold(), pat.casefold())
                for pat in rule.image_patterns
            ))
        ]
        if not matched:
            continue
        choice = max(matched, key=lambda rule: (ranks[rule.action], rule.rule_id))
        decision = presentation[choice.action]
        codes = [CONTAINER_POLICY_DENY] if decision == "BLOCKED" else []
        result.append({
            "image_id": img["image_id"],
            "manifest_path": img["manifest_path"],
            "stage_or_service": img["stage_or_service"],
            "image_ref": raw_ref,
            "base_family": family,
            "baseline_risk": img["risk_level"],
            "decision": decision,
            "matched_rule_ids": sorted(rule.rule_id for rule in matched),
            "block_codes": codes,
            "rationale": choice.rationale,
            "waivable": False,
        })
    return result or None


def evaluate_policy(compatibility: dict, *, policy: OrganizationPolicyDocument | None = None,
                    waivers: WaiverExportBundle | None = None, root_license_checks=(),
                    diagnostics=(), skipped_entries: int = 0, policy_version_id: str | None = None,
                    now: datetime | None = None, ai_assets=(), source_header_files=(),
                    container_images=()) -> dict:
    """Keep all original verdicts intact, then apply exact, unexpired approvals."""
    usage = compatibility["usage"]
    active_time = (now or datetime.now(timezone.utc)) if waivers is not None else None
    if active_time is not None and active_time.utcoffset() is None:
        raise ValueError("policy_clock_requires_timezone")
    rules, overrides = _indexes(policy, usage)
    blocks = _hard_blocks(root_license_checks, diagnostics, skipped_entries)
    for row in source_header_files:
        if row.get("status") == "conflict":
            blocks.append({
                "code": "SOURCE_HEADER_CONFLICT",
                "file_path": row.get("locator"),
                "rationale": "单文件源码头存在互相冲突的 SPDX 许可声明，属于不可豁免阻断项。",
            })
    active, ignored = _active_waivers(waivers, active_time)
    used = set()
    components, pairs = [], []
    counts = dict.fromkeys(_RANK, 0)
    counts["BLOCKED"] = len(blocks)
    for item in compatibility["target_assessments"]:
        choice = _component_choice(item, compatibility["target"]["license"], usage, rules, overrides)
        decision, approval = choice.decision, None
        expression = item["declared_license"]
        if expression and decision in {"BLOCKED", "REVIEW_REQUIRED"}:
            key = _waiver_key(item["ecosystem"], item["name"], item["version"],
                              canonicalize_compatibility_expression(expression), choice.rule_id, usage)
            matches = active.get(key)
            if matches:
                # More than one independent approval can cover the same exact finding.
                selected = min(matches, key=lambda entry: entry.waiver_id)
                used.update(entry.waiver_id for entry in matches)
                decision = "WAIVED"
                approval = selected.model_dump(include={"waiver_id", "requester", "approver", "reason", "expires_at"})
        counts[decision] += 1
        components.append({**{k: item[k] for k in ("resource_id", "name", "version", "ecosystem",
                                                  "declared_license", "evidence_ids")},
                           "baseline_status": item["status"], "baseline_rule_id": item["rule_id"],
                           "baseline_rationale": item["rationale"], "pre_waiver_decision": choice.decision,
                           "decision": decision, "policy_source": choice.source, "policy_rule_id": choice.rule_id,
                           "policy_rationale": choice.rationale, "waived": approval is not None, "waiver": approval})

    for pair in compatibility["pairwise_conflicts"]:
        decision = _BASE[pair["status"]]
        counts[decision] += 1
        pairs.append({k: v for k, v in pair.items() if k != "status"} |
                     {"baseline_status": pair["status"], "decision": decision})
    for matches in active.values():
        for entry in matches:
            if entry.waiver_id not in used:
                ignored.append({"waiver_id": entry.waiver_id, "reason_code": "scope_mismatch",
                                "detail": "当前待处理发现与该豁免的绑定条件不一致。"})
    ai_decisions = _asset_decisions(policy, ai_assets)
    if ai_decisions:
        for row in ai_decisions:
            counts[row["decision"]] += 1
    sh_decisions = _source_header_decisions(policy, source_header_files)
    if sh_decisions:
        for row in sh_decisions:
            counts[row["decision"]] += 1
    cnt_decisions = _container_decisions(policy, container_images)
    if cnt_decisions:
        for row in cnt_decisions:
            counts[row["decision"]] += 1
    overall = max((d for d in counts if counts[d]), key=_RANK.get,
                  default=_BASE[compatibility["summary"]["overall_status"]])
    modes = {(False, False): "none", (True, False): "policy_only",
             (False, True): "waivers_only", (True, True): "policy_and_waivers"}
    return PolicyLiveEvaluationSummary(
        mode=modes[(policy is not None, waivers is not None)],
        evaluated_at=format_utc_iso(active_time) if active_time is not None else None,
        usage=usage, overall_decision=overall, counts=counts, component_decisions=components,
        ai_asset_decisions=ai_decisions,
        source_header_decisions=sh_decisions,
        container_decisions=cnt_decisions,
        pairwise_decisions=pairs, non_waivable_blocks=blocks,
        ignored_waivers=sorted(ignored, key=lambda row: row["waiver_id"]),
        policy_ref={"version_id": policy_version_id, "policy_id": policy.policy_id, "name": policy.name,
                    "version": policy.version, "policy_sha256": canonical_digest(policy.model_dump(mode="json"))}
                    if policy is not None else None,
        waivers_ref={"waiver_count": len(waivers.waivers), "active_count": sum(map(len, active.values())),
                     "bundle_sha256": waivers.bundle_sha256} if waivers is not None else None,
        limitations=["用途和许可证来自本次扫描。组织策略及人工豁免仅影响本次治理结果。",
                     "导出摘要可校验文件完整性；离线使用者需要核实批准清单的来源。"],
    ).model_dump(mode="json")
