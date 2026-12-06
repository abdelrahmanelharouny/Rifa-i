"""Runtime execution components for the Rifa'i VM."""

from rifai.vm.heap import ManagedHeap
from rifai.vm.observability import RuntimeProfiler
from rifai.vm.machine import (
    DebugFrameSnapshot,
    DebugLocalSnapshot,
    InstructionSnapshot,
    VirtualMachine,
)
from rifai.vm.debugger import DebuggerResult, InteractiveDebugger
from rifai.vm.tasks import (
    AwaitTask, TaskCancelled, TaskDeadlockError, TaskFailure, TaskGroupError,
    TaskHandle, TaskLimitError, TaskScheduler, TaskSchedulerError,
    TaskSchedulerSnapshot, TaskScope, TaskState, YieldNow,
)
from rifai.vm.runtime import (
    ArrayValue,
    ClosureValue,
    StructValue,
    EnumValue,
    BytecodeValidationError,
    ExecutionResult,
    HeapStatistics,
    RuntimeProfile,
    RuntimeStackFrame,
    RuntimeTraceEvent,
    VMRuntimeError,
    format_value,
)

__all__ = [
    "AwaitTask",
    "TaskCancelled",
    "TaskDeadlockError",
    "TaskFailure",
    "TaskGroupError",
    "TaskHandle",
    "TaskLimitError",
    "TaskScheduler",
    "TaskSchedulerError",
    "TaskSchedulerSnapshot",
    "TaskScope",
    "TaskState",
    "YieldNow",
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
    "RuntimeProfile",
    "RuntimeProfiler",
    "RuntimeStackFrame",
    "RuntimeTraceEvent",
    "ManagedHeap",
    "VMRuntimeError",
    "VirtualMachine",
    "format_value",
]
