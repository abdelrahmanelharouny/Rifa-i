# Phase 45 — Runtime Observability & Diagnostics

## Objective

Provide opt-in runtime visibility without changing the frozen Rifa'i language
contract: aggregate VM profiles, bounded execution timelines, and useful
source-aware call stacks when runtime instructions fail.

## Delivered

- Added the public `RuntimeProfiler` API and immutable `RuntimeProfile`,
  `RuntimeTraceEvent`, and `RuntimeStackFrame` models.
- Added per-run duration, logical instruction/dispatch/superinstruction totals,
  opcode counts, per-function instruction and call counts, per-function/source
  line counts, peak operand/call-stack depths, output characters, and managed
  heap statistics.
- Added a bounded instruction timeline. The default retains 10,000 events and
  the hard maximum is 1,000,000; aggregate counters remain complete after the
  trace budget is reached. A zero budget disables event storage.
- Added JSON schema version 1 and Chrome Trace Event export for Perfetto.
- Added source-aware runtime call-stack frames to VM runtime failures. Failed
  profiled executions retain partial counters, trace events, and diagnostics.
- Added `rifai profile` for source and bytecode programs, with JSON and
  Chrome Trace output.
- Integrated the new regression suite into the Python test matrix and Windows
  native-runtime job, and added a built-wheel CLI smoke test.

## Compatibility and scope

- Python package version: **0.46.0**.
- Bytecode remains **v8**. No source syntax, static type rule, language
  evaluation semantic, standard-library API, native ABI, package protocol, or
  mandatory runtime dependency changed.
- Profiling is opt-in. The normal VM path does not allocate trace events or
  update profiler counters.
- Profiling disables VM superinstructions in the profiled run to preserve
  canonical per-opcode attribution. Profiled elapsed time includes
  instrumentation overhead and is not an uninstrumented performance benchmark.
- Heap statistics describe Rifa'i's managed-heap tracker, not process RSS.
- Trace storage is capped, while aggregate counters continue to count every
  executed instruction.

## Validation

All required jobs passed on the final implementation in
[GitHub Actions run 623](https://github.com/abdelrahmanelharouny/Rifa-i/actions/runs/46757992519),
head commit `b84657b0f74329ce34bc94a4f82c681aae9d6157`:

- **CPython 3.11:** 634 tests passed.
- **CPython 3.12:** 634 tests passed.
- **CPython 3.13:** 634 tests passed.
- **CPython 3.14:** 634 tests passed.
- **Windows native runtime:** 91 tests passed.
- **VS Code extension:** VSIX packaging completed successfully.
- **Python distributions:** built `rifai-0.46.0` wheel and source distribution; both passed Twine distribution checks.
- **Isolated wheel smoke test:** installed `rifai-0.46.0` outside the source tree; `rifai --version`, `rifai-twinspec --help`, and `rifai profile --help` succeeded. The installed `rifai profile` command generated a JSON report from a sample program, and the smoke test validated its successful status and non-zero instruction count. The same sample program printed `42`.

These results are from GitHub Actions. No claim is made that tests were
executed on the developer's local machine.

## Completion criteria

- [x] Public opt-in profiler with immutable, versioned output.
- [x] Per-opcode, per-function, source-line, stack, output, and heap counters.
- [x] Bounded instruction timeline with dropped-event accounting.
- [x] Chrome Trace Event export and documented Perfetto workflow.
- [x] Source-aware runtime call stacks.
- [x] Partial profiles preserved for instruction-level runtime failures.
- [x] CLI profiling for source and bytecode programs.
- [x] Feature freeze, bytecode v8, and native ABI preserved.
- [x] Final required CI jobs pass and are recorded.
