"""Structural and control-flow verification for Rifa'i bytecode."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import re

from rifai.bytecode.chunk import BytecodeFunction, CodeChunk
from rifai.bytecode.instructions import (
    Instruction,
    Opcode,
    SourceLocation,
    expected_operand_kind,
    stack_delta,
    stack_requirement,
)
from rifai.bytecode.module import (
    ActorDefinition,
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
    is_constant,
)
from rifai.errors.diagnostics import Diagnostic, DiagnosticPhase
from rifai.stdlib import BUILTIN_ARITIES, BUILTIN_FUNCTIONS

_ALLOWED_VALUE_TYPES = frozenset({"int", "float", "bool", "string", "int[]", "float[]", "bool[]", "string[]"})
_ALLOWED_RETURN_TYPES = _ALLOWED_VALUE_TYPES | {"void"}
MAX_CONSTANT_COUNT = 500_000
MAX_FUNCTION_COUNT = 100_000
MAX_INSTRUCTIONS_PER_CHUNK = 1_000_000
MAX_LOCAL_COUNT = 100_000
MAX_CONSTANT_STRING_CHARS = 16 * 1024 * 1024
MAX_DEBUG_SOURCE_CHARS = 8 * 1024 * 1024
MAX_TYPE_NAME_CHARS = 512


def _is_identifier(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value))


def _is_nominal_type_name(value: str) -> bool:
    return (
        _is_identifier(value)
        and value != "void"
        and value not in BUILTIN_FUNCTIONS
        and value not in _ALLOWED_VALUE_TYPES
    )


def _valid_type_name(
    value: str,
    allow_nominal: bool,
    *,
    allow_closures: bool = False,
    allow_effects: bool = False,
) -> bool:
    if not isinstance(value, str) or not value or len(value) > MAX_TYPE_NAME_CHARS:
        return False
    if value.endswith("[]"):
        return _valid_type_name(
            value[:-2],
            allow_nominal,
            allow_closures=allow_closures,
            allow_effects=allow_effects,
        )
    if value in {"int", "float", "bool", "string"}:
        return True
    if value.startswith("fn("):
        return _valid_function_type_name(
            value,
            allow_nominal=allow_nominal,
            allow_closures=allow_closures,
            allow_effects=allow_effects,
        )
    return allow_nominal and _is_nominal_type_name(value)


def _valid_versioned_type_name(
    value: str,
    supports_nominal: bool,
    supports_generic: bool,
    supports_closures: bool = False,
    supports_effects: bool = False,
    supports_tasks: bool = False,
    supports_actors: bool = False,
) -> bool:
    if not isinstance(value, str) or not value or len(value) > MAX_TYPE_NAME_CHARS:
        return False
    if value == "void":
        return False
    if value.startswith("Actor<") and value.endswith(">"):
        inner_actor = value[6:-1]
        return supports_actors and _is_identifier(inner_actor)
    if value.startswith("Task<") and value.endswith(">"):
        inner = value[5:-1]
        if not supports_tasks or not inner or inner.startswith("Task<"):
            return False
        return inner == "void" or _valid_versioned_type_name(
            inner, supports_nominal, supports_generic, supports_closures, supports_effects, False, supports_actors
        )
    if value in _ALLOWED_VALUE_TYPES:
        return True
    if supports_closures and value.startswith("fn("):
        return _valid_function_type_name(
            value,
            allow_nominal=supports_nominal,
            allow_closures=True,
            allow_effects=supports_effects,
            allow_actors=supports_actors,
        )
    if supports_generic and value.endswith("[]"):
        return _valid_versioned_type_name(
            value[:-2],
            supports_nominal,
            supports_generic,
            supports_closures,
            supports_effects,
            supports_tasks,
            supports_actors,
        )
    return supports_nominal and _is_nominal_type_name(value)


def _split_signature_types(raw: str) -> tuple[str, ...]:
    if not raw:
        return ()
    parts: list[str] = []
    start = 0
    paren = square = angle = curly = 0
    for index, character in enumerate(raw):
        if character == "(": paren += 1
        elif character == ")": paren -= 1
        elif character == "[": square += 1
        elif character == "]": square -= 1
        elif character == "<": angle += 1
        elif character == ">": angle -= 1
        elif character == "{": curly += 1
        elif character == "}": curly -= 1
        elif character == "," and paren == square == angle == curly == 0:
            parts.append(raw[start:index])
            start = index + 1
    parts.append(raw[start:])
    return tuple(parts)


def _parse_function_type_name(
    value: str,
) -> tuple[tuple[str, ...], str, tuple[str, ...] | None] | None:
    if not isinstance(value, str) or not value.startswith("fn("):
        return None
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
        return None
    result = value[close + 3:]
    effects: tuple[str, ...] | None = None
    marker = result.find("!{")
    if marker >= 0:
        if not result.endswith("}") or result.find("!{", marker + 2) >= 0:
            return None
        raw_effects = result[marker + 2:-1]
        effects = tuple(raw_effects.split(",")) if raw_effects else ()
        allowed = {"ConsoleWrite", "FileRead", "FileWrite", "State"}
        if effects != tuple(sorted(set(effects))) or set(effects) - allowed:
            return None
        result = result[:marker]
    return _split_signature_types(value[3:close]), result, effects


def _valid_function_type_name(
    value: str,
    *,
    allow_nominal: bool,
    allow_closures: bool,
    allow_effects: bool = False,
    allow_actors: bool = False,
) -> bool:
    if not allow_closures:
        return False
    parsed = _parse_function_type_name(value)
    if parsed is None:
        return False
    marker = value.find("!{")
    if marker >= 0:
        if not allow_effects or not value.endswith("}") or value.find("!{", marker + 2) >= 0:
            return False
        row = value[marker + 2:-1]
        effects = row.split(",") if row else []
        allowed_effects = {"ConsoleWrite", "FileRead", "FileWrite", "State"}
        if (
            effects != sorted(set(effects))
            or set(effects) - allowed_effects
        ):
            return False
    parameters, result, _declared_effects = parsed
    return (
        all(
            item != "void"
            and _valid_versioned_type_name(
                item,
                supports_nominal=allow_nominal,
                supports_generic=True,
                supports_closures=True,
                supports_effects=allow_effects,
                supports_actors=allow_actors,
            )
            for item in parameters
        )
        and (
            result == "void"
            or _valid_versioned_type_name(
                result,
                supports_nominal=allow_nominal,
                supports_generic=True,
                supports_closures=True,
                supports_effects=allow_effects,
                supports_actors=allow_actors,
            )
        )
    )


def _valid_struct_schema(
    value: str,
    *,
    allow_generic_types: bool = False,
    allow_closures: bool = False,
    allow_effects: bool = False,
    allow_actors: bool = False,
) -> bool:
    if len(value) > 4096 or "|" not in value:
        return False
    type_name, fields = value.split("|", 1)
    if not _is_nominal_type_name(type_name) or not fields:
        return False
    seen: set[str] = set()
    for field in _split_signature_types(fields):
        if ":" not in field:
            return False
        name, field_type = field.split(":", 1)
        if not _is_identifier(name) or name in seen:
            return False
        if not _valid_versioned_type_name(
            field_type,
            supports_nominal=True,
            supports_generic=allow_generic_types,
            supports_closures=allow_closures,
            supports_effects=allow_effects,
            supports_actors=allow_actors,
        ):
            return False
        seen.add(name)
    return bool(seen)


def _valid_enum_variant(value: str) -> bool:
    if len(value) > 4096 or value.count("|") != 2:
        return False
    type_name, variants_text, active = value.split("|")
    if not _is_nominal_type_name(type_name) or not _is_identifier(active):
        return False
    variants = variants_text.split(",") if variants_text else []
    return (
        0 < len(variants) <= 256
        and all(_is_identifier(item) for item in variants)
        and len(set(variants)) == len(variants)
        and active in variants
    )


def _valid_enum_payload_schema(
    value: str,
    *,
    allow_generic_types: bool = False,
    allow_closures: bool = False,
    allow_effects: bool = False,
    allow_actors: bool = False,
) -> bool:
    if len(value) > 4096 or value.count("|") != 2:
        return False
    enum_name, variant, payload_text = value.split("|", 2)
    if not _is_nominal_type_name(enum_name) or not _is_identifier(variant):
        return False
    payload_types = _split_signature_types(payload_text) if payload_text else ()
    return len(payload_types) <= 256 and all(
        _valid_versioned_type_name(
            item,
            supports_nominal=True,
            supports_generic=allow_generic_types,
            supports_closures=allow_closures,
            supports_effects=allow_effects,
            supports_actors=allow_actors,
        )
        for item in payload_types
    )


def _valid_enum_test(value: str) -> bool:
    return (
        len(value) <= 512
        and value.count("|") == 1
        and all(_is_identifier(item) for item in value.split("|"))
        and _is_nominal_type_name(value.split("|", 1)[0])
    )


def _valid_enum_payload_access(
    value: str,
    *,
    allow_generic_types: bool = False,
    allow_closures: bool = False,
    allow_effects: bool = False,
    allow_actors: bool = False,
) -> bool:
    if len(value) > 1024 or value.count("|") != 3:
        return False
    enum_name, variant, index_text, expected = value.split("|", 3)
    return (
        _is_nominal_type_name(enum_name)
        and _is_identifier(variant)
        and index_text.isdigit()
        and int(index_text) <= 255
        and _valid_versioned_type_name(
            expected,
            supports_nominal=True,
            supports_generic=allow_generic_types,
            supports_closures=allow_closures,
            supports_effects=allow_effects,
            supports_actors=allow_actors,
        )
    )


@dataclass(frozen=True, slots=True)
class BytecodeValidationResult:
    """Result of validating a bytecode module."""

    diagnostics: tuple[Diagnostic, ...]

    @property
    def is_valid(self) -> bool:
        return not self.diagnostics


class BytecodeVerifier:
    """Validate module structure and operand-stack data flow before execution."""

    def verify(self, module: BytecodeModule) -> BytecodeValidationResult:
        diagnostics: list[Diagnostic] = []

        def report(message: str, instruction: Instruction | None = None) -> None:
            location = (
                instruction.location
                if isinstance(instruction, Instruction)
                and isinstance(instruction.location, SourceLocation)
                else None
            )
            diagnostics.append(
                Diagnostic(
                    phase=DiagnosticPhase.BYTECODE,
                    message=message,
                    line=location.line if location else 1,
                    column=location.column if location else 1,
                    start_offset=location.start_offset if location else None,
                    end_offset=location.end_offset if location else None,
                )
            )

        if not isinstance(module, BytecodeModule):
            report("Expected a BytecodeModule instance.")
            return BytecodeValidationResult(tuple(diagnostics))
        if type(module.format_version) is not int or module.format_version not in (
            LEGACY_FORMAT_VERSION,
            FUNCTIONS_FORMAT_VERSION,
            DEBUG_INFO_FORMAT_VERSION,
            COLLECTIONS_FORMAT_VERSION,
            NOMINAL_TYPES_FORMAT_VERSION,
            ALGEBRAIC_TYPES_FORMAT_VERSION,
            GENERIC_TYPES_FORMAT_VERSION,
            CLOSURES_FORMAT_VERSION,
            EFFECTS_FORMAT_VERSION,
            TASKS_FORMAT_VERSION,
            ACTORS_FORMAT_VERSION,
        ):
            report(f"Unsupported bytecode version {module.format_version!r}.")
        if module.source_name is not None and not isinstance(module.source_name, str):
            report("Module source_name must be a string or null.")
        if not isinstance(module.constants, tuple):
            report("Module constants must be an immutable tuple.")
        else:
            if len(module.constants) > MAX_CONSTANT_COUNT:
                report(f"Constant pool exceeds the limit ({MAX_CONSTANT_COUNT}).")
                return BytecodeValidationResult(tuple(diagnostics))
            for index, value in enumerate(module.constants):
                if not is_constant(value):
                    report(f"Constant pool entry {index} has an unsupported value.")
                elif type(value) is str and len(value) > MAX_CONSTANT_STRING_CHARS:
                    report(
                        f"Constant pool string {index} exceeds the size limit "
                        f"({MAX_CONSTANT_STRING_CHARS} characters)."
                    )

        if not isinstance(module.main, CodeChunk):
            report("Module main must be a CodeChunk.")
            return BytecodeValidationResult(tuple(diagnostics))
        if not isinstance(module.functions, tuple):
            report("Module functions must be an immutable tuple.")
            return BytecodeValidationResult(tuple(diagnostics))
        if len(module.functions) > MAX_FUNCTION_COUNT:
            report(f"Function table exceeds the limit ({MAX_FUNCTION_COUNT}).")
            return BytecodeValidationResult(tuple(diagnostics))
        supports_functions = (
            type(module.format_version) is int
            and module.format_version >= FUNCTIONS_FORMAT_VERSION
        )
        supports_debug_info = (
            type(module.format_version) is int
            and module.format_version >= DEBUG_INFO_FORMAT_VERSION
        )
        supports_collections = (
            type(module.format_version) is int
            and module.format_version >= COLLECTIONS_FORMAT_VERSION
        )
        supports_nominal_types = (
            type(module.format_version) is int
            and module.format_version >= NOMINAL_TYPES_FORMAT_VERSION
        )
        supports_algebraic_types = (
            type(module.format_version) is int
            and module.format_version >= ALGEBRAIC_TYPES_FORMAT_VERSION
        )
        supports_generic_types = (
            type(module.format_version) is int
            and module.format_version >= GENERIC_TYPES_FORMAT_VERSION
        )
        supports_closures = (
            type(module.format_version) is int
            and module.format_version >= CLOSURES_FORMAT_VERSION
        )
        supports_effects = (
            type(module.format_version) is int
            and module.format_version >= EFFECTS_FORMAT_VERSION
        )
        supports_tasks = (
            type(module.format_version) is int
            and module.format_version >= TASKS_FORMAT_VERSION
        )
        supports_actors = (
            type(module.format_version) is int
            and module.format_version >= ACTORS_FORMAT_VERSION
        )
        allowed_effects = {"ConsoleWrite", "FileRead", "FileWrite", "State"}
        if not isinstance(module.required_effects, tuple):
            report("Module required_effects must be an immutable tuple.")
        elif (
            not supports_effects and module.required_effects
        ):
            report("Module effect metadata requires bytecode version 9.")
        elif (
            tuple(sorted(set(module.required_effects))) != module.required_effects
            or set(module.required_effects) - allowed_effects
        ):
            report("Module required_effects contains unknown, duplicate, or unsorted effects.")
        if not supports_functions and module.functions:
            report("Version 1 bytecode cannot contain function chunks.")
        if not supports_debug_info and module.debug_info is not None:
            report("Embedded debug metadata requires bytecode version 3.")
        if module.debug_info is not None:
            info = module.debug_info
            if not isinstance(info, BytecodeDebugInfo):
                report("Module debug_info has an invalid type.")
            else:
                if info.source_text is not None:
                    if not isinstance(info.source_text, str):
                        report("Embedded debug source must be a string or null.")
                    elif len(info.source_text) > MAX_DEBUG_SOURCE_CHARS:
                        report("Embedded debug source exceeds the size limit.")
                chunk_limits: dict[str, int | None] = {
                    "<main>": (
                        module.main.local_count
                        if type(module.main.local_count) is int
                        else None
                    )
                }
                for item in module.functions:
                    if isinstance(item, BytecodeFunction) and isinstance(item.chunk, CodeChunk):
                        chunk_limits[item.name] = (
                            item.chunk.local_count
                            if type(item.chunk.local_count) is int
                            else None
                        )
                if not isinstance(info.local_symbols, tuple):
                    report("Debug local-symbol table must be an immutable tuple.")
                else:
                    seen_chunks: set[str] = set()
                    for entry in info.local_symbols:
                        if not isinstance(entry, tuple) or len(entry) != 2:
                            report("Debug chunk metadata entry is malformed.")
                            continue
                        chunk_name, symbols = entry
                        if not isinstance(chunk_name, str) or chunk_name not in chunk_limits:
                            report("Debug metadata references an unknown code chunk.")
                            continue
                        if chunk_name in seen_chunks:
                            report(f"Duplicate debug metadata for chunk '{chunk_name}'.")
                            continue
                        seen_chunks.add(chunk_name)
                        if not isinstance(symbols, tuple):
                            report(f"Debug symbols for '{chunk_name}' must be an immutable tuple.")
                            continue
                        seen_slots: set[int] = set()
                        for symbol in symbols:
                            if not isinstance(symbol, BytecodeDebugLocal):
                                report(f"Debug metadata for '{chunk_name}' contains an invalid local.")
                                continue
                            chunk_size = chunk_limits[chunk_name]
                            if (
                                type(symbol.slot) is not int
                                or symbol.slot < 0
                                or chunk_size is None
                                or symbol.slot >= chunk_size
                            ):
                                report(f"Debug local slot in '{chunk_name}' is out of range.")
                            elif symbol.slot in seen_slots:
                                report(f"Duplicate debug local slot {symbol.slot} in '{chunk_name}'.")
                            else:
                                seen_slots.add(symbol.slot)
                            if not isinstance(symbol.name, str) or not symbol.name:
                                report(f"Debug local in '{chunk_name}' has an invalid name.")
                            if not isinstance(symbol.type_name, str) or not (
                                _valid_function_type_name(
                                    symbol.type_name,
                                    allow_nominal=supports_nominal_types,
                                    allow_closures=supports_closures,
                                    allow_effects=supports_effects,
                                    allow_actors=supports_actors,
                                )
                                if symbol.type_name.startswith("fn(")
                                else _valid_versioned_type_name(
                                    symbol.type_name,
                                    supports_nominal_types,
                                    supports_generic_types,
                                    supports_closures,
                                    supports_effects,
                                    supports_tasks,
                                    supports_actors,
                                )
                            ):
                                report(f"Debug local in '{chunk_name}' has an invalid type.")
                            elif not supports_collections and symbol.type_name.endswith("[]"):
                                report(
                                    f"Array debug local types require bytecode version "
                                    f"{COLLECTIONS_FORMAT_VERSION}."
                                )

        function_by_name: dict[str, BytecodeFunction] = {}
        seen_function_names: set[str] = set()
        for function in module.functions:
            if not isinstance(function, BytecodeFunction):
                report("Function table contains an invalid entry.")
                continue
            if not isinstance(function.is_task, bool):
                report(f"Function '{function.name}' is_task metadata must be boolean.")
            elif function.is_task and not supports_tasks:
                report(f"Function '{function.name}' task metadata requires bytecode version 10.")
            if function.is_task and function.capture_types:
                report(f"Task function '{function.name}' cannot have closure captures.")
            if not isinstance(function.name, str) or not function.name:
                report("Function names must be non-empty strings.")
                continue
            if function.name in seen_function_names:
                report(f"Duplicate function '{function.name}' in bytecode module.")
                continue
            seen_function_names.add(function.name)
            if not isinstance(function.chunk, CodeChunk):
                report(f"Function '{function.name}' has an invalid code chunk.")
                continue
            if function.chunk.name != function.name:
                report(f"Function '{function.name}' chunk name does not match its metadata.")
            parameter_types_valid = (
                isinstance(function.parameter_types, tuple)
                and all(
                    isinstance(item, str) and (
                        _valid_function_type_name(item, allow_nominal=supports_nominal_types, allow_closures=supports_closures, allow_effects=supports_effects, allow_actors=supports_actors)
                        if item.startswith("fn(")
                        else _valid_versioned_type_name(
                            item, supports_nominal_types, supports_generic_types,
                            supports_closures, supports_effects, supports_tasks, supports_actors
                        )
                    )
                    for item in function.parameter_types
                )
            )
            captures_valid = (
                isinstance(function.capture_types, tuple)
                and (supports_closures or not function.capture_types)
                and all(
                    isinstance(item, str) and (
                        _valid_function_type_name(item, allow_nominal=True, allow_closures=True, allow_effects=supports_effects, allow_actors=supports_actors)
                        if item.startswith("fn(")
                        else _valid_versioned_type_name(
                            item, supports_nominal_types, supports_generic_types,
                            supports_closures, supports_effects, supports_tasks, supports_actors
                        )
                    )
                    for item in function.capture_types
                )
            )
            if not captures_valid:
                report(f"Function '{function.name}' has invalid capture types or requires bytecode v8.")
            if not isinstance(function.effects, tuple):
                report(f"Function '{function.name}' effects must be an immutable tuple.")
            elif not supports_effects and function.effects:
                report(f"Function '{function.name}' effect metadata requires bytecode version 9.")
            elif (
                tuple(sorted(set(function.effects))) != function.effects
                or set(function.effects) - allowed_effects
            ):
                report(f"Function '{function.name}' has invalid effect metadata.")
            if not parameter_types_valid:
                report(f"Function '{function.name}' has invalid parameter types.")
            return_type_valid = (
                isinstance(function.return_type, str)
                and (
                    function.return_type == "void"
                    or (
                        _valid_function_type_name(function.return_type, allow_nominal=supports_nominal_types, allow_closures=supports_closures, allow_effects=supports_effects, allow_actors=supports_actors)
                        if function.return_type.startswith("fn(")
                        else _valid_versioned_type_name(
                            function.return_type, supports_nominal_types, supports_generic_types, supports_closures, supports_effects, supports_tasks, supports_actors
                        )
                    )
                )
            )
            if not return_type_valid:
                report(f"Function '{function.name}' has an invalid return type.")
            if not supports_collections and parameter_types_valid and any(
                item.endswith("[]") for item in function.parameter_types
            ):
                report(
                    f"Function '{function.name}' array parameters require bytecode version "
                    f"{COLLECTIONS_FORMAT_VERSION}."
                )
            if (
                not supports_collections
                and return_type_valid
                and function.return_type.endswith("[]")
            ):
                report(
                    f"Function '{function.name}' array return type requires bytecode version "
                    f"{COLLECTIONS_FORMAT_VERSION}."
                )
            if (
                parameter_types_valid
                and function.chunk.arity != len(function.parameter_types) + len(function.capture_types)
            ):
                report(f"Function '{function.name}' arity does not match its signature.")
            # Only well-formed signatures are valid CALL targets. This prevents
            # malformed metadata from crashing call-stack verification below.
            if parameter_types_valid and return_type_valid and captures_valid:
                function_by_name[function.name] = function

        actor_definitions = module.actor_definitions
        if not isinstance(actor_definitions, tuple):
            report("Module actor_definitions must be an immutable tuple.")
            actor_definitions = ()
        if actor_definitions and not supports_actors:
            report("Actor metadata requires bytecode version 11.")
        actor_by_name: dict[str, ActorDefinition] = {}
        for actor in actor_definitions:
            if not isinstance(actor, ActorDefinition):
                report("Actor metadata table contains an invalid entry.")
                continue
            if (
                not isinstance(actor.name, str) or not _is_identifier(actor.name)
                or not isinstance(actor.state_type, str) or not _is_identifier(actor.state_type)
            ):
                report("Actor metadata contains an invalid actor or state type name.")
                continue
            if actor.name in actor_by_name:
                report(f"Duplicate actor metadata for '{actor.name}'.")
                continue
            if not isinstance(actor.fields, tuple) or not actor.fields:
                report(f"Actor '{actor.name}' must have a non-empty immutable state schema.")
                continue
            if not isinstance(actor.methods, tuple) or not actor.methods:
                report(f"Actor '{actor.name}' must have a non-empty immutable message table.")
                continue
            field_names: set[str] = set()
            fields_valid = True
            for field in actor.fields:
                if (
                    not isinstance(field.name, str) or not _is_identifier(field.name)
                    or field.name in field_names
                    or not isinstance(field.type_name, str)
                    or field.type_name not in _ALLOWED_VALUE_TYPES
                ):
                    report(f"Actor '{actor.name}' has an invalid or duplicate state field.")
                    fields_valid = False
                    continue
                field_names.add(field.name)
                base_type = field.type_name[:-2] if field.type_name.endswith("[]") else field.type_name
                expected_default_type = {"int": int, "float": float, "bool": bool, "string": str}.get(base_type)
                default = field.default_value
                if expected_default_type is None:
                    fields_valid = False
                elif field.type_name.endswith("[]"):
                    if not isinstance(default, tuple) or any(type(item) is not expected_default_type for item in default):
                        report(f"Actor '{actor.name}' state field '{field.name}' has an invalid array default.")
                        fields_valid = False
                elif type(default) is not expected_default_type:
                    report(f"Actor '{actor.name}' state field '{field.name}' has a default that does not match its type.")
                    fields_valid = False
            method_names: set[str] = set()
            methods_valid = True
            for method in actor.methods:
                if (
                    not isinstance(method.name, str) or not _is_identifier(method.name)
                    or method.name in method_names
                    or not isinstance(method.function_name, str)
                    or not _is_identifier(method.function_name)
                    or not method.function_name.startswith(f"__rifai_actor_{actor.name}_")
                    or not isinstance(method.parameter_types, tuple)
                    or any(
                        not isinstance(item, str) or not _valid_versioned_type_name(
                            item, supports_nominal_types, supports_generic_types,
                            supports_closures, supports_effects, supports_tasks, supports_actors
                        )
                        for item in method.parameter_types
                    )
                    or not isinstance(method.return_type, str)
                    or (
                        method.return_type != "void"
                        and not _valid_versioned_type_name(
                            method.return_type, supports_nominal_types, supports_generic_types,
                            supports_closures, supports_effects, supports_tasks, supports_actors
                        )
                    )
                    or not isinstance(method.effects, tuple)
                    or tuple(sorted(set(method.effects))) != method.effects
                    or set(method.effects) - allowed_effects
                ):
                    report(f"Actor '{actor.name}' has an invalid or duplicate message method.")
                    methods_valid = False
                    continue
                method_names.add(method.name)
                target = function_by_name.get(method.function_name)
                expected_parameters = (actor.state_type, *method.parameter_types)
                if (
                    target is None or target.is_task or target.capture_types
                    or target.parameter_types != expected_parameters
                    or target.return_type != method.return_type
                    or target.effects != method.effects
                ):
                    report(f"Actor '{actor.name}' message '{method.name}' does not match its private handler function.")
                    methods_valid = False
            if fields_valid and methods_valid:
                actor_by_name[actor.name] = actor

        chunks: list[tuple[str, CodeChunk, str | None, bool]] = [
            ("<main>", module.main, None, True)
        ]
        for function in module.functions:
            if isinstance(function, BytecodeFunction) and isinstance(function.chunk, CodeChunk):
                chunks.append((function.name, function.chunk, function.return_type, False))

        for chunk_name, chunk, return_type, is_main in chunks:
            if not isinstance(chunk.name, str) or not chunk.name:
                report(f"Code chunk '{chunk_name}' must have a non-empty name.")
            if type(chunk.arity) is not int or chunk.arity < 0:
                report(f"Code chunk '{chunk_name}' arity must be non-negative.")
            if type(chunk.local_count) is not int or chunk.local_count < 0:
                report(f"Code chunk '{chunk_name}' local_count must be non-negative.")
            elif chunk.local_count > MAX_LOCAL_COUNT:
                report(
                    f"Code chunk '{chunk_name}' local_count exceeds the limit "
                    f"({MAX_LOCAL_COUNT})."
                )
            elif type(chunk.arity) is int and chunk.arity > chunk.local_count:
                report(f"Code chunk '{chunk_name}' arity cannot exceed local_count.")

            instructions = chunk.instructions
            if not isinstance(instructions, tuple):
                report(f"Code chunk '{chunk_name}' instructions must be a tuple.")
                continue
            if len(instructions) > MAX_INSTRUCTIONS_PER_CHUNK:
                report(
                    f"Code chunk '{chunk_name}' exceeds the instruction limit "
                    f"({MAX_INSTRUCTIONS_PER_CHUNK})."
                )
                continue
            if not instructions:
                report(f"Code chunk '{chunk_name}' is empty.")
                continue

            if is_main:
                if (
                    not isinstance(instructions[-1], Instruction)
                    or instructions[-1].opcode is not Opcode.HALT
                ):
                    report("The main chunk must end with HALT.")
                halt_positions = [
                    index for index, item in enumerate(instructions)
                    if isinstance(item, Instruction) and item.opcode is Opcode.HALT
                ]
                if len(halt_positions) != 1 or (
                    halt_positions and halt_positions[0] != len(instructions) - 1
                ):
                    report("The main chunk must contain exactly one final HALT.")
            elif not any(
                isinstance(item, Instruction) and item.opcode is Opcode.RETURN
                for item in instructions
            ):
                report(f"Function '{chunk_name}' has no RETURN instruction.")

            structurally_valid: set[int] = set()
            for index, instruction in enumerate(instructions):
                if not isinstance(instruction, Instruction):
                    report(f"Instruction {index} in '{chunk_name}' is invalid.")
                    continue
                if not isinstance(instruction.opcode, Opcode):
                    report(f"Instruction {index} in '{chunk_name}' has an unknown opcode.")
                    continue

                location = instruction.location
                if location is not None:
                    if not isinstance(location, SourceLocation):
                        report(
                            f"Instruction {index} in '{chunk_name}' has an invalid source location.",
                            instruction,
                        )
                        continue
                    coordinates = (
                        location.line,
                        location.column,
                        location.start_offset,
                        location.end_offset,
                    )
                    if (
                        any(type(value) is not int for value in coordinates)
                        or location.line < 1
                        or location.column < 1
                        or location.start_offset < 0
                        or location.end_offset < location.start_offset
                    ):
                        report(
                            f"Instruction {index} in '{chunk_name}' has invalid source coordinates.",
                            instruction,
                        )
                        continue

                opcode = instruction.opcode
                kind = expected_operand_kind(opcode)
                operand = instruction.operand
                if kind == "integer" and type(operand) is not int:
                    report(f"{opcode.value} at instruction {index} requires an integer operand.", instruction)
                    continue
                if kind == "string" and (
                    not isinstance(operand, str) or not operand
                ):
                    report(f"{opcode.value} at instruction {index} requires a non-empty string operand.", instruction)
                    continue
                if kind == "none" and operand is not None:
                    report(f"{opcode.value} at instruction {index} does not accept an operand.", instruction)
                    continue

                if opcode is Opcode.CONSTANT:
                    if not isinstance(module.constants, tuple) or not 0 <= operand < len(module.constants):
                        report(f"Constant index {operand} is out of range at instruction {index}.", instruction)
                        continue
                elif opcode in (Opcode.LOAD_LOCAL, Opcode.STORE_LOCAL):
                    if type(chunk.local_count) is not int or not 0 <= operand < chunk.local_count:
                        report(f"Local slot {operand} is out of range at instruction {index}.", instruction)
                        continue
                elif opcode in (Opcode.JUMP, Opcode.JUMP_IF_FALSE):
                    if not 0 <= operand < len(instructions):
                        report(f"Jump target {operand} is out of range at instruction {index}.", instruction)
                        continue
                elif opcode in {
                    Opcode.ARRAY_NEW_INT, Opcode.ARRAY_NEW_FLOAT,
                    Opcode.ARRAY_NEW_BOOL, Opcode.ARRAY_NEW_STRING,
                    Opcode.ARRAY_GET, Opcode.ARRAY_SET, Opcode.LENGTH,
                    Opcode.ARRAY_PUSH, Opcode.ARRAY_POP,
                } and not supports_collections:
                    report(
                        f"{opcode.value} requires bytecode version {COLLECTIONS_FORMAT_VERSION}.",
                        instruction,
                    )
                    continue
                elif opcode in {
                    Opcode.ARRAY_NEW_INT, Opcode.ARRAY_NEW_FLOAT,
                    Opcode.ARRAY_NEW_BOOL, Opcode.ARRAY_NEW_STRING,
                } and (operand < 0 or operand > 1_000_000):
                    report("Array literal element count is outside the supported limit.", instruction)
                    continue
                elif opcode is Opcode.ARRAY_NEW_TYPED:
                    if not supports_generic_types:
                        report(f"ARRAY_NEW_TYPED requires bytecode version {GENERIC_TYPES_FORMAT_VERSION}.", instruction)
                        continue
                    if not isinstance(operand, str) or "|" not in operand:
                        report("ARRAY_NEW_TYPED requires an ElementType|Count operand.", instruction)
                        continue
                    element_type, count_text = operand.rsplit("|", 1)
                    if (
                        not _valid_versioned_type_name(
                            element_type,
                            supports_nominal_types,
                            supports_generic_types,
                            supports_closures,
                            supports_effects,
                            supports_tasks,
                            supports_actors,
                        )
                        or not count_text.isdigit()
                        or int(count_text) > 1_000_000
                    ):
                        report("ARRAY_NEW_TYPED has an invalid element type or element count.", instruction)
                        continue
                elif opcode in {Opcode.STRUCT_NEW, Opcode.FIELD_GET, Opcode.FIELD_SET, Opcode.ENUM_NEW}:
                    if not supports_nominal_types:
                        report(f"{opcode.value} requires bytecode version {NOMINAL_TYPES_FORMAT_VERSION}.", instruction)
                        continue
                    if not isinstance(operand, str) or not operand:
                        report(f"{opcode.value} requires a non-empty string operand.", instruction)
                        continue
                    if opcode is Opcode.STRUCT_NEW and not _valid_struct_schema(
                        operand,
                        allow_generic_types=supports_generic_types,
                        allow_closures=supports_closures,
                        allow_effects=supports_effects,
                        allow_actors=supports_actors,
                    ):
                        report("STRUCT_NEW has an invalid or oversized field schema.", instruction)
                        continue
                    if opcode in (Opcode.FIELD_GET, Opcode.FIELD_SET) and not _is_identifier(operand):
                        report(f"{opcode.value} has an invalid field name.", instruction)
                        continue
                    if opcode is Opcode.ENUM_NEW and not _valid_enum_variant(operand):
                        report("ENUM_NEW requires a valid Enum|Variants|SelectedVariant schema.", instruction)
                        continue
                elif opcode in {Opcode.ENUM_NEW_PAYLOAD, Opcode.ENUM_IS, Opcode.ENUM_GET}:
                    if not supports_algebraic_types:
                        report(f"{opcode.value} requires bytecode version {ALGEBRAIC_TYPES_FORMAT_VERSION}.", instruction)
                        continue
                    if not isinstance(operand, str) or not operand:
                        report(f"{opcode.value} requires a non-empty string operand.", instruction)
                        continue
                    valid = (
                        _valid_enum_payload_schema(
                            operand,
                            allow_generic_types=supports_generic_types,
                            allow_closures=supports_closures,
                            allow_effects=supports_effects,
                            allow_actors=supports_actors,
                        ) if opcode is Opcode.ENUM_NEW_PAYLOAD
                        else _valid_enum_test(operand) if opcode is Opcode.ENUM_IS
                        else _valid_enum_payload_access(
                            operand,
                            allow_generic_types=supports_generic_types,
                            allow_closures=supports_closures,
                            allow_effects=supports_effects,
                            allow_actors=supports_actors,
                        )
                    )
                    if not valid:
                        report(f"{opcode.value} has an invalid enum payload or pattern operand.", instruction)
                        continue
                elif opcode in (Opcode.MAKE_CLOSURE, Opcode.CALL_INDIRECT):
                    if not supports_closures:
                        report(f"{opcode.value} requires bytecode version {CLOSURES_FORMAT_VERSION}.", instruction)
                        continue
                    if opcode is Opcode.MAKE_CLOSURE and operand not in function_by_name:
                        report(f"Closure target '{operand}' does not exist in this bytecode module.", instruction)
                        continue
                    if opcode is Opcode.CALL_INDIRECT and not _valid_function_type_name(
                        operand,
                        allow_nominal=True,
                        allow_closures=True,
                        allow_effects=supports_effects,
                        allow_actors=supports_actors,
                    ):
                        report("CALL_INDIRECT requires a valid function type operand.", instruction)
                        continue
                elif opcode is Opcode.CALL:
                    if operand in BUILTIN_ARITIES and not supports_nominal_types:
                        report(
                            f"Standard-library CALL '{operand}' requires bytecode version {NOMINAL_TYPES_FORMAT_VERSION}.",
                            instruction,
                        )
                        continue
                    if not supports_functions or (
                        operand not in function_by_name and operand not in BUILTIN_ARITIES
                    ):
                        report(f"Call target '{operand}' does not exist in this bytecode module or standard library.", instruction)
                        continue
                    target = function_by_name.get(operand)
                    if target is not None and target.capture_types:
                        report(f"Function '{operand}' requires an indirect closure call.", instruction)
                        continue
                    if target is not None and target.is_task:
                        report(f"Task function '{operand}' can only be invoked with TASK_SPAWN.", instruction)
                        continue
                elif opcode is Opcode.MAKE_CLOSURE:
                    target = function_by_name.get(operand)
                    if target is not None and target.is_task:
                        report(f"Task function '{operand}' cannot be converted to a closure.", instruction)
                        continue
                elif opcode in (Opcode.ACTOR_NEW, Opcode.ACTOR_SEND, Opcode.ACTOR_ASK):
                    if not supports_actors:
                        report(f"{opcode.value} requires bytecode version {ACTORS_FORMAT_VERSION}.", instruction)
                        continue
                    if opcode is Opcode.ACTOR_NEW:
                        if operand not in actor_by_name:
                            report(f"ACTOR_NEW references unknown actor '{operand}'.", instruction)
                            continue
                    else:
                        parts = operand.split("|")
                        if (
                            len(parts) != 3 or not _is_identifier(parts[0])
                            or not _is_identifier(parts[1]) or not parts[2].isdigit()
                            or int(parts[2]) > 256
                        ):
                            report(f"{opcode.value} requires ActorName|method|argument-count metadata.", instruction)
                            continue
                        actor = actor_by_name.get(parts[0])
                        method = next((item for item in actor.methods if item.name == parts[1]), None) if actor else None
                        if actor is None or method is None or int(parts[2]) != len(method.parameter_types):
                            report(f"{opcode.value} references an unknown actor message or incorrect argument count.", instruction)
                            continue
                        if opcode is Opcode.ACTOR_ASK and method.return_type == "void":
                            report("ACTOR_ASK cannot target a void actor message.", instruction)
                            continue
                elif opcode in {Opcode.TASK_SCOPE_ENTER, Opcode.TASK_SCOPE_EXIT, Opcode.TASK_SPAWN, Opcode.TASK_AWAIT, Opcode.TASK_CANCEL}:
                    if not supports_tasks:
                        report(f"{opcode.value} requires bytecode version {TASKS_FORMAT_VERSION}.", instruction)
                        continue
                    if opcode is Opcode.TASK_SPAWN:
                        target = function_by_name.get(operand)
                        if target is None or not target.is_task:
                            report("TASK_SPAWN must target a task function.", instruction)
                            continue
                        if target.capture_types:
                            report("TASK_SPAWN cannot target a closure body.", instruction)
                            continue
                    elif opcode is Opcode.TASK_AWAIT:
                        if operand != "void" and not _valid_versioned_type_name(operand, supports_nominal_types, supports_generic_types, supports_closures, supports_effects, False, supports_actors):
                            report("TASK_AWAIT has an invalid task result type.", instruction)
                            continue
                elif opcode is Opcode.HALT and not is_main:
                    report("HALT is only valid in the main chunk.", instruction)
                    continue
                elif opcode is Opcode.RETURN and is_main:
                    report("RETURN is only valid inside a function chunk.", instruction)
                    continue
                structurally_valid.add(index)

            if 0 not in structurally_valid:
                continue

            depths: dict[int, int] = {0: 0}
            scope_depths: dict[int, int] = {0: 0}
            queue: deque[int] = deque([0])
            while queue:
                index = queue.popleft()
                if index not in structurally_valid:
                    continue
                instruction = instructions[index]
                opcode = instruction.opcode
                before = depths[index]
                scope_before = scope_depths.get(index, 0)
                scope_delta = 1 if opcode is Opcode.TASK_SCOPE_ENTER else -1 if opcode is Opcode.TASK_SCOPE_EXIT else 0
                if opcode is Opcode.TASK_SCOPE_EXIT and scope_before <= 0:
                    report("TASK_SCOPE_EXIT has no matching active scope.", instruction)
                    continue
                if opcode in (Opcode.TASK_SPAWN, Opcode.TASK_AWAIT, Opcode.TASK_CANCEL) and scope_before <= 0:
                    report(f"{opcode.value} requires an active task scope.", instruction)
                    continue

                if opcode is Opcode.ENUM_NEW_PAYLOAD:
                    payload_text = instruction.operand.split("|", 2)[2]
                    payload_types = payload_text.split(",") if payload_text else []
                    required = len(payload_types)
                    delta = 1 - required
                elif opcode is Opcode.ENUM_IS or opcode is Opcode.ENUM_GET:
                    required = 1
                    delta = 0
                elif opcode is Opcode.MAKE_CLOSURE:
                    target = function_by_name.get(instruction.operand)
                    required = len(target.capture_types) if target is not None else 0
                    delta = 1 - required
                elif opcode is Opcode.CALL_INDIRECT:
                    parsed_signature = _parse_function_type_name(instruction.operand)
                    if parsed_signature is None:
                        report("CALL_INDIRECT has a malformed function signature.", instruction)
                        continue
                    parameter_types, return_type, _declared_effects = parsed_signature
                    required = len(parameter_types) + 1
                    delta = -required + (1 if return_type != "void" else 0)
                elif opcode is Opcode.ACTOR_NEW:
                    required = 0
                    delta = 1
                elif opcode in (Opcode.ACTOR_SEND, Opcode.ACTOR_ASK):
                    argument_count = int(instruction.operand.rsplit("|", 1)[1])
                    required = argument_count + 1
                    delta = -required + (1 if opcode is Opcode.ACTOR_ASK else 0)
                elif opcode is Opcode.TASK_SPAWN:
                    target = function_by_name.get(instruction.operand)
                    required = target.arity if target is not None else 0
                    delta = 1 - required
                elif opcode is Opcode.TASK_AWAIT:
                    required = 1
                    delta = -1 + (1 if instruction.operand != "void" else 0)
                elif opcode is Opcode.TASK_CANCEL:
                    required = 1
                    delta = -1
                elif opcode is Opcode.CALL:
                    target = function_by_name.get(instruction.operand)
                    required = target.arity if target is not None else BUILTIN_ARITIES.get(instruction.operand, 0)
                    returns_value = target.returns_value if target is not None else True
                    delta = -required + (1 if returns_value else 0)
                elif opcode in {
                    Opcode.ARRAY_NEW_INT, Opcode.ARRAY_NEW_FLOAT,
                    Opcode.ARRAY_NEW_BOOL, Opcode.ARRAY_NEW_STRING,
                }:
                    required = instruction.operand
                    delta = 1 - instruction.operand
                elif opcode is Opcode.ARRAY_NEW_TYPED:
                    count = int(instruction.operand.rsplit("|", 1)[1])
                    required = count
                    delta = 1 - count
                elif opcode is Opcode.RETURN:
                    required = 1 if return_type != "void" else 0
                    delta = 0
                else:
                    required = stack_requirement(opcode)
                    delta = stack_delta(opcode)

                if before < required:
                    report(
                        f"Stack underflow in '{chunk_name}' at instruction {index} "
                        f"({opcode.value}): requires {required}, has {before}.",
                        instruction,
                    )
                    continue

                if opcode is Opcode.RETURN:
                    expected_depth = 1 if return_type != "void" else 0
                    if before != expected_depth:
                        report(
                            f"RETURN in '{chunk_name}' requires stack depth {expected_depth}, "
                            f"found {before}.",
                            instruction,
                        )
                    successors: tuple[int, ...] = ()
                elif opcode is Opcode.HALT:
                    if before != 0:
                        report(f"Stack must be empty at HALT; found depth {before}.", instruction)
                    if scope_before != 0:
                        report("Main chunk terminates with an unclosed task scope.", instruction)
                    successors = ()
                elif opcode is Opcode.JUMP:
                    successors = (instruction.operand,)
                elif opcode is Opcode.JUMP_IF_FALSE:
                    successors = (instruction.operand, index + 1)
                else:
                    successors = (index + 1,)

                after = before + delta
                scope_after = scope_before + scope_delta
                for successor in successors:
                    if successor >= len(instructions):
                        report(f"Execution can fall off the end of '{chunk_name}' after instruction {index}.", instruction)
                        continue
                    if successor not in structurally_valid:
                        continue
                    known_scope = scope_depths.get(successor)
                    if known_scope is None:
                        scope_depths[successor] = scope_after
                    elif known_scope != scope_after:
                        report(
                            f"Inconsistent task-scope depth at control-flow merge in '{chunk_name}' instruction {successor}.",
                            instructions[successor],
                        )
                    known = depths.get(successor)
                    if known is None:
                        depths[successor] = after
                        queue.append(successor)
                    elif known != after:
                        report(
                            f"Inconsistent stack depth at control-flow merge in '{chunk_name}' "
                            f"instruction {successor}: {known} versus {after}.",
                            instructions[successor],
                        )

        if module.format_version >= EFFECTS_FORMAT_VERSION:
            # Independently reconstruct the minimum effect rows from bytecode.
            # Metadata is descriptive, never an authority: editing a v9 JSON header
            # cannot make an effectful function appear pure.
            effect_targets: dict[str, set[str]] = {
                name: set() for name in function_by_name
            }
            inferred_effects: dict[str, set[str]] = {
                name: set() for name in function_by_name
            }
            dynamic_effects = {"ConsoleWrite", "FileRead", "FileWrite", "State"}

            def collect_effects(chunk: CodeChunk, owner: str | None) -> tuple[set[str], set[str]]:
                direct: set[str] = set()
                calls: set[str] = set()
                for instruction in chunk.instructions:
                    if not isinstance(instruction, Instruction) or not isinstance(instruction.opcode, Opcode):
                        continue
                    opcode = instruction.opcode
                    operand = instruction.operand
                    if opcode is Opcode.PRINT:
                        direct.add("ConsoleWrite")
                    elif opcode in {
                        Opcode.STORE_GLOBAL,
                        Opcode.ARRAY_SET,
                        Opcode.ARRAY_PUSH,
                        Opcode.ARRAY_POP,
                        Opcode.FIELD_SET,
                        Opcode.ACTOR_NEW,
                    }:
                        direct.add("State")
                    elif opcode in (Opcode.ACTOR_SEND, Opcode.ACTOR_ASK):
                        direct.add("State")
                        parts = operand.split("|", 2) if isinstance(operand, str) else ()
                        actor = actor_by_name.get(parts[0]) if len(parts) == 3 else None
                        method = next(
                            (item for item in actor.methods if item.name == parts[1]),
                            None,
                        ) if actor is not None else None
                        if method is not None and method.function_name in function_by_name:
                            calls.add(method.function_name)
                        else:
                            # Malformed or unresolved actor dispatch must never
                            # be treated as a pure operation by verification.
                            direct.update(dynamic_effects)
                    elif opcode is Opcode.TASK_SPAWN and isinstance(operand, str):
                        if operand in function_by_name:
                            calls.add(operand)
                    elif opcode is Opcode.CALL and isinstance(operand, str):
                        if operand in {"read_text", "file_exists"}:
                            direct.add("FileRead")
                        elif operand == "write_text":
                            direct.add("FileWrite")
                        elif operand in {"push", "pop"}:
                            direct.add("State")
                        elif operand in function_by_name:
                            calls.add(operand)
                    elif opcode is Opcode.CALL_INDIRECT and isinstance(operand, str):
                        parsed = _parse_function_type_name(operand)
                        if parsed is not None:
                            _parameters, _result, row = parsed
                            # A closed row contributes its declared bound here.
                            # An omitted row is unresolved at the bytecode boundary,
                            # so account for every core effect. Runtime guards still
                            # enforce the actual operation against host grants.
                            direct.update(dynamic_effects if row is None else row)
                return direct, calls

            for name, function in function_by_name.items():
                direct, calls = collect_effects(function.chunk, name)
                inferred_effects[name].update(direct)
                effect_targets[name].update(calls)

            main_direct, main_calls = collect_effects(module.main, None)
            changed = True
            while changed:
                changed = False
                for name in sorted(function_by_name):
                    combined = set(inferred_effects[name])
                    for target in effect_targets[name]:
                        combined.update(inferred_effects.get(target, set()))
                    if combined != inferred_effects[name]:
                        inferred_effects[name] = combined
                        changed = True

            for name, function in function_by_name.items():
                missing = sorted(inferred_effects[name] - set(function.effects))
                if missing:
                    report(
                        f"Function '{name}' effect metadata under-reports its bytecode: "
                        + ", ".join(missing) + "."
                    )

            entry_effects = set(main_direct)
            for target in main_calls:
                entry_effects.update(inferred_effects.get(target, set()))
            missing_entry = sorted(entry_effects - set(module.required_effects))
            if missing_entry:
                report(
                    "Module required_effects under-reports effects present in the main entry point: "
                    + ", ".join(missing_entry) + "."
                )

        return BytecodeValidationResult(tuple(diagnostics))
