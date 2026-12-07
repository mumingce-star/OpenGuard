"""Offline account-gateway regressions for the six TASK86 workbench interfaces."""

from base64 import b64encode
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import socket
import sqlite3
from zipfile import ZipFile

from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient
import pytest

from app.api.main import create_default_app
from app.api.resource_roots import project_root_coverage
from app.domain.models import ScanRun
from app.local_accounts import LocalAccountGateway
from app.policy.models import canonical_digest
from app.scanners.monorepo_discovery import ROOT_INVENTORY_PRODUCER
from test_a4_local_zip_pipeline import _queued
from test_a6_report_delivery import _persisted_terminal
from test_task78_baseline_diff import _npm

ORIGIN = "http://127.0.0.1:48186"
POLICIES = "/api/v1/policies"
AUDIT = "/api/v1/policy-audit-events"
INDEX = "/api/v1/report-v2/snapshots"
RULES = "/api/v1/rules/obligations"
EXPRESSION = "/api/v1/licenses/evaluate-expression"
BENCHMARKS = "/api/v1/benchmarks/overview"
SCANS = "/api/v1/scans/"
ABSENT = "scn_123e4567-e89b-12d3-a456-000000008601"
PACKAGE = Path(__file__).resolve().parents[3]
HEADER_KEYS = {
    "cache-control", "content-type", "content-digest", "etag", "content-disposition",
    "x-content-type-options", "content-security-policy",
}


def _body(response, status=200, code=None):
    assert response.status_code == status, response.text
    payload = response.json()
    if code is not None:
        assert payload["error"]["code"] == code, payload
    return payload


def _download(response, *, media_type, cache, filename=None):
    digest = sha256(response.content).digest()
    assert response.headers["content-type"] == media_type
    assert response.headers["cache-control"] == cache
    assert response.headers["content-digest"] == f"sha-256=:{b64encode(digest).decode()}:"
    assert response.headers["etag"] == f'"sha256:{digest.hex()}"'
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers.get("content-disposition") == (
        f'attachment; filename="{filename}"' if filename else None
    )


@pytest.fixture(scope="session")
def evidence():
    records = {}

    def capture(label, response, method, path):
        records[label] = {
            "method": method, "path": path, "status": response.status_code,
            "headers": {key: value for key, value in response.headers.items() if key in HEADER_KEYS},
            "body": response.json(),
        }

    yield capture
    if target := os.environ.get("OPENGUARD_TASK86_CAPTURE"):
        Path(target).write_text(json.dumps({
            "schema_version": "openguard-task86-asgi-capture/1",
            "transport": "LocalAccountGateway ASGI", "data_scope": "TEST_ONLY", "responses": records,
        }, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    def deny_network(*args, **kwargs):
        pytest.fail("The TASK86 ASGI fixture may not use network sockets.")

    def guard(method):
        def guarded(sock, *args, **kwargs):
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                deny_network()
            return method(sock, *args, **kwargs)
        return guarded

    for name in ("connect", "connect_ex", "sendto", "sendmsg"):
        if method := getattr(socket.socket, name, None):
            monkeypatch.setattr(socket.socket, name, guard(method))
    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
        monkeypatch.setattr(socket, name, deny_network)
    for name in ("AI", "P2", "P2_AI", "PUBLIC_GIT", "ASSISTANT", "EXTERNAL_SCANNERS", "DURABLE_ZIP"):
        monkeypatch.setenv(f"OPENGUARD_ENABLE_{name}", "0")
    for name in ("ASSESSMENTS", "REPORT_V2_1_1_WRITES", "REPORT_V2_1_2_WRITES"):
        monkeypatch.setenv(f"OPENGUARD_ENABLE_{name}", "1")
    monkeypatch.setenv("OPENGUARD_WEB_ORIGINS", ORIGIN)
    local = LocalAccountGateway(
        root=tmp_path / "accounts", origins=(ORIGIN,), cookie_name="og_session_000000000086",
        app_factory=lambda path: create_default_app(data_dir=path, report_v2_lazy=True),
        frontend=PlainTextResponse("TEST_ONLY"),
    )
    with TestClient(local, base_url=ORIGIN) as client:
        yield client, local


def _register(client, name="task86-review-fixture"):
    session = _body(client.get("/api/v1/auth/session"))
    response = client.post("/api/v1/auth/register", json={"username": name, "password": "F8" + token_urlsafe(10)},
                           headers={"Origin": ORIGIN, "X-CSRF-Token": session["csrf_token"]})
    registered = _body(response, 201)
    client.headers.update({"Origin": ORIGIN, "X-CSRF-Token": registered["csrf_token"]})
    return registered["user"]["id"]


def _upload(client, files, *, name="fixture.zip", usage=None):
    target = BytesIO()
    with ZipFile(target, "w") as archive:
        for path, raw in files.items():
            archive.writestr(path, raw)
    fields = {"source_type": "zip"}
    if usage is not None:
        fields["usage"] = json.dumps(usage)
    accepted = _body(client.post(SCANS.rstrip("/"), data=fields,
                                 files={"file": (name, target.getvalue(), "application/zip")}), 202)
    path = SCANS + accepted["scan_id"]
    assert _body(client.get(path))["status"] in {"completed", "partial"}
    return path


def _assessment(client, path):
    job = _body(client.get(f"{path}/assessments/jobs/initial-{path.rsplit('/', 1)[-1]}"))
    assert job["status"] == "succeeded" and job["model_calls"] == 0
    return job["assessment_id"]


def _policy(client, version="1", *, description=None, activate=False):
    policy = {
        "schema_version": "openguard-policy/1", "policy_id": "workspace", "version": version,
        "name": "Workspace policies", "rules": [],
    }
    if description is not None:
        policy["description"] = description
    return _body(client.post(POLICIES, json={"policy": policy, "created_by": "Operator", "activate": activate}), 201)


def _safely_damage(path, trigger, statement, values=()):
    # Use a test-only account database and only an integrity-negative fixture.
    with closing(sqlite3.connect(path)) as data, data:
        if trigger:
            data.execute("DROP TRIGGER " + trigger)
        assert data.execute(statement, values).rowcount == 1


def test_multiroot_projection_is_evidence_owned(gateway, evidence):
    client, local = gateway
    account = _register(client)
    other = _npm(version="2.0.0", name="nested-root")
    payload = json.loads(other["package.json"])
    payload["license"] = "Apache-2.0"
    other["package.json"] = json.dumps(payload).encode()
    path = _upload(client, _npm(name="primary-root") | {"feature/" + k: v for k, v in other.items()} | {
        "empty-go/go.mod": b"module example.test/empty\n\ngo 1.23\n",
        "vendor/ignored/package.json": b'{"name":"excluded","version":"1.0.0"}',
    })
    resources = client.get(path + "/resources")
    body = _body(resources)
    roots = {row["root_path"]: row for row in body["project_roots"]}
    assert set(roots) == {".", "feature", "empty-go"} and body["project_root_inventory_complete"]
    assert roots["empty-go"]["root_id"] is None and roots["empty-go"]["status"] == "unobserved"
    assert roots["empty-go"]["manifest_paths"] == ["empty-go/go.mod"]
    assert roots["empty-go"]["ecosystem"] == "golang"
    assert roots["."]["name"] == "primary-root" and roots["feature"]["name"] == "nested-root"
    assert roots["."]["manifest_paths"] == ["package.json"]
    assert roots["feature"]["manifest_paths"] == ["feature/package.json"]
    widgets = {row["resource"]["version"]: row["resource"]["id"] for row in body["items"]
               if row["resource"]["name"] == "widget"}
    assert body["resource_root_map"][widgets["1.0.0"]] == "."
    assert body["resource_root_map"][widgets["2.0.0"]] == "feature"
    assert all(roots[key]["resource_count"] == 2 for key in (".", "feature"))
    assert all(roots[key]["licensed_resource_count"] == 2 for key in (".", "feature"))
    filtered = _body(client.get(path + "/resources", params={"kind": "ai_asset"}))
    assert filtered["items"] == [] and filtered["total"] == 0 and filtered["filters"]["kind"] == "ai_asset"
    assert filtered["project_roots"] == body["project_roots"]
    assert filtered["resource_root_map"] == body["resource_root_map"]
    compatibility = client.get(path + "/license-compatibility")
    observed = _body(compatibility)
    checks = {check["root_path"]: check for check in observed["root_checks"]}
    assert observed["root_license_source_available"] and set(checks) == {".", "feature"}
    assert checks["feature"]["spdx_text_conflict"] is True and checks["."]["spdx_text_conflict"] is False
    assert checks["feature"]["file_path"] == "feature/LICENSE"
    assert checks["feature"]["sha256"] == sha256(other["LICENSE"]).hexdigest()

    registry = local.apps[account].state.scan_api_service._registry
    run = registry.get(path.rsplit("/", 1)[-1]).run
    legacy_provenance = run.provenance.model_copy(
        update={"tool_versions": [tool for tool in run.provenance.tool_versions if tool != ROOT_INVENTORY_PRODUCER]})
    legacy = run.model_copy(update={
        "provenance": legacy_provenance,
        "evidence": [entry for entry in run.evidence if entry.producer != ROOT_INVENTORY_PRODUCER],
    })
    old_roots, _, complete = project_root_coverage(legacy)
    assert not complete and {row.root_path for row in old_roots} == {".", "feature"}
    evidence("resources_multiroot", resources, "GET", path + "/resources")
    evidence("license_compatibility_live", compatibility, "GET", path + "/license-compatibility")


def test_single_root_and_unattributed_components(gateway):
    client, local = gateway
    account = _register(client)
    path = _upload(client, _npm())
    response = _body(client.get(path + "/resources"))
    assert len(response["project_roots"]) == 1 and set(response["resource_root_map"].values()) == {"."}
    service = local.apps[account].state.scan_api_service
    run = service._registry.get(path.rsplit("/", 1)[-1]).run
    dependency = next(component for component in run.components if component.id != response["project_roots"][0]["root_id"])
    root = next(component for component in run.components if component.id != dependency.id)
    unbound = dependency.model_copy(update={"evidence_ids": ["evd_123e4567-e89b-12d3-a456-000000008601"]})
    _, mapped, _ = project_root_coverage(run.model_copy(update={"components": [root, unbound]}))
    assert root.id in mapped and dependency.id not in mapped


def test_used_roots_show_linked_omissions_without_inventing_roots(gateway):
    client, _ = gateway
    _register(client)
    files = {f"{directory}/{name}": raw for directory in ("left", "right")
             for name, raw in _npm(name=f"{directory}-project").items()}
    files.update({f"{directory}/a/b/c/d/package.json": b'{"name":"too-deep","version":"1.0.0"}'
                  for directory in ("left", "right")})
    path = _upload(client, files)
    response = _body(client.get(path + "/resources"))
    assert not response["project_root_inventory_complete"]
    assert {row["root_path"]: row["status"] for row in response["project_roots"]} == {"left": "partial", "right": "partial"}


def test_license_check_capability_and_corrupt_source(gateway, monkeypatch):
    client, local = gateway
    account = _register(client)
    scan = _upload(client, {"package.json": b'{"name":"no-license-file","version":"1.0.0","license":"MIT"}'})
    service = local.apps[account].state.scan_api_service
    path = scan + "/license-compatibility"
    with monkeypatch.context() as patch:
        patch.setattr(service, "_root_license_reader", None)
        no_reader = _body(client.get(path))
        assert no_reader["root_checks"] == [] and no_reader["root_license_source_available"] is False
    database = local.store.account_root(account) / "notice_source.db"
    scan_id = scan.rsplit("/", 1)[-1]
    _safely_damage(database, None, "UPDATE notice_source_zero_candidates SET record_hash=? WHERE scan_id=?",
                   ("0" * 64, scan_id))
    _body(client.get(path), 503, "storage_unavailable")
    _body(client.get(scan + "/sarif"), 503, "policy_source_unavailable")


def _dependencies(shared, changing):
    manifest = {"name": "workspace", "version": "1.0.0", "license": "MIT",
                "dependencies": {shared: "1.0.0", changing: "1.0.0"}}
    lock = {"name": "workspace", "lockfileVersion": 3, "packages": {
        "": manifest, f"node_modules/{shared}": {"version": "1.0.0", "license": "GPL-3.0-only"},
        f"node_modules/{changing}": {"version": "1.0.0", "license": "AGPL-3.0-only"},
    }}
    return {"package.json": json.dumps(manifest), "package-lock.json": json.dumps(lock), "LICENSE": _npm()["LICENSE"]}


def test_sarif_single_and_baseline_gateway(gateway, evidence):
    client, local = gateway
    _body(client.get(SCANS + ABSENT + "/sarif"), 401, "auth_login_required")
    _register(client)
    old = _upload(client, _dependencies("shared", "old-widget"), name="baseline.zip")
    current = _upload(client, _dependencies("shared", "new-widget"), name="target.zip", usage={"distributed": True})
    route = current + "/sarif"
    single = client.get(route)
    body = _body(single)
    assert body["version"] == "2.1.0"
    assert all("baselineState" not in result for result in body["runs"][0]["results"])
    _download(single, media_type="application/sarif+json; charset=utf-8", cache="private, no-store")
    parameters = {"base_scan_id": old.rsplit("/", 1)[-1], "target_license": "MIT", "download": "true"}
    baseline = client.get(route, params=parameters)
    report = _body(baseline)["runs"][0]
    states = {item["baselineState"] for item in report["results"]}
    assert states == {"new", "unchanged", "absent"}
    assert all(item["level"] == "note" for item in report["results"] if item["baselineState"] == "absent")
    props = report["invocations"][0]["properties"]
    assert props["baseline_compared"] and props["context_warnings"][0]["field"] == "scan.usage"
    _download(baseline, media_type="application/sarif+json; charset=utf-8", cache="private, no-store",
              filename=f'openguard-{current.rsplit("/", 1)[-1]}.sarif.json')
    assert baseline.headers["content-security-policy"] == "sandbox allow-downloads; default-src 'none'; base-uri 'none'; form-action 'none'"
    assert baseline.content == client.get(route, params=parameters).content
    for suffix in ("?unknown=x", "?download=true&download=false", "?download=yes", "?base_scan_id="):
        _body(client.get(route + suffix), 400, "invalid_argument")
    _body(client.get(route, params={"target_license": "MIT OR ISC"}), 400, "invalid_target_license")
    evidence("sarif_baseline_download", baseline, "GET", route)
    evidence("sarif_single", single, "GET", route)
    with TestClient(local, base_url=ORIGIN) as peer:
        _register(peer, "task86-peer-sarif")
        peer_path = _upload(peer, _npm(), name="peer.zip")
        _body(peer.get(route), 404, "scan_not_found")
        _body(peer.get(peer_path + "/sarif", params={"base_scan_id": parameters["base_scan_id"]}), 404, "scan_not_found")


def test_sarif_lifecycle_and_missing_evidence_are_fail_closed(gateway, tmp_path, evidence):
    client, local = gateway
    account = _register(client)
    _body(client.get(SCANS + ABSENT + "/sarif"), 404, "scan_not_found")
    registry = local.apps[account].state.scan_api_service._registry
    archive = tmp_path / "queued.bin"
    archive.write_bytes(b"synthetic")
    queued = _queued(archive, 86)
    registry.create(queued)
    route = SCANS + queued.id + "/sarif"
    _body(client.get(route), 409, "not_ready")
    data = queued.model_dump(mode="python")
    data.update(status="running", stage="ingestion", progress=5, started_at=queued.created_at)
    registry.replace(ScanRun.model_validate(data), expected_revision=1)
    _body(client.get(route), 409, "not_ready")
    data.update(status="cancelled", finished_at=queued.created_at)
    registry.replace(ScanRun.model_validate(data), expected_revision=2)
    _body(client.get(route), 409, "not_comparable")
    incomplete = _persisted_terminal(registry, partial=True)
    incomplete_response = client.get(SCANS + incomplete.id + "/sarif")
    _body(incomplete_response, 503, "policy_source_unavailable")
    evidence("sarif_missing_inventory", incomplete_response, "GET", SCANS + incomplete.id + "/sarif")


def test_policy_export_full_or_specific_and_timeline(gateway, evidence):
    client, local = gateway
    _body(client.get(POLICIES + "/export"), 401, "auth_login_required")
    account = _register(client)
    _body(client.get(POLICIES))
    store = local.apps[account].state.policy_service.store
    now = datetime(2026, 12, 1, 1, 2, 3, tzinfo=timezone.utc)
    store.clock = lambda: now
    first = _policy(client, activate=True)
    now += timedelta(microseconds=200000)
    second = _policy(client, "2")
    assert _body(client.get(AUDIT, params={"limit": 1}))["items"][0]["target_id"] == second["version_id"]
    _body(client.post(POLICIES + "/activate", json={"version_id": None, "actor": "Reviewer"}))
    _body(client.post(POLICIES + "/activate", json={"version_id": first["version_id"], "actor": "Reviewer"}))
    waiver_body = {
        "scope": {"ecosystem": "npm", "name": "example", "version": "1.2.3", "declared_license": "MIT",
                  "rule_id": "review-required",
                  "usage": {"commercial": False, "distributed": False, "modified": False, "network_service": False}},
        "requester": "Operator", "reason": "Scoped review", "expires_at": (now + timedelta(days=2)).isoformat().replace("+00:00", "Z"),
    }
    waiver = _body(client.post("/api/v1/waivers", json=waiver_body), 201)
    route = f'/api/v1/waivers/{waiver["waiver_id"]}/decisions'
    for action in ("APPROVE", "REVOKE"):
        _body(client.post(route, json={"decision": action, "actor": "Reviewer", "comment": "Example decision"}))
    export_path = POLICIES + "/export"
    exported = client.get(export_path, params={"download": "true"})
    bundle = _body(exported)
    assert bundle["schema_version"] == "openguard-policy-export/1"
    assert bundle["active_version_id"] == first["version_id"]
    assert bundle["bundle_sha256"] == canonical_digest({k: v for k, v in bundle.items() if k != "bundle_sha256"})
    assert [x["version_id"] for x in bundle["versions"]] == [second["version_id"], first["version_id"]]
    assert all(record["policy_sha256"] == canonical_digest(record["policy"]) for record in bundle["versions"])
    _download(exported, media_type="application/json", cache="no-store", filename="openguard-policy-export.json")
    selected = _body(client.get(export_path, params={"version_id": second["version_id"]}))
    assert [record["version_id"] for record in selected["versions"]] == [second["version_id"]]
    _body(client.get(export_path, params={"version_id": "pol_00000000-0000-4000-8000-000000000086"}), 404,
          "policy_version_not_found")
    _body(client.get(export_path + "?download=true&download=false"), 400, "invalid_argument")
    timeline = client.get(AUDIT)
    history = _body(timeline)
    assert history["total"] == 8
    assert {row["action"] for row in history["items"]} == {
        "CREATE_VERSION", "ACTIVATE", "DEACTIVATE", "REQUEST", "APPROVE", "REVOKE",
    }
    page = _body(client.get(AUDIT, params={"kind": "waiver_event", "limit": 1, "offset": 1}))
    assert page["total"] == 3 and page["has_more"] and page["items"][0]["action"] == "APPROVE"
    assert all(len(row["digest_sha256"]) == 64 for row in history["items"])
    assert _body(client.get(AUDIT, params={"offset": 90}))["items"] == []
    _body(client.get(AUDIT + "?limit=0"), 400, "invalid_argument")
    evidence("policy_export", exported, "GET", export_path)
    evidence("policy_audit", timeline, "GET", AUDIT)


def test_policy_export_refuses_private_legacy_text_and_corrupt_audit(gateway, evidence):
    client, local = gateway
    account = _register(client)
    address = "sample-review" + chr(64) + "fixture.invalid"
    record = _policy(client, description="Escalation contact " + address, activate=True)
    bundle = client.get(POLICIES + "/export", params={"download": "true"})
    _body(bundle, 503, "policy_export_sensitive_content")
    assert address not in bundle.text and "content-disposition" not in bundle.headers
    _body(client.get(AUDIT), 200)
    database = local.store.account_root(account) / "policy.db"
    _safely_damage(database, "immutable_policy_versions_UPDATE",
                   "UPDATE policy_versions SET digest=? WHERE id=?", ("0" * 64, record["version_id"]))
    rejected = client.get(AUDIT, params={"kind": "waiver_event", "offset": 100})
    _body(rejected, 503, "policy_storage_unavailable")
    evidence("policy_corrupt_outside_page", rejected, "GET", AUDIT)
    evidence("policy_private_export_rejected", bundle, "GET", POLICIES + "/export")


def test_report_index_empty_and_historical_versions(gateway, evidence):
    client, local = gateway
    _body(client.get(INDEX), 401, "auth_login_required")
    account = _register(client)
    database = local.store.account_root(account) / "report_v2.db"
    empty = client.get(INDEX)
    assert _body(empty) == {"schema_version": "openguard-report-v2-index/1", "items": [],
                             "total": 0, "limit": 25, "offset": 0, "has_more": False}
    assert not database.exists()
    old = _upload(client, _npm(name="first-project"), name="first.zip")
    current = _upload(client, _npm(name="second-project"), name="second.zip")
    old_assessment, current_assessment = _assessment(client, old), _assessment(client, current)
    artifacts = {}
    for version, path, assessment in (("1.0", old, old_assessment), ("1.1", old, old_assessment),
                                       ("1.2", current, current_assessment)):
        route = f"{path}/assessments/{assessment}/report-v2"
        snapshot = _body(client.post(route, json={"schema_version": version, "idempotency_key": "fixture-" + version}))
        artifacts[version] = {entry["format"]: entry["href"] for entry in snapshot["artifacts"]}
    index = client.get(INDEX)
    data = _body(index)
    assert data["total"] == 3 and database.exists()
    assert [row["schema_version"] for row in data["items"]] == ["1.2", "1.1", "1.0"]
    for row in data["items"]:
        assert sorted(row["artifact_formats"]) == ["html", "json"]
        assert row["download_urls"] == artifacts[row["schema_version"]]
        assert all(link.startswith(SCANS) for link in row["download_urls"].values())
        assert (row["overall_decision"] is not None) == (row["schema_version"] == "1.2")
        assert row["project_name"]
    older = _body(client.get(INDEX, params={"scan_id": old.rsplit("/", 1)[-1], "limit": 1}))
    assert older["total"] == 2 and older["has_more"]
    second_page = _body(client.get(INDEX, params={"assessment_id": old_assessment, "limit": 1, "offset": 1}))
    assert second_page["items"][0]["schema_version"] == "1.0" and not second_page["has_more"]
    _body(client.get(INDEX + "?scan_id=x&scan_id=y"), 400, "invalid_argument")
    with TestClient(local, base_url=ORIGIN) as peer:
        other = _register(peer, "task86-peer-archive")
        assert _body(peer.get(INDEX, params={"assessment_id": old_assessment}))["items"] == []
        assert not (local.store.account_root(other) / "report_v2.db").exists()
    assert sha256((PACKAGE / "application/backend/app/p1/models.py").read_bytes()).hexdigest() == (
        "a37ad9dd6e851d47e5c3dbe36ff45f98ac3106f864581c8034d00928498e73f5")
    evidence("archive_empty_without_db", empty, "GET", INDEX)
    evidence("archive_three_versions", index, "GET", INDEX)


def test_report_index_checks_every_matched_row_before_paging(gateway, evidence):
    client, local = gateway
    account = _register(client)
    path = _upload(client, _npm())
    route = f"{path}/assessments/{_assessment(client, path)}/report-v2"
    first = _body(client.post(route, json={"schema_version": "1.0", "idempotency_key": "old"}))
    _body(client.post(route, json={"schema_version": "1.1", "idempotency_key": "new"}))
    database = local.store.account_root(account) / "report_v2.db"
    _safely_damage(database, None, "UPDATE report_snapshots SET payload_hash=? WHERE snapshot_id=?",
                   ("0" * 64, first["snapshot_id"]))
    damaged = client.get(INDEX, params={"limit": 1})
    _body(damaged, 503, "storage_unavailable")
    evidence("archive_corrupt_outside_page", damaged, "GET", INDEX)


def test_rules_and_expression_actual_gateway(gateway, evidence):
    client, _ = gateway
    _body(client.get(RULES), 401, "auth_login_required")
    _register(client)
    rules = client.get(RULES)
    doc = _body(rules)
    assert doc["total_rules"] == len(doc["rules"]) == 40 and doc["ruleset_version"] == "2026.12.1"
    assert len(doc["allowed_with_exceptions"]) == 6 and sum(doc["severity_counts"].values()) == 40
    filtered = _body(client.get(RULES, params={"q": "mIt"}))
    assert 0 < filtered["filtered_total"] < 40
    action = doc["rules"][0]["obligation"]["action"]
    assert all(item["obligation"]["action"] == action for item in _body(client.get(RULES, params={"action": action}))["rules"])
    _body(client.get(RULES + "?severity=high&severity=low"), 400, "invalid_argument")
    expression = "(MIT OR Apache-2.0) AND GPL-3.0-only WITH Classpath-exception-2.0"
    answer = client.post(EXPRESSION, json={"expression": expression, "target_license": "MIT", "usage": {"distributed": True}})
    result = _body(answer)
    left, right = result["ast"]["children"]
    assert result["ast"]["kind"] == "and" and left["kind"] == "or" and right["kind"] == "term"
    assert right["exception"] == "Classpath-exception-2.0" and right["exception_allowed"]
    assert result["leaf_licenses"] == ["Apache-2.0", "GPL-3.0-only", "MIT"] and result["valid_spdx"]
    assert result["formal_effect"] == "advisory_only" and result["disclaimer"] == "OpenGuard 不构成法律意见"
    assert result["matched_rules"] and answer.headers["cache-control"] == "no-store"
    unsupported = client.post(EXPRESSION, json={"expression": "MIT WITH Feature-Exception OR Unknown-License",
                                               "target_license": "MIT"})
    value = _body(unsupported)
    assert value["disallowed_exceptions"] == ["Feature-Exception"]
    assert value["unknown_tokens"] == ["Unknown-License"] and value["ast"] is None and not value["valid_spdx"]
    assert value["compatibility"]["status"] == "UNKNOWN"
    choices = ["MIT OR ISC", "Unlicense OR Zlib", "0BSD OR MIT-0", "BSD-2-Clause OR BSD-3-Clause",
               "Apache-2.0 OR CC0-1.0", "MPL-2.0 OR EPL-2.0", "PostgreSQL OR NCSA"]
    over_budget = client.post(EXPRESSION, json={"expression": " AND ".join(f"({choice})" for choice in choices)})
    _body(over_budget, 422, "expression_budget_exceeded")
    _body(client.post(EXPRESSION, json={"expression": "MIT", "target_license": "MIT OR ISC"}), 400, "invalid_target_license")
    evidence("rules_catalog", rules, "GET", RULES)
    evidence("spdx_recursive", answer, "POST", EXPRESSION)
    evidence("spdx_unrecognized", unsupported, "POST", EXPRESSION)
    evidence("spdx_budget_exceeded", over_budget, "POST", EXPRESSION)


def test_expression_csrf_origin_json_and_size_boundaries(gateway, evidence):
    client, local = gateway
    _body(client.post(EXPRESSION, headers={"Origin": ORIGIN}, json={"expression": "MIT"}), 401, "auth_login_required")
    account = _register(client)
    forged = client.post(EXPRESSION, headers={"X-CSRF-Token": "incorrect"}, json={"expression": "MIT"})
    _body(forged, 403, "auth_csrf_rejected")
    for extra in ({"Origin": "https://external.invalid"}, {"Sec-Fetch-Site": "cross-site"}):
        _body(client.post(EXPRESSION, headers=extra, json={"expression": "MIT"}), 403, "auth_origin_rejected")
    _body(client.get(RULES))
    app = local.apps[account]
    with TestClient(app, base_url=ORIGIN) as direct:
        _body(direct.post(EXPRESSION, json={"expression": "MIT"}), 403, "origin_rejected")
    invalid = (
        b'{"expression":"MIT","expression":"ISC"}', b'{"expression":"MIT","usage":{"commercial":NaN}}',
        b'{"expression":"MIT","usage":{"commercial":1e999}}', b'{"expression":"MIT","usage":{"distributed":"true"}}',
        b'{"expression":"MIT","extra":1}', b'{"expression":"\\u0001MIT"}', b'["MIT"]',
    )
    for raw in invalid:
        _body(client.post(EXPRESSION, headers={"Content-Type": "application/json"}, content=raw), 422,
              "expression_request_invalid")
    _body(client.post(EXPRESSION, headers={"Content-Type": "text/plain"}, content="MIT"), 422, "request_invalid")
    _body(client.post(EXPRESSION, headers={"Content-Type": "application/json"}, content=b" " * 4097), 413, "request_too_large")
    _body(client.post(EXPRESSION, json={"expression": "a" * 1001}), 422, "expression_request_invalid")
    assert _body(client.post(EXPRESSION, json={"expression": "  MIT \n"}))["input_expression"] == "MIT"
    evidence("expression_csrf_rejected", forged, "POST", EXPRESSION)


def test_benchmarks_overview_is_exact_frozen_projection(gateway, evidence, tmp_path, monkeypatch):
    from app.api import benchmarks_workbench

    client, _ = gateway
    _body(client.get(BENCHMARKS), 401, "auth_login_required")
    _register(client)
    captured = client.get(BENCHMARKS)
    result = _body(captured)
    projection = result["bench_v2"]
    assert projection["manifest_sha256"] == "e87c2b6c329cb91b7142a5eea598c1a7975aaafd3adb507346bb145314f06428"
    assert projection["total_cases"] == projection["filtered_total"] == 41
    assert projection["split_counts"] == {"dev": 26, "holdout": 15}
    assert projection["ecosystem_counts"] == {"cargo": 4, "golang": 4, "governance": 9, "maven": 8, "npm": 9, "pypi": 7}
    snapshot = PACKAGE / "application/benchmarks/verified_evidence_summary.json"
    reference = json.loads(snapshot.read_bytes())
    assert result["verified_evidence"] == reference and reference["is_live_run"] is False
    assert reference["ablation_v4"]["arms"]["A1"]["critical_safety_errors"] is None
    filtered = _body(client.get(BENCHMARKS, params={"ecosystem": "golang", "q": "MATCHING"}))["bench_v2"]
    assert filtered["total_cases"] == 41 and filtered["filtered_total"] == 1
    assert filtered["cases"][0]["case_id"] == "go_matching_lock" and filtered["cases"][0]["assertion_tags"]
    assert not any(fragment in captured.content for fragment in (b"/Users/", b"/home/", b"@example.", b"Bearer" + b" "))
    _body(client.get(BENCHMARKS + "?ecosystem=unknown"), 400, "invalid_argument")
    _body(client.get(BENCHMARKS + "?q=x&q=y"), 400, "invalid_argument")
    monkeypatch.setattr(benchmarks_workbench, "_ROOT", tmp_path)
    _body(client.get(BENCHMARKS), 503, "benchmark_evidence_unavailable")
    evidence("benchmarks_frozen_overview", captured, "GET", BENCHMARKS)
