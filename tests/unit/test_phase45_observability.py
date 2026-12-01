from __future__ import annotations

import json
from pathlib import Path

import pytest

from rifai import Compiler, RuntimeProfiler, VirtualMachine, VMRuntimeError
from rifai.cli import main


def _compile(source: str, source_name: str = "observability.rif"):
    result = Compiler().compile(source, source_name=source_name)
    assert result.is_success and result.module is not None, result.diagnostics
    return result.module


def test_profiler_counts_opcodes_calls_stack_and_heap_without_changing_output() -> None:
    module = _compile(
        "fn twice(value: int) -> int { return value * 2; } "
        "print(twice(21));"
    )
    profiler = RuntimeProfiler(max_trace_events=10_000)

    result = VirtualMachine().execute(module, profiler=profiler)
    profile = result.runtime_profile

    assert profile is not None
    assert result.output == ("42",)
    assert profile.instructions_executed == result.instructions_executed
    assert profile.dispatches_executed == result.dispatches_executed
    assert profile.superinstructions_executed == 0
    assert sum(profile.opcode_counts.values()) == result.instructions_executed
    assert profile.function_call_counts["twice"] == 1
    assert profile.function_instruction_counts["twice"] > 0
    assert profile.function_instruction_counts["<main>"] > 0
    assert profile.max_call_depth == 2
    assert profile.max_operand_stack_depth >= 1
    assert profile.output_characters == 2
    assert profile.heap_statistics is not None
    assert len(profile.trace_events) == result.instructions_executed


def test_profiler_bounds_trace_events_without_losing_aggregate_counts() -> None:
    module = _compile("print(40 + 2);")
    result = VirtualMachine().execute(
        module,
        profiler=RuntimeProfiler(max_trace_events=2),
    )
    profile = result.runtime_profile

    assert profile is not None
    assert len(profile.trace_events) == 2
    assert profile.dropped_trace_events == result.instructions_executed - 2
    assert sum(profile.opcode_counts.values()) == result.instructions_executed


def test_profiler_can_collect_aggregates_without_instruction_trace() -> None:
    module = _compile("print(7);")
    result = VirtualMachine().execute(
        module,
        profiler=RuntimeProfiler(capture_trace=False),
    )

    assert result.runtime_profile is not None
    assert result.runtime_profile.trace_events == ()
    assert result.runtime_profile.dropped_trace_events == 0
    assert result.runtime_profile.instructions_executed == result.instructions_executed


def test_profiler_validates_trace_budget_and_is_single_use() -> None:
    with pytest.raises(ValueError, match="max_trace_events"):
        RuntimeProfiler(max_trace_events=-1)
    with pytest.raises(ValueError, match="max_trace_events"):
        RuntimeProfiler(max_trace_events=True)
    with pytest.raises(ValueError, match="capture_trace"):
        RuntimeProfiler(capture_trace=1)  # type: ignore[arg-type]

    module = _compile("print(1);")
    profiler = RuntimeProfiler()
    VirtualMachine().execute(module, profiler=profiler)
    with pytest.raises(RuntimeError, match="only be used once"):
        VirtualMachine().execute(module, profiler=profiler)


def test_runtime_failure_contains_source_aware_call_stack_and_partial_profile() -> None:
    module = _compile(
        "fn fail() -> float { return 1 / 0; } print(fail());",
        source_name="failure.rif",
    )
    profiler = RuntimeProfiler(max_trace_events=50)

    with pytest.raises(VMRuntimeError, match="Division by zero") as captured:
        VirtualMachine().execute(module, profiler=profiler)

    error = captured.value
    assert error.runtime_profile is not None
    assert profiler.profile is error.runtime_profile
    assert [frame.function_name for frame in error.stack_frames] == ["<main>", "fail"]
    assert error.stack_frames[0].source_name == "failure.rif"
    assert error.stack_frames[-1].line == 1
    rendered = error.format_stack_trace()
    assert "Runtime stack trace" in rendered
    assert "fail (failure.rif:1" in rendered


def test_cli_profile_exports_versioned_json_and_program_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "profiled.rif"
    output = tmp_path / "profile.json"
    source.write_text("print(40 + 2);\n", encoding="utf-8")

    assert main(["profile", str(source), "--output", str(output), "--no-optimize"]) == 0
    document = json.loads(output.read_text(encoding="utf-8"))

    assert document["schema_version"] == 1
    assert document["status"] == "success"
    assert document["program_output"] == ["42"]
    assert document["profile"]["instructions_executed"] > 0
    assert document["profile"]["trace_event_count"] > 0
    assert document["profile"]["opcode_counts"]["HALT"] == 1
    assert capsys.readouterr().out == ""


def test_cli_profile_exports_chrome_trace_event_document(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "trace.rif"
    source.write_text("print(9);\n", encoding="utf-8")

    assert main(["profile", str(source), "--format", "chrome-trace", "--max-trace-events", "2"]) == 0
    document = json.loads(capsys.readouterr().out)

    assert document["traceEvents"]
    event = document["traceEvents"][0]
    assert event["cat"] == "rifai.vm"
    assert event["ph"] == "i"
    assert event["args"]["function"] == "<main>"
    assert document["metadata"]["status"] == "success"
    assert document["metadata"]["trace_event_count"] == 2
    assert document["metadata"]["dropped_trace_events"] > 0


def test_cli_profile_persists_partial_profile_and_stack_on_runtime_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "failure.rif"
    output = tmp_path / "failure-profile.json"
    source.write_text(
        "fn fail() -> float { return 1 / 0; } print(fail());\n",
        encoding="utf-8",
    )

    assert main(["profile", str(source), "--output", str(output)]) == 1
    document = json.loads(output.read_text(encoding="utf-8"))

    assert document["status"] == "error"
    assert document["diagnostic"]["phase"] == "vm"
    assert "Division by zero" in document["diagnostic"]["message"]
    assert "Runtime stack trace" in document["diagnostic"]["stack_trace"]
    assert document["profile"]["instructions_executed"] > 0
    assert "fail" in document["profile"]["function_instruction_counts"]
    assert "Runtime stack trace" in capsys.readouterr().err


def test_cli_profile_rejects_unsupported_file_and_invalid_trace_budget(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["profile", str(tmp_path / "bad.txt")]) == 2
    assert "[io]" in capsys.readouterr().err

    source = tmp_path / "valid.rif"
    source.write_text("print(1);\n", encoding="utf-8")
    assert main(["profile", str(source), "--max-trace-events", "-1"]) == 2
    assert "[profile]" in capsys.readouterr().err
