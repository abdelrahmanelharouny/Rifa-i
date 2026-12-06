"""Versioned, deterministic serialization for Rifa'i .rbc files."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import tempfile

from rifai.bytecode.chunk import BytecodeFunction, CodeChunk
from rifai.bytecode.instructions import Instruction, Opcode, SourceLocation
from rifai.bytecode.module import (
    ActorDefinition,
    ActorFieldDefinition,
    ActorMethodDefinition,
    BytecodeDebugInfo,
    BytecodeDebugLocal,
    BytecodeModule,
    COLLECTIONS_FORMAT_VERSION,
    NOMINAL_TYPES_FORMAT_VERSION,
    ALGEBRAIC_TYPES_FORMAT_VERSION,
    GENERIC_TYPES_FORMAT_VERSION,
    CLOSURES_FORMAT_VERSION,
    EFFECTS_FORMAT_VERSION,
    TASKS_FORMAT_VERSION,
    ACTORS_FORMAT_VERSION,
    DEBUG_INFO_FORMAT_VERSION,
    FORMAT_VERSION,
    FUNCTIONS_FORMAT_VERSION,
    LEGACY_FORMAT_VERSION,
    MAGIC,
    is_constant,
)
from rifai.stdlib import BUILTIN_FUNCTIONS

MAX_BYTECODE_SIZE = 16 * 1024 * 1024
MAX_DEBUG_SOURCE_CHARS = 8 * 1024 * 1024


class BytecodeFormatError(ValueError):
    """Raised when a bytecode file is malformed or uses an unsupported format."""


def _constant_to_json(value: object) -> dict[str, object]:
    if type(value) is bool:
        return {"type": "bool", "value": value}
    if type(value) is int:
        return {"type": "int", "value": value}
    if type(value) is float and math.isfinite(value):
        return {"type": "float", "value": value}
    if isinstance(value, str):
        return {"type": "string", "value": value}
    raise BytecodeFormatError(f"Unsupported constant value: {value!r}.")


def _constant_from_json(raw: object) -> int | float | bool | str:
    if not isinstance(raw, dict) or set(raw) != {"type", "value"}:
        raise BytecodeFormatError("Malformed constant pool entry.")
    kind, value = raw["type"], raw["value"]
    if kind == "bool" and type(value) is bool:
        return value
    if kind == "int" and type(value) is int:
        return value
    if kind == "float" and type(value) in (int, float) and math.isfinite(value):
        return float(value)
    if kind == "string" and isinstance(value, str):
        return value
    raise BytecodeFormatError("Constant entry type and value do not match.")



def _actor_default_to_json(value: object) -> dict[str, object]:
    if isinstance(value, tuple):
        return {"kind": "array", "items": [_constant_to_json(item) for item in value]}
    return {"kind": "scalar", "value": _constant_to_json(value)}


def _actor_default_from_json(raw: object) -> object:
    if not isinstance(raw, dict):
        raise BytecodeFormatError("Actor field default must be an object.")
    if set(raw) == {"kind", "value"} and raw["kind"] == "scalar":
        return _constant_from_json(raw["value"])
    if set(raw) == {"kind", "items"} and raw["kind"] == "array" and isinstance(raw["items"], list):
        return tuple(_constant_from_json(item) for item in raw["items"])
    raise BytecodeFormatError("Actor field default has an invalid structure.")


def _actor_to_json(actor: ActorDefinition) -> dict[str, object]:
    if not isinstance(actor, ActorDefinition):
        raise BytecodeFormatError("Actor metadata entry must be an ActorDefinition.")
    return {
        "name": actor.name,
        "state_type": actor.state_type,
        "fields": [
            {"name": item.name, "type": item.type_name, "default": _actor_default_to_json(item.default_value)}
            for item in actor.fields
        ],
        "methods": [
            {
                "name": item.name,
                "function": item.function_name,
                "parameters": list(item.parameter_types),
                "return": item.return_type,
                "effects": list(item.effects),
            }
            for item in actor.methods
        ],
    }


def _actor_from_json(raw: object) -> ActorDefinition:
    if not isinstance(raw, dict) or set(raw) != {"name", "state_type", "fields", "methods"}:
        raise BytecodeFormatError("Malformed actor metadata.")
    name = raw["name"]
    state_type = raw["state_type"]
    raw_fields = raw["fields"]
    raw_methods = raw["methods"]
    if not isinstance(name, str) or not isinstance(state_type, str):
        raise BytecodeFormatError("Actor name and state_type must be strings.")
    if not isinstance(raw_fields, list) or not raw_fields:
        raise BytecodeFormatError("Actor fields must be a non-empty array.")
    if not isinstance(raw_methods, list) or not raw_methods:
        raise BytecodeFormatError("Actor methods must be a non-empty array.")
    fields: list[ActorFieldDefinition] = []
    for item in raw_fields:
        if not isinstance(item, dict) or set(item) != {"name", "type", "default"}:
            raise BytecodeFormatError("Malformed actor state field.")
        if not isinstance(item["name"], str) or not isinstance(item["type"], str):
            raise BytecodeFormatError("Actor state field name and type must be strings.")
        fields.append(ActorFieldDefinition(item["name"], item["type"], _actor_default_from_json(item["default"])))
    methods: list[ActorMethodDefinition] = []
    for item in raw_methods:
        if not isinstance(item, dict) or set(item) != {"name", "function", "parameters", "return", "effects"}:
            raise BytecodeFormatError("Malformed actor message method.")
        if not isinstance(item["name"], str) or not isinstance(item["function"], str):
            raise BytecodeFormatError("Actor method names must be strings.")
        if not isinstance(item["parameters"], list) or any(not isinstance(value, str) for value in item["parameters"]):
            raise BytecodeFormatError("Actor method parameters must be a string array.")
        if not isinstance(item["return"], str):
            raise BytecodeFormatError("Actor method return type must be a string.")
        if not isinstance(item["effects"], list) or any(not isinstance(value, str) for value in item["effects"]):
            raise BytecodeFormatError("Actor method effects must be a string array.")
        methods.append(ActorMethodDefinition(
            item["name"], item["function"], tuple(item["parameters"]), item["return"], tuple(item["effects"])
        ))
    return ActorDefinition(name, state_type, tuple(fields), tuple(methods))


def _location_to_json(location: SourceLocation | None) -> dict[str, int] | None:
    if location is None:
        return None
    return {
        "line": location.line,
        "column": location.column,
        "start_offset": location.start_offset,
        "end_offset": location.end_offset,
    }


def _location_from_json(raw: object) -> SourceLocation | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise BytecodeFormatError("Instruction source location must be an object or null.")
    required = {"line", "column", "start_offset", "end_offset"}
    if set(raw) != required:
        raise BytecodeFormatError("Instruction source location has invalid fields.")
    values = [raw[key] for key in ("line", "column", "start_offset", "end_offset")]
    if any(type(value) is not int for value in values):
        raise BytecodeFormatError("Source location coordinates must be integers.")
    line, column, start, end = values
    if line < 1 or column < 1 or start < 0 or end < start:
        raise BytecodeFormatError("Source location coordinates are out of range.")
    return SourceLocation(line, column, start, end)


def _chunk_to_json(chunk: CodeChunk) -> dict[str, object]:
    return {
        "name": chunk.name,
        "arity": chunk.arity,
        "local_count": chunk.local_count,
        "instructions": [
            {
                "opcode": instruction.opcode.value,
                "operand": instruction.operand,
                "location": _location_to_json(instruction.location),
            }
            for instruction in chunk.instructions
        ],
    }


def _chunk_from_json(raw: object) -> CodeChunk:
    if not isinstance(raw, dict) or set(raw) != {
        "name", "arity", "local_count", "instructions"
    }:
        raise BytecodeFormatError("Malformed code chunk.")
    name, arity, local_count, raw_instructions = (
        raw["name"], raw["arity"], raw["local_count"], raw["instructions"]
    )
    if not isinstance(name, str):
        raise BytecodeFormatError("Chunk name must be a string.")
    if type(arity) is not int or type(local_count) is not int:
        raise BytecodeFormatError("Chunk arity and local_count must be integers.")
    if not isinstance(raw_instructions, list):
        raise BytecodeFormatError("Chunk instructions must be an array.")

    instructions: list[Instruction] = []
    for index, item in enumerate(raw_instructions):
        if not isinstance(item, dict) or set(item) != {"opcode", "operand", "location"}:
            raise BytecodeFormatError(f"Malformed instruction at index {index}.")
        opcode_name = item["opcode"]
        if not isinstance(opcode_name, str):
            raise BytecodeFormatError(f"Invalid opcode at instruction {index}.")
        try:
            opcode = Opcode(opcode_name)
        except ValueError as exc:
            raise BytecodeFormatError(
                f"Unknown opcode {opcode_name!r} at instruction {index}."
            ) from exc
        operand = item["operand"]
        if operand is not None and type(operand) not in (int, str):
            raise BytecodeFormatError(f"Invalid operand at instruction {index}.")
        instructions.append(
            Instruction(
                opcode=opcode,
                operand=operand,
                location=_location_from_json(item["location"]),
            )
        )
    return CodeChunk(
        name=name,
        instructions=tuple(instructions),
        local_count=local_count,
        arity=arity,
    )


def _function_to_json(
    function: BytecodeFunction,
    *,
    allow_captures: bool = False,
    allow_effects: bool = False,
    allow_tasks: bool = False,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "name": function.name,
        "parameter_types": list(function.parameter_types),
        "return_type": function.return_type,
        "chunk": _chunk_to_json(function.chunk),
    }
    if allow_captures:
        payload["capture_types"] = list(function.capture_types)
    elif function.capture_types:
        raise BytecodeFormatError("Closure captures require bytecode version 8.")
    if allow_effects:
        allowed_effects = {"ConsoleWrite", "FileRead", "FileWrite", "State"}
        if (
            not isinstance(function.effects, tuple)
            or tuple(sorted(set(function.effects))) != function.effects
            or set(function.effects) - allowed_effects
        ):
            raise BytecodeFormatError("Function effects must be sorted and contain known effects.")
        payload["effects"] = list(function.effects)
    elif function.effects:
        raise BytecodeFormatError("Function effects require bytecode version 9.")
    if allow_tasks:
        if type(function.is_task) is not bool:
            raise BytecodeFormatError("Function is_task metadata must be boolean.")
        payload["is_task"] = function.is_task
    elif function.is_task:
        raise BytecodeFormatError("Task function metadata requires bytecode version 10.")
    return payload


def _function_from_json(
    raw: object,
    *,
    allow_captures: bool = False,
    allow_effects: bool = False,
    allow_tasks: bool = False,
) -> BytecodeFunction:
    expected = {"name", "parameter_types", "return_type", "chunk"}
    if allow_captures:
        expected.add("capture_types")
    if allow_effects:
        expected.add("effects")
    if allow_tasks:
        expected.add("is_task")
    if not isinstance(raw, dict) or set(raw) != expected:
        raise BytecodeFormatError("Malformed function metadata.")
    name = raw["name"]
    parameter_types = raw["parameter_types"]
    return_type = raw["return_type"]
    if not isinstance(name, str):
        raise BytecodeFormatError("Function name must be a string.")
    if not isinstance(parameter_types, list) or any(
        not isinstance(item, str) for item in parameter_types
    ):
        raise BytecodeFormatError("Function parameter_types must be a string array.")
    if not isinstance(return_type, str):
        raise BytecodeFormatError("Function return_type must be a string.")
    raw_captures = raw.get("capture_types", [])
    if not isinstance(raw_captures, list) or any(
        not isinstance(item, str) for item in raw_captures
    ):
        raise BytecodeFormatError("Function capture_types must be a string array.")
    raw_effects = raw.get("effects", [])
    raw_is_task = raw.get("is_task", False)
    if type(raw_is_task) is not bool:
        raise BytecodeFormatError("Function is_task metadata must be boolean.")
    allowed_effects = {"ConsoleWrite", "FileRead", "FileWrite", "State"}
    if (
        not isinstance(raw_effects, list)
        or any(not isinstance(item, str) for item in raw_effects)
        or raw_effects != sorted(set(raw_effects))
        or set(raw_effects) - allowed_effects
    ):
        raise BytecodeFormatError("Function effect metadata must be a sorted array of known effects.")
    return BytecodeFunction(
        name=name,
        chunk=_chunk_from_json(raw["chunk"]),
        parameter_types=tuple(parameter_types),
        return_type=return_type,
        capture_types=tuple(raw_captures),
        effects=tuple(raw_effects),
        is_task=raw_is_task,
    )


def _valid_debug_type_name(
    value: str,
    *,
    allow_nominal: bool,
    allow_generic_types: bool = False,
    allow_function_types: bool = False,
    allow_effects: bool = False,
    allow_tasks: bool = False,
) -> bool:
    if value.startswith("Task<") and value.endswith(">"):
        inner = value[5:-1]
        return allow_tasks and bool(inner) and not inner.startswith("Task<") and (inner == "void" or _valid_debug_type_name(inner, allow_nominal=allow_nominal, allow_generic_types=allow_generic_types, allow_function_types=allow_function_types, allow_effects=allow_effects, allow_tasks=allow_tasks))
    if value.endswith("[]"):
        element = value[:-2]
        if allow_generic_types:
            return _valid_debug_type_name(
                element,
                allow_nominal=allow_nominal,
                allow_generic_types=True,
                allow_function_types=allow_function_types,
                allow_effects=allow_effects,
                allow_tasks=allow_tasks,
            )
        return value in {"int[]", "float[]", "bool[]", "string[]"}
    if value in {"int", "float", "bool", "string"}:
        return True
    if value.startswith("fn(") and allow_function_types:
        depth = 0
        close = -1
        for index, character in enumerate(value[2:], start=2):
            if character == "(":
                depth += 1
            elif character == ")":
                depth -= 1
                if depth == 0:
                    close = index
                    break
        if close < 0 or not value.startswith("->", close + 1):
            return False
        raw_params = value[3:close]
        params: list[str] = []
        start = 0
        paren = square = angle = curly = 0
        for index, character in enumerate(raw_params):
            if character == "(": paren += 1
            elif character == ")": paren -= 1
            elif character == "[": square += 1
            elif character == "]": square -= 1
            elif character == "<": angle += 1
            elif character == ">": angle -= 1
            elif character == "{": curly += 1
            elif character == "}": curly -= 1
            elif character == "," and paren == square == angle == curly == 0:
                params.append(raw_params[start:index])
                start = index + 1
        if raw_params:
            params.append(raw_params[start:])
        result_type = value[close + 3:]
        marker = result_type.find("!{")
        if marker >= 0:
            if not allow_effects or not result_type.endswith("}") or result_type.find("!{", marker + 2) >= 0:
                return False
            row = result_type[marker + 2:-1]
            effects = row.split(",") if row else []
            allowed_effects = {"ConsoleWrite", "FileRead", "FileWrite", "State"}
            if effects != sorted(set(effects)) or set(effects) - allowed_effects:
                return False
            result_type = result_type[:marker]
        valid_parameters = all(
            item != "void" and _valid_debug_type_name(
                item,
                allow_nominal=allow_nominal,
                allow_generic_types=allow_generic_types,
                allow_function_types=True,
                allow_effects=allow_effects,
                allow_tasks=allow_tasks,
            )
            for item in params
        )
        valid_result = result_type == "void" or _valid_debug_type_name(
            result_type,
            allow_nominal=allow_nominal,
            allow_generic_types=allow_generic_types,
            allow_function_types=True,
            allow_effects=allow_effects,
        )
        return valid_parameters and valid_result
    return (
        allow_nominal
        and value != "void"
        and value not in BUILTIN_FUNCTIONS
        and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value) is not None
    )


def _debug_info_to_json(
    info: BytecodeDebugInfo | None,
    *,
    allow_nominal: bool = False,
    allow_generic_types: bool = False,
    allow_function_types: bool = False,
    allow_effects: bool = False,
    allow_tasks: bool = False,
) -> dict[str, object] | None:
    if info is None:
        return None
    if not isinstance(info, BytecodeDebugInfo):
        raise BytecodeFormatError("Module debug_info has an invalid type.")
    if info.source_text is not None and (
        not isinstance(info.source_text, str)
        or len(info.source_text) > MAX_DEBUG_SOURCE_CHARS
    ):
        raise BytecodeFormatError("Embedded debug source is invalid or exceeds the size limit.")
    if not isinstance(info.local_symbols, tuple):
        raise BytecodeFormatError("Debug local-symbol table must be an immutable tuple.")
    chunks: list[dict[str, object]] = []
    seen_chunks: set[str] = set()
    for chunk_name, symbols in info.local_symbols:
        if (
            not isinstance(chunk_name, str) or not chunk_name
            or chunk_name in seen_chunks or not isinstance(symbols, tuple)
        ):
            raise BytecodeFormatError("Malformed or duplicate debug chunk metadata.")
        seen_chunks.add(chunk_name)
        locals_payload: list[dict[str, object]] = []
        seen_slots: set[int] = set()
        for symbol in symbols:
            if not isinstance(symbol, BytecodeDebugLocal):
                raise BytecodeFormatError("Malformed debug local-symbol entry.")
            if (
                type(symbol.slot) is not int or symbol.slot < 0
                or symbol.slot in seen_slots
                or not isinstance(symbol.name, str) or not symbol.name
                or not isinstance(symbol.type_name, str)
                or not _valid_debug_type_name(
                    symbol.type_name,
                    allow_nominal=allow_nominal,
                    allow_generic_types=allow_generic_types,
                    allow_function_types=allow_function_types,
                    allow_effects=allow_effects,
                    allow_tasks=allow_tasks,
                )
            ):
                raise BytecodeFormatError("Invalid or duplicate debug local-symbol entry.")
            seen_slots.add(symbol.slot)
            locals_payload.append({
                "slot": symbol.slot,
                "name": symbol.name,
                "type": symbol.type_name,
            })
        chunks.append({"chunk": chunk_name, "locals": locals_payload})
    return {"source_text": info.source_text, "local_symbols": chunks}


def _debug_info_from_json(
    raw: object,
    *,
    allow_nominal: bool = False,
    allow_generic_types: bool = False,
    allow_function_types: bool = False,
    allow_effects: bool = False,
    allow_tasks: bool = False,
) -> BytecodeDebugInfo | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) != {"source_text", "local_symbols"}:
        raise BytecodeFormatError("Malformed embedded debug metadata.")
    source_text = raw["source_text"]
    if source_text is not None and (
        not isinstance(source_text, str)
        or len(source_text) > MAX_DEBUG_SOURCE_CHARS
    ):
        raise BytecodeFormatError("Embedded debug source is invalid or exceeds the size limit.")
    raw_chunks = raw["local_symbols"]
    if not isinstance(raw_chunks, list):
        raise BytecodeFormatError("Debug local-symbol table must be an array.")
    chunks: list[tuple[str, tuple[BytecodeDebugLocal, ...]]] = []
    for chunk in raw_chunks:
        if not isinstance(chunk, dict) or set(chunk) != {"chunk", "locals"}:
            raise BytecodeFormatError("Malformed debug chunk metadata.")
        chunk_name, raw_locals = chunk["chunk"], chunk["locals"]
        if not isinstance(chunk_name, str) or not isinstance(raw_locals, list):
            raise BytecodeFormatError("Malformed debug chunk metadata.")
        symbols: list[BytecodeDebugLocal] = []
        for item in raw_locals:
            if not isinstance(item, dict) or set(item) != {"slot", "name", "type"}:
                raise BytecodeFormatError("Malformed debug local-symbol entry.")
            slot, name, type_name = item["slot"], item["name"], item["type"]
            if (
                type(slot) is not int
                or not isinstance(name, str)
                or not isinstance(type_name, str)
                or not _valid_debug_type_name(
                    type_name,
                    allow_nominal=allow_nominal,
                    allow_generic_types=allow_generic_types,
                    allow_function_types=allow_function_types,
                    allow_effects=allow_effects,
                    allow_tasks=allow_tasks,
                )
            ):
                raise BytecodeFormatError("Debug local-symbol fields have invalid types.")
            symbols.append(BytecodeDebugLocal(slot, name, type_name))
        chunks.append((chunk_name, tuple(symbols)))
    return BytecodeDebugInfo(source_text, tuple(chunks))


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise BytecodeFormatError(f"Duplicate JSON object key: {key!r}.")
        result[key] = value
    return result


class BytecodeSerializer:
    """Encode and decode bytecode versions 1 through 10.

    Version 1 stores a main chunk, version 2 adds function chunks, version 3
    adds optional embedded debug metadata, version 4 adds primitive typed arrays,
    version 5 adds nominal struct/enum operations, version 6 adds algebraic enum
    payloads, version 7 adds recursive and nominal typed arrays, version 8 adds closures,
    and version 9 adds function and entry-point effect metadata, and version 10 adds structured tasks. Older versions remain readable.
    """

    @staticmethod
    def to_bytes(module: BytecodeModule) -> bytes:
        if not isinstance(module, BytecodeModule):
            raise TypeError("module must be a BytecodeModule.")
        if type(module.format_version) is not int or module.format_version not in (
            LEGACY_FORMAT_VERSION, FUNCTIONS_FORMAT_VERSION,
            DEBUG_INFO_FORMAT_VERSION, COLLECTIONS_FORMAT_VERSION,
            NOMINAL_TYPES_FORMAT_VERSION,
            ALGEBRAIC_TYPES_FORMAT_VERSION,
            GENERIC_TYPES_FORMAT_VERSION, CLOSURES_FORMAT_VERSION,
            EFFECTS_FORMAT_VERSION,
            TASKS_FORMAT_VERSION, ACTORS_FORMAT_VERSION,
        ):
            raise BytecodeFormatError(
                f"Cannot write bytecode version {module.format_version}; "
                "supported versions are 1 through 11."
            )
        if module.format_version < FUNCTIONS_FORMAT_VERSION and module.functions:
            raise BytecodeFormatError("Version 1 bytecode cannot contain function chunks.")
        if module.format_version < DEBUG_INFO_FORMAT_VERSION and module.debug_info is not None:
            raise BytecodeFormatError("Embedded debug metadata requires bytecode version 3.")
        allowed_effects = {"ConsoleWrite", "FileRead", "FileWrite", "State"}
        if module.format_version < ACTORS_FORMAT_VERSION and module.actor_definitions:
            raise BytecodeFormatError("Actor metadata requires bytecode version 11.")
        if module.format_version < EFFECTS_FORMAT_VERSION and (
            module.required_effects or any(function.effects for function in module.functions)
        ):
            raise BytecodeFormatError("Effect metadata requires bytecode version 9.")
        if (
            tuple(sorted(set(module.required_effects))) != module.required_effects
            or set(module.required_effects) - allowed_effects
        ):
            raise BytecodeFormatError("Module required_effects must be sorted and contain known effects.")
        if any(not is_constant(value) for value in module.constants):
            raise BytecodeFormatError("Module contains an unsupported constant.")

        try:
            payload: dict[str, object] = {
                "magic": "RIFAI",
                "format_version": module.format_version,
                "source_name": module.source_name,
                "constants": [_constant_to_json(value) for value in module.constants],
                "main": _chunk_to_json(module.main),
            }
            if module.format_version >= ACTORS_FORMAT_VERSION:
                payload["actors"] = [_actor_to_json(item) for item in module.actor_definitions]
            if module.format_version >= EFFECTS_FORMAT_VERSION:
                payload["required_effects"] = list(module.required_effects)
            if module.format_version >= FUNCTIONS_FORMAT_VERSION:
                payload["functions"] = [
                    _function_to_json(
                        function,
                        allow_captures=module.format_version >= CLOSURES_FORMAT_VERSION,
                        allow_effects=module.format_version >= EFFECTS_FORMAT_VERSION,
                        allow_tasks=module.format_version >= TASKS_FORMAT_VERSION,
                    ) for function in module.functions
                ]
            if module.format_version >= DEBUG_INFO_FORMAT_VERSION:
                payload["debug_info"] = _debug_info_to_json(
                    module.debug_info,
                    allow_nominal=module.format_version >= NOMINAL_TYPES_FORMAT_VERSION,
                    allow_generic_types=module.format_version >= GENERIC_TYPES_FORMAT_VERSION,
                    allow_function_types=module.format_version >= CLOSURES_FORMAT_VERSION,
                    allow_effects=module.format_version >= EFFECTS_FORMAT_VERSION,
                    allow_tasks=module.format_version >= TASKS_FORMAT_VERSION,
                )
            encoded = json.dumps(
                payload,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        except (AttributeError, TypeError, ValueError, UnicodeEncodeError) as exc:
            if isinstance(exc, BytecodeFormatError):
                raise
            raise BytecodeFormatError(f"Unable to serialize bytecode: {exc}") from exc

        data = MAGIC + encoded
        if len(data) > MAX_BYTECODE_SIZE:
            raise BytecodeFormatError("Bytecode module exceeds the maximum file size.")
        return data

    @staticmethod
    def from_bytes(data: bytes) -> BytecodeModule:
        if not isinstance(data, bytes):
            raise TypeError("data must be bytes.")
        if len(data) > MAX_BYTECODE_SIZE:
            raise BytecodeFormatError("Bytecode module exceeds the maximum file size.")
        if not data.startswith(MAGIC):
            raise BytecodeFormatError("Invalid Rifa'i bytecode magic header.")
        try:
            payload = json.loads(
                data[len(MAGIC):].decode("utf-8"),
                object_pairs_hook=_unique_object,
            )
        except BytecodeFormatError:
            raise
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
            raise BytecodeFormatError(f"Invalid bytecode payload: {exc}") from exc

        if not isinstance(payload, dict):
            raise BytecodeFormatError("Bytecode module has an invalid top-level structure.")
        version = payload.get("format_version")
        if type(version) is not int or version not in (
            LEGACY_FORMAT_VERSION, FUNCTIONS_FORMAT_VERSION,
            DEBUG_INFO_FORMAT_VERSION, COLLECTIONS_FORMAT_VERSION,
            NOMINAL_TYPES_FORMAT_VERSION,
            ALGEBRAIC_TYPES_FORMAT_VERSION,
            GENERIC_TYPES_FORMAT_VERSION, CLOSURES_FORMAT_VERSION,
            EFFECTS_FORMAT_VERSION,
            TASKS_FORMAT_VERSION, ACTORS_FORMAT_VERSION,
        ):
            raise BytecodeFormatError(
                f"Unsupported bytecode version {version!r}; supported versions are 1 through 11."
            )

        expected_fields = {"magic", "format_version", "source_name", "constants", "main"}
        if version >= FUNCTIONS_FORMAT_VERSION:
            expected_fields.add("functions")
        if version >= DEBUG_INFO_FORMAT_VERSION:
            expected_fields.add("debug_info")
        if version >= EFFECTS_FORMAT_VERSION:
            expected_fields.add("required_effects")
        if version >= ACTORS_FORMAT_VERSION:
            expected_fields.add("actors")
        if set(payload) != expected_fields:
            raise BytecodeFormatError("Bytecode module has an invalid top-level structure.")
        if payload["magic"] != "RIFAI":
            raise BytecodeFormatError("Bytecode magic identifier does not match.")
        source_name = payload["source_name"]
        if source_name is not None and not isinstance(source_name, str):
            raise BytecodeFormatError("source_name must be a string or null.")
        raw_constants = payload["constants"]
        if not isinstance(raw_constants, list):
            raise BytecodeFormatError("Constant pool must be an array.")
        constants = tuple(_constant_from_json(item) for item in raw_constants)
        main = _chunk_from_json(payload["main"])

        raw_functions = payload.get("functions", [])
        if not isinstance(raw_functions, list):
            raise BytecodeFormatError("Function table must be an array.")
        functions = tuple(
            _function_from_json(
                item,
                allow_captures=version >= CLOSURES_FORMAT_VERSION,
                allow_effects=version >= EFFECTS_FORMAT_VERSION,
                allow_tasks=version >= TASKS_FORMAT_VERSION,
            )
            for item in raw_functions
        )
        debug_info = _debug_info_from_json(
                payload.get("debug_info"),
                allow_nominal=version >= NOMINAL_TYPES_FORMAT_VERSION,
                allow_generic_types=version >= GENERIC_TYPES_FORMAT_VERSION,
            allow_function_types=version >= CLOSURES_FORMAT_VERSION,
            allow_effects=version >= EFFECTS_FORMAT_VERSION,
                allow_tasks=version >= TASKS_FORMAT_VERSION,
            )
        raw_required_effects = payload.get("required_effects", [])
        allowed_effects = {"ConsoleWrite", "FileRead", "FileWrite", "State"}
        if (
            not isinstance(raw_required_effects, list)
            or any(not isinstance(item, str) for item in raw_required_effects)
            or raw_required_effects != sorted(set(raw_required_effects))
            or set(raw_required_effects) - allowed_effects
        ):
            raise BytecodeFormatError("Module required_effects must be a sorted array of known effects.")
        raw_actors = payload.get("actors", [])
        if not isinstance(raw_actors, list):
            raise BytecodeFormatError("Actor metadata must be an array.")
        actors = tuple(_actor_from_json(item) for item in raw_actors)
        return BytecodeModule(
            constants=constants,
            main=main,
            source_name=source_name,
            format_version=version,
            functions=functions,
            debug_info=debug_info,
            required_effects=tuple(raw_required_effects),
            actor_definitions=actors,
        )

    @classmethod
    def write(cls, module: BytecodeModule, path: str | Path) -> None:
        """Write a complete bytecode file atomically in the destination directory."""
        data = cls.to_bytes(module)
        target = Path(path)
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                prefix=f".{target.name}.",
                suffix=".tmp",
                dir=target.parent,
                delete=False,
            ) as temporary:
                temporary_path = Path(temporary.name)
                temporary.write(data)
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary_path, target)
            temporary_path = None
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    @classmethod
    def read(cls, path: str | Path) -> BytecodeModule:
        """Read at most the format limit plus one byte before rejecting oversized files."""
        target = Path(path)
        with target.open("rb") as stream:
            data = stream.read(MAX_BYTECODE_SIZE + 1)
        if len(data) > MAX_BYTECODE_SIZE:
            raise BytecodeFormatError("Bytecode module exceeds the maximum file size.")
        return cls.from_bytes(data)
