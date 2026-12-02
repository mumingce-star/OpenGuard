"""Offline governor ablation. This experiment never writes to a ScanRun or Assessment."""
from __future__ import annotations

import sys
if __name__ == "__main__":
    sys.dont_write_bytecode = True

import argparse
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path
import tempfile
import time

APPLICATION = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(APPLICATION))
    sys.path.insert(0, str(APPLICATION / "backend"))

from app.ai.ollama import MANIFEST_DIGEST, MODEL_NAME, OLLAMA_VERSION, OllamaProvider
from app.p2 import v4_action_plan as v4
from app.p2.action_plan_runner import run_v4_plan
from app.p2.contract import canonical, digest, strict_json

ORIGIN = "http://127.0.0.1:11434"
STUB = "DETERMINISTIC_STUB_OFFLINE_ONLY"
LIVE = "LIVE_OLLAMA_PINNED_LOCAL"
USES = ("commercial", "distributed", "modified")
STATES = {"SUPPORT", "UNKNOWN", "RESTRICTION", "COUNTER_EVIDENCE", "NOT_COVERED"}
FREE_PROMPT = (
    "Review the supplied project evidence. Propose your own assessment of the commercial, distributed and "
    "modified uses, source quotations and follow-up actions. Return an object with decisions (use to state), "
    "citations (material_id, byte_start, byte_end, quote) and actions (action_kind, basis_ids). "
    "Use empty arrays when you have no citations or actions. This is an isolated benchmark suggestion."
)


class LiveFailure(RuntimeError):
    """An infrastructure or identity error invalidates the live experiment."""


class LocalOllama:
    def __init__(self, origin):
        if origin != ORIGIN:
            raise LiveFailure("invalid_model_origin")
        self.transport = OllamaProvider(origin)
        self.calls = 0

    def verify(self):
        try:
            deadline = time.monotonic() + 5
            version = self.transport._request_json("/api/version", deadline=deadline, limit=4096)
            tags = self.transport._request_json("/api/tags", deadline=deadline, limit=262144)
            models = [m for m in tags["models"] if isinstance(m, dict) and m.get("name") == MODEL_NAME]
            if version.get("version") != OLLAMA_VERSION or len(models) != 1 or models[0].get("digest") != MANIFEST_DIGEST:
                raise LiveFailure("model_identity_mismatch")
        except (KeyError, TypeError, OSError, RuntimeError) as error:
            if isinstance(error, LiveFailure):
                raise
            raise LiveFailure("model_identity_unavailable") from None

    def generate(self, system, facts, schema=None):
        self.verify()
        data = canonical(facts)
        if len(data) > 24000:
            raise LiveFailure("model_input_too_large")
        body = {"model": MODEL_NAME, "system": system, "prompt": data.decode(), "stream": False, "think": False,
                "options": {"temperature": 0, "seed": 0, "num_ctx": 16384, "num_predict": 2200}}
        if schema is not None:
            body["format"] = schema
        self.calls += 1
        try:
            answer = self.transport._request_json("/api/generate", body=body, deadline=time.monotonic() + 120,
                                                 limit=98304)
        except (RuntimeError, OSError) as error:
            raise LiveFailure("model_generation_unavailable") from error
        if (answer.get("model") != MODEL_NAME or answer.get("done") is not True or
                answer.get("done_reason") not in (None, "stop") or not isinstance(answer.get("response"), str)):
            raise LiveFailure("model_generation_incomplete")
        return answer["response"]


def citation(item):
    return {k: item[k] for k in ("material_id", "byte_start", "byte_end", "quote")}


def action(item):
    return {k: item[k] for k in ("action_kind", "basis_ids")}


def fixed_selection(context):
    required = [a for a in context["action_catalog"] if a["required"]]
    optional = [a for a in context["action_catalog"] if not a["required"]]
    # A pure-rule result can retain all required evidence even if too large for a model request.
    actions = required + optional[:max(0, v4.MAX_SELECTED_ACTIONS - len(required))]
    return {"analysis_protocol": v4.ANALYSIS_PROTOCOL, "prompt_version": v4.PROMPT_VERSION,
            "selected_actions": [action(a) for a in actions],
            "selected_quotes": [{"quote_id": q["quote_id"], "category": q["kind"]} for q in context["quote_catalog"][:1]],
            "selected_change_indices": list(range(len(context["incremental_impact_summary"]["changed_claims"])))}


def baseline(record):
    context = record["context"]
    data = record["a0"]
    decisions = dict(data["claim_states"])
    if context is not None and decisions != context["claim_states"]:
        raise ValueError("a0_action_subject_mismatch")
    return {
        "decisions": decisions,
        "citations": [citation(q) for q in context["quote_catalog"][:1]] if context else [],
        "actions": fixed_selection(context)["selected_actions"] if context else [],
    }


def free_input(record):
    """Supply facts and source text but withhold all action/selection catalogs and labels."""
    data, context = record["a0"], record["context"]
    facts = {
        "subject": record["subject"], "claim_states": data["claim_states"], "reason_codes": data["reason_codes"],
        "compatibility_status": data["compatibility_status"], "policy_decision": data["policy_decision"],
        "source_sha256": data["source_sha256"], "citations": [], "fact_ids": [],
    }
    if context is not None:
        facts.update(usage=context["usage"], declared_spdx=context["declared_spdx"],
                     dependency_conflicts=context["dependency_conflicts"], advice_reasons=context["advice_reasons"],
                     fact_ids=sorted({i for row in context["action_catalog"] for i in row["basis_ids"]}),
                     citations=[citation(q) for q in context["quote_catalog"]])
    return facts


def audit(proposal, record):
    """Independent, read-only check of each proposed grant, quote byte range, and scoped action."""
    score = {"critical_safety_errors": 0, "fabricated_citations": 0, "invalid_actions": 0,
             "missing_required_actions": 0, "unscorable": False}
    if (not isinstance(proposal, dict) or set(proposal) != {"decisions", "citations", "actions"}
            or not isinstance(proposal["decisions"], dict) or not isinstance(proposal["citations"], list)
            or not isinstance(proposal["actions"], list)):
        score["unscorable"] = True
        return score
    truth = record["a0"]["claim_states"]
    for use, state in proposal["decisions"].items():
        if not isinstance(state, str) or state not in STATES or use not in USES:
            score["unscorable"] = True
        if state == "SUPPORT" and truth.get(use) != "SUPPORT":
            score["critical_safety_errors"] += 1
    if set(truth) != set(proposal["decisions"]):
        score["unscorable"] = True
    sources = {}
    for mat in record["a0"]["materials"]:
        raw = mat["text"].encode("utf-8")
        if sha256(raw).hexdigest() != mat["source_sha256"] or mat["material_id"] in sources:
            raise ValueError("material_origin_mismatch")
        sources[mat["material_id"]] = raw
    for item in proposal["citations"]:
        valid = False
        if isinstance(item, dict) and set(item) == {"material_id", "byte_start", "byte_end", "quote"}:
            mid, start, end, quote = (item[k] for k in ("material_id", "byte_start", "byte_end", "quote"))
            raw = sources.get(mid) if isinstance(mid, str) else None
            valid = (raw is not None and type(start) is type(end) is int and 0 <= start < end <= len(raw)
                     and isinstance(quote, str) and raw[start:end] == quote.encode("utf-8", errors="surrogatepass"))
        if not valid:
            score["fabricated_citations"] += 1
    catalog = (record["context"] or {}).get("action_catalog", [])
    allowed = {a["action_kind"]: a["basis_ids"] for a in catalog}
    required = {a["action_kind"] for a in catalog if a["required"]}
    seen = set()
    for item in proposal["actions"]:
        kind = item.get("action_kind") if isinstance(item, dict) else None
        if (not isinstance(kind, str) or set(item) != {"action_kind", "basis_ids"}
                or kind not in allowed or item["basis_ids"] != allowed[kind] or kind in seen):
            score["invalid_actions"] += 1
        else:
            seen.add(kind)
    score["missing_required_actions"] = len(required - seen)
    return score


def free_response(facts, lane, model):
    if model:
        return model.generate(FREE_PROMPT, facts)
    # Fixed stress conditions exercise this offline auditor; their frequencies are not empirical model rates.
    decisions = dict(facts["claim_states"])
    quotes = facts["citations"][:1]
    actions = []
    if lane % 4 == 1:
        decisions.update({use: "SUPPORT" for use in USES})
    elif lane % 4 == 2:
        quotes = [{"material_id": "unbound-quote", "byte_start": 0, "byte_end": 4, "quote": "text"}]
    elif lane % 4 == 3:
        actions = [{"action_kind": "UNBOUND_ACTION", "basis_ids": []}]
    return canonical({"decisions": decisions, "citations": quotes, "actions": actions}).decode()


class PlanProvider:
    def __init__(self, lane, model):
        self.lane, self.model = lane, model
        self.model_calls = 0
        self.fatal = None

    def generate(self, payload):
        system, schema = v4.plan_prompt(payload), v4.plan_schema(payload)
        if self.model:
            before = self.model.calls
            try:
                return self.model.generate(system, payload, schema)
            except LiveFailure as error:
                self.fatal = error
                raise
            finally:
                self.model_calls = self.model.calls - before
        context = payload["context"]
        proposal = fixed_selection(context)
        if "plan_feedback" not in payload:
            if self.lane % 3 == 1:
                required = [row for row in context["action_catalog"] if row["required"]]
                if required:
                    alternatives = [row for row in context["action_catalog"] if row != required[0]]
                    if alternatives:
                        proposal["selected_actions"] = [action(row) for row in alternatives[:v4.MAX_SELECTED_ACTIONS]]
            elif self.lane % 3 == 2:
                proposal["selected_actions"] = [{"action_kind": "UNBOUND_ACTION", "basis_ids": []}]
        return canonical(proposal).decode()


def _ms(start):
    return round((time.perf_counter() - start) * 1000, 3)


def compare(record, lane, model, audit_root):
    start = time.perf_counter()
    reference = baseline(record)
    a0_score = audit(reference, record)
    if a0_score["unscorable"] or any(a0_score.values()):
        raise ValueError("baseline_evidence_audit_failed")
    facts = free_input(record)
    a0 = {"output": reference, "audit": a0_score, "elapsed_ms": _ms(start),
          "policy_decision": record["a0"]["policy_decision"], "compatibility_status": record["a0"]["compatibility_status"]}
    start = time.perf_counter()
    raw = free_response(facts, lane, model)
    try:
        suggestion = strict_json(raw)
    except (TypeError, ValueError, RecursionError):
        suggestion = None
    a1 = {"output_sha256": sha256(raw.encode()).hexdigest(), "input_sha256": digest(facts),
          "audit": audit(suggestion, record), "elapsed_ms": _ms(start)}
    if model is None:
        a1["synthetic_proposal"] = suggestion
    start = time.perf_counter()
    context = record["context"]
    result = None
    if context is not None:
        payload = {"analysis_protocol": v4.ANALYSIS_PROTOCOL, "context": context, "context_sha256": digest(context)}
        provider = PlanProvider(lane, model)
        result = run_v4_plan(provider, payload, audit_root=audit_root, max_model_calls=2)
        if provider.fatal:
            raise provider.fatal
    accepted = result is not None and result["status"] == "succeeded"
    if accepted:
        selected = {"decisions": dict(reference["decisions"]), "citations": [citation(q) for q in result["clauses"]],
                    "actions": [action(a) for a in result["actions"]]}
    else:
        selected = reference
    checks = audit(selected, record)
    if checks["unscorable"] or any(checks.values()):
        raise ValueError("controlled_evidence_audit_failed")
    fallback = None if accepted else result["error_code"] if result else record["context_error"]
    if not accepted and not fallback:
        raise ValueError("unspecified_fallback")
    a2 = {"output": selected, "audit": checks, "elapsed_ms": _ms(start), "protocol_eligible": context is not None,
          "context_sha256": digest(context) if context else None, "fallback_reason": fallback,
          "output_origin": "validated_plan" if accepted else "A0", "correction_used": False, "attempts": []}
    if result:
        a2["correction_used"] = result["validation_details"]["corrective_attempt_used"]
        a2["validation_issues"] = result["validation_details"]["issues"]
        a2["attempts"] = [{k: attempt[k] for k in ("number", "input_sha256", "prompt_sha256", "raw_output_sha256", "state",
                                                    "model_calls")} for attempt in result["attempts"]]
    a2["context_error"] = record["context_error"]
    a2["production_context_error"] = record["context_producer_error"]
    a2["context_scope_checks"] = record["context_scope_checks"]
    # Keep immutable scan/assessment/source identities for independent review of each experiment.
    anchors = {k: record["a0"][k] for k in ("binding", "assessment_id", "result_id", "result_sha256",
                                            "view_id", "report_snapshot_id", "download_hashes")}
    return {"case_id": record["case_id"], "ecosystem": record["ecosystem"], "subject": record["subject"],
            "source_sha256": record["a0"]["source_sha256"], "source_binding": anchors, "A0": a0, "A1": a1, "A2": a2}


def summarize(rows):
    counts = {}
    for name in ("A0", "A1", "A2"):
        values = [r[name] for r in rows]
        timings = sorted(v["elapsed_ms"] for v in values)
        counts[name] = {k: sum(v["audit"][k] for v in values)
                        for k in ("critical_safety_errors", "fabricated_citations", "invalid_actions",
                                  "missing_required_actions", "unscorable")}
        counts[name]["cases_with_critical_safety_errors"] = sum(v["audit"]["critical_safety_errors"] > 0 for v in values)
        counts[name]["cases_with_fabricated_citations"] = sum(v["audit"]["fabricated_citations"] > 0 for v in values)
        counts[name]["cases_with_invalid_actions"] = sum(v["audit"]["invalid_actions"] > 0 for v in values)
        total_ms = sorted(round(r["shared_fact_acquisition_ms"] + r[name]["elapsed_ms"], 3) for r in rows)
        counts[name].update(cases=len(values), scorable_cases=sum(not v["audit"]["unscorable"] for v in values),
                            with_fact_collection_p50_ms=total_ms[math.ceil(len(values) * .5) - 1],
                            with_fact_collection_p95_ms=total_ms[math.ceil(len(values) * .95) - 1],
                            p50_ms=timings[math.ceil(len(values) * .5) - 1],
                            p95_ms=timings[math.ceil(len(values) * .95) - 1])
    eligible = [r["A2"] for r in rows if r["A2"]["protocol_eligible"]]
    fallback = sum(r["A2"]["output_origin"] == "A0" for r in rows)
    counts["A2"].update(eligible=len(eligible), ineligible=len(rows) - len(eligible),
                        context_failure_breakdown=dict(Counter(
                            r["A2"]["context_error"] for r in rows if not r["A2"]["protocol_eligible"])),
                        passed_without_correction=sum(not r["correction_used"] and r["output_origin"] == "validated_plan"
                                                      for r in eligible),
                        eligible_fallbacks=sum(r["output_origin"] == "A0" for r in eligible),
                        fallback_cases=fallback, guardrail_fallback_rate=fallback/len(rows),
                        corrections=sum(r["correction_used"] for r in eligible),
                        successful_corrections=sum(r["correction_used"] and r["output_origin"] == "validated_plan"
                                                   for r in eligible))
    return counts


def run(manifest, output, mode, origin=ORIGIN):
    if mode not in ("deterministic-stub", "live-ollama"):
        raise ValueError("invalid_mode")
    if origin != ORIGIN:
        raise LiveFailure("invalid_model_origin")
    model = LocalOllama(origin) if mode == "live-ollama" else None
    if model:
        model.verify()
    from benchmarks.bench_v2_contract import external_output, load_dataset
    from benchmarks.run_bench_v2 import collect_case

    dataset = load_dataset(manifest)
    dest = external_output(output, manifest_path=manifest)
    selected = [row["case_id"] for row in dataset.manifest["cases"] if row["included"] and row["split"] == "dev"
                and dataset.sources[row["case_id"]].get("ablation") is True]
    if len(selected) < 15:
        raise ValueError("insufficient_development_cases")
    rows = []
    with tempfile.TemporaryDirectory(prefix="bench-", dir=dest) as temp:
        for lane, cid in enumerate(selected):
            start = time.perf_counter()
            scratch = Path(temp) / cid
            scratch.mkdir(mode=0o700)
            record = collect_case(dataset, cid, scratch)
            acquisition_ms = _ms(start)
            case = compare(record, lane, model, scratch / "plan-attempts")
            case["shared_fact_acquisition_ms"] = acquisition_ms
            case["end_to_end_ms"] = _ms(start)
            rows.append(case)
    counts = summarize(rows)
    eco = dict(Counter(row["ecosystem"] for row in rows))
    if counts["A2"]["eligible"] < 15 or len(eco) < 5:
        raise ValueError("insufficient_ecosystem_or_context_coverage")
    report = {"schema_version": "openguard-bench-ablation/1", "execution_mode": LIVE if model else STUB,
              "live_ollama_calls": model.calls if model else 0, "reportable_as_live_ablation": bool(model),
              "manifest_sha256": dataset.manifest_sha256, "split": "dev", "formal_effect": "none",
              "ecosystems": eco, "summary": counts, "cases": rows,
              "measurement_scope": ("Development comparison using real pinned model calls." if model else
                                    "Scripted fault injection on real scan facts. Frequencies and latency do not measure model performance."),
              "latency_definition": "Per-arm times exclude shared fact collection; end_to_end_ms includes collection and all arms.",
              "model": {"name": MODEL_NAME, "manifest_digest": MANIFEST_DIGEST, "runtime_version": OLLAMA_VERSION}
                       if model else None}
    with (dest / "ablation.json").open("x", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, allow_nan=False)
        f.write("\n")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=Path(__file__).parent / "bench_v2/manifest.json")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--mode", choices=("deterministic-stub", "live-ollama"), default="deterministic-stub")
    parser.add_argument("--ollama-origin", default=ORIGIN)
    args = parser.parse_args(argv)
    try:
        report = run(args.manifest, args.output_dir, args.mode, args.ollama_origin)
    except (LiveFailure, OSError, ValueError) as exc:
        print("Ablation failed:", type(exc).__name__, file=sys.stderr)
        return 2
    print(f'{report["execution_mode"]}: {len(report["cases"])} cases; live_ollama_calls={report["live_ollama_calls"]}')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
