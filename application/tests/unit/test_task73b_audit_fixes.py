"""Permanent regression coverage for the TASK73B audit findings."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from threading import Barrier
from zipfile import ZipFile

import jsonschema
import pytest

from app.api.main import HistoryReader
from app.domain.models import ScanRun
from app.headless_scan import scan_target
from app.licenses.compatibility import evaluate_scan_compatibility
from app.persistence import SQLiteScanRunRegistry


def test_registry_concurrent_cold_open_ten_rounds(tmp_path):
    for round_number in range(10):
        database = tmp_path / f"cold-{round_number}.db"
        start = Barrier(4)

        def open_registry():
            start.wait(timeout=10)
            with SQLiteScanRunRegistry(database) as registry:
                return registry.active_count()

        with ThreadPoolExecutor(max_workers=4) as pool:
            clients = [pool.submit(open_registry) for _ in range(4)]
            assert [client.result(timeout=15) for client in clients] == [0] * 4
        with SQLiteScanRunRegistry(database) as registry:
            assert registry.active_count() == 0
        with closing(sqlite3.connect(database)) as db:
            assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
            assert db.execute("SELECT count(*) FROM registry_metadata").fetchone() == (1,)


@pytest.mark.parametrize("page_size", [1, 2, 10])
def test_history_pages_preserve_microseconds_ties_and_raw_snapshots(tmp_path, page_size):
    sample_path = Path(__file__).resolve().parents[2] / "examples/sample-scan-result.json"
    sample = json.loads(sample_path.read_bytes())
    times = [
        "2026-01-02T10:00:00Z",
        "2026-01-02T10:00:00.000001Z",
        "2026-01-02T10:00:00.100001Z",
        "2026-01-02T10:00:00.100001Z",
        "2026-01-02T09:59:59.999999Z",
        "2026-01-02T10:00:01Z",
    ]
    database = tmp_path / "history.db"
    ids = [f"scn_123e4567-e89b-12d3-a456-42661417400{i}" for i in range(len(times))]
    with SQLiteScanRunRegistry(database) as registry:
        for i in reversed(range(len(times))):
            run = ScanRun.model_validate({
                **sample, "id": ids[i], "created_at": times[i], "status": "queued",
                "stage": "queued", "progress": 0, "started_at": None,
                "finished_at": None, "errors": [], "idempotency_key": None,
            })
            registry.create(run)

    read_raw = "SELECT scan_id, created_at, run_json FROM scan_runs ORDER BY scan_id"
    with closing(sqlite3.connect(database)) as db:
        before = db.execute(read_raw).fetchall()
    with SQLiteScanRunRegistry(database) as reopened:
        reader = HistoryReader(reopened, None, b"task73b-history-test")
        actual = []
        cursor = None
        for _ in range(len(times)):
            page = reader.page(limit=str(page_size), cursor=cursor)
            actual.extend(row.scan_id for row in page.items)
            cursor = page.next_cursor
            if cursor is None:
                break
        assert cursor is None
        assert actual == [ids[i] for i in (5, 2, 3, 1, 0, 4)]
    with closing(sqlite3.connect(database)) as db:
        assert db.execute(read_raw).fetchall() == before


_AUDIT_PKG = Path(__file__).resolve().parents[3]
_AUDIT_FLAGS = {"distributed": True, "commercial": False, "modified": False, "network_service": False}
_AUDIT_EXPR = " OR ".join(("MIT", "Apache-2.0", "ISC", "BSD-2-Clause", "BSD-3-Clause", "MPL-2.0",
                          "GPL-3.0-only", "LGPL-2.1-only", "GPL-2.0-or-later", "EPL-2.0", "EUPL-1.2",
                          "BlueOak-1.0.0", "Artistic-2.0", "BSL-1.0", "NCSA", "UPL-1.0", "PostgreSQL", "Python-2.0"))


def _audit_zip_scan(tmp_path, files):
    path = tmp_path / "project.zip"
    with ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return scan_target(path, usage=_AUDIT_FLAGS, package_root=_AUDIT_PKG).run


def _audit_lock_scan(tmp_path, declaration):
    package = {"name": "audit-root", "version": "1.0.0", "license": "MIT",
               "dependencies": {"audit-lib": "1.2.3", "audit-control": "1.0.0"}}
    lock = {"lockfileVersion": 3, "packages": {"": package,
            "node_modules/audit-lib": {"version": "1.2.3", "license": declaration},
            "node_modules/audit-control": {"version": "1.0.0", "license": "ISC"}}}
    raw = json.dumps(lock).encode()
    run = _audit_zip_scan(tmp_path, {"package.json": json.dumps(package), "package-lock.json": raw})
    components = {c.name: c for c in run.components}
    licenses = {entry.id: entry for entry in run.licenses}
    assert licenses[components["audit-control"].license_expression_id].expression == "ISC"
    comp = components["audit-lib"]
    expr = licenses[comp.license_expression_id]
    item, = [e for e in run.evidence
             if e.locator == "package-lock.json:/packages/node_modules~1audit-lib/license"]
    assert item.id in expr.evidence_ids and item.content_hash.value == sha256(raw).hexdigest()
    assert item.verification_status.value == expr.verification_status.value == "pending"
    return run, comp, expr, item


@pytest.mark.parametrize("declaration", [_AUDIT_EXPR, "MIT OR " * 142 + "MIT" + "   "], ids=["234-chars", "1000-chars"])
def test_task73b_long_npm_lock_license_retains_source_and_whole_expression(tmp_path, declaration):
    assert len(declaration) in (234, 1000)
    run, _, expr, item = _audit_lock_scan(tmp_path, declaration)
    assert expr.expression == declaration.strip() and expr.normalized_ids == sorted({term.strip() for term in declaration.split(" OR ")})
    excerpt = json.dumps(declaration)
    assert item.excerpt == (excerpt if len(excerpt) <= 1000 else None)
    rows = evaluate_scan_compatibility(run, usage=_AUDIT_FLAGS, target_license="MIT")["target_assessments"]
    row, = [r for r in rows if r["name"] == "audit-lib"]
    assert row["declared_license"] and row["rule_id"] != "COMPAT-DEPENDENCY-UNDECLARED"


@pytest.mark.parametrize(("value","code"), [("M"*1001,"too_long"),("M"*4097,"too_long"),("M"*8193,"too_long"),
                                             ("MIT\nOR ISC","invalid_characters"),("LicenseRef-Local","unsupported"),
                                             (None,"invalid_value")],
                         ids=["length-1001","length-4097","length-8193","control-char","unsupported","not-text"])
def test_task73b_ineligible_lock_license_is_a_scoped_gap(tmp_path, value, code):
    run, comp, expr, item = _audit_lock_scan(tmp_path, value)
    assert expr.expression == "NOASSERTION" and not expr.normalized_ids
    assert item.excerpt is None and item.id in comp.evidence_ids
    error, = [e for e in run.errors if e.code == "npm_lock_license_"+code]
    assert error.recoverable and error.evidence_ids == [item.id]
    rows = evaluate_scan_compatibility(run, usage=_AUDIT_FLAGS, target_license="MIT")["target_assessments"]
    row, = [r for r in rows if r["name"] == "audit-lib"]
    assert row["declared_license"] is None
    assert (row["status"], row["rule_id"]) == ("UNKNOWN","COMPAT-DEPENDENCY-DECLARATION-REJECTED")


def test_task73b_frozen_and_new_ecosystems_match_p0_model(tmp_path):
    schema = json.loads((_AUDIT_PKG / "application/schemas/p0/scan-result.schema.json").read_bytes())
    assert schema == ScanRun.model_json_schema()
    checker = jsonschema.Draft202012Validator(schema)
    historic = json.loads((_AUDIT_PKG / "application/examples/sample-scan-result.json").read_bytes())
    checker.validate(historic)
    for ecosystem in ("npm", "pypi", "unknown"):
        historic["components"][0]["ecosystem"] = ecosystem
        checker.validate(historic)
    archives = {
        "golang": {"go.mod": "module example.invalid/sample\nrequire example.invalid/dep v1.2.3\n"},
        "cargo": {"Cargo.toml": '[package]\nname="sample"\nversion="0.1.0"\nlicense="MIT"\n[dependencies]\nreader="=1.2.3"\n'},
        "maven": {"pom.xml": "<project><modelVersion>4.0.0</modelVersion><groupId>org.sample</groupId>"
                  "<artifactId>sample</artifactId><version>1.0</version><dependencies><dependency>"
                  "<groupId>org.sample</groupId><artifactId>reader</artifactId><version>1.2.3</version>"
                  "</dependency></dependencies></project>"},
    }
    for ecosystem, files in archives.items():
        scratch = tmp_path / ecosystem
        scratch.mkdir()
        run = _audit_zip_scan(scratch, files)
        assert any(c.ecosystem == ecosystem for c in run.components)
        checker.validate(run.model_dump(mode="json"))


def test_task73b_archived_html_uses_the_same_formal_usage_and_retains_schema_bytes(tmp_path, monkeypatch):
    from test_p1_report_v2_v11_integration import open_report_gateway, _post, _headers
    from test_task65_report_v12 import _real_scan, _downloads, _observation

    schemas = Path(__file__).resolve().parents[2] / "schemas" / "p1"
    for name, digest in {
        "report-v2-snapshot.schema.json": "e1ecb78fd23300810b3afd54f484e8aed567475ab5af8b7844477adb87b3315a",
        "report-v2-snapshot-v1.1.schema.json": "4fff9e9361287d25433e699eb88ce7767a665c52e3f9ced2309f6a11704067d2",
        "report-v2-snapshot-v1.2.schema.json": "b5f764105e73ef92f9ca04d776ec4f6c741ab00ec20fb2e0ef41bd17628fa93d",
    }.items():
        assert sha256((schemas / name).read_bytes()).hexdigest() == digest
    monkeypatch.setenv("OPENGUARD_ENABLE_REPORT_V2_1_2_WRITES", "1")
    with open_report_gateway.__wrapped__(tmp_path, monkeypatch)() as gateway:
        session, scan, original_path = _real_scan(gateway)
        key = "task73b-explicit-usage"
        request = gateway.client.post(scan + "/assessments", headers=_headers(session),
            json={"request_id": key, "usage": {"commercial": False, "distributed": True}})
        assert request.status_code == 202
        job = gateway.client.get(scan + "/assessments/jobs/" + key).json()
        assert job["status"] == "succeeded"
        explicit_path = f"{scan}/assessments/{job['assessment_id']}/report-v2"
        for path, expected in [(original_path, None), (explicit_path, False)]:
            meta = _post(gateway, session, path, "task73b-usage", schema_version="1.2")
            assert meta.status_code == 200, meta.text
            blobs = _downloads(gateway, meta.json())
            document, observation = _observation(blobs)
            formal, = (s["content"] for s in document["sections"] if s["authority"] == "formal_assessment")
            assert formal["usage"]["commercial"] is expected
            assert observation["usage"]["commercial"] is False
            html = blobs["html"][0].decode().split('id="report-governance-audit"', 1)[1].split('</section>', 1)[0]
            label = "未声明（按默认否试算）" if expected is None else "否"
            assert f"<dt>商业使用</dt><dd><code>{label}</code></dd>" in html
            if expected is False:
                assert formal["usage"]["distributed"] is True
                distributed = "是" if observation["usage"]["distributed"] else "声明为是（本次按否试算）"
                assert f"<dt>对外分发</dt><dd><code>{distributed}</code></dd>" in html
