"""Locate literal Gradle dependency coordinates without running Gradle."""

from dataclasses import dataclass
from hashlib import sha256
import re

from .dependency_observations import Gap, MAX_DEPTH, MAX_NODES, Node, _result
from .lockfile_text import bounded_lines
from .maven_dependencies import _maven_purl, valid_maven_artifact, valid_maven_group, valid_maven_version

_CONFIGS = frozenset({
    "implementation", "api", "compileOnly", "compileOnlyApi", "runtimeOnly", "annotationProcessor",
    "testImplementation", "testCompileOnly", "testRuntimeOnly", "testAnnotationProcessor",
    "androidTestImplementation", "debugImplementation",
})
_TOKEN = re.compile(
    r"(?P<comment>//[^\n]*|/\*[\s\S]*?\*/)|(?P<space>[ \t]+)|(?P<newline>\n)"
    r"|(?P<opaque>'''[\s\S]*?'''|\"\"\"[\s\S]*?\"\"\"|\$/[\s\S]*?/\$|/(?![/*])(?:[^/\\\n]|\\[^\n])*/)"
    r"|(?P<string>'(?:[^'\\\n]|\\[^\n])*'|\"(?:[^\"\\\n]|\\[^\n])*\")"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_]*)|(?P<symbol>.)",
)
_MAX_TOKENS = 131_072


@dataclass(frozen=True)
class Token:
    kind: str
    value: str
    line: int
    last: int


def _tokens(text: str) -> list[Token]:
    result = []
    line = 1
    for match in _TOKEN.finditer(text):
        kind, value = match.lastgroup, match[0]
        last = line + value.count("\n")
        if kind == "comment" and last != line:
            result.append(Token("newline", "\n", line, last))
        elif kind not in {"space", "comment"}:
            if kind == "symbol" and value in {"'", '"'}:
                raise ValueError("gradle_literal_unterminated")
            if kind == "symbol" and text[match.start():match.start()+2] in {"/*", "$/"}:
                raise ValueError("gradle_literal_unterminated")
            result.append(Token(kind, value, line, last))
        if len(result) > _MAX_TOKENS:
            raise ValueError("structure_limit_exceeded")
        line = last
    return result


def _pairs(tokens):
    stack, closed, depths = [], {}, []
    matching = {"}": "{", ")": "(", "]": "["}
    for i, token in enumerate(tokens):
        depths.append(len(stack))
        if token.kind != "symbol":
            continue
        if token.value in matching.values():
            stack.append((token.value, i))
            if len(stack) > MAX_DEPTH:
                raise ValueError("structure_limit_exceeded")
        elif token.value in matching:
            if not stack or stack[-1][0] != matching[token.value]:
                raise ValueError("gradle_structure_invalid")
            _, opening = stack.pop()
            closed[opening] = i
    if stack:
        raise ValueError("gradle_structure_invalid")
    return closed, depths


def _statements(tokens, start, end, depth, depths):
    pending = []
    for i in range(start, end):
        token = tokens[i]
        if depths[i] == depth and token.value in {"\n", ";"} and (not pending or pending[-1].value != ","):
            if pending:
                yield pending
                pending = []
        elif token.kind != "newline":
            pending.append(token)
    if pending:
        yield pending


def _coordinate(arguments):
    if arguments and arguments[0].value == "(" and arguments[-1].value == ")":
        arguments = arguments[1:-1]
    if len(arguments) == 1 and arguments[0].kind == "string":
        text = arguments[0].value[1:-1]
        if "\\" in text:
            return None
        parts = text.split(":")
        if len(parts) == 2:
            return (*parts, None)
        if len(parts) == 3:
            return tuple(parts)
        return None
    values = {}
    for index in range(0, len(arguments), 4):
        group = arguments[index:index+4]
        if len(group) < 3:
            return None
        name, marker, literal, *comma = group
        if (name.value not in {"group", "name", "version"} or name.value in values
                or marker.value not in {":", "="} or literal.kind != "string" or "\\" in literal.value
                or comma and comma[0].value != ","):
            return None
        values[name.value] = literal.value[1:-1]
    if "group" in values and "name" in values:
        return values["group"], values["name"], values.get("version")
    return None


def parse_gradle_build(raw: bytes, *, path: str = "build.gradle"):
    tokens = _tokens("\n".join(bounded_lines(raw, path)))
    closed, depths = _pairs(tokens)
    nodes, gaps = [], []
    statements = 0
    for index, token in enumerate(tokens):
        if token.kind != "name" or token.value != "dependencies":
            continue
        opening = index + 1
        while opening < len(tokens) and tokens[opening].kind == "newline":
            opening += 1
        if opening not in closed or tokens[opening].value != "{":
            continue
        # A qualified call or a dependency block selected by arbitrary script
        # logic does not prove a project-level declaration.
        previous = tokens[index-1] if index else None
        if depths[index] or previous is not None and previous.value not in {"\n", ";", "}"}:
            gaps.append(Gap("gradle_dynamic_dependency_unverified", f"{path}#L{token.line}"))
            continue
        end = closed[opening]
        for row in _statements(tokens, opening+1, end, 1, depths):
            statements += 1
            if statements > MAX_NODES:
                raise ValueError("graph_limit_exceeded")
            position = f"{path}#L{row[0].line}" + (f"-L{row[-1].last}" if row[-1].last != row[0].line else "")
            coordinate = _coordinate(row[1:]) if row[0].kind == "name" and row[0].value in _CONFIGS else None
            if coordinate is None:
                gaps.append(Gap("gradle_dynamic_dependency_unverified", position))
                continue
            group, artifact, version = coordinate
            if not valid_maven_group(group) or not valid_maven_artifact(artifact) or len(group) + len(artifact) >= 200:
                gaps.append(Gap("gradle_dynamic_dependency_unverified", position))
                continue
            if not valid_maven_version(version):
                gaps.append(Gap("gradle_dynamic_dependency_unverified", position))
                version = None
            nodes.append(Node(f"gradle-build:{statements}", f"{group}:{artifact}", version,
                              _maven_purl(group, artifact, version) if version else None, position, "manifest"))
    return _result("gradle-build/1", path, sha256(raw).hexdigest(), nodes, [], gaps)
