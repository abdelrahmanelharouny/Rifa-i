"""A verified stack-based bytecode interpreter with function call frames."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import os
from pathlib import Path
import tempfile
from dataclasses import dataclass, replace
import math
import re

from rifai.bytecode.chunk import BytecodeFunction, CodeChunk
from rifai.bytecode.instructions import Instruction, Opcode
from rifai.bytecode.module import ActorDefinition, BytecodeModule
from rifai.bytecode.verifier import BytecodeVerifier
from rifai.capabilities import CapabilityError, CapabilityPolicy
from rifai.stdlib import BUILTIN_ARITIES, FILE_IO_FUNCTIONS
from rifai.vm.heap import ManagedHeap
from rifai.vm.observability import RuntimeProfiler
from rifai.vm.recording import RuntimeTraceSession
from rifai.vm.tasks import TaskExecutionError, TaskScheduler
from rifai.vm.actors import ActorDebugSnapshot, ActorExecutionError, ActorRuntimeError, ActorSystem, ActorTransition
from rifai.vm.runtime import (
    ActorRef,
    ArrayValue,
    ClosureValue,
    TaskHandle,
    StructValue,
    EnumValue,
    BytecodeValidationError,
    ExecutionResult,
    RuntimeValue,
    RuntimeStackFrame,
    VMRuntimeError,
    format_value,
)

_UNINITIALIZED = object()
MAX_RUNTIME_VALUE_NESTING = 128
_ARRAY_OPCODE_TYPES = {
    Opcode.ARRAY_NEW_INT: "int",
    Opcode.ARRAY_NEW_FLOAT: "float",
    Opcode.ARRAY_NEW_BOOL: "bool",
    Opcode.ARRAY_NEW_STRING: "string",
}


@dataclass(frozen=True, slots=True)
class _FusedLocalIntUpdate:
    """Runtime-only integer update fusion over local/constant operands."""

    left_slot: int
    right_local_slot: int | None
    constant: int | None
    destination_slot: int
    result_slot: int | None
    original_start: int
    logical_instruction_count: int
    left_load: Instruction
    right_load: Instruction
    operation: Instruction
    final_store: Instruction


@dataclass(frozen=True, slots=True)
class _FusedLocalIntCompareBranch:
    """Runtime-only integer compare/branch fusion with optional bool materialization."""

    left_slot: int
    right_local_slot: int | None
    constant: int | None
    result_slot: int | None
    comparison: Opcode
    target_ip: int
    original_start: int
    logical_instruction_count: int
    left_load: Instruction
    right_load: Instruction
    operation: Instruction
    branch: Instruction


_RuntimeInstruction = Instruction | _FusedLocalIntUpdate | _FusedLocalIntCompareBranch


@dataclass(slots=True)
class _CallFrame:
    """Mutable execution state for one active main/function chunk."""

    chunk: CodeChunk
    instructions: tuple[_RuntimeInstruction, ...]
    name: str
    locals: list[RuntimeValue | object]
    ip: int
    stack_base: int
    returns_value: bool
    return_type: str | None = None
    is_main: bool = False


@dataclass(frozen=True, slots=True)
class DebugLocalSnapshot:
    """Source-level local variable state captured before one instruction."""

    slot: int
    name: str
    type_name: str
    initialized: bool
    value: RuntimeValue | None


@dataclass(frozen=True, slots=True)
class DebugFrameSnapshot:
    """Read-only view of one active VM call frame."""

    name: str
    instruction_pointer: int
    stack_base: int
    is_main: bool
    locals: tuple[DebugLocalSnapshot, ...]


@dataclass(frozen=True, slots=True)
class InstructionSnapshot:
    """Immutable VM state immediately before executing an instruction."""

    instruction: Instruction
    frame_name: str
    instruction_index: int
    frames: tuple[DebugFrameSnapshot, ...]
    operand_stack: tuple[RuntimeValue, ...]
    globals: tuple[tuple[str, RuntimeValue], ...]
    instructions_executed: int
    actor_snapshots: tuple[ActorDebugSnapshot, ...] = ()


class VirtualMachine:
    """Execute verified Rifa'i bytecode with isolated locals and recursive calls."""

    def __init__(
        self,
        *,
        max_steps: int = 1_000_000,
        max_stack_depth: int = 100_000,
        max_call_depth: int = 1_024,
        max_string_length: int = 16 * 1024 * 1024,
        max_output_chars: int = 16 * 1024 * 1024,
        max_integer_bits: int = 1_000_000,
        max_array_items: int = 1_000_000,
        allow_file_io: bool = False,
        file_root: str | Path | None = None,
        capabilities: CapabilityPolicy | None = None,
        max_file_bytes: int = 1_048_576,
        gc_threshold: int = 512,
        gc_enabled: bool = True,
        enable_superinstructions: bool = True,
        max_task_depth: int = 64,
        actor_system: ActorSystem | None = None,
        defer_actor_drain: bool = False,
    ) -> None:
        limits = {
            "max_steps": max_steps,
            "max_stack_depth": max_stack_depth,
            "max_call_depth": max_call_depth,
            "max_string_length": max_string_length,
            "max_output_chars": max_output_chars,
            "max_integer_bits": max_integer_bits,
            "max_array_items": max_array_items,
            "max_file_bytes": max_file_bytes,
            "max_task_depth": max_task_depth,
        }
        for name, value in limits.items():
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer.")
        self.max_steps = max_steps
        self.max_stack_depth = max_stack_depth
        self.max_call_depth = max_call_depth
        self.max_string_length = max_string_length
        self.max_output_chars = max_output_chars
        self.max_integer_bits = max_integer_bits
        self.max_array_items = max_array_items
        self.max_task_depth = max_task_depth
        self._task_depth = 0
        if type(allow_file_io) is not bool:
            raise ValueError("allow_file_io must be a boolean.")
        if capabilities is not None:
            if not isinstance(capabilities, CapabilityPolicy):
                raise TypeError("capabilities must be a CapabilityPolicy instance or None.")
            if allow_file_io or file_root is not None:
                raise ValueError("Use either capabilities or the legacy file-I/O arguments, not both.")
            self.capability_policy = capabilities
        else:
            self.capability_policy = CapabilityPolicy.from_legacy_file_io(
                allow_file_io,
                file_root if allow_file_io else None,
            )
        self.allow_file_io = (
            self.capability_policy.allows("FileRead")
            and self.capability_policy.allows("FileWrite")
        )
        self.file_root = (
            self.capability_policy.file_read_root
            if self.capability_policy.file_read_root == self.capability_policy.file_write_root
            else None
        )
        self.max_file_bytes = max_file_bytes
        if type(gc_threshold) is not int or gc_threshold < 1:
            raise ValueError("gc_threshold must be a positive integer.")
        if type(gc_enabled) is not bool:
            raise ValueError("gc_enabled must be a boolean.")
        if type(enable_superinstructions) is not bool:
            raise ValueError("enable_superinstructions must be a boolean.")
        self.gc_threshold = gc_threshold
        self.gc_enabled = gc_enabled
        self.enable_superinstructions = enable_superinstructions
        if actor_system is not None and not isinstance(actor_system, ActorSystem):
            raise TypeError("actor_system must be an ActorSystem instance or None.")
        self.actor_system = actor_system
        if type(defer_actor_drain) is not bool:
            raise TypeError("defer_actor_drain must be a boolean.")
        self._defer_actor_drain = defer_actor_drain

    @staticmethod
    def _parse_function_type_signature(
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
        raw = value[3:close]
        parameters = VirtualMachine._split_function_type_arguments(raw)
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
        if not result or any(not VirtualMachine._valid_runtime_type_name(item) or item == "void" for item in parameters):
            return None
        if result != "void" and not VirtualMachine._valid_runtime_type_name(result):
            return None
        return parameters, result, effects

    @staticmethod
    def _split_function_type_arguments(value: str) -> tuple[str, ...]:
        if not value:
            return ()
        parts: list[str] = []
        start = 0
        paren = square = angle = curly = 0
        for index, character in enumerate(value):
            if character == "(": paren += 1
            elif character == ")": paren -= 1
            elif character == "[": square += 1
            elif character == "]": square -= 1
            elif character == "<": angle += 1
            elif character == ">": angle -= 1
            elif character == "{": curly += 1
            elif character == "}": curly -= 1
            elif character == "," and paren == square == angle == curly == 0:
                parts.append(value[start:index])
                start = index + 1
        parts.append(value[start:])
        return tuple(parts)

    @staticmethod
    def _valid_runtime_type_name(type_name: str) -> bool:
        if not isinstance(type_name, str) or not type_name or len(type_name) > 1024:
            return False
        if type_name.startswith("fn("):
            depth = 0
            close = -1
            for index, character in enumerate(type_name[2:], start=2):
                if character == "(":
                    depth += 1
                elif character == ")":
                    depth -= 1
                    if depth == 0:
                        close = index
                        break
            if close < 0 or not type_name.startswith("->", close + 1):
                return False
            raw = type_name[3:close]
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
            if raw:
                parts.append(raw[start:])
            result = type_name[close + 3:]
            marker = result.find("!{")
            if marker >= 0:
                if not result.endswith("}") or result.find("!{", marker + 2) >= 0:
                    return False
                raw_effects = result[marker + 2:-1]
                effects = raw_effects.split(",") if raw_effects else []
                allowed = {"ConsoleWrite", "FileRead", "FileWrite", "State"}
                if effects != sorted(set(effects)) or set(effects) - allowed:
                    return False
                result = result[:marker]
            return all(VirtualMachine._valid_runtime_type_name(item) and item != "void" for item in parts) and (
                result == "void" or VirtualMachine._valid_runtime_type_name(result)
            )
        if type_name.startswith("Actor<") and type_name.endswith(">"):
            actor_name = type_name[6:-1]
            return bool(actor_name) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", actor_name) is not None
        if type_name.startswith("Task<") and type_name.endswith(">"):
            inner = type_name[5:-1]
            return bool(inner) and not inner.startswith("Task<") and (inner == "void" or VirtualMachine._valid_runtime_type_name(inner))
        if type_name.endswith("[]"):
            return VirtualMachine._valid_runtime_type_name(type_name[:-2])
        return type_name in {"int", "float", "bool", "string"} or (
            type_name not in {"void", "<error>"}
            and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", type_name) is not None
        )

    @staticmethod
    def _matches_type(
        value: RuntimeValue, type_name: str, *, _depth: int = 0
    ) -> bool:
        if _depth > MAX_RUNTIME_VALUE_NESTING:
            return False
        if not isinstance(type_name, str) or not type_name:
            return False
        if type_name.startswith("fn("):
            parsed = VirtualMachine._parse_function_type_signature(type_name)
            if parsed is None:
                return False
            parameters, result, _effects = parsed
            base_signature = "fn(" + ",".join(parameters) + ")->" + result
            return isinstance(value, ClosureValue) and value.signature == base_signature
        if type_name.startswith("Task<") and type_name.endswith(">"):
            return isinstance(value, TaskHandle) and value.result_type == type_name[5:-1]
        if type_name.startswith("Actor<") and type_name.endswith(">"):
            return isinstance(value, ActorRef) and value.actor_type == type_name[6:-1]
        if type_name.endswith("[]"):
            element_type = type_name[:-2]
            return (
                VirtualMachine._valid_runtime_type_name(element_type)
                and isinstance(value, ArrayValue)
                and value.element_type == element_type
                and all(
                    VirtualMachine._matches_type(item, element_type, _depth=_depth + 1)
                    for item in value.items
                )
            )
        if type_name == "bool":
            return type(value) is bool
        if type_name == "int":
            return type(value) is int
        if type_name == "float":
            return type(value) is float
        if type_name == "string":
            return type(value) is str
        if isinstance(value, StructValue):
            return value.type_name == type_name
        if isinstance(value, EnumValue):
            return value.type_name == type_name
        return False

    def execute(
        self,
        module: BytecodeModule,
        *,
        initial_globals: Mapping[str, RuntimeValue] | None = None,
        on_instruction: Callable[[InstructionSnapshot], None] | None = None,
        debug_symbols: Mapping[str, Mapping[int, tuple[str, str]]] | None = None,
        profiler: RuntimeProfiler | None = None,
        trace: RuntimeTraceSession | None = None,
    ) -> ExecutionResult:
        """Verify and execute a module with optional instruction and event observers."""
        if profiler is not None and not isinstance(profiler, RuntimeProfiler):
            raise TypeError("profiler must be a RuntimeProfiler instance or None.")
        if trace is not None and not isinstance(trace, RuntimeTraceSession):
            raise TypeError("trace must be a RuntimeTraceSession instance or None.")
        validation = BytecodeVerifier().verify(module)
        if not validation.is_valid:
            raise BytecodeValidationError(validation.diagnostics)
        missing_effects = self.capability_policy.missing(module.required_effects)
        if missing_effects:
            raise VMRuntimeError(
                "Execution requires capability grant(s) not provided by the host: "
                + ", ".join(missing_effects)
                + "."
            )

        if initial_globals is not None and not isinstance(initial_globals, Mapping):
            raise TypeError("initial_globals must be a mapping or None.")

        globals_: dict[str, RuntimeValue] = {}
        for name, value in (initial_globals or {}).items():
            if not isinstance(name, str) or not name:
                raise ValueError("Initial global names must be non-empty strings.")
            if type(value) not in (int, float, bool, str) and not isinstance(value, (ArrayValue, StructValue, EnumValue, ClosureValue, ActorRef)):
                raise ValueError(f"Initial global {name!r} has an unsupported value.")
            if isinstance(value, (StructValue, EnumValue)) and not self._matches_type(value, value.type_name):
                raise ValueError(f"Initial global {name!r} has an invalid nominal value.")
            if isinstance(value, StructValue):
                if (
                    not isinstance(value.field_types, dict)
                    or not isinstance(value.fields, dict)
                    or any(
                        field not in value.field_types
                        or not isinstance(value.field_types[field], str)
                        or not self._matches_type(field_value, value.field_types[field])
                        for field, field_value in value.fields.items()
                    )
                ):
                    raise ValueError(f"Initial global {name!r} has an invalid struct schema or field value.")
            if isinstance(value, EnumValue) and (
                not isinstance(value.variant, str) or not value.variant
            ):
                raise ValueError(f"Initial global {name!r} has an invalid enum variant.")
            if isinstance(value, ArrayValue):
                if not self._valid_runtime_type_name(value.element_type):
                    raise ValueError(f"Initial global {name!r} has an invalid array element type.")
                if len(value.items) > self.max_array_items or not all(
                    self._matches_type(item, value.element_type)
                    and not (
                        type(item) is int
                        and item.bit_length() > self.max_integer_bits
                    )
                    and not (type(item) is float and not math.isfinite(item))
                    and not (
                        type(item) is str
                        and len(item) > self.max_string_length
                    )
                    for item in value.items
                ):
                    raise ValueError(f"Initial global {name!r} is not a valid bounded homogeneous array.")
            if type(value) is float and not math.isfinite(value):
                raise ValueError(f"Initial global {name!r} must be a finite float.")
            if type(value) is int and value.bit_length() > self.max_integer_bits:
                raise ValueError(
                    f"Initial global {name!r} exceeds the integer bit limit "
                    f"({self.max_integer_bits})."
                )
            if type(value) is str and len(value) > self.max_string_length:
                raise ValueError(
                    f"Initial global {name!r} exceeds the string length limit "
                    f"({self.max_string_length})."
                )
            globals_[name] = value

        functions: dict[str, BytecodeFunction] = {
            function.name: function for function in module.functions
        }
        actor_definitions: dict[str, ActorDefinition] = {
            actor.name: actor for actor in module.actor_definitions
        }
        actor_system = self.actor_system
        if actor_definitions and actor_system is None:
            actor_system = ActorSystem(
                max_transfer_items=max(1, self.max_array_items),
                max_integer_bits=self.max_integer_bits,
                max_string_length=self.max_string_length,
            )
            self.actor_system = actor_system
        scheduler = TaskScheduler()

        def prepare_execution_stream(chunk: CodeChunk) -> tuple[_RuntimeInstruction, ...]:
            """Build a private dispatch stream without changing serialized bytecode.

            Materialized IR lowering stores arithmetic/comparison results in
            private local slots before consuming them in a later instruction.
            Both compact stack patterns and those six-instruction forms are
            eligible. Debugger observation always uses the canonical stream.
            """
            source = chunk.instructions
            if not self.enable_superinstructions or on_instruction is not None or profiler is not None:
                return source

            jump_targets = {
                item.operand
                for item in source
                if item.opcode in (Opcode.JUMP, Opcode.JUMP_IF_FALSE)
            }
            comparisons = {
                Opcode.EQUAL,
                Opcode.NOT_EQUAL,
                Opcode.LESS,
                Opcode.LESS_EQUAL,
                Opcode.GREATER,
                Opcode.GREATER_EQUAL,
            }
            prepared: list[_RuntimeInstruction] = []
            source_to_runtime: dict[int, int] = {}
            fused_count = 0
            index = 0

            def integer_rhs(instruction: Instruction) -> tuple[int | None, int | None] | None:
                if instruction.opcode is Opcode.CONSTANT:
                    value = module.constants[instruction.operand]
                    return (None, value) if type(value) is int else None
                if instruction.opcode is Opcode.LOAD_LOCAL:
                    return instruction.operand, None
                return None

            while index < len(source):
                if index + 5 < len(source):
                    first, second, third, fourth, fifth, sixth = source[index:index + 6]
                    interior_is_targeted = any(
                        position in jump_targets for position in range(index + 1, index + 6)
                    )
                    rhs = integer_rhs(second)
                    if not interior_is_targeted and rhs is not None and (
                        first.opcode is Opcode.LOAD_LOCAL
                        and third.opcode is Opcode.ADD
                        and fourth.opcode is Opcode.STORE_LOCAL
                        and fifth.opcode is Opcode.LOAD_LOCAL
                        and fifth.operand == fourth.operand
                        and sixth.opcode is Opcode.STORE_LOCAL
                    ):
                        right_local_slot, constant = rhs
                        runtime_index = len(prepared)
                        for offset in range(6):
                            source_to_runtime[index + offset] = runtime_index
                        prepared.append(
                            _FusedLocalIntUpdate(
                                left_slot=first.operand,
                                right_local_slot=right_local_slot,
                                constant=constant,
                                destination_slot=sixth.operand,
                                result_slot=fourth.operand,
                                original_start=index,
                                logical_instruction_count=6,
                                left_load=first,
                                right_load=second,
                                operation=third,
                                final_store=sixth,
                            )
                        )
                        fused_count += 1
                        index += 6
                        continue

                    if not interior_is_targeted and rhs is not None and (
                        first.opcode is Opcode.LOAD_LOCAL
                        and third.opcode in comparisons
                        and fourth.opcode is Opcode.STORE_LOCAL
                        and fifth.opcode is Opcode.LOAD_LOCAL
                        and fifth.operand == fourth.operand
                        and sixth.opcode is Opcode.JUMP_IF_FALSE
                    ):
                        right_local_slot, constant = rhs
                        runtime_index = len(prepared)
                        for offset in range(6):
                            source_to_runtime[index + offset] = runtime_index
                        prepared.append(
                            _FusedLocalIntCompareBranch(
                                left_slot=first.operand,
                                right_local_slot=right_local_slot,
                                constant=constant,
                                result_slot=fourth.operand,
                                comparison=third.opcode,
                                target_ip=sixth.operand,
                                original_start=index,
                                logical_instruction_count=6,
                                left_load=first,
                                right_load=second,
                                operation=third,
                                branch=sixth,
                            )
                        )
                        fused_count += 1
                        index += 6
                        continue

                if index + 3 < len(source):
                    first, second, third, fourth = source[index:index + 4]
                    rhs = integer_rhs(second)
                    interior_is_targeted = any(
                        position in jump_targets for position in range(index + 1, index + 4)
                    )
                    if not interior_is_targeted and rhs is not None and (
                        first.opcode is Opcode.LOAD_LOCAL
                        and third.opcode is Opcode.ADD
                        and fourth.opcode is Opcode.STORE_LOCAL
                        and fourth.operand == first.operand
                        and second.opcode is Opcode.CONSTANT
                    ):
                        _, constant = rhs
                        runtime_index = len(prepared)
                        for offset in range(4):
                            source_to_runtime[index + offset] = runtime_index
                        prepared.append(
                            _FusedLocalIntUpdate(
                                left_slot=first.operand,
                                right_local_slot=None,
                                constant=constant,
                                destination_slot=first.operand,
                                result_slot=None,
                                original_start=index,
                                logical_instruction_count=4,
                                left_load=first,
                                right_load=second,
                                operation=third,
                                final_store=fourth,
                            )
                        )
                        fused_count += 1
                        index += 4
                        continue

                    if not interior_is_targeted and rhs is not None and (
                        first.opcode is Opcode.LOAD_LOCAL
                        and third.opcode in comparisons
                        and fourth.opcode is Opcode.JUMP_IF_FALSE
                        and second.opcode is Opcode.CONSTANT
                    ):
                        _, constant = rhs
                        runtime_index = len(prepared)
                        for offset in range(4):
                            source_to_runtime[index + offset] = runtime_index
                        prepared.append(
                            _FusedLocalIntCompareBranch(
                                left_slot=first.operand,
                                right_local_slot=None,
                                constant=constant,
                                result_slot=None,
                                comparison=third.opcode,
                                target_ip=fourth.operand,
                                original_start=index,
                                logical_instruction_count=4,
                                left_load=first,
                                right_load=second,
                                operation=third,
                                branch=fourth,
                            )
                        )
                        fused_count += 1
                        index += 4
                        continue

                source_to_runtime[index] = len(prepared)
                prepared.append(source[index])
                index += 1

            if fused_count == 0:
                return source

            remapped: list[_RuntimeInstruction] = []
            for item in prepared:
                if isinstance(item, _FusedLocalIntCompareBranch):
                    remapped.append(
                        _FusedLocalIntCompareBranch(
                            left_slot=item.left_slot,
                            right_local_slot=item.right_local_slot,
                            constant=item.constant,
                            result_slot=item.result_slot,
                            comparison=item.comparison,
                            target_ip=source_to_runtime[item.target_ip],
                            original_start=item.original_start,
                            logical_instruction_count=item.logical_instruction_count,
                            left_load=item.left_load,
                            right_load=item.right_load,
                            operation=item.operation,
                            branch=item.branch,
                        )
                    )
                elif isinstance(item, Instruction) and item.opcode in (
                    Opcode.JUMP,
                    Opcode.JUMP_IF_FALSE,
                ):
                    remapped.append(
                        Instruction(
                            item.opcode,
                            source_to_runtime[item.operand],
                            item.location,
                        )
                    )
                else:
                    remapped.append(item)
            return tuple(remapped)

        main_instructions = prepare_execution_stream(module.main)
        function_instructions = {
            function.name: prepare_execution_stream(function.chunk)
            for function in module.functions
        }
        stack: list[RuntimeValue] = []
        output: list[str] = []
        output_chars = 0
        frames: list[_CallFrame] = [
            _CallFrame(
                chunk=module.main,
                instructions=main_instructions,
                name="<main>",
                locals=[_UNINITIALIZED for _ in range(module.main.local_count)],
                ip=0,
                stack_base=0,
                returns_value=False,
                is_main=True,
            )
        ]
        executed = 0
        dispatches = 0
        superinstructions = 0
        heap = ManagedHeap(threshold=self.gc_threshold, enabled=self.gc_enabled)

        def runtime_roots():
            yield from globals_.values()
            yield from scheduler.roots
            if actor_system is not None:
                yield from actor_system.roots
            yield from stack
            for active_frame in frames:
                for local_value in active_frame.locals:
                    if local_value is not _UNINITIALIZED:
                        yield local_value

        heap.seed(runtime_roots())
        if profiler is not None:
            profiler._begin(module.source_name)

        def fault(message: str, instruction: Instruction) -> VMRuntimeError:
            scheduler.cancel_all()
            location = instruction.location
            stack_frames: list[RuntimeStackFrame] = []
            for index, active_frame in enumerate(frames):
                is_current = index == len(frames) - 1
                if is_current:
                    frame_instruction = instruction
                    instruction_index = active_frame.ip
                else:
                    instruction_index = max(0, active_frame.ip - 1)
                    frame_instruction = (
                        active_frame.chunk.instructions[instruction_index]
                        if active_frame.chunk.instructions
                        else None
                    )
                frame_location = (
                    frame_instruction.location if frame_instruction is not None else None
                )
                stack_frames.append(
                    RuntimeStackFrame(
                        function_name=active_frame.name,
                        source_name=module.source_name or "<unknown>",
                        instruction_index=instruction_index,
                        line=frame_location.line if frame_location else None,
                        column=frame_location.column if frame_location else None,
                    )
                )
            profile_snapshot = None
            if profiler is not None:
                profile_snapshot = profiler._snapshot(
                    instructions_executed=executed,
                    dispatches_executed=dispatches,
                    superinstructions_executed=superinstructions,
                    heap_statistics=heap.statistics(),
                )
            return VMRuntimeError(
                message,
                location.line if location else 1,
                location.column if location else 1,
                stack_frames=tuple(stack_frames),
                runtime_profile=profile_snapshot,
            )

        def require_capability(effect: str, instruction: Instruction) -> None:
            try:
                self.capability_policy.require(effect)
            except CapabilityError as exc:
                raise fault(str(exc), instruction) from None

        def resolve_file_path(
            effect: str,
            raw_path: object,
            instruction: Instruction,
        ) -> Path:
            try:
                return self.capability_policy.resolve_file_path(effect, raw_path)
            except (CapabilityError, ValueError) as exc:
                raise fault(str(exc), instruction) from None

        def pop(instruction: Instruction) -> RuntimeValue:
            if not stack:
                raise fault("Operand stack underflow.", instruction)
            return stack.pop()

        def push(value: RuntimeValue, instruction: Instruction) -> None:
            if type(value) is float and not math.isfinite(value):
                raise fault("Floating-point result is not finite.", instruction)
            if type(value) is int and value.bit_length() > self.max_integer_bits:
                raise fault(
                    f"Integer bit limit ({self.max_integer_bits}) exceeded.",
                    instruction,
                )
            if type(value) is str and len(value) > self.max_string_length:
                raise fault(
                    f"String length limit ({self.max_string_length}) exceeded.",
                    instruction,
                )
            if len(stack) >= self.max_stack_depth:
                raise fault(
                    f"Operand stack limit ({self.max_stack_depth}) exceeded.",
                    instruction,
                )
            stack.append(value)
            if profiler is not None:
                profiler.observe_stack_depth(len(stack))
            # Primitive values do not belong to the managed object heap.
            # Avoid a Python method call (and root-generator allocation) for
            # the overwhelmingly common scalar push path.
            if isinstance(value, (ArrayValue, StructValue, ClosureValue)):
                heap.track(value, runtime_roots() if self.gc_enabled else ())

        def run_task(handle: TaskHandle) -> RuntimeValue | None:
            nonlocal executed, output_chars
            if trace is not None:
                trace.observe("task.schedule", {
                    "task_id": handle.task_id,
                    "function": handle.function_name,
                    "arguments": [format_value(value) for value in handle.arguments],
                })
            target = functions.get(handle.function_name)
            if target is None or not target.is_task:
                raise RuntimeError(f"Task target '{handle.function_name}' is missing or is not a task function.")
            if self._task_depth >= self.max_task_depth:
                raise RuntimeError(f"Task nesting limit ({self.max_task_depth}) exceeded.")
            missing = self.capability_policy.missing(target.effects)
            if missing:
                raise CapabilityError(
                    "Task requires capability grant(s) not provided by the host: "
                    + ", ".join(missing) + "."
                )
            if len(handle.arguments) != target.arity:
                raise RuntimeError("Task argument metadata does not match its target function.")
            hidden_names = tuple(f"__rifai_internal_task_arg_{index}" for index in range(target.arity))
            task_entry_name = f"__rifai_internal_task_entry_{handle.task_id}"
            existing_names = {item.name for item in module.functions}
            while task_entry_name in existing_names:
                task_entry_name += "_"
            task_entry = replace(
                target,
                name=task_entry_name,
                chunk=replace(target.chunk, name=task_entry_name),
                is_task=False,
            )
            task_functions = (*module.functions, task_entry)
            result_slot = 0 if target.returns_value else None
            wrapper_instructions: list[Instruction] = [
                *(Instruction(Opcode.LOAD_GLOBAL, name) for name in hidden_names),
                Instruction(Opcode.CALL, task_entry_name),
            ]
            if result_slot is not None:
                wrapper_instructions.append(Instruction(Opcode.STORE_LOCAL, result_slot))
            wrapper_instructions.append(Instruction(Opcode.HALT))
            wrapper = CodeChunk("<task-entry>", tuple(wrapper_instructions), local_count=1 if result_slot is not None else 0)
            task_module = BytecodeModule(
                constants=module.constants,
                main=wrapper,
                source_name=module.source_name,
                format_version=module.format_version,
                functions=task_functions,
                debug_info=None,
                required_effects=target.effects,
                actor_definitions=module.actor_definitions,
            )
            remaining_steps = self.max_steps - executed
            if remaining_steps < 1:
                raise RuntimeError(f"Instruction limit ({self.max_steps}) exceeded before executing a child task.")
            child = VirtualMachine(
                max_steps=remaining_steps,
                max_stack_depth=self.max_stack_depth,
                max_call_depth=self.max_call_depth,
                max_string_length=self.max_string_length,
                max_output_chars=max(1, self.max_output_chars - output_chars),
                max_integer_bits=self.max_integer_bits,
                max_array_items=self.max_array_items,
                capabilities=self.capability_policy,
                max_file_bytes=self.max_file_bytes,
                gc_threshold=self.gc_threshold,
                gc_enabled=self.gc_enabled,
                enable_superinstructions=self.enable_superinstructions,
                max_task_depth=self.max_task_depth,
                actor_system=actor_system,
                defer_actor_drain=True,
            )
            child._task_depth = self._task_depth + 1
            child_globals = dict(globals_)
            for name, value in zip(hidden_names, handle.arguments):
                child_globals[name] = value
            captured: list[RuntimeValue] = []

            def capture_result(snapshot: InstructionSnapshot) -> None:
                if result_slot is None or snapshot.frame_name != "<main>" or snapshot.instruction.opcode is not Opcode.HALT:
                    return
                local = snapshot.frames[-1].locals[result_slot]
                if local.initialized and local.value is not None:
                    captured.append(local.value)

            remaining_steps = self.max_steps - executed
            if remaining_steps < 1:
                raise RuntimeError(f"Instruction limit ({self.max_steps}) exceeded while executing a child task.")
            result = child.execute(
                task_module,
                initial_globals=child_globals,
                on_instruction=capture_result,
                debug_symbols={"<main>": {0: ("_rifai_task_result", target.return_type)}} if result_slot is not None else None,
                trace=trace,
            )
            executed += result.instructions_executed
            for name, value in result.globals.items():
                if name not in hidden_names:
                    globals_[name] = value
            for line in result.output:
                output_chars += len(line)
                if output_chars > self.max_output_chars:
                    raise RuntimeError(f"Output limit ({self.max_output_chars} characters) exceeded by a child task.")
                output.append(line)
            if trace is not None:
                trace.observe("task.complete", {
                    "task_id": handle.task_id,
                    "function": handle.function_name,
                    "status": "success",
                })
            if result_slot is not None:
                if not captured:
                    raise RuntimeError("Task completed without capturing its declared result.")
                value = captured[-1]
                if not self._matches_type(value, target.return_type):
                    raise RuntimeError("Task result type does not match its declaration.")
                return value
            return None


        def run_actor_handler(actor_name: str, method_name: str, state: object, arguments: tuple[object, ...]):
            nonlocal executed, output_chars
            if trace is not None and actor_system is not None:
                trace.observe("actor.schedule", {
                    "actor_id": actor_system.current_actor_id,
                    "actor_type": actor_name,
                    "method": method_name,
                    "arguments": [format_value(value) for value in arguments],
                })
            if actor_system is None:
                raise ActorRuntimeError("Actor bytecode requires an active ActorSystem.")
            actor = actor_definitions.get(actor_name)
            if actor is None:
                raise ActorRuntimeError(f"Actor definition '{actor_name}' is missing.")
            method = next((item for item in actor.methods if item.name == method_name), None)
            if method is None:
                raise ActorRuntimeError(f"Actor '{actor_name}' has no message '{method_name}'.")
            target = functions.get(method.function_name)
            if target is None or target.is_task or target.capture_types:
                raise ActorRuntimeError(f"Actor handler '{method.function_name}' is missing or invalid.")
            if len(arguments) != len(method.parameter_types):
                raise ActorRuntimeError(f"Actor message '{actor_name}.{method_name}' received an invalid argument count.")
            for index, (value, expected) in enumerate(zip(arguments, method.parameter_types), start=1):
                if not self._matches_type(value, expected):
                    raise ActorRuntimeError(f"Actor message argument {index} expected '{expected}'.")
            missing = self.capability_policy.missing(target.effects)
            if missing:
                raise CapabilityError(
                    "Actor handler requires capability grant(s) not provided by the host: "
                    + ", ".join(missing) + "."
                )

            # Work on a private state snapshot. ActorSystem commits this
            # replacement only after the handler and reply are validated.
            # ActorSystem already supplies a private per-message state snapshot.
            working_state = state
            hidden_names = (
                "__rifai_internal_actor_state",
                *(f"__rifai_internal_actor_arg_{index}" for index in range(target.arity - 1)),
            )
            wrapper_name = f"__rifai_internal_actor_entry_{actor_name}_{method_name}"
            reserved_names = {item.name for item in module.functions}
            while wrapper_name in reserved_names:
                wrapper_name += "_"
            wrapper_target = replace(
                target,
                name=wrapper_name,
                chunk=replace(target.chunk, name=wrapper_name),
                is_task=False,
            )
            instructions: list[Instruction] = [
                *(Instruction(Opcode.LOAD_GLOBAL, name) for name in hidden_names),
                Instruction(Opcode.CALL, wrapper_name),
            ]
            result_slot = 0 if target.returns_value else None
            if result_slot is not None:
                instructions.append(Instruction(Opcode.STORE_LOCAL, result_slot))
            instructions.append(Instruction(Opcode.HALT))
            wrapper = CodeChunk(
                "<actor-entry>",
                tuple(instructions),
                local_count=1 if result_slot is not None else 0,
            )
            actor_module = BytecodeModule(
                constants=module.constants,
                main=wrapper,
                source_name=module.source_name,
                format_version=module.format_version,
                functions=(*module.functions, wrapper_target),
                debug_info=None,
                required_effects=target.effects,
                actor_definitions=module.actor_definitions,
            )

            child_globals: dict[str, RuntimeValue] = {}
            # Globals are snapshotted at the boundary as well: actor handlers
            # cannot mutate objects shared with the outer VM through globals.
            for name, value in globals_.items():
                if name not in hidden_names:
                    child_globals[name] = actor_system.copy_for_transfer(value)
            child_globals[hidden_names[0]] = working_state
            for name, value in zip(hidden_names[1:], arguments):
                child_globals[name] = value

            captured: list[RuntimeValue] = []
            def capture_actor_result(snapshot: InstructionSnapshot) -> None:
                if result_slot is None or snapshot.frame_name != "<main>" or snapshot.instruction.opcode is not Opcode.HALT:
                    return
                local = snapshot.frames[-1].locals[result_slot]
                if local.initialized and local.value is not None:
                    captured.append(local.value)

            remaining_steps = self.max_steps - executed
            if remaining_steps < 1:
                raise RuntimeError("Instruction limit exceeded before executing an actor handler.")
            child = VirtualMachine(
                max_steps=remaining_steps,
                max_stack_depth=self.max_stack_depth,
                max_call_depth=self.max_call_depth,
                max_string_length=self.max_string_length,
                max_output_chars=max(1, self.max_output_chars - output_chars),
                max_integer_bits=self.max_integer_bits,
                max_array_items=self.max_array_items,
                capabilities=self.capability_policy,
                max_file_bytes=self.max_file_bytes,
                gc_threshold=self.gc_threshold,
                gc_enabled=self.gc_enabled,
                enable_superinstructions=self.enable_superinstructions,
                max_task_depth=self.max_task_depth,
                actor_system=actor_system,
                defer_actor_drain=True,
            )
            result = child.execute(
                actor_module,
                initial_globals=child_globals,
                on_instruction=capture_actor_result,
                debug_symbols={"<main>": {0: ("_rifai_actor_result", target.return_type)}} if result_slot is not None else None,
                trace=trace,
            )
            executed += result.instructions_executed
            for line in result.output:
                output_chars += len(line)
                if output_chars > self.max_output_chars:
                    raise RuntimeError(f"Output limit ({self.max_output_chars} characters) exceeded by an actor handler.")
                output.append(line)
            response = None
            if result_slot is not None:
                if not captured:
                    raise ActorRuntimeError("Actor handler completed without a response value.")
                response = captured[-1]
                if not self._matches_type(response, target.return_type):
                    raise ActorRuntimeError("Actor handler returned a value with an invalid type.")
            return ActorTransition(working_state, response)


        while frames:
            frame = frames[-1]
            if frame.ip < 0 or frame.ip >= len(frame.instructions):
                raise VMRuntimeError(
                    f"Instruction pointer escaped code chunk '{frame.name}'."
                )
            if executed >= self.max_steps:
                limit_instruction = frame.instructions[frame.ip]
                if isinstance(limit_instruction, (_FusedLocalIntUpdate, _FusedLocalIntCompareBranch)):
                    limit_instruction = limit_instruction.load
                raise fault(
                    f"Instruction limit ({self.max_steps}) exceeded.",
                    limit_instruction,
                )

            instruction = frame.instructions[frame.ip]
            if isinstance(instruction, (_FusedLocalIntUpdate, _FusedLocalIntCompareBranch)):
                logical_count = instruction.logical_instruction_count
                if self.max_steps - executed < logical_count:
                    frame.instructions = frame.chunk.instructions
                    frame.ip = instruction.original_start
                    continue

                left_value = frame.locals[instruction.left_slot]
                if left_value is _UNINITIALIZED:
                    raise fault(
                        f"Local slot {instruction.left_slot} was read before initialization.",
                        instruction.left_load,
                    )

                if instruction.right_local_slot is not None:
                    right_value = frame.locals[instruction.right_local_slot]
                    if right_value is _UNINITIALIZED:
                        raise fault(
                            f"Local slot {instruction.right_local_slot} was read before initialization.",
                            instruction.right_load,
                        )
                else:
                    right_value = instruction.constant

                # Dynamic bytecode is permitted to reach the VM API. If it
                # does not satisfy the integer specialization, deoptimize and
                # let the canonical instructions perform their full checks.
                if type(left_value) is not int or type(right_value) is not int:
                    frame.instructions = frame.chunk.instructions
                    frame.ip = instruction.original_start
                    continue

                stack_size = len(stack)
                if stack_size >= self.max_stack_depth:
                    raise fault(
                        f"Operand stack limit ({self.max_stack_depth}) exceeded.",
                        instruction.left_load,
                    )
                if stack_size + 1 >= self.max_stack_depth:
                    raise fault(
                        f"Operand stack limit ({self.max_stack_depth}) exceeded.",
                        instruction.right_load,
                    )
                if left_value.bit_length() > self.max_integer_bits:
                    raise fault(
                        f"Integer bit limit ({self.max_integer_bits}) exceeded.",
                        instruction.left_load,
                    )
                if right_value.bit_length() > self.max_integer_bits:
                    raise fault(
                        f"Integer bit limit ({self.max_integer_bits}) exceeded.",
                        instruction.right_load,
                    )

                if isinstance(instruction, _FusedLocalIntUpdate):
                    estimated_bits = max(
                        left_value.bit_length(), right_value.bit_length()
                    ) + 1
                    if estimated_bits > self.max_integer_bits:
                        raise fault(
                            f"Integer bit limit ({self.max_integer_bits}) exceeded.",
                            instruction.operation,
                        )
                    result = left_value + right_value
                    if result.bit_length() > self.max_integer_bits:
                        raise fault(
                            f"Integer bit limit ({self.max_integer_bits}) exceeded.",
                            instruction.operation,
                        )
                    if instruction.result_slot is not None:
                        frame.locals[instruction.result_slot] = result
                    frame.locals[instruction.destination_slot] = result
                    frame.ip += 1
                else:
                    comparison = instruction.comparison
                    if comparison is Opcode.EQUAL:
                        condition = left_value == right_value
                    elif comparison is Opcode.NOT_EQUAL:
                        condition = left_value != right_value
                    elif comparison is Opcode.LESS:
                        condition = left_value < right_value
                    elif comparison is Opcode.LESS_EQUAL:
                        condition = left_value <= right_value
                    elif comparison is Opcode.GREATER:
                        condition = left_value > right_value
                    else:
                        condition = left_value >= right_value
                    if instruction.result_slot is not None:
                        frame.locals[instruction.result_slot] = condition
                    frame.ip = frame.ip + 1 if condition else instruction.target_ip

                executed += logical_count
                dispatches += 1
                superinstructions += 1
                continue
            if on_instruction is not None:
                frame_snapshots: list[DebugFrameSnapshot] = []
                for active_frame in frames:
                    names = (debug_symbols or {}).get(active_frame.name, {})
                    local_snapshots = []
                    for slot, local_value in enumerate(active_frame.locals):
                        local_name, type_name = names.get(
                            slot, (f"local[{slot}]", "unknown")
                        )
                        initialized = local_value is not _UNINITIALIZED
                        local_snapshots.append(
                            DebugLocalSnapshot(
                                slot=slot,
                                name=local_name,
                                type_name=type_name,
                                initialized=initialized,
                                value=local_value if initialized else None,
                            )
                        )
                    frame_snapshots.append(
                        DebugFrameSnapshot(
                            name=active_frame.name,
                            instruction_pointer=active_frame.ip,
                            stack_base=active_frame.stack_base,
                            is_main=active_frame.is_main,
                            locals=tuple(local_snapshots),
                        )
                    )
                on_instruction(
                    InstructionSnapshot(
                        instruction=instruction,
                        frame_name=frame.name,
                        instruction_index=frame.ip,
                        frames=tuple(frame_snapshots),
                        operand_stack=tuple(stack),
                        globals=tuple(sorted(globals_.items())),
                        instructions_executed=executed,
                        actor_snapshots=actor_system.debug_snapshot() if actor_system is not None else (),
                    )
                )
            if profiler is not None:
                profiler.record_instruction(
                    instruction, frame.name, frame.ip, len(stack), len(frames)
                )
            opcode = instruction.opcode
            next_ip = frame.ip + 1
            executed += 1
            dispatches += 1

            if opcode is Opcode.CONSTANT:
                push(module.constants[instruction.operand], instruction)
            elif opcode is Opcode.POP:
                pop(instruction)
            elif opcode is Opcode.DUP:
                if not stack:
                    raise fault("DUP requires a value on the operand stack.", instruction)
                push(stack[-1], instruction)
            elif opcode is Opcode.LOAD_LOCAL:
                value = frame.locals[instruction.operand]
                if value is _UNINITIALIZED:
                    raise fault(
                        f"Local slot {instruction.operand} was read before initialization.",
                        instruction,
                    )
                push(value, instruction)
            elif opcode is Opcode.STORE_LOCAL:
                frame.locals[instruction.operand] = pop(instruction)
            elif opcode is Opcode.LOAD_GLOBAL:
                if instruction.operand not in globals_:
                    raise fault(
                        f"Undefined global variable '{instruction.operand}'.",
                        instruction,
                    )
                push(globals_[instruction.operand], instruction)
            elif opcode is Opcode.STORE_GLOBAL:
                require_capability("State", instruction)
                value = pop(instruction)
                if isinstance(value, TaskHandle):
                    raise fault("Task handles cannot escape their owning scope through global state.", instruction)
                globals_[instruction.operand] = value
            elif opcode in _ARRAY_OPCODE_TYPES or opcode is Opcode.ARRAY_NEW_TYPED:
                if opcode is Opcode.ARRAY_NEW_TYPED:
                    element_type, count_text = instruction.operand.rsplit("|", 1)
                    count = int(count_text)
                else:
                    count = instruction.operand
                    element_type = _ARRAY_OPCODE_TYPES[opcode]
                if len(stack) < count:
                    raise fault("Array construction has insufficient element values.", instruction)
                values = stack[-count:] if count else []
                if count:
                    del stack[-count:]
                if not all(self._matches_type(value, element_type) for value in values):
                    raise fault(
                        f"{opcode.value} received an element with the wrong runtime type.",
                        instruction,
                    )
                if count > self.max_array_items:
                    raise fault(
                        f"Array item limit ({self.max_array_items}) exceeded.",
                        instruction,
                    )
                push(ArrayValue(element_type, list(values)), instruction)
            elif opcode is Opcode.STRUCT_NEW:
                type_name, schema_text = instruction.operand.split("|", 1)
                field_types: dict[str, str] = {}
                for entry in schema_text.split(","):
                    field_name, field_type = entry.split(":", 1)
                    field_types[field_name] = field_type
                push(StructValue(type_name, field_types, {}), instruction)
            elif opcode is Opcode.FIELD_GET:
                record = pop(instruction)
                if not isinstance(record, StructValue):
                    raise fault("FIELD_GET requires a struct value.", instruction)
                if instruction.operand not in record.field_types:
                    raise fault(f"Struct '{record.type_name}' has no field '{instruction.operand}'.", instruction)
                if instruction.operand not in record.fields:
                    raise fault(f"Field '{instruction.operand}' was read before initialization.", instruction)
                push(record.fields[instruction.operand], instruction)
            elif opcode is Opcode.FIELD_SET:
                require_capability("State", instruction)
                value = pop(instruction)
                record = pop(instruction)
                if not isinstance(record, StructValue):
                    raise fault("FIELD_SET requires a struct value.", instruction)
                expected = record.field_types.get(instruction.operand)
                if expected is None:
                    raise fault(f"Struct '{record.type_name}' has no field '{instruction.operand}'.", instruction)
                if not self._matches_type(value, expected):
                    raise fault(f"Field '{instruction.operand}' expects '{expected}'.", instruction)
                record.fields[instruction.operand] = value
            elif opcode is Opcode.ENUM_NEW:
                enum_name, variants_text, variant = instruction.operand.split("|", 2)
                variants = variants_text.split(",")
                if variant not in variants:
                    raise fault(f"Enum '{enum_name}' has no variant '{variant}'.", instruction)
                push(EnumValue(enum_name, variant), instruction)
            elif opcode is Opcode.ENUM_NEW_PAYLOAD:
                enum_name, variant, payload_types_text = instruction.operand.split("|", 2)
                payload_types = payload_types_text.split(",") if payload_types_text else []
                if len(stack) < len(payload_types):
                    raise fault("Enum construction has insufficient payload values.", instruction)
                values = stack[-len(payload_types):] if payload_types else []
                if payload_types:
                    del stack[-len(payload_types):]
                for index, (value, expected) in enumerate(zip(values, payload_types)):
                    if not self._matches_type(value, expected):
                        raise fault(f"Payload {index + 1} of '{enum_name}.{variant}' expects '{expected}'.", instruction)
                push(EnumValue(enum_name, variant, tuple(values)), instruction)
            elif opcode is Opcode.ENUM_IS:
                enum_value = pop(instruction)
                enum_name, variant = instruction.operand.split("|", 1)
                if not isinstance(enum_value, EnumValue) or enum_value.type_name != enum_name:
                    raise fault(f"ENUM_IS requires a value of enum type '{enum_name}'.", instruction)
                push(enum_value.variant == variant, instruction)
            elif opcode is Opcode.ENUM_GET:
                enum_value = pop(instruction)
                enum_name, variant, index_text, expected = instruction.operand.split("|", 3)
                index = int(index_text)
                if not isinstance(enum_value, EnumValue) or enum_value.type_name != enum_name or enum_value.variant != variant:
                    raise fault(f"ENUM_GET requires '{enum_name}.{variant}'.", instruction)
                if index < 0 or index >= len(enum_value.payloads):
                    raise fault(f"Enum payload index {index} is out of range.", instruction)
                value = enum_value.payloads[index]
                if not self._matches_type(value, expected):
                    raise fault(f"Enum payload {index + 1} has an invalid runtime type.", instruction)
                push(value, instruction)
            elif opcode is Opcode.ARRAY_GET:
                index = pop(instruction)
                array = pop(instruction)
                if not isinstance(array, ArrayValue) or type(index) is not int:
                    raise fault("ARRAY_GET requires an array and an integer index.", instruction)
                if index < 0 or index >= len(array.items):
                    raise fault(
                        f"Array index {index} is out of bounds for length {len(array.items)}.",
                        instruction,
                    )
                push(array.items[index], instruction)
            elif opcode is Opcode.ARRAY_SET:
                require_capability("State", instruction)
                value = pop(instruction)
                index = pop(instruction)
                array = pop(instruction)
                if not isinstance(array, ArrayValue) or type(index) is not int:
                    raise fault("ARRAY_SET requires an array and an integer index.", instruction)
                if not self._matches_type(value, array.element_type):
                    raise fault("ARRAY_SET value does not match the array element type.", instruction)
                if index < 0 or index >= len(array.items):
                    raise fault(
                        f"Array index {index} is out of bounds for length {len(array.items)}.",
                        instruction,
                    )
                array.items[index] = value
            elif opcode is Opcode.LENGTH:
                value = pop(instruction)
                if isinstance(value, ArrayValue):
                    push(len(value.items), instruction)
                elif type(value) is str:
                    push(len(value), instruction)
                else:
                    raise fault("LENGTH requires a string or array.", instruction)
            elif opcode is Opcode.ARRAY_PUSH:
                require_capability("State", instruction)
                value = pop(instruction)
                array = pop(instruction)
                if not isinstance(array, ArrayValue):
                    raise fault("ARRAY_PUSH requires an array as its first argument.", instruction)
                if not self._matches_type(value, array.element_type):
                    raise fault("ARRAY_PUSH value does not match the array element type.", instruction)
                if len(array.items) >= self.max_array_items:
                    raise fault(
                        f"Array item limit ({self.max_array_items}) exceeded.",
                        instruction,
                    )
                array.items.append(value)
            elif opcode is Opcode.ARRAY_POP:
                require_capability("State", instruction)
                array = pop(instruction)
                if not isinstance(array, ArrayValue):
                    raise fault("ARRAY_POP requires an array.", instruction)
                if not array.items:
                    raise fault("Cannot pop from an empty array.", instruction)
                push(array.items.pop(), instruction)
            elif opcode is Opcode.NEGATE:
                value = pop(instruction)
                if type(value) not in (int, float):
                    raise fault("Unary NEGATE requires an int or float.", instruction)
                push(-value, instruction)
            elif opcode is Opcode.NOT:
                value = pop(instruction)
                if type(value) is not bool:
                    raise fault("NOT requires a bool.", instruction)
                push(not value, instruction)
            elif opcode in (
                Opcode.ADD,
                Opcode.SUBTRACT,
                Opcode.MULTIPLY,
                Opcode.DIVIDE,
                Opcode.MODULO,
            ):
                right = pop(instruction)
                left = pop(instruction)
                if opcode is Opcode.ADD and type(left) is type(right) is str:
                    if len(left) + len(right) > self.max_string_length:
                        raise fault(
                            f"String length limit ({self.max_string_length}) exceeded.",
                            instruction,
                        )
                    push(left + right, instruction)
                else:
                    if type(left) not in (int, float) or type(left) is not type(right):
                        raise fault(
                            f"{opcode.value} requires matching numeric operands.",
                            instruction,
                        )
                    if type(left) is int:
                        left_bits = left.bit_length()
                        right_bits = right.bit_length()
                        if opcode in (Opcode.ADD, Opcode.SUBTRACT):
                            estimated_bits = max(left_bits, right_bits) + 1
                        elif opcode is Opcode.MULTIPLY and left and right:
                            estimated_bits = left_bits + right_bits
                        else:
                            estimated_bits = max(left_bits, right_bits)
                        if estimated_bits > self.max_integer_bits:
                            raise fault(
                                f"Integer bit limit ({self.max_integer_bits}) exceeded.",
                                instruction,
                            )
                    if opcode is Opcode.ADD:
                        value = left + right
                    elif opcode is Opcode.SUBTRACT:
                        value = left - right
                    elif opcode is Opcode.MULTIPLY:
                        value = left * right
                    elif opcode is Opcode.DIVIDE:
                        if right == 0:
                            raise fault("Division by zero.", instruction)
                        try:
                            value = left / right
                        except OverflowError:
                            raise fault("Numeric result is outside the supported range.", instruction) from None
                    else:
                        if type(left) is not int:
                            raise fault("MODULO requires integer operands.", instruction)
                        if right == 0:
                            raise fault("Modulo by zero.", instruction)
                        value = left % right
                    push(value, instruction)
            elif opcode in (
                Opcode.EQUAL,
                Opcode.NOT_EQUAL,
                Opcode.LESS,
                Opcode.LESS_EQUAL,
                Opcode.GREATER,
                Opcode.GREATER_EQUAL,
            ):
                right = pop(instruction)
                left = pop(instruction)
                if type(left) is not type(right):
                    raise fault(
                        f"{opcode.value} requires operands of the same type.",
                        instruction,
                    )
                if opcode in (
                    Opcode.LESS,
                    Opcode.LESS_EQUAL,
                    Opcode.GREATER,
                    Opcode.GREATER_EQUAL,
                ) and type(left) not in (int, float):
                    raise fault(
                        f"{opcode.value} requires numeric operands.",
                        instruction,
                    )
                if opcode is Opcode.EQUAL:
                    value = left == right
                elif opcode is Opcode.NOT_EQUAL:
                    value = left != right
                elif opcode is Opcode.LESS:
                    value = left < right
                elif opcode is Opcode.LESS_EQUAL:
                    value = left <= right
                elif opcode is Opcode.GREATER:
                    value = left > right
                else:
                    value = left >= right
                push(value, instruction)
            elif opcode in (Opcode.AND, Opcode.OR):
                right = pop(instruction)
                left = pop(instruction)
                if type(left) is not bool or type(right) is not bool:
                    raise fault(
                        f"{opcode.value} requires boolean operands.",
                        instruction,
                    )
                push((left and right) if opcode is Opcode.AND else (left or right), instruction)
            elif opcode is Opcode.PRINT:
                require_capability("ConsoleWrite", instruction)
                value = pop(instruction)
                if isinstance(value, TaskHandle):
                    raise fault("Task handles are not printable values.", instruction)
                if isinstance(value, ActorRef):
                    raise fault("Actor references are opaque capabilities and are not printable values.", instruction)
                rendered = format_value(value)
                if output_chars + len(rendered) > self.max_output_chars:
                    raise fault(
                        f"Captured output limit ({self.max_output_chars} characters) exceeded.",
                        instruction,
                    )
                output.append(rendered)
                output_chars += len(rendered)
                if trace is not None:
                    trace.observe("console.write", {"value": rendered})
                if profiler is not None:
                    profiler.record_output(len(rendered))
            elif opcode is Opcode.JUMP:
                next_ip = instruction.operand
            elif opcode is Opcode.JUMP_IF_FALSE:
                condition = pop(instruction)
                if type(condition) is not bool:
                    raise fault("JUMP_IF_FALSE requires a boolean condition.", instruction)
                if not condition:
                    next_ip = instruction.operand

            elif opcode is Opcode.ACTOR_NEW:
                if actor_system is None:
                    raise fault("ACTOR_NEW requires an active ActorSystem.", instruction)
                actor = actor_definitions.get(instruction.operand)
                if actor is None:
                    raise fault(f"Actor definition '{instruction.operand}' does not exist.", instruction)
                field_types: dict[str, str] = {}
                fields: dict[str, RuntimeValue] = {}
                for field in actor.fields:
                    field_types[field.name] = field.type_name
                    default = field.default_value
                    if field.type_name.endswith("[]"):
                        fields[field.name] = ArrayValue(field.type_name[:-2], list(default))
                    else:
                        fields[field.name] = default
                state = StructValue(actor.state_type, field_types, fields)
                try:
                    reference = actor_system.spawn(
                        lambda actor_state, message, actor_name=actor.name: run_actor_handler(
                            actor_name, message[0], actor_state, message[1]
                        ),
                        state=state,
                        name=actor.name,
                        actor_type=actor.name,
                    )
                except (TypeError, ValueError, RuntimeError) as exc:
                    raise fault(str(exc), instruction) from None
                if trace is not None:
                    trace.observe("actor.create", {
                        "actor_id": reference.actor_id,
                        "actor_type": actor.name,
                    })
                push(reference, instruction)
            elif opcode in (Opcode.ACTOR_SEND, Opcode.ACTOR_ASK):
                if actor_system is None:
                    raise fault(f"{opcode.value} requires an active ActorSystem.", instruction)
                actor_name, method_name, count_text = instruction.operand.split("|", 2)
                argument_count = int(count_text)
                if len(stack) < argument_count + 1:
                    raise fault("Not enough values for actor message dispatch.", instruction)
                base = len(stack) - argument_count - 1
                reference = stack[base]
                arguments = tuple(stack[base + 1:])
                del stack[base:]
                if not isinstance(reference, ActorRef) or reference.actor_type != actor_name:
                    raise fault(f"{opcode.value} requires an Actor<{actor_name}> reference.", instruction)
                if trace is not None:
                    trace.observe("actor.dispatch", {
                        "operation": opcode.value,
                        "actor_id": reference.actor_id,
                        "actor_type": actor_name,
                        "method": method_name,
                        "arguments": [format_value(value) for value in arguments],
                    })
                try:
                    if opcode is Opcode.ACTOR_SEND:
                        actor_system.send(reference, (method_name, arguments))
                    else:
                        response = actor_system.ask(
                            reference,
                            (method_name, arguments),
                            max_steps=max(1, self.max_steps - executed),
                        )
                        actor = actor_definitions[actor_name]
                        method = next(item for item in actor.methods if item.name == method_name)
                        if not self._matches_type(response, method.return_type):
                            raise ActorRuntimeError("Actor reply type does not match its declared response type.")
                        push(response, instruction)
                except (ActorExecutionError, ActorRuntimeError, TypeError, ValueError, CapabilityError) as exc:
                    raise fault(str(exc), instruction) from None
            elif opcode is Opcode.TASK_SCOPE_ENTER:
                try:
                    scope_id = scheduler.begin_scope(len(frames) - 1)
                    if trace is not None:
                        trace.observe("task.scope.enter", {
                            "scope_id": scope_id,
                            "frame": frame.name,
                            "task_depth": self._task_depth,
                        })
                except (TypeError, ValueError, RuntimeError) as exc:
                    raise fault(str(exc), instruction) from None
            elif opcode is Opcode.TASK_SCOPE_EXIT:
                try:
                    if trace is not None:
                        trace.observe("task.scope.exit", {
                            "scope_id": scheduler.current_scope_id,
                            "frame": frame.name,
                            "task_depth": self._task_depth,
                        })
                    scheduler.end_scope(run_task)
                except (TaskExecutionError, RuntimeError, CapabilityError) as exc:
                    raise fault(str(exc), instruction) from None
            elif opcode is Opcode.TASK_SPAWN:
                target = functions.get(instruction.operand)
                if target is None or not target.is_task:
                    raise fault("TASK_SPAWN target is missing or is not a task function.", instruction)
                if target.capture_types:
                    raise fault("Task functions cannot be spawned as closure bodies.", instruction)
                if self._task_depth >= self.max_task_depth:
                    raise fault(f"Task nesting limit ({self.max_task_depth}) exceeded.", instruction)
                missing = self.capability_policy.missing(target.effects)
                if missing:
                    raise fault("Task requires capability grant(s) not provided by the host: " + ", ".join(missing) + ".", instruction)
                if len(stack) < target.arity:
                    raise fault("Not enough arguments for task spawn.", instruction)
                base = len(stack) - target.arity
                arguments = tuple(stack[base:])
                del stack[base:]
                for index, (value, expected) in enumerate(zip(arguments, target.parameter_types), start=1):
                    if not self._matches_type(value, expected):
                        raise fault(f"Argument {index} of task '{target.name}' expected '{expected}'.", instruction)
                try:
                    handle = scheduler.spawn(target.name, arguments, target.return_type, target.effects)
                    if trace is not None:
                        trace.observe("task.spawn", {
                            "task_id": handle.task_id,
                            "scope_id": handle.owner_scope_id,
                            "function": handle.function_name,
                            "arguments": [format_value(value) for value in arguments],
                        })
                except (TypeError, ValueError, RuntimeError) as exc:
                    raise fault(str(exc), instruction) from None
                push(handle, instruction)
            elif opcode is Opcode.TASK_AWAIT:
                handle = pop(instruction)
                if not isinstance(handle, TaskHandle):
                    raise fault("TASK_AWAIT requires a Task<T> handle.", instruction)
                if instruction.operand != handle.result_type:
                    raise fault("Task result type does not match TASK_AWAIT metadata.", instruction)
                try:
                    if trace is not None:
                        trace.observe("task.await", {
                            "task_id": handle.task_id,
                            "scope_id": handle.owner_scope_id,
                        })
                    value = scheduler.await_task(handle, run_task)
                except (TaskExecutionError, RuntimeError, CapabilityError) as exc:
                    raise fault(str(exc), instruction) from None
                if handle.result_type != "void":
                    if value is None or not self._matches_type(value, handle.result_type):
                        raise fault("Task returned a value with an invalid result type.", instruction)
                    push(value, instruction)
            elif opcode is Opcode.TASK_CANCEL:
                handle = pop(instruction)
                if not isinstance(handle, TaskHandle):
                    raise fault("TASK_CANCEL requires a Task<T> handle.", instruction)
                try:
                    if trace is not None:
                        trace.observe("task.cancel", {
                            "task_id": handle.task_id,
                            "scope_id": handle.owner_scope_id,
                        })
                    scheduler.cancel(handle)
                except (TypeError, ValueError, RuntimeError) as exc:
                    raise fault(str(exc), instruction) from None
            elif opcode is Opcode.MAKE_CLOSURE:
                target = functions.get(instruction.operand)
                if target is None:
                    raise fault(f"Undefined closure target '{instruction.operand}'.", instruction)
                capture_count = len(target.capture_types)
                if len(stack) < capture_count:
                    raise fault("Not enough values to create closure captures.", instruction)
                captures = tuple(stack[-capture_count:]) if capture_count else ()
                if capture_count:
                    del stack[-capture_count:]
                for index, (value, expected) in enumerate(zip(captures, target.capture_types), start=1):
                    if not self._matches_type(value, expected):
                        raise fault(
                            f"Capture {index} of '{target.name}' expected '{expected}'.",
                            instruction,
                        )
                signature = "fn(" + ",".join(target.parameter_types) + ")->" + target.return_type
                push(ClosureValue(target.name, signature, captures), instruction)
            elif opcode is Opcode.CALL_INDIRECT:
                parsed_signature = self._parse_function_type_signature(instruction.operand)
                if parsed_signature is None:
                    raise fault("Indirect call has a malformed function signature.", instruction)
                parameter_types, declared_return_type, declared_effects = parsed_signature
                arity = len(parameter_types)
                if len(stack) < arity + 1:
                    raise fault("Not enough values for indirect function call.", instruction)
                argument_base = len(stack) - arity - 1
                closure = stack[argument_base]
                if not isinstance(closure, ClosureValue):
                    raise fault("Indirect call requires a closure value.", instruction)
                base_signature = "fn(" + ",".join(parameter_types) + ")->" + declared_return_type
                if closure.signature != base_signature:
                    raise fault("Indirect call signature does not match the closure type.", instruction)
                target = functions.get(closure.function_name)
                if target is None:
                    raise fault("Closure references a missing function body.", instruction)
                allowed_effects = set(
                    declared_effects
                    if declared_effects is not None
                    else ("ConsoleWrite", "FileRead", "FileWrite", "State")
                )
                excess_effects = set(target.effects) - allowed_effects
                if excess_effects:
                    raise fault(
                        "Indirect call effect contract violation: closure requires "
                        + ", ".join(sorted(excess_effects))
                        + ".",
                        instruction,
                    )
                if (
                    target.parameter_types != parameter_types
                    or target.return_type != declared_return_type
                    or len(target.capture_types) != len(closure.captures)
                    or target.arity != arity
                ):
                    raise fault("Closure environment does not match its function signature.", instruction)
                local_values: list[RuntimeValue | object] = stack[argument_base + 1:]
                for index, expected in enumerate(target.parameter_types):
                    if not self._matches_type(local_values[index], expected):
                        raise fault(f"Argument {index + 1} of closure expected '{expected}'.", instruction)
                for index, (value, expected) in enumerate(zip(closure.captures, target.capture_types), start=1):
                    if not self._matches_type(value, expected):
                        raise fault(f"Capture {index} of closure expected '{expected}'.", instruction)
                local_values.extend(closure.captures)
                local_values.extend([_UNINITIALIZED] * (target.chunk.local_count - len(local_values)))
                del stack[argument_base:]
                if len(frames) >= self.max_call_depth:
                    raise fault(f"Call stack limit ({self.max_call_depth}) exceeded.", instruction)
                frame.ip = next_ip
                if profiler is not None:
                    profiler.record_call(target.name)
                frames.append(_CallFrame(
                    chunk=target.chunk,
                    instructions=function_instructions[target.name],
                    name=target.name,
                    locals=local_values,
                    ip=0,
                    stack_base=argument_base,
                    returns_value=target.returns_value,
                    return_type=target.return_type,
                ))
                if profiler is not None:
                    profiler.observe_call_depth(len(frames))
                continue
            elif opcode is Opcode.CALL:
                target = functions.get(instruction.operand)
                if target is None and instruction.operand in BUILTIN_ARITIES:
                    name = instruction.operand
                    arity = BUILTIN_ARITIES[name]
                    if len(stack) < arity:
                        raise fault(f"Not enough arguments for standard-library function '{name}'.", instruction)
                    args = stack[-arity:] if arity else []
                    if arity:
                        del stack[-arity:]

                    def require_builtin_type(index: int, expected: str) -> None:
                        if index >= len(args) or not self._matches_type(args[index], expected):
                            raise fault(
                                f"Standard-library function '{name}' expects argument {index + 1} to be {expected}.",
                                instruction,
                            )

                    if name in ("abs", "sqrt", "round", "to_int", "to_float"):
                        if type(args[0]) not in (int, float):
                            raise fault(f"'{name}' expects a numeric argument.", instruction)
                    elif name in ("min", "max"):
                        if (
                            type(args[0]) not in (int, float)
                            or type(args[1]) is not type(args[0])
                        ):
                            raise fault(f"'{name}' expects two matching numeric arguments.", instruction)
                    elif name in ("contains", "starts_with", "ends_with"):
                        require_builtin_type(0, "string")
                        require_builtin_type(1, "string")
                    elif name == "substring":
                        require_builtin_type(0, "string")
                        require_builtin_type(1, "int")
                        require_builtin_type(2, "int")
                    elif name in ("read_text", "file_exists"):
                        require_builtin_type(0, "string")
                    elif name == "write_text":
                        require_builtin_type(0, "string")
                        require_builtin_type(1, "string")

                    try:
                        if name == "abs":
                            value = abs(args[0])
                        elif name == "min":
                            value = min(args)
                        elif name == "max":
                            value = max(args)
                        elif name == "sqrt":
                            value = math.sqrt(args[0])
                        elif name == "round":
                            value = round(args[0])
                        elif name == "to_int":
                            value = int(args[0])
                        elif name == "to_float":
                            value = float(args[0])
                        elif name == "to_string":
                            value = format_value(args[0])
                        elif name == "contains":
                            value = args[1] in args[0]
                        elif name == "starts_with":
                            value = args[0].startswith(args[1])
                        elif name == "ends_with":
                            value = args[0].endswith(args[1])
                        elif name == "substring":
                            source, start, end = args
                            if start < 0 or end < start or end > len(source):
                                raise fault("substring indices are outside the string bounds.", instruction)
                            value = source[start:end]
                        elif name in FILE_IO_FUNCTIONS:
                            effect = (
                                "FileRead" if name in ("read_text", "file_exists")
                                else "FileWrite"
                            )
                            target_path = resolve_file_path(effect, args[0], instruction)

                            def perform_file_effect() -> dict[str, object]:
                                if name == "file_exists":
                                    return {"ok": True, "value": target_path.is_file()}
                                if name == "read_text":
                                    try:
                                        if target_path.stat().st_size > self.max_file_bytes:
                                            return {
                                                "ok": False,
                                                "message": f"File exceeds the configured read limit ({self.max_file_bytes} bytes).",
                                            }
                                        with target_path.open("rb") as handle:
                                            payload = handle.read(self.max_file_bytes + 1)
                                        if len(payload) > self.max_file_bytes:
                                            return {
                                                "ok": False,
                                                "message": f"File exceeds the configured read limit ({self.max_file_bytes} bytes).",
                                            }
                                        try:
                                            text_value = payload.decode("utf-8")
                                        except UnicodeDecodeError:
                                            return {"ok": False, "message": "File is not valid UTF-8 text."}
                                        return {"ok": True, "value": text_value}
                                    except OSError as exc:
                                        return {
                                            "ok": False,
                                            "message": f"Could not read file: {exc.strerror or exc}.",
                                        }

                                content = args[1]
                                encoded = content.encode("utf-8")
                                if len(encoded) > self.max_file_bytes:
                                    return {
                                        "ok": False,
                                        "message": f"File exceeds the configured write limit ({self.max_file_bytes} bytes).",
                                    }
                                if not target_path.parent.is_dir():
                                    return {"ok": False, "message": "Parent directory for file write does not exist."}
                                temporary_path = None
                                try:
                                    with tempfile.NamedTemporaryFile(
                                        mode="wb",
                                        dir=target_path.parent,
                                        prefix=".rifai-",
                                        delete=False,
                                    ) as handle:
                                        temporary_path = Path(handle.name)
                                        handle.write(encoded)
                                        handle.flush()
                                        os.fsync(handle.fileno())
                                    os.replace(temporary_path, target_path)
                                    return {"ok": True, "value": True}
                                except OSError as exc:
                                    if temporary_path is not None:
                                        try:
                                            temporary_path.unlink(missing_ok=True)
                                        except OSError:
                                            pass
                                    return {
                                        "ok": False,
                                        "message": f"Could not write file: {exc.strerror or exc}.",
                                    }

                            request: dict[str, object] = {"path": args[0]}
                            if name == "write_text":
                                request["content"] = args[1]
                            sensitive_path = any(
                                marker in str(args[0]).casefold()
                                for marker in (".env", "credential", "secret", "token", "password", "private")
                            )
                            result = (
                                trace.exchange(
                                    f"effect.{name}",
                                    request,
                                    perform_file_effect,
                                    sensitive=sensitive_path,
                                )
                                if trace is not None
                                else perform_file_effect()
                            )
                            if not isinstance(result, dict) or type(result.get("ok")) is not bool:
                                raise fault("Recorded file effect has an invalid result.", instruction)
                            if not result["ok"]:
                                message = result.get("message")
                                raise fault(
                                    message if isinstance(message, str) else "File effect failed.",
                                    instruction,
                                )
                            value = result.get("value")
                        else:
                            raise fault(f"Unknown standard-library function '{name}'.", instruction)
                    except (ArithmeticError, TypeError, ValueError, OverflowError) as exc:
                        raise fault(f"Standard-library function '{name}' failed: {exc}.", instruction) from None
                    push(value, instruction)
                    frame.ip = next_ip
                    continue
                if target is None:
                    raise fault(f"Undefined function '{instruction.operand}'.", instruction)
                if len(frames) >= self.max_call_depth:
                    raise fault(
                        f"Call stack limit ({self.max_call_depth}) exceeded.",
                        instruction,
                    )
                if target.capture_types:
                    raise fault(f"Function '{target.name}' requires a closure environment.", instruction)
                arity = target.arity
                if len(stack) < arity:
                    raise fault("Not enough arguments on the operand stack.", instruction)
                argument_base = len(stack) - arity
                # Reuse the argument slice as the callee's local array. This
                # avoids the former argument list plus a second local allocation.
                local_values: list[RuntimeValue | object] = stack[argument_base:]
                for index, expected in enumerate(target.parameter_types, start=1):
                    if not self._matches_type(local_values[index - 1], expected):
                        raise fault(
                            f"Argument {index} of '{target.name}' expected '{expected}'.",
                            instruction,
                        )
                local_values.extend(
                    [_UNINITIALIZED] * (target.chunk.local_count - arity)
                )
                del stack[argument_base:]
                frame.ip = next_ip
                if profiler is not None:
                    profiler.record_call(target.name)
                frames.append(
                    _CallFrame(
                        chunk=target.chunk,
                        instructions=function_instructions[target.name],
                        name=target.name,
                        locals=local_values,
                        ip=0,
                        stack_base=argument_base,
                        returns_value=target.returns_value,
                        return_type=target.return_type,
                    )
                )
                if profiler is not None:
                    profiler.observe_call_depth(len(frames))
                continue
            elif opcode is Opcode.RETURN:
                if frame.is_main:
                    raise fault("RETURN cannot execute in the main chunk.", instruction)
                returned: RuntimeValue | None = None
                if frame.returns_value:
                    returned = pop(instruction)
                    if frame.return_type is None or not self._matches_type(returned, frame.return_type):
                        raise fault(
                            f"Function '{frame.name}' returned a value with the wrong type.",
                            instruction,
                        )
                if len(stack) != frame.stack_base:
                    raise fault(
                        f"Function '{frame.name}' left an invalid operand stack state.",
                        instruction,
                    )
                try:
                    scheduler.unwind_frame(len(frames) - 1, run_task)
                except (TaskExecutionError, RuntimeError, CapabilityError) as exc:
                    raise fault(str(exc), instruction) from None
                frames.pop()
                if returned is not None:
                    if not frames:
                        raise fault("A function returned without a caller.", instruction)
                    push(returned, instruction)
                continue
            elif opcode is Opcode.HALT:
                if not frame.is_main:
                    raise fault("HALT cannot execute inside a function.", instruction)
                if scheduler.depth:
                    raise fault("Main program terminated with an active task scope.", instruction)
                scheduler.cancel_all()
                break
            else:
                raise fault(f"Unsupported opcode {opcode!r}.", instruction)

            frame.ip = next_ip

        if actor_system is not None and actor_definitions and not self._defer_actor_drain and not actor_system.is_running_handler:
            try:
                actor_system.run_until_idle(max_steps=max(1, self.max_steps - executed))
                actor_system.raise_if_failed()
            except (ActorExecutionError, ActorRuntimeError, TypeError, ValueError, CapabilityError) as exc:
                raise fault(str(exc), module.main.instructions[-1]) from None

        heap.collect(runtime_roots())
        heap_statistics = heap.statistics()
        profile_snapshot = None
        if profiler is not None:
            profile_snapshot = profiler._snapshot(
                instructions_executed=executed,
                dispatches_executed=dispatches,
                superinstructions_executed=superinstructions,
                heap_statistics=heap_statistics,
            )
        return ExecutionResult(
            output=tuple(output),
            globals=globals_,
            instructions_executed=executed,
            final_stack=tuple(stack),
            heap_statistics=heap_statistics,
            dispatches_executed=dispatches,
            superinstructions_executed=superinstructions,
            runtime_profile=profile_snapshot,
        )
