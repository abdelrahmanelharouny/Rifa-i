"""Runtime execution components for the Rifa'i VM."""

from rifai.vm.heap import ManagedHeap
from rifai.vm.machine import (
    DebugFrameSnapshot,
    DebugLocalSnapshot,
    InstructionSnapshot,
    VirtualMachine,
)
from rifai.vm.debugger import DebuggerResult, InteractiveDebugger
from rifai.vm.runtime import (
    ArrayValue,
    ClosureValue,
    StructValue,
    EnumValue,
    BytecodeValidationError,
    ExecutionResult,
    HeapStatistics,
    VMRuntimeError,
    format_value,
)

__all__ = [
    "ArrayValue",
    "ClosureValue",
    "StructValue",
    "EnumValue",
    "BytecodeValidationError",
    "DebugFrameSnapshot",
    "DebugLocalSnapshot",
    "DebuggerResult",
    "InstructionSnapshot",
    "InteractiveDebugger",
    "ExecutionResult",
    "HeapStatistics",
    "ManagedHeap",
    "VMRuntimeError",
    "VirtualMachine",
    "format_value",
]
