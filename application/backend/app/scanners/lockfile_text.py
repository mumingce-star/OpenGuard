"""Bounded text and mapping-only YAML for offline lockfile readers."""

from dataclasses import dataclass, field
import json
import unicodedata

from .dependency_observations import MAX_BYTES, MAX_DEPTH, relative_path

MAX_LINES = 65_536
MAX_LINE_LENGTH = 8_192


def bounded_lines(raw: bytes, path: str) -> list[str]:
    relative_path(path)
    if type(raw) is not bytes or len(raw) > MAX_BYTES:
        raise ValueError("input_limit_exceeded")
    if raw.count(b"\n") >= MAX_LINES:
        raise ValueError("line_limit_exceeded")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError as exc:
        raise ValueError("invalid_document") from exc
    lines = text.replace("\r\n", "\n").split("\n")
    if any(len(line) > MAX_LINE_LENGTH for line in lines):
        raise ValueError("line_limit_exceeded")
    if any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} and c not in "\n\t" for c in text.replace("\r\n", "\n")):
        raise ValueError("invalid_document")
    return lines


@dataclass
class Field:
    line: int
    value: str = ""
    children: dict[str, "Field"] = field(default_factory=dict)
    sequence: bool = False

    def mapping(self) -> dict[str, "Field"]:
        if self.sequence or self.value not in {"", "{}"}:
            raise ValueError("lock_mapping_invalid")
        return self.children

    def scalar(self) -> str:
        if self.children or self.sequence:
            raise ValueError("lock_scalar_invalid")
        return scalar(self.value)


def scalar(value: str) -> str:
    if value.startswith('"'):
        try:
            result = json.loads(value)
        except ValueError as exc:
            raise ValueError("lock_scalar_invalid") from exc
        if type(result) is not str:
            raise ValueError("lock_scalar_invalid")
        return result
    if value.startswith("'"):
        if len(value) < 2 or not value.endswith("'") or "'" in value[1:-1].replace("''", ""):
            raise ValueError("lock_scalar_invalid")
        return value[1:-1].replace("''", "'")
    if value.startswith(("&", "*", "!", "|", ">", "{", "[")):
        raise ValueError("lock_scalar_unsupported")
    return value


def _key_value(text: str) -> tuple[str, str]:
    quote = None
    skip = False
    separator = None
    for i, char in enumerate(text):
        if skip:
            skip = False
        elif quote == '"' and char == "\\" or quote == "'" and char == "'" and text[i:i+2] == "''":
            skip = True
        elif char == quote:
            quote = None
        elif quote is None:
            if char in {"'", '"'} and (i == 0 or text[i-1].isspace() or text[i-1] in "{[:,"):
                quote = char
            elif char == "#" and (i == 0 or text[i-1].isspace()):
                text = text[:i]
                break
            elif char == ":" and separator is None and (i+1 == len(text) or text[i+1].isspace()):
                separator = i
    if quote or separator is None:
        raise ValueError("lock_mapping_invalid")
    key = scalar(text[:separator].strip())
    if not key or key == "<<" or any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in key):
        raise ValueError("lock_key_invalid")
    return key, text[separator+1:].strip()


def mapping(lines: list[str]) -> dict[str, Field]:
    """Read canonical two-space lockfile mappings, without resolving YAML syntax."""
    root = Field(0)
    parents = [root]
    last = None
    for number, line in enumerate(lines, 1):
        clean = line.lstrip(" ")
        if not clean or clean.startswith("#") or clean in {"---", "..."} and line == clean:
            continue
        indent = len(line) - len(clean)
        if clean.startswith("\t") or indent % 2 or indent // 2 > MAX_DEPTH:
            raise ValueError("lock_indentation_invalid")
        depth = indent // 2
        if depth == len(parents) and last is not None and not last.value:
            parents.append(last)
        if depth >= len(parents):
            raise ValueError("lock_indentation_invalid")
        del parents[depth+1:]
        parent = parents[-1]
        if clean.startswith("- "):
            # Non-graph metadata such as transitivePeerDependencies may be a
            # sequence. Recognized graph sections still require mappings.
            if parent is root or parent.children or clean[2:].startswith(("&", "*", "!")):
                raise ValueError("lock_sequence_invalid")
            parent.sequence = True
            last = None
            continue
        key, value = _key_value(clean)
        if parent.sequence or key in parent.children or value.startswith(("&", "!", "|", ">")):
            raise ValueError("lock_mapping_invalid")
        last = parent.children[key] = Field(number, value)
    return root.children
