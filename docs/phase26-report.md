# Phase 26 — Native Memory and Runtime Limits

## Delivered

- Replaced process-lifetime-only allocation retention with a tracing
  mark-and-sweep collector for native heap objects and their owned buffers.
- Added liveness-aware GC roots at IR safe points. Generated code keeps only
  live SSA values and locals rooted; globals and all active call frames remain
  roots. Arrays, structs, enums, BigInt limbs, strings, and reference cycles
  are traced.
- Added configurable defaults matching the VM's resource settings where
  those limits have a meaningful native equivalent:
  instruction/IR-step, native frame-slot, call-depth, string length, output,
  BigInt bit length, array item count, file bytes, live allocation bytes, and
  GC threshold.
- Added explicit --no-gc for diagnostics/benchmark comparisons; live
  allocation limits remain enabled when collection is disabled.
- Improved float rendering with shortest round-tripping decimal output and
  Python-compatible fixed/scientific notation thresholds.
- Replaced the POSIX-only file branch with POSIX and Win32 implementations,
  preserving opt-in root-confined file access and atomic writes.
- Preserved bytecode v7, VM execution, and the default compile/run workflows.

## Runtime defaults

| Setting | Default |
|---|---:|
| max_steps | 1,000,000 IR operations and terminators |
| max_stack_depth | 100,000 reserved native C-frame slots across active calls |
| max_call_depth | 1,024 frames including main |
| max_string_length | 16 Mi Unicode code points |
| max_output_chars | 16 Mi Unicode code points |
| max_integer_bits | 1,000,000 |
| max_array_items | 1,000,000 |
| max_file_bytes | 1 MiB |
| max_alloc_bytes | 256 MiB live tracked memory |
| gc_threshold | 512 tracked allocations |

The Native max_stack_depth counts reserved C-frame local/SSA/edge/root slots, not the operand-stack entries used by the VM. max_steps counts IR
operations and terminators. GC roots are narrower than the reserved frame
slots: liveness maps activate only values needed at each safe point. These
semantics are explicit because the native target has a different execution
representation from the bytecode VM.

## Validation added

- Native/VM float-rendering parity for representative fixed/scientific
  notation boundaries, negative zero, and common arithmetic results.
- GC reclamation of unreachable arrays in loops and in straight-line code.
- GC reclamation of unreachable cyclic struct/array reference graphs.
- Explicit behavior when GC is disabled and the live-allocation cap is hit.
- Runtime enforcement tests for string length, BigInt bits, array size,
  printed output, IR steps, frame-slot budget, call depth, and file size.
- Runtime-limit constructor validation rejects booleans and non-positive
  values.

## Remaining platform validation

The POSIX and Win32 file I/O paths are exercised by separate Linux and Windows
CI jobs. The Windows job verifies compilation and execution of the native
runtime tests, including file access, root confinement, file-size limits, and
VM parity. Float formatting is shortest-roundtrip for the tested binary64
values; platform math-library functions such as sqrt can still differ in the
final unit in the last place.
