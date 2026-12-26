"""Verify a distribution ZIP without extracting it or relying on a scan database."""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
import re
import stat
import struct
from zipfile import BadZipFile, ZipFile
from zlib import error as DeflateError

from app.ingestion.zip_preflight import preflight_zip
from app.security.errors import IngestionSecurityError
from app.security.limits import MIB, ZipSafetyLimits

SCHEMA = "openguard-bundle-verify/1"
MAX_ARCHIVE_BYTES = 32 * MIB
_LIMITS = ZipSafetyLimits(upload_max_bytes=MAX_ARCHIVE_BYTES, single_file_max_bytes=16 * MIB,
                          uncompressed_max_bytes=48 * MIB, expansion_ratio_max=200)
_SUMS = "BUNDLE_SHA256SUMS"
_MANIFEST = "COMPLIANCE_MANIFEST.json"
_NOTICES = "THIRD_PARTY_NOTICES.txt"
_PAYLOAD = frozenset({
    "AI_ASSETS_DISCLOSURE.md", "SOURCE_HEADERS_SUMMARY.md", "CONTAINER_AUDIT.md",
    "sbom.cyclonedx.json", "sbom.spdx.json", "findings.sarif.json", _NOTICES,
})
_REQUIRED = _PAYLOAD | {_SUMS, _MANIFEST}
_COUNTS = frozenset({
    "component_count", "conflict_count", "incompatible_count", "copyleft_count", "ai_asset_count",
    "ai_conflict_count", "source_header_files", "source_header_conflict_count", "container_manifest_count",
    "container_image_count", "container_unpinned_count", "verified_root_license_files_count",
    "verified_copyright_notice_count", "upstream_text_missing_count",
})
_HEX = re.compile("[0-9a-f]{64}")
_EOCD = struct.Struct("<4s4H2LH")
_CHECKS = (
    ("archive", "归档路径、类型和读取预算"),
    ("members", "九份标准材料"),
    ("checksums", "八份材料的 SHA-256"),
    ("manifest", "清单、扫描身份与成员大小"),
    ("notices", "许可原件与待补齐明细"),
    ("artifacts", "双格式 SBOM、SARIF 和领域摘要"),
    ("governance", "分发就绪条件"),
)
_DETAILS = {
    "UNSAFE_ARCHIVE": "归档损坏、路径或文件类型不安全，或超过读取上限。",
    "MISSING_MEMBER": "缺少标准成员，请重新导出完整分发包。",
    "UNEXPECTED_MEMBER": "归档中包含额外成员。",
    "CHECKSUM_MISMATCH": "摘要或文件内容不一致，请核对分发来源。",
    "INVALID_MANIFEST": "清单格式、扫描标识、成员大小或摘要不匹配。",
    "INVALID_NOTICES": "许可披露缺少正文段落，或待补齐清单与资产不符。",
    "INCONSISTENT_ARTIFACTS": "SBOM、SARIF、领域摘要或扫描计数不一致。",
    "BLOCKED": "存在阻断级风险，请先处理阻断项。",
    "UPSTREAM_TEXT_MISSING": "上游许可证原文尚待补齐，请核对并随包提供。",
}


def _unique_object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate_key")
    return data


def _invalid_number(_value):
    raise ValueError("invalid_number")


def _document(blob):
    text = blob.decode("utf-8") if isinstance(blob, bytes) else blob
    obj = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_invalid_number,
                     parse_float=_invalid_number)
    if not isinstance(obj, dict):
        raise ValueError("invalid_object")
    return obj


def _read_archive(raw):
    # Check the central directory budget before ZipFile allocates ZipInfo objects.
    if len(raw) > MAX_ARCHIVE_BYTES or len(raw) < _EOCD.size:
        raise ValueError("size")
    signature, disk, start, count, total, size, offset, comment = _EOCD.unpack_from(raw, len(raw) - _EOCD.size)
    if (signature != b"PK\x05\x06" or disk or start or comment or count != total or total > 100
            or size > 128 * 1024 or size + offset != len(raw) - _EOCD.size):
        raise ValueError("directory")
    with ZipFile(BytesIO(raw)) as archive:
        rows = preflight_zip(archive, _LIMITS)
        if len(rows) != count or any(
            member.info.orig_filename != member.info.filename
            or stat.S_IFMT(member.info.external_attr >> 16) not in (0, stat.S_IFREG)
            or member.info.is_dir() for member in rows
        ):
            raise ValueError("member")
        names = set(archive.namelist())
        if names != _REQUIRED:
            return names, {}
        return names, {name: archive.read(name) for name in names}


def _checksums(files):
    payload = files[_SUMS]
    if len(payload) > 2048 or not payload.endswith(b"\n"):
        return False
    expected = {f"{sha256(files[name]).hexdigest()}  {name}" for name in _REQUIRED - {_SUMS}}
    lines = payload.decode("ascii").split("\n")[:-1]
    return len(lines) == len(expected) and set(lines) == expected


def _read_manifest(files):
    doc = _document(files[_MANIFEST])
    source, summary = doc["input"], doc["summary"]
    expected = [{"path": name, "size_bytes": len(files[name]), "sha256": sha256(files[name]).hexdigest()}
                for name in sorted(_PAYLOAD)]
    if (doc["schema_version"] != "openguard-distribution-bundle/1"
            or not _HEX.fullmatch(source["sha256"]) or not _HEX.fullmatch(source["root_digest"])
            or not isinstance(source["name"], str) or not source["name"]
            or not isinstance(source["kind"], str) or not source["kind"]
            or not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.+-]+)?", doc["tool_version"])
            or doc["scan_mode"] not in {"single-root", "monorepo", "not-recorded"}
            or doc["policy_decision"] not in {"PASS", "REVIEW_REQUIRED", "BLOCKED", "WAIVED", "UNKNOWN"}
            or not isinstance(summary, dict) or set(summary) != _COUNTS or any(type(n) is not int or n < 0 for n in summary.values())
            or not isinstance(doc["usage"], dict)
            or set(doc["usage"]) != {"commercial", "distributed", "modified", "network_service"}
            or any(type(b) is not bool for b in doc["usage"].values())
            or not isinstance(doc["members"], list)
            or sorted(doc["members"], key=lambda v: v["path"]) != expected):
        raise ValueError("manifest")
    if "scan_id" in doc and not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", doc["scan_id"]):
        raise ValueError("scan_id")
    blocks, reviews = doc["blocking_reasons"], doc["review_reasons"]
    if any(not isinstance(items, list) or not all(isinstance(s, str) and s for s in items)
           for items in (blocks, reviews)):
        raise ValueError("reasons")
    readiness = "BLOCKED" if blocks else "REVIEW_REQUIRED" if reviews else "READY"
    if readiness != doc["release_readiness"]:
        raise ValueError("readiness")
    must_block = (doc["policy_decision"] == "BLOCKED" or any(summary[key] for key in (
        "conflict_count", "incompatible_count", "ai_conflict_count", "source_header_conflict_count",
    )))
    if (must_block and not blocks) or bool(summary["upstream_text_missing_count"]) != (
        "upstream_license_texts_missing" in reviews
    ):
        raise ValueError("decision")
    return doc


def _notice_items(text):
    """Match every missing-text row with an actual entry in software, AI or container disclosures."""
    headings = ("三、第三方软件依赖清单与声明许可证", "四、AI 模型与数据集资产声明",
                "五、容器清单与基础镜像声明", "六、待人工补齐上游全文清单")
    divider = "-" * 72
    sections = []
    for heading in headings:
        prefix, sep, text = text.partition(f"\n{divider}\n{heading}\n{divider}\n")
        if not sep:
            raise ValueError("section")
        sections.append(prefix)
    header, software, assets, images = sections
    expected = Counter()
    for line in software.splitlines():
        if line.startswith("- ["):
            key = line[3:].split(" | 证据: ", 1)[0].replace(" | 声明许可: ", " | 声明: ", 1)
            expected["software/" + key] += 1
    for line in assets.splitlines():
        if line.startswith("- ["):
            key = line[3:].split(" | 提示: ", 1)[0].replace(" | 解析许可: ", " | 声明: ", 1)
            expected["ai_asset/" + key] += 1
    for line in images.splitlines():
        if line.startswith("- ["):
            kind, _, rest = line[3:].partition("] ")
            coord = rest.split(" -> ", 1)[1].split(" | 风险: ", 1)[0].replace(" | 固定状态: ", "@", 1)
            expected[f"container/{kind}] {coord}"] += 1
    return header, text, expected


def _notices_valid(files, doc):
    notices = files[_NOTICES].decode("utf-8")
    if not notices.endswith("\n") or "\x00" in notices or "\r" in notices:
        return False
    header, missing, expected = _notice_items(notices)
    headings = ("一、项目根目录已提取许可证原件", "二、源码文件已提取版权与 SPDX 头声明")
    if (not header.startswith("=" * 72 + "\nOpenGuard THIRD_PARTY_NOTICES")
            or any("\n" + heading + "\n" not in header for heading in headings)
            or header.index(headings[0]) >= header.index(headings[1])):
        return False
    counts = doc["summary"]
    n = counts["upstream_text_missing_count"]
    if (f"输入根摘要：{doc['input']['root_digest']}\n" not in header
            or f"发布就绪结论：{doc['release_readiness']}\n" not in header
            or header.count("\n### 文件：") != counts["verified_root_license_files_count"]
            or header.count("\n  - Copyright (L") != counts["verified_copyright_notice_count"]
            or n != expected.total()):
        return False
    if not n:
        return missing == "本次归档无待人工补齐上游全文的第三方条目。\n"
    lines = missing.splitlines()
    if len(lines) != n + 1 or not lines[0].startswith(f"以下 {n} 项第三方组件/资产"):
        return False
    for number, line in enumerate(lines[1:], 1):
        prefix = f"{number}. ["
        if not line.startswith(prefix) or " | 声明: " not in line:
            return False
        key = line[len(prefix):].split(" | 来源: ", 1)[0]
        if key.startswith("container/"):
            key = key.split(" | 声明: ", 1)[0]
        if not expected[key] and key.startswith("software/"):
            key = key.replace(" | 声明: ", "@unversioned | 声明: ", 1)
        expected[key] -= 1
    return not any(expected.values())


def _properties(rows):
    values = {row["name"]: row["value"] for row in rows}
    if len(values) != len(rows):
        raise ValueError("duplicate_property")
    return values


def _part_matches(row, package):
    props = _properties(row["properties"])
    comment = _document(package["comment"])
    ref = row["bom-ref"]
    if ref.startswith("component-"):
        component_type = props["openguard:component_type"]
        if component_type not in {"application", "library", "framework", "runtime", "unknown"}:
            return False
        expected = {"runtime": "platform", "unknown": "library"}.get(component_type, component_type)
        if (comment["openguard:component_type"] != component_type
                or props["openguard:ecosystem"] != comment["openguard:ecosystem"]):
            return False
    elif ref.startswith("ai-"):
        expected = {"model": "machine-learning-model", "dataset": "data"}[props["openguard:ai:asset_type"]]
        if package["primaryPackagePurpose"] != "OTHER":
            return False
    elif ref.startswith("container-"):
        expected = "container"
        if package["primaryPackagePurpose"] != "CONTAINER":
            return False
    else:
        return False
    labels = row.get("licenses", [])
    if not isinstance(labels, list) or len(labels) > 1:
        return False
    expression = labels[0].get("expression") if labels else None
    if labels and not expression:
        name = labels[0]["license"]["name"]
        if name != (comment.get("openguard:source_license_label") or comment.get("openguard:ai:license")):
            return False
    return row["type"] == expected and package["licenseDeclared"] == (expression or "NOASSERTION")


def _machine_documents_valid(files, doc):
    cdx = _document(files["sbom.cyclonedx.json"])
    spdx = _document(files["sbom.spdx.json"])
    sarif = _document(files["findings.sarif.json"])
    if (cdx["bomFormat"] != "CycloneDX" or cdx["specVersion"] != "1.5"
            or spdx["spdxVersion"] != "SPDX-2.3" or spdx["SPDXID"] != "SPDXRef-DOCUMENT"
            or spdx["dataLicense"] != "CC0-1.0" or not spdx["documentNamespace"]
            or sarif["version"] != "2.1.0" or len(sarif["runs"]) != 1):
        return False
    facts = _properties(cdx["metadata"]["properties"])
    if facts != _document(spdx["comment"]):
        return False
    for key, value in (("input_sha256", doc["input"]["sha256"]), ("root_digest", doc["input"]["root_digest"]),
                       ("scan_mode", doc["scan_mode"])):
        if facts["openguard:" + key] != value:
            return False
    if not all(isinstance(rows, list) for rows in (cdx["dependencies"], spdx["relationships"],
                                                   spdx["documentDescribes"], cdx["components"], spdx["packages"])):
        return False
    parts = list(cdx["components"])
    root = cdx["metadata"]["component"]
    if not root["bom-ref"].startswith("snapshot-"):
        parts.append(root)
    coordinates = {row["bom-ref"]: (row["name"], row.get("version"), row.get("purl")) for row in parts}
    packages = {}
    for row in spdx["packages"]:
        urn = row["SPDXID"]
        if not urn.startswith("SPDXRef-"):
            return False
        links = [r["referenceLocator"] for r in row.get("externalRefs", ()) if r["referenceType"] == "purl"]
        packages[urn[8:]] = (row["name"], row.get("versionInfo"), links[0] if links else None)
    counts = doc["summary"]
    if (not isinstance(spdx["packages"], list) or not isinstance(cdx["components"], list)
            or len(parts) != len(coordinates) or len(packages) != len(spdx["packages"])
            or coordinates != packages
            or sum(k.startswith("component-") for k in coordinates) != counts["component_count"]
            or sum(k.startswith("ai-") for k in coordinates) != counts["ai_asset_count"]
            or sum(k.startswith("container-") for k in coordinates) > counts["container_image_count"]):
        return False
    by_ref = {row["SPDXID"][8:]: row for row in spdx["packages"]}
    if not all(_part_matches(row, by_ref[row["bom-ref"]]) for row in parts):
        return False
    # Aggregate CDX snapshots and dynamic container references have no corresponding SPDX package.
    edges = set()
    identifiers = coordinates.keys() | {root["bom-ref"]}
    if {row["ref"] for row in cdx["dependencies"]} != identifiers:
        return False
    for row in cdx["dependencies"]:
        if not isinstance(row["dependsOn"], list) or not set(row["dependsOn"]) <= identifiers:
            return False
        if row["ref"] in coordinates:
            edges.update((row["ref"], child) for child in row["dependsOn"])
    other = set()
    for relation in spdx["relationships"]:
        src, dst = relation["spdxElementId"], relation["relatedSpdxElement"]
        if dst.removeprefix("SPDXRef-") not in coordinates or not dst.startswith("SPDXRef-"):
            return False
        if relation["relationshipType"] == "DEPENDS_ON":
            other.add((src.removeprefix("SPDXRef-"), dst[8:]))
        elif relation["relationshipType"] != "DESCRIBES" or src != "SPDXRef-DOCUMENT":
            return False
    if edges != other:
        return False
    dependencies = sum(
        _properties(row["properties"])["openguard:component_type"] != "application"
        for row in parts if row["bom-ref"].startswith("component-")
    )
    if dependencies + counts["ai_asset_count"] + counts["container_image_count"] != counts["upstream_text_missing_count"]:
        return False
    run = sarif["runs"][0]
    driver = run["tool"]["driver"]
    props = run["invocations"][0]["properties"]
    if (driver["name"] != "OpenGuard" or not isinstance(run["results"], list)
            or any(not row.get("ruleId") or not row["message"]["text"] for row in run["results"])
            or props["input_sha256"] != doc["input"]["sha256"]
            or props["root_digest"] != doc["input"]["root_digest"]
            or props["component_count"] != counts["component_count"]
            or props["overall_decision"] != doc["policy_decision"]
            or props["usage"] != doc["usage"] or props["target_license"] != doc["target_license"]):
        return False
    if ("scan_id" in doc or "bundle_scan_id" in props) and "sarif_result_count" not in doc:
        return False
    if "sarif_result_count" in doc:
        if (type(doc["sarif_result_count"]) is not int or len(run["results"]) != doc["sarif_result_count"]
                or props["bundle_notices_sha256"] != sha256(files[_NOTICES]).hexdigest()):
            return False
    codes = {row["ruleId"] for row in run["results"] if row.get("baselineState") != "absent"}
    required_rules = {
        "source_header_conflict_count": {"SOURCE_HEADER_CONFLICT"},
        "conflict_count": {"OG-VERSION-CONFLICT"},
        "copyleft_count": {"OG-COPYLEFT-STRONG", "OG-COPYLEFT-WEAK"},
        "incompatible_count": {"OG-COMPAT-INCOMPATIBLE", "OG-COMPAT-PAIRWISE-CONFLICT"},
        "ai_conflict_count": {"AI_LICENSE_CONFLICT"},
    }
    if any(counts[key] and not codes.intersection(allowed) for key, allowed in required_rules.items()):
        return False
    # v3.6 carries the two input digests. Later writers also bind the run and all counters.
    if "scan_id" in doc or "bundle_scan_id" in props:
        if doc["scan_id"] != props["bundle_scan_id"] or counts != props["bundle_summary"]:
            return False
    for filename, heading, key in (
        ("AI_ASSETS_DISCLOSURE.md", "检出资产总数", "ai_asset_count"),
        ("AI_ASSETS_DISCLOSURE.md", "本地许可冲突数", "ai_conflict_count"),
        ("SOURCE_HEADERS_SUMMARY.md", "受检源码文件总数", "source_header_files"),
        ("SOURCE_HEADERS_SUMMARY.md", "单文件矛盾双 SPDX 冲突数", "source_header_conflict_count"),
        ("CONTAINER_AUDIT.md", "检出清单数", "container_manifest_count"),
        ("CONTAINER_AUDIT.md", "外部镜像数 / 未固定摘要镜像数", "container_image_count"),
    ):
        text = files[filename].decode("utf-8")
        if not text.startswith("# ") or not text.endswith("\n"):
            return False
        if (counts[key] or heading in text) and f"**{heading}**：`{counts[key]}`" not in text:
            return False
    return True


def verify_bundle(raw: bytes, *, strict: bool = False) -> dict:
    """Return fixed, path-free findings. No attacker-controlled ZIP member is extracted."""
    checks, failures, warnings = [], [], []
    result = {
        "schema": SCHEMA, "ok": False, "strict": strict, "bundle_sha256": sha256(raw).hexdigest(),
        "members_checked": 0, "checks": checks, "failures": failures, "warnings": warnings,
        "governance_status": "UNKNOWN",
    }

    def record(index, *errors):
        check_id, detail = _CHECKS[index]
        failures.extend(errors)
        checks.append({"check_id": check_id, "status": "FAIL" if errors else "PASS",
                       "detail": " ".join(_DETAILS[e] for e in errors) if errors else detail})

    try:
        names, files = _read_archive(raw)
    except (BadZipFile, DeflateError) as error:
        record(0, "CHECKSUM_MISMATCH" if isinstance(error, DeflateError) or "CRC" in str(error) else "UNSAFE_ARCHIVE")
        return result
    except (OSError, EOFError, ValueError, RuntimeError, OverflowError,
            IngestionSecurityError, struct.error, NotImplementedError):
        record(0, "UNSAFE_ARCHIVE")
        return result
    record(0)
    missing = ["MISSING_MEMBER"] if _REQUIRED - names else []
    extra = ["UNEXPECTED_MEMBER"] if names - _REQUIRED else []
    record(1, *missing, *extra)
    if not files:
        return result
    result["members_checked"] = len(files)
    try:
        matched = _checksums(files)
    except UnicodeError:
        matched = False
    record(2, *([] if matched else ["CHECKSUM_MISMATCH"]))
    invalid = (KeyError, TypeError, ValueError, AttributeError, IndexError, RecursionError, OverflowError)
    try:
        doc = _read_manifest(files)
    except invalid:
        record(3, "INVALID_MANIFEST")
        return result
    record(3)
    for i, check, issue in ((4, _notices_valid, "INVALID_NOTICES"),
                            (5, _machine_documents_valid, "INCONSISTENT_ARTIFACTS")):
        try:
            ok = check(files, doc)
        except invalid:
            ok = False
        record(i, *([] if ok else [issue]))
    issues = []
    if doc["release_readiness"] == "BLOCKED":
        issues.append("BLOCKED")
    if doc["summary"]["upstream_text_missing_count"]:
        issues.append("UPSTREAM_TEXT_MISSING")
    if not failures:
        result["governance_status"] = doc["release_readiness"]
    if not strict:
        warnings.extend(_DETAILS[issue] for issue in issues)
    record(6, *(issues if strict else []))
    result["ok"] = not failures
    return result


def render_verification(result: dict) -> str:
    lines = ["分发包校验" + ("通过" if result["ok"] else "失败"),
             f"就绪结论：{result['governance_status']}，已核对 {result['members_checked']} 份材料",
             "SHA-256  " + result["bundle_sha256"]]
    lines.extend(f"[{row['status']}] {row['detail']}" for row in result["checks"])
    lines.extend(result["warnings"])
    return "\n".join(lines) + "\n"
