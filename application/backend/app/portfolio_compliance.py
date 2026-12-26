"""Multi-project Portfolio compliance aggregation and export engine (v3.6.0)."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
import json
import re
from typing import Literal

from app.distribution_bundle import compute_release_readiness
from app.headless_scan_report import _safe_text
from app.headless_scan_sarif import render_sarif
from app.scan_report_safety import redact_report_credentials

PORTFOLIO_SCHEMA_VERSION = "openguard-portfolio/1"
MAX_PORTFOLIO_PROJECTS = 64
MAX_PORTFOLIO_SCANS_EXAMINED = 500
MAX_PORTFOLIO_MANIFEST_BYTES = 1_048_576
MAX_PORTFOLIO_REPORT_BYTES = 16_777_216

_RISK_ORDER = {"blocked": 0, "high": 1, "medium": 2, "low": 3}
_SLUG_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
PORTFOLIO_FAIL_ON = frozenset({"blocked", "conflict", "copyleft", "partial", "incompatible", "policy"})


def _safe_slug(name: str, fallback: str) -> str:
    cleaned = _SLUG_UNSAFE.sub("-", name.strip()).strip("-.")
    return (cleaned[:64] or fallback)


def summarize_project_report(
    document: dict,
    *,
    project_key: str,
    project_name: str,
    scan_id: str | None = None,
    source_type: str = "local",
    source: str | None = None,
    created_at: str | None = None,
) -> dict:
    """Project one openguard-cli-scan/3 document into a portfolio project entry."""
    scan = document.get("scan") or {}
    compat = document.get("license_compatibility") or {}
    policy_eval = document.get("policy_evaluation") or {}
    ai_doc = document.get("ai_compliance") or {}
    sh_doc = document.get("source_headers") or {}
    ct_doc = document.get("container_compliance") or {}

    deps = [c for c in (document.get("components") or ()) if c.get("component_type") != "application"]
    ai_sum = ai_doc.get("summary") or {}
    sh_sum = sh_doc.get("summary") or {}
    ct_sum = ct_doc.get("summary") or {}

    upstream_missing = len(deps) + int(ai_sum.get("total_assets") or 0) + int(ct_sum.get("external_image_count") or 0)
    readiness = compute_release_readiness(document, upstream_text_missing_count=upstream_missing)

    copyleft_findings = document.get("copyleft_findings") or ()
    strong_copyleft = sum(1 for item in copyleft_findings if item.get("severity") == "strong")
    ai_high_risk = int(ai_sum.get("high_risk_assets") or 0)
    ct_high_risk = sum(1 for img in (ct_doc.get("images") or ()) if img.get("risk_level") == "high")
    sh_root_conflicts = int(sh_sum.get("root_conflict_files") or 0)
    ct_unpinned = int(ct_sum.get("unpinned_image_count") or 0)

    if readiness["release_readiness"] == "BLOCKED":
        risk_tier = "blocked"
    elif strong_copyleft > 0 or ai_high_risk > 0 or ct_high_risk > 0 or sh_root_conflicts > 0:
        risk_tier = "high"
    elif readiness["release_readiness"] == "REVIEW_REQUIRED" or int(scan.get("copyleft_count") or 0) > 0 or ct_unpinned > 0:
        risk_tier = "medium"
    else:
        risk_tier = "low"

    lic_counts: Counter[str] = Counter()
    for comp in document.get("components") or ():
        lic = comp.get("declared_license") or "UNKNOWN"
        lic_counts[lic] += 1
    for finding in ai_doc.get("findings") or ():
        lic = finding.get("license_id")
        if lic:
            lic_counts[lic] += 1

    hotspot_codes: list[tuple[str, str]] = []
    for reason in readiness["blocking_reasons"]:
        hotspot_codes.append(("governance", reason))
    for f in ai_doc.get("findings") or ():
        if f.get("code"):
            hotspot_codes.append(("ai", str(f["code"])))
    for f in sh_doc.get("findings") or ():
        if f.get("code"):
            hotspot_codes.append(("source_headers", str(f["code"])))
    for f in ct_doc.get("findings") or ():
        if f.get("code"):
            hotspot_codes.append(("containers", str(f["code"])))

    return redact_report_credentials({
        "project_key": _safe_text(project_key, "project") or "project",
        "project_name": _safe_text(project_name, "[redacted]") or "[redacted]",
        "scan_id": scan_id,
        "source_type": source_type,
        "source": _safe_text(source) if source else None,
        "status": scan.get("status") or "completed",
        "created_at": created_at,
        "target_license": (compat.get("target") or {}).get("license"),
        "policy_decision": policy_eval.get("overall_decision") or "PASS",
        "release_readiness": readiness["release_readiness"],
        "risk_tier": risk_tier,
        "blocking_reasons": readiness["blocking_reasons"],
        "review_reasons": readiness["review_reasons"],
        "metrics": {
            "component_count": int(scan.get("component_count") or 0),
            "conflict_count": int(scan.get("conflict_count") or 0),
            "incompatible_count": int(scan.get("incompatible_count") or 0),
            "copyleft_count": int(scan.get("copyleft_count") or 0),
            "strong_copyleft_count": strong_copyleft,
            "ai_asset_count": int(ai_sum.get("total_assets") or 0),
            "ai_conflict_count": int(ai_sum.get("license_conflicts") or 0),
            "source_header_files": int(sh_sum.get("total_source_files") or 0),
            "source_header_conflict_count": int(sh_sum.get("conflict_files") or 0),
            "source_header_root_conflict_count": sh_root_conflicts,
            "container_manifest_count": int(ct_sum.get("total_manifests") or 0),
            "container_image_count": int(ct_sum.get("external_image_count") or 0),
            "container_unpinned_count": ct_unpinned,
            "container_high_risk_count": ct_high_risk,
        },
        "license_counts": dict(sorted(lic_counts.items())),
        "hotspot_codes": [{"domain": d, "code": c} for d, c in sorted(set(hotspot_codes))],
    })


def aggregate_portfolio(
    entries: Sequence[dict],
    *,
    dedup_mode: Literal["latest_per_project", "all_scans"] = "latest_per_project",
    fail_on: tuple[str, ...] = (),
) -> dict:
    """Aggregate project entries into a deterministic openguard-portfolio/1 overview."""
    if dedup_mode == "latest_per_project":
        seen: set[str] = set()
        selected: list[dict] = []
        for entry in entries:
            key = entry["project_key"]
            if key in seen:
                continue
            seen.add(key)
            selected.append(entry)
    else:
        selected = list(entries)

    readiness_counts = {"ready": 0, "review_required": 0, "blocked": 0}
    risk_tier_counts = {"blocked": 0, "high": 0, "medium": 0, "low": 0}
    domain_totals = {
        "components": 0,
        "conflicts": 0,
        "incompatible": 0,
        "copyleft": 0,
        "ai_assets": 0,
        "ai_conflicts": 0,
        "source_header_files": 0,
        "source_header_conflicts": 0,
        "container_manifests": 0,
        "container_images": 0,
        "container_unpinned": 0,
    }
    lic_total: Counter[str] = Counter()
    lic_projects: defaultdict[str, set[str]] = defaultdict(set)
    hotspot_occ: Counter[tuple[str, str]] = Counter()
    hotspot_projects: defaultdict[tuple[str, str], set[str]] = defaultdict(set)
    policy_pass_count = 0
    any_partial = False
    any_policy_blocked = False

    for item in selected:
        rr = item["release_readiness"]
        if rr == "READY":
            readiness_counts["ready"] += 1
        elif rr == "REVIEW_REQUIRED":
            readiness_counts["review_required"] += 1
        else:
            readiness_counts["blocked"] += 1
        risk_tier_counts[item["risk_tier"]] += 1

        pd = item["policy_decision"]
        if pd == "PASS":
            policy_pass_count += 1
        if pd == "BLOCKED":
            any_policy_blocked = True
        if item["status"] == "partial":
            any_partial = True

        m = item["metrics"]
        domain_totals["components"] += m["component_count"]
        domain_totals["conflicts"] += m["conflict_count"]
        domain_totals["incompatible"] += m["incompatible_count"]
        domain_totals["copyleft"] += m["copyleft_count"]
        domain_totals["ai_assets"] += m["ai_asset_count"]
        domain_totals["ai_conflicts"] += m["ai_conflict_count"]
        domain_totals["source_header_files"] += m["source_header_files"]
        domain_totals["source_header_conflicts"] += m["source_header_conflict_count"]
        domain_totals["container_manifests"] += m["container_manifest_count"]
        domain_totals["container_images"] += m["container_image_count"]
        domain_totals["container_unpinned"] += m["container_unpinned_count"]

        for lic_id, cnt in (item.get("license_counts") or {}).items():
            lic_total[lic_id] += int(cnt)
            lic_projects[lic_id].add(item["project_key"])

        for h in item.get("hotspot_codes") or ():
            pair = (h["domain"], h["code"])
            hotspot_occ[pair] += 1
            hotspot_projects[pair].add(item["project_key"])

    sorted_projects = sorted(
        selected,
        key=lambda row: (
            _RISK_ORDER.get(row["risk_tier"], 9),
            -len(row.get("blocking_reasons") or ()),
            -row["metrics"]["incompatible_count"],
            -row["metrics"]["conflict_count"],
            row["project_name"],
            row["project_key"],
            row.get("scan_id") or "",
        ),
    )

    license_distribution = [
        {
            "license_id": lic_id,
            "count": cnt,
            "project_count": len(lic_projects[lic_id]),
        }
        for lic_id, cnt in sorted(lic_total.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    hotspots = [
        {
            "domain": domain,
            "code": code,
            "affected_projects": len(hotspot_projects[(domain, code)]),
            "total_occurrences": occ,
        }
        for (domain, code), occ in sorted(hotspot_occ.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))
    ]

    total_projects = len(sorted_projects)
    policy_pass_rate = round((policy_pass_count / total_projects) * 100.0, 2) if total_projects else None

    matches = {
        "blocked": readiness_counts["blocked"] > 0,
        "policy": any_policy_blocked,
        "conflict": (
            domain_totals["conflicts"] > 0
            or domain_totals["ai_conflicts"] > 0
            or domain_totals["source_header_conflicts"] > 0
        ),
        "copyleft": domain_totals["copyleft"] > 0,
        "partial": any_partial,
        "incompatible": domain_totals["incompatible"] > 0,
    }
    clean_fail_on = sorted(set(fail_on) & PORTFOLIO_FAIL_ON)
    triggered = [rule for rule in clean_fail_on if matches[rule]]

    return redact_report_credentials({
        "schema_version": PORTFOLIO_SCHEMA_VERSION,
        "summary": {
            "total_projects": total_projects,
            "total_scans_considered": len(entries),
            "dedup_mode": dedup_mode,
            "readiness_counts": readiness_counts,
            "risk_tier_counts": risk_tier_counts,
            "policy_pass_count": policy_pass_count,
            "policy_pass_rate": policy_pass_rate,
            "domain_totals": domain_totals,
        },
        "license_distribution": license_distribution,
        "top_risk_projects": [
            {
                "project_key": p["project_key"],
                "project_name": p["project_name"],
                "scan_id": p["scan_id"],
                "risk_tier": p["risk_tier"],
                "release_readiness": p["release_readiness"],
                "blocking_reasons": p["blocking_reasons"],
            }
            for p in sorted_projects[:10]
        ],
        "hotspots": hotspots[:20],
        "projects": sorted_projects,
        "policy": {
            "fail_on": clean_fail_on,
            "triggered": triggered,
            "exit_code": int(bool(triggered)),
        },
    })


def _md_cell(value: object) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    text = text.replace("|", "\\|").replace("`", "'")
    return text.strip() or "-"


def render_portfolio_markdown(portfolio: dict) -> str:
    """Render deterministic Simplified Chinese Markdown summary for a portfolio."""
    s = portfolio["summary"]
    rc = s["readiness_counts"]
    rt = s["risk_tier_counts"]
    dt = s["domain_totals"]
    rate = f"{s['policy_pass_rate']:.2f}%" if s["policy_pass_rate"] is not None else "N/A"
    lines = [
        "# OpenGuard 多项目组合合规治理总览",
        "",
        f"- **纳入项目数 / 考察扫描数**：`{s['total_projects']}` / `{s['total_scans_considered']}`（聚合模式：`{_md_cell(s['dedup_mode'])}`）",
        f"- **发布就绪分布**：就绪 `{rc['ready']}` / 待复核 `{rc['review_required']}` / 阻断 `{rc['blocked']}`",
        f"- **风险等级分布**：阻断 `{rt['blocked']}` / 高风险 `{rt['high']}` / 中风险 `{rt['medium']}` / 低风险 `{rt['low']}`",
        f"- **策略通过率**：`{s['policy_pass_count']}/{s['total_projects']}`（`{rate}`）",
        f"- **四域规模汇总**：软件组件 `{dt['components']}`（冲突 `{dt['conflicts']}` / 不兼容 `{dt['incompatible']}` / Copyleft `{dt['copyleft']}`）· AI 资产 `{dt['ai_assets']}`（冲突 `{dt['ai_conflicts']}`）· 源码头 `{dt['source_header_files']}`（冲突 `{dt['source_header_conflicts']}`）· 容器清单 `{dt['container_manifests']}`（未固定镜像 `{dt['container_unpinned']}`）",
        "",
        "## 项目合规排行",
        "",
        "| 项目 | 风险等级 | 发布就绪 | 策略决策 | 组件数 | 冲突/不兼容 | AI/源码/容器告警 |",
        "| --- | --- | --- | --- | ---: | ---: | ---: |",
    ]
    if not portfolio["projects"]:
        lines.append("| （暂无项目扫描记录） | - | - | - | 0 | 0/0 | 0/0/0 |")
    else:
        for p in portfolio["projects"]:
            m = p["metrics"]
            lines.append(
                f"| `{_md_cell(p['project_name'])}` | `{_md_cell(p['risk_tier'])}` | `{_md_cell(p['release_readiness'])}` | "
                f"`{_md_cell(p['policy_decision'])}` | {m['component_count']} | "
                f"{m['conflict_count']}/{m['incompatible_count']} | "
                f"{m['ai_conflict_count']}/{m['source_header_conflict_count']}/{m['container_unpinned_count']} |"
            )
    if portfolio["license_distribution"]:
        lines.extend(["", "## 全局许可证分布（前 15 项）", "", "| 许可证 | 出现次数 | 涉及项目数 |", "| --- | ---: | ---: |"])
        for row in portfolio["license_distribution"][:15]:
            lines.append(f"| `{_md_cell(row['license_id'])}` | {row['count']} | {row['project_count']} |")
    if portfolio["hotspots"]:
        lines.extend(["", "## 跨项目高频热点", ""])
        for h in portfolio["hotspots"][:10]:
            lines.append(f"- `{_md_cell(h['domain'])}` / `{_md_cell(h['code'])}`：涉及 `{h['affected_projects']}` 个项目（共 `{h['total_occurrences']}` 次）")
    if radar := portfolio.get("waivers_expiring"):
        lines.extend(["", f"## 豁免到期雷达（{radar['within_days']} 天）", ""])
        for item in radar["items"]:
            component = item["component"]
            label = _md_cell(component["name"]) + "@" + _md_cell(component["version"])
            lines.append(f"- {label} · {item['status']} · {item['expires_at']}")
        if not radar["items"]:
            lines.append("当前没有已批准的豁免。")
    return redact_report_credentials("\n".join(lines) + "\n")


def render_portfolio_sarif(
    portfolio: dict,
    reports_by_project: Mapping[str, dict],
) -> str:
    """Merge per-project SARIF 2.1.0 outputs into one collision-free portfolio SARIF."""
    rules_by_id: dict[str, dict] = {}
    merged_results: list[dict] = []
    tool_driver: dict | None = None

    for idx, project in enumerate(portfolio["projects"]):
        key = project["project_key"]
        doc = reports_by_project.get(key)
        if not isinstance(doc, dict):
            continue
        sarif_obj = json.loads(render_sarif(doc))
        runs = sarif_obj.get("runs") or []
        if not runs:
            continue
        run0 = runs[0]
        driver = (run0.get("tool") or {}).get("driver") or {}
        if tool_driver is None:
            tool_driver = {k: v for k, v in driver.items() if k != "rules"}
        for rule in driver.get("rules") or ():
            rid = rule.get("id")
            if rid and rid not in rules_by_id:
                rules_by_id[rid] = rule
        slug = _safe_slug(project["project_name"], f"project-{idx + 1}")
        for res in run0.get("results") or ():
            copied = json.loads(json.dumps(res))
            props = copied.setdefault("properties", {})
            props["portfolioProjectKey"] = key
            props["portfolioProjectName"] = project["project_name"]
            for loc in copied.get("locations") or ():
                phys = (loc.get("physicalLocation") or {}).get("artifactLocation")
                if isinstance(phys, dict) and isinstance(phys.get("uri"), str) and phys["uri"]:
                    phys["uri"] = f"{slug}/{phys['uri'].lstrip('/')}"
            merged_results.append(copied)

    if tool_driver is None:
        tool_driver = {
            "name": "OpenGuard",
            "informationUri": "https://github.com/mumingce-star/OpenGuard",
        }
    tool_driver["rules"] = [rules_by_id[k] for k in sorted(rules_by_id)]
    envelope = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {"driver": tool_driver},
                "results": merged_results,
                "properties": {
                    "portfolioSchemaVersion": PORTFOLIO_SCHEMA_VERSION,
                    "totalProjects": portfolio["summary"]["total_projects"],
                },
            }
        ],
    }
    if radar := portfolio.get("waivers_expiring"):
        envelope["runs"][0]["properties"]["waivers_expiring"] = radar
    return json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
