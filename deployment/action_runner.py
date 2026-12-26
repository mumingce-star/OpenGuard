"""Run a single offline scan and publish the artifacts used by action.yml."""

from __future__ import annotations

import argparse
from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

# Direct script execution starts on deployment/, not the action root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deployment.launcher import (
    ROOT, _install_headless_scan_guard, _read_scan_document, _scan_output,
    _scan_python_ready, _scan_runtime_path, _scan_selection, require_platform,
    change_report, use_package_backend, _scan_output_bytes,
)

_FLAGS = ("strict-baseline-context", "single-root", "upload-sarif", "summary")
_DEFAULTS = {
    "target": ".", "usage": "", "target-license": "", "policy": "", "waivers": "", "baseline": "",
    "strict-baseline-context": "false", "fail-on": "", "single-root": "false", "sbom-format": "none",
    "upload-sarif": "false", "sarif-category": "openguard", "summary": "true",
    "output-dir": "", "python-executable": "",
    "mode": "full", "diff-base": "", "diff-head": "", "pr-comment-path": "",
}
_ARTIFACTS = {
    "report-file": "openguard-report.json", "markdown-file": "openguard-summary.md", "sarif-file": "openguard.sarif",
    "cyclonedx-file": "openguard.cdx.json", "spdx-file": "openguard.spdx.json",
}
_SARIF_CATEGORY = re.compile(r"[A-Za-z0-9._:/-]{1,128}")
_ERROR = re.compile(r"[A-Za-z0-9_]{1,100}")


class ActionError(ValueError):
    """A constant path-free diagnostic."""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise ActionError("invalid_action_arguments")


def _arguments(argv):
    parser = _ArgumentParser(description="Run one offline OpenGuard scan for a CI gate.", allow_abbrev=False)
    for argument, default in _DEFAULTS.items():
        env_name = "INPUT_" + argument.upper().replace("-", "_")
        kwargs = {"nargs": "?", "const": "true"} if argument in _FLAGS else {}
        parser.add_argument("--" + argument, default=os.environ.get(env_name, default), **kwargs)
    parser.add_argument("--defer-gate-exit", action="store_true")
    args = parser.parse_args(argv)
    if (any(getattr(args, label.replace("-", "_")) not in {"true", "false"} for label in _FLAGS)
            or args.sbom_format not in {"none", "cyclonedx", "spdx", "both"}
            or not _SARIF_CATEGORY.fullmatch(args.sarif_category)
            or args.strict_baseline_context == "true" and not args.baseline):
        raise ActionError("invalid_action_arguments")
    if args.mode not in {"full", "diff-gate"}:
        raise ActionError("invalid_action_mode")
    if args.mode == "diff-gate":
        if not args.diff_base or not args.diff_head or args.baseline:
            raise ActionError("invalid_diff_arguments")
    elif args.diff_base or args.diff_head or args.pr_comment_path:
        raise ActionError("diff_mode_required")
    return args


def _validate_python(requested):
    require_platform()
    if requested:
        path = Path(requested)
        if (not requested.isprintable() or not path.is_absolute() or ".." in path.parts
                or not path.is_file() or not os.access(path, os.X_OK) or not path.samefile(sys.executable)):
            raise ActionError("invalid_python_executable")
    if not _scan_python_ready():
        raise ActionError("action_requires_locked_python")


def _path(value):
    from app.headless_scan import _absolute_path

    path = Path(value)
    if not value or not value.isprintable() or ".." in path.parts:
        raise ActionError("invalid_action_path")
    absolute = _absolute_path(path)
    if _scan_runtime_path(absolute):
        raise ActionError("invalid_action_path")
    return absolute


def _control_value(value):
    from app.scan_report_safety import contains_credentials

    if (value and not value.isprintable()) or any(token in value for token in "<>=") or contains_credentials(value):
        raise ActionError("invalid_action_control_value")
    return value


def _output_path(value):
    if not value:
        runner_temp = os.environ.get("RUNNER_TEMP", "")
        if not Path(runner_temp).is_absolute():
            raise ActionError("action_output_directory_required")
        value = str(Path(runner_temp) / "openguard-action-artifacts")
    path = _path(value)
    _control_value(str(path))
    if not path.name:
        raise ActionError("invalid_action_path")
    return path


@contextmanager
def _github_file(name, package):
    from app.headless_scan import _is_package_runtime, _open_directory

    value = os.environ.get(name)
    if not value:
        yield None
        return
    path = _path(value)
    if not Path(value).is_absolute() or not path.name:
        raise ActionError("invalid_action_control_file")
    _control_value(str(path))
    with _open_directory(path.parent, protected_package=package) as parent:
        if _is_package_runtime(parent, path.name, package):
            raise ActionError("invalid_action_control_file")
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NONBLOCK | os.O_NOFOLLOW
        fd = os.open(path.name, flags, 0o600, dir_fd=parent)
        with os.fdopen(fd, "wb", buffering=0) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
                raise ActionError("invalid_action_control_file")
            yield stream


def _github_outputs(values):
    expected = {"exit-code", "overall-decision", *_ARTIFACTS}
    if set(values) not in (expected, expected | {"pr-comment-path"}):
        raise ActionError("invalid_action_control_value")
    return "".join(f"{key}={_control_value(values[key])}\n" for key in sorted(values))


def _append_channel(stream, text):
    data = text.encode("utf-8")
    if stream.write(data) != len(data):
        raise OSError("incomplete_action_control_write")


def _summary(document, version, single_root):
    from app.headless_scan_report import _safe_path, _safe_text, _table

    report = document["policy_evaluation"]
    counts = report["counts"]
    totals = [
        ("OpenGuard version", version),
        ("Scan mode", "single-root" if single_root else "monorepo"),
        ("Scan coverage", document["scan"]["status"]),
        ("License compatibility", document["license_compatibility"]["summary"]["overall_status"]),
        ("Policy decision", report["overall_decision"]),
        ("Gate exit code", document["policy"]["exit_code"]),
        *[(decision, counts[decision]) for decision in ("PASS", "REVIEW_REQUIRED", "BLOCKED", "WAIVED")],
    ]
    lines = ["## OpenGuard scan summary", "", *_table(("Field", "Result"), totals)]
    roots = [
        (_safe_text(row["name"], "[redacted]"), _safe_text(row.get("version")), _safe_path(row.get("manifest_path")))
        for row in document["root_packages"]
    ]
    lines.extend(("", "### Root packages", "", *_table(("Package", "Version", "Manifest"), roots)))
    if "baseline_diff" in document:
        delta = document["baseline_diff"]
        stats = [(key, row["new"], row["regressed"], row["resolved"]) for key, row in delta["summary"]["dimensions"].items()]
        lines.extend(("", "### Baseline delta", "", *_table(("Dimension", "New", "Regressed", "Resolved"), stats)))
        if document["context_warnings"]:
            lines.extend(("", "### Baseline context warnings", ""))
            lines.extend(_table(("Changed field",), [(_safe_text(w["field"], "[redacted]"),) for w in document["context_warnings"]]))
    return "\n".join(lines) + "\n"


def _scan(args):
    from app.baseline_diff import compare_baselines, incremental_gate
    from app.baseline_input import MAX_BASELINE_FILE_BYTES, load_baseline_report
    from app.headless_scan import scan_target
    from app.headless_scan_report import build_report, render_report
    from app.headless_scan_sarif import _package_version
    from app.licenses.compatibility import normalize_target_license
    from app.policy.models import MAX_POLICY_FILE_BYTES, MAX_WAIVER_FILE_BYTES, load_policy_document, load_waiver_bundle
    from app.sbom_export import export_sbom

    uses = ("commercial", "distributed", "modified", "network_service")
    try:
        selected = _scan_selection(args.usage, set(uses))
        usage = {key: key in selected for key in uses}
        fail_on = _scan_selection(args.fail_on, {"conflict", "copyleft", "partial", "incompatible", "policy"})
    except ValueError:
        raise ActionError("invalid_action_arguments") from None
    try:
        license_id = normalize_target_license(args.target_license or None)
    except ValueError:
        raise ActionError("invalid_target_license") from None
    target = _path(args.target)
    policy_path, waiver_path, baseline_path = (_path(v) if v else None for v in (args.policy, args.waivers, args.baseline))
    policy_document = _read_scan_document(policy_path, MAX_POLICY_FILE_BYTES, load_policy_document, "invalid_policy")
    waivers = _read_scan_document(waiver_path, MAX_WAIVER_FILE_BYTES, load_waiver_bundle, "invalid_waivers")
    baseline = _read_scan_document(baseline_path, MAX_BASELINE_FILE_BYTES, load_baseline_report, "invalid_baseline")
    single = args.single_root == "true"
    case = scan_target(target, usage=usage, package_root=ROOT, single_root=single)
    report = build_report(case.run, input_kind=case.kind, input_name=case.name, input_sha256=case.sha256,
                          excluded_dirs=case.excluded_dirs, usage=usage, license_files=case.license_files,
                          fail_on=fail_on, skipped_entries=case.skipped_entries, target_license=license_id,
                          organization_policy=policy_document, waivers=waivers, single_root=single)
    if baseline is not None:
        delta = compare_baselines(baseline, report)
        warnings = delta.pop("context_warnings")
        if args.strict_baseline_context == "true" and warnings:
            raise ActionError("baseline_context_mismatch")
        policy = incremental_gate(baseline, report, delta)
        delta["gate"] = {"evaluation_scope": "incremental", "full_triggered": report["policy"]["triggered"],
                         "triggered": policy["triggered"]}
        report.update(baseline_diff=delta, context_warnings=warnings, policy=policy)

    version = _package_version(ROOT)
    artifacts = {
        "report-file": render_report(report, "json"),
        "markdown-file": render_report(report, "markdown"),
        "sarif-file": render_report(report, "sarif", baseline_report=baseline),
    }
    for format in ("cyclonedx", "spdx"):
        if args.sbom_format in {format, "both"}:
            artifacts[format + "-file"] = export_sbom(
                case.run, format, tool_version=version, scan_mode="single-root" if single else "monorepo",
            ).decode("utf-8")
    return report, artifacts, _summary(report, version, single) if args.summary == "true" else None


def _changes(args):
    from app.diff_gate import render_comment, render_diff_gate
    from app.headless_scan_report import render_report
    from app.headless_scan_sarif import _package_version
    from app.sbom_export import export_sbom

    options = argparse.Namespace(
        target=_path(args.target), base=args.diff_base, head=args.diff_head, changed_files=None,
        policy=args.policy, waivers=args.waivers, target_license=args.target_license,
        usage=args.usage, single_root=args.single_root == "true", fail_on=args.fail_on or "blocked",
    )
    change = change_report(options)
    report = change.result
    comment = render_comment(report)
    artifacts = {
        "report-file": render_diff_gate(report, "json"),
        "markdown-file": comment,
        "sarif-file": render_report(change.current, "sarif", baseline_report=change.baseline),
    }
    for fmt in ("cyclonedx", "spdx"):
        if args.sbom_format in {fmt, "both"}:
            artifacts[fmt + "-file"] = export_sbom(
                change.case.run, fmt, tool_version=_package_version(ROOT),
                scan_mode="single-root" if options.single_root else "monorepo",
            ).decode()
    return report, artifacts, comment if args.summary == "true" else None


def _publish(path, artifacts, summary, control, *, comment_path=None):
    from app.headless_scan import _directory_identity, _is_package_runtime, _open_directory

    package = _directory_identity(ROOT.stat())
    with ExitStack() as stack:
        output = stack.enter_context(_github_file("GITHUB_OUTPUT", package))
        notes = stack.enter_context(_github_file("GITHUB_STEP_SUMMARY", package)) if summary is not None else None
        if output and notes and os.path.samestat(os.fstat(output.fileno()), os.fstat(notes.fileno())):
            raise ActionError("invalid_action_control_file")
        channels = [(stream, text, os.fstat(stream.fileno()).st_size)
                    for stream, text in ((notes, summary), (output, control)) if stream is not None]

        with _open_directory(path.parent, protected_package=package) as parent:
            if _is_package_runtime(parent, path.name, package):
                raise ActionError("invalid_action_path")
            try:
                os.mkdir(path.name, mode=0o700, dir_fd=parent)
            except FileExistsError:
                pass
        directory = stack.enter_context(_open_directory(path, protected_package=package))
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ActionError("invalid_action_output_directory")

        names = {_ARTIFACTS[key]: text for key, text in artifacts.items()}
        for name in names:
            try:
                os.stat(name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise ActionError("action_output_exists")

        # Stage all files through the CLI publisher. Publish the complete set
        # using no-clobber links in the pinned destination directory.
        owned = []
        external = []
        written_channels = []
        with tempfile.TemporaryDirectory(prefix=".openguard-action-", dir=path) as temporary:
            stage = Path(temporary)
            for name, text in names.items():
                _scan_output(stage / name, text)
            with _open_directory(stage, protected_package=package) as source:
                try:
                    for name in names:
                        os.link(name, name, src_dir_fd=source, dst_dir_fd=directory, follow_symlinks=False)
                        owned.append(name)
                    if comment_path is not None:
                        _scan_output_bytes(comment_path, artifacts["markdown-file"].encode(), published=external)
                    for stream, text, prior_size in channels:
                        written_channels.append((stream, prior_size))
                        _append_channel(stream, text)
                except (OSError, ValueError):
                    for parent, name, info in external:
                        try:
                            if os.path.samestat(info, os.stat(name, dir_fd=parent, follow_symlinks=False)):
                                os.unlink(name, dir_fd=parent)
                        except FileNotFoundError:
                            pass
                    # The runner supplies separate append files for this step.
                    # Preserve any earlier bytes if publication cannot finish.
                    for stream, prior_size in reversed(written_channels):
                        try:
                            os.ftruncate(stream.fileno(), prior_size)
                        except OSError:
                            pass
                    for name in owned:
                        try:
                            original = os.stat(name, dir_fd=source, follow_symlinks=False)
                            published = os.stat(name, dir_fd=directory, follow_symlinks=False)
                            if os.path.samestat(original, published):
                                os.unlink(name, dir_fd=directory)
                        except FileNotFoundError:
                            continue
                    raise
                finally:
                    for parent, _, _ in external:
                        os.close(parent)


def main(argv=None) -> int:
    try:
        args = _arguments(argv)
        _validate_python(args.python_executable)
        _install_headless_scan_guard(allow_local_git=args.mode == "diff-gate")
        use_package_backend()
        output = _output_path(args.output_dir)
        extra = {}
        comment_path = None
        if args.mode == "diff-gate":
            report, artifacts, summary = _changes(args)
            decision = report["decision"]
            comment_path = _path(args.pr_comment_path) if args.pr_comment_path else output / "openguard-pr-comment.md"
            extra["pr-comment-path"] = str(comment_path)
        else:
            report, artifacts, summary = _scan(args)
            decision = report["policy_evaluation"]["overall_decision"]
        exit_code = report["policy"]["exit_code"]
        control = _github_outputs({
            "exit-code": str(exit_code), "overall-decision": decision, **extra,
            **{key: str(output / name) if key in artifacts else "" for key, name in _ARTIFACTS.items()},
        })
        _publish(output, artifacts, summary, control, comment_path=comment_path)
        return 0 if args.defer_gate_exit else exit_code
    except (OSError, RuntimeError, ValueError, ImportError, RecursionError) as error:
        if isinstance(error, ActionError):
            code = str(error)
        elif type(error).__module__ in {"app.headless_scan", "app.headless_files", "app.sbom_export"}:
            code = getattr(error, "code", "")
        else:
            code = ""
        print("ERROR: " + (code if type(code) is str and _ERROR.fullmatch(code) else "action_execution_failed"), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
