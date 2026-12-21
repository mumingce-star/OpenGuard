"""An independent, version-bound directory of AI asset license review conditions."""

from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path

from app.domain.usage import UsageDeclaration


CLAUSE_KEYS = (
    "commercial_use", "derivative_and_retraining", "redistribution_share_alike",
    "attribution_prefix_required", "use_restrictions_rail_aup", "scale_or_gating_conditions",
    "verification_checklist",
)
RULE_PATH = Path(__file__).resolve().parents[2] / "rules" / "ai-asset-licenses.yaml"


class AiRulesUnavailable(ValueError):
    pass


def _key(text):
    return text.strip().casefold()


def _unique_pairs(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate AI rule field")
    return values


@lru_cache(maxsize=1)
def _load_rules():
    try:
        raw = RULE_PATH.read_bytes()
        if len(raw) > 128 * 1024:
            raise ValueError
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
        records = document["rules"]
        aliases = {}
        indexes = {}
        canon = json.dumps(records, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        if (set(document) != {"ruleset_version", "rules_sha256", "rules"} or len(records) != 20
                or document["rules_sha256"] != sha256(canon).hexdigest() or not document["ruleset_version"]):
            raise ValueError
        for row in records:
            label = row["id"]
            clauses = row["clauses"]
            if label in indexes or set(clauses) != set(CLAUSE_KEYS) or not clauses["verification_checklist"]:
                raise ValueError
            for name in CLAUSE_KEYS[:-1]:
                part = clauses[name]
                if set(part) != {"condition", "note"} or not all(isinstance(x,str) and x for x in part.values()):
                    raise ValueError
            if not all(isinstance(x, str) and x for x in clauses["verification_checklist"]):
                raise ValueError
            indexes[label] = row
            for value in (label, *row["aliases"]):
                key = _key(value)
                if key in aliases and aliases[key] != label:
                    raise ValueError
                aliases[key] = label
        return document, indexes, aliases, sha256(raw).hexdigest()
    except (OSError, TypeError, KeyError, AttributeError, ValueError) as error:
        raise AiRulesUnavailable("ai_rules_unavailable") from error


def rule_directory() -> dict:
    document, _, _, file_hash = _load_rules()
    return {"schema_version": "openguard-ai-license-rules/1", **document, "file_sha256": file_hash,
            "clause_fields": list(CLAUSE_KEYS)}


def normalize_ai_license(declaration: str | None) -> str | None:
    if not isinstance(declaration, str) or len(declaration) > 350 or not declaration.isprintable():
        return None
    return _load_rules()[2].get(_key(declaration))


def evaluate_ai_license(declaration: str | None, usage: UsageDeclaration) -> dict:
    canonical = normalize_ai_license(declaration)
    if canonical is None:
        return {"resolved_license": "UNKNOWN", "rules_matched": None, "risk_level": "review_required",
                "risk_tags": ["undeclared_license"],
                "checklist": ["当前资产的许可依据待核验。请补充或核对对应版本的本地许可原文。"]}
    document, rules, _, file_hash = _load_rules()
    row = rules[canonical]
    clauses = row["clauses"]
    flags = set(row["risk_tags"])
    checklist = list(clauses["verification_checklist"])
    commercial = clauses["commercial_use"]["condition"]
    derivative = clauses["derivative_and_retraining"]["condition"]
    distributed = usage.redistributed_assets is True or usage.distributed is True
    level = "low"
    if commercial == "restricted" and usage.commercial is True:
        level = "high"
        checklist.append("已声明商业用途。请核对许可限制及另行取得的授权。")
    elif commercial in {"restricted", "conditional"} and usage.commercial is None:
        level = "review_required"
        checklist.append("商业用途待确认。请核对实际用途与对应版本条款。")
    elif commercial == "conditional" and usage.commercial is True:
        level = "review_required"
        checklist.append(clauses["commercial_use"]["note"])
    if usage.training is True:
        if derivative == "llama2_output_restriction":
            level = "high"
            flags.add("retraining_restriction")
            checklist.append(clauses["derivative_and_retraining"]["note"])
        elif derivative == "distribution_naming_condition":
            if level != "high":
                level = "review_required"
            flags.add("retraining_distribution_conditions")
            checklist.append(clauses["derivative_and_retraining"]["note"])
        elif derivative == "check_terms":
            if level != "high":
                level = "review_required"
            checklist.append(clauses["derivative_and_retraining"]["note"])
    if distributed:
        checklist.extend(clauses[field]["note"] for field in ("redistribution_share_alike", "attribution_prefix_required"))
        if derivative == "distribution_naming_condition" and usage.training is True:
            checklist.append("已声明对外提供资产。请核对衍生模型名称前缀、版本通知和展示位置。")
    return {"resolved_license": canonical,
            "rules_matched": {"license_id": canonical, "ruleset_version": document["ruleset_version"],
                              "rules_sha256": document["rules_sha256"], "file_sha256": file_hash,
                              "reference": row["reference"], **clauses},
            "risk_level": level, "risk_tags": sorted(flags), "checklist": list(dict.fromkeys(checklist))}
