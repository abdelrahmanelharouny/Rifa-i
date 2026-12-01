# Runtime Observability & Diagnostics

## CLI profiling

Profile source files or existing bytecode with the reference VM:

```bash
rifai profile program.rif -o profile.json
rifai profile program.rbc -o bytecode-profile.json
rifai profile program.rif --max-trace-events 50000 -o profile.json
rifai profile program.rif --max-trace-events 0 -o aggregate-only.json
rifai profile program.rif --format chrome-trace -o execution.trace.json
```

The default JSON report has a stable `schema_version: 1` envelope with:

- `status`, `program_output`, and a structured `diagnostic` on runtime failure.
- Execution duration, logical instruction/dispatch counts, and superinstruction counts.
- Per-opcode, per-function instruction, per-function call, and per-function/source-line counters.
- Maximum operand stack and call stack depths, captured output characters, and managed-heap statistics.
- A bounded `trace_events` array with relative nanosecond timestamps, opcode, function, instruction index, source coordinates, stack depth, and call depth.
- `trace_event_count` and `dropped_trace_events` so truncated traces are explicit.

The default trace budget is 10,000 events and the hard maximum is 1,000,000. Set the budget to zero to keep aggregate counters without storing individual events. The budget affects only trace storage; aggregate counters continue to count every executed instruction.

## Chrome Trace / Perfetto

`--format chrome-trace` writes a Chrome Trace Event document. Instruction events use instant events (`ph: "i"`) and microsecond timestamps relative to the start of the VM execution. Aggregate profile information and program output are kept in the document's `metadata` field. Open the exported JSON in [Perfetto](https://ui.perfetto.dev/) or a compatible Chrome Trace viewer.

## Python API

```python
from rifai import Compiler, RuntimeProfiler, VirtualMachine

compiled = Compiler().compile(source, source_name="program.rif")
if not compiled.is_success or compiled.module is None:
    raise ValueError(compiled.diagnostics)

profiler = RuntimeProfiler(max_trace_events=20_000)
result = VirtualMachine().execute(compiled.module, profiler=profiler)
profile = result.runtime_profile
assert profile is not None

report = profile.to_dict()
trace_document = profile.to_chrome_trace_dict()
```

The profiler instance is single-use. A completed execution returns the immutable profile in `ExecutionResult.runtime_profile`. When a VM instruction raises `VMRuntimeError`, the exception carries the captured `stack_frames`, a formatted `format_stack_trace()`, and a partial `runtime_profile` with counters up to the failing instruction.

## Interpreting results

- `instructions_executed` counts logical bytecode instructions; `dispatches_executed` counts VM dispatches.
- A profiled execution disables private superinstructions so opcode attribution and source-line counts refer to canonical bytecode instructions. The report therefore records zero superinstructions for that run.
- `elapsed_ns` includes profiler and trace-capture overhead. Use unprofiled runs and the dedicated benchmark tooling for performance comparisons; the profile is for attribution and diagnosis, not a zero-overhead benchmark.
- Heap values are the VM's managed-heap tracking statistics, not process RSS or total Python memory usage.
- Instruction traces are bounded and may be truncated. Aggregate counters remain complete, and the number of discarded trace events is reported.

## Compatibility

The observability API is opt-in and tooling-only. It does not change Rifa'i source syntax, type checking, execution semantics, serialized bytecode v8, the Native C11 ABI, package protocol, or runtime dependencies.
