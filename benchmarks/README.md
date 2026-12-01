# Rifa'i Performance Engineering

Run the standard-library benchmark suite from the repository root:

~~~bash
python benchmarks/benchmark_pipeline.py
python benchmarks/benchmark_pipeline.py --iterations 20000 --repeat 7 --warmup 3
python benchmarks/benchmark_pipeline.py --iterations 5000 --repeat 9 --json benchmark-results.json
~~~

The suite validates output parity before timing and covers four workloads:

| Workload | Primary cost represented |
|---|---|
| scalar-loop | Arithmetic, branches, locals, and operand-stack operations |
| function-calls | Call-frame setup, argument transfer, and returns |
| array-growth | Compound allocation, append/pop, and managed-heap tracking |
| struct-field | Nominal allocation, field reads, and field writes |

For both optimized and unoptimized compilation, it reports median, best, mean,
and maximum compilation time; execution time; bytecode instruction count; VM
instruction throughput; and managed-object allocation count. The array workload
also compares collection enabled and disabled, while verifying that both modes
produce identical output and allocation accounting.

Use the JSON output to retain results together with its environment metadata
(Python version and implementation, platform, processor, workload size, warmup,
and repeat count). Compare runs on the same machine, Python build, and workload.
The measurements are deliberately informational: CI checks correctness and
benchmark execution, but does not enforce timing thresholds because noisy
shared runners cannot provide reliable microbenchmark guarantees.

## Phase 22 VM optimization

The VM now checks the pushed value's runtime category before calling the
managed heap tracker. Primitive scalars (int, float, bool, and string)
never enter that tracker, so their normal stack-push path avoids the previous
method call and temporary runtime-root generator. Compound ArrayValue and
StructValue allocations continue through the existing tracker, preserving
allocation counts, reachability roots, collection thresholds, and output.


The same run includes a scalar-push microbenchmark that compares the former
unconditional ManagedHeap.track call plus temporary roots generator against
the guarded compound-only path. Its relative timing isolates that small code
path; it is reported separately and is not presented as a whole-program speedup.

This is a hot-path overhead reduction, not a new allocator or a claim that
Python's physical garbage collector has been replaced. The bytecode format and
the language's observable semantics remain unchanged.


## Phase 23 runtime dispatch

The VM prepares a private execution stream for each code chunk. Eligible integer-local update and integer-comparison/conditional-branch sequences,
including the explicit temporary slots emitted by materialized IR lowering, are
represented as runtime-only superinstructions. Branch targets are remapped
only in that private stream; source `.rbc` modules, opcode definitions, and
bytecode v7 serialization are unchanged.

Use `VirtualMachine(enable_superinstructions=False)` to run the canonical
instruction-by-instruction dispatch path for parity checks and benchmarks.
The benchmark suite records both modes, including logical instruction counts,
actual dispatch counts, fused-operation counts, and relative wall-clock timing.
Timing remains informational and should be compared on the same machine and
Python build. Debugger observation automatically uses the original stream so
each callback still corresponds to one original bytecode instruction.


## Native target comparison

Run `python benchmarks/benchmark_native.py --iterations 100000 --repeat 5`
to compare the reference Python VM with a standalone C11 native executable.
The native timing includes process startup and output capture; it is intended
for repeatable same-machine comparisons, not a universal speed claim. The
benchmark validates exact output parity before recording timings and enforces
no machine-dependent threshold.

## Phase 46 analysis and comparisons

Both benchmark runners preserve raw timing samples and report median, median absolute deviation (MAD), population standard deviation, and coefficient of variation. This makes run-to-run spread visible alongside the median; it does not turn a small sample into a formal statistical guarantee.

Save a pipeline baseline and compare a later run on the same machine and workload:

~~~bash
python benchmarks/benchmark_pipeline.py --iterations 5000 --repeat 7 --warmup 3 --json baseline.json
python benchmarks/benchmark_pipeline.py --iterations 5000 --repeat 7 --warmup 3 --baseline baseline.json --json candidate.json
rifai compare-benchmarks baseline.json candidate.json
~~~

The comparator checks the Python version and implementation, platform, processor identifier, and iteration count. A mismatch disables the percentage comparison instead of presenting cross-machine timing as a speedup. When both runs have at least three samples and MAD is available, changes are also compared with a descriptive variability band. This is a guard against over-reading noisy medians, not a confidence interval or statistical significance test. Older reports without MAD remain readable but are marked direction-only.

Analyze a runtime profile using rifai analyze-profile profile.json. The advisor ranks frequently executed functions, source locations, and opcodes, then identifies scalar/control-flow, function-call, array/heap, and struct-field areas worth investigating. It reports instruction frequency rather than pretending to infer per-line wall-clock time. Use the existing workload suite to validate any candidate optimization after checking exact output parity.
