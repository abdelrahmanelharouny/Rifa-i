# Phase 23 — Runtime Execution Architecture

## Objective

Reduce interpreter dispatch and function-call overhead without changing the
language semantics, bytecode v7 format, or the serialized `.rbc` contract.

## Runtime-only superinstructions

The VM now prepares a private instruction stream for each main/function chunk
when superinstructions are enabled and debugger observation is not active.
The initial fused patterns are:

- `LOAD_LOCAL; CONSTANT(int); ADD; STORE_LOCAL(same slot)`
- `LOAD_LOCAL; CONSTANT(int); integer comparison; JUMP_IF_FALSE`
- `LOAD_LOCAL; (LOAD_LOCAL|CONSTANT(int)); ADD; STORE_LOCAL(temp); LOAD_LOCAL(temp); STORE_LOCAL(destination)`
- `LOAD_LOCAL; (LOAD_LOCAL|CONSTANT(int)); integer comparison; STORE_LOCAL(bool-temp); LOAD_LOCAL(bool-temp); JUMP_IF_FALSE`

Each pattern is represented by one private runtime instruction, reducing four
interpreter-loop dispatches to one. The VM still reports the original logical
instruction count; it also exposes physical dispatch and fused-operation counts
through `ExecutionResult.dispatches_executed` and
`ExecutionResult.superinstructions_executed`.

The preparation pass:
- Never mutates the source `CodeChunk`, module, or serialized bytecode.
- Avoids fusion when any interior instruction is a jump target.
- Recognizes the explicit temporary-local patterns produced by materialized IR lowering, including local-to-local integer operations.
- Remaps branch targets only in the private execution stream.
- Retains original instructions and source locations for precise diagnostics.
- Uses the original stream for debugger callbacks so snapshots remain
  one-to-one with bytecode instructions.
- Deoptimizes a frame to the canonical stream when runtime values do not meet
  the integer specialization or when fewer than four/six logical steps remain
  in the instruction budget.
- Preserves explicit arithmetic result temporaries, destination slots, and
  boolean temporaries so values remain observable exactly as they are in the
  unfused bytecode.

The fused integer operations preserve intermediate stack-limit checks,
integer-size checks, source-aware faults, and logical instruction accounting.

## Call-frame and operand-stack handling

User-function calls now reuse the extracted argument list as the callee's
local-slot array. Parameter validation occurs before the caller's argument
range is removed, and remaining local slots are initialized in-place. This
removes the former second full-sized locals allocation and parameter-copy loop.

Each call frame carries its return type and prepared instruction stream. Return
validation no longer performs a second function-table lookup, and the return
stack invariant is expressed directly against the caller's saved stack
baseline.

## Benchmarking

The Phase 22 benchmark suite now measures each workload with runtime
superinstructions enabled and disabled, using the same optimized bytecode and
checking output parity before timing. It records:
- Logical VM instructions.
- Actual interpreter dispatches.
- Number of superinstructions executed.
- Median/best/mean/max timing for each mode.
- Relative runtime ratio (informational only).

The CI smoke test verifies that the scalar-loop workload executes at least one
superinstruction and that dispatch count is lower than the logical bytecode
instruction count. No machine-dependent timing threshold is enforced.

## Compatibility and verification

- Package version: 0.24.0.
- Bytecode format: v7, unchanged.
- Existing opcodes and serializer schema: unchanged.
- Debugger callbacks always observe the original instruction stream.
- Tests compare enabled/disabled output and logical instruction counts,
  branch-target safety, instruction-budget deoptimization, intermediate stack
  limits, uninitialized-local diagnostics, ordinary calls, and recursion.
- The full historical test suite remains the compatibility gate.
