"""Deterministic offline Compliance Distribution Bundle generator (v3.6.0)."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import io
import json
import zipfile

from app.ai_compliance import ASSET_TYPES, build_ai_compliance
from app.container_compliance import build_container_compliance, has_container_facts
from app.domain.models import ScanRun, _contains_absolute_path_fragment
from app.domain.usage import UsageDeclaration
from app.headless_scan_report import _safe_path, _safe_text
from app.headless_scan_sarif import render_sarif
from app.sbom_export import export_sbom
from app.scan_report_safety import contains_credentials, redact_report_credentials
from app.source_header_compliance import (
    SOURCE_HEADER_ROOT_CONFLICT,
    build_source_headers_report,
    has_source_header_facts,
)

BUNDLE_SCHEMA_VERSION = "openguard-distribution-bundle/1"
BUNDLE_PREVIEW_SCHEMA_VERSION = "openguard-distribution-bundle-preview/1"
_MAX_EMBEDDED_LICENSE_BYTES = 32_768
_ZIP_DATE_TIME = (1980, 1, 1, 0, 0, 0)

BUNDLE_ARTIFACT_NAMES = (
    "AI_ASSETS_DISCLOSURE.md",
    "COMPLIANCE_MANIFEST.json",
    "CONTAINER_AUDIT.md",
    "SOURCE_HEADERS_SUMMARY.md",
    "THIRD_PARTY_NOTICES.txt",
    "findings.sarif.json",
    "sbom.cyclonedx.json",
    "sbom.spdx.json",
    "BUNDLE_SHA256SUMS",
)


def _canonical_json_bytes(payload: object) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _md_cell(value: object) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    text = text.replace("|", "\\|").replace("`", "'")
    return text.strip() or "-"


def _safe_excerpt(raw: bytes) -> str:
    """Safely render root license files while preserving standard http(s) license URLs."""
    clipped = raw[:_MAX_EMBEDDED_LICENSE_BYTES]
    text = clipped.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    safe_lines = []
    for line in text.splitlines():
        expanded = line.expandtabs(4)
        if not expanded.strip():
            safe_lines.append("")
            continue
        if (
            not expanded.isprintable()
            or _contains_absolute_path_fragment(expanded)
            or contains_credentials(expanded)
        ):
            safe_lines.append("[redacted-line]")
        else:
            safe_lines.append(expanded)
    body = "\n".join(safe_lines).strip()
    if len(raw) > _MAX_EMBEDDED_LICENSE_BYTES:
        body += "\n\n[原文超出 32 KiB 展示上限，已按有界策略截断，请查阅仓库原件]"
    return body


def _collect_upstream_missing_items(
    document: dict,
    ai_overview: dict | None,
    container_overview: dict | None,
) -> list[dict]:
    """Identify third-party items that lack bundled upstream license full text."""
    missing: list[dict] = []
    for comp in document.get("components") or ():
        if comp.get("component_type") == "application":
            continue
        ev_locs = [
            ev.get("file_path") or ev.get("locator")
            for ev in (comp.get("evidence") or ())
            if ev.get("file_path") or ev.get("locator")
        ]
        missing.append({
            "domain": "software",
            "ecosystem": comp.get("ecosystem") or "unknown",
            "name": comp.get("name") or "[redacted]",
            "version": comp.get("version"),
            "license_id": comp.get("declared_license") or "UNKNOWN",
            "source_locator": ev_locs[0] if ev_locs else None,
        })
    if ai_overview is not None:
        for asset in ai_overview.get("assets") or ():
            ev_locs = [ev.get("locator") for ev in (asset.get("evidence") or ()) if ev.get("locator")]
            missing.append({
                "domain": "ai_asset",
                "ecosystem": asset.get("asset_type") or "ai",
                "name": asset.get("name") or asset.get("asset_id") or "[redacted]",
                "version": None,
                "license_id": asset.get("resolved_license") or "UNKNOWN",
                "source_locator": ev_locs[0] if ev_locs else None,
            })
    if container_overview is not None:
        for img in container_overview.get("images") or ():
            missing.append({
                "domain": "container",
                "ecosystem": img.get("manifest_type") or "container",
                "name": img.get("raw_ref") or img.get("image_id") or "[redacted]",
                "version": img.get("pinning_status"),
                "license_id": img.get("base_os_family") or "UNKNOWN",
                "source_locator": img.get("manifest_path"),
            })
    return sorted(
        missing,
        key=lambda r: (
            r["domain"],
            str(r["ecosystem"]),
            str(r["name"]),
            str(r["version"] or ""),
            str(r["source_locator"] or ""),
        ),
    )


def compute_release_readiness(
    document: dict,
    *,
    ai_overview: dict | None = None,
    source_headers_report: dict | None = None,
    container_overview: dict | None = None,
    upstream_text_missing_count: int = 0,
) -> dict:
    """Evaluate strict release readiness without mutating historical findings."""
    scan = document.get("scan") or {}
    policy_eval = document.get("policy_evaluation") or {}
    ai_doc = document.get("ai_compliance")
    sh_doc = document.get("source_headers")
    ct_doc = document.get("container_compliance")

    blocking: list[str] = []
    reviews: list[str] = []

    if policy_eval.get("overall_decision") == "BLOCKED":
        blocking.append("policy_blocked")
    if policy_eval.get("non_waivable_blocks"):
        blocking.append("non_waivable_blocks")
    if int(scan.get("conflict_count") or 0) > 0:
        blocking.append("dependency_version_conflicts")
    if int(scan.get("incompatible_count") or 0) > 0:
        blocking.append("incompatible_licenses")
    if any(
        bool(row.get("spdx_text_conflict")) or row.get("status") == "spdx_text_conflict"
        for row in (document.get("root_license_checks") or ())
    ):
        blocking.append("root_license_spdx_conflict")

    ai_conflicts = 0
    ai_needs_review = False
    if ai_overview is not None:
        ai_conflicts = int((ai_overview.get("summary") or {}).get("license_conflicts") or 0)
        ai_needs_review = any(
            (a.get("alerts") or ()) or (a.get("resolved_license") in {None, "UNKNOWN", "NOASSERTION"})
            for a in (ai_overview.get("assets") or ())
        )
    elif isinstance(ai_doc, dict):
        ai_conflicts = int((ai_doc.get("summary") or {}).get("license_conflicts") or 0)
        ai_sum_doc = ai_doc.get("summary") or {}
        ai_needs_review = (
            bool(ai_doc.get("findings"))
            or int(ai_sum_doc.get("undeclared_licenses") or 0) > 0
            or int(ai_sum_doc.get("high_risk_assets") or 0) > 0
            or int(ai_sum_doc.get("lineage_mismatches") or 0) > 0
        )
    if ai_conflicts > 0:
        blocking.append("ai_license_conflict")

    sh_conflicts = 0
    sh_root_incompat = False
    sh_needs_review = False
    sh_src = source_headers_report if source_headers_report is not None else sh_doc
    if isinstance(sh_src, dict):
        sh_sum = sh_src.get("summary") or {}
        sh_conflicts = int(sh_sum.get("conflict_files") or 0)
        sh_findings = sh_src.get("findings") or ()
        sh_root_incompat = any(
            row.get("code") == SOURCE_HEADER_ROOT_CONFLICT and row.get("compatibility_status") == "INCOMPATIBLE"
            for row in sh_findings
        )
        sh_needs_review = (
            int(sh_sum.get("root_conflict_files") or 0) > 0
            or int(sh_sum.get("unknown_files") or 0) > 0
            or bool(sh_sum.get("diagnostics"))
        )
    if sh_conflicts > 0:
        blocking.append("source_header_conflict")
    if sh_root_incompat:
        blocking.append("source_header_root_incompatible")

    if policy_eval.get("overall_decision") in {"REVIEW_REQUIRED", "UNKNOWN"}:
        reviews.append("policy_review_required")
    if int(scan.get("review_required_count") or 0) > 0:
        reviews.append("license_review_required")
    if scan.get("status") == "partial":
        reviews.append("partial_scan_coverage")
    if ai_needs_review:
        reviews.append("ai_assets_review_required")
    if sh_needs_review:
        reviews.append("source_header_review_required")

    ct_src = container_overview if container_overview is not None else ct_doc
    if isinstance(ct_src, dict):
        ct_sum = ct_src.get("summary") or {}
        ct_high_risk = sum(1 for img in (ct_src.get("images") or ()) if img.get("risk_level") == "high")
        if (
            int(ct_sum.get("unpinned_image_count") or 0) > 0
            or int(ct_sum.get("dynamic_gap_count") or 0) > 0
            or int(ct_sum.get("unknown_base_image_count") or 0) > 0
            or ct_high_risk > 0
            or bool(ct_src.get("findings"))
        ):
            reviews.append("container_review_required")

    if upstream_text_missing_count > 0:
        reviews.append("upstream_license_texts_missing")

    blocking = sorted(set(blocking))
    reviews = sorted(set(reviews))
    if blocking:
        status = "BLOCKED"
    elif reviews:
        status = "REVIEW_REQUIRED"
    else:
        status = "READY"
    return {
        "release_readiness": status,
        "blocking_reasons": blocking,
        "review_reasons": reviews,
    }


def _render_third_party_notices(
    document: dict,
    *,
    tool_version: str,
    readiness: dict,
    license_files: Mapping[str, bytes],
    source_headers_report: dict | None,
    ai_overview: dict | None,
    container_overview: dict | None,
    upstream_missing: list[dict],
) -> tuple[str, int, int]:
    inp = document.get("input") or {}
    compat = document.get("license_compatibility") or {}
    target_lic = (compat.get("target") or {}).get("license") or "UNKNOWN"
    lines: list[str] = [
        "========================================================================",
        "OpenGuard THIRD_PARTY_NOTICES（离线合规证据汇编）",
        "========================================================================",
        f"项目输入：{inp.get('name') or '[redacted]'} ({inp.get('kind') or 'unknown'})",
        f"输入根摘要：{inp.get('root_digest') or 'N/A'}",
        f"目标许可证：{target_lic}",
        f"OpenGuard 版本：{tool_version}",
        f"发布就绪结论：{readiness['release_readiness']}",
        f"阻断项：{', '.join(readiness['blocking_reasons']) or '无'}",
        f"待复核项：{', '.join(readiness['review_reasons']) or '无'}",
        "",
        "说明：本文件仅收录扫描实际提取到的许可证声明、版权声明与根许可证原件，",
        "对仓库内未附带上游全文的组件仅列出坐标与声明摘要，严禁臆造或补写未核实的版权声明。",
        "",
    ]

    # Section 1: Verified root license files
    verified_root_files = 0
    lines.append("------------------------------------------------------------------------")
    lines.append("一、项目根目录已提取许可证原件")
    lines.append("------------------------------------------------------------------------")
    safe_files = [
        (path, raw)
        for path, raw in sorted((license_files or {}).items())
        if _safe_path(path) is not None and isinstance(raw, (bytes, bytearray)) and len(raw) > 0
    ]
    if not safe_files:
        lines.append("本次扫描未在受检根目录提取到可收录的许可证原件。")
        lines.append("")
    else:
        for path, raw in safe_files:
            verified_root_files += 1
            digest = hashlib.sha256(bytes(raw)).hexdigest()
            lines.append(f"### 文件：{path} (SHA-256: {digest})")
            lines.append(_safe_excerpt(bytes(raw)))
            lines.append("")

    # Section 2: Verified source file copyright & SPDX headers
    verified_copyrights = 0
    lines.append("------------------------------------------------------------------------")
    lines.append("二、源码文件已提取版权与 SPDX 头声明")
    lines.append("------------------------------------------------------------------------")
    sh_files = (source_headers_report or {}).get("files") or ()
    with_headers = [
        row for row in sh_files
        if (row.get("copyright_notices") or ()) or (row.get("spdx_declarations") or ())
    ]
    if not with_headers:
        lines.append("本次扫描未在受检源码中提取到版权或 SPDX 头声明。")
        lines.append("")
    else:
        for row in sorted(with_headers, key=lambda r: str(r.get("locator") or "")):
            loc = row.get("locator") or "[redacted]"
            lic = row.get("resolved_license") or "UNKNOWN"
            status = row.get("status") or "unknown"
            lines.append(f"- {loc} | 许可: {lic} | 状态: {status}")
            for notice in row.get("copyright_notices") or ():
                verified_copyrights += 1
                text = _safe_text(notice.get("text")) or "[redacted]"
                line_no = notice.get("line")
                lines.append(f"  - Copyright (L{line_no}): {text}")
        lines.append("")

    # Section 3: Declared third-party software dependencies
    lines.append("------------------------------------------------------------------------")
    lines.append("三、第三方软件依赖清单与声明许可证")
    lines.append("------------------------------------------------------------------------")
    deps = [c for c in (document.get("components") or ()) if c.get("component_type") != "application"]
    if not deps:
        lines.append("本次扫描未检出第三方软件依赖。")
        lines.append("")
    else:
        for dep in deps:
            ev_locs = [ev.get("locator") or ev.get("file_path") for ev in (dep.get("evidence") or ()) if ev.get("locator") or ev.get("file_path")]
            loc_str = ev_locs[0] if ev_locs else "N/A"
            ver = dep.get("version") or "unversioned"
            lic = dep.get("declared_license") or "UNKNOWN"
            lines.append(f"- [{dep.get('ecosystem')}] {dep.get('name')}@{ver} | 声明许可: {lic} | 证据: {loc_str}")
        lines.append("")

    # Section 4: AI Assets
    lines.append("------------------------------------------------------------------------")
    lines.append("四、AI 模型与数据集资产声明")
    lines.append("------------------------------------------------------------------------")
    ai_assets = (ai_overview or {}).get("assets") or ()
    if not ai_assets:
        lines.append("本次扫描未检出 AI 模型或数据集资产。")
        lines.append("")
    else:
        for asset in ai_assets:
            alerts = ", ".join(asset.get("alerts") or ()) or "无告警"
            lines.append(
                f"- [{asset.get('asset_type')}] {asset.get('name')} | 解析许可: {asset.get('resolved_license') or 'UNKNOWN'} | 提示: {alerts}"
            )
        lines.append("")

    # Section 5: Container Images
    lines.append("------------------------------------------------------------------------")
    lines.append("五、容器清单与基础镜像声明")
    lines.append("------------------------------------------------------------------------")
    ct_images = (container_overview or {}).get("images") or ()
    if not ct_images:
        lines.append("本次扫描未检出 Dockerfile 或 docker-compose 容器清单。")
        lines.append("")
    else:
        for img in ct_images:
            lines.append(
                f"- [{img.get('manifest_type')}] {img.get('manifest_path')} ({img.get('stage_or_service')}) -> "
                f"{img.get('raw_ref')} | 固定状态: {img.get('pinning_status')} | 风险: {img.get('risk_level')}"
            )
        lines.append("")

    # Section 6: Explicit missing upstream full license texts list
    lines.append("------------------------------------------------------------------------")
    lines.append("六、待人工补齐上游全文清单")
    lines.append("------------------------------------------------------------------------")
    if not upstream_missing:
        lines.append("本次归档无待人工补齐上游全文的第三方条目。")
        lines.append("")
    else:
        lines.append(f"以下 {len(upstream_missing)} 项第三方组件/资产在仓库中未附带上游许可证全文，请在正式对外分发前人工核验并补齐上游 LICENSE/NOTICE 原文：")
        for idx, item in enumerate(upstream_missing, 1):
            ver_part = f"@{item['version']}" if item.get("version") else ""
            loc_part = f" | 来源: {item['source_locator']}" if item.get("source_locator") else ""
            lines.append(
                f"{idx}. [{item['domain']}/{item['ecosystem']}] {item['name']}{ver_part} | 声明: {item['license_id']}{loc_part}"
            )
        lines.append("")

    final_text = redact_report_credentials("\n".join(lines).rstrip("\n") + "\n")
    return final_text, verified_root_files, verified_copyrights


def _render_ai_disclosure_md(ai_overview: dict | None, document: dict) -> str:
    lines = ["# AI 模型与数据集资产合规披露摘要", ""]
    if ai_overview is None:
        lines.append("本次扫描未检出 AI 模型或数据集资产。")
        return "\n".join(lines) + "\n"
    s = ai_overview.get("summary") or {}
    assets = ai_overview.get("assets") or ()
    model_count = sum(1 for a in assets if a.get("asset_type") == "model")
    dataset_count = sum(1 for a in assets if a.get("asset_type") == "dataset")
    lines.extend([
        f"- **检出资产总数**：`{s.get('total_assets', len(assets))}`（模型 `{model_count}` / 数据集 `{dataset_count}`）",
        f"- **本地许可冲突数**：`{s.get('license_conflicts', 0)}`",
        f"- **血缘许可待核对数**：`{s.get('lineage_mismatches', 0)}`",
        f"- **高风险/未知许可数**：高风险 `{s.get('high_risk_assets', 0)}` / 未知 `{s.get('undeclared_licenses', 0)}`",
        "",
        "## 资产明细",
        "",
        "| 资产类型 | 名称 | 解析许可 | 告警标记 |",
        "| --- | --- | --- | --- |",
    ])
    for asset in assets:
        alerts = ", ".join(asset.get("alerts") or ()) or "无"
        lines.append(
            f"| `{_md_cell(asset.get('asset_type'))}` | `{_md_cell(asset.get('name'))}` | "
            f"`{_md_cell(asset.get('resolved_license') or 'UNKNOWN')}` | {_md_cell(alerts)} |"
        )
    if ai_overview.get("lineage_mismatches"):
        lines.extend(["", "## 血缘关系待核对项", ""])
        for row in ai_overview["lineage_mismatches"]:
            rel_kind = _md_cell(row.get("kind") or row.get("relation") or "lineage")
            target_ref = _md_cell(row.get("target_asset_id") or row.get("target_ref") or "unknown")
            up_lic = _md_cell(row.get("upstream_license") or "UNKNOWN")
            down_lic = _md_cell(row.get("downstream_license") or "UNKNOWN")
            detail = _md_cell(row.get("message") or f"上游 {up_lic} → 下游 {down_lic}，需核对血缘许可兼容性")
            lines.append(
                f"- `{_md_cell(row.get('source_asset_id'))}` → `{target_ref}`（`{rel_kind}`）：{detail}"
            )
    return redact_report_credentials("\n".join(lines) + "\n")


def _render_container_audit_md(container_overview: dict | None) -> str:
    lines = ["# 容器清单离线合规审计摘要", ""]
    if container_overview is None:
        lines.append("本次扫描未检出 Dockerfile、Containerfile 或 docker-compose 清单。")
        return "\n".join(lines) + "\n"
    s = container_overview.get("summary") or {}
    images = container_overview.get("images") or ()
    high_risk_count = sum(1 for img in images if img.get("risk_level") == "high")
    lines.extend([
        f"- **规则目录版本**：`{_md_cell(container_overview.get('ruleset_version', 'unknown'))}`",
        f"- **检出清单数**：`{s.get('total_manifests', 0)}`",
        f"- **外部镜像数 / 未固定摘要镜像数**：`{s.get('external_image_count', 0)}` / `{s.get('unpinned_image_count', 0)}`",
        f"- **高风险镜像数 / 动态变量解析缺口数**：`{high_risk_count}` / `{s.get('dynamic_gap_count', 0)}`",
        "",
        "## 镜像明细",
        "",
        "| 清单路径 | 阶段/服务 | 镜像引用 | 固定状态 | 风险等级 |",
        "| --- | --- | --- | --- | --- |",
    ])
    for img in images:
        lines.append(
            f"| `{_md_cell(img.get('manifest_path'))}` | `{_md_cell(img.get('stage_or_service'))}` | "
            f"`{_md_cell(img.get('raw_ref'))}` | `{_md_cell(img.get('pinning_status'))}` | `{_md_cell(img.get('risk_level'))}` |"
        )
    if container_overview.get("findings"):
        lines.extend(["", "## 容器合规发现", ""])
        for f in container_overview["findings"]:
            lines.append(f"- `{_md_cell(f.get('code'))}`（`{_md_cell(f.get('manifest_path'))}`）：{_md_cell(f.get('message'))}")
    return redact_report_credentials("\n".join(lines) + "\n")


def _render_source_headers_md(source_headers_report: dict | None) -> str:
    lines = ["# 源码级 SPDX 与版权头扫描摘要", ""]
    if source_headers_report is None:
        lines.append("本次扫描未提取到源码级 SPDX 或版权头记录。")
        return "\n".join(lines) + "\n"
    s = source_headers_report.get("summary") or {}
    raw_target = source_headers_report.get("target_license")
    target_label = (
        raw_target.get("license") if isinstance(raw_target, dict) else raw_target
    ) or "UNKNOWN"
    lines.extend([
        f"- **目标许可证**：`{_md_cell(target_label)}`",
        f"- **受检源码文件总数**：`{s.get('total_source_files', 0)}`",
        f"- **含 SPDX 声明文件 / 含版权声明文件**：`{s.get('files_with_spdx', 0)}` / `{s.get('files_with_copyright', 0)}`",
        f"- **单文件矛盾双 SPDX 冲突数**：`{s.get('conflict_files', 0)}`",
        f"- **与项目根许可冲突或待复核文件数**：`{s.get('root_conflict_files', 0)}`",
        f"- **未知表达式文件 / 无头源码文件**：`{s.get('unknown_files', 0)}` / `{s.get('missing_header_files', 0)}`",
        "",
    ])
    findings = source_headers_report.get("findings") or ()
    if findings:
        lines.extend(["## 源码头冲突与待核对发现", ""])
        for row in findings:
            lines.append(f"- `{_md_cell(row.get('code'))}`（`{_md_cell(row.get('locator'))}`）：{_md_cell(row.get('message'))}")
    else:
        lines.append("本次扫描未检出源码头冲突或待核对发现。")
    return redact_report_credentials("\n".join(lines) + "\n")


def _resolve_domain_overviews(
    run: ScanRun,
    document: dict,
    *,
    root_license_checks: list | None = None,
    ai_overview: dict | None = None,
    source_headers_report: dict | None = None,
    container_overview: dict | None = None,
) -> tuple[dict | None, dict | None, dict | None]:
    usage = (document.get("scan") or {}).get("usage") or {}
    target_lic = ((document.get("license_compatibility") or {}).get("target") or {}).get("license")
    if ai_overview is None and any(a.asset_type in ASSET_TYPES for a in run.ai_assets):
        ai_overview = build_ai_compliance(run, usage=run.project.usage or UsageDeclaration())
    if source_headers_report is None and has_source_header_facts(run):
        checks = root_license_checks if root_license_checks is not None else (document.get("root_license_checks") or [])
        source_headers_report = build_source_headers_report(
            run, usage=usage, target_license=target_lic, root_license_checks=checks,
        )
    if container_overview is None and has_container_facts(run):
        container_overview = build_container_compliance(run, usage=run.project.usage or usage)
    return ai_overview, source_headers_report, container_overview


def build_distribution_bundle_preview(
    run: ScanRun,
    document: dict,
    *,
    tool_version: str,
    scan_mode: str,
    license_files: Mapping[str, bytes] | None = None,
    ai_overview: dict | None = None,
    source_headers_report: dict | None = None,
    container_overview: dict | None = None,
) -> dict:
    """Build lightweight JSON preview metadata for the distribution bundle."""
    ai_ov, sh_ov, ct_ov = _resolve_domain_overviews(
        run, document,
        ai_overview=ai_overview,
        source_headers_report=source_headers_report,
        container_overview=container_overview,
    )
    missing = _collect_upstream_missing_items(document, ai_ov, ct_ov)
    readiness = compute_release_readiness(
        document,
        ai_overview=ai_ov,
        source_headers_report=sh_ov,
        container_overview=ct_ov,
        upstream_text_missing_count=len(missing),
    )
    verified_root_files = sum(
        1 for path, raw in (license_files or {}).items()
        if _safe_path(path) is not None and isinstance(raw, (bytes, bytearray)) and len(raw) > 0
    )
    verified_copyrights = sum(
        len(row.get("copyright_notices") or ())
        for row in ((sh_ov or {}).get("files") or ())
    )
    scan = document.get("scan") or {}
    compat = document.get("license_compatibility") or {}
    return redact_report_credentials({
        "schema_version": BUNDLE_PREVIEW_SCHEMA_VERSION,
        "bundle_schema_version": BUNDLE_SCHEMA_VERSION,
        "tool_version": tool_version,
        "scan_mode": scan_mode,
        "input": {
            "kind": (document.get("input") or {}).get("kind"),
            "name": (document.get("input") or {}).get("name"),
            "sha256": (document.get("input") or {}).get("sha256"),
            "root_digest": (document.get("input") or {}).get("root_digest"),
        },
        "target_license": (compat.get("target") or {}).get("license"),
        "release_readiness": readiness["release_readiness"],
        "blocking_reasons": readiness["blocking_reasons"],
        "review_reasons": readiness["review_reasons"],
        "summary": {
            "component_count": int(scan.get("component_count") or 0),
            "conflict_count": int(scan.get("conflict_count") or 0),
            "incompatible_count": int(scan.get("incompatible_count") or 0),
            "copyleft_count": int(scan.get("copyleft_count") or 0),
            "ai_asset_count": int(((ai_ov or {}).get("summary") or {}).get("total_assets") or 0),
            "ai_conflict_count": int(((ai_ov or {}).get("summary") or {}).get("license_conflicts") or 0),
            "source_header_files": int(((sh_ov or {}).get("summary") or {}).get("total_source_files") or 0),
            "source_header_conflict_count": int(((sh_ov or {}).get("summary") or {}).get("conflict_files") or 0),
            "container_manifest_count": int(((ct_ov or {}).get("summary") or {}).get("total_manifests") or 0),
            "container_image_count": int(((ct_ov or {}).get("summary") or {}).get("external_image_count") or 0),
            "container_unpinned_count": int(((ct_ov or {}).get("summary") or {}).get("unpinned_image_count") or 0),
            "verified_root_license_files_count": verified_root_files,
            "verified_copyright_notice_count": verified_copyrights,
            "upstream_text_missing_count": len(missing),
        },
        "members": list(BUNDLE_ARTIFACT_NAMES),
    })


def build_distribution_bundle_zip(
    run: ScanRun,
    document: dict,
    *,
    tool_version: str,
    scan_mode: str,
    license_files: Mapping[str, bytes] | None = None,
    baseline_report: dict | None = None,
    ai_overview: dict | None = None,
    source_headers_report: dict | None = None,
    container_overview: dict | None = None,
) -> tuple[bytes, dict]:
    """Produce a deterministic, self-verifying offline Compliance Distribution Bundle ZIP."""
    ai_ov, sh_ov, ct_ov = _resolve_domain_overviews(
        run, document,
        ai_overview=ai_overview,
        source_headers_report=source_headers_report,
        container_overview=container_overview,
    )
    missing = _collect_upstream_missing_items(document, ai_ov, ct_ov)
    readiness = compute_release_readiness(
        document,
        ai_overview=ai_ov,
        source_headers_report=sh_ov,
        container_overview=ct_ov,
        upstream_text_missing_count=len(missing),
    )

    notices_text, verified_root_files, verified_copyrights = _render_third_party_notices(
        document,
        tool_version=tool_version,
        readiness=readiness,
        license_files=license_files or {},
        source_headers_report=sh_ov,
        ai_overview=ai_ov,
        container_overview=ct_ov,
        upstream_missing=missing,
    )
    cdx_bytes = export_sbom(run, "cyclonedx", tool_version=tool_version, scan_mode=scan_mode)
    spdx_bytes = export_sbom(run, "spdx", tool_version=tool_version, scan_mode=scan_mode)
    sarif_bytes = render_sarif(document, baseline_report=baseline_report).encode("utf-8")
    ai_md = _render_ai_disclosure_md(ai_ov, document).encode("utf-8")
    ct_md = _render_container_audit_md(ct_ov).encode("utf-8")
    sh_md = _render_source_headers_md(sh_ov).encode("utf-8")
    notices_bytes = notices_text.encode("utf-8")

    content_files: dict[str, bytes] = {
        "AI_ASSETS_DISCLOSURE.md": ai_md,
        "CONTAINER_AUDIT.md": ct_md,
        "SOURCE_HEADERS_SUMMARY.md": sh_md,
        "THIRD_PARTY_NOTICES.txt": notices_bytes,
        "findings.sarif.json": sarif_bytes,
        "sbom.cyclonedx.json": cdx_bytes,
        "sbom.spdx.json": spdx_bytes,
    }

    scan = document.get("scan") or {}
    compat = document.get("license_compatibility") or {}
    manifest = redact_report_credentials({
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "tool_version": tool_version,
        "scan_mode": scan_mode,
        "input": {
            "kind": (document.get("input") or {}).get("kind"),
            "name": (document.get("input") or {}).get("name"),
            "sha256": (document.get("input") or {}).get("sha256"),
            "root_digest": (document.get("input") or {}).get("root_digest"),
        },
        "target_license": (compat.get("target") or {}).get("license"),
        "usage": scan.get("usage") or {},
        "release_readiness": readiness["release_readiness"],
        "blocking_reasons": readiness["blocking_reasons"],
        "review_reasons": readiness["review_reasons"],
        "policy_decision": (document.get("policy_evaluation") or {}).get("overall_decision"),
        "summary": {
            "component_count": int(scan.get("component_count") or 0),
            "conflict_count": int(scan.get("conflict_count") or 0),
            "incompatible_count": int(scan.get("incompatible_count") or 0),
            "copyleft_count": int(scan.get("copyleft_count") or 0),
            "ai_asset_count": int(((ai_ov or {}).get("summary") or {}).get("total_assets") or 0),
            "ai_conflict_count": int(((ai_ov or {}).get("summary") or {}).get("license_conflicts") or 0),
            "source_header_files": int(((sh_ov or {}).get("summary") or {}).get("total_source_files") or 0),
            "source_header_conflict_count": int(((sh_ov or {}).get("summary") or {}).get("conflict_files") or 0),
            "container_manifest_count": int(((ct_ov or {}).get("summary") or {}).get("total_manifests") or 0),
            "container_image_count": int(((ct_ov or {}).get("summary") or {}).get("external_image_count") or 0),
            "container_unpinned_count": int(((ct_ov or {}).get("summary") or {}).get("unpinned_image_count") or 0),
            "verified_root_license_files_count": verified_root_files,
            "verified_copyright_notice_count": verified_copyrights,
            "upstream_text_missing_count": len(missing),
        },
    })
    # Bind the identity and counts inside the SARIF invocation as well as the manifest.
    # This projection is specific to bundles. Stand-alone SARIF and both BOMs keep their wire formats.
    manifest["scan_id"] = run.id
    sarif = json.loads(sarif_bytes)
    properties = sarif["runs"][0]["invocations"][0]["properties"]
    manifest["sarif_result_count"] = len(sarif["runs"][0]["results"])
    properties.update(
        bundle_scan_id=run.id, bundle_summary=manifest["summary"],
        bundle_notices_sha256=hashlib.sha256(notices_bytes).hexdigest(),
    )
    content_files["findings.sarif.json"] = _canonical_json_bytes(sarif)
    manifest["members"] = [
        {"path": name, "size_bytes": len(blob), "sha256": hashlib.sha256(blob).hexdigest()}
        for name, blob in sorted(content_files.items())
    ]
    manifest_bytes = _canonical_json_bytes(manifest)

    all_hashed = {**content_files, "COMPLIANCE_MANIFEST.json": manifest_bytes}
    sums_lines = [
        f"{hashlib.sha256(all_hashed[name]).hexdigest()}  {name}\n"
        for name in sorted(all_hashed)
    ]
    sums_bytes = "".join(sums_lines).encode("utf-8")

    final_members = {**all_hashed, "BUNDLE_SHA256SUMS": sums_bytes}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for name in sorted(final_members):
            info = zipfile.ZipInfo(filename=name, date_time=_ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            zf.writestr(info, final_members[name])
    return buf.getvalue(), manifest
