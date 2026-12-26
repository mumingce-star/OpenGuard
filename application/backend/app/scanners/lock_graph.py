"""Persist and revalidate source-bound lock relationships in existing Evidence."""

from collections import defaultdict, deque
from dataclasses import dataclass, replace
import json
import re

from app.domain.models import Evidence, HashValue, ProducerRef, VerificationStatus
from app.scan_report_safety import public_workbench_text
from .dependency_observations import relative_path
from .modern_dependency_sources import modern_format, modern_line_location
from .monorepo_discovery import is_discovery_path

LOCK_EDGE_PRODUCER = "openguard.lockfile-relationship"
_LOCK_NODE_PRODUCER = "openguard.dependency-observations.lock"


def scoped_pnpm(result, scope):
    basedir = result.source_path.rpartition("/")[0]
    allowed = frozenset(scope.directories) if scope is not None else None
    imports = {}
    for item in result.importers:
        directory = "/".join(part for part in (basedir, item.directory) if part)
        if (not is_discovery_path(f"{directory}/package.json" if directory else "package.json")
                or public_workbench_text(directory or ".") is None):
            continue
        if allowed is None or directory in allowed:
            imports[item.instance_id] = directory
    names = {item.instance_id for item in result.importers}
    edges = tuple(edge for edge in result.edges if edge.parent not in names or edge.parent in imports)
    if scope is None or not scope.single_root:
        return replace(result, edges=edges), imports

    outgoing = defaultdict(set)
    for edge in edges:
        outgoing[edge.parent].add(edge.child)
    seen = set(imports)
    pending = deque(imports)
    while pending:
        for child in outgoing[pending.popleft()] - seen:
            seen.add(child)
            pending.append(child)
    return replace(result,
                   nodes=tuple(node for node in result.nodes if node.instance_id in seen),
                   edges=tuple(edge for edge in edges if edge.parent in seen and edge.child in seen)), imports


_GRAPH_FIELDS = {
    "uv": re.compile(r"package/[0-9]+(?:/dependencies/[0-9]+)?"),
    "poetry": re.compile(r"package/[0-9]+(?:/dependencies/[A-Za-z0-9_.-]+)?"),
    "composer-lock": re.compile(r"packages(?:-dev)?/[0-9]+(?:/require/[a-z0-9_.-]+~1[a-z0-9_.-]+)?"),
    "nuget-lock": re.compile(r"dependencies/[A-Za-z0-9._+,=~ -]+/[A-Za-z0-9_.-]+(?:/dependencies/[A-Za-z0-9_.-]+)?"),
}


def _graph_location(locator):
    line = modern_line_location(locator)
    if line is not None:
        return line if modern_format(line[0].rpartition("/")[2]) in {"pnpm", "yarn"} and public_workbench_text(locator) else None
    path, separator, pointer = locator.partition(":/")
    kind = modern_format(path.rpartition("/")[2])
    if (separator and kind in _GRAPH_FIELDS and _GRAPH_FIELDS[kind].fullmatch(pointer)
            and is_discovery_path(path) and public_workbench_text(path) and public_workbench_text(pointer)):
        return path, None, None
    return None


def make_lock_edge(identifier, locator, result, parent, child, directory, root, observed_at):
    position = _graph_location(locator)
    if position is None or position[0] != result.source_path or len(locator) > 2048:
        return None
    encoded = json.dumps([parent, child, directory], ensure_ascii=False, separators=(",", ":"))
    if len(encoded) > 1000 or public_workbench_text(encoded) is None:
        return None
    return Evidence(
        id=identifier, kind="metadata", locator=locator, excerpt=encoded,
        start_line=position[1], end_line=position[2],
        content_hash=HashValue(algorithm="sha256", value=result.source_sha256),
        detected_by="manifest_parser", verification_status="pending", observed_at=observed_at,
        producer=ProducerRef(type="parser", name=LOCK_EDGE_PRODUCER, version="1",
                             config_digest=HashValue(algorithm="sha256", value=root)),
    )


@dataclass
class LockGraph:
    nodes: set[str]
    library_edges: set[tuple[str, str]]
    direct: set[tuple[str, str]]

    def owners(self) -> dict[str, set[str]]:
        links = defaultdict(set)
        for parent, child in self.library_edges:
            links[parent].add(child)
        seen = set(self.direct)
        pending = deque(seen)
        while pending:
            directory, parent = pending.popleft()
            for child in links[parent]:
                if (directory, child) not in seen:
                    seen.add((directory, child))
                    pending.append((directory, child))
        owners = defaultdict(set)
        for directory, identifier in seen:
            owners[identifier].add(directory)
        return owners


def saved_lock_graph(components, evidence, root) -> LockGraph:
    """Only admit endpoints backed by the same source bytes and sealed root."""
    graph = LockGraph(set(), set(), set())
    by_id = {value.id: value for value in evidence}
    by_document = defaultdict(set)
    if root is None:
        return graph
    for component in components:
        if component.ecosystem not in {"npm", "unknown", "pypi"}:
            continue
        for identifier in component.evidence_ids:
            entry = by_id.get(identifier)
            if not entry or entry.producer.name != _LOCK_NODE_PRODUCER or entry.producer.config_digest != root:
                continue
            if (entry.verification_status is VerificationStatus.REJECTED or entry.content_hash is None
                    or entry.content_hash.algorithm != "sha256" or entry.producer.type != "parser"
                    or entry.kind != "manifest_field" or entry.detected_by != "manifest_parser"):
                continue
            position = _graph_location(entry.locator)
            if position and (entry.start_line, entry.end_line) == position[1:]:
                by_document[position[0], entry.content_hash.value].add(component.id)
                graph.nodes.add(component.id)
    for entry in evidence:
        if (entry.producer.name != LOCK_EDGE_PRODUCER or entry.producer.version != "1"
                or entry.producer.config_digest != root or entry.kind != "metadata"
                or entry.producer.type != "parser"
                or entry.detected_by != "manifest_parser" or entry.verification_status is not VerificationStatus.PENDING
                or not entry.excerpt or entry.content_hash is None or entry.content_hash.algorithm != "sha256"):
            continue
        position = _graph_location(entry.locator)
        if not position or (entry.start_line, entry.end_line) != position[1:]:
            continue
        path = position[0]
        nodes = by_document[path, entry.content_hash.value]
        try:
            relative_path(path)
            payload = json.loads(entry.excerpt)
            if not isinstance(payload, list) or len(payload) != 3:
                continue
            parent, child, directory = payload
            if not isinstance(child, str) or child not in nodes:
                continue
            if isinstance(parent, str) and parent in nodes and directory is None:
                if parent != child:
                    graph.library_edges.add((parent, child))
            elif parent is None and isinstance(directory, str):
                basedir = path.rpartition("/")[0]
                if directory != basedir:
                    relative_path(directory)
                    if basedir and not directory.startswith(basedir + "/"):
                        continue
                if position[1] is None and (directory != basedir or path.rpartition("/")[2] != "uv.lock"):
                    continue
                root_path = f"{directory}/package.json" if directory else "package.json"
                if is_discovery_path(root_path) and public_workbench_text(root_path) is not None:
                    graph.direct.add((directory, child))
        except (TypeError, ValueError):
            continue
    return graph
