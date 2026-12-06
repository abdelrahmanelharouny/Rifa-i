"""Runtime values, result models, and VM exception types for Rifa'i."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Mapping

from rifai.errors.diagnostics import Diagnostic, DiagnosticPhase


@dataclass(frozen=True, slots=True, eq=False)
class ActorRef:
    """Opaque VM capability identifying one actor in its owning ActorSystem."""

    _system_token: object = field(repr=False)
    actor_id: int
    name: str
    actor_type: str | None = None

    def __repr__(self) -> str:
        return f"<actor {self.name}#{self.actor_id}>"


@dataclass(slots=True)
class ArrayValue:
    """Mutable homogeneous array allocated by the Rifa'i VM."""

    element_type: str
    items: list[RuntimeValue]


@dataclass(slots=True)
class StructValue:
    """Mutable nominal record with a runtime-checked field schema."""

    type_name: str
    field_types: dict[str, str]
    fields: dict[str, RuntimeValue]


@dataclass(frozen=True, slots=True)
class EnumValue:
    """Immutable enum variant with an ordered, typed payload."""

    type_name: str
    variant: str
    payloads: tuple[RuntimeValue, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "payloads", tuple(self.payloads))


@dataclass(frozen=True, slots=True)
class ClosureValue:
    """Immutable callable with a target function and value-snapshot captures."""

    function_name: str
    signature: str
    captures: tuple[RuntimeValue, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "captures", tuple(self.captures))


class TaskStatus(str, Enum):
    """Lifecycle states for a lexically owned VM task."""

    CREATED = "created"
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(slots=True, eq=False)
class TaskHandle:
    """Opaque, non-serializable task handle owned by one lexical scope."""

    task_id: int
    function_name: str
    arguments: tuple[object, ...]
    result_type: str
    effects: tuple[str, ...]
    owner_scope_id: int
    state: TaskStatus = TaskStatus.QUEUED
    result: object | None = None
    error: BaseException | None = None
    awaited: bool = False

    def __repr__(self) -> str:
        return f"<task {self.task_id} {self.state.value}>"


RuntimeValue = int | float | bool | str | ArrayValue | StructValue | EnumValue | ClosureValue | TaskHandle | ActorRef


@dataclass(frozen=True, slots=True)
class HeapStatistics:
    """Immutable memory-manager counters for one VM execution."""

    allocations: int = 0
    collections: int = 0
    reclaimed_objects: int = 0
    live_objects: int = 0
    peak_tracked_objects: int = 0


@dataclass(frozen=True, slots=True)
class RuntimeTraceEvent:
    """One bounded instruction event on the VM execution timeline."""

    timestamp_ns: int
    function_name: str
    instruction_index: int
    opcode: str
    line: int | None
    column: int | None
    operand_stack_depth: int
    call_depth: int


@dataclass(frozen=True, slots=True)
class RuntimeStackFrame:
    """Source-aware call-site information captured when the VM faults."""

    function_name: str
    source_name: str
    instruction_index: int
    line: int | None = None
    column: int | None = None

    def format(self) -> str:
        location = self.source_name
        if self.line is not None:
            location += f":{self.line}"
            if self.column is not None:
                location += f":{self.column}"
        return f"  at {self.function_name} ({location}, instruction #{self.instruction_index})"


@dataclass(frozen=True, slots=True)
class RuntimeProfile:
    """Versioned, immutable aggregate and bounded trace for one VM execution."""

    source_name: str
    elapsed_ns: int
    instructions_executed: int
    dispatches_executed: int
    superinstructions_executed: int
    max_operand_stack_depth: int
    max_call_depth: int
    output_characters: int
    opcode_counts: Mapping[str, int]
    function_instruction_counts: Mapping[str, int]
    function_call_counts: Mapping[str, int]
    source_line_counts: Mapping[str, int]
    heap_statistics: HeapStatistics | None
    trace_events: tuple[RuntimeTraceEvent, ...] = ()
    dropped_trace_events: int = 0
    schema_version: int = 1

    def __post_init__(self) -> None:
        object.__setattr__(self, "opcode_counts", MappingProxyType(dict(self.opcode_counts)))
        object.__setattr__(
            self, "function_instruction_counts",
            MappingProxyType(dict(self.function_instruction_counts)),
        )
        object.__setattr__(
            self, "function_call_counts",
            MappingProxyType(dict(self.function_call_counts)),
        )
        object.__setattr__(
            self, "source_line_counts",
            MappingProxyType(dict(self.source_line_counts)),
        )
        object.__setattr__(self, "trace_events", tuple(self.trace_events))

    def to_dict(self, *, include_trace: bool = True) -> dict[str, object]:
        """Return a JSON-compatible, versioned profile document."""
        heap = None
        if self.heap_statistics is not None:
            heap = {
                "allocations": self.heap_statistics.allocations,
                "collections": self.heap_statistics.collections,
                "reclaimed_objects": self.heap_statistics.reclaimed_objects,
                "live_objects": self.heap_statistics.live_objects,
                "peak_tracked_objects": self.heap_statistics.peak_tracked_objects,
            }
        result: dict[str, object] = {
            "schema_version": self.schema_version,
            "source_name": self.source_name,
            "elapsed_ns": self.elapsed_ns,
            "instructions_executed": self.instructions_executed,
            "dispatches_executed": self.dispatches_executed,
            "superinstructions_executed": self.superinstructions_executed,
            "max_operand_stack_depth": self.max_operand_stack_depth,
            "max_call_depth": self.max_call_depth,
            "output_characters": self.output_characters,
            "opcode_counts": dict(self.opcode_counts),
            "function_instruction_counts": dict(self.function_instruction_counts),
            "function_call_counts": dict(self.function_call_counts),
            "source_line_counts": dict(self.source_line_counts),
            "heap_statistics": heap,
            "trace_event_count": len(self.trace_events),
            "dropped_trace_events": self.dropped_trace_events,
        }
        if include_trace:
            result["trace_events"] = [
                {
                    "timestamp_ns": event.timestamp_ns,
                    "function_name": event.function_name,
                    "instruction_index": event.instruction_index,
                    "opcode": event.opcode,
                    "line": event.line,
                    "column": event.column,
                    "operand_stack_depth": event.operand_stack_depth,
                    "call_depth": event.call_depth,
                }
                for event in self.trace_events
            ]
        return result

    def to_chrome_trace_dict(self) -> dict[str, object]:
        """Return a Chrome Trace Event document suitable for Perfetto import."""
        events = []
        for event in self.trace_events:
            args: dict[str, object] = {
                "function": event.function_name,
                "instruction_index": event.instruction_index,
                "operand_stack_depth": event.operand_stack_depth,
                "call_depth": event.call_depth,
            }
            if event.line is not None:
                args["line"] = event.line
            if event.column is not None:
                args["column"] = event.column
            events.append(
                {
                    "name": event.opcode,
                    "cat": "rifai.vm",
                    "ph": "i",
                    "s": "t",
                    "ts": event.timestamp_ns / 1_000,
                    "pid": 1,
                    "tid": 1,
                    "args": args,
                }
            )
        return {
            "traceEvents": events,
            "displayTimeUnit": "ns",
            "metadata": self.to_dict(include_trace=False),
        }


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    """Captured output and final observable state from one VM execution."""

    output: tuple[str, ...]
    globals: Mapping[str, RuntimeValue]
    instructions_executed: int
    final_stack: tuple[RuntimeValue, ...]
    heap_statistics: HeapStatistics | None = None
    dispatches_executed: int = 0
    superinstructions_executed: int = 0
    runtime_profile: RuntimeProfile | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "output", tuple(self.output))
        object.__setattr__(self, "globals", MappingProxyType(dict(self.globals)))
        object.__setattr__(self, "final_stack", tuple(self.final_stack))


class VMRuntimeError(RuntimeError):
    """Runtime failure enriched with a source-aware VM diagnostic."""

    def __init__(
        self,
        message: str,
        line: int = 1,
        column: int = 1,
        *,
        stack_frames: tuple[RuntimeStackFrame, ...] = (),
        runtime_profile: RuntimeProfile | None = None,
    ) -> None:
        super().__init__(message)
        self.stack_frames = tuple(stack_frames)
        self.runtime_profile = runtime_profile
        self.diagnostic = Diagnostic(
            phase=DiagnosticPhase.VM,
            message=message,
            line=line,
            column=column,
        )

    def format_stack_trace(self) -> str:
        """Render captured source-aware VM frames, or return an empty string."""
        if not self.stack_frames:
            return ""
        return "\n".join(
            ["Runtime stack trace (most recent call last):"]
            + [frame.format() for frame in self.stack_frames]
        )

class BytecodeValidationError(RuntimeError):
    """Raised when the VM is asked to execute invalid bytecode."""

    def __init__(self, diagnostics: tuple[Diagnostic, ...]) -> None:
        super().__init__("Bytecode validation failed.")
        self.diagnostics = diagnostics


def format_value(value: RuntimeValue) -> str:
    """Format primitive values and nested VM arrays for user-facing output."""
    if type(value) is bool:
        return "true" if value else "false"
    if isinstance(value, ArrayValue):
        return "[" + ", ".join(format_value(item) for item in value.items) + "]"
    if isinstance(value, StructValue):
        fields = ", ".join(
            f"{name}: {format_value(item)}"
            for name, item in value.fields.items()
        )
        return f"{value.type_name}{{{fields}}}"
    if isinstance(value, EnumValue):
        if value.payloads:
            payload = ", ".join(format_value(item) for item in value.payloads)
            return f"{value.type_name}.{value.variant}({payload})"
        return f"{value.type_name}.{value.variant}"
    if isinstance(value, ClosureValue):
        return f"<closure {value.signature}>"
    if isinstance(value, TaskHandle):
        return repr(value)
    if isinstance(value, ActorRef):
        return repr(value)
    return str(value)
