"""Project verified local AI scan facts and explicit lineage into review conditions."""

from collections import defaultdict
import json
import posixpath
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

from app.ai_asset_facts import BOM_PRODUCER, PRODUCER, read_fact
from app.ai_asset_rules import evaluate_ai_license, normalize_ai_license, rule_directory
from app.domain.models import RiskFinding, ScanRun
from app.domain.usage import UsageDeclaration
from app.scan_report_safety import public_workbench_text

ASSET_TYPES = {"model", "dataset"}
AI_LICENSE_CONFLICT = "AI_LICENSE_CONFLICT"
AI_LINEAGE_LICENSE_MISMATCH = "AI_LINEAGE_LICENSE_MISMATCH"
AI_LICENSE_HIGH_RISK = "AI_LICENSE_HIGH_RISK"
AI_LICENSE_UNDECLARED = "AI_LICENSE_UNDECLARED"
RULE_MESSAGES = {
    AI_LICENSE_CONFLICT: ("本地 AI 许可声明冲突", "本地声明给出了不同许可。请逐项核对冲突位置和实际资产的许可原文。"),
    AI_LINEAGE_LICENSE_MISMATCH: ("AI 血缘许可待核对", "上游与下游声明存在条件差异。请核对基础资产许可和本次声明的版本范围。"),
    AI_LICENSE_HIGH_RISK: ("已声明用途需优先核对", "当前用途触发了 AI 许可核验项。请核对适用条款与授权记录。"),
    AI_LICENSE_UNDECLARED: ("AI 资产许可依据待核对", "本次扫描的本地许可依据有缺口。请补充资产版本对应的卡片或许可原件。"),
}
_UPSTREAM_REVIEW = {
    "derived_from": {"Llama-2-Community", "Llama-3.1-Community", "Llama-3.2-Community",
                     "Llama-3.3-Community", "Gemma-Terms-of-Use"},
    "trained_on": {"CC-BY-NC-4.0", "CC-BY-NC-SA-4.0", "CC-BY-SA-4.0", "CDLA-Sharing-1.0", "ODbL-1.0"},
}
_PERMISSIVE_RELABELLING = {"MIT", "Apache-2.0"}


def has_local_ai_facts(asset, ledger):
    return any(key in ledger and ledger[key].producer == PRODUCER for key in asset.evidence_ids)


def _location(entry):
    return {"evidence_id": entry.id, "locator": entry.locator,
            "sha256": entry.content_hash.value if entry.content_hash else None,
            "start_line": entry.start_line, "end_line": entry.end_line}


def _directory(path: str) -> str:
    return path.rpartition("/")[0]


def _target_key(value: str):
    if not value.startswith("https://"):
        return value
    url = urlsplit(value)
    if (url.netloc in {"huggingface.co", "modelscope.cn", "www.modelscope.cn"} and not url.query and not url.fragment):
        path = url.path.removeprefix("/datasets/").removeprefix("/models/").strip("/")
        if len(path.split("/")) == 2:
            return path
    return value


def _entry(asset, ledger, usage):
    facts, references = [], []
    for key in asset.evidence_ids:
        evidence = ledger.get(key)
        if evidence is None or public_workbench_text(evidence.locator) is None:
            continue
        fact = read_fact(evidence)
        spot = _location(evidence)
        if fact is None:
            reference = spot | {"source_format":"reference","method":evidence.detected_by.value}
            if evidence.producer == BOM_PRODUCER and evidence.excerpt:
                try:
                    observed = json.loads(evidence.excerpt)
                except ValueError:
                    observed = {}
                if (isinstance(observed,dict) and observed.get("field") in {"type","reported_license","derived_from","trained_on"}
                        and isinstance(observed.get("value"),str) and public_workbench_text(observed["value"])):
                    reference.update(source_format="ai_bom_observation",observed_field=observed["field"],
                                     observed_value=observed["value"],verification_status="pending")
            references.append(reference)
        else:
            facts.append(spot | fact)
    facts.sort(key=lambda e:(e["locator"], e["start_line"] or 0, e.get("pointer", ""), e["evidence_id"]))
    claims = []
    for row in facts:
        if row["field"] not in {"license", "license_name", "license_link"} or not isinstance(row["value"], str):
            continue
        resolved = normalize_ai_license(row["value"])
        # A link is still available as evidence even if it has no registered license ID.
        if row["field"] == "license_link" and resolved is None:
            continue
        claims.append({"license_id": resolved or "UNKNOWN", "raw_value": row["value"], "source_format": row["source_format"],
                       **{k:row[k] for k in ("evidence_id","locator","sha256","start_line","end_line")},
                       **({"pointer":row["pointer"]} if "pointer" in row else {})})
    known = sorted({c["license_id"] for c in claims if c["license_id"] != "UNKNOWN"})
    conflict = len(known) > 1
    license_id = known[0] if len(known) == 1 else None
    result = evaluate_ai_license(license_id, usage)
    gaps = [row for row in facts if row["field"] == "coverage_gap"]
    unknown_sources = [c for c in claims if c["license_id"] == "UNKNOWN"
                       and c["raw_value"].strip().casefold() not in {"other","custom","unknown","noassertion"}]
    if (gaps or unknown_sources) and result["risk_level"] == "low":
        result["risk_level"] = "review_required"
        result["checklist"].append("本地材料存在覆盖缺口或待核验声明。请核对相关文件。")
    alerts = []
    conflicts = []
    if conflict:
        result["risk_level"] = "high"
        result["risk_tags"] = ["ai_license_conflict"]
        result["checklist"] = [RULE_MESSAGES[AI_LICENSE_CONFLICT][1]]
        alerts.append(AI_LICENSE_CONFLICT)
        conflicts.append({"code":AI_LICENSE_CONFLICT, "severity":"high", "outcome":"review_required",
                          "non_waivable":True, "parties":claims})
    elif license_id is None:
        alerts.append(AI_LICENSE_UNDECLARED)
    elif result["risk_level"] == "high":
        alerts.append(AI_LICENSE_HIGH_RISK)
    files = [f for f in facts if f["field"] == "file_size" and f["source_format"] != "license_text"]
    roots = {_directory(f["locator"]) for f in files}
    root = next(iter(roots)) if len(roots) == 1 else None
    return {"asset_id":asset.id, "asset_type":asset.asset_type.value, "name":public_workbench_text(asset.name, "AI 资产"),
            "provider":public_workbench_text(asset.provider), "version":public_workbench_text(asset.version),
            "root_path":root, "evidence":facts + references, "license_claims":claims, "conflicts":conflicts,
            **result,"review_required":result["risk_level"] != "low", "alerts":alerts, "coverage_gaps":gaps,
            "remote_unverified_observations":[]}


def _aliases(entry):
    yield _target_key(entry["name"])
    for row in entry["evidence"]:
        if row.get("field") in {"model_name","dataset_name","model_id","dataset_id","name","@id","_name_or_path"}:
            if isinstance(row.get("value"), str):
                yield _target_key(row["value"])


def _edges(rows):
    names = defaultdict(set)
    locations = defaultdict(set)
    for entry in rows:
        for key in _aliases(entry):
            names[(entry["asset_type"], key)].add(entry["asset_id"])
        if entry["root_path"] is not None:
            locations[(entry["asset_type"], entry["root_path"] or ".")].add(entry["asset_id"])
            for row in entry["evidence"]:
                if row.get("field") == "file_size":
                    locations[(entry["asset_type"], row["locator"])].add(entry["asset_id"])
    edges = []
    for item in rows:
        seen = {}
        for source in item["evidence"]:
            field = source.get("field")
            if field not in {"base_model","datasets"} or not isinstance(source.get("value"), str):
                continue
            kind = "derived_from" if field == "base_model" else "trained_on"
            target_type = "model" if kind == "derived_from" else "dataset"
            value = source["value"]
            match = set(names[(target_type, _target_key(value))])
            if "://" not in value:
                relative = posixpath.normpath(posixpath.join(item["root_path"] or ".", value))
                if not relative.startswith(("../", "/")) and relative != "..":
                    match.update(locations[(target_type, relative)])
            match.discard(item["asset_id"])
            target_id = next(iter(match)) if len(match) == 1 else None
            key = (kind, value, target_id)
            edge = seen.get(key)
            if edge is None:
                edge = {"kind":kind, "source_asset_id":item["asset_id"], "target_asset_id":target_id,
                        "target_type":target_type, "target_ref":value, "evidence_ids":[]}
                seen[key] = edge
                edges.append(edge)
            if source["evidence_id"] not in edge["evidence_ids"]:
                edge["evidence_ids"].append(source["evidence_id"])
    return edges


def build_ai_compliance(run: ScanRun, *, usage: UsageDeclaration | None = None) -> dict:
    ledger = {e.id:e for e in run.evidence}
    usage = run.project.usage if usage is None else usage
    usage = usage if usage is not None else UsageDeclaration()
    assets = [_entry(a, ledger, usage) for a in sorted(run.ai_assets,key=lambda a:a.id) if a.asset_type in ASSET_TYPES]
    edges = _edges(assets)
    by_id = {a["asset_id"]:a for a in assets}
    mismatches = []
    for edge in edges:
        downstream = by_id[edge["source_asset_id"]]
        upstream = by_id.get(edge["target_asset_id"])
        if (upstream is None or upstream["resolved_license"] not in _UPSTREAM_REVIEW[edge["kind"]]
                or downstream["resolved_license"] not in _PERMISSIVE_RELABELLING):
            continue
        evidence = sorted(set(edge["evidence_ids"]) | {
            c["evidence_id"] for asset in (upstream, downstream) for c in asset["license_claims"]
        })
        mismatches.append(edge | {"code":AI_LINEAGE_LICENSE_MISMATCH,"severity":"high",
             "upstream_license":upstream["resolved_license"],"downstream_license":downstream["resolved_license"],
             "evidence_ids":evidence})
        if AI_LINEAGE_LICENSE_MISMATCH not in downstream["alerts"]:
            downstream["alerts"].append(AI_LINEAGE_LICENSE_MISMATCH)
            downstream["risk_tags"].append("ai_lineage_license_mismatch")
            downstream["risk_level"]="high"
            downstream["review_required"]=True
            downstream["checklist"].append(RULE_MESSAGES[AI_LINEAGE_LICENSE_MISMATCH][1])

    with_declaration = {edge["source_asset_id"] for edge in edges}
    for entry in assets:
        entry["lineage_status"] = "declared" if entry["asset_id"] in with_declaration else "undeclared"
        entry["next_action"] = entry["checklist"][-1]
    summary = {"total_assets":len(assets),"assets_with_license":sum(a["resolved_license"]!="UNKNOWN" for a in assets),
        "license_conflicts":sum(bool(a["conflicts"]) for a in assets),
        "undeclared_licenses":sum(a["resolved_license"]=="UNKNOWN" and not a["conflicts"] for a in assets),
        "lineage_mismatches":len(mismatches),"high_risk_assets":sum(a["risk_level"]=="high" for a in assets),
        "assets_with_coverage_gaps":sum(bool(a["coverage_gaps"]) for a in assets)}
    return {"schema_version":"openguard-ai-compliance/1","scan_id":run.id,"summary":summary,"assets":assets,
            "lineage_edges":edges,"lineage_mismatches":mismatches,
            "next_action":"请优先核对冲突、许可缺口和已声明用途关联的条款。" if assets else "本次扫描未记录模型或数据集资产。"}


def asset_findings(run: ScanRun) -> list[RiskFinding]:
    ledger = {e.id:e for e in run.evidence}
    if not any(a.asset_type in ASSET_TYPES and has_local_ai_facts(a, ledger) for a in run.ai_assets):
        return []
    report = build_ai_compliance(run)
    rule_version = rule_directory()["ruleset_version"]
    findings = []
    for row in report["assets"]:
        # Keep the frozen treatment of legacy reference-only scans.
        if not any("schema_version" in e for e in row["evidence"]):
            continue
        for code in row["alerts"]:
            title, message = RULE_MESSAGES[code]
            evidence = {e["evidence_id"] for e in row["evidence"]}
            if code == AI_LINEAGE_LICENSE_MISMATCH:
                evidence.update(e for edge in report["lineage_mismatches"]
                                if edge["source_asset_id"] == row["asset_id"] for e in edge["evidence_ids"])
            findings.append(RiskFinding(
                id="rsk_" + str(uuid5(NAMESPACE_URL, f"openguard:{code}:{row['asset_id']}")),
                resource_kind="ai_asset",resource_id=row["asset_id"],outcome="review_required",
                severity="medium" if code==AI_LICENSE_UNDECLARED else "high",title=title,description=message,
                rule_id=code,rule_version=rule_version,trigger=message,evidence_ids=sorted(evidence),confidence=0.9,
            ))
    return findings
