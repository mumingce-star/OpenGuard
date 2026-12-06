"""Regression gates for the local scan baseline and the account-local comparison."""

from contextlib import closing
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from zipfile import ZipFile

import pytest

from app.baseline_diff import compare_baselines
from app.baseline_input import MAX_BASELINE_FILE_BYTES, load_baseline_report
from app.domain.models import ScanRun
from app.policy.models import format_utc_iso, make_waiver_bundle, waiver_bundle_bytes
from test_a4_local_zip_pipeline import _queued
from test_p2_preliminary import MIT
from test_task45_dependency_evidence_real_zip import ORIGIN, _checked, _open_zip_gateway, _uv
from test_task61_policy_waiver import _document, _rule

PACKAGE = Path(__file__).resolve().parents[3]
SAMPLE = PACKAGE / "samples/is-number-7.0.0-derived.zip"


def _scan(path, *args, format="json", package=PACKAGE):
    return subprocess.run([sys.executable, "-B", str(package / "openguard.py"), "scan", str(path),
                           "--format", format, *map(str, args)], cwd=package, capture_output=True, timeout=60)


def _report(result, code=0):
    assert result.returncode == code, result.stderr
    assert not result.stderr
    return json.loads(result.stdout)


def _saved(path, result):
    path.write_bytes(result.stdout)
    return path


def _npm(version="1.0.0", license="MIT", *, declared=None, name="widget"):
    dependencies = {"widget": declared or version}
    manifest = {"name": name, "version": "1.0.0", "license": "MIT", "dependencies": dependencies}
    lock = {"name": name, "lockfileVersion": 3, "packages": {
        "": manifest, "node_modules/widget": {"version": version, "license": license},
    }}
    return {"package.json": json.dumps(manifest).encode(), "package-lock.json": json.dumps(lock).encode(), "LICENSE": MIT}


def _dir(path, members):
    for relative, content in members.items():
        file = path / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)
    return path


def _zip(path, members):
    with ZipFile(path, "w") as z:
        for name, content in sorted(members.items()):
            z.writestr(name, content)
    return path


def _nested(admin_version="1.0.0"):
    return {f"apps/{folder}/{name}": content for folder, npm in (
        ("web", _npm(name="web")), ("admin", _npm(admin_version, name="admin")),
    ) for name, content in npm.items()}


def _policy_file(tmp):
    path = tmp / "policy.json"
    path.write_text(json.dumps(_document([_rule("GPL-3.0-only", "deny")])), encoding="utf-8")
    return path


def _bundle(path, rows, now):
    data = make_waiver_bundle(rows, format_utc_iso(now))
    path.write_bytes(waiver_bundle_bytes(data))
    return path


def test_monorepo_scopes_and_historical_id_rotation(tmp_path):
    first = _report(_scan(_dir(tmp_path / "before", _nested())))
    second = _report(_scan(_zip(tmp_path / "after.zip", _nested("2.0.0"))))
    assert all("root_dir" not in row for row in first["components"])
    delta = compare_baselines(first, second)
    changes = [x for x in delta["components"]["changed"] if x["after"]["name"] == "widget"]
    assert [(c["before"]["root_dir"], c["after"]["root_dir"], c["changed_fields"]) for c in changes] == [
        ("apps/admin", "apps/admin", ["version"]),
    ]
    widgets = [x["after"]["root_dir"] for x in delta["components"]["unchanged"] if x["after"]["name"] == "widget"]
    assert widgets == ["apps/web"]
    rotated = deepcopy(first)
    for i, row in enumerate(rotated["components"]):
        old, new = row["id"], f"resource-{i}"
        row["id"] = new
        for e, item in enumerate(row["evidence"]):
            item["evidence_id"] = f"evidence-{i}-{e}"
        for root in rotated["root_packages"]:
            if root["id"] == old:
                root["id"] = new
    stable = compare_baselines(first, rotated)["components"]
    assert len(stable["unchanged"]) == len(first["components"]) and not stable["removed"] and not stable["added"]


def test_normalized_coordinates_match_exact_version_first(tmp_path):
    first = _report(_scan(_dir(tmp_path / "fixture", _npm())))
    base = dict(first, root_packages=[], components=[])
    blank = {"conflicts": [], "copyleft_findings": [], "root_license_checks": []}
    base.update(blank)
    base["license_compatibility"] = dict(first["license_compatibility"], target_assessments=[], pairwise_conflicts=[])
    base["policy_evaluation"] = dict(first["policy_evaluation"], component_decisions=[], pairwise_decisions=[], non_waivable_blocks=[])
    row = {"id": "initial", "ecosystem": "pypi", "name": "My..Test_Package", "version": "1.0.0",
           "component_type": "library", "declared_license": "MIT"}
    first = dict(base, components=[row, {**row, "id": "kept", "version": "2.0.0"}])
    target = dict(base, components=[{**row, "id": "newer", "version": "3.0.0", "name": "my-test-package"},
                                    {**row, "id": "same-version", "version": "2.0.0", "name": "my_test_package"}])
    delta = compare_baselines(first, target)["components"]
    assert [(x["before"]["version"], x["after"]["version"]) for x in delta["changed"]] == [("1.0.0", "3.0.0")]
    assert delta["unchanged"][0]["before"]["resource_id"] == "kept"


def _risk_files():
    return _npm(license="GPL-3.0-only") | {
        "sub/pyproject.toml": b'[project]\nname = "test-only-app"\nversion = "1.0.0"\ndependencies = ["p01-versioned==1.2.3"]\n',
        "sub/uv.lock": _uv("p01-versioned", "2.3.4"),
        "a/b/c/d/e/package.json": b'{"name":"deeper"}',
    }


def test_same_tree_only_blocks_legacy_full_gate(tmp_path):
    files = _risk_files()
    local = _dir(tmp_path / "local", files)
    archive = _zip(tmp_path / "copy.zip", files)
    flags = ("--policy", _policy_file(tmp_path), "--usage", "distributed", "--target-license", "MIT", "--fail-on", "policy,incompatible,copyleft,conflict,partial")
    full = _scan(local, *flags)
    old = _report(full, 1)
    assert set(old["policy"]["triggered"]) == {"policy", "incompatible", "copyleft", "conflict", "partial"}
    assert "baseline_diff" not in old
    saved = _saved(tmp_path / "historical.json", full)
    current = _report(_scan(archive, "--baseline", saved, *flags))
    assert current["policy"]["triggered"] == []
    assert set(current["baseline_diff"]["gate"]["full_triggered"]) == set(old["policy"]["triggered"])
    for dimension in ("conflicts", "copyleft_findings", "diagnostics"):
        assert current["baseline_diff"][dimension]["unchanged"]


def test_new_incompatible_conflict_and_partial_gates(tmp_path):
    old = _dir(tmp_path / "old", _npm())
    before = _saved(tmp_path / "base.json", _scan(old, "--usage", "distributed", "--target-license", "MIT"))
    members = _risk_files()
    after = _zip(tmp_path / "changed.zip", members)
    value = _report(_scan(after, "--usage", "distributed", "--target-license", "MIT", "--baseline", before,
                          "--fail-on", "conflict,copyleft,incompatible,partial"), 1)
    assert value["policy"]["triggered"] == ["conflict", "copyleft", "incompatible", "partial"]
    diff = value["baseline_diff"]
    assert diff["coverage"]["status_regression"] and diff["summary"]["new_incompatible"] > 0
    assert diff["conflicts"]["new"][0]["after"]["status"] == "confirmed"


def test_weak_to_strong_and_remaining_weak_is_addition(tmp_path):
    first = _dir(tmp_path / "weak", _npm(license="LGPL-3.0-only"))
    baseline = _saved(tmp_path / "base.json", _scan(first))
    second = _dir(tmp_path / "strong", _npm(license="GPL-3.0-only"))
    result = _report(_scan(second, "--baseline", baseline, "--fail-on", "copyleft"), 1)
    row, = result["baseline_diff"]["copyleft_findings"]["regressed"]
    assert (row["before"]["status"], row["after"]["status"]) == ("weak", "strong")
    old, current = load_baseline_report(baseline.read_bytes()), deepcopy(result)
    new_finding = next(f for f in current["copyleft_findings"] if f["severity"] == "strong")
    current["copyleft_findings"].append(dict(new_finding, severity="weak", license_id="LGPL-3.0-only"))
    delta = compare_baselines(old, current)["copyleft_findings"]
    assert delta["new"] and delta["unchanged"] and not delta["regressed"]


def test_root_conflict_legacy_report_reloads_and_resolves(tmp_path):
    profile = json.loads((PACKAGE / "application/tests/fixtures/task49-copyleft-licenses.json").read_bytes())
    gpl = profile["licenses"]["GPL-3.0"]["text"].encode()
    conflicted = _dir(tmp_path / "conflicted", _npm() | {"LICENSE": gpl})
    clean = _dir(tmp_path / "clean", _npm())
    prior = _scan(conflicted)
    assert any(f["source"] == "spdx_text_conflict" for f in _report(prior)["copyleft_findings"])
    baseline = _saved(tmp_path / "old.json", prior)
    result = _report(_scan(clean, "--baseline", baseline, "--fail-on", "policy,copyleft"))
    resolved = result["baseline_diff"]["root_license_checks"]["resolved"]
    assert len(resolved) == 1 and resolved[0]["before"]["file_path"] == "LICENSE"
    assert resolved[0]["after"]["status"] == "no_conflict_observed"


@pytest.mark.parametrize("between", ["removed", "expired"])
def test_persisted_waiver_regression_and_sarif(tmp_path, between):
    local = _dir(tmp_path / "project", _npm(license="GPL-3.0-only"))
    policy = _policy_file(tmp_path)
    now = datetime.now(timezone.utc)
    entry = {
        "waiver_id": "wav_624dcdd0-9334-4877-8a43-d7475dfc280a", "scan_id": None,
        "scope": {"ecosystem": "npm", "name": "widget", "version": "1.0.0", "rule_id": "deny-GPL-3.0-only",
                  "declared_license": "GPL-3.0-only", "usage": dict.fromkeys(
                      ("commercial", "modified", "distributed", "network_service"), False)},
        "requester": "author", "approver": "reviewer", "reason": "Review / approval\nScoped allowance",
        "approved_at": format_utc_iso(now - timedelta(days=1)), "expires_at": format_utc_iso(now + timedelta(days=1)),
    }
    active = _bundle(tmp_path / "active.json", [entry], now)
    first = _scan(local, "--policy", policy, "--waivers", active, "--fail-on", "policy")
    assert _report(first)["policy_evaluation"]["overall_decision"] == "WAIVED"
    baseline = _saved(tmp_path / "baseline.json", first)
    after = [] if between == "removed" else [dict(entry, expires_at=format_utc_iso(now - timedelta(minutes=1)))]
    current = _bundle(tmp_path / "current.json", after, now)
    args = ("--policy", policy, "--waivers", current, "--baseline", baseline, "--fail-on", "policy")
    result = _report(_scan(local, *args), 1)
    assert result["baseline_diff"]["summary"]["waiver_regressions"] == 1
    transitions = result["baseline_diff"]["policy_evaluation"]["waiver_changes"]
    if between == "removed":
        assert transitions["removed"][0]["after"] is None
    else:
        assert transitions["invalidated"][0]["after"]["reason_code"] == "expired"
    run = json.loads(_scan(local, *args, format="sarif").stdout)["runs"][0]
    states = {(finding["ruleId"], finding["baselineState"]) for finding in run["results"]}
    assert {("OG-POLICY-WAIVED", "absent"), ("OG-POLICY-BLOCKED", "new"), ("OG-COPYLEFT-STRONG", "unchanged")} <= states
    assert run["invocations"][0]["exitCode"] == 1
    for format in ("text", "markdown"):
        view = _scan(local, *args, format=format)
        assert view.returncode == 1 and not view.stderr
        assert all(title in view.stdout for title in (b"Baseline context warnings", b"Baseline component delta", b"Baseline risk & policy delta"))
        assert b"WAIVED" in view.stdout and b"BLOCKED" in view.stdout
    assert str(tmp_path).encode() not in json.dumps(run).encode()


@pytest.mark.parametrize("option,values,field", [
    ("--usage", ("distributed",), "scan.usage"),
    ("--target-license", ("GPL-3.0-only",), "license_compatibility.target.license"),
    ("--single-root", (), "input.scan_mode"),
])
def test_context_strict_cli(tmp_path, option, values, field):
    baseline = _saved(tmp_path / "source.json", _scan(SAMPLE))
    args = ("--baseline", baseline, option, *values)
    assert field in {warning["field"] for warning in _report(_scan(SAMPLE, *args))["context_warnings"]}
    strict = _scan(SAMPLE, *args, "--strict-baseline-context")
    assert strict.returncode == 2 and not strict.stdout and strict.stderr == b"ERROR: baseline_context_mismatch\n"


def test_policy_context_and_strict_needs_baseline(tmp_path):
    prior = _saved(tmp_path / "base.json", _scan(SAMPLE))
    args = ("--baseline", prior, "--policy", _policy_file(tmp_path))
    assert {"policy_evaluation.mode", "policy_evaluation.policy_ref.policy_sha256"} <= {
        w["field"] for w in _report(_scan(SAMPLE, *args))["context_warnings"]
    }
    assert _scan(SAMPLE, *args, "--strict-baseline-context").stderr == b"ERROR: baseline_context_mismatch\n"
    result = _scan(SAMPLE, "--strict-baseline-context")
    assert result.returncode == 2 and not result.stdout and result.stderr == b"ERROR: invalid_scan_arguments\n"


def test_baseline_rejects_unsafe_files_and_reports(tmp_path):
    base = _scan(SAMPLE).stdout
    jsonfile = tmp_path / "source.json"
    jsonfile.write_bytes(base)
    dirname = tmp_path / "directory"
    dirname.mkdir()
    soft = tmp_path / "link.json"
    soft.symlink_to(jsonfile)
    hard = tmp_path / "hard.json"
    hard.write_bytes(base)
    link = tmp_path / "hardcopy.json"
    os.link(hard, link)
    bad = tmp_path / "tampered.json"
    for path in (soft, hard, dirname / ".." / jsonfile.name, PACKAGE / "runtime" / "source.json", tmp_path / "missing"):
        out = _scan(SAMPLE, "--baseline", path)
        assert out.returncode == 2 and not out.stdout and out.stderr == b"ERROR: invalid_baseline\n"
    invalid = [
        b"\xff", base.replace(b"openguard-cli-scan/3", b"openguard-cli-scan/0"),
        b'{"schema_version":"openguard-cli-scan/3","components":NaN}',
        b'{"value":1e1234}', b'{"schema_version":"a","schema_version":"b"}',
        json.dumps({k: v for k, v in json.loads(base).items() if k != "policy_evaluation"}).encode(),
        base.replace(b'"file_path": "package.json"', b'"file_path": "/private/test-only"'),
        b"[" * 36 + b"0" + b"]" * 36,
        b" " * (MAX_BASELINE_FILE_BYTES + 1),
    ]
    for chunk in invalid:
        bad.write_bytes(chunk)
        out = _scan(SAMPLE, "--baseline", bad)
        assert out.returncode == 2 and not out.stdout and out.stderr == b"ERROR: invalid_baseline\n"


@pytest.mark.parametrize("format", ["json", "text", "markdown", "sarif"])
def test_credential_shaped_labels_are_masked_without_baseline(tmp_path, format):
    synthetic = "gh" + "p_" + "TestOnly" * 5
    path = _dir(tmp_path / synthetic, _npm(name=synthetic))
    out = _scan(path, format=format)
    assert out.returncode == 0 and not out.stderr
    assert synthetic.encode() not in out.stdout and str(tmp_path).encode() not in out.stdout
    if format == "json":
        assert "baseline_diff" not in json.loads(out.stdout)


def test_sarif_original_smoke_with_and_without_baseline(tmp_path):
    baseline = _saved(tmp_path / "base.json", _scan(SAMPLE))
    verifier = PACKAGE / "application/tests/task65_sarif_smoke.py"
    for args in ((), ("--baseline", baseline)):
        out = _scan(SAMPLE, *args, format="sarif")
        assert out.returncode == 0 and not out.stderr
        subprocess.run([sys.executable, "-B", str(verifier)], input=out.stdout, check=True, capture_output=True, timeout=15)
        run = json.loads(out.stdout)["runs"][0]
        assert run["invocations"][0]["properties"].get("baseline_compared") == (True if args else None)
    repeat = _saved(tmp_path / "delta.json", _scan(SAMPLE, "--baseline", baseline))
    assert _report(_scan(SAMPLE, "--baseline", repeat))["baseline_diff"]["components"]["unchanged"]


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    yield from _open_zip_gateway(tmp_path, monkeypatch, assessment_and_p2=True)


def _diff(scan_id):
    return f"/api/v1/scans/{scan_id}/compliance-diff"


def _compare(gateway, base, current, **options):
    return gateway.client.get(_diff(current), params={"base_scan_id": base, **options})


def _save_terminal_git(registry, original, id_suffix):
    data = original.model_dump(mode="json")
    data["id"] = f"scn_123e4567-e89b-12d3-a456-{id_suffix:012x}"
    data["project"].update(source_type="git", source="https://github.com/example/task78-project")
    data["idempotency_key"] = None
    queued = {**data, "status": "queued", "stage": "queued", "progress": 0, "started_at": None, "finished_at": None}
    registry.create(ScanRun.model_validate(queued))
    registry.replace(ScanRun.model_validate({**queued, "status": "running", "stage": "ingestion", "progress": 5,
                                            "started_at": data["started_at"]}), expected_revision=1)
    return registry.replace(ScanRun.model_validate(data), expected_revision=2).run.id


def test_compliance_diff_gateway_and_capture(gateway, tmp_path, monkeypatch):
    client = gateway.client
    anon = _checked(client.get(_diff("unavailable") + "?base_scan_id=other"), 401)
    assert anon.headers["cache-control"] == "private, no-store" and anon.json()["error"]["code"] == "auth_login_required"
    owner = gateway.register("task78_owner")
    headers = {"Origin": ORIGIN, "X-CSRF-Token": owner["csrf_token"]}
    base_status, old = gateway.upload(owner, _npm(license="GPL-3.0-only"))
    _, new = gateway.upload(owner, _npm("2.0.0", "GPL-3.0-only"), filename="changed.zip")
    base, current = old.run.id, new.run.id
    route = _diff(current)
    for query in ("", f"?base_scan_id={base}&extra=1", f"?base_scan_id={base}&base_scan_id={base}",
                  f"?base_scan_id={base}&policy_version_id=invalid", f"?base_scan_id={base}&target_license=" + "M" * 101):
        result = _checked(client.get(route + query), 400)
        assert result.json()["error"]["code"] == "invalid_argument" and result.headers["cache-control"] == "private, no-store"
    assert _checked(_compare(gateway, current, current), 400).json()["error"]["code"] == "invalid_argument"
    _checked(_compare(gateway, "scn_123e4567-e89b-12d3-a456-999999999999", current), 404)
    assert _checked(_compare(gateway, base, current, target_license="not-valid"), 400).json()["error"]["code"] == "invalid_target_license"
    _checked(_compare(gateway, base, current, policy_version_id="pol_624dcdd0-9334-4877-8a43-d7475dfc280a"), 404)
    _checked(client.get(f"/api/v1/scans/{current}/diff", params={"base_scan_id": base}), 409)

    created = _checked(client.post("/api/v1/policies", json={
        "policy": _document([_rule("GPL-3.0-only", "deny")]), "created_by": "owner", "activate": True,
    }, headers=headers), 201).json()
    evaluation = _checked(client.get(base_status.removesuffix("/status") + "/policy-evaluation"), 200).json()
    item = next(f for f in evaluation["component_decisions"] if f["name"] == "widget")
    scope = {key: item[key] for key in ("ecosystem", "name", "version", "declared_license")}
    scope.update(rule_id=item["policy_rule_id"], usage=evaluation["usage"])
    approval = _checked(client.post("/api/v1/waivers", json=dict(
        requester="owner", reason="Scoped TEST_ONLY allowance", scan_id=base, scope=scope,
        expires_at=format_utc_iso(datetime.now(timezone.utc) + timedelta(days=1)),
    ), headers=headers), 201).json()
    _checked(client.post(f"/api/v1/waivers/{approval['waiver_id']}/decisions", json={
        "decision": "APPROVE", "actor": "reviewer", "comment": "Recorded TEST_ONLY approval",
    }, headers=headers), 200)
    response = _checked(_compare(gateway, base, current, policy_version_id=created["version_id"]), 200)
    assert response.headers["cache-control"] == "private, no-store"
    cross = response.json()
    assert cross["identity_relation"] == "cross_snapshot" and "当前" in cross["boundary_notice"]
    assert cross["base_scan"]["scan_id"] == base and cross["target_scan"]["scan_id"] == current
    assert cross["summary"]["waiver_regressions"] == 1 and cross["summary"]["new_blocked"] == 1
    change, = cross["policy_evaluation"]["component_decisions"]["regressed"]
    assert (change["before"]["status"], change["after"]["status"]) == ("WAIVED", "BLOCKED")
    waiver, = cross["policy_evaluation"]["waiver_changes"]["invalidated"]
    assert waiver["after"]["reason_code"] == "scope_mismatch"

    app = gateway.gateway.apps[owner["user"]["id"]]
    registry = app.state.scan_api_service._registry
    with monkeypatch.context() as ctx:
        ctx.setattr(app.state.policy_service.store, "clock", lambda: datetime.now(timezone.utc) + timedelta(days=2))
        expired = _checked(_compare(gateway, base, current), 200).json()
        assert expired["summary"]["waiver_regressions"] == 0
        assert expired["policy_evaluation"]["waiver_changes"]["invalidated"] == []
    git_base = _save_terminal_git(registry, old.run, 7801)
    git_target = _save_terminal_git(registry, new.run, 7802)
    same = _checked(_compare(gateway, git_base, git_target), 200).json()
    assert same["identity_relation"] == "same_project" and same["summary"]["waiver_regressions"] == 1
    assert _checked(client.get(f"/api/v1/scans/{git_target}/diff", params={"base_scan_id": git_base}), 200).json()["schema_version"] == "1.0"
    if capture := os.environ.get("OPENGUARD_TASK78_CAPTURE"):
        Path(capture).write_text(json.dumps({"cross_snapshot": cross, "same_project": same}, ensure_ascii=False), encoding="utf-8")

    queued = _queued(_zip(tmp_path / "queued.zip", _npm()), index=7803)
    registry.create(queued)
    assert _checked(_compare(gateway, queued.id, current), 409).json()["error"]["code"] == "not_ready"
    running = ScanRun.model_validate({**queued.model_dump(mode="json"), "status": "running", "stage": "ingestion",
                                      "progress": 5, "started_at": queued.created_at.isoformat()})
    registry.replace(running, expected_revision=1)
    assert _checked(_compare(gateway, base, running.id), 409).json()["error"]["code"] == "not_ready"
    _, no_stage = gateway.upload(owner, {k: v for k, v in _npm().items() if k != "LICENSE"}, filename="no-stage.zip")
    fresh = _checked(_compare(gateway, base, no_stage.run.id), 200).json()
    assert fresh["target_scan"]["scan_id"] == no_stage.run.id
    notice_db = gateway.roots[owner["user"]["id"]] / "notice_source.db"
    with closing(sqlite3.connect(notice_db)) as source, source:
        deleted = source.execute("DELETE FROM notice_source_zero_candidates WHERE scan_id=?", (no_stage.run.id,))
        assert deleted.rowcount == 1
    assert _checked(_compare(gateway, base, no_stage.run.id), 503).json()["error"]["code"] == "policy_source_unavailable"
    gateway.logout(owner)
    gateway.register("task78_peer")
    _checked(_compare(gateway, base, current), 404)
