"""Bounded Yarn Classic and Berry lockfile readers."""

import csv
from hashlib import sha256
import re
import shlex
from urllib.parse import urlsplit

from .dependency_observations import DependencyObservations, Edge, Gap, MAX_EDGES, MAX_NODES, Node, _result
from .lockfile_text import Field, bounded_lines, mapping
from .pnpm_lock import npm_name, npm_purl, npm_version

_LOCK_HEADER = "# yarn lockfile v1"
_EXCLUDED = re.compile(r"(?:workspace:|link:|file:|patch:|portal:|git(?:\+|:)|https?://|ssh:|github:)")
_INTEGRITY = re.compile(r"(?:sha(?:1|256|384|512)-[A-Za-z0-9+/=]{16,180})(?: sha(?:1|256|384|512)-[A-Za-z0-9+/=]{16,180})*")
_CHECKSUM = re.compile(r"(?:[0-9a-fA-F]{1,16}/)?[0-9a-fA-F]{32,256}")


def _words(text: str, count: int) -> list[str]:
    try:
        parts = shlex.split(text, comments=True)
    except ValueError as exc:
        raise ValueError("yarn_classic_syntax_invalid") from exc
    if len(parts) != count:
        raise ValueError("yarn_classic_syntax_invalid")
    return parts


def _classic(lines):
    entries = []
    block = None
    section = None
    for number, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0] not in " \t":
            if not line.endswith(":"):
                raise ValueError("yarn_classic_syntax_invalid")
            try:
                keys = next(csv.reader([line[:-1]], skipinitialspace=True, strict=True))
            except csv.Error as exc:
                raise ValueError("yarn_classic_syntax_invalid") from exc
            block = Field(number)
            entries.append((keys, block))
            if len(entries) > MAX_NODES:
                raise ValueError("graph_limit_exceeded")
            section = None
        elif line.startswith("  ") and not line.startswith("   ") and block is not None:
            text = line[2:]
            if text in {"dependencies:", "optionalDependencies:"}:
                key = text[:-1]
                value = ""
                section = Field(number)
            else:
                key, value = _words(text, 2)
                section = None
            if key in block.children:
                raise ValueError("yarn_duplicate_field")
            block.children[key] = section or Field(number, value)
        elif line.startswith("    ") and not line.startswith("     ") and section is not None:
            name, selector = _words(line[4:], 2)
            if name in section.children:
                raise ValueError("yarn_duplicate_field")
            section.children[name] = Field(number, selector)
        else:
            raise ValueError("yarn_classic_syntax_invalid")
    return entries


def _descriptor(value: str) -> tuple[str, str] | None:
    marker = value.find("@", 1 if value.startswith("@") else 0)
    if marker < 0:
        return None
    name, selector = value[:marker], value[marker+1:]
    if npm_name(name) and selector and len(selector) <= 1024:
        return name, selector
    return None


def _registry_resolution(value: str) -> bool:
    try:
        url = urlsplit(value)
        return (url.scheme in {"http", "https"} and bool(url.hostname)
                and not url.username and not url.password and not url.query
                and url.path.endswith(".tgz") and (not url.fragment or re.fullmatch(r"[0-9a-fA-F]{40,128}", url.fragment) is not None))
    except ValueError:
        return False


def parse_yarn_lock(raw: bytes, *, path: str = "yarn.lock") -> DependencyObservations:
    lines = bounded_lines(raw, path)
    classic = _LOCK_HEADER in lines[:12]
    if classic:
        entries = _classic(lines)
        value_of = lambda field: field.value  # Classic words have already been decoded.
        format = "yarn/classic-1"
    else:
        document = mapping(lines)
        metadata = document.pop("__metadata", None)
        version = metadata.mapping().get("version", Field(0)).scalar() if metadata is not None else ""
        if version not in {"4", "5", "6", "7", "8"}:
            raise ValueError("yarn_lockfile_version_unsupported")
        entries = [(key.split(", "), block) for key, block in document.items()]
        value_of = Field.scalar
        format = f"yarn/berry-{version}"
    if len(entries) > MAX_NODES:
        raise ValueError("graph_limit_exceeded")

    def loc(field):
        return f"{path}#L{field.line}"

    nodes, gaps, edges, by_descriptor, records = [], [], [], {}, []
    for index, (keys, block) in enumerate(entries):
        fields = block.mapping()
        descriptors = [_descriptor(key.strip()) for key in keys]
        variants = {key[0] for key in descriptors if key is not None}
        if None in descriptors or len(variants) != 1:
            gaps.append(Gap("yarn_descriptor_unverified", loc(block)))
            continue
        name = variants.pop()
        version = value_of(fields.get("version", Field(0)))
        source_name = "resolved" if classic else "resolution"
        resolution = value_of(fields.get(source_name, Field(0)))
        source_supported = not any(_EXCLUDED.match(selector.removeprefix("npm:")) for _, selector in descriptors)
        if classic:
            source_supported &= not resolution or _registry_resolution(resolution)
        else:
            source_supported &= _descriptor(resolution) == (name, f"npm:{version}")
            source_supported &= all(selector.startswith("npm:") for _, selector in descriptors)
        if not source_supported or not npm_version(version):
            gaps.append(Gap("yarn_package_source_unverified" if not source_supported else "yarn_version_unverified", loc(block)))
            version = None
        attributes = []
        if resolution and source_supported:
            attributes.append((source_name, resolution))
        for attribute, pattern in (("integrity", _INTEGRITY), ("checksum", _CHECKSUM)):
            if attribute in fields:
                digest = value_of(fields[attribute])
                if len(digest) <= 512 and pattern.fullmatch(digest):
                    attributes.append((attribute, digest))
                else:
                    gaps.append(Gap("yarn_integrity_unverified", loc(fields[attribute])))
        name_id = f"yarn:{index}"
        nodes.append(Node(name_id, name, version, npm_purl(name, version) if version else None, loc(block),
                          "registry" if version else "unverified", metadata=tuple(attributes)))
        records.append((name_id, fields))
        for descriptor in descriptors:
            if descriptor in by_descriptor:
                raise ValueError("yarn_descriptor_duplicate")
            by_descriptor[descriptor] = name_id

    reference_count = 0
    for parent, fields in records:
        for group in ("dependencies", "optionalDependencies"):
            for name, field in fields.get(group, Field(0)).mapping().items():
                reference_count += 1
                if reference_count > MAX_EDGES:
                    raise ValueError("graph_limit_exceeded")
                selector = value_of(field)
                if not classic and selector and ":" not in selector:
                    selector = "npm:" + selector
                child = by_descriptor.get((name, selector))
                if child is None:
                    gaps.append(Gap("yarn_dependency_target_unverified", loc(field)))
                    if not npm_name(name):
                        continue
                    if len(nodes) >= MAX_NODES:
                        raise ValueError("graph_limit_exceeded")
                    child = f"yarn:unverified:{field.line}"
                    nodes.append(Node(child, name, None, None, loc(field), "unverified"))
                if child != parent:
                    edges.append(Edge(parent, child, loc(field)))
    unique = {(edge.parent, edge.child): edge for edge in reversed(edges)}
    return _result(format, path, sha256(raw).hexdigest(), nodes, unique.values(), gaps)
