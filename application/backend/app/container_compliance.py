"""Offline container manifest compliance evaluation and projection engine."""

from __future__ import annotations

from collections.abc import Mapping
from hashlib import sha256
import json

from app.container_facts import read_container_fact
from app.container_rules import (
    container_rule_directory,
    evaluate_container_image,
    match_package_notice,
)
from app.domain.models import ScanRun
from app.domain.usage import UsageDeclaration

SCHEMA_VERSION = "openguard-container-compliance/1"
CONTAINER_IMAGE_UNPINNED = "CONTAINER_IMAGE_UNPINNED"
CONTAINER_BASE_REDISTRIBUTION_NOTICE = "CONTAINER_BASE_REDISTRIBUTION_NOTICE"
CONTAINER_DYNAMIC_SOURCE_GAP = "CONTAINER_DYNAMIC_SOURCE_GAP"
CONTAINER_POLICY_DENY = "CONTAINER_POLICY_DENY"


def has_container_facts(run: ScanRun) -> bool:
    return any(read_container_fact(entry) is not None for entry in run.evidence)


def _image_id(manifest_path: str, stage_or_service: str, raw_ref: str) -> str:
    payload = json.dumps([manifest_path, stage_or_service, raw_ref], ensure_ascii=False, separators=(",", ":"))
    return "cnt_" + sha256(payload.encode("utf-8")).hexdigest()[:24]


def build_container_compliance(
    run: ScanRun,
    *,
    usage: UsageDeclaration | Mapping[str, bool | None] | None = None,
) -> dict:
    """Project verified static container facts into a deterministic compliance report."""
    effective_usage = run.project.usage if usage is None else usage
    directory = container_rule_directory()

    manifests_by_path: dict[str, dict] = {}
    stage_facts: list[tuple] = []
    package_facts: list[tuple] = []
    compose_facts: list[tuple] = []
    gap_facts: list[tuple] = []

    for entry in run.evidence:
        fact = read_container_fact(entry)
        if fact is None:
            continue
        kind = fact["kind"]
        locator = entry.locator
        sha = entry.content_hash.value if entry.content_hash else None
        if kind == "manifest":
            manifests_by_path[locator] = {
                "path": locator,
                "sha256": sha,
                "manifest_type": fact["manifest_type"],
                "evidence_id": entry.id,
                "stages_or_services": [],
                "packages": [],
                "linked_manifests": [],
                "coverage_gaps": [],
            }
        elif kind == "stage_image":
            stage_facts.append((entry, fact))
        elif kind == "run_package":
            package_facts.append((entry, fact))
        elif kind == "compose_service":
            compose_facts.append((entry, fact))
        elif kind == "coverage_gap":
            gap_facts.append((entry, fact))

    # Ensure gap-only manifests (e.g. rejected YAML anchors or oversized manifests) still appear
    for entry, fact in gap_facts:
        manifests_by_path.setdefault(
            entry.locator,
            {
                "path": entry.locator,
                "sha256": entry.content_hash.value if entry.content_hash else None,
                "manifest_type": fact.get("manifest_type", "dockerfile"),
                "evidence_id": entry.id,
                "stages_or_services": [],
                "packages": [],
                "linked_manifests": [],
                "coverage_gaps": [],
            },
        )

    dockerfile_paths = {p for p, m in manifests_by_path.items() if m["manifest_type"] == "dockerfile"}
    images: list[dict] = []
    findings: list[dict] = []

    # Process Dockerfile stages
    for entry, fact in sorted(stage_facts, key=lambda pair: (pair[0].locator.encode("utf-8"), pair[1]["stage_index"])):
        manifest = manifests_by_path[entry.locator]
        stage_info = {
            "kind": "stage",
            "stage_index": fact["stage_index"],
            "name": fact["stage_name"],
            "stage_role": fact["stage_role"],
            "is_internal_stage_ref": bool(fact["internal"]),
            "raw_ref": fact["raw_ref"],
            "start_line": entry.start_line,
            "end_line": entry.end_line,
            "evidence_id": entry.id,
        }
        manifest["stages_or_services"].append(stage_info)
        if fact["internal"]:
            continue
        evaluated = evaluate_container_image(
            image_name=fact["image_name"],
            registry=fact["registry"],
            tag=fact["tag"],
            pinning_status=fact["pinning"],
            has_dynamic_gap=bool(fact["dynamic"]),
            usage=effective_usage,
        )
        img_id = _image_id(entry.locator, fact["stage_name"], fact["raw_ref"])
        alerts: list[str] = []
        if fact["pinning"] in {"floating_tag", "tag_only"} and not fact["dynamic"]:
            alerts.append(CONTAINER_IMAGE_UNPINNED)
            msg = (
                f"{entry.locator} 阶段 {fact['stage_name']} 引用了浮动标签镜像 {fact['raw_ref']}。请固定到不可变 @sha256: 摘要。"
                if fact["pinning"] == "floating_tag"
                else f"{entry.locator} 阶段 {fact['stage_name']} 引用了未固定摘要的标签镜像 {fact['raw_ref']}。建议补充 @sha256: 摘要。"
            )
            findings.append({
                "code": CONTAINER_IMAGE_UNPINNED,
                "severity": "warning",
                "manifest_path": entry.locator,
                "manifest_type": "dockerfile",
                "stage_or_service": fact["stage_name"],
                "image_id": img_id,
                "image_ref": fact["raw_ref"],
                "pinning_status": fact["pinning"],
                "base_family": evaluated["base_family"],
                "sha256": entry.content_hash.value if entry.content_hash else None,
                "start_line": entry.start_line,
                "end_line": entry.end_line,
                "evidence_ids": [entry.id],
                "message": msg,
            })
        if evaluated["base_family"] != "scratch" and not fact["dynamic"]:
            alerts.append(CONTAINER_BASE_REDISTRIBUTION_NOTICE)
            findings.append({
                "code": CONTAINER_BASE_REDISTRIBUTION_NOTICE,
                "severity": "note",
                "manifest_path": entry.locator,
                "manifest_type": "dockerfile",
                "stage_or_service": fact["stage_name"],
                "image_id": img_id,
                "image_ref": fact["raw_ref"],
                "pinning_status": fact["pinning"],
                "base_family": evaluated["base_family"],
                "sha256": entry.content_hash.value if entry.content_hash else None,
                "start_line": entry.start_line,
                "end_line": entry.end_line,
                "evidence_ids": [entry.id],
                "message": f"{entry.locator} 阶段 {fact['stage_name']} 使用基础镜像 {fact['raw_ref']}（{evaluated['base_family']} / {evaluated['base_os_family']}）。{evaluated['checklist'][0]}",
            })

        images.append({
            "image_id": img_id,
            "manifest_path": entry.locator,
            "manifest_type": "dockerfile",
            "stage_or_service": fact["stage_name"],
            "stage_role": fact["stage_role"],
            "raw_ref": fact["raw_ref"],
            "registry": fact["registry"],
            "image_name": fact["image_name"],
            "tag": fact["tag"],
            "digest": fact["digest"],
            "pinned": fact["pinning"] in {"digest_pinned", "exempt"},
            "pinning_status": fact["pinning"],
            "has_dynamic_gap": bool(fact["dynamic"]),
            "sha256": entry.content_hash.value if entry.content_hash else None,
            "start_line": entry.start_line,
            "end_line": entry.end_line,
            "evidence_ids": [entry.id],
            "alerts": alerts,
            **evaluated,
        })

    # Process RUN static packages
    for entry, fact in sorted(package_facts, key=lambda pair: (pair[0].locator.encode("utf-8"), pair[0].start_line or 0, pair[1]["package"])):
        manifest = manifests_by_path[entry.locator]
        notice = match_package_notice(fact["package"], manager=fact["manager"])
        pkg_row = {
            "stage_name": fact["stage_name"],
            "manager": fact["manager"],
            "package": fact["package"],
            "start_line": entry.start_line,
            "end_line": entry.end_line,
            "evidence_id": entry.id,
            "notice_matched": notice is not None,
            "license_hint": notice["license_hint"] if notice else None,
            "redistribution_risk": notice["redistribution_risk"] if notice else "low",
        }
        manifest["packages"].append(pkg_row)
        if notice is not None:
            findings.append({
                "code": CONTAINER_BASE_REDISTRIBUTION_NOTICE,
                "severity": "note",
                "manifest_path": entry.locator,
                "manifest_type": "dockerfile",
                "stage_or_service": fact["stage_name"],
                "image_id": None,
                "image_ref": None,
                "package": fact["package"],
                "manager": fact["manager"],
                "license_hint": notice["license_hint"],
                "base_family": None,
                "sha256": entry.content_hash.value if entry.content_hash else None,
                "start_line": entry.start_line,
                "end_line": entry.end_line,
                "evidence_ids": [entry.id],
                "message": (
                    f"{entry.locator} 阶段 {fact['stage_name']} 静态安装了系统包 {fact['package']}"
                    f"（{fact['manager']}，提示许可 {notice['license_hint']}）。{notice['verification_checklist'][0]}"
                ),
            })

    # Process Compose services
    for entry, fact in sorted(compose_facts, key=lambda pair: (pair[0].locator.encode("utf-8"), pair[1]["service"])):
        manifest = manifests_by_path[entry.locator]
        linked_df = fact.get("linked_dockerfile")
        linked_exists = bool(linked_df and linked_df in dockerfile_paths)
        if linked_exists and linked_df not in manifest["linked_manifests"]:
            manifest["linked_manifests"].append(linked_df)
        manifest["stages_or_services"].append({
            "kind": "service",
            "name": fact["service"],
            "build_context": fact.get("build_context"),
            "linked_dockerfile": linked_df,
            "linked_dockerfile_found": linked_exists,
            "raw_ref": fact.get("raw_ref") if fact.get("has_image") else None,
            "start_line": entry.start_line,
            "end_line": entry.end_line,
            "evidence_id": entry.id,
        })
        if not fact.get("has_image"):
            continue
        evaluated = evaluate_container_image(
            image_name=fact["image_name"],
            registry=fact["registry"],
            tag=fact["tag"],
            pinning_status=fact["pinning"],
            has_dynamic_gap=bool(fact["dynamic"]),
            usage=effective_usage,
        )
        img_id = _image_id(entry.locator, fact["service"], fact["raw_ref"])
        alerts = []
        if fact["pinning"] in {"floating_tag", "tag_only"} and not fact["dynamic"]:
            alerts.append(CONTAINER_IMAGE_UNPINNED)
            msg = (
                f"{entry.locator} 服务 {fact['service']} 引用了浮动标签镜像 {fact['raw_ref']}。请固定到不可变 @sha256: 摘要。"
                if fact["pinning"] == "floating_tag"
                else f"{entry.locator} 服务 {fact['service']} 引用了未固定摘要的标签镜像 {fact['raw_ref']}。建议补充 @sha256: 摘要。"
            )
            findings.append({
                "code": CONTAINER_IMAGE_UNPINNED,
                "severity": "warning",
                "manifest_path": entry.locator,
                "manifest_type": "compose",
                "stage_or_service": fact["service"],
                "image_id": img_id,
                "image_ref": fact["raw_ref"],
                "pinning_status": fact["pinning"],
                "base_family": evaluated["base_family"],
                "sha256": entry.content_hash.value if entry.content_hash else None,
                "start_line": entry.start_line,
                "end_line": entry.end_line,
                "evidence_ids": [entry.id],
                "message": msg,
            })
        if evaluated["base_family"] != "scratch" and not fact["dynamic"]:
            alerts.append(CONTAINER_BASE_REDISTRIBUTION_NOTICE)
            findings.append({
                "code": CONTAINER_BASE_REDISTRIBUTION_NOTICE,
                "severity": "note",
                "manifest_path": entry.locator,
                "manifest_type": "compose",
                "stage_or_service": fact["service"],
                "image_id": img_id,
                "image_ref": fact["raw_ref"],
                "pinning_status": fact["pinning"],
                "base_family": evaluated["base_family"],
                "sha256": entry.content_hash.value if entry.content_hash else None,
                "start_line": entry.start_line,
                "end_line": entry.end_line,
                "evidence_ids": [entry.id],
                "message": f"{entry.locator} 服务 {fact['service']} 使用镜像 {fact['raw_ref']}（{evaluated['base_family']} / {evaluated['base_os_family']}）。{evaluated['checklist'][0]}",
            })
        images.append({
            "image_id": img_id,
            "manifest_path": entry.locator,
            "manifest_type": "compose",
            "stage_or_service": fact["service"],
            "stage_role": "service",
            "raw_ref": fact["raw_ref"],
            "registry": fact["registry"],
            "image_name": fact["image_name"],
            "tag": fact["tag"],
            "digest": fact["digest"],
            "pinned": fact["pinning"] in {"digest_pinned", "exempt"},
            "pinning_status": fact["pinning"],
            "has_dynamic_gap": bool(fact["dynamic"]),
            "sha256": entry.content_hash.value if entry.content_hash else None,
            "start_line": entry.start_line,
            "end_line": entry.end_line,
            "evidence_ids": [entry.id],
            "alerts": alerts,
            **evaluated,
        })

    # Process coverage gaps
    for entry, fact in sorted(gap_facts, key=lambda pair: (pair[0].locator.encode("utf-8"), pair[0].start_line or 0, pair[1]["code"])):
        manifest = manifests_by_path[entry.locator]
        gap_row = {
            "code": fact["code"],
            "detail": fact["detail"],
            "start_line": entry.start_line,
            "end_line": entry.end_line,
            "evidence_id": entry.id,
        }
        manifest["coverage_gaps"].append(gap_row)
        findings.append({
            "code": CONTAINER_DYNAMIC_SOURCE_GAP,
            "severity": "warning",
            "manifest_path": entry.locator,
            "manifest_type": manifest["manifest_type"],
            "stage_or_service": None,
            "image_id": None,
            "image_ref": None,
            "gap_code": fact["code"],
            "base_family": None,
            "sha256": entry.content_hash.value if entry.content_hash else None,
            "start_line": entry.start_line,
            "end_line": entry.end_line,
            "evidence_ids": [entry.id],
            "message": f"{entry.locator} 存在离线静态解析缺口（{fact['code']}）：{fact['detail']}。请结合构建上下文人工核对。",
        })

    manifests = [manifests_by_path[p] for p in sorted(manifests_by_path, key=lambda s: s.encode("utf-8"))]
    images.sort(key=lambda item: (item["manifest_path"].encode("utf-8"), item["stage_or_service"], item["raw_ref"]))
    findings.sort(key=lambda item: (item["code"], item["manifest_path"].encode("utf-8"), item["start_line"] or 0, item["message"]))

    summary = {
        "total_manifests": len(manifests),
        "dockerfile_count": sum(1 for m in manifests if m["manifest_type"] == "dockerfile"),
        "compose_count": sum(1 for m in manifests if m["manifest_type"] == "compose"),
        "total_stages_or_services": sum(len(m["stages_or_services"]) for m in manifests),
        "external_image_count": len(images),
        "unpinned_image_count": sum(1 for img in images if not img["pinned"] and not img["has_dynamic_gap"]),
        "floating_tag_count": sum(1 for img in images if img["pinning_status"] == "floating_tag" and not img["has_dynamic_gap"]),
        "unknown_base_image_count": sum(1 for img in images if img["base_family"] == "UNKNOWN" and not img["has_dynamic_gap"]),
        "dynamic_gap_count": len(gap_facts),
        "redistribution_notice_count": sum(1 for f in findings if f["code"] == CONTAINER_BASE_REDISTRIBUTION_NOTICE),
        "policy_blocked_count": 0,
    }

    if not manifests:
        next_action = "本次扫描未发现 Dockerfile、Containerfile 或 Compose 容器清单。"
    elif summary["dynamic_gap_count"] or summary["unknown_base_image_count"]:
        next_action = "请优先核对未收录基础镜像、动态变量缺口，以及待固定摘要的外部镜像。"
    elif summary["unpinned_image_count"] or summary["redistribution_notice_count"]:
        next_action = "建议为基础镜像补充不可变 @sha256: 摘要，并在对外交付镜像前核对基础层与系统工具的分发义务。"
    else:
        next_action = "已记录容器清单静态基线，请随构建变更保持摘要与分发清单同步。"

    return {
        "schema_version": SCHEMA_VERSION,
        "scan_id": run.id,
        "ruleset_version": directory["ruleset_version"],
        "summary": summary,
        "manifests": manifests,
        "images": images,
        "findings": findings,
        "next_action": next_action,
    }
