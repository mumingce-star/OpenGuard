"""SARIF 2.1.0 projection of a completed CLI report. No policy is re-evaluated here."""

from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from app.scanners.modern_dependency_sources import modern_line_location
import stat
from urllib.parse import quote, unquote

from app.headless_scan_report import _safe_path, _safe_text

_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
_TOOL_URI = "https://github.com/mumingce-star/OpenGuard"
_RULES = {
    "OG-POLICY-BLOCKED": ("PolicyBlocked", "组织策略阻断", "error", "governance"),
    "OG-POLICY-REVIEW": ("PolicyReview", "组织策略要求人工复核", "warning", "governance"),
    "OG-POLICY-WAIVED": ("PolicyWaived", "组织策略命中有效限时豁免", "note", "governance"),
    "OG-POLICY-NON-WAIVABLE": ("NonWaivable", "不可豁免的证据或输入问题", "error", "governance"),
    "OG-POLICY-PAIRWISE": ("PolicyPair", "组织策略中的成对许可证发现", "warning", "governance"),
    "OG-COMPAT-INCOMPATIBLE": ("LicenseIncompatible", "许可证与目标不兼容", "error", "license"),
    "OG-COMPAT-REVIEW": ("LicenseReview", "许可证兼容性需要复核", "warning", "license"),
    "OG-COMPAT-PAIRWISE-CONFLICT": ("LicensePair", "成对许可证兼容性发现", "warning", "license"),
    "OG-ROOT-SPDX-CONFLICT": ("RootLicenseConflict", "根许可证声明与正文冲突", "error", "license"),
    "OG-COPYLEFT-STRONG": ("StrongCopyleft", "发现强 Copyleft 许可证", "error", "license"),
    "OG-COPYLEFT-WEAK": ("WeakCopyleft", "发现弱 Copyleft 许可证", "warning", "license"),
    "OG-VERSION-CONFLICT": ("VersionConflict", "声明与锁文件的依赖版本有冲突或待核对", "warning", "dependency"),
    "AI_LICENSE_CONFLICT": ("AiLicenseConflict", "本地 AI 许可声明冲突", "error", "ai-license"),
    "AI_LINEAGE_LICENSE_MISMATCH": ("AiLineageLicenseMismatch", "AI 血缘许可待核对", "warning", "ai-license"),
    "AI_LICENSE_HIGH_RISK": ("AiLicenseHighRisk", "AI 资产用途需优先核对", "warning", "ai-license"),
    "AI_LICENSE_UNDECLARED": ("AiLicenseUndeclared", "AI 资产许可依据待核对", "warning", "ai-license"),
    "AI_ASSET_POLICY_DENY": ("AiAssetPolicyDeny", "组织策略阻断 AI 资产", "error", "ai-license"),
    "SOURCE_HEADER_CONFLICT": ("SourceHeaderConflict", "单文件源码头 SPDX 声明冲突", "error", "source-header"),
    "SOURCE_HEADER_ROOT_CONFLICT": ("SourceHeaderRootConflict", "源码头许可与项目根目标许可冲突或待复核", "error", "source-header"),
    "SOURCE_HEADER_UNKNOWN": ("SourceHeaderUnknown", "源码头 SPDX 表达式待核验", "warning", "source-header"),
    "SOURCE_HEADER_POLICY_DENY": ("SourceHeaderPolicyDeny", "组织策略阻断源码头声明", "error", "source-header"),
    "CONTAINER_IMAGE_UNPINNED": ("ContainerImageUnpinned", "容器基础镜像未固定不可变摘要", "warning", "container"),
    "CONTAINER_BASE_REDISTRIBUTION_NOTICE": ("ContainerBaseRedistributionNotice", "容器基础层或系统包分发核验提醒", "note", "container"),
    "CONTAINER_DYNAMIC_SOURCE_GAP": ("ContainerDynamicSourceGap", "容器清单存在动态变量或静态解析缺口", "warning", "container"),
    "CONTAINER_POLICY_DENY": ("ContainerPolicyDeny", "组织策略阻断容器镜像配置", "error", "container"),
    "OG-SCAN-DIAGNOSTIC": ("ScanDiagnostic", "扫描诊断", "warning", "scan"),
}
# SemVer numeric identifiers may not have leading zeroes, except in build metadata.
_NUMBER = r"(?:0|[1-9][0-9]*)"
_PRERELEASE = r"(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][A-Za-z0-9-]*)"
_VERSION = re.compile(rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}(?:-{_PRERELEASE}(?:\.{_PRERELEASE})*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_SEPARATED_SLASH = re.compile(r"(?<=\S) +/ +(?=\S)")


def _package_version(root: Path) -> str:
    try:
        fd = os.open(root / "VERSION.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if stat.S_ISREG(info.st_mode) and 0 < info.st_size <= 65536:
                raw = source.read(65537)
                if len(raw) == info.st_size:
                    version = json.loads(raw)["version"]
                    if isinstance(version, str) and _VERSION.fullmatch(version):
                        return version
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        pass
    return "0.0.0"


def _text(value, fallback=None):
    if not isinstance(value, str) or not value:
        return fallback
    line = re.sub(r"\r\n?|\n", " ", value)
    candidate = line
    for _ in range(5):
        probe = _SEPARATED_SLASH.sub(" ", candidate)
        if _safe_text(probe) is None or re.search(r"(?:^|[ /])\.\.(?:[/ ]|$)", probe):
            return fallback
        decoded = unquote(candidate)
        if decoded == candidate:
            return line
        candidate = decoded
    return fallback


def _uri(path):
    if not isinstance(path, str) or path == "[redacted]" or _safe_path(path) is None or _text(path) is None:
        return None
    # Treat artifact names as paths, never as URI schemes, authorities or query strings.
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", path) or any(
        part in ("", ".", "..") for part in unquote(path).split("/")
    ):
        return None
    return quote(path, safe="/-._~")


def _key(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _clean(value):
    if isinstance(value, str):
        return _text(value, "[redacted]")
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items() if item is not None}
    return value


def _artifact_location(uri):
    return {"uri": uri, "uriBaseId": "%SRCROOT%"}


def _collect_findings(document: dict):
    evidence_paths = defaultdict(set)
    regions = defaultdict(set)
    file_hashes = defaultdict(set)
    components = {row["id"]: row for row in document["components"]}

    def record_file(path, digest, evidence_id=None):
        uri = _uri(path)
        if uri:
            hashes = file_hashes[uri]
            if isinstance(digest, str) and _DIGEST.fullmatch(digest):
                hashes.add(digest)
            if evidence_id:
                evidence_paths[evidence_id].add(uri)
        return uri

    for component in components.values():
        for item in component["evidence"]:
            uri = record_file(item["file_path"], item["source_sha256"], item["evidence_id"])
            if uri and item.get("locator") and (position := modern_line_location(item["locator"])):
                regions[item["evidence_id"], uri].add(position[1:])
    for check in document["root_license_checks"]:
        record_file(check["file_path"], check["sha256"])
    for diagnostic in document["diagnostics"]:
        for item in diagnostic.get("evidence", ()):
            uri = record_file(item["file_path"], item["source_sha256"], item["evidence_id"])
            if uri and item.get("locator") and (position := modern_line_location(item["locator"])):
                regions[item["evidence_id"], uri].add(position[1:])

    results = {}

    def add(rule, message, *, properties, ids=(), paths=(), level=None, suppression=None):
        props = _clean(properties)
        evidence = sorted({value for identifier in ids if (value := _text(identifier))})
        uris = {uri for path in paths if (uri := _uri(path))}
        for identifier in evidence:
            uris.update(evidence_paths.get(identifier, ()))

        # A message or expiry change does not change the identity of this finding.
        scope = {key: value for key, value in props.items() if key != "decision"}
        fingerprint = sha256(_key([rule, scope, sorted(uris)]).encode("utf-8")).hexdigest()
        result_key = (rule, fingerprint)
        existing = results.get(result_key)
        if existing:
            evidence = sorted(set(evidence).union(existing["properties"].get("evidence_ids", ())))
        if evidence:
            props["evidence_ids"] = evidence
        item = {
            "ruleId": rule,
            "level": level or _RULES[rule][2],
            "message": {"text": _text(message, _RULES[rule][1])},
            "partialFingerprints": {"openguardFindingHash/v1": fingerprint},
            "properties": props,
        }
        if uris:
            item["locations"] = []
            for uri in sorted(uris):
                positions = {pos for identifier in evidence for pos in regions.get((identifier, uri), ())}
                for position in sorted(positions) or (None,):
                    physical = {"artifactLocation": _artifact_location(uri)}
                    if position:
                        physical["region"] = {"startLine": position[0], "endLine": position[1]}
                    item["locations"].append({"physicalLocation": physical})
        if suppression:
            item["suppressions"] = [suppression]
        results[result_key] = item

    def coordinates(row):
        observed = components.get(row.get("resource_id"), row)
        extra = {"package_type": observed["package_type"]} if "package_type" in observed else {}
        return {**extra, "component": row.get("name"), "version": row.get("version"),
                "ecosystem": row.get("ecosystem"), "declared_license": row.get("declared_license")}

    def refs(component):
        return [entry["evidence_id"] for entry in component.get("evidence", ())]

    evaluation = document["policy_evaluation"]
    policy_rules = {
        "BLOCKED": "OG-POLICY-BLOCKED",
        "REVIEW_REQUIRED": "OG-POLICY-REVIEW",
        "WAIVED": "OG-POLICY-WAIVED",
    }
    if evaluation["mode"] != "none":
        for row in evaluation["component_decisions"]:
            decision = row["decision"]
            if decision not in policy_rules:
                continue
            waiver = row["waiver"]
            suppression = None
            if decision == "WAIVED" and waiver is not None:
                suppression = {
                    "kind": "external",
                    "status": "accepted",
                    "justification": _text(waiver["reason"], "豁免理由已脱敏"),
                    "properties": _clean({"waiver_id": waiver["waiver_id"], "policy_rule_id": row["policy_rule_id"],
                                          "expires_at": waiver["expires_at"]}),
                }
            add(policy_rules[decision], row["policy_rationale"], ids=row["evidence_ids"], suppression=suppression,
                properties={**coordinates(row), "decision": decision, "policy_rule_id": row["policy_rule_id"],
                            "baseline_rule_id": row["baseline_rule_id"]})
    for block in evaluation["non_waivable_blocks"]:
        component = components.get(block.get("resource_id"), {})
        add("OG-POLICY-NON-WAIVABLE", block["rationale"], ids=refs(component), paths=[block.get("file_path")],
            properties={**coordinates(component), "reason_code": block["code"]})

    compat = document["license_compatibility"]
    for row in compat["target_assessments"]:
        rule = {"INCOMPATIBLE": "OG-COMPAT-INCOMPATIBLE", "REVIEW_REQUIRED": "OG-COMPAT-REVIEW"}.get(row["status"])
        if rule:
            add(rule, row["rationale"], ids=row["evidence_ids"], properties={
                **coordinates(row), "compatibility_rule": row["rule_id"], "target_license": compat["target"]["license"],
            })
    pairs = [("OG-COMPAT-PAIRWISE-CONFLICT", compat["pairwise_conflicts"], "status")]
    if evaluation["mode"] != "none":
        pairs.append(("OG-POLICY-PAIRWISE", evaluation["pairwise_decisions"], "baseline_status"))
    for rule, rows, field in pairs:
        for row in rows:
            status = row[field]
            if status in ("INCOMPATIBLE", "REVIEW_REQUIRED"):
                ids = [eid for component in row["components_a"] + row["components_b"] for eid in component["evidence_ids"]]
                add(rule, row["rationale"], ids=ids, level="error" if status == "INCOMPATIBLE" else "warning",
                    properties={"licenses": sorted((row["license_a"], row["license_b"])),
                                "reason_code": row["rule_id"], "status": status})

    for check in document["root_license_checks"]:
        if check["spdx_text_conflict"]:
            component = components.get(check["root_package_id"], {})
            add("OG-ROOT-SPDX-CONFLICT", "根许可证声明与文件正文不一致", paths=[check["file_path"]], ids=refs(component),
                properties={**coordinates(component), "text_license": check["text_license"]})
    for row in document["copyleft_findings"]:
        component = components.get(row.get("resource_id"), {})
        rule = "OG-COPYLEFT-STRONG" if row["severity"] == "strong" else "OG-COPYLEFT-WEAK"
        add(rule, f"{row['license_id']}：{_RULES[rule][1]}", paths=[row.get("file_path")], ids=refs(component),
            properties={**coordinates(component), "license": row["license_id"], "source": row["source"]})
    for conflict in document["conflicts"]:
        declared, locked = conflict.get("declaration") or {}, conflict.get("lock") or {}
        entries = [entry for side in (declared, locked) for entry in side.get("evidence", ())]
        add("OG-VERSION-CONFLICT", "请核对清单声明与锁文件中的依赖版本",
            ids=[entry["evidence_id"] for entry in entries], paths=[entry.get("file_path") for entry in entries],
            level="error" if conflict["status"] == "confirmed" else "warning",
            properties={"component": conflict["name"], "ecosystem": conflict["ecosystem"], "status": conflict["status"],
                        **{key: value for key, value in components.get(declared.get("resource_id"), {}).items()
                           if key == "package_type"},
                        "declaration_version": declared.get("version"), "lock_version": locked.get("version")})
    for diagnostic in document["diagnostics"]:
        add("OG-SCAN-DIAGNOSTIC", diagnostic["message"], ids=diagnostic["evidence_ids"],
            properties={"code": diagnostic["code"], "stage": diagnostic["stage"]},
            level="warning" if document["scan"]["status"] == "partial" else "note")
    if document["scan"]["status"] == "partial" and not document["diagnostics"]:
        add("OG-SCAN-DIAGNOSTIC", "扫描未完整覆盖输入", properties={"code": "partial_scan"}, level="warning")

    ai = (document.get("ai_compliance") or {}).get("findings", ())
    for row in ai:
        for loc in row["locations"]:
            uri = record_file(loc["file_path"], loc["sha256"], loc["evidence_id"])
            start, end = loc["start_line"], loc["end_line"]
            if uri and type(start) is int and type(end) is int and 1 <= start <= end:
                regions[loc["evidence_id"], uri].add((start,end))
        add(row["code"],row["message"],ids=[x["evidence_id"] for x in row["locations"]],
            properties={"asset_id":row["asset_id"],"asset_type":row["asset_type"],"asset_name":row["name"],
                        "license_id":row["license_id"]})
    for row in evaluation.get("ai_asset_decisions") or ():
        if row["decision"] == "BLOCKED" and "AI_ASSET_POLICY_DENY" in row["block_codes"]:
            locations = [loc for finding in ai if finding["asset_id"] == row["resource_id"] for loc in finding["locations"]]
            add("AI_ASSET_POLICY_DENY",row["rationale"],ids=[x["evidence_id"] for x in locations],
                properties={"asset_id":row["resource_id"],"asset_type":row["asset_type"],"asset_name":row["name"],
                            "license_id":row["declared_license"],"policy_rules":row["matched_rule_ids"]})

    source_findings = (document.get("source_headers") or {}).get("findings", ())
    for row in source_findings:
        uri = record_file(row.get("locator"), row.get("sha256"))
        start, end = row.get("start_line"), row.get("end_line")
        for eid in row.get("evidence_ids", ()):
            record_file(row.get("locator"), row.get("sha256"), eid)
            if uri and type(start) is int and type(end) is int and 1 <= start <= end:
                regions[eid, uri].add((start, end))
        level = "warning" if row["code"] == "SOURCE_HEADER_ROOT_CONFLICT" and row.get("compatibility_status") == "REVIEW_REQUIRED" else None
        add(
            row["code"],
            row["message"],
            ids=row.get("evidence_ids", ()),
            paths=[row.get("locator")],
            level=level,
            properties={
                "locator": row.get("locator"),
                "resolved_license": row.get("resolved_license"),
                "target_license": row.get("target_license"),
                "compatibility_status": row.get("compatibility_status"),
                "rule_id": row.get("rule_id"),
            },
        )
    for row in evaluation.get("source_header_decisions") or ():
        if row["decision"] == "BLOCKED" and "SOURCE_HEADER_POLICY_DENY" in row["block_codes"]:
            add(
                "SOURCE_HEADER_POLICY_DENY",
                row["rationale"],
                paths=[row.get("locator")],
                properties={
                    "locator": row.get("locator"),
                    "status": row.get("status"),
                    "declared_license": row.get("declared_license"),
                    "policy_rules": row.get("matched_rule_ids"),
                },
            )

    container_findings = (document.get("container_compliance") or {}).get("findings", ())
    for row in container_findings:
        uri = record_file(row.get("manifest_path"), row.get("sha256"))
        start, end = row.get("start_line"), row.get("end_line")
        for eid in row.get("evidence_ids", ()):
            record_file(row.get("manifest_path"), row.get("sha256"), eid)
            if uri and type(start) is int and type(end) is int and 1 <= start <= end:
                regions[eid, uri].add((start, end))
        add(
            row["code"],
            row["message"],
            ids=row.get("evidence_ids", ()),
            paths=[row.get("manifest_path")],
            properties={
                "manifest_path": row.get("manifest_path"),
                "manifest_type": row.get("manifest_type"),
                "stage_or_service": row.get("stage_or_service"),
                "image_ref": row.get("image_ref"),
                "base_family": row.get("base_family"),
                "package": row.get("package"),
                "gap_code": row.get("gap_code"),
            },
        )
    for row in evaluation.get("container_decisions") or ():
        if row["decision"] == "BLOCKED" and "CONTAINER_POLICY_DENY" in row["block_codes"]:
            add(
                "CONTAINER_POLICY_DENY",
                row["rationale"],
                paths=[row.get("manifest_path")],
                properties={
                    "image_id": row.get("image_id"),
                    "manifest_path": row.get("manifest_path"),
                    "stage_or_service": row.get("stage_or_service"),
                    "image_ref": row.get("image_ref"),
                    "base_family": row.get("base_family"),
                    "policy_rules": row.get("matched_rule_ids"),
                },
            )
    return results, file_hashes


def render_sarif(document: dict, *, baseline_report: dict | None = None) -> str:
    results, file_hashes = _collect_findings(document)
    compat, evaluation = document["license_compatibility"], document["policy_evaluation"]
    baseline_properties = {}
    if "baseline_diff" in document and baseline_report is not None:
        before, baseline_files = _collect_findings(baseline_report)
        counts = dict.fromkeys(("new", "unchanged", "absent"), 0)
        for key, finding in results.items():
            state = "unchanged" if key in before else "new"
            finding["baselineState"] = state
            counts[state] += 1
        for key in before.keys() - results.keys():
            finding = before[key]
            results[key] = {**finding, "baselineState": "absent", "level": "note"}
            counts["absent"] += 1
            for location in finding.get("locations", ()):
                uri = location["physicalLocation"]["artifactLocation"]["uri"]
                file_hashes.setdefault(uri, baseline_files[uri])
        baseline_properties = {
            "baseline_compared": True, "baseline_counts": counts, "context_warnings": document["context_warnings"],
        }
    rules = []
    for rule in sorted({rule for rule, _ in results}):
        name, description, level, category = _RULES[rule]
        rules.append({"id": rule, "name": name, "shortDescription": {"text": description},
                      "defaultConfiguration": {"level": level}, "properties": {"category": category}})
    artifacts = []
    for uri, hashes in sorted(file_hashes.items()):
        artifact = {"location": _artifact_location(uri)}
        if len(hashes) == 1:
            artifact["hashes"] = {"sha-256": next(iter(hashes))}
        artifacts.append(artifact)
    properties = {
        "cli_schema_version": document["schema_version"],
        "input_sha256": document["input"]["sha256"],
        "root_digest": document["input"]["root_digest"],
        "scan_status": document["scan"]["status"],
        "usage": document["scan"]["usage"],
        "target_license": compat["target"]["license"],
        "policy_mode": evaluation["mode"],
        "overall_decision": evaluation["overall_decision"],
        "fail_on": document["policy"]["fail_on"],
        "triggered": document["policy"]["triggered"],
        "root_packages": [{key: c[key] for key in ("name", "version", "ecosystem", "manifest_path", "root_dir") if key in c} for c in document["root_packages"]],
        "component_count": document["scan"]["component_count"],
        **baseline_properties,
    }
    driver = {"name": "OpenGuard", "informationUri": _TOOL_URI,
              "semanticVersion": _package_version(Path(__file__).resolve().parents[3]), "rules": rules}
    invocation = {"executionSuccessful": True, "exitCode": document["policy"]["exit_code"],
                  "properties": {key: _clean(value) for key, value in properties.items()}}
    run = {"tool": {"driver": driver}, "artifacts": artifacts, "results": [results[key] for key in sorted(results)],
           "invocations": [invocation]}
    return json.dumps({"$schema": _SCHEMA, "version": "2.1.0", "runs": [run]},
                      ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
