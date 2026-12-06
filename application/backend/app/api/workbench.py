"""Shared request boundaries for account-local workbench endpoints."""

from base64 import b64encode
from hashlib import sha256

from fastapi import Request, Response

from app.api.service import ApiError
from app.local_accounts import ACCOUNT_ID


def workbench_error(status: int, code: str, message: str) -> ApiError:
    return ApiError(status_code=status, code=code, reason=code, message=message)


def account_query(request: Request, allowed: set[str]):
    account = getattr(request.state, "local_account_id", None)
    if not isinstance(account, str) or not ACCOUNT_ID.fullmatch(account):
        raise workbench_error(401, "auth_login_required", "Sign in to access the workbench.")
    params = request.query_params
    if set(params) - allowed or len(params.multi_items()) != len(params):
        raise workbench_error(400, "invalid_argument", "Invalid query parameters.")
    return params


def query_page(params, *, default_limit: int) -> tuple[int, int]:
    try:
        parts = (params.get("limit", str(default_limit)), params.get("offset", "0"))
        if any(not part.isascii() or not part.isdecimal() for part in parts):
            raise ValueError
        limit, offset = map(int, parts)
        if not 1 <= limit <= 100:
            raise ValueError
    except ValueError:
        raise workbench_error(400, "invalid_argument", "Invalid pagination parameters.") from None
    return limit, offset


def query_download(params) -> bool:
    value = params.get("download", "false")
    if value not in {"true", "false"}:
        raise workbench_error(400, "invalid_argument", "Use true or false for download.")
    return value == "true"


def document_response(data: bytes, *, media_type: str, cache: str, filename: str | None = None,
                      content_security_policy: str | None = None) -> Response:
    digest = sha256(data).digest()
    headers = {
        "Cache-Control": cache,
        "Content-Digest": f"sha-256=:{b64encode(digest).decode('ascii')}:",
        "ETag": f'"sha256:{digest.hex()}"',
        "X-Content-Type-Options": "nosniff",
    }
    if filename is not None:
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    if content_security_policy is not None:
        headers["Content-Security-Policy"] = content_security_policy
    return Response(data, media_type=media_type, headers=headers)
