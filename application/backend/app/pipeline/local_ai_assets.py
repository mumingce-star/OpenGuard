"""Bind bounded local AI observations to P0 assets without changing its wire schema."""

from collections import defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath
import re
from uuid import NAMESPACE_URL, uuid5

from app.ai_asset_facts import make_fact
from app.detectors.local_ai_metadata import (
    LocalMetadata, MetadataField, MetadataGap, candidate_kind, parse_local_metadata, registration_only,
)
from app.domain.models import AIAsset, ScanError
from app.ingestion.read_session import PREFIX_READ_MAX_BYTES
from app.pipeline.ai_assets import AIAssetScan
from app.scan_report_safety import public_workbench_text

_MAX_FILES = 512
_MAX_PARSE_BYTES = 8 * 1024 * 1024
_MAX_FACTS = 4096
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._+:/-]{0,99}")
_LICENSE_HEADINGS = {
    "apache license": "Apache-2.0",
    "mit license": "MIT",
    "creative commons attribution 4.0 international": "CC-BY-4.0",
    "creative commons attribution-sharealike 4.0 international": "CC-BY-SA-4.0",
    "creative commons attribution-noncommercial 4.0 international": "CC-BY-NC-4.0",
    "creative commons attribution-noncommercial-sharealike 4.0 international": "CC-BY-NC-SA-4.0",
    "llama 2 community license agreement": "Llama-2-Community",
    "llama 3.1 community license agreement": "Llama-3.1-Community",
    "llama 3.2 community license agreement": "Llama-3.2-Community",
    "llama 3.3 community license agreement": "Llama-3.3-Community",
}


@dataclass(frozen=True)
class _Source:
    entry: object
    metadata: LocalMetadata
    gap: str | None = None


def _directory(path: str) -> str:
    return path.rpartition("/")[0]


def _license_fields(raw: bytes) -> tuple[MetadataField, ...]:
    try:
        lines = raw.decode("utf-8-sig").splitlines()
    except UnicodeError:
        raise MetadataGap("invalid_license_text") from None
    explicit = []
    nonempty = [(i, line.strip()) for i, line in enumerate(lines, 1) if line.strip()]
    for i, line in nonempty[:32]:
        match = re.fullmatch(r"SPDX-License-Identifier:\s*(.+)", line, re.IGNORECASE)
        if match:
            explicit.append(MetadataField("license", match[1], "SPDX-License-Identifier", (i, i)))
    if explicit:
        return tuple(explicit)
    if len(nonempty) == 1 and _ID.fullmatch(nonempty[0][1]):
        i, line = nonempty[0]
        return (MetadataField("license", line, "LICENSE", (i, i)),)
    for i, line in nonempty[:12]:
        heading = " ".join(line.strip("#* ").casefold().split())
        label = _LICENSE_HEADINGS.get(heading)
        if label == "Apache-2.0" and not any("version 2.0" in s.casefold() for _, s in nonempty[:16]):
            continue
        if label:
            return (MetadataField("license", line.strip("#* "), "LICENSE title", (i, i)),)
    return ()


def _safe_name(fields, directory, kind):
    for name in (f"{kind}_id", f"{kind}_name", "name", "_name_or_path", "@id"):
        for field in fields:
            if (field.name == name and isinstance(field.value, str) and len(field.value) <= 200
                    and public_workbench_text(field.value) and "://" not in field.value):
                return field.value
    return (public_workbench_text(directory.rpartition("/")[2]) or f"local-{kind}")[:200]


def _read_sources(session, entries, notice_reserve):
    remaining = min(_MAX_PARSE_BYTES, max(session.remaining_read_bytes - notice_reserve, 0))
    result = []
    licenses = defaultdict(list)
    selected = [(entry, candidate_kind(entry.relative_path)) for entry in entries]
    for entry, selection in selected:
        if selection is None and PurePosixPath(entry.relative_path).name.casefold().startswith("license"):
            licenses[_directory(entry.relative_path)].append(entry)
    for i, (entry, selection) in enumerate((row for row in selected if row[1] is not None)):
        kind, source_format = selection
        size = min(entry.size_bytes, PREFIX_READ_MAX_BYTES)
        try:
            if i >= _MAX_FILES or (not registration_only(entry.relative_path) and size > remaining):
                raise MetadataGap("ai_metadata_read_budget")
            raw = b""
            if not registration_only(entry.relative_path):
                remaining -= size
                raw = session.read_prefix_bytes(entry.relative_path)
            meta = parse_local_metadata(entry.relative_path, raw, entry.size_bytes)
            if meta is not None:
                result.append(_Source(entry, meta))
        except MetadataGap as gap:
            # A malformed generic configuration is not enough to establish a model.
            if source_format == "config.json":
                kind = None
            result.append(_Source(entry, LocalMetadata(kind, source_format), str(gap)))
    return result, licenses, remaining


def collect_local_ai_assets(session, existing: AIAssetScan, observed_at, *, single_root: bool,
                            notice_reserve: int) -> AIAssetScan:
    entries = [item for item in session.inventory.entries if public_workbench_text(item.relative_path)
               and (not single_root or "/" not in item.relative_path)]
    sources, licenses, remaining = _read_sources(session, entries, notice_reserve)
    groups = defaultdict(list)
    kinds_by_dir = defaultdict(set)
    for source in sources:
        if source.metadata.kind is not None:
            kinds_by_dir[_directory(source.entry.relative_path)].add(source.metadata.kind)
    for source in sources:
        directory = _directory(source.entry.relative_path)
        kind = source.metadata.kind
        if kind is None and len(kinds_by_dir[directory]) == 1:
            kind = next(iter(kinds_by_dir[directory]))
        if kind is not None:
            groups[(directory, kind)].append(source)

    local_assets = []
    evidence = {item.id: item for item in existing.evidence}
    gap_ids = defaultdict(set)
    consumed = 0
    for (directory, kind), group in sorted(groups.items()):
        if len(kinds_by_dir[directory]) == 1:
            for entry in licenses[directory]:
                try:
                    if entry.size_bytes > min(PREFIX_READ_MAX_BYTES, remaining):
                        raise MetadataGap("license_text_read_limit")
                    remaining -= entry.size_bytes
                    fields = _license_fields(session.read_prefix_bytes(entry.relative_path))
                    group.append(_Source(entry, LocalMetadata(kind, "license_text", fields),
                                         None if fields else "unrecognized_license_text"))
                except MetadataGap as gap:
                    group.append(_Source(entry, LocalMetadata(kind, "license_text"), str(gap)))
        fields = [f for source in group for f in source.metadata.fields]
        name = _safe_name(fields, directory, kind)
        version = next((f.value for f in fields if f.name == "version" and isinstance(f.value, str)
                        and len(f.value) <= 200 and public_workbench_text(f.value)), None)
        ids = set()
        for source in group:
            path, sha256 = source.entry.relative_path, source.entry.sha256
            metadata = source.metadata
            budget_gap = consumed + len(metadata.fields) >= _MAX_FACTS
            rows = [] if budget_gap else list(metadata.fields)
            rows.insert(0, MetadataField("file_size", source.entry.size_bytes, "file"))
            code = "ai_metadata_field_budget" if budget_gap else source.gap
            if code:
                rows.append(MetadataField("coverage_gap", code, "file"))
            missing = False
            for f in rows:
                fact = make_fact(path, sha256, observed_at, source_format=metadata.source_format, field=f.name,
                                 value=f.value, pointer=f.pointer, lines=f.lines, byte_range=f.bytes_range)
                if fact is None:
                    missing = True
                    continue
                evidence[fact.id] = fact
                ids.add(fact.id)
                if f.name == "coverage_gap":
                    gap_ids[f.value].add(fact.id)
                consumed += 1
            if missing:
                fact = make_fact(path, sha256, observed_at, source_format=metadata.source_format, field="coverage_gap",
                                 value="metadata_value_omitted")
                if fact is not None:
                    evidence[fact.id] = fact
                    ids.add(fact.id)
                    gap_ids["metadata_value_omitted"].add(fact.id)
        if ids:
            identifier = "ast_" + str(uuid5(NAMESPACE_URL, f"openguard:local-ai:{kind}:{directory}"))
            local_assets.append(AIAsset(id=identifier, asset_type=kind, name=name, version=version, provider="local",
                                        evidence_ids=sorted(ids), detected_by=["manifest_parser"], confidence=0.9))

    # An exact local identity may absorb an existing reference. Ambiguous names remain separate.
    referenced = list(existing.assets)
    for i, asset in enumerate(local_assets):
        matches = [r for r in referenced if r.asset_type == asset.asset_type and r.name == asset.name]
        unique_local = sum(a.asset_type == asset.asset_type and a.name == asset.name for a in local_assets) == 1
        if len(matches) == 1 and unique_local:
            ref = matches[0]
            referenced.remove(ref)
            local_assets[i] = ref.model_copy(update={"evidence_ids":sorted(set(asset.evidence_ids + ref.evidence_ids)),
                "detected_by":sorted(set(asset.detected_by + ref.detected_by)), "confidence":0.9,
                "version":asset.version or ref.version})
    gaps = tuple(ScanError(code="ai_asset_metadata_incomplete", stage="scan", recoverable=True,
                          message=f"本次 AI 资产扫描记录了覆盖缺口 {code}。请核对相关文件。",
                          evidence_ids=sorted(ids)) for code, ids in sorted(gap_ids.items()))
    return AIAssetScan(tuple(sorted((*referenced, *local_assets), key=lambda a: a.id)),
                       tuple(sorted(evidence.values(), key=lambda e: e.id)), existing.errors + gaps)
