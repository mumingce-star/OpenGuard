"""Shared credential checks for user-visible scan reports."""

import re
from urllib.parse import unquote

_TOKEN = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|(?:AKIA|ASIA)[A-Z0-9]{16})\b")
_ASSIGNMENT = re.compile(r"(?i)(?:(?:api[_-]?key|secret|token|password)\s*[=:]|bearer\s+\S+)")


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
