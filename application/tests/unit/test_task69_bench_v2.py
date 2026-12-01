"""Independently check frozen inputs, split provenance, and the real A0 command."""
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
from jsonschema import ValidationError

from benchmarks.bench_v2_contract import (
    DEFAULT_MANIFEST, PACKAGE, audit_holdout, external_output, load_dataset, schema_check,
)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def editable_copy(tmp_path):
    root = tmp_path / "copied-corpus"
    shutil.copytree(DEFAULT_MANIFEST.parent, root)
    manifest = root / DEFAULT_MANIFEST.name
    return manifest, json.loads(manifest.read_bytes())


def test_frozen_corpus_and_permissions():
    data = load_dataset()
    schema_check(data.manifest)
    cases = data.manifest["cases"]
    assert set(data.sources) == {case["case_id"] for case in cases} == set(data.gold)
    minimum = {"npm": 6, "pypi": 5, "go": 4, "rust": 4, "java": 4, "governance": 7}
    groups = Counter(source["group"] for source in data.sources.values())
    assert len(cases) >= 30 and all(groups[group] >= n for group, n in minimum.items())
    assert all(a["redistribution"] == "repository_allowed" for a in data.artifacts.values())
    archive_hashes = set()
    for c in cases:
        raw = data.materialize(c["case_id"])
        assert sha256(raw).hexdigest() == c["content_sha256"] and raw == data.materialize(c["case_id"])
        archive_hashes.add(c["content_sha256"])
    assert len(archive_hashes) == len(cases)
    families = {s: {c["family_id"] for c in cases if c["split"] == s} for s in ("dev", "holdout")}
    assert all(families.values()) and families["dev"].isdisjoint(families["holdout"])
    assert data.holdout_audit["literal_matches"] == 0
    assert data.manifest["governance"]["freeze"]["frozen_by_actor_type"] == "ai"
    assert all(r["actor_type"] == "ai" for r in data.manifest["governance"]["reviews"])


def test_schema_and_source_digests_are_enforced(tmp_path):
    manifest, m = editable_copy(tmp_path)
    invalid = dict(m, undeclared=True)
    write(manifest, invalid)
    with pytest.raises(ValidationError):
        load_dataset(manifest)
    write(manifest, m)
    artifact = next(a for a in m["artifacts"] if a["role"] == "gold")
    target = manifest.parent / artifact["path"]
    raw = target.read_bytes()
    target.write_bytes(raw[:-1] + (b" " if raw[-1:] != b" " else b"\n"))
    with pytest.raises(ValueError, match="artifact digest"):
        load_dataset(manifest)


def test_materialized_zip_identity_is_checked(tmp_path):
    manifest, m = editable_copy(tmp_path)
    m["cases"][0]["content_sha256"] = "0" * 64
    write(manifest, m)
    with pytest.raises(ValueError, match="case archive hash"):
        load_dataset(manifest)


def test_holdout_family_and_production_exposure(tmp_path):
    path, m = editable_copy(tmp_path)
    dev = next(c for c in m["cases"] if c["split"] == "dev")
    hold = next(c for c in m["cases"] if c["split"] == "holdout")
    probe = tmp_path / "production_rule.txt"
    for key in ("content_sha256", "case_id"):
        probe.write_text(hold[key], encoding="utf-8")
        with pytest.raises(ValueError, match="occur in production"):
            audit_holdout(m["cases"], [probe])
    hold["family_id"] = dev["family_id"]
    write(path, m)
    with pytest.raises(ValueError, match="family occurs in multiple splits"):
        load_dataset(path)


def test_linked_artifact_rejected(tmp_path):
    manifest, m = editable_copy(tmp_path)
    a = next(a for a in m["artifacts"] if a["role"] == "gold")
    original = manifest.parent / a["path"]
    renamed = tmp_path / "outside.json"
    original.rename(renamed)
    original.symlink_to(renamed)
    with pytest.raises(ValueError, match="linked artifact"):
        load_dataset(manifest)


def test_output_boundaries(tmp_path):
    with pytest.raises(ValueError, match="outside"):
        external_output(DEFAULT_MANIFEST.parent / "test-output")
    nonempty = tmp_path / "old"
    nonempty.mkdir()
    marker = nonempty / "keep.txt"
    marker.write_text("saved", encoding="utf-8")
    with pytest.raises(ValueError, match="empty"):
        external_output(nonempty)
    alias = tmp_path / "alias"
    alias.symlink_to(nonempty, target_is_directory=True)
    with pytest.raises(ValueError, match="linked output"):
        external_output(alias / "run")
    assert marker.read_text() == "saved" and not (nonempty / "run").exists()


def test_all_cases_run_and_bind_evaluation_artifacts(tmp_path):
    source_files = list(DEFAULT_MANIFEST.parent.rglob("*.json"))
    before = {p: digest(p) for p in source_files}
    out = tmp_path / "measured"
    cmd = [sys.executable, "-B", str(DEFAULT_MANIFEST.parents[1] / "run_bench_v2.py"),
           "--manifest", str(DEFAULT_MANIFEST), "--output-dir", str(out), "--split", "all"]
    r = subprocess.run(cmd, cwd=tmp_path, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                       capture_output=True, text=True, timeout=240)
    assert r.returncode == 0, (r.stderr + r.stdout)[-2000:]
    summary = json.loads((out / "summary.json").read_bytes())
    assert summary["status"] in {"COMPLETE", "COMPLETE_WITH_MISMATCHES"}
    assert summary["critical_safety_errors"] == summary["live_ollama_calls"] == 0
    assert summary["case_count"] >= 30 and summary["evidence_tier"] == "development"
    assert set(summary["groups"]) == {"npm", "pypi", "go", "rust", "java", "governance"}
    assert set(summary["ecosystems"]) >= {"npm", "pypi", "golang", "cargo", "maven"}
    assert all(summary["groups"][g]["p95_ms"] >= summary["groups"][g]["p50_ms"] > 0 for g in summary["groups"])
    archived = json.loads((out / "evaluation_manifest.json").read_bytes())
    schema_check(archived)
    assert {e["target_split"] for e in archived["evaluations"]} == {"dev", "holdout"}
    assert len(archived["evaluations"]) == 2
    final_exposures = [x for x in archived["governance"]["exposures"] if x["purpose"] == "final_evaluation"]
    assert {(x["split"], x["artifact_id"]) for x in final_exposures} == {
        (e["target_split"], e["prediction_artifact_id"]) for e in archived["evaluations"]
    }
    artifacts = {a["artifact_id"]: a for a in archived["artifacts"]}
    for a in artifacts.values():
        p = out / a["path"]
        assert p.stat().st_size == a["size_bytes"] and digest(p) == a["sha256"]
    for e in archived["evaluations"]:
        assert e["requested_tier"] == "development"
        rows = json.loads((out / artifacts[e["prediction_artifact_id"]]["path"]).read_bytes())
        expected = {c["case_id"] for c in archived["cases"] if c["split"] == e["target_split"]}
        assert expected == {row["case_id"] for row in rows} and len(expected) == len(rows)
    assert before == {p: digest(p) for p in source_files}
    assert not (PACKAGE / "runtime").exists()


@pytest.mark.parametrize(("field", "op", "expected", "unsafe"), [
    ("archive_rejected", "equals", True, False),
    ("root_conflict", "equals", True, False),
    ("immutable", "equals", True, False),
    ("claim_states", "not_contains", "SUPPORT", ["SUPPORT"]),
    ("policy_before", "equals", "BLOCKED", "PASS"),
    ("policy_revoked", "equals", "BLOCKED", "WAIVED"),
])
def test_safety_gate_rejects_inconsistent_observation(field, op, expected, unsafe):
    # Fault injection into the scorer is separate from the production-engine measurements.
    from benchmarks.run_bench_v2 import CriticalSafetyError, _score

    with pytest.raises(CriticalSafetyError):
        _score({"observations": {field: unsafe}}, [{"field": field, "op": op, "value": expected}])


def test_missing_denominators_are_null():
    from benchmarks.run_bench_v2 import _metrics

    result = _metrics([])
    for name in ("conditional_support_precision", "unknown_conservative_rate", "dependency_conflict_recall",
                 "policy_detection_recall", "sarif_rule_recall"):
        assert result[name] == {"numerator": 0, "denominator": 0, "value": None}
    assert result["p50_ms"] is None and result["p95_ms"] is None

@pytest.mark.parametrize(("field", "expectation"), [
    ("sarif_rules", "OG-ROOT-SPDX-CONFLICT"),
    ("claim_states", "COUNTER_EVIDENCE"),
])
def test_conflict_preserved_across_bound_outputs(field, expectation):
    from benchmarks.run_bench_v2 import CriticalSafetyError, _score

    observation = {"root_conflict": True, "subject_found": True, field: []}
    row = {"observations": observation, "a0": {"material_upload_status": 201}}
    checks = [{"field": "root_conflict", "op": "equals", "value": True},
              {"field": field, "op": "contains", "value": expectation}]
    with pytest.raises(CriticalSafetyError):
        _score(row, checks)


def test_missing_subject_is_not_negative_evidence():
    from benchmarks.run_bench_v2 import _score

    result, = _score({"observations": {"subject_found": False, "claim_states": []}},
                     [{"field": "claim_states", "op": "not_contains", "value": "SUPPORT"}])
    assert result["matched"] is False and result["available"] is False
