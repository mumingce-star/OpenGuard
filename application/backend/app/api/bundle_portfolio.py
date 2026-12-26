"""Account-isolated distribution, portfolio, trends and waiver exports."""

from __future__ import annotations

from base64 import b64encode
from collections import deque
from hashlib import sha256
import json
from pathlib import Path
import re
from threading import Lock
from time import monotonic

from fastapi import APIRouter, Request, Response

from app.api.policy import _POLICY_ID
from app.api.sbom import _FILENAME_ID
from app.api.service import ApiError
from app.api.workbench import account_query, document_response, query_download, workbench_error
from app.distribution_bundle import build_distribution_bundle_preview, build_distribution_bundle_zip
from app.domain.models import ScanStatus, SourceType
from app.headless_scan_report import build_report
from app.headless_scan_sarif import _package_version
from app.licenses.compatibility import normalize_target_license
from app.p1.history import identity, public_source, safe_name, utc
from app.p1.notice_source_store import NoticeSourceStoreError
from app.persistence import ScanRegistryError
from app.policy.store import PolicyStoreError
from app.portfolio_compliance import (
    MAX_PORTFOLIO_SCANS_EXAMINED,
    aggregate_portfolio,
    render_portfolio_markdown,
    summarize_project_report,
)
from app.portfolio_trends import PRIORITIES, remediation_tasks, render_tasks, snapshot, trends, waiver_radar
from app.sbom_export import LIMIT_ERROR, SbomExportError
from app.scan_mode import is_single_root
from app.scan_report_safety import public_workbench_text, redact_workbench_values
from app.scanners.monorepo_discovery import uses_scoped_projection

DISTRIBUTION_BUNDLE_PATH = "/api/v1/scans/{scan_id}/distribution-bundle"
PORTFOLIO_OVERVIEW_PATH = "/api/v1/portfolio/overview"
PORTFOLIO_EXPORT_PATH = "/api/v1/portfolio/export"
PORTFOLIO_TRENDS_PATH = "/api/v1/portfolio/trends"
PORTFOLIO_WAIVERS_PATH = "/api/v1/portfolio/waivers-expiring"
PORTFOLIO_TASKS_PATH = "/api/v1/portfolio/remediation-tasks"

_CACHE = "private, no-store"
_CSP = "sandbox allow-downloads; default-src 'none'; base-uri 'none'; form-action 'none'"
_READ_LIMIT = 120
_BUNDLE_LIMIT = 40
_WINDOW_SECONDS = 60
_SCOPES = frozenset({"latest", "all"})
_RISK_TIERS = frozenset({"blocked", "high", "medium", "low"})
_DOMAINS = frozenset({"software", "ai", "source_headers", "containers"})
_BUNDLE_FORMATS = frozenset({"zip", "preview"})
_EXPORT_FORMATS = frozenset({"json", "markdown"})
_POLICY_ID_RE = re.compile(_POLICY_ID)


class _RequestWindow:
    def __init__(self, limit: int):
        self.limit = limit
        self.samples: deque[float] = deque()
        self.lock = Lock()

    def check(self) -> None:
        with self.lock:
            now = monotonic()
            while self.samples and self.samples[0] <= now - _WINDOW_SECONDS:
                self.samples.popleft()
            if len(self.samples) >= self.limit:
                raise workbench_error(429, "compliance_rate_limited", "请求较多，请稍后继续核对。")
            self.samples.append(now)


def _query_page(params, *, default_limit: int = 50, max_limit: int = 200) -> tuple[int, int]:
    try:
        parts = (params.get("limit", str(default_limit)), params.get("offset", "0"))
        if any(not part.isascii() or not part.isdecimal() for part in parts):
            raise ValueError
        limit, offset = map(int, parts)
        if not 1 <= limit <= max_limit or offset < 0:
            raise ValueError
    except ValueError:
        raise workbench_error(400, "invalid_argument", "分页参数无效，请核对 limit 与 offset。") from None
    return limit, offset


def _read_root_licenses_strict(run, root_license_reader) -> dict[str, bytes]:
    """Fail-closed root license read: never silently downgrade BLOCKED scans."""
    if root_license_reader is None:
        if run.project.source_type is SourceType.ZIP:
            raise workbench_error(503, "policy_source_unavailable", "扫描根许可证证据暂不可用，请稍后重试。")
        return {}
    try:
        files = root_license_reader(run)
    except NoticeSourceStoreError:
        raise workbench_error(503, "policy_source_unavailable", "扫描根许可证证据暂不可用，请稍后重试。") from None
    return dict(files) if files else {}


def _policy_inputs(policy_service, policy_version_id: str | None):
    if policy_service is None:
        if policy_version_id is not None:
            raise workbench_error(503, "policy_source_unavailable", "策略存储暂不可用，请稍后重试。")
        return None, None, None
    try:
        return policy_service.store.evaluation_inputs(policy_version_id)
    except PolicyStoreError:
        raise workbench_error(503, "policy_source_unavailable", "策略存储暂不可用，请稍后重试。") from None


def _project_run_document(run, *, license_files, target_license, policy, waivers, now) -> dict:
    single_root = is_single_root(run)
    return redact_workbench_values(
        build_report(
            run,
            input_kind=run.project.source_type.value,
            input_name=safe_name(run.project.name) or "Scan snapshot",
            input_sha256=run.provenance.input_digest.value,
            excluded_dirs=[],
            usage=run.project.usage.model_dump(mode="json") if run.project.usage else {},
            license_files=license_files,
            fail_on=(),
            target_license=target_license,
            organization_policy=policy.policy if policy else None,
            waivers=waivers,
            single_root=single_root,
            policy_version_id=policy.version_id if policy else None,
            policy_now=now,
        )
    )


def _portfolio_project_key(run, source: str, searchable: bool) -> tuple[str, str]:
    pid = identity(run, source, searchable)
    if pid["method"] == "canonical_github_repo_v1":
        return pid["key"], safe_name(run.project.name) or pid["key"].rsplit("/", 1)[-1]
    clean_name = safe_name(run.project.name).strip()
    if clean_name:
        return f"project:{clean_name.casefold()}", clean_name
    return f"scan:{run.id}", run.id


def _account_reports(
    request: Request,
    *,
    root_license_reader,
    scope: str,
    target_license: str | None,
    policy_version_id: str | None,
    collect_history: bool = False,
    project: str | None = None,
):
    scans = request.app.state.scan_api_service
    registry = scans._registry
    policy, waivers, now = _policy_inputs(getattr(request.app.state, "policy_service", None), policy_version_id)
    dedup_mode = "latest_per_project" if scope == "latest" else "all_scans"

    entries = []
    latest_at = {}
    considered_completed = 0
    after: str | None = None
    examined = 0
    truncated = False
    try:
        while examined < MAX_PORTFOLIO_SCANS_EXAMINED:
            page = registry.list_runs(limit=100, after_scan_id=after)
            if not page.items:
                break
            for stored in page.items:
                examined += 1
                run = stored.run
                if run.status not in {ScanStatus.COMPLETED, ScanStatus.PARTIAL} or run.project.root_digest is None:
                    if examined >= MAX_PORTFOLIO_SCANS_EXAMINED:
                        truncated = True
                        break
                    continue
                considered_completed += 1
                source, searchable = public_source(run)
                pkey, pname = _portfolio_project_key(run, source, searchable)
                if not public_workbench_text(pkey):
                    pkey, pname = "private:" + sha256(pkey.encode()).hexdigest(), "已脱敏项目"
                if project is not None and pkey != project:
                    if examined >= MAX_PORTFOLIO_SCANS_EXAMINED:
                        truncated = True
                        break
                    continue
                if dedup_mode == "latest_per_project":
                    # list_runs paginates by time DESC and scan_id ASC. Keep ties for the
                    # new views so their latest point matches the timeline's final ID.
                    if pkey in latest_at and (not collect_history or latest_at[pkey] != run.created_at):
                        if examined >= MAX_PORTFOLIO_SCANS_EXAMINED:
                            truncated = True
                            break
                        continue
                    latest_at[pkey] = run.created_at
                license_files = _read_root_licenses_strict(run, root_license_reader)
                doc = _project_run_document(
                    run,
                    license_files=license_files,
                    target_license=target_license,
                    policy=policy,
                    waivers=waivers,
                    now=now,
                )
                entry = summarize_project_report(
                    doc, project_key=pkey, project_name=pname, scan_id=run.id,
                    source_type=run.project.source_type.value, source=source, created_at=utc(run.created_at),
                )
                entries.append(snapshot(entry, doc) if collect_history else entry)
                if examined >= MAX_PORTFOLIO_SCANS_EXAMINED:
                    truncated = True
                    break
            if truncated or page.next_after_scan_id is None:
                break
            after = page.next_after_scan_id
    except ScanRegistryError:
        raise workbench_error(503, "portfolio_storage_unavailable", "扫描存储暂不可用，请稍后重试。") from None

    return entries, waivers, now, considered_completed, truncated


def _build_account_portfolio(request, *, root_license_reader, scope, target_license, policy_version_id):
    entries, _, _, considered_completed, truncated = _account_reports(
        request, root_license_reader=root_license_reader, scope=scope,
        target_license=target_license, policy_version_id=policy_version_id,
    )
    portfolio = aggregate_portfolio(entries, dedup_mode="latest_per_project" if scope == "latest" else "all_scans")
    portfolio["summary"]["total_scans_considered"] = considered_completed
    portfolio["summary"]["scans_limit_reached"] = truncated
    return portfolio


def _matches_domain(project: dict, domain: str) -> bool:
    m = project["metrics"]
    if domain == "software":
        return m["component_count"] > 0
    if domain == "ai":
        return m["ai_asset_count"] > 0
    if domain == "source_headers":
        return m["source_header_files"] > 0
    if domain == "containers":
        return m["container_manifest_count"] > 0
    return True


def _bounded_query(params, key, default, maximum):
    value = params.get(key, str(default))
    if not 1 <= len(value) <= 3 or not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= maximum:
        raise workbench_error(422, "invalid_argument", f"请将 {key} 设为 1 至 {maximum} 的整数。")
    return int(value)


def _portfolio_response(payload, *, fmt="json", attachment=False):
    data = render_tasks(payload, fmt)
    media, suffix = {"json": ("application/json", "json"), "csv": ("text/csv", "csv"),
                     "markdown": ("text/markdown", "md")}[fmt]
    return document_response(data, media_type=media + "; charset=utf-8", cache=_CACHE,
                             filename=f"openguard-remediation-tasks.{suffix}" if attachment else None,
                             content_security_policy=_CSP)


def router(root_license_reader=None):
    routes = APIRouter(tags=["Distribution bundle and portfolio governance"])
    bundle_limit = _RequestWindow(_BUNDLE_LIMIT)
    portfolio_limit = _RequestWindow(_READ_LIMIT)
    version = _package_version(Path(__file__).resolve().parents[4])

    @routes.get(DISTRIBUTION_BUNDLE_PATH)
    def scan_distribution_bundle(scan_id: str, request: Request):
        params = account_query(request, {"format", "target_license", "policy_version_id"})
        fmt = params.get("format", "zip")
        if fmt not in _BUNDLE_FORMATS:
            raise workbench_error(400, "invalid_argument", "归档导出格式仅支持 zip 或 preview。")
        policy_version_id = params.get("policy_version_id")
        if policy_version_id is not None and not _POLICY_ID_RE.fullmatch(policy_version_id):
            raise workbench_error(400, "invalid_argument", "策略版本标识格式无效。")
        try:
            normalized_target = normalize_target_license(params.get("target_license"))
        except ValueError:
            raise workbench_error(400, "invalid_target_license", "目标许可证不受支持。") from None

        bundle_limit.check()
        scans = request.app.state.scan_api_service
        try:
            stored = scans._get_stored_run(scan_id)
        except ApiError:
            raise
        run = stored.run
        if run.status in {ScanStatus.QUEUED, ScanStatus.RUNNING}:
            raise workbench_error(409, "not_ready", "扫描尚未完成，暂无法生成合规分发归档包。")
        if run.status not in {ScanStatus.COMPLETED, ScanStatus.PARTIAL}:
            raise workbench_error(409, "not_comparable", "当前扫描状态不支持导出合规分发归档包。")
        if not _FILENAME_ID.fullmatch(run.id) or run.project.root_digest is None:
            raise workbench_error(503, "bundle_export_invalid", "已保存扫描缺少完整摘要，无法生成归档包。")

        policy, waivers, now = _policy_inputs(getattr(request.app.state, "policy_service", None), policy_version_id)
        license_files = _read_root_licenses_strict(run, root_license_reader)
        document = _project_run_document(
            run,
            license_files=license_files,
            target_license=normalized_target,
            policy=policy,
            waivers=waivers,
            now=now,
        )
        mode = "single-root" if is_single_root(run) else "monorepo" if uses_scoped_projection(run) else "not-recorded"

        if fmt == "preview":
            return build_distribution_bundle_preview(
                run,
                document,
                tool_version=version,
                scan_mode=mode,
                license_files=license_files,
            )

        try:
            archive_bytes, manifest = build_distribution_bundle_zip(
                run,
                document,
                tool_version=version,
                scan_mode=mode,
                license_files=license_files,
            )
        except SbomExportError as exc:
            if exc.code == LIMIT_ERROR:
                raise workbench_error(413, LIMIT_ERROR, "当前扫描规模超出无损 SBOM 归档导出上限。") from None
            raise workbench_error(503, "bundle_export_invalid", "合规分发归档包生成失败，请稍后重试。") from None

        digest = sha256(archive_bytes).digest()
        return Response(
            content=archive_bytes,
            media_type="application/zip",
            headers={
                "Cache-Control": _CACHE,
                "Content-Disposition": f'attachment; filename="openguard-bundle-{run.id}.zip"',
                "Content-Digest": f"sha-256=:{b64encode(digest).decode('ascii')}:",
                "ETag": f'"sha256:{digest.hex()}"',
                "X-OpenGuard-Release-Readiness": manifest["release_readiness"],
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": _CSP,
            },
        )

    @routes.get(PORTFOLIO_OVERVIEW_PATH)
    def portfolio_overview(request: Request):
        params = account_query(
            request,
            {"scope", "risk_tier", "domain", "q", "limit", "offset", "target_license", "policy_version_id"},
        )
        scope = params.get("scope", "latest")
        risk_tier = params.get("risk_tier")
        domain = params.get("domain")
        q = params.get("q", "").strip()
        policy_version_id = params.get("policy_version_id")
        limit, offset = _query_page(params, default_limit=50, max_limit=200)

        if scope not in _SCOPES:
            raise workbench_error(400, "invalid_argument", "聚合范围仅支持 latest 或 all。")
        if risk_tier is not None and risk_tier not in _RISK_TIERS:
            raise workbench_error(400, "invalid_argument", "风险等级筛选参数无效。")
        if domain is not None and domain not in _DOMAINS:
            raise workbench_error(400, "invalid_argument", "合规域筛选参数无效。")
        if len(q) > 200 or (q and public_workbench_text(q) is None):
            raise workbench_error(400, "invalid_argument", "请核对搜索关键词。")
        if policy_version_id is not None and not _POLICY_ID_RE.fullmatch(policy_version_id):
            raise workbench_error(400, "invalid_argument", "策略版本标识格式无效。")
        try:
            normalized_target = normalize_target_license(params.get("target_license"))
        except ValueError:
            raise workbench_error(400, "invalid_target_license", "目标许可证不受支持。") from None

        portfolio_limit.check()
        portfolio = _build_account_portfolio(
            request,
            root_license_reader=root_license_reader,
            scope=scope,
            target_license=normalized_target,
            policy_version_id=policy_version_id,
        )
        search = q.casefold()
        matched = []
        for row in portfolio["projects"]:
            if risk_tier is not None and row["risk_tier"] != risk_tier:
                continue
            if domain is not None and not _matches_domain(row, domain):
                continue
            if search:
                haystack = [
                    row["project_name"],
                    row["project_key"],
                    row.get("source") or "",
                    row.get("target_license") or "",
                    *(row.get("blocking_reasons") or ()),
                ]
                if not any(search in text.casefold() for text in haystack):
                    continue
            matched.append(row)

        return portfolio | {
            "projects": matched[offset:offset + limit],
            "limit": limit,
            "offset": offset,
            "filtered_total": len(matched),
        }

    @routes.get(PORTFOLIO_EXPORT_PATH, response_class=Response)
    def portfolio_export(request: Request):
        params = account_query(request, {"format", "scope", "target_license", "policy_version_id", "download"})
        fmt = params.get("format", "json")
        scope = params.get("scope", "latest")
        attachment = query_download(params)
        policy_version_id = params.get("policy_version_id")

        if fmt not in _EXPORT_FORMATS:
            raise workbench_error(400, "invalid_argument", "组合导出格式仅支持 json 或 markdown。")
        if scope not in _SCOPES:
            raise workbench_error(400, "invalid_argument", "聚合范围仅支持 latest 或 all。")
        if policy_version_id is not None and not _POLICY_ID_RE.fullmatch(policy_version_id):
            raise workbench_error(400, "invalid_argument", "策略版本标识格式无效。")
        try:
            normalized_target = normalize_target_license(params.get("target_license"))
        except ValueError:
            raise workbench_error(400, "invalid_target_license", "目标许可证不受支持。") from None

        portfolio_limit.check()
        portfolio = _build_account_portfolio(
            request,
            root_license_reader=root_license_reader,
            scope=scope,
            target_license=normalized_target,
            policy_version_id=policy_version_id,
        )
        if fmt == "markdown":
            data = render_portfolio_markdown(portfolio).encode("utf-8")
            media = "text/markdown; charset=utf-8"
            fname = "openguard-portfolio-overview.md"
        else:
            data = (json.dumps(portfolio, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
            media = "application/json; charset=utf-8"
            fname = "openguard-portfolio-overview.json"
        return document_response(
            data,
            media_type=media,
            cache=_CACHE,
            filename=fname if attachment else None,
            content_security_policy=_CSP,
        )

    def history(request, *, all_scans=False, project=None):
        portfolio_limit.check()
        return _account_reports(
            request, root_license_reader=root_license_reader, scope="all" if all_scans else "latest",
            target_license=None, policy_version_id=None, collect_history=True, project=project,
        )

    @routes.get(PORTFOLIO_TRENDS_PATH, response_class=Response)
    def portfolio_trends(request: Request):
        params = account_query(request, {"project", "limit_points"})
        limit = _bounded_query(params, "limit_points", 50, 500)
        key = params.get("project")
        if key is not None and (len(key) > 512 or public_workbench_text(key) is None):
            raise workbench_error(422, "invalid_argument", "请选择有效的项目。")
        entries, _, _, _, truncated = history(request, all_scans=True, project=key)
        payload = trends(entries, project=key, limit_points=limit)
        return _portfolio_response(payload | {"scans_limit_reached": truncated})

    @routes.get(PORTFOLIO_WAIVERS_PATH, response_class=Response)
    def portfolio_waivers(request: Request):
        params = account_query(request, {"within_days"})
        days = _bounded_query(params, "within_days", 30, 365)
        entries, waivers, now, _, truncated = history(request)
        payload = waiver_radar(entries, waivers, within_days=days, now=now)
        return _portfolio_response(payload | {"scans_limit_reached": truncated})

    @routes.get(PORTFOLIO_TASKS_PATH, response_class=Response)
    def portfolio_tasks(request: Request):
        params = account_query(request, {"format", "severity", "include_expiring_waivers", "within_days",
                                         "domain", "priority", "download"})
        days = _bounded_query(params, "within_days", 30, 365)
        fmt = params.get("format", "json")
        include = params.get("include_expiring_waivers", "true")
        severity = params.get("severity", "all")
        domain, priority = params.get("domain"), params.get("priority")
        if (fmt not in {"json", "markdown", "csv"} or include not in {"true", "false"}
                or severity not in {"all", "blocked", "review"}
                or (domain is not None and domain not in _DOMAINS | {"waivers"})
                or (priority is not None and priority not in PRIORITIES)):
            raise workbench_error(422, "invalid_argument", "请核对清单格式、优先级和合规域。")
        download = query_download(params)
        entries, waivers, now, _, truncated = history(request)
        radar = waiver_radar(entries, waivers, within_days=days, now=now) if include == "true" else None
        payload = remediation_tasks(entries, radar, severity=severity, domain=domain, priority=priority)
        payload["scans_limit_reached"] = truncated
        return _portfolio_response(payload, fmt=fmt, attachment=download or fmt != "json")

    return routes
