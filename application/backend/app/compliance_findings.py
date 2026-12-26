"""Stable cross-scan findings shared by the change gate and the remediation backlog."""

from __future__ import annotations

from dataclasses import dataclass

from app.headless_scan_report import _safe_path, _safe_text
from app.scan_report_safety import public_workbench_text

SOFTWARE = "software"
AI = "ai"
SOURCE = "source_headers"
CONTAINERS = "containers"


@dataclass(frozen=True)
class Finding:
    domain: str
    code: str
    target: str
    paths: tuple[str, ...]
    summary: str
    action: str
    flags: tuple[str, ...]

    @property
    def key(self):
        # Scan IDs and content hashes change even when a finding does not.
        return self.domain, self.code, self.target, self.paths, self.flags

    @property
    def blocked(self):
        return "blocked" in self.flags


def safe_value(value, fallback="[redacted]"):
    if not isinstance(value, str):
        return fallback
    return public_workbench_text(_safe_text(value), fallback) or fallback


def coordinate(row):
    name = safe_value(row.get("name"))
    return f"{name} @ {safe_value(row.get('version'))}" if row.get("version") else name


def evidence_paths(row):
    return tuple(sorted({p for ev in row.get("evidence", ()) if (p := _safe_path(ev.get("file_path")))}))


def _domain_findings(doc):
    ai = doc.get("ai_compliance") or {}
    policy = doc.get("policy_evaluation") or {}
    ai_paths = {key: set(paths) for key, paths in doc.get("ai_paths", {}).items()}
    blocked_ai = {row["resource_id"] for row in policy.get("ai_asset_decisions") or ()
                  if row["decision"] == "BLOCKED"}
    for row in ai.get("findings", ()):
        paths = tuple(sorted({loc["file_path"] for loc in row["locations"] if _safe_path(loc.get("file_path"))}))
        ai_paths.setdefault(row["asset_id"], set()).update(paths)
        flags = ("blocked", "conflict") if row["code"] == "AI_LICENSE_CONFLICT" else ()
        if flags and row["asset_id"] in blocked_ai:
            flags += ("policy",)
        yield Finding(AI, row["code"], row["name"], paths, row["message"],
                      "比对模型卡、数据集卡与原始许可声明，核对使用及分发条件。", flags)
    for row in policy.get("ai_asset_decisions") or ():
        if row["decision"] == "PASS" or "AI_LICENSE_CONFLICT" in row["block_codes"]:
            continue
        flags = ("blocked", "policy") if row["decision"] == "BLOCKED" else ()
        paths = tuple(sorted(ai_paths.get(row["resource_id"], ())))
        yield Finding(AI, "AI_ASSET_POLICY_DENY" if flags else "AI_ASSET_POLICY_REVIEW",
                      row["name"], paths, row["rationale"], "核对团队模型与数据集使用规则。", flags)

    headers = doc.get("source_headers") or {}
    for row in headers.get("findings", ()):
        flags = ()
        if row["code"] == "SOURCE_HEADER_CONFLICT":
            flags = ("blocked", "conflict", "policy")
        elif row.get("compatibility_status") == "INCOMPATIBLE":
            flags = ("blocked", "incompatible")
        yield Finding(SOURCE, row["code"], row["locator"], (row["locator"],), row["message"],
                      "核对文件头、上游原件与项目目标许可，保留可验证的声明。", flags)
    for row in policy.get("source_header_decisions") or ():
        if row["decision"] == "PASS" or row["status"] == "conflict":
            continue
        flags = ("blocked", "policy") if row["decision"] == "BLOCKED" else ()
        yield Finding(SOURCE, "SOURCE_HEADER_POLICY_DENY" if flags else "SOURCE_HEADER_POLICY_REVIEW",
                      row["locator"], (row["locator"],), row["rationale"], "按组织策略复核该文件头。", flags)

    containers = doc.get("container_compliance") or {}
    for row in containers.get("findings", ()):
        target = " · ".join(value for value in (row["stage_or_service"], row["image_ref"]) if value)
        target = target or row["manifest_path"]
        action = ("记录镜像的 sha256 摘要并固定来源。" if row["code"] == "CONTAINER_IMAGE_UNPINNED"
                  else "核实镜像来源、系统包清单和再分发要求。")
        yield Finding(CONTAINERS, row["code"], target, (row["manifest_path"],), row["message"], action, ())
    for image in containers.get("images", ()):
        if image["risk_level"] == "high":
            yield Finding(CONTAINERS, "CONTAINER_HIGH_RISK", f"{image['stage_or_service']} · {image['raw_ref']}",
                          (image["manifest_path"],), "基础镜像包含高关注项。", "核对镜像许可和系统软件包。", ())
    for row in policy.get("container_decisions") or ():
        if row["decision"] == "PASS":
            continue
        flags = ("blocked", "policy") if row["decision"] == "BLOCKED" else ()
        yield Finding(CONTAINERS, "CONTAINER_POLICY_DENY" if flags else "CONTAINER_POLICY_REVIEW",
                      f"{row['stage_or_service']} · {row['image_ref']}", (row["manifest_path"],),
                      row["rationale"], "核对容器策略，改用符合要求的镜像。", flags)


def _software_findings(doc):
    from app.scanners.ecosystem_coordinates import report_family
    policy = doc.get("policy_evaluation") or {}
    compat = doc.get("license_compatibility") or {}
    components = {c["id"]: c for c in doc.get("components", ())}
    decisions = {row["resource_id"]: row for row in policy.get("component_decisions", ())}
    for row in compat.get("target_assessments", ()):
        decision = decisions.get(row["resource_id"], {})
        paths = evidence_paths(components.get(row["resource_id"], {}))
        family = report_family(components.get(row["resource_id"], row))
        target = f"{family}:{coordinate(row)}"
        if row["status"] == "INCOMPATIBLE":
            flags = ("blocked", "incompatible")
            if decision.get("decision") == "BLOCKED":
                flags += ("policy",)
            yield Finding(SOFTWARE, "LICENSE_INCOMPATIBLE", target, paths, row["rationale"],
                          "比对目标许可和分发方式，评估替代依赖或调整授权。", flags)
        elif decision.get("decision") == "BLOCKED":
            yield Finding(SOFTWARE, "POLICY_BLOCKED", target, paths, decision["policy_rationale"],
                          "核对命中的组织规则和组件版本，调整依赖或申请适用的豁免。", ("blocked", "policy"))
        elif decision.get("decision") != "WAIVED" and (
            decision.get("decision") in {"REVIEW_REQUIRED", "UNKNOWN"} or row["status"] in {"REVIEW_REQUIRED", "UNKNOWN"}
        ):
            yield Finding(SOFTWARE, "LICENSE_REVIEW", target, paths, row["rationale"],
                          "核对组件声明并补齐上游许可原件。", ())
    for row in compat.get("pairwise_conflicts", ()):
        if row["status"] not in {"INCOMPATIBLE", "REVIEW_REQUIRED"}:
            continue
        members = [*row["components_a"], *row["components_b"]]
        paths = tuple(sorted({path for c in members for path in evidence_paths(components.get(c["resource_id"], {}))}))
        flags = ("blocked", "incompatible", "policy") if row["status"] == "INCOMPATIBLE" else ()
        yield Finding(SOFTWARE, "PAIRWISE_CONFLICT", f"{row['license_a']} / {row['license_b']}", paths,
                      row["rationale"], "核对两组组件的组合及分发边界。", flags)
    for row in doc.get("conflicts", ()):
        paths = tuple(sorted({path for k in ("declaration", "lock") for path in evidence_paths(row.get(k) or {})}))
        flags = ("blocked", "conflict") if row["status"] == "confirmed" else ()
        selected = row.get("declaration") or row.get("lock") or {}
        family = report_family(components.get(selected.get("resource_id"), row))
        yield Finding(SOFTWARE, "DEPENDENCY_VERSION_CONFLICT", f"{family}:{row['name']}", paths,
                      "清单与锁文件版本需要核对。", "对齐声明版本和解析版本，重新生成锁文件。", flags)
    for row in doc.get("copyleft_findings", ()):
        comp = components.get(row.get("resource_id"))
        paths = evidence_paths(comp) if comp else (row.get("file_path"),)
        target = coordinate(comp) if comp else row["license_id"]
        yield Finding(SOFTWARE, "COPYLEFT_" + row["severity"].upper(), target, paths,
                      f"声明含 {row['license_id']}。", "核查分发场景的署名、源码和通知要求。", ("copyleft",))
    for row in policy.get("non_waivable_blocks", ()):
        if row["code"] == "SOURCE_HEADER_CONFLICT":
            continue
        target = row.get("file_path") or row.get("license_id") or "扫描输入"
        yield Finding(SOFTWARE, row["code"], target, (row.get("file_path"),), row["rationale"],
                      "复核原始输入和不可豁免的证据冲突。", ("blocked", "policy", "conflict"))
    for row in doc.get("diagnostics", ()):
        yield Finding(SOFTWARE, row["code"], row["stage"], evidence_paths(row), row["message"],
                      "核对缺失、截断或格式异常的材料，补齐后重新扫描。", ())


def findings(doc: dict) -> list[Finding]:
    unique = {}
    for item in (*_software_findings(doc), *_domain_findings(doc)):
        paths = tuple(sorted({p for p in item.paths if p and _safe_path(p) and public_workbench_text(p)}))
        safe = Finding(item.domain, safe_value(item.code), safe_value(item.target), paths,
                       safe_value(item.summary, "请核对关联扫描证据。"), item.action, item.flags)
        unique[safe.key] = safe
    return [unique[k] for k in sorted(unique)]
