"""Bounded SPDX grammar and exception-aware target, pair and policy evaluation."""
import pytest

from app.licenses.compatibility import (
    PROPRIETARY, SUPPORTED_SPDX, canonicalize_compatibility_expression, evaluate_pairwise_expressions,
    evaluate_target_expression, normalize_target_license,
)
from app.licenses.spdx import parse_license_expression


@pytest.mark.parametrize("declaration", [
    "(MIT OR Apache-2.0) AND BSD-3-Clause",
    "MIT AND (Apache-2.0 OR BSD-2-Clause)",
    "Apache-2.0 WITH LLVM-exception OR GPL-2.0-only",
    "MIT OR Apache-2.0 AND GPL-2.0-only",
])
def test_expression_round_trip_preserves_grouping_and_order(declaration):
    parsed = parse_license_expression(declaration)
    assert parsed.supported
    assert parsed.expression == declaration
    assert canonicalize_compatibility_expression(canonicalize_compatibility_expression(declaration)) == canonicalize_compatibility_expression(declaration)


@pytest.mark.parametrize("raw", [
    "MIT WITH Unknown-exception", "GPL-2.0-only WITH Custom-exception",
    "MIT OR Apache-2.0 WITH Unknown-exception", "(MIT OR ISC) WITH LLVM-exception",
    "MIT WITH LLVM-exception WITH LLVM-exception", "MIT OR ()", "(MIT AND ISC",
    "MIT) OR (ISC", "MIT AND OR ISC", "MIT ISC", "MIT WITH", "MIT OR",
    "(" * 17 + "MIT" + ")" * 17, "MIT" + " " * 998,
])
def test_invalid_expression_never_exports_bare_license_ids(raw):
    parsed = parse_license_expression(raw)
    assert not parsed.supported and not parsed.normalized_ids and parsed.tree is None
    assert evaluate_target_expression("MIT", raw, {"distributed": True})["status"] == "UNKNOWN"


def test_exact_parser_limits_and_expanding_aliases():
    assert parse_license_expression("(" * 16 + "MIT" + ")" * 16).expression == "MIT"
    assert parse_license_expression("MIT" + " " * 997).supported
    assert not parse_license_expression(" OR ".join(["gpl 2.0"] * 80)).supported
    parsed = parse_license_expression("gPl  2.0 oR LaTeR AnD (mIt oR IsC)")
    assert parsed.expression == "GPL-2.0-or-later AND (MIT OR ISC)"
    assert parsed.normalized_ids == ("GPL-2.0-or-later", "ISC", "MIT")


def test_precedence_is_not_lost_during_evaluation():
    usage = {"distributed": True}
    assert evaluate_target_expression(PROPRIETARY, "MIT OR Apache-2.0 AND GPL-2.0-only", usage)["chosen_branch"] == "MIT"
    assert evaluate_target_expression(PROPRIETARY, "(MIT OR Apache-2.0) AND GPL-2.0-only", usage)["status"] == "INCOMPATIBLE"
    assert evaluate_target_expression("MIT", "MIT AND (Apache-2.0 OR GPL-2.0-only)", usage)["chosen_branch"] == "Apache-2.0 AND MIT"
    assert evaluate_target_expression(None, "(Apache-2.0 OR GPL-3.0-only) AND GPL-2.0-only", usage)["rule_id"] == "COMPAT-SELF-INCOMPATIBLE-AND"
    assert evaluate_target_expression(None, "MIT OR Apache-2.0 AND GPL-2.0-only", usage)["status"] == "UNKNOWN"


@pytest.mark.parametrize(("term","target","unmodified"), [
    ("Apache-2.0 WITH LLVM-exception", "GPL-2.0-only", "CONDITIONAL"),
    ("GPL-2.0-only WITH Classpath-exception-2.0", PROPRIETARY, "REVIEW_REQUIRED"),
    ("GPL-3.0-only WITH GCC-exception-3.1", PROPRIETARY, "REVIEW_REQUIRED"),
    ("LGPL-3.0-only WITH LGPL-3.0-linking-exception", PROPRIETARY, "REVIEW_REQUIRED"),
    ("GPL-3.0-or-later WITH Autoconf-exception-3.0", PROPRIETARY, "REVIEW_REQUIRED"),
    ("GPL-2.0-only WITH Font-exception-2.0", PROPRIETARY, "REVIEW_REQUIRED"),
])
def test_standard_exception_retains_its_identity_and_usage_limits(term, target, unmodified):
    parsed = parse_license_expression(term)
    assert parsed.expression == term and parsed.operators == ("WITH",)
    assert parsed.normalized_ids == (term.split()[0],)
    with pytest.raises(ValueError):
        normalize_target_license(term)
    assert evaluate_target_expression(target, term, {"distributed": True})["status"] == unmodified
    modified = evaluate_target_expression(target, term, {"distributed": True, "modified": True})
    assert (modified["status"], modified["rule_id"]) == ("REVIEW_REQUIRED", "COMPAT-WITH-MODIFIED")


def test_exception_pair_scope_and_symmetry():
    flags = {"distributed": True}
    atom = "Apache-2.0 WITH LLVM-exception"
    assert evaluate_pairwise_expressions(atom, "GPL-2.0-only", flags) == evaluate_pairwise_expressions("GPL-2.0-only", atom, flags)
    assert evaluate_pairwise_expressions(atom, "GPL-2.0-only", flags)["status"] == "CONDITIONAL"
    assert evaluate_pairwise_expressions("Apache-2.0", "GPL-2.0-only", flags)["status"] == "INCOMPATIBLE"
    assert evaluate_target_expression("MIT", "MIT WITH LLVM-exception", flags)["rule_id"] == "COMPAT-WITH-OUT-OF-SCOPE"


@pytest.mark.parametrize("source", ["BUSL-1.1", "BSL-1.1", "SSPL-1.0", "Elastic-2.0"])
def test_source_available_is_never_compatible(source):
    assert evaluate_target_expression("MIT", source, {"distributed": True, "commercial": True})["status"] == "INCOMPATIBLE"
    for target in (PROPRIETARY, "BUSL-1.1", "CC-BY-SA-4.0", None):
        assert evaluate_target_expression(target, source, {"distributed": True})["status"] == "REVIEW_REQUIRED"
    assert evaluate_target_expression("MIT", source, {"network_service": True})["status"] == "REVIEW_REQUIRED"
    assert evaluate_pairwise_expressions(source, "MIT", {"distributed": True})["status"] == "INCOMPATIBLE"


def test_catalog_is_canonical_and_obligations_distinguish_zero_attribution():
    from collections import Counter
    from app.rules import load_ruleset

    rules = load_ruleset()
    assert rules.version == "2026.12.1"
    assert len(SUPPORTED_SPDX) == 40
    assert Counter(license_id for rule in rules.rules for license_id in rule.license_ids) == dict.fromkeys(SUPPORTED_SPDX, 1)
    assert normalize_target_license("BSL-1.1") == "BUSL-1.1" and normalize_target_license("BSL-1.0") == "BSL-1.0"
    assert "BSL-1.1" not in SUPPORTED_SPDX
    for identifier in ("0BSD", "MIT-0"):
        v = evaluate_target_expression("MIT", identifier, {"distributed": True})
        assert v["status"] == "COMPATIBLE" and v["rule_id"] == "COMPAT-ZERO-ATTRIBUTION"
        assert all("保留" not in o for o in v["obligations"])
    for identifier in ("OFL-1.1", "CC-BY-SA-4.0", "EUPL-1.2", "EPL-1.0"):
        assert evaluate_target_expression("MIT", identifier, {"distributed": True})["status"] == "REVIEW_REQUIRED"


def test_over_budget_choices_never_return_a_partial_success():
    names = ["ISC", "BSD-2-Clause", "Zlib", "BSL-1.0", "UPL-1.0", "NCSA", "WTFPL"]
    declaration = " AND ".join(f"(MIT OR {name})" for name in names)
    assert parse_license_expression(declaration).supported
    assert evaluate_target_expression("MIT", declaration, {})["rule_id"] == "COMPAT-EXPRESSION-LIMIT"
    assert evaluate_pairwise_expressions("ISC", declaration, {})["rule_id"] == "PAIR-EXPRESSION-LIMIT"


@pytest.mark.parametrize("target", ["BUSL-1.1", "SSPL-1.0", "Elastic-2.0"])
def test_target_scope_review_preserves_noncommercial_inbound_block(target):
    verdict = evaluate_target_expression(target, "CC-BY-NC-4.0", {"commercial": True})
    assert (verdict["status"], verdict["rule_id"]) == ("INCOMPATIBLE", "COMPAT-CC-BY-NC-COMMERCIAL")


@pytest.mark.parametrize("other", ["OFL-1.1", "EUPL-1.2"])
def test_pairwise_reciprocity_review_preserves_noncommercial_distribution_block(other):
    flags = {"distributed": True}
    for left, right in ((other, "CC-BY-NC-4.0"), ("CC-BY-NC-4.0", other)):
        verdict = evaluate_pairwise_expressions(left, right, flags)
        assert (verdict["status"], verdict["rule_id"]) == ("INCOMPATIBLE", "PAIR-OSI-NONCOMMERCIAL")


@pytest.mark.parametrize("expression,atoms", [
    ("BUSL-1.1", ("BUSL-1.1",)),
    ("CC-BY-NC-4.0 AND (Apache-2.0 WITH LLVM-exception OR OFL-1.1)",
     ("CC-BY-NC-4.0", "Apache-2.0", "OFL-1.1")),
])
def test_general_policy_allow_cannot_erase_a_new_expression_block(expression, atoms):
    from app.policy.engine import evaluate_policy
    from test_task61_policy_waiver import _baseline, _policy, _rule

    facts = _baseline(expression)
    facts["usage"].update(commercial=True, distributed=True)
    original = evaluate_target_expression("MIT", expression, facts["usage"])
    assert original["status"] == "INCOMPATIBLE"
    facts["target_assessments"][0].update(original)
    rules = [_rule(atom, "allow") for atom in atoms]
    decision, = evaluate_policy(facts, policy=_policy(rules))["component_decisions"]
    assert (decision["decision"], decision["policy_source"]) == ("BLOCKED", "baseline")
    assert decision["baseline_rule_id"] == original["rule_id"]
    override = {"ecosystem": "npm", "name": "widget", "version": "1.2.0", "action": "allow",
                "override_id": "reviewed-widget", "rationale": "specific case"}
    approved, = evaluate_policy(facts, policy=_policy(rules, [override]))["component_decisions"]
    assert (approved["decision"], approved["policy_source"]) == ("PASS", "package_override")
    assert approved["baseline_rule_id"] == original["rule_id"] and approved["evidence_ids"] == decision["evidence_ids"]
