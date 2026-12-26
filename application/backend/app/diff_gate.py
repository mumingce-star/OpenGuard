"""Compare two local Git trees, or review the present scope of a supplied path list."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha1, sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Timer
from zipfile import BadZipFile, ZipFile

from app.ai_compliance import ASSET_TYPES, build_ai_compliance
from app.baseline_diff import compare_baselines
from app.compliance_findings import Finding, evidence_paths, findings, safe_value
from app.domain.usage import UsageDeclaration
from app.headless_files import _absolute_path, _at_or_below, _open_directory
from app.headless_scan import HeadlessScanError, ScanInput, scan_target
from app.headless_scan_report import _safe_path, build_report
from app.portfolio_trends import markdown_cell
from app.scanners.monorepo_discovery import ROOT_LICENSE_NAMES
from app.security.limits import ZipSafetyLimits

SCHEMA = "openguard-diff-gate/1"
FAIL_ON = frozenset({"blocked", "conflict", "copyleft", "incompatible", "policy", "new_findings", "partial"})
MAX_FILES_BYTES = 2 * 1024 * 1024
_LIMITS = ZipSafetyLimits()
_REF = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9._/-]{0,239}(?:[~^][0-9]{0,4}){0,3}")
_GIT = "/usr/bin/git"


@dataclass(frozen=True)
class ChangeReport:
    result: dict
    case: ScanInput
    current: dict
    baseline: dict | None


def _paths(names):
    checked = set()
    for path in names:
        if (not path or path.startswith("/") or path != path.strip() or "\\" in path
                or _safe_path(path) != path or ".git" in (part.casefold() for part in path.split("/"))):
            raise HeadlessScanError("invalid_changed_files")
        if len(checked) >= _LIMITS.entry_count_max:
            raise HeadlessScanError("changed_files_limit")
        checked.add(path)
    return sorted(checked)


def parse_changed_files(raw: bytes) -> list[str]:
    names = raw.decode("utf-8-sig").splitlines()
    if not names:
        raise ValueError("empty_changed_files")
    return _paths(names)


def _git(root, *args, limit=MAX_FILES_BYTES, git_dir=None, objects=None):
    # Do not inherit Git overrides, pagers, hooks, lazy fetching or external diff drivers.
    env = {
        "PATH": "/usr/bin:/bin", "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_ATTR_NOSYSTEM": "1",
        "GIT_OPTIONAL_LOCKS": "0", "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1", "GIT_CEILING_DIRECTORIES": str(root.parent),
    }
    if git_dir is not None:
        env.update(GIT_DIR=str(git_dir), GIT_OBJECT_DIRECTORY=str(objects))
    command = [_GIT, "-C", str(root), "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
               "-c", "core.attributesFile=/dev/null", *args]
    with subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        deadline = Timer(45, process.kill)
        deadline.start()
        try:
            data = process.stdout.read(limit + 1)
            if len(data) > limit:
                process.kill()
                raise HeadlessScanError("git_snapshot_limit")
            if process.wait() != 0:
                raise HeadlessScanError("git_snapshot_unavailable")
        finally:
            deadline.cancel()
    return data


def _resolve(root, ref):
    if not ref or not _REF.fullmatch(ref) or ".." in ref or "//" in ref:
        raise HeadlessScanError("invalid_git_ref")
    value = _git(root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}", limit=100)
    oid = value.decode("ascii").strip()
    if not re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", oid):
        raise HeadlessScanError("invalid_git_ref")
    return oid


def _snapshot(root, oid, work, label):
    # Avoid checkout and repo-defined filters. Only the object store is shared with the source.
    objects = Path(os.fsdecode(_git(root, "rev-parse", "--path-format=absolute", "--git-path", "objects").rstrip(b"\n")))
    git_dir = work / (label + ".git")
    (git_dir / "refs").mkdir(parents=True)
    (git_dir / "HEAD").write_text(oid + "\n", encoding="ascii")
    if len(oid) == 64:
        (git_dir / "config").write_text("[core]\nrepositoryformatversion=1\n[extensions]\nobjectformat=sha256\n")
    raw = _git(root, "ls-tree", "-rlz", oid, "--", git_dir=git_dir, objects=objects)
    expected = {}
    total = 0
    for line in raw.split(b"\0"):
        if not line:
            continue
        fields, path = line.split(b"\t", 1)
        mode, kind, blob, size = fields.split()
        if kind != b"blob" or mode not in {b"100644", b"100755"}:
            raise HeadlessScanError("unsupported_git_entry")
        total += int(size)
        if (int(size) > _LIMITS.single_file_max_bytes or total > _LIMITS.upload_max_bytes
                or len(expected) >= _LIMITS.entry_count_max):
            raise HeadlessScanError("git_snapshot_limit")
        expected[path.decode("utf-8")] = blob.decode("ascii")
    archive = work / (label + ".zip")
    archive.write_bytes(_git(root, "archive", "--format=zip", "-0", oid, "--", limit=_LIMITS.upload_max_bytes,
                             git_dir=git_dir, objects=objects))
    # .gitattributes can omit files (export-ignore) or replace their content (export-subst).
    # Reject a partial snapshot before calculating any apparent improvement.
    with ZipFile(archive) as source:
        for entry in source.infolist():
            if entry.is_dir():
                continue
            expected_blob = expected.pop(entry.filename, None)
            content = source.read(entry)
            header = f"blob {len(content)}\0".encode()
            git_hash = sha1 if len(oid) == 40 else sha256
            if git_hash(header + content).hexdigest() != expected_blob:
                raise HeadlessScanError("git_archive_content_mismatch")
    if expected:
        raise HeadlessScanError("git_archive_content_mismatch")
    return archive


def _scan(path, package_root, usage, target, policy, waivers, single_root, now):
    case = scan_target(path, usage=usage, package_root=package_root, single_root=single_root)
    ai_usage = UsageDeclaration(**usage)
    doc = build_report(
        case.run, input_kind=case.kind, input_name=case.name, input_sha256=case.sha256,
        usage=usage, excluded_dirs=case.excluded_dirs, license_files=case.license_files, fail_on=(),
        target_license=target, organization_policy=policy, waivers=waivers, ai_usage=ai_usage,
        policy_now=now, single_root=single_root, skipped_entries=case.skipped_entries,
    )
    # A policy may deny an otherwise clean AI asset. Its paths need not appear in alert locations.
    if doc["policy_evaluation"].get("ai_asset_decisions") and any(
        a.asset_type in ASSET_TYPES for a in case.run.ai_assets
    ):
        doc["ai_paths"] = {
            item["asset_id"]: [e["locator"] for e in item["evidence"] if _safe_path(e.get("locator"))]
            for item in build_ai_compliance(case.run, usage=ai_usage)["assets"]
        }
    return case, doc


def _linked(paths, changed):
    return sorted(path for path in paths if path in changed)


def _affected(paths, changed):
    if _linked(paths, changed):
        return True
    scopes = {p.rpartition("/")[0] for p in paths}
    return any(p.rpartition("/")[0] in scopes and p.rpartition("/")[2].casefold() in ROOT_LICENSE_NAMES
               for p in changed)


def _dep_rows(doc, delta, changed):
    from app.scanners.ecosystem_coordinates import report_family
    by_id = {c["id"]: c for c in doc["components"]}
    if delta is None:
        candidates = [row for row in by_id.values() if _affected(evidence_paths(row), changed)]
    else:
        candidates = [
            by_id[row["after"]["resource_id"]]
            for group in ("added", "changed") for row in delta["components"][group]
            if group == "added" or "version" in row["changed_fields"]
        ]
    result = []
    for row in candidates:
        if row["component_type"] == "application":
            continue
        paths = evidence_paths(row)
        result.append({
            "ecosystem": report_family(row), "name": safe_value(row["name"]),
            "version": safe_value(row["version"]) if row.get("version") else None,
            "declared_license": safe_value(row.get("declared_license"), "UNKNOWN"),
            "paths": list(paths), "changed_paths": _linked(paths, changed),
        })
    return sorted(result, key=lambda row: (row["ecosystem"], row["name"], row["version"] or "", row["paths"]))


def _public_finding(item: Finding, changed):
    links = _linked(item.paths, changed)
    if not links:
        links = sorted(path for path in changed if path.rpartition("/")[2].casefold() in ROOT_LICENSE_NAMES
                       and _affected(item.paths, {path}))
    return {"domain": item.domain, "issue_code": item.code, "target": item.target,
            "severity": "BLOCKED" if item.blocked else "REVIEW_REQUIRED",
            "paths": list(item.paths), "changed_paths": links, "summary": item.summary,
            "recommended_action": item.action}


def _compare(before, current, changed, fail_on, revisions):
    delta = compare_baselines(before, current) if before is not None else None
    old = {row.key: row for row in findings(before)} if before is not None else {}
    now = {row.key: row for row in findings(current)}
    existing = len(old.keys() & now.keys())
    if before is None:
        now = {key: item for key, item in now.items() if _affected(item.paths, changed)}
    new = [now[k] for k in sorted(now.keys() - old.keys())]
    resolved = [old[k] for k in sorted(old.keys() - now.keys())]
    active = {flag for item in new for flag in item.flags}
    if new:
        active.add("new_findings")
    if current["scan"]["status"] == "partial" and (
        (delta and delta["coverage"]["status_regression"]) or any(f.code for f in new if not f.paths)
    ):
        active.add("partial")
    triggered = sorted(set(fail_on) & active)
    decision = "BLOCKED" if triggered or "blocked" in active else "REVIEW_REQUIRED" if new else "PASS"
    dependencies = _dep_rows(current, delta, changed)
    return {
        "schema": SCHEMA, "comparison_mode": "git" if before is not None else "changed_files",
        **revisions, "changed_files": sorted(changed), "changed_file_count": len(changed),
        "affected_domains": sorted({i.domain for i in new + resolved} | ({"software"} if dependencies else set())),
        "introduced_dependencies": dependencies if delta else [],
        "affected_dependencies": dependencies if not delta else [],
        "new_findings": [_public_finding(i, changed) for i in new],
        "resolved_findings": [_public_finding(i, changed) for i in resolved],
        "unchanged_findings_count": existing,
        "baseline_summary": delta["summary"] if delta else None,
        "decision": decision, "policy": {"fail_on": list(fail_on), "triggered": triggered, "exit_code": int(bool(triggered))},
        "network_requests": 0, "model_calls": 0,
    }


def diff_gate(target: Path, *, package_root: Path, base: str | None, head: str | None,
              changed_files: list[str] | None, usage: dict, target_license: str | None,
              policy, waivers, fail_on, now, single_root=False) -> ChangeReport:
    root = _absolute_path(target)
    if _at_or_below(root, package_root / "runtime") or not root.name:
        raise HeadlessScanError("invalid_git_directory")
    with _open_directory(root, protected_package=(package_root.stat().st_dev, package_root.stat().st_ino)):
        pass
    if changed_files is not None:
        if base or head:
            raise HeadlessScanError("invalid_diff_arguments")
        case, current = _scan(root, package_root, usage, target_license, policy, waivers, single_root, now)
        result = _compare(None, current, set(changed_files), fail_on, {})
        return ChangeReport(result, case, current, None)
    if not (root / ".git").exists() or (root / ".git").is_symlink():
        raise HeadlessScanError("invalid_git_directory")
    try:
        old, new = _resolve(root, base), _resolve(root, head)
        files = _git(root, "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                     "--name-only", "-z", old, new, "--")
        paths = _paths(p.decode("utf-8") for p in files.split(b"\0") if p)
        scratch = "/private/tmp" if sys.platform == "darwin" else "/tmp"
        with TemporaryDirectory(prefix="openguard-diff-", dir=scratch) as directory:
            work = Path(directory)
            base_zip = _snapshot(root, old, work, "base")
            head_zip = _snapshot(root, new, work, "head")
            _, previous = _scan(base_zip, package_root, usage, target_license, policy, waivers, single_root, now)
            case, current = _scan(head_zip, package_root, usage, target_license, policy, waivers, single_root, now)
    except (BadZipFile, OSError, UnicodeError, subprocess.SubprocessError) as exc:
        raise HeadlessScanError("git_snapshot_unavailable") from exc
    return ChangeReport(_compare(previous, current, set(paths), fail_on, {"base": old, "head": new}),
                        case, current, previous)


def _table(lines, title, headings, rows, limit):
    lines.extend(["", f"### {title}（{len(rows)}）", ""])
    if not rows:
        lines.append("无")
        return
    lines.extend(["| " + " | ".join(headings) + " |", "| " + " | ".join("---" for _ in headings) + " |"])
    for row in rows[:limit]:
        lines.append("| " + " | ".join(markdown_cell(v)[:240] for v in row) + " |")
    if len(rows) > limit:
        lines.append(f"\n仅列前 {limit} 项，共 {len(rows)} 项。完整结果见 JSON 文件。")


def render_comment(report):
    git_mode = report["comparison_mode"] == "git"
    deps = report["introduced_dependencies"] if git_mode else report["affected_dependencies"]
    lines = [f"## OpenGuard · {report['decision']}", "",
             f"变更文件 {report['changed_file_count']} · 合规域 {', '.join(report['affected_domains']) or '无'}"]
    if not git_mode:
        lines.append("按路径清单展示当前影响范围。缺少基线快照，新增与存量尚无法区分。")
    _table(lines, "新增依赖" if git_mode else "受影响依赖", ("生态", "依赖", "版本", "声明许可", "证据路径"),
           [(r["ecosystem"], r["name"], r["version"], r["declared_license"], ", ".join(r["paths"])) for r in deps], 15)
    _table(lines, "新增发现" if git_mode else "范围内发现", ("级别", "领域", "对象", "问题", "证据路径", "建议"),
           [(r["severity"], r["domain"], r["target"], r["issue_code"],
             ", ".join(r["changed_paths"] or r["paths"]), r["recommended_action"]) for r in report["new_findings"]], 20)
    if git_mode:
        lines.extend(["", "<details><summary>存量与已解决发现</summary>", "",
                      f"未变 {report['unchanged_findings_count']} 项，已解决 {len(report['resolved_findings'])} 项。",
                      "", "</details>"])
    return "\n".join(lines) + "\n"


def render_diff_gate(report, fmt):
    if fmt == "json":
        return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if fmt == "markdown":
        return render_comment(report)
    lines = [f"OpenGuard {report['decision']} · {report['changed_file_count']} 个变更文件",
             f"新增依赖 {len(report['introduced_dependencies'])}，发现 {len(report['new_findings'])}，"
             f"已解决 {len(report['resolved_findings'])}，存量 {report['unchanged_findings_count']}"]
    if report["comparison_mode"] == "changed_files":
        lines.append("仅核对当前路径清单，未提供基线。")
    for row in report["new_findings"][:20]:
        lines.append(f"{row['issue_code']} · {row['target']} · {row['recommended_action']}")
    return "\n".join(lines) + "\n"
