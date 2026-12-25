"""Wire properties shared by bounded CycloneDX 1.5 and SPDX 2.3 container BOM paths."""

from __future__ import annotations

import json
import re

from app.ai_bom import SPDX_PURPOSES
from app.scan_report_safety import public_workbench_text

MANIFEST = "openguard:container:manifest"
STAGE = "openguard:container:stage_or_service"
IMAGE_REF = "openguard:container:image_ref"
PINNED = "openguard:container:pinned"
BASE_FAMILY = "openguard:container:base_family"
EVIDENCE = "openguard:container:evidence"

_KEYS = frozenset({MANIFEST, STAGE, IMAGE_REF, PINNED, BASE_FAMILY, EVIDENCE})
_SHA = re.compile(r"[a-f0-9]{64}")
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,200}")


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate_container_bom_property")
    return values


def _safe(value, limit=350):
    return isinstance(value, str) and 0 < len(value) <= limit and public_workbench_text(value) is not None


def _locator(value):
    return (
        _safe(value, 1024)
        and ":" not in value
        and "\\" not in value
        and all(part not in ("", ".", "..") for part in value.split("/"))
    )


def _identifier(value):
    return type(value) is str and _ID.fullmatch(value) is not None


def validate_container_properties(props: dict) -> tuple[tuple[str, str], ...]:
    if not props:
        return ()
    if set(props) - _KEYS or not all(type(v) is str and len(v.encode("utf-8")) <= 65536 for v in props.values()):
        raise ValueError("invalid_container_bom_property")
    required = {MANIFEST, STAGE, IMAGE_REF, PINNED, BASE_FAMILY}
    if not required <= set(props):
        raise ValueError("invalid_container_bom_property")
    if not _locator(props[MANIFEST]) or not _safe(props[STAGE], 160) or not _safe(props[IMAGE_REF], 240):
        raise ValueError("invalid_container_bom_property")
    if props[PINNED] not in {"true", "false"} or not _safe(props[BASE_FAMILY], 100):
        raise ValueError("invalid_container_bom_property")
    if EVIDENCE in props:
        try:
            parsed = json.loads(props[EVIDENCE], object_pairs_hook=_unique)
        except (ValueError, RecursionError):
            raise ValueError("invalid_container_bom_evidence") from None
        if not isinstance(parsed, list) or len(parsed) > 128 or any(type(r) is not dict for r in parsed):
            raise ValueError("invalid_container_bom_evidence")
        for row in parsed:
            if (
                set(row) != {"id", "locator", "sha256"}
                or not _identifier(row["id"])
                or not _locator(row["locator"])
                or (row["sha256"] is not None and (type(row["sha256"]) is not str or not _SHA.fullmatch(row["sha256"])))
            ):
                raise ValueError("invalid_container_bom_evidence")
    return tuple(sorted(props.items()))


def cdx_container_properties(item: dict) -> tuple[tuple[str, str], ...]:
    is_container = item.get("type") == "container"
    rows = item.get("properties", [])
    if not isinstance(rows, list):
        if is_container:
            raise ValueError("invalid_container_bom_property")
        return ()
    pairs = [
        (row["name"], row.get("value"))
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("name"), str) and row["name"].startswith("openguard:container:")
    ]
    if not pairs:
        return ()
    if not is_container:
        raise ValueError("invalid_container_bom_type")
    return validate_container_properties(_unique(pairs))


def spdx_container_properties(item: dict) -> tuple[tuple[str, str], ...]:
    if "primaryPackagePurpose" in item:
        purpose = item["primaryPackagePurpose"]
        if type(purpose) is not str or purpose not in SPDX_PURPOSES | {"OPERATING-SYSTEM"}:
            raise ValueError("invalid_spdx_package_purpose")
    comment = item.get("comment")
    if not isinstance(comment, str) or "openguard:container:" not in comment:
        return ()
    if item.get("primaryPackagePurpose") != "CONTAINER":
        raise ValueError("invalid_spdx_container_package_purpose")
    try:
        data = json.loads(comment, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise ValueError("invalid_container_bom_property") from None
    if not isinstance(data, dict):
        raise ValueError("invalid_container_bom_property")
    return validate_container_properties({k: v for k, v in data.items() if k.startswith("openguard:container:")})
