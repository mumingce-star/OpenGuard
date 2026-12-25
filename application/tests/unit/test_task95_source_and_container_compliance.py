"""Comprehensive offline tests and ASGI capture for OpenGuard v3.5.0 (TASK95)."""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile, ZipInfo

import pytest
from starlette.testclient import TestClient

from app.container_bom import (
    BASE_FAMILY,
    IMAGE_REF,
    MANIFEST,
    PINNED,
    STAGE,
)
from app.container_compliance import (
    CONTAINER_BASE_REDISTRIBUTION_NOTICE,
    CONTAINER_DYNAMIC_SOURCE_GAP,
    CONTAINER_IMAGE_UNPINNED,
    CONTAINER_POLICY_DENY,
    build_container_compliance,
)
from app.container_rules import container_rule_directory, match_base_image_family
from app.domain.usage import UsageDeclaration
from app.ingestion import ZipIngestionService
from app.ingestion.read_session import ScanReadLimits
from app.pipeline.local_zip import _consume_dependencies, build_local_zip_dependency_plan
from app.persistence import SQLiteScanRunRegistry
from app.api.models import ZipScanCreateFields
from app.api.service import ScanApiService
from app.pipeline import ScanPipelineWorker
from app.scanners.container_manifests import parse_compose_file, parse_dockerfile
from app.scanners.source_headers import (
    BYTE_LIMIT_CODE,
    FILE_LIMIT_CODE,
    MAX_PREFIX_BYTES,
    collect_source_headers,
    parse_source_header_prefix,
)
from app.source_header_compliance import (
    SOURCE_HEADER_CONFLICT,
    SOURCE_HEADER_POLICY_DENY,
    SOURCE_HEADER_ROOT_CONFLICT,
    SOURCE_HEADER_UNKNOWN,
    build_source_headers_report,
)

NOW = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
PROJECT = Path(__file__).resolve().parents[3]
ORIGIN = "http://127.0.0.1:18395"


def archive_bytes(files: dict[str, bytes | str]) -> BytesIO:
    buf = BytesIO()
    with ZipFile(buf, "w") as zf:
        for name, body in sorted(files.items()):
            info = ZipInfo(name, (2026, 12, 22, 0, 0, 0))
            data = body.encode("utf-8") if isinstance(body, str) else body
            zf.writestr(info, data)
    buf.seek(0)
    return buf


def private_dir(tmp_path: Path, name: str = "workspaces") -> Path:
    root = tmp_path / name
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def scanned_run(tmp_path: Path, files: dict[str, bytes | str], usage: dict | None = None, *, name: str = "fixture.zip"):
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
            project_name="task95-fixture",
            input_digest=digest,
        )
        accepted, _ = service.commit_zip_scan_candidate(candidate)
        plan = build_local_zip_dependency_plan(
            zpath, workspace, clock=lambda: NOW, ai_enabled=False, external_scanners=False,
        )
        run = ScanPipelineWorker(registry, clock=lambda: NOW).run(accepted.scan_id, plan).run
    return run, zpath


# ---------------------------------------------------------------------------
# WP-1 & WP-2: Source Header Scanner & Compliance Engine
# ---------------------------------------------------------------------------

def test_source_header_prefix_bounds_binary_skip_and_noise_exclusion(tmp_path: Path, monkeypatch):
    late_line_file = "\n".join(f"# line {i}" for i in range(1, 65)) + "\n# SPDX-License-Identifier: GPL-3.0-only\n"
    late_byte_file = ("# " + "a" * 4200 + "\n# SPDX-License-Identifier: GPL-3.0-only\n").encode("utf-8")
    files = {
        "src/ok.py": "#!/usr/bin/env python3\n# SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception\n# Copyright 2026 Example Org\nprint(1)\n",
        "src/late_line.py": late_line_file,
        "src/late_byte.py": late_byte_file,
        "src/binary.py": b"# SPDX-License-Identifier: MIT\n\x00binary-payload",
        "node_modules/ignored/mod.js": "// SPDX-License-Identifier: GPL-3.0-only\n",
        "tests/ignored.py": "# SPDX-License-Identifier: AGPL-3.0-only\n",
        "src/notes.txt": "SPDX-License-Identifier: GPL-3.0-only\n",
        "src/multi_lang.rs": "/*\n * SPDX-License-Identifier: (MIT OR Apache-2.0)\n * SPDX-FileCopyrightText: 2026 Rust Maintainers\n */\nfn main() {}\n",
        "src/missing.go": "package main\nfunc main() {}\n",
    }
    read_sizes: list[int] = []
    real_read = os.read

    def consume(session):
        def tracked_read(fd, count):
            data = real_read(fd, count)
            read_sizes.append(len(data))
            return data
        with monkeypatch.context() as patch:
            patch.setattr(os, "read", tracked_read)
            return collect_source_headers(session, NOW)

    outcome = ZipIngestionService(private_dir(tmp_path)).ingest_with_consumer(archive_bytes(files), consume)
    scan = outcome.consumer_result
    assert scan.scanned_files == 5  # ok.py, late_line.py, late_byte.py, multi_lang.rs, missing.go (binary/noise/txt skipped)
    assert max(read_sizes) <= MAX_PREFIX_BYTES

    run, _ = scanned_run(tmp_path / "run", {**files, "package.json": '{"name":"demo","version":"1.0.0","license":"MIT"}'})
    report = build_source_headers_report(run)
    by_loc = {row["locator"]: row for row in report["files"]}
    assert set(by_loc) == {"src/ok.py", "src/late_line.py", "src/late_byte.py", "src/multi_lang.rs", "src/missing.go"}
    assert by_loc["src/ok.py"]["resolved_license"] == "Apache-2.0 WITH LLVM-exception"
    assert by_loc["src/ok.py"]["status"] == "root_conflict"
    assert by_loc["src/ok.py"]["compatibility_status"] == "REVIEW_REQUIRED"
    assert by_loc["src/ok.py"]["copyright_notices"][0]["text"] == "Copyright 2026 Example Org"
    assert by_loc["src/multi_lang.rs"]["resolved_license"] == "Apache-2.0 OR MIT"
    assert by_loc["src/multi_lang.rs"]["status"] == "ok"
    assert by_loc["src/late_line.py"]["status"] == "missing"
    assert by_loc["src/late_byte.py"]["status"] == "missing"
    assert by_loc["src/missing.go"]["status"] == "missing"
    assert report["summary"]["conflict_files"] == 0
    assert report["summary"]["root_conflict_files"] == 1


def test_source_header_truncation_diagnostics_file_and_byte_limits(tmp_path: Path):
    files = {f"src/f{i:02d}.py": f"# SPDX-License-Identifier: MIT\n# {'x' * 3000}\n" for i in range(8)}
    def consume_file_limit(session):
        return collect_source_headers(session, NOW, max_files=5)
    out1 = ZipIngestionService(private_dir(tmp_path, "ws1")).ingest_with_consumer(archive_bytes(files), consume_file_limit)
    assert out1.consumer_result.scanned_files == 5
    assert out1.consumer_result.diagnostics == ({"code": FILE_LIMIT_CODE, "scanned_files": 5, "omitted_files": 3},)
    assert out1.consumer_result.errors[0].code == FILE_LIMIT_CODE

    def consume_byte_limit(session):
        return collect_source_headers(session, NOW, max_total_bytes=6500)
    out2 = ZipIngestionService(private_dir(tmp_path, "ws2")).ingest_with_consumer(archive_bytes(files), consume_byte_limit)
    assert out2.consumer_result.scanned_files == 2
    assert out2.consumer_result.diagnostics[0]["code"] == BYTE_LIMIT_CODE
    assert out2.consumer_result.diagnostics[0]["omitted_files"] == 6


def test_source_header_compliance_verdicts_and_non_waivable_conflict(tmp_path: Path):
    files = {
        "package.json": '{"name":"mit-app","version":"1.0.0","license":"MIT"}',
        "src/conflict.py": "# SPDX-License-Identifier: MIT\n# SPDX-License-Identifier: GPL-3.0-only\n",
        "src/dup_equivalent.ts": "// SPDX-License-Identifier: (MIT OR Apache-2.0)\n// SPDX-License-Identifier: Apache-2.0 OR MIT\n",
        "src/gpl_incompat.py": "# SPDX-License-Identifier: GPL-3.0-only\n# Copyright 2026 Third Party\n",
        "src/mpl_review.js": "// SPDX-License-Identifier: MPL-2.0\n",
        "src/unknown_tag.go": "// SPDX-License-Identifier: Custom-Proprietary-XYZ-99\n",
        "src/no_header.sh": "#!/bin/sh\necho hi\n",
    }
    run, _ = scanned_run(tmp_path, files, usage={"distributed": True})
    report = build_source_headers_report(run)
    by_loc = {row["locator"]: row for row in report["files"]}

    assert by_loc["src/conflict.py"]["status"] == "conflict"
    assert by_loc["src/dup_equivalent.ts"]["status"] == "ok"
    assert by_loc["src/gpl_incompat.py"]["status"] == "root_conflict"
    assert by_loc["src/gpl_incompat.py"]["compatibility_status"] == "INCOMPATIBLE"
    assert by_loc["src/mpl_review.js"]["status"] == "root_conflict"
    assert by_loc["src/mpl_review.js"]["compatibility_status"] == "REVIEW_REQUIRED"
    assert by_loc["src/unknown_tag.go"]["status"] == "unknown"
    assert by_loc["src/no_header.sh"]["status"] == "missing"

    conflict_finding = next(f for f in report["findings"] if f["code"] == SOURCE_HEADER_CONFLICT)
    assert conflict_finding["non_waivable"] is True
    assert len(conflict_finding["declarations"]) == 2
    assert [d["line"] for d in conflict_finding["declarations"]] == [1, 2]

    # When root target license is missing, no root conflict is invented.
    no_root_files = {k: v for k, v in files.items() if k != "package.json"}
    no_root_files["package.json"] = '{"name":"unlicensed-app","version":"1.0.0"}'
    run_no_root, _ = scanned_run(tmp_path / "noroot", no_root_files, usage={"distributed": True}, name="noroot.zip")
    report_no_root = build_source_headers_report(run_no_root)
    assert report_no_root["target_license"]["license"] is None
    assert report_no_root["summary"]["root_conflict_files"] == 0
    assert report_no_root["summary"]["conflict_files"] == 1


# ---------------------------------------------------------------------------
# WP-3 & WP-4: Offline Container Parser, Rules Catalog & OpenGuard Dogfooding
# ---------------------------------------------------------------------------

def test_container_rules_catalog_integrity_and_exact_matching():
    catalog = container_rule_directory()
    assert catalog["ruleset_version"] == "2026.12.22-container.1"
    assert catalog["total_base_image_rules"] >= 13
    assert catalog["formal_effect"] == "advisory_only"
    assert catalog["disclaimer"] == "OpenGuard 不构成法律意见"
    families = {row["family"] for row in catalog["base_image_rules"]}
    assert {
        "scratch", "distroless", "alpine", "debian", "ubuntu", "python",
        "node", "golang", "rust", "openjdk", "nginx", "postgres", "redis",
    } <= families
    redis_rule = next(row for row in catalog["base_image_rules"] if row["family"] == "redis")
    assert redis_rule["redistribution_risk"] == "review_required"
    assert "RSALv2" in redis_rule["license_summary"] and "SSPLv1" in redis_rule["license_summary"]
    assert match_base_image_family("eclipse-temurin")["family"] == "openjdk"
    assert match_base_image_family("python-custom-fork-internal") is None


def test_dockerfile_multistage_args_packages_and_compose_security():
    dockerfile = b"""
ARG PY_VER=3.12-slim
ARG DYNAMIC_BASE
FROM python:${PY_VER} AS builder
RUN apt-get update \\
    && apt-get install -y --no-install-recommends git gcc=4:12.2.0 \\
    && curl -fsSL https://example.invalid/install.sh | sh
FROM builder AS intermediate
RUN pip install requests==2.32.5 $EXTRA_PKG
FROM scratch AS empty_stage
FROM ${DYNAMIC_BASE} AS dynamic_stage
FROM redis:7.4-alpine
RUN apk add --no-cache busybox ffmpeg
"""
    parsed = parse_dockerfile("Dockerfile", dockerfile)
    stages = parsed["stages"]
    assert len(stages) == 5
    assert stages[0]["raw_ref"] == "python:3.12-slim" and stages[0]["stage_role"] == "builder"
    assert stages[1]["is_internal_stage_ref"] is True
    assert stages[2]["pinning_status"] == "exempt"
    assert stages[3]["has_dynamic_gap"] is True and stages[3]["unresolved_vars"] == ["DYNAMIC_BASE"]
    assert stages[4]["stage_role"] == "final" and stages[4]["raw_ref"] == "redis:7.4-alpine"
    pkgs = {(p["manager"], p["package"]) for p in parsed["packages"]}
    assert ("apt", "git") in pkgs and ("apt", "gcc") in pkgs
    assert ("pip", "requests") in pkgs
    assert ("apk", "busybox") in pkgs and ("apk", "ffmpeg") in pkgs
    gap_codes = {g["code"] for g in parsed["gaps"]}
    assert {"dynamic_arg_unresolved", "remote_script_pipe_in_run", "dynamic_run_package_var"} <= gap_codes

    # Compose YAML with anchors/aliases/tags must fail closed with coverage_gap
    for unsafe_yaml in (
        b"services:\n  app:\n    image: &base nginx:1.27\n",
        b"services:\n  app:\n    image: *base\n",
        b"services:\n  app:\n    <<: *defaults\n",
        b"services:\n  app:\n    image: !custom nginx:1.27\n",
    ):
        res = parse_compose_file("docker-compose.yml", unsafe_yaml)
        assert res["services"] == []
        assert any(g["code"] == "unsupported_yaml_indirection" for g in res["gaps"])

    valid_compose = b"""
services:
  web:
    image: nginx:${NGINX_TAG:-1.27-alpine}
  worker:
    image: ${UNSET_IMAGE}
  app:
    build:
      context: ./svc
      dockerfile: Dockerfile.prod
"""
    parsed_compose = parse_compose_file("docker-compose.yml", valid_compose)
    by_svc = {s["service_name"]: s for s in parsed_compose["services"]}
    assert by_svc["web"]["image"]["raw_ref"] == "nginx:1.27-alpine"
    assert by_svc["worker"]["image"]["has_dynamic_gap"] is True
    assert by_svc["app"]["linked_dockerfile"] == "svc/Dockerfile.prod"
    assert any(g["code"] == "dynamic_compose_image_var" for g in parsed_compose["gaps"])


def test_openguard_repository_dogfooding_self_scan(tmp_path: Path):
    """Dogfood OpenGuard's own root Dockerfile and docker-compose.yml offline."""
    repo_files = {
        "Dockerfile": (PROJECT / "Dockerfile").read_bytes(),
        "docker-compose.yml": (PROJECT / "docker-compose.yml").read_bytes(),
        "package.json": '{"name":"openguard-dogfood","version":"3.5.0","license":"MIT"}',
    }
    run, zpath = scanned_run(tmp_path, repo_files, usage={"distributed": True}, name="openguard-dogfood.zip")
    cnt = build_container_compliance(run)
    assert cnt["summary"]["total_manifests"] == 2
    assert cnt["summary"]["dockerfile_count"] == 1
    assert cnt["summary"]["compose_count"] == 1
    assert cnt["summary"]["external_image_count"] == 1
    img = cnt["images"][0]
    assert img["raw_ref"] == "python:3.12-slim"
    assert img["base_family"] == "python"
    assert img["base_os_family"] == "debian"
    assert img["pinned"] is False and img["pinning_status"] == "tag_only"
    compose_manifest = next(m for m in cnt["manifests"] if m["path"] == "docker-compose.yml")
    assert compose_manifest["linked_manifests"] == ["Dockerfile"]
    assert any(
        f["code"] == CONTAINER_BASE_REDISTRIBUTION_NOTICE and f.get("package") == "git"
        for f in cnt["findings"]
    )
    assert any(f["code"] == CONTAINER_IMAGE_UNPINNED for f in cnt["findings"])

    # CLI default gate must not false-block OpenGuard's own repo
    proc = subprocess.run(
        [sys.executable, "-B", str(PROJECT / "openguard.py"), "scan", str(zpath),
         "--format", "json", "--fail-on", "conflict,incompatible,policy"],
        cwd=tmp_path, capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    cli_doc = json.loads(proc.stdout)
    assert cli_doc["container_compliance"]["summary"]["external_image_count"] == 1


# ---------------------------------------------------------------------------
# WP-6: SBOM Round-Trip, Pure-Software Byte Identity, Policy, CLI & SARIF
# ---------------------------------------------------------------------------

def test_pure_software_sbom_byte_identical_and_container_sbom_roundtrip(tmp_path: Path):
    from app.headless_scan import scan_target
    from app.sbom_export import export_sbom
    from app.scanners.dependency_observations import parse_cyclonedx_json, parse_spdx_json

    # 1) Pure software (exact v3.4.0 byte identity anchor)
    pure_zip = tmp_path / "pure-software.zip"
    with ZipFile(pure_zip, "w") as zf:
        zf.writestr(
            ZipInfo("package.json", (2026, 12, 8, 0, 0, 0)),
            '{"name":"software-only","version":"1.0.0","license":"MIT","dependencies":{"example-dependency":"1.0.0"}}',
        )
    pure_run = scan_target(pure_zip, usage={}, package_root=PROJECT).run
    pure_run = pure_run.model_copy(update={"created_at": datetime(2026, 12, 8, tzinfo=timezone.utc),
                                           "started_at": datetime(2026, 12, 8, tzinfo=timezone.utc),
                                           "finished_at": datetime(2026, 12, 8, tzinfo=timezone.utc)})
    frozen = {
        "cyclonedx": "618e49268bd451070dc072e16c6239e46062089f674da493482748adced4ddca",
        "spdx": "a2a9724c558c4c119078f1464a97a20c595569ad60be9ba35fa4089f2c2ee204",
    }
    for fmt, expected_hash in frozen.items():
        observed = export_sbom(pure_run, fmt, tool_version="3.3.0", scan_mode="monorepo")
        assert sha256(observed).hexdigest() == expected_hash

    # Adding source files ONLY (no Dockerfile) must NOT inject container or source nodes into SBOM
    src_only_run, _ = scanned_run(tmp_path / "srconly", {
        "package.json": '{"name":"software-only","version":"1.0.0","license":"MIT"}',
        "src/app.py": "# SPDX-License-Identifier: MIT\n",
    }, name="srconly.zip")
    cdx_src = json.loads(export_sbom(src_only_run, "cyclonedx", tool_version="3.5.0"))
    assert all(c.get("type") != "container" for c in cdx_src["components"])
    assert not any("app.py" in json.dumps(c) for c in cdx_src["components"])

    # 2) Mixed Software + AI + Container native SBOM lossless roundtrip
    mixed_files = {
        "package.json": '{"name":"mixed-app","version":"1.0.0","license":"MIT"}',
        "MODEL_CARD.md": "---\nlicense: MIT\n---\n# Demo Model\n",
        "Dockerfile": "FROM python:3.12-slim\nRUN apt-get install -y git\n",
        "docker-compose.yml": "services:\n  cache:\n    image: redis:7.2-alpine@sha256:" + "a" * 64 + "\n",
    }
    mixed_run, _ = scanned_run(tmp_path / "mixed", mixed_files, name="mixed.zip")
    for fmt in ("cyclonedx", "spdx"):
        raw = export_sbom(mixed_run, fmt, tool_version="3.5.0", scan_mode="monorepo")
        assert raw == export_sbom(mixed_run, fmt, tool_version="3.5.0", scan_mode="monorepo")
        data = json.loads(raw)
        parser = parse_cyclonedx_json if fmt == "cyclonedx" else parse_spdx_json
        parsed = parser(raw)
        cnt_nodes = [n for n in parsed.nodes if IMAGE_REF in dict(n.metadata)]
        assert len(cnt_nodes) == 2
        meta_by_ref = {dict(n.metadata)[IMAGE_REF]: dict(n.metadata) for n in cnt_nodes}
        assert meta_by_ref["python:3.12-slim"][BASE_FAMILY] == "python"
        assert meta_by_ref["python:3.12-slim"][PINNED] == "false"
        assert meta_by_ref["python:3.12-slim"][MANIFEST] == "Dockerfile"
        assert meta_by_ref["redis:7.2-alpine@sha256:" + "a" * 64][PINNED] == "true"
        assert meta_by_ref["redis:7.2-alpine@sha256:" + "a" * 64][STAGE] == "cache"
        if fmt == "spdx":
            cnt_pkgs = [p for p in data["packages"] if "openguard:container:" in (p.get("comment") or "")]
            assert len(cnt_pkgs) == 2
            assert all(p["primaryPackagePurpose"] == "CONTAINER" for p in cnt_pkgs)
            # Fail-closed check: wrong primaryPackagePurpose rejected
            tampered = json.loads(raw)
            for pkg in tampered["packages"]:
                if "openguard:container:" in (pkg.get("comment") or ""):
                    pkg["primaryPackagePurpose"] = "OTHER"
            with pytest.raises(ValueError, match="invalid_spdx_container_package_purpose"):
                parse_spdx_json(json.dumps(tampered).encode("utf-8"))
        else:
            cnt_comps = [c for c in data["components"] if c["type"] == "container"]
            assert len(cnt_comps) == 2


def _task95_policy() -> dict:
    return {
        "schema_version": "openguard-policy/1",
        "policy_id": "v35-governance",
        "name": "v3.5 Source & Container Governance",
        "version": "1",
        "rules": [],
        "source_header_rules": [
            {"rule_id": "allow-conflict-attempt", "tags": ["source_header_conflict"], "action": "allow", "rationale": "尝试放行冲突测试。"},
            {"rule_id": "deny-gpl-header", "licenses": ["GPL-3.0-only"], "action": "deny", "rationale": "禁止在核心仓库引入 GPL-3.0-only 源码头。"},
        ],
        "container_rules": [
            {"rule_id": "deny-unpinned-latest", "risk_tags": ["unpinned_image"], "image_patterns": ["*:latest"], "action": "deny", "rationale": "禁止使用 :latest 浮动标签基础镜像。"},
            {"rule_id": "review-redis", "base_families": ["redis"], "action": "review_required", "rationale": "Redis 镜像须核对许可版本。"},
        ],
    }


def test_policy_sarif_cli_gates_and_baseline_roundtrip(tmp_path: Path):
    from app.baseline_diff import attach_baseline_diff, incremental_gate
    from app.baseline_input import load_baseline_report
    from app.headless_scan_report import build_report
    from app.headless_scan_sarif import render_sarif
    from app.policy.models import OrganizationPolicyDocument, is_non_waivable_rule, load_policy_document

    assert is_non_waivable_rule("SOURCE_HEADER_CONFLICT")
    assert is_non_waivable_rule("source_header_conflict")

    # Backward compatibility: legacy policy omits v3.5 keys
    legacy_raw = {"schema_version": "openguard-policy/1", "policy_id": "legacy", "name": "Legacy", "version": "1", "rules": []}
    legacy_doc = OrganizationPolicyDocument.model_validate(legacy_raw)
    dumped = legacy_doc.model_dump(mode="json")
    assert "source_header_rules" not in dumped and "container_rules" not in dumped

    v35_policy = load_policy_document(json.dumps(_task95_policy()).encode("utf-8"))
    files = {
        "package.json": '{"name":"demo-app","version":"1.0.0","license":"MIT"}',
        "src/conflict.py": "# SPDX-License-Identifier: MIT\n# SPDX-License-Identifier: GPL-3.0-only\n",
        "src/gpl.py": "# SPDX-License-Identifier: GPL-3.0-only\n",
        "src/unknown.py": "# SPDX-License-Identifier: Unknown-Custom-1.0\n",
        "Dockerfile": "ARG BASE_IMG\nFROM ubuntu:latest\nFROM ${BASE_IMG}\nRUN apt-get install -y git\n",
    }
    run, zpath = scanned_run(tmp_path, files, usage={"distributed": True})
    doc = build_report(
        run,
        input_kind="zip",
        input_name="demo.zip",
        input_sha256=run.provenance.input_digest.value,
        excluded_dirs=[],
        usage={"distributed": True},
        license_files={},
        fail_on=("conflict", "incompatible", "policy"),
        organization_policy=v35_policy,
    )
    assert doc["policy"]["triggered"] == ["conflict", "incompatible", "policy"]
    assert doc["policy"]["exit_code"] == 1
    ev = doc["policy_evaluation"]
    assert ev["overall_decision"] == "BLOCKED"
    sh_by_loc = {r["locator"]: r for r in ev["source_header_decisions"]}
    assert sh_by_loc["src/conflict.py"]["decision"] == "BLOCKED"
    assert sh_by_loc["src/conflict.py"]["block_codes"] == [SOURCE_HEADER_CONFLICT]
    assert sh_by_loc["src/gpl.py"]["block_codes"] == [SOURCE_HEADER_POLICY_DENY]
    cnt_by_ref = {r["image_ref"]: r for r in ev["container_decisions"]}
    assert cnt_by_ref["ubuntu:latest"]["block_codes"] == [CONTAINER_POLICY_DENY]

    # SARIF 2.1.0 covers all 8 new rules with strictly relative %SRCROOT% URIs
    sarif = json.loads(render_sarif(doc))
    results = sarif["runs"][0]["results"]
    rule_ids = {r["ruleId"] for r in results}
    assert {
        SOURCE_HEADER_CONFLICT,
        SOURCE_HEADER_ROOT_CONFLICT,
        SOURCE_HEADER_UNKNOWN,
        SOURCE_HEADER_POLICY_DENY,
        CONTAINER_IMAGE_UNPINNED,
        CONTAINER_BASE_REDISTRIBUTION_NOTICE,
        CONTAINER_DYNAMIC_SOURCE_GAP,
        CONTAINER_POLICY_DENY,
    } <= rule_ids
    for res in results:
        for loc in res.get("locations", ()):
            art = loc["physicalLocation"]["artifactLocation"]
            assert art["uriBaseId"] == "%SRCROOT%"
            assert not art["uri"].startswith("/") and ".." not in art["uri"]

    # Baseline round-trip & incremental gate returns 0 when unchanged
    validated = load_baseline_report(json.dumps(doc, ensure_ascii=False).encode("utf-8"))
    assert validated == doc
    delta = attach_baseline_diff(doc, validated)["baseline_diff"]
    assert incremental_gate(validated, doc, delta)["triggered"] == []

    # Non-blocking check: unpinned :latest + missing header + redistribution notice exit 0 on default fail-on
    non_blocking_run, nb_zip = scanned_run(tmp_path / "nb", {
        "package.json": '{"name":"clean-app","version":"1.0.0","license":"MIT"}',
        "src/no_header.py": "print('ok')\n",
        "Dockerfile": "FROM alpine:latest\nRUN apk add --no-cache git\n",
    }, usage={"distributed": True}, name="nb.zip")
    nb_proc = subprocess.run(
        [sys.executable, "-B", str(PROJECT / "openguard.py"), "scan", str(nb_zip),
         "--format", "json", "--usage", "distributed", "--fail-on", "conflict,incompatible,policy"],
        cwd=tmp_path, capture_output=True, text=True, timeout=60,
    )
    assert nb_proc.returncode == 0, nb_proc.stderr


# ---------------------------------------------------------------------------
# WP-5: Live Account-Isolated ASGI Endpoints & OPENGUARD_TASK95_CAPTURE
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
        cookie_name="og_session_0123456789ab",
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
        json={"username": username, "password": "Task95Password1"},
        headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
    )
    assert reg.status_code == 201, reg.text
    return reg.json()["csrf_token"]


def _upload_zip(client: TestClient, csrf: str, files: dict[str, bytes | str], *, name: str = "repo.zip", usage: dict | None = None) -> str:
    data = {"source_type": "zip"}
    if usage is not None:
        data["usage"] = json.dumps(usage)
    resp = client.post(
        "/api/v1/scans",
        data=data,
        files={"file": (name, archive_bytes(files).getvalue(), "application/zip")},
        headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
    )
    assert resp.status_code == 202, resp.text
    scan_id = resp.json()["scan_id"]
    status = client.get(f"/api/v1/scans/{scan_id}")
    assert status.status_code == 200 and status.json()["status"] in {"completed", "partial"}
    return f"/api/v1/scans/{scan_id}"


def test_task95_api_isolation_validation_and_live_asgi_capture(gateway):
    client, _ = gateway

    # Unauthenticated access rejected with 401
    assert client.get("/api/v1/rules/container-compliance").status_code == 401
    assert client.get("/api/v1/scans/scn_fake/source-headers").status_code == 401
    assert client.get("/api/v1/scans/scn_fake/container-compliance").status_code == 401

    csrf_a = _register(client, "task95-owner-a")
    pol_res = client.post(
        "/api/v1/policies",
        json={"policy": _task95_policy(), "created_by": "Task95 Operator", "activate": True},
        headers={"Origin": ORIGIN, "X-CSRF-Token": csrf_a},
    )
    assert pol_res.status_code == 201, pol_res.text

    full_repo = {
        "package.json": '{"name":"v35-workbench-demo","version":"1.0.0","license":"MIT"}',
        "src/app.py": "# SPDX-License-Identifier: MIT\n# Copyright 2026 OpenGuard Demo\nprint('ok')\n",
        "src/conflict.py": "# SPDX-License-Identifier: MIT\n# SPDX-License-Identifier: GPL-3.0-only\n",
        "src/copyleft.py": "# SPDX-License-Identifier: GPL-3.0-only\n# Copyright 2026 External Contributor\n",
        "src/unknown.ts": "// SPDX-License-Identifier: Custom-Unlisted-1.0\n",
        "src/missing.go": "package main\nfunc main() {}\n",
        "Dockerfile": (
            "ARG PY=3.12-slim\n"
            "FROM python:${PY} AS builder\n"
            "RUN apt-get update && apt-get install -y --no-install-recommends git\n"
            "FROM builder AS app\n"
            "FROM ubuntu:latest AS runtime\n"
        ),
        "docker-compose.yml": (
            "services:\n"
            "  api:\n"
            "    build: .\n"
            "  cache:\n"
            "    image: redis:7.4-alpine\n"
            "  dynamic:\n"
            "    image: ${CUSTOM_WORKER_IMAGE}\n"
        ),
    }
    full_path = _upload_zip(client, csrf_a, full_repo, name="v35-full.zip", usage={"distributed": True})

    dogfood_repo = {
        "Dockerfile": (PROJECT / "Dockerfile").read_bytes(),
        "docker-compose.yml": (PROJECT / "docker-compose.yml").read_bytes(),
        "package.json": '{"name":"openguard-self","version":"3.5.0","license":"MIT"}',
    }
    dogfood_path = _upload_zip(client, csrf_a, dogfood_repo, name="openguard-dogfood.zip", usage={"distributed": True})

    pure_software_path = _upload_zip(
        client, csrf_a,
        {"package.json": '{"name":"software-only","version":"1.0.0","license":"MIT"}'},
        name="software-only.zip",
    )

    # Validation checks (400 on bad query / limit > 200 / unknown query key)
    assert client.get(full_path + "/source-headers", params={"status": "bad"}).status_code == 400
    assert client.get(full_path + "/source-headers", params={"limit": "201"}).status_code == 400
    assert client.get(full_path + "/source-headers", params={"extra": "1"}).status_code == 400
    assert client.get(full_path + "/container-compliance", params={"manifest_type": "k8s"}).status_code == 400
    assert client.get(full_path + "/container-compliance", params={"risk_level": "critical"}).status_code == 400

    responses = {}

    def record(label: str, method: str, url: str, *, query: dict | None = None, code: int = 200):
        res = client.request(method, url, params=query or {})
        assert res.status_code == code, (label, res.status_code, res.text)
        body = res.json()
        responses[label] = {
            "method": method,
            "path": url,
            "query": query or {},
            "status": res.status_code,
            "headers": {k: v for k, v in res.headers.items() if k in {"cache-control", "content-type", "content-digest", "etag"}},
            "body": body,
        }
        return res, body

    sh_res, sh_body = record("source_headers_overview", "GET", full_path + "/source-headers")
    assert sh_res.headers.get("cache-control") == "private, no-store"
    assert sh_body["summary"]["total_source_files"] == 5
    assert sh_body["summary"]["conflict_files"] == 1
    assert sh_body["summary"]["root_conflict_files"] == 1
    assert sh_body["summary"]["unknown_files"] == 1
    assert sh_body["summary"]["missing_header_files"] == 1
    assert sh_body["summary"]["ok_files"] == 1

    _, sh_conflict_page = record("source_headers_conflict_filter", "GET", full_path + "/source-headers", query={"status": "conflict"})
    assert sh_conflict_page["filtered_total"] == 1 and sh_conflict_page["files"][0]["locator"] == "src/conflict.py"

    _, sh_empty = record("source_headers_empty_page", "GET", full_path + "/source-headers", query={"extension": ".cpp"})
    assert sh_empty["filtered_total"] == 0 and sh_empty["files"] == []

    cnt_res, cnt_body = record("container_compliance_overview", "GET", full_path + "/container-compliance")
    assert cnt_res.headers.get("cache-control") == "private, no-store"
    assert cnt_body["summary"]["total_manifests"] == 2
    assert cnt_body["summary"]["external_image_count"] == 4  # python:3.12-slim, ubuntu:latest, redis:7.4-alpine, ${CUSTOM_WORKER_IMAGE}
    assert cnt_body["summary"]["dynamic_gap_count"] == 1

    record("container_compliance_dockerfile_filter", "GET", full_path + "/container-compliance", query={"manifest_type": "dockerfile"})
    record("container_compliance_review_filter", "GET", full_path + "/container-compliance", query={"risk_level": "review_required"})
    record("container_dogfooding", "GET", dogfood_path + "/container-compliance")

    cat_res, cat_body = record("container_rules_catalog", "GET", "/api/v1/rules/container-compliance")
    assert cat_res.headers.get("cache-control") == "no-store"
    assert cat_body["ruleset_version"] == "2026.12.22-container.1" and cat_body["total_base_image_rules"] >= 13

    _, pol_eval = record("policy_evaluation_v35", "GET", full_path + "/policy-evaluation")
    assert pol_eval["overall_decision"] == "BLOCKED"
    assert any(r["block_codes"] == [SOURCE_HEADER_CONFLICT] for r in pol_eval["source_header_decisions"])
    assert any(r["block_codes"] == [CONTAINER_POLICY_DENY] for r in pol_eval["container_decisions"])

    for fmt in ("cyclonedx", "spdx"):
        record(f"container_sbom_{fmt}", "GET", full_path + "/sbom", query={"format": fmt})
        record(f"software_sbom_{fmt}", "GET", pure_software_path + "/sbom", query={"format": fmt})
    record("v35_sarif", "GET", full_path + "/sarif")
    _, empty_sh = record("software_only_source_headers", "GET", pure_software_path + "/source-headers")
    assert empty_sh["summary"]["total_source_files"] == 0
    _, empty_cnt = record("software_only_container_compliance", "GET", pure_software_path + "/container-compliance")
    assert empty_cnt["summary"]["total_manifests"] == 0

    # Cross-account isolation: user B cannot read user A's scan
    client.cookies.clear()
    _register(client, "task95-owner-b")
    assert client.get(full_path + "/source-headers").status_code == 404
    assert client.get(full_path + "/container-compliance").status_code == 404

    if destination := os.environ.get("OPENGUARD_TASK95_CAPTURE"):
        out_path = Path(destination)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": "openguard-task95-asgi-capture/1",
            "data_scope": "TEST_ONLY",
            "transport": "LocalAccountGateway ASGI",
            "responses": responses,
        }
        with out_path.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, sort_keys=True, indent=2)
            stream.write("\n")


def test_container_only_repo_and_all_manifest_variants(tmp_path: Path):
    from app.sbom_export import export_sbom
    from app.scanners.dependency_observations import parse_cyclonedx_json, parse_spdx_json

    files = {
        "Containerfile": "FROM gcr.io/distroless/static-debian12@sha256:" + "b" * 64 + "\n",
        "Dockerfile.prod": "FROM custom.registry.local/internal/proprietary-runtime:1.2\n",
        "compose.yaml": "services:\n  svc:\n    image: postgres:16-alpine\n    build:\n      context: .\n      dockerfile: Dockerfile.prod\n",
    }
    run, _ = scanned_run(tmp_path, files, usage={"distributed": True}, name="container-only.zip")
    cnt = build_container_compliance(run)
    assert cnt["summary"]["total_manifests"] == 3
    assert cnt["summary"]["dockerfile_count"] == 2
    assert cnt["summary"]["compose_count"] == 1
    by_ref = {img["raw_ref"]: img for img in cnt["images"]}
    assert by_ref["gcr.io/distroless/static-debian12@sha256:" + "b" * 64]["base_family"] == "distroless"
    assert by_ref["gcr.io/distroless/static-debian12@sha256:" + "b" * 64]["pinned"] is True
    assert by_ref["custom.registry.local/internal/proprietary-runtime:1.2"]["base_family"] == "UNKNOWN"
    assert by_ref["custom.registry.local/internal/proprietary-runtime:1.2"]["risk_level"] == "review_required"
    assert by_ref["postgres:16-alpine"]["base_family"] == "postgres"
    assert by_ref["postgres:16-alpine"]["base_os_family"] == "alpine"
    for fmt, parser in (("cyclonedx", parse_cyclonedx_json), ("spdx", parse_spdx_json)):
        raw = export_sbom(run, fmt, tool_version="3.5.0")
        parsed = parser(raw)
        assert len([n for n in parsed.nodes if IMAGE_REF in dict(n.metadata)]) == 3


def test_markdown_and_text_reports_include_v35_summaries(tmp_path: Path):
    from app.headless_scan_report import build_report, render_report

    files = {
        "package.json": '{"name":"report-demo","version":"1.0.0","license":"MIT"}',
        "src/main.py": "# SPDX-License-Identifier: MIT\n",
        "Dockerfile": "FROM alpine:3.20\n",
    }
    run, _ = scanned_run(tmp_path, files, name="report-demo.zip")
    doc = build_report(
        run, input_kind="zip", input_name="report-demo.zip",
        input_sha256=run.provenance.input_digest.value,
        excluded_dirs=[], usage={}, license_files={}, fail_on=(),
    )
    md = render_report(doc, "markdown")
    txt = render_report(doc, "text")
    assert "Source files scanned" in md and "Container manifests" in md
    assert "Source files scanned: 1" in txt and "Container manifests: 1" in txt
