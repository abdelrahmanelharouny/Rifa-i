# Performance Analysis & Optimization Intelligence

Phase 46 turns Rifa'i runtime profiles and benchmark measurements into
repeatable, evidence-labeled optimization leads. It does not rewrite source
code, change compiler semantics, or predict speedups.

## 1. Profile a representative workload

Generate a profile using the Phase 45 VM profiler:

~~~bash
rifai profile examples/hello.rif -o hello.profile.json
~~~

Profiling records execution frequency and runtime counters. It includes
instrumentation overhead and disables private VM superinstructions so that
opcode counts refer to canonical bytecode instructions.

## 2. Analyze the profile

~~~bash
rifai analyze-profile hello.profile.json
rifai analyze-profile hello.profile.json --top 20 --min-share 0.05
rifai analyze-profile hello.profile.json --format json -o hello.advice.json
~~~

The analyzer reports:

- The hottest functions by dynamic instruction count.
- The most frequently executed source locations, when debug locations exist.
- The most common opcodes and their share of executed instructions.
- Pressure groups for scalar/control-flow instructions, function dispatch,
  arrays/collections, and struct field access.
- Optimization leads with an evidence label (observed or heuristic), explicit
  evidence, and a suggested next experiment.

The default threshold for opcode-group recommendations is 10% of executed
instructions. The --min-share option changes that threshold. The threshold is
a screening rule only; it is not a statement that an opcode group consumes
the same percentage of runtime.

### Interpret the report carefully

Instruction counts and source-line counts represent dynamic frequency, not
per-line elapsed time. A frequently executed line can be cheap; a rarely
executed line can be expensive. The profiler has no sampling-based CPU-time
attribution. Use the profile to choose where to investigate, then run an
unprofiled, correctness-checked benchmark.

The heap figures describe the managed-heap tracker rather than total Python
memory or process RSS. Function-call counters count user-function and closure
calls recorded by the VM; they are not a count of every standard-library call.

## 3. Run repeated benchmarks

The pipeline suite compares optimized and unoptimized compilation/execution,
canonical versus superinstruction dispatch, heap collection modes, and the
scalar-push hot path:

~~~bash
python benchmarks/benchmark_pipeline.py --iterations 5000 --repeat 7 --warmup 3 --json baseline.json
python benchmarks/benchmark_native.py --iterations 100000 --repeat 7 --warmup 3 --json native-baseline.json
~~~

Every workload validates exact expected output before its measurements are
recorded. The benchmark runners save the raw timing samples and report:

- Median and best/mean/maximum time.
- Median absolute deviation (MAD).
- Population standard deviation.
- Coefficient of variation.
- Raw samples and sample count.

Use the same Python build, operating system, processor, workload size, compiler,
and execution conditions when comparing results.

## 4. Compare benchmark reports

For pipeline reports, compare directly during a new run:

~~~bash
python benchmarks/benchmark_pipeline.py --iterations 5000 --repeat 7 --warmup 3 --baseline baseline.json --json candidate.json
~~~

Or compare two existing pipeline/native reports:

~~~bash
rifai compare-benchmarks baseline.json candidate.json
rifai compare-benchmarks baseline.json candidate.json --format json -o comparison.json
~~~

The comparator requires matching Python version and implementation, platform,
processor identifier, and workload size. If any of those fields differ, it
reports the mismatch and withholds the percentage comparison.

When both sides have at least three samples and MAD data, the report includes a
descriptive variability band. The band is based on the observed MAD values and
is not a formal confidence interval, hypothesis test, or guarantee that an
optimization caused the change. Older reports without MAD remain readable but
are marked direction-only.

A positive relative_improvement_percent means the candidate median is lower
than the baseline median. Negative values mean the candidate median is higher.
Always inspect output parity and the raw sample distributions before accepting
an optimization.

## 5. Recommended optimization loop

1. Run rifai profile on a representative input.
2. Run rifai analyze-profile and choose an evidence-backed hotspot.
3. Identify the relevant existing workload (scalar loop, function calls,
   array growth, struct field, or native-vs-VM).
4. Save a repeated baseline benchmark.
5. Make one isolated implementation change on a feature branch.
6. Run the same benchmark and compare it to the baseline.
7. Keep the change only when correctness/parity tests pass and measured
   improvement is repeatable on a compatible environment.

Do not combine several unrelated optimizations in one comparison: attribution
becomes ambiguous.

## Compatibility

Phase 46 is tooling and benchmark analysis only. It does not change source
syntax, type checking, runtime semantics, standard-library behavior, serialized
bytecode v8, the Native C11 ABI, the package protocol, or mandatory runtime
dependencies. No machine-dependent timing threshold is used in CI.
