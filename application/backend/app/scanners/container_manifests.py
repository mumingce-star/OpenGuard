"""Pure-offline static parsers for Dockerfile/Containerfile and docker-compose YAML."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath
import json
import posixpath
import re
import shlex

from app.container_facts import make_container_fact
from app.domain.models import Evidence, ScanError, ScanStage
from app.ingestion.read_session import ReadOnlyScanSession
from app.scan_report_safety import public_workbench_text
from app.scanners.monorepo_discovery import is_noise_dir

MAX_CONTAINER_MANIFEST_BYTES = 262_144
MAX_CONTAINER_MANIFESTS = 128
MAX_COMPOSE_LINES = 4_096
MAX_COMPOSE_DEPTH = 16

_ARG_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?:(:-|-)([^}]*))?\}|\$([A-Za-z_][A-Za-z0-9_]*)")
_STAGE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
_SHA256_RE = re.compile(r"^sha256:[0-9a-fA-F]{64}$")
_YAML_INDIRECTION_RE = re.compile(r"(?:^|[\s:\[,{])(?:&[A-Za-z0-9_-]+|\*[A-Za-z0-9_-]+|![A-Za-z0-9_!./-]+)")
_SHELL_SPLIT_RE = re.compile(r"\s*(?:&&|\|\||;)\s*")
_URL_RE = re.compile(r"(?i)https?://")
_PKG_NAME_RE = re.compile(r"^(?:@[A-Za-z0-9._-]+/)?[A-Za-z0-9][A-Za-z0-9.+_-]{0,127}$")
_FLAGS_WITH_ARG = {
    "apt": {"-t", "--target-release", "-o", "--option", "-c", "--config-file"},
    "apk": {"-t", "--virtual", "--repository", "-X", "--root", "-p"},
    "dnf": {"--enablerepo", "--disablerepo", "--releasever", "--installroot", "--setopt"},
    "pip": {"-r", "--requirement", "-c", "--constraint", "-i", "--index-url", "--extra-index-url",
            "--find-links", "-f", "-t", "--target", "--prefix", "--cache-dir"},
    "npm": {"--prefix", "--registry", "--cache"},
}


@dataclass(frozen=True)
class ContainerManifestScan:
    evidence: tuple[Evidence, ...] = ()
    errors: tuple[ScanError, ...] = ()
    manifest_count: int = 0


def container_manifest_kind(relative_path: str) -> str | None:
    """Return 'dockerfile' or 'compose' for recognized non-noise container manifests."""
    parts = relative_path.split("/")
    if any(is_noise_dir(part) for part in parts[:-1]):
        return None
    name = parts[-1]
    lower = name.casefold()
    if (
        lower in {"dockerfile", "containerfile"}
        or lower.startswith("dockerfile.")
        or lower.startswith("containerfile.")
        or lower.endswith(".dockerfile")
        or lower.endswith(".containerfile")
    ):
        return "dockerfile"
    if (
        lower in {"docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"}
        or (lower.startswith("docker-compose.") and lower.endswith((".yml", ".yaml")))
        or (lower.startswith("compose.") and lower.endswith((".yml", ".yaml")))
    ):
        return "compose"
    return None


def split_image_reference(image_ref: str) -> dict:
    """Parse an OCI/Docker image reference into registry, image_name, tag, digest, pinning_status."""
    raw = image_ref.strip()
    digest: str | None = None
    without_digest = raw
    if "@" in raw:
        without_digest, _, maybe_digest = raw.partition("@")
        if _SHA256_RE.fullmatch(maybe_digest):
            digest = maybe_digest.lower()
        else:
            digest = maybe_digest[:96]

    last_slash = without_digest.rfind("/")
    last_colon = without_digest.rfind(":")
    if last_colon > last_slash:
        name_part = without_digest[:last_colon]
        tag: str | None = without_digest[last_colon + 1:] or None
    else:
        name_part = without_digest
        tag = None

    registry: str | None = None
    image_name = name_part
    if "/" in name_part:
        first, rest = name_part.split("/", 1)
        if "." in first or ":" in first or first == "localhost":
            registry = first
            image_name = rest

    if image_name.casefold() == "scratch" and registry is None and tag is None and digest is None:
        pinning_status = "exempt"
    elif digest and _SHA256_RE.fullmatch(digest):
        pinning_status = "digest_pinned"
    elif tag is None or tag.casefold() == "latest":
        pinning_status = "floating_tag"
    else:
        pinning_status = "tag_only"

    return {
        "raw_ref": raw[:240],
        "registry": registry[:120] if registry else None,
        "image_name": image_name[:180],
        "tag": tag[:120] if tag else None,
        "digest": digest,
        "pinning_status": pinning_status,
    }


def _expand_static_vars(text: str, env: dict[str, str | None]) -> tuple[str, list[str]]:
    unresolved: list[str] = []

    def replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(4)
        op = match.group(2)
        default_val = match.group(3)
        value = env.get(name)
        if value is not None and (op != ":-" or value != ""):
            return value
        if op in {":-", "-"} and default_val is not None:
            return default_val
        unresolved.append(name)
        return match.group(0)

    expanded = _ARG_VAR_RE.sub(replace, text)
    return expanded, sorted(set(unresolved))


def _dockerfile_logical_lines(text: str) -> tuple[list[tuple[int, int, str]], list[tuple[int, str]]]:
    """Join Dockerfile backslash continuations while tracking exact line ranges."""
    lines = text.splitlines()
    escape_char = "\\"
    gaps: list[tuple[int, str]] = []
    start_idx = 0
    if lines and lines[0].lstrip().startswith("#"):
        directive = re.match(r"^\s*#\s*escape\s*=\s*(.)\s*$", lines[0], re.IGNORECASE)
        if directive:
            if directive.group(1) != "\\":
                escape_char = directive.group(1)
                gaps.append((1, "non_default_escape_directive"))
            start_idx = 1

    instructions: list[tuple[int, int, str]] = []
    current_parts: list[str] = []
    current_start: int | None = None

    for line_no in range(start_idx + 1, len(lines) + 1):
        raw_line = lines[line_no - 1]
        stripped = raw_line.strip()
        if not current_parts:
            if not stripped or stripped.startswith("#"):
                continue
            current_start = line_no
        else:
            if not stripped or stripped.startswith("#"):
                continue
        if raw_line.rstrip().endswith(escape_char):
            body = raw_line.rstrip()[:-1]
            current_parts.append(body)
        else:
            current_parts.append(raw_line)
            instructions.append((current_start or line_no, line_no, " ".join(part.strip() for part in current_parts)))
            current_parts = []
            current_start = None
    if current_parts and current_start is not None:
        instructions.append((current_start, len(lines), " ".join(part.strip() for part in current_parts)))
    return instructions, gaps


def _extract_pkg_literal(token: str, manager: str) -> str | None:
    cleaned = token.strip().strip("'\"")
    if not cleaned or cleaned.startswith("-"):
        return None
    if cleaned.startswith(("http://", "https://", "git+", "file:", "/", "./", "../")):
        return None
    if "$" in cleaned or "`" in cleaned or "*" in cleaned:
        return None
    if manager == "npm":
        if cleaned.startswith("@") and "/" in cleaned:
            scope, rest = cleaned.split("/", 1)
            pkg = f"{scope}/{rest.split('@', 1)[0]}"
        else:
            pkg = cleaned.split("@", 1)[0]
    else:
        # Strip apt/apk/dnf/pip version specifiers and extras
        pkg = re.split(r"(?:==|>=|<=|~=|!=|>|<|=|\[)", cleaned, maxsplit=1)[0]
    pkg = pkg.strip()
    if _PKG_NAME_RE.fullmatch(pkg):
        return pkg
    return None


def _parse_run_packages(command_text: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Statically extract literal package installs from a RUN instruction."""
    found: list[tuple[str, str]] = []
    gaps: list[str] = []

    stripped = command_text.strip()
    if stripped.startswith("["):
        try:
            argv = json.loads(stripped)
            if isinstance(argv, list) and all(isinstance(x, str) for x in argv):
                if len(argv) >= 3 and argv[0] in {"sh", "/bin/sh", "bash", "/bin/bash"} and argv[1] in {"-c", "-ec", "-lc"}:
                    segments = _SHELL_SPLIT_RE.split(argv[2])
                else:
                    segments = [" ".join(shlex.quote(x) for x in argv)]
            else:
                segments = [stripped]
        except ValueError:
            segments = [stripped]
    else:
        segments = _SHELL_SPLIT_RE.split(stripped)

    if re.search(r"(?i)\b(?:curl|wget)\b[^|]*\|\s*(?:sh|bash|zsh)\b", command_text):
        gaps.append("remote_script_pipe_in_run")

    for segment in segments:
        seg = segment.strip()
        if not seg:
            continue
        if "`" in seg or "$(" in seg:
            gaps.append("dynamic_run_command")
        try:
            tokens = shlex.split(seg, posix=True)
        except ValueError:
            gaps.append("unparseable_run_shell_segment")
            continue
        if not tokens:
            continue
        # Skip leading ENV=VAL assignments or sudo/env
        idx = 0
        while idx < len(tokens) and (
            tokens[idx] in {"sudo", "env"} or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tokens[idx])
        ):
            idx += 1
        tokens = tokens[idx:]
        if not tokens:
            continue

        manager: str | None = None
        arg_start = 0
        cmd0 = PurePosixPath(tokens[0]).name.casefold()
        if cmd0 in {"apt-get", "apt"} and "install" in tokens[1:4]:
            manager = "apt"
            arg_start = tokens.index("install", 1) + 1
        elif cmd0 == "apk" and "add" in tokens[1:4]:
            manager = "apk"
            arg_start = tokens.index("add", 1) + 1
        elif cmd0 in {"dnf", "yum", "microdnf"} and "install" in tokens[1:4]:
            manager = "dnf"
            arg_start = tokens.index("install", 1) + 1
        elif cmd0 in {"pip", "pip3"} and "install" in tokens[1:4]:
            manager = "pip"
            arg_start = tokens.index("install", 1) + 1
        elif cmd0 in {"python", "python3"} and len(tokens) >= 4 and tokens[1] == "-m" and tokens[2] == "pip" and "install" in tokens[3:6]:
            manager = "pip"
            arg_start = tokens.index("install", 3) + 1
        elif cmd0 == "npm" and len(tokens) >= 2 and tokens[1] in {"install", "i"}:
            manager = "npm"
            arg_start = 2

        if manager is None:
            continue

        skip_next = False
        flags_taking_arg = _FLAGS_WITH_ARG[manager]
        for tok in tokens[arg_start:]:
            if skip_next:
                skip_next = False
                continue
            if tok == "--":
                continue
            if tok.startswith("-"):
                if tok in flags_taking_arg:
                    skip_next = True
                continue
            if _URL_RE.search(tok):
                gaps.append("remote_package_url_in_run")
                continue
            if "$" in tok:
                gaps.append("dynamic_run_package_var")
                continue
            pkg = _extract_pkg_literal(tok, manager)
            if pkg is not None:
                found.append((manager, pkg))

    return list(dict.fromkeys(found)), sorted(set(gaps))


def parse_dockerfile(path: str, raw: bytes) -> dict:
    """Statically parse a Dockerfile/Containerfile without shell execution or network calls."""
    if len(raw) > MAX_CONTAINER_MANIFEST_BYTES:
        return {
            "manifest_type": "dockerfile",
            "path": path,
            "stages": [],
            "packages": [],
            "gaps": [{"code": "container_manifest_size_limit", "start_line": 1, "end_line": 1, "detail": "清单超过 256 KiB 静态解析上限"}],
        }
    if b"\x00" in raw:
        return {
            "manifest_type": "dockerfile",
            "path": path,
            "stages": [],
            "packages": [],
            "gaps": [{"code": "container_manifest_binary", "start_line": 1, "end_line": 1, "detail": "文件包含二进制字节"}],
        }
    text = raw.decode("utf-8", errors="replace")
    instructions, directive_gaps = _dockerfile_logical_lines(text)
    gaps: list[dict] = [
        {"code": code, "start_line": ln, "end_line": ln, "detail": "非默认转义指令"} for ln, code in directive_gaps
    ]
    global_args: dict[str, str | None] = {}
    stage_args: dict[str, str | None] = {}
    seen_stage_names: set[str] = set()
    stages: list[dict] = []
    packages: list[dict] = []
    current_stage_index = -1
    seen_from = False

    for start_line, end_line, line in instructions:
        parts = line.split(None, 1)
        if not parts:
            continue
        keyword = parts[0].upper()
        rest = parts[1].strip() if len(parts) > 1 else ""

        if keyword == "ARG":
            for decl in rest.split():
                if "=" in decl:
                    key, val = decl.split("=", 1)
                    val = val.strip().strip("'\"")
                else:
                    key, val = decl, None
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                    if not seen_from:
                        global_args[key] = val
                    else:
                        stage_args[key] = val if val is not None else global_args.get(key)
        elif keyword == "FROM":
            seen_from = True
            stage_args = {}
            tokens = rest.split()
            idx = 0
            while idx < len(tokens) and tokens[idx].startswith("--"):
                idx += 1
            if idx >= len(tokens):
                gaps.append({"code": "invalid_from_instruction", "start_line": start_line, "end_line": end_line, "detail": "FROM 缺少镜像引用"})
                continue
            raw_image_tok = tokens[idx]
            stage_alias: str | None = None
            if idx + 2 < len(tokens) and tokens[idx + 1].upper() == "AS" and _STAGE_NAME_RE.fullmatch(tokens[idx + 2]):
                stage_alias = tokens[idx + 2]
            expanded, unresolved = _expand_static_vars(raw_image_tok, global_args)
            is_internal = (
                not unresolved
                and "/" not in expanded
                and ":" not in expanded
                and "@" not in expanded
                and expanded.casefold() in seen_stage_names
            )
            current_stage_index = len(stages)
            coord = split_image_reference(expanded) if not is_internal else {
                "raw_ref": expanded, "registry": None, "image_name": expanded,
                "tag": None, "digest": None, "pinning_status": "internal_stage",
            }
            stages.append({
                "stage_index": current_stage_index,
                "stage_name": stage_alias or f"stage-{current_stage_index}",
                "stage_alias": stage_alias,
                "stage_role": "builder",
                "is_internal_stage_ref": is_internal,
                "has_dynamic_gap": bool(unresolved),
                "unresolved_vars": unresolved,
                "start_line": start_line,
                "end_line": end_line,
                **coord,
            })
            if stage_alias:
                seen_stage_names.add(stage_alias.casefold())
            if unresolved:
                gaps.append({
                    "code": "dynamic_arg_unresolved",
                    "start_line": start_line,
                    "end_line": end_line,
                    "detail": f"FROM 引用包含未赋默认值的构建参数: {', '.join(unresolved)}",
                })
        elif keyword == "RUN" and current_stage_index >= 0:
            pkgs, run_gaps = _parse_run_packages(rest)
            stage_label = stages[current_stage_index]["stage_name"]
            for manager, pkg in pkgs:
                packages.append({
                    "stage_index": current_stage_index,
                    "stage_name": stage_label,
                    "manager": manager,
                    "package": pkg,
                    "start_line": start_line,
                    "end_line": end_line,
                })
            for code in run_gaps:
                gaps.append({
                    "code": code,
                    "start_line": start_line,
                    "end_line": end_line,
                    "detail": f"RUN 指令触发静态边界缺口（{code}）",
                })

    if stages:
        stages[-1]["stage_role"] = "final"

    return {
        "manifest_type": "dockerfile",
        "path": path,
        "stages": stages,
        "packages": packages,
        "gaps": gaps,
    }


def _strip_yaml_comment(value: str) -> str:
    in_single = False
    in_double = False
    for i, ch in enumerate(value):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double and (i == 0 or value[i - 1].isspace()):
            return value[:i].rstrip()
    return value.rstrip()


def _unquote_yaml_scalar(value: str) -> str:
    v = _strip_yaml_comment(value).strip()
    if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
        return v[1:-1]
    return v


def _resolve_compose_dockerfile(compose_path: str, context: str | None, dockerfile: str | None) -> str | None:
    compose_dir = compose_path.rpartition("/")[0]
    ctx = (context or ".").strip()
    df = (dockerfile or "Dockerfile").strip()
    if ctx.startswith(("/", "http://", "https://")) or df.startswith("/"):
        return None
    joined = posixpath.normpath(posixpath.join(compose_dir or ".", ctx, df))
    if joined.startswith(("../", "/")) or joined == "..":
        return None
    return joined


def parse_compose_file(path: str, raw: bytes) -> dict:
    """Statically parse docker-compose*.yml/.yaml services.image and services.build."""
    if len(raw) > MAX_CONTAINER_MANIFEST_BYTES:
        return {
            "manifest_type": "compose",
            "path": path,
            "services": [],
            "gaps": [{"code": "container_manifest_size_limit", "start_line": 1, "end_line": 1, "detail": "Compose 清单超过 256 KiB 静态解析上限"}],
        }
    if b"\x00" in raw:
        return {
            "manifest_type": "compose",
            "path": path,
            "services": [],
            "gaps": [{"code": "container_manifest_binary", "start_line": 1, "end_line": 1, "detail": "文件包含二进制字节"}],
        }
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if len(lines) > MAX_COMPOSE_LINES:
        return {
            "manifest_type": "compose",
            "path": path,
            "services": [],
            "gaps": [{"code": "compose_line_limit_exceeded", "start_line": 1, "end_line": MAX_COMPOSE_LINES, "detail": "Compose 清单超过 4096 行上限"}],
        }

    gaps: list[dict] = []
    # Reject YAML anchors/aliases/merge keys/custom tags upfront (fail-closed)
    for line_no, raw_line in enumerate(lines, start=1):
        stripped = _strip_yaml_comment(raw_line)
        if not stripped.strip():
            continue
        if stripped.lstrip().startswith("<<:") or _YAML_INDIRECTION_RE.search(stripped):
            gaps.append({
                "code": "unsupported_yaml_indirection",
                "start_line": line_no,
                "end_line": line_no,
                "detail": "检测到 YAML 锚点、别名、合并键或自定义标签，静态解析拒绝展开。",
            })
            return {"manifest_type": "compose", "path": path, "services": [], "gaps": gaps}

    services: list[dict] = []
    in_services = False
    services_indent = -1
    current_service: dict | None = None
    service_indent = -1
    in_build_block = False
    build_indent = -1

    def finalize_service() -> None:
        nonlocal current_service
        if current_service is None:
            return
        if current_service.get("build_seen"):
            current_service["linked_dockerfile"] = _resolve_compose_dockerfile(
                path,
                current_service.get("build_context"),
                current_service.get("build_dockerfile"),
            )
        services.append(current_service)
        current_service = None

    for line_no, raw_line in enumerate(lines, start=1):
        if "\t" in raw_line[:len(raw_line) - len(raw_line.lstrip(" \t"))]:
            gaps.append({"code": "invalid_yaml_indentation", "start_line": line_no, "end_line": line_no, "detail": "YAML 缩进包含制表符"})
            continue
        cleaned = _strip_yaml_comment(raw_line)
        stripped = cleaned.strip()
        if not stripped or stripped in {"---", "..."}:
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        if indent // 2 > MAX_COMPOSE_DEPTH:
            gaps.append({"code": "compose_depth_limit_exceeded", "start_line": line_no, "end_line": line_no, "detail": "YAML 嵌套深度超限"})
            continue

        if not in_services:
            if indent == 0 and re.fullmatch(r"services\s*:", stripped):
                in_services = True
                services_indent = indent
            continue

        # Exited services top-level block
        if indent <= services_indent:
            finalize_service()
            in_services = False
            in_build_block = False
            continue

        if stripped.startswith("-"):
            continue

        key, sep, val = stripped.partition(":")
        if not sep:
            continue
        key = key.strip().strip("'\"")
        val_str = val.strip()

        if current_service is None or indent <= service_indent:
            finalize_service()
            in_build_block = False
            service_indent = indent
            current_service = {
                "service_name": key[:120],
                "start_line": line_no,
                "end_line": line_no,
                "image": None,
                "build_seen": False,
                "build_context": None,
                "build_dockerfile": None,
                "linked_dockerfile": None,
            }
            continue

        current_service["end_line"] = line_no
        if in_build_block and indent <= build_indent:
            in_build_block = False

        if in_build_block:
            if key == "context" and val_str:
                current_service["build_context"] = _unquote_yaml_scalar(val_str)
            elif key == "dockerfile" and val_str:
                current_service["build_dockerfile"] = _unquote_yaml_scalar(val_str)
            continue

        if key == "image" and val_str:
            raw_img = _unquote_yaml_scalar(val_str)
            expanded, unresolved = _expand_static_vars(raw_img, {})
            coord = split_image_reference(expanded)
            current_service["image"] = {
                **coord,
                "has_dynamic_gap": bool(unresolved),
                "unresolved_vars": unresolved,
                "line": line_no,
            }
            if unresolved:
                gaps.append({
                    "code": "dynamic_compose_image_var",
                    "start_line": line_no,
                    "end_line": line_no,
                    "detail": f"服务 {current_service['service_name']} 的 image 引用包含未赋默认值的变量: {', '.join(unresolved)}",
                })
        elif key == "build":
            current_service["build_seen"] = True
            if val_str:
                current_service["build_context"] = _unquote_yaml_scalar(val_str)
                in_build_block = False
            else:
                in_build_block = True
                build_indent = indent

    finalize_service()
    return {
        "manifest_type": "compose",
        "path": path,
        "services": services,
        "gaps": gaps,
    }


def collect_container_manifests(
    session: ReadOnlyScanSession,
    observed_at: datetime,
    *,
    notice_reserve: int = 0,
) -> ContainerManifestScan:
    """Discover and statically parse Dockerfile/Containerfile and docker-compose files."""
    candidates = sorted(
        (
            (entry, kind)
            for entry in session.inventory.entries
            if public_workbench_text(entry.relative_path) is not None
            and (kind := container_manifest_kind(entry.relative_path)) is not None
        ),
        key=lambda row: row[0].relative_path.encode("utf-8"),
    )
    if not candidates:
        return ContainerManifestScan()

    remaining = max(session.remaining_read_bytes - max(notice_reserve, 0), 0)
    evidence: list[Evidence] = []
    errors: list[ScanError] = []
    manifest_count = 0

    for idx, (entry, kind) in enumerate(candidates):
        path, digest = entry.relative_path, entry.sha256
        if idx >= MAX_CONTAINER_MANIFESTS:
            evd = make_container_fact(
                path, digest, observed_at, kind="coverage_gap",
                payload={"manifest_type": kind, "code": "container_manifest_count_limit",
                         "detail": "容器清单数量达到 128 份静态扫描上限"},
            )
            if evd is not None:
                evidence.append(evd)
            break

        if entry.size_bytes > MAX_CONTAINER_MANIFEST_BYTES or entry.size_bytes > remaining:
            code = "container_manifest_size_limit" if entry.size_bytes > MAX_CONTAINER_MANIFEST_BYTES else "container_manifest_read_budget"
            evd = make_container_fact(
                path, digest, observed_at, kind="coverage_gap",
                payload={"manifest_type": kind, "code": code, "detail": "容器清单超出静态读取上限"},
            )
            if evd is not None:
                evidence.append(evd)
            continue

        raw = session.read_bytes(path, max_bytes=MAX_CONTAINER_MANIFEST_BYTES)
        remaining -= len(raw)
        manifest_count += 1

        if kind == "dockerfile":
            parsed = parse_dockerfile(path, raw)
            mf_evd = make_container_fact(
                path, digest, observed_at, kind="manifest",
                payload={
                    "manifest_type": "dockerfile",
                    "stage_count": len(parsed["stages"]),
                    "package_count": len(parsed["packages"]),
                },
            )
            if mf_evd is not None:
                evidence.append(mf_evd)
            for stage in parsed["stages"]:
                evd = make_container_fact(
                    path, digest, observed_at, kind="stage_image",
                    payload={
                        "stage_index": stage["stage_index"],
                        "stage_name": stage["stage_name"],
                        "stage_role": stage["stage_role"],
                        "internal": stage["is_internal_stage_ref"],
                        "dynamic": stage["has_dynamic_gap"],
                        "raw_ref": stage["raw_ref"],
                        "registry": stage["registry"],
                        "image_name": stage["image_name"],
                        "tag": stage["tag"],
                        "digest": stage["digest"],
                        "pinning": stage["pinning_status"],
                    },
                    lines=(stage["start_line"], stage["end_line"]),
                )
                if evd is not None:
                    evidence.append(evd)
            for pkg in parsed["packages"]:
                evd = make_container_fact(
                    path, digest, observed_at, kind="run_package",
                    payload={
                        "stage_index": pkg["stage_index"],
                        "stage_name": pkg["stage_name"],
                        "manager": pkg["manager"],
                        "package": pkg["package"],
                    },
                    lines=(pkg["start_line"], pkg["end_line"]),
                )
                if evd is not None:
                    evidence.append(evd)
            for gap in parsed["gaps"]:
                evd = make_container_fact(
                    path, digest, observed_at, kind="coverage_gap",
                    payload={"manifest_type": "dockerfile", "code": gap["code"], "detail": gap["detail"][:200]},
                    lines=(gap["start_line"], gap["end_line"]),
                )
                if evd is not None:
                    evidence.append(evd)
        else:
            parsed = parse_compose_file(path, raw)
            mf_evd = make_container_fact(
                path, digest, observed_at, kind="manifest",
                payload={
                    "manifest_type": "compose",
                    "service_count": len(parsed["services"]),
                },
            )
            if mf_evd is not None:
                evidence.append(mf_evd)
            for svc in parsed["services"]:
                img = svc["image"]
                payload = {
                    "service": svc["service_name"],
                    "build_context": svc["build_context"][:160] if isinstance(svc["build_context"], str) else None,
                    "linked_dockerfile": svc["linked_dockerfile"][:240] if isinstance(svc["linked_dockerfile"], str) else None,
                    "has_image": img is not None,
                }
                if img is not None:
                    payload.update({
                        "raw_ref": img["raw_ref"],
                        "registry": img["registry"],
                        "image_name": img["image_name"],
                        "tag": img["tag"],
                        "digest": img["digest"],
                        "pinning": img["pinning_status"],
                        "dynamic": img["has_dynamic_gap"],
                    })
                evd = make_container_fact(
                    path, digest, observed_at, kind="compose_service",
                    payload=payload,
                    lines=(svc["start_line"], svc["end_line"]),
                )
                if evd is not None:
                    evidence.append(evd)
            for gap in parsed["gaps"]:
                evd = make_container_fact(
                    path, digest, observed_at, kind="coverage_gap",
                    payload={"manifest_type": "compose", "code": gap["code"], "detail": gap["detail"][:200]},
                    lines=(gap["start_line"], gap["end_line"]),
                )
                if evd is not None:
                    evidence.append(evd)

    evidence.sort(key=lambda item: (item.locator.encode("utf-8"), item.start_line or 0, item.id))
    return ContainerManifestScan(
        evidence=tuple(evidence),
        errors=tuple(errors),
        manifest_count=manifest_count,
    )
