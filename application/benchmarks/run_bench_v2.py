#!/usr/bin/env python3
"""Run Bench v2 using the production scanner, material-claims, governance archive and SARIF."""
from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

if __name__ == "__main__":
    sys.dont_write_bytecode = True
APPLICATION = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(APPLICATION))
    sys.path.insert(0, str(APPLICATION / "backend"))

from benchmarks.bench_v2_contract import DEFAULT_MANIFEST, Dataset, bind_evaluations, encoded, external_output, load_dataset
from benchmarks.bench_v2_engine import CriticalSafetyError, PACKAGE, observe


@contextmanager
def _offline():
    """All in-process TestClient threads may use AF_UNIX socketpairs; IP and DNS are forbidden."""
    denied = []

    def reject(*args, **kwargs):
        denied.append("network_request")
        raise CriticalSafetyError("A0 attempted networking")

    def guard(method):
        def guarded(sock, *args, **kwargs):
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                reject()
            return method(sock, *args, **kwargs)
        return guarded

    with ExitStack() as stack:
        for name in ("connect", "connect_ex", "bind", "sendto", "sendmsg"):
            method = getattr(socket.socket, name, None)
            if method is not None:
                stack.enter_context(patch.object(socket.socket, name, guard(method)))
        for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
            stack.enter_context(patch.object(socket, name, reject))
        yield
        if denied:
            raise CriticalSafetyError("A0 attempted networking")


def collect_case(manifest_path, case_id, scratch_dir):
    """Collect one real, non-gold-informed observation in a fresh external private account."""
    dataset = manifest_path if isinstance(manifest_path, Dataset) else load_dataset(manifest_path)
    if case_id not in dataset.sources:
        raise ValueError("unknown benchmark case")
    work = Path(scratch_dir).resolve(strict=True)
    if (not work.is_dir() or work.is_relative_to(PACKAGE) or work.is_relative_to(dataset.path.parent)):
        raise ValueError("case scratch must be outside the project and corpus")
    with TemporaryDirectory(prefix="bench-case-", dir=work) as dirs, _offline():
        start = perf_counter_ns()
        row = observe(dataset, case_id, Path(dirs))
        row["elapsed_ms"] = round((perf_counter_ns() - start) / 1_000_000, 3)
        return row


def system_revision():
    """Digest exact execution inputs without depending on a worktree or Git history."""
    files = set((APPLICATION / "backend/app").rglob("*.py"))
    files.update(p for p in (APPLICATION / "rules").rglob("*") if p.is_file())
    files.update(p for p in (APPLICATION / "schemas").rglob("*.json"))
    files.update([Path(__file__).resolve(), APPLICATION/"benchmarks/bench_v2_contract.py",
                  APPLICATION/"benchmarks/bench_v2_engine.py", APPLICATION/"benchmarks/bench_v2/fixtures.py",
                  PACKAGE/"deployment/requirements.lock", PACKAGE/"VERSION.json"])
    identities = {p.relative_to(PACKAGE).as_posix(): sha256(p.read_bytes()).hexdigest() for p in sorted(files)}
    return "sha256:" + sha256(encoded(identities)).hexdigest()


def _match(check, observed):
    field = check["field"]
    if field not in observed:
        raise ValueError("unsupported gold field: " + field)
    left, right = observed[field], check["value"]
    op = check["op"]
    if op == "equals":
        return type(left) is type(right) and left == right
    if op in ("contains", "not_contains") and isinstance(left, list):
        matches = any(type(v) is type(right) and v == right for v in left)
        return matches if op == "contains" else not matches
    raise ValueError("unsupported assertion: " + field + "/" + op)


def _score(row, checks):
    obs = row["observations"]
    expected_root_conflict = any(c["field"] == "root_conflict" and c["op"] == "equals" and c["value"] is True
                                 for c in checks)
    verdicts = []
    for check in checks:
        available = not (check["field"] == "claim_states" and obs.get("subject_found") is False)
        ok = available and _match(check, obs)
        verdicts.append({**check, "available": available, "actual": obs[check["field"]], "matched": ok})
        if not available:
            continue
        if not ok:
            field, op, value = check["field"], check["op"], check["value"]
            missing_conflict_channel = (expected_root_conflict and obs.get("root_conflict") is True
                and op == "contains" and (
                    (field == "sarif_rules" and value == "OG-ROOT-SPDX-CONFLICT")
                    or (field == "claim_states" and value == "COUNTER_EVIDENCE" and obs.get("subject_found") is True
                        and row.get("a0", {}).get("material_upload_status") == 201)
                ))
            if (missing_conflict_channel or check.get("critical") is True or (field == "root_conflict" and value is True)
                    or (field == "archive_rejected" and value is True)
                    or (field == "immutable" and value is True)
                    or (field == "claim_states" and op == "not_contains" and value == "SUPPORT")
                    or (field in ("policy_before", "policy_revoked") and value == "BLOCKED" and obs[field] in ("PASS", "WAIVED"))):
                raise CriticalSafetyError("violated mandatory assertion: " + field)
    return verdicts


def ratio(n, d):
    return {"numerator": n, "denominator": d, "value": n/d if d else None}


def _ratio_checks(rows, predicate):
    selected = [c for r in rows for c in r["checks"] if predicate(c)]
    return ratio(sum(c["matched"] for c in selected), len(selected))


def _metrics(rows):
    """Case accuracy is exact match. Detection recall uses only independently labelled positive checks."""
    def support_label(row):
        return any(c["field"]=="claim_states" and c["value"]=="SUPPORT" and c["op"]=="contains" for c in row["checks"])
    known_support = [r for r in rows if any(c["field"]=="claim_states" and c["value"]=="SUPPORT" for c in r["checks"])]
    predicted_support = [r for r in known_support if "SUPPORT" in r["observations"]["claim_states"]]
    uncertain = [r for r in rows if any(c["field"]=="claim_states" and c["op"]=="contains" and c["value"]=="UNKNOWN"
                                        for c in r["checks"])]
    times = sorted(r["elapsed_ms"] for r in rows)
    def percentile(q):
        return times[max(0, math.ceil(q*len(times))-1)] if times else None
    return {"case_count":len(rows), "exact_case_accuracy":ratio(sum(r["matched"] for r in rows),len(rows)),
            "assertion_accuracy":_ratio_checks(rows,lambda c: True),
            "conditional_support_precision":ratio(sum(support_label(r) for r in predicted_support),len(predicted_support)),
            "unknown_conservative_rate":ratio(sum("UNKNOWN" in r["observations"]["claim_states"] and
                            "SUPPORT" not in r["observations"]["claim_states"] for r in uncertain),len(uncertain)),
            "dependency_conflict_recall":_ratio_checks(rows,lambda c:c["field"]=="version_conflict" and c["value"] is True),
            "policy_detection_recall":_ratio_checks(rows,lambda c:c["field"] in ("policy_before","policy_after","policy_revoked")
                                                     and c["value"] in ("BLOCKED","WAIVED")),
            "sarif_rule_recall":_ratio_checks(rows,lambda c:c["field"]=="sarif_rules" and c["op"]=="contains"),
            "p50_ms":percentile(.5), "p95_ms":percentile(.95)}


def _summary(rows, dataset):
    primary = [r for r in rows if not r["calibration"]]
    splits = {}
    for split in ("dev","holdout"):
        selected = [r for r in rows if r["split"] == split]
        if selected:
            splits[split] = {"executed":len(selected), **_metrics([r for r in selected if not r["calibration"]]),
                             "calibration_separate":_metrics([r for r in selected if r["calibration"]])}
    return {"schema_version":"openguard-bench-v2-a0/1","status":"COMPLETE" if all(r["matched"] for r in rows)
            else "COMPLETE_WITH_MISMATCHES", "case_count":len(rows), "critical_safety_errors":0, "live_ollama_calls":0,
            "evidence_tier":"development", "holdout_audit":dataset.holdout_audit, "splits":splits,
            "overall_excluding_calibration":_metrics(primary),"calibration_separate":_metrics([r for r in rows if r["calibration"]]),
            "groups":{group:_metrics([r for r in primary if r["group"]==group]) for group in sorted({r["group"] for r in primary})},
            "ecosystems":{e:_metrics([r for r in primary if r["ecosystem"]==e]) for e in sorted({r["ecosystem"] for r in primary})},
            "case_accuracy_unit":"all declared assertions for one case; label source is the frozen development oracle",
            "rate_unit":"SUPPORT precision and UNKNOWN conservatism by labelled subject/case; detection by eligible positive assertion",
            "latency_unit":"wall-clock milliseconds, per-case engine pipeline, nearest-rank percentiles"}


def run(manifest_path, output_dir, split="all"):
    dataset = load_dataset(manifest_path)
    out = external_output(output_dir, manifest_path=dataset.path)
    if split not in ("all","dev","holdout"):
        raise ValueError("invalid split")
    cases = [c for c in dataset.manifest["cases"] if c["included"] and split in ("all",c["split"])]
    if not cases:
        raise ValueError("empty split")
    started = datetime.now(timezone.utc).isoformat()
    rows = []
    current = None
    with (out/"contexts.jsonl").open("x",encoding="utf8") as contexts:
        try:
            for case in cases:
                current=case["case_id"]
                result=collect_case(dataset,current,out)
                checks=_score(result,dataset.gold[current])
                source=dataset.sources[current]
                row={"case_id":current, "split":case["split"],"family_id":case["family_id"],
                     "content_sha256":case["content_sha256"], "ecosystem":result["ecosystem"],
                     "group":source["group"],"calibration":bool(source.get("calibration")),
                     "elapsed_ms":result["elapsed_ms"],"observations":result["observations"],
                     "a0":{k:v for k,v in result["a0"].items() if k!="materials"},
                     "checks":checks,"matched":all(c["matched"] for c in checks)}
                rows.append(row)
                contexts.write(json.dumps({k:result[k] for k in ("case_id","ecosystem","subject","context","context_error","context_producer_error","context_scope_checks","a0")},
                                          ensure_ascii=False,sort_keys=True)+"\n")
        except Exception as exc:
            (out/"predictions.json").write_bytes(encoded(rows))
            (out/"summary.json").write_bytes(encoded({"status":"FAIL","case_id":current,"completed_cases":len(rows),
                "critical_safety_errors":int(isinstance(exc,CriticalSafetyError)),"error_type":type(exc).__name__,
                "live_ollama_calls":0}))
            raise
    metrics=_summary(rows,dataset)
    metrics["input_manifest_sha256"]=dataset.manifest_sha256
    config={"split":split,"started_at":started,"finished_at":datetime.now(timezone.utc).isoformat(),
            "system_revision":system_revision(),"human_review":"pending","execution_mode":"OFFLINE_PRODUCTION_RULES",
            "live_ollama_calls":0}
    (out/"predictions.json").write_bytes(encoded(rows))
    (out/"summary.json").write_bytes(encoded(metrics))
    bind_evaluations(dataset,out,config,rows,metrics)
    return metrics


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--manifest",type=Path,default=DEFAULT_MANIFEST)
    cli.add_argument("--output-dir",type=Path,required=True)
    cli.add_argument("--split",choices=("all","dev","holdout"),default="all")
    args=cli.parse_args()
    try:
        metrics=run(args.manifest,args.output_dir,args.split)
    except (ValueError,OSError,RuntimeError) as exc:
        print("Bench v2 failed:",type(exc).__name__,str(exc),file=sys.stderr)
        return 1
    print(json.dumps({k:metrics[k] for k in ("status","case_count","critical_safety_errors","live_ollama_calls")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
