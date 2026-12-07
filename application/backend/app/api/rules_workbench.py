"""Read-only catalog and stateless advisory SPDX evaluation."""

from collections import Counter
from typing import Literal
from unicodedata import category

from fastapi import APIRouter, Request
from pydantic import Field, StrictBool, field_validator

from app.api.workbench import account_query, workbench_error
from app.licenses.compatibility import SUPPORTED_SPDX, SUPPORTED_TARGETS, evaluate_target_expression, normalize_target_license
from app.licenses.spdx import (
    _EXCEPTIONS, ExpressionBudgetExceeded, Term, canonical_node, license_token_diagnostics,
    obligation_bundles, parse_license_expression,
)
from app.local_accounts import EXPRESSION_EVALUATION_PATH
from app.p1.models import P1Model
from app.rules.engine import load_ruleset
from app.scan_report_safety import contains_private_text

CATALOG_PATH = "/api/v1/rules/obligations"
EXPRESSION_BODY_LIMIT = 4096
_RULES_SHA256 = "e859ed1ad35b08f7c84eda5937ff5759cd1e9165d5447241067153e6d13c1b4a"


class CompatibilityUsageInput(P1Model):
    commercial: StrictBool = False
    distributed: StrictBool = False
    modified: StrictBool = False
    network_service: StrictBool = False


class ExpressionEvaluationRequest(P1Model):
    expression: str
    target_license: str | None = None
    usage: CompatibilityUsageInput = Field(default_factory=CompatibilityUsageInput)

    @field_validator("expression")
    @classmethod
    def expression_text(cls, value):
        expression = value.strip()
        if (not 1 <= len(expression) <= 1000 or contains_private_text(value)
                or any(category(char) in {"Cc", "Cf", "Cs"} and char not in "\t\r\n" for char in value)):
            raise ValueError("invalid_expression")
        return expression


class ExpressionNodeView(P1Model):
    kind: Literal["term", "and", "or"]
    license_id: str | None = None
    exception: str | None = None
    exception_allowed: bool | None = None
    children: list["ExpressionNodeView"] = Field(default_factory=list)


def _ast(node):
    if isinstance(node, Term):
        return ExpressionNodeView(
            kind="term", license_id=node.license_id, exception=node.exception,
            exception_allowed=(node.exception.lower() in _EXCEPTIONS) if node.exception else None,
        )
    return ExpressionNodeView(kind=node.operator.lower(), children=[_ast(child) for child in node.children])


def _rules():
    try:
        ruleset = load_ruleset()
        if ruleset.source_digest != _RULES_SHA256 or len(ruleset.rules) != 40:
            raise ValueError
    except ValueError:
        raise workbench_error(503, "ruleset_unavailable", "The frozen ruleset is unavailable.") from None
    return ruleset.version, [
        {
            "id": rule.id, "version": rule.version, "license_ids": list(rule.license_ids),
            "severity": rule.severity.value, "title": rule.title,
            "obligation": {"action": rule.obligation_action, "trigger": rule.obligation_trigger,
                           "description": rule.obligation_description},
            "remediation": {"summary": rule.remediation_summary, "steps": list(rule.remediation_steps)},
        }
        for rule in ruleset.rules
    ]


def router():
    routes = APIRouter(tags=["License rules workbench"])

    @routes.get(CATALOG_PATH)
    def catalog(request: Request):
        query = account_query(request, {"q", "severity", "action"})
        q = query.get("q", "").strip().casefold()
        severity, action = query.get("severity"), query.get("action")
        version, rules = _rules()
        severities = Counter(rule["severity"] for rule in rules)
        actions = Counter(rule["obligation"]["action"] for rule in rules)
        if len(q) > 200 or (severity is not None and severity not in severities) or (action is not None and action not in actions):
            raise workbench_error(400, "invalid_argument", "Invalid rule filters.")
        filtered = [
            rule for rule in rules if severity in (None, rule["severity"]) and action in (None, rule["obligation"]["action"])
            and any(q in value.casefold() for value in (
                rule["id"], rule["title"], *rule["license_ids"],
                rule["obligation"]["action"], rule["obligation"]["description"],
            ))
        ]
        return {
            "schema_version": "openguard-rules-catalog/1", "ruleset_version": version,
            "total_rules": len(rules), "filtered_total": len(filtered), "supported_spdx_count": len(SUPPORTED_SPDX),
            "supported_targets": list(SUPPORTED_TARGETS), "allowed_with_exceptions": sorted(_EXCEPTIONS.values()),
            "severity_counts": dict(sorted(severities.items())), "action_counts": dict(sorted(actions.items())),
            "rules": filtered,
        }

    @routes.post(EXPRESSION_EVALUATION_PATH)
    def evaluate(payload: ExpressionEvaluationRequest, request: Request):
        account_query(request, set())
        try:
            target = normalize_target_license(payload.target_license)
        except ValueError:
            raise workbench_error(400, "invalid_target_license", "Unsupported target license.") from None
        parsed = parse_license_expression(payload.expression)
        if parsed.tree is not None:
            try:
                obligation_bundles(canonical_node(parsed.tree))
            except ExpressionBudgetExceeded:
                raise workbench_error(422, "expression_budget_exceeded", "The expression exceeds the branch budget.") from None
            leaves, unknown, exceptions = list(parsed.normalized_ids), [], []
        else:
            leaves, unknown, exceptions = license_token_diagnostics(payload.expression)
        usage = payload.usage.model_dump(mode="json")
        _, rules = _rules()
        return {
            "schema_version": "openguard-spdx-evaluation/1", "input_expression": payload.expression,
            "normalized_expression": parsed.expression if parsed.supported else None, "valid_spdx": parsed.supported,
            "ast": _ast(parsed.tree) if parsed.tree is not None else None, "leaf_licenses": leaves,
            "unknown_tokens": unknown, "disallowed_exceptions": exceptions, "target_license": target, "usage": usage,
            "compatibility": evaluate_target_expression(target, payload.expression, usage),
            "matched_rules": [rule for rule in rules if set(leaves).intersection(rule["license_ids"])],
            "formal_effect": "advisory_only", "disclaimer": "OpenGuard 不构成法律意见",
        }

    return routes
