"""Offline, version-bound container base image and system package compliance rules."""

from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
from typing import Mapping

from app.domain.usage import UsageDeclaration

RULE_PATH = Path(__file__).resolve().parents[2] / "rules" / "container-compliance-rules.yaml"
SCHEMA_VERSION = "openguard-container-compliance-rules/1"
_RISK_LEVELS = frozenset({"low", "medium", "high", "review_required"})
_IMAGE_RULE_KEYS = frozenset({
    "family", "aliases", "base_os_family", "redistribution_risk",
    "license_summary", "verification_checklist", "reference",
})
_PACKAGE_NOTICE_KEYS = frozenset({
    "package", "aliases", "managers", "license_hint", "redistribution_risk",
    "summary", "verification_checklist", "reference",
})


class ContainerRulesUnavailable(ValueError):
    pass


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate container rule field")
    return result


def _norm_image_key(name: str) -> str:
    value = name.strip().casefold()
    for prefix in ("docker.io/library/", "registry-1.docker.io/library/", "index.docker.io/library/", "library/"):
        if value.startswith(prefix):
            value = value[len(prefix):]
    if value.startswith("docker.io/"):
        value = value[len("docker.io/"):]
    return value


@lru_cache(maxsize=1)
def _load_rules():
    try:
        raw = RULE_PATH.read_bytes()
        if len(raw) > 128 * 1024:
            raise ValueError("container_rules_too_large")
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
        if set(document) != {"ruleset_version", "rules_sha256", "base_image_rules", "package_notices"}:
            raise ValueError("invalid_container_rules_keys")
        version = document["ruleset_version"]
        image_rules = document["base_image_rules"]
        pkg_notices = document["package_notices"]
        if (
            not isinstance(version, str) or not version
            or not isinstance(image_rules, list) or len(image_rules) < 13
            or not isinstance(pkg_notices, list) or not pkg_notices
        ):
            raise ValueError("invalid_container_rules_structure")
        canon = json.dumps(
            {"base_image_rules": image_rules, "package_notices": pkg_notices},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        if document["rules_sha256"] != sha256(canon).hexdigest():
            raise ValueError("container_rules_sha256_mismatch")

        families: dict[str, dict] = {}
        image_aliases: dict[str, str] = {}
        for row in image_rules:
            if not isinstance(row, dict) or set(row) != _IMAGE_RULE_KEYS:
                raise ValueError("invalid_image_rule")
            family = row["family"]
            if (
                not isinstance(family, str) or not family or family in families
                or row["redistribution_risk"] not in _RISK_LEVELS
                or not isinstance(row["aliases"], list)
                or not isinstance(row["verification_checklist"], list) or not row["verification_checklist"]
                or not all(isinstance(x, str) and x for x in row["verification_checklist"])
                or not isinstance(row["reference"], dict) or not isinstance(row["reference"].get("url"), str)
            ):
                raise ValueError("invalid_image_rule_fields")
            families[family] = row
            for alias in (family, *row["aliases"]):
                key = _norm_image_key(alias)
                if key in image_aliases and image_aliases[key] != family:
                    raise ValueError("duplicate_image_alias")
                image_aliases[key] = family

        packages: dict[str, dict] = {}
        pkg_aliases: dict[str, str] = {}
        for row in pkg_notices:
            if not isinstance(row, dict) or set(row) != _PACKAGE_NOTICE_KEYS:
                raise ValueError("invalid_package_notice")
            pkg = row["package"]
            if (
                not isinstance(pkg, str) or not pkg or pkg in packages
                or row["redistribution_risk"] not in _RISK_LEVELS
                or not isinstance(row["aliases"], list)
                or not isinstance(row["managers"], list) or not row["managers"]
                or not isinstance(row["verification_checklist"], list) or not row["verification_checklist"]
                or not all(isinstance(x, str) and x for x in row["verification_checklist"])
                or not isinstance(row["reference"], dict) or not isinstance(row["reference"].get("url"), str)
            ):
                raise ValueError("invalid_package_notice_fields")
            packages[pkg] = row
            for alias in (pkg, *row["aliases"]):
                key = alias.strip().casefold()
                if key in pkg_aliases and pkg_aliases[key] != pkg:
                    raise ValueError("duplicate_package_alias")
                pkg_aliases[key] = pkg

        return document, families, image_aliases, packages, pkg_aliases, sha256(raw).hexdigest()
    except (OSError, TypeError, KeyError, AttributeError, ValueError) as error:
        raise ContainerRulesUnavailable("container_rules_unavailable") from error


def container_rule_directory() -> dict:
    document, _, _, _, _, file_hash = _load_rules()
    return {
        "schema_version": SCHEMA_VERSION,
        "ruleset_version": document["ruleset_version"],
        "rules_sha256": document["rules_sha256"],
        "file_sha256": file_hash,
        "base_image_rules": document["base_image_rules"],
        "package_notices": document["package_notices"],
        "total_base_image_rules": len(document["base_image_rules"]),
        "total_package_notices": len(document["package_notices"]),
        "formal_effect": "advisory_only",
        "disclaimer": "OpenGuard 不构成法律意见",
    }


def supported_base_families() -> frozenset[str]:
    _, families, _, _, _, _ = _load_rules()
    return frozenset(families)


def match_base_image_family(image_name: str | None, *, registry: str | None = None) -> dict | None:
    """Match an image repository strictly by exact normalized coordinate or alias."""
    if not isinstance(image_name, str) or not image_name.strip():
        return None
    _, families, aliases, _, _, _ = _load_rules()
    candidates = []
    if registry:
        candidates.append(_norm_image_key(f"{registry}/{image_name}"))
    candidates.append(_norm_image_key(image_name))
    for key in candidates:
        family = aliases.get(key)
        if family is not None:
            return families[family]
    return None


def match_package_notice(package_name: str, *, manager: str | None = None) -> dict | None:
    if not isinstance(package_name, str) or not package_name.strip():
        return None
    _, _, _, packages, pkg_aliases, _ = _load_rules()
    canonical = pkg_aliases.get(package_name.strip().casefold())
    if canonical is None:
        return None
    row = packages[canonical]
    if manager is not None and manager not in row["managers"]:
        return None
    return row


def infer_effective_os_family(rule: dict | None, tag: str | None) -> str:
    if rule is None:
        return "unknown"
    base_os = rule["base_os_family"]
    if base_os in {"none", "debian-minimal", "alpine", "debian", "ubuntu"}:
        return base_os
    tag_lc = (tag or "").casefold()
    if "alpine" in tag_lc:
        return "alpine"
    if any(token in tag_lc for token in ("ubuntu", "jammy", "noble", "focal")):
        return "ubuntu"
    if any(token in tag_lc for token in ("slim", "bookworm", "bullseye", "trixie", "buster", "debian")):
        return "debian"
    if base_os == "debian_or_alpine":
        return "debian"
    return base_os


def evaluate_container_image(
    *,
    image_name: str | None,
    registry: str | None,
    tag: str | None,
    pinning_status: str,
    has_dynamic_gap: bool,
    usage: UsageDeclaration | Mapping[str, bool | None] | None,
) -> dict:
    """Evaluate a single static external container image reference against offline rules."""
    document, _, _, _, _, file_hash = _load_rules()
    if isinstance(usage, UsageDeclaration):
        distributed = usage.distributed is True or usage.redistributed_assets is True
        distribution_unknown = usage.distributed is None and usage.redistributed_assets is None
    elif isinstance(usage, Mapping):
        distributed = bool(usage.get("distributed")) or bool(usage.get("redistributed_assets"))
        distribution_unknown = usage.get("distributed") is None and usage.get("redistributed_assets") is None
    else:
        distributed = False
        distribution_unknown = True

    rule = None if has_dynamic_gap else match_base_image_family(image_name, registry=registry)
    risk_tags: set[str] = set()
    checklist: list[str] = []

    if has_dynamic_gap:
        risk_tags.add("dynamic_source_gap")
    if pinning_status in {"floating_tag", "tag_only"}:
        risk_tags.add("unpinned_image")

    if rule is None:
        family = "UNKNOWN"
        base_os_family = "unknown"
        risk_level = "review_required"
        if not has_dynamic_gap:
            risk_tags.add("unknown_base_image")
            checklist.append("离线规则库未收录该基础镜像家族。请核对上游镜像构建来源、基础层操作系统与对应许可清单。")
        else:
            checklist.append("基础镜像引用包含构建期动态变量，静态分析存在边界缺口。请核对实际传入参数与最终解析镜像。")
        license_summary = "未收录基础镜像家族，需结合构建来源人工核对基础层许可与分发义务。"
        rule_ref = None
    else:
        family = rule["family"]
        base_os_family = infer_effective_os_family(rule, tag)
        risk_level = rule["redistribution_risk"]
        license_summary = rule["license_summary"]
        checklist.extend(rule["verification_checklist"])
        if family != "scratch":
            risk_tags.add("redistribution_notice")
        rule_ref = {
            "family": family,
            "ruleset_version": document["ruleset_version"],
            "rules_sha256": document["rules_sha256"],
            "file_sha256": file_hash,
            "reference": rule["reference"],
        }

    if pinning_status == "floating_tag":
        checklist.append("外部基础镜像使用了浮动标签或省略了标签。请固定到不可变的 @sha256: 摘要，避免基础层漂移。")
        if risk_level == "low":
            risk_level = "medium"
    elif pinning_status == "tag_only":
        checklist.append("外部基础镜像仅固定了可变标签而未固定 @sha256: 摘要。建议补充不可变摘要以锁定基础层成分。")

    if family != "scratch":
        if distributed:
            checklist.append("已声明对外分发或交付镜像。请核对基础层与系统软件包的版权声明、许可原文及对应源码提供义务。")
        elif distribution_unknown:
            checklist.append("分发场景待确认。如后续对外交付容器镜像，请补充核对基础层操作系统与系统工具的源码及声明义务。")

    return {
        "base_family": family,
        "base_os_family": base_os_family,
        "risk_level": risk_level,
        "risk_tags": sorted(risk_tags),
        "license_summary": license_summary,
        "checklist": list(dict.fromkeys(checklist)),
        "rule_matched": rule_ref,
    }
