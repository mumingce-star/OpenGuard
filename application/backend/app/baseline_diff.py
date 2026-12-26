"""Compare two scan projections using scoped facts and report-local references."""

from __future__ import annotations

from collections import defaultdict, deque
import re

from app.scanners.monorepo_discovery import MANIFEST_NAMES
from app.scanners.ecosystem_coordinates import report_family

USAGE_FIELDS = ("commercial", "distributed", "modified", "network_service")
_COMPONENT_FILES = {
    "npm": {"package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock"},
    "pypi": {"requirements.txt", "Pipfile", "Pipfile.lock", "uv.lock", "poetry.lock", "pdm.lock"},
    "golang": {"go.mod", "go.sum"},
    "cargo": {"Cargo.lock"},
    "composer": {"composer.lock"},
    "nuget": {"packages.lock.json"},
    "maven": {"gradle.lockfile"},
}
_COMPATIBILITY = {"REVIEW_REQUIRED": 1, "INCOMPATIBLE": 2}
_POLICY = {"WAIVED": 1, "REVIEW_REQUIRED": 2, "BLOCKED": 3}
_COPYLEFT = {"weak": 1, "strong": 2}
_CONFIRMED = {"pending": 1, "candidate": 1, "ambiguous": 1, "incomplete": 1, "confirmed": 2}


def _parent(path):
    return path.rpartition("/")[0] if path else ""


def _name(ecosystem, name):
    if ecosystem == "pypi":
        return re.sub(r"[-_.]+", "-", name.lower())
    return name.lower() if ecosystem in {"npm", "nuget"} else name


def _positions(report):
    roots = {row["id"]: row for row in report["root_packages"]}
    for row in report["components"]:
        root = roots.get(row["id"], {})
        explicit_manifest = row.get("manifest_path") or root.get("manifest_path")
        explicit_dir = row.get("root_dir") or root.get("root_dir") or _parent(explicit_manifest)
        ecosystem = report_family(row)
        manifests = MANIFEST_NAMES.get(ecosystem, frozenset()) | _COMPONENT_FILES.get(ecosystem, set())
        sources = sorted({item["file_path"] for item in row.get("evidence", ()) if item.get("file_path")})
        observed = [path for path in sources
                    if path.rsplit("/", 1)[-1] in manifests
                    or (ecosystem == "pypi" and re.fullmatch(r"requirements[^/]*\.txt", path.rsplit("/", 1)[-1]))]
        # An SBOM can live below a project root. Only claim a subroot it
        # actually belongs to, using a manifest or a declared root prefix.
        dirs = sorted({_parent(path) for path in observed})
        if not dirs:
            known = {value["root_dir"] for value in roots.values()
                     if value.get("root_dir") and report_family(value) == ecosystem}
            dirs = sorted({max(matches, key=len) for path in sources
                           if (matches := [directory for directory in known if path.startswith(directory + "/")])})
        scope = (explicit_dir,) if explicit_dir else tuple(dirs) or ("",)
        directory = scope[0] if len(scope) == 1 else ""
        manifest = explicit_manifest or next(
            (path for path in observed if _parent(path) == directory
             and path.rsplit("/", 1)[-1] in MANIFEST_NAMES.get(ecosystem, {"go.mod"})),
            None,
        )
        identity = scope, row["component_type"], ecosystem, _name(ecosystem, row["name"])
        yield identity, {
            "resource_id": row["id"], "component_type": row["component_type"], "ecosystem": row["ecosystem"],
            "name": row["name"], "version": row.get("version"), "declared_license": row.get("declared_license"),
            "root_dir": directory or None, "manifest_path": manifest if directory else None,
            "evidence_ids": sorted({entry["evidence_id"] for entry in row.get("evidence", ())}),
        }


def _match(before, after, signature):
    """Pair exact values first, then return the unmatched occurrences."""
    choices = defaultdict(deque)
    for index, row in enumerate(after):
        choices[signature(row)].append(index)
    pairs, old, used = [], [], set()
    for row in before:
        candidates = choices[signature(row)]
        if candidates:
            index = candidates.popleft()
            pairs.append((row, after[index]))
            used.add(index)
        else:
            old.append(row)
    return pairs, old, [row for index, row in enumerate(after) if index not in used]


def _associate(left, right):
    sources, targets = defaultdict(list), defaultdict(list)
    for groups, report in ((sources, left), (targets, right)):
        for key, row in _positions(report):
            groups[key].append(row)
    result = {key: [] for key in ("added", "removed", "changed", "unchanged")}
    left_index, right_index = {}, {}

    def signature(row):
        return row["version"] or "", row["declared_license"] or ""

    for key in sorted(sources.keys() | targets.keys()):
        before, after = sorted(sources[key], key=signature), sorted(targets[key], key=signature)
        pairs, old, new = _match(before, after, signature)
        # A multiply scoped legacy observation cannot support a version-change
        # claim. Exact matches still retain its set of candidate scopes.
        overlap = min(len(old), len(new)) if len(key[0]) == 1 else 0
        pairs.extend(zip(old[:overlap], new[:overlap]))
        pairs.extend((item, None) for item in old[overlap:])
        pairs.extend((None, item) for item in new[overlap:])
        for index, (a, b) in enumerate(pairs):
            if a:
                left_index[a["resource_id"]] = (key, index), a
            if b:
                right_index[b["resource_id"]] = (key, index), b
            fields = [field for field in ("version", "declared_license") if a and b and a[field] != b[field]]
            category = "added" if a is None else "removed" if b is None else "changed" if fields else "unchanged"
            result[category].append({"before": a, "after": b, "changed_fields": fields})
    return result, left_index, right_index


def _component_key(index, row, field="resource_id"):
    if binding := index.get(row.get(field)):
        return binding[0]
    # Unattributed rows are grouped by stable visible facts, never by an ID.
    return ("unscoped", row.get("ecosystem", ""), _name(row.get("ecosystem"), row.get("name", "")))


def _finding(index, row, status, *, rule=None, resource_field="resource_id", evidence_ids=(), **metadata):
    binding = index.get(row.get(resource_field))
    resource = binding[1] if binding else {}
    result = {key: resource[key] for key in ("resource_id", "name", "root_dir", "manifest_path", "version", "ecosystem", "declared_license")
              if resource.get(key) is not None}
    for key in ("name", "version", "ecosystem", "file_path", "source", "license_id", "code", "stage", "declared_license"):
        if row.get(key) is not None:
            result[key] = row[key]
    result.update({key: value for key, value in metadata.items() if value is not None})
    result["status"] = status
    if rule is not None:
        result["rule_id"] = rule
    if names := sorted(set(evidence_ids or row.get("evidence_ids", ()) or resource.get("evidence_ids", ()))):
        result["evidence_ids"] = names
    if waiver := row.get("waiver"):
        result.update(waiver_id=waiver["waiver_id"], expires_at=waiver["expires_at"])
    return result


def _dimensions(report, components):
    compat, policy = report["license_compatibility"], report["policy_evaluation"]
    result = {k: [] for k in ("conflicts", "copyleft_findings", "root_license_checks", "target_assessments",
                             "pairwise_conflicts", "component_decisions", "pairwise_decisions",
                             "non_waivable_blocks", "diagnostics")}
    for row in report["conflicts"]:
        sides = [side for key in ("declaration", "lock") if (side := row.get(key))]
        evidence = [e for side in sides for e in side.get("evidence", ())]
        scopes = tuple(sorted({_parent(e["file_path"]) for e in evidence if e.get("file_path")}))
        key = row["ecosystem"], _name(row["ecosystem"], row["name"]), scopes
        paths = sorted(e["file_path"] for e in evidence if e.get("file_path"))
        ref = {"resource_id": sides[0]["resource_id"]} if sides else {}
        result["conflicts"].append((key, _finding(
            components, row | ref, row["status"], evidence_ids=[e["evidence_id"] for e in evidence],
            root_dir=scopes[0] if len(scopes) == 1 else None, file_path=paths[0] if paths else None,
            declaration_version=(row.get("declaration") or {}).get("version"),
            lock_version=(row.get("lock") or {}).get("version"),
        )))
    for row in report["copyleft_findings"]:
        key = row["source"], _component_key(components, row), row.get("file_path", "")
        result["copyleft_findings"].append((key, _finding(components, row, row["severity"])))
    for row in report["root_license_checks"]:
        key = row["file_path"], _component_key(components, row, "root_package_id")
        status = "spdx_text_conflict" if row["spdx_text_conflict"] else "no_conflict_observed"
        result["root_license_checks"].append((key, _finding(
            components, row, status, resource_field="root_package_id", license_id=row.get("text_license"),
            declared_license=row.get("declared_license"),
        )))
    for row in compat["target_assessments"]:
        key = _component_key(components, row)
        result["target_assessments"].append((key, _finding(components, row, row["status"], rule=row["rule_id"])))
    for row in policy["component_decisions"]:
        rule = row["policy_rule_id"]
        result["component_decisions"].append(((_component_key(components, row), rule),
                                              _finding(components, row, row["decision"], rule=rule)))
    for group, rows, field in (("pairwise_conflicts", compat["pairwise_conflicts"], "status"),
                               ("pairwise_decisions", policy["pairwise_decisions"], "decision")):
        for row in rows:
            licenses = sorted((row["license_a"], row["license_b"]))
            evidence = [eid for comp in row["components_a"] + row["components_b"] for eid in comp["evidence_ids"]]
            key = (*licenses, row["rule_id"])
            result[group].append((key, _finding(components, row, row[field], rule=row["rule_id"],
                                                evidence_ids=evidence, licenses=licenses)))
    for row in policy["non_waivable_blocks"]:
        key = (row["code"], _component_key(components, row), row.get("file_path") or "",
               row.get("license_id") or "", row["rationale"] if not row.get("resource_id") and not row.get("file_path") else "")
        result["non_waivable_blocks"].append((key, _finding(components, row, "BLOCKED")))
    diagnosed = {}
    for row in report["diagnostics"]:
        key = row["code"], row["stage"]
        if key in diagnosed:
            evidence_ids = sorted(set(diagnosed[key].get("evidence_ids", ())) | set(row.get("evidence_ids", ())))
            if evidence_ids:
                diagnosed[key]["evidence_ids"] = evidence_ids
        else:
            diagnosed[key] = _finding(components, row, "observed")
    result["diagnostics"] = list(diagnosed.items())
    return result


def _finding_delta(before, after, ranks, *, copyleft=False):
    groups = defaultdict(lambda: ([], []))
    for index, side in enumerate((before, after)):
        for key, row in side:
            groups[key][index].append(row)
    result = {state: [] for state in ("new", "regressed", "unchanged", "resolved")}

    def signature(row):
        return row.get("license_id", "") if copyleft else row["status"]

    for left, right in groups.values():
        pairs, dropped, added = _match(sorted(left, key=signature), sorted(right, key=signature), signature)
        if copyleft:
            # Different license IDs are only paired for a severity change on
            # the same scoped resource and observation source.
            for low, high in (("weak", "strong"), ("strong", "weak")):
                a = [row for row in dropped if row["status"] == low]
                b = [row for row in added if row["status"] == high]
                for x, y in zip(a, b):
                    pairs.append((x, y))
                    dropped.remove(x)
                    added.remove(y)
        else:
            overlap = min(len(dropped), len(added))
            pairs.extend(zip(dropped[:overlap], added[:overlap]))
            dropped, added = dropped[overlap:], added[overlap:]
        pairs.extend((row, None) for row in dropped)
        pairs.extend((None, row) for row in added)
        for a, b in pairs:
            before_rank = ranks.get(a["status"], 0) if a else 0
            after_rank = ranks.get(b["status"], 0) if b else 0
            if not (before_rank or after_rank):
                continue
            state = ("new" if a is None else "resolved" if b is None else "regressed"
                     if after_rank > before_rank else "resolved" if after_rank < before_rank else "unchanged")
            result[state].append({"before": a, "after": b})
    return result


def _waivers(evaluation):
    result = {item["waiver_id"]: {"waiver_id": item["waiver_id"], "status": "ignored",
                                  "reason_code": item["reason_code"]}
              for item in evaluation["ignored_waivers"]}
    for row in evaluation["component_decisions"]:
        if waiver := row.get("waiver"):
            identifier = waiver["waiver_id"]
            result[identifier] = {"waiver_id": identifier, "status": "applied", "expires_at": waiver["expires_at"]}
    return result


def _waiver_delta(base, target):
    prior, current = map(_waivers, (base, target))
    result = {state: [] for state in ("activated", "invalidated", "removed")}
    for identifier in sorted(prior.keys() | current.keys()):
        a, b = prior.get(identifier), current.get(identifier)
        if a != b:
            state = "removed" if b is None else "activated" if b["status"] == "applied" else "invalidated"
            result[state].append({"before": a, "after": b})
    return result


def _context(report):
    policy = report["policy_evaluation"]
    return {
        "scan.usage": {k: report["scan"]["usage"].get(k, False) for k in USAGE_FIELDS},
        "license_compatibility.target.license": report["license_compatibility"]["target"]["license"],
        "policy_evaluation.mode": policy["mode"],
        "policy_evaluation.policy_ref.policy_sha256": (policy.get("policy_ref") or {}).get("policy_sha256"),
        # A v2.10 default scan with no discovered subroot omits this field.
        "input.scan_mode": report["input"].get("scan_mode", "monorepo"),
    }


def _escalations(delta):
    return [change["after"] for kind in ("new", "regressed") for change in delta[kind]]


def compare_baselines(base: dict, target: dict) -> dict:
    """Return evidence-backed deltas without looking up time, storage or the network."""
    components, b_index, t_index = _associate(base, target)
    b_dims, t_dims = _dimensions(base, b_index), _dimensions(target, t_index)
    ranks = {
        "conflicts": _CONFIRMED, "copyleft_findings": _COPYLEFT, "root_license_checks": {"spdx_text_conflict": 1},
        "target_assessments": _COMPATIBILITY, "pairwise_conflicts": _COMPATIBILITY,
        "component_decisions": _POLICY, "pairwise_decisions": _POLICY, "non_waivable_blocks": _POLICY,
        "diagnostics": {"observed": 1},
    }
    sections = {k: _finding_delta(b_dims[k], t_dims[k], order, copyleft=k == "copyleft_findings")
                for k, order in ranks.items()}
    policy = {k: sections[k] for k in ("component_decisions", "pairwise_decisions", "non_waivable_blocks")}
    policy["waiver_changes"] = _waiver_delta(base["policy_evaluation"], target["policy_evaluation"])
    compat = {k: sections[k] for k in ("target_assessments", "pairwise_conflicts")}
    b_context, t_context = _context(base), _context(target)
    warnings = [
        {"field": key, "baseline": value, "current": t_context[key], "message": "Comparison context changed."}
        for key, value in b_context.items() if value != t_context[key]
    ]
    base_complete, target_complete = (r["scan"]["status"] == "completed" for r in (base, target))
    counts = {name: {state: len(changes) for state, changes in delta.items()} for name, delta in sections.items()}
    governance_rows = [row for delta in policy.values() if "new" in delta for row in _escalations(delta)]
    return {
        "coverage": {"base_complete": base_complete, "target_complete": target_complete,
                     "status_regression": base_complete and not target_complete},
        "context_warnings": warnings,
        "summary": {
            "new_blocked": sum(row["status"] == "BLOCKED" for row in governance_rows),
            "new_incompatible": sum(row["status"] == "INCOMPATIBLE" for delta in compat.values() for row in _escalations(delta)),
            "new_copyleft": len(_escalations(sections["copyleft_findings"])),
            "waiver_regressions": sum(change["before"]["status"] == "WAIVED" and change["after"]["status"] == "BLOCKED"
                                     for change in policy["component_decisions"]["regressed"]),
            "resolved": sum(item["resolved"] for item in counts.values()),
            "components": {key: len(rows) for key, rows in components.items()},
            "dimensions": counts,
        },
        "components": components,
        "license_compatibility": compat,
        "policy_evaluation": policy,
        **{k: sections[k] for k in ("copyleft_findings", "conflicts", "root_license_checks", "diagnostics")},
    }


def attach_baseline_diff(current: dict, baseline: dict) -> dict:
    """Attach the comparison and context to a copy of the current report."""
    delta = compare_baselines(baseline, current)
    warnings = delta.pop("context_warnings")
    return {**current, "baseline_diff": delta, "context_warnings": warnings}


def incremental_gate(base, target, delta):
    counts = delta["summary"]
    compat_before, compat_after = (r["license_compatibility"]["summary"]["incompatible_count"] for r in (base, target))
    previous_ai = {row["resource_id"] for row in (base["policy_evaluation"].get("ai_asset_decisions") or ()) if row["decision"] == "BLOCKED"}
    blocked_ai = {row["resource_id"] for row in (target["policy_evaluation"].get("ai_asset_decisions") or ()) if row["decision"] == "BLOCKED"}
    previous_sh = {row["locator"] for row in (base["policy_evaluation"].get("source_header_decisions") or ()) if row["decision"] == "BLOCKED"}
    blocked_sh = {row["locator"] for row in (target["policy_evaluation"].get("source_header_decisions") or ()) if row["decision"] == "BLOCKED"}
    previous_cnt = {row["image_id"] for row in (base["policy_evaluation"].get("container_decisions") or ()) if row["decision"] == "BLOCKED"}
    blocked_cnt = {row["image_id"] for row in (target["policy_evaluation"].get("container_decisions") or ()) if row["decision"] == "BLOCKED"}
    def ai_conflicts(document):
        return {row["asset_id"] for row in (document.get("ai_compliance") or {}).get("findings", ())
                if row["code"] == "AI_LICENSE_CONFLICT"}
    def sh_conflicts(document):
        return {row["locator"] for row in (document.get("source_headers") or {}).get("findings", ())
                if row["code"] == "SOURCE_HEADER_CONFLICT"}
    def sh_incompat(document):
        return {row["locator"] for row in (document.get("source_headers") or {}).get("findings", ())
                if row["code"] == "SOURCE_HEADER_ROOT_CONFLICT" and row.get("compatibility_status") == "INCOMPATIBLE"}
    matches = {
        "policy": (
            counts["new_blocked"] > 0
            or bool(blocked_ai - previous_ai)
            or bool(blocked_sh - previous_sh)
            or bool(blocked_cnt - previous_cnt)
        ),
        "incompatible": (
            counts["new_incompatible"] > 0
            or compat_after > compat_before
            or bool(sh_incompat(target) - sh_incompat(base))
        ),
        "copyleft": counts["new_copyleft"] > 0,
        "conflict": (
            any(row["status"] == "confirmed" for row in _escalations(delta["conflicts"]))
            or bool(ai_conflicts(target) - ai_conflicts(base))
            or bool(sh_conflicts(target) - sh_conflicts(base))
        ),
        "partial": delta["coverage"]["status_regression"] or bool(delta["diagnostics"]["new"]),
    }
    full = target["policy"]
    triggered = [key for key in full["fail_on"] if matches[key]]
    return {**full, "triggered": triggered, "exit_code": int(bool(triggered))}
