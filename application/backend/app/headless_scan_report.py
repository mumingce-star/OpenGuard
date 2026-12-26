"""Deterministic views over the evidence of one completed local scan."""

from __future__ import annotations

from app.scanners.monorepo_discovery import DISCOVERY_GAPS, scoped_root_paths
from app.scanners.modern_dependency_sources import modern_format, modern_line_location

from collections.abc import Mapping
from datetime import datetime
from html import escape
import json
from urllib.parse import quote, unquote

from app.ai_compliance import ASSET_TYPES, AI_LICENSE_CONFLICT, RULE_MESSAGES, build_ai_compliance
from app.container_compliance import build_container_compliance, has_container_facts
from app.source_header_compliance import (
    SOURCE_HEADER_CONFLICT,
    SOURCE_HEADER_ROOT_CONFLICT,
    build_source_headers_report,
    has_source_header_facts,
)
from app.domain.usage import UsageDeclaration
from app.scanners.ecosystem_coordinates import EXTENDED_TYPES, component_family
from app.domain.models import (
    ComponentType, EvidenceKind, ScanRun, ScanStatus, _contains_absolute_path_fragment,
)
from app.licenses.compatibility import (
    ROOT_LICENSE_LIMIT,
    ROOT_LICENSE_NAMES,
    build_root_license_checks,
    normalize_target_license,
)
from app.p1.dependency_evidence import project_dependency_evidence
from app.policy.engine import evaluate_policy, scan_compatibility_baselines
from app.policy.models import OrganizationPolicyDocument, WaiverExportBundle
from app.p2.material_claims import COPYLEFT, WEAK_COPYLEFT, _COPYLEFT_DECLARATION_FAMILIES
from app.security.archive_path import normalize_member_path
from app.security.errors import IngestionSecurityError
from app.security.limits import ZipSafetyLimits
from app.scan_report_safety import contains_credentials, redact_report_credentials

SCHEMA_VERSION = "openguard-cli-scan/3"
_ECOSYSTEMS = ("npm", "pypi", "golang", "cargo", "maven", "unknown")
_LIMITS = ZipSafetyLimits()
_FAMILIES = _COPYLEFT_DECLARATION_FAMILIES
_SEVERITIES = {
    **{_FAMILIES[identifier]: "strong" for identifier in COPYLEFT},
    **{_FAMILIES[identifier]: "weak" for identifier in WEAK_COPYLEFT},
}


def _safe_text(value: str | None, fallback: str | None = None) -> str | None:
    if not isinstance(value, str) or not value:
        return fallback
    decoded = unquote(value)
    for actual in (value, decoded):
        if (not actual.isprintable() or "\\" in actual or "://" in actual or "//" in actual
                or actual.startswith("~") or _contains_absolute_path_fragment(actual)
                or contains_credentials(actual)):
            return fallback
    return value


def _safe_path(path: str | None) -> str | None:
    if _safe_text(path) is None:
        return None
    try:
        result = normalize_member_path(path, is_directory=False, limits=_LIMITS)
    except (IngestionSecurityError, ValueError):
        return None
    return path if result.relative_path == path else None


def _safe_locator(path: str | None, locator: str | None) -> str | None:
    if path is None or locator is None:
        return None
    if (position := modern_line_location(locator)) and position[0] == path and _safe_text(locator):
        return locator
    for prefix in (path, quote(path, safe="/-._~")):
        if locator == prefix:
            return locator
        if locator.startswith(prefix + ":") and _safe_text(locator[len(prefix) + 1:].removeprefix("/")):
            return locator
    return None


def _evidence(evidence_id: str, path: str | None, locator: str | None, digest: str | None) -> dict:
    safe_path = _safe_path(path)
    return {
        "evidence_id": evidence_id,
        "file_path": safe_path,
        "locator": _safe_locator(safe_path, locator),
        "source_sha256": digest if safe_path is not None else None,
    }


def _projected_evidence(ref) -> dict:
    return _evidence(ref.evidence_id, ref.file_path, ref.locator, ref.source_sha256)


def _side(side) -> dict | None:
    if side is None:
        return None
    return {
        "resource_id": side.resource_id,
        "version": _safe_text(side.version),
        "evidence": [_projected_evidence(ref) for ref in side.evidence],
    }


def _json_key(value: dict) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def _declaration(license_) -> str | None:
    if license_ is None or license_.expression in {"NONE", "NOASSERTION"}:
        return None
    return _safe_text(license_.expression)


def _copyleft(identifier: str | None) -> str | None:
    return _SEVERITIES.get(_FAMILIES.get(identifier, identifier))


def _ai_report(overview, usage):
    findings = []
    ledger = {row["evidence_id"]: row for asset in overview["assets"] for row in asset["evidence"]}
    for asset in overview["assets"]:
        for code in asset["alerts"]:
            entries = asset["evidence"]
            if code == AI_LICENSE_CONFLICT:
                entries = asset["license_claims"]
            elif code == "AI_LINEAGE_LICENSE_MISMATCH":
                ids = {eid for row in overview["lineage_mismatches"] if row["source_asset_id"] == asset["asset_id"]
                       for eid in row["evidence_ids"]}
                entries = [ledger[key] for key in sorted(ids) if key in ledger]
            locations = [{"file_path":e["locator"],"evidence_id":e["evidence_id"],"sha256":e["sha256"],
                          "start_line":e["start_line"],"end_line":e["end_line"]} for e in entries
                         if _safe_path(e["locator"]) is not None]
            findings.append({"code":code,"asset_id":asset["asset_id"],"asset_type":asset["asset_type"],
                             "name":asset["name"],"license_id":asset["resolved_license"],
                             "message":RULE_MESSAGES[code][1],"locations":locations})
    return {"schema_version":overview["schema_version"],"summary":overview["summary"],"findings":findings,
            "usage":{k:getattr(usage,k) for k in ("commercial","training","redistributed_assets","distributed")}}


def build_report(
    run: ScanRun,
    *,
    input_kind: str,
    input_name: str,
    input_sha256: str,
    excluded_dirs: list[str],
    usage: Mapping[str, bool],
    license_files: Mapping[str, bytes],
    fail_on: tuple[str, ...],
    skipped_entries: int = 0,
    target_license: str | None = None,
    organization_policy: OrganizationPolicyDocument | None = None,
    waivers: WaiverExportBundle | None = None,
    single_root: bool = False,
    policy_version_id: str | None = None,
    policy_now: datetime | None = None,
    ai_usage: UsageDeclaration | None = None,
) -> dict:
    """Project the saved dependency facts and apply the caller's exit policy."""
    if run.status not in {ScanStatus.COMPLETED, ScanStatus.PARTIAL} or run.project.root_digest is None:
        raise ValueError("scan_report_unavailable")
    dependencies, _, _ = project_dependency_evidence(run, source=None, after=None, limit=len(run.components))
    by_component = {item.resource_id: item for item in dependencies}
    by_evidence = {item.id: item for item in run.evidence}
    licenses = {item.id: item for item in run.licenses}
    components, root_packages, roots, findings = [], [], [], []
    manifest_paths = scoped_root_paths(run)
    counts = dict.fromkeys(_ECOSYSTEMS, 0)
    for component in sorted(run.components, key=lambda item: (item.ecosystem, item.name, item.version or "", item.id)):
        counts[component.ecosystem] += 1
        license_ = licenses.get(component.license_expression_id)
        row = {
            "id": component.id,
            "name": _safe_text(component.name, "[redacted]"),
            "version": _safe_text(component.version),
            "ecosystem": component.ecosystem,
            "purl": _safe_text(component.purl),
            "declared_license": _declaration(license_),
        }
        if (family := component_family(component)) in EXTENDED_TYPES and row["purl"]:
            row["package_type"] = family
        if component.component_type is ComponentType.APPLICATION:
            roots.append(component)
            root_path = (manifest_paths or {}).get(component.id)
            root_row = {**row, "evidence_ids": list(component.evidence_ids)}
            if root_path and "/" in root_path and _safe_path(root_path) is not None:
                root_row.update(manifest_path=root_path, root_dir=root_path.rpartition("/")[0])
            root_packages.append(root_row)
            evidence = []
            for identifier in component.evidence_ids:
                item = by_evidence[identifier]
                path = (item.locator.split(":", 1)[0]
                        if item.kind in {EvidenceKind.FILE, EvidenceKind.MANIFEST_FIELD} else None)
                digest = item.content_hash.value if item.content_hash and item.content_hash.algorithm == "sha256" else None
                evidence.append(_evidence(identifier, path, item.locator, digest))
            sources = ["manifest"]
        else:
            dependency = by_component[component.id]
            evidence = [_projected_evidence(ref) for ref in dependency.evidence]
            sources = dependency.sources
        components.append({**row, "component_type": component.component_type.value,
                           "sources": sources, "evidence": evidence})
        if license_ is not None:
            for identifier in sorted(set(license_.normalized_ids)):
                severity = _copyleft(identifier)
                if severity is not None:
                    findings.append({"source": "declared_license", "resource_id": component.id,
                                     "license_id": identifier, "severity": severity})

    projected_conflicts = {}
    for item in dependencies:
        for conflict in item.conflicts:
            record = {"ecosystem": item.ecosystem, "name": _safe_text(item.name, "[redacted]"),
                      "status": conflict.status, "declaration": _side(conflict.declaration), "lock": _side(conflict.lock)}
            projected_conflicts[_json_key(record)] = record
    conflicts = [projected_conflicts[key] for key in sorted(projected_conflicts)]
    root_checks, root_findings = build_root_license_checks(license_files, roots, licenses, manifest_paths=manifest_paths)
    findings.extend(root_findings)
    compatibility, policy_compatibility = scan_compatibility_baselines(
        run, usage=usage, normalized_target=normalize_target_license(target_license),
        root_license_checks=root_checks, policy=organization_policy,
    )
    diagnostics = [
        {"code": _safe_text(error.code, "scan_diagnostic"), "stage": error.stage.value,
         "message": _safe_text(error.message, "Diagnostic text withheld."), "evidence_ids": list(error.evidence_ids)}
        for error in run.errors
    ]
    for row in diagnostics:
        locations = []
        for eid in row["evidence_ids"]:
            entry = by_evidence[eid]
            position = modern_line_location(entry.locator)
            path = position[0] if position else entry.locator.partition(":")[0]
            if modern_format(path.rpartition("/")[2]) and entry.content_hash and entry.content_hash.algorithm == "sha256":
                location = _evidence(eid, path, entry.locator, entry.content_hash.value)
                if location["file_path"]:
                    locations.append(location)
        if locations:
            row["evidence"] = locations
    if skipped_entries:
        diagnostics.append({"code": "directory_entries_skipped", "stage": "ingestion",
                            "message": f"Skipped {skipped_entries} unsafe directory entries.", "evidence_ids": []})
    conflict_count = sum(item["status"] == "confirmed" for item in conflicts)
    incompatible_count = compatibility["summary"]["incompatible_count"]
    review_required_count = compatibility["summary"]["review_required_count"]
    partial = run.status == ScanStatus.PARTIAL or bool(skipped_entries)
    ai_overview = None
    if any(a.asset_type in ASSET_TYPES for a in run.ai_assets):
        ai_usage = ai_usage or run.project.usage or UsageDeclaration()
        ai_overview = build_ai_compliance(run, usage=ai_usage)
    source_header_overview = None
    if has_source_header_facts(run):
        source_header_overview = build_source_headers_report(
            run,
            usage=usage,
            target_license=compatibility["target"]["license"],
            root_license_checks=root_checks,
        )
    container_overview = None
    if has_container_facts(run):
        container_overview = build_container_compliance(run, usage=ai_usage or usage)
    evaluation = evaluate_policy(
        policy_compatibility, policy=organization_policy, waivers=waivers,
        root_license_checks=root_checks, diagnostics=diagnostics, skipped_entries=skipped_entries,
        policy_version_id=policy_version_id, now=policy_now,
        ai_assets=ai_overview["assets"] if ai_overview else (),
        source_header_files=source_header_overview["files"] if source_header_overview else (),
        container_images=container_overview["images"] if container_overview else (),
    )
    policy_counts = evaluation["counts"]
    source_header_conflict = bool(source_header_overview and source_header_overview["summary"]["conflict_files"])
    source_header_incompatible = bool(
        source_header_overview
        and any(
            row["code"] == SOURCE_HEADER_ROOT_CONFLICT and row.get("compatibility_status") == "INCOMPATIBLE"
            for row in source_header_overview["findings"]
        )
    )
    matches = {
        "policy": evaluation["overall_decision"] == "BLOCKED",
        "conflict": (
            conflict_count > 0
            or bool(ai_overview and ai_overview["summary"]["license_conflicts"])
            or source_header_conflict
        ),
        "copyleft": bool(findings),
        "partial": partial,
        "incompatible": incompatible_count > 0 or source_header_incompatible,
    }
    triggered = [rule for rule in sorted(set(fail_on)) if matches[rule]]
    show_mode = single_root or any("root_dir" in row for row in root_packages) or any(
        item["code"] in DISCOVERY_GAPS for item in diagnostics
    )
    document = {
        "schema_version": SCHEMA_VERSION,
        "input": {"kind": input_kind, "name": _safe_text(input_name, "[redacted]"), "sha256": input_sha256,
                  "root_digest": run.project.root_digest.value,
                  "excluded_dirs": sorted({name for name in excluded_dirs if _safe_path(name) is not None}),
                  **({"scan_mode": "single-root" if single_root else "monorepo"} if show_mode else {})},
        "scan": {"status": "partial" if partial else "completed",
                 "usage": {k: bool(usage.get(k)) for k in ("commercial", "distributed", "modified", "network_service")},
                 "component_count": len(components), "root_package_count": len(root_packages),
                 "ecosystem_counts": counts, "conflict_count": conflict_count,
                 "copyleft_count": len(findings), "incompatible_count": incompatible_count,
                 "review_required_count": review_required_count, "gap_count": len(diagnostics),
                 "policy_blocked_count": policy_counts["BLOCKED"], "policy_review_count": policy_counts["REVIEW_REQUIRED"],
                 "policy_waived_count": policy_counts["WAIVED"]},
        "root_packages": root_packages,
        "components": components,
        "conflicts": conflicts,
        "root_license_checks": root_checks,
        "copyleft_findings": sorted(findings, key=_json_key),
        "license_compatibility": compatibility,
        "policy_evaluation": evaluation,
        "diagnostics": sorted(diagnostics, key=_json_key),
        "policy": {"fail_on": sorted(set(fail_on)), "triggered": triggered, "exit_code": int(bool(triggered))},
    }
    if ai_overview is not None:
        document["ai_compliance"] = _ai_report(ai_overview, ai_usage)
    if source_header_overview is not None and (
        source_header_overview["summary"]["files_with_spdx"] > 0
        or source_header_overview["findings"]
        or source_header_overview["summary"]["diagnostics"]
        or evaluation.get("source_header_decisions")
    ):
        document["source_headers"] = {
            "schema_version": source_header_overview["schema_version"],
            "target_license": source_header_overview["target_license"],
            "summary": source_header_overview["summary"],
            "findings": source_header_overview["findings"],
        }
    if container_overview is not None:
        blocked_cnt = sum(
            1 for row in (evaluation.get("container_decisions") or ()) if row["decision"] == "BLOCKED"
        )
        document["container_compliance"] = {
            "schema_version": container_overview["schema_version"],
            "ruleset_version": container_overview["ruleset_version"],
            "summary": {**container_overview["summary"], "policy_blocked_count": blocked_cnt},
            "images": [
                {
                    "image_id": img["image_id"],
                    "manifest_path": img["manifest_path"],
                    "manifest_type": img["manifest_type"],
                    "stage_or_service": img["stage_or_service"],
                    "raw_ref": img["raw_ref"],
                    "base_family": img["base_family"],
                    "base_os_family": img["base_os_family"],
                    "pinned": img["pinned"],
                    "pinning_status": img["pinning_status"],
                    "risk_level": img["risk_level"],
                }
                for img in container_overview["images"]
            ],
            "findings": container_overview["findings"],
        }
    return redact_report_credentials(document)


def _summary(document: dict) -> list[tuple[str, object]]:
    scan, policy, source = document["scan"], document["policy"], document["input"]
    compat = document["license_compatibility"]
    return [
        ("Input", f"{source['name']} ({source['kind']})"),
        ("Status", scan["status"]),
        ("Components", scan["component_count"]),
        ("Root packages", scan["root_package_count"]),
        ("Target license", f"{compat['target']['license'] or 'UNKNOWN'} ({compat['target']['source']})"),
        ("Ecosystems", ", ".join(f"{name}={count}" for name, count in scan["ecosystem_counts"].items())),
        ("Usage", ", ".join(name for name, active in scan["usage"].items() if active) or "none"),
        ("Confirmed version conflicts", scan["conflict_count"]),
        ("Copyleft findings", scan["copyleft_count"]),
        ("Incompatible license verdicts", scan["incompatible_count"]),
        ("Review-required license verdicts", scan["review_required_count"]),
        ("Organization policy mode", document["policy_evaluation"]["mode"]),
        ("Organization policy decision", document["policy_evaluation"]["overall_decision"]),
        ("Policy blocked / review / waived",
         f"{scan['policy_blocked_count']} / {scan['policy_review_count']} / {scan['policy_waived_count']}"),
        ("Diagnostics", scan["gap_count"]),
        ("Fail-on policies", ", ".join(policy["fail_on"]) or "none"),
        ("Triggered policies", ", ".join(policy["triggered"]) or "none"),
        ("Exit code", policy["exit_code"]),
    ] + ([("AI assets", document["ai_compliance"]["summary"]["total_assets"]),
          ("AI license conflicts", document["ai_compliance"]["summary"]["license_conflicts"])]
         if "ai_compliance" in document else []) + (
        [("Source files scanned", document["source_headers"]["summary"]["total_source_files"]),
         ("Source header conflicts", document["source_headers"]["summary"]["conflict_files"]),
         ("Source header root conflicts", document["source_headers"]["summary"]["root_conflict_files"])]
        if "source_headers" in document else []
    ) + (
        [("Container manifests", document["container_compliance"]["summary"]["total_manifests"]),
         ("Container external images", document["container_compliance"]["summary"]["external_image_count"]),
         ("Container unpinned images", document["container_compliance"]["summary"]["unpinned_image_count"])]
        if "container_compliance" in document else []
    )


def _sections(document: dict) -> list[tuple[str, tuple[str, ...], list[tuple]]]:
    compat = document["license_compatibility"]
    evaluation = document["policy_evaluation"]
    return [
        ("Policy evaluation", ("Dependency", "Version", "Baseline", "Rule", "Before waiver", "Decision", "Evidence"), [
            (row["name"], row["version"], row["baseline_status"], row["policy_rule_id"], row["pre_waiver_decision"],
             row["decision"], ", ".join(row["evidence_ids"]))
            for row in evaluation["component_decisions"]
        ]),
        ("Policy pairwise decisions", ("License A", "License B", "Baseline", "Rule", "Decision"), [
            (row["license_a"], row["license_b"], row["baseline_status"], row["rule_id"], row["decision"])
            for row in evaluation["pairwise_decisions"]
        ]),
        ("Non-waivable blocks", ("Code", "Reason"), [
            (row["code"], row["rationale"]) for row in evaluation["non_waivable_blocks"]
        ]),
        ("Waiver audit", ("Waiver", "Status", "Reason"), [
            (row["waiver"]["waiver_id"], "WAIVED", row["waiver"]["reason"])
            for row in evaluation["component_decisions"] if row["waiver"]
        ] + [
            (row["waiver_id"], "IGNORED", row["reason_code"]) for row in evaluation["ignored_waivers"]
        ]),
        ("Root packages", ("Name", "Version", "Ecosystem", "SPDX"), [
            (f'{row["name"]} ({row["manifest_path"]})' if "manifest_path" in row else row["name"],
             row["version"], row.get("package_type", row["ecosystem"]), row["declared_license"])
            for row in document["root_packages"]
        ]),
        ("Root license evidence", ("File", "SHA-256", "Text profile", "Declared SPDX", "Conflict", "Support"), [
            (row["file_path"], row["sha256"], row["text_license"], row["declared_license"],
             "SPDX_TEXT_CONFLICT" if row["spdx_text_conflict"] else "—", row["support_state"])
            for row in document["root_license_checks"]
        ]),
        ("License compatibility (target <- dependency)", ("Component", "Version", "Ecosystem", "Declared SPDX", "Status", "Rule"), [
            (row["name"], row["version"], row["ecosystem"], row["declared_license"], row["status"], row["rule_id"])
            for row in compat["target_assessments"]
        ]),
        ("Pairwise license conflicts", ("License A", "License B", "Status", "Rule"), [
            (row["license_a"], row["license_b"], row["status"], row["rule_id"])
            for row in compat["pairwise_conflicts"]
        ]),
        ("Version conflicts", ("Ecosystem", "Name", "Status", "Declaration", "Lock"), [
            (row["ecosystem"], row["name"], row["status"], (row["declaration"] or {}).get("version"),
             (row["lock"] or {}).get("version"))
            for row in document["conflicts"]
        ]),
        ("Copyleft findings", ("Source", "SPDX", "Severity"), [
            (row["source"], row["license_id"], row["severity"]) for row in document["copyleft_findings"]
        ]),
        ("Diagnostics", ("Code", "Stage", "Message"), [
            (row["code"], row["stage"], row["message"]) for row in document["diagnostics"]
        ]),
    ]


def _display(value) -> str:
    return "—" if value is None else str(value).replace("\r", " ").replace("\n", " ")


_MD_PUNCTUATION = str.maketrans({value: f"&#{ord(value)};" for value in "\\|`[]*_~!@"})


def _table(headings, rows) -> list[str]:
    result = [
        "| " + " | ".join(headings) + " |",
        "| " + " | ".join("---" for _ in headings) + " |",
    ]
    result.extend("| " + " | ".join(escape(_display(cell)).translate(_MD_PUNCTUATION) for cell in row) + " |" for row in rows)
    return result


def _baseline_sections(document):
    delta = document["baseline_diff"]
    components = [
        (state, (change["after"] or change["before"])["name"],
         (change["after"] or change["before"])["root_dir"],
         (change["before"] or {}).get("version"), (change["after"] or {}).get("version"),
         (change["before"] or {}).get("declared_license"), (change["after"] or {}).get("declared_license"))
        for state, changes in delta["components"].items() for change in changes if state != "unchanged"
    ]
    policy = delta["policy_evaluation"]
    groups = {key: delta[key] for key in ("conflicts", "copyleft_findings", "root_license_checks", "diagnostics")}
    groups.update(delta["license_compatibility"])
    groups.update((key, changes) for key, changes in policy.items() if key != "waiver_changes")
    groups["waivers"] = policy["waiver_changes"]
    risks = []
    for name, changes_by_state in groups.items():
        for state, changes in changes_by_state.items():
            if state == "unchanged":
                continue
            for change in changes:
                before, after = change["before"] or {}, change["after"] or {}
                ref = after or before
                detail = ref.get("file_path") or ref.get("root_dir") or ref.get("rule_id")
                risks.append((name, state, ref.get("name") or ref.get("waiver_id") or ref.get("code"),
                              detail, before.get("status"), after.get("status"), after.get("reason_code")))
    warnings = [(row["field"], _json_key(row["baseline"]), _json_key(row["current"]), row["message"])
                for row in document["context_warnings"]]
    return [
        ("Baseline context warnings", ("Field", "Baseline", "Current", "Warning"), warnings),
        ("Baseline component delta", ("Change", "Package", "Subroot", "Old version", "New version", "Old SPDX", "New SPDX"), components),
        ("Baseline risk & policy delta", ("Dimension", "Change", "Subject", "Evidence or rule", "Before", "After", "Reason"), risks),
    ]


def render_report(document: dict, format: str, *, baseline_report: dict | None = None) -> str:
    if format == "json":
        return json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    if format == "sarif":
        from app.headless_scan_sarif import render_sarif
        return render_sarif(document, baseline_report=baseline_report)
    summary = _summary(document)
    sections = _sections(document)
    if "baseline_diff" in document:
        counts = document["baseline_diff"]["summary"]
        summary.extend([
            ("Baseline gate", ", ".join(document["policy"]["triggered"]) or "none"),
            ("Baseline context changes", len(document["context_warnings"])),
            ("Components added / removed / changed", " / ".join(str(counts["components"][key]) for key in ("added", "removed", "changed"))),
        ])
        summary.extend((key + " new / regressed / resolved / unchanged",
                        " / ".join(str(values[state]) for state in ("new", "regressed", "resolved", "unchanged")))
                       for key, values in counts["dimensions"].items())
        sections.extend(_baseline_sections(document))
    if format == "markdown":
        lines = ["# OpenGuard scan", "", *_table(("Field", "Value"), summary)]
        for title, headings, rows in sections:
            lines.extend(("", f"## {title}", "", *(_table(headings, rows) if rows else ["None observed."])))
    elif format == "text":
        lines = ["OpenGuard scan", *(_display(f"{label}: {value}") for label, value in summary)]
        for title, headings, rows in sections:
            lines.extend(("", title))
            lines.extend("  " + " | ".join(f"{label}: {_display(value)}" for label, value in zip(headings, row))
                         for row in rows)
            if not rows:
                lines.append("  None observed.")
    else:
        raise ValueError("scan_report_format_invalid")
    return "\n".join(lines) + "\n"
