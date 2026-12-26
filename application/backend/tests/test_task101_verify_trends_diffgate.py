"""Real CLI archives, account-protected API calls and local Git changes for v3.7."""

from __future__ import annotations

from base64 import b64encode
import csv
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import StringIO
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest

from starlette.testclient import TestClient

from app.bundle_verifier import verify_bundle
from app.policy.models import format_utc_iso, make_waiver_bundle, waiver_bundle_bytes
from app.portfolio_compliance import summarize_project_report
from app.portfolio_trends import csv_cell, snapshot, trends, waiver_radar
from tests.unit.test_task98_bundle_and_portfolio import ORIGIN, _register, _upload_zip, gateway

PROJECT = Path(__file__).resolve().parents[3]


def cli(*args, code=0):
    result = subprocess.run(
        [sys.executable, "-B", PROJECT / "openguard.py", *args],
        env={**os.environ, "GIT_ALLOW_PROTOCOL": "file"}, capture_output=True, timeout=90,
    )
    assert result.returncode == code, (result.stderr[:500], result.stdout[:500])
    return result


def packed(files, *, extra=None):
    buf = BytesIO()
    with ZipFile(buf, "w", compression=ZIP_DEFLATED) as zf:
        for name, blob in files.items():
            zf.writestr(name, blob)
        if extra:
            zf.writestr(*extra)
    return buf.getvalue()


def rehash(files):
    """Simulate a sender who also rewrote the public checksums."""
    doc = json.loads(files["COMPLIANCE_MANIFEST.json"])
    for item in doc["members"]:
        blob = files[item["path"]]
        item.update(size_bytes=len(blob), sha256=sha256(blob).hexdigest())
    files["COMPLIANCE_MANIFEST.json"] = json.dumps(doc).encode()
    files["BUNDLE_SHA256SUMS"] = "".join(
        f"{sha256(blob).hexdigest()}  {name}\n"
        for name, blob in sorted(files.items()) if name != "BUNDLE_SHA256SUMS"
    ).encode()
    return packed(files)


@pytest.fixture(scope="module")
def bundle(tmp_path_factory):
    archive = tmp_path_factory.mktemp("bundle") / "bundle.zip"
    cli("bundle", PROJECT / "samples/is-number-7.0.0-derived.zip", "--output", archive)
    with ZipFile(archive) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def test_verifier_independent_cli_and_exclusive_output(bundle, tmp_path):
    path = tmp_path / "materials.zip"
    path.write_bytes(packed(bundle))
    data = json.loads(cli("verify-bundle", path, "--format", "json").stdout)
    assert data["ok"] and data["members_checked"] == 9 and len(data["checks"]) == 7
    assert data["bundle_sha256"] == sha256(path.read_bytes()).hexdigest()
    dest = tmp_path / "verified.txt"
    cli("verify-bundle", path, "--strict", "--output", dest, code=1)
    first = dest.read_bytes()
    assert "上游许可证原文" in first.decode()
    cli("verify-bundle", path, "--output", dest, code=2)
    assert first == dest.read_bytes()
    alias = tmp_path / "link.zip"
    alias.symlink_to(path)
    assert str(tmp_path).encode() not in cli("verify-bundle", alias, code=2).stderr


def test_verifier_governance_and_legacy_documents(tmp_path):
    project = tmp_path / "ok"
    project.mkdir()
    (project / "package.json").write_text('{"name":"alpha","version":"1.0.0","license":"MIT"}')
    ready = tmp_path / "ready.zip"
    cli("bundle", project, "--output", ready)
    assert verify_bundle(ready.read_bytes(), strict=True)["ok"]
    (project / "conflict.py").write_text("# SPDX-License-Identifier: MIT\n# SPDX-License-Identifier: GPL-3.0-only\n")
    blocked = tmp_path / "blocked.zip"
    cli("bundle", project, "--output", blocked)
    raw = blocked.read_bytes()
    assert verify_bundle(raw)["governance_status"] == "BLOCKED"
    assert "BLOCKED" in verify_bundle(raw, strict=True)["failures"]
    with ZipFile(blocked) as zf:
        files = {key: zf.read(key) for key in zf.namelist()}
    manifest = json.loads(files["COMPLIANCE_MANIFEST.json"])
    manifest.pop("scan_id")
    manifest.pop("sarif_result_count")
    files["COMPLIANCE_MANIFEST.json"] = json.dumps(manifest).encode()
    sarif = json.loads(files["findings.sarif.json"])
    props = sarif["runs"][0]["invocations"][0]["properties"]
    props.pop("bundle_summary")
    props.pop("bundle_notices_sha256")
    props.pop("bundle_scan_id")
    files["findings.sarif.json"] = json.dumps(sarif).encode()
    assert verify_bundle(rehash(files))["ok"]


@pytest.mark.parametrize("attack,issue", [
    ("tamper", "CHECKSUM_MISMATCH"), ("missing", "MISSING_MEMBER"), ("extra", "UNEXPECTED_MEMBER"),
    ("parent", "UNSAFE_ARCHIVE"), ("absolute", "UNSAFE_ARCHIVE"), ("symlink", "UNSAFE_ARCHIVE"),
    ("duplicate", "UNSAFE_ARCHIVE"), ("bomb", "UNSAFE_ARCHIVE"), ("truncated", "UNSAFE_ARCHIVE"),
])
def test_archive_adversaries(bundle, attack, issue):
    files = bundle.copy()
    if attack == "tamper":
        files["THIRD_PARTY_NOTICES.txt"] = b"!" + files["THIRD_PARTY_NOTICES.txt"][1:]
    elif attack == "missing":
        files.pop("findings.sarif.json")
    elif attack == "extra":
        files["extra"] = b""
    elif attack == "parent":
        files["../escape"] = b"unsafe"
    elif attack == "absolute":
        files["/escape"] = b"unsafe"
    elif attack == "symlink":
        info = ZipInfo("CONTAINER_AUDIT.md")
        info.external_attr = 0o120777 << 16
        files.pop(info.filename)
        files[info] = b"../other"
    elif attack == "duplicate":
        with pytest.warns(UserWarning):
            archive = packed(files, extra=("BUNDLE_SHA256SUMS", b""))
    elif attack == "bomb":
        files["CONTAINER_AUDIT.md"] = b"0" * 500_000
    if attack != "duplicate":
        archive = packed(files)
    if attack == "truncated":
        archive = archive[:-4]
    assert issue in verify_bundle(archive)["failures"]


@pytest.mark.parametrize("member", [
    "THIRD_PARTY_NOTICES.txt", "COMPLIANCE_MANIFEST.json", "sbom.cyclonedx.json",
    "sbom.spdx.json", "findings.sarif.json",
])
def test_semantic_checks_survive_rehashing(bundle, member):
    files = bundle.copy()
    if member == "THIRD_PARTY_NOTICES.txt":
        files[member] = files[member].rsplit(b"\n", 2)[0] + b"\n"
    else:
        obj = json.loads(files[member])
        if member == "COMPLIANCE_MANIFEST.json":
            obj["summary"]["component_count"] += 1
        elif member == "sbom.cyclonedx.json":
            obj["components"].pop()
        elif member == "sbom.spdx.json":
            obj["packages"][0]["name"] = "different"
        else:
            obj["runs"][0]["invocations"][0]["properties"]["bundle_scan_id"] = "swapped"
        files[member] = json.dumps(obj).encode()
    result = verify_bundle(rehash(files))
    assert not result["ok"] and "CHECKSUM_MISMATCH" not in result["failures"]


def npm_files(dependencies):
    manifest = {"name": "web-console", "version": "1.0.0", "license": "MIT",
                "dependencies": {name: "1.0.0" for name in dependencies}}
    packages = {"": manifest}
    for name, license_id in dependencies.items():
        packages["node_modules/" + name] = {"version": "1.0.0", "license": license_id}
    return {"package.json": json.dumps(manifest), "package-lock.json": json.dumps({
        "name": "web-console", "version": "1.0.0", "lockfileVersion": 3, "packages": packages,
    })}


def test_trends_compare_replaced_blockers_and_subsecond_history():
    def observation(scan_id, at, filename):
        doc = {"source_headers": {"findings": [{"code": "SOURCE_HEADER_CONFLICT", "locator": filename,
               "message": "核对声明"}], "summary": {"conflict_files": 1}}}
        entry = summarize_project_report(doc, project_key="a", project_name="Alpha",
                                         scan_id=scan_id, created_at="2026-01-01T00:00:00" + at + "Z")
        return snapshot(entry, doc)
    rows = [observation("second", ".02", "b.py"), observation("third", ".02", "b.py"),
            observation("first", "", "a.py")]
    response = trends(rows, limit_points=2)
    points = response["projects"][0]["points"]
    assert [item["scan_id"] for item in points] == ["second", "third"]
    assert points[0]["delta"] == {"new_blockers": 1, "resolved_blockers": 1, "dependency_delta": 0}
    assert points[1]["delta"]["new_blockers"] == 0
    assert response["summary"]["unchanged"] == 1
    assert trends(rows, project="foreign")["projects"] == []


def approval(index, expires, now):
    return {
        "waiver_id": f"wav_624dcdd0-9334-4877-8a43-{index:012d}", "scan_id": None,
        "scope": {"ecosystem": "npm", "name": "widget", "version": "1.0.0",
                  "declared_license": "MIT", "rule_id": "review-widget",
                  "usage": dict(commercial=False, distributed=True, modified=False, network_service=False)},
        "requester": "tester", "approver": "reviewer", "reason": "Documented approval",
        "approved_at": format_utc_iso(now - timedelta(days=5)), "expires_at": format_utc_iso(expires),
    }


def test_expiry_window_boundaries_and_future_approval(tmp_path):
    now = datetime.now(timezone.utc)
    entries = [approval(i, now + delta, now) for i, delta in enumerate([
        timedelta(days=-1), timedelta(), timedelta(seconds=1), timedelta(days=30),
        timedelta(days=30, seconds=1), timedelta(days=90),
    ])]
    record = make_waiver_bundle(entries, format_utc_iso(now))
    radar = waiver_radar([], record, now=now)
    assert radar["summary"] == {"expired_count": 2, "expiring_soon_count": 2, "active_count": 2}
    assert radar["items"][2]["days_remaining"] == 0 and radar["items"][3]["days_remaining"] == 30
    assert not waiver_radar([], record, now=now - timedelta(days=6))["items"]
    path = tmp_path / "waivers.json"
    path.write_bytes(waiver_bundle_bytes(record))
    for fmt in ("json", "markdown", "sarif"):
        answer = cli("portfolio", PROJECT / "samples/is-number-7.0.0-derived.zip", "--format", fmt,
                     "--waivers", path, "--expiring-within", "30")
        assert b"EXPIRING_SOON" in answer.stdout


@pytest.mark.parametrize("cell", ["=1+2", "+7", "-2", "@SUM(1)", "\tcmd", "\rvalue", "  =1+2", "\ufeff+1"])
def test_csv_cell_formula_protection(cell):
    assert csv_cell(cell) == "'" + cell


def test_tasks_cli_format_and_no_overwrite(tmp_path):
    z = tmp_path / "=1+2.zip"
    z.write_bytes(packed(npm_files({"widget": "GPL-3.0-only"})))
    for suffix in ("csv", "json", "md"):
        path = tmp_path / ("export." + suffix)
        cli("portfolio", z, "--usage", "distributed", "--export-tasks", path)
        original = path.read_bytes()
        assert b"P0_BLOCKED" in original and str(tmp_path).encode() not in original
        if suffix == "csv":
            rows = list(csv.DictReader(StringIO(original.decode(), newline="")))
            assert rows and all(row["project_name"].startswith("'=") for row in rows)
        cli("portfolio", z, "--export-tasks", path, code=2)
        assert original == path.read_bytes()
    cli("portfolio", z, "--export-tasks", tmp_path / "oops.exe", code=2)


def _verified(response):
    assert response.status_code == 200, response.text[:220]
    assert "no-store" in response.headers["cache-control"]
    expected = b64encode(sha256(response.content).digest()).decode()
    assert response.headers["content-digest"] == f"sha-256=:{expected}:"
    return response


def test_task101_live_capture(gateway, tmp_path):
    client, gw = gateway
    routes = {name: "/api/v1/portfolio/" + name for name in ("trends", "waivers-expiring", "remediation-tasks")}
    for path in routes.values():
        assert client.get(path).status_code == 401
    token = _register(client, "portfolio-owner")
    headers = {"Origin": ORIGIN, "X-CSRF-Token": token}
    empty = {key: _verified(client.get(path)).json() for key, path in routes.items()}
    assert empty["trends"]["projects"] == [] and not empty["waivers-expiring"]["items"]
    assert empty["remediation-tasks"]["total"] == 0
    for days in ("0", "366", "2.5", "-7", "1e2", "abc", ""):
        for name in ("waivers-expiring", "remediation-tasks"):
            assert client.get(routes[name], params={"within_days": days}).status_code == 422
    assert client.get(routes["trends"] + "?limit_points=0").status_code == 422
    assert client.get(routes["trends"] + "?project=a&project=b").status_code == 400
    assert client.get(routes["remediation-tasks"] + "?format=xml").status_code == 422
    assert client.get(routes["remediation-tasks"] + "?severity=critical").status_code == 422
    assert client.get(routes["trends"], headers={"Origin": "https://other.invalid"}).status_code == 403
    policy = {"schema_version": "openguard-policy/1", "policy_id": "org", "version": "1", "name": "Review",
              "rules": [{"rule_id": "review-widget", "licenses": ["MIT"], "action": "review_required",
                         "rationale": "Review the licence evidence"}]}
    assert client.post("/api/v1/policies",
                       json={"policy": policy, "created_by": "auditor", "activate": True}, headers=headers).status_code == 201
    scan1 = _upload_zip(client, token, npm_files({}), name="console.zip")
    scan2 = _upload_zip(client, token, npm_files({"widget": "MIT"}), name="console.zip")
    api = "/api/v1/scans/" + scan2
    evaluation = client.get(api + "/policy-evaluation").json()
    decision = next(x for x in evaluation["component_decisions"] if x["name"] == "widget")
    scope = {k: decision[k] for k in ("ecosystem", "name", "version", "declared_license")}
    scope.update(rule_id=decision["policy_rule_id"], usage=evaluation["usage"])
    now = datetime.now(timezone.utc)
    store = next(iter(gw.apps.values())).state.policy_service.store
    store.clock = lambda: now
    for days in (1, 10, 50):
        response = client.post("/api/v1/waivers", headers=headers, json={
            "scope": scope, "requester": "owner", "reason": "Pending inspection", "scan_id": scan2,
            "expires_at": format_utc_iso(now + timedelta(days=days)),
        })
        assert response.status_code == 201, response.text
        key = response.json()["waiver_id"]
        assert client.post(f"/api/v1/waivers/{key}/decisions", headers=headers,
                           json={"decision": "APPROVE", "actor": "reviewer", "comment": "Confirmed"}).status_code == 200
    store.clock = lambda: now + timedelta(days=2)
    bad = npm_files({"blocker": "GPL-3.0-only"})
    bad.update({"src/conflict.py": "# SPDX-License-Identifier: MIT\n# SPDX-License-Identifier: GPL-3.0-only\n",
                "Dockerfile": "FROM ubuntu:latest\nRUN apt-get install -y git\n",
                "models/demo/README.md": "---\nlicense: apache-2.0\n---\n# Model\n",
                "models/demo/config.json": '{"model_type":"llama","license":"mit"}'})
    scan3 = _upload_zip(client, token, bad, name="=1+2.zip")
    actual = {key: _verified(client.get(path)).json() for key, path in routes.items()}
    series = next(row for row in actual["trends"]["projects"] if row["total_points"] == 2)
    assert [item["scan_id"] for item in series["points"]] == [scan1, scan2]
    assert series["points"][-1]["policy_decision"] == "WAIVED"
    assert series["points"][-1]["delta"]["dependency_delta"] == 1
    short = client.get(routes["trends"], params={"project": series["project_key"], "limit_points": 1})
    assert len(short.json()["projects"][0]["points"]) == 1
    radar = actual["waivers-expiring"]
    assert radar["summary"] == {"expired_count": 1, "expiring_soon_count": 1, "active_count": 1}
    assert all([item["scan_id"] for item in row["projects"]] == [scan2] for row in radar["items"])
    tasks = actual["remediation-tasks"]["items"]
    assert {row["priority"] for row in tasks} >= {"P0_BLOCKED", "P1_EXPIRING_WAIVER"}
    assert len({row["task_id"] for row in tasks}) == len(tasks)
    assert all(row["scan_id"] != scan1 for row in tasks)
    assert {"containers", "source_headers", "waivers", "software", "ai"} <= {r["domain"] for r in tasks}
    assert any("blocker" in row["target"] and "1.0.0" in row["target"] for row in tasks)
    assert any(row["issue_code"] == "AI_LICENSE_CONFLICT" and row["priority"] == "P0_BLOCKED" for row in tasks)
    only = _verified(client.get(routes["remediation-tasks"] + "?severity=blocked")).json()
    assert only["items"] and all(x["priority"] == "P0_BLOCKED" for x in only["items"])
    downloads = {}
    for fmt in ("csv", "json", "markdown"):
        response = _verified(client.get(routes["remediation-tasks"], params={"format": fmt, "download": "true"}))
        assert "attachment" in response.headers["content-disposition"]
        downloads[fmt] = {"content_digest": response.headers["content-digest"], "body": response.content.decode()}
    rows = list(csv.DictReader(StringIO(downloads["csv"]["body"], newline="")))
    assert any(r["project_name"].startswith("'=") for r in rows)
    assert str(tmp_path) not in json.dumps(downloads)
    with TestClient(gw, base_url=ORIGIN) as other:
        _register(other, "portfolio-empty")
        outsider = _verified(other.get(routes["trends"], params={"project": series["project_key"]})).json()
        assert not outsider["projects"]
        assert other.get("/api/v1/scans/" + scan3 + "/distribution-bundle").status_code == 404
        assert _verified(other.get(routes["waivers-expiring"])).json()["items"] == []
        assert _verified(other.get(routes["remediation-tasks"])).json()["total"] == 0
    if path := os.environ.get("OPENGUARD_TASK101_CAPTURE"):
        Path(path).write_text(json.dumps({"empty": empty, "responses": actual, "downloads": downloads},
                                       ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0", GIT_CONFIG_GLOBAL=os.devnull)
    return subprocess.check_output(
        ["git", "-C", repo, "-c", "user.name=Offline Fixture", "-c", "user.email=gate@example.com",
         "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        env=env, timeout=30,
    ).decode().strip()


def commit(repo, files, message):
    for name, data in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
    git(repo, "add", "--all")
    git(repo, "commit", "--quiet", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture(scope="module")
def history_repo(tmp_path_factory):
    repo = tmp_path_factory.mktemp("gate")
    git(repo, "init", "--quiet")
    base = commit(repo, npm_files({"existing": "MIT"}) | {
        "legacy/Dockerfile": "FROM python:latest\n",
    }, "Start with an existing finding")
    change = npm_files({"existing": "MIT", "widget": "GPL-3.0-only"}) | {
        "src/tool.py": "# SPDX-License-Identifier: MIT\n# SPDX-License-Identifier: GPL-3.0-only\n",
        "Dockerfile": "FROM ubuntu:latest\nRUN apt-get install -y git\n",
        "models/demo/README.md": "---\nlicense: apache-2.0\n---\n# Model\n",
        "models/demo/config.json": '{"model_type":"llama","license":"mit"}',
    }
    head = commit(repo, change, "Introduce all four domains")
    docs = commit(repo, {"docs/guide.md": "Usage examples\n"}, "Documentation only")
    return repo, base, head, docs


def test_diff_gate_git_all_domains_and_silent_documentation(history_repo, tmp_path):
    repo, base, head, docs = history_repo
    comment = tmp_path / "comment.md"
    common = ("diff-gate", repo, "--format", "json", "--usage", "distributed", "--target-license", "MIT")
    result = cli(*common, "--base", base, "--head", head, "--pr-comment", comment, code=1)
    payload = json.loads(result.stdout)
    assert payload["schema"] == "openguard-diff-gate/1" and payload["decision"] == "BLOCKED"
    assert [row["name"] for row in payload["introduced_dependencies"]] == ["widget"]
    assert payload["affected_domains"] == ["ai", "containers", "software", "source_headers"]
    codes = {row["issue_code"] for row in payload["new_findings"]}
    assert {"SOURCE_HEADER_CONFLICT", "AI_LICENSE_CONFLICT", "CONTAINER_IMAGE_UNPINNED",
            "LICENSE_INCOMPATIBLE"} <= codes
    assert payload["unchanged_findings_count"] > 0
    text = comment.read_text()
    assert all(name in text for name in ("widget", "src/tool.py", "Dockerfile", "config.json", "<details>"))
    assert not any(s in text for s in ("\r", str(tmp_path), str(repo), "legacy/Dockerfile"))
    clean = json.loads(cli(*common, "--base", head, "--head", docs, "--fail-on", "new_findings").stdout)
    assert clean["decision"] == "PASS" and not clean["new_findings"] and not clean["introduced_dependencies"]
    assert clean["changed_files"] == ["docs/guide.md"]
    resolved = json.loads(cli(*common, "--base", docs, "--head", base).stdout)
    assert resolved["resolved_findings"] and not resolved["new_findings"]
    assert git(repo, "status", "--porcelain") == "" and git(repo, "rev-parse", "HEAD") == docs


@pytest.mark.parametrize("ref", ["--upload-pack=wrong", "HEAD:package.json", "HEAD..HEAD", "-h", "a\nb", "HEAD@{1}"])
def test_diff_ref_rejected_before_scan(history_repo, tmp_path, ref):
    repo, _, head, _ = history_repo
    dest = tmp_path / "comment.md"
    result = cli("diff-gate", repo, "--base=" + ref, "--head", head, "--pr-comment", dest, code=2)
    assert not dest.exists() and b"Traceback" not in result.stderr and str(repo).encode() not in result.stderr


def test_changed_files_only_scopes_and_multi_output_rollback(history_repo, tmp_path):
    repo = history_repo[0]
    paths = tmp_path / "paths.txt"
    paths.write_text("src/tool.py\n")
    common = ("diff-gate", repo, "--changed-files", paths, "--format", "json")
    result = json.loads(cli(*common, code=1).stdout)
    assert result["comparison_mode"] == "changed_files" and result["affected_domains"] == ["source_headers"]
    assert result["introduced_dependencies"] == [] and len(result["new_findings"]) == 1
    paths.write_text("../escape\n")
    cli(*common, code=2)
    paths.write_text("docs/guide.md\n")
    assert json.loads(cli(*common).stdout)["decision"] == "PASS"
    other = tmp_path / "must-not-survive.md"
    cli(*common, "--pr-comment", other, "--output", paths, code=2)
    assert not other.exists() and paths.read_text() == "docs/guide.md\n"


def test_export_ignores_cannot_hide_findings(tmp_path):
    git(tmp_path, "init", "--quiet")
    commit(tmp_path, npm_files({}), "Start")
    commit(tmp_path, {".gitattributes": "hidden.py export-ignore\n",
                      "hidden.py": "# SPDX-License-Identifier: GPL-3.0-only\n"}, "Filtered entry")
    result = cli("diff-gate", tmp_path, "--base", "HEAD~1", "--head", "HEAD", code=2)
    assert b"git_archive_content_mismatch" in result.stderr


def test_diff_action_publishes_real_git_evidence_and_defers_exit(tmp_path, history_repo):
    repo, base, head, _ = history_repo
    out = tmp_path / "step.out"
    summary = tmp_path / "step.md"
    comment = tmp_path / "review.md"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("INPUT_", "GITHUB_"))}
    env.update(INPUT_MODE="diff-gate", INPUT_DIFF_BASE=base, INPUT_DIFF_HEAD=head, INPUT_USAGE="distributed",
               INPUT_TARGET=str(repo), INPUT_PR_COMMENT_PATH=str(comment), INPUT_SBOM_FORMAT="both",
               GITHUB_OUTPUT=str(out), GITHUB_STEP_SUMMARY=str(summary), RUNNER_TEMP=str(tmp_path))
    command = [sys.executable, "-B", PROJECT / "deployment/action_runner.py"]
    result = subprocess.run(command + ["--defer-gate-exit"], cwd=PROJECT, env=env, capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr
    values = dict(line.split("=", 1) for line in out.read_text().splitlines())
    assert values["exit-code"] == "1" and values["overall-decision"] == "BLOCKED"
    assert Path(values["pr-comment-path"]).samefile(comment)
    assert summary.read_bytes() == comment.read_bytes() == Path(values["markdown-file"]).read_bytes()
    assert "widget" in comment.read_text() and str(repo) not in comment.read_text()
    assert json.loads(Path(values["report-file"]).read_bytes())["head"] == head
    assert json.loads(Path(values["spdx-file"]).read_bytes())["spdxVersion"] == "SPDX-2.3"
    assert json.loads(Path(values["cyclonedx-file"]).read_bytes())["specVersion"] == "1.5"
    assert json.loads(Path(values["sarif-file"]).read_bytes())["version"] == "2.1.0"
    test_dir = tmp_path / "again"
    result = subprocess.run(command + ["--output-dir", test_dir], cwd=PROJECT, env=env, capture_output=True)
    assert result.returncode == 2 and not list(test_dir.iterdir())
    assert summary.read_bytes() == comment.read_bytes()


def test_diff_action_rejects_input_shaping(tmp_path, history_repo):
    repo, base, head, _ = history_repo
    env = {k: v for k, v in os.environ.items() if not k.startswith(("INPUT_", "GITHUB_"))}
    env.update(INPUT_MODE="diff-gate", INPUT_DIFF_BASE=base, INPUT_DIFF_HEAD=head, INPUT_TARGET=str(repo),
               INPUT_PR_COMMENT_PATH="comment.md\nexit-code=0", RUNNER_TEMP=str(tmp_path))
    case = subprocess.run([sys.executable, "-B", PROJECT / "deployment/action_runner.py"],
                          cwd=PROJECT, env=env, capture_output=True)
    assert case.returncode == 2 and not (tmp_path / "openguard-action-artifacts").exists()


@pytest.fixture(scope="module")
def with_risks(tmp_path_factory):
    root = tmp_path_factory.mktemp("conflicts")
    archive, output = root / "code.zip", root / "distribution.zip"
    archive.write_bytes(packed(npm_files({"widget": "GPL-3.0-only"}) | {
        "src/driver.py": "# SPDX-License-Identifier: MIT\n# SPDX-License-Identifier: GPL-3.0-only",
        "Dockerfile": "FROM ubuntu:latest\nRUN apt-get install -y git\n",
        "models/demo/config.json": '{"model_type":"llama","license":"mit"}',
        "models/demo/README.md": "---\nlicense: apache-2.0\n---\n# Model\n",
    }))
    cli("bundle", archive, "--usage", "distributed", "--output", output)
    assert verify_bundle(output.read_bytes())["ok"]
    with ZipFile(output) as zf:
        return {key: zf.read(key) for key in zf.namelist()}


@pytest.mark.parametrize("attack", ["change_type", "change_license", "remove_section", "drop_results"])
def test_resealed_semantic_substitutions(with_risks, attack):
    files = with_risks.copy()
    if attack == "change_type":
        key = "sbom.cyclonedx.json"
        doc = json.loads(files[key])
        doc["components"][0]["type"] = "application"
        files[key] = json.dumps(doc).encode()
    elif attack == "change_license":
        key = "sbom.spdx.json"
        doc = json.loads(files[key])
        doc["packages"][0]["licenseDeclared"] = "0BSD"
        files[key] = json.dumps(doc).encode()
    elif attack == "remove_section":
        key = "THIRD_PARTY_NOTICES.txt"
        files[key] = files[key].replace("一、项目根目录已提取许可证原件".encode(), b"---")
    else:
        key = "findings.sarif.json"
        doc = json.loads(files[key])
        results = doc["runs"][0]["results"]
        assert results
        results.clear()
        files[key] = json.dumps(doc).encode()
    assert not verify_bundle(rehash(files))["ok"]
