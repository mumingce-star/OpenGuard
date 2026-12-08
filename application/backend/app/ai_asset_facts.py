"""Local metadata observations held in the existing ScanRun evidence ledger."""

import json
from datetime import datetime
from uuid import NAMESPACE_URL, uuid5

from app.domain.models import Evidence, ProducerRef
from app.scan_report_safety import public_workbench_text


PRODUCER = ProducerRef(type="parser", name="openguard.ai-asset-local", version="1")
BOM_PRODUCER = ProducerRef(type="parser", name="openguard.ai-asset-bom-observation", version="1")
FACT_VERSION = "openguard-ai-asset-fact/1"


def make_fact(path: str, sha256: str, observed_at: datetime, *, source_format: str, field: str,
              value: str | int | bool, pointer: str | None = None,
              lines: tuple[int, int] | None = None, byte_range: tuple[int, int] | None = None) -> Evidence | None:
    if (public_workbench_text(path) is None or len(path) > 2048
            or (isinstance(value, str) and (len(value) > 350 or public_workbench_text(value) is None))
            or (pointer is not None and (len(pointer) > 180 or public_workbench_text(pointer) is None))):
        return None
    fact = {"schema_version": FACT_VERSION, "source_format": source_format, "field": field, "value": value}
    if pointer is not None:
        fact["pointer"] = pointer
    if byte_range is not None:
        fact["byte_range"] = list(byte_range)
    payload = json.dumps(fact, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if len(payload) > 1000:
        return None
    identity = json.dumps([path, sha256, lines, fact], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return Evidence(
        id="evd_" + str(uuid5(NAMESPACE_URL, identity)), kind="manifest_field", locator=path,
        excerpt=payload, start_line=lines[0] if lines else None, end_line=lines[1] if lines else None,
        content_hash={"algorithm": "sha256", "value": sha256}, detected_by="manifest_parser",
        producer=PRODUCER, observed_at=observed_at, verification_status="verified",
    )


def read_fact(evidence: Evidence) -> dict | None:
    if (evidence.producer != PRODUCER or evidence.kind != "manifest_field"
            or evidence.verification_status != "verified" or evidence.content_hash is None
            or public_workbench_text(evidence.locator) is None or not evidence.excerpt):
        return None
    try:
        data = json.loads(evidence.excerpt)
    except ValueError:
        return None
    if (not isinstance(data, dict) or data.get("schema_version") != FACT_VERSION
            or set(data) - {"schema_version", "source_format", "field", "value", "pointer", "byte_range"}
            or type(data.get("source_format")) is not str or type(data.get("field")) is not str
            or type(data.get("value")) not in (str, int, bool)):
        return None
    pointer = data.get("pointer")
    span = data.get("byte_range")
    if (isinstance(data["value"], str) and (len(data["value"]) > 350 or public_workbench_text(data["value"]) is None)
            or (pointer is not None and (type(pointer) is not str or len(pointer) > 180 or public_workbench_text(pointer) is None))
            or (span is not None and (type(span) is not list or len(span) != 2
                                      or any(type(n) is not int for n in span) or not 0 <= span[0] < span[1] <= 262_144))):
        return None
    return data
