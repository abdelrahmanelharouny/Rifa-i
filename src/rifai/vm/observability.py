"""Bounded runtime profiling and instruction tracing for Rifa'i."""

from __future__ import annotations

from collections import Counter
from time import perf_counter_ns

from rifai.vm.runtime import HeapStatistics, RuntimeProfile, RuntimeTraceEvent

MAX_TRACE_EVENTS = 1_000_000


class RuntimeProfiler:
    """Collect per-run VM counters and a bounded instruction timeline.

    A profiler instance belongs to exactly one execution. Aggregate counters
    continue to update after the trace-event budget is reached, so truncating
    the timeline never changes execution or summary accuracy.
    """

    def __init__(
        self, *, max_trace_events: int = 10_000, capture_trace: bool = True
    ) -> None:
        if type(max_trace_events) is not int or not 0 <= max_trace_events <= MAX_TRACE_EVENTS:
            raise ValueError(
                f"max_trace_events must be an integer between 0 and {MAX_TRACE_EVENTS}."
            )
        if type(capture_trace) is not bool:
            raise ValueError("capture_trace must be a boolean.")
        self.max_trace_events = max_trace_events
        self.capture_trace = capture_trace
        self._started_ns: int | None = None
        self._source_name = "<unknown>"
        self._opcode_counts: Counter[str] = Counter()
        self._function_instruction_counts: Counter[str] = Counter()
        self._function_call_counts: Counter[str] = Counter()
        self._source_line_counts: Counter[str] = Counter()
        self._events: list[RuntimeTraceEvent] = []
        self._dropped_trace_events = 0
        self._max_operand_stack_depth = 0
        self._max_call_depth = 0
        self._output_characters = 0
        self._profile: RuntimeProfile | None = None

    @property
    def profile(self) -> RuntimeProfile | None:
        """Return the most recent immutable profile snapshot, if available."""
        return self._profile

    def _begin(self, source_name: str) -> None:
        if self._started_ns is not None:
            raise RuntimeError("A RuntimeProfiler instance can only be used once.")
        self._source_name = source_name or "<unknown>"
        self._started_ns = perf_counter_ns()

    def record_instruction(
        self, instruction, function_name: str, instruction_index: int,
        operand_stack_depth: int, call_depth: int
    ) -> None:
        if self._started_ns is None:
            raise RuntimeError("Runtime profiling has not started.")
        opcode = instruction.opcode.value
        self._opcode_counts[opcode] += 1
        self._function_instruction_counts[function_name] += 1
        location = instruction.location
        line = location.line if location is not None else None
        column = location.column if location is not None else None
        if line is not None:
            key = f"{function_name}:{line}"
            self._source_line_counts[key] += 1
        self._max_operand_stack_depth = max(
            self._max_operand_stack_depth, operand_stack_depth
        )
        self._max_call_depth = max(self._max_call_depth, call_depth)
        if not self.capture_trace:
            return
        if len(self._events) >= self.max_trace_events:
            self._dropped_trace_events += 1
            return
        self._events.append(
            RuntimeTraceEvent(
                timestamp_ns=max(0, perf_counter_ns() - self._started_ns),
                function_name=function_name,
                instruction_index=instruction_index,
                opcode=opcode,
                line=line,
                column=column,
                operand_stack_depth=operand_stack_depth,
                call_depth=call_depth,
            )
        )

    def record_call(self, function_name: str) -> None:
        self._function_call_counts[function_name] += 1

    def record_output(self, character_count: int) -> None:
        if type(character_count) is not int or character_count < 0:
            raise ValueError("character_count must be a non-negative integer.")
        self._output_characters += character_count

    def observe_stack_depth(self, depth: int) -> None:
        self._max_operand_stack_depth = max(self._max_operand_stack_depth, depth)

    def observe_call_depth(self, depth: int) -> None:
        self._max_call_depth = max(self._max_call_depth, depth)

    def _snapshot(
        self, *, instructions_executed: int, dispatches_executed: int,
        superinstructions_executed: int, heap_statistics: HeapStatistics | None
    ) -> RuntimeProfile:
        if self._started_ns is None:
            raise RuntimeError("Runtime profiling has not started.")
        self._profile = RuntimeProfile(
            source_name=self._source_name,
            elapsed_ns=max(0, perf_counter_ns() - self._started_ns),
            instructions_executed=instructions_executed,
            dispatches_executed=dispatches_executed,
            superinstructions_executed=superinstructions_executed,
            max_operand_stack_depth=self._max_operand_stack_depth,
            max_call_depth=self._max_call_depth,
            output_characters=self._output_characters,
            opcode_counts=dict(sorted(self._opcode_counts.items())),
            function_instruction_counts=dict(sorted(self._function_instruction_counts.items())),
            function_call_counts=dict(sorted(self._function_call_counts.items())),
            source_line_counts=dict(sorted(self._source_line_counts.items())),
            heap_statistics=heap_statistics,
            trace_events=tuple(self._events),
            dropped_trace_events=self._dropped_trace_events,
        )
        return self._profile
