"""Frozen governance structure, capacity, HTML text handling and prior-version rendering."""
from copy import deepcopy
from datetime import datetime, timezone, timedelta
from hashlib import sha256
from html import escape, unescape
import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from jsonschema import ValidationError as SchemaError
from pydantic import ValidationError

from app.domain.models import ScanRun
from app.p1.models import (
    P1AssessmentRef, P1ScanRef, P1ReportV2SnapshotV12, REPORT_DEPENDENCY_EVIDENCE_SCHEMA,
    REPORT_GOVERNANCE_SNAPSHOT_SCHEMA, REPORT_GOVERNANCE_SNAPSHOT_TITLE, report_v2_snapshot_adapter,
)
from app.p1.report_v2 import _render_json
from app.p1.report_v2_dependency_evidence import ReportItemCapacityError, dependency_observation
from app.p1.report_v2_governance import (
    GovernanceSourceError, capture_governance, governance_item_count, validate_governance_snapshot,
)
from app.p1.report_v2_html import render_report_html
from app.p1.report_v2_integrity import canonical, validate_html_appendix
from app.policy.models import PolicyCreateRequest, WaiverCreateRequest, WaiverDecisionRequest, format_utc_iso
from app.policy.store import PolicyStore
from test_p1_report_v2_v11_contract import _snapshot, _validator


APP = Path(__file__).resolve().parents[2]
CLOCK = datetime(2026, 1, 10, tzinfo=timezone.utc)
GOV = REPORT_GOVERNANCE_SNAPSHOT_SCHEMA


def fixed_v11():
    """Renderer input derived from Golden A; it is not a historical 1.1 archive."""
    with ZipFile(APP / "tests/fixtures/p1/report-v2-golden/legacy-v1.zip") as z:
        document = json.loads(z.read("a/report.json"))
    run = ScanRun.model_validate(next(r["content"] for r in document["sections"] if r["authority"] == "scan_facts"))
    sr = P1ScanRef.model_validate(document["binding"]["scan_ref"])
    ar = P1AssessmentRef.model_validate(document["binding"]["assessment_ref"])
    dep = dependency_observation(run, sr, remaining=20000)
    document["schema_version"] = "1.1"
    base = document["sections"][0]["snapshot_ref"].rsplit("/", 2)[0]
    document["sections"].append({
        "authority": "observation", "schema_version": REPORT_DEPENDENCY_EVIDENCE_SCHEMA,
        "title": "依赖证据", "source_ids": [run.id], "content_hash": sha256(canonical(dep)).hexdigest(),
        "snapshot_ref": base + "/" + str(len(document["sections"])) + "/content", "content": dep,
    })
    return document, run, sr, ar


def test_v11_fixed_input_keeps_json_and_has_deterministic_current_html():
    doc, *_ = fixed_v11()
    raw_json = _render_json(doc)
    html = render_report_html(doc)
    assert (len(raw_json), sha256(raw_json).hexdigest()) == (
        43472, "6a92ac61aa9ee467f497ca5c3cf4b4e8fe6184e7dff7f63dbc5fc20ef5279826",
    )
    # This is a fresh render from a fixed document. Saved artifacts retain the
    # independent original-byte replay assertions in test_p1_report_v2_golden.
    assert (len(html), sha256(html).hexdigest()) == (
        94020, "dc926307bc526344a4dbefe47aaed0cfe54da0438672211e723190e930880825",
    )
    assert render_report_html(doc) == html
    validate_html_appendix(html, raw_json)


@pytest.mark.parametrize("defect", ["valid", "missing", "duplicate", "missing_dependency", "bad_title", "wrong_scan"])
def test_versioned_envelope_model_and_schema(defect):
    envelope = _snapshot("1.1")
    envelope["schema_version"] = "1.2"
    member = {**envelope["sections"][-1], "schema_version": GOV, "title": REPORT_GOVERNANCE_SNAPSHOT_TITLE}
    envelope["sections"].append(member)
    if defect == "missing":
        envelope["sections"].pop()
    if defect == "duplicate":
        envelope["sections"].append(member)
    if defect == "missing_dependency":
        envelope["sections"].pop(-2)
    if defect == "bad_title":
        member["title"] = "unexpected"
    if defect == "wrong_scan":
        member["source_ids"] = ["scn_other"]
    schema = _validator("report-v2-snapshot-v1.2.schema.json")
    if defect == "valid":
        assert isinstance(report_v2_snapshot_adapter.validate_python(envelope), P1ReportV2SnapshotV12)
        schema.validate(envelope)
    else:
        with pytest.raises(ValidationError):
            report_v2_snapshot_adapter.validate_python(envelope)
        if defect != "wrong_scan":  # Dynamic cross-field equality is enforced by the DTO.
            with pytest.raises(SchemaError):
                schema.validate(envelope)


def capture(tmp_path):
    doc, run, sr, ar = fixed_v11()
    tenant = tmp_path / "tenant"
    tenant.mkdir(mode=0o700)
    store = PolicyStore(tenant / "policy.db", clock=lambda: CLOCK)
    store.initialize()
    take = lambda **extra: capture_governance(run, sr, ar, **{
        "policy_store": store, "root_license_reader": lambda r: {},
        "target_license": None, "policy_version_id": None, "remaining": 20000, **extra,
    })
    return doc, run, sr, ar, store, take


def test_capture_requires_available_sources_and_keeps_one_utc_instant(tmp_path):
    _, run, sr, ar, store, take = capture(tmp_path)
    record = take()
    assert record["captured_at"] == format_utc_iso(CLOCK)
    assert record["policy_evaluation"]["mode"] == record["governance_provenance"]["policy_source"] == "none"
    assert record["policy_evaluation"]["evaluated_at"] is None
    for arg in ({"policy_store": None}, {"root_license_reader": None}, {"root_license_reader": lambda _: None}):
        with pytest.raises(GovernanceSourceError, match="report_governance_source_unavailable"):
            take(**arg)
    with pytest.raises(GovernanceSourceError, match="policy_version_not_found"):
        take(policy_version_id="pol_00000000-0000-4000-8000-000000000000")
    count = governance_item_count(record)
    assert count > len(record["policy_evaluation"]["component_decisions"])
    assert take(remaining=count) == record
    with pytest.raises(ReportItemCapacityError):
        take(remaining=count - 1)
    with pytest.raises(ValueError):
        validate_governance_snapshot(record, run, sr, ar, "2026-01-01T21:00:00Z", remaining=count)
    explicit = store.create_policy(PolicyCreateRequest.model_validate({"policy": {
        "schema_version": "openguard-policy/1", "policy_id": "testing", "version": "1",
        "name": "Test policy", "rules": []}, "created_by": "owner", "activate": True}))
    assert take()["governance_provenance"]["policy_source"] == "active"
    pinned = take(policy_version_id=explicit.version_id)
    assert pinned["governance_provenance"]["policy_source"] == "explicit"
    assert pinned["governance_provenance"]["policy_sha256"] == explicit.policy_sha256


def test_frozen_ignored_waiver_audit_html_and_section_integrity(tmp_path):
    doc, run, sr, ar, store, take = capture(tmp_path)
    usage = {"commercial": False, "modified": False, "distributed": True, "network_service": False}
    note = 'TEST_ONLY 法务 / 合规确认\n第二行 & "引号"'
    created = store.create_waiver(WaiverCreateRequest.model_validate({
        "requester": "author", "reason": note, "expires_at": format_utc_iso(CLOCK+timedelta(days=1)),
        "scope": {"ecosystem": "npm", "name": "different", "version": "1.0.0", "rule_id": "review",
                  "declared_license": "MIT", "usage": usage},
    }))
    store.decide(created.waiver_id, WaiverDecisionRequest(decision="APPROVE", actor="reviewer", comment="reviewed"))
    content = take()
    assert content["captured_at"] == content["policy_evaluation"]["evaluated_at"]
    audit, = content["governance_provenance"]["waiver_audit"]
    assert audit == dict(waiver_id=created.waiver_id, status="ignored", reason=note, reason_code="scope_mismatch",
                         approver="reviewer", expires_at=created.expires_at)
    for mutate in (
        lambda r: r["governance_provenance"].update(ignored_waiver_ids=[]),
        lambda r: r["policy_evaluation"]["counts"].update(WAIVED=45),
        lambda r: r["license_compatibility"]["target_assessments"][0].update(evidence_ids=["ev_other"]),
        lambda r: r["policy_evaluation"].update(extra_field="unexpected"),
        lambda r: r["license_compatibility"]["matrix"].update(truncated=True),
    ):
        changed = deepcopy(content)
        mutate(changed)
        with pytest.raises(ValueError):
            validate_governance_snapshot(changed, run, sr, ar, content["captured_at"], remaining=20000)
    # Harmless markup as plain source text, including tag delimiters. No execution is involved.
    raw = 'TEST_ONLY <script></pre> & "quotes"\nsecond line'
    audit["reason"] = raw
    doc["schema_version"] = "1.2"
    doc["sections"].append({**doc["sections"][-1], "schema_version": GOV, "title": REPORT_GOVERNANCE_SNAPSHOT_TITLE,
                            "content":content, "content_hash":sha256(canonical(content)).hexdigest()})
    html = render_report_html(doc)
    start = html.decode().index('id="report-governance-audit"')
    end = html.decode().index('<pre id="report-document">', start)
    panel = html.decode()[start:end]
    assert escape(raw,quote=True) in panel and raw not in html.decode()
    assert created.waiver_id in panel and "reviewer" in panel and "scope_mismatch" in panel
    artifact = _render_json(doc)
    appendix = html.decode().split('<pre id="report-document">', 1)[1].split("</pre>", 1)[0]
    assert unescape(appendix).encode("utf-8") == artifact
    validate_html_appendix(html, artifact)


def test_refuse_truncated_matrix_from_real_zip(tmp_path):
    from itertools import combinations
    from app.headless_scan import scan_target
    from app.assessment.engine import facts_digest
    from test_task58_license_compatibility import _write_spdx_archive

    _, _, original_sr, original_ar, store, _ = capture(tmp_path)
    terms = ["MIT", "ISC", "Apache-2.0", "GPL-3.0-only", "BSD-2-Clause", "BSD-3-Clause",
             "LGPL-3.0-only", "LGPL-2.1-only", "MPL-2.0"]
    expressions = [f"{a} AND {b}" for a, b in combinations(terms, 2)][:31]
    path = tmp_path / "many-licenses.zip"
    _write_spdx_archive(path, "MIT", expressions)
    run = scan_target(path, package_root=APP.parent, usage={"distributed": True}).run
    facts = facts_digest(run)
    sr = original_sr.model_copy(update={"scan_id": run.id, "facts_hash": facts})
    ar = original_ar.model_copy(update={"scan_id": run.id, "facts_hash": facts})
    with pytest.raises(ReportItemCapacityError):
        capture_governance(run, sr, ar, target_license=None, policy_version_id=None, policy_store=store,
                           root_license_reader=lambda _: {}, remaining=20000)
