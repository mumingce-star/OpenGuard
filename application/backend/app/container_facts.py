"""Bounded container manifest observations held in the existing ScanRun evidence ledger."""

from __future__ import annotations

from datetime import datetime
import json
from uuid import NAMESPACE_URL, uuid5

from app.domain.models import Evidence, ProducerRef
from app.scan_report_safety import public_workbench_text

PRODUCER = ProducerRef(type="parser", name="openguard.container-manifest-local", version="1")
FACT_VERSION = "openguard-container-fact/1"
MAX_EXCERPT_CHARS = 1000
_VALID_KINDS = frozenset({"manifest", "stage_image", "run_package", "compose_service", "coverage_gap"})


def _compact(data: dict) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def make_container_fact(
    path: str,
    sha256: str,
    observed_at: datetime,
    *,
    kind: str,
    payload: dict,
    lines: tuple[int, int] | None = None,
) -> Evidence | None:
    if kind not in _VALID_KINDS or public_workbench_text(path) is None or len(path) > 2048:
        return None
    record = {"schema_version": FACT_VERSION, "kind": kind, **payload}
    excerpt = _compact(record)
    if len(excerpt) > MAX_EXCERPT_CHARS:
        return None
    identity = _compact({"p": path, "h": sha256, "l": list(lines) if lines else None, "r": excerpt})
    return Evidence(
        id="evd_" + str(uuid5(NAMESPACE_URL, identity)),
        kind="manifest_field",
        locator=path,
        excerpt=excerpt,
        start_line=lines[0] if lines else None,
        end_line=lines[1] if lines else None,
        content_hash={"algorithm": "sha256", "value": sha256},
        detected_by="manifest_parser",
        producer=PRODUCER,
        observed_at=observed_at,
        verification_status="verified",
    )


def read_container_fact(evidence: Evidence) -> dict | None:
    if (
        evidence.producer != PRODUCER
        or evidence.kind != "manifest_field"
        or evidence.verification_status != "verified"
        or evidence.content_hash is None
        or not evidence.excerpt
        or public_workbench_text(evidence.locator) is None
    ):
        return None
    try:
        data = json.loads(evidence.excerpt)
    except ValueError:
        return None
    if (
        not isinstance(data, dict)
        or data.get("schema_version") != FACT_VERSION
        or data.get("kind") not in _VALID_KINDS
    ):
        return None
    return data
