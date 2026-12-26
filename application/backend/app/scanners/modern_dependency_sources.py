"""Names and byte locations shared by discovery and evidence readers."""

import re

PYTHON_LOCKS = {"uv.lock": "uv", "poetry.lock": "poetry", "Pipfile.lock": "pipfile"}
NATIVE_MANIFESTS = {"composer.json": "composer-json", "vcpkg.json": "vcpkg"}
MODERN_FILES = {
    **PYTHON_LOCKS, **NATIVE_MANIFESTS,
    "composer.lock": "composer-lock", "packages.lock.json": "nuget-lock",
    "pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn",
    "build.gradle": "gradle-build", "build.gradle.kts": "gradle-build",
}
MODERN_PYTHON = {"requirements": (".lock", "requirements-lock"), "constraints": (".txt", "constraints-txt")}


def modern_format(filename: str) -> str | None:
    if filename in MODERN_FILES:
        return MODERN_FILES[filename]
    return next((format for prefix, (suffix, format) in MODERN_PYTHON.items()
                 if filename.startswith(prefix) and filename.endswith(suffix)), None)


def modern_line_location(locator: str) -> tuple[str, int, int] | None:
    path, marker, lines = locator.rpartition("#L")
    if marker and modern_format(path.rpartition("/")[2]):
        match = re.fullmatch(r"([1-9][0-9]{0,5})(?:-L([1-9][0-9]{0,5}))?", lines)
        if match:
            first, last = int(match[1]), int(match[2] or match[1])
            if first <= last:
                return path, first, last
    return None
