"""Wire properties shared by the bounded CycloneDX and SPDX AI paths."""

import json
import re

from app.scan_report_safety import public_workbench_text

TYPE = "openguard:ai:asset_type"
EVIDENCE = "openguard:ai:evidence"
LICENSE = "openguard:ai:license"
CLAIMS = "openguard:ai:license_claims"
LINEAGE = "openguard:ai:lineage"
SPDX_PURPOSES = frozenset({
    "APPLICATION", "ARCHIVE", "CONTAINER", "DEVICE", "FILE", "FIRMWARE", "FRAMEWORK",
    "INSTALL", "LIBRARY", "OPERATING_SYSTEM", "OTHER", "SOURCE",
})
CDX_TYPES = {"model": "machine-learning-model", "dataset": "data"}
_SHA = re.compile(r"[a-f0-9]{64}")
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,200}")
_KEYS = {TYPE, EVIDENCE, LICENSE, CLAIMS, LINEAGE}


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate_ai_bom_property")
    return values


def _safe(value, limit=350):
    return isinstance(value, str) and 0 < len(value) <= limit and public_workbench_text(value) is not None


def _locator(value):
    return (_safe(value, 1024) and ":" not in value and "\\" not in value
            and all(part not in ("",".","..") for part in value.split("/")))


def _identifier(value):
    return type(value) is str and _ID.fullmatch(value) is not None


def _list(value, maximum):
    try:
        parsed = json.loads(value, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise ValueError("invalid_ai_bom_property") from None
    if not isinstance(parsed, list) or len(parsed) > maximum or any(type(r) is not dict for r in parsed):
        raise ValueError("invalid_ai_bom_property")
    return parsed


def validate_properties(props, *, kind=None):
    if not props and kind is None:
        return ()
    if set(props) - _KEYS or not all(type(v) is str and len(v.encode("utf-8")) <= 131072 for v in props.values()):
        raise ValueError("invalid_ai_bom_property")
    props = dict(props)
    if kind is not None:
        props.setdefault(TYPE, kind)
    if props.get(TYPE) not in CDX_TYPES or (kind is not None and props[TYPE] != kind):
        raise ValueError("invalid_ai_bom_type")
    if LICENSE in props and not _safe(props[LICENSE], 100):
        raise ValueError("invalid_ai_bom_license")
    if EVIDENCE in props:
        for e in _list(props[EVIDENCE], 4096):
            if (set(e) != {"id","locator","sha256"} or not _identifier(e["id"])
                    or not _locator(e["locator"])
                    or (e["sha256"] is not None and (type(e["sha256"]) is not str or not _SHA.fullmatch(e["sha256"])))):
                raise ValueError("invalid_ai_bom_evidence")
    if CLAIMS in props:
        for row in _list(props[CLAIMS], 512):
            if (set(row)!={"id","label","locator","license"} or not _identifier(row["id"])
                    or not _safe(row["label"]) or not _locator(row["locator"]) or not _safe(row["license"],100)):
                raise ValueError("invalid_ai_bom_license")
    if LINEAGE in props:
        for row in _list(props[LINEAGE], 4096):
            if (set(row)!={"kind","target_ref","target_id","evidence_ids"}
                    or row["kind"] not in ("derived_from","trained_on") or not _safe(row["target_ref"])
                    or (row["target_id"] is not None and (type(row["target_id"]) is not str or not _ID.fullmatch(row["target_id"])))
                    or type(row["evidence_ids"]) is not list or len(row["evidence_ids"]) > 256
                    or any(type(key) is not str or not _ID.fullmatch(key) for key in row["evidence_ids"])):
                raise ValueError("invalid_ai_bom_lineage")
    return tuple(sorted(props.items()))


def cdx_properties(item):
    kind = next((key for key, label in CDX_TYPES.items() if item.get("type") == label), None)
    rows = item.get("properties", [])
    if not isinstance(rows,list):
        if kind is not None:
            raise ValueError("invalid_ai_bom_property")
        return ()
    pairs = [(row["name"],row.get("value")) for row in rows
             if isinstance(row,dict) and isinstance(row.get("name"),str) and row["name"].startswith("openguard:ai:")]
    return validate_properties(_unique(pairs), kind=kind)


def spdx_properties(item):
    if "primaryPackagePurpose" in item:
        purpose = item["primaryPackagePurpose"]
        if type(purpose) is not str or purpose not in SPDX_PURPOSES | {"OPERATING-SYSTEM"}:
            raise ValueError("invalid_spdx_package_purpose")
    comment = item.get("comment")
    if not isinstance(comment, str) or "openguard:ai:" not in comment:
        return ()
    if item.get("primaryPackagePurpose") != "OTHER":
        raise ValueError("invalid_spdx_ai_package_purpose")
    try:
        data = json.loads(comment, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise ValueError("invalid_ai_bom_property") from None
    if not isinstance(data,dict):
        raise ValueError("invalid_ai_bom_property")
    return validate_properties({k:v for k,v in data.items() if k.startswith("openguard:ai:")})


def validate_lineage(nodes, edges):
    points = {node.instance_id:dict(node.metadata).get(TYPE) for node in nodes}
    linked = {(edge.parent,edge.child) for edge in edges}
    for node in nodes:
        data = dict(node.metadata)
        if LINEAGE not in data:
            continue
        for row in json.loads(data[LINEAGE]):
            target = row["target_id"]
            needed = "model" if row["kind"] == "derived_from" else "dataset"
            if target is not None and (points.get(target) != needed or (node.instance_id,target) not in linked):
                raise ValueError("invalid_ai_bom_lineage_link")
