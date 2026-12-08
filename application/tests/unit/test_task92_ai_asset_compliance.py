from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile
import json
import os
import struct

import pytest

from app.ai_asset_facts import read_fact
from app.detectors.local_ai_metadata import MetadataGap, parse_local_metadata
from app.detectors.structured_models import structured_asset_references
from app.ingestion import ZipIngestionService
from app.pipeline.local_zip import _consume_dependencies
from app.security.errors import IngestionSecurityError

NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)
PROJECT = Path(__file__).resolve().parents[3]
PREFIX = 256 * 1024


def archive(files):
    data = BytesIO()
    with ZipFile(data, "w") as z:
        for name, body in sorted(files.items()):
            z.writestr(name, body)
    data.seek(0)
    return data


def safetensors(fields):
    data = json.dumps({"__metadata__": fields}).encode()
    return struct.pack("<Q", len(data)) + data


def gguf(fields):
    def string(value):
        raw = value.encode()
        return struct.pack("<Q", len(raw)) + raw
    return (b"GGUF" + struct.pack("<IQQ", 3, 0, len(fields))
            + b"".join(string(k) + struct.pack("<I", 8) + string(v) for k, v in fields.items()))


def private(tmp_path):
    root = tmp_path / "workspaces"
    root.mkdir(mode=0o700)
    return root


def test_prefix_charges_and_reads_only_requested_bytes(tmp_path, monkeypatch):
    content = b"header" + b"x" * (2 * PREFIX)
    real_read = os.read

    def consume(session):
        counts = []
        def logged(fd, count):
            result = real_read(fd, count)
            counts.append(len(result))
            return result
        budget = session.remaining_read_bytes
        with monkeypatch.context() as patch:
            patch.setattr(os, "read", logged)
            prefix = session.read_prefix_bytes("model.safetensors")
        assert prefix == content[:PREFIX]
        assert sum(counts) == PREFIX
        assert session.remaining_read_bytes == budget - PREFIX
        assert session.inventory.entries[0].sha256 == sha256(content).hexdigest()
        return session

    result = ZipIngestionService(private(tmp_path)).ingest_with_consumer(archive({"model.safetensors": content}), consume)
    with pytest.raises(IngestionSecurityError) as error:
        result.consumer_result.read_prefix_bytes("model.safetensors")
    assert error.value.reason == "scan_session_expired"


def test_prefix_rejects_same_size_rewrite_in_place(tmp_path):
    def consume(session):
        descriptor = session._workspace.open_directory(("tree",))
        try:
            fd = os.open("weight.gguf", os.O_WRONLY, dir_fd=descriptor)
            try:
                os.write(fd, b"stuff")
            finally:
                os.close(fd)
        finally:
            os.close(descriptor)
        return session.read_prefix_bytes("weight.gguf")
    with pytest.raises(IngestionSecurityError) as error:
        ZipIngestionService(private(tmp_path)).ingest_with_consumer(archive({"weight.gguf": b"model"}), consume)
    assert error.value.reason == "scan_file_integrity_failed"


@pytest.mark.parametrize("raw,gap", [
    (b"---\nlicense: &known MIT\n---\n", "unsupported_yaml_indirection"),
    (b"---\nlicense: *known\n---\n", "unsupported_yaml_indirection"),
    (b"---\nlicense: !custom MIT\n---\n", "unsupported_yaml_indirection"),
    (b"---\nlicense: MIT\nlicense: Apache-2.0\n---\n", "invalid_card_frontmatter"),
    (b"---\nlicense: MIT\n", "card_frontmatter_truncated"),
])
def test_card_rejects_indirection_and_invalid_structure(raw, gap):
    with pytest.raises(MetadataGap, match=gap):
        parse_local_metadata("MODEL_CARD.md", raw, len(raw))


@pytest.mark.parametrize("file,body,expected", [
    ("MODEL_CARD.md", b"---\nlicense: mit\nbase_model: ['org/base', org/other]\ndatasets:\n- org/corpus\n---\n",
        {("license", "mit"), ("base_model", "org/base"), ("base_model", "org/other"), ("datasets", "org/corpus")}),
    ("adapter_config.json", b'{"base_model_name_or_path":"org/base","license":"MIT"}',
        {("license", "MIT"), ("base_model", "org/base")}),
    ("tokenizer_config.json", b'{"tokenizer_class":"Tokenizer","license":"MIT"}',
        {("tokenizer_class", "Tokenizer"), ("license", "MIT")}),
    ("config.json", b'{"model_type":"example","license":"MIT"}', {("model_type", "example"), ("license", "MIT")}),
    ("Modelfile", b'FROM org/base\nLICENSE MIT\nPARAMETER temperature 0.3\n',
        {("base_model", "org/base"), ("license", "MIT"), ("parameter", "temperature 0.3")}),
    ("croissant.json", b'{"@type":"Dataset","name":"Sample","license":{"@id":"https://creativecommons.org/licenses/by/4.0/"}}',
        {("name", "Sample"), ("license", "https://creativecommons.org/licenses/by/4.0/")}),
    ("dataset_infos.json", b'{"default":{"license":"MIT"}}', {("license", "MIT")}),
    ("dataset_dict.json", b'{"license":"MIT"}', {("license", "MIT")}),
    ("model.safetensors", safetensors({"license": "MIT", "base_model": "org/base"}),
        {("license", "MIT"), ("base_model", "org/base")}),
    ("model.gguf", gguf({"general.name": "tiny", "general.license": "MIT", "general.base_model.0.name": "org/base"}),
        {("name", "tiny"), ("license", "MIT"), ("base_model", "org/base")}),
])
def test_bounded_metadata_sources(file, body, expected):
    meta = parse_local_metadata(file, body, len(body))
    assert {(f.name, f.value) for f in meta.fields} >= expected
    assert all(f.pointer for f in meta.fields)


@pytest.mark.parametrize("file,body,code", [
    ("model.safetensors", struct.pack("<Q", PREFIX + 1), "weight_header_limit"),
    ("model.safetensors", struct.pack("<Q", 25) + b'{}', "weight_header_truncated"),
    ("model.gguf", struct.pack("<4sIQQ", b"GGUF", 3, 0, 1025), "gguf_key_limit"),
    ("model.gguf", gguf({"general.name": "x" * 4097}), "gguf_value_limit"),
    ("model.gguf", gguf({"general.license": "MIT"})[:-1], "weight_header_truncated"),
])
def test_binary_header_limits(file, body, code):
    with pytest.raises(MetadataGap, match=code):
        parse_local_metadata(file, body, len(body))


def test_opaque_models_use_inventory_without_opening_payload(tmp_path, monkeypatch):
    files = {"models/example.pt": b"opaque-test-weight", "models/example.onnx": b"opaque-test-data"}
    def consume(session):
        def reject(*_args, **_kwargs):
            raise AssertionError("opaque weight reached the prefix reader")
        with monkeypatch.context() as patch:
            patch.setattr(type(session), "read_prefix_bytes", reject)
            result = _consume_dependencies(session, lambda: NOW)
        return result.ai_scan
    result = ZipIngestionService(private(tmp_path)).ingest_with_consumer(archive(files), consume)
    asset, = result.consumer_result.assets
    assert asset.asset_type == "model"
    saved = {ev.locator: (ev.content_hash.value, read_fact(ev)["value"]) for ev in result.consumer_result.evidence}
    assert saved == {name: (sha256(body).hexdigest(), len(body)) for name, body in files.items()}


def test_static_sdk_references_maintain_import_and_shadow_boundaries():
    src = """import vllm
import ollama
from diffusers import DiffusionPipeline
from peft import PeftModel
from modelscope import MsDataset
from huggingface_hub import snapshot_download
vllm.LLM('owner/one')
ollama.chat(model='local-model')
DiffusionPipeline.from_pretrained('owner/diffusion')
PeftModel.from_pretrained('owner/adapter')
MsDataset.load('owner/data')
snapshot_download('owner/hub-data', repo_type='dataset')
ollama.chat(model='/private/temporary/model')
"""
    refs = list(structured_asset_references("runner.py", src))
    assert {(r[0],r[2]) for r in refs} == {
        ("model","owner/one"),("model","local-model"),("model","owner/diffusion"),
        ("model","owner/adapter"),("dataset","owner/data"),("dataset","owner/hub-data"),
    }
    assert not list(structured_asset_references("other.py", "import vllm\nvllm=object()\nvllm.LLM('owner/no')\n"))
