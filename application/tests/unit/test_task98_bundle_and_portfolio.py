"""Comprehensive offline tests and live ASGI capture for OpenGuard v3.6.0 (TASK98)."""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from zipfile import ZipFile, ZipInfo

import pytest
from starlette.testclient import TestClient

from app.api.models import ZipScanCreateFields
from app.api.service import ScanApiService
from app.distribution_bundle import (
    BUNDLE_ARTIFACT_NAMES,
    BUNDLE_PREVIEW_SCHEMA_VERSION,
    BUNDLE_SCHEMA_VERSION,
    build_distribution_bundle_preview,
    build_distribution_bundle_zip,
)
from app.domain.usage import UsageDeclaration
from app.headless_scan_report import build_report
from app.persistence import SQLiteScanRunRegistry
from app.pipeline import ScanPipelineWorker, build_local_zip_dependency_plan
from app.portfolio_compliance import (
    MAX_PORTFOLIO_PROJECTS,
    PORTFOLIO_SCHEMA_VERSION,
    aggregate_portfolio,
    render_portfolio_markdown,
    render_portfolio_sarif,
    summarize_project_report,
)

NOW = datetime(2026, 12, 25, 12, 0, 0, tzinfo=timezone.utc)
PROJECT = Path(__file__).resolve().parents[3]
ORIGIN = "http://127.0.0.1:18398"

FORBIDDEN_COPY = re.compile(
    r"并不代表|并不等于|不代表|不等于|不表示|现在还不能说明|不能说明|不能据此|"
    r"不能视为|不能仅凭|不可视为|不视为|互不等同|尚未建立|暂不能确认"
)
UNJUSTIFIED_VERDICT = re.compile(r"已核验通过|已合规|可放心商用|无任何风险|禁止商用|已违规")


def archive_bytes(files: dict[str, bytes | str]) -> BytesIO:
    buf = BytesIO()
    with ZipFile(buf, "w") as zf:
        for name, body in sorted(files.items()):
            info = ZipInfo(name, (2026, 12, 25, 0, 0, 0))
            data = body.encode("utf-8") if isinstance(body, str) else body
            zf.writestr(info, data)
    buf.seek(0)
    return buf


def private_dir(tmp_path: Path, name: str = "workspaces") -> Path:
    root = tmp_path / name
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def scanned_run(
    tmp_path: Path,
    files: dict[str, bytes | str],
    usage: dict | None = None,
    *,
    name: str = "fixture.zip",
    project_name: str = "task98-fixture",
):
    tmp_path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(tmp_path, 0o700)
    zpath = tmp_path / name
    raw = archive_bytes(files).getvalue()
    zpath.write_bytes(raw)
    digest = sha256(raw).hexdigest()
    workspace = private_dir(tmp_path, f"ws-{sha256(name.encode()).hexdigest()[:8]}")
    with SQLiteScanRunRegistry(tmp_path / f"scans-{sha256(name.encode()).hexdigest()[:8]}.db") as registry:
        service = ScanApiService(registry, clock=lambda: NOW)
        candidate = service.build_zip_scan_candidate(
            ZipScanCreateFields(source_type="zip", usage=UsageDeclaration(**(usage or {}))),
            staged_name=zpath.name,
            project_name=project_name,
            input_digest=digest,
        )
        accepted, _ = service.commit_zip_scan_candidate(candidate)
        plan = build_local_zip_dependency_plan(
            zpath, workspace, clock=lambda: NOW, ai_enabled=False, external_scanners=False,
        )
        run = ScanPipelineWorker(registry, clock=lambda: NOW).run(accepted.scan_id, plan).run
    return run, zpath, digest


def _verify_bundle_zip(archive_bytes_data: bytes) -> tuple[dict[str, bytes], dict]:
    with ZipFile(BytesIO(archive_bytes_data), "r") as zf:
        names = zf.namelist()
        assert tuple(sorted(names)) == tuple(sorted(BUNDLE_ARTIFACT_NAMES))
        members = {name: zf.read(name) for name in names}
    # Verify BUNDLE_SHA256SUMS covers all 8 other files exactly
    sums_lines = [line for line in members["BUNDLE_SHA256SUMS"].decode("utf-8").splitlines() if line.strip()]
    assert len(sums_lines) == 8
    seen = set()
    for line in sums_lines:
        expected_hash, fname = line.split("  ", 1)
        assert fname in members and fname != "BUNDLE_SHA256SUMS"
        assert sha256(members[fname]).hexdigest() == expected_hash
        seen.add(fname)
    assert len(seen) == 8

    manifest = json.loads(members["COMPLIANCE_MANIFEST.json"].decode("utf-8"))
    assert manifest["schema_version"] == BUNDLE_SCHEMA_VERSION
    assert len(manifest["members"]) == 7
    for entry in manifest["members"]:
        p = entry["path"]
        assert p in members
        assert len(members[p]) == entry["size_bytes"]
        assert sha256(members[p]).hexdigest() == entry["sha256"]

    # Validate embedded JSON artifacts
    cdx = json.loads(members["sbom.cyclonedx.json"].decode("utf-8"))
    assert cdx["bomFormat"] == "CycloneDX"
    spdx = json.loads(members["sbom.spdx.json"].decode("utf-8"))
    assert spdx["spdxVersion"] == "SPDX-2.3"
    sarif = json.loads(members["findings.sarif.json"].decode("utf-8"))
    assert sarif["version"] == "2.1.0"

    # Copy clarity & LF check across all text/markdown/json members
    for name, raw in members.items():
        assert b"\r" not in raw, f"CR found in {name}"
        txt = raw.decode("utf-8")
        assert not FORBIDDEN_COPY.search(txt), f"Forbidden copy in {name}"
        assert not UNJUSTIFIED_VERDICT.search(txt), f"Unjustified verdict in {name}"
    return members, manifest


def test_distribution_bundle_deterministic_ready_review_and_blocked(tmp_path: Path):
    mit_license = (
        b"MIT License\n\nCopyright (c) 2026 OpenGuard Team\n\n"
        b"Permission is hereby granted, free of charge, to any person obtaining a copy\n"
    )
    # 1. Clean READY project (root MIT + MIT source header + 0 external deps)
    ready_files = {
        "LICENSE": mit_license,
        "package.json": '{"name":"clean-ready","version":"1.0.0","license":"MIT"}',
        "src/index.ts": "// SPDX-License-Identifier: MIT\n// Copyright 2026 OpenGuard Team\nexport const ok = true;\n",
    }
    run_r, _, dig_r = scanned_run(tmp_path, ready_files, name="ready.zip", project_name="clean-ready")
    doc_r = build_report(
        run_r, input_kind="zip", input_name="clean-ready", input_sha256=dig_r,
        excluded_dirs=[], usage={}, license_files={"LICENSE": mit_license}, fail_on=(),
    )
    zip1, man1 = build_distribution_bundle_zip(
        run_r, doc_r, tool_version="3.6.0", scan_mode="monorepo", license_files={"LICENSE": mit_license},
    )
    zip2, man2 = build_distribution_bundle_zip(
        run_r, doc_r, tool_version="3.6.0", scan_mode="monorepo", license_files={"LICENSE": mit_license},
    )
    assert zip1 == zip2, "Distribution bundle ZIP must be byte-for-byte deterministic"
    assert man1 == man2
    members_r, manifest_r = _verify_bundle_zip(zip1)
    assert manifest_r["release_readiness"] == "READY"
    assert manifest_r["blocking_reasons"] == []
    assert manifest_r["review_reasons"] == []
    assert manifest_r["summary"]["verified_root_license_files_count"] == 1
    assert manifest_r["summary"]["verified_copyright_notice_count"] == 1
    assert manifest_r["summary"]["upstream_text_missing_count"] == 0
    notices_r = members_r["THIRD_PARTY_NOTICES.txt"].decode("utf-8")
    assert "Copyright 2026 OpenGuard Team" in notices_r
    assert "本次归档无待人工补齐上游全文的第三方条目" in notices_r

    # 2. REVIEW_REQUIRED project (third-party MIT dep without bundled upstream text)
    review_files = {
        "LICENSE": mit_license,
        "package.json": '{"name":"review-app","version":"1.0.0","license":"MIT","dependencies":{"left-pad":"1.3.0"}}',
        "package-lock.json": json.dumps({
            "name": "review-app",
            "version": "1.0.0",
            "lockfileVersion": 3,
            "packages": {
                "": {"name": "review-app", "version": "1.0.0", "license": "MIT", "dependencies": {"left-pad": "1.3.0"}},
                "node_modules/left-pad": {"version": "1.3.0", "license": "MIT"},
            },
        }),
    }
    run_rev, _, dig_rev = scanned_run(tmp_path, review_files, name="review.zip", project_name="review-app")
    doc_rev = build_report(
        run_rev, input_kind="zip", input_name="review-app", input_sha256=dig_rev,
        excluded_dirs=[], usage={}, license_files={"LICENSE": mit_license}, fail_on=(),
    )
    zip_rev, man_rev = build_distribution_bundle_zip(
        run_rev, doc_rev, tool_version="3.6.0", scan_mode="monorepo", license_files={"LICENSE": mit_license},
    )
    members_rev, _ = _verify_bundle_zip(zip_rev)
    assert man_rev["release_readiness"] == "REVIEW_REQUIRED"
    assert man_rev["blocking_reasons"] == []
    assert "upstream_license_texts_missing" in man_rev["review_reasons"]
    assert man_rev["summary"]["upstream_text_missing_count"] == 1
    notices_rev = members_rev["THIRD_PARTY_NOTICES.txt"].decode("utf-8")
    assert "六、待人工补齐上游全文清单" in notices_rev
    assert "left-pad@1.3.0" in notices_rev

    # 3. BLOCKED 4-domain project (source conflict + AI conflict + unpinned Dockerfile)
    blocked_files = {
        "LICENSE": mit_license,
        "package.json": '{"name":"blocked-four-domain","version":"1.0.0","license":"MIT"}',
        "src/conflict.py": "# SPDX-License-Identifier: MIT\n# SPDX-License-Identifier: GPL-3.0-only\n# Copyright 2026 Conflict Corp\n",
        "Dockerfile": "FROM ubuntu:latest\nRUN apt-get update && apt-get install -y curl\n",
        "models/demo/README.md": "---\nlicense: apache-2.0\n---\n# Demo Model\n",
        "models/demo/config.json": '{"model_type":"llama","license":"gpl-3.0-only"}',
    }
    run_b, _, dig_b = scanned_run(tmp_path, blocked_files, usage={"distributed": True}, name="blocked.zip", project_name="blocked-four-domain")
    doc_b = build_report(
        run_b, input_kind="zip", input_name="blocked-four-domain", input_sha256=dig_b,
        excluded_dirs=[], usage={"distributed": True}, license_files={"LICENSE": mit_license}, fail_on=(),
    )
    preview_b = build_distribution_bundle_preview(
        run_b, doc_b, tool_version="3.6.0", scan_mode="monorepo", license_files={"LICENSE": mit_license},
    )
    assert preview_b["schema_version"] == BUNDLE_PREVIEW_SCHEMA_VERSION
    assert preview_b["release_readiness"] == "BLOCKED"
    assert "source_header_conflict" in preview_b["blocking_reasons"]
    zip_b, man_b = build_distribution_bundle_zip(
        run_b, doc_b, tool_version="3.6.0", scan_mode="monorepo", license_files={"LICENSE": mit_license},
    )
    members_b, _ = _verify_bundle_zip(zip_b)
    assert man_b["release_readiness"] == "BLOCKED"
    assert "SOURCE_HEADER_CONFLICT" in members_b["SOURCE_HEADERS_SUMMARY.md"].decode("utf-8")
    assert "ubuntu:latest" in members_b["CONTAINER_AUDIT.md"].decode("utf-8")
    assert "Demo" in members_b["AI_ASSETS_DISCLOSURE.md"].decode("utf-8") or "demo" in members_b["AI_ASSETS_DISCLOSURE.md"].decode("utf-8")


def test_portfolio_aggregation_dedup_markdown_and_sarif(tmp_path: Path):
    mit_license = b"MIT License\n\nCopyright (c) 2026 OpenGuard\n"
    f1 = {
        "LICENSE": mit_license,
        "package.json": '{"name":"alpha-service","version":"1.0.0","license":"MIT"}',
    }
    f2 = {
        "LICENSE": mit_license,
        "package.json": '{"name":"beta-worker","version":"1.0.0","license":"MIT"}',
        "src/bad.py": "# SPDX-License-Identifier: MIT\n# SPDX-License-Identifier: GPL-3.0-only\n",
        "Dockerfile": "FROM python:3.12-slim\n",
    }
    r1, _, d1 = scanned_run(tmp_path, f1, name="alpha.zip", project_name="alpha-service")
    r2, _, d2 = scanned_run(tmp_path, f2, name="beta.zip", project_name="beta-worker")
    doc1 = build_report(r1, input_kind="zip", input_name="alpha-service", input_sha256=d1, excluded_dirs=[], usage={}, license_files={"LICENSE": mit_license}, fail_on=())
    doc2 = build_report(r2, input_kind="zip", input_name="beta-worker", input_sha256=d2, excluded_dirs=[], usage={}, license_files={"LICENSE": mit_license}, fail_on=())

    # Simulate newest-first list containing two scans of alpha-service and one of beta-worker
    e1_new = summarize_project_report(doc1, project_key="project:alpha-service", project_name="alpha-service", scan_id="scn_alpha_2", created_at="2026-12-25T12:05:00Z")
    e1_old = summarize_project_report(doc2, project_key="project:alpha-service", project_name="alpha-service", scan_id="scn_alpha_1", created_at="2026-12-25T11:00:00Z")
    e2 = summarize_project_report(doc2, project_key="project:beta-worker", project_name="beta-worker", scan_id="scn_beta_1", created_at="2026-12-25T12:00:00Z")

    latest_pf = aggregate_portfolio([e1_new, e1_old, e2], dedup_mode="latest_per_project", fail_on=("blocked",))
    assert latest_pf["schema_version"] == PORTFOLIO_SCHEMA_VERSION
    assert latest_pf["summary"]["total_projects"] == 2
    assert latest_pf["summary"]["total_scans_considered"] == 3
    assert latest_pf["summary"]["readiness_counts"] == {"ready": 1, "review_required": 0, "blocked": 1}
    assert latest_pf["projects"][0]["project_name"] == "beta-worker"
    assert latest_pf["projects"][0]["risk_tier"] == "blocked"
    assert latest_pf["policy"]["exit_code"] == 1
    assert latest_pf["policy"]["triggered"] == ["blocked"]

    all_pf = aggregate_portfolio([e1_new, e1_old, e2], dedup_mode="all_scans")
    assert all_pf["summary"]["total_projects"] == 3

    md = render_portfolio_markdown(latest_pf)
    assert "# OpenGuard 多项目组合合规治理总览" in md
    assert "beta-worker" in md and "alpha-service" in md
    assert not FORBIDDEN_COPY.search(md) and not UNJUSTIFIED_VERDICT.search(md)

    sarif_txt = render_portfolio_sarif(
        latest_pf,
        {"project:alpha-service": doc1, "project:beta-worker": doc2},
    )
    sarif_obj = json.loads(sarif_txt)
    assert sarif_obj["version"] == "2.1.0"
    assert sarif_obj["runs"][0]["properties"]["totalProjects"] == 2
    uris = [
        loc["physicalLocation"]["artifactLocation"]["uri"]
        for r in sarif_obj["runs"][0]["results"]
        for loc in r.get("locations") or ()
        if loc.get("physicalLocation", {}).get("artifactLocation", {}).get("uri")
    ]
    assert any(u.startswith("beta-worker/") for u in uris)


def test_cli_bundle_and_portfolio_end_to_end(tmp_path: Path):
    proj_ready = tmp_path / "proj-ready"
    proj_ready.mkdir()
    (proj_ready / "LICENSE").write_text("MIT License\n\nCopyright (c) 2026 CLI Ready\n", encoding="utf-8")
    (proj_ready / "package.json").write_text('{"name":"cli-ready","version":"1.0.0","license":"MIT"}', encoding="utf-8")

    proj_blocked = tmp_path / "proj-blocked"
    proj_blocked.mkdir()
    (proj_blocked / "package.json").write_text('{"name":"cli-blocked","version":"1.0.0","license":"MIT"}', encoding="utf-8")
    (proj_blocked / "app.py").write_text("# SPDX-License-Identifier: MIT\n# SPDX-License-Identifier: GPL-3.0-only\n", encoding="utf-8")

    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    # 1. CLI bundle on READY project -> exit 0
    ready_zip = tmp_path / "ready-bundle.zip"
    p_ok = subprocess.run(
        [sys.executable, "-B", str(PROJECT / "openguard.py"), "bundle", str(proj_ready), "--output", str(ready_zip), "--fail-on-blocked"],
        capture_output=True, text=True, env=env, check=False,
    )
    assert p_ok.returncode == 0, p_ok.stderr
    out_ok = json.loads(p_ok.stdout)
    assert out_ok["release_readiness"] == "READY"
    assert out_ok["members_count"] == 9
    _verify_bundle_zip(ready_zip.read_bytes())

    # 2. Existing output refused with exit 2
    p_dup = subprocess.run(
        [sys.executable, "-B", str(PROJECT / "openguard.py"), "bundle", str(proj_ready), "--output", str(ready_zip)],
        capture_output=True, text=True, env=env, check=False,
    )
    assert p_dup.returncode == 2 and "scan_output_exists" in p_dup.stderr

    # 3. CLI bundle on BLOCKED project with --fail-on-blocked -> exit 1
    blocked_zip = tmp_path / "blocked-bundle.zip"
    p_blk = subprocess.run(
        [sys.executable, "-B", str(PROJECT / "openguard.py"), "bundle", str(proj_blocked), "--output", str(blocked_zip), "--fail-on-blocked"],
        capture_output=True, text=True, env=env, check=False,
    )
    assert p_blk.returncode == 1, p_blk.stderr
    assert json.loads(p_blk.stdout)["release_readiness"] == "BLOCKED"

    # 4. CLI portfolio across both directories + --fail-on blocked -> exit 1
    pf_json_out = tmp_path / "portfolio.json"
    p_pf = subprocess.run(
        [
            sys.executable, "-B", str(PROJECT / "openguard.py"), "portfolio",
            str(proj_ready), str(proj_blocked), "--format", "json", "--output", str(pf_json_out), "--fail-on", "blocked",
        ],
        capture_output=True, text=True, env=env, check=False,
    )
    assert p_pf.returncode == 1, p_pf.stderr
    pf_data = json.loads(pf_json_out.read_text(encoding="utf-8"))
    assert pf_data["schema_version"] == PORTFOLIO_SCHEMA_VERSION
    assert pf_data["summary"]["total_projects"] == 2
    assert pf_data["summary"]["readiness_counts"]["blocked"] == 1
    assert pf_data["summary"]["readiness_counts"]["ready"] == 1

    # 5. CLI portfolio with --manifest & --format sarif
    manifest_file = tmp_path / "portfolio-manifest.json"
    manifest_file.write_text(json.dumps({
        "projects": [
            {"name": "SvcReady", "path": "proj-ready"},
            {"name": "SvcBlocked", "path": "proj-blocked"},
        ]
    }), encoding="utf-8")
    p_sarif = subprocess.run(
        [sys.executable, "-B", str(PROJECT / "openguard.py"), "portfolio", "--manifest", str(manifest_file), "--format", "sarif"],
        capture_output=True, text=True, env=env, check=False,
    )
    assert p_sarif.returncode == 0, p_sarif.stderr
    assert json.loads(p_sarif.stdout)["version"] == "2.1.0"

    # 6. CLI portfolio with --reports (aggregating existing openguard-cli-scan/3 JSON)
    r1_json = tmp_path / "r1.json"
    subprocess.run(
        [sys.executable, "-B", str(PROJECT / "openguard.py"), "scan", str(proj_ready), "--format", "json", "--output", str(r1_json)],
        capture_output=True, text=True, env=env, check=True,
    )
    p_rep = subprocess.run(
        [sys.executable, "-B", str(PROJECT / "openguard.py"), "portfolio", "--reports", str(r1_json), "--format", "markdown"],
        capture_output=True, text=True, env=env, check=False,
    )
    assert p_rep.returncode == 0, p_rep.stderr
    assert "# OpenGuard 多项目组合合规治理总览" in p_rep.stdout

    # 7. CLI portfolio exceeding MAX_PORTFOLIO_PROJECTS rejected with exit 2
    over_manifest = tmp_path / "over.json"
    over_manifest.write_text(json.dumps({
        "projects": [{"name": f"p{i}", "path": "proj-ready"} for i in range(MAX_PORTFOLIO_PROJECTS + 1)]
    }), encoding="utf-8")
    p_over = subprocess.run(
        [sys.executable, "-B", str(PROJECT / "openguard.py"), "portfolio", "--manifest", str(over_manifest)],
        capture_output=True, text=True, env=env, check=False,
    )
    assert p_over.returncode == 2 and "portfolio_project_limit_exceeded" in p_over.stderr


# ---------------------------------------------------------------------------
# Live Account-Isolated ASGI Endpoints & OPENGUARD_TASK98_CAPTURE
# ---------------------------------------------------------------------------

@pytest.fixture
def gateway(tmp_path: Path, monkeypatch):
    from app.api.main import create_default_app
    from app.local_accounts import LocalAccountGateway

    monkeypatch.setenv("OPENGUARD_ENABLE_ASSESSMENTS", "1")
    monkeypatch.setenv("OPENGUARD_ENABLE_REPORT_V2_1_1_WRITES", "1")
    monkeypatch.setenv("OPENGUARD_ENABLE_REPORT_V2_1_2_WRITES", "1")
    monkeypatch.setenv("OPENGUARD_WEB_ORIGINS", ORIGIN)
    gw = LocalAccountGateway(
        root=private_dir(tmp_path, "accounts"),
        origins=(ORIGIN,),
        cookie_name="og_session_9812345678ab",
        app_factory=lambda data: create_default_app(data_dir=data, report_v2_lazy=True),
        frontend=None,
    )
    with TestClient(gw, base_url=ORIGIN) as client:
        yield client, gw


def _register(client: TestClient, username: str) -> str:
    sess = client.get("/api/v1/auth/session")
    assert sess.status_code == 200
    csrf = sess.json()["csrf_token"]
    reg = client.post(
        "/api/v1/auth/register",
        json={"username": username, "password": "Task98Password1"},
        headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
    )
    assert reg.status_code == 201, reg.text
    return reg.json()["csrf_token"]


def _upload_zip(client: TestClient, csrf: str, files: dict[str, bytes | str], *, name: str) -> str:
    resp = client.post(
        "/api/v1/scans",
        data={"source_type": "zip", "usage": json.dumps({"distributed": True})},
        files={"file": (name, archive_bytes(files).getvalue(), "application/zip")},
        headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
    )
    assert resp.status_code == 202, resp.text
    scan_id = resp.json()["scan_id"]
    st = client.get(f"/api/v1/scans/{scan_id}")
    assert st.status_code == 200 and st.json()["status"] in {"completed", "partial"}
    return scan_id


def test_task98_api_isolation_validation_and_live_asgi_capture(gateway):
    client, gw = gateway

    # Unauthenticated access rejected with 401
    assert client.get("/api/v1/portfolio/overview").status_code == 401
    assert client.get("/api/v1/portfolio/export").status_code == 401
    assert client.get("/api/v1/scans/scn_fake/distribution-bundle").status_code == 401

    csrf_a = _register(client, "task98-owner-a")
    mit = "MIT License\n\nCopyright (c) 2026 Portfolio Demo\n"

    # Upload 3 distinct projects + 1 repeat upload for dedup test
    scan_ready = _upload_zip(client, csrf_a, {
        "LICENSE": mit,
        "package.json": '{"name":"svc-clean","version":"1.0.0","license":"MIT"}',
        "src/app.py": "# SPDX-License-Identifier: MIT\n# Copyright 2026 Portfolio Demo\n",
    }, name="svc-clean.zip")

    _upload_zip(client, csrf_a, {
        "LICENSE": mit,
        "package.json": '{"name":"svc-review","version":"1.0.0","license":"MIT","dependencies":{"tiny-lib":"1.0.0"}}',
        "package-lock.json": json.dumps({
            "name": "svc-review", "version": "1.0.0", "lockfileVersion": 3,
            "packages": {
                "": {"name": "svc-review", "version": "1.0.0", "license": "MIT", "dependencies": {"tiny-lib": "1.0.0"}},
                "node_modules/tiny-lib": {"version": "1.0.0", "license": "MIT"},
            },
        }),
    }, name="svc-review.zip")
    # Repeat scan of svc-review with same project name to verify latest dedup
    scan_review_latest = _upload_zip(client, csrf_a, {
        "LICENSE": mit,
        "package.json": '{"name":"svc-review","version":"1.1.0","license":"MIT","dependencies":{"tiny-lib":"1.1.0"}}',
        "package-lock.json": json.dumps({
            "name": "svc-review", "version": "1.1.0", "lockfileVersion": 3,
            "packages": {
                "": {"name": "svc-review", "version": "1.1.0", "license": "MIT", "dependencies": {"tiny-lib": "1.1.0"}},
                "node_modules/tiny-lib": {"version": "1.1.0", "license": "MIT"},
            },
        }),
    }, name="svc-review.zip")

    scan_blocked = _upload_zip(client, csrf_a, {
        "LICENSE": mit,
        "package.json": '{"name":"svc-blocked","version":"1.0.0","license":"MIT"}',
        "src/conflict.py": "# SPDX-License-Identifier: MIT\n# SPDX-License-Identifier: GPL-3.0-only\n",
        "Dockerfile": "FROM ubuntu:latest\nRUN apt-get update && apt-get install -y curl\n",
        "models/demo/README.md": "---\nlicense: apache-2.0\n---\n# Demo\n",
        "models/demo/config.json": '{"model_type":"llama","license":"gpl-3.0-only"}',
    }, name="svc-blocked.zip")

    # Query validation checks (400)
    assert client.get(f"/api/v1/scans/{scan_ready}/distribution-bundle", params={"format": "tar"}).status_code == 400
    assert client.get(f"/api/v1/scans/{scan_ready}/distribution-bundle", params={"extra": "1"}).status_code == 400
    assert client.get("/api/v1/portfolio/overview", params={"scope": "invalid"}).status_code == 400
    assert client.get("/api/v1/portfolio/overview", params={"risk_tier": "critical"}).status_code == 400
    assert client.get("/api/v1/portfolio/overview", params={"domain": "mobile"}).status_code == 400
    assert client.get("/api/v1/portfolio/overview", params={"limit": "201"}).status_code == 400
    assert client.get("/api/v1/portfolio/export", params={"format": "xml"}).status_code == 400

    responses = {}

    def record_json(label: str, path: str, query: dict | None = None):
        res = client.get(path, params=query or {})
        assert res.status_code == 200, (label, res.status_code, res.text)
        assert res.headers.get("cache-control") == "private, no-store"
        body = res.json()
        responses[label] = {
            "method": "GET",
            "path": path,
            "query": query or {},
            "status": res.status_code,
            "headers": {k: v for k, v in res.headers.items() if k in {"cache-control", "content-type", "content-digest", "etag", "x-openguard-release-readiness"}},
            "body": body,
        }
        return res, body

    # 1. Distribution bundle preview & ZIP download on blocked and ready scans
    _, prev_blk = record_json("bundle_preview_blocked", f"/api/v1/scans/{scan_blocked}/distribution-bundle", {"format": "preview"})
    assert prev_blk["release_readiness"] == "BLOCKED"
    assert "source_header_conflict" in prev_blk["blocking_reasons"]

    _, prev_rdy = record_json("bundle_preview_ready", f"/api/v1/scans/{scan_ready}/distribution-bundle", {"format": "preview"})
    assert prev_rdy["release_readiness"] == "READY"

    zip_res = client.get(f"/api/v1/scans/{scan_blocked}/distribution-bundle")
    assert zip_res.status_code == 200
    assert zip_res.headers.get("cache-control") == "private, no-store"
    assert zip_res.headers.get("content-type") == "application/zip"
    assert zip_res.headers.get("x-openguard-release-readiness") == "BLOCKED"
    assert "content-digest" in zip_res.headers and "etag" in zip_res.headers
    _, man_zip = _verify_bundle_zip(zip_res.content)
    assert man_zip["release_readiness"] == "BLOCKED"
    responses["bundle_zip_blocked_meta"] = {
        "method": "GET",
        "path": f"/api/v1/scans/{scan_blocked}/distribution-bundle",
        "query": {},
        "status": 200,
        "headers": {k: v for k, v in zip_res.headers.items() if k in {"cache-control", "content-type", "content-digest", "etag", "x-openguard-release-readiness"}},
        "archive_bytes": len(zip_res.content),
        "archive_sha256": sha256(zip_res.content).hexdigest(),
        "manifest": man_zip,
    }

    # 2. Portfolio overview latest dedup (3 unique projects from 4 scans) vs all (4 scans)
    _, pf_latest = record_json("portfolio_overview_latest", "/api/v1/portfolio/overview")
    assert pf_latest["summary"]["total_projects"] == 3
    assert pf_latest["summary"]["total_scans_considered"] == 4
    assert pf_latest["summary"]["dedup_mode"] == "latest_per_project"
    assert pf_latest["filtered_total"] == 3
    assert pf_latest["projects"][0]["project_name"] == "svc-blocked"
    assert pf_latest["projects"][0]["risk_tier"] == "blocked"
    review_rows = [p for p in pf_latest["projects"] if p["project_name"] == "svc-review"]
    assert len(review_rows) == 1 and review_rows[0]["scan_id"] == scan_review_latest

    _, pf_all = record_json("portfolio_overview_all", "/api/v1/portfolio/overview", {"scope": "all"})
    assert pf_all["summary"]["total_projects"] == 4

    _, pf_blocked = record_json("portfolio_overview_blocked_filter", "/api/v1/portfolio/overview", {"risk_tier": "blocked"})
    assert pf_blocked["filtered_total"] == 1 and pf_blocked["projects"][0]["project_name"] == "svc-blocked"

    _, pf_containers = record_json("portfolio_overview_container_domain", "/api/v1/portfolio/overview", {"domain": "containers"})
    assert pf_containers["filtered_total"] == 1 and pf_containers["projects"][0]["project_name"] == "svc-blocked"

    _, pf_search = record_json("portfolio_overview_search", "/api/v1/portfolio/overview", {"q": "svc-clean"})
    assert pf_search["filtered_total"] == 1

    # 3. Portfolio export JSON & Markdown
    record_json("portfolio_export_json", "/api/v1/portfolio/export", {"format": "json"})
    md_res = client.get("/api/v1/portfolio/export", params={"format": "markdown", "download": "true"})
    assert md_res.status_code == 200
    assert md_res.headers.get("cache-control") == "private, no-store"
    assert "attachment" in (md_res.headers.get("content-disposition") or "")
    assert "# OpenGuard 多项目组合合规治理总览" in md_res.text
    responses["portfolio_export_markdown"] = {
        "method": "GET",
        "path": "/api/v1/portfolio/export",
        "query": {"format": "markdown", "download": "true"},
        "status": 200,
        "headers": {k: v for k, v in md_res.headers.items() if k in {"cache-control", "content-type", "content-digest", "etag", "content-disposition"}},
        "body_sha256": sha256(md_res.content).hexdigest(),
        "body_text": md_res.text,
    }

    # 4. Account B strict isolation
    with TestClient(gw, base_url=ORIGIN) as client_b:
        _register(client_b, "task98-owner-b")
        pf_b = client_b.get("/api/v1/portfolio/overview")
        assert pf_b.status_code == 200
        assert pf_b.json()["summary"]["total_projects"] == 0
        assert client_b.get(f"/api/v1/scans/{scan_blocked}/distribution-bundle").status_code == 404

    capture_path = os.environ.get("OPENGUARD_TASK98_CAPTURE")
    if capture_path:
        Path(capture_path).write_text(json.dumps(responses, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def test_task98_redteam_regressions_fail_closed_schemas_and_security(tmp_path: Path, gateway):
    import sqlite3

    # 1. Apache-2.0 LICENSE URLs & tabs preserved; host paths redacted; root_license_spdx_conflict emitted
    apache_license = (
        b"Apache License\nVersion 2.0, January 2004\n"
        b"http://www.apache.org/licenses/LICENSE-2.0\n\n"
        b"\tTERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION\n"
    )
    apache_real = (PROJECT / "LICENSE").read_bytes()
    conflict_repo = {
        "LICENSE": apache_real,
        "package.json": '{"name":"root-spdx-conflict","version":"1.0.0","license":"MIT"}',
        "src/no_header.py": "print('hello')\n",
        "models/m1/README.md": "---\nlicense: apache-2.0\n---\n# Model M1\n",
        "models/m1/config.json": '{"model_type":"bert"}',
        "datasets/d1/README.md": "---\n---\n# Dataset D1\n",
        "datasets/d1/dataset_info.json": '{"dataset_name":"d1"}',
    }
    run_c, _, dig_c = scanned_run(tmp_path, conflict_repo, name="root-conflict.zip", project_name="root-spdx-conflict")
    doc_c = build_report(
        run_c, input_kind="zip", input_name="root-spdx-conflict", input_sha256=dig_c,
        excluded_dirs=[], usage={}, license_files={"LICENSE": apache_real}, fail_on=(),
    )
    z_c, man_c = build_distribution_bundle_zip(
        run_c, doc_c, tool_version="3.6.0", scan_mode="monorepo", license_files={"LICENSE": apache_real},
    )
    members_c, _ = _verify_bundle_zip(z_c)
    assert man_c["release_readiness"] == "BLOCKED"
    assert "root_license_spdx_conflict" in man_c["blocking_reasons"]
    sh_md = members_c["SOURCE_HEADERS_SUMMARY.md"].decode("utf-8")
    assert "目标许可证**：`UNKNOWN`" in sh_md and "{'license'" not in sh_md
    assert "无头源码文件**：`0` / `1`" in sh_md
    ai_md = members_c["AI_ASSETS_DISCLOSURE.md"].decode("utf-8")
    assert "模型 `1`" in ai_md
    assert "（`None`）" not in ai_md

    # Verify Apache-2.0 URL + tab preserved intact in THIRD_PARTY_NOTICES.txt
    apache_repo = {
        "LICENSE": apache_license,
        "package.json": '{"name":"apache-ok","version":"1.0.0","license":"Apache-2.0"}',
    }
    run_a, _, dig_a = scanned_run(tmp_path, apache_repo, name="apache-ok.zip", project_name="apache-ok")
    doc_a = build_report(
        run_a, input_kind="zip", input_name="apache-ok", input_sha256=dig_a,
        excluded_dirs=[], usage={}, license_files={"LICENSE": apache_license}, fail_on=(),
    )
    z_a, _ = build_distribution_bundle_zip(
        run_a, doc_a, tool_version="3.6.0", scan_mode="monorepo", license_files={"LICENSE": apache_license},
    )
    members_a, _ = _verify_bundle_zip(z_a)
    notices_a = members_a["THIRD_PARTY_NOTICES.txt"].decode("utf-8")
    assert "http://www.apache.org/licenses/LICENSE-2.0" in notices_a
    assert "TERMS AND CONDITIONS" in notices_a
    assert "[redacted-line]" not in notices_a

    # 2. Fail-Closed 503 when notice_source_staged is missing/corrupted in notice_source.db
    client, gw = gateway
    csrf = _register(client, "task98-failclosed")
    scan_id = _upload_zip(client, csrf, {
        "LICENSE": apache_real,
        "package.json": '{"name":"fc-app","version":"1.0.0","license":"MIT"}',
    }, name="fc-app.zip")
    # Normal state must be BLOCKED with root_license_spdx_conflict
    pre_ok = client.get(f"/api/v1/scans/{scan_id}/distribution-bundle", params={"format": "preview"})
    assert pre_ok.status_code == 200 and pre_ok.json()["release_readiness"] == "BLOCKED"
    assert "root_license_spdx_conflict" in pre_ok.json()["blocking_reasons"]

    # Delete staged root license row directly in account's notice_source.db -> MUST Fail-Closed 503
    dbs = list(gw.store.accounts_root.rglob("notice_source.db"))
    assert dbs
    for db_path in dbs:
        with sqlite3.connect(str(db_path)) as conn:
            conn.execute("DELETE FROM notice_source_staged WHERE scan_id = ?", (scan_id,))
            conn.commit()
    assert client.get(f"/api/v1/scans/{scan_id}/distribution-bundle", params={"format": "preview"}).status_code == 503
    assert client.get(f"/api/v1/scans/{scan_id}/distribution-bundle").status_code == 503
    assert client.get("/api/v1/portfolio/overview").status_code == 503

    # 3. CLI security regressions: manifest `..` traversal, NaN, URL name SARIF preservation, SELFTEST_ROOT env
    proj_blk = tmp_path / "cli-sec-blk"
    proj_blk.mkdir()
    (proj_blk / "package.json").write_text('{"name":"sec-blk","version":"1.0.0","license":"MIT"}', encoding="utf-8")
    (proj_blk / "bad.py").write_text("# SPDX-License-Identifier: MIT\n# SPDX-License-Identifier: GPL-3.0-only\n", encoding="utf-8")

    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "OPENGUARD_PACKAGE_SELFTEST_ROOT": "/tmp/outside-not-allowed"}
    # bundle works cleanly even when OPENGUARD_PACKAGE_SELFTEST_ROOT is set
    out_z = tmp_path / "sec-out.zip"
    p_b = subprocess.run(
        [sys.executable, str(PROJECT / "openguard.py"), "bundle", str(proj_blk), "--output", str(out_z)],
        capture_output=True, text=True, env=env, check=False,
    )
    assert p_b.returncode == 0, p_b.stderr

    # manifest with `..` rejected with exit 2
    trav_dir = tmp_path / "sub"
    trav_dir.mkdir()
    trav_manifest = trav_dir / "trav.json"
    trav_manifest.write_text(json.dumps({"projects": [{"name": "escape", "path": "../cli-sec-blk"}]}), encoding="utf-8")
    p_trav = subprocess.run(
        [sys.executable, str(PROJECT / "openguard.py"), "portfolio", "--manifest", str(trav_manifest)],
        capture_output=True, text=True, env=env, check=False,
    )
    assert p_trav.returncode == 2 and "invalid_portfolio_manifest" in p_trav.stderr

    # manifest with NaN rejected with exit 2
    nan_manifest = tmp_path / "nan.json"
    nan_manifest.write_text('{"projects": [{"name": "x", "path": "cli-sec-blk", "extra": NaN}]}', encoding="utf-8")
    p_nan = subprocess.run(
        [sys.executable, str(PROJECT / "openguard.py"), "portfolio", "--manifest", str(nan_manifest)],
        capture_output=True, text=True, env=env, check=False,
    )
    assert p_nan.returncode == 2 and "invalid_portfolio_manifest" in p_nan.stderr

    # project name with URL does NOT silently drop SARIF results
    url_manifest = tmp_path / "url-name.json"
    url_manifest.write_text(json.dumps({"projects": [{"name": "https://example.com/app", "path": "cli-sec-blk"}]}), encoding="utf-8")
    p_url = subprocess.run(
        [sys.executable, str(PROJECT / "openguard.py"), "portfolio", "--manifest", str(url_manifest), "--format", "sarif"],
        capture_output=True, text=True, env=env, check=False,
    )
    assert p_url.returncode == 0, p_url.stderr
    sarif_url = json.loads(p_url.stdout)
    assert any(r.get("ruleId") == "SOURCE_HEADER_CONFLICT" for r in sarif_url["runs"][0]["results"])

