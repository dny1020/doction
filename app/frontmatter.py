"""The metadata block at the top of a page: reading it as YAML and editing single keys.

Scalars always come back as the text that was written (`port: 010` is "010", `no` is "no"),
so nothing depends on which YAML version guesses a type.
"""

import json
import re

import yaml

# Stored next to each page's extracted metadata; bumping it re-reads every page on boot.
PARSER_ID = "yaml-v1+sections"
MAX_YAML_CHARS = 64 * 1024

_BLOCK_RE = re.compile(r"^---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n)?", re.DOTALL)
# A key in the first column. Indented lines belong to the key above them.
_KEY_RE = re.compile(r"^([^\s#\-][^:]*):(?:\s|$)")


class _Loader(yaml.BaseLoader):
    """Text-only loader without aliases: a few nested ones expand to gigabytes."""

    def compose_node(self, parent, index):
        if self.check_event(yaml.events.AliasEvent):
            raise yaml.YAMLError("aliases are not supported")
        return super().compose_node(parent, index)


def split(content: str) -> tuple[str, str]:
    """(block verbatim, rest); the block is empty when there is none."""
    match = _BLOCK_RE.match(content)
    if not match:
        return "", content
    return match.group(0), content[match.end() :]


def inner(content: str) -> str:
    """The metadata without its `---` lines."""
    match = _BLOCK_RE.match(content)
    return match.group(1) if match else ""


def _read_yaml(text: str) -> dict | None:
    """The block as a mapping with lowercased top-level keys, or None if it is not one."""
    if len(text) > MAX_YAML_CHARS:
        return None
    try:
        data = yaml.load(text, Loader=_Loader)
    except (yaml.YAMLError, RecursionError):
        return None
    if data is None or data == "":
        return {}
    if not isinstance(data, dict):
        return None
    result = {}
    for key, value in data.items():
        result[str(key).strip().lower()] = value
    return result


def _simple_value(value: str) -> str | list[str]:
    value = value.strip()
    if value.startswith('"'):
        try:
            decoded = json.loads(value)
            if isinstance(decoded, str):
                return decoded
        except ValueError:
            pass
    if value.startswith("[") and value.endswith("]"):
        return [v.strip().strip("\"'") for v in value[1:-1].split(",") if v.strip()]
    return value.strip("\"'")


def _read_lines(text: str) -> dict:
    """Fallback for blocks that are not valid YAML, such as `title: a: b`."""
    result = {}
    for line in text.splitlines():
        if _KEY_RE.match(line):
            key, _, raw = line.partition(":")
            result[key.strip().lower()] = _simple_value(raw)
    return result


def parse(content: str) -> tuple[dict, str]:
    """Split the block off the body, returning (metadata, body)."""
    block, body = split(content or "")
    if not block:
        return {}, content
    text = inner(block)
    data = _read_yaml(text)
    if data is None:
        data = _read_lines(text)
    return data, body


def is_valid(content: str) -> bool:
    """False when there is a block and it had to be read with the fallback."""
    block, _ = split(content or "")
    return not block or _read_yaml(inner(block)) is not None


def _key_name(line: str) -> str | None:
    match = _KEY_RE.match(line)
    return match.group(1).strip().strip("\"'").lower() if match else None


def _key_end(lines: list[str], start: int) -> int:
    """Where the value of the key at `start` stops: its indented lines and list items."""
    end = start + 1
    for i in range(start + 1, len(lines)):
        line = lines[i]
        if line[:1] in (" ", "\t", "-"):
            end = i + 1
        elif line.strip() and not line.startswith("#"):
            break
    return end


def replace_keys(content: str, values: dict[str, str | None]) -> str:
    """Write top-level keys as one line of YAML each, or drop them when the value is None.

    Every other line stays as it was.
    """
    block, body = split(content)
    eol = "\r\n" if "\r\n" in block else "\n"
    lines = inner(block).replace("\r\n", "\n").split("\n") if block else []

    pending = dict(values)
    result: list[str] = []
    i = 0
    while i < len(lines):
        name = _key_name(lines[i])
        if name not in values:
            result.append(lines[i])
            i += 1
            continue
        # A repeated key is written once and its other copies are dropped.
        value = pending.pop(name, None)
        if value is not None:
            result.append(f"{name}: {value}")
        i = _key_end(lines, i)
    for name, value in pending.items():
        if value is not None:
            result.append(f"{name}: {value}")
    return eol.join(["---", *result, "---"]) + eol + body


def set_properties(content: str, properties: dict[str, str]) -> str:
    """Set top-level keys to single-line strings, leaving every other line as it was."""
    body = split(content)[1]
    values = {name: json.dumps(value, ensure_ascii=False) for name, value in properties.items()}
    edited = replace_keys(content, values)

    # Unusual but valid layouts (`{a: b}`, an indented root) cannot be edited line by line.
    # Refusing beats saving a page whose other metadata changed.
    expected = {**parse(content)[0], **properties}
    if parse(edited) != (expected, body) or is_valid(content) != is_valid(edited):
        raise ValueError("This metadata block cannot be edited safely; edit the page instead")
    return edited
