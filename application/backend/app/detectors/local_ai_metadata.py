"""Bounded, non-executing reads of local AI metadata formats."""

from __future__ import annotations

import json
import re
import struct
from dataclasses import dataclass
from pathlib import PurePosixPath

from app.ingestion.read_session import PREFIX_READ_MAX_BYTES

CARD_NAMES = {"readme.md", "model_card.md", "dataset_card.md"}
CONFIG_KINDS = {
    "config.json": "model",
    "adapter_config.json": "model",
    "tokenizer_config.json": "model",
    "dataset_infos.json": "dataset",
    "dataset_dict.json": "dataset",
    "croissant.json": "dataset",
}
WEIGHT_SUFFIXES = {".safetensors", ".gguf", ".onnx", ".pt", ".pth", ".bin"}
DATA_SUFFIXES = {".parquet", ".arrow"}
_OPAQUE = (WEIGHT_SUFFIXES | DATA_SUFFIXES) - {".safetensors", ".gguf"}
_CARD_KEYS = {
    "name", "model_name", "dataset_name", "model_id", "dataset_id", "version",
    "license", "license_name", "license_link", "base_model", "datasets",
    "pipeline_tag", "library_name", "tags", "gated", "language", "task_categories",
}
_CONFIG_FIELDS = _CARD_KEYS | {"model_type", "architectures", "tokenizer_class", "dataset_name"}
_CARD_LINE_LIMIT = 160
_CARD_BYTE_LIMIT = 32 * 1024
_MAX_FIELDS = 64
_GGUF_VALUE_LIMIT = 4096
_GGUF_FIXED_TYPES = {
    0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i",
    6: "<f", 7: "<B", 10: "<Q", 11: "<q", 12: "<d",
}


class MetadataGap(ValueError):
    """A fixed code suitable for a scanner coverage gap."""


@dataclass(frozen=True)
class MetadataField:
    name: str
    value: str | bool | int
    pointer: str
    lines: tuple[int, int] | None = None
    bytes_range: tuple[int, int] | None = None


@dataclass(frozen=True)
class LocalMetadata:
    kind: str | None
    source_format: str
    fields: tuple[MetadataField, ...] = ()


def candidate_kind(path: str) -> tuple[str | None, str] | None:
    item = PurePosixPath(path)
    name, suffix = item.name.casefold(), item.suffix.casefold()
    if name in CARD_NAMES:
        kind = {"model_card.md": "model", "dataset_card.md": "dataset"}.get(name)
        return kind, "card"
    if name in CONFIG_KINDS:
        return CONFIG_KINDS[name], name
    if name == "modelfile":
        return "model", "modelfile"
    if suffix in WEIGHT_SUFFIXES | DATA_SUFFIXES:
        return "dataset" if suffix in DATA_SUFFIXES else "model", suffix[1:]
    return None


def registration_only(path: str) -> bool:
    return PurePosixPath(path).suffix.casefold() in _OPAQUE


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise MetadataGap("duplicate_metadata_key")
        result[key] = value
    return result


def _invalid_number(_):
    raise MetadataGap("invalid_metadata_number")


def _json_object(raw: bytes) -> dict:
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_invalid_number)
    except MetadataGap:
        raise
    except (UnicodeError, ValueError, RecursionError):
        raise MetadataGap("invalid_metadata_json") from None
    if not isinstance(doc, dict):
        raise MetadataGap("invalid_metadata_json")
    return doc


def _fields(name: str, value, pointer: str, *, lines=None, bytes_range=None):
    values = value if isinstance(value, (list, tuple)) else (value,)
    if len(values) > 32:
        raise MetadataGap("metadata_value_limit")
    return [MetadataField(name, v, f"{pointer}[{i}]" if isinstance(value, (list, tuple)) else pointer,
                          lines, bytes_range) for i, v in enumerate(values)
            if type(v) in (str, bool, int) and (not isinstance(v, str) or v.strip())]


def _yaml_tokens(line: str) -> str:
    """Discard comments and reject YAML indirection outside string literals."""
    quote = None
    escaped = False
    for i, ch in enumerate(line):
        if escaped:
            escaped = False
        elif quote == '"' and ch == "\\":
            escaped = True
        elif quote is not None:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1].isspace()):
            return line[:i].rstrip()
        elif ch in "&*!" and (i == 0 or line[i - 1].isspace() or line[i - 1] in "[{,:"):
            raise MetadataGap("unsupported_yaml_indirection")
    if quote is not None:
        raise MetadataGap("invalid_card_frontmatter")
    return line.rstrip()


def _yaml_scalar(raw: str):
    text = raw.strip()
    if text in {"null", "~", ""}:
        return None
    if text.casefold() in {"true", "false"}:
        return text.casefold() == "true"
    if text[0] == '"':
        try:
            value = json.loads(text)
        except ValueError:
            raise MetadataGap("invalid_card_frontmatter") from None
        if not isinstance(value, str):
            raise MetadataGap("invalid_card_frontmatter")
        return value
    if text[0] == "'":
        if not text.endswith("'") or "'" in text[1:-1].replace("''", ""):
            raise MetadataGap("invalid_card_frontmatter")
        return text[1:-1].replace("''", "'")
    if any(c in text for c in "[]{}") or text in {"|", ">", "|-", ">-"} or ": " in text:
        raise MetadataGap("unsupported_card_value")
    return text


def _yaml_value(raw: str):
    text = raw.strip()
    if not text.startswith("["):
        return _yaml_scalar(text)
    if not text.endswith("]"):
        raise MetadataGap("invalid_card_frontmatter")
    inside = text[1:-1].strip()
    if not inside:
        return []
    # Commas only delimit outside quoted scalars. Complex flow values are rejected.
    parts = re.findall(r"""(?:[^,'"]|"(?:\\.|[^"\\])*"|'(?:''|[^'])*')+""", inside)
    if ",".join(parts).strip() != inside:
        raise MetadataGap("invalid_card_frontmatter")
    return [_yaml_scalar(part) for part in parts]


def _card(raw: bytes, kind: str | None) -> LocalMetadata | None:
    if not raw.startswith((b"---\n", b"---\r\n")):
        return LocalMetadata(kind, "card") if kind else None
    lines = raw[:_CARD_BYTE_LIMIT + 1].splitlines()
    end = next((i for i, row in enumerate(lines[1:_CARD_LINE_LIMIT + 1], 1) if row in (b"---", b"...")), None)
    if end is None:
        raise MetadataGap("card_frontmatter_truncated")
    fields = []
    seen = set()
    active = None
    try:
        for line_number, raw_line in enumerate(lines[1:end], 2):
            line = _yaml_tokens(raw_line.decode("utf-8"))
            if not line.strip():
                continue
            if "\t" in line or len(line) - len(line.lstrip(" ")) > 8:
                raise MetadataGap("card_frontmatter_depth")
            if line.startswith((" ", "- ")):
                if active not in _CARD_KEYS:
                    continue
                entry = line.lstrip(" ")
                if not entry.startswith("- ") or not entry[2:].strip():
                    raise MetadataGap("unsupported_card_value")
                fields.extend(_fields(active, _yaml_scalar(entry[2:]), active, lines=(line_number, line_number)))
                continue
            key, colon, value = line.partition(":")
            if not colon or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", key) or key in seen:
                raise MetadataGap("invalid_card_frontmatter")
            seen.add(key)
            active = key if not value.strip() else None
            if key in _CARD_KEYS:
                fields.extend(_fields(key, _yaml_value(value), key, lines=(line_number, line_number)))
    except UnicodeError:
        raise MetadataGap("invalid_card_frontmatter") from None
    if len(fields) > _MAX_FIELDS:
        raise MetadataGap("metadata_field_limit")
    if kind is None:
        names = {f.name for f in fields}
        if names & {"dataset_name", "dataset_id", "task_categories"}:
            kind = "dataset"
        elif names & {"base_model", "datasets", "model_name", "model_id", "pipeline_tag", "library_name"}:
            kind = "model"
    return LocalMetadata(kind, "card", tuple(fields))


def _configuration(raw: bytes, name: str, kind: str) -> LocalMetadata | None:
    doc = _json_object(raw)
    if name == "config.json" and not (doc.keys() & {"model_type", "architectures", "model_name", "model_id", "_name_or_path"}):
        return None
    fields = []
    for key in sorted(doc.keys() & (_CONFIG_FIELDS | {"@id", "_name_or_path", "base_model_name_or_path", "@type"})):
        value = doc[key]
        if key == "license" and isinstance(value, dict):
            value = value.get("@id", value.get("name"))
        clue = "base_model" if name == "adapter_config.json" and key == "base_model_name_or_path" else key
        fields.extend(_fields(clue, value, "$." + key))
    if name == "dataset_infos.json":
        for config, info in sorted(doc.items())[:32]:
            if isinstance(info, dict) and "license" in info and len(config) <= 100:
                fields.extend(_fields("license", info["license"], "$[" + json.dumps(config) + "].license"))
        if len(doc) > 32:
            raise MetadataGap("metadata_field_limit")
    if len(fields) > _MAX_FIELDS:
        raise MetadataGap("metadata_field_limit")
    return LocalMetadata(kind, name, tuple(fields))


def _modelfile(raw: bytes) -> LocalMetadata:
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeError:
        raise MetadataGap("invalid_modelfile") from None
    fields = []
    i = 0
    while i < len(lines):
        start = i + 1
        line = lines[i].strip()
        i += 1
        text = line.split(maxsplit=1)
        if not text or text[0].startswith("#"):
            continue
        directive = text[0].upper()
        value = text[1] if len(text) > 1 else ""
        if value.startswith('"""'):
            value = value[3:]
            parts = []
            while '"""' not in value:
                parts.append(value)
                if i >= len(lines):
                    raise MetadataGap("invalid_modelfile")
                value = lines[i]
                i += 1
            parts.append(value.split('"""', 1)[0])
            value = "\n".join(parts).strip()
        if directive in {"FROM", "LICENSE", "PARAMETER"} and value:
            key = {"FROM": "base_model", "LICENSE": "license", "PARAMETER": "parameter"}[directive]
            fields.extend(_fields(key, value, directive, lines=(start, i)))
    if len(fields) > _MAX_FIELDS:
        raise MetadataGap("metadata_field_limit")
    return LocalMetadata("model", "modelfile", tuple(fields))


def _safetensors(raw: bytes) -> LocalMetadata:
    if len(raw) < 8:
        raise MetadataGap("weight_header_truncated")
    (length,) = struct.unpack_from("<Q", raw)
    if length > PREFIX_READ_MAX_BYTES - 8:
        raise MetadataGap("weight_header_limit")
    if length == 0 or 8 + length > len(raw):
        raise MetadataGap("weight_header_truncated")
    doc = _json_object(raw[8:8 + length])
    meta = doc.get("__metadata__", {})
    if not isinstance(meta, dict) or any(type(v) is not str for v in meta.values()):
        raise MetadataGap("invalid_safetensors_metadata")
    fields = []
    for key in sorted(meta.keys() & _CARD_KEYS):
        value = meta[key]
        if key in {"base_model", "datasets", "tags", "language", "license"} and value.startswith("["):
            try:
                value = json.loads(value, parse_constant=_invalid_number)
            except ValueError:
                raise MetadataGap("invalid_safetensors_metadata") from None
        fields.extend(_fields(key, value, "$.__metadata__." + key, bytes_range=(8, 8 + length)))
    return LocalMetadata("model", "safetensors", tuple(fields))


class _GGUF:
    def __init__(self, raw: bytes):
        self.raw = raw
        self.at = 0

    def take(self, count: int):
        end = self.at + count
        if end > PREFIX_READ_MAX_BYTES:
            raise MetadataGap("weight_header_limit")
        if end > len(self.raw):
            raise MetadataGap("weight_header_truncated")
        value = self.raw[self.at:end]
        self.at = end
        return value

    def number(self, fmt: str):
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))[0]

    def string(self):
        length = self.number("<Q")
        if length > _GGUF_VALUE_LIMIT:
            raise MetadataGap("gguf_value_limit")
        try:
            return self.take(length).decode("utf-8")
        except UnicodeError:
            raise MetadataGap("invalid_gguf_text") from None

    def value(self, code: int, *, array=False):
        if code == 8:
            return self.string()
        if code in _GGUF_FIXED_TYPES:
            result = self.number(_GGUF_FIXED_TYPES[code])
            if code == 7 and result not in (0, 1):
                raise MetadataGap("invalid_gguf_value")
            return bool(result) if code == 7 else result
        if code != 9 or array:
            raise MetadataGap("invalid_gguf_value_type")
        inner, count = self.number("<I"), self.number("<Q")
        size = 8 if inner == 8 else struct.calcsize(_GGUF_FIXED_TYPES[inner]) if inner in _GGUF_FIXED_TYPES else 0
        if not size:
            raise MetadataGap("invalid_gguf_value_type")
        if size * count > _GGUF_VALUE_LIMIT:
            raise MetadataGap("gguf_value_limit")
        start = self.at
        values = []
        for _ in range(count):
            values.append(self.value(inner, array=True))
            if self.at - start > _GGUF_VALUE_LIMIT:
                raise MetadataGap("gguf_value_limit")
        return values


def _gguf(raw: bytes) -> LocalMetadata:
    source = _GGUF(raw)
    if source.take(4) != b"GGUF" or source.number("<I") not in {2, 3}:
        raise MetadataGap("unsupported_gguf_header")
    source.number("<Q")  # Tensor count. Tensor information and data are outside this parser.
    count = source.number("<Q")
    if count > 1024:
        raise MetadataGap("gguf_key_limit")
    fields = []
    seen = set()
    known = {"general.name": "name", "general.architecture": "architecture", "general.license": "license",
             "general.license.name": "license_name", "general.license.link": "license_link"}
    for _ in range(count):
        key = source.string()
        if not key or key in seen:
            raise MetadataGap("invalid_gguf_key")
        seen.add(key)
        code = source.number("<I")
        start = source.at
        value = source.value(code)
        if source.at - start > _GGUF_VALUE_LIMIT + (8 if code == 8 else 12 if code == 9 else 0):
            raise MetadataGap("gguf_value_limit")
        field = known.get(key)
        if re.fullmatch(r"general\.base_model\.\d+\.(?:repo_url|url|name)", key):
            field = "base_model"
        elif re.fullmatch(r"general\.dataset\.\d+\.(?:repo_url|url|name)", key):
            field = "datasets"
        if field:
            fields.extend(_fields(field, value, key, bytes_range=(start, source.at)))
    if len(fields) > _MAX_FIELDS:
        raise MetadataGap("metadata_field_limit")
    return LocalMetadata("model", "gguf", tuple(fields))


def parse_local_metadata(path: str, raw: bytes, file_size: int) -> LocalMetadata | None:
    selection = candidate_kind(path)
    if selection is None:
        return None
    kind, source_format = selection
    if len(raw) > PREFIX_READ_MAX_BYTES:
        raise MetadataGap("metadata_byte_limit")
    if registration_only(path):
        return LocalMetadata(kind, source_format)
    if source_format == "card":
        return _card(raw.removeprefix(b"\xef\xbb\xbf"), kind)
    if source_format == "safetensors":
        return _safetensors(raw)
    if source_format == "gguf":
        return _gguf(raw)
    if len(raw) != file_size:
        raise MetadataGap("metadata_byte_limit")
    if source_format == "modelfile":
        return _modelfile(raw)
    return _configuration(raw, source_format, kind)
