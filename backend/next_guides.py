"""Parsing and redaction helpers for model ``NEXT_GUIDES`` metadata.

The model is allowed to put the declaration in normal text, a multiline block,
or a fenced block.  Keeping extraction here gives the provider and dashboard
event paths exactly the same interpretation of the marker.
"""

from __future__ import annotations

import json
import re
from typing import Any


NEXT_GUIDES_MARKER = "NEXT_GUIDES"
# Providers sometimes append the declaration to the final sentence instead of
# putting it on its own line.  The value must still be a valid JSON array, so a
# normal mention of the field name without an array is left untouched.
_MARKER_RE = re.compile(r"(?i)\bNEXT_GUIDES\s*:")


def _line_start(text: str, index: int) -> int:
    start = text.rfind("\n", 0, index) + 1
    return start


def _declaration_span(text: str, start: int, json_end: int) -> tuple[int, int]:
    """Include the marker line and an adjacent closing markdown fence."""
    end = json_end
    # A closing fence can be on the same line or on the next line.  Consume
    # only whitespace on that line so prose following the declaration remains.
    tail = text[end:]
    fence = re.match(r"[ \t]*(?:\r?\n[ \t]*)?```[ \t]*(?:\r?\n|$)", tail)
    if fence:
        end += fence.end()
    line_start = _line_start(text, start)
    if text[line_start:start].strip() == "":
        start = line_start
    # If the marker is inside a fenced block, remove the opening fence too.
    before = text[:start]
    opening = re.search(r"(?:^|\n)[ \t]*```(?:json)?[ \t]*\r?\n$", before, re.IGNORECASE)
    if opening:
        start = opening.start() + (1 if before[opening.start():opening.start() + 1] == "\n" else 0)
    return start, end


def extract_next_guides_declarations(text: str) -> list[dict[str, Any]]:
    """Return every marker occurrence and its parsed JSON value/span."""
    source = str(text or "")
    decoder = json.JSONDecoder()
    declarations: list[dict[str, Any]] = []
    for match in _MARKER_RE.finditer(source):
        cursor = match.end()
        while cursor < len(source) and source[cursor].isspace():
            cursor += 1
        item: dict[str, Any] = {"start": match.start(), "end": match.end(), "value": None}
        try:
            value, consumed = decoder.raw_decode(source[cursor:])
        except json.JSONDecodeError as exc:
            line_end = source.find("\n", cursor)
            item["end"] = len(source) if line_end < 0 else line_end
            item["error"] = f"NEXT_GUIDES is not a valid JSON array: {exc.msg}."
            declarations.append(item)
            continue
        json_end = cursor + consumed
        item["value"] = value
        item["start"], item["end"] = _declaration_span(source, match.start(), json_end)
        declarations.append(item)
    return declarations


def parse_next_guides_text(text: str) -> dict[str, Any]:
    """Parse one ordered declaration without validating catalog paths."""
    declarations = extract_next_guides_declarations(text)
    if not declarations:
        return {"status": "missing", "paths": [], "invalid_paths": [], "declarations": []}
    if len(declarations) != 1:
        return {
            "status": "invalid",
            "paths": [],
            "invalid_paths": [],
            "declarations": declarations,
            "error": f"Expected exactly one NEXT_GUIDES declaration; received {len(declarations)}.",
        }
    declaration = declarations[0]
    if "error" in declaration:
        return {
            "status": "invalid",
            "paths": [],
            "invalid_paths": [],
            "declarations": declarations,
            "error": declaration["error"],
        }
    value = declaration.get("value")
    if not isinstance(value, list) or not all(isinstance(path, str) for path in value):
        return {
            "status": "invalid",
            "paths": [],
            "invalid_paths": [],
            "declarations": declarations,
            "error": "NEXT_GUIDES must be a JSON array of guide path strings.",
        }
    paths: list[str] = []
    for raw_path in value:
        path = raw_path.strip().replace("\\", "/")
        if path not in paths:
            paths.append(path)
    return {"status": "valid", "paths": paths, "invalid_paths": [], "declarations": declarations}


def strip_next_guides_metadata(text: str) -> str:
    """Remove machine metadata while retaining surrounding assistant prose."""
    source = str(text or "")
    declarations = extract_next_guides_declarations(source)
    if not declarations:
        return source.strip()
    output = source
    for declaration in reversed(declarations):
        start = int(declaration.get("start", 0))
        end = int(declaration.get("end", start))
        # Expand a standalone marker to its complete line.  Inline declarations
        # retain the prose before/after them.
        line_start = _line_start(output, start)
        line_end = output.find("\n", end)
        line_suffix_is_empty = (
            (line_end < 0 and output[end:].strip() == "")
            or (line_end >= 0 and output[end:line_end].strip() == "")
        )
        if output[line_start:start].strip() == "" and line_suffix_is_empty:
            end = len(output) if line_end < 0 else line_end + 1
            start = line_start
        output = output[:start] + output[end:]
    return output.strip()
