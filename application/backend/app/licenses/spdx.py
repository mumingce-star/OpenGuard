"""Small, deterministic SPDX normalizer for the P0 supported license set.

It intentionally recognizes only explicit aliases.  Unknown text is retained
as pending evidence and never converted into a guessed SPDX identifier.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field

from app.domain.models import Evidence, LicenseExpression, VerificationStatus

_NAMESPACE = uuid.UUID("c6bcaa52-7231-5a29-a4c0-3db3ec3f2d8d")
_ALIASES = {
    "agpl 3.0": "AGPL-3.0-only", "agpl-3.0-only": "AGPL-3.0-only",
    "agpl 3.0 or later": "AGPL-3.0-or-later", "agpl-3.0-or-later": "AGPL-3.0-or-later",
    "apache 2.0": "Apache-2.0", "apache-2.0": "Apache-2.0", "apache license 2.0": "Apache-2.0",
    "bsd 2 clause": "BSD-2-Clause", "bsd-2-clause": "BSD-2-Clause",
    "bsd 3 clause": "BSD-3-Clause", "bsd-3-clause": "BSD-3-Clause",
    "cc0": "CC0-1.0", "cc0-1.0": "CC0-1.0",
    "cc by 4.0": "CC-BY-4.0", "cc-by-4.0": "CC-BY-4.0",
    "cc by nc 4.0": "CC-BY-NC-4.0", "cc-by-nc-4.0": "CC-BY-NC-4.0",
    "cddl 1.0": "CDDL-1.0", "cddl-1.0": "CDDL-1.0",
    "epl 2.0": "EPL-2.0", "epl-2.0": "EPL-2.0",
    "gpl 2.0": "GPL-2.0-only", "gpl-2.0-only": "GPL-2.0-only",
    "gpl 2.0 or later": "GPL-2.0-or-later", "gpl-2.0-or-later": "GPL-2.0-or-later",
    "gpl 3.0": "GPL-3.0-only", "gpl-3.0-only": "GPL-3.0-only",
    "gpl 3.0 or later": "GPL-3.0-or-later", "gpl-3.0-or-later": "GPL-3.0-or-later",
    "lgpl 2.1": "LGPL-2.1-only", "lgpl-2.1-only": "LGPL-2.1-only",
    "lgpl 2.1 or later": "LGPL-2.1-or-later", "lgpl-2.1-or-later": "LGPL-2.1-or-later",
    "lgpl 3.0": "LGPL-3.0-only", "lgpl-3.0-only": "LGPL-3.0-only",
    "lgpl 3.0 or later": "LGPL-3.0-or-later", "lgpl-3.0-or-later": "LGPL-3.0-or-later",
    "isc": "ISC", "mit": "MIT", "mpl 2.0": "MPL-2.0", "mpl-2.0": "MPL-2.0",
    "unlicense": "Unlicense",
}
_CANONICAL_ADDITIONS = (
    "0BSD", "MIT-0", "Zlib", "BSL-1.0", "Artistic-2.0", "Python-2.0",
    "PostgreSQL", "NCSA", "UPL-1.0", "BlueOak-1.0.0", "WTFPL", "EPL-1.0",
    "EUPL-1.2", "OFL-1.1", "CC-BY-SA-4.0", "BUSL-1.1", "SSPL-1.0", "Elastic-2.0",
)
_ALIASES.update({identifier.lower(): identifier for identifier in _CANONICAL_ADDITIONS})
_ALIASES.update({
    "bsl-1.1": "BUSL-1.1", "business source license 1.1": "BUSL-1.1",
    "boost software license 1.0": "BSL-1.0", "elastic license 2.0": "Elastic-2.0",
    "server side public license 1.0": "SSPL-1.0", "sil open font license 1.1": "OFL-1.1",
    "postgresql license": "PostgreSQL", "zlib license": "Zlib",
    "eclipse public license 1.0": "EPL-1.0", "european union public licence 1.2": "EUPL-1.2",
    "blue oak model license 1.0.0": "BlueOak-1.0.0",
})
_EXCEPTIONS = {identifier.lower(): identifier for identifier in (
    "LLVM-exception", "Classpath-exception-2.0", "GCC-exception-3.1",
    "LGPL-3.0-linking-exception", "Autoconf-exception-3.0", "Font-exception-2.0",
)}
_TOKEN = re.compile(r"\s+")
_LEXEMES = re.compile(r"\(|\)|[^\s()]+")
_PRECEDENCE = {"OR": 1, "AND": 2}


@dataclass(frozen=True)
class Term:
    license_id: str
    exception: str | None = None

    def text(self) -> str:
        if self.exception:
            return f"{self.license_id} WITH {self.exception}"
        return self.license_id


@dataclass(frozen=True)
class Junction:
    operator: str
    children: tuple[Term | Junction, ...]

    def text(self) -> str:
        parts = []
        for child in self.children:
            text = child.text()
            if isinstance(child, Junction) and _PRECEDENCE[child.operator] < _PRECEDENCE[self.operator]:
                text = f"({text})"
            parts.append(text)
        return f" {self.operator} ".join(parts)


ExpressionNode = Term | Junction


@dataclass(frozen=True)
class ParsedLicenseExpression:
    expression: str
    normalized_ids: tuple[str, ...]
    operators: tuple[str, ...]
    supported: bool
    tree: ExpressionNode | None = field(default=None, repr=False, compare=False)


def _canonical_token(value: str) -> str:
    return _TOKEN.sub(" ", value.strip().lower().replace("/", " ").replace("_", " "))


class _Parser:
    """Consume each lexeme once; parentheses are the only source of unbounded call depth."""

    def __init__(self, text: str):
        self.tokens = _LEXEMES.findall(text)
        self.position = 0
        self.ids: set[str] = set()
        self.operators: list[str] = []

    def peek(self) -> str:
        return self.tokens[self.position].upper() if self.position < len(self.tokens) else ""

    def consume(self, token: str) -> bool:
        if self.peek() != token:
            return False
        self.position += 1
        return True

    def expression(self, depth: int, precedence: int = 1) -> ExpressionNode:
        if precedence > 2:
            return self.primary(depth)
        op = "OR" if precedence == 1 else "AND"
        children = [self.expression(depth, precedence + 1)]
        while self.consume(op):
            self.operators.append(op)
            children.append(self.expression(depth, precedence + 1))
        if len(children) == 1:
            return children[0]
        return Junction(op, tuple(children))

    def primary(self, depth: int) -> ExpressionNode:
        if self.consume("("):
            if depth >= 16:
                raise ValueError("spdx_parenthesis_depth")
            node = self.expression(depth + 1)
            if not self.consume(")"):
                raise ValueError("unclosed_spdx_parenthesis")
            return node
        start = self.position
        while self.position < len(self.tokens):
            text = self.peek()
            # "GPL 2.0 or later" is an explicit atomic alias.
            if text == "OR" and self.position + 1 < len(self.tokens) and self.tokens[self.position + 1].lower() == "later":
                self.position += 2
                continue
            if text in {"AND", "OR", "WITH", "(", ")"}:
                break
            self.position += 1
        value = _ALIASES.get(_canonical_token(" ".join(self.tokens[start:self.position])))
        if not value:
            raise ValueError("unknown_spdx_license")
        self.ids.add(value)
        exception = None
        if self.consume("WITH"):
            exception = _EXCEPTIONS.get(self.peek().lower())
            if not exception:
                raise ValueError("unknown_spdx_exception")
            self.position += 1
            self.operators.append("WITH")
        return Term(value, exception)


def parse_license_expression(text: str) -> ParsedLicenseExpression:
    """Parse explicit aliases and the bounded WITH, AND, OR grammar in declaration order."""
    if not isinstance(text, str):
        return ParsedLicenseExpression("", (), (), False)
    if len(text) <= 1000:
        parser = _Parser(text)
        try:
            tree = parser.expression(0)
        except ValueError:
            pass
        else:
            expression = tree.text()
            if not parser.peek() and len(expression) <= 1000:
                return ParsedLicenseExpression(expression, tuple(sorted(parser.ids)), tuple(parser.operators), True, tree)
    return ParsedLicenseExpression(text.strip(), (), (), False)


def license_token_diagnostics(text: str) -> tuple[list[str], list[str], list[str]]:
    """Describe the lexemes of an unsupported declaration without repairing it."""
    tokens = _LEXEMES.findall(text)
    leaves, unknown, exceptions = set(), set(), set()
    part = []

    def finish_term():
        if part:
            value = " ".join(part)
            license_id = _ALIASES.get(_canonical_token(value))
            if license_id:
                leaves.add(license_id)
            else:
                unknown.add(value)
            part.clear()

    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token.upper() == "OR" and index < len(tokens) and tokens[index].lower() == "later":
            part.extend((token, tokens[index]))
            index += 1
        elif token.upper() == "WITH":
            finish_term()
            if index < len(tokens) and tokens[index].upper() not in {"(", ")", "AND", "OR", "WITH"}:
                if tokens[index].lower() not in _EXCEPTIONS:
                    exceptions.add(tokens[index])
                index += 1
        elif token.upper() in {"(", ")", "AND", "OR"}:
            finish_term()
        else:
            part.append(token)
    finish_term()
    return sorted(leaves), sorted(unknown), sorted(exceptions)


class ExpressionBudgetExceeded(ValueError):
    """A supported declaration has too many alternative obligation bundles to compare safely."""


def canonical_node(node: ExpressionNode) -> ExpressionNode:
    if isinstance(node, Term):
        return node
    members = set()
    for child in node.children:
        child = canonical_node(child)
        if isinstance(child, Junction) and child.operator == node.operator:
            members.update(child.children)
        else:
            members.add(child)
    children = tuple(sorted(members, key=lambda item: item.text()))
    return children[0] if len(children) == 1 else Junction(node.operator, children)


def obligation_bundles(node: ExpressionNode) -> tuple[tuple[str, ...], ...]:
    """Enumerate legal choices without dropping a conjunct or stripping a WITH qualifier."""
    if isinstance(node, Term):
        return ((node.text(),),)
    choices: set[tuple[str, ...]] = {()} if node.operator == "AND" else set()
    for child in node.children:
        options = obligation_bundles(child)
        if node.operator == "AND":
            combined = set()
            for previous in choices:
                for current in options:
                    combined.add(tuple(sorted(set(previous + current))))
                    if len(combined) > 64:
                        raise ExpressionBudgetExceeded()
            choices = combined
        else:
            choices.update(options)
            if len(choices) > 64:
                raise ExpressionBudgetExceeded()
    return tuple(sorted(choices))


def _normalise_expression(text: str) -> tuple[str, list[str]]:
    parsed = parse_license_expression(text)
    return parsed.expression, list(parsed.normalized_ids)


def normalize_license(text: str, evidence: Sequence[Evidence]) -> LicenseExpression:
    """Return a P0 license object from explicit SPDX IDs/aliases and evidence.

    A compound expression is supported only when every term is recognized.
    Unrecognized text remains pending, with an empty normalized ID list.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("license text must be non-empty")
    evidence_ids = sorted({item.id for item in evidence})
    if not evidence_ids:
        raise ValueError("license normalization requires supporting evidence")
    expression, normalized = _normalise_expression(text)
    verified = normalized and all(item.verification_status is VerificationStatus.VERIFIED for item in evidence)
    identity = "|".join([expression, *evidence_ids])
    return LicenseExpression(
        id=f"lic_{uuid.uuid5(_NAMESPACE, identity)}",
        expression=expression,
        normalized_ids=normalized,
        evidence_ids=evidence_ids,
        confidence=1.0 if verified else 0.0,
        verification_status=VerificationStatus.VERIFIED if verified else VerificationStatus.PENDING,
    )
