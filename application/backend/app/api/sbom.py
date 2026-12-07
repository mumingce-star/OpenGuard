"""Authenticated, account-local downloads of completed scan facts."""

from base64 import b64encode
from hashlib import sha256
from pathlib import Path
import re
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from app.api.service import ApiError
from app.domain.models import ScanStatus
from app.headless_scan_sarif import _package_version
from app.local_accounts import ACCOUNT_ID
from app.sbom_export import LIMIT_ERROR, SbomExportError, SbomFormat, export_sbom
from app.scanners.monorepo_discovery import uses_scoped_projection
from app.scan_mode import is_single_root

PATH = "/scans/{scan_id}/sbom"
API_PATH = "/api/v1" + PATH
_MEDIA = {"cyclonedx": ("application/vnd.cyclonedx+json", "cdx"), "spdx": ("application/spdx+json", "spdx")}
_FILENAME_ID = re.compile(r"scn_[A-Za-z0-9-]{1,100}")


def _error(status, code, message):
    return ApiError(status_code=status, code=code, message=message, reason=code)


def _authorize(request: Request):
    account = getattr(request.state, "local_account_id", None)
    if not isinstance(account, str) or not ACCOUNT_ID.fullmatch(account):
        raise _error(401, "auth_login_required", "Sign in to download a scan SBOM.")
    params = request.query_params
    if set(params) - {"format"} or len(params.multi_items()) != len(params):
        raise _error(400, "invalid_argument", "Invalid SBOM query parameters.")


def router():
    routes = APIRouter(prefix="/api/v1", tags=["Scan SBOM"])
    version = _package_version(Path(__file__).resolve().parents[4])

    @routes.get(PATH, response_class=Response, dependencies=[Depends(_authorize)])
    def download(scan_id: str, request: Request, format: Annotated[SbomFormat, Query()]) -> Response:
        run = request.app.state.scan_api_service._get_stored_run(scan_id).run
        if run.status in {ScanStatus.QUEUED, ScanStatus.RUNNING}:
            raise _error(409, "not_ready", "Scan results are not ready.")
        if run.status not in {ScanStatus.COMPLETED, ScanStatus.PARTIAL}:
            raise _error(409, "not_comparable", "This scan cannot be exported.")
        if not _FILENAME_ID.fullmatch(run.id):
            raise _error(503, "sbom_export_invalid", "The saved scan cannot be exported.")
        try:
            mode = "single-root" if is_single_root(run) else "monorepo" if uses_scoped_projection(run) else "not-recorded"
            data = export_sbom(run, format, tool_version=version,
                               scan_mode=mode)
        except SbomExportError as exc:
            if exc.code == LIMIT_ERROR:
                raise _error(413, LIMIT_ERROR, "This scan exceeds the lossless SBOM export limits.") from None
            raise _error(503, "sbom_export_invalid", "The saved scan cannot be exported as a valid SBOM.") from None
        digest = sha256(data).digest()
        media, suffix = _MEDIA[format]
        return Response(content=data, media_type=f"{media}; charset=utf-8", headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f'attachment; filename="openguard-{run.id}.{suffix}.json"',
            "Content-Digest": f"sha-256=:{b64encode(digest).decode('ascii')}:",
            "ETag": f'"sha256:{digest.hex()}"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox allow-downloads; default-src 'none'; base-uri 'none'; form-action 'none'",
        })

    return routes
