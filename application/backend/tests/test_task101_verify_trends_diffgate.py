"""Real CLI archives, account-protected API calls and local Git changes for v3.7."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest

from app.bundle_verifier import verify_bundle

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
    files["COMPLIANCE_MANIFEST.json"] = json.dumps(manifest).encode()
    sarif = json.loads(files["findings.sarif.json"])
    props = sarif["runs"][0]["invocations"][0]["properties"]
    props.pop("bundle_summary")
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
