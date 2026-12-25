"""Account-isolated source header compliance, container compliance, and container rules catalog APIs."""

from __future__ import annotations

from collections import deque
from threading import Lock
from time import monotonic

from fastapi import APIRouter, Request

from app.api.workbench import account_query, workbench_error
from app.container_compliance import build_container_compliance
from app.container_rules import ContainerRulesUnavailable, container_rule_directory
from app.domain.models import ComponentType
from app.licenses.compatibility import build_root_license_checks, normalize_target_license
from app.p1.notice_source_store import NoticeSourceStoreError
from app.scan_report_safety import public_workbench_text
from app.scanners.monorepo_discovery import scoped_root_paths
from app.source_header_compliance import build_source_headers_report

SOURCE_HEADERS_PATH = "/api/v1/scans/{scan_id}/source-headers"
CONTAINER_COMPLIANCE_PATH = "/api/v1/scans/{scan_id}/container-compliance"
CONTAINER_RULES_PATH = "/api/v1/rules/container-compliance"

_READ_LIMIT = 120
_WINDOW_SECONDS = 60
_HEADER_STATUSES = frozenset({"ok", "conflict", "root_conflict", "unknown", "missing"})
_MANIFEST_TYPES = frozenset({"dockerfile", "compose"})
_RISK_LEVELS = frozenset({"high", "medium", "low", "review_required"})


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


def _query_page_200(params, *, default_limit: int = 50, max_limit: int = 200) -> tuple[int, int]:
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


def _root_checks(run, root_license_reader):
    if root_license_reader is None:
        return []
    try:
        files = root_license_reader(run)
    except NoticeSourceStoreError:
        return []
    if not files:
        return []
    roots = [c for c in run.components if c.component_type is ComponentType.APPLICATION]
    checks, _ = build_root_license_checks(
        files, roots, {x.id: x for x in run.licenses}, manifest_paths=scoped_root_paths(run),
    )
    return checks


def router(root_license_reader=None):
    routes = APIRouter(tags=["Source headers and container compliance"])
    headers_limit = _RequestWindow(_READ_LIMIT)
    container_limit = _RequestWindow(_READ_LIMIT)
    catalog_limit = _RequestWindow(_READ_LIMIT)

    @routes.get(SOURCE_HEADERS_PATH)
    def scan_source_headers(scan_id: str, request: Request):
        params = account_query(request, {"status", "extension", "q", "limit", "offset", "target_license"})
        limit, offset = _query_page_200(params, default_limit=50, max_limit=200)
        status_filter = params.get("status")
        ext_filter = params.get("extension")
        q = params.get("q", "").strip()
        target_param = params.get("target_license")

        if status_filter is not None and status_filter not in _HEADER_STATUSES:
            raise workbench_error(400, "invalid_argument", "请核对源码头状态筛选条件。")
        if ext_filter is not None:
            norm_ext = ext_filter.strip().casefold()
            if not norm_ext or len(norm_ext) > 16 or public_workbench_text(norm_ext) is None:
                raise workbench_error(400, "invalid_argument", "请核对文件扩展名筛选条件。")
            if not norm_ext.startswith("."):
                norm_ext = "." + norm_ext
        else:
            norm_ext = None
        if len(q) > 200 or (q and public_workbench_text(q) is None):
            raise workbench_error(400, "invalid_argument", "请核对搜索关键词。")
        try:
            normalized_target = normalize_target_license(target_param)
        except ValueError:
            raise workbench_error(400, "invalid_target_license", "目标许可证不受支持。") from None

        headers_limit.check()
        run = request.app.state.scan_api_service._ready_run(scan_id)
        checks = _root_checks(run, root_license_reader)
        report = build_source_headers_report(run, target_license=normalized_target, root_license_checks=checks)

        search = q.casefold()
        matched = []
        for row in report["files"]:
            if status_filter is not None and row["status"] != status_filter:
                continue
            if norm_ext is not None and row["extension"] != norm_ext:
                continue
            if search:
                haystack = [
                    row["locator"],
                    row["resolved_license"] or "",
                    *(d["raw_value"] for d in row["spdx_declarations"]),
                    *(c["text"] for c in row["copyright_notices"]),
                ]
                if not any(search in text.casefold() for text in haystack):
                    continue
            matched.append(row)

        page = matched[offset:offset + limit]
        visible_locators = {row["locator"] for row in page}
        visible_findings = [
            f for f in report["findings"]
            if (not status_filter and not norm_ext and not search) or f["locator"] in visible_locators
        ]
        return report | {
            "files": page,
            "findings": visible_findings,
            "limit": limit,
            "offset": offset,
            "filtered_total": len(matched),
        }

    @routes.get(CONTAINER_COMPLIANCE_PATH)
    def scan_container_compliance(scan_id: str, request: Request):
        params = account_query(request, {"manifest_type", "risk_level", "q", "limit", "offset"})
        limit, offset = _query_page_200(params, default_limit=50, max_limit=200)
        manifest_type = params.get("manifest_type")
        risk_level = params.get("risk_level")
        q = params.get("q", "").strip()

        if manifest_type is not None and manifest_type not in _MANIFEST_TYPES:
            raise workbench_error(400, "invalid_argument", "请核对容器清单类型筛选条件。")
        if risk_level is not None and risk_level not in _RISK_LEVELS:
            raise workbench_error(400, "invalid_argument", "请核对容器风险等级筛选条件。")
        if len(q) > 200 or (q and public_workbench_text(q) is None):
            raise workbench_error(400, "invalid_argument", "请核对搜索关键词。")

        container_limit.check()
        run = request.app.state.scan_api_service._ready_run(scan_id)
        try:
            report = build_container_compliance(run)
        except ContainerRulesUnavailable:
            raise workbench_error(503, "container_rules_unavailable", "容器合规规则目录暂时无法读取。请稍后再试。") from None

        search = q.casefold()
        matched_images = []
        for row in report["images"]:
            if manifest_type is not None and row["manifest_type"] != manifest_type:
                continue
            if risk_level is not None and row["risk_level"] != risk_level:
                continue
            if search:
                haystack = [
                    row["manifest_path"],
                    row["stage_or_service"],
                    row["raw_ref"],
                    row["image_name"] or "",
                    row["base_family"] or "",
                    row["base_os_family"] or "",
                ]
                if not any(search in text.casefold() for text in haystack):
                    continue
            matched_images.append(row)

        matched_manifests = [
            m for m in report["manifests"]
            if (manifest_type is None or m["manifest_type"] == manifest_type)
            and (not search or search in m["path"].casefold() or any(
                img["manifest_path"] == m["path"] for img in matched_images
            ))
        ]
        page_images = matched_images[offset:offset + limit]
        visible_paths = {m["path"] for m in matched_manifests}
        visible_image_ids = {img["image_id"] for img in page_images}
        visible_findings = [
            f for f in report["findings"]
            if (manifest_type is None or f["manifest_type"] == manifest_type)
            and (
                (not risk_level and not search)
                or (f["image_id"] is not None and f["image_id"] in visible_image_ids)
                or (f["image_id"] is None and f["manifest_path"] in visible_paths)
            )
        ]

        return report | {
            "manifests": matched_manifests,
            "images": page_images,
            "findings": visible_findings,
            "limit": limit,
            "offset": offset,
            "filtered_total": len(matched_images),
        }

    @routes.get(CONTAINER_RULES_PATH)
    def container_rules_catalog(request: Request):
        account_query(request, set())
        catalog_limit.check()
        try:
            return container_rule_directory()
        except ContainerRulesUnavailable:
            raise workbench_error(503, "container_rules_unavailable", "容器合规规则目录暂时无法读取。请稍后再试。") from None

    return routes
