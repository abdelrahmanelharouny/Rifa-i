"""Defensive limits for untrusted JSON protocol payloads."""

from __future__ import annotations

MAX_JSON_NESTING = 128


class JSONNestingError(ValueError):
    """Raised when a JSON document exceeds the supported container depth."""


def enforce_json_nesting_limit(source: str) -> None:
    """Reject excessive object/array nesting before invoking the JSON decoder."""
    depth = 0
    in_string = False
    escaped = False

    for index, character in enumerate(source):
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue

        if character == '"':
            in_string = True
        elif character in "[{":
            depth += 1
            if depth > MAX_JSON_NESTING:
                raise JSONNestingError(
                    f"JSON nesting exceeds the limit ({MAX_JSON_NESTING}) at offset {index}."
                )
        elif character in "]}":
            depth = max(0, depth - 1)
