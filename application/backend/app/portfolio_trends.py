"""Account-local scan history, time-bounded waiver review and offline task exports."""

from __future__ import annotations

from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import io
import json
from typing import Iterable

from app.compliance_findings import Finding, findings, safe_value
from app.licenses.compatibility import canonicalize_compatibility_expression
from app.policy.engine import _waiver_key
from app.policy.models import WaiverExportBundle, format_utc_iso, parse_utc_iso

PRIORITIES = ("P0_BLOCKED", "P1_EXPIRING_WAIVER", "P2_REVIEW_REQUIRED")
TASK_FIELDS = (
    "task_id", "priority", "project_name", "scan_id", "domain", "target", "issue_code",
    "summary", "recommended_action", "evidence_ref",
)
_RANK = {"READY": 0, "REVIEW_REQUIRED": 1, "BLOCKED": 2}


@dataclass(frozen=True)
class Snapshot:
    key: str
    name: str
    scan_id: str | None
    created_at: str | None
    point: dict
    issues: tuple[Finding, ...]
    waiver_keys: frozenset[tuple]

    @property
    def order(self):
        # A lexical sort puts .123Z before Z. Parse the offset and fractions first.
        return (parse_utc_iso(self.created_at) if self.created_at else datetime.min.replace(tzinfo=timezone.utc),
                self.scan_id or "")

    @property
    def blockers(self):
        return {item.key for item in self.issues if item.blocked}


def snapshot(entry: dict, doc: dict) -> Snapshot:
    evaluation = doc.get("policy_evaluation") or {}
    usage = evaluation.get("usage") or {}
    keys = set()
    for row in evaluation.get("component_decisions", ()):
        if (row.get("pre_waiver_decision") in {"BLOCKED", "REVIEW_REQUIRED"}
                and row.get("declared_license") and row.get("version")):
            keys.add(_waiver_key(row["ecosystem"], row["name"], row["version"],
                                 canonicalize_compatibility_expression(row["declared_license"]),
                                 row["policy_rule_id"], usage))
    components = doc.get("components") or ()
    issues = tuple(findings(doc))
    ai_ids = {r["asset_id"] for r in (doc.get("ai_compliance") or {}).get("findings", ())}
    ai_ids.update(r["resource_id"] for r in evaluation.get("ai_asset_decisions") or ()
                  if r["decision"] != "PASS")
    scan_id = entry.get("scan_id")
    point = {
        "scan_id": scan_id, "created_at": entry.get("created_at"),
        "readiness_status": entry["release_readiness"], "policy_decision": entry["policy_decision"],
        "dependency_count": sum(c["component_type"] != "application" for c in components),
        "conflict_count": entry["metrics"]["conflict_count"],
        "incompatible_count": entry["metrics"]["incompatible_count"],
        "ai_review_count": len(ai_ids),
        "source_header_issue_count": sum(item.domain == "source_headers" for item in issues),
        "container_issue_count": sum(item.domain == "containers" for item in issues),
        "blocker_count": sum(item.blocked for item in issues),
    }
    return Snapshot(entry["project_key"], safe_value(entry["project_name"]), scan_id, entry.get("created_at"),
                    point, issues, frozenset(keys))


def latest_per_project(history: Iterable[Snapshot]) -> list[Snapshot]:
    selected = {}
    for item in history:
        if item.key not in selected or item.order > selected[item.key].order:
            selected[item.key] = item
    return [selected[key] for key in sorted(selected)]


def trends(history: Iterable[Snapshot], *, project: str | None = None, limit_points: int = 50) -> dict:
    if not 1 <= limit_points <= 500:
        raise ValueError("invalid_point_limit")
    groups = defaultdict(list)
    for item in history:
        if project is None or item.key == project:
            groups[item.key].append(item)
    summary = dict.fromkeys(("improved", "regressed", "unchanged", "single_scan"), 0)
    projects = []
    for key, group in sorted(groups.items()):
        group.sort(key=lambda item: item.order)
        points = []
        previous = None
        for item in group:
            delta = None
            if previous is not None:
                delta = {
                    "new_blockers": len(item.blockers - previous.blockers),
                    "resolved_blockers": len(previous.blockers - item.blockers),
                    "dependency_delta": item.point["dependency_count"] - previous.point["dependency_count"],
                }
            points.append({**item.point, "delta": delta})
            previous = item
        change = "single_scan"
        if len(group) > 1:
            before, after = (
                (_RANK[p["readiness_status"]], p["blocker_count"]) for p in points[-2:]
            )
            change = "regressed" if after > before else "improved" if after < before else "unchanged"
        summary[change] += 1
        projects.append({"project_key": key, "project_name": group[-1].name, "change": change,
                         "total_points": len(points), "points": points[-limit_points:]})
    return {"schema": "openguard-portfolio-trends/1", "summary": summary,
            "projects": projects, "limit_points": limit_points}


def waiver_radar(history: Iterable[Snapshot], waivers: WaiverExportBundle | None, *,
                 within_days: int = 30, now: datetime | None = None) -> dict:
    if not 1 <= within_days <= 365:
        raise ValueError("invalid_waiver_window")
    instant = now or datetime.now(timezone.utc)
    if instant.utcoffset() is None:
        raise ValueError("clock_requires_timezone")
    index = defaultdict(list)
    for project in latest_per_project(history):
        for key in project.waiver_keys:
            index[key].append({"project_key": project.key, "project_name": project.name, "scan_id": project.scan_id})
    counts = Counter()
    items = []
    for waiver in waivers.waivers if waivers else ():
        if parse_utc_iso(waiver.approved_at) > instant:
            continue
        expires = parse_utc_iso(waiver.expires_at)
        remaining = expires - instant
        # Use the policy engine's exact expiry instant, not local midnight.
        if expires <= instant:
            status = "EXPIRED"
        elif remaining <= timedelta(days=within_days):
            status = "EXPIRING_SOON"
        else:
            status = "ACTIVE_SAFE"
        counts[status] += 1
        scope = waiver.scope.model_dump(mode="json")
        key = _waiver_key(**scope)
        days = remaining.days
        if status == "ACTIVE_SAFE" and days == within_days:
            days += 1
        items.append({
            "waiver_id": waiver.waiver_id, "status": status, "expires_at": waiver.expires_at,
            "days_remaining": days, "projects": index.get(key, []),
            "component": {k: safe_value(scope[k]) for k in ("ecosystem", "name", "version", "declared_license")},
            "rule_id": safe_value(scope["rule_id"]),
        })
    items.sort(key=lambda item: (parse_utc_iso(item["expires_at"]), item["waiver_id"]))
    return {
        "schema": "openguard-waivers-expiring/1", "as_of": format_utc_iso(instant),
        "within_days": within_days,
        "summary": {
            "expired_count": counts["EXPIRED"], "expiring_soon_count": counts["EXPIRING_SOON"],
            "active_count": counts["ACTIVE_SAFE"],
        },
        "items": items,
    }


def _task(project, priority, domain, target, code, summary, action, evidence):
    key = (project["project_key"], priority, domain, target, code, evidence)
    identifier = sha256(json.dumps(key, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()[:24]
    return {
        "task_id": "task_" + identifier, "priority": priority, "project_name": project["project_name"],
        "scan_id": project["scan_id"], "domain": domain, "target": target, "issue_code": code,
        "summary": summary, "recommended_action": action, "evidence_ref": evidence,
    }


def remediation_tasks(history: Iterable[Snapshot], radar: dict | None = None, *, severity: str = "all",
                      priority: str | None = None, domain: str | None = None) -> dict:
    tasks = {}
    for project in latest_per_project(history):
        source = {"project_key": project.key, "project_name": project.name, "scan_id": project.scan_id}
        for finding in project.issues:
            level = PRIORITIES[0] if finding.blocked else PRIORITIES[2]
            row = _task(source, level, finding.domain, finding.target, finding.code, finding.summary,
                        finding.action, ", ".join(finding.paths) or project.key)
            tasks[row["task_id"]] = row
    for approval in (radar or {}).get("items", ()):
        if approval["status"] == "ACTIVE_SAFE":
            continue
        comp = approval["component"]
        target = f"{comp['ecosystem']}:{comp['name']} @ {comp['version']}"
        unbound = {"project_key": "", "project_name": "未匹配近期项目", "scan_id": None}
        for project in approval["projects"] or [unbound]:
            status = approval["status"]
            detail = "已到期" if status == "EXPIRED" else "即将到期"
            row = _task(project, PRIORITIES[1], "waivers", target, "WAIVER_" + status,
                        f"豁免{detail}，到期时间为 {approval['expires_at']}。",
                        "复核适用范围，处理原始问题或提交新的审批申请。", approval["waiver_id"])
            tasks[row["task_id"]] = row
    rows = [row for row in tasks.values()
            if (severity == "all" or (severity == "blocked") == (row["priority"] == PRIORITIES[0]))
            and (priority is None or row["priority"] == priority)
            and (domain is None or row["domain"] == domain)]
    rows.sort(key=lambda row: (row["priority"], row["project_name"], row["domain"], row["target"], row["task_id"]))
    counts = Counter(row["priority"] for row in rows)
    return {"schema": "openguard-remediation-tasks/1", "total": len(rows),
            "summary": {level: counts[level] for level in PRIORITIES}, "items": rows}


def csv_cell(value) -> str:
    text = "" if value is None else str(value)
    if text.startswith(("\t", "\r", "\n")) or text.lstrip(" \t\r\n\ufeff").startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def markdown_cell(value) -> str:
    text = str(value if value is not None else "—")
    text = text.replace("\r", " ").replace("\n", " ").replace("\\", "\\\\")
    for character in "|`[]*":
        text = text.replace(character, "\\" + character)
    return text.replace("<", "&lt;").replace(">", "&gt;")


def render_tasks(report: dict, fmt: str) -> bytes:
    if fmt == "json":
        return (json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()
    if fmt == "csv":
        stream = io.StringIO(newline="")
        writer = csv.writer(stream, lineterminator="\r\n")
        writer.writerow(TASK_FIELDS)
        for row in report["items"]:
            writer.writerow(csv_cell(row[key]) for key in TASK_FIELDS)
        return stream.getvalue().encode()
    if fmt != "markdown":
        raise ValueError("unknown_tasks_format")
    lines = [f"# 整改清单（{report['total']} 项）", "", "| 工单 | 优先级 | 项目 | 扫描 | 合规域 | 对象 | 问题 | 摘要 | 建议 | 证据 |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for row in report["items"]:
        lines.append("| " + " | ".join(markdown_cell(row[key]) for key in TASK_FIELDS) + " |")
    return ("\n".join(lines) + "\n").encode()
