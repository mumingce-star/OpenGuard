"""Offline Action publication and trusted-zero proof regressions."""

from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from app.assessment.engine import canonical_bytes, facts_digest
from app.p1.notice_source_store import (
    BoundNoticeSourceReader, NoticeSourceStore, NoticeSourceStoreError, StagedNoticeSourceReader,
    StagedRootLicenseReader, ValidatedNoticeSourceInput, ValidatedZeroNoticeCandidates, _DDL_V1,
)
from test_p1_report_v2_v11_integration import _checked, _db_path, _error, _post, _report_state, open_report_gateway
from test_task65_report_v12 import FLAG, _downloads, _observation, _real_scan
from test_task78_baseline_diff import _npm, _policy_file, _report, _scan, _zip
from test_task79_sbom_export import _roundtrip

PACKAGE = Path(__file__).resolve().parents[3]
SAMPLE = PACKAGE / "samples/is-number-7.0.0-derived.zip"
FILES = {"openguard-report.json", "openguard-summary.md", "openguard.sarif"}
CONTROL_KEYS = {"exit-code", "overall-decision", "report-file", "markdown-file", "sarif-file", "cyclonedx-file", "spdx-file"}


def _runner(tmp_path, *args, target=SAMPLE, env=None):
    settings = {key: value for key, value in os.environ.items()
                if not key.startswith(("INPUT_", "GITHUB_", "OPENGUARD_"))}
    settings.update(RUNNER_TEMP=str(tmp_path), GITHUB_OUTPUT=str(tmp_path / "output.txt"),
                    GITHUB_STEP_SUMMARY=str(tmp_path / "summary.md"), PYTHONNOUSERSITE="1")
    settings.update(env or {})
    return subprocess.run([sys.executable, "-B", str(PACKAGE / "deployment/action_runner.py"),
                           "--target", str(target), *map(str, args)], cwd=PACKAGE, env=settings,
                          capture_output=True, timeout=90)


def _control(tmp_path):
    lines = (tmp_path / "output.txt").read_text(encoding="utf-8").splitlines()
    assert len(lines) == len(CONTROL_KEYS) and all(line.count("=") == 1 for line in lines)
    values = dict(line.split("=", 1) for line in lines)
    assert values.keys() == CONTROL_KEYS
    return values


def _no_published_artifacts(tmp_path):
    assert not (tmp_path / "openguard-action-artifacts").exists()
    for name in ("output.txt", "summary.md"):
        path = tmp_path / name
        assert not path.exists() or not path.read_bytes()


@pytest.mark.parametrize("mode,extra", [("none", set()), ("cyclonedx", {"openguard.cdx.json"}),
                                        ("spdx", {"openguard.spdx.json"}), ("both", {"openguard.cdx.json", "openguard.spdx.json"})])
def test_action_one_scan_publishes_the_requested_formats(tmp_path, mode, extra):
    case = _runner(tmp_path, "--sbom-format", mode)
    assert case.returncode == 0 and not case.stdout and not case.stderr
    folder = tmp_path / "openguard-action-artifacts"
    assert {p.name for p in folder.iterdir()} == FILES | extra
    for suffix, format in (("cdx", "cyclonedx"), ("spdx", "spdx")):
        path = folder / f"openguard.{suffix}.json"
        if path.exists():
            bom, _, _ = _roundtrip(path.read_bytes(), format)
            assert bom
    controls = _control(tmp_path)
    assert controls["exit-code"] == "0" and controls["report-file"] == str(folder / "openguard-report.json")
    assert bool(controls["cyclonedx-file"]) == ("openguard.cdx.json" in extra)
    assert bool(controls["spdx-file"]) == ("openguard.spdx.json" in extra)
    report = json.loads((folder / "openguard-report.json").read_bytes())
    assert report == _report(_scan(SAMPLE)) and controls["overall-decision"] == report["policy_evaluation"]["overall_decision"]
    for name in FILES | extra:
        assert str(tmp_path).encode() not in (folder / name).read_bytes()
    summary = (tmp_path / "summary.md").read_text()
    assert "Scan mode" in summary and "Policy decision" in summary and "WAIVED" in summary
    assert str(tmp_path) not in summary


@pytest.mark.parametrize("defer,expected", [(False, 1), (True, 0)])
def test_action_gate_writes_evidence_before_returning(tmp_path, defer, expected):
    target = _zip(tmp_path / "gated.zip", _npm(license="GPL-3.0-only"))
    flags = ["--fail-on", "policy", "--policy", _policy_file(tmp_path), "--sbom-format", "both"]
    if defer:
        flags.append("--defer-gate-exit")
    result = _runner(tmp_path, *flags, target=target)
    assert result.returncode == expected and not result.stderr
    values = _control(tmp_path)
    assert values["exit-code"] == "1" and values["overall-decision"] == "BLOCKED"
    assert all(Path(values[key]).is_file() for key in CONTROL_KEYS - {"exit-code", "overall-decision"})
    assert "BLOCKED" in (tmp_path / "summary.md").read_text()
    assert json.loads(Path(values["report-file"]).read_bytes())["policy"]["triggered"] == ["policy"]


def test_action_baseline_markdown_sarif_and_deferred_gate_are_one_report(tmp_path):
    target = _zip(tmp_path / "new.zip", _npm(license="GPL-3.0-only"))
    baseline = tmp_path / "baseline.json"
    baseline.write_bytes(_scan(SAMPLE, "--target-license", "MIT").stdout)
    result = _runner(tmp_path, "--baseline", baseline, "--target-license", "MIT", "--policy", _policy_file(tmp_path),
                     "--fail-on", "policy", "--defer-gate-exit", "--sbom-format", "both", target=target)
    assert result.returncode == 0, result.stderr
    values = _control(tmp_path)
    report = json.loads(Path(values["report-file"]).read_bytes())
    assert report["policy"]["triggered"] == ["policy"] and report["baseline_diff"]["summary"]["new_blocked"] > 0
    assert "Baseline component delta" in Path(values["markdown-file"]).read_text()
    summary = (tmp_path / "summary.md").read_text()
    assert "Baseline delta" in summary and "Baseline context warnings" in summary
    sarif = json.loads(Path(values["sarif-file"]).read_bytes())["runs"][0]
    assert sarif["invocations"][0]["properties"]["baseline_compared"] is True
    assert any(row["baselineState"] == "new" for row in sarif["results"])
    assert all("baseline_diff" not in json.loads(Path(values[k]).read_bytes()) for k in ("cyclonedx-file", "spdx-file"))


def test_action_summary_scrubs_credentials_and_host_paths(tmp_path):
    sample = "gh" + "p_" + "TEST" * 8
    target = _zip(tmp_path / (sample + ".zip"), _npm(name=sample))
    result = _runner(tmp_path, "--sbom-format", "both", target=target)
    assert result.returncode == 0 and not result.stderr and not result.stdout
    for path in (tmp_path / "summary.md", *(tmp_path / "openguard-action-artifacts").iterdir()):
        text = path.read_text()
        assert sample not in text and str(tmp_path) not in text
    assert sample not in (tmp_path / "output.txt").read_text()


@pytest.mark.parametrize("flags", [
    ("--summary", "True"), ("--single-root", " false"), ("--upload-sarif", "1"),
    ("--sbom-format", "xml"), ("--sarif-category", "<bad>"),
    ("--strict-baseline-context", "true"), ("--target", "other/../file.zip"),
])
def test_invalid_action_input_never_opens_publish_channels(tmp_path, flags):
    out = _runner(tmp_path, *flags)
    assert out.returncode == 2 and not out.stdout
    assert re.fullmatch(rb"ERROR: [a-z_]+\n", out.stderr)
    assert not list(tmp_path.iterdir())


def test_action_invalid_baseline_and_context_mismatch_fail_closed(tmp_path):
    missing = _runner(tmp_path, "--baseline", tmp_path / "missing.json")
    assert missing.returncode == 2 and missing.stderr == b"ERROR: invalid_baseline\n"
    _no_published_artifacts(tmp_path)
    valid = tmp_path / "baseline.json"
    valid.write_bytes(_scan(SAMPLE).stdout)
    drift = _runner(tmp_path, "--baseline", valid, "--usage", "distributed", "--strict-baseline-context")
    assert drift.returncode == 2 and drift.stderr == b"ERROR: baseline_context_mismatch\n"
    _no_published_artifacts(tmp_path)


@pytest.mark.parametrize("mode", ["control-lf", "control-cr", "artifact", "directory", "runtime"])
def test_action_unsafe_paths_never_publish_sarif(tmp_path, mode):
    folder = tmp_path / "destination"
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "should-not-change"
    sentinel.write_bytes(b"sentinel")
    env = {}
    if mode == "runtime":
        folder = PACKAGE / "runtime" / "task80-output"
    elif mode == "artifact":
        folder.mkdir()
        (folder / "openguard.sarif").symlink_to(sentinel)
    elif mode == "directory":
        folder.symlink_to(outside, target_is_directory=True)
    else:
        separator = "\n" if mode.endswith("lf") else "\r"
        env["GITHUB_OUTPUT"] = str(tmp_path / ("control" + separator + "sarif-file=hijack"))
    out = _runner(tmp_path, "--output-dir", folder, env=env)
    assert out.returncode == 2 and not out.stdout and re.fullmatch(rb"ERROR: [a-z_]+\n", out.stderr)
    assert sentinel.read_bytes() == b"sentinel"
    assert not (tmp_path / "output.txt").exists() or not (tmp_path / "output.txt").read_bytes()
    assert not (tmp_path / "summary.md").exists() or not (tmp_path / "summary.md").read_bytes()
    if mode == "artifact":
        assert {p.name for p in folder.iterdir()} == {"openguard.sarif"}
    elif mode != "directory":
        assert not folder.exists()


def test_action_default_workflow_files_have_no_shell_expressions_or_secrets():
    template = PACKAGE / "deployment/examples/openguard-pr-gate.yml"
    assert template.is_file() and not (PACKAGE / ".github/workflows/openguard-pr-gate.yml").exists()
    for path in (PACKAGE / "action.yml", template):
        content = path.read_text()
        assert "pull_request_target" not in content
        assert not re.search(r"(?i)(gh[pousr]_[a-z0-9_]{20,}|github_pat_[a-z0-9_]{20,}|AKIA[A-Z0-9]{16})", content)
        for command in re.finditer(r"(?m)^([ ]*)run: \|\n((?:(?:\1  )[^\n]*\n)+)", content):
            assert "${{" not in command.group(2)


def test_action_publication_rolls_back_its_own_bytes_on_control_failure(tmp_path, monkeypatch):
    from deployment import action_runner

    output = tmp_path / "output.txt"
    summary = tmp_path / "summary.md"
    output.write_bytes(b"earlier=value\n")
    summary.write_bytes(b"earlier summary\n")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    append = action_runner._append_channel

    def fail_output(stream, text):
        if text == "exit-code=0\n":
            stream.write(b"exit-")
            raise OSError("controlled short write")
        append(stream, text)

    monkeypatch.setattr(action_runner, "_append_channel", fail_output)
    destination = tmp_path / "artifacts"
    with pytest.raises(OSError, match="controlled short write"):
        action_runner._publish(destination, {"sarif-file": "test only"}, "later summary\n", "exit-code=0\n")
    assert not list(destination.iterdir())
    assert output.read_bytes() == b"earlier=value\n"
    assert summary.read_bytes() == b"earlier summary\n"


def _source(harness, session):
    return NoticeSourceStore(harness.roots[session["user"]["id"]] / "notice_source.db")


def _assert_missing_proof(harness, session, scan, path, peer):
    before = _report_state(_db_path(harness, session))
    _error(_post(harness, session, path, "rejected-new-snapshot", schema_version="1.2"),
           503, "upstream_unavailable", "report_governance_source_unavailable")
    assert _report_state(_db_path(harness, session)) == before
    client = harness.client
    for response in (client.get(scan + "/policy-evaluation"),
                     client.get(scan + "/compliance-diff", params={"base_scan_id": peer})):
        assert _checked(response, 503).json()["error"]["code"] == "policy_source_unavailable"


@pytest.mark.parametrize("fault", ["delete", "payload", "hash", "digest"])
def test_real_zero_proof_smooths_all_three_routes_but_tamper_fails_closed(open_report_gateway, monkeypatch, fault):
    monkeypatch.setenv(FLAG, "1")
    with open_report_gateway() as harness:
        session, url, path = _real_scan(harness, {})
        scan = url.removesuffix("/status")
        scan_id = scan.rsplit("/", 1)[-1]
        _, other = harness.upload(session, _npm(), filename="peer-material.zip")
        archive = _checked(_post(harness, session, path, "verified", schema_version="1.2"), 200).json()
        _, governance = _observation(_downloads(harness, archive))
        assert governance["root_license_checks"] == []
        _checked(harness.client.get(scan + "/policy-evaluation"), 200)
        _checked(harness.client.get(scan + "/compliance-diff", params={"base_scan_id": other.run.id}), 200)
        source = _source(harness, session)
        app = harness.gateway.apps[session["user"]["id"]]
        run = app.state.scan_api_service._registry.get(scan_id).run
        assessment_id = path.split("/")[-2]
        assert StagedNoticeSourceReader(source).read(scan_id) is None
        assert BoundNoticeSourceReader(source).read(scan_id, facts_digest(run), assessment_id, 1) is None
        # Test the service's actual HTTP protection independently of the gateway's demo write boundary.
        with closing(TestClient(app)) as direct:
            _error(direct.post(path.removesuffix("/report-v2") + "/notice-drafts", json={"idempotency_key": "verify-none"}),
                   409, "not_ready", "notice_source_not_bound")

        with closing(sqlite3.connect(source.path)) as db, db:
            row, = db.execute("SELECT payload FROM notice_source_zero_candidates WHERE scan_id=?", (scan_id,)).fetchone()
            table = "notice_source_zero_candidates"
            if fault == "delete":
                changed = db.execute(f"DELETE FROM {table} WHERE scan_id=?", (scan_id,))
            elif fault == "payload":
                changed = db.execute(f"UPDATE {table} SET payload=? WHERE scan_id=?", (row + b" ", scan_id))
            elif fault == "hash":
                changed = db.execute(f"UPDATE {table} SET record_hash=? WHERE scan_id=?", ("0" * 64, scan_id))
            else:
                data = json.loads(row)
                data["observed_inventory_digest"] = "0" * 64
                fresh = canonical_bytes(data)
                changed = db.execute(f"UPDATE {table} SET payload=?,record_hash=? WHERE scan_id=?",
                                     (fresh, sha256(fresh).hexdigest(), scan_id))
            assert changed.rowcount == 1
        _assert_missing_proof(harness, session, scan, path, other.run.id)
        assert _downloads(harness, archive)  # Archived reads never use this mutable proof.


def test_collection_failure_with_a_candidate_cannot_issue_zero(open_report_gateway, monkeypatch):
    from app.p1 import notice_source_lifecycle

    monkeypatch.setenv(FLAG, "1")
    collector = notice_source_lifecycle.collect_notice_source_package
    calls = []

    def fail_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise ValueError("controlled collection failure")
        return collector(*args, **kwargs)

    monkeypatch.setattr(notice_source_lifecycle, "collect_notice_source_package", fail_once)
    with open_report_gateway() as harness:
        session, url, path = _real_scan(harness)
        _, other = harness.upload(session, _npm(), filename="verified-license.zip")
        scan = url.removesuffix("/status")
        with closing(sqlite3.connect(_source(harness, session).path)) as db:
            assert db.execute("SELECT COUNT(*) FROM notice_source_zero_candidates").fetchone() == (0,)
        assert len(calls) == 2
        _assert_missing_proof(harness, session, scan, path, other.run.id)


def test_v1_readonly_and_atomic_upgrade_preserve_existing_stage(tmp_path):
    source = NoticeSourceStore(tmp_path / "legacy" / "notice_source.db", min_free_bytes=0)
    source.path.parent.mkdir(mode=0o700)
    source.path.touch(mode=0o600)
    with closing(sqlite3.connect(source.path)) as db, db:
        for statement in _DDL_V1:
            db.execute(statement)
        db.execute("INSERT INTO notice_source_meta VALUES (1)")
        db.execute("PRAGMA user_version=1")

    raw = canonical_bytes({"test_only": "legacy package"})
    staged_input = ValidatedNoticeSourceInput(
        scan_id="scn_TASK80_LEGACY", canonical_package_bytes=raw, package_hash=sha256(raw).hexdigest(),
        collector_schema_version="TEST_ONLY_NOTICE_SOURCE_INPUT", producer="test-only", producer_version="1",
        observed_input_digest="a" * 64, observed_inventory_digest="b" * 64,
        coverage_status="completed", omissions=[], gap_codes=[],
    )
    stage = source.stage(staged_input)
    prior = source.path.read_bytes()
    reader = StagedNoticeSourceReader(source)
    source.initialize()
    assert reader.read(stage.scan_id) == stage and source.path.read_bytes() == prior
    with closing(source._connect()) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        assert source._load_zero_candidates(db, stage.scan_id) is None
    zero = ValidatedZeroNoticeCandidates("scn_TASK80_TEST_ONLY", "1" * 64, "2" * 64)
    with pytest.raises(NoticeSourceStoreError, match="conflict"):
        source.record_zero_candidates(replace(zero, scan_id=stage.scan_id))
    assert source.path.read_bytes() == prior

    assert source.record_zero_candidates(zero) == zero
    with closing(source._connect()) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (2,)
        assert db.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        assert source._load_zero_candidates(db, zero.scan_id) == vars(zero)
    upgraded = source.path.read_bytes()
    assert source.record_zero_candidates(zero) == zero
    with pytest.raises(NoticeSourceStoreError, match="conflict"):
        source.record_zero_candidates(replace(zero, observed_inventory_digest="3" * 64))
    with pytest.raises(NoticeSourceStoreError, match="conflict"):
        source.stage(replace(staged_input, scan_id=zero.scan_id))
    assert reader.read(stage.scan_id) == stage and reader.read(zero.scan_id) is None
    assert source.path.read_bytes() == upgraded
    root_reader = StagedRootLicenseReader(source)
    args = {"expected_input_digest": zero.observed_input_digest, "expected_inventory_digest": zero.observed_inventory_digest}
    assert root_reader.read_root_license_files(zero.scan_id, require_stage=True, **args) == {}
    with pytest.raises(NoticeSourceStoreError, match="storage_unavailable"):
        root_reader.read_root_license_files(zero.scan_id, require_stage=True, **{**args, "expected_inventory_digest": None})
    assert root_reader.read_root_license_files(zero.scan_id, **{**args, "expected_inventory_digest": None}) == {}


@pytest.mark.parametrize("updates", [{"selector_strategy": "unknown"}, {"candidate_count": False},
                                    {"observed_inventory_digest": "A" * 64}, {"scan_id": "scn_bad\nline"}])
def test_zero_record_rejects_noncanonical_fields(tmp_path, updates):
    source = NoticeSourceStore(tmp_path / "safe" / "notice_source.db", min_free_bytes=0)
    source.initialize()
    value = replace(ValidatedZeroNoticeCandidates("scn_valid", "a" * 64, "b" * 64), **updates)
    before = source.path.read_bytes()
    with pytest.raises(NoticeSourceStoreError, match="invalid_argument"):
        source.record_zero_candidates(value)
    assert source.path.read_bytes() == before
