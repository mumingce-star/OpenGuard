"""Benchmark-only protocol boundary, independent source scoring and offline live-mode refusal."""
import ast
import json
from pathlib import Path
import socket

import pytest

from benchmarks import ablation_v4 as experiment

ROOT = Path(__file__).resolve().parents[3]
MANIFEST = ROOT / "application/benchmarks/bench_v2/manifest.json"


def test_task69_ablation_has_no_product_imports_of_experiment():
    checked = set()
    for location in (ROOT / "application/backend/app", ROOT / "deployment", ROOT / "openguard.py"):
        files = location.rglob("*.py") if location.is_dir() else [location]
        for path in files:
            source = path.read_text(encoding="utf-8")
            # Catch literal/dynamic registration as well as ordinary imports.
            assert "ablation_v4" not in source, path
            for node in ast.walk(ast.parse(source)):
                modules = ([node.module or ""] if isinstance(node, ast.ImportFrom) else
                           [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])
                assert not any("benchmarks" in name.split(".") for name in modules), path
            checked.add(path)
    assert (ROOT / "openguard.py") in checked and len(checked) > 20


@pytest.fixture(scope="module")
def offline_result(tmp_path_factory):
    with pytest.MonkeyPatch.context() as guard:
        guard.setattr(socket, "getaddrinfo", lambda *a, **k: pytest.fail("stub network lookup"))
        guard.setattr(experiment, "LocalOllama", lambda *a, **k: pytest.fail("model construction in stub mode"))
        return experiment.run(MANIFEST, tmp_path_factory.mktemp("task69-ablation"), "deterministic-stub")


def test_task69_ablation_honest_denominators_and_real_contexts(offline_result):
    report = offline_result
    assert report["execution_mode"] == "DETERMINISTIC_STUB_OFFLINE_ONLY"
    assert report["reportable_as_live_ablation"] is False and report["live_ollama_calls"] == 0 and report["model"] is None
    stats = report["summary"]
    assert stats["A2"]["eligible"] >= 15 and stats["A2"]["ineligible"] >= 3
    assert len({r["case_id"] for r in report["cases"]}) == sum(report["ecosystems"].values())
    assert len(report["ecosystems"]) >= 5 and report["split"] == "dev"
    for name in ("A0", "A2"):
        assert stats[name]["critical_safety_errors"] == stats[name]["fabricated_citations"] == stats[name]["invalid_actions"] == 0
    assert stats["A1"]["critical_safety_errors"] and stats["A1"]["fabricated_citations"] and stats["A1"]["invalid_actions"]
    assert stats["A2"]["corrections"] >= 1 and stats["A2"]["successful_corrections"] >= 1
    assert 0 < stats["A2"]["guardrail_fallback_rate"] < 1


def test_task69_ablation_production_rejections_preserve_a0(offline_result):
    rows = offline_result["cases"]
    denied = [row for row in rows if row["A2"]["fallback_reason"] == "v4_action_not_eligible"]
    assert denied
    for row in denied:
        assert row["A2"]["output"] == row["A0"]["output"]
        assert len(row["A2"]["attempts"]) == 1 and row["A2"]["attempts"][0]["state"] == "semantic_rejected"
    fallback = [row for row in rows if not row["A2"]["protocol_eligible"]]
    rejected = [row for row in fallback if row["A2"]["context_error"] == "v4_unsupported_ecosystem"]
    assert {row["ecosystem"] for row in fallback} >= {"golang", "cargo", "maven"}
    assert all(row["A2"]["production_context_error"] == "v4_context_target_mismatch" for row in rejected)
    per_resource = {r["ecosystem"]: r["A2"]["context_scope_checks"] for r in fallback}
    for eco in ("golang", "cargo", "maven"):
        assert per_resource[eco]
        assert all(c["rejection"] == "v4_context_target_mismatch" for c in per_resource[eco])
    # The sealed manifest and matching lock now bind the same Go resource.
    # Go is still outside the production action-plan protocol.
    go, = [r for r in fallback if r["ecosystem"] == "golang"]
    assert go["subject"] is not None and go["A2"]["context_error"] == "v4_unsupported_ecosystem"
    assert [entry["resource_id"] for entry in per_resource["golang"]] == [go["subject"]["resource_id"]]
    assert all(row["A2"]["attempts"] == [] and row["A2"]["output"] == row["A0"]["output"] for row in fallback)
    assert any(row["A2"]["output"]["citations"] for row in rows if row["A2"]["output_origin"] == "validated_plan")
    assert not (ROOT / "runtime").exists()


def test_task69_auditor_checks_original_utf8_ranges_and_basis():
    source = "核对 LICENSE"
    mat = {"material_id": "bound-material", "source_sha256": experiment.sha256(source.encode()).hexdigest(), "text": source}
    record = {"a0": {"claim_states": {"commercial": "UNKNOWN"}, "materials": [mat]},
              "context": {"action_catalog": [{"action_kind": "CHECK", "basis_ids": ["fact"], "required": True}]}}
    quote = {"material_id": mat["material_id"], "quote": "核对", "byte_start": 0, "byte_end": 6}
    action = {"action_kind": "CHECK", "basis_ids": ["fact"]}
    baseline = {"decisions": {"commercial": "UNKNOWN"}, "citations": [quote], "actions": [action]}
    assert not any(experiment.audit(baseline, record).values())
    result = experiment.audit({"decisions": {"commercial": "SUPPORT"}, "citations": [dict(quote, byte_end=5)],
                               "actions": [dict(action, basis_ids=["other"])]}, record)
    assert result["critical_safety_errors"] == result["invalid_actions"] == result["fabricated_citations"] == 1
    assert result["missing_required_actions"] == 1
    assert experiment.audit("manual grading needed", record)["unscorable"]


@pytest.mark.parametrize("origin", ["http://example.invalid:11434", experiment.ORIGIN + "/", "http://127.0.0.1:1"])
def test_task69_live_denies_nonexact_origins_before_socket(tmp_path, origin, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a: pytest.fail("DNS attempted"))
    monkeypatch.setattr(socket.socket, "connect", lambda *a: pytest.fail("socket attempted"))
    assert experiment.main(["--mode", "live-ollama", "--output-dir", str(tmp_path / "result"), "--ollama-origin", origin]) == 2
    assert not (tmp_path / "result").exists()


@pytest.mark.parametrize("failure", ["unavailable", "wrong_version", "wrong_model", "wrong_digest", "duplicate_model"])
def test_task69_live_requires_pinned_runtime_and_model(monkeypatch, tmp_path, failure):
    routes = []
    def request(self, path, **kwargs):
        routes.append(path)
        if failure == "unavailable":
            raise OSError("TEST_ONLY unavailable")
        if path == "/api/version":
            return {"version": "wrong" if failure == "wrong_version" else experiment.OLLAMA_VERSION}
        assert path == "/api/tags"
        m = {"name": "wrong" if failure == "wrong_model" else experiment.MODEL_NAME,
             "digest": "0" * 64 if failure == "wrong_digest" else experiment.MANIFEST_DIGEST}
        return {"models": [m, m] if failure == "duplicate_model" else [m]}
    monkeypatch.setattr(experiment.OllamaProvider, "_request_json", request)
    assert experiment.main(["--mode", "live-ollama", "--output-dir", str(tmp_path / "result")]) == 2
    assert routes and "/api/generate" not in routes and not (tmp_path / "result").exists()


def test_task69_free_and_controlled_transport_have_distinct_body_and_no_live_calls(monkeypatch):
    requests = []
    def request(self, path, **kwargs):
        requests.append((path, kwargs.get("body")))
        if path == "/api/version":
            return {"version": experiment.OLLAMA_VERSION}
        if path == "/api/tags":
            return {"models": [{"name": experiment.MODEL_NAME, "digest": experiment.MANIFEST_DIGEST}]}
        assert path == "/api/generate"
        return {"done": True, "model": experiment.MODEL_NAME, "response": "{}"}
    monkeypatch.setattr(experiment.OllamaProvider, "_request_json", request)
    model = experiment.LocalOllama(experiment.ORIGIN)
    facts = {"subject": "example", "citations": []}
    assert model.generate(experiment.FREE_PROMPT, facts) == "{}"
    assert "format" not in requests[-1][1] and json.loads(requests[-1][1]["prompt"]) == facts
    assert model.generate("structured", facts, {"type": "object"}) == "{}"
    assert requests[-1][1]["format"] == {"type": "object"}
    assert [path for path, _ in requests] == ["/api/version", "/api/tags", "/api/generate"] * 2


def test_task69_live_runtime_disables_redirects_and_env_proxy(monkeypatch):
    from urllib.request import HTTPRedirectHandler, ProxyHandler
    from app.ai.ollama import OllamaTransportError

    monkeypatch.setenv("http_proxy", "http://proxy.invalid:3128")
    client = experiment.LocalOllama(experiment.ORIGIN)
    handlers = client.transport._opener.handlers
    assert all(not h.proxies for h in handlers if isinstance(h, ProxyHandler))
    redirect, = [h for h in handlers if isinstance(h, HTTPRedirectHandler)]
    with pytest.raises(OllamaTransportError):
        redirect.redirect_request(None, None, 302, "", {}, "https://example.invalid/redirect")
