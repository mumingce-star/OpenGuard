"""Opt-in source and search fields for v3.3 saved-scan responses."""

from app.p1.dependency_evidence import DependencyEvidenceItem, DependencyEvidenceRef, saved_dependency_path
from app.scan_report_safety import public_workbench_text
from app.scanners.dependency_observations import relative_path
from app.scanners.modern_dependency_sources import MODERN_FILES, modern_format

_EXACT_FORMATS = {
    "package.json": "package-json",
    "package-lock.json": "npm-lock",
    "npm-shrinkwrap.json": "npm-lock",
    "pyproject.toml": "pyproject",
    "uv.lock": "uv",
    "poetry.lock": "poetry",
    "pdm.lock": "pdm",
    "Pipfile.lock": "pipfile",
    "go.mod": "go-mod",
    "go.sum": "go-sum",
    "Cargo.toml": "cargo-toml",
    "Cargo.lock": "cargo-lock",
    "pom.xml": "maven-pom",
    "gradle.lockfile": "gradle-lock",
    "bom.json": "cyclonedx-json",
    "bom.xml": "cyclonedx-xml",
}
_SUFFIX_FORMATS = {
    ".cdx.json": "cyclonedx-json", ".cdx.xml": "cyclonedx-xml",
    ".spdx.json": "spdx-json", ".spdx": "spdx-tag-value",
}
SOURCE_FORMATS = frozenset(MODERN_FILES.values()) | frozenset(_EXACT_FORMATS.values()) | frozenset(_SUFFIX_FORMATS.values()) | {
    "pnpm", "yarn", "requirements-lock", "constraints-txt", "requirements-txt", "gradle-build",
}


def source_format(path: str) -> str | None:
    filename = path.rpartition("/")[2]
    format = modern_format(filename) or _EXACT_FORMATS.get(filename)
    if format is not None:
        return format
    if filename.startswith("requirements") and filename.endswith(".txt"):
        return "requirements-txt"
    return next((kind for suffix, kind in _SUFFIX_FORMATS.items() if filename.endswith(suffix)), None)


def search_query(value: str | None) -> str | None:
    if value is None:
        return None
    if len(value) > 200 or public_workbench_text(value) is None or not value.strip():
        raise ValueError("invalid_query")
    return value.strip().casefold()


def validate_root_path(path: str | None):
    if path is None or path == ".":
        return path
    if public_workbench_text(path) is None:
        raise ValueError("invalid_root_path")
    return relative_path(path)


def dependency_paths(run):
    from app.scanners.monorepo_discovery import application_manifest_paths

    result = {entry.id: path for entry in run.evidence
              if (path := saved_dependency_path(entry)) and public_workbench_text(path) is not None}
    roots = application_manifest_paths(run)
    for component in run.components:
        if (path := roots.get(component.id)) and public_workbench_text(path) is not None:
            for eid in component.evidence_ids:
                result[eid] = path
    return result


def formats_for(resource, paths) -> list[str]:
    return sorted({format for eid in resource.evidence_ids if (path := paths.get(eid)) and (format := source_format(path))})


def matches_query(resource, paths, query: str | None) -> bool:
    if query is None:
        return True
    values = (
        getattr(resource, "name", None), getattr(resource, "identity", None),
        getattr(resource, "purl", None), getattr(resource, "source_url", None),
        getattr(resource, "version", None),
    )
    name, version = values[0], values[-1]
    coordinate = f"{name}@{version}" if name and version else None
    return any(isinstance(value, str) and public_workbench_text(value) is not None and query in value.casefold()
               for value in (*values, coordinate, *(paths.get(eid) for eid in resource.evidence_ids)))


class FormattedEvidenceRef(DependencyEvidenceRef):
    source_format: str | None


class FormattedDependencyEvidenceItem(DependencyEvidenceItem):
    evidence: list[FormattedEvidenceRef]
    source_format: str | None
    source_formats: list[str]


def formatted_items(items, resources, paths, selected_format):
    results = []
    for item in items:
        formats = formats_for(resources[item.resource_id], paths)
        values = item.model_dump(mode="python")
        refs = [FormattedEvidenceRef(**ref.model_dump(mode="python"),
                                     source_format=source_format(paths[ref.evidence_id]) if ref.evidence_id in paths else None)
                for ref in item.evidence]
        values["evidence"] = refs
        primary = selected_format if selected_format in formats else formats[0] if len(formats) == 1 else None
        results.append(FormattedDependencyEvidenceItem(**values, source_format=primary, source_formats=formats))
    return results
