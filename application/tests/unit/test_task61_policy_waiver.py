"""Organizational policy overlays and auditable, exactly-bound waiver exports."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys

import pytest

from app.policy.engine import evaluate_policy
from app.policy.models import (
    WaiverCreateRequest, format_utc_iso, load_policy_document, load_waiver_bundle,
    make_waiver_bundle, waiver_bundle_bytes,
)

NOW = datetime(2026, 1, 3, tzinfo=timezone.utc)
USAGE = dict(commercial=False, distributed=True, modified=False, network_service=False)
ROOT = Path(__file__).resolve().parents[3]


def _document(rules=(), overrides=()):
    return {"schema_version": "openguard-policy/1", "policy_id": "team", "version": "1",
            "name": "Team", "rules": list(rules), "package_overrides": list(overrides)}


def _policy(rules=(), overrides=()):
    return load_policy_document(json.dumps(_document(rules, overrides)).encode())


def _rule(license_id, action, **condition):
    return {"rule_id": action + "-" + license_id, "action": action, "licenses": [license_id],
            "when_usage": condition, "rationale": "organization policy"}


def _baseline(expr="GPL-3.0-only", status="INCOMPATIBLE"):
    return {"target": {"license": "MIT", "gaps": []}, "usage": USAGE, "summary": {"overall_status": status},
            "target_assessments": [{"resource_id": "dep-1", "name": "widget", "version": "1.2.0",
                                    "ecosystem": "npm", "declared_license": expr, "evidence_ids": ["ev-1"],
                                    "status": status, "rule_id": "COMPAT-TEST", "rationale": "original finding"}],
            "pairwise_conflicts": []}


def _entry(rule="COMPAT-TEST", **scope):
    return {"waiver_id": "wav_624dcdd0-9334-4877-8a43-d7475dfc280a", "scan_id": None,
            "scope": {"ecosystem": "npm", "name": "widget", "version": "1.2.0", "rule_id": rule,
                      "declared_license": "GPL-3.0-only", "usage": USAGE, **scope},
            "requester": "author", "approver": "reviewer", "reason": "documented approval",
            "approved_at": format_utc_iso(NOW), "expires_at": format_utc_iso(NOW + timedelta(days=1))}


def test_policy_precedence_and_immutable_baseline():
    base = _baseline()
    original = deepcopy(base)
    rules = [_rule("GPL-3.0-only", "deny"), _rule("GPL-3.0-only", "allow")]
    result = evaluate_policy(base, policy=_policy(rules))
    assert result["component_decisions"][0]["policy_rule_id"] == "deny-GPL-3.0-only"
    override = {"ecosystem": "npm", "name": "widget", "version": "1.2.0", "action": "allow",
                "override_id": "reviewed-widget", "rationale": "approved usage"}
    result = evaluate_policy(base, policy=_policy(rules, [override]))
    assert result["component_decisions"][0]["baseline_status"] == "INCOMPATIBLE"
    assert result["component_decisions"][0]["decision"] == "PASS"
    assert base == original


@pytest.mark.parametrize("expression,expected", [("MIT AND ISC", "BLOCKED"), ("ISC AND MIT", "BLOCKED"),
                                                ("MIT OR ISC", "PASS"), ("ISC OR MIT", "PASS")])
def test_policy_flat_expressions(expression, expected):
    result = evaluate_policy(_baseline(expression), policy=_policy([_rule("MIT", "allow"), _rule("ISC", "deny")]))
    assert result["overall_decision"] == expected


def test_policy_usage_partial_coverage_and_unknown_defaults():
    conditional = _policy([_rule("MIT", "allow", distributed=False)])
    assert evaluate_policy(_baseline("MIT"), policy=conditional)["overall_decision"] == "BLOCKED"
    allow_mit = _policy([_rule("MIT", "allow")])
    assert evaluate_policy(_baseline("MIT AND GPL-3.0-only"), policy=allow_mit)["overall_decision"] == "BLOCKED"
    override = {"ecosystem": "npm", "name": "widget", "version": "1.2.0", "action": "allow",
                "override_id": "per-package", "rationale": "specific case"}
    for expr in (None, "unlisted", "MIT OR GPL-3.0-only AND ISC"):
        assert evaluate_policy(_baseline(expr, "UNKNOWN"), policy=_policy([], [override]))["overall_decision"] == "UNKNOWN"


def test_policy_hard_blocks_and_normal_partial():
    policy = _policy([_rule("MIT", "allow")])
    base = _baseline("MIT", "COMPATIBLE")
    ordinary = [{"stage": "ai_assets", "code": "ai_asset_scan_incomplete"}]
    assert evaluate_policy(base, policy=policy, diagnostics=ordinary)["overall_decision"] == "PASS"
    for inputs in ({"skipped_entries": 1}, {"diagnostics": [{"stage": "ingestion", "code": "zip_ingestion_failed"}]},
                   {"root_license_checks": [{"file_path": "LICENSE", "spdx_text_conflict": True}]}):
        result = evaluate_policy(base, policy=policy, **inputs)
        assert result["overall_decision"] == "BLOCKED"
        assert all(not row["waivable"] for row in result["non_waivable_blocks"])


def test_policy_pair_conflicts_survive_component_permissions():
    source = _baseline("MIT", "COMPATIBLE")
    source["pairwise_conflicts"] = [{"license_a": "Apache-2.0", "license_b": "GPL-2.0-only",
                                     "status": "INCOMPATIBLE", "rule_id": "PAIR-CONFLICT", "rationale": "held",
                                     "components_a": [], "components_b": []}]
    result = evaluate_policy(source, policy=_policy([_rule("MIT", "allow")]))
    assert result["overall_decision"] == "BLOCKED"
    assert result["pairwise_decisions"][0]["decision"] == "BLOCKED"


def test_export_roundtrip_and_byte_integrity():
    bundle = make_waiver_bundle([_entry()], format_utc_iso(NOW))
    wire = waiver_bundle_bytes(bundle)
    assert load_waiver_bundle(wire) == bundle
    for bad in (wire + b" ", wire.replace(b"author", b"others"), wire.replace(b"widget", b"gadget")):
        with pytest.raises(ValueError):
            load_waiver_bundle(bad)
    result = evaluate_policy(_baseline(), waivers=bundle, now=NOW)
    item = result["component_decisions"][0]
    assert item["decision"] == "WAIVED" and item["evidence_ids"] == ["ev-1"]
    assert (item["baseline_rule_id"], item["pre_waiver_decision"]) == ("COMPAT-TEST", "BLOCKED")
    expired = evaluate_policy(_baseline(), waivers=bundle, now=NOW+timedelta(days=1))
    assert expired["overall_decision"] == "BLOCKED"
    assert expired["ignored_waivers"][0]["reason_code"] == "expired"


def test_cli_far_future_waiver_dates_do_not_overflow(tmp_path):
    from app.assessment.engine import canonical_bytes, digest

    waiver_file = tmp_path / "waivers.json"
    def scan(approved_at):
        row = {**_entry(), "approved_at": approved_at, "expires_at": "9999-12-31T12:00:00Z"}
        document = {"schema_version": "openguard-waivers/1", "exported_at": approved_at,
                    "waivers": [{**row, "record_sha256": digest(row)}]}
        waiver_file.write_bytes(canonical_bytes({**document, "bundle_sha256": digest(document)}))
        return subprocess.run([sys.executable, "-B", str(ROOT / "openguard.py"), "scan",
                               str(ROOT / "samples/is-number-7.0.0-derived.zip"), "--format", "json",
                               "--waivers", str(waiver_file)], capture_output=True, timeout=45)

    future = scan("9999-12-30T12:00:00Z")
    assert future.returncode == 0, future.stderr
    evaluation = json.loads(future.stdout)["policy_evaluation"]
    assert evaluation["waivers_ref"]["active_count"] == 0
    assert [item["reason_code"] for item in evaluation["ignored_waivers"]] == ["status_not_approved"]
    overlong = scan("9998-12-30T12:00:00Z")
    assert overlong.returncode == 2 and not overlong.stdout
    assert b"invalid_waivers" in overlong.stderr and b"Traceback" not in overlong.stderr


@pytest.mark.parametrize("field,value", [("name", "other"), ("version", "1.2.1"), ("ecosystem", "pypi"),
                                          ("declared_license", "MIT"), ("rule_id", "another-rule"),
                                          ("usage", {**USAGE, "modified": True})])
def test_waiver_must_match_all_six_fields(field, value):
    entry = _entry()
    entry["scope"][field] = value
    bundle = make_waiver_bundle([entry], format_utc_iso(NOW))
    result = evaluate_policy(_baseline(), waivers=bundle, now=NOW)
    assert result["overall_decision"] == "BLOCKED"
    assert result["ignored_waivers"][0]["reason_code"] == "scope_mismatch"


@pytest.mark.parametrize("name,version", [("*", "1"), (" x", "1"), ("x", ">=1.0.0"), ("x", "latest"),
                                           ("../x", "1"), ("x", "^1.2.3"), ("x", "*")])
def test_policy_exact_coordinates(name, version):
    override = {"override_id": "override", "ecosystem": "npm", "name": name, "version": version,
                "action": "allow", "rationale": "test"}
    with pytest.raises(ValueError):
        _policy(overrides=[override])


def test_strict_policy_json_and_hard_waiver_refusal():
    valid = json.dumps(_document())
    for bad in (valid.replace('"team"', '"team","policy_id":"team"'), valid.replace('"Team"', 'NaN'),
                valid.replace('"Team"', '"/tmp/private"'), valid.replace('"Team"', '"A\\tB"'),
                valid.replace('"Team"', '"password=secret"'), valid.replace('"name"', '"secret"')):
        with pytest.raises(ValueError):
            load_policy_document(bad.encode())
    for rule in ("SPDX_TEXT_CONFLICT", "UNSAFE_ARCHIVE_OR_PARTIAL_ERROR"):
        with pytest.raises(ValueError):
            WaiverCreateRequest(scope=_entry(rule)["scope"], requester="test", reason="example",
                                expires_at=format_utc_iso(NOW+timedelta(days=1)))


def test_task61_public_cli_policy_input_and_waiver_gate(tmp_path):
    policy_file = tmp_path / "policy.json"
    policy_file.write_text(json.dumps(_document([_rule("GPL-3.0-only", "deny")])))
    archive = tmp_path / "sample.zip"
    from test_task58_license_compatibility import _write_spdx_archive
    _write_spdx_archive(archive, "MIT", ["GPL-3.0-only"])
    def run(*options):
        return subprocess.run([sys.executable, "-B", str(ROOT/"openguard.py"), "scan", str(archive),
                               "--format", "json", "--usage", "distributed", "--fail-on", "policy", *options],
                              cwd=ROOT, capture_output=True, text=True, timeout=45)
    plain = run()
    assert plain.returncode == 1 and json.loads(plain.stdout)["policy_evaluation"]["mode"] == "none"
    held = run("--policy", str(policy_file))
    assert held.returncode == 1
    item = json.loads(held.stdout)["policy_evaluation"]["component_decisions"][0]
    entry = _entry(item["policy_rule_id"])
    entry["scope"].update(ecosystem=item["ecosystem"], name=item["name"], version=item["version"],
                          declared_license=item["declared_license"])
    now = datetime.now(timezone.utc)
    entry.update(approved_at=format_utc_iso(now), expires_at=format_utc_iso(now+timedelta(days=1)))
    bundle = tmp_path / "waivers.json"
    bundle.write_bytes(waiver_bundle_bytes(make_waiver_bundle([entry], format_utc_iso(now))))
    waived = run("--policy", str(policy_file), "--waivers", str(bundle))
    assert waived.returncode == 0
    doc = json.loads(waived.stdout)
    assert doc["schema_version"] == "openguard-cli-scan/3"
    assert doc["scan"]["policy_waived_count"] == 1
    assert doc["license_compatibility"]["summary"]["overall_status"] == "INCOMPATIBLE"
    bundle.write_bytes(bundle.read_bytes()+b" ")
    assert run("--waivers", str(bundle)).returncode == 2
    link = tmp_path/"policy-link.json"
    link.symlink_to(policy_file)
    assert run("--policy", str(link)).returncode == 2

def test_policy_gateway_tenant_csrf_history_parity_and_export(tmp_path, monkeypatch):
    import json
    import sys
    import subprocess
    from datetime import datetime, timedelta, timezone
    from pathlib import Path
    from zipfile import ZipFile
    from test_task45_dependency_evidence_real_zip import ORIGIN, _checked, _open_zip_gateway
    from test_task58_license_compatibility import _write_spdx_archive

    policies, waivers = "/api/v1/policies", "/api/v1/waivers"
    policy = {"schema_version": "openguard-policy/1", "policy_id": "org", "version": "1", "name": "First",
              "default_target_license": "GPL-3.0-only",
              "rules": [{"rule_id": "org-deny", "licenses": ["GPL-3.0-only"],
                         "action": "deny", "rationale": "Internal review required"}]}
    body = {"policy": policy, "created_by": "TEST_REVIEWER", "activate": True}
    for gateway in _open_zip_gateway(tmp_path, monkeypatch, assessment_and_p2=True):
        client = gateway.client
        _checked(client.get(policies), 401)
        session = gateway.register("policy-gateway-owner")
        headers = {"Origin": ORIGIN, "X-CSRF-Token": session["csrf_token"]}
        _checked(client.post(policies, json=body, headers={"Origin": ORIGIN}), 403)
        _checked(client.patch(policies, json=body, headers=headers), 403)
        _checked(client.post(policies, json=body, headers={**headers, "Origin": "http://duplicate.invalid"}), 403)
        assert _checked(client.get(policies), 200).json()["versions"] == []
        invalid = client.post(policies, content=b'{"created_by":"one","created_by":"two"}',
                              headers={**headers, "Content-Type": "application/json"})
        assert invalid.status_code == 422 and invalid.json()["error"]["code"]
        large = client.post(policies, content=b"x" * 262145, headers={**headers, "Content-Type": "application/json"})
        _checked(large, 413)
        first = _checked(client.post(policies, json=body, headers=headers), 201).json()
        assert first["is_active"] and first["policy_sha256"]
        _checked(client.post(policies, json=body, headers=headers), 409)
        second = _checked(client.post(policies, json={**body, "policy": {**policy, "version": "2"},
                                                      "activate": False}, headers=headers), 201).json()
        assert not second["is_active"]
        disabled = _checked(client.post(policies + "/activate", json={"version_id": None, "actor": "auditor"},
                                        headers=headers), 200).json()
        assert disabled["active_version_id"] is None and len(disabled["versions"]) == 2
        activated = _checked(client.post(policies + "/activate", json={"version_id": first["version_id"], "actor": "auditor"},
                                          headers=headers), 200).json()
        assert activated["active_version_id"] == first["version_id"]

        zip_path = tmp_path / "policy-acceptance.zip"
        _write_spdx_archive(zip_path, "MIT", ["GPL-3.0-only"])
        with ZipFile(zip_path) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        status, stored = gateway.upload(session, members)
        scan_path = status.removesuffix("/status")
        get_eval = lambda: _checked(client.get(scan_path + "/policy-evaluation"), 200).json()
        evaluated = get_eval()
        assert evaluated["overall_decision"] == "BLOCKED" and evaluated["scan_ref"]["scan_id"] == stored.run.id
        item, = evaluated["component_decisions"]
        assert item["baseline_rule_id"] == "COMPAT-GPL-EXACT-MATCH"
        explicit = _checked(client.get(scan_path + "/policy-evaluation", params={"target_license": "MIT"}), 200).json()
        explicit_item, = explicit["component_decisions"]
        assert explicit_item["baseline_rule_id"] != item["baseline_rule_id"]
        unmodified = _checked(client.get(scan_path + "/license-compatibility"), 200).json()
        assert unmodified["target"]["license"] == "MIT"
        scope = {key: item[key] for key in ("ecosystem", "name", "version", "declared_license")}
        scope.update(rule_id=item["policy_rule_id"], usage=evaluated["usage"])
        end = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat().replace("+00:00", "Z")
        request = {"scope": scope, "requester": "tester", "reason": "Bound scope", "expires_at": end, "scan_id": stored.run.id}
        created = _checked(client.post(waivers, json=request, headers=headers), 201).json()
        assert created["status"] == "PENDING" and len(created["events"]) == 1
        decisions = waivers + "/" + created["waiver_id"] + "/decisions"
        approve = {"decision": "APPROVE", "actor": "reviewer", "comment": "Accepted for three days"}
        approved = _checked(client.post(decisions, json=approve, headers=headers), 200).json()
        assert approved["status"] == "APPROVED" and [e["seq"] for e in approved["events"]] == [1, 2]
        repeated = _checked(client.post(decisions, json=approve, headers=headers), 409)
        assert repeated.json()["error"]["code"] == "invalid_waiver_transition"
        evaluated = get_eval()
        item, = evaluated["component_decisions"]
        assert item["decision"] == "WAIVED" and item["pre_waiver_decision"] == "BLOCKED"
        assert item["baseline_rule_id"] and item["evidence_ids"] and item["waiver"]["waiver_id"] == created["waiver_id"]
        export = _checked(client.get(waivers + "/export"), 200)
        assert export.headers["Cache-Control"] == "no-store"
        bundle_file, policy_file = tmp_path / "waivers.json", tmp_path / "policy.json"
        bundle_file.write_bytes(export.content)
        policy_file.write_text(json.dumps(policy), encoding="utf-8")
        args = [sys.executable, "-B", str(Path(__file__).resolve().parents[3] / "openguard.py"),
                "scan", str(zip_path), "--format", "json", "--policy", str(policy_file),
                "--waivers", str(bundle_file), "--fail-on", "policy"]
        cli = subprocess.run(args, capture_output=True, text=True, timeout=80, check=False)
        assert cli.returncode == 0, cli.stderr
        cli_eval = json.loads(cli.stdout)["policy_evaluation"]
        assert cli_eval["overall_decision"] == evaluated["overall_decision"] == "WAIVED"
        record, = cli_eval["component_decisions"]
        for key in ("name", "version", "declared_license", "policy_rule_id", "decision", "pre_waiver_decision", "baseline_rule_id"):
            assert record[key] == item[key]
        profile = json.loads((Path(__file__).resolve().parents[1] / "fixtures/task49-copyleft-licenses.json").read_bytes())
        gpl_text = profile["licenses"]["GPL-3.0"]["text"].encode("utf-8")
        conflict_url, _ = gateway.upload(session, {**members, "LICENSE": gpl_text}, filename="root-text-conflict.zip")
        conflict = _checked(client.get(conflict_url.removesuffix("/status") + "/policy-evaluation",
                                       params={"target_license": "GPL-3.0-only"}), 200).json()
        assert conflict["overall_decision"] == "BLOCKED"
        assert "SPDX_TEXT_CONFLICT" in {reason["code"] for reason in conflict["non_waivable_blocks"]}
        revoked = _checked(client.post(decisions, json={**approve, "decision": "REVOKE"}, headers=headers), 200).json()
        assert revoked["status"] == "REVOKED" and len(revoked["events"]) == 3
        assert get_eval()["overall_decision"] == "BLOCKED"
        assert _checked(client.get(waivers + "/export"), 200).json()["waivers"] == []

        gateway.logout(session)
        other = gateway.register("policy-gateway-peer")
        assert _checked(client.get(policies), 200).json()["versions"] == []
        assert _checked(client.get(waivers), 200).json()["items"] == []
        _checked(client.get(scan_path + "/policy-evaluation"), 404)
        _checked(client.post(decisions, json=approve, headers={"Origin": ORIGIN, "X-CSRF-Token": other["csrf_token"]}), 404)


def test_policy_store_expiry_race_and_constraints(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timedelta, timezone
    import sqlite3
    import pytest
    from app.policy.models import WaiverCreateRequest, WaiverDecisionRequest
    from app.policy.store import PolicyStore, PolicyStoreError

    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    path = tmp_path / "tenant" / "policy.db"
    store = PolicyStore(path, clock=lambda: now)
    store.initialize()
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
    scope = {"ecosystem": "npm", "name": "test-only", "version": "1.0.0", "declared_license": "MIT",
             "rule_id": "example", "usage": dict.fromkeys(("commercial", "distributed", "modified", "network_service"), False)}
    request = WaiverCreateRequest(scope=scope, requester="requester", reason="Limited", expires_at="2026-06-02T00:00:00Z")
    first, second = store.create_waiver(request), store.create_waiver(request)
    decision = WaiverDecisionRequest(decision="APPROVE", actor="reviewer", comment="Reviewed")

    def approve():
        try:
            return store.decide(first.waiver_id, decision).status
        except PolicyStoreError as exc:
            return exc.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert set(pool.map(lambda _: approve(), (0, 1))) == {"APPROVED", "invalid_waiver_transition"}

    # Cross the wire export budget before a bundle can be returned.
    from app.policy import models
    from app.api.policy import storage_error
    with monkeypatch.context() as bounds:
        bounds.setattr(models, "MAX_WAIVER_FILE_BYTES", 32)
        with pytest.raises(PolicyStoreError, match="policy_capacity_exceeded") as failure:
            store.export_waivers()
        assert storage_error(failure.value).status_code == 413
    assert len(store.export_waivers().waivers) == 1

    now += timedelta(days=1)
    with pytest.raises(PolicyStoreError, match="waiver_expired"):
        store.decide(second.waiver_id, decision)
    assert {item.status for item in store.list_waivers().items} == {"EXPIRED"}
    assert not store.export_waivers().waivers
    with pytest.raises(PolicyStoreError):
        store.create_waiver(request)
    with sqlite3.connect(path) as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE waiver_events SET seq=seq")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("DELETE FROM waivers")
    alias = tmp_path / "alias"
    alias.symlink_to(path.parent, target_is_directory=True)
    with pytest.raises(PolicyStoreError):
        PolicyStore(alias / "policy.db").initialize()
    attachment = path.with_name("policy.db-shm")
    attachment.symlink_to(tmp_path / "unowned")
    with pytest.raises(PolicyStoreError):
        store.list_waivers()



def test_cli_default_target_changes_only_governance_and_preserves_ecosystem_counts(tmp_path):
    from test_task58_license_compatibility import _package_copy, _run_cli, _write_spdx_archive

    pkg = _package_copy(tmp_path)
    archive = tmp_path / "root.zip"
    _write_spdx_archive(archive, "MIT", ["GPL-3.0-only"])
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({**_document(), "default_target_license": "GPL-3.0-only"}))
    args = (archive, "--usage", "distributed", "--format", "json", "--policy", policy)
    result = _run_cli(pkg, tmp_path, *args)
    assert result.returncode == 0, result.stderr
    doc = json.loads(result.stdout)
    assert doc["scan"]["ecosystem_counts"]["npm"] == doc["scan"]["component_count"] == 2
    assert doc["license_compatibility"]["target"]["license"] == "MIT"
    assert doc["license_compatibility"]["summary"]["overall_status"] == "INCOMPATIBLE"
    assert doc["policy_evaluation"]["overall_decision"] == "PASS"
    explicit = _run_cli(pkg, tmp_path, *args, "--target-license", "MIT", "--fail-on", "policy")
    assert explicit.returncode == 1
    assert json.loads(explicit.stdout)["policy_evaluation"]["overall_decision"] == "BLOCKED"


def test_cli_policy_inputs_reject_runtime_and_oversize_before_scanning(tmp_path):
    from test_task58_license_compatibility import _package_copy, _run_cli

    pkg = _package_copy(tmp_path)
    runtime = pkg / "runtime"
    runtime.mkdir()
    sample = pkg / "samples/is-number-7.0.0-derived.zip"
    forbidden = runtime / "policy.json"
    forbidden.write_text(json.dumps(_document()))
    for option, path, code in (("--policy", forbidden, "invalid_policy"),
                               ("--policy", tmp_path / "large-policy", "invalid_policy"),
                               ("--waivers", tmp_path / "large-waivers", "invalid_waivers")):
        if path != forbidden:
            limit = 262144 if option == "--policy" else 524288
            path.write_bytes(b" " * (limit + 1))
        result = _run_cli(pkg, tmp_path, sample, option, path)
        assert result.returncode == 2 and result.stdout == ""
        assert result.stderr.strip() == "ERROR: " + code
    assert list(runtime.iterdir()) == [forbidden]
