"""Materialize a checked-in textual case as a deterministic, in-memory ZIP."""
import hashlib
import io
import stat
import zipfile


def members(source, license_texts):
    """Resolve UTF-8 members using only inputs already verified by the manifest."""
    files = source["files"]
    if not isinstance(files, dict) or not 1 <= len(files) <= 64:
        raise ValueError("benchmark_member_count")
    resolved = {}
    names = set()
    total = 0
    for path, spec in sorted(files.items()):
        if (not isinstance(path, str) or not path.isascii() or not path.isprintable()
                or len(path) > 255 or "\\" in path or ":" in path
                or any(part in {"", ".", ".."} for part in path.split("/"))
                or path.casefold() in names):
            raise ValueError("benchmark_member_path")
        names.add(path.casefold())
        if isinstance(spec, str):
            raw = spec.encode("utf-8")
        elif isinstance(spec, dict) and set(spec) == {"text_ref"}:
            template = license_texts["texts"][spec["text_ref"]]
            raw = template["text"].encode("utf-8")
            if len(raw) != template["bytes"] or hashlib.sha256(raw).hexdigest() != template["sha256"]:
                raise ValueError("benchmark_text_digest")
        else:
            raise ValueError("benchmark_member_type")
        total += len(raw)
        if total > 1024 * 1024 or len(raw) > 256 * 1024:
            raise ValueError("benchmark_member_bytes")
        resolved[path] = raw
    return resolved


def materialize(source, license_texts):
    """ZIP_STORED avoids platform-dependent compression; never extract an input."""
    files = members(source, license_texts)
    marker = source.get("archive_marker")
    if (source.get("workflow") == "archive_reject") != (marker is not None):
        raise ValueError("benchmark_archive_marker")
    if marker not in (None, "interior_parent", "empty_link"):
        raise ValueError("benchmark_archive_marker")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        entries = [(name, raw, stat.S_IFREG | 0o644) for name, raw in files.items()]
        # These fixed, empty sentinels cannot escape the project or point at a target.
        if marker == "interior_parent":
            entries.append(("notes/../summary.txt", b"", stat.S_IFREG | 0o644))
        elif marker == "empty_link":
            entries.append(("inert-link", b"", stat.S_IFLNK | 0o644))
        for name, raw, mode in entries:
            info = zipfile.ZipInfo(name, date_time=(2000, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = mode << 16
            archive.writestr(info, raw)
    return output.getvalue()
