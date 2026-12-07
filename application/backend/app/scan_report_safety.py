"""Shared credential checks for user-visible scan reports."""

import re
import os
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote

from app.domain.models import _contains_absolute_path_fragment

_TOKEN = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|(?:AKIA|ASIA)[A-Z0-9]{16})\b")
_ASSIGNMENT = re.compile(r"(?i)(?:(?:api[_-]?key|secret|token|password)\s*[=:]|bearer\s+\S+)")
_EMAIL = re.compile(r"(?i)[\w.+%-]+@[\w-]+(?:\.[\w-]+)+")


@lru_cache(maxsize=1)
def _local_account_name() -> re.Pattern | None:
    # Obtain the account from the OS instead of trusting per-request text or HOME.
    try:
        import pwd

        account = pwd.getpwuid(os.getuid())
        home = Path(account.pw_dir)
        if home.parent.name in {"Users", "home"} and not account.pw_name.startswith("_"):
            return re.compile(rf"(?<![\w-]){re.escape(account.pw_name)}(?![\w-])", re.IGNORECASE)
    except (ImportError, KeyError, OSError):
        pass
    return None


def contains_private_text(value: str) -> bool:
    """Check free-form values in newly exposed workbench projections."""
    if contains_credentials(value):
        return True
    username = _local_account_name()
    for _ in range(5):
        if (_contains_absolute_path_fragment(value) or value.startswith("~/")
                or _EMAIL.search(value) or (username and username.search(value))):
            return True
        decoded = unquote(value)
        if decoded == value:
            return False
        value = decoded
    return True


def public_workbench_text(value: str | None, fallback: str | None = None) -> str | None:
    if not value or not value.isprintable() or contains_private_text(value):
        return fallback
    return value


def redact_workbench_values(value):
    if isinstance(value, str):
        return "[redacted]" if contains_private_text(value) else value
    if isinstance(value, dict):
        return {key: redact_workbench_values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_workbench_values(item) for item in value]
    return value


def contains_credentials(value: str) -> bool:
    for _ in range(5):
        if _TOKEN.search(value) or _ASSIGNMENT.search(value):
            return True
        decoded = unquote(value)
        if decoded == value:
            return False
        value = decoded
    return True


def redact_report_credentials(value):
    if isinstance(value, str) and contains_credentials(value):
        return "[redacted]"
    if isinstance(value, dict):
        return {key: redact_report_credentials(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_report_credentials(item) for item in value]
    return value
