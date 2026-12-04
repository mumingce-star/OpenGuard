"""Immutable governance reports from a real isolated ZIP, Assessment and account policy store."""

import base64
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

import pytest

from app.api.main import create_default_app, report_v2_v12_writes_from_environment
from app.p1.models import REPORT_GOVERNANCE_SNAPSHOT_SCHEMA
from app.p1.notice_source_store import NoticeSourceStoreError
from app.p1.report_v2 import ReportV2Service
from app.p1.report_v2_dependency_evidence import base_archive_items
from app.p1.report_v2_governance import governance_item_count
from app.p1.report_v2_integrity import canonical, validate_html_appendix
from test_p1_report_v2_v11_integration import (
    _checked, _db_path, _error, _headers, _post, _report_path, _report_state, open_report_gateway,
)

FLAG = "OPENGUARD_ENABLE_REPORT_V2_1_2_WRITES"


@pytest.mark.parametrize("value,expected", [(None, False), ("0", False), ("1", True)])
def test_v12_composition_switch(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv(FLAG, raising=False)
    else:
        monkeypatch.setenv(FLAG, value)
    assert report_v2_v12_writes_from_environment() is expected


@pytest.mark.parametrize("bad", ["", " 1", "true", "01", "2"])
def test_v12_invalid_switch_rejected_before_initializing(monkeypatch, tmp_path, bad):
    monkeypatch.setenv(FLAG, bad)
    with pytest.raises(RuntimeError, match=FLAG):
        create_default_app(data_dir=tmp_path / "tenant")
    assert not (tmp_path / "tenant").exists()


@pytest.mark.parametrize("bad", [1, "1", None])
def test_v12_service_rejects_non_boolean_configuration(bad):
    with pytest.raises(ValueError):
        ReportV2Service(None, None, None, None, enable_v12_writes=bad)


def _real_scan(harness, materials=None):
    session = harness.register("task65_report_owner")
    pkg = {"name": "workspace", "version": "1.0.0", "license": "MIT", "dependencies": {"widget": "1.0.0"}}
    packages = {"": pkg, "node_modules/widget": {"version": "1.0.0", "license": "GPL-3.0-only"}}
    lock = {"name": pkg["name"], "version": pkg["version"], "lockfileVersion": 3, "packages": packages}
    scan_path, stored = harness.upload(session, {
        "package.json": json.dumps(pkg), "package-lock.json": json.dumps(lock),
        **({"NOTICE.txt": "Synthetic upstream notice."} if materials is None else materials),
    })
    path, _ = _report_path(harness, scan_path, stored)
    return session, scan_path, path


def _downloads(harness, metadata):
    result = {}
    for item in metadata["artifacts"]:
        response = _checked(harness.client.get(item["href"]), 200)
        raw = response.content
        digest = sha256(raw).digest()
        assert len(raw) == item["size_bytes"] and digest.hex() == item["content_hash"]
        assert response.headers["etag"] == '"sha256:' + digest.hex() + '"'
        assert response.headers["content-digest"] == "sha-256=:" + base64.b64encode(digest).decode() + ":"
        result[item["format"]] = (raw, response.headers["etag"], response.headers["content-digest"])
    return result


def _observation(blobs):
    document = json.loads(blobs["json"][0])
    row, = [row for row in document["sections"] if row["schema_version"] == REPORT_GOVERNANCE_SNAPSHOT_SCHEMA]
    return document, row["content"]


def test_v12_independent_switch_saved_byte_replay_and_parameter_identity(open_report_gateway, monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    with open_report_gateway(writes=False) as harness:
        session, _, path = _real_scan(harness)
        service = harness.gateway.apps[session["user"]["id"]].state.report_v2_service
        assert service.enable_v12_writes and not service.enable_v11_writes
        archive = _checked(_post(harness, session, path, "frozen", schema_version="1.2", target_license=" mit "), 200).json()
        blobs = _downloads(harness, archive)
        document, observation = _observation(blobs)
        assert observation["captured_at"] == document["created_at"] == archive["created_at"]
        assert observation["governance_provenance"]["policy_source"] == observation["policy_evaluation"]["mode"] == "none"
        assert observation["governance_provenance"]["requested_target_license"] == "MIT"
        assert observation["root_license_checks"] == []
        service.enable_v12_writes = False
        def forbidden(*args):
            pytest.fail("Archived reads and identical replays must not consult current policy, license materials, or renderer")
        monkeypatch.setattr(service.policy_store, "evaluation_inputs", forbidden)
        monkeypatch.setattr(service, "root_license_reader", forbidden)
        monkeypatch.setattr("app.p1.report_v2._render_html", forbidden)
        assert _downloads(harness, archive) == blobs
        replay = _post(harness, session, path, "frozen", schema_version="1.2", target_license="MIT")
        assert _checked(replay, 200).json() == archive
        _error(_post(harness, session, path, "frozen", schema_version="1.2", target_license="ISC"),
               409, "conflict", "idempotency_conflict")
        _error(_post(harness, session, path, "frozen", schema_version="1.2", target_license="MIT",
                     policy_version_id="pol_00000000-0000-4000-8000-000000000001"),
               409, "conflict", "idempotency_conflict")
        _error(_post(harness, session, path, "new", schema_version="1.2"), 409, "not_ready", "report_v2_1_2_write_disabled")


def test_v12_validation_missing_sources_and_empty_database_atomicity(open_report_gateway, monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    with open_report_gateway() as harness:
        session, _, path = _real_scan(harness)
        service = harness.gateway.apps[session["user"]["id"]].state.report_v2_service
        for version in ("1.0", "1.1"):
            for key in ("target_license", "policy_version_id"):
                response = _post(harness, session, path, "unused", schema_version=version, **{key: "present"})
                _error(response, 400, "invalid_argument", "report_governance_parameters_not_supported")
        for key, value, reason in (("target_license", "Unknown-License", "invalid_target_license"),
                                   ("policy_version_id", "invalid-id", "invalid_policy_version_id")):
            _error(_post(harness, session, path, "retryable", schema_version="1.2", **{key: value}),
                   400, "invalid_argument", reason)
        _error(_post(harness, session, path, "retryable", schema_version="1.2",
                     policy_version_id="pol_00000000-0000-4000-8000-000000000001"),
               404, "not_found", "policy_version_not_found")
        def unavailable(_):
            raise NoticeSourceStoreError("storage_unavailable")
        for name, value in (("policy_store", None), ("root_license_reader", None),
                            ("root_license_reader", unavailable)):
            with monkeypatch.context() as scoped:
                scoped.setattr(service, name, value)
                _error(_post(harness, session, path, "retryable", schema_version="1.2"),
                       503, "upstream_unavailable", "report_governance_source_unavailable")
        assert _report_state(_db_path(harness, session)) == [[], [], []]
        _checked(_post(harness, session, path, "retryable", schema_version="1.2"), 200)


@pytest.mark.parametrize("missing", [True, False], ids=["missing-stage", "input-binding-mismatch"])
def test_v12_strict_staged_zip_binding(open_report_gateway, monkeypatch, missing):
    monkeypatch.setenv(FLAG, "1")
    with open_report_gateway() as harness:
        session, _, path = _real_scan(harness)
        root = harness.roots[session["user"]["id"]]
        with closing(sqlite3.connect(root / "notice_source.db")) as db, db:
            if missing:
                changed = db.execute("DELETE FROM notice_source_staged").rowcount
            else:
                meta = json.loads(db.execute("SELECT input_json FROM notice_source_staged").fetchone()[0])
                meta["observed_input_digest"] = "0" * 64
                updated = canonical(meta)
                changed = db.execute("UPDATE notice_source_staged SET input_json=?,input_hash=?",
                                     (updated, sha256(updated).hexdigest())).rowcount
        assert changed == 1
        _error(_post(harness, session, path, "missing-staged-source", schema_version="1.2"),
               503, "upstream_unavailable", "report_governance_source_unavailable")
        assert _report_state(_db_path(harness, session)) == [[], [], []]


def test_v12_freezes_policy_and_eligible_waiver_across_expiry_revocation_and_deactivation(open_report_gateway, monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    with open_report_gateway() as harness:
        session, scan_path, path = _real_scan(harness)
        app = harness.gateway.apps[session["user"]["id"]]
        store = app.state.report_v2_service.policy_store
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        monkeypatch.setattr(store, "clock", lambda: now)
        headers = _headers(session)
        def post(resource, payload, status):
            return _checked(harness.client.post("/api/v1/" + resource, json=payload, headers=headers), status).json()
        policy = {"schema_version": "openguard-policy/1", "policy_id": "archive", "name": "Archive", "version": "1",
                  "rules": [{"rule_id": "needs-approval", "action": "deny", "licenses": ["GPL-3.0-only"],
                             "rationale": "Review this fixture"}]}
        policy_id = post("policies", {"created_by": "author", "policy": policy, "activate": True}, 201)["version_id"]
        def live():
            return _checked(harness.client.get(scan_path + "/policy-evaluation"), 200).json()
        held = live()
        assert held["overall_decision"] == "BLOCKED"
        item, = held["component_decisions"]
        scope = {k: item[k] for k in ("ecosystem", "name", "version", "declared_license")}
        scope.update(usage=held["usage"], rule_id=item["policy_rule_id"])
        waiver = post("waivers", {"requester": "operator", "scope": scope,
                                 "reason": "Synthetic line one\nAudit <note> & approval",
                                 "expires_at": (now + timedelta(hours=12)).isoformat(), "scan_id": held["scan_ref"]["scan_id"]}, 201)
        decisions = "waivers/" + waiver["waiver_id"] + "/decisions"
        post(decisions, {"decision": "APPROVE", "actor": "reviewer", "comment": "Approved"}, 200)
        for key, selectors, source in (("active", {}, "active"), ("explicit", {"policy_version_id": policy_id}, "explicit")):
            archived = _checked(_post(harness, session, path, key, schema_version="1.2", **selectors), 200).json()
            blobs = _downloads(harness, archived)
            _, observation = _observation(blobs)
            assert observation["policy_evaluation"]["overall_decision"] == "WAIVED"
            prov = observation["governance_provenance"]
            assert (prov["policy_version_id"], prov["policy_source"]) == (policy_id, source)
            assert prov["applied_waiver_ids"] == [waiver["waiver_id"]]
            if source == "active":
                active = archived, blobs
        now += timedelta(days=1)
        assert live()["overall_decision"] == "BLOCKED"
        assert _downloads(harness, archived) == blobs and _downloads(harness, active[0]) == active[1]
        # Rewind only the fixture clock so the independently tested REVOKE transition can run.
        now -= timedelta(days=1)
        post(decisions, {"decision": "REVOKE", "actor": "reviewer", "comment": "Revoked"}, 200)
        assert live()["overall_decision"] == "BLOCKED"
        post("policies/activate", {"version_id": None, "actor": "reviewer"}, 200)
        assert _downloads(harness, archived) == blobs and _downloads(harness, active[0]) == active[1]
        assert _checked(_post(harness, session, path, "active", schema_version="1.2"), 200).json() == active[0]


def test_v12_combined_capacity_rejects_all_writes(open_report_gateway, monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    with open_report_gateway() as harness:
        session, _, path = _real_scan(harness)
        service = harness.gateway.apps[session["user"]["id"]].state.report_v2_service
        archive = _checked(_post(harness, session, path, "measure", schema_version="1.2"), 200).json()
        document, gov = _observation(_downloads(harness, archive))
        sections = {s["authority"]: s["content"] for s in document["sections"]}
        base = base_archive_items(sections["scan_facts"], sections["formal_assessment"], document["binding"],
                                  [], [], [])
        service.max_included_items = base + governance_item_count(gov)
        prev = _report_state(_db_path(harness, session))
        _error(_post(harness, session, path, "above-limit", schema_version="1.2"),
               503, "upstream_unavailable", "report_generation_capacity_exceeded")
        assert _report_state(_db_path(harness, session)) == prev
        service.max_included_items = 20_000
        service.max_document_bytes = 64
        _error(_post(harness, session, path, "above-limit", schema_version="1.2"),
               503, "upstream_unavailable", "report_generation_capacity_exceeded")
        assert _report_state(_db_path(harness, session)) == prev
        service.max_document_bytes = 16 * 1024 * 1024
        _checked(_post(harness, session, path, "above-limit", schema_version="1.2"), 200)


@pytest.mark.parametrize("relative_path", ["LICENSE", "modules/example/LICENSE"], ids=["root", "nested"])
def test_v12_real_staged_license_scope(open_report_gateway, monkeypatch, relative_path):
    monkeypatch.setenv(FLAG, "1")
    raw = (Path(__file__).resolve().parents[1] / "fixtures/task33/is-number-7.0.0/license.txt").read_bytes()
    with open_report_gateway() as harness:
        session, _, path = _real_scan(harness, {relative_path: raw})
        archive = _checked(_post(harness, session, path, "staged-license", schema_version="1.2"), 200).json()
        _, governance = _observation(_downloads(harness, archive))
        checks = governance["root_license_checks"]
        if relative_path == "LICENSE":
            check, = checks
            assert check["file_path"] == relative_path and check["sha256"] == sha256(raw).hexdigest()
            assert check["root_package_id"] and check["declared_license"] == check["text_license"] == "MIT"
            assert check["support_state"] == "UNKNOWN" and not check["spdx_text_conflict"]
        else:
            assert checks == []


def test_zero_candidates_without_stage_fail_closed_for_v12_only(open_report_gateway, monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    with open_report_gateway() as harness:
        session, scan_path, path = _real_scan(harness, {})
        db = _db_path(harness, session)
        assert _report_state(db) == [[], [], []]
        archive = _checked(_post(harness, session, path, "verified-zero", schema_version="1.2"), 200).json()
        _, governance = _observation(_downloads(harness, archive))
        assert governance["root_license_checks"] == []
        scan_id = scan_path.removesuffix("/status").rsplit("/", 1)[-1]
        with closing(sqlite3.connect(db.with_name("notice_source.db"))) as source, source:
            deleted = source.execute("DELETE FROM notice_source_zero_candidates WHERE scan_id=?", (scan_id,))
            assert deleted.rowcount == 1
        before = _report_state(db)
        _error(_post(harness, session, path, "missing-proof", schema_version="1.2"),
               503, "upstream_unavailable", "report_governance_source_unavailable")
        assert _report_state(db) == before
        for version in ("1.0", "1.1"):
            old = _checked(_post(harness, session, path, "old-" + version, schema_version=version), 200).json()
            assert old["schema_version"] == version and set(_downloads(harness, old)) == {"html", "json"}


def test_v12_persisted_damage_rejected_and_no_rewrite(open_report_gateway, monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    with open_report_gateway() as harness:
        session, _, path = _real_scan(harness)
        archive = _checked(_post(harness, session, path, "original", schema_version="1.2"), 200).json()
        downloads = _downloads(harness, archive)
        html, content = (downloads[kind][0] for kind in ("html", "json"))
        validate_html_appendix(html, content, exact_bytes=True)
        # A whitespace change leaves equivalent JSON but changes the actual archived appendix bytes.
        prefix = b'<pre id="report-document">'
        assert html.count(prefix) == 1
        changed = html.replace(prefix, prefix + b" ")
        with pytest.raises(ValueError, match="report_html_appendix_mismatch"):
            validate_html_appendix(changed, content, exact_bytes=True)
        db_path = _db_path(harness, session)
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("UPDATE report_artifacts SET payload=? WHERE format='html'", (changed,))
        before = _report_state(db_path)
        for artifact in archive["artifacts"]:
            _error(harness.client.get(artifact["href"]), 503, "upstream_unavailable", "storage_unavailable")
        _error(_post(harness, session, path, "original", schema_version="1.2"),
               503, "upstream_unavailable", "storage_unavailable")
        assert _report_state(db_path) == before
