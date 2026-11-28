"""Safe variable-path inspection shared by debugger frontends."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from rifai.vm.runtime import ArrayValue, EnumValue, RuntimeValue, StructValue


_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class InspectionError(ValueError):
    """An inspection expression is malformed or cannot be resolved."""


def _type_name(value: RuntimeValue) -> str:
    if type(value) is bool:
        return "bool"
    if type(value) is int:
        return "int"
    if type(value) is float:
        return "float"
    if type(value) is str:
        return "string"
    if isinstance(value, ArrayValue):
        return value.element_type + "[]"
    if isinstance(value, StructValue):
        return value.type_name
    if isinstance(value, EnumValue):
        return value.type_name
    return type(value).__name__


def resolve_inspection(
    expression: str,
    locals_snapshot: Iterable[Any],
    globals_snapshot: Mapping[str, RuntimeValue],
) -> tuple[RuntimeValue, str]:
    """Resolve a name, struct field, or constant array index without evaluating code."""
    if not isinstance(expression, str) or not expression or len(expression) > 512:
        raise InspectionError("Enter a variable path such as value, point.x, or items[2].")
    match = _IDENTIFIER.match(expression)
    if match is None:
        raise InspectionError("Inspection paths must start with an identifier.")
    root = match.group(0)
    offset = match.end()
    segments: list[tuple[str, str]] = []
    while offset < len(expression):
        if expression[offset] == ".":
            field = _IDENTIFIER.match(expression, offset + 1)
            if field is None:
                raise InspectionError("Expected a field name after '.'.")
            segments.append(("field", field.group(0)))
            offset = field.end()
        elif expression[offset] == "[":
            close = expression.find("]", offset + 1)
            if close < 0:
                raise InspectionError("Expected ']' after the array index.")
            raw_index = expression[offset + 1:close]
            if not raw_index.isascii() or not raw_index.isdigit():
                raise InspectionError("Only non-negative integer indexes are supported.")
            segments.append(("index", raw_index))
            offset = close + 1
        else:
            raise InspectionError("Only variable, field, and constant-index paths are supported.")

    local = next((item for item in reversed(tuple(locals_snapshot)) if item.name == root), None)
    if local is not None:
        if not local.initialized:
            raise InspectionError(f"Local '{root}' is not initialized.")
        value = local.value
        if value is None:
            raise InspectionError(f"Local '{root}' has no inspectable value.")
    elif root in globals_snapshot:
        value = globals_snapshot[root]
    else:
        raise InspectionError(f"Unknown variable '{root}'.")

    for kind, segment in segments:
        if kind == "field":
            if not isinstance(value, StructValue):
                raise InspectionError(f"'{segment}' cannot be selected from {_type_name(value)}.")
            if segment not in value.fields:
                raise InspectionError(f"Struct '{value.type_name}' has no field '{segment}'.")
            value = value.fields[segment]
        else:
            if not isinstance(value, ArrayValue):
                raise InspectionError(f"An array index cannot be applied to {_type_name(value)}.")
            index = int(segment)
            if index >= len(value.items):
                raise InspectionError(f"Array index {index} is out of bounds (length {len(value.items)}).")
            value = value.items[index]
    return value, _type_name(value)
