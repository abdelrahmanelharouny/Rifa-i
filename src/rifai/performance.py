"""Performance analysis helpers for measured Rifa'i runtime and benchmark data.

The advice layer reports observed execution pressure and carefully labels
heuristic recommendations. It never predicts a speedup or rewrites programs.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from typing import Any


PROFILE_SCHEMA_VERSION = 1
ADVICE_SCHEMA_VERSION = 1
BENCHMARK_SCHEMA_VERSION = 1
MAX_ANALYSIS_TOP_N = 100
_MAX_COUNTERS = 10_000


class PerformanceDataError(ValueError):
    """Raised when a profile or benchmark document is malformed."""


def summarize_timing_samples(samples: Sequence[float]) -> dict[str, Any]:
    """Summarize timing samples with robust dispersion and retained raw samples."""
    if not isinstance(samples, Sequence) or isinstance(samples, (str, bytes)) or not samples:
        raise ValueError("At least one timing sample is required.")
    normalized: list[float] = []
    for sample in samples:
        if isinstance(sample, bool) or not isinstance(sample, (int, float)):
            raise ValueError("Timing samples must be finite non-negative numbers.")
        value = float(sample)
        if not math.isfinite(value) or value < 0:
            raise ValueError("Timing samples must be finite non-negative numbers.")
        normalized.append(value)

    median = float(statistics.median(normalized))
    mean = float(statistics.fmean(normalized))
    mad = float(statistics.median(abs(value - median) for value in normalized))
    standard_deviation = (
        float(statistics.pstdev(normalized)) if len(normalized) > 1 else 0.0
    )
    return {
        "median_ms": median,
        "best_ms": min(normalized),
        "mean_ms": mean,
        "max_ms": max(normalized),
        "mad_ms": mad,
        "standard_deviation_ms": standard_deviation,
        "coefficient_of_variation_percent": (
            standard_deviation / mean * 100.0 if mean > 0 else 0.0
        ),
        "sample_count": len(normalized),
        "samples_ms": normalized,
    }


def _non_negative_int(value: object, field: str) -> int:
    if type(value) is not int or value < 0:
        raise PerformanceDataError(f"{field} must be a non-negative integer.")
    return value


def _counter_map(value: object, field: str) -> dict[str, int]:
    if not isinstance(value, Mapping):
        raise PerformanceDataError(f"{field} must be an object of non-negative counters.")
    if len(value) > _MAX_COUNTERS:
        raise PerformanceDataError(f"{field} contains too many counter entries.")
    result: dict[str, int] = {}
    for key, count in value.items():
        if not isinstance(key, str) or not key:
            raise PerformanceDataError(f"{field} keys must be non-empty strings.")
        result[key] = _non_negative_int(count, f"{field}.{key}")
    return result


def _validated_profile(document: object) -> dict[str, Any]:
    if not isinstance(document, Mapping):
        raise PerformanceDataError("The profile document must be a JSON object.")
    profile = document.get("profile", document)
    if not isinstance(profile, Mapping):
        raise PerformanceDataError("The profile field must be a JSON object.")
    schema_version = profile.get("schema_version")
    if type(schema_version) is not int or schema_version != PROFILE_SCHEMA_VERSION:
        raise PerformanceDataError(
            f"Unsupported runtime profile schema version: {schema_version!r}."
        )

    source_name = profile.get("source_name", "<unknown>")
    if not isinstance(source_name, str):
        raise PerformanceDataError("profile.source_name must be a string.")

    validated: dict[str, Any] = {
        "schema_version": schema_version,
        "source_name": source_name,
    }
    for field in (
        "elapsed_ns",
        "instructions_executed",
        "dispatches_executed",
        "superinstructions_executed",
        "max_operand_stack_depth",
        "max_call_depth",
        "output_characters",
        "trace_event_count",
        "dropped_trace_events",
    ):
        validated[field] = _non_negative_int(profile.get(field, 0), f"profile.{field}")

    for field in (
        "opcode_counts",
        "function_instruction_counts",
        "function_call_counts",
        "source_line_counts",
    ):
        validated[field] = _counter_map(profile.get(field, {}), f"profile.{field}")

    heap = profile.get("heap_statistics")
    if heap is None:
        validated["heap_statistics"] = None
    else:
        if not isinstance(heap, Mapping):
            raise PerformanceDataError("profile.heap_statistics must be an object or null.")
        validated["heap_statistics"] = {
            key: _non_negative_int(heap.get(key, 0), f"profile.heap_statistics.{key}")
            for key in (
                "allocations",
                "collections",
                "reclaimed_objects",
                "live_objects",
                "peak_tracked_objects",
            )
        }
    return validated


def _rank_counters(
    counters: Mapping[str, int], total: int, top_n: int, *, key_name: str
) -> list[dict[str, Any]]:
    ordered = sorted(counters.items(), key=lambda item: (-item[1], item[0]))[:top_n]
    return [
        {
            key_name: key,
            "count": count,
            "share_percent": (count / total * 100.0) if total > 0 else 0.0,
        }
        for key, count in ordered
    ]


def analyze_profile_document(
    document: object, *, top_n: int = 10, min_share: float = 0.10
) -> dict[str, Any]:
    """Turn a Phase 45 profile into ranked, evidence-backed optimization advice."""
    if type(top_n) is not int or not 1 <= top_n <= MAX_ANALYSIS_TOP_N:
        raise ValueError(f"top_n must be between 1 and {MAX_ANALYSIS_TOP_N}.")
    if isinstance(min_share, bool) or not isinstance(min_share, (int, float)):
        raise ValueError("min_share must be a number between 0 and 1.")
    min_share = float(min_share)
    if not math.isfinite(min_share) or not 0.0 <= min_share <= 1.0:
        raise ValueError("min_share must be a finite number between 0 and 1.")

    profile = _validated_profile(document)
    instructions = profile["instructions_executed"]
    opcodes = profile["opcode_counts"]
    functions = profile["function_instruction_counts"]
    calls = profile["function_call_counts"]
    source_lines = profile["source_line_counts"]

    top_functions = _rank_counters(
        functions, instructions, top_n, key_name="function"
    )
    for item in top_functions:
        item["user_function_calls"] = calls.get(item["function"], 0)

    top_lines = _rank_counters(
        source_lines, instructions, top_n, key_name="location"
    )
    top_opcodes = _rank_counters(
        opcodes, instructions, top_n, key_name="opcode"
    )

    opcode_groups = {
        "scalar_and_control_flow": {
            "LOAD_LOCAL", "STORE_LOCAL", "ADD", "SUBTRACT", "MULTIPLY",
            "DIVIDE", "MODULO", "NEGATE", "EQUAL", "NOT_EQUAL", "LESS",
            "LESS_EQUAL", "GREATER", "GREATER_EQUAL", "JUMP", "JUMP_IF_FALSE",
        },
        "function_dispatch": {"CALL", "CALL_INDIRECT", "MAKE_CLOSURE"},
        "arrays_and_collections": {
            "ARRAY_NEW_INT", "ARRAY_NEW_FLOAT", "ARRAY_NEW_BOOL",
            "ARRAY_NEW_STRING", "ARRAY_NEW_TYPED", "ARRAY_GET", "ARRAY_SET",
            "ARRAY_PUSH", "ARRAY_POP", "LENGTH",
        },
        "struct_field_access": {"STRUCT_NEW", "FIELD_GET", "FIELD_SET"},
    }
    groups: dict[str, dict[str, Any]] = {}
    for name, members in opcode_groups.items():
        count = sum(opcodes.get(opcode, 0) for opcode in members)
        groups[name] = {
            "instruction_count": count,
            "share_percent": (count / instructions * 100.0) if instructions else 0.0,
        }

    heap = profile["heap_statistics"]
    user_calls = sum(calls.values())
    insights: list[dict[str, Any]] = []
    if top_lines:
        insights.append({
            "id": "repeated-source-locations",
            "priority": "high",
            "confidence": "observed",
            "title": "Frequently executed source locations",
            "evidence": top_lines[: min(5, len(top_lines))],
            "recommendation": (
                "Inspect these locations first, especially when they belong to loop bodies. "
                "The counts measure execution frequency, not elapsed time; confirm the cost "
                "with an unprofiled benchmark before changing code."
            ),
        })

    if groups["scalar_and_control_flow"]["share_percent"] >= min_share * 100.0:
        insights.append({
            "id": "scalar-dispatch-pressure",
            "priority": "medium",
            "confidence": "heuristic",
            "title": "Scalar operations and control flow dominate instruction volume",
            "evidence": groups["scalar_and_control_flow"],
            "recommendation": (
                "Review hot loops for repeated local loads/stores, arithmetic, and branches. "
                "Compare optimized and unoptimized variants and the existing canonical versus "
                "superinstruction benchmark before proposing a VM fast path."
            ),
        })

    if groups["function_dispatch"]["share_percent"] >= min_share * 100.0 or user_calls > 0:
        insights.append({
            "id": "function-dispatch-pressure",
            "priority": "medium",
            "confidence": "observed" if user_calls else "heuristic",
            "title": "Function dispatch is present in the execution profile",
            "evidence": {
                **groups["function_dispatch"],
                "user_function_calls": user_calls,
                "function_call_counts": dict(sorted(calls.items())),
            },
            "recommendation": (
                "Prioritize frequently called helpers that appear in hot source locations. "
                "Check whether repeated calls perform useful work and benchmark before "
                "considering call-frame or lowering changes."
            ),
        })

    if groups["arrays_and_collections"]["share_percent"] >= min_share * 100.0 or (
        heap is not None and heap["allocations"] > 0
    ):
        insights.append({
            "id": "collection-and-allocation-pressure",
            "priority": "medium",
            "confidence": "observed",
            "title": "Array operations or managed allocations are present",
            "evidence": {
                **groups["arrays_and_collections"],
                "heap_statistics": heap,
            },
            "recommendation": (
                "Inspect repeated array growth, copying, and element access in hot loops. "
                "Use the array-growth benchmark with collection enabled and disabled; "
                "heap counters describe the managed tracker, not process RSS."
            ),
        })

    if groups["struct_field_access"]["share_percent"] >= min_share * 100.0:
        insights.append({
            "id": "struct-field-pressure",
            "priority": "low",
            "confidence": "heuristic",
            "title": "Struct construction and field access contribute to instruction volume",
            "evidence": groups["struct_field_access"],
            "recommendation": (
                "Inspect repeated field access and construction in the hottest functions. "
                "Use the struct-field benchmark to test any proposed representation or access-path change."
            ),
        })

    if not insights:
        insights.append({
            "id": "no-dominant-pressure-signal",
            "priority": "low",
            "confidence": "observed",
            "title": "No configured optimization-pressure category dominates",
            "evidence": {
                "minimum_instruction_share_percent": min_share * 100.0,
                "instructions_executed": instructions,
            },
            "recommendation": (
                "Keep the current implementation until a larger representative workload or "
                "an unprofiled benchmark reveals a repeatable bottleneck."
            ),
        })

    return {
        "schema_version": ADVICE_SCHEMA_VERSION,
        "analyzer": "rifai-performance-advisor",
        "source_name": profile["source_name"],
        "summary": {
            "elapsed_ms": profile["elapsed_ns"] / 1_000_000.0,
            "instructions_executed": instructions,
            "dispatches_executed": profile["dispatches_executed"],
            "superinstructions_executed": profile["superinstructions_executed"],
            "max_operand_stack_depth": profile["max_operand_stack_depth"],
            "max_call_depth": profile["max_call_depth"],
            "output_characters": profile["output_characters"],
            "user_function_calls": user_calls,
            "heap_statistics": heap,
            "trace_event_count": profile["trace_event_count"],
            "dropped_trace_events": profile["dropped_trace_events"],
        },
        "configuration": {
            "top_n": top_n,
            "minimum_opcode_group_share_percent": min_share * 100.0,
        },
        "top_functions": top_functions,
        "top_source_locations": top_lines,
        "top_opcodes": top_opcodes,
        "opcode_groups": groups,
        "insights": insights,
        "limitations": [
            "Instruction and source-line counters show execution frequency, not time attribution.",
            "Profiling overhead is included in elapsed time; use unprofiled benchmark runs for timing comparisons.",
            "Heap statistics describe the Rifa'i managed-heap tracker, not process RSS.",
            "Recommendations are diagnostic leads, not predicted speedups or automatic code transformations.",
        ],
    }


def render_profile_advice(report: Mapping[str, Any]) -> str:
    """Render a compact human-readable summary of a profile-advice document."""
    summary = report["summary"]
    lines = [
        f"Rifa'i Performance Analysis — {report['source_name']}",
        (
            f"  {summary['instructions_executed']:,} instructions | "
            f"{summary['elapsed_ms']:.3f} ms profiled | "
            f"max call depth {summary['max_call_depth']}"
        ),
        "",
        "Top source locations (execution frequency, not time):",
    ]
    functions = report["top_functions"]
    lines.extend(["", "Top functions:"])
    if functions:
        for item in functions:
            lines.append(
                f"  {item['function']}: {item['count']:,} "
                f"({item['share_percent']:.1f}% of instructions; "
                f"{item['user_function_calls']:,} user calls)"
            )
    else:
        lines.append("  No function counters were recorded.")
    locations = report["top_source_locations"]
    lines.extend(["", "Top source locations (execution frequency, not time):"])
    if locations:
        for item in locations:
            lines.append(
                f"  {item['location']}: {item['count']:,} "
                f"({item['share_percent']:.1f}% of instructions)"
            )
    else:
        lines.append("  No source-line counters were recorded.")
    opcodes = report["top_opcodes"]
    lines.extend(["", "Top opcodes:"])
    if opcodes:
        for item in opcodes:
            lines.append(
                f"  {item['opcode']}: {item['count']:,} "
                f"({item['share_percent']:.1f}%)"
            )
    else:
        lines.append("  No opcode counters were recorded.")
    lines.extend(["", "Optimization leads:"])
    for item in report["insights"]:
        lines.append(f"  [{item['priority'].upper()}] {item['title']}")
        lines.append(f"    Evidence: {item['confidence']}")
        lines.append(f"    {item['recommendation']}")
    lines.extend([
        "",
        "No speedup is predicted. Confirm each change with repeated, unprofiled benchmarks.",
    ])
    return "\n".join(lines)


def _find_timing_metrics(value: object, prefix: str = "") -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    if not isinstance(value, Mapping):
        return found
    if "median_ms" in value:
        found[prefix or "<root>"] = dict(value)
        return found
    for key, child in value.items():
        if isinstance(key, str):
            path = f"{prefix}.{key}" if prefix else key
            found.update(_find_timing_metrics(child, path))
    return found


def _benchmark_environment(document: Mapping[str, Any]) -> dict[str, Any]:
    env = document.get("environment")
    if not isinstance(env, Mapping):
        raise PerformanceDataError("Benchmark document is missing its environment object.")
    required = ("python", "platform", "processor", "iterations")
    missing = [key for key in required if key not in env]
    if missing:
        raise PerformanceDataError(
            "Benchmark environment is missing: " + ", ".join(missing) + "."
        )
    for key in ("python", "platform", "processor"):
        if not isinstance(env[key], str) or not env[key]:
            raise PerformanceDataError(f"Benchmark environment {key} must be a non-empty string.")
    iterations = env["iterations"]
    if type(iterations) is not int or iterations < 1:
        raise PerformanceDataError("Benchmark environment iterations must be a positive integer.")
    # Older native benchmark files did not record the Python implementation.
    implementation = env.get("implementation", "unknown")
    if not isinstance(implementation, str) or not implementation:
        raise PerformanceDataError("Benchmark environment implementation must be a string.")
    return {
        "python": env["python"],
        "implementation": implementation,
        "platform": env["platform"],
        "processor": env["processor"],
        "iterations": iterations,
    }


def compare_benchmark_documents(
    baseline: object, candidate: object
) -> dict[str, Any]:
    """Compare benchmark medians and dispersion only across matching environments."""
    if not isinstance(baseline, Mapping) or not isinstance(candidate, Mapping):
        raise PerformanceDataError("Baseline and candidate benchmark documents must be objects.")
    base_env = _benchmark_environment(baseline)
    candidate_env = _benchmark_environment(candidate)
    mismatches = [
        key for key in base_env
        if base_env[key] != candidate_env[key]
    ]
    base_suite = baseline.get(
        "benchmark_suite",
        "pipeline" if isinstance(baseline.get("workloads"), Mapping) else
        "native-vm" if "reference_vm" in baseline else "unknown",
    )
    candidate_suite = candidate.get(
        "benchmark_suite",
        "pipeline" if isinstance(candidate.get("workloads"), Mapping) else
        "native-vm" if "reference_vm" in candidate else "unknown",
    )
    if base_suite != candidate_suite or base_suite not in ("pipeline", "native-vm"):
        raise PerformanceDataError(
            "Baseline and candidate must use the same supported benchmark suite."
        )
    if base_suite == "native-vm":
        baseline_compiler = baseline.get("native_compiler")
        candidate_compiler = candidate.get("native_compiler")
        if baseline_compiler != candidate_compiler:
            mismatches.append("native_compiler")
    if base_suite == "pipeline":
        base_metrics = _find_timing_metrics(baseline.get("workloads", {}), "workloads")
        candidate_metrics = _find_timing_metrics(candidate.get("workloads", {}), "workloads")
        base_metrics.update(_find_timing_metrics(baseline.get("scalar_push_hot_path", {}), "scalar_push_hot_path"))
        candidate_metrics.update(_find_timing_metrics(candidate.get("scalar_push_hot_path", {}), "scalar_push_hot_path"))
    else:
        base_metrics = _find_timing_metrics(baseline.get("reference_vm", {}), "reference_vm")
        candidate_metrics = _find_timing_metrics(candidate.get("reference_vm", {}), "reference_vm")
        base_metrics.update(_find_timing_metrics(baseline.get("native_process", {}), "native_process"))
        candidate_metrics.update(_find_timing_metrics(candidate.get("native_process", {}), "native_process"))

    comparisons: list[dict[str, Any]] = []
    for path in sorted(set(base_metrics) & set(candidate_metrics)):
        old = base_metrics[path]
        new = candidate_metrics[path]
        for metric, data in (("baseline", old), ("candidate", new)):
            if "sample_count" in data and (
                type(data["sample_count"]) is not int or data["sample_count"] < 1
            ):
                raise PerformanceDataError(f"{path} has an invalid {metric} sample_count.")
            if "mad_ms" in data:
                mad = data["mad_ms"]
                if (
                    isinstance(mad, bool)
                    or not isinstance(mad, (int, float))
                    or not math.isfinite(float(mad))
                    or mad < 0
                ):
                    raise PerformanceDataError(f"{path} has an invalid {metric} MAD.")
        old_median = old.get("median_ms")
        new_median = new.get("median_ms")
        for value, label in ((old_median, "baseline median"), (new_median, "candidate median")):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or value < 0:
                raise PerformanceDataError(f"{path} has an invalid {label}.")

        if mismatches:
            relative_change = None
            status = "environment-mismatch"
            noise_band = None
        else:
            old_median = float(old_median)
            new_median = float(new_median)
            relative_change = (
                (old_median - new_median) / old_median * 100.0
                if old_median > 0 else (0.0 if new_median == 0 else None)
            )
            old_mad = old.get("mad_ms")
            new_mad = new.get("mad_ms")
            baseline_raw_environment = baseline.get("environment", {})
            candidate_raw_environment = candidate.get("environment", {})
            baseline_repeat = (
                baseline_raw_environment.get("repeat", 0)
                if isinstance(baseline_raw_environment, Mapping) else 0
            )
            candidate_repeat = (
                candidate_raw_environment.get("repeat", 0)
                if isinstance(candidate_raw_environment, Mapping) else 0
            )
            old_count = old.get("sample_count", baseline_repeat)
            new_count = new.get("sample_count", candidate_repeat)
            enough_samples = (
                type(old_count) is int and old_count >= 3
                and type(new_count) is int and new_count >= 3
                and isinstance(old_mad, (int, float)) and not isinstance(old_mad, bool)
                and isinstance(new_mad, (int, float)) and not isinstance(new_mad, bool)
                and old_median > 0 and new_median > 0
            )
            if enough_samples:
                noise_band = 2.0 * (
                    float(old_mad) / old_median + float(new_mad) / new_median
                ) * 100.0
                if abs(relative_change or 0.0) <= noise_band:
                    status = "within-observed-variability"
                else:
                    status = "directional-change-beyond-observed-variability"
            else:
                noise_band = None
                status = "direction-only-insufficient-samples"

        comparisons.append({
            "metric": path,
            "baseline_median_ms": float(old_median),
            "candidate_median_ms": float(new_median),
            "relative_improvement_percent": relative_change,
            "observed_variability_band_percent": noise_band,
            "assessment": status,
            "baseline_sample_count": old.get("sample_count"),
            "candidate_sample_count": new.get("sample_count"),
        })

    return {
        "schema_version": BENCHMARK_SCHEMA_VERSION,
        "analyzer": "rifai-benchmark-comparator",
        "environment_compatible": not mismatches,
        "environment_mismatches": mismatches,
        "baseline_environment": base_env,
        "candidate_environment": candidate_env,
        "comparison_count": len(comparisons),
        "comparisons": comparisons,
        "limitations": [
            "Positive relative improvement means the candidate median is lower than the baseline median.",
            "Variability bands are descriptive guards based on median absolute deviation, not formal statistical confidence intervals.",
            "Shared-runner timings and cross-machine results are not suitable for universal speed claims.",
            "Output parity must be checked by the benchmark runner before timing comparisons are interpreted.",
        ],
    }


def render_benchmark_comparison(report: Mapping[str, Any]) -> str:
    """Render the environment and median comparison summary."""
    lines = ["Rifa'i Benchmark Comparison"]
    if report["environment_compatible"]:
        lines.append("  Environment: compatible (same Python, platform, processor, and workload size)")
    else:
        lines.append(
            "  Environment: INCOMPATIBLE — " + ", ".join(report["environment_mismatches"])
        )
    lines.append("")
    for item in report["comparisons"]:
        delta = item["relative_improvement_percent"]
        delta_text = (
            f"{delta:+.2f}% relative improvement (positive is faster)"
            if delta is not None else "not comparable"
        )
        lines.append(
            f"  {item['metric']}: {item['baseline_median_ms']:.3f} ms -> "
            f"{item['candidate_median_ms']:.3f} ms ({delta_text}; {item['assessment']})"
        )
    if not report["comparisons"]:
        lines.append("  No matching timing metrics were found.")
    lines.append("")
    lines.append("Variability labels are descriptive, not statistical significance claims.")
    return "\n".join(lines)
