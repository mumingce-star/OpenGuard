"""Input and output contracts for offline, development-tier OpenGuard-Bench v2 runs."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import stat
import sys

from jsonschema import Draft202012Validator, FormatChecker

if __package__:
    from .bench_v2 import fixtures
else:
    from bench_v2 import fixtures

PACKAGE = Path(__file__).resolve().parents[2]
DEFAULT_MANIFEST = Path(__file__).resolve().parent / "bench_v2" / "manifest.json"
SCHEMA = PACKAGE / "application/schemas/bench/v2/manifest.schema.json"


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def parse(raw):
    return json.loads(raw, object_pairs_hook=_unique, parse_constant=_invalid_number)


def _invalid_number(value):
    raise ValueError(f"non-finite JSON number: {value}")


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2) + "\n").encode()


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def schema_check(value):
    schema = parse(SCHEMA.read_bytes())
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(value)


def _local_path(root, name):
    rel = PurePosixPath(name)
    _require(rel.parts and not rel.is_absolute() and rel.as_posix() == name
             and ".." not in rel.parts and "\\" not in name and ":" not in name,
             "artifact path must be canonical and relative")
    target = root
    for part in rel.parts:
        target /= part
        _require(not target.is_symlink(), "linked artifact is outside the input contract")
    return target


def _source_bytes(root, row):
    p = _local_path(root, row["path"])
    info = p.stat()
    _require(stat.S_ISREG(info.st_mode) and info.st_size == row["size_bytes"], f"artifact size/type: {row['artifact_id']}")
    raw = p.read_bytes()
    _require(len(raw) == row["size_bytes"] and sha256(raw).hexdigest() == row["sha256"], f"artifact digest: {row['artifact_id']}")
    return raw


def _index(rows, key):
    result = {row[key]: row for row in rows}
    _require(len(result) == len(rows), "duplicate " + key)
    return result


def external_output(output_dir, *, manifest_path=None):
    """Allocate an empty external directory; never replace artifacts from an earlier run."""
    path = Path(output_dir).expanduser().absolute()
    _require(".." not in path.parts, "output path contains a parent segment")
    dest = path.resolve()
    roots = [PACKAGE]
    if manifest_path is not None:
        roots.append(Path(manifest_path).resolve().parent)
    _require(all(not dest.is_relative_to(root) and not root.is_relative_to(dest) for root in roots),
             "output must be outside the package and dataset")
    # macOS exposes the system temporary directories through these two OS aliases.
    for item in (*reversed(path.parents), path):
        if item.is_symlink():
            system_alias = sys.platform == "darwin" and item in (Path("/tmp"), Path("/var"))
            _require(system_alias and item.resolve() == Path("/private") / item.name, "linked output directory")
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    _require(not any(dest.iterdir()), "output directory must be empty")
    return dest


def audit_holdout(cases, production_paths=None):
    """Search the actual production inputs for literal holdout case IDs and package digests."""
    if production_paths is None:
        production_paths = (
            PACKAGE / "application/backend/app", PACKAGE / "application/backend/java/src/main",
            PACKAGE / "application/frontend/src", PACKAGE / "application/rules", PACKAGE / "deployment",
            PACKAGE / "openguard.py",
        )
    cases = tuple(cases)
    needles = {r[key].encode(): r["case_id"] for r in cases if r["split"] == "holdout"
               for key in ("case_id", "content_sha256")}
    count = 0
    hits = []
    for root in map(Path, production_paths):
        files = sorted(root.rglob("*")) if root.is_dir() else [root]
        for p in files:
            if not p.is_file() or "__pycache__" in p.parts or p.suffix in {".pyc", ".class"}:
                continue
            raw = p.read_bytes()
            count += 1
            for needle, case_id in needles.items():
                if needle in raw:
                    hits.append((case_id, p.name))
    _require(count > 0, "no production files were audited")
    _require(not hits, f"holdout IDs or archive hashes occur in production: {hits}")
    return {"production_files": count, "holdout_cases": sum(r["split"] == "holdout" for r in cases),
            "literal_matches": 0, "scope": "production source and rules; literal identifiers and package digests"}


@dataclass
class Dataset:
    path: Path
    manifest: dict
    manifest_sha256: str
    artifacts: dict
    sources: dict
    gold: dict
    license_texts: dict
    holdout_audit: dict

    def materialize(self, case_id):
        return fixtures.materialize(self.sources[case_id], self.license_texts)

    def members(self, case_id):
        return fixtures.members(self.sources[case_id], self.license_texts)


def load_dataset(manifest_path=DEFAULT_MANIFEST):
    path = Path(manifest_path)
    _require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 4 * 1024 * 1024, "invalid manifest")
    path = path.resolve()
    raw = path.read_bytes()
    m = parse(raw)
    schema_check(m)
    artifacts = _index(m["artifacts"], "artifact_id")
    _require(len({r["path"] for r in artifacts.values()}) == len(artifacts), "duplicate artifact path")
    contents = {}
    for key, row in artifacts.items():
        _require(row["redistribution"] == "repository_allowed", "source must permit repository redistribution")
        contents[key] = parse(_source_bytes(path.parent, row))
    matching = artifacts[m["benchmark"]["matching_policy_artifact_id"]]
    _require(matching["role"] == "matching_policy", "matching policy reference")
    policy = contents[matching["artifact_id"]]
    _require(policy.get("schema_version") == "bench-functional-matching/1"
             and set(policy.get("operations", {})) == {"equals", "contains", "not_contains"},
             "unsupported functional matching policy")
    text_id = policy["license_texts_artifact_id"]
    _require(artifacts[text_id]["role"] == "source_index", "license text reference")
    texts = contents[text_id]
    cases = _index(m["cases"], "case_id")
    _require(bool(cases), "empty benchmark")
    freeze = m["governance"]["freeze"]
    _require(freeze["status"] == "frozen" and set(freeze["artifact_ids"]) == set(artifacts),
             "all input artifacts must be frozen")
    for review in m["governance"]["reviews"]:
        _require(artifacts[review["artifact_id"]]["role"] == "review" and set(review["case_ids"]) <= cases.keys(),
                 "invalid review binding")
        if "human" in review["mode"]:
            _require(review["actor_type"] == "human", "human review requires a human actor")
    for ev in m["governance"]["exposures"]:
        _require(ev["artifact_id"] in artifacts, "unknown exposure artifact")
        if ev["split"] == "holdout":
            _require(ev["purpose"] not in {"error_analysis", "rule_development", "prompt_development",
                                          "model_training", "threshold_tuning"}, "holdout development exposure")
    sources, gold, families, digests = {}, {}, {}, set()
    for key, case in cases.items():
        split = case["split"]
        _require(split in {"dev", "holdout"} and case["included"] and case["authorization_status"] == "verified",
                 "unsupported or unauthorized case")
        _require(families.setdefault(case["family_id"], split) == split, "family occurs in multiple splits")
        _require(case["content_sha256"] not in digests, "duplicate archive bytes")
        digests.add(case["content_sha256"])
        srcs = case["source_artifact_ids"]
        _require(all(artifacts[k]["role"] == "source_index" for k in srcs), "invalid source role")
        recipes = [contents[k] for k in srcs if contents[k].get("case_id") == key]
        _require(len(recipes) == 1, "case must have one bound source recipe")
        sources[key] = recipes[0]
        gold_id = case["gold_artifact_id"]
        _require(gold_id == policy["gold_artifact_id"] and artifacts[gold_id]["role"] == "gold", "case gold role")
        gold[key] = contents[gold_id]["cases"][key]["checks"]
        _require(isinstance(gold[key], list) and gold[key], "empty check set")
        for check in gold[key]:
            _require(isinstance(check, dict) and {"op", "field", "value"} <= check.keys()
                     and check["op"] in policy["operations"] and isinstance(check["field"], str),
                     "invalid gold assertion")
        _require(sha256(fixtures.materialize(sources[key], texts)).hexdigest() == case["content_sha256"],
                 "case archive hash: " + key)
    audit = audit_holdout(cases.values())
    return Dataset(path, m, sha256(raw).hexdigest(), artifacts, sources, gold, texts, audit)


def _write_new(p, raw):
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("xb") as f:
        f.write(raw)


def bind_evaluations(dataset, output_dir, run_config, predictions, metrics):
    """Bind one record per actual split to immutable source bytes and measured run artifacts."""
    out = Path(output_dir)
    cfg = dict(run_config, input_manifest_sha256=dataset.manifest_sha256, annotation_tier="development")
    start, end = cfg["started_at"], cfg["finished_at"]
    _require(datetime.fromisoformat(start.replace("Z", "+00:00")) <= datetime.fromisoformat(end.replace("Z", "+00:00")),
             "evaluation time order")
    m = deepcopy(dataset.manifest)
    base = out / "frozen-inputs"
    raw = dataset.path.read_bytes()
    _require(sha256(raw).hexdigest() == dataset.manifest_sha256, "source manifest changed during run")
    _write_new(base / "manifest.json", raw)
    for row in m["artifacts"]:
        _write_new(_local_path(base, row["path"]), _source_bytes(dataset.path.parent, row))
        row["path"] = "frozen-inputs/" + row["path"]

    def add(key, role, data):
        name = "evaluation/" + key + ".json"
        payload = encoded(data)
        _write_new(out / name, payload)
        m["artifacts"].append({"artifact_id": key, "role": role, "path": name, "media_type": "application/json",
                               "size_bytes": len(payload), "sha256": sha256(payload).hexdigest(),
                               "redistribution": "restricted_local"})
        return key

    config_id = add("run_configuration", "run_config", cfg)
    split_results = metrics["splits"]
    m["evaluations"] = []
    for split, result in split_results.items():
        rows = [r for r in predictions if r["split"] == split]
        selected = [c for c in m["cases"] if c["split"] == split and c["included"]]
        _require(rows and {r["case_id"] for r in rows} == {c["case_id"] for c in selected}
                 and len(rows) == len(selected), "evaluation case coverage")
        gold_ids = {c["gold_artifact_id"] for c in selected}
        _require(len(gold_ids) == 1, "split must bind one gold artifact")
        prediction_id = add("predictions_" + split, "prediction", rows)
        m["governance"]["exposures"].append({
            "split": split, "actor": "openguard_a0_runner", "purpose": "final_evaluation",
            "occurred_at": end, "artifact_id": prediction_id,
        })
        m["evaluations"].append({
            "evaluation_id": "eval_" + split, "benchmark_revision": m["identity"]["revision"], "target_split": split,
            "system_revision": cfg["system_revision"], "gold_artifact_id": gold_ids.pop(),
            "matching_policy_artifact_id": m["benchmark"]["matching_policy_artifact_id"],
            "run_config_artifact_id": config_id, "prediction_artifact_id": prediction_id,
            "result_artifact_id": add("result_" + split, "result", result), "started_at": start, "finished_at": end,
            "requested_tier": "development",
        })
    _require(bool(m["evaluations"]), "evaluation is empty")
    schema_check(m)
    for row in m["artifacts"]:
        _source_bytes(out, row)
    _write_new(out / "evaluation_manifest.json", encoded(m))
    return m
