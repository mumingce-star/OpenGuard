"""Source-file SPDX and Copyright header compliance evaluation engine."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from pathlib import PurePosixPath

from app.domain.models import ScanRun
from app.licenses.compatibility import (
    evaluate_target_expression,
    resolve_target_license,
)
from app.scanners.source_headers import BYTE_LIMIT_CODE, FILE_LIMIT_CODE
from app.source_header_facts import read_source_header_fact

SCHEMA_VERSION = "openguard-source-headers/1"
SOURCE_HEADER_CONFLICT = "SOURCE_HEADER_CONFLICT"
SOURCE_HEADER_ROOT_CONFLICT = "SOURCE_HEADER_ROOT_CONFLICT"
SOURCE_HEADER_UNKNOWN = "SOURCE_HEADER_UNKNOWN"
SOURCE_HEADER_POLICY_DENY = "SOURCE_HEADER_POLICY_DENY"

RULE_MESSAGES = {
    SOURCE_HEADER_CONFLICT: (
        "单文件存在相互矛盾的 SPDX 许可声明",
        "同一源码文件头记录了多个不同的 SPDX 标识。请逐行核对并统一该文件的真实许可声明。",
    ),
    SOURCE_HEADER_ROOT_CONFLICT: (
        "源码文件头许可与项目根目标许可存在冲突或边界待核对",
        "源码文件头声明的许可证与项目根目标许可证存在兼容性差异。请核对实际集成与分发边界。",
    ),
    SOURCE_HEADER_UNKNOWN: (
        "源码文件头 SPDX 表达式待核验",
        "文件头中的 SPDX-License-Identifier 格式异常或未收录。请核对原文件拼写与许可原文。",
    ),
}

_DIAGNOSTIC_MESSAGES = {
    FILE_LIMIT_CODE: "源码文件头扫描已达单次文件数量上限，超出部分已按字典序安全截断。",
    BYTE_LIMIT_CODE: "源码文件头扫描已达单次字节读取上限，超出部分已按字典序安全截断。",
}


def has_source_header_facts(run: ScanRun) -> bool:
    return any(read_source_header_fact(entry) is not None for entry in run.evidence)


def _usage_flags(run: ScanRun, usage: Mapping[str, bool | None] | None) -> dict[str, bool]:
    if usage is None and run.project.usage is not None:
        usage = run.project.usage.model_dump(mode="python")
    source = usage or {}
    return {
        "commercial": bool(source.get("commercial")),
        "distributed": bool(source.get("distributed")),
        "modified": bool(source.get("modified")),
        "network_service": bool(source.get("network_service")),
    }


def build_source_headers_report(
    run: ScanRun,
    *,
    usage: Mapping[str, bool | None] | None = None,
    target_license: str | None = None,
    root_license_checks: Iterable[Mapping[str, object]] = (),
) -> dict:
    """Project verified source-header facts into a deterministic compliance report."""
    usage_flags = _usage_flags(run, usage)
    target_info = resolve_target_license(
        run,
        target_license=target_license,
        root_license_checks=root_license_checks,
    )
    resolved_target = target_info["license"]

    header_files: dict[str, dict] = {}
    missing_files: dict[str, str] = {}
    summary_fact: dict | None = None

    for entry in run.evidence:
        fact = read_source_header_fact(entry)
        if fact is None:
            continue
        kind = fact["kind"]
        if kind == "summary":
            summary_fact = fact
        elif kind == "missing_batch":
            for item in fact.get("items", ()):
                if isinstance(item, list) and len(item) == 2 and isinstance(item[0], str) and isinstance(item[1], str):
                    missing_files.setdefault(item[0], item[1])
        elif kind == "header":
            row = header_files.setdefault(
                entry.locator,
                {
                    "locator": entry.locator,
                    "extension": fact.get("ext") or PurePosixPath(entry.locator).suffix.casefold(),
                    "sha256": entry.content_hash.value if entry.content_hash else None,
                    "evidence_ids": [],
                    "spdx_declarations": [],
                    "copyright_notices": [],
                },
            )
            row["evidence_ids"].append(entry.id)
            for item in fact.get("spdx", ()):
                if isinstance(item, list) and len(item) == 4:
                    row["spdx_declarations"].append({
                        "line": item[0],
                        "raw_value": item[1],
                        "canonical_expression": item[2],
                        "supported": bool(item[3]),
                        "evidence_id": entry.id,
                    })
            for item in fact.get("copyrights", ()):
                if isinstance(item, list) and len(item) == 2:
                    row["copyright_notices"].append({
                        "line": item[0],
                        "text": item[1],
                        "evidence_id": entry.id,
                    })

    files: list[dict] = []
    findings: list[dict] = []
    license_counts: Counter[str] = Counter()

    for locator in sorted(header_files, key=lambda p: p.encode("utf-8")):
        row = header_files[locator]
        spdx_decls = sorted(row["spdx_declarations"], key=lambda d: (d["line"], d["raw_value"]))
        copy_rows = sorted(row["copyright_notices"], key=lambda c: (c["line"], c["text"]))
        evd_ids = sorted(set(row["evidence_ids"]))
        sha = row["sha256"]
        ext = row["extension"]

        if not spdx_decls:
            files.append({
                "locator": locator,
                "extension": ext,
                "sha256": sha,
                "status": "missing",
                "resolved_license": None,
                "spdx_declarations": [],
                "copyright_notices": copy_rows,
                "compatibility_status": None,
                "compatibility_rule_id": None,
                "alerts": [],
                "evidence_ids": evd_ids,
            })
            continue

        supported_decls = [d for d in spdx_decls if d["supported"] and d["canonical_expression"]]
        unsupported_decls = [d for d in spdx_decls if not (d["supported"] and d["canonical_expression"])]
        distinct_canonical = sorted({d["canonical_expression"] for d in supported_decls})

        status = "ok"
        resolved_expr: str | None = None
        compat_status: str | None = None
        compat_rule: str | None = None
        alerts: list[str] = []

        if len(distinct_canonical) > 1:
            status = "conflict"
            alerts.append(SOURCE_HEADER_CONFLICT)
            lines = [d["line"] for d in spdx_decls]
            findings.append({
                "code": SOURCE_HEADER_CONFLICT,
                "severity": "error",
                "non_waivable": True,
                "locator": locator,
                "sha256": sha,
                "start_line": min(lines),
                "end_line": max(lines),
                "resolved_license": None,
                "target_license": resolved_target,
                "compatibility_status": None,
                "rule_id": SOURCE_HEADER_CONFLICT,
                "declarations": spdx_decls,
                "evidence_ids": evd_ids,
                "message": (
                    f"{locator} 同时声明了互相冲突的 SPDX 标识（{', '.join(distinct_canonical)}）。"
                    "请逐行核对冲突声明并确认文件实际许可证。"
                ),
            })
        elif unsupported_decls:
            status = "unknown"
            alerts.append(SOURCE_HEADER_UNKNOWN)
            lines = [d["line"] for d in unsupported_decls]
            raws = ", ".join(d["raw_value"] for d in unsupported_decls)
            findings.append({
                "code": SOURCE_HEADER_UNKNOWN,
                "severity": "warning",
                "non_waivable": False,
                "locator": locator,
                "sha256": sha,
                "start_line": min(lines),
                "end_line": max(lines),
                "resolved_license": None,
                "target_license": resolved_target,
                "compatibility_status": "UNKNOWN",
                "rule_id": SOURCE_HEADER_UNKNOWN,
                "declarations": unsupported_decls,
                "evidence_ids": evd_ids,
                "message": f"{locator} 声明了待核验的 SPDX 标识（{raws}）。请核对语法及对应许可证原文。",
            })
        else:
            resolved_expr = distinct_canonical[0]
            license_counts[resolved_expr] += 1
            if resolved_target is not None:
                verdict = evaluate_target_expression(resolved_target, resolved_expr, usage_flags)
                compat_status = verdict["status"]
                compat_rule = verdict["rule_id"]
                if compat_status in {"INCOMPATIBLE", "REVIEW_REQUIRED"}:
                    status = "root_conflict"
                    alerts.append(SOURCE_HEADER_ROOT_CONFLICT)
                    lines = [d["line"] for d in supported_decls]
                    findings.append({
                        "code": SOURCE_HEADER_ROOT_CONFLICT,
                        "severity": "error" if compat_status == "INCOMPATIBLE" else "warning",
                        "non_waivable": False,
                        "locator": locator,
                        "sha256": sha,
                        "start_line": min(lines),
                        "end_line": max(lines),
                        "resolved_license": resolved_expr,
                        "target_license": resolved_target,
                        "compatibility_status": compat_status,
                        "rule_id": compat_rule,
                        "declarations": supported_decls,
                        "evidence_ids": evd_ids,
                        "message": (
                            f"{locator} 声明的 {resolved_expr} 与项目根目标许可证 {resolved_target} "
                            f"判定为 {compat_status}（{compat_rule}）。请核对该文件的集成方式与许可边界。"
                        ),
                    })

        files.append({
            "locator": locator,
            "extension": ext,
            "sha256": sha,
            "status": status,
            "resolved_license": resolved_expr,
            "spdx_declarations": spdx_decls,
            "copyright_notices": copy_rows,
            "compatibility_status": compat_status,
            "compatibility_rule_id": compat_rule,
            "alerts": alerts,
            "evidence_ids": evd_ids,
        })

    for locator in sorted(missing_files, key=lambda p: p.encode("utf-8")):
        if locator in header_files:
            continue
        files.append({
            "locator": locator,
            "extension": PurePosixPath(locator).suffix.casefold(),
            "sha256": missing_files[locator],
            "status": "missing",
            "resolved_license": None,
            "spdx_declarations": [],
            "copyright_notices": [],
            "compatibility_status": None,
            "compatibility_rule_id": None,
            "alerts": [],
            "evidence_ids": [],
        })

    files.sort(key=lambda item: item["locator"].encode("utf-8"))
    findings.sort(key=lambda item: (item["code"], item["locator"].encode("utf-8"), item["start_line"] or 0))

    diagnostics = []
    if summary_fact is not None:
        for row in summary_fact.get("diagnostics", ()):
            if isinstance(row, list) and len(row) == 3:
                code = str(row[0])
                diagnostics.append({
                    "code": code,
                    "scanned_files": int(row[1]),
                    "omitted_files": int(row[2]),
                    "message": _DIAGNOSTIC_MESSAGES.get(code, "源码文件头扫描触发有界截断。"),
                })

    total_files = len(files)
    files_with_spdx = sum(1 for f in files if f["spdx_declarations"])
    files_with_copyright = sum(1 for f in files if f["copyright_notices"])
    missing_count = sum(1 for f in files if f["status"] == "missing")
    ok_count = sum(1 for f in files if f["status"] == "ok")
    conflict_count = sum(1 for f in files if f["status"] == "conflict")
    root_conflict_count = sum(1 for f in files if f["status"] == "root_conflict")
    unknown_count = sum(1 for f in files if f["status"] == "unknown")
    coverage_ratio = round(files_with_spdx / total_files, 4) if total_files else 0.0

    if conflict_count:
        next_action = "存在单文件 SPDX 许可声明冲突，请优先逐行核对并修正冲突文件头。"
    elif root_conflict_count:
        next_action = "存在与项目根目标许可证存在差异的源码文件头，请优先核对不兼容与待复核文件。"
    elif unknown_count:
        next_action = "存在待核验的源码 SPDX 表达式，请核对文件头拼写与对应许可证原文。"
    elif total_files:
        next_action = "已记录源码文件头与版权声明覆盖情况，可按需核对缺失文件头的源码目录。"
    else:
        next_action = "本次扫描未发现白名单范围内的源码文件。"

    return {
        "schema_version": SCHEMA_VERSION,
        "scan_id": run.id,
        "target_license": {
            "license": target_info["license"],
            "source": target_info["source"],
            "status": target_info["status"],
        },
        "summary": {
            "total_source_files": total_files,
            "files_with_spdx": files_with_spdx,
            "files_with_copyright": files_with_copyright,
            "missing_header_files": missing_count,
            "spdx_coverage_ratio": coverage_ratio,
            "ok_files": ok_count,
            "conflict_files": conflict_count,
            "root_conflict_files": root_conflict_count,
            "unknown_files": unknown_count,
            "total_bytes_read": int(summary_fact["total_bytes_read"]) if summary_fact else 0,
            "truncated": bool(diagnostics),
            "diagnostics": diagnostics,
            "license_counts": dict(sorted(license_counts.items())),
        },
        "files": files,
        "findings": findings,
        "next_action": next_action,
    }
