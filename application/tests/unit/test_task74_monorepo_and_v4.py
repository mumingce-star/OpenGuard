"""Public ZIP and CLI regressions for bounded discovery and saved v4 bindings."""

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

import pytest

from app.domain.models import ComponentType, ScanRun
from app.scanners.monorepo_discovery import PRODUCER, application_manifest_paths
from app.p2.v4_action_plan import build_context
from test_task45_dependency_evidence_real_zip import _open_zip_gateway
from test_task50_v4_integration import (
    base_setup, create_analysis, no_network, read_analysis, v4_app, v4_settings,
)
from test_p2_contract import create
from test_task33_material_claims import get as read_claims
from test_task39_p4_closure import MIT, _bind_scanned_run, _queued, _run, _scan_zip_into_assessment, _task44_zip, upload
from test_task54_multi_ecosystem_chain import _assessment, _headers

PACKAGE = Path(__file__).resolve().parents[3]
NOISE = (
    ".git", ".hg", ".svn", "node_modules", "vendor", "target", "dist", "build", ".venv",
    "venv", "__pycache__", "site-packages", ".pytest_cache", "tests", "test",
    "fixtures", "samples", "examples", "__tests__",
)


def npm(name, version="1.1.0", *, license="MIT"):
    return json.dumps(
        {"name": name, "version": "1.0.0", "license": license, "dependencies": {"shared": version}},
    ).encode()


def lock(version):
    return json.dumps({
        "lockfileVersion": 3,
        "packages": {"node_modules/shared": {"version": version, "license": "MIT"}},
    }).encode()


def mixed_files():
    return {
        "apps/web/package.json": npm("web", "1.1.0"),
        "apps/web/package-lock.json": lock("1.1.0"),
        "apps/web/LICENSE": MIT,
        "apps/admin/package.json": npm("admin", "2.2.0", license="Apache-2.0"),
        "apps/admin/package-lock.json": lock("2.2.0"),
        "workers/py/pyproject.toml": b'[project]\nname="worker"\nversion="1.0.0"\nlicense="MIT"\ndependencies=["demo==1.0.0"]\n',
        "workers/go/go.mod": b"module example.invalid/tools\nrequire example.invalid/lib v1.0.0\n",
        "workers/rust/Cargo.toml": b'[package]\nname="library"\nversion="1.0.0"\nlicense="MIT"\n[dependencies]\nserde="=1.0.0"\n',
        "workers/java/pom.xml": b"<project><modelVersion>4.0.0</modelVersion><groupId>org.demo</groupId><artifactId>worker</artifactId><version>1.0.0</version><dependencies><dependency><groupId>org.demo</groupId><artifactId>external</artifactId><version>1.0.0</version></dependency></dependencies></project>",
    }


def cli(target, *, format="json", extra=()):
    result = subprocess.run([sys.executable, "-B", str(PACKAGE / "openguard.py"), "scan",
                             str(target), "--format", format, *extra], capture_output=True, check=False)
    assert result.returncode == 0, result.stderr.decode()
    assert not result.stderr and str(target.parent).encode() not in result.stdout
    return json.loads(result.stdout) if format in ("json", "sarif") else result.stdout.decode()


def write_directory(directory, files):
    for path, data in files.items():
        child = directory / path
        child.parent.mkdir(parents=True, exist_ok=True)
        child.write_bytes(data)


def write_zip(path, files):
    with ZipFile(path, "w") as output:
        for name, raw in sorted(files.items()):
            output.writestr(name, raw)
    return path


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    for version in ("1_1", "1_2"):
        monkeypatch.setenv(f"OPENGUARD_ENABLE_REPORT_V2_{version}_WRITES", "1")
    yield from _open_zip_gateway(tmp_path, monkeypatch, assessment_and_p2=True)


def test_task74_zip_and_directory_keep_scoped_resources_and_licenses(tmp_path, gateway):
    files = mixed_files() | {f"{name.upper()}/package.json": npm("noise") for name in NOISE}
    directory = tmp_path / "project"
    write_directory(directory, files)
    archive = write_zip(tmp_path / "project.zip", files)
    directory_report = cli(directory)
    zip_report = cli(archive)

    owner = gateway.register("task74_project")
    route, stored = gateway.upload(owner, files)
    run = stored.run
    assert run.status.value == "completed", run.errors
    assert PRODUCER in run.provenance.tool_versions
    assert run.contract_version == "0.1.1"
    assert ScanRun.model_json_schema() == json.loads(
        (PACKAGE / "application/schemas/p0/scan-result.schema.json").read_bytes(),
    )
    root_paths = application_manifest_paths(run)
    assert set(root_paths.values()) == {
        "apps/admin/package.json", "apps/web/package.json", "workers/py/pyproject.toml",
        "workers/rust/Cargo.toml", "workers/java/pom.xml",
    }
    for report in (directory_report, zip_report):
        assert {row["manifest_path"] for row in report["root_packages"]} == set(root_paths.values())
        assert report["input"]["scan_mode"] == "monorepo"
        assert {row["ecosystem"] for row in report["components"]} == {"npm", "pypi", "golang", "cargo", "maven"}
        shared = [row for row in report["components"] if row["name"] == "shared"]
        assert {row["version"] for row in shared} == {"1.1.0", "2.2.0"}
        assert len({row["id"] for row in shared}) == 2 and not report["conflicts"]
        assert not any(row["name"] == "noise" for row in report["components"])
        assert report["license_compatibility"]["target"]["gaps"] == ["multiple_root_licenses"]
        check, = report["root_license_checks"]
        assert check["file_path"] == "apps/web/LICENSE" and not check["spdx_text_conflict"]
        assert check["root_package_id"] == next(item["id"] for item in report["root_packages"] if item["name"] == "web")
    assert {part.lower() for part in directory_report["input"]["excluded_dirs"]} == set(NOISE)
    assert cli(archive, extra=("--target-license", "MIT"))["license_compatibility"]["target"]["source"] == "explicit"
    assert not any(e.locator.startswith(tuple(f"{name.upper()}/" for name in NOISE)) for e in run.evidence)

    scan_ref = gateway.project(route)["scan_ref"]
    assessment_route, _ = _assessment(gateway, owner, route, scan_ref)
    for version in ("1.0", "1.1", "1.2"):
        response = gateway.client.post(assessment_route + "/report-v2", headers=_headers(owner),
            json={"schema_version": version, "idempotency_key": f"task74-{version}"})
        assert response.status_code == 200, response.text
        snapshot = response.json()
        path = assessment_route + "/report-v2/" + snapshot["snapshot_id"]
        downloads = [gateway.client.get(path, params={"format": kind}) for kind in ("json", "html")]
        assert all(reply.status_code == 200 for reply in downloads)
        if version == "1.2":
            assert all(b"apps/web/LICENSE" in reply.content for reply in downloads)


@pytest.mark.parametrize(("layout", "expected"), [
    ("deep", "monorepo_depth_limit_exceeded"), ("wide", "monorepo_root_limit_exceeded"),
])
def test_task74_limits_are_coverage_not_ingestion_failures(tmp_path, layout, expected):
    entries = {"package.json": npm("top")}
    if layout == "deep":
        entries.update({"a/b/c/d/package.json": npm("depth-four"),
                        "a/b/c/d/e/package.json": npm("depth-five")})
    else:
        entries.update({f"p{i:02d}/package.json": npm(f"app-{i}") for i in reversed(range(17))})
    archive = write_zip(tmp_path / "limited.zip", entries)
    report = cli(archive)
    assert report["scan"]["status"] == "partial"
    assert {error["code"] for error in report["diagnostics"]} == {expected, "scan_incomplete"}
    names = {item["name"] for item in report["root_packages"]}
    assert names == ({"top", "depth-four"} if layout == "deep" else {"top", *(f"app-{i}" for i in range(15))})
    single = cli(archive, extra=("--single-root",))
    assert single["scan"]["status"] == "completed" and single["input"]["scan_mode"] == "single-root"
    assert not single["diagnostics"] and [item["name"] for item in single["root_packages"]] == ["top"]


def test_task74_all_deep_preserves_reportable_partial(tmp_path):
    archive = write_zip(tmp_path / "deep.zip", {"a/b/c/d/e/package.json": npm("omitted")})
    report = cli(archive)
    assert report["scan"]["status"] == "partial" and not report["components"]
    assert {item["code"] for item in report["diagnostics"]} == {
        "monorepo_depth_limit_exceeded", "rules_stage_not_connected",
    }


@pytest.mark.parametrize("format", ["json", "text", "markdown", "sarif"])
def test_task74_cli_format_paths_and_single_root_control(tmp_path, format):
    archive = write_zip(tmp_path / "formats.zip", {"package.json": npm("top"), **mixed_files()})
    multi = cli(archive, format=format)
    single = cli(archive, format=format, extra=("--single-root",))
    assert "apps/web/package.json" in json.dumps(multi, ensure_ascii=False)
    assert "apps/web/package.json" not in json.dumps(single, ensure_ascii=False)


@pytest.mark.parametrize("ecosystem", ["golang", "cargo", "maven"])
def test_task74_new_v4_subjects_are_bound_to_real_scan_and_plan(v4_app, ecosystem):
    harness, run = _scan_zip_into_assessment(v4_app, _task44_zip(v4_app, mixed_files()), index=7401)
    resource = next(item for item in run.components if item.ecosystem == ecosystem
                    and item.component_type is not ComponentType.APPLICATION)
    initial = create(harness)
    subject = {"resource_id": resource.id, "version": resource.version}
    value, context, _, _ = create_analysis(harness, initial, subject)
    assert value["status"] == "succeeded" and value["formal_effect"] == "none"
    assert context["subject"]["ecosystem"] == ecosystem and context["dependency_conflicts"] is not None
    view = read_claims(harness, initial)
    with pytest.raises(ValueError, match="^v4_context_target_mismatch$"):
        build_context(run, view, resource.model_copy(update={"ecosystem": "unknown"}), [], usage=initial["usage"])


def test_task74_historical_mixed_scan_v4_get_and_same_key_replay(v4_app):
    files = {"package.json": npm("legacy-npm"), "Cargo.toml": b'[dependencies]\nserde="=1.0.0"\n'}
    archive = _task44_zip(v4_app, files)
    registry, stored = _run(v4_app[-1], archive, _queued(archive, index=7402))
    with closing(registry):
        run = stored.run
    historical = run.model_copy(update={
        "provenance": run.provenance.model_copy(update={
            "tool_versions": [item for item in run.provenance.tool_versions if item != PRODUCER],
        }),
    })
    harness = _bind_scanned_run(v4_app, historical)
    result = create(harness)
    old_cargo = next(item for item in historical.components if item.ecosystem == "cargo")
    npm_dep = next(item for item in historical.components if item.name == "shared")
    result = upload(harness, result, {"resource_id": old_cargo.id, "version": old_cargo.version}, MIT)
    observation, = read_claims(harness, result)["materials"]
    assert observation["role"] == "unknown"
    subject = {"resource_id": npm_dep.id, "version": npm_dep.version}
    result = upload(harness, result, subject, MIT)
    value, _, model, body = create_analysis(harness, result, subject)
    assert value["status"] == "succeeded"
    client, _, route, _, _ = harness
    assert read_analysis(client, route, value).json() == value
    assert client.post(route + "/ai-analyses", json=body).json() == value
    assert len(model.generation_bodies) == 1


def test_task74_partial_v12_keeps_independent_staging_gate(gateway):
    owner = gateway.register("task74_partial")
    files = {"package.json": npm("top"), "a/b/c/d/e/package.json": npm("omitted")}
    for add_license in (False, True):
        members = files | ({"LICENSE": MIT} if add_license else {})
        route, stored = gateway.upload(owner, members, filename=f"partial-{add_license}.zip")
        assert stored.run.status.value == "partial"
        assert any(error.code == "monorepo_depth_limit_exceeded" for error in stored.run.errors)
        assessment_route, _ = _assessment(gateway, owner, route, gateway.project(route)["scan_ref"])
        report_route = assessment_route + "/report-v2"
        response = gateway.client.post(report_route, headers=_headers(owner),
            json={"schema_version": "1.2", "idempotency_key": "task74-partial-v12"})
        assert response.status_code == 200, response.text
        attachment = gateway.client.get(report_route + "/" + response.json()["snapshot_id"])
        assert attachment.status_code == 200 and b"monorepo_depth_limit_exceeded" in attachment.content
        if not add_license:
            db_path = gateway.roots[owner["user"]["id"]] / "notice_source.db"
            with closing(sqlite3.connect(db_path)) as db, db:
                deleted = db.execute("DELETE FROM notice_source_zero_candidates WHERE scan_id=?", (stored.run.id,))
                assert deleted.rowcount == 1
            response = gateway.client.post(report_route, headers=_headers(owner),
                json={"schema_version": "1.2", "idempotency_key": "task74-partial-unverified"})
            assert response.status_code == 503, response.text
            assert response.json()["error"]["details"]["reason"] == "report_governance_source_unavailable"


def test_task74_unknown_api_subject_fails_closed(v4_app):
    from test_task50_v4_integration import OfflineModel, request_for

    archive = _task44_zip(v4_app, {"package.json": npm("known")})
    registry, record = _run(v4_app[-1], archive, _queued(archive, index=7403))
    with closing(registry):
        run = record.run
    resource = next(item for item in run.components if item.name == "shared")
    unknown = resource.model_copy(update={"ecosystem": "unknown", "purl": None})
    run = run.model_copy(update={"components": [
        unknown if item.id == unknown.id else item for item in run.components
    ]})
    harness = _bind_scanned_run(v4_app, run)
    result = create(harness)
    client, app, route, _, _ = harness
    model = OfflineModel(app.state.p2_service.ai_analysis)
    body = request_for(result, {"resource_id": unknown.id, "version": unknown.version})
    response = client.post(route + "/ai-analyses", json=body)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "p2_ai_subject_binding_conflict"
    assert not model.generation_bodies
