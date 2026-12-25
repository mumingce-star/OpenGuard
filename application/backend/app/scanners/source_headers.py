"""Bounded offline scanner for source-file SPDX-License-Identifier and Copyright headers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath
import re

from app.domain.models import Evidence, ScanError, ScanStage
from app.ingestion.read_session import ReadOnlyScanSession
from app.licenses.spdx import canonical_node, parse_license_expression
from app.scan_report_safety import public_workbench_text
from app.scanners.monorepo_discovery import is_noise_dir
from app.source_header_facts import make_header_fact, make_missing_batch_facts, make_summary_fact

SOURCE_HEADER_EXTENSIONS = frozenset({
    ".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs",
    ".go", ".rs", ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".sh",
})
MAX_PREFIX_BYTES = 4_096
MAX_PREFIX_LINES = 60
MAX_SOURCE_FILES = 5_000
MAX_SOURCE_TOTAL_BYTES = 20 * 1024 * 1024  # 20,971,520 B

FILE_LIMIT_CODE = "source_header_file_limit_exceeded"
BYTE_LIMIT_CODE = "source_header_byte_limit_exceeded"
DIAGNOSTIC_CODES = frozenset({FILE_LIMIT_CODE, BYTE_LIMIT_CODE})

_SPDX_TAG_RE = re.compile(r"(?i)\bSPDX-License-Identifier\s*:\s*(.+)")
_SPDX_COPYRIGHT_RE = re.compile(r"(?i)\bSPDX-FileCopyrightText\s*:\s*(.+)")
_COPYRIGHT_RE = re.compile(
    r"(?i)^\s*(?:Copyright\b(?:\s*(?:\(c\)|©))?\s*(.+)|©\s*(.+))"
)
_LEADING_COMMENT_RE = re.compile(r"^\s*(?:#!.*|(?:/\*+|//+|#+|\*+|\"\"\"|''')\s*)+")
_TRAILING_COMMENT_RE = re.compile(r"\s*(?:\*/+|\"\"\"|''')\s*$")


@dataclass(frozen=True)
class SourceHeaderScan:
    evidence: tuple[Evidence, ...] = ()
    errors: tuple[ScanError, ...] = ()
    scanned_files: int = 0
    total_bytes_read: int = 0
    diagnostics: tuple[dict, ...] = ()


def is_source_header_candidate(relative_path: str) -> bool:
    parts = relative_path.split("/")
    if any(is_noise_dir(part) for part in parts[:-1]):
        return False
    suffix = PurePosixPath(parts[-1]).suffix.casefold()
    return suffix in SOURCE_HEADER_EXTENSIONS


def _strip_comment_wrappers(line: str) -> str:
    cleaned = line.strip()
    if cleaned.startswith("#!"):
        return ""
    while True:
        updated = cleaned
        for prefix in ("/**", "/*", "///", "//", "#", "*", '"""', "'''"):
            if updated.startswith(prefix):
                updated = updated[len(prefix):].lstrip()
        updated = _TRAILING_COMMENT_RE.sub("", updated).strip()
        if updated == cleaned:
            break
        cleaned = updated
    return cleaned


def parse_source_header_prefix(raw: bytes) -> tuple[list[dict], list[dict]] | None:
    """Parse SPDX-License-Identifier and Copyright lines from bounded prefix bytes.

    Returns None when NUL bytes indicate a binary payload.
    """
    bounded = raw[:MAX_PREFIX_BYTES]
    if b"\x00" in bounded:
        return None
    text = bounded.decode("utf-8", errors="replace")
    spdx_declarations: list[dict] = []
    copyright_notices: list[dict] = []
    seen_copyrights: set[str] = set()

    for line_no, raw_line in enumerate(text.splitlines()[:MAX_PREFIX_LINES], start=1):
        stripped = _strip_comment_wrappers(raw_line)
        if not stripped:
            continue
        spdx_match = _SPDX_TAG_RE.search(stripped)
        if spdx_match:
            candidate = _TRAILING_COMMENT_RE.sub("", spdx_match.group(1)).strip()
            # Strip trailing inline comment markers if any (e.g. `MIT // note` or `MIT # note`)
            candidate = re.split(r"\s+(?://|#)\s+", candidate, maxsplit=1)[0].strip()
            candidate = candidate.rstrip(";,")
            if candidate and public_workbench_text(candidate[:180]) is not None:
                parsed = parse_license_expression(candidate)
                canonical = canonical_node(parsed.tree).text() if parsed.supported and parsed.tree else None
                spdx_declarations.append({
                    "line": line_no,
                    "raw": candidate[:180],
                    "canonical": canonical,
                    "supported": bool(parsed.supported and canonical),
                })
            continue

        spdx_copy = _SPDX_COPYRIGHT_RE.search(stripped)
        if spdx_copy:
            notice = _TRAILING_COMMENT_RE.sub("", spdx_copy.group(1)).strip()
            safe = public_workbench_text(notice[:180])
            if safe and safe not in seen_copyrights and len(copyright_notices) < 16:
                seen_copyrights.add(safe)
                copyright_notices.append({"line": line_no, "text": safe})
            continue

        copy_match = _COPYRIGHT_RE.match(stripped)
        if copy_match:
            body = (copy_match.group(1) or copy_match.group(2) or "").strip()
            if body:
                full = f"Copyright {body}" if stripped.casefold().startswith("copyright") else f"© {body}"
                safe = public_workbench_text(full[:180])
                if safe and safe not in seen_copyrights and len(copyright_notices) < 16:
                    seen_copyrights.add(safe)
                    copyright_notices.append({"line": line_no, "text": safe})

    return spdx_declarations, copyright_notices


def collect_source_headers(
    session: ReadOnlyScanSession,
    observed_at: datetime,
    *,
    notice_reserve: int = 0,
    max_files: int = MAX_SOURCE_FILES,
    max_total_bytes: int = MAX_SOURCE_TOTAL_BYTES,
) -> SourceHeaderScan:
    """Scan bounded prefixes of whitelisted source files in deterministic path order."""
    candidates = sorted(
        (
            entry
            for entry in session.inventory.entries
            if public_workbench_text(entry.relative_path) is not None
            and is_source_header_candidate(entry.relative_path)
        ),
        key=lambda entry: entry.relative_path.encode("utf-8"),
    )
    if not candidates:
        return SourceHeaderScan()

    available_session_bytes = max(session.remaining_read_bytes - max(notice_reserve, 0), 0)
    byte_budget = min(max_total_bytes, available_session_bytes)

    evidence: list[Evidence] = []
    missing_items: list[tuple[str, str]] = []
    diagnostics: list[dict] = []
    errors: list[ScanError] = []
    scanned_files = 0
    total_bytes_read = 0

    for index, entry in enumerate(candidates):
        if scanned_files >= max_files:
            omitted = len(candidates) - index
            diagnostics.append({
                "code": FILE_LIMIT_CODE,
                "scanned_files": scanned_files,
                "omitted_files": omitted,
            })
            break
        expected_read = min(entry.size_bytes, MAX_PREFIX_BYTES)
        if expected_read > 0 and total_bytes_read + expected_read > byte_budget:
            omitted = len(candidates) - index
            diagnostics.append({
                "code": BYTE_LIMIT_CODE,
                "scanned_files": scanned_files,
                "omitted_files": omitted,
            })
            break
        if entry.size_bytes == 0:
            raw = b""
        else:
            raw = session.read_prefix_bytes(entry.relative_path, max_bytes=MAX_PREFIX_BYTES)
            total_bytes_read += len(raw)

        parsed = parse_source_header_prefix(raw)
        if parsed is None:
            # Binary file containing NUL bytes: skip cleanly without counting as source text.
            continue
        scanned_files += 1
        spdx_decls, copyrights = parsed
        if spdx_decls or copyrights:
            ext = PurePosixPath(entry.relative_path).suffix.casefold()
            evidence.extend(
                make_header_fact(
                    entry.relative_path,
                    entry.sha256,
                    observed_at,
                    extension=ext,
                    spdx_declarations=spdx_decls,
                    copyright_notices=copyrights,
                )
            )
        else:
            missing_items.append((entry.relative_path, entry.sha256))

    if scanned_files == 0 and not diagnostics:
        return SourceHeaderScan()

    evidence.extend(make_missing_batch_facts(missing_items, observed_at))
    summary_evd = make_summary_fact(
        observed_at,
        scanned_files=scanned_files,
        total_bytes_read=total_bytes_read,
        candidate_files=len(candidates),
        diagnostics=diagnostics,
    )
    evidence.append(summary_evd)

    for diag in diagnostics:
        code = diag["code"]
        msg = (
            f"源码文件头扫描达到文件数量上限，已扫描 {diag['scanned_files']} 个文件，截断 {diag['omitted_files']} 个候选文件。"
            if code == FILE_LIMIT_CODE
            else f"源码文件头扫描达到字节预算上限，已扫描 {diag['scanned_files']} 个文件，截断 {diag['omitted_files']} 个候选文件。"
        )
        errors.append(
            ScanError(
                code=code,
                stage=ScanStage.SCAN,
                message=msg,
                recoverable=True,
                evidence_ids=[summary_evd.id],
            )
        )

    evidence.sort(key=lambda item: (item.locator.encode("utf-8"), item.id))
    return SourceHeaderScan(
        evidence=tuple(evidence),
        errors=tuple(errors),
        scanned_files=scanned_files,
        total_bytes_read=total_bytes_read,
        diagnostics=tuple(diagnostics),
    )
