from __future__ import annotations

import json
from pathlib import Path

import pytest

from rifai.cli import main
from rifai.performance import (
    PerformanceDataError,
    analyze_profile_document,
    compare_benchmark_documents,
    render_benchmark_comparison,
    render_profile_advice,
    summarize_timing_samples,
)


def profile_document() -> dict[str, object]:
    return {
        "schema_version": 1,
        "status": "success",
        "profile": {
            "schema_version": 1,
            "source_name": "workload.rif",
            "elapsed_ns": 2_000_000,
            "instructions_executed": 100,
            "dispatches_executed": 100,
            "superinstructions_executed": 0,
            "max_operand_stack_depth": 8,
            "max_call_depth": 3,
            "output_characters": 4,
            "opcode_counts": {
                "LOAD_LOCAL": 20,
                "STORE_LOCAL": 15,
                "ADD": 20,
                "JUMP_IF_FALSE": 25,
                "CALL": 10,
                "ARRAY_PUSH": 10,
            },
            "function_instruction_counts": {"<main>": 70, "accumulate": 30},
            "function_call_counts": {"accumulate": 10},
            "source_line_counts": {
                "<main>:3": 50,
                "accumulate:8": 30,
                "<main>:4": 20,
            },
            "heap_statistics": {
                "allocations": 12,
                "collections": 2,
                "reclaimed_objects": 4,
                "live_objects": 8,
                "peak_tracked_objects": 16,
            },
            "trace_event_count": 100,
            "dropped_trace_events": 0,
        },
    }


def benchmark_report(
    samples: list[float],
    *,
    platform: str = "test-platform",
    suite: str = "pipeline",
) -> dict[str, object]:
    timing = summarize_timing_samples(samples)
    environment = {
        "python": "3.13.0",
        "implementation": "CPython",
        "platform": platform,
        "processor": "test-cpu",
        "iterations": 1_000,
        "repeat": len(samples),
        "warmup": 1,
    }
    if suite == "native-vm":
        return {
            "schema_version": 1,
            "benchmark_suite": suite,
            "environment": environment,
            "reference_vm": timing,
            "native_process": timing,
        }
    return {
        "schema_version": 1,
        "benchmark_suite": suite,
        "environment": environment,
        "workloads": {
            "scalar-loop": {
                "optimized": {"execute": timing},
                "unoptimized": {"execute": timing},
            }
        },
        "scalar_push_hot_path": {},
    }


def test_profile_analysis_ranks_functions_lines_and_opcode_pressure() -> None:
    report = analyze_profile_document(profile_document(), top_n=5)

    assert report["schema_version"] == 1
    assert report["source_name"] == "workload.rif"
    assert report["summary"]["instructions_executed"] == 100
    assert report["top_source_locations"][0]["location"] == "<main>:3"
    assert report["top_source_locations"][0]["share_percent"] == 50.0
    assert report["top_functions"][0]["function"] == "<main>"
    assert report["top_functions"][1]["user_function_calls"] == 10
    assert report["opcode_groups"]["scalar_and_control_flow"]["share_percent"] == 80.0
    assert any(item["id"] == "scalar-dispatch-pressure" for item in report["insights"])
    assert any(item["id"] == "collection-and-allocation-pressure" for item in report["insights"])
    rendered = render_profile_advice(report)
    assert "execution frequency, not time" in rendered
    assert "No speedup is predicted" in rendered


def test_profile_analysis_accepts_bare_profile_and_no_line_counters() -> None:
    document = profile_document()["profile"]
    assert isinstance(document, dict)
    document["source_line_counts"] = {}
    report = analyze_profile_document(document)
    assert report["top_source_locations"] == []
    assert "No source-line counters" in render_profile_advice(report)


@pytest.mark.parametrize("field,value", [
    ("instructions_executed", True),
    ("elapsed_ns", -1),
    ("opcode_counts", {"ADD": -1}),
    ("function_instruction_counts", {"<main>": 1.5}),
])
def test_profile_analysis_rejects_malformed_counters(field: str, value: object) -> None:
    document = profile_document()
    profile = document["profile"]
    assert isinstance(profile, dict)
    profile[field] = value
    with pytest.raises(PerformanceDataError):
        analyze_profile_document(document)


def test_profile_analysis_validates_schema_and_limits() -> None:
    document = profile_document()
    profile = document["profile"]
    assert isinstance(profile, dict)
    profile["schema_version"] = 99
    with pytest.raises(PerformanceDataError, match="schema version"):
        analyze_profile_document(document)
    with pytest.raises(ValueError, match="top_n"):
        analyze_profile_document(profile_document(), top_n=0)
    with pytest.raises(ValueError, match="min_share"):
        analyze_profile_document(profile_document(), min_share=float("nan"))


def test_timing_summary_reports_median_mad_and_samples() -> None:
    summary = summarize_timing_samples([1, 2, 3, 4, 5])
    assert summary["median_ms"] == 3.0
    assert summary["mad_ms"] == 1.0
    assert summary["sample_count"] == 5
    assert summary["samples_ms"] == [1.0, 2.0, 3.0, 4.0, 5.0]
    assert summary["coefficient_of_variation_percent"] > 0
    with pytest.raises(ValueError, match="At least one"):
        summarize_timing_samples([])
    with pytest.raises(ValueError, match="finite"):
        summarize_timing_samples([1.0, float("inf")])


def test_benchmark_comparison_detects_repeatable_median_direction() -> None:
    baseline = benchmark_report([10, 10, 10, 10, 10])
    candidate = benchmark_report([8, 8, 8, 8, 8])
    report = compare_benchmark_documents(baseline, candidate)

    assert report["environment_compatible"] is True
    assert report["comparison_count"] == 2
    first = report["comparisons"][0]
    assert first["relative_improvement_percent"] == 20.0
    assert first["assessment"] == "directional-change-beyond-observed-variability"
    assert "20.00%" in render_benchmark_comparison(report)


def test_benchmark_comparison_marks_changes_inside_observed_variability() -> None:
    baseline = benchmark_report([9.9, 10.0, 10.1, 10.0, 10.0])
    candidate = benchmark_report([9.9, 10.0, 10.1, 10.0, 10.0])
    report = compare_benchmark_documents(baseline, candidate)
    assert report["comparisons"][0]["assessment"] == "within-observed-variability"


def test_benchmark_comparison_rejects_cross_environment_speed_claims() -> None:
    baseline = benchmark_report([10, 10, 10], platform="linux-a")
    candidate = benchmark_report([5, 5, 5], platform="windows-b")
    report = compare_benchmark_documents(baseline, candidate)

    assert report["environment_compatible"] is False
    assert report["environment_mismatches"] == ["platform"]
    assert report["comparisons"][0]["relative_improvement_percent"] is None
    assert report["comparisons"][0]["assessment"] == "environment-mismatch"


def test_benchmark_comparison_labels_old_reports_as_direction_only() -> None:
    baseline = benchmark_report([10, 10, 10])
    candidate = benchmark_report([9, 9, 9])
    base_timing = baseline["workloads"]["scalar-loop"]["optimized"]["execute"]
    assert isinstance(base_timing, dict)
    base_timing.pop("mad_ms")
    report = compare_benchmark_documents(baseline, candidate)
    assert report["comparisons"][0]["assessment"] == "direction-only-insufficient-samples"


def test_benchmark_comparison_supports_native_vm_reports() -> None:
    report = compare_benchmark_documents(
        benchmark_report([10, 10, 10], suite="native-vm"),
        benchmark_report([8, 8, 8], suite="native-vm"),
    )
    assert report["comparison_count"] == 2
    assert report["comparisons"][0]["metric"].startswith("native_process")


def test_benchmark_comparison_rejects_different_suites() -> None:
    with pytest.raises(PerformanceDataError, match="same supported benchmark suite"):
        compare_benchmark_documents(
            benchmark_report([10, 10, 10]),
            benchmark_report([10, 10, 10], suite="native-vm"),
        )


def test_cli_analyze_profile_writes_machine_readable_advice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = tmp_path / "profile.json"
    output = tmp_path / "advice.json"
    profile.write_text(json.dumps(profile_document()), encoding="utf-8")

    assert main(["analyze-profile", str(profile), "--format", "json", "-o", str(output)]) == 0
    advice = json.loads(output.read_text(encoding="utf-8"))
    assert advice["analyzer"] == "rifai-performance-advisor"
    assert advice["top_source_locations"][0]["location"] == "<main>:3"
    assert "Analysis written to" in capsys.readouterr().out


def test_cli_analyze_profile_text_and_benchmark_compare(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps(profile_document()), encoding="utf-8")
    assert main(["analyze-profile", str(profile)]) == 0
    assert "Optimization leads" in capsys.readouterr().out

    baseline_path = tmp_path / "baseline.json"
    candidate_path = tmp_path / "candidate.json"
    baseline_path.write_text(json.dumps(benchmark_report([10, 10, 10])), encoding="utf-8")
    candidate_path.write_text(json.dumps(benchmark_report([8, 8, 8])), encoding="utf-8")
    assert main(["compare-benchmarks", str(baseline_path), str(candidate_path)]) == 0
    assert "Rifa'i Benchmark Comparison" in capsys.readouterr().out


def test_cli_analysis_reports_invalid_json_and_profile_schema(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{broken", encoding="utf-8")
    assert main(["analyze-profile", str(bad)]) == 1
    assert "[json]" in capsys.readouterr().err

    bad.write_text(json.dumps({"profile": {"schema_version": 99}}), encoding="utf-8")
    assert main(["analyze-profile", str(bad)]) == 2
    assert "[performance]" in capsys.readouterr().err
