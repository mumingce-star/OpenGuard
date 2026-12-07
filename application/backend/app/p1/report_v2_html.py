"""Chinese presentation of already-bound Report V2 content.

No source reads, AI calls, new compliance conclusions, or changes to the input.
Grouping reuses the assessment presentation policy. The complete input document
is retained, escaped, in a closed appendix. Escaping is not secret redaction.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator
import html
from itertools import chain
import json

from app.assessment.review_groups import review_view
from app.reporting.render import REPORT_DISCLAIMER

from .models import REPORT_DEPENDENCY_EVIDENCE_SCHEMA, REPORT_GOVERNANCE_SNAPSHOT_SCHEMA
from .report_v2_store import MAX_REPORT_ARTIFACT_BYTES

HTML_RENDERER_VERSION = "report-v2-html/1.2"


class ReportHTMLCapacityError(ValueError):
    """The escaped HTML attachment exceeds its stored byte limit."""

DIMENSIONS = {
    "commercial": "商业使用",
    "modification": "修改与二次开发",
    "closed_distribution": "闭源发布／交付",
    "redistribution": "公开发布与再分发",
    "network_service": "对外在线服务部署",
    "ai_assets": "模型、数据、素材及 API 的独立条件",
}
CONCLUSIONS = {
    "conditional": "可按条件使用",
    "restricted": "当前用途存在限制",
    "unknown": "证据不足，暂无法判断",
    "not_applicable": "不适用",
}
USAGES = {
    "personal": "个人学习", "internal": "企业内部使用",
    "open_source": "修改后开源发布", "closed_source": "闭源产品交付",
    "service": "对外提供服务", "unknown": "用途未确定",
}
SCAN_STATES = {
    "completed": "扫描完成", "partial": "部分扫描完成",
    "failed": "扫描失败", "cancelled": "已取消",
    "queued": "等待扫描", "running": "正在扫描",
}
AI_STATES = {
    "succeeded": "已保存 AI 说明", "fallback": "AI 回退，保留原有记录",
    "failed": "AI 说明失败", "not_requested": "未请求 AI 说明",
}
TASK_STATES = {
    "todo": "待处理", "in_progress": "处理中",
    "done": "已完成", "dismissed": "已驳回",
}

STYLE = """
:root{color-scheme:light;font-family:system-ui,-apple-system,'PingFang SC',sans-serif;
color:#23313d;background:#f5f7f8;line-height:1.7}
*{box-sizing:border-box}body{max-width:1100px;margin:0 auto;padding:32px 20px}
h1{font-size:30px;line-height:1.3;margin:8px 0 16px}h2{font-size:21px;margin:0 0 12px}
h3{font-size:16px;margin:0 0 12px}p{margin:8px 0;overflow-wrap:anywhere}
header,.panel{background:#fff;border:1px solid #dfe6e9;border-radius:12px;
padding:24px;margin-bottom:20px}header{border-top:5px solid #678f95}
.eyebrow,.muted{color:#526674}.eyebrow{font-size:13px;letter-spacing:.1em}
.grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
.card{border:1px solid #e1e7eb;border-radius:8px;padding:16px;min-width:0}
.badge{display:inline-block;background:#edf2f5;border-radius:6px;padding:3px 9px;
font-size:14px;font-weight:600}.conditional{background:#edf4ee;color:#3c6147}
.restricted{background:#f9eeee;color:#843c3c}.unknown{background:#f9f3e7;color:#74572a}
.not_applicable{background:#f0f2f4;color:#52606b}
.notice{border-left:3px solid #ad9363;background:#faf7f0;padding:12px 16px}
summary{cursor:pointer;overflow-wrap:anywhere}summary:focus-visible{outline:2px solid #527c83}
details{margin:10px 0;border:1px solid #e1e7eb;border-radius:6px;padding:10px 12px}
details[open]>summary{margin-bottom:10px}pre{white-space:pre-wrap;overflow-wrap:anywhere;
background:#f5f7f8;padding:12px;font:12px/1.6 ui-monospace,monospace}
ol,ul{padding-left:24px;margin:8px 0}li{margin:7px 0;overflow-wrap:anywhere}
.stat{font-size:24px;font-weight:650}.label{font-size:13px;color:#526674}
.task-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}
footer{font-size:13px;color:#526674;padding:4px 8px 24px}
@media(max-width:720px){body{padding:16px 12px}.grid{grid-template-columns:1fr}
header,.panel{padding:18px}.task-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media print{body{background:white;max-width:none;padding:0}.panel,header{border-radius:0}
.card{break-inside:avoid}details{break-inside:auto}}
"""


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _unique(values: list[str]) -> list[str]:
    # Exact, stable deduplication for presentation only; no fuzzy/AI merging.
    return list(dict.fromkeys(values))


def _items(values: list[str]) -> str:
    return "<ul>" + "".join(f"<li>{_esc(value)}</li>" for value in values) + "</ul>"


def _one_content(document: dict, authority: str) -> dict:
    matches = [section["content"] for section in document["sections"]
               if section["authority"] == authority]
    if len(matches) != 1 or not isinstance(matches[0], dict):
        raise ValueError("report_html_section_invalid")
    return matches[0]


def _dimension_cards(assessment: dict, view: dict) -> str:
    grouping = {row["id"]: row for row in view["dimensions"]}
    cards = []
    for dimension in assessment["dimensions"]:
        status = dimension["status"]
        if status not in CONCLUSIONS:
            raise ValueError("report_html_conclusion_invalid")
        title = DIMENSIONS.get(dimension["id"], dimension["title"])
        original = dimension["conclusion"]
        parts = [f'<article class="card"><h3>{_esc(title)}</h3>',
                 f'<span class="badge {status}">{_esc(CONCLUSIONS[status])}</span>']
        if original and original != CONCLUSIONS[status]:
            parts.append(f"<p>{_esc(original)}</p>")
        groups = grouping[dimension["id"]]
        if groups["raw_count"]:
            parts.append(f'<p class="muted">{groups["group_count"]} 类待核验原因，'
                         f'对应 {groups["raw_count"]} 条原始记录；不是违规数量。</p>')
        conditions = _unique(dimension["conditions"])
        restrictions = _unique(dimension["restrictions"])
        if conditions or restrictions:
            parts.append('<details><summary>查看该用途的条件与限制</summary>')
            for label, values in (("需要满足的条件", conditions), ("当前限制", restrictions)):
                if values:
                    parts.append(f"<h3>{label}</h3>{_items(values)}")
            parts.append("</details>")
        parts.append("</article>")
        cards.append("".join(parts))
    if not cards:
        return '<p class="notice">当前快照没有评估维度记录；不据此判断可以使用。</p>'
    return '<div class="grid">' + "".join(cards) + "</div>"


def _review_groups(assessment: dict, view: dict) -> str:
    titles = {row["id"]: DIMENSIONS.get(row["id"], row["title"])
              for row in assessment["dimensions"]}
    parts = ['<p class="muted">相同核验清单在多个用途间只展示一次。'
             '各组可能涉及相同资源，数量不能直接相加；分类不改变正式结论。</p>']
    for group in view["groups"]:
        count = len(group["resource_ids"])
        scope = f"关联 {count} 条资源记录" if count else "未定位到具体资源记录"
        parts.append(f'<details class="review-group"><summary>{_esc(group["title"])}'
                     f' · {group["raw_count"]} 条原始记录 · {scope}</summary>')
        parts.append(f'<p>{_esc(group["note"])}</p><p class="muted">适用维度：'
                     f'{_esc("、".join(titles[key] for key in group["dimension_ids"]))}</p>')
        parts.append(_items([item["text"] for item in group["items"]]))
        parts.append("</details>")
    if not view["groups"]:
        parts.append("<p>当前评估未列出待核验原因，请按用途核对适用许可和授权依据。</p>")
    return "".join(parts)


def _actions(assessment: dict) -> str:
    # Keep exact next_steps, including package names and licensing terminology.
    sources: dict[str, set[str]] = {}
    for row in assessment["resource_evaluations"]:
        for text in row["next_steps"]:
            sources.setdefault(text, set()).add(row["resource_id"])
    if not sources:
        return "<p>当前评估未记录核验步骤，请先核对相关资源的证据。</p>"
    rows = [f'<li>{_esc(text)}<span class="muted">（关联 {len(resources)} 条资源记录）</span></li>'
            for text, resources in sources.items()]
    body = "<ol>" + "".join(rows[:6]) + "</ol>"
    if len(rows) > 6:
        body += (f"<details><summary>展开其余 {len(rows) - 6} 项核验步骤</summary>"
                 '<ol start="7">' + "".join(rows[6:]) + "</ol></details>")
    return '<p class="muted">沿用原评估顺序；相同文本合并展示，不重新生成建议。</p>' + body


def _workflow(workflow: dict) -> str:
    tasks = workflow["tasks"]
    if not tasks:
        return "<p>本报告暂未记录关联整改任务。如需跟进，请在「整改任务」中按核验结果补充。</p>"
    counts = Counter(task["status"] for task in tasks)
    if set(counts) - set(TASK_STATES):
        raise ValueError("report_html_task_status_invalid")
    cards = "".join(f'<div class="card"><div class="stat">{counts[status]}</div>'
                    f'<div class="label">{label}</div></div>'
                    for status, label in TASK_STATES.items())
    rows = "".join(f'<li>{_esc(task["title"])} — {TASK_STATES[task["status"]]}'
                   f'，版本 {task["version"]}<p>处理说明：{_esc(task["note"] or "未填写")}</p></li>'
                   for task in tasks)
    return (f'<p>以下仅统计本报告包含的 {len(tasks)} 项固定版本任务，不是当前全项目任务总数。</p>'
            f'<div class="task-grid">{cards}</div>'
            '<details><summary>展开本报告的任务明细</summary><ol>' + rows + '</ol></details>')


def _graph_summary(document: dict) -> str:
    graphs = [section["content"] for section in document["sections"]
              if section["authority"] == "observation"
              and isinstance(section.get("content"), dict)
              and "nodes" in section["content"] and "edges" in section["content"]]
    if not graphs:
        return ""
    if len(graphs) != 1 or graphs[0].get("formal") is not False:
        raise ValueError("report_html_graph_invalid")
    graph = graphs[0]
    coverage = graph["coverage"]
    parts = ['<section class="panel"><h2>本报告的资源关系</h2>',
             f'<p>固定资源图包含 {len(graph["nodes"])} 个节点、{len(graph["edges"])} 条事实关系。</p>',
             '<p class="muted">资源图汇总已记录的关系。请按资源核对授权依据。',
             '节点、边及证据指针保留在本报告的完整固定快照中。</p>']
    if graph["scan_ref"]["status"] != "completed" or coverage["scan_gaps"]:
        parts.append('<p class="notice">已展示图中记录的全部关系。扫描范围请查阅完整依据。</p>')
    parts.append('</section>')
    return "".join(parts)


def _notice_summary(document: dict) -> str:
    drafts = [row['content'] for row in document['sections']
              if row['authority'] == 'observation' and 'draft_id' in row['content']]
    if not drafts:
        return ''
    parts = ['<section class="panel"><h2>NOTICE 草稿／待人工核验</h2>',
             '<p class="notice">摘录用于定位条款，草稿用于整理 Notice。请对照完整原文和交付记录核对义务履行情况。</p>']
    for draft in drafts:
        parts.append(f'<h3>固定草稿 {_esc(draft["draft_id"])}</h3>'
                     f'<p>内容 Hash：{_esc(draft["content_hash"])}</p>')
        for entry in draft['entries']:
            text = entry['text'] if entry['text'] is not None else '材料缺失：未保存原文，不补写法律文本。'
            parts.append(f'<details open><summary>{_esc(entry["entry_id"])}</summary><pre>{_esc(text)}</pre>'
                         '<p>缺失材料（missing）：</p>' + _items(entry['missing']) + '</details>')
        parts.append('<p>覆盖缺口（coverage_gaps）：</p>' + _items(draft['coverage_gaps']))
    parts.append('<p>完整草稿保留在下方固定快照附录中。</p></section>')
    return ''.join(parts)


DEPENDENCY_SOURCES = {"manifest": "Manifest", "lock": "Lock", "sbom": "SBOM", "unknown": "未知"}


def _dependency_fields(fields: Iterable[tuple[str, object]]) -> str:
    return "<dl>" + "".join(
        f"<dt>{_esc(label)}</dt><dd><code>{_esc(value if value is not None else '未记录')}</code></dd>"
        for label, value in fields
    ) + "</dl>"


def _dependency_refs(refs: list[dict]) -> Iterator[str]:
    if not refs:
        yield "<p>本处未记录可展示的证据。</p>"
        return
    yield "<ul>"
    for ref in refs:
        producer = ref["producer"]
        yield "<li>" + _dependency_fields((
            ("Evidence ID", ref["evidence_id"]),
            ("来源", DEPENDENCY_SOURCES[ref["source"]]),
            ("原始文件", ref["file_path"]),
            ("原始 SHA-256", ref["source_sha256"]),
            ("Producer", f'{producer["name"]} {producer["version"]} ({producer["type"]})'),
            ("原始核验状态", ref["verification_status"]),
        )) + "</li>"
    yield "</ul>"


def _dependency_conflict(conflict: dict) -> Iterator[str]:
    yield f'<details class="notice"><summary>版本冲突 · {_esc(conflict["status"])}</summary>'
    if conflict["gaps"]:
        yield "<p>缺口</p>" + _items(conflict["gaps"])
    for key, label in (("declaration", "声明侧"), ("lock", "锁文件侧")):
        yield f"<h3>{label}</h3>"
        side = conflict[key]
        if side is None:
            yield "<p>此侧缺少可定位的证据。</p>"
        else:
            yield _dependency_fields((("版本", side["version"]), ("资源 ID", side["resource_id"])))
            availability = "不完整" if side["incomplete"] else "已列出记录"
            yield f'<p>{availability} · 证据 {side["evidence_returned"]}/{side["evidence_total"]}</p>'
            yield from _dependency_refs(side["evidence"])
    yield "</details>"


def _dependency_evidence_parts(document: dict) -> Iterator[str]:
    sections = [
        section["content"] for section in document["sections"]
        if section["authority"] == "observation" and section["schema_version"] == REPORT_DEPENDENCY_EVIDENCE_SCHEMA
    ]
    if len(sections) != 1:
        raise ValueError("report_html_dependency_evidence_invalid")
    section = sections[0]
    yield '<section class="panel" id="report-dependency-evidence"><h2>依赖证据</h2>'
    yield f'<p>同一扫描的 {section["total"]} 条依赖资源 · 扫描覆盖范围未知</p>'
    if section["incomplete"]:
        yield '<p class="notice">此处证据不完整。原有缺口及各项返回数量均保留。</p>'
    if not section["items"]:
        yield "<p>本次扫描未记录可归档的依赖资源。</p>"
    for item in section["items"]:
        sources = " / ".join(DEPENDENCY_SOURCES[source] for source in item["sources"])
        version = item["version"] if item["version"] is not None else "版本未记录"
        yield (
            f'<details><summary>{_esc(item["name"])} · {_esc(version)} · {_esc(sources)} · '
            f'{_esc(item["role_state"])}</summary>'
        )
        yield _dependency_fields((("资源 ID", item["resource_id"]), ("生态", item["ecosystem"])))
        if item["gaps"]:
            yield "<p>证据缺口</p>" + _items(item["gaps"])
        yield f'<p>证据 {item["evidence_returned"]}/{item["evidence_total"]}</p>'
        yield from _dependency_refs(item["evidence"])
        if item["conflicts_total"]:
            yield f'<p>版本冲突 {item["conflicts_returned"]}/{item["conflicts_total"]}</p>'
        for conflict in item["conflicts"]:
            yield from _dependency_conflict(conflict)
        yield "</details>"
    yield "</section>"


def _governance_parts(document: dict) -> Iterator[str]:
    records = [s["content"] for s in document["sections"]
               if s["authority"] == "observation" and s["schema_version"] == REPORT_GOVERNANCE_SNAPSHOT_SCHEMA]
    if len(records) != 1:
        raise ValueError("report_html_governance_invalid")
    observation = records[0]
    compatibility = observation["license_compatibility"]
    evaluation = observation["policy_evaluation"]
    provenance = observation["governance_provenance"]
    yield '<section class="panel" id="report-governance-audit"><h2>项目级许可证兼容矩阵与组织策略审计（归档时点快照）</h2>'
    yield f'<p>{_esc(provenance["immutability_note"])}</p>'
    yield _dependency_fields((
        ("归档时间（UTC）", observation["captured_at"]), ("目标许可证", compatibility["target"]["license"]),
        ("目标来源", compatibility["target"]["source"]), ("策略来源", provenance["policy_source"]),
        ("策略名称", provenance["policy_title"]), ("策略版本 ID", provenance["policy_version_id"]),
        ("策略 SHA-256", provenance["policy_sha256"]), ("总体治理结论", evaluation["overall_decision"]),
    ))
    labels = (("商业使用", "commercial"), ("对外分发", "distributed"), ("已修改", "modified"),
              ("网络服务", "network_service"))
    declared_usage = _one_content(document, "formal_assessment").get("usage") or {}
    def usage_label(key: str) -> str:
        declared = declared_usage.get(key)
        calculated = observation["usage"][key]
        assumed = "是" if calculated else "否"
        if declared is None:
            return "未声明（按默认否试算）" if not calculated else "未声明（本次按是试算）"
        if declared != calculated:
            return f"声明为{'是' if declared else '否'}（本次按{assumed}试算）"
        return assumed

    yield _dependency_fields((label, usage_label(key)) for label, key in labels)
    yield "<h3>原始兼容状态统计</h3>"
    yield _dependency_fields((name, compatibility["summary"][name.lower()+"_count"])
                             for name in ("COMPATIBLE", "CONDITIONAL", "REVIEW_REQUIRED", "INCOMPATIBLE", "UNKNOWN"))
    matrix = compatibility["matrix"]
    if matrix["licenses"]:
        yield "<details><summary>查看许可证兼容矩阵</summary><table><thead><tr><th>许可证</th>"
        for license_id in matrix["licenses"]:
            yield f"<th>{_esc(license_id)}</th>"
        yield "</tr></thead><tbody>"
        width = len(matrix["licenses"])
        for index, license_id in enumerate(matrix["licenses"]):
            yield f"<tr><th>{_esc(license_id)}</th>"
            for cell in matrix["cells"][index * width:(index + 1) * width]:
                yield f'<td title="{_esc(cell["rule_id"])}">{_esc(cell["status"])}</td>'
            yield "</tr>"
        yield "</tbody></table></details>"
    yield "<h3>两两许可证冲突</h3>"
    if not compatibility["pairwise_conflicts"]:
        yield "<p>未记录两两冲突。</p>"
    for pair in compatibility["pairwise_conflicts"]:
        yield f'<details><summary>{_esc(pair["license_a"])} / {_esc(pair["license_b"])} · {_esc(pair["status"])}</summary>'
        yield _dependency_fields((("规则", pair["rule_id"]), ("原因", pair["rationale"])))
        for side in ("components_a", "components_b"):
            for component in pair[side]:
                yield _dependency_fields((("关联组件", component["name"]), ("版本", component["version"]),
                                          ("资源 ID", component["resource_id"]), ("Evidence ID", "、".join(component["evidence_ids"]))))
        yield "</details>"
    yield "<h3>根目录许可证核验</h3>"
    if not observation["root_license_checks"]:
        yield "<dl><dt>根许可证原件</dt><dd>此归档未记录已核验的根许可证原件</dd></dl>"
    for check in observation["root_license_checks"]:
        yield _dependency_fields((("原始文件", check["file_path"]), ("文件 SHA-256", check["sha256"]),
                                  ("声明许可证", check["declared_license"]), ("识别原文", check["text_license"]),
                                  ("一致性", "SPDX_TEXT_CONFLICT" if check["spdx_text_conflict"] else "未发现正文冲突")))
    yield "<h3>策略治理判定</h3>"
    yield _dependency_fields(evaluation["counts"].items())
    for block in evaluation["non_waivable_blocks"]:
        yield _dependency_fields((("不可豁免阻断", block["code"]), ("文件", block["file_path"]), ("原因", block["rationale"])))
    for row in evaluation["component_decisions"]:
        yield f'<details><summary>{_esc(row["name"])} · {_esc(row["decision"])}</summary>'
        yield _dependency_fields((("版本", row["version"]), ("声明许可证", row["declared_license"]), ("资源 ID", row["resource_id"]),
                                  ("原始结论", row["baseline_status"]), ("原始规则", row["baseline_rule_id"]),
                                  ("策略规则", row["policy_rule_id"]), ("判定原因", row["policy_rationale"]),
                                  ("豁免前结论", row["pre_waiver_decision"]), ("Evidence ID", "、".join(row["evidence_ids"]))))
        yield "</details>"
    yield "<h3>豁免审计</h3>"
    if provenance["waiver_audit"]:
        yield "<table><thead><tr><th>豁免 ID</th><th>归档时状态</th><th>到期时间</th><th>批准人</th><th>理由</th><th>忽略原因</th></tr></thead><tbody>"
        for row in provenance["waiver_audit"]:
            yield "<tr>"
            for field in ("waiver_id", "status", "expires_at", "approver", "reason", "reason_code"):
                yield f"<td>{_esc(row[field] if row[field] is not None else '—')}</td>"
            yield "</tr>"
        yield "</tbody></table>"
    else:
        yield "<p>本次评估未记录生效或忽略的豁免。</p>"
    yield "</section>"


def _bounded_html(parts: Iterable[str]) -> bytes:
    output = bytearray()
    for part in parts:
        chunk = part.encode("utf-8")
        if len(output) + len(chunk) > MAX_REPORT_ARTIFACT_BYTES:
            raise ReportHTMLCapacityError("report_html_capacity_exceeded")
        output.extend(chunk)
    return bytes(output)


def render_report_html(document: dict) -> bytes:
    """Render a saved-content document without modifying it or opening sources."""
    assessment = _one_content(document, "formal_assessment")
    scan = _one_content(document, "scan_facts")
    workflow = _one_content(document, "workflow")
    ai = _one_content(document, "ai_explanation")
    if assessment.get("formal") is not True:
        raise ValueError("report_html_assessment_not_formal")
    versioned = document.get("schema_version") in {"1.1", "1.2"}
    # Keep the original 1.0 rendering path. New reports bound the escaped appendix as it is emitted.
    raw = None if versioned else json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    view = review_view(assessment)
    binding = document["binding"]
    usage = assessment.get("usage", {}).get("preset", "unknown")
    status = scan["status"]
    title = assessment["project_name"]
    counts = [("组件记录", len(scan["components"])), ("AI 资产记录", len(scan["ai_assets"])),
              ("证据记录", len(scan["evidence"])), ("规则发现记录", len(scan["findings"]))]
    stats = "".join(f'<div class="card"><div class="stat">{count}</div>'
                    f'<div class="label">{label}</div></div>' for label, count in counts)
    parts = ['<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width,initial-scale=1">',
             f'<meta name="openguard-html-renderer" content="{HTML_RENDERER_VERSION}">',
             f'<title>{_esc(title)} · OpenGuard 合规报告</title><style>{STYLE}</style></head><body>',
             '<header><div class="eyebrow">OPENGUARD · 固定版本报告</div>',
             f'<h1>{_esc(title)} · 项目合规报告</h1>',
             f'<p>用途：{_esc(USAGES.get(usage, "用途状态未识别"))} · '
             f'扫描：{_esc(SCAN_STATES.get(status, "扫描状态未识别"))} · '
             f'评估版本：{_esc(binding["assessment_ref"]["version"])}</p>',
             '<h2>项目整体评价</h2>',
             f'<p>{_esc(assessment["summary"])}</p>',
             '<p class="muted">以上摘要来自本报告绑定的正式评估。</p>',
             '<p class="notice">报告汇总本次扫描采集的证据。请结合源码原文和实际交付记录核对适用许可与义务履行情况。</p>',
             '</header>']
    if status != "completed":
        parts.append('<section class="panel"><p class="notice">本次扫描覆盖不完整。请查看完整依据中的覆盖缺口，优先补查相关范围。</p></section>')
    panels = [
        ("不同用途的已有结论", _dimension_cards(assessment, view)),
        ("按类核验清单", _review_groups(assessment, view)),
        ("接下来需要核对什么", _actions(assessment)),
    ]
    for heading, body in panels:
        parts.append(f'<section class="panel"><h2>{heading}</h2>{body}</section>')
    obligations = assessment["obligations"]
    obligation_texts = _unique([item["requirement"] for item in obligations])
    if obligation_texts:
        parts.append('<section class="panel"><h2>已记录的义务要求</h2>'
                     f'<p>{len(obligation_texts)} 种不同文本，来自 {len(obligations)} 条义务记录。'
                     '这里仅合并完全相同的要求文字，履行状态与资源关联仍以完整记录为准。</p>'
                     '<details><summary>展开全部义务要求</summary>' + _items(obligation_texts)
                     + '</details></section>')
    else:
        parts.append('<section class="panel"><h2>已记录的义务要求</h2>'
                     '<p>本报告暂未记录义务条目。请核对涉及资源的适用许可证。</p></section>')
    parts.append('<section class="panel"><h2>整改处理进度</h2>' + _workflow(workflow) + '</section>')
    parts.append(_graph_summary(document))
    parts.append(_notice_summary(document))
    ai_state = AI_STATES.get(ai["ai_status"], "AI 状态未识别，保留原始记录")
    ai_text = ai["ai_summary"] if ai["ai_summary"] is not None else "当前快照未保存 AI 正文。"
    parts.append('<section class="panel"><h2>已有 AI 说明</h2>'
                 f'<p>{_esc(ai_state)}；仅解释已有证据，不替代正式评估。</p>'
                 '<details><summary>展开历史 AI 正文（本次不重新调用模型）</summary>'
                 f'<p>{_esc(ai_text)}</p></details></section>')
    parts.append('<section class="panel"><h2>本次扫描记录概览</h2>'
                 f'<div class="task-grid">{stats}</div><p class="muted">'
                 '规则发现和 AI 资产均按本次扫描记录统计。请结合原始证据核对适用范围。</p></section>')
    appendix_start = ('<section class="panel"><h2>完整依据与版本信息</h2>'
                      '<p>资源明细、证据、原始字段、链接和哈希在下方保留；默认折叠，不删除。'
                      '折叠不是脱敏，分享报告前仍需检查原始证据。</p>'
                      '<details id="report-full-document"><summary>展开完整固定快照与技术依据</summary>'
                      '<pre id="report-document">')
    appendix_end = ('</pre></details></section><footer><p>本报告保留归档时的评估与整改状态。需要反映后续变化时，请生成新报告。</p>'
                    f'<p>{_esc(REPORT_DISCLAIMER)}</p></footer></body></html>')
    if versioned:
        if document["schema_version"] == "1.2":
            encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        else:
            encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        appendix = (_esc(part) for part in encoder.iterencode(document))
        return _bounded_html(chain(
            parts, _dependency_evidence_parts(document),
            _governance_parts(document) if document["schema_version"] == "1.2" else (),
            (appendix_start,), appendix, (appendix_end,),
        ))
    parts.extend((appendix_start, _esc(raw), appendix_end))
    return "".join(parts).encode("utf-8")
