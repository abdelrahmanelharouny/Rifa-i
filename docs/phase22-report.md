# Phase 22 — Compiler Performance Engineering

## Objective

Reduce avoidable overhead in the hosted compiler and VM, and replace the
single-loop timing script with repeatable, correctness-checked measurements.
No machine-dependent speedup is assumed or used as a correctness condition.

## VM hot-path optimization

Before this phase, every VM stack push called ManagedHeap.track. The heap
tracker immediately rejected primitive values, but that still incurred a
Python method call on every scalar push. The VM now performs the compound-value
check at the push site and invokes tracking only for ArrayValue and StructValue.

When collection is disabled, compound objects are still registered for the
documented allocation statistics, but no runtime-root generator is constructed
for a collection that cannot run.

The optimization preserves:
- Exact program output and runtime errors.
- Operand-stack limits and scalar validation.
- Array and struct allocation accounting.
- Reachability roots, collection threshold behavior, and heap statistics.
- Enum payload behavior and reference/aliasing semantics.
- Bytecode format v7 and all existing serialized modules.

This does not replace Python's physical memory manager or change the public
garbage-collection model.

## Benchmark suite

The benchmark runner now includes four source-level workloads:
- Scalar loop: arithmetic, local storage, branches, and operand-stack traffic.
- Function calls: argument setup, call frames, and returns.
- Array growth: typed arrays, push/pop, object allocation, and collection modes.
- Struct field access: nominal allocation and field reads/writes.

For optimized and unoptimized compilation it records:
- Compilation median, best, mean, and maximum time.
- VM execution median, best, mean, and maximum time.
- Generated main-chunk bytecode instruction count.
- Runtime VM instruction count and instructions per second.
- Managed compound-allocation count.
- Array workload timings with managed collection enabled and disabled.

Every measured variant is executed first and must match its exact expected
output. The runner supports warmups, repeated samples, environment metadata,
and optional JSON output for comparisons over time. CI has a small benchmark
smoke run but no performance threshold; timings remain informational and
should be compared on the same machine and Python build.

## Version and compatibility

- Package version: 0.23.0.
- Bytecode format: v7, unchanged.
- No language grammar, type-system, opcode, or serialized-schema changes.
- Existing optimization-on/off behavior remains available.
- The complete existing compiler, VM, debugger, and language tests remain the
  compatibility gate.

## Verification

New unit tests verify that primitive pushes never call ManagedHeap.track,
compound ArrayValue and StructValue allocations still use the tracker, and
disabling managed collection preserves output and allocation accounting.
The Phase 22 CI step runs all benchmark workloads at a small size and validates
the JSON report structure in addition to the complete pytest suite.
