"""Display verified offline evidence without running a scenario or a model."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from fastapi import APIRouter, Request

from app.api.workbench import account_query, workbench_error
from app.scanners.monorepo_discovery import MAX_DISCOVERED_ROOTS, MAX_DISCOVERY_DEPTH

PATH = "/api/v1/benchmarks/overview"
_ROOT = Path(__file__).resolve().parents[3] / "benchmarks"
_MANIFEST_SHA256 = "e87c2b6c329cb91b7142a5eea598c1a7975aaafd3adb507346bb145314f06428"
_GOLD_SHA256 = "4a07cc20c061d9ad78808917c4ea0d170e95de20b8d21e9d83355f25d426800d"
_SUMMARY_SHA256 = "263bcc784b237c50f739589e7ed5fe86a0e6dd9c96badea116ab11bbd5ec7750"
_DOMAINS = {"npm": "npm", "pypi": "pypi", "go": "golang", "rust": "cargo", "java": "maven", "gov": "governance"}


def _load(relative: str, digest: str) -> dict:
    path = _ROOT / relative
    if not path.is_file() or any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("invalid evidence path")
    with path.open("rb") as source:
        raw = source.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024 or sha256(raw).hexdigest() != digest:
        raise ValueError("invalid evidence digest")
    return json.loads(raw)


def _evidence():
    manifest = _load("bench_v2/manifest.json", _MANIFEST_SHA256)
    gold = _load("bench_v2/artifacts/gold.json", _GOLD_SHA256)
    verified = _load("verified_evidence_summary.json", _SUMMARY_SHA256)
    cases, benchmark = manifest["cases"], manifest["benchmark"]
    artifacts = {item["artifact_id"]: item for item in manifest["artifacts"]}
    ids = {row["case_id"] for row in cases}
    if (manifest["schema_version"] != "openguard-bench-manifest/2.0"
            or benchmark["benchmark_id"] != "openguard_licensed_dependency_bench"
            or gold["schema_version"] != "bench-gold-claims/1"
            or len(ids) != 41 or len(cases) != 41 or ids != gold["cases"].keys()):
        raise ValueError("invalid frozen evidence binding")
    projections = []
    for row in cases:
        id_ = row["case_id"]
        binding = artifacts[row["gold_artifact_id"]]
        checks = gold["cases"][id_]["checks"]
        if (binding["path"] != "artifacts/gold.json" or binding["sha256"] != _GOLD_SHA256
                or row["authorization_status"] != "verified" or not row["included"] or not checks):
            raise ValueError("invalid frozen case binding")
        projections.append({
            "case_id": id_, "family_id": row["family_id"], "split": row["split"],
            "ecosystem": _DOMAINS[id_.partition("_")[0]], "assertion_count": len(checks),
            "assertion_tags": sorted({check["field"] for check in checks}),
        })
    split_counts = Counter(row["split"] for row in projections)
    if dict(split_counts) != verified["bench_v2"]["split_counts"]:
        raise ValueError("invalid frozen split totals")
    return benchmark, projections, split_counts, verified


def router():
    routes = APIRouter(tags=["Verified benchmark evidence"])

    @routes.get(PATH)
    def overview(request: Request):
        args = account_query(request, {"ecosystem", "q"})
        ecosystem = args.get("ecosystem")
        q = args.get("q", "").strip().casefold()
        if (ecosystem is not None and ecosystem not in _DOMAINS.values()) or len(q) > 200:
            raise workbench_error(400, "invalid_argument", "Invalid benchmark filters.")
        try:
            benchmark, cases, split_counts, verified = _evidence()
        except (OSError, ValueError, TypeError, KeyError):
            raise workbench_error(503, "benchmark_evidence_unavailable", "Frozen benchmark evidence is unavailable.") from None
        filtered = [
            row for row in cases if ecosystem in (None, row["ecosystem"])
            and any(q in value.casefold() for value in (
                row["case_id"], row["family_id"], row["split"], row["ecosystem"], *row["assertion_tags"],
            ))
        ]
        return {
            "schema_version": "openguard-benchmarks-overview/1",
            "engine_capabilities": {
                "ecosystems": ["npm", "pypi", "golang", "cargo", "maven"], "recursive_spdx": True,
                "obligation_rules": 40,
                "monorepo": {"max_depth": MAX_DISCOVERY_DEPTH, "max_roots": MAX_DISCOVERED_ROOTS},
                "sarif": {"version": "2.1.0", "baselineState": ["new", "unchanged", "absent"]},
                "sbom": {"cyclonedx": "1.5", "spdx": "2.3"}, "report_v2": "1.2",
                "local_controlled_ai": "openguard-qwen-v4-plan/3",
            },
            "bench_v2": {
                "benchmark_id": benchmark["benchmark_id"], "title": benchmark["title"],
                "manifest_sha256": _MANIFEST_SHA256, "total_cases": len(cases),
                "ecosystem_counts": dict(sorted(Counter(row["ecosystem"] for row in cases).items())),
                "split_counts": dict(sorted(split_counts.items())),
                "filtered_total": len(filtered), "cases": filtered,
            },
            "verified_evidence": verified,
        }

    return routes
