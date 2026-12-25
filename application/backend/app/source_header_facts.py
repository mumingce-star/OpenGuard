"""Bounded source-header observations stored in the existing ScanRun evidence ledger."""

from __future__ import annotations

from datetime import datetime
import json
from uuid import NAMESPACE_URL, uuid5

from app.domain.models import Evidence, ProducerRef
from app.scan_report_safety import public_workbench_text

PRODUCER = ProducerRef(type="parser", name="openguard.source-header-local", version="1")
FACT_VERSION = "openguard-source-header-fact/1"
MAX_EXCERPT_CHARS = 1000
_SUMMARY_LOCATOR = "source-headers/summary"
_MISSING_PREFIX = "source-headers/missing-batch/"


def _compact(data: dict) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def make_header_fact(
    path: str,
    sha256: str,
    observed_at: datetime,
    *,
    extension: str,
    spdx_declarations: list[dict],
    copyright_notices: list[dict],
) -> list[Evidence]:
    """Encode per-file SPDX and copyright observations into <=1000-char P0 Evidence rows."""
    if public_workbench_text(path) is None or len(path) > 2048:
        return []
    spdx_rows = [
        [int(row["line"]), str(row["raw"])[:180], row["canonical"], bool(row["supported"])]
        for row in spdx_declarations
        if isinstance(row.get("line"), int) and row["line"] >= 1
        and isinstance(row.get("raw"), str) and public_workbench_text(row["raw"][:180]) is not None
    ]
    copy_rows = [
        [int(row["line"]), str(row["text"])[:180]]
        for row in copyright_notices
        if isinstance(row.get("line"), int) and row["line"] >= 1
        and isinstance(row.get("text"), str) and public_workbench_text(row["text"][:180]) is not None
    ]
    if not spdx_rows and not copy_rows:
        return []

    lines = [r[0] for r in spdx_rows] + [r[0] for r in copy_rows]
    start_line, end_line = min(lines), max(lines)
    base = {"schema_version": FACT_VERSION, "kind": "header", "ext": extension}

    # Try single compact record first; split into chunks only if needed.
    single = _compact({**base, "spdx": spdx_rows, "copyrights": copy_rows})
    if len(single) <= MAX_EXCERPT_CHARS:
        identity = _compact({"p": path, "h": sha256, "s": start_line, "e": end_line, "d": single})
        return [
            Evidence(
                id="evd_" + str(uuid5(NAMESPACE_URL, identity)),
                kind="file",
                locator=path,
                excerpt=single,
                start_line=start_line,
                end_line=end_line,
                content_hash={"algorithm": "sha256", "value": sha256},
                detected_by="static_pattern",
                producer=PRODUCER,
                observed_at=observed_at,
                verification_status="verified",
            )
        ]

    # Split declarations across bounded chunks so every row stays <=1000 chars.
    records: list[Evidence] = []
    chunk_spdx: list = []
    chunk_copy: list = []

    def flush(part_index: int) -> None:
        if not chunk_spdx and not chunk_copy:
            return
        chunk_lines = [r[0] for r in chunk_spdx] + [r[0] for r in chunk_copy]
        payload = _compact({**base, "part": part_index, "spdx": chunk_spdx, "copyrights": chunk_copy})
        identity = _compact({"p": path, "h": sha256, "part": part_index, "d": payload})
        records.append(
            Evidence(
                id="evd_" + str(uuid5(NAMESPACE_URL, identity)),
                kind="file",
                locator=path,
                excerpt=payload,
                start_line=min(chunk_lines),
                end_line=max(chunk_lines),
                content_hash={"algorithm": "sha256", "value": sha256},
                detected_by="static_pattern",
                producer=PRODUCER,
                observed_at=observed_at,
                verification_status="verified",
            )
        )
        chunk_spdx.clear()
        chunk_copy.clear()

    part = 0
    for item in spdx_rows:
        candidate = _compact({**base, "part": part, "spdx": [*chunk_spdx, item], "copyrights": chunk_copy})
        if len(candidate) > MAX_EXCERPT_CHARS and (chunk_spdx or chunk_copy):
            flush(part)
            part += 1
            candidate = _compact({**base, "part": part, "spdx": [item], "copyrights": []})
        if len(candidate) <= MAX_EXCERPT_CHARS:
            chunk_spdx.append(item)
    for item in copy_rows:
        candidate = _compact({**base, "part": part, "spdx": chunk_spdx, "copyrights": [*chunk_copy, item]})
        if len(candidate) > MAX_EXCERPT_CHARS and (chunk_spdx or chunk_copy):
            flush(part)
            part += 1
            candidate = _compact({**base, "part": part, "spdx": [], "copyrights": [item]})
        if len(candidate) <= MAX_EXCERPT_CHARS:
            chunk_copy.append(item)
    flush(part)
    return records


def make_missing_batch_facts(
    missing_items: list[tuple[str, str]],
    observed_at: datetime,
) -> list[Evidence]:
    """Pack source files without SPDX/copyright headers into compact <=1000-char batches."""
    records: list[Evidence] = []
    batch: list[list[str]] = []
    batch_index = 0

    def flush() -> None:
        nonlocal batch_index
        if not batch:
            return
        payload = _compact({"schema_version": FACT_VERSION, "kind": "missing_batch", "items": batch})
        locator = f"{_MISSING_PREFIX}{batch_index}"
        identity = _compact({"l": locator, "d": payload})
        records.append(
            Evidence(
                id="evd_" + str(uuid5(NAMESPACE_URL, identity)),
                kind="metadata",
                locator=locator,
                excerpt=payload,
                detected_by="static_pattern",
                producer=PRODUCER,
                observed_at=observed_at,
                verification_status="verified",
            )
        )
        batch.clear()
        batch_index += 1

    for path, sha256 in missing_items:
        if public_workbench_text(path) is None or len(path) > 512:
            continue
        pair = [path, sha256]
        candidate = _compact({"schema_version": FACT_VERSION, "kind": "missing_batch", "items": [*batch, pair]})
        if len(candidate) > MAX_EXCERPT_CHARS and batch:
            flush()
            candidate = _compact({"schema_version": FACT_VERSION, "kind": "missing_batch", "items": [pair]})
        if len(candidate) <= MAX_EXCERPT_CHARS:
            batch.append(pair)
    flush()
    return records


def make_summary_fact(
    observed_at: datetime,
    *,
    scanned_files: int,
    total_bytes_read: int,
    candidate_files: int,
    diagnostics: list[dict],
) -> Evidence:
    diag_rows = [
        [str(item["code"]), int(item["scanned_files"]), int(item["omitted_files"])]
        for item in diagnostics
    ]
    payload = _compact({
        "schema_version": FACT_VERSION,
        "kind": "summary",
        "scanned_files": int(scanned_files),
        "total_bytes_read": int(total_bytes_read),
        "candidate_files": int(candidate_files),
        "diagnostics": diag_rows,
    })
    identity = _compact({"l": _SUMMARY_LOCATOR, "d": payload})
    return Evidence(
        id="evd_" + str(uuid5(NAMESPACE_URL, identity)),
        kind="metadata",
        locator=_SUMMARY_LOCATOR,
        excerpt=payload,
        detected_by="static_pattern",
        producer=PRODUCER,
        observed_at=observed_at,
        verification_status="verified",
    )


def read_source_header_fact(evidence: Evidence) -> dict | None:
    if (
        evidence.producer != PRODUCER
        or evidence.verification_status != "verified"
        or not evidence.excerpt
        or public_workbench_text(evidence.locator) is None
    ):
        return None
    try:
        data = json.loads(evidence.excerpt)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("schema_version") != FACT_VERSION:
        return None
    kind = data.get("kind")
    if kind not in {"header", "missing_batch", "summary"}:
        return None
    if kind == "header" and (evidence.kind != "file" or evidence.content_hash is None):
        return None
    if kind in {"missing_batch", "summary"} and evidence.kind != "metadata":
        return None
    return data
