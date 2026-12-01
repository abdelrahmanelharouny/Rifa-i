"""Reproducible compiler and VM performance suite for Rifa'i.

Run:
    python benchmarks/benchmark_pipeline.py
    python benchmarks/benchmark_pipeline.py --iterations 20000 --repeat 7
    python benchmarks/benchmark_pipeline.py --iterations 5000 --repeat 9 --json benchmark-results.json

The suite reports compile time, optimized/unoptimized runtime, VM instruction
throughput, and the cost of managed-heap tracking. It validates result parity
before recording timings and intentionally enforces no machine-dependent
performance threshold.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import platform
import sys
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rifai.compiler import Compiler
from rifai.performance import (
    PerformanceDataError,
    compare_benchmark_documents,
    render_benchmark_comparison,
    summarize_timing_samples,
)
from rifai.vm import VirtualMachine


@dataclass(frozen=True, slots=True)
class Workload:
    name: str
    source: str
    expected_output: tuple[str, ...]


def build_workloads(iterations: int) -> tuple[Workload, ...]:
    """Create workloads for scalar loops, calls, mutable arrays, and structs."""
    return (
        Workload(
            "scalar-loop",
            (
                "let total: int = 0;\n"
                "let index: int = 0;\n"
                "while (index < " + str(iterations) + ") {\n"
                "    total = total + 10;\n"
                "    index = index + 1;\n"
                "}\n"
                "print(total);\n"
            ),
            (str(iterations * 10),),
        ),
        Workload(
            "function-calls",
            (
                "fn add(left: int, right: int) -> int { return left + right; }\n"
                "let total: int = 0;\n"
                "let index: int = 0;\n"
                "while (index < " + str(iterations) + ") {\n"
                "    total = add(total, index + 1);\n"
                "    index = index + 1;\n"
                "}\n"
                "print(total);\n"
            ),
            (str(iterations * (iterations + 1) // 2),),
        ),
        Workload(
            "array-growth",
            (
                "let values: int[] = [];\n"
                "let index: int = 0;\n"
                "while (index < " + str(iterations) + ") {\n"
                "    push(values, index);\n"
                "    index = index + 1;\n"
                "}\n"
                "print(len(values));\n"
                "print(pop(values));\n"
            ),
            (str(iterations), str(iterations - 1)),
        ),
        Workload(
            "struct-field",
            (
                "struct Counter { value: int }\n"
                "let counter: Counter = Counter(0);\n"
                "let index: int = 0;\n"
                "while (index < " + str(iterations) + ") {\n"
                "    counter.value = counter.value + 1;\n"
                "    index = index + 1;\n"
                "}\n"
                "print(counter.value);\n"
            ),
            (str(iterations),),
        ),
    )


def measure(call: Callable[[], object], repeat: int, warmup: int) -> dict[str, Any]:
    """Measure wall-clock milliseconds and return robust summary statistics."""
    for _ in range(warmup):
        call()
    samples: list[float] = []
    for _ in range(repeat):
        started = time.perf_counter_ns()
        call()
        samples.append((time.perf_counter_ns() - started) / 1_000_000)
    return summarize_timing_samples(samples)


def measure_scalar_push_heap_hook(iterations: int, repeat: int, warmup: int) -> dict[str, object]:
    """Compare the former per-scalar heap call with the new guarded path.

    This isolates the removed method-call/root-generator overhead. It is a
    microbenchmark, not a claim about whole-program end-to-end speedup.
    """
    from rifai.vm.heap import ManagedHeap
    from rifai.vm.runtime import ArrayValue, StructValue

    legacy_heap = ManagedHeap(enabled=False)
    guarded_heap = ManagedHeap(enabled=False)

    def empty_roots():
        yield from ()

    def legacy_path() -> None:
        for _ in range(iterations):
            legacy_heap.track(1, empty_roots())

    def guarded_path() -> None:
        for _ in range(iterations):
            value = 1
            if isinstance(value, (ArrayValue, StructValue)):
                guarded_heap.track(value, empty_roots())

    legacy = measure(legacy_path, repeat, warmup)
    guarded = measure(guarded_path, repeat, warmup)
    speedup = legacy["median_ms"] / guarded["median_ms"] if guarded["median_ms"] > 0 else 0.0
    return {
        "iterations": iterations,
        "legacy_track_every_scalar": legacy,
        "guarded_compound_only": guarded,
        "relative_speedup": speedup,
    }

def _run_checked(vm: VirtualMachine, module, expected: tuple[str, ...], label: str):
    result = vm.execute(module)
    if result.output != expected:
        raise SystemExit(
            label + " produced " + repr(result.output) + "; expected " + repr(expected)
        )
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iterations", type=int, default=5_000)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--json", type=Path, help="Write machine-readable benchmark results.")
    parser.add_argument("--baseline", type=Path, help="Compare medians with a prior report from the same machine and workload.")
    args = parser.parse_args(argv)
    if args.iterations < 1 or args.repeat < 1 or args.warmup < 0:
        parser.error("--iterations and --repeat must be positive; --warmup cannot be negative.")

    workloads = build_workloads(args.iterations)
    report: dict[str, object] = {
        "schema_version": 1,
        "benchmark_suite": "pipeline",
        "environment": {
            "python": platform.python_version(),
            "implementation": platform.python_implementation(),
            "platform": platform.platform(),
            "processor": platform.processor() or "unknown",
            "iterations": args.iterations,
            "repeat": args.repeat,
            "warmup": args.warmup,
        },
        "workloads": {},
        "scalar_push_hot_path": {},
    }
    workload_results: dict[str, object] = {}
    print(
        "Rifa'i Performance Suite | Python "
        + platform.python_version()
        + " | iterations="
        + str(args.iterations)
        + " | repeat="
        + str(args.repeat)
    )

    for workload in workloads:
        variants = {}
        print("\n[" + workload.name + "]")
        for optimized in (False, True):
            label = "optimized" if optimized else "unoptimized"
            compiler = Compiler(optimize=optimized)
            compile_stats = measure(
                lambda compiler=compiler, source=workload.source: compiler.compile(
                    source, source_name=workload.name + ".rif"
                ),
                args.repeat,
                args.warmup,
            )
            result = compiler.compile(workload.source, source_name=workload.name + ".rif")
            if not result.is_success or result.module is None:
                raise SystemExit(
                    "Failed to compile " + workload.name + " (" + label + "): "
                    + repr(result.diagnostics)
                )
            vm = VirtualMachine(
                max_steps=max(1_000_000, args.iterations * 100),
                gc_enabled=True,
            )
            execution = _run_checked(vm, result.module, workload.expected_output, workload.name + "/" + label)
            execution_stats = measure(
                lambda vm=vm, module=result.module: vm.execute(module),
                args.repeat,
                args.warmup,
            )
            instruction_count = execution.instructions_executed
            execution_stats["instructions"] = float(instruction_count)
            execution_stats["instructions_per_second"] = (
                instruction_count / (execution_stats["median_ms"] / 1000.0)
                if execution_stats["median_ms"] > 0 else 0.0
            )
            variants[label] = {
                "compile": compile_stats,
                "execute": execution_stats,
                "main_bytecode_instructions": len(result.module.main.instructions),
                "vm_instructions_executed": instruction_count,
                "heap_allocations": (
                    execution.heap_statistics.allocations
                    if execution.heap_statistics is not None else 0
                ),
            }
            print(
                "  "
                + label.ljust(12)
                + "compile median="
                + format(compile_stats["median_ms"], ".3f")
                + " ms | execute median="
                + format(execution_stats["median_ms"], ".3f")
                + " ms | VM="
                + format(execution_stats["instructions_per_second"], ",.0f")
                + " instructions/s"
            )

        unoptimized_ms = variants["unoptimized"]["execute"]["median_ms"]
        optimized_ms = variants["optimized"]["execute"]["median_ms"]
        speedup = unoptimized_ms / optimized_ms if optimized_ms > 0 else 0.0
        variants["optimization_speedup"] = speedup
        print("  optimization runtime ratio: " + format(speedup, ".2f") + "x")

        # Compare runtime-only superinstructions against the canonical dispatch
        # stream using the same optimized bytecode and expected output.
        dispatch_modes = {}
        dispatch_results = {}
        for enabled in (False, True):
            mode = "enabled" if enabled else "disabled"
            vm = VirtualMachine(
                max_steps=max(1_000_000, args.iterations * 100),
                gc_enabled=True,
                enable_superinstructions=enabled,
            )
            execution = _run_checked(
                vm, result.module, workload.expected_output,
                workload.name + "/superinstructions-" + mode,
            )
            stats = measure(
                lambda vm=vm, module=result.module: vm.execute(module),
                args.repeat,
                args.warmup,
            )
            dispatch_results[mode] = {
                "timing": stats,
                "dispatches_executed": execution.dispatches_executed,
                "logical_instructions": execution.instructions_executed,
                "superinstructions_executed": execution.superinstructions_executed,
            }
            dispatch_modes[mode] = stats
        disabled_ms = dispatch_modes["disabled"]["median_ms"]
        enabled_ms = dispatch_modes["enabled"]["median_ms"]
        dispatch_results["relative_speedup"] = (
            disabled_ms / enabled_ms if enabled_ms > 0 else 0.0
        )
        variants["dispatch_engine"] = dispatch_results
        print(
            "  superinstructions: "
            + str(dispatch_results["enabled"]["superinstructions_executed"])
            + " fused dispatches | runtime ratio="
            + format(dispatch_results["relative_speedup"], ".2f")
            + "x"
        )

        # Isolate the managed-heap tracking option on the allocation workload.
        if workload.name == "array-growth":
            result = Compiler(optimize=True).compile(workload.source, source_name="array-growth.rif")
            assert result.module is not None
            heap_variants = {}
            for enabled in (True, False):
                vm = VirtualMachine(
                    max_steps=max(1_000_000, args.iterations * 100),
                    gc_enabled=enabled,
                )
                _run_checked(vm, result.module, workload.expected_output, "array-growth/gc-" + str(enabled))
                stats = measure(
                    lambda vm=vm, module=result.module: vm.execute(module),
                    args.repeat,
                    args.warmup,
                )
                heap_variants["enabled" if enabled else "disabled"] = stats
                print(
                    "  heap "
                    + ("enabled " if enabled else "disabled")
                    + "median="
                    + format(stats["median_ms"], ".3f")
                    + " ms"
                )
            variants["heap_tracking"] = heap_variants

        workload_results[workload.name] = variants

    report["workloads"] = workload_results
    scalar_push_stats = measure_scalar_push_heap_hook(
        max(10_000, args.iterations * 100), args.repeat, args.warmup
    )
    report["scalar_push_hot_path"] = scalar_push_stats
    print(
        "\nScalar-push heap hook microbenchmark: legacy="
        + format(scalar_push_stats["legacy_track_every_scalar"]["median_ms"], ".3f")
        + " ms | guarded="
        + format(scalar_push_stats["guarded_compound_only"]["median_ms"], ".3f")
        + " ms | relative="
        + format(scalar_push_stats["relative_speedup"], ".2f")
        + "x"
    )
    print("This isolates dispatch overhead; it is not a whole-program speedup claim.")
    if args.baseline is not None:
        try:
            baseline_document = json.loads(args.baseline.read_text(encoding="utf-8"))
            comparison = compare_benchmark_documents(baseline_document, report)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, PerformanceDataError) as exc:
            print("Could not compare benchmark baseline: " + str(exc), file=sys.stderr)
            return 2
        report["baseline_comparison"] = comparison
        print("\\n" + render_benchmark_comparison(comparison))
    print("\nTiming is informational; compare runs on the same machine and Python build.")
    if args.json is not None:
        try:
            args.json.parent.mkdir(parents=True, exist_ok=True)
            args.json.write_text(
                json.dumps(report, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            print("Could not write benchmark JSON: " + str(exc), file=sys.stderr)
            return 1
        print("Benchmark report written to " + str(args.json))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
